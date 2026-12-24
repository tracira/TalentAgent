"""Bumps cache versions from events: the backstop for the API's own bump.

The API bumps right after it commits. If it dies in between, or Redis is down then, the event
is still in the outbox and this consumer does it. Extra bumps are harmless.

Candidate changes are applied one by one. Job changes are coalesced into at most one corpus
bump per window, so that a bulk import does not keep the hit rate at zero. Their offsets are
committed only after that bump, so a crash cannot drop the last one.
"""

import asyncio
import logging
import time
from collections.abc import Callable

from aiokafka import AIOKafkaConsumer, ConsumerRecord, TopicPartition
from redis.asyncio import Redis

from app.cache import keys
from app.cache.matches import REDIS_ERRORS
from app.core.metrics import EVENTS_HANDLED
from app.events.faults import fault
from app.events.kafka import INVALIDATOR
from app.events.schemas import Event
from app.events.wait import pause
from app.workers.consuming import (
    BATCH,
    MAX_PAUSE_S,
    POLL_MS,
    DeadLetters,
    Unavailable,
    commit,
)

logger = logging.getLogger("app.consumer")


class Invalidator:
    def __init__(
        self,
        consumer: AIOKafkaConsumer,
        dead_letters: DeadLetters,
        redis: Redis,
        *,
        cache_prefix: str,
        window_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._consumer = consumer
        self._dead_letters = dead_letters
        self._redis = redis
        self._cache_prefix = cache_prefix
        self._window_s = window_s
        self._clock = clock
        self._bumped_at: float | None = None
        self.pending: dict[TopicPartition, int] = {}  # job offsets waiting for the next bump

    async def run(self, stop: asyncio.Event) -> None:
        delay = 0.2
        while not stop.is_set():
            try:
                await self.step()
                delay = 0.2
            except Unavailable as error:
                logger.warning(
                    "dependency unavailable; pausing",
                    extra={"consumer": INVALIDATOR, "error": type(error.__cause__).__name__},
                )
                await pause(stop, delay)
                delay = min(delay * 2, MAX_PAUSE_S)

    async def step(self) -> None:
        batches = await self._consumer.getmany(timeout_ms=POLL_MS, max_records=BATCH)
        try:
            for partition, messages in batches.items():
                await self._take(partition, messages)
        except Unavailable:
            # Nothing of an unfinished partition was committed; go back to the last commit.
            for partition, messages in batches.items():
                self._consumer.seek(partition, messages[0].offset)
            raise
        await self._bump_corpus_if_due()

    async def _take(self, partition: TopicPartition, messages: list[ConsumerRecord]) -> None:
        jobs_changed = False
        for message in messages:
            fault("consumer.received")
            try:
                event = Event.model_validate_json(message.value)
            except ValueError:
                await self._dead_letters.send(message, "not a valid event")
                continue
            if event.payload.candidate_id is not None:
                await self._bump(
                    keys.candidate_version_key(self._cache_prefix, event.payload.candidate_id)
                )
            elif event.payload.job_id is not None:
                jobs_changed = True
            EVENTS_HANDLED.labels(INVALIDATOR).inc()

        next_offset = messages[-1].offset + 1
        if jobs_changed or partition in self.pending:
            self.pending[partition] = next_offset
        else:
            await commit(self._consumer, {partition: next_offset})

    async def _bump_corpus_if_due(self) -> None:
        if not self.pending:
            return
        now = self._clock()
        if self._bumped_at is not None and now - self._bumped_at < self._window_s:
            return  # the events stay uncommitted until the window ends
        await self._bump(keys.corpus_version_key(self._cache_prefix))
        self._bumped_at = now
        owned = self._consumer.assignment()
        offsets = {tp: offset for tp, offset in self.pending.items() if tp in owned}
        self.pending.clear()  # a partition that moved away is redone by its new owner
        if offsets:
            await commit(self._consumer, offsets)

    async def _bump(self, key: str) -> None:
        try:
            await self._redis.incr(key)
        except REDIS_ERRORS as error:
            raise Unavailable from error
