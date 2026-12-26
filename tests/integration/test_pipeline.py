"""The event pipeline against a real Kafka, Postgres and Redis."""

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest
from aiokafka.errors import KafkaError
from httpx import ASGITransport, AsyncClient
from prometheus_client import REGISTRY
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from app.cache import keys
from app.cache.client import create_redis
from app.core.config import Settings
from app.db.session import create_engine
from app.events import outbox
from app.events.kafka import (
    ANALYTICS,
    INVALIDATOR,
    NOTIFICATION,
    create_consumer,
    create_producer,
)
from app.events.relay import LOCK_KEY, Relay
from app.events.replay import replay
from app.events.schemas import (
    APPLICATION_TOPIC,
    CANDIDATE_TOPIC,
    JOB_TOPIC,
    Event,
    EventType,
    new_event,
)
from app.ingest.pipeline import ingest_jobs
from app.main import create_app
from app.matching.skills import Vocabulary
from app.workers.analytics import Analytics
from app.workers.consuming import RETRIES, DeadLetters, Worker
from app.workers.invalidator import Invalidator
from tests.api import JOBS, auth, job_id, posting, purge_cache, put_profile
from tests.fake_lambda import FakeLambda, fake_lambda
from tests.fakes import FakeEncoder
from tests.pipeline import (
    caught_up,
    committed,
    counts,
    dead_letters,
    pipeline_settings,
    publish,
    publish_again,
    running,
    topics,
    until,
)
from tests.redis_proxy import RedisProxy

pytestmark = pytest.mark.integration


@pytest.fixture
async def settings(test_database_url: str) -> AsyncIterator[Settings]:
    settings = pipeline_settings(test_database_url)
    async with topics(settings):
        yield settings
    await purge_cache(settings)


@pytest.fixture
async def client(settings: Settings, engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    encoder = FakeEncoder()
    await ingest_jobs(engine, JOBS, encoder, Vocabulary.load())
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE outbox"))  # the import's own events
    app = create_app(settings, encoder=encoder)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLambda]:
    with fake_lambda() as fake:
        monkeypatch.setenv("AWS_ENDPOINT_URL_LAMBDA", fake.serve())
        yield fake


def job_event(number: int = 1) -> Event:
    return new_event(EventType.JOB_UPDATED, job_id=number)


async def record(engine: AsyncEngine, *events: Event) -> None:
    async with engine.begin() as connection:
        await outbox.add(connection, events)


async def unpublished(engine: AsyncEngine) -> int:
    async with engine.connect() as connection:
        query = text("SELECT count(*) FROM outbox WHERE published_at IS NULL")
        return int(await connection.scalar(query))


async def notification_status(engine: AsyncEngine) -> str | None:
    async with engine.connect() as connection:
        status: str | None = await connection.scalar(text("SELECT status FROM notifications"))
        return status


async def apply(client: AsyncClient, settings: Settings, engine: AsyncEngine) -> str:
    candidate = str(uuid4())
    await put_profile(client, settings, candidate)
    response = await client.post(
        "/v1/applications",
        json={"candidate_id": candidate, "job_id": await job_id(engine, "backend")},
        headers=auth(settings) | {"Idempotency-Key": "one"},
    )
    assert response.status_code == 201
    return candidate


# --- analytics ------------------------------------------------------------------------


