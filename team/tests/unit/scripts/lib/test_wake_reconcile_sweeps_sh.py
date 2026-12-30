"""Tests of ``scripts/lib/wake_reconcile_sweeps.sh``: how a wake brings what an earlier wake left into line.

The wake's own libraries are loaded, one project is set up the way a chain
sets it up, and the three sweeps run in the chain's order over real git
worktrees.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import shlex
import shutil
import sys

import pytest

from pgai_agent_kanban.overwatch.block_gate import UNTRACKED_FILE_LIMIT
from pgai_agent_kanban.overwatch.block_record import BlockRecord, load_block_record, write_block_record
from tests.fixtures.plan_lane import TEAM, VERSION, release_plan, work
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import BRANCH, ThrowawayRepo
from tests.unit.shell_harness import run_bash

PROJECT = "project-a"
FIRST = "CODER-20260115-001-first"
SECOND = "CODER-20260115-002-second"
THIRD = "CODER-20260115-003-third"
FOURTH = "CODER-20260115-004-fourth"

# The project set-up of a chain, then one pass of the sweeps in the chain's order.
_PASS = """\
set -euo pipefail
AGENT=coder SLEEP=0 TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" SCRIPT_DIR="$PWD/scripts/wake"
for lib in active_provider provider_claude wake_common worktree wake_bracket wake_driver; do
  source "scripts/lib/$lib.sh"
done
pp_load_config "$PGAI_PROJECT_NAME"
sweep() { reconcile_stale_active; reconcile_terminal_worktrees; reconcile_terminal_liveness_records; }
"""


def _branch(task_id: str) -> str:
    return f"ai_feature/{task_id}"


class Lane:
    """One project's CODER queue, its task folders, its dev tree and its task worktrees."""

    def __init__(self, root: pathlib.Path, repo: ThrowawayRepo, shims: RecordingShims, tmp_path: pathlib.Path) -> None:
        self.root = root
        self.repo = repo
        self.shims = shims
        self.tmp_path = tmp_path
        self.tasks = root / "projects" / PROJECT / "tasks"
        self.queue = self.tasks / "queues" / "coder_backlog.md"
        (root / "projects" / PROJECT / "project.cfg").write_text(
            f"[project]\nproject_name = {PROJECT}\ndev_tree_path = {repo.tree}\n"
            "workflow_type = release\nbranch_prefix = ai_\n",
            encoding="utf-8",
        )
        (root / "kanban.cfg").write_text("[wake]\nzero_progress_cap = 3\n", encoding="utf-8")

    def add(
        self, task_id: str, state: str, marker: str, *, pid: int | None = None, more: str = "", readme: bool = False
    ) -> pathlib.Path:
        """Queue a task in *state* under *marker*, its dispatch recorded as *pid*; its status.md."""
        task = self.tasks / task_id
        task.mkdir()
        status = task / "status.md"
        status.write_text(
            f"# Status\n\n## Task\n{task_id}\n\n## State\n{state}\n\n## Summary\nHalf done.\n\n"
            f"## Blockers\nnone\n\n## Needs Human\nno\n{more}",
            encoding="utf-8",
        )
        if readme:
            (task / "README.md").write_text(
                f"# {task_id}\n\n## Role\nCODER\n\n## Source Branch\n{BRANCH}\n", encoding="utf-8"
            )
        with self.queue.open("a", encoding="utf-8") as queue:
            queue.write(f"- [{marker}] {task_id} \u2014 a step\n")
        if pid is not None:
            self.record_dispatch(task_id, f"pid={pid}\n")
        return status

    def record_dispatch(self, task_id: str, fields: str) -> None:
        """Write the task's dispatch record: who holds it, and *fields*."""
        record = self.root / "locks" / "task-liveness" / f"{task_id}.record"
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(f"holder=wake\nop=dispatch\ntask={task_id}\n{fields}", encoding="utf-8")

    def worktree(self, task_id: str) -> pathlib.Path:
        return self.tmp_path / "worktrees" / PROJECT / task_id

    def start_work(self, task_id: str, *, commit: bool = False) -> str:
        """Give the task its worktree on its feature branch, with a commit of its own if asked; the branch's tip."""
        path = self.worktree(task_id)
        self.repo.git("worktree", "add", "-q", "-b", _branch(task_id), str(path), BRANCH)
        if commit:
            (path / f"{task_id}.txt").write_text("work\n", encoding="utf-8")
            self.repo.git("-C", str(path), "add", ".")
            self.repo.git("-C", str(path), "commit", "-q", "-m", "work")
        return self.repo.git("rev-parse", _branch(task_id))

    def run(self, script: str = "sweep") -> str:
        """Run *script* as the wake would, and return its standard output; a wake that stops fails the test."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "PGAI_PROJECT_NAME": PROJECT,
                "PGAI_WORKTREE_BASE": str(self.tmp_path / "worktrees"),
            },
        )
        result = run_bash(self.tmp_path, _PASS + script, base_env=env)
        assert result.returncode == 0, result.stderr
        return result.stdout

    @property
    def log(self) -> list[str]:
        """Every line of the batch logs the passes wrote."""
        logs = sorted((self.root / "logs" / "agents").glob("coder-batch-*.log"))
        return [line for log in logs for line in log.read_text(encoding="utf-8").splitlines()]

    def section(self, task_id: str, name: str) -> str:
        """The body of a section of the task's status.md; empty when it has none."""
        text = (self.tasks / task_id / "status.md").read_text(encoding="utf-8")
        return text.partition(f"## {name}\n")[2].partition("\n## ")[0].strip()

    def seen(self) -> dict[str, tuple[str, str]]:
        """What the queue and status.md say of each task: (marker, state)."""
        lines = [line for line in self.queue.read_text(encoding="utf-8").splitlines() if line.startswith("- [")]
        return {line.split()[-4]: (line[3], self.section(line.split()[-4], "State")) for line in lines}

    def branches(self) -> set[str]:
        return set(self.repo.git("branch", "--format=%(refname:short)").splitlines())

    def registered_worktrees(self) -> str:
        return self.repo.git("worktree", "list", "--porcelain")


