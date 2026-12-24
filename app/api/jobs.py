"""Writing job postings. Admin only.

Jobs added here have source "manual", which the daily sync never touches. A synced job can
be edited too, but the next sync overwrites its text with what the company's board says. A
job closed here stays closed: the sync only reopens jobs that it closed itself.
"""

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Request

from app.api.deps import off_loop
from app.api.schemas import JobIn, JobOut, JobPatch
from app.core.problems import ProblemError
from app.core.security import AdminPrincipal
from app.db import repositories as repo
from app.db.repositories import AnyRow
from app.events import outbox
from app.events.schemas import EventType, new_event
from app.ingest.clean import CleanJob, clean_text
from app.ingest.pipeline import build_job_records
from app.matching.skills import Vocabulary

router = APIRouter(prefix="/v1/jobs", tags=["jobs"])

_TEXT_FIELDS = ("title", "company", "location", "remote", "description")


def _job_out(row: AnyRow, vocab: Vocabulary) -> JobOut:
    return JobOut(
        id=row.id,
        external_id=row.external_id,
        title=row.title,
        company=row.company,
        location=row.location,
        remote=row.remote,
        url=row.url,
        status=row.status,
        skills=vocab.names(row.skill_ids),
    )


def _clean_job(external_id: str, fields: dict[str, Any]) -> CleanJob:
    """The same cleaning as imported jobs: markup and control characters removed."""
    title = " ".join(clean_text(fields["title"]).split())
    company = " ".join(clean_text(fields["company"]).split())
    description = clean_text(fields["description"])
    if not (title and company and description):
        raise ProblemError(422, "title, company and description must contain text.")
    location = " ".join(clean_text(fields["location"] or "").split()) or None
    url = str(fields["url"]) if fields["url"] else None
    return CleanJob(external_id, title, company, location, description, fields["remote"], url)


@router.post("", status_code=201)
async def create_job(body: JobIn, _: AdminPrincipal, request: Request) -> JobOut:
    state = request.app.state
    job = _clean_job(f"manual:{uuid4().hex}", body.model_dump())
    records = await off_loop(request, build_job_records, [job], state.encoder, state.vocab)
    async with state.engine.begin() as connection:
        row = await repo.insert_job(connection, records[0])
        await outbox.add(connection, [new_event(EventType.JOB_CREATED, job_id=row.id)])
    await state.match_cache.invalidate_corpus()  # after the commit
    return _job_out(row, state.vocab)


@router.patch("/{job_id}")
async def update_job(job_id: int, body: JobPatch, _: AdminPrincipal, request: Request) -> JobOut:
    state = request.app.state
    changes = body.model_dump(exclude_unset=True)
    status = changes.pop("status", None)

    async with state.engine.begin() as connection:
        current = await repo.lock_job(connection, job_id)
        if current is None:
            raise ProblemError(404, "No such job.")

        values: dict[str, Any] = {}
        fields = {name: getattr(current, name) for name in (*_TEXT_FIELDS, "url")}
        job = _clean_job(current.external_id, fields | changes)
        if any(getattr(job, name) != getattr(current, name) for name in _TEXT_FIELDS):
            records = await off_loop(request, build_job_records, [job], state.encoder, state.vocab)
            values = records[0]
            del values["external_id"], values["source"]
        elif job.url != current.url:
            values = {"url": job.url}
        if status is not None and status != current.status:
            # closed_at stays NULL: it marks closures made by the sync, which may undo them.
            values |= {"status": status, "closed_at": None}

        row = current
        if values:
            row = await repo.update_job(connection, job_id, values)
            kind = EventType.JOB_UPDATED
            if "status" in values:
                closed = values["status"] == "closed"
                kind = EventType.JOB_CLOSED if closed else EventType.JOB_REOPENED
            await outbox.add(connection, [new_event(kind, job_id=job_id)])
    await state.match_cache.invalidate_corpus()
    return _job_out(row, state.vocab)
