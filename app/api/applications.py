"""Applying to a job, safe to retry.

The client sends an `Idempotency-Key`. Repeating a request with the same key returns the
application it already made (200) instead of making another, even if the job has since
closed. The database's unique constraints make this hold under concurrent retries.
"""

from typing import Annotated

from fastapi import APIRouter, Header, Request, Response

from app.api.schemas import ApplicationIn, ApplicationOut
from app.core.problems import ProblemError
from app.core.security import CurrentPrincipal
from app.db import repositories as repo
from app.db.repositories import AnyRow
from app.events import outbox
from app.events.schemas import EventType, new_event

router = APIRouter(prefix="/v1/applications", tags=["applications"])


def _out(row: AnyRow) -> ApplicationOut:
    return ApplicationOut(
        id=row.id, candidate_id=row.candidate_id, job_id=row.job_id, created_at=row.created_at
    )


def _replay(row: AnyRow, body: ApplicationIn, response: Response) -> ApplicationOut:
    if row.job_id != body.job_id:
        raise ProblemError(422, "This Idempotency-Key was already used for a different job.")
    response.status_code = 200
    return _out(row)


@router.post("", status_code=201)
async def apply(
    body: ApplicationIn,
    principal: CurrentPrincipal,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=200, pattern=r"^[!-~]+$")],
) -> ApplicationOut:
    async with request.app.state.engine.begin() as connection:
        candidate = await repo.get_candidate(connection, body.candidate_id)
        if candidate is None or candidate.owner_sub != principal.sub:
            raise ProblemError(404, "No such candidate.")
        if previous := await repo.application_by_key(
            connection, body.candidate_id, idempotency_key
        ):
            return _replay(previous, body, response)

        status = await repo.job_status_for_share(connection, body.job_id)
        if status is None:
            raise ProblemError(404, "No such job.")
        if status != "open":
            raise ProblemError(409, "This job is no longer open.")

        created = await repo.insert_application(
            connection, body.candidate_id, body.job_id, idempotency_key
        )
        if created is not None:
            submitted = new_event(
                EventType.APPLICATION_SUBMITTED,
                application_id=created.id,
                candidate_id=created.candidate_id,
                job_id=created.job_id,
            )
            await outbox.add(connection, [submitted])
            return _out(created)
        # A concurrent request got there first. Was it this same one, retried?
        if previous := await repo.application_by_key(
            connection, body.candidate_id, idempotency_key
        ):
            return _replay(previous, body, response)
        raise ProblemError(409, "This candidate has already applied to this job.")
