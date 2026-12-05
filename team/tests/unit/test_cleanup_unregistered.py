"""
test_cleanup_unregistered.py
============================
Behavioral unit tests for pgai_agent_kanban.cleanup.unregistered and the
cleanup.sh step that runs it.

Locked contracts:

  1. In a fixture root with one registered and one unregistered project, the
     unregistered project's wake-batch .record/.lock, lock-starvation folder,
     overwatch and overwatch-runaway locks, operator-inbox locks (locks/ and
     its own folder), task-liveness record, wake-idle and wake-halt stamps,
     repo-wake lock and day-old temp subtree are removed, one line each.
  2. A lock of the unregistered project held by another process (a real
     flock) is kept and logged as kept with its holder; once released, the
     next sweep removes it.
  3. A registered project's records, install-wide records, a repo-wake lock
     whose id a registered project also resolves to, an overwatch-runaway
     lock a registered project could own, a wake-batch lock whose op names
     no project, a live record, a temp subtree modified within the last
     day, and a temp subtree whose age cannot be read (kept, naming the read
     failure) are untouched.
  4. With projects.cfg missing, empty or unreadable nothing is removed.
  5. --dry-run lists the same items and removes nothing.
  6. cleanup.sh runs the sweep as Step 2c: --dry-run reports the same items
     and removes nothing, a full run removes them, and --help names it.
  7. Two installs sharing one temp root: a temp subtree goes only when its
     owner marker (.kanban-root) names this kanban root. One whose marker
     names another root is kept, one line naming that root; one with no
     marker, or a marker naming none, is kept, one line giving the command
     that removes it by hand. pgai_project_temp_dir writes the marker when
     it creates a subtree and never rewrites one. A full cleanup.sh run of
     one root leaves the other root's subtree in place, and its result line
     counts what the sweep removed; a run without --project sweeps once.

Every root is a throwaway directory under pytest's tmp_path; nothing here
points at the live install.
"""

import fcntl
import os
import pathlib
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.cleanup import unregistered
from pgai_agent_kanban.lib.temp_root import PROJECT_OWNER_MARKER
from pgai_agent_kanban.ops.locks import boot_id, proc_start_time
from tests.unit.shell_harness import run_bash

_CLEANUP_SCRIPT = "scripts/cleanup/cleanup.sh"
_GONE = "gone"
_KEPT_TASK = "CODER-20260101-001-alpha-task"
_GONE_TASK = "CODER-20260101-002-gone-task"
_DAY_AND_AN_HOUR = 86400 + 3600