@pytest.fixture
def lane(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
    tmp_path: pathlib.Path,
) -> Lane:
    return Lane(two_project_root, throwaway_repo, recording_shims, tmp_path)


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize(
    "cases",
    [
        [("DONE", "B", "x"), ("DONE", " ", "x"), ("WONT-DO", "B", "x")],
        [("BLOCKED", "A", "B"), ("WAITING", "A", "W")],
    ],
    ids=["a-finished-task", "an-active-marker-on-a-held-task"],
)
def test_a_marker_that_disagrees_with_the_state_is_corrected_from_it(lane: Lane, cases: list[tuple[str, str, str]]):
    """Each case is the state, the marker the last wake left, and the marker the state renders as."""
    expected = {}
    for number, (state, before, after) in enumerate(cases, start=11):
        task_id = f"CODER-20260115-{number:03d}-step"
        lane.add(task_id, state, before)
        expected[task_id] = (after, state)

    lane.run()

    assert lane.seen() == expected


@pytest.mark.rule("TASK-05")
def test_a_finished_task_gets_its_marker_while_its_agent_is_still_exiting(lane: Lane, process_holder: ProcessHolder):
    lane.add(FIRST, "DONE", "A", pid=process_holder.start().pid)
    lane.run()
    assert lane.seen() == {FIRST: ("x", "DONE")}


@pytest.mark.rule("TASK-10")
@pytest.mark.parametrize("dispatch", ["its-process-is-gone", "never-recorded", "its-pid-is-another-process-now"])
def test_a_working_task_with_no_live_dispatch_returns_to_backlog_without_its_worktree(
    lane: Lane, process_holder: ProcessHolder, dispatch: str
):
    lane.add(FIRST, "WORKING", "A")
    if dispatch == "its-process-is-gone":
        lane.record_dispatch(FIRST, f"pid={process_holder.dead_pid()}\n")
    elif dispatch == "its-pid-is-another-process-now":
        lane.record_dispatch(FIRST, f"pid={process_holder.start().pid}\npid_start=1\n")
    # The branch holds a commit, and ai_main holds it too.
    lane.start_work(FIRST, commit=True)
    lane.repo.git("merge", "-q", "--no-ff", "-m", "merge", _branch(FIRST))

    lane.run()

    assert lane.seen() == {FIRST: (" ", "BACKLOG")}
    assert not lane.worktree(FIRST).exists()
    assert FIRST not in lane.registered_worktrees()
    assert lane.branches() == {BRANCH}


@pytest.mark.rule("TASK-10")
def test_a_task_whose_agent_is_running_keeps_its_state_and_worktree(lane: Lane, process_holder: ProcessHolder):
    status = lane.add(FIRST, "WORKING", "A", pid=process_holder.start().pid)
    lane.start_work(FIRST)
    before = status.read_bytes()

    lane.run()

    assert lane.seen() == {FIRST: ("A", "WORKING")}
    assert status.read_bytes() == before
    assert lane.worktree(FIRST).is_dir()
    assert _branch(FIRST) in lane.branches()


