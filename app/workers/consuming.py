"""The consume loop the consumers share: work, then commit; retry, then dead-letter.

An offset is committed only after the work is durable, so a crash repeats a message rather
than losing it. Handlers must therefore be safe to run twice.

A message goes to the dead-letter topic when it cannot be read, or still fails after the
retries. An unreachable database is neither: consumption waits, so that an outage does not
empty the topic into the dead-letter topic.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, ConsumerRecord, TopicPartition
from aiokafka.errors import KafkaError

from app.core.metrics import DLQ_MESSAGES, EVENTS_HANDLED
from app.core.problems import is_unavailable
from app.events.faults import fault
from app.events.kafka import dlq_name
from app.events.schemas import Event
from app.events.wait import pause

logger = logging.getLogger("app.consumer")

RETRIES = 5
BACKOFF_S = 0.2  # doubles each time: 0.2 + 0.4 + 0.8 + 1.6 + 3.2 s before giving up
MAX_PAUSE_S = 5.0
POLL_MS = 200
BATCH = 100
# A poll is cut short after this long. With slow retries a whole batch could otherwise outlast
# Kafka's poll limit (5 min), and the group would drop the consumer before it could commit.
SLICE_S = 10.0

Handle = Callable[[Event], Awaitable[None]]


class Unavailable(Exception):
    """A dependency is down: leave the message where it is and try again later."""


async def commit(consumer: AIOKafkaConsumer, offsets: dict[TopicPartition, int]) -> None:
    try:
        await consumer.commit(offsets)
    except KafkaError as error:  # e.g. the partition moved to another member, which redoes it
        logger.warning("offset commit failed", extra={"error": type(error).__name__})


class DeadLetters:
    def __init__(self, producer: AIOKafkaProducer, *, prefix: str, group: str) -> None:
        self._producer = producer
        self._prefix = prefix
        self._group = group

    async def send(self, message: ConsumerRecord, reason: str) -> None:
        topic = message.topic.removeprefix(self._prefix)
        source = f"{message.topic}:{message.partition}:{message.offset}"
        try:
            await self._producer.send_and_wait(
                dlq_name(self._prefix, topic, self._group),
                value=message.value,
                key=message.key,
                headers=[("reason", reason.encode()), ("source", source.encode())],
            )
        except KafkaError as error:
            raise Unavailable from error  # committing now would lose the message
        DLQ_MESSAGES.labels(self._group).inc()
        logger.error(
            "message dead-lettered",
            extra={"consumer": self._group, "error": reason, "source": source},
        )


class Worker:
    def __init__(
        self,
        consumer: AIOKafkaConsumer,
        dead_letters: DeadLetters,
        handle: Handle,
        *,
        group: str,
        give_up: Handle | None = None,
        backoff_s: float = BACKOFF_S,
        slice_s: float = SLICE_S,
    ) -> None:
        self._consumer = consumer
        self._dead_letters = dead_letters
        self._handle = handle
        self._group = group
        self._give_up = give_up  # told about an event before it is dead-lettered
        self._backoff_s = backoff_s
        self._slice_s = slice_s

    async def run(self, stop: asyncio.Event) -> None:
        delay = self._backoff_s
        while not stop.is_set():
            try:
                await self.step()
                delay = self._backoff_s
            except Unavailable as error:
                logger.warning(
                    "dependency unavailable; pausing",
                    extra={"consumer": self._group, "error": type(error.__cause__).__name__},
                )
                await pause(stop, delay)
                delay = min(delay * 2, MAX_PAUSE_S)

    async def step(self) -> None:
        """One poll: handle what arrived and commit what was finished."""
        batches = await self._consumer.getmany(timeout_ms=POLL_MS, max_records=BATCH)
        deadline = time.monotonic() + self._slice_s
        done: dict[TopicPartition, int] = {}

        def rewind() -> None:
            """Go back to the first unfinished message of every partition in this poll."""
            for partition, messages in batches.items():
                self._consumer.seek(partition, done.get(partition, messages[0].offset))

        try:
            for partition, messages in batches.items():
                for message in messages:
                    if done and time.monotonic() > deadline:
                        rewind()
                        return
                    await self._process(message)
                    done[partition] = message.offset + 1
        except Unavailable:
            rewind()
            raise
        finally:
            if done:
                await commit(self._consumer, done)

    async def _process(self, message: ConsumerRecord) -> None:
        fault("consumer.received")
        try:
            event = Event.model_validate_json(message.value)
        except ValueError:
            await self._dead_letters.send(message, "not a valid event")
            return

        failure = ""
        for attempt in range(RETRIES + 1):
            try:
                await self._handle(event)
                EVENTS_HANDLED.labels(self._group).inc()
                return
            except Exception as error:
                if is_unavailable(error):
                    raise Unavailable from error
                failure = type(error).__name__
                logger.warning(
                    "handling failed",
                    extra={
                        "consumer": self._group,
                        "event_id": str(event.event_id),
                        "error": failure,
                    },
                )
                if attempt < RETRIES:
                    await asyncio.sleep(self._backoff_s * 2**attempt)

        if self._give_up is not None:
            try:
                await self._give_up(event)
            except Exception as error:
                raise Unavailable from error
        await self._dead_letters.send(message, failure)
