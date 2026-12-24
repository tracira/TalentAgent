import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.events import faults
from app.events.schemas import (
    APPLICATION_TOPIC,
    CANDIDATE_TOPIC,
    JOB_TOPIC,
    SEARCH_TOPIC,
    Event,
    EventType,
    Payload,
    new_event,
)

SCHEMA = Path(__file__).resolve().parents[2] / "app" / "events" / "schema.v1.json"

# A message as version 1 wrote it. It must stay readable for as long as the topic is v1.
V1_MESSAGE = {
    "event_id": "0b0f6f0e-8f1f-4f4a-9d2a-6f2f0f9b9c11",
    "event_type": "application.submitted",
    "schema_version": 1,
    "occurred_at": "2026-12-19T10:00:00Z",
    "trace_id": "abc",
    "payload": {
        "application_id": "6f2f0f9b-9c11-4f4a-9d2a-0b0f6f0e8f1f",
        "candidate_id": "9d2a0b0f-6f0e-4f4a-8f1f-6f2f0f9b9c11",
        "job_id": 7,
    },
}


def test_the_schema_file_matches_the_models() -> None:
    assert json.loads(SCHEMA.read_text()) == Event.model_json_schema()


def test_a_version_1_message_is_still_read() -> None:
    event = Event.model_validate_json(json.dumps(V1_MESSAGE))
    assert (event.event_type, event.payload.job_id) == (EventType.APPLICATION_SUBMITTED, 7)


def test_fields_added_later_are_ignored_by_older_consumers() -> None:
    newer = V1_MESSAGE | {"added_later": 1, "payload": {**V1_MESSAGE["payload"], "also": 2}}  # type: ignore[dict-item]
    assert Event.model_validate(newer).payload.job_id == 7


def test_payloads_can_only_hold_ids() -> None:
    # Profile text must not reach the outbox, Kafka or a dead-letter topic.
    assert set(Payload.model_fields) == {"job_id", "candidate_id", "application_id"}


@pytest.mark.parametrize(
    ("event_type", "ids", "topic", "key"),
    [
        (EventType.JOB_CLOSED, {"job_id": 5}, JOB_TOPIC, "job_id"),
        (EventType.CANDIDATE_DELETED, {"candidate_id": uuid4()}, CANDIDATE_TOPIC, "candidate_id"),
        (
            EventType.APPLICATION_SUBMITTED,
            {"candidate_id": uuid4(), "job_id": 5, "application_id": uuid4()},
            APPLICATION_TOPIC,
            "candidate_id",
        ),
        (EventType.SEARCH_PERFORMED, {"candidate_id": uuid4()}, SEARCH_TOPIC, "candidate_id"),
    ],
)
def test_each_type_has_a_topic_and_a_key(
    event_type: EventType, ids: dict[str, object], topic: str, key: str
) -> None:
    event = new_event(event_type, **ids)  # type: ignore[arg-type]
    assert (event.topic, event.key) == (topic, str(ids[key]))
    assert Event.model_validate_json(event.encode()) == event


def test_an_event_without_its_ids_is_refused() -> None:
    with pytest.raises(ValidationError, match="needs payload.job_id"):
        new_event(EventType.JOB_CREATED)


def test_every_type_is_routed() -> None:
    ids = {"job_id": 1, "candidate_id": uuid4(), "application_id": uuid4()}
    for event_type in EventType:
        assert new_event(event_type, **ids).topic  # type: ignore[arg-type]


def _deaths(monkeypatch: pytest.MonkeyPatch, spec: str | None, hits: int) -> int:
    died: list[int] = []
    monkeypatch.setattr("os._exit", died.append)
    monkeypatch.setattr(faults, "_hits", type(faults._hits)())
    if spec is None:
        monkeypatch.delenv("FAULT_POINT", raising=False)
    else:
        monkeypatch.setenv("FAULT_POINT", spec)
    for _ in range(hits):
        faults.fault("here")
    return len(died)


def test_a_fault_fires_only_where_and_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TA_ENVIRONMENT", "ci")
    assert _deaths(monkeypatch, None, 3) == 0
    assert _deaths(monkeypatch, "elsewhere", 3) == 0
    assert _deaths(monkeypatch, "here", 1) == 1
    assert _deaths(monkeypatch, "here:3", 2) == 0
    assert _deaths(monkeypatch, "here:3", 3) == 1


def test_faults_are_off_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TA_ENVIRONMENT", "prod")
    assert _deaths(monkeypatch, "here", 3) == 0