@pytest.mark.rule("TASK-10")
def test_a_branch_with_commits_of_its_own_is_kept_for_the_next_dispatch(lane: Lane, process_holder: ProcessHolder):
    lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())
    tip = lane.start_work(FIRST, commit=True)

    lane.run()

    assert lane.seen() == {FIRST: (" ", "BACKLOG")}
    assert not lane.worktree(FIRST).exists()
    assert lane.repo.git("rev-parse", _branch(FIRST)) == tip
    assert lane.section(FIRST, "Resume Mode") == "branch"


@pytest.mark.rule("TASK-10")
@pytest.mark.parametrize(
    ("command", "word"),
    [("python3", "unmerged_branch_commits"), ("git", "rev-list")],
    ids=["the-check-itself-fails", "git-cannot-count"],
)
def test_a_branch_whose_commits_cannot_be_counted_is_kept_and_named(
    lane: Lane, process_holder: ProcessHolder, command: str, word: str
):
    real = sys.executable if command == "python3" else real_command(command)
    lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())
    tip = lane.start_work(FIRST)
    shim = lane.shims.add(
        command, body=f'case " $* " in *" {word} "*) echo broken >&2; exit 3 ;; esac\nexec {shlex.quote(real)} "$@"'
    )

    lane.run("reconcile_stale_active")

    assert any(word in call for call in shim.calls)
    assert lane.seen() == {FIRST: (" ", "BACKLOG")}
    assert not lane.worktree(FIRST).exists()
    assert lane.repo.git("rev-parse", _branch(FIRST)) == tip
    assert any(_branch(FIRST) in line and tip[:7] in line for line in lane.log)


@pytest.mark.rule("TASK-10")
@pytest.mark.parametrize("state", ["DONE", "WONT-DO"])
def test_a_task_its_agent_finished_keeps_that_state_when_its_wake_died(
    lane: Lane, process_holder: ProcessHolder, state: str
):
    lane.add(FIRST, state, "A", pid=process_holder.dead_pid(), readme=True)
    lane.start_work(FIRST, commit=True)
    lane.repo.git("merge", "-q", "--no-ff", "-m", "merge", _branch(FIRST))

    lane.run()

    assert lane.seen() == {FIRST: ("x", state)}


@pytest.mark.rule("BLOCK-01", "TASK-10")
def test_no_sweep_clears_a_block_the_agent_left(lane: Lane, process_holder: ProcessHolder):
    # The last one has used up its resets: a block is not counted as one more.
    counted = "\n## Zero Progress\nreason_code: stale_active_orphan\ncount: 2\nlimit: 3\ndetail: none\n"
    blocked = {
        FIRST: lane.add(FIRST, "BLOCKED", "A", pid=process_holder.dead_pid()),
        SECOND: lane.add(SECOND, "BLOCKED", "A"),
        THIRD: lane.add(THIRD, "BLOCKED", "A", pid=process_holder.dead_pid(), more=counted),
        FOURTH: lane.add(FOURTH, "BLOCKED", "B", pid=process_holder.dead_pid()),
    }
    for status in blocked.values():
        write_block_record(status, "agent_unclassified", "CODER", now="2026-01-15T10:00:00+00:00")
    before = {task_id: status.read_text(encoding="utf-8") for task_id, status in blocked.items()}

    lane.run("sweep; sweep")

    assert lane.seen() == dict.fromkeys(blocked, ("B", "BLOCKED"))
    assert {task_id: status.read_text(encoding="utf-8") for task_id, status in blocked.items()} == before


@pytest.mark.rule("BLOCK-01")
def test_a_block_the_agent_wrote_with_a_remark_is_not_reset(lane: Lane, process_holder: ProcessHolder):
    lane.add(FIRST, "BLOCKED: waiting for a key", "A", pid=process_holder.dead_pid())
    plain = lane.add(SECOND, "BLOCKED", "B")
    before = plain.read_bytes()

    lane.run()
    lane.run()

    assert lane.seen() == {FIRST: ("B", "BLOCKED"), SECOND: ("B", "BLOCKED")}
    assert [line for line in lane.log if FIRST in line and "BLOCKED: waiting for a key" in line]
    assert plain.read_bytes() == before


def _only_record(status: pathlib.Path) -> BlockRecord:
    """The Block Record of *status*, which must hold exactly one."""
    assert status.read_text(encoding="utf-8").count("## Block Record") == 1
    record = load_block_record(status)
    assert record is not None
    return record


