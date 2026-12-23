"""idf of each skill over the open jobs, cached in process for a few minutes.

It changes only when jobs change (once a day), and computing it per request would cost more
than the rest of the request.
"""

import asyncio
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.matching.rerank import Weights, idf_weights

_PER_SKILL = text(
    "SELECT skill_id, count(*) AS jobs FROM jobs, unnest(skill_ids) AS skill_id "
    "WHERE status = 'open' GROUP BY skill_id"
)
_OPEN_JOBS = text("SELECT count(*) FROM jobs WHERE status = 'open'")


async def load_weights(connection: AsyncConnection) -> Weights:
    total = await connection.scalar(_OPEN_JOBS)
    rows = await connection.execute(_PER_SKILL)
    return idf_weights(total or 0, {row.skill_id: row.jobs for row in rows})


class SkillStats:
    def __init__(self, ttl_s: float) -> None:
        self._ttl_s = ttl_s
        self._weights: Weights | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()

    async def weights(self, connection: AsyncConnection) -> Weights:
        current = self._weights
        if current is not None and time.monotonic() < self._expires:
            return current
        if current is not None and self._lock.locked():
            return current  # someone else is refreshing; slightly old is fine
        async with self._lock:
            if self._weights is None or time.monotonic() >= self._expires:
                self._weights = await load_weights(connection)
                self._expires = time.monotonic() + self._ttl_s
            return self._weights
