"""The match cache against a real Redis: freshness, races between reads and writes, stampedes,
and Redis going away."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.cache.client import create_redis
from app.cache.matches import MatchCache, bump_corpus_version
from app.core.config import Settings
from app.ingest.pipeline import ingest_jobs
from app.main import create_app
from app.matching.retrieval import recall
from app.matching.skills import Vocabulary
from tests.api import JOBS, auth, job_id, purge_cache, put_profile, settings_for
from tests.fakes import FakeEncoder
from tests.redis_proxy import RedisProxy

pytestmark = pytest.mark.integration

DESIGNER = "Product designer. Figma and Adobe Photoshop."


@pytest.fixture
async def proxy() -> AsyncIterator[RedisProxy]:
    proxy = RedisProxy(Settings().redis_url)
    await proxy.start()
    yield proxy
    await proxy.stop()


@pytest.fixture
def settings(test_database_url: str, proxy: RedisProxy) -> Settings:
    return settings_for(test_database_url).model_copy(update={"redis_url": proxy.url})


@pytest.fixture
async def app(settings: Settings, engine: AsyncEngine, proxy: RedisProxy) -> AsyncIterator[FastAPI]:
    encoder = FakeEncoder()
    await ingest_jobs(engine, JOBS, encoder, Vocabulary.load())
    app = create_app(settings, encoder=encoder)
    async with app.router.lifespan_context(app):
        yield app
    proxy.up()
    await purge_cache(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


class Reader:
    """Reads one candidate's matches: what the cache did, and the titles in order."""

    def __init__(self, client: AsyncClient, settings: Settings, candidate: str) -> None:
        self.client, self.settings, self.candidate = client, settings, candidate

    async def __call__(self, query: str = "", *, sub: str = "alice") -> tuple[str, list[str]]:
        response = await self.client.get(
            f"/v1/candidates/{self.candidate}/matches{query}", headers=auth(self.settings, sub)
        )
        if response.status_code != 200:
            return str(response.status_code), []
        return response.headers["x-cache"], [m["title"] for m in response.json()["matches"]]

    async def cached(self) -> tuple[str, list[str]]:
        """The first answer that used Redis, after it has come back."""
        for _ in range(5):
            status, titles = await self()
            if status != "bypass":
                break
        return status, titles


@pytest.fixture
async def read(client: AsyncClient, settings: Settings) -> Reader:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    return Reader(client, settings, candidate)


async def change_profile(read: Reader, engine: AsyncEngine) -> None:
    response = await read.client.put(
        f"/v1/candidates/{read.candidate}/profile",
        json={"profile_text": DESIGNER},
        headers=auth(read.settings),
    )
    assert response.status_code == 200, response.text


async def invalidator_bumps(settings: Settings) -> None:
    """Job changes do not invalidate at once: the cache-invalidator does, at most once per window.
    It is not part of these tests, so this stands in for it, reaching Redis directly."""
    direct = settings.model_copy(update={"redis_url": Settings().redis_url})
    assert await bump_corpus_version(direct)


async def close_backend_job(read: Reader, engine: AsyncEngine) -> None:
    response = await read.client.patch(
        f"/v1/jobs/{await job_id(engine, 'backend')}",
        json={"status": "closed"},
        headers=auth(read.settings, "ops", admin=True),
    )
    assert response.status_code == 200, response.text
    await invalidator_bumps(read.settings)


async def add_job(read: Reader, engine: AsyncEngine) -> None:
    response = await read.client.post(
        "/v1/jobs",
        json={
            "title": "Everything Engineer",
            "company": "Initech",
            "description": "Python, PostgreSQL, Docker and Kubernetes.",
        },
        headers=auth(read.settings, "ops", admin=True),
    )
    assert response.status_code == 201, response.text
    await invalidator_bumps(read.settings)


async def delete_profile(read: Reader, engine: AsyncEngine) -> None:
    response = await read.client.delete(
        f"/v1/candidates/{read.candidate}", headers=auth(read.settings)
    )
    assert response.status_code == 204, response.text


Write = Callable[[Reader, AsyncEngine], Awaitable[None]]
# Each write, and what must be true of the first answer after it.
WRITES: list[tuple[Write, Callable[[str, list[str]], bool]]] = [
    (change_profile, lambda status, titles: titles[0] == "Product Designer"),
    (close_backend_job, lambda status, titles: "Backend Engineer" not in titles),
    (add_job, lambda status, titles: "Everything Engineer" in titles),
    (delete_profile, lambda status, titles: status == "404"),
]
WRITE_IDS = ["profile changed", "job closed", "job added", "profile deleted"]