@pytest.mark.rule("BLOCK-02")
def test_an_orphan_blocked_at_the_zero_progress_ceiling_gets_a_block_record(lane: Lane, process_holder: ProcessHolder):
    counted = "\n## Zero Progress\nreason_code: stale_active_orphan\ncount: 2\nlimit: 3\ndetail: none\n"
    status = lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid(), more=counted, readme=True)

    lane.run()

    assert lane.seen() == {FIRST: ("B", "BLOCKED")}
    record = _only_record(status)
    assert (record.reason_code, record.owner_role) == ("zero_progress", "CODER")


@pytest.mark.rule("BLOCK-02", "DISP-09")
def test_an_unmerged_done_no_wake_finalized_is_blocked_with_a_block_record(lane: Lane, process_holder: ProcessHolder):
    status = lane.add(FIRST, "DONE", "A", pid=process_holder.dead_pid(), readme=True)
    lane.start_work(FIRST, commit=True)

    lane.run()

    assert lane.seen() == {FIRST: ("B", "BLOCKED")}
    record = _only_record(status)
    assert (record.reason_code, record.owner_role) == ("gate_merge_not_found", "CODER")


@pytest.mark.rule("BLOCK-03")
def test_the_sweeps_keep_a_block_record_on_a_requeue_and_drop_it_on_a_finished_task(
    lane: Lane, process_holder: ProcessHolder
):
    status = {
        "WORKING": lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid()),
        "DONE": lane.add(SECOND, "DONE", "B"),
        "WONT-DO": lane.add(THIRD, "WONT-DO", "B"),
    }
    for path in status.values():
        write_block_record(path, "per_task_timeout", "CODER", now="2026-01-15T10:00:00+00:00")
    record = load_block_record(status["WORKING"])

    lane.run()

    assert lane.seen() == {FIRST: (" ", "BACKLOG"), SECOND: ("x", "DONE"), THIRD: ("x", "WONT-DO")}
    assert load_block_record(status["WORKING"]) == record
    assert (load_block_record(status["DONE"]), load_block_record(status["WONT-DO"])) == (None, None)


@pytest.mark.rule("GIT-05")
def test_a_dev_tree_that_cannot_list_its_worktrees_is_one_warning_and_the_wake_goes_on(lane: Lane):
    lane.add(FIRST, "DONE", "A")
    lane.add(SECOND, "BACKLOG", " ")
    lane.start_work(FIRST)
    (lane.repo.tree / ".git" / "config").write_text("[core\n", encoding="utf-8")

    next_task = lane.run("sweep; get_first_pending_task")

    assert next_task.split() == [SECOND]
    warnings = [line for line in lane.log if "WARNING" in line]
    assert len(warnings) == 1, warnings
    assert str(lane.repo.tree) in warnings[0]
    assert lane.worktree(FIRST).is_dir()


# --- uncommitted changes in the worktree of a finished task ---

# DONE counts as finished by its own wake, so the completion gate has had its say.
_FINALIZED = f'task_finalize_record_write "$TASKS_ROOT/{FIRST}" DONE\n'


@pytest.mark.rule("DISP-20")
@pytest.mark.parametrize("state", ["DONE", "WONT-DO"])
def test_a_finished_tasks_uncommitted_changes_are_saved_before_its_worktree_goes(
    lane: Lane, process_holder: ProcessHolder, state: str
):
    lane.add(FIRST, state, "A", pid=process_holder.dead_pid(), readme=True)
    lane.start_work(FIRST)
    (lane.worktree(FIRST) / "base.txt").write_text("edited\n", encoding="utf-8")
    (lane.worktree(FIRST) / "new.txt").write_text("new\n", encoding="utf-8")

    lane.run((_FINALIZED if state == "DONE" else "") + "sweep")

    assert not lane.worktree(FIRST).exists()
    [patch] = (lane.tasks / FIRST / "artifacts/block-evidence").glob("*.patch")
    lane.repo.git("apply", str(patch))
    assert (lane.repo.tree / "base.txt").read_text(encoding="utf-8") == "edited\n"
    assert (lane.repo.tree / "new.txt").read_text(encoding="utf-8") == "new\n"


