"""The API against a real Postgres and Redis."""

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.cache.matches import bump_corpus_version
from app.core.config import Settings
from app.ingest.pipeline import ingest_jobs
from app.main import create_app
from app.matching.retrieval import keyword_search, location_pattern, recall
from app.matching.skills import Vocabulary
from tests.api import (
    JOBS,
    PROFILE,
    auth,
    job_id,
    matches,
    posting,
    purge_cache,
    put_profile,
    settings_for,
)
from tests.fakes import FakeEncoder

pytestmark = pytest.mark.integration


@pytest.fixture
def settings(test_database_url: str) -> Settings:
    return settings_for(test_database_url)


@pytest.fixture
async def client(settings: Settings, engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    encoder = FakeEncoder()
    await ingest_jobs(engine, JOBS, encoder, Vocabulary.load())
    app = create_app(settings, encoder=encoder)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    await purge_cache(settings)


async def test_profile_is_created_then_left_alone_then_replaced(
    client: AsyncClient, settings: Settings
) -> None:
    url = f"/v1/candidates/{uuid4()}/profile"
    headers = auth(settings)

    created = await client.put(url, json={"profile_text": PROFILE}, headers=headers)
    same = await client.put(url, json={"profile_text": PROFILE}, headers=headers)
    changed = await client.put(url, json={"profile_text": "Figma designer."}, headers=headers)

    assert created.status_code == 201
    assert set(created.json()["skills"]) == {"Python", "PostgreSQL", "Kubernetes", "Docker"}
    assert (same.status_code, same.json()["changed"], same.json()["profile_version"]) == (
        200,
        False,
        1,
    )
    assert (changed.status_code, changed.json()["profile_version"]) == (200, 2)
    assert changed.json()["skills"] == ["Figma"]


async def test_matches_rank_by_skills_and_explain_why(
    client: AsyncClient, settings: Settings
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)

    result = await matches(client, settings, candidate)

    assert [m["title"] for m in result[:2]] == ["Backend Engineer", "Platform Engineer"]
    assert set(result[0]["matched_skills"]) == {"Python", "PostgreSQL", "Docker"}  # type: ignore[call-overload]
    assert result[1]["matched_skills"] == ["Kubernetes"]
    assert result[1]["missing_skills"] == ["Terraform"]
    scores = [float(m["score"]) for m in result]  # type: ignore[arg-type]
    assert scores == sorted(scores, reverse=True)


async def test_the_same_role_in_two_cities_is_listed_once(
    client: AsyncClient, settings: Settings
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)

    result = await matches(client, settings, candidate)
    [sales] = [m for m in result if m["title"] == "Account Executive"]

    assert len(result) == 4
    assert {sales["location"], *sales["other_locations"]} == {"New York", "San Francisco"}  # type: ignore[misc]


@pytest.mark.parametrize(
    ("query", "titles"),
    [
        ("?limit=1", ["Backend Engineer"]),
        ("?remote=true", ["Platform Engineer"]),
        ("?location=new%20york", ["Account Executive"]),
        ("?location=%25", []),  # a literal percent sign, not a wildcard
    ],
)
async def test_filters_and_limit(
    client: AsyncClient, settings: Settings, query: str, titles: list[str]
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)

    assert [m["title"] for m in await matches(client, settings, candidate, query)] == titles


@pytest.mark.parametrize("query", ["?limit=0", "?limit=51", "?location=%00"])
async def test_bad_query_parameters(client: AsyncClient, settings: Settings, query: str) -> None:
    response = await client.get(f"/v1/candidates/{uuid4()}/matches{query}", headers=auth(settings))

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nonsense"}])
async def test_a_valid_token_is_required(client: AsyncClient, headers: dict[str, str]) -> None:
    response = await client.get(f"/v1/candidates/{uuid4()}/matches", headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["request_id"] == response.headers["x-request-id"]


async def test_nobody_else_can_read_change_or_delete_a_candidate(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    mallory = auth(settings, "mallory")
    base = f"/v1/candidates/{candidate}"
    application = {"candidate_id": candidate, "job_id": await job_id(engine, "backend")}

    responses = [
        await client.get(f"{base}/matches", headers=mallory),
        await client.put(f"{base}/profile", json={"profile_text": "mine"}, headers=mallory),
        await client.delete(base, headers=mallory),
        await client.post(
            "/v1/applications", json=application, headers=mallory | {"Idempotency-Key": "k"}
        ),
        # An admin role grants job writing, not access to other people's profiles.
        await client.get(f"{base}/matches", headers=auth(settings, "ops", admin=True)),
    ]

    assert [r.status_code for r in responses] == [404] * 5
    assert await matches(client, settings, candidate)  # still there, unchanged


async def test_validation_errors_do_not_echo_the_profile(
    client: AsyncClient, settings: Settings
) -> None:
    secret = "very private sentence " * 1_500  # over the length limit

    response = await client.put(
        f"/v1/candidates/{uuid4()}/profile",
        json={"profile_text": secret},
        headers=auth(settings),
    )

    assert response.status_code == 422
    assert "private" not in response.text


@pytest.mark.parametrize("body", [b'{"profile_text": "a\\u0000b"}', b'{"profile_text": "\\ud800"}'])
async def test_text_the_database_cannot_store_is_refused(
    client: AsyncClient, settings: Settings, body: bytes
) -> None:
    response = await client.put(
        f"/v1/candidates/{uuid4()}/profile",
        content=body,
        headers=auth(settings) | {"Content-Type": "application/json"},
    )

    assert response.status_code == 422


async def test_a_profile_from_an_older_model_must_be_resubmitted(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE candidates SET model_version = 'old'"))

    response = await client.get(f"/v1/candidates/{candidate}/matches", headers=auth(settings))

    assert response.status_code == 409


async def test_only_admins_write_jobs(client: AsyncClient, settings: Settings) -> None:
    job = {"title": "t", "company": "c", "description": "d"}

    created = await client.post("/v1/jobs", json=job, headers=auth(settings))
    updated = await client.patch("/v1/jobs/1", json={"title": "x"}, headers=auth(settings))

    assert (created.status_code, updated.status_code) == (403, 403)


async def test_admin_adds_edits_and_closes_a_job(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    admin = auth(settings, "ops", admin=True)
    candidate = str(uuid4())
    await put_profile(client, settings, candidate, "Rust and Kafka engineer.")

    created = await client.post(
        "/v1/jobs",
        json={
            "title": "Streaming Engineer",
            "company": "Acme",
            "description": "<p>Write services in <b>Rust</b> on Kafka.</p>",
        },
        headers=admin,
    )
    assert created.status_code == 201, created.text
    new = created.json()
    assert new["external_id"].startswith("manual:")
    assert set(new["skills"]) == {"Rust", "Apache Kafka"}
    assert (await matches(client, settings, candidate))[0]["job_id"] == new["id"]

    async def stored() -> tuple[object, ...]:
        async with engine.connect() as connection:
            row = await connection.execute(
                text("SELECT description, embedding::text, closed_at FROM jobs WHERE id = :id"),
                {"id": new["id"]},
            )
            return tuple(row.one())

    before = await stored()
    assert "<" not in str(before[0])

    url = f"/v1/jobs/{new['id']}"
    edited = await client.patch(url, json={"title": "Data Engineer"}, headers=admin)
    assert edited.json()["title"] == "Data Engineer"
    assert (await stored())[1] != before[1]  # the text changed, so it was embedded again

    closed = await client.patch(url, json={"status": "closed"}, headers=admin)
    assert closed.json()["status"] == "closed"
    assert (await stored())[2] is None  # the daily sync must not reopen it
    assert await bump_corpus_version(settings)  # the cache-invalidator's part, within 30 s
    assert new["id"] not in [m["job_id"] for m in await matches(client, settings, candidate)]


async def test_job_details_kept_in_memory_follow_any_edit(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    first = (await matches(client, settings, candidate))[0]

    # Not through the API, and without touching updated_at: only the row version tells.
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE jobs SET url = 'https://example.com/moved' WHERE id = :id"),
            {"id": first["job_id"]},
        )
    assert await bump_corpus_version(settings)

    again = (await matches(client, settings, candidate))[0]
    assert (again["job_id"], again["url"]) == (first["job_id"], "https://example.com/moved")


@pytest.mark.parametrize(
    ("query", "location", "found"),
    [
        ("US", "Aarhus, Denmark", False),
        ("US", "Canberra, Australia", False),
        ("US", "Bengaluru, India", False),
        ("US", "Toronto, ON, Canada", False),
        ("US", "San Francisco, CA", True),
        ("us", "New York City, New York", True),
        ("US", "US-Remote, Chicago", True),
        ("UK", "London, England", True),
        ("uk", "Milwaukee, WI", False),
        ("york", "NEW YORK, NY", True),
        ("lond", "London, United Kingdom", True),
        ("ny", "Sunnyvale", False),
        ("(remote)", "Berlin (Remote)", True),
        ("%", "Remote", False),
    ],
)
async def test_a_location_is_matched_by_words_not_letters(
    engine: AsyncEngine, query: str, location: str, found: bool
) -> None:
    async with engine.connect() as connection:
        matched = await connection.scalar(
            text("SELECT CAST(:location AS text) ~ CAST(:pattern AS text)"),
            {"location": location, "pattern": location_pattern(query)},
        )

    assert matched is found


async def test_job_patch_errors(client: AsyncClient, settings: Settings) -> None:
    admin = auth(settings, "ops", admin=True)

    missing = await client.patch("/v1/jobs/999999", json={"title": "x"}, headers=admin)
    null = await client.patch("/v1/jobs/1", json={"title": None}, headers=admin)
    unknown = await client.patch("/v1/jobs/1", json={"salary": 1}, headers=admin)

    assert (missing.status_code, null.status_code, unknown.status_code) == (404, 422, 422)


async def test_applying_is_idempotent(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    backend, designer = await job_id(engine, "backend"), await job_id(engine, "designer")

    async def apply(job: int, key: str) -> tuple[int, str | None]:
        response = await client.post(
            "/v1/applications",
            json={"candidate_id": candidate, "job_id": job},
            headers=auth(settings) | {"Idempotency-Key": key},
        )
        return response.status_code, response.json().get("id")

    first = await apply(backend, "key-1")
    assert first[0] == 201
    assert await apply(backend, "key-1") == (200, first[1])
    assert (await apply(designer, "key-1"))[0] == 422  # one key, one request
    assert (await apply(backend, "key-2"))[0] == 409  # already applied

    async with engine.begin() as connection:
        await connection.execute(text("UPDATE jobs SET status = 'closed'"))
    assert (await apply(designer, "key-3"))[0] == 409  # closed
    assert await apply(backend, "key-1") == (200, first[1])  # a retry still succeeds


async def test_concurrent_retries_make_one_application(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    body = {"candidate_id": candidate, "job_id": await job_id(engine, "backend")}
    headers = auth(settings) | {"Idempotency-Key": "same"}

    responses = await asyncio.gather(
        *(client.post("/v1/applications", json=body, headers=headers) for _ in range(8))
    )

    assert sorted(r.status_code for r in responses) == [200] * 7 + [201]
    assert len({r.json()["id"] for r in responses}) == 1


async def test_applications_need_a_key_and_a_real_job(
    client: AsyncClient, settings: Settings
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    body = {"candidate_id": candidate, "job_id": 999999}

    no_key = await client.post("/v1/applications", json=body, headers=auth(settings))
    no_job = await client.post(
        "/v1/applications", json=body, headers=auth(settings) | {"Idempotency-Key": "k"}
    )

    assert (no_key.status_code, no_job.status_code) == (422, 404)


async def test_deleting_a_candidate_erases_their_data(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    await client.post(
        "/v1/applications",
        json={"candidate_id": candidate, "job_id": await job_id(engine, "backend")},
        headers=auth(settings) | {"Idempotency-Key": "k"},
    )

    deleted = await client.delete(f"/v1/candidates/{candidate}", headers=auth(settings))
    again = await client.delete(f"/v1/candidates/{candidate}", headers=auth(settings))

    assert (deleted.status_code, again.status_code) == (204, 404)
    async with engine.connect() as connection:
        for table in ("candidates", "applications"):
            count = await connection.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
            assert count == 0


async def test_metrics_use_route_templates_and_time_each_stage(
    client: AsyncClient, settings: Settings
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    await matches(client, settings, candidate)
    await client.get("/no/such/path")

    body = (await client.get("/metrics")).text

    assert 'route="/v1/candidates/{candidate_id}/matches"' in body
    assert 'route="unmatched"' in body
    assert candidate not in body
    for stage in ("auth", "load_candidate", "recall", "rerank", "serialize"):
        assert f'match_stage_duration_seconds_count{{stage="{stage}"}}' in body
    assert "db_pool_in_use 0.0" in body


async def test_an_unreachable_database_is_a_503_not_a_500(settings: Settings) -> None:
    dead = settings_for("postgresql+asyncpg://talent:talent@127.0.0.1:1/talent")
    app = create_app(dead, encoder=FakeEncoder())
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            response = await c.get(f"/v1/candidates/{uuid4()}/matches", headers=auth(dead))

    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    assert response.headers["content-type"] == "application/problem+json"


async def test_keyword_baseline_matches_any_word_and_favours_the_title(
    engine: AsyncEngine,
) -> None:
    await ingest_jobs(engine, JOBS, FakeEncoder(), Vocabulary.load())

    async with engine.connect() as connection:
        found = await keyword_search(connection, "designer who likes kubernetes", limit=10)
        nothing = await keyword_search(connection, "the and of", limit=10)

    assert [j.title for j in found] == ["Product Designer", "Platform Engineer"]
    assert nothing == []


async def test_hnsw_recall_agrees_with_an_exact_scan(engine: AsyncEngine) -> None:
    encoder = FakeEncoder()
    jobs = [posting(str(i), f"Role {i}", "Python.") for i in range(300)]
    await ingest_jobs(engine, jobs, encoder, Vocabulary.load())
    query = encoder.encode(["query"])[0]

    async def nearest(setting: str) -> list[int]:
        async with engine.connect() as connection, connection.begin():
            await connection.execute(text(f"SET LOCAL {setting} = off"))
            found = await recall(connection, query, encoder.model_version, limit=20, ef_search=200)
        return [j.job_id for j in found]

    exact, indexed = await nearest("enable_indexscan"), await nearest("enable_seqscan")

    assert len(set(exact) & set(indexed)) >= 19
