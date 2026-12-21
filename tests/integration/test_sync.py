"""Daily job-board sync against a real database, with a fake encoder and fake feeds."""

from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.ingest.ats import FeedError, SourceSpec
from app.ingest.clean import RawJob
from app.ingest.pipeline import ingest_jobs
from app.ingest.sync import SourceResult, reconcile, sync_sources
from app.matching.skills import Vocabulary
from tests.fakes import FakeEncoder, make_jobs

pytestmark = pytest.mark.integration

VOCAB = Vocabulary.load()
ACME = SourceSpec("greenhouse", "acme", "Acme")
GLOBEX = SourceSpec("lever", "globex", "Globex")


def posting(spec: SourceSpec, number: int, *, note: str = "") -> RawJob:
    return RawJob(
        external_id=f"{spec.source}:{number}",
        title=f"Platform Engineer {number}",
        company=spec.company,
        location="Remote",
        description=(
            f"Posting {number}. We are looking for an engineer with Python, PostgreSQL and Docker "
            "experience to join our team. You will design and run services that are used by "
            "customers every day, and you will work with the rest of the team to improve them. "
            f"{note}"
        ),
        remote=True,
        url=f"https://jobs.example.com/{spec.board}/{number}",
    )


class Feeds:
    """Hands out what a test says each board currently lists; FeedError simulates an outage."""

    def __init__(self) -> None:
        self.current: dict[str, Sequence[RawJob] | FeedError] = {}

    async def __call__(self, spec: SourceSpec) -> list[RawJob]:
        answer = self.current[spec.source]
        if isinstance(answer, FeedError):
            raise answer
        return list(answer)


async def no_sleep(seconds: float) -> None:
    return None


async def sync(
    engine: AsyncEngine,
    feeds: Feeds,
    encoder: FakeEncoder,
    specs: Sequence[SourceSpec] = (ACME,),
    **options: Any,
) -> dict[str, SourceResult]:
    results = await sync_sources(
        engine, specs, feeds, encoder, VOCAB, pause=0, sleep=no_sleep, **options
    )
    return {result.source: result for result in results}


async def rows(engine: AsyncEngine, source: str = "greenhouse:acme") -> dict[str, Any]:
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT external_id, status, closed_at, source, url FROM jobs "
                "WHERE source = :source ORDER BY external_id"
            ),
            {"source": source},
        )
        return {row.external_id: row for row in result}


async def test_first_sync_stores_jobs_with_source_and_link(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(3)]

    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert (result.fetched, result.kept, result.inserted, result.closed) == (3, 3, 3, 0)
    stored = await rows(engine)
    assert len(stored) == 3
    first = stored["greenhouse:acme:0"]
    assert (first.status, first.closed_at, first.source) == ("open", None, "greenhouse:acme")
    assert first.url == "https://jobs.example.com/acme/0"


async def test_second_sync_changes_nothing_and_embeds_nothing(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(3)]
    await sync(engine, feeds, encoder)
    seen_before = encoder.texts_seen

    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert (result.inserted, result.updated, result.unchanged) == (0, 0, 3)
    assert (result.closed, result.reopened, result.embedded) == (0, 0, 0)
    assert encoder.texts_seen == seen_before
    assert result.ok


async def test_a_job_that_leaves_the_feed_is_closed_and_comes_back_without_re_embedding(
    engine: AsyncEngine,
) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(3)]
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = [posting(ACME, 0), posting(ACME, 1)]
    gone = (await sync(engine, feeds, encoder))["greenhouse:acme"]
    stored = await rows(engine)

    assert gone.closed == 1
    assert stored["greenhouse:acme:2"].status == "closed"
    assert stored["greenhouse:acme:2"].closed_at is not None
    assert stored["greenhouse:acme:0"].status == "open"

    seen_before = encoder.texts_seen
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(3)]
    back = (await sync(engine, feeds, encoder))["greenhouse:acme"]
    stored = await rows(engine)

    assert back.reopened == 1 and back.closed == 0
    assert (stored["greenhouse:acme:2"].status, stored["greenhouse:acme:2"].closed_at) == (
        "open",
        None,
    )
    assert encoder.texts_seen == seen_before


async def test_a_changed_posting_is_updated_and_embedded_again(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, 0), posting(ACME, 1)]
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = [posting(ACME, 0, note="Now with Kafka."), posting(ACME, 1)]
    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert (result.updated, result.unchanged, result.embedded) == (1, 1, 1)


