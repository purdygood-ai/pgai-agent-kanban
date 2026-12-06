"""
test_temp_plan.py
=================
The temp purge planner (team/pgai_agent_kanban/cleanup/temp_plan.py):

  1. A listed name of every removable class, and an entry of every
     container, is kept one minute younger than its age rule and planned
     for removal one minute older; a folder whose own time is old but which
     holds one young file is kept; a keep name (api) is kept at any age;
     the dashboard state's old folder (dashboard) goes by the default rule.
  2. In a project subtree, agent scratch older than scratch_max_days is
     planned for removal and younger scratch is kept; at 0 it is kept at any
     age. At the install-wide root an unlisted entry, provider session
     folders included, is kept at any age, and a listed one follows its
     age rule (a killed wake's hold-back report goes after a day).
  3. A worktrees/<task> entry whose task is WORKING, BLOCKED or TESTING is
     kept at any age; any other worktree goes once older than the
     container's rule. Given several tasks dirs (a shared worktree_base at
     the install-wide root), a worktree is kept when its task is live in
     any of them, and one whose task is in none goes by age. A
     worktrees/<project>/ folder (a shared worktree_base's per-project
     folder) is kept, and each worktree in it is judged against that
     project's tasks dir alone.
  4. The configured stop file and <temp root>/wakeup/stop are never planned
     for removal, and a container folder is never planned for removal.
  5. A detached/<task>/<name>/ job folder is kept at any age while the
     supervisor or job group leader its records name is alive (a short
     sleep with its real /proc start time); once neither is, it goes one
     day after its exit file was written or, with no exit, one day after
     the time started records. A detached/<task>/ folder is kept while it
     holds a job folder and goes by age once empty.
  6. Planning removes nothing.
  8. A test-runs/pgai-test-run.* scratch root older than the container's
     rule goes, and is kept while a process (a short sleep) has its working
     directory inside it, while the runner its .runner-record names is the
     same live process (this test process, with its real /proc start time),
     or when /proc cannot be listed; a record naming a process that has
     ended keeps nothing. test-runs/ itself and its other entries are kept
     at the install-wide root.
  9. The module, run with -m and by file path, prints one tab-separated line
     per entry that bash reads line by line; --help names every input.

Ages are set on the entry and on everything inside it (os.utime), against
a fixed "now"; every root is a sandbox under tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.cleanup import temp_plan
from pgai_agent_kanban.cleanup.temp_plan import (
    INSTALL_SCOPE,
    KEEP,
    PROJECT_SCOPE,
    REASONS,
    REMOVE,
    newest_mtime,
    plan_directory,
    task_state,
)
from pgai_agent_kanban.lib import process_reap
from pgai_agent_kanban.lib.temp_names import lookup
from tests.fixtures.process_progress import proc_start_time, require_procfs
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MODULE_FILE = _TEAM_DIR / "pgai_agent_kanban" / "cleanup" / "temp_plan.py"

_DAY = 86400
_MINUTE = 60
_NOW = float(int(time.time()))


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _make(path: pathlib.Path, *, inner: str = "f") -> pathlib.Path:
    """A folder at *path* holding one file named *inner*."""
    path.mkdir(parents=True, exist_ok=True)
    (path / inner).write_text("x", encoding="utf-8")
    return path


def _age(path: pathlib.Path, seconds: float) -> None:
    """Set *path* and everything under it to *seconds* before _NOW, deepest first."""
    stamp = _NOW - seconds
    if path.is_dir() and not path.is_symlink():
        for child in path.iterdir():
            _age(child, seconds)
    os.utime(path, (stamp, stamp), follow_symlinks=False)


class Sandbox:
    """A temp root with one project subtree and that project's tasks dir."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.temp_root = tmp_path / "tmp"
        self.subtree = self.temp_root / "projects" / "demo"
        self.tasks = tmp_path / "kanban" / "projects" / "demo" / "tasks"
        self.subtree.mkdir(parents=True)
        self.tasks.mkdir(parents=True)

    def task(self, task_id: str, state_block: str) -> None:
        folder = self.tasks / task_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "status.md").write_text(f"# Status\n\n{state_block}\n\n## Summary\nnone\n", encoding="utf-8")

    def plan(self, scope: str = PROJECT_SCOPE, directory: pathlib.Path | None = None, **kwargs):
        if directory is None:
            directory = self.subtree if scope == PROJECT_SCOPE else self.temp_root
        kwargs.setdefault("temp_root", self.temp_root)
        kwargs.setdefault("now", _NOW)
        if scope == PROJECT_SCOPE:
            kwargs.setdefault("tasks_dir", self.tasks)
        return {d.path: d for d in plan_directory(directory, scope=scope, **kwargs)}


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> Sandbox:
    return Sandbox(tmp_path)


def _decision(plan: dict, path: pathlib.Path) -> str:
    assert str(path) in plan, f"{path} has no plan line; plan: {sorted(plan)}"
    return plan[str(path)].decision


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


