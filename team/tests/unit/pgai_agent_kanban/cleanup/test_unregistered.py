"""Tests of team/pgai_agent_kanban/cleanup/unregistered.py: what goes of a project no longer registered."""

from __future__ import annotations

import fcntl
import os
import pathlib

import pytest

from pgai_agent_kanban.cleanup import unregistered
from pgai_agent_kanban.lib.temp_root import INSTALL_ID_FILE, PROJECT_OWNER_MARKER, project_temp_dir
from tests.fixtures.two_project import add_registered_project

DAY = 86400
needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


@pytest.fixture
def temp_root(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """The temp root every install of the test uses."""
    path = tmp_path / "temp"
    path.mkdir()
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(path))
    return path


def _write(path: pathlib.Path, text: str = "") -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _wake_batch_record(agent: str, project: str, pid: int, op: str = "wake-batch") -> str:
    return f"holder=wake-batch\npid={pid}\nop={op}:{agent}:{project}\ntask=none\n"


def _locks(root: pathlib.Path, project: str) -> list[pathlib.Path]:
    """Make one lock file of each kind that carries a project's name."""
    locks = root / "locks"
    return [
        _write(locks / f"wake-batch-coder-{project}.lock", _wake_batch_record("coder", project, os.getpid())),
        _write(locks / f"overwatch-{project}.lock"),
        _write(locks / f"overwatch-runaway-{project}.lock"),
        _write(locks / f"operator-inbox-{project}.lock"),
        _write(root / "projects" / project / "locks" / f"operator-inbox-{project}.lock"),
        _write(locks / f"repo-wake-{project}.lock"),
    ]


def _subtree(path: pathlib.Path, owner: pathlib.Path | None, changed: float) -> pathlib.Path:
    """Make the temp subtree *path*, marked as *owner*'s, everything in it last changed at *changed*."""
    _write(path / "work/deep/notes.txt", "notes\n")
    if owner is not None:
        _write(path / PROJECT_OWNER_MARKER, f"{owner}\n")
    for entry in [*path.rglob("*"), path]:
        os.utime(entry, (changed, changed))
    return path


def _lines_naming(result: unregistered.SweepResult, path: pathlib.Path) -> list[str]:
    return [line for line in result.lines if str(path) in line.split()]


@pytest.mark.rule("CLEAN-14")
def test_a_lock_file_goes_only_when_no_process_holds_it(two_project_root, temp_root):
    free, held = _locks(two_project_root, "gone"), _locks(two_project_root, "busy")
    handles = [path.open() for path in held]
    try:
        for handle in handles:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = unregistered.sweep(two_project_root)
    finally:
        for handle in handles:
            handle.close()

    assert [path for path in free if path.exists()] == []
    assert [path for path in held if not path.exists()] == []
    assert [path for path in held if not _lines_naming(result, path)] == []


@pytest.mark.rule("CLEAN-14")
def test_a_guard_record_whose_batch_still_runs_is_kept(two_project_root, temp_root, process_holder):
    locks = two_project_root / "locks"
    running, ended = locks / "wake-batch-coder-gone.record", locks / "wake-batch-writer-gone.record"
    _write(running, _wake_batch_record("coder", "gone", process_holder.start().pid, op="wake-batch-guard"))
    _write(ended, _wake_batch_record("writer", "gone", process_holder.dead_pid(), op="wake-batch-guard"))

    unregistered.sweep(two_project_root)

    assert (running.exists(), ended.exists()) == (True, False)


@pytest.mark.rule("CLEAN-14", "PROJ-03")
def test_nothing_of_a_registered_project_is_removed(two_project_root, temp_root, fixed_clock):
    old = fixed_clock.epoch - 2 * DAY
    items = {
        name: [*_locks(two_project_root, name), _subtree(temp_root / "projects" / name, two_project_root, old)]
        for name in ("project-a", "gone")
    }

    unregistered.sweep(two_project_root, now=fixed_clock.epoch)

    assert [path for path in items["project-a"] if not path.exists()] == []
    assert [path for path in items["gone"] if path.exists()] == []


@pytest.mark.rule("CLEAN-14")
@pytest.mark.parametrize("spelling", ["real-path", "symbolic-link"])
def test_an_idle_temp_subtree_this_root_owns_is_removed(two_project_root, temp_root, tmp_path, fixed_clock, spelling):
    root = two_project_root
    if spelling == "symbolic-link":
        root = tmp_path / "link"
        root.symlink_to(two_project_root)
    subtree = _subtree(temp_root / "projects/gone", two_project_root, fixed_clock.epoch - DAY - 60)

    unregistered.sweep(root, now=fixed_clock.epoch)

    assert not subtree.exists()


