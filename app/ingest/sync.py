"""Daily sync of company job boards: import what changed, close what disappeared.

A board lists the jobs that are open today. A job in the database that is missing from the
list was filled or withdrawn, so it is closed. That rule is dangerous when the list is wrong
(an outage that returns 200 with nothing, a company that moved boards): it would close every
job of the company in one run. Two defences:

* a response that does not look like a job feed is an error and the source is left untouched;
* a run that would close more than half of a source's open jobs closes nothing and says so.
  Pass max_close_fraction=1.0 when that many jobs really did go.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.embeddings.encoder import Encoder
from app.events import outbox
from app.events.schemas import EventType, new_event
from app.ingest.ats import REQUEST_PAUSE_SECONDS, FeedError, Sleep, SourceSpec
from app.ingest.clean import CleanJob, RawJob, Rejection, clean_record, source_of
from app.ingest.pipeline import ingest_jobs
from app.matching.skills import Vocabulary

logger = logging.getLogger("app.ingest")

DEFAULT_MAX_CLOSE_FRACTION = 0.5
# Below this many open jobs, "more than half" is just a small company's normal churn.
MIN_OPEN_FOR_GUARD = 10

Fetch = Callable[[SourceSpec], Awaitable[list[RawJob]]]

# `seen` is the list of external ids the feed returned today.
_REOPEN = text(
    "UPDATE jobs SET status = 'open', closed_at = NULL, updated_at = now() "
    "WHERE source = :source AND status = 'closed' AND closed_at IS NOT NULL "
    "AND external_id = ANY(CAST(:seen AS text[])) RETURNING id"
)
_COUNT = text(
    "SELECT count(*) FILTER (WHERE NOT external_id = ANY(CAST(:seen AS text[]))) AS stale, "
    "count(*) AS open_total FROM jobs WHERE source = :source AND status = 'open'"
)
_CLOSE = text(
    "UPDATE jobs SET status = 'closed', closed_at = now(), updated_at = now() "
    "WHERE source = :source AND status = 'open' AND NOT external_id = ANY(CAST(:seen AS text[])) "
    "RETURNING id"
)


@dataclass
class SourceResult:
    source: str
    fetched: int = 0
    rejected: dict[str, int] = field(default_factory=dict)
    kept: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    embedded: int = 0
    closed: int = 0
    reopened: int = 0
    close_refused: int = 0  # jobs the guard would have closed
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.close_refused == 0


@dataclass(frozen=True)
class Reconciled:
    closed: int = 0
    reopened: int = 0
    refused: int = 0


def clean_feed(source: str, raw: Sequence[RawJob]) -> tuple[list[CleanJob], Counter[str]]:
    """Clean a board's jobs. Rejected ones count as absent, like any job not in the feed."""
    jobs: list[CleanJob] = []
    rejected: Counter[str] = Counter()
    seen: set[str] = set()
    for item in raw:
        outcome = clean_record(item)
        if isinstance(outcome, Rejection):
            rejected[outcome.value] += 1
            continue
        if source_of(outcome.external_id) != source:
            raise ValueError(f"{outcome.external_id} does not belong to {source}")
        if outcome.external_id not in seen:  # one row per id, or the upsert would collide
            seen.add(outcome.external_id)
            jobs.append(outcome)
    return jobs, rejected


async def reconcile(
    engine: AsyncEngine,
    source: str,
    seen_ids: Sequence[str],
    *,
    max_close_fraction: float = DEFAULT_MAX_CLOSE_FRACTION,
    min_open_for_guard: int = MIN_OPEN_FOR_GUARD,
) -> Reconciled:
    """Reopen jobs that came back, close jobs that are gone. One transaction."""
    params = {"source": source, "seen": list(seen_ids)}
    async with engine.begin() as connection:
        # Only jobs a sync closed come back (closed_at is set); a job closed any other way stays.
        back = (await connection.execute(_REOPEN, params)).scalars().all()
        reopened = len(back)
        await outbox.add(connection, [new_event(EventType.JOB_REOPENED, job_id=i) for i in back])
        row = (await connection.execute(_COUNT, params)).one()
        stale, open_total = int(row.stale), int(row.open_total)
        if stale and open_total >= min_open_for_guard and stale > max_close_fraction * open_total:
            logger.warning(
                f"{source}: {stale} of {open_total} open jobs are missing from the feed; "
                "closing none of them"
            )
            return Reconciled(reopened=reopened, refused=stale)
        gone = (await connection.execute(_CLOSE, params)).scalars().all() if stale else []
        await outbox.add(connection, [new_event(EventType.JOB_CLOSED, job_id=i) for i in gone])
    return Reconciled(closed=len(gone), reopened=reopened)


async def sync_source(
    engine: AsyncEngine,
    spec: SourceSpec,
    raw: Sequence[RawJob],
    encoder: Encoder,
    vocab: Vocabulary,
    *,
    max_close_fraction: float = DEFAULT_MAX_CLOSE_FRACTION,
) -> SourceResult:
    result = SourceResult(spec.source, fetched=len(raw))
    jobs, rejected = clean_feed(spec.source, raw)
    result.rejected, result.kept = dict(rejected), len(jobs)

    report = await ingest_jobs(engine, jobs, encoder, vocab)
    result.inserted, result.updated = report.inserted, report.updated
    result.unchanged, result.embedded = report.unchanged, report.embedded

    outcome = await reconcile(
        engine,
        spec.source,
        [job.external_id for job in jobs],
        max_close_fraction=max_close_fraction,
    )
    result.closed, result.reopened, result.close_refused = (
        outcome.closed,
        outcome.reopened,
        outcome.refused,
    )
    return result


async def sync_sources(
    engine: AsyncEngine,
    specs: Sequence[SourceSpec],
    fetch: Fetch,
    encoder: Encoder,
    vocab: Vocabulary,
    *,
    max_close_fraction: float = DEFAULT_MAX_CLOSE_FRACTION,
    pause: float = REQUEST_PAUSE_SECONDS,
    sleep: Sleep = asyncio.sleep,
) -> list[SourceResult]:
    """Sync each source in turn. One failing feed does not stop the others or touch its jobs.

    Database errors are not caught: they affect every source, so the run should stop loudly.
    """
    results: list[SourceResult] = []
    for index, spec in enumerate(specs):
        if index:
            await sleep(pause)
        try:
            raw = await fetch(spec)
        except FeedError as exc:
            logger.warning(f"{spec.source}: not synced: {exc}")
            results.append(SourceResult(spec.source, error=str(exc)))
            continue
        result = await sync_source(
            engine, spec, raw, encoder, vocab, max_close_fraction=max_close_fraction
        )
        logger.info(
            f"{spec.source}: fetched={result.fetched} kept={result.kept} "
            f"inserted={result.inserted} updated={result.updated} unchanged={result.unchanged} "
            f"closed={result.closed} reopened={result.reopened}"
        )
        results.append(result)
    return results