# ---------------------------------------------------------------------------
# 1. Age rules of listed names
# ---------------------------------------------------------------------------

# (relative path under the project subtree, the name-list pattern whose rule applies)
_RULED_ENTRIES = [
    pytest.param("cm-release-hook.Ab12Cd", "cm-release-hook.*", id="self-class"),
    pytest.param("lint", "lint", id="purge-class"),
    pytest.param("dashboard", "dashboard", id="old-dashboard-state-folder"),
    pytest.param("unwind-rc-v1.2.3-backup-20261118", "unwind-rc-*-backup-*", id="purge-class-14-day-rule"),
    pytest.param("worktrees/CODER-20261118-001-finished", "worktrees", id="worktrees-container-entry"),
    pytest.param("wakeup/notes", "wakeup", id="wakeup-container-entry"),
    pytest.param("token_capture/raw_output.abc", "token_capture", id="token-capture-container-entry"),
    pytest.param("detached/CODER-20261118-001-finished/r1", "detached", id="detached-job-folder-without-records"),
    pytest.param("test-runs/pgai-test-run.Ab12Cd", "test-runs", id="test-runs-scratch-root"),
]


@pytest.mark.parametrize("relative, pattern", _RULED_ENTRIES)
@pytest.mark.parametrize(
    "offset, expected", [(-_MINUTE, KEEP), (_MINUTE, REMOVE)], ids=["minute-younger-kept", "minute-older-removed"]
)
def test_a_listed_entry_goes_one_minute_past_its_age_rule_and_not_before(
    sandbox: Sandbox, relative: str, pattern: str, offset: int, expected: str
) -> None:
    rule = lookup(pattern)
    assert rule is not None and rule.pattern == pattern
    entry = _make(sandbox.subtree / relative)
    _age(entry, rule.age_days * _DAY + offset)

    plan = sandbox.plan()

    assert _decision(plan, entry) == expected, plan[str(entry)].line()
    assert plan[str(entry)].reason == ("old" if expected == REMOVE else "young")


def test_an_old_folder_holding_one_young_file_is_kept(sandbox: Sandbox) -> None:
    entry = _make(sandbox.subtree / "cm-release-hook.Old1", inner="young")
    (entry / "deep").mkdir()
    (entry / "deep" / "old").write_text("x", encoding="utf-8")
    _age(entry, 30 * _DAY)
    young = _NOW - 5 * _MINUTE
    os.utime(entry / "young", (young, young))

    plan = sandbox.plan()

    assert _decision(plan, entry) == KEEP, plan[str(entry)].line()
    assert plan[str(entry)].reason == "young"


def test_an_old_folder_whose_young_file_sits_deep_inside_is_kept(sandbox: Sandbox) -> None:
    entry = _make(sandbox.subtree / "lint")
    deep = _make(entry / "a" / "b" / "c", inner="findings.json")
    _age(entry, 30 * _DAY)
    young = _NOW - _MINUTE
    os.utime(deep / "findings.json", (young, young))

    assert _decision(sandbox.plan(), entry) == KEEP


def test_a_keep_name_is_kept_at_any_age(sandbox: Sandbox) -> None:
    project_api = _make(sandbox.subtree / "api")
    install_api = _make(sandbox.temp_root / "api")
    _age(project_api, 400 * _DAY)
    _age(install_api, 400 * _DAY)

    project_plan = sandbox.plan()
    install_plan = sandbox.plan(INSTALL_SCOPE, excluded=[sandbox.subtree])

    assert _decision(project_plan, project_api) == KEEP
    assert project_plan[str(project_api)].reason == "keep-class"
    assert _decision(install_plan, install_api) == KEEP


# ---------------------------------------------------------------------------
# 2. Agent scratch and unlisted install-wide names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "scratch_days, age, expected",
    [
        (7, 7 * _DAY + _MINUTE, REMOVE),
        (7, 7 * _DAY - _MINUTE, KEEP),
        (2, 2 * _DAY + _MINUTE, REMOVE),
        (2, _DAY, KEEP),
    ],
    ids=["default-older-removed", "default-younger-kept", "two-days-older-removed", "two-days-younger-kept"],
)
def test_agent_scratch_in_a_project_subtree_follows_scratch_max_days(
    sandbox: Sandbox, scratch_days: int, age: int, expected: str
) -> None:
    scratch = _make(sandbox.subtree / "baseline-main")
    loose = sandbox.subtree / "notes.txt"
    loose.write_text("x", encoding="utf-8")
    _age(scratch, age)
    _age(loose, age)

    plan = sandbox.plan(scratch_max_days=scratch_days)

    assert _decision(plan, scratch) == expected, plan[str(scratch)].line()
    assert _decision(plan, loose) == expected, plan[str(loose)].line()


