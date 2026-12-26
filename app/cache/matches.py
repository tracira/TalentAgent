"""Read-through cache for match results (docs/adr/0004).

    read:   read both versions and the entry -> on a miss, compute and store
    write:  commit to Postgres, then bump the version

A candidate's version is part of the key, so a change to one's own profile is never answered
from the cache. The corpus version (jobs) is stored in the entry. A job change makes every
entry stale at once, and computing them all again together is more than the server can do, so
for `stale_s` after it was computed a stale entry is still served while one computation
replaces it behind the response (docs/adr/0009).

The versions are read *before* the database. A read that overlaps a write may store the old
result, but labelled with the old version. This relies on reads and writes going to the same
Postgres server; a read replica would break it.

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
REFRESH_SLOTS = 2  # stale entries one process recomputes at once, leaving the pool to requests
# The two versions and the entry, in one round trip: a hit costs no more than that.
# The key is built inside the script, which is fine on one Redis but not on a Redis Cluster.
_LOOKUP = """
local candidate = redis.call('get', KEYS[1]) or '0'
local corpus = redis.call('get', KEYS[2]) or '0'
local key = ARGV[1] .. candidate .. ARGV[2]
return {key, corpus, redis.call('get', key)}
"""
# Delete the lock only if it is still ours; it may have expired and been taken by another.
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end"

Compute = Callable[[], Coroutine[Any, Any, bytes]]


@dataclass(frozen=True)
class Result:
    body: bytes  # the response JSON
    status: Literal["hit", "stale", "miss", "bypass"]


@dataclass(frozen=True)
class Entry:
    corpus: bytes  # the corpus version the body was computed from
    computed_at: float  # when that computation started, before it read the database
    body: bytes


def _entry_for(value: bytes | str | None, owner: str) -> Entry | None:
    """An entry is "<owner>\\0<corpus>\\0<computed at>\\0<body>". Only the owner is ever
    answered from it."""
    if not isinstance(value, bytes):  # None; the client does not decode responses
        return None
    parts = value.split(b"\0", 3)
    if len(parts) != 4 or parts[0] != owner.encode():
        return None
    try:
        return Entry(parts[1], float(parts[2]), parts[3])
    except ValueError:
        return None


class MatchCache:
    def __init__(
        self,
        redis: Redis,
        *,
        ranker: str,
        prefix: str,
        ttl_s: float,
        stale_s: float = 0.0,
        enabled: bool = True,
        breaker: CircuitBreaker | None = None,
        wait_ms: int = WAIT_MS,
        refresh_slots: int = REFRESH_SLOTS,
        clock: Callable[[], float] = time.time,  # wall clock: entries outlive a process
    ) -> None:
        self._redis = redis
        self._lookup = redis.register_script(_LOOKUP)
        self._ranker = ranker
        self._prefix = prefix
        self._ttl_s = ttl_s
        self._stale_s = stale_s
        self._refresh_slots = refresh_slots
        self._clock = clock
        self._refreshing: dict[tuple[str, bytes, str], asyncio.Task[None]] = {}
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

        key, corpus, cached = None, b"", None
        with stage("cache_lookup"):
            if self.breaker.allow():
                try:
                    key, corpus, value = await self._read(candidate_id, params)
                    cached = _entry_for(value, owner)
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
            if cached.corpus == corpus:
                count_cache("hit")
                return Result(cached.body, "hit")
            if self._clock() - cached.computed_at < self._stale_s:
                self._refresh(key, corpus, owner, compute)
                count_cache("stale")
                return Result(cached.body, "stale")
        result = await self._flight.run(
            (key, corpus, owner), lambda: self._fill(key, corpus, owner, compute)
        )
        count_cache(result.status)
        return result

    async def drain(self) -> None:
        """Wait for the refreshes under way; call before the database and Redis are closed."""
        await asyncio.gather(*self._refreshing.values())

    async def invalidate_candidate(self, candidate_id: UUID) -> None:
        """Call after the change is committed."""
        await self._bump(keys.candidate_version_key(self._prefix, candidate_id))

    async def _read(self, candidate_id: UUID, params: str) -> tuple[str, bytes, bytes | None]:
        """The key to read, the current corpus version, and what is stored."""
        for pending in list(self._pending):
            await self._redis.incr(pending)
            self._pending.discard(pending)
        head, tail = keys.match_key_ends(self._prefix, self._ranker, candidate_id, params)
        key, corpus, value = await self._lookup(
            keys=[
                keys.candidate_version_key(self._prefix, candidate_id),
                keys.corpus_version_key(self._prefix),
            ],
            args=[head, tail],
        )
        return key.decode(), corpus, value

    async def _bump(self, key: str) -> None:
        # Tried even while the breaker is open: a lost bump serves stale results.
        try:
            await self._redis.incr(key)
        except REDIS_ERRORS as error:
            self._pending.add(key)
            self._failed(error)

    async def _fill(self, key: str, corpus: bytes, owner: str, compute: Compute) -> Result:
        """Compute and store. A lock lets other processes wait instead of computing too."""
        lock, token, locked = f"{key}:{corpus.decode()}:lock", uuid4().hex, False
        try:
            locked = bool(await self._redis.set(lock, token, nx=True, px=LOCK_MS))
            if not locked and (
                (body := await self._await_other(key, lock, corpus, owner)) is not None
            ):
                return Result(body, "hit")
        except REDIS_ERRORS as error:
            self._failed(error)

        try:
            return Result(await self._compute_and_store(key, corpus, owner, compute), "miss")
        finally:
            if locked:
                await self._release(lock, token)

    def _refresh(self, key: str, corpus: bytes, owner: str, compute: Compute) -> None:
        """Replace a stale entry behind the answer that used it, a few at a time."""
        wanted = (key, corpus, owner)
        if wanted in self._refreshing or len(self._refreshing) >= self._refresh_slots:
            return  # being done, or enough are: a later read of this entry asks again
        task = asyncio.create_task(self._recompute(key, corpus, owner, compute))
        self._refreshing[wanted] = task
        task.add_done_callback(lambda _: self._refreshing.pop(wanted, None))

    async def _recompute(self, key: str, corpus: bytes, owner: str, compute: Compute) -> None:
        lock, token = f"{key}:{corpus.decode()}:lock", uuid4().hex
        try:
            if not await self._redis.set(lock, token, nx=True, px=LOCK_MS):
                return  # another process is on it
        except REDIS_ERRORS as error:
            self._failed(error)
            return
        try:
            await self._compute_and_store(key, corpus, owner, compute)
        except Exception as error:  # nobody is waiting for this answer
            logger.warning("cache refresh failed", extra={"error": type(error).__name__})
        finally:
            await self._release(lock, token)

    async def _compute_and_store(
        self, key: str, corpus: bytes, owner: str, compute: Compute
    ) -> bytes:
        started = self._clock()
        body = await compute()
        await self._store(key, Entry(corpus, started, body), owner)
        return body

    async def _await_other(self, key: str, lock: str, corpus: bytes, owner: str) -> bytes | None:
        deadline = time.monotonic() + self._wait_s
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_S)
            value, holder = await self._redis.mget(key, lock)
            if (entry := _entry_for(value, owner)) is not None and entry.corpus == corpus:
                return entry.body
            if holder is None:  # it gave up without storing anything
                break
        return None

    async def _store(self, key: str, entry: Entry, owner: str) -> None:
        jitter = random.uniform(1 - TTL_JITTER, 1 + TTL_JITTER)  # noqa: S311 - not a secret
        value = b"\0".join(
            (owner.encode(), entry.corpus, f"{entry.computed_at:.3f}".encode(), entry.body)
        )
        try:
            await self._redis.set(key, value, px=max(1, int(self._ttl_s * 1000 * jitter)))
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
