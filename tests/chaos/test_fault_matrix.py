"""One round of the fault matrix at a small size. `make chaos` runs it in full."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.chaos.harness import DESCRIPTIONS, SCENARIOS, Chaos
from tests.fake_lambda import FakeLambda, fake_lambda

pytestmark = pytest.mark.integration

EVENTS = int(os.environ.get("CHAOS_EVENTS", "600"))


@pytest.fixture
def aws() -> Iterator[FakeLambda]:
    with fake_lambda() as fake:
        yield fake


@pytest.mark.parametrize("scenario", list(SCENARIOS), ids=lambda s: f"{s}: {DESCRIPTIONS[s]}")
async def test_nothing_is_counted_twice_or_lost(
    scenario: str,
    test_database_url: str,
    engine: AsyncEngine,
    aws: FakeLambda,
    tmp_path: Path,
) -> None:
    chaos = Chaos(test_database_url, engine, aws, aws.serve(), tmp_path)

    outcome = await chaos.run(scenario, EVENTS, seed=1)

    assert outcome.counted == outcome.events
