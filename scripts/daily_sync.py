"""The job launchd runs once a day; installed by scripts/schedule.py.

Starts Docker and Postgres if needed, runs the sync, then leaves Postgres as it found it.

.venv/bin/python -I scripts/daily_sync.py
"""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DOCKER_START_TIMEOUT_S = 180
DOCKER_POLL_S = 5
LOG_LINES_KEPT = 2000

Run = Callable[..., "subprocess.CompletedProcess[Any]"]
Sleep = Callable[[float], None]


def log(message: str) -> None:
    print(f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S%z} daily-sync: {message}", flush=True)


def notify(message: str, run: Run) -> None:
    """A macOS banner, so a failure is not only in a log file. `message` must be fixed text."""
    script = f'display notification "{message}" with title "TalentAgent"'
    run(["/usr/bin/osascript", "-e", script], check=False)


def ensure_docker(docker: str, run: Run, sleep: Sleep) -> bool:
    def ready() -> bool:
        return run([docker, "info"], capture_output=True, check=False).returncode == 0

    if ready():
        return True
    log("Docker is not running; starting Docker Desktop")
    run(["/usr/bin/open", "-g", "-a", "Docker"], check=False)  # -g: do not take focus
    for _ in range(DOCKER_START_TIMEOUT_S // DOCKER_POLL_S):
        sleep(DOCKER_POLL_S)
        if ready():
            return True
    return False


def run_job(docker: str, *, run: Run = subprocess.run, sleep: Sleep = time.sleep) -> int:
    compose = [docker, "compose", "-f", str(ROOT / "deploy" / "compose.yaml")]

    if not ensure_docker(docker, run, sleep):
        log("giving up: Docker did not start")
        notify("Job sync failed: Docker is not running", run)
        return 1

    running = run(
        [*compose, "ps", "--status", "running", "-q", "postgres"],
        capture_output=True,
        text=True,
        check=False,
    )
    was_running = bool(running.stdout.strip())
    if run([*compose, "up", "-d", "--wait", "postgres"], check=False).returncode != 0:
        log("giving up: Postgres did not become healthy")
        notify("Job sync failed: the database did not start", run)
        return 1

    try:
        sync = [sys.executable, "-I", str(ROOT / "scripts" / "sync_jobs.py")]
        code = run(sync, cwd=ROOT, check=False).returncode
    finally:
        if not was_running:
            run([*compose, "stop", "postgres"], check=False)

    if code:
        log(f"sync exited with code {code}")
        notify("Job sync finished with errors; see the log", run)
    else:
        log("finished")
    return code


def trim_log(path: Path, keep: int = LOG_LINES_KEPT) -> None:
    """Keep the newest lines. Rewrites in place, so launchd's open handle stays valid."""
    if not path.is_file():
        return
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    if len(lines) > keep:
        path.write_text("".join(lines[-keep:]), encoding="utf-8")


def main() -> int:
    if log_path := os.environ.get("TA_SYNC_LOG"):
        trim_log(Path(log_path))
    log("started")
    return run_job(os.environ.get("TA_DOCKER", "docker"))


if __name__ == "__main__":
    raise SystemExit(main())
