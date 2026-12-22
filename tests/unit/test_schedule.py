"""The launchd installer and the daily job, without launchd or Docker."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import daily_sync, schedule


class FakeRun:
    """Answers subprocess.run for docker, the sync script and osascript, and records calls."""

    def __init__(
        self,
        *,
        docker_up_after: int = 0,
        postgres_running: bool = False,
        up_code: int = 0,
        sync_code: int = 0,
    ) -> None:
        self.docker_up_after = docker_up_after  # failed `docker info` calls before success
        self.postgres_running = postgres_running
        self.up_code = up_code
        self.sync_code = sync_code
        self.calls: list[str] = []

    def __call__(self, argv: list[str], **options: Any) -> "subprocess.CompletedProcess[Any]":
        code, out = 0, ""
        if argv[1:2] == ["info"]:
            self.calls.append("info")
            if self.docker_up_after > 0:
                self.docker_up_after -= 1
                code = 1
        elif argv[0].endswith("open"):
            self.calls.append("open docker")
        elif argv[0].endswith("osascript"):
            self.calls.append("notify")
        elif "ps" in argv:
            self.calls.append("ps")
            out = "abc123\n" if self.postgres_running else ""
        elif "up" in argv:
            self.calls.append("up")
            code = self.up_code
        elif "stop" in argv:
            self.calls.append("stop")
        else:
            assert argv[-1].endswith("sync_jobs.py")
            self.calls.append("sync")
            code = self.sync_code
        return subprocess.CompletedProcess(argv, code, out, "")


def job(run: FakeRun) -> int:
    return daily_sync.run_job("docker", run=run, sleep=lambda seconds: None)


def test_postgres_is_started_for_the_sync_and_stopped_afterwards() -> None:
    run = FakeRun()

    assert job(run) == 0

    assert run.calls == ["info", "ps", "up", "sync", "stop"]


def test_a_postgres_that_was_already_running_is_left_running() -> None:
    run = FakeRun(postgres_running=True)

    assert job(run) == 0

    assert "stop" not in run.calls


def test_docker_desktop_is_started_when_it_is_not_running() -> None:
    run = FakeRun(docker_up_after=3)

    assert job(run) == 0

    assert run.calls[:2] == ["info", "open docker"]
    assert run.calls.count("info") == 4 and "sync" in run.calls


def test_docker_that_never_starts_is_reported_and_nothing_else_runs() -> None:
    run = FakeRun(docker_up_after=10_000)

    assert job(run) == 1

    assert "notify" in run.calls
    assert not {"up", "sync", "stop"} & set(run.calls)


def test_a_database_that_does_not_start_is_reported() -> None:
    run = FakeRun(up_code=1)

    assert job(run) == 1

    assert "notify" in run.calls and "sync" not in run.calls


def test_a_failed_sync_is_reported_and_postgres_is_still_stopped() -> None:
    run = FakeRun(sync_code=1)

    assert job(run) == 1

    assert run.calls[-3:] == ["sync", "stop", "notify"]


def test_the_log_is_trimmed_to_its_newest_lines(tmp_path: Path) -> None:
    log = tmp_path / "sync.log"
    log.write_text("".join(f"line {i}\n" for i in range(10)), encoding="utf-8")

    daily_sync.trim_log(log, keep=3)
    daily_sync.trim_log(tmp_path / "missing.log")

    assert log.read_text(encoding="utf-8") == "line 7\nline 8\nline 9\n"


# ------------------------------------------------------------------------- installer


def test_the_job_runs_only_from_the_installed_copy() -> None:
    install_dir = Path("/Users/someone/Library/Application Support/TalentAgent")

    plist = schedule.build_plist(
        hour=7,
        minute=30,
        install_dir=install_dir,
        docker="/opt/homebrew/bin/docker",
        log_path=Path("/Users/someone/Library/Logs/x.log"),
    )

    assert plist["StartCalendarInterval"] == {"Hour": 7, "Minute": 30}
    arguments = plist["ProgramArguments"]
    assert isinstance(arguments, list)
    assert arguments[0] == f"{install_dir}/.venv/bin/python"
    assert arguments[-1] == f"{install_dir}/scripts/daily_sync.py"
    environment = plist["EnvironmentVariables"]
    assert isinstance(environment, dict)
    assert environment["PATH"].startswith("/opt/homebrew/bin:")


def make_project(root: Path) -> Path:
    for name in schedule.COPIED_DIRS:
        (root / name).mkdir(parents=True)
        (root / name / "file.txt").write_text(name, encoding="utf-8")
    for name in schedule.COPIED_FILES:
        (root / name).write_text(name, encoding="utf-8")
    (root / "app" / "__pycache__").mkdir()
    return root


def test_the_copy_follows_the_repository(tmp_path: Path) -> None:
    root, target = make_project(tmp_path / "repo"), tmp_path / "installed"
    (root / ".env").write_text("TA_DATABASE_URL=x", encoding="utf-8")

    schedule.copy_project(root, target)

    assert (target / "config" / "file.txt").read_text(encoding="utf-8") == "config"
    assert not (target / "app" / "__pycache__").exists()
    assert (target / ".env").stat().st_mode & 0o777 == 0o600

    (root / "app" / "file.txt").unlink()
    (root / ".env").unlink()
    schedule.copy_project(root, target)

    assert not (target / "app" / "file.txt").exists()  # removed files do not linger
    assert not (target / ".env").exists()


def test_a_folder_it_did_not_create_is_left_alone(tmp_path: Path) -> None:
    root, target = make_project(tmp_path / "repo"), tmp_path / "installed"
    target.mkdir()
    (target / "important.txt").write_text("keep me", encoding="utf-8")

    with pytest.raises(SystemExit, match="was not created by this script"):
        schedule.copy_project(root, target)

    assert (target / "important.txt").read_text(encoding="utf-8") == "keep me"
