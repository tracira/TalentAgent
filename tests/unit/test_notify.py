"""The Lambda function and the code that calls it. No services: AWS is faked in process."""

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

from app.events.schemas import EventType, new_event
from app.workers.notifier import LambdaNotifier, NotifyError, lambda_client
from tests.fake_lambda import FakeLambda, fake_lambda


@pytest.fixture
def aws() -> Iterator[FakeLambda]:
    with fake_lambda() as fake:
        yield fake


def request(event_id: str | None = None) -> dict[str, Any]:
    return {
        "event_id": event_id or str(uuid4()),
        "candidate_id": str(uuid4()),
        "job_id": 7,
        "application_id": str(uuid4()),
    }


def test_a_repeated_event_sends_one_email(aws: FakeLambda) -> None:
    event = request()

    first, second = aws.invoke(event), aws.invoke(event)

    assert first == second  # answered from the record, not by sending again
    assert aws.emails_sent() == 1


def test_different_events_each_send(aws: FakeLambda) -> None:
    aws.invoke(request())
    aws.invoke(request())
    assert aws.emails_sent() == 2


def test_a_failed_send_is_not_remembered(aws: FakeLambda) -> None:
    event = request()
    aws.verify_sender(verified=False)
    with pytest.raises(Exception, match="not verified"):
        aws.invoke(event)

    aws.verify_sender()
    aws.invoke(event)

    assert aws.emails_sent() == 1


def test_an_event_without_an_id_sends_nothing(aws: FakeLambda) -> None:
    event = request()
    del event["event_id"]
    with pytest.raises(Exception, match="(?i)idempotency"):
        aws.invoke(event)
    assert aws.emails_sent() == 0


async def test_the_notifier_calls_the_function_with_boto3(
    aws: FakeLambda, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_LAMBDA", aws.serve())
    notifier = LambdaNotifier(lambda_client(), "notify")
    event = new_event(
        EventType.APPLICATION_SUBMITTED, candidate_id=uuid4(), job_id=7, application_id=uuid4()
    )

    await notifier.send(event)

    assert aws.invocations[0]["event_id"] == str(event.event_id)
    assert aws.emails_sent() == 1

    aws.failing = True  # the HTTP status is still 200
    with pytest.raises(NotifyError, match="Unhandled"):
        await notifier.send(event)


async def test_an_unreachable_lambda_is_not_mistaken_for_a_database_outage(
    aws: FakeLambda, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_LAMBDA", "http://127.0.0.1:1")
    event = new_event(
        EventType.APPLICATION_SUBMITTED, candidate_id=uuid4(), job_id=7, application_id=uuid4()
    )

    with pytest.raises(NotifyError) as raised:
        await LambdaNotifier(lambda_client(), "notify").send(event)

    assert not isinstance(raised.value, OSError)