async def test_writes_and_searches_are_counted_once_even_when_published_twice(
    client: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    candidate = await apply(client, settings, engine)
    for _ in range(3):  # one computed, two from the cache: all are searches
        await client.get(f"/v1/candidates/{candidate}/matches", headers=auth(settings))
    backend = await job_id(engine, "backend")
    expected = {("application.submitted", backend): 1, ("search.performed", 0): 3}

    async def counted() -> bool:
        return await counts(engine) == expected

    async with running("relay", settings), running("analytics", settings):
        await until(counted)

        await publish_again(engine)
        await until(lambda: _nothing_left(engine))
        await until(lambda: caught_up(settings, ANALYTICS))

        assert await counts(engine) == expected
    assert await dead_letters(settings, APPLICATION_TOPIC, ANALYTICS) == []


async def test_a_batch_counts_each_event_once_however_often_it_holds_it(
    engine: AsyncEngine,
) -> None:
    first, second = job_event(1), job_event(2)
    analytics = Analytics(engine)

    await analytics.handle_many([first, second, first])
    await analytics.handle_many([second, job_event(1)])  # one seen before, one new

    assert await counts(engine) == {("job.updated", 1): 2, ("job.updated", 2): 1}


async def _nothing_left(engine: AsyncEngine) -> bool:
    return await unpublished(engine) == 0


async def test_the_relay_marks_nothing_the_broker_did_not_acknowledge(
    engine: AsyncEngine,
) -> None:
    class Refusing:
        async def send(self, *_: object, **__: object) -> "asyncio.Future[None]":
            sent: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            sent.set_exception(KafkaError("no"))
            return sent

    await record(engine, job_event())

    with pytest.raises(KafkaError):
        await Relay(engine, Refusing()).publish_batch()

    assert await unpublished(engine) == 1


async def test_the_backlog_age_keeps_rising_while_publishing_hangs(engine: AsyncEngine) -> None:
    class Unreachable:
        async def send(self, *args: object, **kwargs: object) -> None:
            await asyncio.Event().wait()  # a broker that never answers

    async with engine.begin() as connection:
        await outbox.add(connection, [job_event(1)])
    relay = Relay(engine, Unreachable(), prefix="unused.")
    running_relay = asyncio.create_task(relay.run(asyncio.Event(), idle_s=0.05))
    try:

        async def has_aged() -> bool:
            age = REGISTRY.get_sample_value("outbox_oldest_unpublished_age_seconds")
            return age is not None and age > 0.5

        await until(has_aged, limit_s=10)
    finally:
        running_relay.cancel()
        await asyncio.gather(running_relay, return_exceptions=True)


async def test_only_one_relay_publishes_at_a_time(settings: Settings, engine: AsyncEngine) -> None:
    await record(engine, job_event(1), job_event(2))
    producer = create_producer(settings)
    await producer.start()
    try:
        relay = Relay(engine, producer, prefix=settings.kafka_topic_prefix)
        async with engine.begin() as other_relay:
            await other_relay.execute(select(func.pg_advisory_xact_lock(LOCK_KEY)))
            assert await relay.publish_batch() == 0
        assert await relay.publish_batch() == 2
        assert await relay.publish_batch() == 0
    finally:
        await producer.stop()


# --- retries and dead letters ---------------------------------------------------------


async def test_a_message_nobody_can_read_is_set_aside_and_the_rest_are_counted(
    settings: Settings, engine: AsyncEngine
) -> None:
    await publish(settings, JOB_TOPIC, b"not an event", job_event(5).encode())

    async with running("analytics", settings):
        await until(lambda: caught_up(settings, ANALYTICS))

    assert await counts(engine) == {("job.updated", 5): 1}
    [letter] = await dead_letters(settings, JOB_TOPIC, ANALYTICS)
    assert letter.value == b"not an event"
    assert dict(letter.headers)["reason"] == b"not a valid event"


@pytest.mark.parametrize(("failures", "dead"), [(2, 0), (100, 1)])
async def test_a_failing_handler_is_retried_and_only_then_dead_lettered(
    settings: Settings, failures: int, dead: int
) -> None:
    attempts: list[Event] = []
    given_up: list[Event] = []

    async def handle(event: Event) -> None:
        attempts.append(event)
        if len(attempts) <= failures:
            raise ValueError("flaky")

    async def give_up(event: Event) -> None:
        given_up.append(event)

    await publish(settings, JOB_TOPIC, job_event().encode())
    consumer, producer = create_consumer(settings, ANALYTICS), create_producer(settings)
    await consumer.start()
    await producer.start()
    try:
        letters = DeadLetters(producer, prefix=settings.kafka_topic_prefix, group=ANALYTICS)
        worker = Worker(
            consumer, letters, handle, group=ANALYTICS, give_up=give_up, backoff_s=0.001
        )

        async def handled() -> bool:
            await worker.step()
            return await caught_up(settings, ANALYTICS)

        await until(handled)
    finally:
        await consumer.stop()
        await producer.stop()

    assert len(attempts) == min(failures + 1, RETRIES + 1)
    assert (len(given_up), len(await dead_letters(settings, JOB_TOPIC, ANALYTICS))) == (dead, dead)


async def test_a_batch_that_fails_is_handled_one_by_one_to_find_the_bad_message(
    settings: Settings,
) -> None:
    handled: set[int] = set()

    async def handle(event: Event) -> None:
        if event.payload.job_id == 2:
            raise ValueError("this one")
        handled.add(event.payload.job_id or 0)

    async def handle_many(events: list[Event]) -> None:
        if any(event.payload.job_id == 2 for event in events):
            raise ValueError("somewhere in here")
        handled.update(event.payload.job_id or 0 for event in events)

    await publish(settings, JOB_TOPIC, *(job_event(n).encode() for n in (1, 2, 3)))
    consumer, producer = create_consumer(settings, ANALYTICS), create_producer(settings)
    await consumer.start()
    await producer.start()
    try:
        letters = DeadLetters(producer, prefix=settings.kafka_topic_prefix, group=ANALYTICS)
        worker = Worker(
            consumer, letters, handle, group=ANALYTICS, handle_many=handle_many, backoff_s=0.001
        )

        async def done() -> bool:
            await worker.step()
            return await caught_up(settings, ANALYTICS)

        await until(done)
    finally:
        await consumer.stop()
        await producer.stop()

    assert handled == {1, 3}
    [letter] = await dead_letters(settings, JOB_TOPIC, ANALYTICS)
    assert Event.model_validate_json(letter.value).payload.job_id == 2


async def test_slow_handling_commits_in_slices_and_handles_everything_once(
    settings: Settings,
) -> None:
    seen: list[int] = []

    async def slow(event: Event) -> None:
        await asyncio.sleep(0.05)
        seen.append(event.payload.job_id or 0)

    await publish(settings, JOB_TOPIC, *(job_event(n).encode() for n in range(1, 13)))
    consumer, producer = create_consumer(settings, ANALYTICS), create_producer(settings)
    await consumer.start()
    await producer.start()
    try:
        letters = DeadLetters(producer, prefix=settings.kafka_topic_prefix, group=ANALYTICS)
        worker = Worker(consumer, letters, slow, group=ANALYTICS, slice_s=0.1)
        progress: list[int] = []

        async def handled() -> bool:
            await worker.step()
            progress.append(sum((await committed(settings, ANALYTICS)).values()))
            return progress[-1] == 12

        await until(handled)
    finally:
        await consumer.stop()
        await producer.stop()

    assert sorted(seen) == list(range(1, 13))  # each once, despite the rewinding
    assert any(0 < offset < 12 for offset in progress)  # committed before the batch ended


async def test_a_database_outage_pauses_consumption_instead_of_dead_lettering(
    settings: Settings, engine: AsyncEngine
) -> None:
    proxy = RedisProxy(settings.database_url)
    await proxy.start()
    proxy.down()
    url = make_url(settings.database_url).set(host="127.0.0.1", port=proxy.port)
    through_proxy = create_engine(
        settings.model_copy(update={"database_url": url.render_as_string(hide_password=False)})
    )
    consumer, producer = create_consumer(settings, ANALYTICS), create_producer(settings)
    await consumer.start()
    await producer.start()
    stop = asyncio.Event()
    try:
        await publish(settings, JOB_TOPIC, *(job_event(n).encode() for n in range(20)))
        letters = DeadLetters(producer, prefix=settings.kafka_topic_prefix, group=ANALYTICS)
        worker = Worker(
            consumer, letters, Analytics(through_proxy).handle, group=ANALYTICS, backoff_s=0.05
        )
        task = asyncio.create_task(worker.run(stop))

        await asyncio.sleep(3)  # longer than the retries would take to give up
        assert await counts(engine) == {}
        assert await dead_letters(settings, JOB_TOPIC, ANALYTICS) == []
        assert await committed(settings, ANALYTICS) == {}

        proxy.up()
        await until(lambda: caught_up(settings, ANALYTICS))
        stop.set()
        await task
    finally:
        stop.set()
        await consumer.stop()
        await producer.stop()
        await through_proxy.dispose()
        await proxy.stop()

    assert sum((await counts(engine)).values()) == 20
    assert await dead_letters(settings, JOB_TOPIC, ANALYTICS) == []


# --- notifications --------------------------------------------------------------------


async def test_an_application_is_notified_once(
    client: AsyncClient, settings: Settings, engine: AsyncEngine, aws: FakeLambda
) -> None:
    with_lambda = settings.model_copy(update={"notify_lambda": "notify"})
    await apply(client, settings, engine)

    async def sent() -> bool:
        return await notification_status(engine) == "sent"

    async with running("relay", settings), running("notification", with_lambda):
        await until(sent)
        await publish_again(engine)
        await until(lambda: _nothing_left(engine))
        await until(lambda: caught_up(settings, NOTIFICATION))

        assert (len(aws.invocations), aws.emails_sent()) == (1, 1)

        # As if the consumer had died after the call and before writing `sent`.
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE notifications SET status = 'pending'"))
        await publish_again(engine)
        await until(sent)

    assert (len(aws.invocations), aws.emails_sent()) == (2, 1)  # called again, sent once


async def test_a_broken_function_ends_in_the_dead_letter_topic_and_can_be_replayed(
    client: AsyncClient, settings: Settings, engine: AsyncEngine, aws: FakeLambda
) -> None:
    with_lambda = settings.model_copy(update={"notify_lambda": "notify"})
    aws.failing = True
    await apply(client, settings, engine)

    async def failed() -> bool:
        dead = await dead_letters(settings, APPLICATION_TOPIC, NOTIFICATION)
        return await notification_status(engine) == "failed" and len(dead) == 1

    async def sent() -> bool:
        return await notification_status(engine) == "sent"

    async with running("relay", settings), running("notification", with_lambda):
        await until(failed)
        assert (len(aws.invocations), aws.emails_sent()) == (RETRIES + 1, 0)

        aws.failing = False
        assert await replay(settings, APPLICATION_TOPIC, NOTIFICATION, dry_run=True) == 1
        assert await replay(settings, APPLICATION_TOPIC, NOTIFICATION) == 1
        await until(sent)
        assert await replay(settings, APPLICATION_TOPIC, NOTIFICATION) == 0  # not twice

    assert aws.emails_sent() == 1


# --- cache invalidation ---------------------------------------------------------------


async def test_the_event_refreshes_the_cache_when_the_api_never_bumped(
    client: AsyncClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = str(uuid4())
    url = f"/v1/candidates/{candidate}/matches"
    await put_profile(client, settings, candidate)
    before = await client.get(url, headers=auth(settings))

    async def crashed_first(*_: object) -> None:
        """The API died between its commit and its bump."""

    monkeypatch.setattr(client.app.state.match_cache, "invalidate_candidate", crashed_first)  # type: ignore[attr-defined]
    await client.put(
        f"/v1/candidates/{candidate}/profile",
        json={"profile_text": "Product designer. Figma and Adobe Photoshop."},
        headers=auth(settings),
    )
    stale = await client.get(url, headers=auth(settings))
    assert (stale.headers["X-Cache"], stale.content) == ("hit", before.content)

    async with running("relay", settings), running("invalidator", settings):
        await until(lambda: _nothing_left(client.app.state.engine))  # type: ignore[attr-defined]
        await until(lambda: caught_up(settings, INVALIDATOR))

    fresh = await client.get(url, headers=auth(settings))
    assert fresh.headers["X-Cache"] == "miss"
    assert fresh.json()["matches"][0]["title"] == "Product Designer"


async def test_job_changes_are_coalesced_and_the_last_one_is_not_lost(settings: Settings) -> None:
    now = [1000.0]
    redis = create_redis(settings)
    consumer, producer = create_consumer(settings, INVALIDATOR), create_producer(settings)
    await consumer.start()
    await producer.start()
    corpus = keys.corpus_version_key(settings.cache_prefix)

    async def version() -> int:
        return int(await redis.get(corpus) or 0)

    try:
        invalidator = Invalidator(
            consumer,
            DeadLetters(producer, prefix=settings.kafka_topic_prefix, group=INVALIDATOR),
            redis,
            cache_prefix=settings.cache_prefix,
            window_s=30,
            clock=lambda: now[0],
        )

        published = 0

        async def consume(count: int) -> None:
            nonlocal published
            await publish(settings, JOB_TOPIC, *(job_event(n).encode() for n in range(count)))
            published += count

            async def all_taken() -> bool:
                await invalidator.step()
                taken = await committed(settings, INVALIDATOR) | invalidator.pending
                return sum(taken.values()) == published

            await until(all_taken)

        await consume(3)
        assert await version() == 1  # the first change does not wait
        # One to three: the others may arrive after that bump, inside its window.
        first = sum((await committed(settings, INVALIDATOR)).values())
        assert 1 <= first <= 3

        now[0] += 5
        await consume(50)
        assert await version() == 1  # inside the window
        assert sum((await committed(settings, INVALIDATOR)).values()) == first  # not committed

        now[0] += 30
        await invalidator.step()
        assert await version() == 2  # one bump for all that waited, with nothing new arriving
        assert sum((await committed(settings, INVALIDATOR)).values()) == 53
    finally:
        await consumer.stop()
        await producer.stop()
        await redis.aclose()


async def test_a_candidate_change_is_applied_at_once(settings: Settings) -> None:
    redis = create_redis(settings)
    candidate = uuid4()
    event = new_event(EventType.CANDIDATE_UPDATED, candidate_id=candidate)
    try:
        await publish(settings, CANDIDATE_TOPIC, event.encode())
        async with running("invalidator", settings):
            await until(lambda: caught_up(settings, INVALIDATOR))
        assert await redis.get(keys.candidate_version_key(settings.cache_prefix, candidate)) == b"1"
    finally:
        await redis.aclose()


# --- search events --------------------------------------------------------------------


async def test_a_missing_broker_does_not_slow_or_fail_reads(
    test_database_url: str, engine: AsyncEngine
) -> None:
    settings = pipeline_settings(test_database_url).model_copy(
        update={"kafka_bootstrap": "127.0.0.1:1"}
    )
    await ingest_jobs(
        engine, [posting("one", "Engineer", "Python.")], FakeEncoder(), Vocabulary.load()
    )
    app = create_app(settings, encoder=FakeEncoder())
    started = time.monotonic()
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            candidate = str(uuid4())
            await put_profile(client, settings, candidate)
            for _ in range(20):
                response = await client.get(
                    f"/v1/candidates/{candidate}/matches", headers=auth(settings)
                )
                assert response.status_code == 200
    assert time.monotonic() - started < 10  # including shutting down
    await purge_cache(settings)
