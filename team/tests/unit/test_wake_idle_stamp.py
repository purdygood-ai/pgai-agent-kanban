"""
test_wake_idle_stamp.py
=======================
The batch writes <kanban_root>/locks/wake-idle-<agent>-<project>.stamp after
a clean idle pass and removes it after any other
(team/scripts/lib/wake_idle_stamp.sh):

  1. Real firings (`bash scripts/wake/claude.sh --agent=X`) against a
     throwaway kanban root with one document-workflow project:
       - an idle coder pass writes the stamp: its modification time is the
         batch's start minus one second, line 1 is the start plus
         idle_full_pass_minutes x 60, and the other lines are exactly the
         input set's existing paths;
       - a PM pass whose discovery stops on an open RC, or on a version
         ceiling, writes it too;
       - a PM pass whose discovery holds a bug back under a settle window
         ending in 3 minutes writes it with that moment as line 1;
       - no stamp exists -- an earlier one is removed -- after a pass that
         dispatched a task, left a [W] entry or a malformed line in the
         queue, met the stop file, a HALT-AFTER (project or install), a
         project HALT or a provider usage-limit pause, was deferred on
         repo-lock contention, or ran with idle_full_pass_minutes = 0.
  2. The stage's functions sourced on their own: the chain-outcome rule
     (budget, lock loss, deferred writes, discovery's work), the queue's
     open-entry rule, the git dir of a plain and of a worktree checkout,
     a dev tree that is missing or holds no git dir (one log line saying
     it contributed no git inputs, and the stamp still written; none for
     a project with no dev tree configured; a missing one lists its
     nearest folder on disk, so the pre-check skips while it stays
     missing and stops skipping once it is created), that
     writing the stamp changes the modification time of no path
     of the input set, and the hold-back report: the expiry is the
     earliest reported end when that comes first (a deferred bug's
     deferred_max_age_days crossing included), and a pass that met a
     hold-back whose end it cannot tell, or lost its report, writes no
     stamp and removes the existing one.
  3. The stamp read back by wake-batch.sh's nothing-changed pre-check:
       - real wake-batch.sh firings: after one clean idle pass, over a
         history of 0, 20 or 200 terminal requirements documents, bug files
         and task folders mixed with open items, the next two firings skip
         the project -- one firing line naming it, no batch log, no file
         created or changed, no program after the registry read (recording
         shims) -- so three firings show one pass and two skips; a change
         made while a pass runs, or in its start second, is seen by the next
         firing; an expired stamp, an open queue entry and
         idle_full_pass_minutes = 0 each start a full pass every time;
       - the writer's input set read back by the pre-check function: every
         input change the requirement names (a new, edited or removed
         requirements document, a bug moved in with an old time, queue and
         status writes, HALT, HALT-AFTER and DEFER-LOW-BUGS at both scopes,
         the config and state files, VERSION, a dev-tree tag, a provider
         pause removed, a workflow file added) ends the skip, and reading an
         input does not.

The firings copy this tree's scripts/, pgai_agent_kanban/, workflows/,
pm-agent/ and config/ into the sandbox root, and use a PATH-shadowing
`claude` stub that marks a dispatched task DONE. The environment is built
from an explicit set with every live-install name pointed into the sandbox
(docs/test-authoring-guidelines.md, "Live-install safety").
"""

from __future__ import annotations

import datetime
import math
import os
import pathlib
import shutil
import subprocess
import sys
import textwrap
import time

import pytest

from tests.fixtures.claude_provider_stub import install_claude_provider_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash
from tests.unit.test_queue_task_id_scan import INVALID_UTF8_QUEUE, QUEUE_OPEN_ENTRY_CASES

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "lib"
_MIRRORED_DIRS = ("scripts", "pgai_agent_kanban", "workflows", "pm-agent", "config")
_PROJECT = "stamp-probe"
_AGENTS = ("pm", "coder", "writer", "tester", "cm", "overwatch")
_WAKE_TIMEOUT_S = 240
_MINUTES = 7

# A process other than the wake that takes the repo lock and keeps it until
# killed: inherited descriptors are closed first, and exec keeps the pid the
# provenance records.
_HOLDER_SCRIPT = r"""#!/usr/bin/env bash
for _fd in /proc/$$/fd/*; do
  _n="${_fd##*/}"
  [[ "$_n" =~ ^[0-9]+$ ]] && (( _n > 2 && _n != 255 )) && eval "exec ${_n}>&-" 2>/dev/null
done
source "$1/lock_provenance.sh"
pgai_lock_acquire "$2" operator "$$" "operator-hold" none _holder_fd || exit 1
printf '%s\n' "$$" > "$3.tmp" && mv "$3.tmp" "$3"
exec sleep 120
"""


def _expected_inputs(root: pathlib.Path, project: str, dev_tree: pathlib.Path | None = None) -> set[str]:
    """The input set's existing paths, computed independently of the stage."""
    proj = root / "projects" / project
    tasks = proj / "tasks"
    queues = tasks / "queues"
    paths: list[pathlib.Path] = [
        proj,
        *(proj / n for n in ("HALT", "HALT-AFTER", "DEFER-LOW-BUGS", "release-state.md", "project.cfg")),
        proj / "PROJECT.cfg",
        proj / "operator-inbox.md",
        tasks,
        queues,
        proj / "requirements",
        proj / "bugs",
        proj / "priority",
        root,
        *(root / n for n in ("HALT-AFTER", "DEFER-LOW-BUGS", "kanban.cfg", "projects.cfg", "VERSION")),
        root / "provider-pause",
        root / "workflows",
    ]
    if queues.is_dir():
        paths += [p for p in queues.rglob("*") if not any(part.startswith(".") for part in p.relative_to(queues).parts)]
    for folder, pattern in ((proj / "requirements", "*.md"), (proj / "bugs", "*.md"), (proj / "priority", "*")):
        if folder.is_dir():
            paths += [p for p in folder.glob(pattern) if not p.name.startswith(".")]
    if tasks.is_dir():
        paths += [p for p in tasks.iterdir() if p.is_dir() and not p.name.startswith(".")]
    workflows = root / "workflows"
    if workflows.is_dir():
        paths += [
            p
            for p in workflows.rglob("*")
            if p.is_dir() and not any(part.startswith(".") for part in p.relative_to(workflows).parts)
        ]
    if dev_tree is not None:
        git = dev_tree / ".git"
        paths += [git / "HEAD", git / "packed-refs", git / "refs" / "tags", git / "refs" / "heads"]
    return {str(p) for p in paths if p.exists()}


