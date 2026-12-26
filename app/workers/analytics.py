"""Counts events per day, each event exactly once.

The ledger row (this group has seen this event) and the counter change in one transaction,
so a redelivered or republished event finds the row and changes nothing.
"""

from collections import Counter
from datetime import UTC

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import AnalyticsDaily, ProcessedEvent
from app.events.faults import fault
from app.events.kafka import ANALYTICS
from app.events.schemas import Event


class Analytics:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def handle(self, event: Event) -> None:
        await self.handle_many([event])

    async def handle_many(self, events: list[Event]) -> None:
        """Every search is an event: a transaction each would cost more than the search."""
        unique = {event.event_id: event for event in events}
        # In a fixed order, so that two consumers cannot deadlock on each other's rows.
        first_time = (
            pg_insert(ProcessedEvent)
            .values([{"consumer_group": ANALYTICS, "event_id": i} for i in sorted(unique)])
            .on_conflict_do_nothing()
            .returning(ProcessedEvent.event_id)
        )
        async with self._engine.begin() as connection:
            new = list(await connection.scalars(first_time))
            if not new:
                return
            counts = Counter(
                (
                    unique[i].occurred_at.astimezone(UTC).date(),  # when it happened, not now
                    unique[i].event_type.value,
                    unique[i].payload.job_id or 0,
                )
                for i in new
            )
            counter = pg_insert(AnalyticsDaily).values(
                [
                    {"day": day, "event_type": kind, "job_id": job, "count": n}
                    for (day, kind, job), n in sorted(counts.items())
                ]
            )
            await connection.execute(
                counter.on_conflict_do_update(
                    index_elements=[
                        AnalyticsDaily.day,
                        AnalyticsDaily.event_type,
                        AnalyticsDaily.job_id,
                    ],
                    set_={"count": AnalyticsDaily.count + counter.excluded.count},
                )
            )
            for _ in new:  # the crash tests count events, not batches
                fault("consumer.before_db_commit")
        for _ in new:
            fault("consumer.after_db_commit")
