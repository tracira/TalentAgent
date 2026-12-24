"""Send dead letters back to the topic they came from, once the cause is fixed.

Every group subscribed to that topic sees them again. That is safe: the others recognise the
events they have already handled.
"""

from collections.abc import Callable

from aiokafka import AIOKafkaConsumer, ConsumerRecord

from app.core.config import Settings
from app.events.kafka import create_producer, dlq_name, partitions_of


async def replay(
    settings: Settings,
    topic: str,
    group: str,
    *,
    dry_run: bool = False,
    report: Callable[[ConsumerRecord], None] = lambda message: None,
) -> int:
    """Republish what is in this group's dead-letter topic now. Returns how many messages.

    Progress is remembered, so running it again only takes dead letters added since. A
    message that fails again lands in the dead-letter topic again, behind where this run stops.
    """
    prefix = settings.kafka_topic_prefix
    source = dlq_name(prefix, topic, group)
    consumer = AIOKafkaConsumer(
        bootstrap_servers=settings.kafka_bootstrap,
        group_id=f"{prefix}replay.{group}",
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    partitions = await partitions_of(settings, source)
    producer = create_producer(settings)
    await consumer.start()
    await producer.start()
    try:
        consumer.assign(partitions)
        ends = await consumer.end_offsets(partitions)

        count = 0
        for partition in partitions:
            while await consumer.position(partition) < ends[partition]:
                batch = await consumer.getmany(partition, timeout_ms=1000)
                for message in batch.get(partition, []):
                    if message.offset >= ends[partition]:
                        break
                    report(message)
                    if not dry_run:
                        await producer.send_and_wait(
                            prefix + topic, value=message.value, key=message.key
                        )
                        await consumer.commit({partition: message.offset + 1})
                    count += 1
        return count
    finally:
        await consumer.stop()
        await producer.stop()
