"""Tests of scripts/lib/temp_purge.sh: what the temp purge removes, what it keeps, and what stops it."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[4]
_DAY = 86400
#: Older than every age rule there is.
_AGES = 400.0

#: The caller's side of the library, as cleanup.sh provides it: strict mode, its libraries, its two log functions.
_CALLER = f"""
set -euo pipefail
for lib in project_paths temp projects config_loader pp_run_ops temp_purge; do
    source "{_TEAM}/scripts/lib/$lib.sh"
done
log() {{ printf '%s\\n' "$*"; }}
log_action() {{ log "$@"; }}
TEMP_ITEMS_PURGED=0
"""


class Purge:
    """A kanban root of two projects (project-a, project-b) with a temp root of its own to sweep."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path) -> None:
        self.tmp_path = tmp_path
        self.root = root
        self.temp = tmp_path / "temp"
        self.temp.mkdir(mode=0o700)
        self.project_a = self.temp / "projects/project-a"
        self.project_b = self.temp / "projects/project-b"
        tmux_dir = tmp_path / "no-tmux"
        tmux_dir.mkdir()
        self.env = {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
            "DRY_RUN": "false",
            "KILL_GRACE_SECONDS": "1",
            # Where the sweep looks for leftover test tmux servers: nowhere but here.
            "TMUX_TMPDIR": str(tmux_dir),
            "PGAI_TEST_TMUX_ROOT": str(tmux_dir),
        }

    def run(self, script: str, *, cwd: pathlib.Path | None = None, **env: str) -> str:
        """Run *script* on the kanban root; it must succeed. Returns its standard output."""
        base_env = build_scrubbed_env(home_dir=self.tmp_path)
        result = run_bash(self.tmp_path, script, base_env=base_env, extra_env=self.env | env, cwd=cwd)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    def sweep(self, before: str = "", *, cwd: pathlib.Path | None = None, **env: str) -> str:
        """Run the whole sweep, after the bash lines *before*."""
        return self.run(f"{_CALLER}\n{before}\ntemp_purge_sweep", cwd=cwd, **env)

    def task(self, project: str, task_id: str, state: str) -> None:
        """Give *project* a task in *state*."""
        folder = self.root / "projects" / project / "tasks" / task_id
        folder.mkdir()
        (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n\n## Summary\n", encoding="utf-8")


@pytest.fixture
def purge(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> Purge:
    """A Purge on the two-project kanban root."""
    return Purge(tmp_path, two_project_root)


def _aged(path: pathlib.Path, days: float = _AGES) -> pathlib.Path:
    """Make *path* a folder holding one file, both last changed *days* days ago."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "content").write_text("x", encoding="utf-8")
    return _set_age(path, days)


def _set_age(path: pathlib.Path, days: float) -> pathlib.Path:
    """Date *path* and everything in it *days* days back."""
    then = time.time() - days * _DAY
    for item in [*path.rglob("*"), path]:
        os.utime(item, (then, then))
    return path


def _left(paths: list[pathlib.Path]) -> list[str]:
    """The names of the *paths* that still exist."""
    return [path.name for path in paths if path.exists()]


# ---------------------------------------------------------------------------
# What may go
# ---------------------------------------------------------------------------


@pytest.mark.rule("CLEAN-04")
def test_at_the_install_wide_root_only_names_on_the_list_go(purge: Purge):
    listed = [_aged(purge.temp / name) for name in ("dashboard", "pollution", "unwind-rc-v1.0.0-backup-1")]
    kept = [
        _aged(purge.temp / name)
        for name in ("claude-1000", "codex-1", "gemini-1", "sandbox-1", "tester-1", "notes", "api", "provider_claude")
    ]

    purge.sweep()

    assert _left(listed) == []
    assert _left(kept) == [path.name for path in kept]


@pytest.mark.rule("CLEAN-04")
def test_the_temp_root_stays_when_everything_in_it_goes(purge: Purge):
    _aged(purge.temp / "dashboard")
    _set_age(purge.temp, _AGES)

    purge.sweep()

    assert purge.temp.is_dir()
    assert not (purge.temp / "dashboard").exists()


@pytest.mark.rule("CLEAN-04")
def test_a_project_temp_dir_naming_the_temp_root_makes_no_install_wide_name_scratch(purge: Purge):
    with (purge.root / "projects/project-a/project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[project]\ntemp_dir = .\n")
    session = _aged(purge.temp / "claude-1000")
    notes = _aged(purge.temp / "notes")

    purge.sweep()

    assert _left([session, notes]) == ["claude-1000", "notes"]


@pytest.mark.rule("CLEAN-04")
@pytest.mark.parametrize(
    ("max_days", "ages", "left"),
    [("7", (6, 8), ["6"]), ("2", (1, 3), ["1"]), ("0", (1, _AGES), ["1", str(_AGES)])],
    ids=["the default", "a shorter rule", "0 keeps it"],
)
def test_agent_scratch_in_a_project_subtree_goes_once_older_than_scratch_max_days(
    purge: Purge, max_days: str, ages: tuple[float, float], left: list[str]
):
    scratch = [_aged(purge.project_a / str(age), age) for age in ages]

    purge.sweep(PGAI_CLEANUP_SCRATCH_MAX_DAYS=max_days)

    assert _left(scratch) == left


@pytest.mark.rule("GIT-04", "CLEAN-04", "CLEAN-06")
@pytest.mark.parametrize("named", ["temp", "temp/dashboard/../../outside", "outside", "temp/wakeup"])
def test_a_wrong_plan_removes_neither_the_temp_root_nor_what_is_outside_it_nor_the_stop_file(purge: Purge, named: str):
    outside, inside = _aged(purge.tmp_path / "outside"), _aged(purge.temp / "dashboard")
    stop = _aged(purge.temp / "wakeup") / "stop"
    stop.touch()
    # The planner's answer for the install-wide entries: one line that names what must stay, one that is right.
    before = f"""
    eval "real_$(declare -f pp_run_ops)"
    pp_run_ops() {{
        [[ "$1" == *.temp_plan ]] || {{ real_pp_run_ops "$@"; return; }}
        [[ " $* " != *" --scope install "* ]] || printf 'remove\\told\\t%s\\n' '{purge.tmp_path}/{named}' '{inside}'
    }}
    """

    purge.sweep(before)

    assert _left([purge.temp, outside, stop]) == ["temp", "outside", "stop"]
    assert not inside.exists()


# ---------------------------------------------------------------------------
# A process working in the directory
# ---------------------------------------------------------------------------

#: Stays alive until its standard input ends; on SIGTERM either notes whether its folder is there and exits, or not.
_WORKER = """
import os, pathlib, signal, sys
folder, note = pathlib.Path.cwd(), pathlib.Path(sys.argv[1])
def stop(signum, frame):
    note.write_text("folder there" if folder.is_dir() else "folder gone")
    os._exit(0)
signal.signal(signal.SIGTERM, stop if sys.argv[2] == "obeys" else signal.SIG_IGN)
note.write_text("ready")
sys.stdin.read()
"""


def _worker(holder: ProcessHolder, cwd: pathlib.Path, note: pathlib.Path, manner: str) -> subprocess.Popen:
    """A process working in *cwd* that *manner* ("obeys" or "ignores") SIGTERM; returned once it is ready."""
    process = holder.start([sys.executable, "-c", _WORKER, str(note), manner], cwd=cwd)
    wait_until(lambda: note.exists() and note.read_text() == "ready", what="the worker")
    return process


@pytest.mark.rule("CLEAN-04")
def test_a_directory_goes_only_after_every_process_in_it_was_stopped(purge: Purge, process_holder: ProcessHolder):
    scratch = purge.project_a / "build"
    _aged(scratch / "deep/er")
    obeys = _worker(process_holder, scratch, purge.tmp_path / "obeys", "obeys")
    ignores = _worker(process_holder, scratch / "deep/er", purge.tmp_path / "ignores", "ignores")
    _set_age(scratch, _AGES)

    purge.sweep()

    assert not scratch.exists()
    assert (obeys.poll(), ignores.poll()) == (0, -9)
    assert (purge.tmp_path / "obeys").read_text() == "folder there"


@pytest.mark.rule("CLEAN-04")
def test_a_directory_a_terminal_works_in_is_kept_with_its_process(purge: Purge, private_tmux: PrivateTmux):
    scratch, beside = _aged(purge.project_a / "shell"), _aged(purge.project_a / "beside")
    ready = purge.tmp_path / "ready"
    private_tmux.new_session("operator", f"cd '{scratch}' && : > '{ready}' && exec cat")
    wait_until(ready.exists, what="the operator's shell")

    purge.sweep()

    assert _left([scratch, beside]) == ["shell"]
    assert private_tmux.run("has-session", "-t", "operator").returncode == 0


@pytest.mark.rule("CLEAN-04")
def test_a_directory_whose_process_cannot_be_stopped_is_kept(purge: Purge):
    scratch = _aged(purge.project_a / "stuck")
    # The process scan's answer for a process SIGKILL did not end: its line, and exit 3 for a real stop.
    before = f"""
    eval "real_$(declare -f pp_run_ops)"
    pp_run_ops() {{
        [[ "$1" == *.process_reap ]] || {{ real_pp_run_ops "$@"; return; }}
        printf 'pid=4242 outcome=survived cwd=%s command=stuck\\n' '{scratch}'
        [[ " $* " == *" --dry-run "* ]] || return 3
    }}
    """

    purge.sweep(before)

    assert _left([scratch]) == ["stuck"]


@pytest.mark.rule("CLEAN-04")
def test_a_directory_is_kept_when_nothing_can_say_which_processes_are_in_it(purge: Purge):
    scratch = _aged(purge.project_a / "unknown")
    before = """
    eval "real_$(declare -f pp_run_ops)"
    pp_run_ops() { [[ "$1" != *.process_reap ]] || return 1; real_pp_run_ops "$@"; }
    """

    purge.sweep(before)

    assert _left([scratch]) == ["unknown"]


@pytest.mark.rule("CLEAN-04")
def test_the_directory_the_cleanup_itself_was_started_in_is_kept(purge: Purge):
    scratch = _aged(purge.project_a / "here")
    other = _aged(purge.project_a / "elsewhere")

    log = purge.sweep(cwd=scratch)

    assert _left([scratch, other]) == ["here"]
    assert any(f"keeping {scratch}:" in line and "outcome=kept" in line for line in log.splitlines())


# ---------------------------------------------------------------------------
# Worktrees of live tasks
# ---------------------------------------------------------------------------

_LIVE = {"CODER-20260101-001-a": "WORKING", "CODER-20260101-002-b": "BLOCKED", "TESTER-20260101-003-c": "TESTING"}
_DONE = "CODER-20260101-004-d"


def _worktrees(purge: Purge, project: str, folder: pathlib.Path) -> list[pathlib.Path]:
    """Old worktrees in *folder*, of a task of *project* in each live state and of a finished one."""
    for task_id, state in {**_LIVE, _DONE: "DONE"}.items():
        purge.task(project, task_id, state)
    return [_aged(folder / task_id) for task_id in (*_LIVE, _DONE)]


@pytest.mark.rule("CLEAN-05", "GIT-04")
def test_a_temp_only_cleanup_keeps_the_worktrees_of_a_projects_live_tasks(purge: Purge):
    worktrees = _worktrees(purge, "project-a", purge.project_a / "worktrees")

    purge.run("bash scripts/cleanup/cleanup.sh --temp-only --project project-a")

    assert _left(worktrees) == list(_LIVE)


@pytest.mark.rule("CLEAN-05")
@pytest.mark.parametrize("folder", ["worktrees", "worktrees/project-b"])
def test_worktrees_every_project_shares_are_kept_for_any_projects_live_task(purge: Purge, folder: str):
    worktrees = _worktrees(purge, "project-b", purge.temp / folder)

    purge.sweep()

    assert _left(worktrees) == list(_LIVE)


@pytest.mark.rule("CLEAN-05")
def test_worktrees_every_project_shares_are_kept_for_a_halted_projects_live_task(purge: Purge):
    worktrees = _worktrees(purge, "project-b", purge.temp / "worktrees")
    (purge.root / "projects/project-b/HALT").touch()

    purge.sweep()

    assert _left(worktrees) == list(_LIVE)


@pytest.mark.rule("CLEAN-05")
def test_live_worktrees_in_the_default_folder_are_kept_when_the_project_names_its_own_temp_dir(purge: Purge):
    with (purge.root / "projects/project-a/project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[project]\ntemp_dir = own-scratch\n")
    worktrees = _worktrees(purge, "project-a", purge.project_a / "worktrees")

    purge.sweep()

    assert _left(worktrees) == list(_LIVE)


@pytest.mark.rule("CLEAN-05")
def test_a_live_task_whose_status_file_holds_a_bad_byte_keeps_its_worktree(purge: Purge):
    blocked, working, done, unowned = (
        "CODER-20260101-001-a",
        "CODER-20260101-002-b",
        "CODER-20260101-004-d",
        "CODER-20260101-005-e",
    )
    tasks = purge.root / "projects/project-a/tasks"
    purge.task("project-a", blocked, "BLOCKED")
    with (tasks / blocked / "status.md").open("ab") as status:
        status.write(b"caf\xe9\n")
    (tasks / working).mkdir()
    (tasks / working / "status.md").write_bytes(b"# Status\n\n## State\nWORKING\n\n## Summary\nha\xc3lf\nmore\n")
    purge.task("project-a", done, "DONE")
    with (tasks / done / "status.md").open("ab") as status:
        status.write(b"caf\xe9\n")
    worktrees = [_aged(purge.project_a / "worktrees" / task_id, 3) for task_id in (blocked, working, done, unowned)]

    purge.sweep()

    # The odd byte leaves the live states readable; a finished task and one with no folder go by the age rule.
    assert _left(worktrees) == [blocked, working]


# ---------------------------------------------------------------------------
# The stop file
# ---------------------------------------------------------------------------


@pytest.mark.rule("CLEAN-06")
@pytest.mark.parametrize(
    "place",
    [
        "dashboard",
        "dashboard/sub/STOP",
        "wakeup/halt/STOP",
        "worktrees/CODER-20260101-004-d/STOP",
        "projects/project-a/scratch/STOP",
        "projects/project-a/detached/CODER-20260101-004-d/job/STOP",
    ],
)
def test_the_configured_stop_file_is_kept_wherever_it_is(purge: Purge, place: str):
    stop = purge.temp / place
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("", encoding="utf-8")
    beside = _aged(stop.parent / "lint")
    _set_age(purge.temp, _AGES)
    with (purge.root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"stop_file = {stop}\n")

    purge.sweep()

    assert stop.is_file()
    assert not beside.exists()


@pytest.mark.rule("CLEAN-06")
def test_a_stop_file_named_by_the_environment_through_a_link_is_kept(purge: Purge):
    _aged(purge.temp / "dashboard")
    (purge.tmp_path / "link").symlink_to(purge.temp / "dashboard")

    purge.sweep(STOP_FILE=str(purge.tmp_path / "link/content"))

    assert (purge.temp / "dashboard/content").is_file()


@pytest.mark.rule("CLEAN-06")
def test_the_stop_file_at_the_old_default_place_is_kept_when_another_is_configured(purge: Purge):
    stop, other = purge.temp / "wakeup/stop", purge.temp / "wakeup/other"
    stop.parent.mkdir()
    for path in (stop, other):
        path.write_text("", encoding="utf-8")
    _set_age(purge.temp, _AGES)
    with (purge.root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"stop_file = {purge.root / 'STOP'}\n")

    purge.sweep()

    assert _left([stop, other]) == ["stop"]


# ---------------------------------------------------------------------------
# Age, locks and the skip streak
# ---------------------------------------------------------------------------

_HOUR = 1 / 24


@pytest.mark.rule("CLEAN-07")
def test_a_listed_entry_goes_only_once_older_than_its_names_age_rule(purge: Purge):
    young = [
        _aged(purge.temp / "dashboard", 1 - _HOUR),
        _aged(purge.temp / "unwind-rc-v1.0.0-backup-1", 14 - _HOUR),
        _aged(purge.temp / "lint"),
    ]
    (young[2] / "fresh").write_text("x", encoding="utf-8")
    _set_age(young[2] / "content", _AGES)
    old = [_aged(purge.temp / "pollution", 1 + _HOUR), _aged(purge.temp / "unwind-rc-v1.0.0-backup-2", 14 + _HOUR)]

    purge.sweep()

    assert _left(young) == [path.name for path in young]
    assert _left(old) == []


@pytest.mark.rule("CLEAN-07")
def test_what_a_script_that_failed_left_behind_goes_once_old(purge: Purge):
    leftovers = [
        "cm-release-hook",
        "deep_verify_resolution",
        "deep_verify_mode_stderr",
        "deep_verify_ledger_read_err",
        "deep_verify_scheduled_args",
        "deep_verify_scheduled_args_err",
        "verify-pane-widths",
    ]
    made = [_aged(purge.temp / f"{name}.a1B2c3") for name in leftovers]

    purge.sweep()

    assert _left(made) == []


@pytest.mark.rule("CLEAN-07")
@pytest.mark.parametrize(
    ("lock", "left"),
    [("repo-wake-project-a", ["a", "dashboard"]), ("deep-verify", ["dashboard"])],
    ids=["a project's chain lock", "a lock of no project"],
)
def test_a_held_lock_skips_its_own_project_and_the_install_wide_entries_only(
    purge: Purge, process_holder: ProcessHolder, lock: str, left: list[str]
):
    old = [_aged(purge.project_a / "a"), _aged(purge.project_b / "b"), _aged(purge.temp / "dashboard")]
    _hold(process_holder, purge.root / f"locks/{lock}.lock")

    purge.sweep()

    assert _left(old) == left


def _hold(holder: ProcessHolder, lock: pathlib.Path) -> subprocess.Popen:
    """Have another process hold a flock on *lock*; returns that process."""
    taken = lock.with_suffix(".taken")
    process = holder.start(["flock", str(lock), "bash", "-c", ': > "$1"; read -r _', "holder", str(taken)])
    wait_until(taken.exists, what="the lock")
    return process


@pytest.mark.rule("CLEAN-07")
def test_a_chain_lock_taken_during_the_sweep_keeps_what_is_left(purge: Purge):
    entries = [_aged(purge.project_a / name) for name in ("1", "2", "3")]
    # log_action announces each removal before it is made: at the second, a wake takes the chain lock.
    before = f"""
    log_action() {{
        [[ "$*" != *"{entries[1]} "* ]] || {{ exec 7>"{purge.root}/locks/repo-wake-project-a.lock"; flock -n 7; }}
    }}
    """

    purge.sweep(before)

    assert _left(entries) == ["2", "3"]


@pytest.mark.rule("CLEAN-07")
def test_a_projects_own_temp_dir_is_swept(purge: Purge):
    with (purge.root / "projects/project-a/project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[project]\ntemp_dir = own-scratch\n")
    old, young = _aged(purge.temp / "own-scratch/old"), _aged(purge.temp / "own-scratch/young", 1)

    purge.sweep()

    assert _left([old, young]) == ["young"]


@pytest.mark.rule("CLEAN-07")
def test_the_seventh_skip_in_a_row_writes_the_one_inbox_entry(purge: Purge, process_holder: ProcessHolder):
    add_registered_project(purge.root, "third")
    lock = purge.root / "locks/repo-wake-third.lock"
    _hold(process_holder, lock)
    skip = f"temp_purge_record_skip_streak skipped '{lock}'\n"

    def open_entries() -> int:
        return len(list_open(OpsContext(purge.root), "third"))

    purge.run(_CALLER + skip * 6)
    after_six = open_entries()
    purge.sweep()
    after_seven = open_entries()
    purge.run(_CALLER + skip)

    assert (after_six, after_seven, open_entries()) == (0, 1, 1)


@pytest.mark.rule("CLEAN-07")
def test_a_completed_sweep_ends_the_run_of_skips(purge: Purge):
    skip = f"temp_purge_record_skip_streak skipped '{purge.root}/locks/repo-wake-project-a.lock'\n"

    purge.run(_CALLER + skip * 6 + "temp_purge_sweep\n" + skip)

    assert [len(list_open(OpsContext(purge.root), name)) for name in ("project-a", "project-b")] == [0, 0]


# ---------------------------------------------------------------------------
# A folder several projects use
# ---------------------------------------------------------------------------


def _share(purge: Purge, folder: str, *projects: str) -> None:
    """Give each of *projects* the project.cfg ``temp_dir`` *folder*."""
    for project in projects:
        with (purge.root / "projects" / project / "project.cfg").open("a", encoding="utf-8") as cfg:
            cfg.write(f"\n[project]\ntemp_dir = {folder}\n")


@pytest.mark.rule("CLEAN-05", "CLEAN-07")
@pytest.mark.parametrize(
    ("users", "owner"),
    [(("project-a",), "project-b"), (("project-a", "project-b"), "third")],
    ids=["a second project", "three projects"],
)
def test_a_folder_several_projects_use_is_swept_once_and_keeps_the_live_worktrees_of_each(
    purge: Purge, users: tuple[str, ...], owner: str
):
    if owner == "third":
        add_registered_project(purge.root, "third")
    _share(purge, f"projects/{owner}", *users)
    folder = purge.temp / "projects" / owner
    live = []
    for number, project in enumerate((*users, owner), start=1):
        purge.task(project, f"CODER-20260101-00{number}-blocked", "BLOCKED")
        live.append(_aged(folder / "worktrees" / f"CODER-20260101-00{number}-blocked"))
    purge.task(owner, "CODER-20260101-009-done", "DONE")
    done = _aged(folder / "worktrees/CODER-20260101-009-done")

    log = purge.sweep()

    assert _left([*live, done]) == [path.name for path in live]
    sweeps = [line for line in log.splitlines() if "sweeping project subtree" in line and line.endswith(f": {folder}")]
    assert sweeps == [f"temp purge: sweeping project subtree (project project-a): {folder}"]
    assert f"shares its temp dir {folder} with project 'project-a'; swept once, for 'project-a'" in log


@pytest.mark.rule("CLEAN-07")
@pytest.mark.parametrize("holder", ["project-a", "project-b"], ids=["the first user's", "the second user's"])
def test_the_chain_lock_of_any_project_that_uses_a_folder_skips_it(
    purge: Purge, process_holder: ProcessHolder, holder: str
):
    _share(purge, "projects/project-b", "project-a")
    old = _aged(purge.project_b / "scratch")
    lock = purge.root / f"locks/repo-wake-{holder}.lock"
    _hold(process_holder, lock)

    log = purge.run(_CALLER + 'temp_purge_sweep\nprintf "%s\\n" "$TEMP_PURGE_SUMMARY"')

    assert old.exists()
    assert f"skipped: project-a (chain lock of {holder} held: {lock}, op=" in log.splitlines()[-1]


@pytest.mark.rule("CLEAN-07")
def test_any_lock_taken_during_the_sweep_of_a_folder_several_projects_use_keeps_what_is_left(purge: Purge):
    _share(purge, "projects/project-a", "project-b")
    entries = [_aged(purge.project_a / name) for name in ("1", "2", "3")]
    # At the second removal a lock of no project is taken.
    before = f"""
    log_action() {{
        [[ "$*" != *"{entries[1]} "* ]] || {{ exec 7>"{purge.root}/locks/deep-verify.lock"; flock -n 7; }}
    }}
    """

    purge.sweep(before)

    assert _left(entries) == ["2", "3"]


# ---------------------------------------------------------------------------
# The retry at the end of a wake
# ---------------------------------------------------------------------------


def _streak(purge: Purge) -> pathlib.Path:
    return purge.root / "logs/temp-purge-install-skip.streak"


@pytest.mark.rule("CLEAN-19")
def test_a_retry_sweeps_what_a_scheduled_run_skipped_once_the_locks_are_free(
    purge: Purge, process_holder: ProcessHolder
):
    old = [_aged(purge.project_a / "a"), _aged(purge.temp / "dashboard")]
    holder = _hold(process_holder, purge.root / "locks/repo-wake-project-a.lock")
    purge.sweep()
    skipped = (_left(old), _streak(purge).exists())
    process_holder.end(holder)

    log = purge.run(_CALLER + "temp_purge_retry_after_wake")

    assert skipped == (["a", "dashboard"], True)
    assert _left(old) == []
    assert not _streak(purge).exists()
    assert any("temp_purge:" in line and "install-wide entries: swept" in line for line in log.splitlines())


@pytest.mark.rule("CLEAN-19")
def test_a_retry_skipped_again_grows_no_streak_and_writes_no_inbox_entry(purge: Purge, process_holder: ProcessHolder):
    add_registered_project(purge.root, "third")
    lock = purge.root / "locks/repo-wake-third.lock"
    _hold(process_holder, lock)
    skip = f"temp_purge_record_skip_streak skipped '{lock}'\n"

    def open_entries() -> int:
        return len(list_open(OpsContext(purge.root), "third"))

    purge.run(_CALLER + skip * 6)
    waits = purge.run(_CALLER + "temp_purge_retry_after_wake")
    purge.sweep(PGAI_TEMP_PURGE_RETRY="true")
    after_retries = open_entries()
    purge.run(_CALLER + skip)

    assert "temp_purge:" not in waits
    assert (after_retries, open_entries()) == (0, 1)


@pytest.mark.rule("CLEAN-19")
def test_a_dry_run_counts_no_skip_so_no_retry_follows_it(purge: Purge, process_holder: ProcessHolder):
    _hold(process_holder, purge.root / "locks/repo-wake-project-a.lock")

    purge.sweep(DRY_RUN="true")

    assert not _streak(purge).exists()
