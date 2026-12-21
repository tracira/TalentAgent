from collections import defaultdict

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Base
from app.embeddings.spec import EMBEDDING_DIM

pytestmark = pytest.mark.integration

ZERO_VECTOR = "[" + ",".join(["0.5"] * EMBEDDING_DIM) + "]"


async def test_models_match_the_migrated_schema(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT table_name, column_name, is_nullable = 'YES' "
                "FROM information_schema.columns WHERE table_schema = 'public'"
            )
        )
        in_db: dict[str, dict[str, bool]] = defaultdict(dict)
        for table, column, nullable in result:
            in_db[table][column] = nullable

    for table in Base.metadata.sorted_tables:
        in_model = {column.name: column.nullable for column in table.columns}
        # Same column names and nullability; the database may have extra generated columns.
        assert in_model.items() <= in_db[table.name].items(), table.name
    assert set(in_db["jobs"]) - set(Base.metadata.tables["jobs"].columns.keys()) == {"search"}


async def test_every_table_the_plan_names_exists(engine: AsyncEngine) -> None:
    tables = (
        "skills",
        "jobs",
        "candidates",
        "applications",
        "outbox",
        "processed_events",
        "analytics_daily",
        "notifications",
    )
    async with engine.connect() as connection:
        for table in tables:
            assert await connection.scalar(text(f"SELECT count(*) FROM {table}")) == 0  # noqa: S608


async def test_jobs_have_a_cosine_hnsw_index(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        definition = await connection.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'jobs_embedding_hnsw'")
        )

    assert definition is not None
    assert "USING hnsw" in definition and "vector_cosine_ops" in definition


async def test_job_status_is_constrained(engine: AsyncEngine) -> None:
    insert = text(
        "INSERT INTO jobs (external_id, source, title, company, description, status, embedding, "
        "model_version, skills_version, content_hash) VALUES "
        "(:id, 'test', 't', 'c', 'd', :status, CAST(:embedding AS vector), 'm', 's', "
        "decode('00', 'hex'))"
    )
    async with engine.begin() as connection:
        await connection.execute(insert, {"id": "ok", "status": "closed", "embedding": ZERO_VECTOR})
    with pytest.raises(IntegrityError, match="jobs_status_check"):
        async with engine.begin() as connection:
            await connection.execute(
                insert, {"id": "bad", "status": "bogus", "embedding": ZERO_VECTOR}
            )
