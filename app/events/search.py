"""Search telemetry: sent straight to Kafka, not through the outbox, and allowed to be lost.

Going through the outbox would cost every read a database write. The request only puts the
event in a bounded queue and a background task sends it, so a slow or absent broker never
delays a response. When the queue is full, events are dropped and counted.
"""

import asyncio
import contextlib
import logging
from typing import Any
from uuid import UUID

from aiokafka import AIOKafkaProducer

from app.core.config import Settings
from app.core.metrics import SEARCH_EVENTS_DROPPED
from app.events.kafka import create_producer
from app.events.schemas import EventType, new_event

logger = logging.getLogger("app.search_events")

QUEUE_SIZE = 1_000
RECONNECT_S = 5.0
STOP_TIMEOUT_S = 2.0
LINGER_MS = 50  # nothing waits for these events, so send them in batches


def _count_failure(sent: "asyncio.Future[Any]") -> None:
    if not sent.cancelled() and sent.exception() is not None:
        SEARCH_EVENTS_DROPPED.inc()


class SearchEvents:
    def __init__(self, settings: Settings, *, queue_size: int = QUEUE_SIZE) -> None:
        self._settings = settings
        self._queue: asyncio.Queue[tuple[str, bytes, bytes]] = asyncio.Queue(queue_size)
        self._producer: AIOKafkaProducer | None = None
        self._task: asyncio.Task[None] | None = None

    def record(self, candidate_id: UUID) -> None:
        event = new_event(EventType.SEARCH_PERFORMED, candidate_id=candidate_id)
        topic = self._settings.kafka_topic_prefix + event.topic
        try:
            self._queue.put_nowait((topic, event.encode(), event.key.encode()))
        except asyncio.QueueFull:
            SEARCH_EVENTS_DROPPED.inc()

    def start(self) -> None:
        self._task = asyncio.create_task(self._send_forever())

    async def stop(self) -> None:
        """Send what is queued if the broker is there; give up quickly if it is not."""
        if self._task is None:
            return
        if self._producer is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._queue.join(), STOP_TIMEOUT_S)
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        if self._producer is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._producer.stop(), STOP_TIMEOUT_S)

    async def _connect(self) -> AIOKafkaProducer:
        warned = False
        while True:
            producer = create_producer(self._settings, linger_ms=LINGER_MS)
            try:
                await producer.start()
                return producer
            except asyncio.CancelledError:  # shutting down in the middle of connecting
                await producer.stop()
                raise
            except Exception as error:
                await producer.stop()
                if not warned:
                    logger.warning(
                        "no Kafka; search events are dropped once the queue fills",
                        extra={"error": type(error).__name__},
                    )
                    warned = True
                await asyncio.sleep(RECONNECT_S)

    async def _send_forever(self) -> None:
        self._producer = await self._connect()
        while True:
            topic, value, key = await self._queue.get()
            try:
                sent = await self._producer.send(topic, value=value, key=key)
                sent.add_done_callback(_count_failure)
            except Exception:
                SEARCH_EVENTS_DROPPED.inc()
            finally:
                self._queue.task_done()