class _Sandbox:
    def __init__(self, tmp_path: pathlib.Path, *, pm_mode: str = "manual", minutes: int = _MINUTES) -> None:
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban"
        self.project = self.root / "projects" / _PROJECT
        self.tasks = self.project / "tasks"
        self.queues = self.tasks / "queues"
        self.bin_dir = tmp_path / "stub-bin"
        self.control_dir = tmp_path / "stub-control"
        self.scratch = tmp_path / "scratch"
        self.hold_ready = tmp_path / "holder.pid"
        self._holder: subprocess.Popen | None = None
        self.scratch.mkdir(parents=True)
        self.queues.mkdir(parents=True)
        for name in ("logs", "locks"):
            (self.root / name).mkdir(parents=True)
        (self.project / "requirements").mkdir(parents=True)
        self.write_kanban_cfg(pm_mode=pm_mode, minutes=minutes)
        (self.root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority=1\nenabled=true\n", encoding="utf-8")
        self.write_project_cfg()
        for agent in _AGENTS:
            (self.queues / f"{agent}_backlog.md").write_text(f"# {agent} backlog\n\n", encoding="utf-8")
        for name in _MIRRORED_DIRS:
            shutil.copytree(_TEAM_DIR / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        install_claude_provider_stub(self.bin_dir, self.control_dir)

    def write_kanban_cfg(self, *, pm_mode: str = "manual", minutes: int = _MINUTES) -> None:
        (self.root / "kanban.cfg").write_text(
            f"[paths]\ntmp_root = {self.scratch}\ntmp_subdir = pgai_kanban_tmp\n\n"
            f"[chain]\npm_mode = {pm_mode}\n\n"
            f"[wake]\nmax_tasks_per_wake = 3\nidle_full_pass_minutes = {minutes}\n",
            encoding="utf-8",
        )

    def write_project_cfg(self, extra: str = "") -> None:
        (self.project / "project.cfg").write_text(
            f"[project]\nproject_name = {_PROJECT}\nworkflow_type = document\n{extra}", encoding="utf-8"
        )

    def stamp(self, agent: str = "coder") -> pathlib.Path:
        return self.root / "locks" / f"wake-idle-{agent}-{_PROJECT}.stamp"

    def plant_stamp(self, agent: str = "coder") -> pathlib.Path:
        stamp = self.stamp(agent)
        stamp.write_text(f"{int(time.time()) + 600}\n{self.project}\n", encoding="utf-8")
        return stamp

    def add_task(self, task_id: str, *, state: str, prerequisites: str = "none") -> None:
        role = task_id.split("-", 1)[0]
        task_dir = self.tasks / task_id
        task_dir.mkdir(parents=True)
        (task_dir / "README.md").write_text(
            f"# Task: {task_id}\n\n## Task ID\n{task_id}\n\n## Role\n{role}\n\n"
            "## Workflow Type\ndocument\n\n## Git Repo\nnone\n\n## Working Directory\nnone\n\n"
            f"## Source Branch\nnone\n\n## Prerequisites\n{prerequisites}\n",
            encoding="utf-8",
        )
        (task_dir / "status.md").write_text(
            f"# Status\n\n## Task\n{task_id}\n\n## State\n{state}\n\n## Summary\nnone\n\n"
            "## Blockers\nnone\n\n## Needs Human\nno\n",
            encoding="utf-8",
        )
        marker = {"BLOCKED": "B", "WAITING": "W", "DONE": "x"}.get(state, " ")
        self.append_queue_line(role.lower(), f"- [{marker}] {task_id} — fixture task")

    def append_queue_line(self, agent: str, line: str) -> None:
        with (self.queues / f"{agent}_backlog.md").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def write_release_state(self, active_rc: str = "none", last_released: str = "none") -> None:
        (self.project / "release-state.md").write_text(
            f"# Release State\n\n## Active RC\n{active_rc}\n\n## Last Released\n{last_released}\n\n"
            "## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
            encoding="utf-8",
        )

    def hold_repo_lock(self) -> None:
        holder = self.tmp_path / "holder.sh"
        holder.write_text(_HOLDER_SCRIPT, encoding="utf-8")
        lock = self.root / "locks" / f"repo-wake-{_PROJECT}.lock"
        self._holder = subprocess.Popen(
            ["bash", str(holder), str(self.root / "scripts" / "lib"), str(lock), str(self.hold_ready)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=build_scrubbed_env(home_dir=self.tmp_path / "home"),
        )
        deadline = time.monotonic() + 30
        while not self.hold_ready.exists():
            assert self._holder.poll() is None, "the lock holder exited before taking the lock"
            assert time.monotonic() < deadline, "the lock holder never took the lock"
            time.sleep(0.1)

    def release_holder(self) -> None:
        if self._holder is not None and self._holder.poll() is None:
            self._holder.kill()
            self._holder.wait(timeout=10)

    def env(self, **extra: str) -> dict[str, str]:
        (self.tmp_path / "home").mkdir(exist_ok=True)
        env = build_scrubbed_env(
            home_dir=self.tmp_path / "home",
            extra_path_dirs=[self.bin_dir, pathlib.Path(sys.executable).parent],
            extra_env={
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.scratch),
                "PAUSE_BETWEEN_TASKS": "0",
                **extra,
            },
        )
        for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME"):
            env.pop(name, None)
        return env

    def cwd(self) -> pathlib.Path:
        cwd = self.tmp_path / "foreign_cwd"
        cwd.mkdir(exist_ok=True)
        return cwd

    def wake(self, agent: str = "coder", **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "wake" / "claude.sh"), f"--agent={agent}"],
            cwd=self.cwd(),
            env=self.env(**extra),
            capture_output=True,
            text=True,
            timeout=_WAKE_TIMEOUT_S,
        )

    def firing_args(self, agent: str) -> list[str]:
        """A cron firing of *agent*: wake-batch.sh, which pre-checks and then
        starts the provider wake per project."""
        return ["bash", str(self.root / "scripts" / "wake-batch.sh"), f"--agent={agent}", "--sleep=0"]

    def fire(self, agent: str = "coder", *, record: pathlib.Path | None = None, **extra: str):
        """One real wake-batch.sh firing; with *record*, every program in
        _RECORDED_PROGRAMS that the firing starts is recorded there in order,
        with its arguments and batch scope."""
        env = self.env(**extra)
        if record is not None:
            env["PATH"] = f"{_write_recording_shims(self.tmp_path / 'shims', record)}:{env['PATH']}"
        return subprocess.run(
            self.firing_args(agent), cwd=self.cwd(), env=env, capture_output=True, text=True, timeout=_WAKE_TIMEOUT_S
        )


def _output(result: subprocess.CompletedProcess) -> str:
    return result.stdout + result.stderr


def _assert_clean_stamp(box: _Sandbox, agent: str, before: int, after: int, out: str) -> None:
    stamp = box.stamp(agent)
    assert stamp.is_file(), f"no idle stamp after a clean idle pass:\n{out}"
    start = stamp.stat().st_mtime_ns // 1_000_000_000 + 1
    assert stamp.stat().st_mtime_ns == (start - 1) * 1_000_000_000, "the stamp's time is not a whole second"
    assert before <= start <= after, f"stamp start {start} is outside the firing [{before}, {after}]"
    lines = stamp.read_text(encoding="utf-8").splitlines()
    assert lines[0] == str(start + _MINUTES * 60), f"line 1 is not start + {_MINUTES} minutes: {lines[0]}"
    assert len(lines[1:]) == len(set(lines[1:])), "a path is listed twice"
    assert set(lines[1:]) == _expected_inputs(box.root, _PROJECT), "the listed paths are not the input set"
    assert f"project {_PROJECT}: idle stamp written at {stamp}" in out, out


# ---------------------------------------------------------------------------
# 1. Real firings
# ---------------------------------------------------------------------------


