from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.db.session import create_engine
from tests.database import throwaway_database


@pytest.fixture(scope="session")
def test_database_url() -> Iterator[str]:
    with throwaway_database() as url:
        yield url


@pytest.fixture
async def engine(test_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(Settings(database_url=test_database_url), statement_timeout_ms=30_000)
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE jobs, candidates, skills, outbox, processed_events, analytics_daily, "
                "notifications CASCADE"
            )
        )
    yield engine
    await engine.dispose()
