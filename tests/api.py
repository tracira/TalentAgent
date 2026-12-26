"""What the API tests share. Vectors come from FakeEncoder, so similarity is noise and ordering
is decided by skills, which is what the tests control."""

from uuid import uuid4

from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.cache.client import create_redis
from app.core.config import Settings
from app.core.security import create_token
from app.ingest.clean import CleanJob

PROFILE = "Backend developer. Skills: Python, PostgreSQL, Docker, Kubernetes."
PADDING = " You will join a small team, ship often and look after what you build." * 2


def posting(
    key: str,
    title: str,
    skills: str,
    *,
    company: str = "Acme",
    location: str | None = "Berlin",
    remote: bool = False,
) -> CleanJob:
    return CleanJob(f"test:{key}", title, company, location, skills + PADDING, remote)


JOBS = [
    posting("backend", "Backend Engineer", "We use Python, PostgreSQL and Docker."),
    posting("platform", "Platform Engineer", "We use Kubernetes and Terraform.", remote=True),
    posting("designer", "Product Designer", "You know Figma and Adobe Photoshop."),
    posting("sales-ny", "Account Executive", "Salesforce experience.", location="New York"),
    posting("sales-sf", "Account Executive", "Salesforce experience.", location="San Francisco"),
]


def settings_for(database_url: str) -> Settings:
    return Settings(
        environment="ci",
        database_url=database_url,
        jwt_secret=SecretStr("integration-test-secret-0123456789abcdef"),
        db_statement_timeout_ms=5_000,  # CI runners are slow
        match_alpha=0.5,  # let skills outweigh the noise from FakeEncoder
        cache_prefix=f"test:{uuid4().hex}",  # each test starts with a cold cache
        kafka_bootstrap="",  # the pipeline tests turn it on
        cache_stale_s=0,  # a job change shows at once; the tests of serving stale turn it on
    )


def auth(settings: Settings, sub: str = "alice", *, admin: bool = False) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_token(settings, sub, admin=admin)}"}


async def put_profile(
    client: AsyncClient, settings: Settings, candidate: str, profile: str = PROFILE
) -> None:
    response = await client.put(
        f"/v1/candidates/{candidate}/profile",
        json={"profile_text": profile},
        headers=auth(settings),
    )
    assert response.status_code == 201, response.text


async def matches(
    client: AsyncClient, settings: Settings, candidate: str, query: str = ""
) -> list[dict[str, object]]:
    response = await client.get(
        f"/v1/candidates/{candidate}/matches{query}", headers=auth(settings)
    )
    assert response.status_code == 200, response.text
    result: list[dict[str, object]] = response.json()["matches"]
    return result


async def job_id(engine: AsyncEngine, key: str) -> int:
    async with engine.connect() as connection:
        value = await connection.scalar(
            text("SELECT id FROM jobs WHERE external_id = :key"), {"key": f"test:{key}"}
        )
    assert value is not None
    return int(value)


async def purge_cache(settings: Settings) -> None:
    """Version keys have no TTL, so tests remove what they wrote to the shared Redis."""
    redis = create_redis(settings)
    try:
        async for key in redis.scan_iter(match=f"{settings.cache_prefix}:*", count=500):
            await redis.delete(key)
    finally:
        await redis.aclose()
