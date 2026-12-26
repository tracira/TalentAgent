"""Run a pipeline process.

python -m app.workers relay | analytics | notification | invalidator
python -m app.workers all     every one of them in one process, for local development
"""

import argparse
import asyncio
import logging
import signal
from collections.abc import Callable, Coroutine
from typing import Any

from prometheus_client import start_http_server

from app.cache.client import create_redis
from app.core.config import Settings
from app.core.logging import configure_logging
from app.db.session import create_engine
from app.events.kafka import (
    ANALYTICS,
    INVALIDATOR,
    NOTIFICATION,
    create_consumer,
    create_producer,
    ensure_topics,
)
from app.events.relay import Relay
from app.events.wait import pause
from app.workers.analytics import Analytics
from app.workers.consuming import DeadLetters, Worker
from app.workers.invalidator import Invalidator
from app.workers.notification import Notification
from app.workers.notifier import LambdaNotifier, LogNotifier, Notifier, lambda_client

logger = logging.getLogger("app.workers")

STATEMENT_TIMEOUT_MS = 5_000  # nobody is waiting on these, unlike an API request

Run = Callable[[Settings, asyncio.Event], Coroutine[Any, Any, None]]


async def run_relay(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_engine(settings, statement_timeout_ms=STATEMENT_TIMEOUT_MS)
    producer = create_producer(settings)
    await producer.start()
    try:
        relay = Relay(engine, producer, prefix=settings.kafka_topic_prefix)
        await relay.run(stop, idle_s=settings.outbox_poll_s)
    finally:
        await producer.stop()
        await engine.dispose()


async def run_consumer(group: str, settings: Settings, stop: asyncio.Event) -> None:
    engine = create_engine(settings, statement_timeout_ms=STATEMENT_TIMEOUT_MS)
    redis = create_redis(settings)
    producer = create_producer(settings)  # for dead letters
    consumer = create_consumer(settings, group)
    await producer.start()
    await consumer.start()
    dead_letters = DeadLetters(producer, prefix=settings.kafka_topic_prefix, group=group)
    try:
        if group == INVALIDATOR:
            await Invalidator(
                consumer,
                dead_letters,
                redis,
                cache_prefix=settings.cache_prefix,
                window_s=settings.invalidate_coalesce_s,
            ).run(stop)
        elif group == ANALYTICS:
            counting = Analytics(engine)
            await Worker(
                consumer,
                dead_letters,
                counting.handle,
                group=group,
                handle_many=counting.handle_many,
            ).run(stop)
        else:
            notifier: Notifier = (
                LambdaNotifier(lambda_client(), settings.notify_lambda)
                if settings.notify_lambda
                else LogNotifier()
            )
            sender = Notification(engine, notifier)
            await Worker(
                consumer, dead_letters, sender.handle, group=group, give_up=sender.give_up
            ).run(stop)
    finally:
        await consumer.stop()
        await producer.stop()
        await redis.aclose()
        await engine.dispose()


def _consumer(group: str) -> Run:
    async def run(settings: Settings, stop: asyncio.Event) -> None:
        await run_consumer(group, settings, stop)

    return run


ROLES: dict[str, Run] = {
    "relay": run_relay,
    "analytics": _consumer(ANALYTICS),
    "notification": _consumer(NOTIFICATION),
    "invalidator": _consumer(INVALIDATOR),
}


async def run(roles: list[str], settings: Settings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for received in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(received, stop.set)

    while not stop.is_set():  # the broker may still be starting
        try:
            await ensure_topics(settings)
            break
        except Exception as error:
            logger.warning("waiting for Kafka", extra={"error": type(error).__name__})
            await pause(stop, 2.0)
    if stop.is_set():
        return

    logger.info(f"started: {', '.join(roles)}")
    async with asyncio.TaskGroup() as tasks:  # one failing ends the process, to be restarted
        for role in roles:
            tasks.create_task(ROLES[role](settings, stop))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a pipeline process.")
    parser.add_argument("role", choices=[*ROLES, "all"])
    role = parser.parse_args().role

    settings = Settings()
    configure_logging(settings.log_level)
    logging.getLogger("aiokafka").setLevel(logging.WARNING)
    if settings.worker_metrics_port:
        start_http_server(settings.worker_metrics_port)
    asyncio.run(run(list(ROLES) if role == "all" else [role], settings))


if __name__ == "__main__":
    main()
