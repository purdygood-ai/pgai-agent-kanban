"""Tests of team/scripts/cleanup/cleanup.sh."""

from __future__ import annotations

import datetime
import os
import pathlib
import time
from collections.abc import Iterable

import pytest

from pgai_agent_kanban.lib.temp_root import PROJECT_OWNER_MARKER
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

HOUR = 3600
DAY = 24 * HOUR


def _run(
    tmp_path: pathlib.Path,
    root: pathlib.Path,
    arguments: str = "",
    *,
    path_dirs: Iterable[pathlib.Path] = (),
    **settings: str,
) -> BashResult:
    """Run cleanup.sh on *root*, its temp root and tmux directories inside *tmp_path*."""
    private = {}
    for name, folder in (
        ("PGAI_AGENT_KANBAN_TEMP_DIR", "temp"),
        ("TMUX_TMPDIR", "tmux"),
        ("PGAI_TEST_TMUX_ROOT", "test-tmux"),
    ):
        (tmp_path / folder).mkdir(exist_ok=True)
        private[name] = str(tmp_path / folder)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), **private, **settings},
    )
    return run_bash(tmp_path, f"bash scripts/cleanup/cleanup.sh {arguments}", base_env=env)


def _write(path: pathlib.Path, text: str, *, age: float = 0) -> pathlib.Path:
    """Write *text* to *path*, last changed *age* seconds ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    then = time.time() - age
    os.utime(path, (then, then))
    return path


def _files(*folders: pathlib.Path) -> dict[pathlib.Path, bytes]:
    return {path: path.read_bytes() for folder in folders for path in folder.rglob("*") if path.is_file()}


@pytest.mark.rule("CLEAN-01")
def test_a_full_run_leaves_every_task_folder_and_finished_item_in_place(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    project = two_project_root / "projects/project-a"
    archive = two_project_root / "archive/project-a"
    age = 4000 * DAY
    for number, state in enumerate(("DONE", "WONT-DO", "BLOCKED", "BACKLOG"), start=1):
        task = project / f"tasks/CODER-20150101-{number:03d}-old-work"
        _write(task / "status.md", f"## State\n{state}\n", age=age)
        _write(task / "logs/run.log", "short\n", age=age)
        _write(task / "artifacts/result.md", "result\n", age=age)
        os.utime(task, (time.time() - age,) * 2)
    _write(project / "bugs/BUG-0001-old.md", "## Status\ndone\n", age=age)
    _write(project / "priority/PRIORITY-0001-old.md", "## Status\ndone\n", age=age)
    _write(project / "requirements/v1.0.0-old.md", "## Status\nshipped\n", age=age)
    _write(archive / "tasks/CODER-20140101-001-older/status.md", "## State\nDONE\n", age=age)
    before = _files(project, archive)

    result = _run(
        tmp_path,
        two_project_root,
        "--project project-a",
        PGAI_CLEANUP_TASK_RETENTION_DAYS="0",
        PGAI_CLEANUP_RETENTION_DAYS="0",
    )

    assert result.returncode == 0, result.stderr
    after = _files(project, archive)
    assert {path: after.get(path) for path in before} == before


def _project_lines(result: BashResult) -> list[str]:
    """The per-project result lines of a run over every project, without their time stamps."""
    found = [line.partition("cleanup: ")[2] for line in result.stdout.splitlines()]
    return [line for line in found if line.startswith("project '") and (line.endswith(": ok") or ": FAILED" in line)]


@pytest.mark.rule("CLEAN-08")
def test_a_run_without_a_project_runs_each_registered_project_in_turn(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    add_registered_project(two_project_root, "third")
    (two_project_root / "projects/unregistered").mkdir()

    result = _run(tmp_path, two_project_root)

    assert result.returncode == 0, result.stderr
    assert _project_lines(result) == ["project 'project-a': ok", "project 'project-b': ok", "project 'third': ok"]


@pytest.mark.rule("CLEAN-08")
def test_a_failing_project_does_not_stop_the_others_and_the_first_failure_is_the_exit_status(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    add_registered_project(two_project_root, "third")
    brief = _write(two_project_root / "briefs/old-brief.md", "brief\n", age=40 * DAY)
    recording_shims.add(
        "mkdir",
        body='case "$*" in\n'
        "  *projects/project-a/tasks/archive*) exit 7 ;;\n"
        "  *projects/third/tasks/archive*) exit 9 ;;\n"
        "esac\n"
        'exec /usr/bin/mkdir "$@"',
    )

    result = _run(tmp_path, two_project_root, path_dirs=[recording_shims.bin_dir])

    assert result.returncode == 7, result.stdout + result.stderr
    moved = two_project_root / "projects/project-b/tasks/archive/briefs/old-brief.md"
    assert (moved.exists(), brief.exists()) == (True, False)
    assert [line.split(" (")[0] for line in _project_lines(result)] == [
        "project 'project-a': FAILED",
        "project 'project-b': ok",
        "project 'third': FAILED",
    ]


def _liveness_record(root: pathlib.Path, task: str, pid: int | str) -> pathlib.Path:
    text = f"holder=wake\npid={pid}\nop=dispatch\ntask={task}\npid_start=\nboot_id=\n"
    return _write(root / f"locks/task-liveness/{task}.record", text)


@pytest.mark.rule("CLEAN-09")
def test_only_the_readable_record_of_a_dead_agent_whose_task_is_in_no_project_is_deleted(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, process_holder: ProcessHolder
) -> None:
    dead = process_holder.dead_pid()
    here, elsewhere = "CODER-20260101-001-here", "CODER-20260101-002-elsewhere"
    (two_project_root / "projects/project-a/tasks" / here).mkdir()
    (two_project_root / "projects/project-b/tasks" / elsewhere).mkdir()
    gone = _liveness_record(two_project_root, "CODER-20260101-003-gone", dead)
    cut_short = _liveness_record(two_project_root, "CODER-20260101-005-cut-short", dead)
    cut_short.write_text("holder=wake\n", encoding="utf-8")
    locked = _liveness_record(two_project_root, "CODER-20260101-006-locked", dead)
    kept = {
        "task in this project": _liveness_record(two_project_root, here, dead),
        "task in another project": _liveness_record(two_project_root, elsewhere, dead),
        "agent alive": _liveness_record(two_project_root, "CODER-20260101-004-alive", process_holder.start().pid),
        "record cut short": cut_short,
        "record not readable": locked,
    }
    locked.chmod(0o000)

    result = _run(tmp_path, two_project_root, "--project project-a")

    assert result.returncode == 0, result.stderr
    assert not gone.exists()
    assert {why for why, record in kept.items() if not record.exists()} == set()


@pytest.mark.rule("CLEAN-09")
@pytest.mark.parametrize("fault", ["missing", "empty", "unreadable"])
def test_no_liveness_record_is_deleted_when_the_project_list_cannot_be_read(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, process_holder: ProcessHolder, fault: str
) -> None:
    record = _liveness_record(two_project_root, "CODER-20260101-001-unknown", process_holder.dead_pid())
    registry = two_project_root / "projects.cfg"
    if fault == "missing":
        registry.unlink()
    elif fault == "empty":
        registry.write_text("", encoding="utf-8")
    else:
        registry.chmod(0o000)

    result = _run(tmp_path, two_project_root, "--project project-a")

    assert "task-liveness" in result.stdout, result.stderr
    assert record.exists()


@pytest.mark.rule("CLEAN-09")
def test_a_dry_run_names_a_leftover_liveness_record_and_keeps_it(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, process_holder: ProcessHolder
) -> None:
    record = _liveness_record(two_project_root, "CODER-20260101-001-gone", process_holder.dead_pid())

    result = _run(tmp_path, two_project_root, "--project project-a --dry-run")

    assert result.returncode == 0, result.stderr
    assert str(record) in result.stdout
    assert record.exists()


@pytest.mark.rule("CLEAN-10")
def test_only_a_batch_log_both_small_and_old_is_trivial(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> None:
    logs = two_project_root / "logs/agents"
    small_and_old = _write(logs / "coder-batch-1.log", "x" * 1699, age=7 * HOUR)
    small_only = _write(logs / "coder-batch-2.log", "x" * 1699, age=5 * HOUR)
    old_only = _write(logs / "coder-batch-3.log", "x" * 1700, age=7 * HOUR)

    result = _run(tmp_path, two_project_root, "--project project-a --trivial-only")

    assert result.returncode == 0, result.stderr
    assert [log.exists() for log in (small_and_old, small_only, old_only)] == [False, True, True]


@pytest.mark.rule("CLEAN-10")
def test_a_large_log_is_deleted_only_once_past_retention(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    logs = two_project_root / "logs/agents"
    past = _write(logs / "coder-batch-1.log", "x" * 5000, age=32 * DAY)
    within = _write(logs / "coder-batch-2.log", "x" * 5000, age=29 * DAY)

    result = _run(tmp_path, two_project_root, "--project project-a")

    assert result.returncode == 0, result.stderr
    assert (past.exists(), within.exists()) == (False, True)


@pytest.mark.rule("CLEAN-10")
@pytest.mark.parametrize("folder", ["logs/debug", "projects/project-b/logs/debug"])
def test_a_debug_log_of_an_earlier_day_is_rotated_and_an_old_copy_is_deleted(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, folder: str
) -> None:
    debug = two_project_root / folder
    log = _write(debug / "coder.log", "earlier\n", age=2 * DAY)
    day = datetime.datetime.fromtimestamp(log.stat().st_mtime, datetime.UTC).strftime("%Y%m%d")
    past = _write(debug / "archive/20200101-coder.log", "past\n", age=32 * DAY)
    within = _write(debug / "archive/20200102-coder.log", "within\n", age=29 * DAY)

    result = _run(tmp_path, two_project_root, "--project project-a")

    assert result.returncode == 0, result.stderr
    assert (debug / f"archive/{day}-coder.log").read_text(encoding="utf-8") == "earlier\n"
    assert log.read_text(encoding="utf-8") == ""
    assert (past.exists(), within.exists()) == (False, True)


@pytest.mark.rule("CLEAN-14")
@pytest.mark.parametrize(("arguments", "stays"), [("", False), ("--dry-run", True)], ids=["real-run", "dry-run"])
def test_a_full_run_clears_an_unregistered_projects_leftovers_and_a_dry_run_only_names_them(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, arguments: str, stays: bool
) -> None:
    registered = _write(two_project_root / "locks/overwatch-project-b.lock", "")
    lock = _write(two_project_root / "locks/overwatch-gone.lock", "")
    subtree = tmp_path / "temp/projects/gone"
    _write(subtree / "notes.txt", "notes\n", age=2 * DAY)
    _write(subtree / PROJECT_OWNER_MARKER, f"{two_project_root}\n", age=2 * DAY)
    os.utime(subtree, (time.time() - 2 * DAY,) * 2)

    result = _run(tmp_path, two_project_root, f"--project project-a {arguments}")

    assert result.returncode == 0, result.stderr
    assert [path for path in (lock, subtree) if str(path) not in result.stdout] == []
    assert (lock.exists(), subtree.exists(), registered.exists()) == (stays, stays, True)


@pytest.mark.rule("CLEAN-14")
def test_a_leftover_that_cannot_be_removed_is_warned_about_and_the_later_steps_still_run(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    subtree = tmp_path / "temp/projects/gone"
    stuck = _write(subtree / "sealed/notes.txt", "notes\n", age=2 * DAY)
    _write(subtree / PROJECT_OWNER_MARKER, f"{two_project_root}\n", age=2 * DAY)
    for folder in (stuck.parent, subtree):
        os.utime(folder, (time.time() - 2 * DAY,) * 2)
    brief = _write(two_project_root / "briefs/old-brief.md", "brief\n", age=40 * DAY)
    stuck.parent.chmod(0o500)

    try:
        result = _run(tmp_path, two_project_root, "--project project-a")
    finally:
        stuck.parent.chmod(0o700)

    assert result.returncode == 0, result.stderr
    assert stuck.exists()
    assert [line for line in result.stdout.splitlines() if "WARNING" in line and str(subtree) in line], result.stdout
    moved = two_project_root / "projects/project-a/tasks/archive/briefs/old-brief.md"
    assert (moved.exists(), brief.exists()) == (True, False)