@pytest.mark.rule("DISP-20")
def test_a_finished_tasks_worktree_is_kept_when_its_changes_cannot_be_saved(lane: Lane, process_holder: ProcessHolder):
    lane.add(FIRST, "WONT-DO", "A", pid=process_holder.dead_pid())
    lane.start_work(FIRST)
    (lane.worktree(FIRST) / "base.txt").write_text("edited\n", encoding="utf-8")
    with (lane.worktree(FIRST) / "big.bin").open("wb") as big:
        big.truncate(UNTRACKED_FILE_LIMIT + 1)

    lane.run()

    assert (lane.worktree(FIRST) / "base.txt").read_text(encoding="utf-8") == "edited\n"
    assert (lane.worktree(FIRST) / "big.bin").is_file()
    assert str(lane.worktree(FIRST)) in lane.registered_worktrees()
    assert [line for line in lane.log if "WARNING" in line and str(lane.worktree(FIRST)) in line]


@pytest.mark.rule("GIT-08")
@pytest.mark.parametrize("locked", [False, True], ids=["half-removed", "half-removed-and-locked"])
def test_a_closed_tasks_half_removed_worktree_gives_up_its_branch_and_keeps_its_files(
    lane: Lane, process_holder: ProcessHolder, locked: bool
):
    lane.add(FIRST, "DONE", "x", pid=process_holder.dead_pid(), readme=True)
    lane.start_work(FIRST)
    worktree = lane.worktree(FIRST)
    (worktree / "left.txt").write_text("left\n", encoding="utf-8")
    if locked:
        lane.repo.git("worktree", "lock", str(worktree))
    # A removal stopped after git deleted the folder's .git file.
    (worktree / ".git").unlink()

    lane.run(_FINALIZED + "sweep; sweep")

    assert (worktree / "left.txt").read_text(encoding="utf-8") == "left\n"
    assert (str(worktree) in lane.registered_worktrees()) == locked
    warnings = [line for line in lane.log if "WARNING" in line and str(worktree) in line]
    assert len(warnings) == (2 if locked else 1), warnings
    if not locked:
        lane.repo.git("worktree", "add", "-q", str(lane.tmp_path / "next"), _branch(FIRST))


@pytest.mark.rule("DISP-20", "TASK-10")
@pytest.mark.parametrize("changes", [False, True], ids=["clean-worktree", "uncommitted-changes"])
def test_an_interrupted_tasks_uncommitted_changes_are_saved_before_its_worktree_goes(
    lane: Lane, process_holder: ProcessHolder, changes: bool
):
    lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())
    tip = lane.start_work(FIRST, commit=True)
    worktree = lane.worktree(FIRST)
    left = {"base.txt": b"edited\n", "new file.txt": b"new\n", "picture.bin": bytes(range(256))}
    if changes:
        for name, data in left.items():
            (worktree / name).write_bytes(data)
        lane.repo.git("-C", str(worktree), "add", "picture.bin")

    lane.run()

    assert lane.seen() == {FIRST: (" ", "BACKLOG")}
    assert not worktree.exists()
    assert lane.repo.git("rev-parse", _branch(FIRST)) == tip
    evidence = lane.tasks / FIRST / "artifacts/block-evidence"
    if not changes:
        assert not evidence.exists()
        return
    restored = lane.tmp_path / "restored"
    lane.repo.git("worktree", "add", "-q", "--detach", str(restored), tip)
    lane.repo.git("-C", str(restored), "apply", str(evidence / "dirty.patch"))
    assert {name: (restored / name).read_bytes() for name in left} == left
    assert [line for line in lane.log if "stale-active" in line and "dirty.patch" in line]


@pytest.mark.rule("DISP-20", "TASK-10")
def test_an_interrupted_tasks_worktree_is_kept_when_its_changes_cannot_be_saved(
    lane: Lane, process_holder: ProcessHolder
):
    lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())
    lane.start_work(FIRST, commit=True)
    (lane.worktree(FIRST) / "base.txt").write_text("edited\n", encoding="utf-8")
    with (lane.worktree(FIRST) / "big.bin").open("wb") as big:
        big.truncate(UNTRACKED_FILE_LIMIT + 1)

    lane.run()

    assert lane.seen() == {FIRST: (" ", "BACKLOG")}
    assert (lane.worktree(FIRST) / "base.txt").read_text(encoding="utf-8") == "edited\n"
    assert (lane.worktree(FIRST) / "big.bin").is_file()
    assert [line for line in lane.log if "WARNING" in line and str(lane.worktree(FIRST)) in line]


# --- the dispatch records of finished tasks ---


def _recorded(lane: Lane) -> set[str]:
    """The tasks that have a dispatch record."""
    return {path.stem for path in (lane.root / "locks" / "task-liveness").glob("*.record")}


