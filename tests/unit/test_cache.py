"""The cache's parts that need no Redis."""

import asyncio
from uuid import UUID

import pytest

from app.cache.breaker import CircuitBreaker
from app.cache.keys import match_key, params_hash, ranker_version
from app.cache.singleflight import SingleFlight

CANDIDATE = UUID("11111111-2222-4333-8444-555555555555")


def test_queries_that_give_the_same_results_share_an_entry() -> None:
    assert params_hash(10, None, "Berlin") == params_hash(10, None, "berlin")
    assert (
        len({params_hash(*p) for p in [(10, None, None), (20, None, None), (10, False, None)]}) == 3
    )


def test_a_different_ranking_or_version_is_a_different_key() -> None:
    old, new = ranker_version("m@1", "v1", 0.97), ranker_version("m@1", "v1", 0.9)
    keys = {
        match_key("ta", old, CANDIDATE, 1, 1, "p"),
        match_key("ta", new, CANDIDATE, 1, 1, "p"),
        match_key("ta", old, CANDIDATE, 2, 1, "p"),
        match_key("ta", old, CANDIDATE, 1, 2, "p"),
    }

    assert old != new
    assert len(keys) == 4


def test_the_breaker_opens_probes_and_closes() -> None:
    now = [0.0]
    breaker = CircuitBreaker(failures=3, reset_s=5, clock=lambda: now[0])

    for _ in range(2):
        breaker.failure()
    assert breaker.allow()
    breaker.failure()
    assert not breaker.allow()

    now[0] = 5.0
    assert breaker.allow()  # one caller tries again
    assert not breaker.allow()  # the others do not pile on meanwhile
    breaker.failure()
    now[0] = 9.0
    assert not breaker.allow()

    now[0] = 10.0
    assert breaker.allow()
    breaker.success()
    assert not breaker.is_open
    assert breaker.allow()


async def test_concurrent_calls_for_one_key_run_once() -> None:
    flight: SingleFlight[int] = SingleFlight()
    release, runs = asyncio.Event(), []

    async def work() -> int:
        runs.append(1)
        await release.wait()
        return len(runs)

    callers = [asyncio.create_task(flight.run("a", work)) for _ in range(5)]
    other = asyncio.create_task(flight.run("b", work))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    callers[0].cancel()  # a client that disconnects
    release.set()

    assert await asyncio.gather(*callers[1:]) == [2] * 4  # nobody else was cancelled
    await other
    assert len(runs) == 2
    assert await flight.run("a", work) == 3  # finished work is not remembered


async def test_a_failure_reaches_every_waiter_and_is_not_kept() -> None:
    flight: SingleFlight[str] = SingleFlight()

    async def fail() -> str:
        await asyncio.sleep(0)
        raise LookupError("no")

    async def succeed() -> str:
        return "yes"

    results = await asyncio.gather(
        flight.run("a", fail), flight.run("a", fail), return_exceptions=True
    )

    assert [type(r) for r in results] == [LookupError, LookupError]
    assert await flight.run("a", succeed) == "yes"
    with pytest.raises(LookupError):
        await flight.run("a", fail)
