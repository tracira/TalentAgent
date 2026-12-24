"""What is published to Kafka (docs/adr/0005).

Payloads carry ids only: no profile text or other personal data reaches the outbox, Kafka or
a dead-letter topic. Changes must be backward compatible: new fields are optional, and
consumers ignore fields they do not know. schema.v1.json is the contract; a test compares
it with these models.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, model_validator

from app.core.logging import request_id_var

JOB_TOPIC = "talent.job.v1"
CANDIDATE_TOPIC = "talent.candidate.v1"
APPLICATION_TOPIC = "talent.application.v1"
SEARCH_TOPIC = "talent.search.v1"
TOPICS = (JOB_TOPIC, CANDIDATE_TOPIC, APPLICATION_TOPIC, SEARCH_TOPIC)


class EventType(StrEnum):
    JOB_CREATED = "job.created"
    JOB_UPDATED = "job.updated"
    JOB_CLOSED = "job.closed"
    JOB_REOPENED = "job.reopened"
    CANDIDATE_UPDATED = "candidate.updated"
    CANDIDATE_DELETED = "candidate.deleted"
    APPLICATION_SUBMITTED = "application.submitted"
    SEARCH_PERFORMED = "search.performed"


class Payload(BaseModel):
    job_id: int | None = None
    candidate_id: UUID | None = None
    application_id: UUID | None = None


class Event(BaseModel):
    event_id: UUID
    event_type: EventType
    schema_version: Literal[1] = 1
    occurred_at: AwareDatetime  # when it happened; analytics files it under this day
    trace_id: str | None = None  # the request id, when an API request caused it
    payload: Payload

    @model_validator(mode="after")
    def _has_the_ids_its_type_needs(self) -> Self:
        for name in _ROUTES[self.event_type][2]:
            if getattr(self.payload, name) is None:
                raise ValueError(f"{self.event_type} needs payload.{name}")
        return self

    @property
    def topic(self) -> str:
        return _ROUTES[self.event_type][0]

    @property
    def key(self) -> str:
        """Events with one key share a partition, so they are consumed in order."""
        return str(getattr(self.payload, _ROUTES[self.event_type][1]))

    def encode(self) -> bytes:
        return self.model_dump_json().encode()


# event type -> (topic, the payload field that is the key, the fields it must have)
_JOB = (JOB_TOPIC, "job_id", ("job_id",))
_CANDIDATE = (CANDIDATE_TOPIC, "candidate_id", ("candidate_id",))
_ROUTES: dict[EventType, tuple[str, str, tuple[str, ...]]] = {
    EventType.JOB_CREATED: _JOB,
    EventType.JOB_UPDATED: _JOB,
    EventType.JOB_CLOSED: _JOB,
    EventType.JOB_REOPENED: _JOB,
    EventType.CANDIDATE_UPDATED: _CANDIDATE,
    EventType.CANDIDATE_DELETED: _CANDIDATE,
    EventType.APPLICATION_SUBMITTED: (
        APPLICATION_TOPIC,
        "candidate_id",
        ("application_id", "candidate_id", "job_id"),
    ),
    EventType.SEARCH_PERFORMED: (SEARCH_TOPIC, "candidate_id", ("candidate_id",)),
}


def new_event(
    event_type: EventType,
    *,
    job_id: int | None = None,
    candidate_id: UUID | None = None,
    application_id: UUID | None = None,
) -> Event:
    return Event(
        event_id=uuid4(),
        event_type=event_type,
        occurred_at=datetime.now(UTC),
        trace_id=request_id_var.get(),
        payload=Payload(job_id=job_id, candidate_id=candidate_id, application_id=application_id),
    )