def _record(path: pathlib.Path, *, pid: int, op: str, task: str = "none", live: bool = False) -> None:
    """Write a provenance record; *live* stamps this process's start time and boot so it reads as held."""
    lines = ["holder=test", f"pid={pid}", f"op={op}", f"task={task}"]
    if live:
        lines += [f"pid_start={proc_start_time(str(pid))}", f"boot_id={boot_id()}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _dead_pid() -> int:
    """A pid no process has: one just reaped."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def _age(path: pathlib.Path, seconds: float) -> None:
    """Set *path* and everything under it to *seconds* old."""
    moment = time.time() - seconds
    for parent, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            os.utime(os.path.join(parent, name), (moment, moment), follow_symlinks=False)
    os.utime(path, (moment, moment))


def _mark(subtree: pathlib.Path, root: pathlib.Path) -> None:
    """Write *subtree*'s owner marker naming *root*, as pgai_project_temp_dir writes it."""
    (subtree / PROJECT_OWNER_MARKER).write_text(f"{root}\n", encoding="utf-8")


def _fixture(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, dict[str, list[pathlib.Path]]]:
    """A root registering ``alpha``, with bookkeeping of ``alpha``, of ``gone`` and install-wide.

    Returns ``(root, temp_root, paths)``; ``paths["gone"]`` is every item the
    sweep removes, ``paths["untouched"]`` every one it must leave.
    """
    # Resolved, so the paths the sweep prints are the paths built here.
    root = tmp_path.resolve() / "kanban_root"
    temp_root = tmp_path.resolve() / "temp_root"
    locks = root / "locks"
    liveness = locks / "task-liveness"
    for directory in (
        liveness,
        locks / "lock-starvation" / "alpha",
        locks / "lock-starvation" / _GONE,
        root / "projects" / "alpha" / "tasks" / _KEPT_TASK,
        root / "projects" / "alpha" / "locks",
        root / "projects" / _GONE / "tasks" / _GONE_TASK,
        root / "projects" / _GONE / "locks",
        temp_root / "projects" / "alpha" / "worktrees",
        temp_root / "projects" / _GONE / "worktrees" / "old",
    ):
        directory.mkdir(parents=True)
    (root / "projects.cfg").write_text("[project:alpha]\npriority = 1\n", encoding="utf-8")
    (root / "projects" / _GONE / "README.md").write_text("kept\n", encoding="utf-8")
    (locks / "lock-starvation" / _GONE / "coder.state").write_text("deferrals=4\n", encoding="utf-8")
    (locks / "lock-starvation" / "alpha" / "coder.state").write_text("deferrals=1\n", encoding="utf-8")

    dead = _dead_pid()
    _record(locks / f"wake-batch-coder-{_GONE}.record", pid=dead, op=f"wake-batch:coder:{_GONE}")
    # A released step lock is empty: its project is read from the record beside it.
    (locks / f"wake-batch-coder-{_GONE}.lock").write_text("", encoding="utf-8")
    _record(locks / f"wake-batch-pm-{_GONE}.lock", pid=dead, op=f"wake-batch-guard:pm:{_GONE}")
    _record(liveness / f"{_GONE_TASK}.record", pid=dead, op="dispatch", task=_GONE_TASK)
    gone_files = {
        f"overwatch-{_GONE}.lock",
        f"overwatch-runaway-{_GONE}.lock",
        f"operator-inbox-{_GONE}.lock",
        f"wake-idle-coder-{_GONE}.stamp",
        f"wake-halt-tester-{_GONE}.stamp",
        f"repo-wake-{_GONE}.lock",
    }
    for name in gone_files:
        (locks / name).write_text("", encoding="utf-8")
    (root / "projects" / _GONE / "locks" / f"operator-inbox-{_GONE}.lock").write_text("", encoding="utf-8")
    (temp_root / "projects" / _GONE / "worktrees" / "old" / "notes.txt").write_text("x\n", encoding="utf-8")
    _mark(temp_root / "projects" / _GONE, root)
    _age(temp_root / "projects" / _GONE, _DAY_AND_AN_HOUR)

    # The registered project's, and the install-wide, bookkeeping.
    _record(locks / "wake-batch-coder-alpha.record", pid=dead, op="wake-batch:coder:alpha")
    _record(locks / "wake-batch-writer.record", pid=dead, op="wake-batch:writer")
    # Its name ends in gone's, but no op names a project: never attributed by name alone.
    (locks / "wake-batch-cm-gone.lock").write_text("", encoding="utf-8")
    _record(liveness / f"{_KEPT_TASK}.record", pid=dead, op="dispatch", task=_KEPT_TASK)
    untouched_files = {
        "overwatch-alpha.lock",
        # Also the overwatch lock of a project 'runaway-alpha': alpha's runaway lock.
        "overwatch-runaway-alpha.lock",
        "operator-inbox-alpha.lock",
        "wake-idle-coder-alpha.stamp",
        "wake-halt-pm-alpha.stamp",
        "repo-wake-alpha.lock",
        "temp-purge-skip-streak.lock",
        "process-reap-unreadable-streak.lock",
        "Not_A_Project.lock",
    }
    for name in untouched_files:
        (locks / name).write_text("", encoding="utf-8")
    (root / "projects" / "alpha" / "locks" / "operator-inbox-alpha.lock").write_text("", encoding="utf-8")
    (temp_root / "projects" / "alpha" / "worktrees" / "w.txt").write_text("x\n", encoding="utf-8")
    _mark(temp_root / "projects" / "alpha", root)
    _age(temp_root / "projects" / "alpha", _DAY_AND_AN_HOUR)

    paths = {
        "gone": [
            locks / f"wake-batch-coder-{_GONE}.record",
            locks / f"wake-batch-coder-{_GONE}.lock",
            locks / f"wake-batch-pm-{_GONE}.lock",
            locks / "lock-starvation" / _GONE,
            liveness / f"{_GONE_TASK}.record",
            root / "projects" / _GONE / "locks" / f"operator-inbox-{_GONE}.lock",
            temp_root / "projects" / _GONE,
            *(locks / name for name in sorted(gone_files)),
        ],
        "untouched": [
            locks / "wake-batch-coder-alpha.record",
            locks / "wake-batch-writer.record",
            locks / "wake-batch-cm-gone.lock",
            locks / "lock-starvation" / "alpha",
            liveness / f"{_KEPT_TASK}.record",
            root / "projects" / "alpha" / "locks" / "operator-inbox-alpha.lock",
            root / "projects" / _GONE / "README.md",
            root / "projects" / _GONE / "tasks" / _GONE_TASK,
            root / "projects" / _GONE / "locks",
            temp_root / "projects" / "alpha",
            *(locks / name for name in sorted(untouched_files)),
        ],
    }
    return root, temp_root, paths


def _sweep(root: pathlib.Path, temp_root: pathlib.Path, monkeypatch, **kwargs) -> unregistered.SweepResult:
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(temp_root))
    return unregistered.sweep(root, **kwargs)


