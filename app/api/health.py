import asyncio
import logging
from collections.abc import Awaitable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

router = APIRouter(tags=["health"])
logger = logging.getLogger("app.health")


async def ping_postgres(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def ping_redis(redis: Redis) -> None:
    await redis.ping()


async def _check(dependency: str, probe: Awaitable[None], timeout_s: float) -> bool:
    try:
        async with asyncio.timeout(timeout_s):
            await probe
    except Exception:
        logger.warning("dependency check failed", extra={"dependency": dependency}, exc_info=True)
        return False
    return True


@router.get("/livez")
async def livez() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    state = request.app.state
    timeout_s: float = state.settings.readiness_timeout_s
    postgres_ok, redis_ok = await asyncio.gather(
        _check("postgres", ping_postgres(state.engine), timeout_s),
        _check("redis", ping_redis(state.redis), timeout_s),
    )

    # Redis is a cache and the read path fails open, so losing it must not take
    # every instance out of rotation. Only Postgres makes the service unready.
    if not postgres_ok:
        status = "unavailable"
    elif not redis_ok:
        status = "degraded"
    else:
        status = "ok"

    return JSONResponse(
        status_code=200 if postgres_ok else 503,
        content={
            "status": status,
            "checks": {
                "postgres": "ok" if postgres_ok else "error",
                "redis": "ok" if redis_ok else "error",
            },
        },
    )