def test_agent_scratch_is_kept_at_any_age_when_scratch_max_days_is_zero(sandbox: Sandbox) -> None:
    scratch = _make(sandbox.subtree / "baseline-main")
    _age(scratch, 400 * _DAY)

    plan = sandbox.plan(scratch_max_days=0)

    assert _decision(plan, scratch) == KEEP
    assert plan[str(scratch)].reason == "scratch-kept"


@pytest.mark.parametrize(
    "name", ["claude-1000", "codex-abc", "gemini-xyz", "sandbox-AbC123", "BUG-0001-draft.md", "baseline-main"]
)
def test_an_unlisted_install_wide_entry_is_kept_at_any_age(sandbox: Sandbox, name: str) -> None:
    entry = _make(sandbox.temp_root / name)
    _age(entry, 400 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE, excluded=[sandbox.subtree])

    assert _decision(plan, entry) == KEEP
    assert plan[str(entry)].reason == "unlisted"


def test_a_listed_install_wide_entry_follows_its_age_rule(sandbox: Sandbox) -> None:
    old = _make(sandbox.temp_root / "cm-release-hook.old")
    young = _make(sandbox.temp_root / "cm-release-hook.new")
    _age(old, _DAY + _MINUTE)
    _age(young, _DAY - _MINUTE)

    plan = sandbox.plan(INSTALL_SCOPE, excluded=[sandbox.subtree])

    assert _decision(plan, old) == REMOVE
    assert _decision(plan, young) == KEEP


def test_a_hold_back_report_a_killed_wake_left_at_the_install_wide_root_is_removed(sandbox: Sandbox) -> None:
    report = sandbox.temp_root / "wake-idle-holds-coder-pgai-agent-kanban.4242"
    report.write_text("", encoding="utf-8")
    _age(report, 2 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE, excluded=[sandbox.subtree])

    assert _decision(plan, report) == REMOVE, plan[str(report)].line()
    assert plan[str(report)].reason == "old"


def test_an_excluded_project_subtree_and_its_parent_are_kept_whole(sandbox: Sandbox) -> None:
    custom = _make(sandbox.temp_root / "tmp.other-project")
    _age(sandbox.temp_root, 30 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE, excluded=[sandbox.subtree, custom])

    assert plan[str(custom)].reason == "project-subtree"
    assert _decision(plan, custom) == KEEP
    assert _decision(plan, sandbox.temp_root / "projects") == KEEP
    assert not any(path.startswith(str(sandbox.subtree)) for path in plan)


# ---------------------------------------------------------------------------
# 3. Worktrees and task state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["WORKING", "BLOCKED", "TESTING"])
def test_a_live_tasks_worktree_is_kept_at_any_age(sandbox: Sandbox, state: str) -> None:
    task_id = f"CODER-20261118-001-{state.lower()}"
    sandbox.task(task_id, f"## State\n{state}")
    worktree = _make(sandbox.subtree / "worktrees" / task_id)
    _age(worktree, 400 * _DAY)

    plan = sandbox.plan()

    assert _decision(plan, worktree) == KEEP
    assert plan[str(worktree)].reason == "live-task"


@pytest.mark.parametrize(
    "state_block",
    ["##State\nBLOCKED", "## State\n\n**WORKING**", "## State: TESTING", "## state\nworking (retrying)"],
    ids=["no-space-heading", "bold-value", "inline-value", "lowercase-with-trailing-text"],
)
def test_a_hand_edited_live_state_still_keeps_the_worktree(sandbox: Sandbox, state_block: str) -> None:
    sandbox.task("CODER-20261118-002-hand-edited", state_block)
    worktree = _make(sandbox.subtree / "worktrees" / "CODER-20261118-002-hand-edited")
    _age(worktree, 400 * _DAY)

    assert _decision(sandbox.plan(), worktree) == KEEP


@pytest.mark.parametrize("state_block", ["## State\nDONE", "## State\nWONT-DO", "## State\nBACKLOG", None])
@pytest.mark.parametrize("offset, expected", [(-_MINUTE, KEEP), (_MINUTE, REMOVE)], ids=["younger", "older"])
def test_any_other_worktree_goes_only_once_past_the_containers_age_rule(
    sandbox: Sandbox, state_block: str | None, offset: int, expected: str
) -> None:
    task_id = "CODER-20261118-003-other"
    if state_block is not None:
        sandbox.task(task_id, state_block)
    worktree = _make(sandbox.subtree / "worktrees" / task_id)
    _age(worktree, lookup("worktrees").age_days * _DAY + offset)

    plan = sandbox.plan()

    assert _decision(plan, worktree) == expected, plan[str(worktree)].line()


def test_without_a_tasks_dir_every_worktree_follows_the_age_rule(sandbox: Sandbox) -> None:
    sandbox.task("CODER-20261118-004-live", "## State\nWORKING")
    worktree = _make(sandbox.subtree / "worktrees" / "CODER-20261118-004-live")
    _age(worktree, 2 * _DAY)

    assert _decision(sandbox.plan(tasks_dir=None), worktree) == REMOVE


