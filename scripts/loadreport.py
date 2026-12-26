"""Turn k6 summaries into the reports of the latency (G2) and throughput (G3) goals.

python3 scripts/loadreport.py loadtest/results

Reads latency-off-<run>.json, throughput-off-<run>.json, throughput-on-<run>.json and env.json
(deploy/aws/describe.sh). Writes latency.md and throughput.md. A goal is judged only on the
median of three runs; with fewer, the report says so instead.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUNS = 3
LATENCY_P95_MS = 45.0
THROUGHPUT_P95_MS = 100.0
MAX_ERRORS = 0.001
GOAL_RPS_CACHED = 1200
GOAL_RATIO = 4.0

Summary = dict[str, Any]


def values(summary: Summary, metric: str) -> dict[str, float]:
    found = summary["metrics"].get(metric, {}).get("values", {})
    return dict(found)


@dataclass(frozen=True)
class Step:
    rate: int
    requests: int
    p95_ms: float
    errors: float
    hit_rate: float
    stale_rate: float
    dropped: int

    @property
    def passes(self) -> bool:
        return (
            self.requests > 0
            and self.p95_ms < THROUGHPUT_P95_MS
            and self.errors < MAX_ERRORS
            and self.dropped == 0
        )


def steps(summary: Summary) -> list[Step]:
    rates = sorted(
        int(match[1])
        for name in summary["metrics"]
        if (match := re.fullmatch(r"http_reqs\{step:(\d+)\}", name))
    )
    return [
        Step(
            rate=rate,
            requests=int(values(summary, f"http_reqs{{step:{rate}}}").get("count", 0)),
            p95_ms=values(summary, f"http_req_duration{{step:{rate}}}").get("p(95)", 0.0),
            errors=values(summary, f"http_req_failed{{step:{rate}}}").get("rate", 0.0),
            hit_rate=values(summary, f"cache_hit{{step:{rate}}}").get("rate", 0.0),
            stale_rate=values(summary, f"cache_stale{{step:{rate}}}").get("rate", 0.0),
            dropped=int(values(summary, f"dropped_iterations{{scenario:r{rate}}}").get("count", 0)),
        )
        for rate in rates
    ]


def highest_stable(found: list[Step]) -> Step | None:
    """The last step of the unbroken run of passing steps: a lucky one above a failure is not."""
    best = None
    for step in found:
        if not step.passes:
            break
        best = step
    return best


def runs(directory: Path, kind: str, cache: str) -> list[Summary]:
    paths = sorted(directory.glob(f"{kind}-{cache}-*.json"))
    return [json.loads(path.read_text()) for path in paths]


def environment(directory: Path) -> str:
    path = directory / "env.json"
    if not path.is_file():
        return "**No env.json: the machine, commit and data of these runs are not recorded.**"
    recorded = json.loads(path.read_text())
    return "\n".join(["| Setting | Value |", "|---|---|"] + [
        f"| {key} | {value} |" for key, value in recorded.items()
    ])  # fmt: skip


def verdict(count: int, met: bool) -> str:
    if count < RUNS:
        return f"**Not judged:** {count} of {RUNS} runs."
    return "**Met.**" if met else "**Not met.**"


def latency_report(directory: Path) -> str | None:
    found = runs(directory, "latency", "off")
    if not found:
        return None
    rows, p95s, clean = [], [], True
    for number, summary in enumerate(found, start=1):
        duration = values(summary, "http_req_duration{phase:measure}")
        errors = values(summary, "http_req_failed{phase:measure}").get("rate", 0.0)
        dropped = int(values(summary, "dropped_iterations").get("count", 0))
        requests = int(values(summary, "http_reqs{phase:measure}").get("count", 0))
        clean = clean and requests > 0 and errors < MAX_ERRORS and dropped == 0
        p95s.append(duration.get("p(95)", 0.0))
        rows.append(
            f"| {number} | {requests} | {duration.get('p(95)', 0.0):.1f} | "
            f"{duration.get('p(99)', 0.0):.1f} | {errors:.3%} | {dropped} |"
        )
    middle = median(p95s)
    return "\n".join(
        [
            "# Latency goal (G2)",
            "",
            "200 requests a second for 10 minutes after a warm-up, cache off, random candidates.",
            f"Goal: p95 <= {LATENCY_P95_MS:.0f} ms, errors < {MAX_ERRORS:.1%}, nothing dropped.",
            "",
            environment(directory),
            "",
            "| Run | Requests | p95 ms | p99 ms | Errors | Dropped |",
            "|---|---|---|---|---|---|",
            *rows,
            "",
            f"Median p95 {middle:.1f} ms. "
            + verdict(len(found), clean and middle <= LATENCY_P95_MS),
            "",
        ]
    )


def throughput_report(directory: Path) -> str | None:
    measured = {cache: runs(directory, "throughput", cache) for cache in ("off", "on")}
    if not any(measured.values()):
        return None
    tables = {cache: [steps(summary) for summary in found] for cache, found in measured.items()}
    best: dict[str, float] = {}
    notes: list[str] = []
    rows = []
    for cache, found in tables.items():
        stable = []
        for number, run in enumerate(found, start=1):
            top = highest_stable(run)
            stable.append(top.rate if top else 0)
            there = "- | - | - |"
            if top:
                there = f"{top.p95_ms:.1f} | {top.hit_rate:.1%} | {top.stale_rate:.1%} |"
            rows.append(f"| {cache} | {number} | {top.rate if top else 'none'} | {there}")
            if top and run and top is run[-1]:
                notes.append(
                    f"Cache {cache}, run {number}: the highest rate tried passed, so the limit was "
                    "not found. Add higher rates."
                )
        if stable:
            best[cache] = median(stable)

    rates = sorted({step.rate for found in tables.values() for run in found for step in run})
    by_rate = []
    for rate in rates:
        cells = []
        for cache in ("off", "on"):
            at = [step for run in tables[cache] for step in run if step.rate == rate]
            cells.append(f"{median(s.p95_ms for s in at):.1f}" if at else "-")
        at = [step for run in tables["on"] for step in run if step.rate == rate]
        cells.append(f"{median(s.hit_rate for s in at):.1%}" if at else "-")
        cells.append(f"{median(s.stale_rate for s in at):.1%}" if at else "-")
        by_rate.append(f"| {rate} | " + " | ".join(cells) + " |")

    count = min(len(found) for found in measured.values())
    off, on = best.get("off", 0), best.get("on", 0)
    ratio = on / off if off else 0.0
    return "\n".join(
        [
            "# Throughput goal (G3)",
            "",
            "Highest rate with p95 < 100 ms, errors < 0.1% and nothing dropped, at it and at every",
            "lower rate. Zipf-distributed candidates, about one job edit a second.",
            f"Goal: about 300 -> about {GOAL_RPS_CACHED} requests a second with the cache.",
            "",
            environment(directory),
            "",
            "Stale answers were computed before the latest job change and are not counted as hits.",
            "",
            "| Cache | Run | Highest stable RPS | p95 ms there | Fresh hits there | Stale there |",
            "|---|---|---|---|---|---|",
            *rows,
            "",
            "Medians over the runs:",
            "",
            "| RPS | p95 ms, cache off | p95 ms, cache on | Fresh hits | Stale |",
            "|---|---|---|---|---|",
            *by_rate,
            "",
            f"Cache off {off:.0f} RPS, cache on {on:.0f} RPS: {ratio:.1f} times. "
            + verdict(count, on >= GOAL_RPS_CACHED and ratio >= GOAL_RATIO),
            *(["", *notes] if notes else []),
            "",
        ]
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "loadtest" / "reports")
    options = parser.parse_args()

    written = 0
    for name, report in (
        ("latency.md", latency_report(options.results)),
        ("throughput.md", throughput_report(options.results)),
    ):
        if report is None:
            continue
        options.out.mkdir(parents=True, exist_ok=True)
        (options.out / name).write_text(report)
        print(f"wrote {options.out / name}")
        written += 1
    if not written:
        print(f"no k6 results in {options.results}", file=sys.stderr)
    return 0 if written else 1


if __name__ == "__main__":
    sys.exit(main())
