"""Prometheus metrics.

With several Uvicorn workers, set PROMETHEUS_MULTIPROC_DIR to an empty directory before
starting; otherwise each scrape sees only the worker that happened to answer it.
"""

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import ConnectionPoolEntry

# 0.045 is the latency target of the match endpoint, so it is a bucket edge.
_BUCKETS = (0.001, 0.002, 0.003, 0.005, 0.0075, 0.01, 0.015, 0.025, 0.045, 0.1, 0.25, 0.5, 1, 2.5)
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})

HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "Time to answer an HTTP request.",
    ["route", "method", "status"],
    buckets=_BUCKETS,
)
STAGE_DURATION = Histogram(
    "match_stage_duration_seconds",
    "Time spent in one stage of a match request.",
    ["stage"],
    buckets=_BUCKETS,
)
CACHE_REQUESTS = Counter(
    "cache_requests_total",
    "Match requests by what the cache did; error means Redis was skipped or unreachable.",
    ["result"],
)
DB_POOL_IN_USE = Gauge(
    "db_pool_in_use", "Database connections checked out.", multiprocess_mode="livesum"
)
OUTBOX_PUBLISHED = Counter("outbox_published_total", "Events the relay has published.")
OUTBOX_AGE = Gauge(
    "outbox_oldest_unpublished_age_seconds",
    "How long the oldest unpublished event has been waiting.",
    multiprocess_mode="max",
)
EVENTS_HANDLED = Counter("events_handled_total", "Messages a consumer finished.", ["consumer"])
DLQ_MESSAGES = Counter(
    "dlq_messages_total", "Messages written to a dead-letter topic.", ["consumer"]
)
SEARCH_EVENTS_DROPPED = Counter(
    "search_events_dropped_total", "Search events that never reached Kafka."
)


def observe_request(route: str, method: str, status: int, seconds: float) -> None:
    # Labels come from a fixed set; a client cannot create new time series.
    method = method if method in _METHODS else "OTHER"
    HTTP_DURATION.labels(route, method, str(status)).observe(seconds)


def count_cache(result: str) -> None:
    CACHE_REQUESTS.labels("error" if result == "bypass" else result).inc()


@contextmanager
def stage(name: str) -> Iterator[None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        STAGE_DURATION.labels(name).observe(time.perf_counter() - started)


def track_pool(engine: AsyncEngine) -> None:
    # A connection that cannot be reopened is checked in without ever having been checked out, so
    # each pool record remembers whether it was counted.
    def checked_out(_connection: Any, record: ConnectionPoolEntry, _proxy: Any) -> None:
        if record.record_info is not None:
            record.record_info["counted"] = True
            DB_POOL_IN_USE.inc()

    def checked_in(_connection: Any, record: ConnectionPoolEntry) -> None:
        if record.record_info is not None and record.record_info.pop("counted", False):
            DB_POOL_IN_USE.dec()

    event.listen(engine.sync_engine, "checkout", checked_out)
    event.listen(engine.sync_engine, "checkin", checked_in)


def render() -> tuple[bytes, str]:
    registry = REGISTRY
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
    return generate_latest(registry), CONTENT_TYPE_LATEST
