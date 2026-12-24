"""Import jobs into Postgres. Safe to run again: unchanged rows are not touched."""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Job, Skill
from app.embeddings.encoder import Encoder
from app.embeddings.text import build_embedding_text
from app.events import outbox
from app.events.schemas import EventType, new_event
from app.ingest.clean import CleanJob, content_hash, source_of
from app.matching.skills import Vocabulary

logger = logging.getLogger("app.ingest")

_UPDATED_COLUMNS = (
    "title",
    "company",
    "location",
    "remote",
    "description",
    "skill_ids",
    "embedding",
    "model_version",
    "skills_version",
    "content_hash",
    "source",
    "url",
)


@dataclass
class IngestReport:
    selected: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    embedded: int = 0
    seconds: float = 0.0


async def sync_skills(engine: AsyncEngine, vocab: Vocabulary) -> None:
    insert = pg_insert(Skill)
    upsert = insert.on_conflict_do_update(
        index_elements=[Skill.id],
        set_={name: insert.excluded[name] for name in ("name", "category", "aliases")},
    )
    rows = [
        {"id": s.id, "name": s.name, "category": s.category, "aliases": list(s.aliases)}
        for s in vocab.skills
    ]
    async with engine.begin() as connection:
        await connection.execute(upsert, rows)


def build_job_records(
    jobs: Sequence[CleanJob], encoder: Encoder, vocab: Vocabulary
) -> list[dict[str, Any]]:
    """Column values for `jobs`: skills extracted and text embedded. CPU-bound."""
    skill_ids = [vocab.extract(f"{job.title}\n{job.description}") for job in jobs]
    texts = [
        build_embedding_text(job.title, vocab.names(ids), job.description)
        for job, ids in zip(jobs, skill_ids, strict=True)
    ]
    vectors = encoder.encode(texts)
    return [
        {
            "external_id": job.external_id,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "remote": job.remote,
            "description": job.description,
            "skill_ids": ids,
            "embedding": vectors[index],
            "model_version": encoder.model_version,
            "skills_version": vocab.version,
            "content_hash": content_hash(job),
            "source": source_of(job.external_id),
            "url": job.url,
        }
        for index, (job, ids) in enumerate(zip(jobs, skill_ids, strict=True))
    ]


async def ingest_jobs(
    engine: AsyncEngine,
    jobs: Sequence[CleanJob],
    encoder: Encoder,
    vocab: Vocabulary,
    *,
    batch_size: int = 128,
) -> IngestReport:
    """Upsert `jobs` by external_id, one transaction per batch.

    A row is skipped when its content, embedding model and skill vocabulary are all
    unchanged, so a re-run costs one SELECT per batch and no embedding. Each batch
    commits on its own, so an interrupted run resumes where it stopped.
    """
    report = IngestReport(selected=len(jobs))
    started = time.perf_counter()
    await sync_skills(engine, vocab)

    insert = pg_insert(Job)
    upsert = insert.on_conflict_do_update(
        index_elements=[Job.external_id],
        set_={name: insert.excluded[name] for name in _UPDATED_COLUMNS}
        | {"updated_at": func.now()},  # `status` is left alone: a closed job stays closed
    )

    for offset in range(0, len(jobs), batch_size):
        batch = jobs[offset : offset + batch_size]
        hashes = {job.external_id: content_hash(job) for job in batch}

        async with engine.connect() as connection:
            result = await connection.execute(
                select(
                    Job.external_id,
                    Job.content_hash,
                    Job.model_version,
                    Job.skills_version,
                ).where(Job.external_id.in_(list(hashes)))
            )
            existing = {row.external_id: row for row in result}

        pending: list[CleanJob] = []
        for job in batch:
            row = existing.get(job.external_id)
            if (
                row is not None
                and bytes(row.content_hash) == hashes[job.external_id]
                and row.model_version == encoder.model_version
                and row.skills_version == vocab.version
            ):
                report.unchanged += 1
            else:
                pending.append(job)

        if pending:
            records = build_job_records(pending, encoder, vocab)
            async with engine.begin() as connection:
                written = await connection.execute(
                    upsert.returning(Job.id, Job.external_id), records
                )
                events = [
                    new_event(
                        EventType.JOB_UPDATED
                        if row.external_id in existing
                        else EventType.JOB_CREATED,
                        job_id=row.id,
                    )
                    for row in written
                ]
                await outbox.add(connection, events)

            replaced = sum(1 for job in pending if job.external_id in existing)
            report.updated += replaced
            report.inserted += len(pending) - replaced
            report.embedded += len(pending)

        done = min(offset + batch_size, len(jobs))
        logger.info(
            f"imported {done}/{len(jobs)}: inserted={report.inserted} "
            f"updated={report.updated} unchanged={report.unchanged}"
        )

    report.seconds = round(time.perf_counter() - started, 1)
    async with engine.connect() as connection:
        # Refresh planner statistics so the new rows are costed correctly.
        await (await connection.execution_options(isolation_level="AUTOCOMMIT")).exec_driver_sql(
            "ANALYZE jobs"
        )
    return report
