"""Tests of scripts/cleanup/cleanup_logs.sh: the bounds on the logs, and the dashboard state it leaves alone."""

from __future__ import annotations

import os
import pathlib
import time
from collections.abc import Iterator

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import build_two_project_root
from tests.unit.shell_harness import BashResult, run_bash

_CAP = 2000
_BIG = "x" * _CAP + "\n"
_LATER = "a later line\n"


def _dashboard_state(root: pathlib.Path) -> list[pathlib.Path]:
    """The files of a live dashboard session's state, one of each kind."""
    state = root / "logs/dashboard"
    return [
        state / "armed/board/pane.1",
        state / "loops/_1",
        state / "logs/main.1.log",
        state / "snapshots/board",
    ]


@pytest.fixture(scope="module")
def cleaned(tmp_path_factory: pytest.TempPathFactory) -> Iterator[pathlib.Path]:
    """The logs folder of a kanban root after one cleanup_logs.sh run; every test only reads it.

    The run bounds a cron log at 2000 bytes with 2 rotated copies and the batch logs at 3. A writer that
    opened cron-wake.log and pseudocron.log before the run writes one more line to each after it.
    """
    tmp_path = tmp_path_factory.mktemp("cleanup-logs")
    root = build_two_project_root(tmp_path)
    logs = root / "logs"
    with (root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"\n[cleanup]\ncron_log_max_bytes = {_CAP}\ncron_log_keep = 2\nbatch_log_keep = 3\n")
    for name in ("cron-wake.log", "pseudocron.log"):
        (logs / name).write_text(_BIG, encoding="utf-8")
        (logs / f"{name}.1").write_text("the newer copy", encoding="utf-8")
        (logs / f"{name}.2").write_text("the oldest copy", encoding="utf-8")
    (logs / "cron-small.log").write_text("x" * _CAP, encoding="utf-8")
    now = time.time()
    for number in range(1, 6):
        batch = logs / f"agents/batch-{number}.log"
        batch.write_text(_BIG, encoding="utf-8")
        os.utime(batch, (now - number * 60, now - number * 60))
    for path in _dashboard_state(root):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("state", encoding="utf-8")
        os.utime(path, (now - 400 * 86400, now - 400 * 86400))
    (tmp_path / "no-tmux").mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "TMUX_TMPDIR": str(tmp_path / "no-tmux"),
            "PGAI_TEST_TMUX_ROOT": str(tmp_path / "no-tmux"),
        },
    )
    with (
        (logs / "cron-wake.log").open("a") as cron,
        (logs / "pseudocron.log").open("a") as scheduler,
    ):
        result = run_bash(tmp_path, "bash scripts/cleanup/cleanup_logs.sh", base_env=env)
        cron.write(_LATER)
        scheduler.write(_LATER)
    assert result.returncode == 0, result.stdout + result.stderr
    yield logs


def _copies(logs: pathlib.Path, name: str) -> dict[str, str]:
    """The content of log *name* and of each of its rotated copies, by file name."""
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(logs.glob(f"{name}*"))}


@pytest.mark.rule("CLEAN-11")
def test_a_cron_log_over_the_cap_rotates_and_the_copies_stay_bounded(
    cleaned: pathlib.Path,
):
    # The log is renamed, so its open writer finishes in the copy and the next firing opens a new file.
    assert _copies(cleaned, "cron-wake.log") == {
        "cron-wake.log.1": _BIG + _LATER,
        "cron-wake.log.2": "the newer copy",
    }


@pytest.mark.rule("CLEAN-11")
def test_the_schedulers_log_is_emptied_in_place_so_its_writer_keeps_appending(
    cleaned: pathlib.Path,
):
    assert _copies(cleaned, "pseudocron.log") == {
        "pseudocron.log": _LATER,
        "pseudocron.log.1": _BIG,
        "pseudocron.log.2": "the newer copy",
    }


@pytest.mark.rule("CLEAN-11")
def test_a_cron_log_at_the_cap_is_left_alone(cleaned: pathlib.Path):
    assert _copies(cleaned, "cron-small.log") == {"cron-small.log": "x" * _CAP}


@pytest.mark.rule("CLEAN-11")
def test_only_the_newest_batch_logs_are_kept(cleaned: pathlib.Path):
    kept = sorted(path.name for path in (cleaned / "agents").glob("batch-*.log"))

    assert kept == ["batch-1.log", "batch-2.log", "batch-3.log"]


@pytest.mark.rule("CLEAN-11")
def test_the_state_of_a_live_dashboard_is_never_cleaned_up(cleaned: pathlib.Path):
    missing = [str(path) for path in _dashboard_state(cleaned.parent) if not path.is_file()]

    assert missing == []


def _log_of_age(root: pathlib.Path, name: str, *, size: int, hours: float) -> pathlib.Path:
    """Write the wake log *name* of *size* bytes, last changed *hours* ago."""
    log = root / "logs/agents" / name
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("x" * size, encoding="utf-8")
    then = time.time() - hours * 3600
    os.utime(log, (then, then))
    return log


def _run(
    tmp_path: pathlib.Path,
    root: pathlib.Path,
    tmux_dirs: dict[str, str],
    arguments: str = "",
) -> BashResult:
    """Run cleanup_logs.sh on *root* with its temp root and tmux directories inside *tmp_path*."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            **tmux_dirs,
        },
    )
    return run_bash(tmp_path, f"bash scripts/cleanup/cleanup_logs.sh {arguments}", base_env=env)


@pytest.mark.rule("CLEAN-10")
def test_only_a_wake_log_both_small_and_old_is_pruned(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    scratch_tmux_dirs: dict[str, str],
):
    small_and_old = _log_of_age(two_project_root, "coder-1.log", size=1023, hours=49)
    small_only = _log_of_age(two_project_root, "coder-2.log", size=1023, hours=47)
    old_only = _log_of_age(two_project_root, "coder-3.log", size=1024, hours=49)

    result = _run(tmp_path, two_project_root, scratch_tmux_dirs)

    assert result.returncode == 0, result.stdout + result.stderr
    assert [log.exists() for log in (small_and_old, small_only, old_only)] == [
        False,
        True,
        True,
    ]


@pytest.mark.rule("CLEAN-10")
def test_a_dry_run_names_the_log_it_would_prune_and_keeps_it(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    scratch_tmux_dirs: dict[str, str],
):
    log = _log_of_age(two_project_root, "coder-1.log", size=10, hours=72)

    result = _run(tmp_path, two_project_root, scratch_tmux_dirs, "--dry-run")

    assert result.returncode == 0, result.stdout + result.stderr
    assert str(log) in result.stdout
    assert log.exists()


@pytest.mark.rule("CLEAN-10")
@pytest.mark.parametrize("argument", ["--dryrun", "project-a"])
def test_an_argument_the_script_does_not_know_is_refused_and_nothing_is_pruned(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    scratch_tmux_dirs: dict[str, str],
    argument: str,
):
    log = _log_of_age(two_project_root, "coder-1.log", size=10, hours=72)

    result = _run(tmp_path, two_project_root, scratch_tmux_dirs, argument)

    assert result.returncode == 2, result.stdout + result.stderr
    assert argument in result.stderr
    assert log.exists()
