"""Counts events per day, each event exactly once.

The ledger row (this group has seen this event) and the counter change in one transaction,
so a redelivered or republished event finds the row and changes nothing.
"""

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
        first_time = (
            pg_insert(ProcessedEvent)
            .values(consumer_group=ANALYTICS, event_id=event.event_id)
            .on_conflict_do_nothing()
            .returning(ProcessedEvent.event_id)
        )
        counter = pg_insert(AnalyticsDaily).values(
            day=event.occurred_at.astimezone(UTC).date(),  # when it happened, not now
            event_type=event.event_type.value,
            job_id=event.payload.job_id or 0,
            count=1,
        )
        add_one = counter.on_conflict_do_update(
            index_elements=[AnalyticsDaily.day, AnalyticsDaily.event_type, AnalyticsDaily.job_id],
            set_={"count": AnalyticsDaily.count + 1},
        )
        async with self._engine.begin() as connection:
            if await connection.scalar(first_time) is None:
                return
            await connection.execute(add_one)
            fault("consumer.before_db_commit")
        fault("consumer.after_db_commit")