@pytest.mark.rule("LOCK-09")
@pytest.mark.parametrize("still_there", ["agent", "worktree"])
def test_a_finished_tasks_record_goes_once_its_agent_and_its_worktree_are_gone(
    lane: Lane, process_holder: ProcessHolder, still_there: str
):
    agent = process_holder.start()
    pid = agent.pid if still_there == "agent" else process_holder.dead_pid()
    for task_id, state in ((FIRST, "DONE"), (SECOND, "WONT-DO")):
        lane.add(task_id, state, "x", pid=pid)
        if still_there == "worktree":
            lane.start_work(task_id)

    lane.run("reconcile_terminal_liveness_records")
    assert _recorded(lane) == {FIRST, SECOND}

    process_holder.end(agent)
    if still_there == "worktree":
        for task_id in (FIRST, SECOND):
            lane.repo.git("worktree", "remove", str(lane.worktree(task_id)))
    lane.run("reconcile_terminal_liveness_records")
    assert _recorded(lane) == set()


@pytest.mark.rule("LOCK-09")
def test_the_record_of_an_unfinished_task_is_kept_after_its_agent_ended(lane: Lane, process_holder: ProcessHolder):
    pid = process_holder.dead_pid()
    unfinished = {FIRST: "BACKLOG", SECOND: "WAITING", THIRD: "WORKING", FOURTH: "BLOCKED"}
    for task_id, state in unfinished.items():
        lane.add(task_id, state, " ", pid=pid)

    lane.run("reconcile_terminal_liveness_records")

    assert _recorded(lane) == set(unfinished)


@pytest.mark.rule("LOCK-09")
def test_a_missing_record_keeps_a_finished_tasks_worktree_and_requeues_a_working_task(lane: Lane):
    lane.add(FIRST, "DONE", "x")
    lane.add(SECOND, "WORKING", "A")
    lane.start_work(FIRST)

    lane.run()

    assert lane.worktree(FIRST).is_dir()
    assert lane.seen() == {FIRST: ("x", "DONE"), SECOND: (" ", "BACKLOG")}


# --- a scan that fails ---


@pytest.mark.rule("TASK-09")
def test_a_failing_scan_for_stale_tasks_is_logged_and_the_sweeps_behind_it_still_run(
    lane: Lane, process_holder: ProcessHolder
):
    orphan = lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())
    before = orphan.read_bytes()
    lane.add(SECOND, "WONT-DO", "x", pid=process_holder.dead_pid())
    lane.start_work(SECOND)
    # The queue file is not text, so no scan of it can answer.
    broken = lane.queue.read_bytes() + b"- [ ] \xff\n"
    lane.queue.write_bytes(broken)

    output = lane.run("sweep; echo went-on")

    assert output.splitlines()[-1] == "went-on"
    assert [line for line in lane.log if "WARNING" in line and str(lane.queue) in line]
    assert not lane.worktree(SECOND).exists()
    assert (orphan.read_bytes(), lane.queue.read_bytes()) == (before, broken)


# --- how a requeued task finds its work again ---


@pytest.mark.rule("DISP-04")
@pytest.mark.parametrize("blocked_before", [False, True], ids=["no-block-record", "block-record"])
def test_a_requeued_orphan_is_marked_to_resume_on_its_branch_with_its_commits(
    lane: Lane, process_holder: ProcessHolder, blocked_before: bool
):
    """The mark goes in the Block Record when the task has one, else in a section of its own."""
    status = lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())
    before = None
    if blocked_before:
        before = write_block_record(status, "per_task_timeout", "CODER", now="2026-01-15T10:00:00+00:00")
        assert before.resume == "fresh"
    tip = lane.start_work(FIRST, commit=True)

    lane.run()

    assert lane.seen() == {FIRST: (" ", "BACKLOG")}
    assert lane.repo.git("rev-parse", _branch(FIRST)) == tip
    if before is None:
        assert (load_block_record(status), lane.section(FIRST, "Resume Mode")) == (None, "branch")
    else:
        assert load_block_record(status) == dataclasses.replace(before, resume="branch")


# --- what else an interrupted wake can leave ---


@pytest.mark.rule("DISP-09")
@pytest.mark.parametrize(
    "marker",
    ["A", "x"],
    ids=["active-marker", "done-marker"],
)
def test_an_unmerged_done_no_wake_finalized_is_blocked_and_its_worktree_kept_under_any_marker(
    lane: Lane, process_holder: ProcessHolder, marker: str
):
    lane.add(FIRST, "DONE", marker, pid=process_holder.dead_pid(), readme=True)
    tip = lane.start_work(FIRST, commit=True)

    lane.run("sweep; sweep")

    assert lane.seen() == {FIRST: ("B", "BLOCKED")}
    assert (lane.worktree(FIRST) / f"{FIRST}.txt").is_file()
    assert lane.repo.git("rev-parse", _branch(FIRST)) == tip


