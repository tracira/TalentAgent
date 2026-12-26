"""The consume loop the consumers share: work, then commit; retry, then dead-letter.

An offset is committed only after the work is durable, so a crash repeats a message rather
than losing it. Handlers must therefore be safe to run twice.

A handler may also take a whole poll at once, to do the work in one transaction. If that fails
for any reason but an outage, the same messages are handled one by one, which finds the one at
fault.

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
# For handlers that take a whole poll: more at once, and after a poll that was not full, a short
# wait so that the next one has something to share a transaction with.
LARGE_BATCH = 500
GATHER_S = 0.1
# A poll is cut short after this long. With slow retries a whole batch could otherwise outlast
# Kafka's poll limit (5 min), and the group would drop the consumer before it could commit.
SLICE_S = 10.0

Handle = Callable[[Event], Awaitable[None]]
HandleMany = Callable[[list[Event]], Awaitable[None]]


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
        handle_many: HandleMany | None = None,
        backoff_s: float = BACKOFF_S,
        slice_s: float = SLICE_S,
    ) -> None:
        self._consumer = consumer
        self._dead_letters = dead_letters
        self._handle = handle
        self._group = group
        self._give_up = give_up  # told about an event before it is dead-lettered
        self._handle_many = handle_many
        self._gather = False
        self._backoff_s = backoff_s
        self._slice_s = slice_s

    async def run(self, stop: asyncio.Event) -> None:
        delay = self._backoff_s
        while not stop.is_set():
            try:
                await self.step()
                delay = self._backoff_s
                if self._gather:
                    await pause(stop, GATHER_S)
            except Unavailable as error:
                logger.warning(
                    "dependency unavailable; pausing",
                    extra={"consumer": self._group, "error": type(error.__cause__).__name__},
                )
                await pause(stop, delay)
                delay = min(delay * 2, MAX_PAUSE_S)

    async def step(self) -> None:
        """One poll: handle what arrived and commit what was finished."""
        most = BATCH if self._handle_many is None else LARGE_BATCH
        batches = await self._consumer.getmany(timeout_ms=POLL_MS, max_records=most)
        found = sum(len(messages) for messages in batches.values())
        self._gather = self._handle_many is not None and 0 < found < most
        deadline = time.monotonic() + self._slice_s
        done: dict[TopicPartition, int] = {}

        def rewind() -> None:
            """Go back to the first unfinished message of every partition in this poll."""
            for partition, messages in batches.items():
                self._consumer.seek(partition, done.get(partition, messages[0].offset))

        try:
            if found and self._handle_many is not None:
                if await self._process_many([m for ms in batches.values() for m in ms]):
                    done = {p: ms[-1].offset + 1 for p, ms in batches.items() if ms}
                    return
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

    async def _process_many(self, messages: list[ConsumerRecord]) -> bool:
        """All of them at once. False if they have to be handled one by one instead."""
        assert self._handle_many is not None  # noqa: S101 - checked by the caller
        events: list[Event] = []
        for message in messages:
            fault("consumer.received")
            try:
                events.append(Event.model_validate_json(message.value))
            except ValueError:
                return False  # one by one, so it is dead-lettered
        try:
            await self._handle_many(events)
        except Exception as error:
            if is_unavailable(error):
                raise Unavailable from error
            logger.warning(
                "batch failed; handling one by one",
                extra={"consumer": self._group, "error": type(error).__name__},
            )
            return False
        EVENTS_HANDLED.labels(self._group).inc(len(events))
        return True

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
