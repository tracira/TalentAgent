"""Make each alert fire on a real stack, and record how long it took (M5's exit criterion).

uv run python -I scripts/drill.py            (needs Docker and `make model`)

It starts its own Compose project, with its own ports and volumes, so it cannot touch the data of
a stack you are using. It breaks that one in turn, waits for each alert, repairs it, and removes it
again (`--keep` leaves it running to look at). Takes about half an hour.
"""

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.core.security import create_token  # noqa: E402
from app.events.kafka import create_producer  # noqa: E402
from app.events.schemas import JOB_TOPIC, EventType, new_event  # noqa: E402

PROJECT = "talentagent-drill"
PORTS = {
    "TA_PG_PORT": "5434",
    "TA_REDIS_PORT": "6381",
    "TA_KAFKA_PORT": "9096",
    "TA_API_PORT": "8010",
    "TA_PROMETHEUS_PORT": "9091",
    "TA_GRAFANA_PORT": "3001",
}
API = f"http://127.0.0.1:{PORTS['TA_API_PORT']}"
PROMETHEUS = f"http://127.0.0.1:{PORTS['TA_PROMETHEUS_PORT']}"
REPORT = ROOT / "loadtest" / "reports" / "m5-alerts"


@dataclass
class Result:
    alert: str
    broken: str  # what was done to cause it
    fired_after_s: int
    cleared_after_s: int | None  # after the repair; None if the drill did not wait


class Stack:
    def __init__(self) -> None:
        secret = secrets.token_hex(32)
        self._env = os.environ | PORTS
        self._env |= {"COMPOSE_PROJECT_NAME": PROJECT, "IMAGE_TAG": "drill"}
        self._env |= {"TA_JWT_SECRET": secret}
        self.settings = Settings(
            jwt_secret=secret, kafka_bootstrap=f"localhost:{PORTS['TA_KAFKA_PORT']}"
        )

    def compose(self, *args: str) -> str:
        command = ["docker", "compose", "-f", "deploy/compose.yaml", "--profile", "app", *args]
        done = subprocess.run(  # noqa: S603 - fixed command
            command, cwd=ROOT, env=self._env, capture_output=True, text=True
        )
        if done.returncode:
            raise RuntimeError(f"compose {' '.join(args)} failed:\n{done.stderr[-2000:]}")
        return done.stdout

    def throttle(self, service: str, cpus: str) -> None:
        container = self.compose("ps", "-q", service).strip()
        subprocess.run(  # noqa: S603
            ["docker", "update", "--cpus", cpus, container],  # noqa: S607
            check=True,
            capture_output=True,
        )


async def alerts(client: httpx.AsyncClient) -> list[dict[str, str]]:
    body = (await client.get(f"{PROMETHEUS}/api/v1/alerts")).json()
    return [a["labels"] for a in body["data"]["alerts"] if a["state"] == "firing"]


async def wait_for(
    client: httpx.AsyncClient, name: str, *, firing: bool, limit_s: float, **labels: str
) -> int:
    """Seconds until the alert is (or is no longer) firing."""
    wanted = {"alertname": name, **labels}
    started = time.monotonic()
    while time.monotonic() - started < limit_s:
        if any(wanted.items() <= found.items() for found in await alerts(client)) is firing:
            taken = round(time.monotonic() - started)
            print(f"  {name} {'fired' if firing else 'cleared'} after {taken} s", flush=True)
            return taken
        await asyncio.sleep(5)
    raise TimeoutError(f"{name} did not {'fire' if firing else 'clear'} within {limit_s:.0f} s")


