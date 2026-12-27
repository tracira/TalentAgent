"""Kafka clients and topics. The settings here are what the delivery guarantees rest on."""

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
from aiokafka.admin import AIOKafkaAdminClient, NewTopic

from app.core.config import Settings
from app.events.schemas import APPLICATION_TOPIC, CANDIDATE_TOPIC, JOB_TOPIC, SEARCH_TOPIC, TOPICS

ANALYTICS = "analytics"
NOTIFICATION = "notification"
INVALIDATOR = "cache-invalidator"
SUBSCRIPTIONS = {
    ANALYTICS: (JOB_TOPIC, APPLICATION_TOPIC, SEARCH_TOPIC),
    NOTIFICATION: (APPLICATION_TOPIC,),
    INVALIDATOR: (JOB_TOPIC, CANDIDATE_TOPIC),
}

PARTITIONS = 6
RETENTION_DAYS = 7  # the ledger that drops repeats is kept longer than this
_ALREADY_EXISTS = 36


def dlq_name(prefix: str, topic: str, group: str) -> str:
    return f"{prefix}{topic}.{group}.dlq"


def create_producer(settings: Settings, *, linger_ms: int = 0) -> AIOKafkaProducer:
    """Must be called inside a running event loop."""
    return AIOKafkaProducer(
        bootstrap_servers=settings.kafka_bootstrap,
        acks="all",
        enable_idempotence=True,  # a retried send is not stored twice, and order is kept
        request_timeout_ms=10_000,
        linger_ms=linger_ms,  # how long to wait for more messages to send in one request
    )


def create_consumer(settings: Settings, group: str) -> AIOKafkaConsumer:
    prefix = settings.kafka_topic_prefix
    return AIOKafkaConsumer(
        *(prefix + topic for topic in SUBSCRIPTIONS[group]),
        bootstrap_servers=settings.kafka_bootstrap,
        group_id=prefix + group,
        enable_auto_commit=False,  # offsets are committed only after the work is
        auto_offset_reset="earliest",  # a new group must not skip what is already there
        session_timeout_ms=settings.kafka_session_timeout_ms,
        heartbeat_interval_ms=settings.kafka_session_timeout_ms // 5,
    )


async def ensure_topics(settings: Settings) -> None:
    """Create the topics and dead-letter topics that are missing."""
    prefix = settings.kafka_topic_prefix
    names = [prefix + topic for topic in TOPICS]
    names += [dlq_name(prefix, t, group) for group, topics in SUBSCRIPTIONS.items() for t in topics]
    config = {"retention.ms": str(RETENTION_DAYS * 24 * 3600 * 1000)}
    admin = AIOKafkaAdminClient(bootstrap_servers=settings.kafka_bootstrap)
    await admin.start()
    try:
        response = await admin.create_topics(
            [NewTopic(name, PARTITIONS, 1, topic_configs=config) for name in names]
        )
        for error in response.to_object()["topic_errors"]:
            if error["error_code"] not in (0, _ALREADY_EXISTS):
                raise RuntimeError(f"could not create {error['topic']}: {error['error_message']}")
    finally:
        await admin.close()


async def partitions_of(settings: Settings, *topics: str) -> list[TopicPartition]:
    """Ask the broker. (A consumer only knows about the topics it has subscribed to.)"""
    admin = AIOKafkaAdminClient(bootstrap_servers=settings.kafka_bootstrap)
    await admin.start()
    try:
        described = await admin.describe_topics(list(topics))
    finally:
        await admin.close()
    for topic in described:
        if topic["error_code"]:
            raise ValueError(f"no such topic: {topic['topic']}")
    return [TopicPartition(t["topic"], p["partition"]) for t in described for p in t["partitions"]]
