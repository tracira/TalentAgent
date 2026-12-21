import dataclasses
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.ingest.pipeline import ingest_jobs
from app.matching.skills import VOCAB_PATH, Vocabulary
from tests.fakes import FakeEncoder, make_jobs

pytestmark = pytest.mark.integration

VOCAB = Vocabulary.load()


def extended_vocabulary(directory: Path) -> Vocabulary:
    """The shipped vocabulary plus one skill, so its version differs."""
    path = directory / "skills.tsv"
    path.write_text(VOCAB_PATH.read_text("utf-8") + "9999\tKafka Streams\tdata\t\t\n", "utf-8")
    return Vocabulary.load(path)


async def scalar(engine: AsyncEngine, sql: str) -> object:
    async with engine.connect() as connection:
        return await connection.scalar(text(sql))


async def test_first_import_stores_rows_vectors_and_skills(engine: AsyncEngine) -> None:
    encoder = FakeEncoder()

    report = await ingest_jobs(engine, make_jobs(25), encoder, VOCAB, batch_size=10)

    assert (report.inserted, report.updated, report.unchanged, report.embedded) == (25, 0, 0, 25)
    assert await scalar(engine, "SELECT count(*) FROM jobs") == 25
    assert await scalar(engine, "SELECT count(*) FROM skills") == len(VOCAB.skills)
    assert await scalar(engine, "SELECT min(vector_norm(embedding)) > 0.999 FROM jobs") is True
    assert await scalar(engine, "SELECT DISTINCT model_version FROM jobs") == "fake@1"
    skills = await scalar(engine, "SELECT skill_ids FROM jobs WHERE external_id = 'test:1'")
    assert {"Python", "PostgreSQL", "Docker"} <= set(VOCAB.names(skills))  # type: ignore[arg-type]


async def test_second_run_changes_nothing_and_embeds_nothing(engine: AsyncEngine) -> None:
    jobs, encoder = make_jobs(25), FakeEncoder()
    await ingest_jobs(engine, jobs, encoder, VOCAB, batch_size=10)
    stamp = await scalar(engine, "SELECT max(updated_at) FROM jobs")
    seen = encoder.texts_seen

    report = await ingest_jobs(engine, jobs, encoder, VOCAB, batch_size=10)

    assert (report.inserted, report.updated, report.unchanged, report.embedded) == (0, 0, 25, 0)
    assert encoder.texts_seen == seen
    assert await scalar(engine, "SELECT max(updated_at) FROM jobs") == stamp
    assert await scalar(engine, "SELECT count(*) FROM jobs") == 25


async def test_only_the_changed_job_is_re_embedded(engine: AsyncEngine) -> None:
    jobs, encoder = make_jobs(25), FakeEncoder()
    await ingest_jobs(engine, jobs, encoder, VOCAB)
    jobs[7] = dataclasses.replace(jobs[7], description=jobs[7].description + " Now with Kafka.")

    report = await ingest_jobs(engine, jobs, encoder, VOCAB)

    assert (report.inserted, report.updated, report.unchanged, report.embedded) == (0, 1, 24, 1)
    assert await scalar(engine, "SELECT count(*) FROM jobs") == 25
    assert await scalar(
        engine, "SELECT description LIKE '%Kafka.' FROM jobs WHERE external_id = 'test:7'"
    )


async def test_an_interrupted_import_resumes(engine: AsyncEngine) -> None:
    jobs, encoder = make_jobs(25), FakeEncoder()
    await ingest_jobs(engine, jobs[:10], encoder, VOCAB)

    report = await ingest_jobs(engine, jobs, encoder, VOCAB)

    assert (report.inserted, report.unchanged) == (15, 10)


async def test_a_new_vocabulary_refreshes_skills_without_changing_jobs(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    jobs, encoder = make_jobs(12), FakeEncoder()
    await ingest_jobs(engine, jobs, encoder, VOCAB)
    newer = extended_vocabulary(tmp_path)

    report = await ingest_jobs(engine, jobs, encoder, newer)

    assert newer.version != VOCAB.version
    assert (report.updated, report.unchanged) == (12, 0)
    assert await scalar(engine, "SELECT DISTINCT skills_version FROM jobs") == newer.version


async def test_a_closed_job_stays_closed_when_reimported(engine: AsyncEngine) -> None:
    jobs, encoder = make_jobs(5), FakeEncoder()
    await ingest_jobs(engine, jobs, encoder, VOCAB)
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE jobs SET status = 'closed' WHERE external_id = 'test:3'")
        )
    jobs[3] = dataclasses.replace(jobs[3], title="Renamed")

    await ingest_jobs(engine, jobs, encoder, VOCAB)

    assert await scalar(engine, "SELECT status FROM jobs WHERE external_id = 'test:3'") == "closed"
    assert await scalar(engine, "SELECT title FROM jobs WHERE external_id = 'test:3'") == "Renamed"


async def test_nearest_neighbour_queries_use_the_hnsw_index(engine: AsyncEngine) -> None:
    encoder = FakeEncoder()
    await ingest_jobs(engine, make_jobs(300), encoder, VOCAB, batch_size=100)
    query = "[" + ",".join(str(x) for x in encoder.encode(["query"])[0].tolist()) + "]"

    async with engine.begin() as connection:
        # With 300 rows a sequential scan is cheaper, so make the index the only option.
        await connection.execute(text("SET LOCAL enable_seqscan = off"))
        plan = await connection.execute(
            text("EXPLAIN SELECT id FROM jobs ORDER BY embedding <=> CAST(:q AS vector) LIMIT 10"),
            {"q": query},
        )
        assert "jobs_embedding_hnsw" in "\n".join(row[0] for row in plan)


async def test_full_text_search_column_is_populated(engine: AsyncEngine) -> None:
    await ingest_jobs(engine, make_jobs(30), FakeEncoder(), VOCAB)

    matches = await scalar(
        engine,
        "SELECT count(*) FROM jobs WHERE search @@ websearch_to_tsquery('english', 'postgresql')",
    )

    assert matches == 30
