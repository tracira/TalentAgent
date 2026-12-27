"""Which requests get an access log line."""

import logging

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from app.core import middleware
from app.core.middleware import RequestContextMiddleware


async def answer(request: Request) -> PlainTextResponse:
    return PlainTextResponse("x", status_code=int(request.query_params.get("status", 200)))


async def logged(caplog: pytest.LogCaptureFixture, method: str, path: str, sample: float) -> bool:
    app = Starlette(routes=[Route("/x", answer, methods=["GET", "POST"])])
    app.add_middleware(RequestContextMiddleware, sample=sample)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.request"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            await client.request(method, path)
    return any(record.message == "request" for record in caplog.records)


async def test_only_successful_fast_reads_are_sampled_away(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await logged(caplog, "GET", "/x", sample=1.0)
    assert not await logged(caplog, "GET", "/x", sample=0.0)
    assert await logged(caplog, "GET", "/x?status=404", sample=0.0)
    assert await logged(caplog, "GET", "/x?status=503", sample=0.0)
    assert await logged(caplog, "POST", "/x", sample=0.0)
    monkeypatch.setattr(middleware, "SLOW_S", 0.0)  # every request now counts as slow
    assert await logged(caplog, "GET", "/x", sample=0.0)
