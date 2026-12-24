"""The dashboards and alerts must ask for metrics that exist, and every alert must lead somewhere.

A renamed metric would otherwise leave an empty panel and an alert that never fires.
"""

import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
import yaml  # type: ignore[import-untyped]
from prometheus_client import REGISTRY
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool

from app.core import metrics  # noqa: F401 - registers the application's metrics

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "deploy" / "prometheus" / "alerts.yml"
RULE_TESTS = ROOT / "deploy" / "prometheus" / "alerts_test.yml"
DASHBOARDS = sorted((ROOT / "deploy" / "grafana" / "dashboards").glob("*.json"))

# What Prometheus, its rules and the Kafka exporter provide.
ELSEWHERE = {
    "up",
    "ALERTS",
    "group:kafka_consumergroup_lag:sum",
    "kafka_consumergroup_lag",
    "kafka_topic_partition_current_offset",
    "kafka_topic_partition_oldest_offset",
}
_SUFFIXES = {
    "counter": ("_total",),
    "gauge": ("",),
    "histogram": ("_bucket", "_count", "_sum"),
}
_OPERATORS = {"and", "or", "unless", "bool", "on", "ignoring", "group_left", "group_right"}


def exposed() -> set[str]:
    names = set(ELSEWHERE)
    for family in REGISTRY.collect():
        names |= {family.name + suffix for suffix in _SUFFIXES.get(family.type, ("",))}
    return names


def asked_for(expr: str) -> set[str]:
    """The metric names in a PromQL expression."""
    bare = re.sub(r'"[^"]*"', "", expr)
    bare = re.sub(r"\{[^}]*\}|\[[^\]]*\]", "", bare)
    bare = re.sub(r"\b(by|without)\s*\([^)]*\)", "", bare)
    names = re.findall(r"(?<![\w:.])([A-Za-z_][\w:]*)(?![\w:])(?!\s*\()", bare)
    return set(names) - _OPERATORS


def rules() -> list[dict[str, object]]:
    groups = yaml.safe_load(RULES.read_text())["groups"]
    return [rule for group in groups for rule in group["rules"]]


def queries() -> list[tuple[str, str]]:
    found = [(str(r.get("alert", r.get("record"))), str(r["expr"])) for r in rules()]
    for path in DASHBOARDS:
        for panel in json.loads(path.read_text())["panels"]:
            found += [(f"{path.stem}: {panel['title']}", t["expr"]) for t in panel["targets"]]
    return found


def test_the_reader_of_expressions_finds_metric_names() -> None:
    expr = 'sum by (le) (rate(a_bucket{route="/x/{id}"}[2m])) > 0.1 and up == 0'
    assert asked_for(expr) == {"a_bucket", "up"}


@pytest.mark.parametrize(("where", "expr"), queries(), ids=[where for where, _ in queries()])
def test_every_metric_asked_for_exists(where: str, expr: str) -> None:
    assert asked_for(expr) - exposed() == set(), where


def test_there_are_three_dashboards() -> None:
    assert [path.stem for path in DASHBOARDS] == ["api", "cache", "pipeline"]


def test_every_alert_has_a_runbook_and_a_test() -> None:
    tested = RULE_TESTS.read_text()
    alerts = [rule for rule in rules() if "alert" in rule]
    assert len(alerts) == 6
    for rule in alerts:
        name, notes = rule["alert"], rule["annotations"]
        assert isinstance(notes, dict)
        assert (ROOT / notes["runbook"]).is_file(), name
        assert f'alertname="{name}"' in tested, f"{name} is never shown to fire"


def test_a_failed_reconnection_does_not_lower_the_pool_gauge() -> None:
    down = False

    def connect() -> sqlite3.Connection:
        if down:
            raise sqlite3.OperationalError("the database is down")
        return sqlite3.connect(":memory:")

    engine = create_engine("sqlite://", creator=connect, poolclass=QueuePool)
    metrics.track_pool(cast(AsyncEngine, SimpleNamespace(sync_engine=engine)))
    before = REGISTRY.get_sample_value("db_pool_in_use")
    with engine.connect() as connection:
        connection.invalidate()  # as after a failed pre-ping: the pooled record must reconnect
    down = True
    # SQLAlchemy reports a checkin, and no checkout, for each of these.
    for _ in range(3):
        with pytest.raises(OperationalError):
            engine.connect()
    assert REGISTRY.get_sample_value("db_pool_in_use") == before