@pytest.mark.rule("TASK-10", "DISP-04")
@pytest.mark.parametrize(
    "cause", ["stopped_by=TERM", "boot_id=an-earlier-boot"], ids=["wake-stopped", "host-restarted"]
)
def test_a_task_whose_dispatch_ended_from_outside_resumes_on_its_branch(
    lane: Lane, process_holder: ProcessHolder, cause: str
):
    lane.add(FIRST, "WORKING", "A")
    lane.record_dispatch(FIRST, f"pid={process_holder.dead_pid()}\n{cause}\n")
    tip = lane.start_work(FIRST, commit=True)

    lane.run()

    assert lane.seen() == {FIRST: (" ", "BACKLOG")}
    assert not lane.worktree(FIRST).exists()
    assert lane.repo.git("rev-parse", _branch(FIRST)) == tip
    assert lane.section(FIRST, "Resume Mode") == "branch"


@pytest.mark.rule("TASK-10")
def test_a_task_with_a_live_dispatch_is_not_reset_because_its_record_is_damaged(
    lane: Lane, process_holder: ProcessHolder
):
    process_holder.start(["bash", "-c", "read -r _", FIRST])
    lane.add(FIRST, "WORKING", "A")
    lane.record_dispatch(FIRST, "pid=")
    lane.start_work(FIRST)

    lane.run()

    assert lane.seen() == {FIRST: ("A", "WORKING")}
    assert lane.worktree(FIRST).is_dir()


@pytest.mark.rule("TASK-06")
def test_a_task_left_active_with_no_status_file_is_served_again_with_none_made_for_it(
    lane: Lane, process_holder: ProcessHolder
):
    status = lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())
    status.unlink()

    served = lane.run("sweep >&2\nget_first_pending_task")

    assert served.split() == [FIRST]
    assert not status.exists()