def _lines_naming(result: unregistered.SweepResult, path: pathlib.Path) -> list[str]:
    return [line for line in result.lines if f" {path} (" in line]


class _HeldLock:
    """A real flock on *path* held by a second process until :meth:`release`."""

    def __init__(self, path: pathlib.Path) -> None:
        code = (
            "import fcntl, os, sys\n"
            "fd = os.open(sys.argv[1], os.O_RDWR)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX)\n"
            "print('held', flush=True)\n"
            "sys.stdin.read()\n"
        )
        self._proc = subprocess.Popen(
            [sys.executable, "-c", code, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        assert self._proc.stdout.readline().strip() == "held"

    def release(self) -> None:
        self._proc.stdin.close()
        self._proc.wait(timeout=10)


# ---------------------------------------------------------------------------
# 1 and 3. What goes, one line each; what stays
# ---------------------------------------------------------------------------


def test_every_kind_of_an_unregistered_projects_bookkeeping_goes_with_one_line_each(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    root, temp_root, paths = _fixture(tmp_path)

    result = _sweep(root, temp_root, monkeypatch)

    report = "\n".join(result.lines)
    assert result.failed == 0, report
    for path in paths["gone"]:
        assert not path.exists(), f"{path} should be gone\n{report}"
        lines = _lines_naming(result, path)
        assert len(lines) == 1 and " removed " in lines[0] and f"'{_GONE}'" in lines[0], f"{path}\n{report}"
    assert result.removed == len(paths["gone"]), report
    assert result.kept == 0, report
    assert report.splitlines()[-1].endswith(
        f"removed {len(paths['gone'])}, kept 0, failed 0 (registered: alpha)"
    ), report


def test_registered_and_install_wide_bookkeeping_is_untouched(tmp_path: pathlib.Path, monkeypatch) -> None:
    root, temp_root, paths = _fixture(tmp_path)
    # A folder's own mtime moves when a file in it goes, so files are compared by mtime and folders by presence.
    before = {path: path.stat().st_mtime_ns for path in paths["untouched"] if path.is_file()}

    result = _sweep(root, temp_root, monkeypatch)

    report = "\n".join(result.lines)
    for path in paths["untouched"]:
        assert path.exists(), f"{path} was removed\n{report}"
        assert path not in before or path.stat().st_mtime_ns == before[path], f"{path} was touched\n{report}"
        assert not _lines_naming(result, path), f"{path} was narrated\n{report}"


def test_a_temp_subtree_changed_within_the_last_day_is_kept_and_logged(tmp_path: pathlib.Path, monkeypatch) -> None:
    root, temp_root, _ = _fixture(tmp_path)
    subtree = temp_root / "projects" / _GONE
    (subtree / "worktrees" / "old" / "fresh.txt").write_text("written now\n", encoding="utf-8")

    result = _sweep(root, temp_root, monkeypatch)

    assert (subtree / "worktrees" / "old" / "notes.txt").is_file()
    lines = _lines_naming(result, subtree)
    assert len(lines) == 1 and " kept " in lines[0] and "within the last day" in lines[0], result.lines


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a folder whatever its mode")
def test_a_temp_subtree_whose_age_cannot_be_read_is_kept_naming_the_failure(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    root, temp_root, _ = _fixture(tmp_path)
    subtree = temp_root / "projects" / _GONE
    unreadable = subtree / "worktrees" / "old"
    unreadable.chmod(0)
    try:
        result = _sweep(root, temp_root, monkeypatch)
    finally:
        unreadable.chmod(0o755)

    assert (unreadable / "notes.txt").is_file()
    lines = _lines_naming(result, subtree)
    assert len(lines) == 1 and " kept " in lines[0], result.lines
    assert "its age could not be read" in lines[0] and "Permission denied" in lines[0], result.lines


def test_a_record_whose_process_still_runs_is_kept(tmp_path: pathlib.Path, monkeypatch) -> None:
    root, temp_root, _ = _fixture(tmp_path)
    record = root / "locks" / f"wake-batch-coder-{_GONE}.record"
    liveness = root / "locks" / "task-liveness" / f"{_GONE_TASK}.record"
    _record(record, pid=os.getpid(), op=f"wake-batch:coder:{_GONE}", live=True)
    _record(liveness, pid=os.getpid(), op="dispatch", task=_GONE_TASK, live=True)

    result = _sweep(root, temp_root, monkeypatch)

    for path in (record, liveness):
        assert path.is_file(), result.lines
        lines = _lines_naming(result, path)
        assert len(lines) == 1 and " kept " in lines[0], result.lines


# ---------------------------------------------------------------------------
# 2. A held lock is kept, then removed once free
# ---------------------------------------------------------------------------


def test_a_lock_held_by_another_process_is_kept_and_logged_until_it_is_free(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    root, temp_root, _ = _fixture(tmp_path)
    lock = root / "locks" / f"overwatch-{_GONE}.lock"
    _record(lock, pid=os.getpid(), op=f"overwatch-firing:{_GONE}")
    holder = _HeldLock(lock)
    try:
        result = _sweep(root, temp_root, monkeypatch)
        assert lock.is_file(), result.lines
        lines = _lines_naming(result, lock)
        assert len(lines) == 1 and " kept " in lines[0], result.lines
        assert "held by another process" in lines[0] and f"op=overwatch-firing:{_GONE}" in lines[0], lines
        # The probe never took the lock from its holder.
        probe = os.open(lock, os.O_RDONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(probe)
    finally:
        holder.release()

    again = _sweep(root, temp_root, monkeypatch)

    assert not lock.exists(), again.lines
    assert any(" removed " in line for line in _lines_naming(again, lock)), again.lines


# ---------------------------------------------------------------------------
# 4. No usable registry, nothing removed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "registry",
    [None, "", "# no projects\n", "not ini at all\n"],
    ids=["missing", "empty", "no-project", "unreadable"],
)
def test_without_a_usable_registry_nothing_is_removed(tmp_path: pathlib.Path, monkeypatch, registry) -> None:
    root, temp_root, paths = _fixture(tmp_path)
    cfg = root / "projects.cfg"
    if registry is None:
        cfg.unlink()
    else:
        cfg.write_text(registry, encoding="utf-8")

    result = _sweep(root, temp_root, monkeypatch)

    assert all(path.exists() for path in paths["gone"] + paths["untouched"]), result.lines
    assert result.removed == 0 and len(result.lines) == 1, result.lines
    assert "skipped" in result.lines[0] and "nothing removed" in result.lines[0], result.lines


# ---------------------------------------------------------------------------
# 5. --dry-run
# ---------------------------------------------------------------------------


def test_dry_run_lists_the_same_items_and_removes_nothing(tmp_path: pathlib.Path, monkeypatch) -> None:
    root, temp_root, paths = _fixture(tmp_path)

    preview = _sweep(root, temp_root, monkeypatch, dry_run=True)

    for path in paths["gone"] + paths["untouched"]:
        assert path.exists(), preview.lines
    for path in paths["gone"]:
        lines = _lines_naming(preview, path)
        assert len(lines) == 1 and "[DRY-RUN] would remove" in lines[0], preview.lines
    assert preview.removed == len(paths["gone"]), preview.lines


def test_the_module_runs_by_file_path_with_a_dry_run(tmp_path: pathlib.Path) -> None:
    root, temp_root, paths = _fixture(tmp_path)
    module = pathlib.Path(unregistered.__file__)
    env = {**os.environ, "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root)}
    env.pop("PYTHONPATH", None)

    result = subprocess.run(
        [sys.executable, str(module), "--kanban-root", str(root), "--dry-run"],
        capture_output=True,
        text=True,
        cwd="/",
        env=env,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("[DRY-RUN] would remove") == len(paths["gone"]), result.stdout
    assert all(path.exists() for path in paths["gone"]), result.stdout


# ---------------------------------------------------------------------------
# 6. cleanup.sh Step 2c
# ---------------------------------------------------------------------------


def _cleanup_env(root: pathlib.Path, temp_root: pathlib.Path, home: pathlib.Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    return {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root),
        "PGAI_TASKS_DIR": "",
        "PGAI_PROJECT_ROOT": "",
        "PGAI_PROJECT_NAME": "",
        "HOME": str(home),
        "STOP_FILE": "",
        "PGAI_CLEANUP_SCRATCH_MAX_DAYS": "",
    }


def _cleanup_fixture(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, dict[str, list[pathlib.Path]]]:
    root, temp_root, paths = _fixture(tmp_path)
    (root / "logs" / "agents").mkdir(parents=True)
    (root / "projects" / "alpha" / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
        encoding="utf-8",
    )
    return root, temp_root, paths


def test_cleanup_dry_run_reports_step_2c_items_and_removes_nothing(tmp_path: pathlib.Path) -> None:
    root, temp_root, paths = _cleanup_fixture(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --dry-run --project alpha",
        extra_env=_cleanup_env(root, temp_root, tmp_path / "home"),
        timeout=120,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "--- Step 2c: remove bookkeeping of projects not registered in projects.cfg ---" in output, output
    for path in paths["gone"]:
        assert path.exists(), output
        assert f"unregistered: [DRY-RUN] would remove {path} (" in output, f"{path}\n{output}"
    for path in paths["untouched"]:
        assert path.exists(), output
    assert f"unregistered_projects: bookkeeping of unregistered projects: would remove {len(paths['gone'])}" in output


def test_cleanup_full_run_removes_step_2c_items(tmp_path: pathlib.Path) -> None:
    root, temp_root, paths = _cleanup_fixture(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --project alpha",
        extra_env=_cleanup_env(root, temp_root, tmp_path / "home"),
        timeout=120,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    liveness = root / "locks" / "task-liveness" / f"{_GONE_TASK}.record"
    # Step 2b, which runs first, already removes a record whose task no registered project holds.
    assert f"delete task-liveness record (task folder exists in no project): {liveness}" in output, output
    for path in paths["gone"]:
        assert not path.exists(), f"{path}\n{output}"
        assert path == liveness or f"unregistered: removed {path} (" in output, f"{path}\n{output}"
    for path in paths["untouched"]:
        assert path.exists(), f"{path}\n{output}"


def test_cleanup_help_names_step_2c(tmp_path: pathlib.Path) -> None:
    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --help")

    assert result.returncode == 0, result.stderr
    assert "Step 2c remove bookkeeping naming a project projects.cfg does not" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# 7. Two installs sharing one temp root: the owner marker decides
# ---------------------------------------------------------------------------


def test_a_temp_subtree_another_roots_marker_names_is_kept_with_one_line_naming_that_root(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    root, temp_root, _ = _fixture(tmp_path)
    other_root = tmp_path.resolve() / "other_root"
    other_root.mkdir()
    subtree = temp_root / "projects" / _GONE
    _mark(subtree, other_root)
    _age(subtree, 3 * 86400)

    result = _sweep(root, temp_root, monkeypatch)

    assert (subtree / "worktrees" / "old" / "notes.txt").is_file(), result.lines
    lines = _lines_naming(result, subtree)
    assert len(lines) == 1 and " kept " in lines[0], result.lines
    assert f"names kanban root {other_root}, not this one ({root})" in lines[0], lines


def test_a_marker_naming_this_root_by_another_spelling_still_owns_the_subtree(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    root, temp_root, _ = _fixture(tmp_path)
    alias = tmp_path.resolve() / "alias_root"
    alias.symlink_to(root)
    subtree = temp_root / "projects" / _GONE
    _mark(subtree, alias)
    _age(subtree, _DAY_AND_AN_HOUR)

    result = _sweep(root, temp_root, monkeypatch)

    assert not subtree.exists(), result.lines
    assert " removed " in _lines_naming(result, subtree)[0], result.lines


@pytest.mark.parametrize("marker", [None, "", "\n"], ids=["missing", "empty", "blank-line"])
def test_a_temp_subtree_without_an_owner_is_kept_with_the_command_that_removes_it(
    tmp_path: pathlib.Path, monkeypatch, marker
) -> None:
    root, temp_root, _ = _fixture(tmp_path)
    subtree = temp_root / "projects" / _GONE
    if marker is None:
        (subtree / PROJECT_OWNER_MARKER).unlink()
    else:
        (subtree / PROJECT_OWNER_MARKER).write_text(marker, encoding="utf-8")
    _age(subtree, 3 * 86400)

    result = _sweep(root, temp_root, monkeypatch)

    assert (subtree / "worktrees" / "old" / "notes.txt").is_file(), result.lines
    lines = _lines_naming(result, subtree)
    assert len(lines) == 1 and " kept " in lines[0], result.lines
    assert lines[0].endswith(f"rm -rf -- {subtree}"), lines
    assert result.kept == 1, result.lines


def _project_temp_dir(tmp_path: pathlib.Path, root: pathlib.Path, temp_root: pathlib.Path, name: str):
    return run_bash(
        tmp_path,
        f"source scripts/lib/temp.sh && pgai_project_temp_dir {name}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root)},
    )


def test_pgai_project_temp_dir_marks_a_subtree_it_creates_and_never_rewrites_a_marker(
    tmp_path: pathlib.Path,
) -> None:
    root_a = tmp_path.resolve() / "root_a"
    root_b = tmp_path.resolve() / "root_b"
    root_a.mkdir()
    root_b.mkdir()
    temp_root = tmp_path.resolve() / "shared_temp"
    marker = temp_root / "projects" / "beta" / PROJECT_OWNER_MARKER

    first = _project_temp_dir(tmp_path, root_b, temp_root, "beta")
    again = _project_temp_dir(tmp_path, root_a, temp_root, "beta")

    assert first.returncode == 0 and again.returncode == 0, first.stderr + again.stderr
    assert first.stdout.strip() == again.stdout.strip() == str(temp_root / "projects" / "beta"), first.stdout
    assert marker.read_text(encoding="utf-8") == f"{root_b}\n"


def _two_root_fixture(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Roots A (registers alpha) and B (registers beta) sharing one temp root.

    B's BLOCKED task worktree is three days old under the shared
    ``projects/beta``, marked as B's; ``projects/gone`` is A's leftover of
    an unregistered project, a day and an hour old.
    """
    base = tmp_path.resolve()
    temp_root = base / "shared_temp"
    roots = {"alpha": base / "root_a", "beta": base / "root_b"}
    for name, root in roots.items():
        (root / "logs" / "agents").mkdir(parents=True)
        (root / "projects" / name).mkdir(parents=True)
        (root / "projects.cfg").write_text(f"[project:{name}]\npriority = 1\n", encoding="utf-8")
        (root / "projects" / name / "release-state.md").write_text(
            "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
            encoding="utf-8",
        )
    beta = temp_root / "projects" / "beta"
    (beta / "worktrees" / "BETA-0001" / "src").mkdir(parents=True)
    (beta / "worktrees" / "BETA-0001" / "src" / "work.py").write_text("work = 1\n", encoding="utf-8")
    _mark(beta, roots["beta"])
    _age(beta, 3 * 86400)
    gone = temp_root / "projects" / _GONE
    gone.mkdir(parents=True)
    _mark(gone, roots["alpha"])
    _age(gone, _DAY_AND_AN_HOUR)
    return {"root_a": roots["alpha"], "root_b": roots["beta"], "temp_root": temp_root, "beta": beta, "gone": gone}


def test_a_full_cleanup_of_one_root_leaves_the_other_roots_subtree_and_counts_what_it_removed(
    tmp_path: pathlib.Path,
) -> None:
    paths = _two_root_fixture(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --project alpha",
        extra_env=_cleanup_env(paths["root_a"], paths["temp_root"], tmp_path / "home"),
        timeout=120,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (paths["beta"] / "worktrees" / "BETA-0001" / "src" / "work.py").is_file(), output
    kept = [line for line in output.splitlines() if f"unregistered: kept {paths['beta']} (" in line]
    assert len(kept) == 1 and f"names kanban root {paths['root_b']}" in kept[0], output
    assert not paths["gone"].exists(), output
    assert f"unregistered: removed {paths['gone']} (" in output, output
    result_lines = [line for line in output.splitlines() if "cleanup: result: " in line]
    assert result_lines and "nothing to do" not in result_lines[-1], output
    assert result_lines[-1].rstrip().endswith("result: cleaned 1"), output


def test_a_run_without_a_project_sweeps_unregistered_bookkeeping_once(tmp_path: pathlib.Path) -> None:
    paths = _two_root_fixture(tmp_path)
    root = paths["root_a"]
    (root / "projects.cfg").write_text(
        "[project:alpha]\npriority = 1\n\n[project:delta]\npriority = 2\n", encoding="utf-8"
    )
    (root / "projects" / "delta").mkdir()
    (root / "projects" / "delta" / "release-state.md").write_text(
        (root / "projects" / "alpha" / "release-state.md").read_text(encoding="utf-8"), encoding="utf-8"
    )

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --dry-run",
        extra_env=_cleanup_env(root, paths["temp_root"], tmp_path / "home"),
        timeout=180,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert len([line for line in output.splitlines() if f"unregistered: kept {paths['beta']} (" in line]) == 1, output
    once = "unregistered: not swept in this project's run: this cleanup run sweeps once, in the run for project 'alpha'"
    assert once in output, output
