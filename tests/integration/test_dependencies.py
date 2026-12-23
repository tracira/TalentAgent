"""Needs the real services: `make up` locally, service containers in CI."""

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import text

from app.core.config import Settings
from app.db.session import create_engine
from app.main import create_app
from tests.fakes import FakeEncoder

pytestmark = pytest.mark.integration


async def _get_readyz(settings: Settings) -> Response:
    settings = settings.model_copy(update={"jwt_secret": SecretStr("x" * 32)})
    app = create_app(settings, encoder=FakeEncoder())
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        return await client.get("/readyz")


async def test_readyz_with_real_dependencies() -> None:
    response = await _get_readyz(Settings())

    assert response.status_code == 200
    assert response.json()["checks"] == {"postgres": "ok", "redis": "ok"}


async def test_readyz_stays_ready_when_redis_is_unreachable() -> None:
    response = await _get_readyz(Settings(redis_url="redis://localhost:1/0"))

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"


async def test_pgvector_supports_iterative_index_scans() -> None:
    engine = create_engine(Settings())
    try:
        async with engine.connect() as connection:
            version = await connection.scalar(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
    finally:
        await engine.dispose()

    assert version is not None, "run `make migrate` first"
    assert tuple(int(part) for part in version.split(".")) >= (0, 8, 0)
