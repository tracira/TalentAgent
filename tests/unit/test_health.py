from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.api import health
from app.core.config import Settings
from app.main import create_app


async def _up(_: object) -> None:
    return None


async def _down(_: object) -> None:
    raise ConnectionError("dependency is down")


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    # ASGITransport does not run the lifespan, so no real connections are opened.
    app = create_app(Settings(environment="ci", jwt_secret=SecretStr("x" * 32)))
    app.state.engine = app.state.redis = None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_livez(client: AsyncClient) -> None:
    response = await client.get("/livez")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("postgres", "redis", "status_code", "status"),
    [
        (_up, _up, 200, "ok"),
        (_up, _down, 200, "degraded"),
        (_down, _up, 503, "unavailable"),
    ],
)
async def test_readyz_depends_on_postgres_only(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    postgres: object,
    redis: object,
    status_code: int,
    status: str,
) -> None:
    monkeypatch.setattr(health, "ping_postgres", postgres)
    monkeypatch.setattr(health, "ping_redis", redis)

    response = await client.get("/readyz")

    assert response.status_code == status_code
    assert response.json()["status"] == status


async def test_valid_request_id_is_echoed(client: AsyncClient) -> None:
    response = await client.get("/livez", headers={"x-request-id": "abc-123"})

    assert response.headers["x-request-id"] == "abc-123"


async def test_unsafe_request_id_is_replaced(client: AsyncClient) -> None:
    response = await client.get("/livez", headers={"x-request-id": "bad id\t{}"})

    assert response.headers["x-request-id"] != "bad id\t{}"
    assert len(response.headers["x-request-id"]) == 32
