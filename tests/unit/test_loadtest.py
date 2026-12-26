"""The load-test tooling: the report must not be kinder than the measurements."""

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.security import decode_token
from scripts import loadreport, seed_candidates

SECRET = "s" * 40


def test_the_server_accepts_the_token_of_the_seed_script() -> None:
    principal = decode_token(Settings(jwt_secret=SecretStr(SECRET)), seed_candidates.token(SECRET))

    assert principal.sub == "bench"
    assert not principal.is_admin


def test_candidates_are_the_same_every_time() -> None:
    ids, texts = seed_candidates.candidate_ids(50), seed_candidates.profile_texts(50)

    assert ids == seed_candidates.candidate_ids(50)
    assert len({UUID(i) for i in ids}) == 50
    assert texts == seed_candidates.profile_texts(50)
    assert len(set(texts)) == 50


def latency(p95: float, *, errors: float = 0.0, dropped: int = 0) -> loadreport.Summary:
    metrics: dict[str, Any] = {
        "http_req_duration{phase:measure}": {"values": {"p(95)": p95, "p(99)": p95 * 2}},
        "http_req_failed{phase:measure}": {"values": {"rate": errors}},
        "http_reqs{phase:measure}": {"values": {"count": 120_000}},
    }
    if dropped:
        metrics["dropped_iterations"] = {"values": {"count": dropped}}
    return {"metrics": metrics}


def throughput(p95_by_rate: dict[int, float]) -> loadreport.Summary:
    metrics: dict[str, Any] = {}
    for rate, p95 in p95_by_rate.items():
        metrics[f"http_reqs{{step:{rate}}}"] = {"values": {"count": rate * 120}}
        metrics[f"http_req_duration{{step:{rate}}}"] = {"values": {"p(95)": p95}}
        metrics[f"cache_hit{{step:{rate}}}"] = {"values": {"rate": 0.9}}
        metrics[f"cache_stale{{step:{rate}}}"] = {"values": {"rate": 0.05}}
    return {"metrics": metrics}


def write(directory: Path, name: str, summaries: list[loadreport.Summary]) -> None:
    for number, summary in enumerate(summaries, start=1):
        (directory / f"{name}-{number}.json").write_text(json.dumps(summary))


@pytest.mark.parametrize(
    ("summaries", "expected"),
    [
        ([latency(20), latency(30), latency(80)], "Median p95 30.0 ms. **Met.**"),
        ([latency(20), latency(50), latency(80)], "**Not met.**"),
        ([latency(20), latency(20, errors=0.002), latency(20)], "**Not met.**"),
        ([latency(20), latency(20, dropped=3), latency(20)], "**Not met.**"),
        ([latency(20), latency(20)], "**Not judged:** 2 of 3 runs."),
    ],
)
def test_latency_is_judged_on_three_clean_runs(
    tmp_path: Path, summaries: list[loadreport.Summary], expected: str
) -> None:
    write(tmp_path, "latency-off", summaries)

    report = loadreport.latency_report(tmp_path)

    assert report is not None
    assert expected in report


def test_a_passing_step_above_a_failing_one_does_not_count() -> None:
    found = loadreport.steps(throughput({100: 10, 200: 150, 300: 20, 1000: 30}))

    top = loadreport.highest_stable(found)

    assert [step.rate for step in found] == [100, 200, 300, 1000]  # numeric order
    assert top is not None
    assert top.rate == 100


def test_throughput_compares_the_cache_off_and_on(tmp_path: Path) -> None:
    write(tmp_path, "throughput-off", [throughput({300: 60, 600: 400, 1200: 900})] * 3)
    write(tmp_path, "throughput-on", [throughput({300: 5, 600: 6, 1200: 40, 2000: 500})] * 3)

    report = loadreport.throughput_report(tmp_path)

    assert report is not None
    assert "Cache off 300 RPS, cache on 1200 RPS: 4.0 times. **Met.**" in report
    assert "| on | 1 | 1200 | 40.0 | 90.0% | 5.0% |" in report  # stale is not a hit
    assert "limit was" not in report
    assert "No env.json" in report


def test_throughput_says_when_the_limit_was_not_reached(tmp_path: Path) -> None:
    write(tmp_path, "throughput-on", [throughput({300: 5, 600: 6})])

    report = loadreport.throughput_report(tmp_path)

    assert report is not None
    assert "the limit was not found" in report
    assert "**Not judged:** 0 of 3 runs." in report