@pytest.mark.rule("CLEAN-14")
@pytest.mark.parametrize("why", ["no-owner-marker", "one-file-changed-within-the-day"])
def test_a_temp_subtree_not_known_to_be_safe_is_kept_and_named(two_project_root, temp_root, fixed_clock, why):
    owner = None if why == "no-owner-marker" else two_project_root
    subtree = _subtree(temp_root / "projects/gone", owner, fixed_clock.epoch - 2 * DAY)
    if owner is not None:
        os.utime(subtree / "work/deep/notes.txt", (fixed_clock.epoch - DAY + 60,) * 2)

    result = unregistered.sweep(two_project_root, now=fixed_clock.epoch)

    assert (subtree / "work/deep/notes.txt").exists()
    assert _lines_naming(result, subtree)


@pytest.mark.rule("CLEAN-14")
@pytest.mark.parametrize("who", ["another-process", "the-sweep-itself"])
def test_a_temp_subtree_a_process_runs_in_is_kept(
    two_project_root, temp_root, fixed_clock, process_holder, monkeypatch: pytest.MonkeyPatch, who
):
    subtree = _subtree(temp_root / "projects/gone", two_project_root, fixed_clock.epoch - 2 * DAY)
    if who == "the-sweep-itself":
        monkeypatch.chdir(subtree / "work/deep")
    else:
        process_holder.start(cwd=subtree / "work/deep")

    unregistered.sweep(two_project_root, now=fixed_clock.epoch)

    assert (subtree / "work/deep/notes.txt").exists()


@pytest.mark.rule("CLEAN-14")
def test_of_two_installs_sharing_a_temp_root_each_removes_only_its_own_subtree(
    two_project_root, temp_root, tmp_path, fixed_clock
):
    old = fixed_clock.epoch - 2 * DAY
    other_root = tmp_path / "other"
    _write(other_root / "projects.cfg", "[project:still-here]\npriority=1\n")
    first = _subtree(pathlib.Path(project_temp_dir(temp_root, "gone", two_project_root)), two_project_root, old)
    second = _subtree(pathlib.Path(project_temp_dir(temp_root, "gone", other_root)), other_root, old)
    assert first != second

    from_other = unregistered.sweep(other_root, now=fixed_clock.epoch)

    assert (first.exists(), second.exists()) == (True, False)
    assert [line for line in _lines_naming(from_other, first) if str(two_project_root) in line]

    _subtree(second, other_root, old)
    from_first = unregistered.sweep(two_project_root, now=fixed_clock.epoch)

    assert (first.exists(), second.exists()) == (False, True)
    assert [line for line in _lines_naming(from_first, second) if str(other_root) in line]


@pytest.mark.rule("CLEAN-14")
def test_a_moved_install_removes_its_own_subtree_and_a_new_install_at_its_old_path_keeps_it(
    two_project_root, temp_root, tmp_path, fixed_clock
):
    old_path = tmp_path / "kanban-before-the-move"
    new_install = _write(old_path / "projects.cfg", "[project:other]\npriority=1\n").parent
    _write(new_install / INSTALL_ID_FILE, "id-of-the-new-install\n")
    _write(two_project_root / INSTALL_ID_FILE, "id-of-the-moved-install\n")
    subtree = _subtree(temp_root / "projects/gone", None, fixed_clock.epoch - 2 * DAY)
    _write(subtree / PROJECT_OWNER_MARKER, f"{old_path}\nid-of-the-moved-install\n")
    for entry in (subtree / PROJECT_OWNER_MARKER, subtree):
        os.utime(entry, (fixed_clock.epoch - 2 * DAY,) * 2)

    from_new = unregistered.sweep(new_install, now=fixed_clock.epoch)

    assert subtree.exists()
    assert [line for line in _lines_naming(from_new, subtree) if "another install" in line]

    unregistered.sweep(two_project_root, now=fixed_clock.epoch)

    assert not subtree.exists()


