"""Table definitions for the rows the application writes.

The schema itself lives in migrations/. tests/integration/test_schema.py checks
that these definitions and the migrated database agree.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import BigInteger, Boolean, DateTime, Identity, Integer, LargeBinary, Text, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.embeddings.spec import EMBEDDING_DIM


class Base(DeclarativeBase):
    pass


class Skill(Base):
    __tablename__ = "skills"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text, unique=True)
    category: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    external_id: Mapped[str] = mapped_column(Text, unique=True)
    title: Mapped[str] = mapped_column(Text)
    company: Mapped[str] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)
    remote: Mapped[bool] = mapped_column(Boolean, server_default="false")
    description: Mapped[str] = mapped_column(Text)
    skill_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), server_default="{}")
    status: Mapped[str] = mapped_column(Text, server_default="open")
    embedding: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM))
    model_version: Mapped[str] = mapped_column(Text)
    skills_version: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[bytes] = mapped_column(LargeBinary)
    source: Mapped[str] = mapped_column(Text)  # "greenhouse:anthropic", "kaggle-linkedin"
    url: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # `search` (generated tsvector) is deliberately absent: it is never written.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Candidate(Base):
    __tablename__ = "candidates"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    owner_sub: Mapped[str] = mapped_column(Text)
    profile_text: Mapped[str] = mapped_column(Text)
    skill_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), server_default="{}")
    embedding: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM))
    model_version: Mapped[str] = mapped_column(Text)
    skills_version: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[bytes] = mapped_column(LargeBinary)
    profile_version: Mapped[int] = mapped_column(BigInteger, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    candidate_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    job_id: Mapped[int] = mapped_column(BigInteger)
    idempotency_key: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
