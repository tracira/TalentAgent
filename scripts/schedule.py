"""Install or remove the daily job sync on this Mac (a launchd agent).

macOS does not let a background job read ~/Downloads, ~/Desktop or ~/Documents, so `on` copies
what the sync needs to ~/Library/Application Support/TalentAgent and schedules that copy.
Run `on` again after changing the code or config/job_sources.toml.

python scripts/schedule.py on [--hour 10] [--minute 0]
python scripts/schedule.py off | status | run
"""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.talentagent.daily-sync"
INSTALL_DIR = Path.home() / "Library" / "Application Support" / "TalentAgent"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG_PATH = Path.home() / "Library" / "Logs" / "TalentAgent-sync.log"

COPIED_DIRS = ("app", "config", "deploy", "models", "scripts")
COPIED_FILES = ("pyproject.toml", "uv.lock")
# Marks a folder this script created; `off` deletes nothing without it.
MARKER = ".installed-by-schedule"


def build_plist(
    *, hour: int, minute: int, install_dir: Path, docker: str, log_path: Path
) -> dict[str, object]:
    search_path = [str(Path(docker).parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(install_dir / ".venv" / "bin" / "python"),
            "-I",
            str(install_dir / "scripts" / "daily_sync.py"),
        ],
        # A run missed while the Mac slept happens when it wakes.
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
        "EnvironmentVariables": {
            "PATH": ":".join(search_path),
            "TA_DOCKER": docker,
            "TA_SYNC_LOG": str(log_path),
        },
    }


def copy_project(root: Path, install_dir: Path) -> None:
    """Replace the installed copy with what is in the repository now."""
    if install_dir.exists() and any(install_dir.iterdir()) and not (install_dir / MARKER).exists():
        raise SystemExit(f"{install_dir} exists and was not created by this script")
    install_dir.mkdir(parents=True, exist_ok=True)
    (install_dir / MARKER).touch()
    for name in COPIED_DIRS:
        shutil.rmtree(install_dir / name, ignore_errors=True)
        shutil.copytree(
            root / name, install_dir / name, ignore=shutil.ignore_patterns("__pycache__")
        )
    for name in COPIED_FILES:
        shutil.copy2(root / name, install_dir / name)
    env_file = root / ".env"
    (install_dir / ".env").unlink(missing_ok=True)
    if env_file.is_file():  # may hold a password: owner-only
        shutil.copy2(env_file, install_dir / ".env")
        (install_dir / ".env").chmod(0o600)


def _launchctl(*args: str, check: bool = True) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(  # noqa: S603 - fixed program, no shell
        ["/bin/launchctl", *args], capture_output=True, text=True, check=check
    )


def _target() -> str:
    return f"gui/{os.getuid()}/{LABEL}"


def install(hour: int, minute: int) -> int:
    docker, uv = shutil.which("docker"), shutil.which("uv")
    if not docker or not uv:
        print("docker and uv must both be on PATH", file=sys.stderr)
        return 1
    if not (ROOT / "models").is_dir():
        print("the embedding model is missing; run `make model` first", file=sys.stderr)
        return 1

    copy_project(ROOT, INSTALL_DIR)
    environment = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    # --offline: build the copy's virtualenv from uv's cache, never downloading unasked.
    synced = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [uv, "sync", "--frozen", "--no-dev", "--offline", "--project", str(INSTALL_DIR)],
        env=environment,
        check=False,
    )
    if synced.returncode != 0:
        print(
            "Some packages are not in uv's cache. To download them, run:\n"
            f'  uv sync --frozen --no-dev --project "{INSTALL_DIR}"\n'
            "then `make schedule-on` again.",
            file=sys.stderr,
        )
        return 1

    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", _target(), check=False)  # replace an earlier schedule
    with PLIST_PATH.open("wb") as handle:
        plist = build_plist(
            hour=hour, minute=minute, install_dir=INSTALL_DIR, docker=docker, log_path=LOG_PATH
        )
        plistlib.dump(plist, handle)
    for attempt in range(5):  # bootstrap can fail while the old job is still unloading
        loaded = _launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST_PATH), check=False)
        if loaded.returncode == 0:
            break
        time.sleep(attempt + 1)
    else:
        print(f"launchctl refused the job: {loaded.stderr.strip()}", file=sys.stderr)
        return 1

    print(f"Scheduled every day at {hour:02d}:{minute:02d}.")
    print(f"  installed copy: {INSTALL_DIR}\n  job definition: {PLIST_PATH}\n  log: {LOG_PATH}")
    return 0


def uninstall() -> int:
    _launchctl("bootout", _target(), check=False)
    PLIST_PATH.unlink(missing_ok=True)
    if (INSTALL_DIR / MARKER).exists():
        shutil.rmtree(INSTALL_DIR)
    print(f"Schedule removed. The log is kept at {LOG_PATH}; database data is untouched.")
    return 0


def status() -> int:
    printed = _launchctl("print", _target(), check=False)
    if printed.returncode != 0:
        print("Not scheduled. `make schedule-on` sets it up.")
        return 1
    # The first match of each field is the job's own; later ones belong to nested sections.
    for field in ("state =", "runs =", "last exit code =", '"Hour" =>', '"Minute" =>'):
        lines = (line.strip() for line in printed.stdout.splitlines())
        if found := next((line for line in lines if line.startswith(field)), None):
            print(found)
    if LOG_PATH.is_file():
        print(f"--- last lines of {LOG_PATH}")
        print("\n".join(LOG_PATH.read_text(errors="replace").splitlines()[-12:]))
    return 0


def run_now() -> int:
    started = _launchctl("kickstart", _target(), check=False)
    if started.returncode != 0:
        print("Not scheduled. `make schedule-on` sets it up.", file=sys.stderr)
        return 1
    print(f"Started. Follow it with: tail -f {LOG_PATH}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    on = sub.add_parser("on", help="install and schedule")
    on.add_argument("--hour", type=int, choices=range(24), default=10, metavar="0-23")
    on.add_argument("--minute", type=int, choices=range(60), default=0, metavar="0-59")
    sub.add_parser("off", help="remove the schedule and the installed copy")
    sub.add_parser("status", help="show the schedule and the end of the log")
    sub.add_parser("run", help="run the scheduled job now")
    args = parser.parse_args()

    if sys.platform != "darwin":
        print("This uses launchd and works on macOS only.", file=sys.stderr)
        return 1
    if args.command == "on":
        return install(args.hour, args.minute)
    return {"off": uninstall, "status": status, "run": run_now}[args.command]()


if __name__ == "__main__":
    raise SystemExit(main())
