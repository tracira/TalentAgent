"""The fault matrix (G4): kill real worker processes at chosen points and count what is left.

Every scenario starts from empty tables and its own topics, puts unique events in the outbox,
crashes something on purpose, restarts it, and then requires that once everything has been
consumed, what was counted equals what was injected: nothing twice, nothing lost.
"""

import asyncio
import os
import random
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.events import outbox
from app.events.kafka import ANALYTICS, NOTIFICATION
from app.events.relay import BATCH_SIZE
from app.events.schemas import APPLICATION_TOPIC, JOB_TOPIC, Event, EventType, new_event
from tests.fake_lambda import AWS_ENV, FakeLambda
from tests.pipeline import (
    caught_up,
    committed,
    dead_letters,
    messages,
    pipeline_settings,
    topics,
    until,
)

ROOT = Path(__file__).resolve().parents[2]
NOTIFICATIONS = 100  # emails are slow to fake, and one crash among a hundred shows the point
KILLED = 137
# A generous limit for one scenario with 10,000 events.
TIMEOUT_S = 600.0


@dataclass
class Outcome:
    scenario: str
    events: int  # unique events injected
    counted: int  # sum of analytics_daily.count, or emails sent
    repeated: int  # deliveries the pipeline had to recognise and drop
    seconds: float