async def test_a_job_that_stops_passing_cleaning_counts_as_gone(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, 0), posting(ACME, 1)]
    await sync(engine, feeds, encoder)

    stub = RawJob("greenhouse:acme:1", "Platform Engineer 1", "Acme", "", "See website.", False)
    feeds.current["greenhouse:acme"] = [posting(ACME, 0), stub]
    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert result.rejected == {"too_short": 1}
    assert result.closed == 1
    assert (await rows(engine))["greenhouse:acme:1"].status == "closed"


async def test_a_job_closed_by_hand_is_not_reopened_by_the_feed(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, 0)]
    await sync(engine, feeds, encoder)
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE jobs SET status = 'closed'"))  # closed_at stays NULL

    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert result.reopened == 0
    assert (await rows(engine))["greenhouse:acme:0"].status == "closed"


# ------------------------------------------------------------------ the mass-close guard


async def test_losing_most_of_a_source_closes_nothing(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(12)]
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = [posting(ACME, 0), posting(ACME, 1)]  # 10 of 12 vanish
    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert (result.closed, result.close_refused, result.ok) == (0, 10, False)
    assert {r.status for r in (await rows(engine)).values()} == {"open"}


async def test_an_empty_200_response_does_not_close_a_big_source(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(12)]
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = []
    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert (result.closed, result.close_refused) == (0, 12)


async def test_the_guard_can_be_lifted_when_the_jobs_really_are_gone(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(12)]
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = [posting(ACME, 0)]
    result = (await sync(engine, feeds, encoder, max_close_fraction=1.0))["greenhouse:acme"]

    assert (result.closed, result.close_refused, result.ok) == (11, 0, True)


async def test_a_small_source_may_close_everything(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(3)]
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = []
    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert (result.closed, result.close_refused) == (3, 0)


async def test_reopening_happens_even_when_the_guard_holds_back_closing(
    engine: AsyncEngine,
) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(12)]
    await sync(engine, feeds, encoder)
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(11)]  # job 11 closes
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = [posting(ACME, 11)]  # 11 vanish, one returns
    result = (await sync(engine, feeds, encoder))["greenhouse:acme"]

    assert (result.reopened, result.closed, result.close_refused) == (1, 0, 11)
    assert (await rows(engine))["greenhouse:acme:11"].status == "open"


# ------------------------------------------------------------- sources are independent


async def test_a_failing_feed_leaves_its_jobs_alone_and_other_sources_still_sync(
    engine: AsyncEngine,
) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    feeds.current["greenhouse:acme"] = [posting(ACME, n) for n in range(3)]
    feeds.current["lever:globex"] = [posting(GLOBEX, 0)]
    await sync(engine, feeds, encoder, specs=(ACME, GLOBEX))

    feeds.current["greenhouse:acme"] = FeedError("HTTP 503")
    feeds.current["lever:globex"] = [posting(GLOBEX, 0), posting(GLOBEX, 1)]
    results = await sync(engine, feeds, encoder, specs=(ACME, GLOBEX))

    assert results["greenhouse:acme"].error == "HTTP 503" and not results["greenhouse:acme"].ok
    assert results["lever:globex"].inserted == 1 and results["lever:globex"].ok
    assert {r.status for r in (await rows(engine)).values()} == {"open"}


async def test_closing_one_source_never_touches_another(engine: AsyncEngine) -> None:
    feeds, encoder = Feeds(), FakeEncoder()
    await ingest_jobs(engine, make_jobs(3), encoder, VOCAB)  # "test:*": another source entirely
    feeds.current["greenhouse:acme"] = [posting(ACME, 0)]
    await sync(engine, feeds, encoder)

    feeds.current["greenhouse:acme"] = []
    await sync(engine, feeds, encoder)

    others = await rows(engine, source="test")
    assert len(others) == 3 and {r.status for r in others.values()} == {"open"}


async def test_reconcile_only_looks_at_its_own_source(engine: AsyncEngine) -> None:
    await ingest_jobs(engine, make_jobs(2), FakeEncoder(), VOCAB)

    outcome = await reconcile(engine, "greenhouse:acme", [])

    assert (outcome.closed, outcome.reopened, outcome.refused) == (0, 0, 0)