def _second_project_tasks(sandbox: Sandbox) -> pathlib.Path:
    tasks = sandbox.tasks.parent.parent / "other" / "tasks"
    tasks.mkdir(parents=True)
    return tasks


def _write_task(tasks: pathlib.Path, task_id: str, state: str) -> None:
    (tasks / task_id).mkdir(parents=True)
    (tasks / task_id / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


def test_a_shared_worktree_base_judges_each_worktree_against_every_project(sandbox: Sandbox) -> None:
    other = _second_project_tasks(sandbox)
    sandbox.task("CODER-20261118-005-first-done", "## State\nDONE")
    _write_task(other, "CODER-20261118-006-second-blocked", "BLOCKED")
    base = sandbox.temp_root / "worktrees"
    first_done = _make(base / "CODER-20261118-005-first-done")
    second_blocked = _make(base / "CODER-20261118-006-second-blocked")
    nobodys = _make(base / "CODER-20261118-007-in-no-project")
    for worktree in (first_done, second_blocked, nobodys):
        _age(worktree, 400 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE, tasks_dir=[sandbox.tasks, other])

    assert _decision(plan, second_blocked) == KEEP, plan[str(second_blocked)].line()
    assert plan[str(second_blocked)].reason == "live-task"
    assert _decision(plan, first_done) == REMOVE, plan[str(first_done)].line()
    assert "task state DONE" in plan[str(first_done)].detail
    assert _decision(plan, nobodys) == REMOVE, plan[str(nobodys)].line()
    assert "no task status found" in plan[str(nobodys)].detail


@pytest.mark.parametrize("live_in", ["first", "second"])
def test_a_task_id_two_projects_share_keeps_the_worktree_while_either_is_live(sandbox: Sandbox, live_in: str) -> None:
    other = _second_project_tasks(sandbox)
    task_id = "CODER-20261118-008-shared-id"
    sandbox.task(task_id, "## State\nWORKING" if live_in == "first" else "## State\nDONE")
    _write_task(other, task_id, "DONE" if live_in == "first" else "WORKING")
    worktree = _make(sandbox.temp_root / "worktrees" / task_id)
    _age(worktree, 400 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE, tasks_dir=[sandbox.tasks, other])

    assert _decision(plan, worktree) == KEEP, plan[str(worktree)].line()


def test_a_projects_folder_under_a_shared_worktree_base_is_kept_and_its_worktrees_judged_for_that_project(
    sandbox: Sandbox,
) -> None:
    other = _second_project_tasks(sandbox)
    task_id = "CODER-20261118-009-same-id"
    sandbox.task(task_id, "## State\nWORKING")
    _write_task(other, task_id, "DONE")
    base = sandbox.temp_root / "worktrees"
    demo_live = _make(base / "demo" / task_id)
    other_done = _make(base / "other" / task_id)
    for worktree in (demo_live, other_done):
        _age(worktree, 400 * _DAY)
    _age(base / "demo", 400 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE, tasks_dir=[sandbox.tasks, other])

    assert (plan[str(base / "demo")].decision, plan[str(base / "demo")].reason) == (KEEP, "project-worktrees")
    assert _decision(plan, base / "other") == KEEP
    assert _decision(plan, demo_live) == KEEP, plan[str(demo_live)].line()
    assert _decision(plan, other_done) == REMOVE, plan[str(other_done)].line()
    assert "task state DONE" in plan[str(other_done)].detail


def test_task_state_reads_the_first_word_uppercased(tmp_path: pathlib.Path) -> None:
    status = tmp_path / "status.md"
    status.write_text("# Status\n\n## State\n<!-- One of: ... -->\nBlocked\n", encoding="utf-8")
    assert task_state(status) == "BLOCKED"
    assert task_state(tmp_path / "missing.md") == ""


# ---------------------------------------------------------------------------
# 4. The stop file and containers
# ---------------------------------------------------------------------------


def test_the_old_default_stop_file_is_never_planned_for_removal(sandbox: Sandbox) -> None:
    wakeup = sandbox.temp_root / "wakeup"
    _make(wakeup, inner="stop")
    (wakeup / "leftover").write_text("x", encoding="utf-8")
    _age(wakeup, 400 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE, excluded=[sandbox.subtree])

    assert _decision(plan, wakeup / "stop") == KEEP
    assert plan[str(wakeup / "stop")].reason == "stop-file"
    assert _decision(plan, wakeup) == KEEP
    assert _decision(plan, wakeup / "leftover") == REMOVE


def test_a_project_subtrees_wakeup_stop_is_kept_too(sandbox: Sandbox) -> None:
    wakeup = _make(sandbox.subtree / "wakeup", inner="stop")
    _age(wakeup, 400 * _DAY)

    plan = sandbox.plan()

    assert _decision(plan, wakeup / "stop") == KEEP
    assert _decision(plan, wakeup) == KEEP


def test_a_configured_stop_file_at_the_top_of_a_subtree_is_kept(sandbox: Sandbox) -> None:
    stop_file = sandbox.subtree / "STOP"
    stop_file.write_text("", encoding="utf-8")
    _age(stop_file, 400 * _DAY)

    plan = sandbox.plan(stop_files=[stop_file])

    assert _decision(plan, stop_file) == KEEP
    assert plan[str(stop_file)].reason == "stop-file"


def test_an_old_listed_folder_holding_the_stop_file_keeps_it_and_plans_the_rest(sandbox: Sandbox) -> None:
    holder = _make(sandbox.subtree / "harness", inner="beside")
    stop_dir = _make(holder / "root", inner="STOP")
    (stop_dir / "other").write_text("x", encoding="utf-8")
    _age(holder, 30 * _DAY)
    stop_file = stop_dir / "STOP"

    plan = sandbox.plan(stop_files=[str(stop_file), ""])

    removed = {path for path, d in plan.items() if d.removes}
    assert _decision(plan, stop_file) == KEEP
    assert _decision(plan, holder) == KEEP and plan[str(holder)].reason == "holds-stop-file"
    assert _decision(plan, stop_dir) == KEEP
    assert removed == {str(holder / "beside"), str(stop_dir / "other")}


def test_a_container_folder_is_never_planned_for_removal(sandbox: Sandbox) -> None:
    containers = [sandbox.subtree / name for name in ("worktrees", "wakeup", "token_capture", "detached")]
    for container in containers:
        container.mkdir()
        _age(container, 400 * _DAY)

    plan = sandbox.plan()

    for container in containers:
        assert _decision(plan, container) == KEEP
        assert plan[str(container)].reason == "container"


def test_a_container_name_that_is_a_file_is_kept(sandbox: Sandbox) -> None:
    impostor = sandbox.subtree / "worktrees"
    impostor.write_text("x", encoding="utf-8")
    _age(impostor, 400 * _DAY)

    plan = sandbox.plan()

    assert _decision(plan, impostor) == KEEP
    assert plan[str(impostor)].reason == "not-a-directory"


# ---------------------------------------------------------------------------
# 5. Detached runner job folders
# ---------------------------------------------------------------------------

_JOB_TASK = "CODER-20261118-007-detached"


def _job(sandbox: Sandbox, name: str, *, supervisor: str, pgid: str, started: float) -> pathlib.Path:
    """A job folder laid out as the detached runner writes it, every file changed at _NOW."""
    job = sandbox.subtree / "detached" / _JOB_TASK / name
    job.mkdir(parents=True)
    (job / "command").write_text("sleep 30\n", encoding="utf-8")
    (job / "supervisor").write_text(f"{supervisor}\n", encoding="utf-8")
    (job / "pgid").write_text(f"{pgid}\n", encoding="utf-8")
    (job / "started").write_text(f"{int(started)}\n", encoding="utf-8")
    (job / "output.log").write_text("line\n", encoding="utf-8")
    _age(job, 0)
    return job


def _exit_file(job: pathlib.Path, status: int, seconds_ago: float) -> None:
    (job / "exit").write_text(f"{status}\n", encoding="utf-8")
    stamp = _NOW - seconds_ago
    os.utime(job / "exit", (stamp, stamp))


def _stale_record() -> str:
    """A pid that runs, recorded with a start time it does not have: a reused pid."""
    pid = os.getpid()
    start = proc_start_time(pid)
    assert start is not None, f"/proc/{pid}/stat has no start time"
    return f"{pid} {int(start) + 1}"


@pytest.fixture
def live_record(tmp_path: pathlib.Path):
    """``pid start-time`` of a short sleep, recorded as the runner records its supervisor and group leader."""
    require_procfs("a detached job's live supervisor")
    proc = subprocess.Popen(["sleep", "30"], cwd=str(tmp_path))
    try:
        start = proc_start_time(proc.pid)
        assert start is not None, f"/proc/{proc.pid}/stat has no start time"
        yield f"{proc.pid} {start}"
    finally:
        proc.kill()
        proc.wait(timeout=30)


@pytest.mark.parametrize("alive", ["supervisor", "pgid"], ids=["live-supervisor", "live-group-leader"])
def test_a_job_folder_whose_recorded_process_lives_is_kept_at_any_age(
    sandbox: Sandbox, live_record: str, alive: str
) -> None:
    stale = _stale_record()
    records = {"supervisor": stale, "pgid": stale, alive: live_record}
    job = _job(sandbox, "r1", started=_NOW - 400 * _DAY, **records)
    _age(sandbox.subtree / "detached", 400 * _DAY)

    plan = sandbox.plan()

    assert _decision(plan, job) == KEEP, plan[str(job)].line()
    assert plan[str(job)].reason == "live-job"


@pytest.mark.parametrize(
    "exit_age, started_age, expected",
    [
        (2 * _DAY, 3 * _DAY, REMOVE),
        (None, 2 * _DAY, REMOVE),
        (_DAY + _MINUTE, 3 * _DAY, REMOVE),
        (_DAY - _MINUTE, 3 * _DAY, KEEP),
        (None, _DAY + _MINUTE, REMOVE),
        (None, _DAY - _MINUTE, KEEP),
    ],
    ids=[
        "reused-pid-exit-two-days-old-removed",
        "no-exit-started-two-days-ago-removed",
        "exit-minute-past-the-rule-removed",
        "exit-minute-within-the-rule-kept",
        "started-minute-past-the-rule-removed",
        "started-minute-within-the-rule-kept",
    ],
)
def test_a_job_with_nothing_alive_goes_a_day_after_its_exit_else_its_started_time(
    sandbox: Sandbox, exit_age: float | None, started_age: float, expected: str
) -> None:
    stale = _stale_record()
    job = _job(sandbox, "r1", supervisor=stale, pgid=stale, started=_NOW - started_age)
    if exit_age is not None:
        _exit_file(job, 0, exit_age)

    plan = sandbox.plan()

    assert _decision(plan, job) == expected, plan[str(job)].line()
    assert plan[str(job)].reason == ("old" if expected == REMOVE else "young")
    assert plan[str(job)].detail.startswith("nothing alive; " + ("exit written" if exit_age else "started"))


def test_a_job_finished_an_hour_ago_is_kept_and_the_detached_folder_never_goes(sandbox: Sandbox) -> None:
    stale = _stale_record()
    job = _job(sandbox, "r1", supervisor=stale, pgid=stale, started=_NOW - 3 * _DAY)
    detached = sandbox.subtree / "detached"
    _age(detached, 3 * _DAY)
    _exit_file(job, 0, 3600)

    plan = sandbox.plan()

    assert _decision(plan, job) == KEEP, plan[str(job)].line()
    assert plan[str(job)].reason == "young"
    assert _decision(plan, detached) == KEEP and plan[str(detached)].reason == "container"
    assert _decision(plan, job.parent) == KEEP and plan[str(job.parent)].reason == "job-folders"


def test_a_detached_task_folder_goes_by_age_only_once_it_holds_nothing(sandbox: Sandbox) -> None:
    stale = _stale_record()
    old_job = _job(sandbox, "r1", supervisor=stale, pgid=stale, started=_NOW - 3 * _DAY)
    _exit_file(old_job, 1, 2 * _DAY)
    holding = old_job.parent
    empty = sandbox.subtree / "detached" / "CODER-20261118-008-empty"
    empty.mkdir()
    detached = sandbox.subtree / "detached"
    _age(holding, 3 * _DAY)
    _age(empty, 2 * _DAY)
    _age(detached, 3 * _DAY)

    plan = sandbox.plan()

    assert _decision(plan, holding) == KEEP and plan[str(holding)].reason == "job-folders"
    assert _decision(plan, old_job) == REMOVE, plan[str(old_job)].line()
    assert _decision(plan, empty) == REMOVE, plan[str(empty)].line()
    assert _decision(plan, detached) == KEEP


# ---------------------------------------------------------------------------
# 6. Planning removes nothing; age reading
# ---------------------------------------------------------------------------


def test_planning_removes_nothing(sandbox: Sandbox) -> None:
    for relative in ("lint", "baseline-main", "worktrees/CODER-20261118-005-done", "token_capture/x"):
        _make(sandbox.subtree / relative)
    _age(sandbox.subtree, 400 * _DAY)
    before = sorted(p for p in sandbox.subtree.rglob("*"))

    plan = sandbox.plan()

    assert any(d.removes for d in plan.values())
    assert sorted(p for p in sandbox.subtree.rglob("*")) == before


def test_newest_mtime_reads_a_symlink_itself_and_never_follows_it(tmp_path: pathlib.Path) -> None:
    target = _make(tmp_path / "target")
    entry = _make(tmp_path / "entry")
    (entry / "link").symlink_to(target)
    _age(entry, 10 * _DAY)

    assert newest_mtime(entry) == pytest.approx(_NOW - 10 * _DAY)


def test_a_name_holding_a_newline_is_kept(sandbox: Sandbox) -> None:
    entry = _make(sandbox.subtree / "odd\nname")
    _age(entry, 400 * _DAY)

    plan = list(plan_directory(sandbox.subtree, scope=PROJECT_SCOPE, temp_root=sandbox.temp_root, now=_NOW))

    assert [d.reason for d in plan] == ["unsafe-name"]
    assert plan[0].decision == KEEP and "\n" not in plan[0].line()


def test_every_reason_a_plan_gives_is_documented(sandbox: Sandbox) -> None:
    for relative in ("lint", "api", "baseline-main", "worktrees/CODER-20261118-006-x", "wakeup/stop"):
        _make(sandbox.subtree / relative)
    _age(sandbox.subtree, 3 * _DAY)

    reasons = {d.reason for d in sandbox.plan().values()}

    assert reasons <= set(REASONS), reasons - set(REASONS)


# ---------------------------------------------------------------------------
# 8. Unit-test scratch roots under test-runs/
# ---------------------------------------------------------------------------


def _test_run(sandbox: Sandbox, name: str, seconds: float) -> pathlib.Path:
    """A test-runs/<name> scratch root at the install-wide root, aged *seconds*, test-runs/ aged 400 days."""
    root = _make(sandbox.temp_root / "test-runs" / name)
    _age(root, seconds)
    os.utime(root.parent, (_NOW - 400 * _DAY, _NOW - 400 * _DAY))
    return root


@pytest.mark.parametrize(
    "seconds, expected, reason",
    [(_DAY + _MINUTE, REMOVE, "old"), (_DAY - _MINUTE, KEEP, "young")],
    ids=["older-than-a-day-removed", "younger-than-a-day-kept"],
)
def test_a_test_run_root_with_no_process_inside_follows_the_one_day_rule(
    sandbox: Sandbox, seconds: float, expected: str, reason: str
) -> None:
    root = _test_run(sandbox, "pgai-test-run.Ab12Cd", seconds)

    plan = sandbox.plan(INSTALL_SCOPE)

    assert _decision(plan, root) == expected, plan[str(root)].line()
    assert plan[str(root)].reason == reason
    assert _decision(plan, root.parent) == KEEP and plan[str(root.parent)].reason == "container"


def test_an_old_test_run_root_a_process_works_in_is_kept(sandbox: Sandbox) -> None:
    require_procfs("a process working in a test-run scratch root")
    root = _test_run(sandbox, "pgai-test-run.Live01", 400 * _DAY)
    idle = _test_run(sandbox, "pgai-test-run.Idle01", 400 * _DAY)
    proc = subprocess.Popen(["sleep", "30"], cwd=str(root))
    try:
        _age(root, 400 * _DAY)
        plan = sandbox.plan(INSTALL_SCOPE)
    finally:
        proc.kill()
        proc.wait(timeout=30)

    assert _decision(plan, root) == KEEP, plan[str(root)].line()
    assert plan[str(root)].reason == "live-test-run"
    assert f"pid {proc.pid} " in plan[str(root)].detail
    assert _decision(plan, idle) == REMOVE, plan[str(idle)].line()


def _runner_record(root: pathlib.Path, pid: int, pid_start: str | None) -> None:
    """Write *root*'s runner record as gated_runner_scratch_root_create does."""
    lines = ["holder=run-unit-tests.sh", f"pid={pid}", "op=unit-test-scratch-root", "task=none"]
    if pid_start:
        lines.append(f"pid_start={pid_start}")
    (root / ".runner-record").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "runner, expected, reason",
    [("live", KEEP, "live-test-run"), ("ended", REMOVE, "old"), ("reused-pid", REMOVE, "old")],
    ids=["runner-running-kept", "runner-ended-removed", "pid-reused-removed"],
)
def test_an_old_test_run_root_is_kept_while_its_recorded_runner_runs(
    sandbox: Sandbox, runner: str, expected: str, reason: str
) -> None:
    require_procfs("the runner record's pid start time")
    root = _test_run(sandbox, "pgai-test-run.Rec001", 400 * _DAY)
    own_start = proc_start_time(os.getpid())
    if runner == "live":
        _runner_record(root, os.getpid(), own_start)
    elif runner == "ended":
        _runner_record(root, 999_999_999, "")
    else:
        _runner_record(root, os.getpid(), str(int(own_start) + 1))
    _age(root, 400 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE)

    assert _decision(plan, root) == expected, plan[str(root)].line()
    assert plan[str(root)].reason == reason
    if runner == "live":
        assert f"its runner is still running (holder=run-unit-tests.sh pid={os.getpid()} " in plan[str(root)].detail