class Chaos:
    def __init__(
        self,
        database_url: str,
        engine: AsyncEngine,
        aws: FakeLambda,
        lambda_url: str,
        log_dir: Path,
    ) -> None:
        self._database_url = database_url
        self._engine = engine
        self._aws = aws
        self._lambda_url = lambda_url
        self._log_dir = log_dir
        self._processes: list[subprocess.Popen[bytes]] = []
        self.settings: Settings

    # --- processes ------------------------------------------------------------------

    def start(self, role: str, *, fault: str | None = None) -> "subprocess.Popen[bytes]":
        settings = self.settings
        env = os.environ | AWS_ENV
        env |= {
            "TA_ENVIRONMENT": "ci",
            "TA_LOG_LEVEL": "WARNING",
            "TA_DATABASE_URL": settings.database_url,
            "TA_REDIS_URL": settings.redis_url,
            "TA_KAFKA_BOOTSTRAP": settings.kafka_bootstrap,
            "TA_KAFKA_TOPIC_PREFIX": settings.kafka_topic_prefix,
            "TA_KAFKA_SESSION_TIMEOUT_MS": str(settings.kafka_session_timeout_ms),
            "TA_CACHE_PREFIX": settings.cache_prefix,
            "TA_OUTBOX_POLL_S": "0.05",
            "TA_NOTIFY_LAMBDA": "notify",
            "AWS_ENDPOINT_URL_LAMBDA": self._lambda_url,
        }
        env.pop("FAULT_POINT", None)
        if fault:
            env["FAULT_POINT"] = fault
        with open(self._log_dir / f"{len(self._processes):02d}-{role}.log", "wb") as log:
            process = subprocess.Popen(  # noqa: S603 - this repository's own module
                [sys.executable, "-m", "app.workers", role],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=log,
            )
        self._processes.append(process)
        return process

    async def died(self, process: "subprocess.Popen[bytes]") -> None:
        """Wait for the injected crash, and check that it was that and nothing else."""
        code = await asyncio.to_thread(process.wait, TIMEOUT_S)
        assert code == KILLED, f"expected the injected crash, got exit code {code}"

    def stop_all(self) -> None:
        for process in self._processes:
            if process.poll() is None:
                process.kill()
                process.wait()
        self._processes.clear()

    # --- data -------------------------------------------------------------------------

    async def _reset(self) -> None:
        async with self._engine.begin() as connection:
            await connection.execute(
                text(
                    "TRUNCATE outbox, processed_events, analytics_daily, notifications, "
                    "candidates CASCADE"
                )
            )

    async def _inject(self, events: list[Event]) -> None:
        for start in range(0, len(events), 1000):
            async with self._engine.begin() as connection:
                await outbox.add(connection, events[start : start + 1000])

    async def _number(self, query: str) -> int:
        async with self._engine.connect() as connection:
            return int(await connection.scalar(text(query)) or 0)

    async def counted(self) -> int:
        return await self._number("SELECT sum(count) FROM analytics_daily")

    async def _unpublished(self) -> int:
        return await self._number("SELECT count(*) FROM outbox WHERE published_at IS NULL")

    async def _consumed(self, group: str = ANALYTICS) -> None:
        """Wait until there is nothing left to deliver. What was counted by then is final, so
        a lost event shows as a count that is short, not as a wait that never ends."""

        async def done() -> bool:
            return await self._unpublished() == 0 and await caught_up(self.settings, group)

        await until(done, limit_s=TIMEOUT_S)

    # --- scenarios --------------------------------------------------------------------

    async def run(self, scenario: str, events: int, seed: int) -> Outcome:
        self.settings = pipeline_settings(self._database_url)
        rng = random.Random(seed)  # noqa: S311 - reproducible, not secret
        await self._reset()
        started = time.perf_counter()
        async with topics(self.settings):
            try:
                injected, counted, repeated = await SCENARIOS[scenario](self, events, rng)
                for topic in (JOB_TOPIC, APPLICATION_TOPIC):
                    group = NOTIFICATION if scenario == "C5" else ANALYTICS
                    if topic == APPLICATION_TOPIC or group == ANALYTICS:
                        assert await dead_letters(self.settings, topic, group) == []
            finally:
                self.stop_all()
        assert counted == injected, f"{scenario}: {injected} events, counted {counted}"
        return Outcome(scenario, injected, counted, repeated, time.perf_counter() - started)

    async def _crash_consumer(
        self, point: str, events: int, rng: random.Random
    ) -> tuple[int, int, int]:
        await self._inject(_events(events, rng))
        self.start("relay")
        await self.died(self.start("analytics", fault=f"{point}:{rng.randint(1, events - 1)}"))
        counted = await self.counted()
        offsets = sum((await committed(self.settings, ANALYTICS)).values())
        self.start("analytics")
        await self._consumed()
        # Counted but not committed when it died: delivered again, and not counted again.
        return events, await self.counted(), counted - offsets

    async def before_handling(self, events: int, rng: random.Random) -> tuple[int, int, int]:
        return await self._crash_consumer("consumer.received", events, rng)

    async def before_db_commit(self, events: int, rng: random.Random) -> tuple[int, int, int]:
        return await self._crash_consumer("consumer.before_db_commit", events, rng)

    async def before_offset_commit(self, events: int, rng: random.Random) -> tuple[int, int, int]:
        injected, counted, repeated = await self._crash_consumer(
            "consumer.after_db_commit", events, rng
        )
        assert repeated > 0, "the crash did not leave counted work uncommitted"
        return injected, counted, repeated

    async def relay_before_marking(self, events: int, rng: random.Random) -> tuple[int, int, int]:
        await self._inject(_events(events, rng))
        self.start("analytics")
        batch = rng.randint(1, max(1, events // BATCH_SIZE))
        await self.died(self.start("relay", fault=f"relay.after_publish:{batch}"))
        self.start("relay")
        await self._consumed()
        published = 0
        for topic in (JOB_TOPIC, APPLICATION_TOPIC):
            published += len(
                await messages(self.settings, self.settings.kafka_topic_prefix + topic)
            )
        assert published > events, "nothing was published twice"
        return events, await self.counted(), published - events

    async def after_notifying(self, events: int, rng: random.Random) -> tuple[int, int, int]:
        count = min(events, NOTIFICATIONS)
        candidates = [uuid4() for _ in range(count)]
        async with self._engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO candidates (id, owner_sub, profile_text, embedding, "
                    "model_version, skills_version, content_hash) VALUES (:id, 'chaos', 'x', "
                    "array_fill(0.5, ARRAY[384])::vector, 'm', 's', ''::bytea)"
                ),
                [{"id": candidate} for candidate in candidates],
            )
        await self._inject([_application(candidate, rng) for candidate in candidates])
        sent_before, calls_before = self._aws.emails_sent(), len(self._aws.invocations)
        self.start("relay")
        fault = f"notify.after_invoke:{rng.randint(1, count)}"
        await self.died(self.start("notification", fault=fault))
        self.start("notification")

        await self._consumed(NOTIFICATION)
        sent = await self._number("SELECT count(*) FROM notifications WHERE status = 'sent'")
        assert sent == count, f"{count} applications, {sent} recorded as sent"
        calls = len(self._aws.invocations) - calls_before
        assert calls > count, "the function was not called again"
        return count, self._aws.emails_sent() - sent_before, calls - count

    async def rebalance(self, events: int, rng: random.Random) -> tuple[int, int, int]:
        everything = _events(events, rng)
        consumers = [self.start("analytics") for _ in range(3)]
        self.start("relay")
        await self._inject(everything[: events // 2])

        async def under_way() -> bool:
            return await self.counted() > 0

        await until(under_way, limit_s=TIMEOUT_S)
        consumers[rng.randrange(3)].kill()  # SIGKILL: its partitions move to the others
        await self._inject(everything[events // 2 :])
        self.start("analytics")  # and move again when a replacement joins
        await self._consumed()
        return events, await self.counted(), 0


Scenario = Callable[[Chaos, int, random.Random], Awaitable[tuple[int, int, int]]]

SCENARIOS: dict[str, Scenario] = {
    "C1": Chaos.before_handling,
    "C2": Chaos.before_db_commit,
    "C3": Chaos.before_offset_commit,
    "C4": Chaos.relay_before_marking,
    "C5": Chaos.after_notifying,
    "C6": Chaos.rebalance,
}

DESCRIPTIONS = {
    "C1": "consumer dies with a message in hand, before handling it",
    "C2": "consumer dies before the database commit",
    "C3": "consumer dies after the database commit, before the offset commit",
    "C4": "relay dies after publishing, before marking the rows",
    "C5": "consumer dies after the Lambda call, before recording `sent`",
    "C6": "one of three consumers is killed, then replaced",
}


def _application(candidate_id: "object", rng: random.Random) -> Event:
    return new_event(
        EventType.APPLICATION_SUBMITTED,
        candidate_id=candidate_id,  # type: ignore[arg-type]
        job_id=rng.randint(1, 50),
        application_id=uuid4(),
    )


def _events(count: int, rng: random.Random) -> list[Event]:
    return [
        _application(uuid4(), rng)
        if rng.random() < 0.3
        else new_event(EventType.JOB_UPDATED, job_id=rng.randint(1, 50))
        for _ in range(count)
    ]
