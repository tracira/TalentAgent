"""The full fault matrix, with a report (G4).

uv run python -m tests.chaos.run --rounds 20 --events 10000      (needs `make up`)

Each round runs every scenario with a different crash position. Stops at the first failure.
A run smaller than the acceptance size only prints its table, so that trying it out cannot
overwrite the committed report.
"""

import argparse
import asyncio
import json
import platform
import subprocess
import tempfile
import time
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import Settings
from app.db.session import create_engine
from tests.chaos.harness import DESCRIPTIONS, ROOT, SCENARIOS, Chaos, Outcome
from tests.database import throwaway_database
from tests.fake_lambda import FakeLambda, fake_lambda

REPORT = ROOT / "loadtest" / "reports" / "m4-chaos"
ROUNDS, EVENTS = 20, 10_000  # what G4 asks for


def commit() -> str:
    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)  # noqa: S603, S607
        return done.stdout.strip()

    return git("rev-parse", "--short", "HEAD") + (
        " with uncommitted changes" if git("status", "--porcelain") else ""
    )


def markdown(info: dict[str, object], results: Sequence[Outcome]) -> str:
    lines = [
        "# M4 fault matrix (G4)",
        "",
        f"`{info['command']}`, {info['date']}, commit {info['commit']}.",
        f"{info['machine']}; Postgres, Redis and Kafka in Docker on the same machine; "
        "Lambda, DynamoDB and SES faked in process by moto.",
        "",
        "| Crash | Rounds | Injected | Counted | Delivered again | Mean time |",
        "|---|---|---|---|---|---|",
    ]
    for scenario in SCENARIOS:
        mine = [r for r in results if r.scenario == scenario]
        if not mine:
            continue
        cells = [
            f"{scenario}: {DESCRIPTIONS[scenario]}",
            str(len(mine)),
            f"{sum(r.events for r in mine):,}",
            f"{sum(r.counted for r in mine):,}",
            "not measured" if scenario == "C6" else f"{sum(r.repeated for r in mine):,}",
            f"{sum(r.seconds for r in mine) / len(mine):.0f} s",
        ]
        lines.append(f"| {' | '.join(cells)} |")
    injected = sum(r.events for r in results)
    counted = sum(r.counted for r in results)
    lines += [
        "",
        f"**{len(results)} runs, {injected:,} unique events injected, {counted:,} counted: "
        f"{info['verdict']}**",
        "",
        "- *Injected* is unique events put in the outbox; *counted* is the sum of the "
        "`analytics_daily` counters."
        " For C5 both are emails: applications submitted, and emails SES accepted.",
        "- *Delivered again* is what the pipeline had to recognise and drop. For C1 to C3 it is "
        "what had been counted when the process died but whose offset had not been committed: "
        "offsets are committed once per poll, so it includes earlier messages of the same poll.",
        "- C5 uses 100 applications a round, because each one calls the function.",
        "- Search events do not go through the outbox and are not part of this matrix. "
        "A test publishes them twice and checks that they are counted once.",
        "- A run fails if anything lands in a dead-letter topic.",
    ]
    return "\n".join(lines) + "\n"


async def run_matrix(
    url: str, aws: FakeLambda, rounds: int, events: int, results: list[Outcome]
) -> None:
    engine = create_engine(Settings(database_url=url), statement_timeout_ms=60_000)
    chaos = Chaos(url, engine, aws, aws.serve(), Path(tempfile.mkdtemp(prefix="chaos-")))
    try:
        for number in range(1, rounds + 1):
            for index, scenario in enumerate(SCENARIOS):
                outcome = await chaos.run(scenario, events, seed=number * 100 + index)
                results.append(outcome)
                print(f"round {number}/{rounds} {json.dumps(asdict(outcome))}", flush=True)
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--events", type=int, default=EVENTS)
    parser.add_argument("--report", type=Path, help="write the report here (no extension)")
    args = parser.parse_args()

    results: list[Outcome] = []
    started, failure = time.perf_counter(), None
    try:
        with throwaway_database() as url, fake_lambda() as aws:
            asyncio.run(run_matrix(url, aws, args.rounds, args.events, results))
    except Exception as error:
        failure = f"{type(error).__name__}: {error}"

    info: dict[str, object] = {
        "command": f"make chaos ROUNDS={args.rounds} EVENTS={args.events}",
        "date": datetime.now(UTC).date().isoformat(),
        "commit": commit(),
        "machine": f"{platform.system()} {platform.machine()}",
        "minutes": round((time.perf_counter() - started) / 60, 1),
        "verdict": f"FAILED ({failure})" if failure else "nothing counted twice, nothing lost.",
    }
    report = args.report
    if report is None and args.rounds >= ROUNDS and args.events >= EVENTS:
        report = REPORT
    if report is None:
        print(markdown(info, results))
    else:
        report.parent.mkdir(parents=True, exist_ok=True)
        body = {"info": info, "runs": [asdict(result) for result in results]}
        report.with_suffix(".json").write_text(json.dumps(body, indent=2) + "\n")
        report.with_suffix(".md").write_text(markdown(info, results))
    print(info["verdict"], f"({info['minutes']} min)")
    return 1 if failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