def test_a_clean_idle_coder_pass_writes_the_stamp(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    box.add_task("CODER-20260101-001-finished-work", state="DONE")
    box.write_release_state()
    (box.project / "bugs").mkdir()
    (box.project / "bugs" / "BUG-0001-example.md").write_text("# Bug\n\n## Status\ndone\n", encoding="utf-8")
    (box.project / "priority").mkdir()
    (box.project / "priority" / "P-0001.md").write_text("# Priority\n\n## Status\ndone\n", encoding="utf-8")
    (box.project / "requirements" / "v1.0.0-example.md").write_text("# R\n\n## Status\ndone\n", encoding="utf-8")
    (box.root / "VERSION").write_text("v1.0.0\n", encoding="utf-8")

    before = math.floor(time.time())
    result = box.wake("coder")
    after = math.ceil(time.time())
    out = _output(result)

    assert result.returncode == 0, out
    _assert_clean_stamp(box, "coder", before, after, out)
    assert not box.stamp("writer").exists(), "a coder firing wrote another role's stamp"
    assert not list((box.root / "locks").glob(".wake-idle-*")), "the temporary stamp file was left behind"


def test_a_pm_pass_whose_discovery_meets_an_open_rc_writes_the_stamp(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path, pm_mode="automatic")
    box.write_release_state(active_rc="v1.1.0", last_released="v1.0.0")

    before = math.floor(time.time())
    result = box.wake("pm")
    after = math.ceil(time.time())
    out = _output(result)

    assert result.returncode == 0, out
    assert "PM backlog empty, running discovery pipeline" in out, out
    assert "chain busy, idle exit before any scan" in out, out
    _assert_clean_stamp(box, "pm", before, after, out)


def test_a_pm_pass_whose_discovery_meets_the_version_ceiling_writes_the_stamp(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path, pm_mode="automatic")
    box.write_release_state(last_released="v1.0.0")
    # The default max_major (0) holds back a v2.0.0 requirement.
    requirement = box.project / "requirements" / "v2.0.0-over-the-ceiling.md"
    requirement.write_text("# Requirements\n\n## Status\nopen\n\n## Target Version\nv2.0.0\n", encoding="utf-8")

    before = math.floor(time.time())
    result = box.wake("pm")
    after = math.ceil(time.time())
    out = _output(result)

    assert result.returncode == 0, out
    assert "PM not queued for v2.0.0: major version 2 exceeds max_major" in out, out
    assert box.queues.joinpath("pm_backlog.md").read_text(encoding="utf-8") == "# pm backlog\n\n", out
    _assert_clean_stamp(box, "pm", before, after, out)


def test_a_pm_pass_holding_a_bug_in_its_settle_window_stamps_that_windows_end(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path, pm_mode="automatic")
    with (box.root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[discovery]\nsettle_seconds = 600\n")
    box.write_release_state(last_released="v1.0.0")
    bugs = box.project / "bugs"
    bugs.mkdir()
    bug = bugs / "BUG-0001-just-reset.md"
    bug.write_text("# Bug\n\n**Severity:** medium\n\n## Status\nopen\n", encoding="utf-8")
    settle = box.project / ".discovery-state" / "settle"
    settle.mkdir(parents=True)
    window_end = int(time.time()) + 180
    (settle / f"{bug.name}.settle").write_text(f"{window_end - 600}\n{bug}\n", encoding="utf-8")

    before = math.floor(time.time())
    result = box.wake("pm")
    after = math.ceil(time.time())
    out = _output(result)

    assert result.returncode == 0, out
    assert f"settle guard active for {bug.name}" in out, out
    stamp = box.stamp("pm")
    assert stamp.is_file(), f"no idle stamp after a clean idle pass:\n{out}"
    start = stamp.stat().st_mtime_ns // 1_000_000_000 + 1
    assert before <= start <= after
    assert start + _MINUTES * 60 > window_end, "the fixture's window must end before the default expiry"
    lines = stamp.read_text(encoding="utf-8").splitlines()
    assert lines[0] == str(window_end), f"line 1 is not the settle window's end {window_end}: {lines[0]}\n{out}"
    assert f"expires at {window_end}, the end of the settle window of {bug.name}" in out, out
    assert not list(box.scratch.rglob("wake-idle-holds-*")), "the hold-back report was left behind"


def _unclean_dispatched(box: _Sandbox) -> dict[str, str]:
    box.add_task("CODER-20260101-002-ready-work", state="BACKLOG")
    return {}


def _unclean_waiting(box: _Sandbox) -> dict[str, str]:
    box.add_task("CODER-20260101-003-waits", state="WAITING", prerequisites="CODER-20260101-099-never-done")
    return {}


def _unclean_malformed(box: _Sandbox) -> dict[str, str]:
    box.add_task("CODER-20260101-004-finished", state="DONE")
    box.append_queue_line("coder", "- [x] not-a-task-id")
    return {}


def _unclean_stop_file(box: _Sandbox) -> dict[str, str]:
    stop = box.tmp_path / "operator-stop"
    stop.write_text("", encoding="utf-8")
    return {"STOP_FILE": str(stop)}


def _unclean_project_halt_after(box: _Sandbox) -> dict[str, str]:
    (box.project / "HALT-AFTER").write_text("rc-close\n", encoding="utf-8")
    return {}


def _unclean_install_halt_after(box: _Sandbox) -> dict[str, str]:
    (box.root / "HALT-AFTER").write_text("rc-close\n", encoding="utf-8")
    return {}


def _unclean_project_halt(box: _Sandbox) -> dict[str, str]:
    (box.project / "HALT").write_text("operator stop\n", encoding="utf-8")
    return {}


def _unclean_provider_pause(box: _Sandbox) -> dict[str, str]:
    pause_dir = box.root / "provider-pause"
    pause_dir.mkdir()
    now = datetime.datetime.now(datetime.UTC)
    (pause_dir / "claude.pause").write_text(
        "provider=claude\n"
        f"paused_at={now.isoformat(timespec='seconds')}\n"
        f"resumes_at={(now + datetime.timedelta(hours=2)).isoformat(timespec='seconds')}\n"
        "source=default\nsignature=Claude usage limit reached\ntask=none\nproject=none\n",
        encoding="utf-8",
    )
    return {}


def _unclean_minutes_zero(box: _Sandbox) -> dict[str, str]:
    box.write_kanban_cfg(minutes=0)
    return {}


@pytest.mark.parametrize(
    "setup, reason",
    [
        (_unclean_dispatched, "the pass dispatched 1 task(s)"),
        (_unclean_waiting, "the coder queue holds an open entry"),
        (_unclean_malformed, "the coder queue holds an open entry"),
        (_unclean_stop_file, "the project's chain did not run to its end this firing"),
        (_unclean_project_halt_after, "HALT-AFTER pending at"),
        (_unclean_install_halt_after, "HALT-AFTER pending at"),
        (_unclean_project_halt, "the project's chain did not run to its end this firing"),
        (_unclean_provider_pause, "provider claude is paused at its usage limit"),
        (_unclean_minutes_zero, None),
    ],
    ids=[
        "dispatched",
        "open-waiting-entry",
        "malformed-line",
        "stop-file",
        "project-halt-after",
        "install-halt-after",
        "project-halt",
        "provider-pause",
        "minutes-zero",
    ],
)
def test_any_other_pass_leaves_no_stamp(tmp_path: pathlib.Path, setup, reason: str | None) -> None:
    box = _Sandbox(tmp_path)
    extra_env = setup(box)
    stamp = box.plant_stamp()

    result = box.wake("coder", **extra_env)
    out = _output(result)

    assert result.returncode == 0, out
    assert not stamp.exists(), f"an idle stamp stands after an unclean pass:\n{out}"
    if reason is None:
        assert "idle stamp" not in out, "idle_full_pass_minutes = 0 narrated the stamp"
    else:
        assert f"project {_PROJECT}: no idle stamp: {reason}" in out, out


def test_a_pass_deferred_on_lock_contention_leaves_no_stamp(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    stamp = box.plant_stamp()
    box.hold_repo_lock()
    try:
        result = box.wake("coder")
    finally:
        box.release_holder()
    out = _output(result)

    assert result.returncode == 0, out
    assert "operator-hold" in out, out
    assert not stamp.exists(), out
    assert f"project {_PROJECT}: no idle stamp: the project was deferred on repo-lock contention" in out, out


def test_a_clean_pass_after_an_unclean_one_writes_the_stamp_again(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    box.add_task("CODER-20260101-005-ready-work", state="BACKLOG")

    first = box.wake("coder")
    assert first.returncode == 0, _output(first)
    assert not box.stamp().exists(), "the dispatching pass wrote a stamp"

    before = math.floor(time.time())
    second = box.wake("coder")
    after = math.ceil(time.time())
    out = _output(second)

    assert second.returncode == 0, out
    _assert_clean_stamp(box, "coder", before, after, out)


# ---------------------------------------------------------------------------
# 2. The stage's functions
# ---------------------------------------------------------------------------


def _stage_script(root: pathlib.Path, body: str, agent: str = "coder") -> str:
    return (
        "set -euo pipefail\n"
        f"export KANBAN_ROOT={str(root)!r} PGAI_AGENT_KANBAN_ROOT_PATH={str(root)!r}\n"
        f"TEAM_ROOT={str(root)!r} AGENT={agent} STOP_FILE={str(root / 'no-stop')!r}\n"
        f"source {str(_LIB / 'project_paths.sh')!r}\n"
        f"source {str(_LIB / 'pp_run_ops.sh')!r}\n"
        f"source {str(_LIB / 'task_ids.sh')!r}\n"
        f"source {str(_LIB / 'wake_idle_stamp.sh')!r}\n"
        'log() { echo "LOG: $*"; }\n'
        'wake_stop_file_present() { WAKE_STOP_FILE_SEEN="${STOP_FILE:-}"; [[ -n "${STOP_FILE:-}" && -f "$STOP_FILE" ]]; }\n'
        "_CONTENDED_PROJECTS=()\n" + textwrap.dedent(body)
    )


def _stage_root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban"
    queues = root / "projects" / _PROJECT / "tasks" / "queues"
    queues.mkdir(parents=True)
    (root / "locks").mkdir()
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\nenabled=true\n", encoding="utf-8")
    (root / "projects" / _PROJECT / "project.cfg").write_text("[project]\nworkflow_type = document\n", encoding="utf-8")
    (queues / "coder_backlog.md").write_text("# coder backlog\n\n- [x] CODER-20260101-001-done\n", encoding="utf-8")
    return root


def _run_stage(tmp_path: pathlib.Path, root: pathlib.Path, body: str) -> subprocess.CompletedProcess:
    return run_bash(tmp_path, _stage_script(root, body))


@pytest.mark.parametrize(
    "assignments, outcome",
    [
        ('STOP_REASON="no more BACKLOG tasks in coder queue"', "clean"),
        ('STOP_REASON="no more BACKLOG tasks in coder queue" TASKS_COMPLETED=1', "the pass dispatched 1 task(s)"),
        (
            'STOP_REASON="reached MAX_RUNTIME_SECONDS (batch) (60s, batch_elapsed=61s)"',
            "the chain stopped on: reached MAX_RUNTIME_SECONDS (batch) (60s, batch_elapsed=61s)",
        ),
        (
            'STOP_REASON="reached MAX_PROJECT_SECONDS (project) (60s, project_elapsed=61s)"',
            "the chain stopped on: reached MAX_PROJECT_SECONDS (project) (60s, project_elapsed=61s)",
        ),
        (
            'STOP_REASON="provider claude paused at its usage limit until 2026-01-01T00:00:00+00:00 -- not dispatching"',
            "the chain stopped on: provider claude paused at its usage limit until 2026-01-01T00:00:00+00:00 -- not dispatching",
        ),
        ('STOP_REASON="no more BACKLOG tasks in coder queue" _project_lock_lost=true', "the chain lost its repo lock"),
        (
            'STOP_REASON="no more BACKLOG tasks in coder queue" _WD_QUEUE_WRITES_DEFERRED=true',
            "an idle-pass write was deferred for want of the repo lock",
        ),
        (
            'STOP_REASON="no more BACKLOG tasks in coder queue" _DISC_WRITE_PHASE=deferred',
            "a discovery write was deferred for want of the repo lock",
        ),
        (
            'STOP_REASON="no more BACKLOG tasks in coder queue" DISCOVERY_LAST_STATUS=produced_work',
            "discovery produced work",
        ),
        ('STOP_REASON="no more BACKLOG tasks in coder queue" DISCOVERY_LAST_STATUS=blocked', "clean"),
    ],
    ids=[
        "empty-queue",
        "dispatched",
        "batch-budget",
        "project-budget",
        "provider-pause",
        "lock-lost",
        "idle-write-deferred",
        "discovery-write-deferred",
        "discovery-work",
        "discovery-blocked",
    ],
)
def test_the_chain_outcome_rule(tmp_path: pathlib.Path, assignments: str, outcome: str) -> None:
    root = _stage_root(tmp_path)
    body = f"""
        _disc_write_deferred() {{ [[ "${{_DISC_WRITE_PHASE:-}}" == "deferred" ]]; }}
        wake_idle_stamp_begin_chain {_PROJECT}
        chain() {{
          local STOP_REASON="" TASKS_COMPLETED=0 _project_lock_lost=false
          {assignments}
          wake_idle_stamp_note_chain {_PROJECT}
        }}
        chain
        echo "OUTCOME=${{WAKE_IDLE_STAMP_OUTCOME[{_PROJECT}]}}"
    """
    result = _run_stage(tmp_path, root, body)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"OUTCOME={outcome}\n" in result.stdout, result.stdout + result.stderr


# The stamp's own queue shapes; every shape the gate's queue_has_open_entry
# is checked on (test_queue_task_id_scan.py) is added to them below.
_STAMP_QUEUE_CASES = [
    pytest.param(
        "# coder backlog\n\nMarkers:\n- `[ ]` pending\n\n## Queue\n\n- [x] CODER-20260101-001-done — d\n",
        "closed",
        id="done-with-prose",
    ),
    pytest.param(
        "- [x] CODER-20260101-001-done\r\n  -  [ x ]   CODER-20260101-002-done\n[x] CODER-20260101-003-done\n",
        "closed",
        id="done-loose-spacing",
    ),
    pytest.param("# empty queue\n", "closed", id="no-entries"),
    pytest.param("- [x] CODER-20260101-001-done\n- [ ] CODER-20260101-002-pending\n", "open", id="backlog"),
    pytest.param("- [] CODER-20260101-002-pending-alias\n", "open", id="backlog-alias"),
    pytest.param("- [W] CODER-20260101-002-waiting\n", "open", id="waiting"),
    pytest.param("- [B] CODER-20260101-002-blocked\n", "open", id="blocked"),
    pytest.param("\u00a0- [B] CODER-20260101-002-blocked\n", "open", id="blocked-after-a-no-break-space"),
    pytest.param("- [A] CODER-20260101-002-active\n", "open", id="active"),
    pytest.param("- [x] not-a-task-id\n", "open", id="malformed-id"),
    pytest.param("- [?] CODER-20260101-002-unknown-marker\n", "open", id="unknown-marker"),
    pytest.param("- [x]\n", "open", id="no-id"),
    pytest.param(None, "open", id="missing-queue"),
]
_GATE_QUEUE_CASES = [
    *(pytest.param(*case.values, id=f"gate-{case.id}") for case in QUEUE_OPEN_ENTRY_CASES),
    pytest.param(INVALID_UTF8_QUEUE, "open", id="gate-invalid-utf-8"),
]


@pytest.mark.parametrize("queue_content, verdict", [*_STAMP_QUEUE_CASES, *_GATE_QUEUE_CASES])
def test_the_stamp_reads_an_open_queue_entry_by_the_gates_rule(
    tmp_path: pathlib.Path, queue_content: str | bytes | None, verdict: str
) -> None:
    """After an otherwise clean pass, the stamp's reason for writing no stamp
    names the coder queue exactly when queue_has_open_entry reads it as open."""
    root = _stage_root(tmp_path)
    queue = root / "projects" / _PROJECT / "tasks" / "queues" / "coder_backlog.md"
    if queue_content is None:
        queue.unlink()
    else:
        queue.write_bytes(queue_content if isinstance(queue_content, bytes) else queue_content.encode("utf-8"))
    body = f"""
        WAKE_IDLE_STAMP_OUTCOME[{_PROJECT}]=clean
        echo "STAMP=$(_wake_idle_stamp_unclean_reason {_PROJECT})"
        if queue_has_open_entry {str(queue)!r}; then echo GATE=open; else echo GATE=closed; fi
    """
    result = _run_stage(tmp_path, root, body)
    assert result.returncode == 0, result.stdout + result.stderr
    stamp_line = next(line for line in result.stdout.splitlines() if line.startswith("STAMP="))
    assert stamp_line in ("STAMP=", "STAMP=the coder queue holds an open entry"), result.stdout
    stamp_verdict = "closed" if stamp_line == "STAMP=" else "open"
    assert f"GATE={verdict}\n" in result.stdout, result.stdout + result.stderr
    assert stamp_verdict == verdict, f"the stamp reads the queue as {stamp_verdict}, the gate as {verdict}"


def _git_layout(base: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A main checkout's git dir with refs, and a worktree checkout of it."""
    main = base / "main"
    git = main / ".git"
    for sub in ("refs/tags", "refs/heads", "worktrees/wt"):
        (git / sub).mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "packed-refs").write_text("# pack-refs\n", encoding="utf-8")
    (git / "worktrees" / "wt" / "HEAD").write_text("ref: refs/heads/feature\n", encoding="utf-8")
    (git / "worktrees" / "wt" / "commondir").write_text("../..\n", encoding="utf-8")
    worktree = base / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {git / 'worktrees' / 'wt'}\n", encoding="utf-8")
    return main, worktree


@pytest.mark.parametrize("checkout", ["plain", "worktree"])
def test_the_input_set_names_the_dev_trees_git_paths(tmp_path: pathlib.Path, checkout: str) -> None:
    root = _stage_root(tmp_path)
    main, worktree = _git_layout(tmp_path / "dev")
    dev = main if checkout == "plain" else worktree
    (root / "projects" / _PROJECT / "project.cfg").write_text(
        f"[project]\nworkflow_type = release\ndev_tree_path = {dev}\n", encoding="utf-8"
    )
    result = _run_stage(
        tmp_path, root, f'wake_idle_stamp_resolve_inputs {_PROJECT}\nprintf "PATH=%s\\n" "${{WAKE_IDLE_STAMP_INPUTS[@]}}"\n'
    )
    assert result.returncode == 0, result.stdout + result.stderr
    listed = {line[5:] for line in result.stdout.splitlines() if line.startswith("PATH=")}
    common = main / ".git"
    head = common / "HEAD" if checkout == "plain" else common / "worktrees" / "wt" / "HEAD"
    git_paths = {str(head), str(common / "packed-refs"), str(common / "refs" / "tags"), str(common / "refs" / "heads")}
    assert git_paths <= listed, f"git paths missing: {git_paths - listed}"
    assert listed - git_paths == _expected_inputs(root, _PROJECT), "the non-git paths are not the input set"


@pytest.mark.parametrize(
    "dev_tree, note",
    [
        (
            "missing",
            "the dev tree {dev} is not on disk; its nearest folder on disk, {parent}, is an input instead",
        ),
        ("no-git", "the dev tree {dev} holds no git dir"),
        ("git", None),
        ("not-configured", None),
    ],
)
def test_a_dev_tree_with_no_git_inputs_is_logged_once_and_the_stamp_is_still_written(
    tmp_path: pathlib.Path, dev_tree: str, note: str | None
) -> None:
    root = _stage_root(tmp_path)
    if dev_tree == "git":
        dev, _ = _git_layout(tmp_path / "dev")
    else:
        dev = tmp_path / "dev" / "checkout"
        if dev_tree == "no-git":
            dev.mkdir(parents=True)
    if dev_tree != "not-configured":
        (root / "projects" / _PROJECT / "project.cfg").write_text(
            f"[project]\nworkflow_type = release\ndev_tree_path = {dev}\n", encoding="utf-8"
        )
    stamp = root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp"
    body = f"""
        WAKE_BATCH_START_EPOCH={int(time.time())} IDLE_FULL_PASS_MINUTES=3
        WAKE_IDLE_STAMP_OUTCOME[{_PROJECT}]=clean
        wake_idle_stamp_finish {_PROJECT}
    """
    result = _run_stage(tmp_path, root, body)
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert stamp.is_file(), f"no stamp was written:\n{out}"
    listed = set(stamp.read_text(encoding="utf-8").splitlines()[1:])
    dev_lines = [line for line in result.stdout.splitlines() if "contributed no git inputs" in line]
    if dev_tree == "git":
        assert dev_lines == [], out
        assert str(dev / ".git" / "HEAD") in listed, listed
    elif note is None:
        assert dev_lines == [], out
        assert listed == _expected_inputs(root, _PROJECT), "the listed paths are not the non-git input set"
    else:
        detail = note.format(dev=dev, parent=tmp_path)
        expected = f"LOG: project {_PROJECT}: the dev tree contributed no git inputs to the idle stamp ({detail})"
        assert dev_lines == [expected], out
        stand_in = {str(tmp_path)} if dev_tree == "missing" else set()
        assert listed == _expected_inputs(root, _PROJECT) | stand_in, "the listed paths are not the non-git input set"


@pytest.mark.parametrize("depth", [1, 3], ids=["parent-on-disk", "three-levels-missing"])
def test_restoring_a_missing_dev_tree_ends_the_skip(tmp_path: pathlib.Path, depth: int) -> None:
    root = _stage_root(tmp_path)
    devtrees = tmp_path / "devtrees"
    devtrees.mkdir()
    dev = devtrees.joinpath(*[f"level{n}" for n in range(1, depth)], "checkout")
    (root / "projects" / _PROJECT / "project.cfg").write_text(
        f"[project]\nworkflow_type = release\ndev_tree_path = {dev}\n", encoding="utf-8"
    )
    back = time.time() - 60
    for path in [*tmp_path.rglob("*"), tmp_path]:
        os.utime(path, (back, back), follow_symlinks=False)

    assert "SKIP=yes" in _stamp_then_check(tmp_path, root, write=True), "a stamp with the tree missing must skip"
    stamp = (root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp").read_text(encoding="utf-8").splitlines()
    assert str(devtrees) in stamp, f"the tree's nearest folder on disk is not an input: {stamp}"
    assert "SKIP=yes" in _stamp_then_check(tmp_path, root, write=False), "a still-missing tree must keep skipping"

    dev.mkdir(parents=True)

    assert "SKIP=no" in _stamp_then_check(tmp_path, root, write=False), "restoring the dev tree did not end the skip"


def test_writing_the_stamp_changes_no_input_and_minutes_zero_removes_it(tmp_path: pathlib.Path) -> None:
    root = _stage_root(tmp_path)
    proj = root / "projects" / _PROJECT
    main, _ = _git_layout(tmp_path / "dev")
    (proj / "project.cfg").write_text(f"[project]\nworkflow_type = release\ndev_tree_path = {main}\n", encoding="utf-8")
    for folder in ("requirements", "bugs", "priority", "tasks/CODER-20260101-001-done"):
        (proj / folder).mkdir(parents=True)
    (proj / "requirements" / "v1.0.0-r.md").write_text("r\n", encoding="utf-8")
    (proj / "release-state.md").write_text("## Active RC\nnone\n", encoding="utf-8")
    for name in ("kanban.cfg", "VERSION"):
        (root / name).write_text("x\n", encoding="utf-8")
    (root / "workflows" / "report").mkdir(parents=True)
    (root / "provider-pause").mkdir()

    def snapshot() -> dict[str, int]:
        tracked = {}
        for base in (root, tmp_path / "dev"):
            for path in [base, *base.rglob("*")]:
                if root / "locks" not in path.parents and path != root / "locks":
                    tracked[str(path)] = path.stat().st_mtime_ns
        return tracked

    start = int(time.time()) - 30
    os.utime(root / "locks", ns=(start * 10**9, start * 10**9))
    before = snapshot()
    stamp = root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp"
    copy = tmp_path / "stamp.copy"
    body = f"""
        WAKE_BATCH_START_EPOCH={start} IDLE_FULL_PASS_MINUTES=3
        WAKE_IDLE_STAMP_OUTCOME[{_PROJECT}]=clean
        wake_idle_stamp_finish {_PROJECT}
        cp -p {str(stamp)!r} {str(copy)!r}
        IDLE_FULL_PASS_MINUTES=0
        wake_idle_stamp_finish {_PROJECT}
        if [[ -e {str(stamp)!r} ]]; then echo AFTER_ZERO=left; else echo AFTER_ZERO=gone; fi
    """
    result = _run_stage(tmp_path, root, body)
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert copy.is_file(), f"no stamp was written:\n{out}"
    assert "AFTER_ZERO=gone" in result.stdout, "idle_full_pass_minutes = 0 left the stamp in place"
    lines = copy.read_text(encoding="utf-8").splitlines()
    assert copy.stat().st_mtime_ns == (start - 1) * 10**9
    assert lines[0] == str(start + 180)
    assert str(main / ".git" / "refs" / "tags") in lines[1:], lines
    changed = {p for p, t in snapshot().items() if before.get(p) != t}
    assert changed == set(), f"writing the stamp changed these paths: {sorted(changed)}"


# ---------------------------------------------------------------------------
# The hold-back report
# ---------------------------------------------------------------------------


def _hold_script(scratch: pathlib.Path, start: int, minutes: int, middle: str) -> str:
    """begin_chain, <middle> (the pass's hold-backs), a clean chain, finish."""
    return f"""
        export PGAI_AGENT_KANBAN_TEMP_DIR={str(scratch)!r}
        source {str(_LIB / 'discovery_hold_ends.sh')!r}
        WAKE_BATCH_START_EPOCH={start} IDLE_FULL_PASS_MINUTES={minutes}
        wake_idle_stamp_begin_chain {_PROJECT}
        echo "REPORT=$DISCOVERY_HOLD_ENDS_FILE"
        {middle}
        chain() {{
          local STOP_REASON="no more BACKLOG tasks in coder queue" TASKS_COMPLETED=0 _project_lock_lost=false
          wake_idle_stamp_note_chain {_PROJECT}
        }}
        chain
        echo "AFTER_NOTE=${{DISCOVERY_HOLD_ENDS_FILE}}"
        wake_idle_stamp_finish {_PROJECT}
    """


@pytest.mark.parametrize(
    "ends, expected_offset",
    [
        (("300", "120", "900"), 120),
        (("6000",), 3 * 60),
        ((), 3 * 60),
    ],
    ids=["earliest-of-three", "later-than-the-default", "no-hold-back"],
)
def test_the_expiry_is_the_earliest_reported_end_when_it_comes_first(
    tmp_path: pathlib.Path, ends: tuple[str, ...], expected_offset: int
) -> None:
    root = _stage_root(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    start = int(time.time())
    middle = "\n".join(
        f'( _disc_note_hold_end $(( {start} + {e} )) "hold {e}" )' for e in ends
    )  # a subshell, as the settle guard and the deferral filter run
    result = _run_stage(tmp_path, root, _hold_script(scratch, start, 3, middle))
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert f"REPORT={scratch}/wake-idle-holds-coder-{_PROJECT}." in result.stdout, out
    assert "AFTER_NOTE=\n" in result.stdout, "the chain's end left discovery reporting"
    stamp = root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp"
    assert stamp.read_text(encoding="utf-8").splitlines()[0] == str(start + expected_offset), out
    if expected_offset == 120:
        assert f"expires at {start + 120}, the end of hold 120," in out, out
    assert list(scratch.iterdir()) == [], "the hold-back report was left behind"


def test_a_held_deferral_age_bound_caps_the_expiry_at_the_oldest_bugs_crossing(tmp_path: pathlib.Path) -> None:
    root = _stage_root(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    bugs = root / "projects" / _PROJECT / "bugs"
    bugs.mkdir()
    today = datetime.datetime.now(datetime.UTC).date()
    oldest = today - datetime.timedelta(days=1)
    for name, day in (("BUG-9001-newer.md", today), ("BUG-9002-oldest.md", oldest)):
        (bugs / name).write_text(f"# Bug\n\n**Date:** {day.isoformat()}\n**Severity:** low\n", encoding="utf-8")
    deferred = f"{str(bugs / 'BUG-9001-newer.md')!r} {str(bugs / 'BUG-9002-oldest.md')!r}"
    crossing = oldest + datetime.timedelta(days=4)
    crossing_epoch = int(datetime.datetime(crossing.year, crossing.month, crossing.day, tzinfo=datetime.UTC).timestamp())
    start = int(time.time())
    middle = f"""
        source {str(_LIB / 'discovery_defer.sh')!r}
        deferred="$(printf '%s\\n' {deferred})"
        if _disc_deferral_bound_exceeded "$deferred" 2 "" 3; then echo BOUND=fired; else echo BOUND=held; fi
    """
    # Ten days of idle_full_pass_minutes: the crossing, under four days off, comes first.
    result = _run_stage(tmp_path, root, _hold_script(scratch, start, 14400, middle))
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert "BOUND=held" in result.stdout, out
    stamp = root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp"
    assert stamp.is_file(), out
    expiry = int(stamp.read_text(encoding="utf-8").splitlines()[0])
    assert expiry == crossing_epoch, f"expiry {expiry} is not the crossing {crossing_epoch}\n{out}"
    # One second before the expiry the oldest bug is still inside the bound.
    assert (datetime.datetime.fromtimestamp(expiry - 1, datetime.UTC).date() - oldest).days == 3
    assert "the end of deferred_max_age_days=3 for BUG-9002-oldest.md" in out, out


@pytest.mark.parametrize(
    "middle, reason",
    [
        (
            '( _disc_note_hold_end $(( WAKE_BATCH_START_EPOCH + 60 )) "a window" )\n'
            '( _disc_note_hold_end unknown "the settle window of BUG-0001-a.md" )',
            "the pass held back the settle window of BUG-0001-a.md and cannot tell when that hold-back ends",
        ),
        (
            f"source {str(_LIB / 'discovery_defer.sh')!r}\n"
            "printf '# Bug\\n**Severity:** low\\n' > \"$1/BUG-9001-undated.md\"\n"
            '_disc_deferral_bound_exceeded "$1/BUG-9001-undated.md" 1 "" 5 || true',
            "the pass held back deferred_max_age_days=5: the age of BUG-9001-undated.md is unknown "
            "and cannot tell when that hold-back ends",
        ),
        (
            'rm -f "$DISCOVERY_HOLD_ENDS_FILE"',
            "could not be read",
        ),
    ],
    ids=["unknown-settle-end", "undated-deferred-bug", "report-lost"],
)
def test_a_hold_back_with_an_unknown_end_writes_no_stamp_and_removes_the_old_one(
    tmp_path: pathlib.Path, middle: str, reason: str
) -> None:
    root = _stage_root(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    stamp = root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp"
    plant = f'printf "%s\\n%s\\n" "$(( WAKE_BATCH_START_EPOCH + 600 ))" {str(root)!r} > {str(stamp)!r}\n'
    script = _stage_script(root, _hold_script(scratch, int(time.time()), 10, plant + middle))
    result = subprocess.run(
        ["bash", "-c", script, "stage", str(tmp_path)],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path / "home", extra_path_dirs=[pathlib.Path(sys.executable).parent]),
        cwd=str(tmp_path),
        timeout=120,
    )
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert not stamp.exists(), f"a stamp stands after a hold-back with an unknown end:\n{out}"
    assert f"LOG: project {_PROJECT}: no idle stamp: " in out and reason in out, out
    assert list(scratch.iterdir()) == [], "the hold-back report was left behind"


# ---------------------------------------------------------------------------
# 3. The stamp read back: wake-batch.sh's nothing-changed pre-check
# ---------------------------------------------------------------------------

# Programs a firing or a batch could start; each shim records, in order, its
# batch scope (PGAI_WAKE_BATCH_PROJECT, "-" outside a batch), its name and its
# arguments on one line, then runs the real program.
_RECORDED_PROGRAMS = (
    "python3 awk grep sed sort date mkdir touch rm mv cp cat flock git stat find head tail wc tr cut "
    "basename dirname readlink realpath mktemp sleep ps id"
).split()


def _write_recording_shims(shim_dir: pathlib.Path, record: pathlib.Path) -> pathlib.Path:
    shim_dir.mkdir(parents=True, exist_ok=True)
    for name in _RECORDED_PROGRAMS:
        real = sys.executable if name == "python3" else shutil.which(name, path="/usr/bin:/bin")
        if real is None:
            continue
        shim = shim_dir / name
        shim.write_text(
            "#!/bin/bash\n"
            'args="$*"\n'
            f'printf \'%s %s %s\\n\' "${{PGAI_WAKE_BATCH_PROJECT:--}}" "${{0##*/}}" "${{args//$\'\\n\'/ }}" >> {record}\n'
            f'exec {real} "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
    return shim_dir


def _firing_line(result: subprocess.CompletedProcess) -> str:
    lines = [line for line in result.stdout.splitlines() if "] wake-batch(" in line and line.startswith("[")]
    assert len(lines) == 1, f"expected one firing line:\n{_output(result)}"
    return lines[0]


def _ran_a_pass(result: subprocess.CompletedProcess) -> bool:
    line = _firing_line(result)
    return line.endswith("starting batches") and "skipped" not in line


def _skipped_unchanged(box: _Sandbox, result: subprocess.CompletedProcess, agent: str = "coder") -> bool:
    return _firing_line(result).endswith(
        f'done: completed=0 reason="nothing changed since the last idle pass: '
        f'project {_PROJECT} (idle stamp {box.stamp(agent)})"'
    )


def _batch_logs(box: _Sandbox) -> list[str]:
    agents = box.root / "logs" / "agents"
    return sorted(p.name for p in agents.glob("*-batch-*.log")) if agents.is_dir() else []


def _tree(*bases: pathlib.Path) -> dict[str, tuple[int, int]]:
    """Every path under *bases* with its modification time and size."""
    tree = {}
    for base in bases:
        for path in [base, *base.rglob("*")]:
            info = path.lstat()
            tree[str(path)] = (info.st_mtime_ns, info.st_size)
    return tree


def _settle(box: _Sandbox) -> None:
    """Date the whole fixture ten seconds back. The batch dates its stamp one
    second before its start, so a file written in that second -- as a
    fixture built just before the firing is -- is rightly newer than it."""
    back = time.time() - 10
    for base in (box.root, box.scratch):
        for path in [*base.rglob("*"), base]:
            os.utime(path, (back, back), follow_symlinks=False)


def _history(box: _Sandbox, count: int) -> None:
    """*count* terminal requirements documents, bug files and coder task
    folders, mixed with open items the coder pass does not act on: a BACKLOG
    writer task, an open bug and an open requirements document."""
    box.write_release_state(last_released="v1.0.0")
    (box.root / "VERSION").write_text("v1.0.0\n", encoding="utf-8")
    bugs = box.project / "bugs"
    bugs.mkdir()
    for n in range(1, count + 1):
        (box.project / "requirements" / f"v1.0.{n}-done-{n}.md").write_text(
            f"# R{n}\n\n## Status\ndone\n\n## Target Version\nv1.0.{n}\n", encoding="utf-8"
        )
        (bugs / f"BUG-{n:04d}-fixed.md").write_text(f"# Bug {n}\n\n**Severity:** low\n\n## Status\ndone\n", encoding="utf-8")
        box.add_task(f"CODER-20260101-{n:03d}-finished-{n}", state="DONE")
    (bugs / "BUG-9999-open.md").write_text("# Bug\n\n**Severity:** low\n\n## Status\nopen\n", encoding="utf-8")
    (box.project / "requirements" / "v1.1.0-open.md").write_text(
        "# Open\n\n## Status\nopen\n\n## Target Version\nv1.1.0\n", encoding="utf-8"
    )
    box.add_task("WRITER-20260101-001-pending-docs", state="BACKLOG")
    _settle(box)


@pytest.mark.parametrize("history", [0, 20, 200])
def test_after_one_clean_idle_pass_the_next_two_firings_skip_and_start_nothing(
    tmp_path: pathlib.Path, history: int
) -> None:
    box = _Sandbox(tmp_path)
    _history(box, history)

    first = box.fire("coder")
    assert first.returncode == 0, _output(first)
    assert _ran_a_pass(first), _output(first)
    assert box.stamp().is_file(), f"the first pass wrote no stamp:\n{_output(first)}"
    logs = _batch_logs(box)
    assert len(logs) == 1, logs

    for firing in ("second", "third"):
        record = tmp_path / f"programs-{firing}.log"
        before = _tree(box.root, box.scratch)
        result = box.fire("coder", record=record)
        assert result.returncode == 0, _output(result)
        assert _skipped_unchanged(box, result), _output(result)
        assert _tree(box.root, box.scratch) == before, f"the {firing} firing created or changed a file"
        recorded = record.read_text(encoding="utf-8").splitlines() if record.exists() else []
        assert [entry for entry in recorded if not entry.startswith("- ")] == [], "a batch ran a program"
        registry = str(box.root / "projects.cfg")
        last_registry = max(i for i, entry in enumerate(recorded) if registry in entry)
        assert recorded[last_registry + 1 :] == [], f"programs after the registry read: {recorded}"
    assert _batch_logs(box) == logs, "a skipping firing wrote a batch log"


def test_a_change_made_during_a_pass_and_one_in_its_start_second_are_seen_next(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    _history(box, 3)
    queue = box.queues / "writer_backlog.md"
    agents = box.root / "logs" / "agents"

    # A writer-queue line appended while the coder pass runs: the coder pass
    # stays clean and stamps, and the change is newer than the stamp.
    process = subprocess.Popen(
        box.firing_args("coder"), cwd=box.cwd(), env=box.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    deadline = time.monotonic() + _WAKE_TIMEOUT_S
    while not (agents.is_dir() and list(agents.glob("coder-batch-*.log"))):
        assert process.poll() is None, "the firing ended before its batch log appeared"
        assert time.monotonic() < deadline
        time.sleep(0.01)
    box.append_queue_line("writer", "- [ ] WRITER-20260101-002-added-mid-pass — new work")
    changed_while_running = process.poll() is None
    stdout, stderr = process.communicate(timeout=_WAKE_TIMEOUT_S)
    assert process.returncode == 0, stdout + stderr
    assert changed_while_running, "the pass ended before the change; the case did not run"
    assert box.stamp().is_file(), f"the pass wrote no stamp:\n{stdout}{stderr}"

    during = box.fire("coder")
    assert _ran_a_pass(during), _output(during)
    assert box.stamp().is_file(), _output(during)

    # A change at the first nanosecond of the pass's start second.
    start_ns = (box.stamp().stat().st_mtime_ns // 1_000_000_000 + 1) * 1_000_000_000
    os.utime(queue, ns=(start_ns, start_ns))
    same_second = box.fire("coder")
    assert _ran_a_pass(same_second), _output(same_second)

    settled = box.fire("coder")
    assert _skipped_unchanged(box, settled), _output(settled)


def test_past_its_expiry_the_stamp_starts_a_full_pass(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    _settle(box)
    assert _ran_a_pass(box.fire("coder"))
    stamp = box.stamp()
    lines = stamp.read_text(encoding="utf-8").splitlines()
    mtime = stamp.stat().st_mtime_ns
    stamp.write_text("\n".join([str(int(time.time()) - 1), *lines[1:]]) + "\n", encoding="utf-8")
    os.utime(stamp, ns=(mtime, mtime))

    expired = box.fire("coder")
    assert _ran_a_pass(expired), _output(expired)
    assert int(stamp.read_text(encoding="utf-8").splitlines()[0]) > time.time(), "the full pass wrote no new stamp"
    assert _skipped_unchanged(box, box.fire("coder"))


@pytest.mark.parametrize(
    "state, prefix, recheck_line",
    [
        ("WAITING", "", "idle pass: no dispatchable task; the WAITING/BLOCKED re-checks"),
        ("BLOCKED", "\u00a0", "re-checking BLOCKED tasks for cleared blockers"),
    ],
    ids=["waiting", "blocked-after-a-no-break-space"],
)
def test_a_role_whose_queue_holds_an_open_entry_never_skips(
    tmp_path: pathlib.Path, state: str, prefix: str, recheck_line: str
) -> None:
    box = _Sandbox(tmp_path)
    box.add_task("CODER-20260101-001-done", state="DONE")
    box.add_task("CODER-20260101-003-open", state=state, prerequisites="CODER-20260101-099-never-done")
    queue = box.queues / "coder_backlog.md"
    text = queue.read_text(encoding="utf-8")
    open_line = next(line for line in text.splitlines() if "CODER-20260101-003-open" in line)
    queue.write_text(text.replace(open_line, prefix + open_line), encoding="utf-8")
    _settle(box)

    for _ in range(3):
        result = box.fire("coder")
        out = _output(result)
        assert result.returncode == 0, out
        assert _ran_a_pass(result), out
        assert recheck_line in out, out
        assert not box.stamp().exists(), out



def test_a_blank_dev_tree_is_refused_and_the_global_dev_tree_is_named_as_not_used(tmp_path: pathlib.Path) -> None:
    """A release project whose dev_tree_path is blank is skipped, and the log
    says the global dev tree (another repository) is not used for it."""
    box = _Sandbox(tmp_path)
    other_repository = box.scratch / "devtrees" / "another-project"
    other_repository.mkdir(parents=True)
    box.write_project_cfg(extra="dev_tree_path =\n")
    cfg = box.project / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("workflow_type = document", "workflow_type = release"))
    box.add_task("CODER-20260101-001-waiting-on-the-tree", state="BACKLOG")

    result = box.fire("coder", PGAI_DEV_TREE_PATH=str(other_repository))

    out = _output(result)
    assert result.returncode == 0, out
    assert f"project {_PROJECT}: dev tree '' missing — skipping this project" in out, out
    assert (
        f"project {_PROJECT}: its dev_tree_path is blank; the global dev tree {other_repository} is not used for it"
    ) in out, out
    assert out.count("the global dev tree") == 1, out
    status = box.tasks / "CODER-20260101-001-waiting-on-the-tree" / "status.md"
    assert "## State\nBACKLOG\n" in status.read_text(encoding="utf-8"), out


def test_a_project_whose_dev_tree_is_missing_is_refused_once_and_then_skipped(tmp_path: pathlib.Path) -> None:
    """A release project whose dev tree is gone: every pass refuses on both
    channels, the operator inbox gains one entry across firings and roles,
    and the stamp is written though the queue holds a BACKLOG task, so the
    firing after a pass that changed nothing skips the project -- until the
    dev tree is put back, when the next firing runs a full pass."""
    box = _Sandbox(tmp_path)
    # Under the sandbox's temp root, which _settle dates back with the rest.
    (box.scratch / "devtrees").mkdir()
    missing = box.scratch / "devtrees" / "checkout"
    box.write_project_cfg(extra=f"dev_tree_path = {missing}\n")
    cfg = box.project / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("workflow_type = document", "workflow_type = release"))
    box.add_task("CODER-20260101-001-waiting-on-the-tree", state="BACKLOG")
    inbox = box.project / "operator-inbox.md"
    _settle(box)

    first = box.fire("coder")
    out = _output(first)
    assert first.returncode == 0, out
    assert _ran_a_pass(first), out
    assert f"project {_PROJECT}: dev tree '{missing}' missing — skipping this project" in out, out
    assert "error:   wake.dev_tree_missing" in out, out
    remedy = next(line for line in out.splitlines() if line.startswith("remedy:"))
    assert str(missing) in remedy and str(cfg) in remedy, remedy
    assert f"project {_PROJECT}: operator inbox entry INBOX-0001 is open for the missing dev tree" in out, out
    assert box.stamp().is_file(), f"a pass skipped for its missing dev tree wrote no stamp:\n{out}"
    assert "clean idle pass -- the dev tree is missing" in out, out
    status = box.tasks / "CODER-20260101-001-waiting-on-the-tree" / "status.md"
    assert "## State\nBACKLOG\n" in status.read_text(encoding="utf-8"), out

    # Time passes. Another role's first pass refuses the same way, adds no
    # second entry and changes no file of the project outside its lock folder
    # (the inbox writers' lock lives there; it is not an input).
    def project_files() -> dict[str, tuple[int, int]]:
        locks = str(box.project / "locks")
        return {path: info for path, info in _tree(box.project).items() if not path.startswith(locks)}

    _settle(box)
    before = project_files()
    writer = box.fire("writer")
    out = _output(writer)
    assert writer.returncode == 0, out
    assert _ran_a_pass(writer), out
    assert "error:   wake.dev_tree_missing" in out, out
    assert f"project {_PROJECT}: operator inbox entry INBOX-0001 is open for the missing dev tree" in out, out
    assert project_files() == before, "a repeated refusal changed a file under the project"
    assert inbox.read_text(encoding="utf-8").count("INBOX-") == 1, inbox.read_text(encoding="utf-8")

    # Nothing has changed since either role's pass: both now skip the project.
    for agent in ("coder", "writer"):
        result = box.fire(agent)
        assert result.returncode == 0, _output(result)
        assert _skipped_unchanged(box, result, agent), _output(result)

    # The dev tree is put back: the next firing runs the project.
    missing.mkdir()
    restored = box.fire("coder")
    out = _output(restored)
    assert restored.returncode == 0, out
    assert _ran_a_pass(restored), out
    assert f"dev tree '{missing}' missing" not in out, out


def test_with_idle_full_pass_minutes_zero_every_firing_starts_every_batch(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    _settle(box)
    first = box.fire("coder")
    assert _ran_a_pass(first) and box.stamp().is_file(), _output(first)

    # The setting changed after a stamp was written: kanban.cfg is newer than
    # the stamp, so the next batch runs, reads 0 and removes it.
    box.write_kanban_cfg(minutes=0)
    for _ in range(2):
        result = box.fire("coder")
        assert result.returncode == 0, _output(result)
        assert _ran_a_pass(result), _output(result)
        assert "idle stamp" not in _output(result), _output(result)
    assert not list((box.root / "locks").glob("wake-idle-*")), "a stamp exists with idle_full_pass_minutes = 0"
    assert not list((box.root / "locks").glob("wake-halt-*")), "a marker exists with idle_full_pass_minutes = 0"


def _git(*args: str, cwd: pathlib.Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=60,
        env={**build_scrubbed_env(home_dir=cwd.parent / "git-home"), "GIT_CONFIG_NOSYSTEM": "1"},
    )


def _input_fixture(tmp_path: pathlib.Path, present: tuple[str, ...] = ()) -> pathlib.Path:
    """A project with every kind of input, terminal items mixed with open ones,
    and a git dev tree; *present* names further files, relative to the kanban
    root, that exist before the stamp is written."""
    root = _stage_root(tmp_path)
    proj = root / "projects" / _PROJECT
    dev = tmp_path / "dev"
    dev.mkdir()
    _git("init", "-q", "-b", "main", cwd=dev)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=dev)
    (proj / "project.cfg").write_text(f"[project]\nworkflow_type = release\ndev_tree_path = {dev}\n", encoding="utf-8")
    for folder in ("requirements", "bugs", "priority"):
        (proj / folder).mkdir()
    for name, status in (("v1.0.0-shipped.md", "done"), ("v1.1.0-shipped.md", "done"), ("v1.2.0-next.md", "open")):
        (proj / "requirements" / name).write_text(f"# R\n\n## Status\n{status}\n", encoding="utf-8")
    for name, status in (("BUG-0001-fixed.md", "done"), ("BUG-0002-open.md", "open")):
        (proj / "bugs" / name).write_text(f"# Bug\n\n**Severity:** low\n\n## Status\n{status}\n", encoding="utf-8")
    (proj / "priority" / "P-0001.md").write_text("# P\n\n## Status\ndone\n", encoding="utf-8")
    for task, state in (("CODER-20260101-001-done", "DONE"), ("WRITER-20260101-002-pending", "BACKLOG")):
        (proj / "tasks" / task).mkdir()
        (proj / "tasks" / task / "status.md").write_text(
            f"# Status\n\n## Task\n{task}\n\n## State\n{state}\n\n## Summary\nnone\n\n## Blockers\nnone\n\n"
            "## Needs Human\nno\n",
            encoding="utf-8",
        )
    (proj / "tasks" / "queues" / "writer_backlog.md").write_text(
        "# writer backlog\n\n- [ ] WRITER-20260101-002-pending — open work\n", encoding="utf-8"
    )
    (proj / "release-state.md").write_text("## Active RC\nnone\n", encoding="utf-8")
    (proj / "operator-inbox.md").write_text("# Operator inbox\n\n## INBOX-0001\nquestion\n", encoding="utf-8")
    (root / "kanban.cfg").write_text("[wake]\nidle_full_pass_minutes = 10\n", encoding="utf-8")
    (root / "VERSION").write_text("v1.1.0\n", encoding="utf-8")
    (root / "provider-pause").mkdir()
    (root / "provider-pause" / "claude.pause").write_text("provider=claude\n", encoding="utf-8")
    (root / "workflows" / "report").mkdir(parents=True)
    (root / "workflows" / "report" / "workflow.cfg").write_text("[workflow]\n", encoding="utf-8")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "BUG-0003-old.md").write_text("# Bug\n\n## Status\nopen\n", encoding="utf-8")
    for name in present:
        (root / name).write_text("fixture\n", encoding="utf-8")
    back = time.time() - 60
    for path in [*tmp_path.rglob("*"), tmp_path]:
        os.utime(path, (back, back), follow_symlinks=False)
    return root


def _rewrite(path: pathlib.Path, old: str, new: str) -> None:
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def _rewrite_status(root: pathlib.Path) -> None:
    from pgai_agent_kanban.task_status import write_task_status

    status = root / "projects" / _PROJECT / "tasks" / "WRITER-20260101-002-pending" / "status.md"
    write_task_status(status, state="BACKLOG", summary="Requeued by the operator.")


_P = f"projects/{_PROJECT}"
_INPUT_CHANGES = {
    "new-requirements-document": lambda r: (r / _P / "requirements" / "v1.3.0-new.md").write_text("# R\n"),
    "requirements-document-edited": lambda r: _rewrite(r / _P / "requirements" / "v1.2.0-next.md", "open", "running"),
    "requirements-document-removed": lambda r: (r / _P / "requirements" / "v1.0.0-shipped.md").unlink(),
    "bug-moved-in-with-an-old-time": lambda r: (r.parent / "elsewhere" / "BUG-0003-old.md").rename(
        r / _P / "bugs" / "BUG-0003-old.md"
    ),
    "new-priority-entry": lambda r: (r / _P / "priority" / "P-0002.md").write_text("# P\n"),
    "queue-line-added": lambda r: _rewrite(
        r / _P / "tasks" / "queues" / "coder_backlog.md", "-done\n", "-done\n- [ ] CODER-20260101-003-new\n"
    ),
    "queue-marker-changed": lambda r: _rewrite(r / _P / "tasks" / "queues" / "writer_backlog.md", "[ ]", "[W]"),
    "status-rewritten-through-task-status": _rewrite_status,
    "project-halt-after-created": lambda r: (r / _P / "HALT-AFTER").write_text("rc-close\n"),
    "project-defer-low-bugs-created": lambda r: (r / _P / "DEFER-LOW-BUGS").write_text("v9.9.9\n"),
    "install-halt-after-created": lambda r: (r / "HALT-AFTER").write_text("rc-close\n"),
    "install-defer-low-bugs-created": lambda r: (r / "DEFER-LOW-BUGS").write_text("v9.9.9\n"),
    "release-state-edited": lambda r: _rewrite(r / _P / "release-state.md", "none", "v1.2.0"),
    "project-cfg-edited": lambda r: _rewrite(r / _P / "project.cfg", "release", "release\n# edited"),
    "kanban-cfg-edited": lambda r: _rewrite(r / "kanban.cfg", "= 10", "= 0"),
    "projects-cfg-edited": lambda r: _rewrite(r / "projects.cfg", "enabled=true", "enabled=false"),
    "operator-inbox-answer-written": lambda r: _rewrite(r / _P / "operator-inbox.md", "question\n", "question\nyes\n"),
    "version-changed": lambda r: (r / "VERSION").write_text("v1.2.0\n"),
    "dev-tree-tag-created": lambda r: _git("tag", "v1.2.0", cwd=r.parent / "dev"),
    "provider-pause-removed": lambda r: (r / "provider-pause" / "claude.pause").unlink(),
    "workflow-file-added": lambda r: (r / "workflows" / "report" / "steps.md").write_text("# steps\n"),
}
# The removal cases: the file exists when the stamp is written, then goes.
_REMOVED_INPUTS = {
    "project-halt-removed": f"{_P}/HALT",
    "project-halt-after-removed": f"{_P}/HALT-AFTER",
    "project-defer-low-bugs-removed": f"{_P}/DEFER-LOW-BUGS",
    "install-halt-after-removed": "HALT-AFTER",
    "install-defer-low-bugs-removed": "DEFER-LOW-BUGS",
}
for _case, _name in _REMOVED_INPUTS.items():
    _INPUT_CHANGES[_case] = lambda r, name=_name: (r / name).unlink()


def _stamp_then_check(tmp_path: pathlib.Path, root: pathlib.Path, *, write: bool) -> str:
    """With *write*, resolve the input set and write the stamp as the batch
    does (started thirty seconds ago); then run the firing's pre-check."""
    stamp = root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp"
    body = "IDLE_FULL_PASS_MINUTES=10\n"
    if write:
        start = int(time.time()) - 30
        body += (
            f"wake_idle_stamp_resolve_inputs {_PROJECT}\n"
            f"wake_idle_stamp_write {str(stamp)!r} {start} {start + 600}\n"
        )
    body += f"if wake_batch_precheck_idle_skip {str(root)!r} coder {_PROJECT}; then echo SKIP=yes; else echo SKIP=no; fi\n"
    result = _run_stage(tmp_path, root, body)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.mark.parametrize("change", sorted(_INPUT_CHANGES))
def test_each_input_change_after_the_stamp_starts_a_full_pass(tmp_path: pathlib.Path, change: str) -> None:
    present = (_REMOVED_INPUTS[change],) if change in _REMOVED_INPUTS else ()
    root = _input_fixture(tmp_path, present)
    assert "SKIP=yes" in _stamp_then_check(tmp_path, root, write=True), "the unchanged fixture must skip"
    stamp = (root / "locks" / f"wake-idle-coder-{_PROJECT}.stamp").read_text(encoding="utf-8").splitlines()
    for name in present:
        assert str(root / name) in stamp, f"{name} is not in the stamp's input set"
    # Reading inputs changes nothing.
    for path in (root / _P / "requirements").glob("*.md"):
        path.read_text(encoding="utf-8")
    assert "SKIP=yes" in _stamp_then_check(tmp_path, root, write=False), "a read defeated the skip"

    _INPUT_CHANGES[change](root)

    assert "SKIP=no" in _stamp_then_check(tmp_path, root, write=False), f"{change} did not start a full pass"
