"""Publishes the outbox to Kafka (docs/adr/0005).

A row is marked published only after the broker has acknowledged it, so a crash in between
publishes it again and the consumers drop the repeat. One relay publishes at a time, held by
a transaction advisory lock, which keeps the events of one key in order; others stand by.

Rows are picked by `published_at IS NULL`, never by "id above the last one seen": an id is
assigned at insert, and the transaction holding a lower one may commit later.
"""

import asyncio
import json
import logging
import time

from aiokafka import AIOKafkaProducer
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.metrics import OUTBOX_AGE, OUTBOX_PUBLISHED
from app.db.models import Outbox
from app.events.faults import fault
from app.events.wait import pause

logger = logging.getLogger("app.relay")

BATCH_SIZE = 100
LOCK_KEY = 7_411_002  # any number; it names the relay's advisory lock
MAX_BACKOFF_S = 10.0
HOUSEKEEPING_S = 3600.0
# Processed ids must outlive Kafka's retention (7 days), or a replay would count twice.
_CLEAN = (
    "DELETE FROM outbox WHERE published_at < now() - interval '7 days'",
    "DELETE FROM processed_events WHERE processed_at < now() - interval '30 days'",
)


class Relay:
    def __init__(
        self,
        engine: AsyncEngine,
        producer: AIOKafkaProducer,
        *,
        prefix: str = "",
        batch_size: int = BATCH_SIZE,
    ) -> None:
        self._engine = engine
        self._producer = producer
        self._prefix = prefix
        self._batch_size = batch_size

    async def publish_batch(self) -> int:
        """Publish the oldest unpublished events. Returns how many; 0 if none or not leader."""
        async with self._engine.begin() as connection:
            lock = select(func.pg_try_advisory_xact_lock(LOCK_KEY))
            if not await connection.scalar(lock):
                return 0
            pending = (
                select(Outbox.id, Outbox.topic, Outbox.key, Outbox.payload)
                .where(Outbox.published_at.is_(None))
                .order_by(Outbox.id)
                .limit(self._batch_size)
                .with_for_update(skip_locked=True)
            )
            rows = (await connection.execute(pending)).all()
            if not rows:
                return 0

            acknowledgements = []
            for row in rows:  # sent as stored: one odd row cannot stop the ones behind it
                value = json.dumps(row.payload).encode()
                sent = self._producer.send(self._prefix + row.topic, value, key=row.key.encode())
                acknowledgements.append(await sent)
            await asyncio.gather(*acknowledgements)  # any failure rolls the whole batch back
            fault("relay.after_publish")

            published = update(Outbox).where(Outbox.id.in_([row.id for row in rows]))
            await connection.execute(published.values(published_at=func.now()))
        OUTBOX_PUBLISHED.inc(len(rows))
        return len(rows)

    async def oldest_unpublished_age(self) -> float:
        query = select(func.extract("epoch", func.now() - func.min(Outbox.created_at))).where(
            Outbox.published_at.is_(None)
        )
        async with self._engine.connect() as connection:
            return float(await connection.scalar(query) or 0)

    async def housekeep(self) -> None:
        async with self._engine.begin() as connection:
            for statement in _CLEAN:
                await connection.execute(text(statement))

    async def run(self, stop: asyncio.Event, *, idle_s: float) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._publish_until(stop, idle_s))
            # On its own: while publishing fails or hangs, the age is what has to keep rising.
            tasks.create_task(self._measure_until(stop, idle_s))

    async def _measure_until(self, stop: asyncio.Event, every_s: float) -> None:
        while not stop.is_set():
            try:
                OUTBOX_AGE.set(await self.oldest_unpublished_age())
            except Exception as error:
                logger.warning("cannot read the outbox", extra={"error": type(error).__name__})
            await pause(stop, every_s)

    async def _publish_until(self, stop: asyncio.Event, idle_s: float) -> None:
        delay, next_housekeeping = idle_s, 0.0
        while not stop.is_set():
            try:
                published = await self.publish_batch()
                if time.monotonic() >= next_housekeeping:
                    await self.housekeep()
                    next_housekeeping = time.monotonic() + HOUSEKEEPING_S
                delay = idle_s
                if published == self._batch_size:
                    continue  # there is a backlog: do not wait
            except Exception as error:
                logger.warning("relay failed; retrying", extra={"error": type(error).__name__})
                delay = min(delay * 2, MAX_BACKOFF_S)
            await pause(stop, delay)