async def test_the_second_read_is_a_hit_with_the_same_answer(read: Reader) -> None:
    first, second = await read(), await read()

    assert (first[0], second[0]) == ("miss", "hit")
    assert first[1] == second[1]
    assert (await read("?limit=1"))[0] == "miss"  # another query, another entry
    assert (await read("?location=Berlin"))[0] == "miss"
    assert (await read("?location=berlin"))[0] == "hit"


async def test_a_hit_does_not_touch_the_database(read: Reader, app: FastAPI) -> None:
    first = await read()

    engine, app.state.engine = app.state.engine, None
    try:
        assert await read() == ("hit", first[1])
    finally:
        app.state.engine = engine


async def test_only_the_owner_is_answered_from_the_cache(read: Reader) -> None:
    await read()

    assert await read(sub="mallory") == ("404", [])
    assert (await read())[0] == "hit"


@pytest.mark.parametrize(("write", "is_fresh"), WRITES, ids=WRITE_IDS)
async def test_a_write_is_visible_on_the_next_read(
    read: Reader, engine: AsyncEngine, write: Write, is_fresh: Callable[[str, list[str]], bool]
) -> None:
    before = await read()
    assert before[1][0] == "Backend Engineer"  # so that each write below changes the answer
    assert (await read())[0] == "hit"

    await write(read, engine)

    status, titles = await read()
    assert status != "hit"
    assert is_fresh(status, titles), (status, titles)


class Gate:
    """Stands in for `recall`: the first call queries, then waits to be let go."""

    def __init__(self) -> None:
        self.queried, self.release = asyncio.Event(), asyncio.Event()
        self.calls = 0

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        first = self.calls == 1
        rows = await recall(*args, **kwargs)
        if first:
            self.queried.set()
            await self.release.wait()
        return rows


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Gate:
    gate = Gate()
    monkeypatch.setattr("app.api.candidates.recall", gate)
    return gate


@pytest.mark.parametrize(("write", "is_fresh"), WRITES, ids=WRITE_IDS)
async def test_a_read_that_overlaps_a_write_does_not_hide_it(
    read: Reader,
    engine: AsyncEngine,
    gate: Gate,
    write: Write,
    is_fresh: Callable[[str, list[str]], bool],
) -> None:
    slow = asyncio.create_task(read())
    await gate.queried.wait()  # it has seen the data as it was
    await write(read, engine)  # commits and bumps the version
    gate.release.set()
    await slow  # stores its old result, after the write

    status, titles = await read()
    assert is_fresh(status, titles), (status, titles)


async def test_a_stampede_computes_once(read: Reader, gate: Gate) -> None:
    readers = [asyncio.create_task(read()) for _ in range(8)]
    await gate.queried.wait()
    await asyncio.sleep(0.4)  # longer than the wait for another process's lock
    gate.release.set()

    results = await asyncio.gather(*readers)

    assert gate.calls == 1
    assert len({tuple(titles) for _, titles in results}) == 1


@pytest.fixture
async def two_processes() -> AsyncIterator[tuple[MatchCache, MatchCache]]:
    """Two caches on one Redis, as two server processes would be."""
    settings = settings_for("unused")
    redis = create_redis(settings)
    first, second = (
        MatchCache(redis, ranker="r", prefix=settings.cache_prefix, ttl_s=60) for _ in range(2)
    )
    yield first, second
    await purge_cache(settings)
    await redis.aclose()


class Computation:
    def __init__(self, body: bytes = b"{}", *, fail: bool = False) -> None:
        self.body, self.fail, self.calls = body, fail, 0
        self.started, self.release = asyncio.Event(), asyncio.Event()

    async def __call__(self) -> bytes:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        if self.fail:
            raise LookupError("database went away")
        return self.body


@pytest.mark.parametrize("holder", ["finishes", "fails", "is too slow"])
async def test_another_process_waits_for_the_lock_holder(
    two_processes: tuple[MatchCache, MatchCache], holder: str
) -> None:
    first, second = two_processes
    candidate = uuid4()
    theirs = Computation(b'"theirs"', fail=holder == "fails")
    ours = Computation(b'"ours"')
    ours.release.set()

    leading = asyncio.create_task(first.get(candidate, "alice", "p", theirs))
    await theirs.started.wait()
    following = asyncio.create_task(second.get(candidate, "alice", "p", ours))
    await asyncio.sleep(0.05)
    if holder != "is too slow":
        theirs.release.set()
    result = await asyncio.wait_for(following, timeout=2)
    theirs.release.set()

    if holder == "finishes":
        assert (result.status, result.body, ours.calls) == ("hit", b'"theirs"', 0)
    else:
        assert (result.status, result.body, ours.calls) == ("miss", b'"ours"', 1)
    if holder == "fails":
        with pytest.raises(LookupError):
            await leading
    else:
        await leading


