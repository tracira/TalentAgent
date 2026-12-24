"""What the event pipeline tests share: a private set of topics on a real broker."""

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import uuid4

from aiokafka import AIOKafkaConsumer, ConsumerRecord, TopicPartition
from aiokafka.admin import AIOKafkaAdminClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.events.kafka import (
    SUBSCRIPTIONS,
    create_producer,
    dlq_name,
    ensure_topics,
    partitions_of,
)
from app.events.schemas import TOPICS
from app.workers.__main__ import ROLES
from tests.api import settings_for

SESSION_TIMEOUT_MS = 6_000  # the broker's minimum: a killed member is noticed sooner


def pipeline_settings(database_url: str) -> Settings:
    return settings_for(database_url).model_copy(
        update={
            "kafka_bootstrap": Settings().kafka_bootstrap,
            "kafka_topic_prefix": f"t{uuid4().hex[:10]}.",
            "kafka_session_timeout_ms": SESSION_TIMEOUT_MS,
            "outbox_poll_s": 0.05,
            "invalidate_coalesce_s": 0.0,
        }
    )


def _all_topics(prefix: str) -> list[str]:
    names = [prefix + topic for topic in TOPICS]
    return names + [dlq_name(prefix, t, g) for g, topics in SUBSCRIPTIONS.items() for t in topics]


@contextlib.asynccontextmanager
async def topics(settings: Settings) -> AsyncIterator[None]:
    await ensure_topics(settings)
    try:
        yield
    finally:
        admin = AIOKafkaAdminClient(bootstrap_servers=settings.kafka_bootstrap)
        await admin.start()
        try:
            await admin.delete_topics(_all_topics(settings.kafka_topic_prefix))
        finally:
            await admin.close()


@contextlib.asynccontextmanager
async def running(role: str, settings: Settings) -> AsyncIterator[None]:
    """A worker process's code, run as a task here."""
    stop = asyncio.Event()
    task = asyncio.create_task(ROLES[role](settings, stop))
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=20)


async def until(condition: Callable[[], Awaitable[bool]], *, limit_s: float = 30) -> None:
    deadline = time.monotonic() + limit_s
    while not await condition():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


@contextlib.asynccontextmanager
async def _reader(settings: Settings, names: list[str]) -> AsyncIterator[AIOKafkaConsumer]:
    """A consumer outside any group, assigned every partition of these topics."""
    partitions = await partitions_of(settings, *names)
    # "earliest", not a later seek: the default reset to "latest" can overtake the seek.
    consumer = AIOKafkaConsumer(
        bootstrap_servers=settings.kafka_bootstrap, auto_offset_reset="earliest"
    )
    await consumer.start()
    try:
        consumer.assign(partitions)
        yield consumer
    finally:
        await consumer.stop()


async def committed(settings: Settings, group: str) -> dict[TopicPartition, int]:
    admin = AIOKafkaAdminClient(bootstrap_servers=settings.kafka_bootstrap)
    await admin.start()
    try:
        offsets = await admin.list_consumer_group_offsets(settings.kafka_topic_prefix + group)
    finally:
        await admin.close()
    return {partition: found.offset for partition, found in offsets.items()}


async def caught_up(settings: Settings, group: str) -> bool:
    """True when the group has committed everything in its topics."""
    names = [settings.kafka_topic_prefix + topic for topic in SUBSCRIPTIONS[group]]
    async with _reader(settings, names) as reader:
        ends = await reader.end_offsets(list(reader.assignment()))
    offsets = await committed(settings, group)
    return all(end == 0 or offsets.get(partition, 0) >= end for partition, end in ends.items())


async def messages(settings: Settings, name: str) -> list[ConsumerRecord]:
    async with _reader(settings, [name]) as reader:
        partitions = list(reader.assignment())
        ends = await reader.end_offsets(partitions)
        found: list[ConsumerRecord] = []
        for partition in partitions:
            while await reader.position(partition) < ends[partition]:
                batch = await reader.getmany(partition, timeout_ms=500)
                found += batch.get(partition, [])
    return found


async def dead_letters(settings: Settings, topic: str, group: str) -> list[ConsumerRecord]:
    return await messages(settings, dlq_name(settings.kafka_topic_prefix, topic, group))


async def publish(settings: Settings, topic: str, *values: bytes, key: bytes = b"k") -> None:
    producer = create_producer(settings)
    await producer.start()
    try:
        for value in values:
            await producer.send_and_wait(settings.kafka_topic_prefix + topic, value, key=key)
    finally:
        await producer.stop()


async def counts(engine: AsyncEngine) -> dict[tuple[str, int], int]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT event_type, job_id, sum(count) AS total FROM analytics_daily "
                "GROUP BY event_type, job_id"
            )
        )
        return {(row.event_type, row.job_id): int(row.total) for row in rows}


async def publish_again(engine: AsyncEngine) -> None:
    """What a relay crash between publishing and marking does: everything goes out twice."""
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE outbox SET published_at = NULL"))