def test_an_old_test_run_root_is_kept_when_proc_cannot_be_listed(
    sandbox: Sandbox, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _test_run(sandbox, "pgai-test-run.Ab12Cd", 400 * _DAY)
    monkeypatch.setattr(process_reap, "_PROC", tmp_path / "no-proc")

    plan = sandbox.plan(INSTALL_SCOPE)

    assert _decision(plan, root) == KEEP, plan[str(root)].line()
    assert plan[str(root)].reason == "unreadable"


def test_other_test_runs_entries_and_the_folder_itself_are_kept_at_the_install_wide_root(sandbox: Sandbox) -> None:
    other = _test_run(sandbox, "operator-notes", 400 * _DAY)
    stray = _test_run(sandbox, "tmp.Ab12Cd", 400 * _DAY)

    plan = sandbox.plan(INSTALL_SCOPE)

    assert {_decision(plan, other), _decision(plan, stray)} == {KEEP}
    assert plan[str(other)].reason == plan[str(stray)].reason == "unlisted"
    assert _decision(plan, other.parent) == KEEP and plan[str(other.parent)].reason == "container"


# ---------------------------------------------------------------------------
# 9. Command line
# ---------------------------------------------------------------------------


def _run(args: list[str], tmp_path: pathlib.Path) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "PYTHONPATH": str(_TEAM_DIR),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "kanban"),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
        },
    )
    (tmp_path / "home").mkdir(exist_ok=True)
    return subprocess.run(args, capture_output=True, text=True, timeout=60, cwd=str(tmp_path), env=env)


