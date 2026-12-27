"""The SQL behind the API. Each function runs on the caller's connection and transaction."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Row, Text, cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.models import Application, Candidate, Job

type AnyRow = Row[*tuple[Any, ...]]


async def get_candidate(connection: AsyncConnection, candidate_id: UUID) -> AnyRow | None:
    query = select(
        Candidate.owner_sub,
        Candidate.profile_text,
        Candidate.skill_ids,
        cast(Candidate.embedding, Text).label("embedding"),  # only ever sent back to a search
        Candidate.model_version,
        Candidate.skills_version,
        Candidate.content_hash,
        Candidate.profile_version,
    ).where(Candidate.id == candidate_id)
    return (await connection.execute(query)).one_or_none()


async def upsert_candidate(connection: AsyncConnection, values: dict[str, Any]) -> int | None:
    """Insert or replace a profile; returns the new profile_version.

    None means the id belongs to another owner: the update's WHERE makes that check part of
    the write, so two subjects racing for one id cannot both succeed.
    """
    insert = pg_insert(Candidate).values(values)
    changed = [
        "profile_text",
        "skill_ids",
        "embedding",
        "model_version",
        "skills_version",
        "content_hash",
    ]
    statement = insert.on_conflict_do_update(
        index_elements=[Candidate.id],
        set_={name: insert.excluded[name] for name in changed}
        | {"profile_version": Candidate.profile_version + 1, "updated_at": func.now()},
        where=Candidate.owner_sub == insert.excluded.owner_sub,
    ).returning(Candidate.profile_version)
    version: int | None = await connection.scalar(statement)
    return version


async def delete_candidate(connection: AsyncConnection, candidate_id: UUID, owner: str) -> bool:
    """Removes the profile and, by cascade, its applications."""
    statement = delete(Candidate).where(Candidate.id == candidate_id, Candidate.owner_sub == owner)
    return (await connection.execute(statement)).rowcount == 1


_JOB_COLUMNS = (
    Job.id,
    Job.external_id,
    Job.title,
    Job.company,
    Job.location,
    Job.remote,
    Job.url,
    Job.status,
    Job.description,
    Job.skill_ids,
)


async def insert_job(connection: AsyncConnection, record: dict[str, Any]) -> AnyRow:
    statement = pg_insert(Job).values(record).returning(*_JOB_COLUMNS)
    return (await connection.execute(statement)).one()


async def lock_job(connection: AsyncConnection, job_id: int) -> AnyRow | None:
    """The row, locked until the transaction ends, so concurrent edits queue up."""
    query = select(*_JOB_COLUMNS).where(Job.id == job_id).with_for_update()
    return (await connection.execute(query)).one_or_none()


async def get_job(connection: AsyncConnection, job_id: int) -> AnyRow | None:
    query = select(*_JOB_COLUMNS).where(Job.id == job_id)
    return (await connection.execute(query)).one_or_none()


async def update_job(connection: AsyncConnection, job_id: int, values: dict[str, Any]) -> AnyRow:
    statement = (
        update(Job)
        .where(Job.id == job_id)
        .values(values | {"updated_at": func.now()})
        .returning(*_JOB_COLUMNS)
    )
    return (await connection.execute(statement)).one()


async def job_status_for_share(connection: AsyncConnection, job_id: int) -> str | None:
    """Holds a share lock: the job cannot be closed until this transaction ends."""
    query = select(Job.status).where(Job.id == job_id).with_for_update(read=True)
    status: str | None = await connection.scalar(query)
    return status


_APPLICATION_COLUMNS = (
    Application.id,
    Application.candidate_id,
    Application.job_id,
    Application.created_at,
)


async def application_by_key(
    connection: AsyncConnection, candidate_id: UUID, key: str
) -> AnyRow | None:
    query = select(*_APPLICATION_COLUMNS).where(
        Application.candidate_id == candidate_id, Application.idempotency_key == key
    )
    return (await connection.execute(query)).one_or_none()


async def insert_application(
    connection: AsyncConnection, candidate_id: UUID, job_id: int, key: str
) -> AnyRow | None:
    """None when a unique constraint already holds: same key, or same candidate and job."""
    statement = (
        pg_insert(Application)
        .values(id=uuid4(), candidate_id=candidate_id, job_id=job_id, idempotency_key=key)
        .on_conflict_do_nothing()
        .returning(*_APPLICATION_COLUMNS)
    )
    return (await connection.execute(statement)).one_or_none()