@asynccontextmanager
async def traffic(once: Callable[[int], Awaitable[object]], *, workers: int) -> AsyncIterator[None]:
    """Call `once` over and over until the block ends."""

    async def loop(worker: int) -> None:
        n = worker
        while True:
            with suppress(Exception):  # failures are often the point
                await once(n)
            n += workers
            await asyncio.sleep(0.1)

    tasks = [asyncio.create_task(loop(w)) for w in range(workers)]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def drill(stack: Stack, client: httpx.AsyncClient) -> AsyncIterator[Result]:
    settings = stack.settings
    admin = {"Authorization": f"Bearer {create_token(settings, 'drill-admin', admin=True)}"}
    user = {"Authorization": f"Bearer {create_token(settings, 'drill-user')}"}
    candidate = str(uuid4())

    for n in range(20):
        job = {
            "title": f"Backend Engineer {n}",
            "company": "Drill",
            "description": "Python, PostgreSQL, Kafka and Docker.",
        }
        (await client.post(f"{API}/v1/jobs", json=job, headers=admin)).raise_for_status()
    profile = {"profile_text": "Backend engineer: Python, PostgreSQL, Kafka."}
    url = f"{API}/v1/candidates/{candidate}"
    (await client.put(f"{url}/profile", json=profile, headers=user)).raise_for_status()

    async def read(n: int) -> None:
        # A different filter each time, so that every request does the search.
        await client.get(f"{url}/matches", params={"location": f"x{n}"}, headers=user)

    producer = create_producer(settings)
    await producer.start()
    try:

        async def event(n: int) -> None:
            changed = new_event(EventType.JOB_UPDATED, job_id=1 + n % 20)
            await producer.send_and_wait(JOB_TOPIC, changed.encode(), key=changed.key.encode())

        # Traffic for long enough that every series exists before anything is broken.
        async with traffic(read, workers=2):
            await asyncio.sleep(60)
        if found := await alerts(client):
            raise RuntimeError(f"already firing before the drill began: {found}")

        print("dead letter: a message nobody can read", flush=True)
        await producer.send_and_wait(JOB_TOPIC, b"not an event", key=b"1")
        fired = await wait_for(client, "DeadLetters", firing=True, limit_s=180)
        yield Result("DeadLetters", "published an unreadable message", fired, None)

        print("backlog: analytics stopped, events still arriving", flush=True)
        stack.compose("stop", "analytics")
        async with traffic(event, workers=1):
            down = await wait_for(client, "TargetDown", firing=True, limit_s=240, job="analytics")
            lag = await wait_for(
                client,
                "ConsumerLagGrowing",
                firing=True,
                limit_s=1200,
                consumergroup="analytics",
            )
        stack.compose("start", "analytics")
        yield Result("TargetDown", "stopped the analytics consumer", down, None)
        cleared = await wait_for(client, "ConsumerLagGrowing", firing=False, limit_s=300)
        yield Result(
            "ConsumerLagGrowing", "kept publishing while it was stopped", down + lag, cleared
        )

        print("latency: the API gets a twentieth of a CPU", flush=True)
        stack.throttle("api", "0.05")
        async with traffic(read, workers=10):
            slow = await wait_for(client, "MatchLatencyHigh", firing=True, limit_s=900)
        stack.compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "api")
        async with traffic(read, workers=2):
            cleared = await wait_for(client, "MatchLatencyHigh", firing=False, limit_s=600)
        yield Result("MatchLatencyHigh", "limited the API to 0.05 CPU under load", slow, cleared)

        print("errors: Postgres stops answering", flush=True)
        stack.compose("pause", "postgres")
        async with traffic(read, workers=4):
            failing = await wait_for(client, "ErrorRateHigh", firing=True, limit_s=900)
        stack.compose("unpause", "postgres")
        async with traffic(read, workers=2):
            cleared = await wait_for(client, "ErrorRateHigh", firing=False, limit_s=600)
        yield Result("ErrorRateHigh", "paused Postgres under load", failing, cleared)

        print("outbox: Kafka stops answering while changes are being made", flush=True)
        stack.compose("pause", "kafka")

        async def change(n: int) -> None:
            response = await client.patch(
                f"{API}/v1/jobs/{1 + n % 20}", json={"title": f"Engineer {n}"}, headers=admin
            )
            response.raise_for_status()

        async with traffic(change, workers=1):
            stuck = await wait_for(client, "OutboxBacklog", firing=True, limit_s=300)
        stack.compose("unpause", "kafka")
        cleared = await wait_for(client, "OutboxBacklog", firing=False, limit_s=300)
        yield Result("OutboxBacklog", "paused Kafka while jobs were edited", stuck, cleared)
    finally:
        await producer.stop()


def markdown(results: list[Result], commit: str, minutes: float) -> str:
    rows = [
        f"| `{r.alert}` | {r.broken} | {r.fired_after_s} s | "
        f"{'not waited for' if r.cleared_after_s is None else f'{r.cleared_after_s} s'} |"
        for r in results
    ]
    return "\n".join(
        [
            "# M5 alert drill",
            "",
            f"`make drill`, {datetime.now(UTC).date()}, commit {commit}, {minutes:.0f} minutes. "
            "The whole stack in Docker on one machine; each fault is real and then repaired.",
            "",
            "| Alert | What was broken | Fired after | Cleared after the repair |",
            "|---|---|---|---|",
            *rows,
            "",
            "Times include the `for:` period of the rule: they are how long a person would wait.",
            "",
        ]
    )


def commit() -> str:
    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)  # noqa: S603, S607
        return done.stdout.strip()

    dirty = " with uncommitted changes" if git("status", "--porcelain") else ""
    return git("rev-parse", "--short", "HEAD") + dirty


async def main_async(keep: bool) -> int:
    stack = Stack()
    results: list[Result] = []
    started = time.monotonic()
    try:
        print("starting the stack", flush=True)
        stack.compose("up", "-d", "--build", "--wait")
        async with httpx.AsyncClient(timeout=15) as client:
            async for result in drill(stack, client):
                results.append(result)
    finally:
        if keep:
            print(f"left running: Grafana on http://localhost:{PORTS['TA_GRAFANA_PORT']}")
        else:
            stack.compose("down", "--volumes")
        if results:
            minutes = (time.monotonic() - started) / 60
            REPORT.parent.mkdir(parents=True, exist_ok=True)
            REPORT.with_suffix(".md").write_text(markdown(results, commit(), minutes))
            body = [asdict(result) for result in results]
            REPORT.with_suffix(".json").write_text(json.dumps(body, indent=2) + "\n")
            print(f"report: {REPORT.with_suffix('.md').relative_to(ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--keep", action="store_true", help="leave the stack running afterwards")
    return asyncio.run(main_async(parser.parse_args().keep))


if __name__ == "__main__":
    raise SystemExit(main())