@pytest.mark.rule("TASK-08")
def test_a_malformed_id_on_an_active_line_is_refused_by_line_and_the_next_entry_is_still_reset(
    lane: Lane, process_holder: ProcessHolder
):
    outside = lane.tasks / "../elsewhere"
    outside.mkdir()
    (outside / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    with lane.queue.open("a", encoding="utf-8") as queue:
        queue.write("- [A] ../elsewhere a step\n")
    bad_line = len(lane.queue.read_text(encoding="utf-8").splitlines())
    lane.add(FIRST, "WORKING", "A", pid=process_holder.dead_pid())

    output = lane.run("reconcile_stale_active 2>&1")

    refusals = [line for line in output.splitlines() if f"{lane.queue} line {bad_line} " in line]
    assert refusals and all("../elsewhere" in line for line in refusals), output
    assert lane.queue.read_text(encoding="utf-8").splitlines()[bad_line - 1 :] == [
        "- [A] ../elsewhere a step",
        f"- [ ] {FIRST} \u2014 a step",
    ]


@pytest.mark.rule("TASK-03", "TASK-05")
def test_a_marker_that_cannot_be_corrected_is_reported_and_not_claimed(lane: Lane):
    status = lane.add(FIRST, "WONT-DO", "B")
    before = status.read_bytes()
    lane.shims.add(
        "python3",
        body=f'case " $* " in *" commit_marker "*) exit 1 ;; esac\nexec {shlex.quote(sys.executable)} "$@"',
    )

    output = lane.run("sweep; echo went-on")

    assert output.splitlines()[-1] == "went-on"
    assert (lane.seen(), status.read_bytes()) == ({FIRST: ("B", "WONT-DO")}, before)
    assert [line for line in lane.log if "WARNING" in line and FIRST in line], lane.log


# --- the plan step of a PM task whose wake stopped before it ---

PM_TASK = "PM-20260115-900-plan"
# The PM wake's own queue: the stale-active scan reads only the queue of the agent it runs for.
_PM_QUEUE = 'BACKLOG="$TASKS_ROOT/queues/pm_backlog.md"\n'


def _left_by_a_stopped_pm_wake(
    lane: Lane, plan: dict | None, *, requirement_status: str = "running", inputs: bool = True
) -> pathlib.Path:
    """A PM task its session left DONE under [A], with no finalize record; its folder."""
    shutil.copytree(TEAM / "workflows", lane.root / "workflows", dirs_exist_ok=True)
    requirement = lane.tasks.parent / "requirements" / f"{VERSION}-notes.md"
    requirement.parent.mkdir(exist_ok=True)
    requirement.write_text(
        f"# Notes\n\n## Status\n{requirement_status}\n\n## Target Version\n{VERSION}\n", encoding="utf-8"
    )
    folder = lane.tasks / PM_TASK
    (folder / "artifacts").mkdir(parents=True)
    (folder / "status.md").write_text(
        f"# Status\n\n## Task\n{PM_TASK}\n\n## State\nDONE\n\n## Summary\nPlanned.\n\n## Blockers\nnone\n\n"
        "## Needs Human\nno\n",
        encoding="utf-8",
    )
    named = f"## Inputs\n- {requirement}\n\n" if inputs else ""
    (folder / "README.md").write_text(
        f"# {PM_TASK}\n\n## Role\nPM\n\n{named}## Release Version\n{VERSION}\n", encoding="utf-8"
    )
    if plan is not None:
        (folder / "artifacts" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (lane.tasks / "queues" / "pm_backlog.md").write_text(f"- [A] {PM_TASK} \u2014 plan\n", encoding="utf-8")
    return folder


def _tickets(lane: Lane) -> dict[str, int]:
    """Each task beside the PM task, with the number of queue lines that name it."""
    queues = "".join(path.read_text(encoding="utf-8") for path in (lane.tasks / "queues").glob("*.md"))
    return {
        folder.name: queues.count(folder.name)
        for folder in lane.tasks.iterdir()
        if folder.name not in ("queues", PM_TASK)
    }


@pytest.mark.rule("PM-11")
@pytest.mark.parametrize(
    ("case", "outcome", "tickets"),
    [
        pytest.param("plan-that-becomes-tickets", ("x", "DONE"), 4, id="plan-that-becomes-tickets"),
        pytest.param("refused-plan", ("B", "BLOCKED"), 0, id="refused-plan"),
        pytest.param("no-plan", ("B", "BLOCKED"), 0, id="no-plan"),
        pytest.param("plan-its-session-materialized", ("x", "DONE"), 4, id="plan-its-session-materialized"),
        pytest.param("requirement-closed", ("x", "DONE"), 0, id="requirement-closed"),
        pytest.param("readme-names-no-requirement", ("x", "DONE"), 0, id="readme-names-no-requirement"),
        pytest.param("closed-by-the-operator", ("x", "DONE"), 0, id="closed-by-the-operator"),
    ],
)
def test_a_pm_done_its_wake_did_not_finalize_gets_its_plan_step_once(
    lane: Lane, case: str, outcome: tuple[str, str], tickets: int
):
    plan = release_plan(work(1, "add-login"))
    if case in ("refused-plan", "closed-by-the-operator"):
        plan = release_plan(work(1, "add-login", role="DESIGNER"))
    folder = _left_by_a_stopped_pm_wake(
        lane,
        None if case in ("no-plan", "readme-names-no-requirement") else plan,
        requirement_status="done" if case == "requirement-closed" else "running",
        inputs=case != "readme-names-no-requirement",
    )
    before = ""
    if case == "plan-its-session-materialized":
        before = (
            f'python3 pm-agent/pm_materialize.py "{folder}/artifacts/plan.json" --team-root "$PGAI_PROJECT_ROOT"'
            f' --requirements-path "{lane.tasks.parent}/requirements/{VERSION}-notes.md" >/dev/null 2>&1\n'
        )
    elif case == "closed-by-the-operator":
        before = f'task_finalize_record_write "{folder}" DONE\n'

    # A second wake finds the task closed and runs nothing again.
    lane.run(f"{before}{_PM_QUEUE}reconcile_stale_active; reconcile_stale_active")

    marker = (lane.tasks / "queues" / "pm_backlog.md").read_text(encoding="utf-8")[3]
    assert (marker, lane.section(PM_TASK, "State")) == outcome
    found = _tickets(lane)
    assert len(found) == tickets and set(found.values()) <= {1}, found
    started = [line for line in lane.log if "invoking pm_materialize.py" in line]
    assert len(started) == (0 if case in ("no-plan", "readme-names-no-requirement", "closed-by-the-operator") else 1)
    if case == "refused-plan":
        assert "DESIGNER" in lane.section(PM_TASK, "Blockers")
    elif case == "no-plan":
        assert "never became tasks" in lane.section(PM_TASK, "Blockers")