async def test_entries_expire_and_a_damaged_one_is_recomputed(
    read: Reader, settings: Settings
) -> None:
    first = await read()
    redis = create_redis(settings)
    try:
        [key] = [k async for k in redis.scan_iter(match=f"{settings.cache_prefix}:match:*")]
        assert 250_000 < await redis.pttl(key) <= 330_000  # 300 s with 10% jitter
        await redis.set(key, b"not an entry", keepttl=True)
    finally:
        await redis.aclose()

    assert await read() == ("miss", first[1])


async def test_without_redis_reads_and_writes_still_work(
    read: Reader, engine: AsyncEngine, proxy: RedisProxy
) -> None:
    _, titles = await read()
    proxy.down()

    assert await read() == ("bypass", titles)
    await change_profile(read, engine)
    assert (await read())[1][0] == "Product Designer"
    ready = await read.client.get("/readyz")
    assert (ready.status_code, ready.json()["status"]) == (200, "degraded")


async def test_a_stuck_redis_is_left_alone_once_the_breaker_opens(
    read: Reader, app: FastAPI, proxy: RedisProxy
) -> None:
    _, titles = await read()
    proxy.hang()
    breaker = app.state.match_cache.breaker
    breaker.reset_s = 60

    for _ in range(breaker.failures):
        assert await read() == ("bypass", titles)
    assert breaker.is_open

    sent = proxy.bytes_from_clients
    assert await read() == ("bypass", titles)
    assert proxy.bytes_from_clients == sent  # not even asked

    proxy.up()
    breaker.reset_s = 0
    breaker.failure()  # moves the next probe to now
    assert await read.cached() == ("hit", titles)
    assert not breaker.is_open


async def test_a_job_write_alone_leaves_the_cache_as_it_is(
    read: Reader, engine: AsyncEngine
) -> None:
    # Were every job write to empty the cache, one a second would leave hardly any hits.
    before = await read()
    response = await read.client.patch(
        f"/v1/jobs/{await job_id(engine, 'backend')}",
        json={"status": "closed"},
        headers=auth(read.settings, "ops", admin=True),
    )
    assert response.status_code == 200, response.text

    assert await read() == ("hit", before[1])


# Only the writes the API invalidates itself; job changes wait for the invalidator.
@pytest.mark.parametrize(
    ("write", "is_fresh"),
    [WRITES[0], WRITES[3]],
    ids=[WRITE_IDS[0], WRITE_IDS[3]],
)
async def test_a_write_made_while_redis_was_away_is_not_hidden_when_it_returns(
    read: Reader,
    engine: AsyncEngine,
    app: FastAPI,
    proxy: RedisProxy,
    write: Write,
    is_fresh: Callable[[str, list[str]], bool],
) -> None:
    app.state.match_cache.breaker.reset_s = 0
    await read()
    assert (await read())[0] == "hit"  # an entry that the outage will leave in Redis
    proxy.down()

    await write(read, engine)
    proxy.up()

    status, titles = await read.cached()
    assert status != "bypass"
    assert is_fresh(status, titles), (status, titles)


async def test_cache_can_be_turned_off(
    settings: Settings, engine: AsyncEngine, proxy: RedisProxy
) -> None:
    encoder = FakeEncoder()
    await ingest_jobs(engine, JOBS, encoder, Vocabulary.load())
    off = settings.model_copy(update={"cache_enabled": False})
    app = create_app(off, encoder=encoder)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        candidate = str(uuid4())
        await put_profile(client, off, candidate)
        read = Reader(client, off, candidate)
        assert [(await read())[0] for _ in range(2)] == ["bypass", "bypass"]
    await purge_cache(off)


async def test_metrics_count_hits_and_misses(read: Reader) -> None:
    await read()
    await read()

    body = (await read.client.get("/metrics")).text

    for result in ("hit", "miss"):
        assert f'cache_requests_total{{result="{result}"}}' in body
    assert 'match_stage_duration_seconds_count{stage="cache_lookup"}' in body


async def test_scripts_can_invalidate_and_say_when_they_cannot() -> None:
    settings = settings_for("unused")
    assert await bump_corpus_version(settings)
    assert await bump_corpus_version(settings)

    redis = create_redis(settings)
    try:
        assert await redis.get(f"{settings.cache_prefix}:ver:corpus") == b"2"
    finally:
        await redis.aclose()
        await purge_cache(settings)

    dead = settings.model_copy(update={"redis_url": "redis://127.0.0.1:1/0"})
    assert not await bump_corpus_version(dead)


# --- serving stale after a job change -------------------------------------------------


class Stale:
    """A cache that serves stale for 60 s, on a clock the test moves."""

    def __init__(self, cache: MatchCache, settings: Settings, redis: Any) -> None:
        self.cache, self.settings, self.redis, self.now = cache, settings, redis, 1000.0

    async def read(self, candidate: UUID, compute: "Computation") -> tuple[str, bytes]:
        result = await self.cache.get(candidate, "alice", "p", compute)
        return result.status, result.body

    async def jobs_change(self) -> None:
        assert await bump_corpus_version(self.settings)