@pytest.mark.rule("CLEAN-14")
@pytest.mark.parametrize(
    "registry",
    [
        "missing",
        "no-project",
        "colon-format",
        "not-ini",
        pytest.param("no-read-permission", marks=needs_file_permissions),
    ],
)
def test_an_unreadable_or_empty_registry_removes_nothing(two_project_root, temp_root, fixed_clock, registry):
    cfg = two_project_root / "projects.cfg"
    if registry == "missing":
        cfg.unlink()
    elif registry == "no-project":
        cfg.write_text("# no project yet\n", encoding="utf-8")
    elif registry == "colon-format":
        cfg.write_text("project-a:1\nproject-b:2\n", encoding="utf-8")
    elif registry == "not-ini":
        cfg.write_text("[project:broken\n[project:project-b]\npriority=1\n", encoding="utf-8")
    else:
        cfg.chmod(0)
    subtree = _subtree(temp_root / "projects/gone", two_project_root, fixed_clock.epoch - 2 * DAY)
    items = [*_locks(two_project_root, "gone"), subtree]

    unregistered.sweep(two_project_root, now=fixed_clock.epoch)

    assert [path for path in items if not path.exists()] == []


@pytest.mark.rule("CLEAN-14")
def test_a_dry_run_lists_what_would_go_and_removes_nothing(two_project_root, temp_root, fixed_clock, capsys):
    fixed_clock.freeze(unregistered)
    subtree = _subtree(temp_root / "projects/gone", two_project_root, fixed_clock.epoch - 2 * DAY)
    items = [*_locks(two_project_root, "gone"), subtree]

    unregistered.main(["--kanban-root", str(two_project_root), "--dry-run"])

    listed = capsys.readouterr().out.split()
    assert [path for path in items if not path.exists() or str(path) not in listed] == []
    assert (subtree / "work/deep/notes.txt").exists()

    unregistered.main(["--kanban-root", str(two_project_root)])
    assert [path for path in items if path.exists()] == []


@needs_file_permissions
@pytest.mark.rule("CLEAN-14")
def test_a_failed_removal_warns_and_the_sweep_carries_on(two_project_root, temp_root, fixed_clock):
    old = fixed_clock.epoch - 2 * DAY
    stuck = _subtree(temp_root / "projects/first", two_project_root, old)
    later = _subtree(temp_root / "projects/second", two_project_root, old)
    (stuck / "work/deep").chmod(0o500)
    try:
        result = unregistered.sweep(two_project_root, now=fixed_clock.epoch)
    finally:
        (stuck / "work/deep").chmod(0o700)

    assert (stuck.exists(), later.exists()) == (True, False)
    assert [line for line in _lines_naming(result, stuck) if "WARNING" in line]


def _ended_records(root: pathlib.Path, project: str, pid: int) -> list[pathlib.Path]:
    """The guard, lock-starvation and task-liveness records *project* leaves once its agent *pid* has ended."""
    locks, task = root / "locks", f"CODER-20260101-001-{project}"
    (root / "projects" / project / "tasks" / task).mkdir(parents=True)
    return [
        _write(locks / f"wake-batch-coder-{project}.record", _wake_batch_record("coder", project, pid)),
        _write(locks / "lock-starvation" / project / "coder.state", "deferrals=2\n"),
        _write(locks / "task-liveness" / f"{task}.record", f"task={task}\npid={pid}\n"),
    ]


@pytest.mark.rule("PROJ-03")
def test_the_guard_starvation_and_liveness_records_of_an_unregistered_project_go(
    two_project_root, temp_root, process_holder
):
    ended = process_holder.dead_pid()
    gone, registered = (_ended_records(two_project_root, name, ended) for name in ("gone", "project-a"))

    unregistered.sweep(two_project_root)

    assert [path for path in gone if path.exists()] == []
    assert [path for path in registered if not path.exists()] == []


@pytest.mark.rule("PROJ-03", "CLEAN-14")
def test_the_liveness_record_of_an_agent_still_running_is_kept(two_project_root, temp_root, process_holder):
    *_others, record = _ended_records(two_project_root, "gone", process_holder.start().pid)

    result = unregistered.sweep(two_project_root)

    assert record.exists()
    assert _lines_naming(result, record)


@pytest.mark.rule("PROJ-03", "CLEAN-14")
def test_the_lock_of_a_registered_project_that_also_reads_as_another_projects_is_kept(two_project_root, temp_root):
    """``overwatch-runaway-gone.lock``: the overwatch lock of runaway-gone, or the runaway lock of gone."""
    add_registered_project(two_project_root, "runaway-gone")
    lock = _write(two_project_root / "locks/overwatch-runaway-gone.lock")

    unregistered.sweep(two_project_root)

    assert lock.exists()


@pytest.mark.rule("CLEAN-14")
def test_a_dry_run_removes_no_record_of_an_ended_process(two_project_root, temp_root, process_holder):
    records = _ended_records(two_project_root, "gone", process_holder.dead_pid())

    result = unregistered.sweep(two_project_root, dry_run=True)

    assert [path for path in records if not path.exists()] == []
    assert result.removed == len(records)  # what the summary says would go