_ENTRY_POINTS = [
    pytest.param([sys.executable, "-m", "pgai_agent_kanban.cleanup.temp_plan"], id="module"),
    pytest.param([sys.executable, str(_MODULE_FILE)], id="by-path"),
]


@pytest.mark.parametrize("command", _ENTRY_POINTS)
def test_the_cli_prints_one_line_per_entry_that_bash_reads(
    sandbox: Sandbox, tmp_path: pathlib.Path, command: list[str]
) -> None:
    old = _make(sandbox.subtree / "lint")
    young = _make(sandbox.subtree / "pytest")
    _age(old, 2 * _DAY)
    _age(young, _MINUTE)
    args = command + [
        "--scope",
        "project",
        "--dir",
        str(sandbox.subtree),
        "--tasks-dir",
        str(sandbox.tasks),
        "--temp-root",
        str(sandbox.temp_root),
        "--now",
        str(_NOW),
    ]

    result = _run(args, tmp_path)
    assert result.returncode == 0, _diagnostic(result)
    plan_file = tmp_path / "plan.txt"
    plan_file.write_text(result.stdout, encoding="utf-8")
    reader = (
        'while IFS=$\'\\t\' read -r decision reason path; do printf "%s|%s|%s\\n" "$decision" "${reason%%:*}" "$path"; '
        'done < "$1"'
    )
    read_back = subprocess.run(
        ["bash", "-c", reader, "reader", str(plan_file)], capture_output=True, text=True, timeout=30, cwd=str(tmp_path)
    )

    assert read_back.returncode == 0, _diagnostic(read_back)
    assert read_back.stdout.splitlines() == [f"remove|old|{old}", f"keep|young|{young}"], _diagnostic(result)


