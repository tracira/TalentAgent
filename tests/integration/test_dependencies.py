"""Needs the real services: `make up` locally, service containers in CI."""

import asyncio
import time

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from app.db.session import create_engine
from app.main import create_app
from tests.fakes import FakeEncoder
from tests.redis_proxy import RedisProxy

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


async def test_a_database_that_stops_answering_does_not_hang_the_caller(
    test_database_url: str,
) -> None:
    # The server's statement_timeout cannot help here: the server is what stopped.
    proxy = RedisProxy(test_database_url)
    await proxy.start()
    url = make_url(test_database_url).set(host="127.0.0.1", port=proxy.port)
    engine = create_engine(Settings(database_url=url.render_as_string(hide_password=False)))

    async def query() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    try:
        await query()  # leaves a connection in the pool
        proxy.hang()
        for _ in range(2):  # the pooled connection, then a new one
            started = time.monotonic()
            with pytest.raises((TimeoutError, DBAPIError)):
                async with asyncio.timeout(15):  # so that a hang fails instead of hanging
                    await query()
            assert time.monotonic() - started < 8
    finally:
        await proxy.stop()
        await engine.dispose()
