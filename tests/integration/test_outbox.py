"""Every change is recorded as an event, in the transaction that makes it."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.ingest.pipeline import ingest_jobs
from app.ingest.sync import reconcile
from app.main import create_app
from app.matching.skills import Vocabulary
from tests.api import JOBS, PROFILE, auth, job_id, posting, purge_cache, put_profile, settings_for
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
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    await purge_cache(settings)


async def recorded(engine: AsyncEngine) -> list[dict[str, Any]]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("SELECT payload FROM outbox ORDER BY id"))
        return [row.payload for row in rows]


async def forget(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE outbox"))


async def count(engine: AsyncEngine, table: str) -> int:
    async with engine.connect() as connection:
        return int(await connection.scalar(text(f"SELECT count(*) FROM {table}")))  # noqa: S608


async def test_every_change_made_through_the_api_is_recorded(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    await forget(engine)  # the events of the fixture's import
    candidate, admin = str(uuid4()), auth(settings, "ops", admin=True)
    profile = f"/v1/candidates/{candidate}/profile"
    backend = await job_id(engine, "backend")
    application = {"candidate_id": candidate, "job_id": backend}
    key = auth(settings) | {"Idempotency-Key": "one"}

    await put_profile(client, settings, candidate)
    await client.put(profile, json={"profile_text": PROFILE}, headers=auth(settings))  # unchanged
    await client.post("/v1/applications", json=application, headers=key)
    await client.post("/v1/applications", json=application, headers=key)  # a retry
    created = await client.post(
        "/v1/jobs",
        json={"title": "SRE", "company": "Acme", "description": "Terraform and AWS."},
        headers=admin,
    )
    job = f"/v1/jobs/{created.json()['id']}"
    for change in ({"title": "Staff SRE"}, {"title": "Staff SRE"}, {"status": "closed"}):
        await client.patch(job, json=change, headers=admin)
    await client.patch(job, json={"status": "open"}, headers=admin)
    await client.delete(f"/v1/candidates/{candidate}", headers=auth(settings))

    events = await recorded(engine)
    assert [event["event_type"] for event in events] == [
        "candidate.updated",
        "application.submitted",
        "job.created",
        "job.updated",
        "job.closed",
        "job.reopened",
        "candidate.deleted",
    ]
    assert events[1]["payload"]["job_id"] == backend
    assert events[1]["trace_id"]  # the request that caused it
    assert "Python" not in str(events)  # ids only: nothing from the profile


async def test_a_refused_write_records_nothing(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    await forget(engine)

    stolen = await client.put(
        f"/v1/candidates/{candidate}/profile",
        json={"profile_text": "Mine now."},
        headers=auth(settings, "mallory"),
    )
    gone = await client.delete(f"/v1/candidates/{uuid4()}", headers=auth(settings))

    assert (stolen.status_code, gone.status_code) == (404, 404)
    assert await recorded(engine) == []


@pytest.mark.parametrize("module", ["applications", "candidates"])
async def test_a_change_and_its_event_commit_together_or_not_at_all(
    client: AsyncClient,
    settings: Settings,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    module: str,
) -> None:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    application = {"candidate_id": candidate, "job_id": await job_id(engine, "backend")}
    before = await recorded(engine)

    async def fails(*_: object) -> None:
        raise RuntimeError("no outbox")

    monkeypatch.setattr(f"app.api.{module}.outbox.add", fails)
    if module == "applications":
        response = await client.post(
            "/v1/applications", json=application, headers=auth(settings) | {"Idempotency-Key": "k"}
        )
    else:
        response = await client.delete(f"/v1/candidates/{candidate}", headers=auth(settings))

    assert response.status_code == 500
    assert await count(engine, "applications") == 0
    assert await count(engine, "candidates") == 1  # not deleted without its event
    assert await recorded(engine) == before


async def test_imports_and_the_daily_sync_record_what_they_changed(engine: AsyncEngine) -> None:
    encoder, vocab = FakeEncoder(), Vocabulary.load()

    async def types() -> list[str]:
        found = [event["event_type"] for event in await recorded(engine)]
        await forget(engine)
        return sorted(found)

    await ingest_jobs(engine, JOBS, encoder, vocab)
    assert await types() == ["job.created"] * len(JOBS)

    await ingest_jobs(engine, JOBS, encoder, vocab)
    assert await types() == []  # nothing changed

    renamed = posting("backend", "Senior Backend Engineer", "We use Python.")
    await ingest_jobs(engine, [renamed], encoder, vocab)
    assert await types() == ["job.updated"]

    everything = [job.external_id for job in JOBS]
    await reconcile(engine, "test", everything[:-2])
    assert await types() == ["job.closed"] * 2

    await reconcile(engine, "test", everything)
    assert await types() == ["job.reopened"] * 2
