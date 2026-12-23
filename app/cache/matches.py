"""Read-through cache for match results (docs/adr/0004).

    read:   read both versions -> GET the key they name -> on a miss, compute and store
    write:  commit to Postgres, then bump the version

The versions are read *before* the database. A read that overlaps a write may store the old
result, but under the old version's key, which nobody asks for again. This relies on reads
and writes going to the same Postgres server; a read replica would break it.

Redis is only a cache: every failure here ends in computing from Postgres.
"""

import asyncio
import logging
import random
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID, uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.cache import keys
from app.cache.breaker import CircuitBreaker
from app.cache.client import create_redis
from app.cache.singleflight import SingleFlight
from app.core.config import Settings
from app.core.metrics import count_cache, stage

logger = logging.getLogger("app.cache")

REDIS_ERRORS = (RedisError, OSError)  # OSError includes TimeoutError
LOCK_MS = 2_000  # longer than any healthy computation; frees the lock if its holder dies
WAIT_MS = 200  # how long to wait for another process's result before computing it here
POLL_S = 0.01
TTL_JITTER = 0.1  # spreads expiry, so entries written together do not all miss together
# Delete the lock only if it is still ours; it may have expired and been taken by another.
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end"

Compute = Callable[[], Coroutine[Any, Any, bytes]]


@dataclass(frozen=True)
class Result:
    body: bytes  # the response JSON
    status: Literal["hit", "miss", "bypass"]


def _body_for(value: bytes | str | None, owner: str) -> bytes | None:
    """An entry is "<owner>\\0<body>". Only the owner is ever answered from it."""
    if not isinstance(value, bytes):  # None; the client does not decode responses
        return None
    stored_owner, separator, body = value.partition(b"\0")
    return body if separator and stored_owner == owner.encode() else None


class MatchCache:
    def __init__(
        self,
        redis: Redis,
        *,
        ranker: str,
        prefix: str,
        ttl_s: float,
        enabled: bool = True,
        breaker: CircuitBreaker | None = None,
        wait_ms: int = WAIT_MS,
    ) -> None:
        self._redis = redis
        self._ranker = ranker
        self._prefix = prefix
        self._ttl_s = ttl_s
        self._enabled = enabled
        self._wait_s = wait_ms / 1000
        self.breaker = breaker or CircuitBreaker()
        self._flight: SingleFlight[Result] = SingleFlight()
        self._pending: set[str] = set()  # version bumps that failed, to retry before reading

    async def get(self, candidate_id: UUID, owner: str, params: str, compute: Compute) -> Result:
        """The cached response for this candidate and query, or `compute()`.

        `compute` must raise if `owner` may not see the candidate.
        """
        if not self._enabled:
            return Result(await compute(), "bypass")

        key, cached = None, None
        with stage("cache_lookup"):
            if self.breaker.allow():
                try:
                    key = await self._current_key(candidate_id, params)
                    cached = _body_for(await self._redis.get(key), owner)
                    self.breaker.success()
                except REDIS_ERRORS as error:
                    key = None
                    self._failed(error)
        if key is None:
            count_cache("error")
            # Not shared between callers: without versions, a computation that started
            # before a write could be handed to a request that arrived after it.
            return Result(await compute(), "bypass")

        if cached is not None:
            count_cache("hit")
            return Result(cached, "hit")
        result = await self._flight.run((key, owner), lambda: self._fill(key, owner, compute))
        count_cache(result.status)
        return result

    async def invalidate_candidate(self, candidate_id: UUID) -> None:
        """Call after the change is committed."""
        await self._bump(keys.candidate_version_key(self._prefix, candidate_id))

    async def invalidate_corpus(self) -> None:
        """Call after a job change is committed."""
        await self._bump(keys.corpus_version_key(self._prefix))

    async def _current_key(self, candidate_id: UUID, params: str) -> str:
        for pending in list(self._pending):
            await self._redis.incr(pending)
            self._pending.discard(pending)
        candidate, corpus = await self._redis.mget(
            keys.candidate_version_key(self._prefix, candidate_id),
            keys.corpus_version_key(self._prefix),
        )
        return keys.match_key(
            self._prefix, self._ranker, candidate_id, int(candidate or 0), int(corpus or 0), params
        )

    async def _bump(self, key: str) -> None:
        # Tried even while the breaker is open: a lost bump serves stale results.
        try:
            await self._redis.incr(key)
        except REDIS_ERRORS as error:
            self._pending.add(key)
            self._failed(error)

    async def _fill(self, key: str, owner: str, compute: Compute) -> Result:
        """Compute and store. A lock lets other processes wait instead of computing too."""
        lock, token, locked = f"{key}:lock", uuid4().hex, False
        try:
            locked = bool(await self._redis.set(lock, token, nx=True, px=LOCK_MS))
            if not locked and (body := await self._await_other(key, lock, owner)) is not None:
                return Result(body, "hit")
        except REDIS_ERRORS as error:
            self._failed(error)

        try:
            body = await compute()
            await self._store(key, owner, body)
            return Result(body, "miss")
        finally:
            if locked:
                await self._release(lock, token)

    async def _await_other(self, key: str, lock: str, owner: str) -> bytes | None:
        deadline = time.monotonic() + self._wait_s
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_S)
            value, holder = await self._redis.mget(key, lock)
            if (body := _body_for(value, owner)) is not None:
                return body
            if holder is None:  # it gave up without storing anything
                break
        return None

    async def _store(self, key: str, owner: str, body: bytes) -> None:
        jitter = random.uniform(1 - TTL_JITTER, 1 + TTL_JITTER)  # noqa: S311 - not a secret
        try:
            await self._redis.set(
                key, owner.encode() + b"\0" + body, px=max(1, int(self._ttl_s * 1000 * jitter))
            )
        except REDIS_ERRORS as error:
            self._failed(error)

    async def _release(self, lock: str, token: str) -> None:
        try:
            await self._redis.eval(_RELEASE, 1, lock, token)
        except REDIS_ERRORS as error:
            self._failed(error)  # the lock expires by itself

    def _failed(self, error: Exception) -> None:
        self.breaker.failure()
        logger.warning("redis unavailable", extra={"error": type(error).__name__})


async def bump_corpus_version(settings: Settings) -> bool:
    """For scripts that change jobs outside the API. False if Redis could not be reached."""
    redis = create_redis(settings)
    try:
        await redis.incr(keys.corpus_version_key(settings.cache_prefix))
    except REDIS_ERRORS as error:
        logger.warning(
            "could not invalidate cached matches; they last until they expire",
            extra={"error": type(error).__name__},
        )
        return False
    finally:
        await redis.aclose()
    return True