def test_the_cli_takes_tasks_dir_more_than_once(sandbox: Sandbox, tmp_path: pathlib.Path) -> None:
    other = _second_project_tasks(sandbox)
    _write_task(other, "CODER-20261118-009-second-working", "WORKING")
    worktree = _make(sandbox.temp_root / "worktrees" / "CODER-20261118-009-second-working")
    _age(worktree, 400 * _DAY)
    args = [sys.executable, str(_MODULE_FILE), "--scope", "install", "--dir", str(sandbox.temp_root)]
    args += ["--tasks-dir", str(sandbox.tasks), "--tasks-dir", str(other), "--temp-root", str(sandbox.temp_root)]

    result = _run(args + ["--now", str(_NOW)], tmp_path)

    assert result.returncode == 0, _diagnostic(result)
    assert f"keep\tlive-task: task CODER-20261118-009-second-working is WORKING\t{worktree}" in result.stdout.splitlines()


@pytest.mark.parametrize("command", _ENTRY_POINTS)
def test_help_describes_every_input(tmp_path: pathlib.Path, command: list[str]) -> None:
    result = _run(command + ["--help"], tmp_path)

    assert result.returncode == 0, _diagnostic(result)
    for flag in (
        "--scope",
        "--dir",
        "--tasks-dir",
        "--scratch-max-days",
        "--stop-file",
        "--temp-root",
        "--exclude",
        "--now",
    ):
        assert flag in result.stdout, _diagnostic(result)


def test_project_scope_without_a_dir_is_refused(tmp_path: pathlib.Path) -> None:
    result = _run([sys.executable, str(_MODULE_FILE), "--scope", "project"], tmp_path)

    assert result.returncode == 2, _diagnostic(result)
    assert "--dir is required" in result.stderr, _diagnostic(result)


def test_a_missing_directory_prints_no_plan(tmp_path: pathlib.Path) -> None:
    missing = tmp_path / "absent"
    result = _run([sys.executable, str(_MODULE_FILE), "--scope", "project", "--dir", str(missing)], tmp_path)

    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)


def test_a_negative_scratch_limit_is_refused() -> None:
    with pytest.raises(SystemExit) as exc:
        temp_plan.main(["--scope", "project", "--dir", ".", "--scratch-max-days", "-1"])
    assert exc.value.code == 2