@pytest.fixture
async def stale() -> AsyncIterator[Stale]:
    settings = settings_for("unused")
    redis = create_redis(settings)
    cache = MatchCache(
        redis,
        ranker="r",
        prefix=settings.cache_prefix,
        ttl_s=300,
        stale_s=60,
        refresh_slots=1,
        clock=lambda: state.now,
    )
    state = Stale(cache, settings, redis)
    yield state
    await cache.drain()
    await purge_cache(settings)
    await redis.aclose()


def ready(body: bytes, *, fail: bool = False) -> Computation:
    computation = Computation(body, fail=fail)
    computation.release.set()
    return computation


async def test_a_stale_entry_is_served_while_it_is_computed_again(stale: Stale) -> None:
    candidate = uuid4()
    await stale.read(candidate, ready(b"old"))
    await stale.jobs_change()
    new = Computation(b"new")

    # Several readers at once: all answered before the computation ends, which runs once.
    answers = [await stale.read(candidate, new) for _ in range(3)]
    assert answers == [("stale", b"old")] * 3
    new.release.set()
    await stale.cache.drain()

    assert await stale.read(candidate, new) == ("hit", b"new")
    assert new.calls == 1


async def test_an_entry_too_old_to_serve_stale_is_computed_first(stale: Stale) -> None:
    candidate = uuid4()
    await stale.read(candidate, ready(b"old"))
    stale.now += 60
    assert await stale.read(candidate, ready(b"unused")) == ("hit", b"old")  # nothing changed

    await stale.jobs_change()

    assert await stale.read(candidate, ready(b"new")) == ("miss", b"new")


async def test_a_candidate_change_is_never_served_stale(stale: Stale) -> None:
    candidate = uuid4()
    await stale.read(candidate, ready(b"old"))

    await stale.cache.invalidate_candidate(candidate)

    assert await stale.read(candidate, ready(b"new")) == ("miss", b"new")


async def test_only_a_few_entries_are_refreshed_at_once(stale: Stale) -> None:
    first, second = uuid4(), uuid4()
    for candidate in (first, second):
        await stale.read(candidate, ready(b"old"))
    await stale.jobs_change()
    slow, waiting = Computation(b"new"), ready(b"new")

    assert await stale.read(first, slow) == ("stale", b"old")
    await slow.started.wait()
    assert await stale.read(second, waiting) == ("stale", b"old")  # the one slot is taken
    slow.release.set()
    await stale.cache.drain()
    assert waiting.calls == 0

    assert await stale.read(second, waiting) == ("stale", b"old")
    await stale.cache.drain()
    assert await stale.read(second, waiting) == ("hit", b"new")


async def test_a_refresh_that_fails_is_tried_again(stale: Stale) -> None:
    candidate = uuid4()
    await stale.read(candidate, ready(b"old"))
    await stale.jobs_change()

    assert await stale.read(candidate, ready(b"", fail=True)) == ("stale", b"old")
    await stale.cache.drain()
    assert await stale.read(candidate, ready(b"new")) == ("stale", b"old")
    await stale.cache.drain()

    assert await stale.read(candidate, ready(b"unused")) == ("hit", b"new")


async def test_a_refresh_leaves_an_entry_another_process_is_computing(stale: Stale) -> None:
    candidate = uuid4()
    await stale.read(candidate, ready(b"old"))
    [key] = [k async for k in stale.redis.scan_iter(match=f"{stale.settings.cache_prefix}:match:*")]
    await stale.jobs_change()
    await stale.redis.set(f"{key.decode()}:1:lock", "theirs", px=2000)
    ours = ready(b"new")

    assert await stale.read(candidate, ours) == ("stale", b"old")
    await stale.cache.drain()

    assert ours.calls == 0


async def test_a_job_closed_is_gone_one_read_later(
    settings: Settings, engine: AsyncEngine, proxy: RedisProxy
) -> None:
    encoder = FakeEncoder()
    await ingest_jobs(engine, JOBS, encoder, Vocabulary.load())
    lenient = settings.model_copy(update={"cache_stale_s": 60.0})
    app = create_app(lenient, encoder=encoder)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        candidate = str(uuid4())
        await put_profile(client, lenient, candidate)
        read = Reader(client, lenient, candidate)
        before = (await read())[1]

        await close_backend_job(read, engine)

        assert await read() == ("stale", before)
        await app.state.match_cache.drain()
        status, titles = await read()
        assert (status, "Backend Engineer" in titles) == ("hit", False)
        assert 'cache_requests_total{result="stale"}' in (await client.get("/metrics")).text
    await purge_cache(lenient)
