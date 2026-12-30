"""Tests of ``scripts/lib/wake_driver_finalize.sh``: what the wake makes of a task once its agent run has ended.

No provider runs (but for the refused dispatch, where the CLI is a stub): each
test leaves the task, its branch and its dev tree as an agent would, then
calls ``wd_finalize_task`` as ``process_one_task`` does, with the wake's own
libraries loaded and the project's repo lock held.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.block_gate import UNTRACKED_FILE_LIMIT
from pgai_agent_kanban.overwatch import inbox
from pgai_agent_kanban.overwatch.block_record import BlockRecord, load_block_record, parse_evidence
from tests.fixtures.claude_provider_stub import call_count, set_stub_failure_text, set_stub_mode
from tests.fixtures.throwaway_repo import BRANCH, ThrowawayRepo
from tests.fixtures.wake_task import WakeTask

_PROJECT = "project-a"
_MAX_TASK_SECONDS = 3000

# The locals process_one_task hands to finalize; $AGENT_DID runs between the
# snapshot the wake takes before a dispatch and finalize, $STAGE is the finalize.
_FINALIZE = """
finalize() {
  task_start_ts=20260115T120000Z agent_exit=0 _litter_snapshot_file=""
  _task_killed=false _provider_pgid="" _provider_timeout_seconds="$KILLED_AT"
  [[ -z "$KILLED_AT" ]] || _task_killed=true agent_exit=143
  _canonical_dev_tree_path="$TREE" _sweep_canonical_tree="$TREE"
  _task_source_branch="$SOURCE" _task_feature_branch="$FEATURE" _task_worktree_path="$WORKTREE"
  wd_pollution_pre_snapshot
  eval "$AGENT_DID"
  eval "$STAGE"
}
pp_load_config project-a
_project_lock_file="$(pp_repo_lock_path project-a)" _project_lock_lost=false
pgai_lock_acquire "$_project_lock_file" "$AGENT" "$$" wake-chain:project-a "$TASK" _project_lock_fd
in_task finalize
pgai_lock_release "$_project_lock_file" "$_project_lock_fd"
"""


class EndedTask(WakeTask):
    """A task of ``project-a`` whose agent run has just ended, and the finalize of it.

    With *repo* the project has that dev tree and the task its own worktree on
    its own feature branch; without one it is a document task.
    """

    def __init__(
        self, root: pathlib.Path, work: pathlib.Path, *, role: str = "coder", repo: ThrowawayRepo | None = None
    ) -> None:
        super().__init__(root, work, role=role)
        self.repo = repo
        self.set_wake_cfg()
        self.feature = f"ai_feature/{self.task_id}"
        self.worktree = work / "worktrees" / _PROJECT / self.task_id
        if repo is not None:
            (self.project / "project.cfg").write_text(
                f"[project]\nproject_name = {_PROJECT}\nworkflow_type = release\n"
                f"dev_tree_path = {repo.tree}\nbranch_prefix = ai_\n",
                encoding="utf-8",
            )

    def set_wake_cfg(self, *, max_task_seconds: int = _MAX_TASK_SECONDS, requeue_budget: str = "2") -> None:
        self.set_kanban_cfg(
            f"max_task_seconds = {max_task_seconds}\n\n[overwatch]\nrequeue_budget = {requeue_budget}\n"
        )

    def start_work(self, *, commit: bool) -> None:
        """Make the task's worktree on its feature branch, with a commit of the agent's when asked."""
        self.repo.git("worktree", "add", "-q", "-b", self.feature, str(self.worktree), BRANCH)
        if commit:
            (self.worktree / "work.txt").write_text("work\n", encoding="utf-8")
            self.in_worktree("add", "work.txt")
            self.in_worktree("commit", "-q", "-m", "work")

    def in_worktree(self, *args: str) -> str:
        return self.repo.git("-C", str(self.worktree), *args)

    def merge(self) -> None:
        """Merge the feature branch and delete it, from the worktree, as a task agent does."""
        self.repo.git("checkout", "-q", "--detach")
        self.in_worktree("checkout", "-q", BRANCH)
        self.in_worktree("merge", "-q", "--no-ff", "-m", f"Merge {self.feature}", self.feature)
        self.in_worktree("branch", "-q", "-d", self.feature)

    def write_status(self, text: str) -> None:
        self.status.write_text(f"# Status\n\n## Task\n{self.task_id}\n\n{text}", encoding="utf-8")

    def leave(self, state: str, *, blockers: str = "none", needs_human: str = "no", more: str = "") -> None:
        """Write status.md as the agent, or the wake before it, left it."""
        self.write_status(
            f"## State\n{state}\n\n## Summary\nHalf way.\n\n## Blockers\n{blockers}\n\n"
            f"## Needs Human\n{needs_human}\n{more}"
        )

    def finalize(
        self, *, killed_at: int | None = None, agent_did: str = ":", stage: str = "wd_finalize_task"
    ) -> None:
        """Finalize the run: one the watchdog stopped at *killed_at* seconds, or one that ended by itself."""
        has_worktree = self.worktree.is_dir()
        self.run(
            _FINALIZE,
            KILLED_AT="" if killed_at is None else str(killed_at),
            AGENT_DID=agent_did,
            STAGE=stage,
            TREE=str(self.repo.tree) if self.repo else "",
            SOURCE=BRANCH if has_worktree else "",
            FEATURE=self.feature if has_worktree else "",
            WORKTREE=str(self.worktree) if has_worktree else "",
            PGAI_WORKTREE_BASE=str(self.work / "worktrees"),
        )

    @property
    def outcome(self) -> tuple[str, str, str]:
        """(state, needs human, queue marker)."""
        return self.section("State"), self.section("Needs Human"), self.queue_line[3]

    @property
    def record(self) -> BlockRecord | None:
        return load_block_record(self.status)


_BLOCK_RECORD = """
## Block Record
reason_code: gate_dirty_worktree
owner_role: CODER
attempts: 1
first_blocked_at: 2026-01-14T09:00:00+00:00
last_blocked_at: 2026-01-14T09:00:00+00:00
cooldown_until: none
evidence: none
resume: fresh
requeues: {requeues}
requeue_reasons: {reasons}
"""


def _requeued(times: int) -> str:
    """The Block Record of a task that was blocked and then requeued *times* times."""
    return _BLOCK_RECORD.format(requeues=times, reasons=",".join(["gate_dirty_worktree"] * times))


@pytest.fixture
def document_task(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> EndedTask:
    return EndedTask(two_project_root, tmp_path)


@pytest.fixture
def coder(two_project_root: pathlib.Path, tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo) -> EndedTask:
    return EndedTask(two_project_root, tmp_path, repo=throwaway_repo)


# ---------------------------------------------------------------------------
# A run the watchdog stopped
# ---------------------------------------------------------------------------


@pytest.mark.rule("DISP-06")
@pytest.mark.parametrize(
    ("state", "marker"), [("DONE", "x"), ("WONT-DO", "x"), ("BLOCKED", "B"), ("WAITING", "W"), ("BACKLOG", " ")]
)
def test_a_state_the_agent_wrote_before_the_kill_is_kept(document_task, state, marker):
    needs_human = "yes" if state == "BLOCKED" else "no"
    document_task.leave(state, blockers="The agent's own words.", needs_human=needs_human)

    document_task.finalize(killed_at=_MAX_TASK_SECONDS)

    assert document_task.outcome == (state, needs_human, marker)
    assert document_task.section("Blockers") == "The agent's own words."


@pytest.mark.rule("DISP-06", "DISP-09")
def test_a_done_written_before_the_kill_is_still_refused_while_its_branch_is_not_merged(coder):
    coder.start_work(commit=True)
    coder.leave("DONE")

    coder.finalize(killed_at=_MAX_TASK_SECONDS)

    assert coder.outcome == ("BLOCKED", "yes", "B")
    assert coder.record.reason_code == "gate_merge_not_found"
    assert (coder.worktree / "work.txt").is_file()


@pytest.mark.rule("DISP-06")
def test_a_kill_at_the_full_limit_blocks_a_task_with_no_commits_as_a_per_task_timeout(coder):
    coder.start_work(commit=False)
    coder.leave("WORKING")

    coder.finalize(killed_at=_MAX_TASK_SECONDS)

    assert coder.outcome == ("BLOCKED", "yes", "B")
    assert coder.record.reason_code == "per_task_timeout"


@pytest.mark.rule("DISP-06")
def test_a_kill_at_the_full_limit_requeues_a_task_with_commits_to_resume_and_counts_it(coder):
    coder.start_work(commit=True)
    tip = coder.in_worktree("rev-parse", "HEAD")
    coder.leave("WORKING", more=_requeued(1))

    coder.finalize(killed_at=_MAX_TASK_SECONDS)

    assert coder.outcome == ("BACKLOG", "no", " ")
    assert (coder.record.reason_code, coder.record.resume, coder.record.requeues) == ("per_task_timeout", "branch", 2)
    assert coder.repo.git("rev-parse", coder.feature) == tip


@pytest.mark.rule("DISP-06")
def test_a_kill_at_the_full_limit_blocks_a_task_with_commits_once_the_requeue_budget_is_spent(coder):
    coder.start_work(commit=True)
    coder.leave("WORKING", more=_requeued(2))

    coder.finalize(killed_at=_MAX_TASK_SECONDS)

    assert coder.outcome == ("BLOCKED", "yes", "B")
    assert (coder.record.reason_code, coder.record.requeues) == ("per_task_timeout", 2)


@pytest.mark.rule("DISP-06")
def test_an_unreadable_requeue_budget_blocks_the_task_and_leaves_one_inbox_entry(coder):
    coder.set_wake_cfg(requeue_budget="three")
    coder.start_work(commit=True)
    coder.leave("WORKING")

    coder.finalize(killed_at=_MAX_TASK_SECONDS)

    assert coder.outcome == ("BLOCKED", "yes", "B")
    (entry,) = inbox.list_open(OpsContext(kanban_root=coder.root), _PROJECT)
    assert entry.source == coder.task_id
    assert "requeue_budget" in entry.question


@pytest.mark.rule("DISP-06")
@pytest.mark.parametrize("max_task_seconds", [_MAX_TASK_SECONDS, 0], ids=["below the limit", "no per-task limit"])
def test_a_kill_at_the_wake_s_own_budget_returns_the_task_to_backlog_without_a_human_flag(coder, max_task_seconds):
    coder.set_wake_cfg(max_task_seconds=max_task_seconds)
    coder.start_work(commit=False)
    # A flag an earlier session left is no reason to hold the task either.
    coder.leave("WORKING", needs_human="yes")

    coder.finalize(killed_at=_MAX_TASK_SECONDS - 1)

    assert coder.outcome == ("BACKLOG", "no", " ")
    assert coder.record is None


@pytest.mark.rule("DISP-06")
def test_a_budget_stop_leaves_the_task_s_requeue_count_as_it_was(coder):
    coder.start_work(commit=True)
    coder.leave("WORKING", more=_requeued(2))

    coder.finalize(killed_at=_MAX_TASK_SECONDS - 1)

    assert coder.outcome == ("BACKLOG", "no", " ")
    assert (coder.record.requeues, coder.record.reason_code) == (2, "gate_dirty_worktree")


# ---------------------------------------------------------------------------
# A dispatch the CLI refused
# ---------------------------------------------------------------------------


_ONE_ZERO_PROGRESS_CYCLE = "reason_code: clean_exit_no_progress\ncount: 1\nlimit: 3\ndetail: none"


def _finalize_a_refused_dispatch(task: EndedTask, model: str) -> None:
    """Finalize a dispatch of *model* that the CLI refuses, the task having one zero-progress cycle counted."""
    task.leave("WORKING", more=f"\n## Zero Progress\n{_ONE_ZERO_PROGRESS_CYCLE}\n")
    set_stub_mode(task.control, "fail")
    set_stub_failure_text(
        task.control,
        "API Error: 400 Claude Code 2.1.0 does not support this model; version 2.1.9 or newer is required.",
    )

    task.finalize(agent_did=f'echo "Do the task." > "$WORK/body"; selected_model="{model}"; call_provider')


@pytest.mark.rule("DISP-08")
@pytest.mark.parametrize("model", [pytest.param("", id="the role's model")])
def test_a_dispatch_the_cli_refuses_returns_the_task_to_backlog_and_counts_no_zero_progress(document_task, model):
    _finalize_a_refused_dispatch(document_task, model)

    assert call_count(document_task.control) == 1
    assert document_task.outcome == ("BACKLOG", "no", " ")
    assert document_task.section("Zero Progress") == _ONE_ZERO_PROGRESS_CYCLE


@pytest.mark.rule("DISP-08")
def test_a_refusal_of_the_model_the_task_names_returns_it_to_backlog_and_counts_one_zero_progress_cycle(
    document_task,
):
    _finalize_a_refused_dispatch(document_task, "claude-new-9")

    assert call_count(document_task.control) == 1
    assert document_task.outcome == ("BACKLOG", "no", " ")
    counted = re.search(r"^count: (\d+)$", document_task.section("Zero Progress"), re.MULTILINE)
    assert (int(counted[1]) if counted else 0) == 2


# ---------------------------------------------------------------------------
# The state the agent left, and the completion gate
# ---------------------------------------------------------------------------


@pytest.mark.rule("DISP-09")
@pytest.mark.parametrize(
    "state_section", ["", "## State\n\n", "## State\nFINISHED\n\n"], ids=["absent", "empty", "not one of the six"]
)
def test_a_task_with_no_valid_state_is_blocked(document_task, state_section):
    document_task.write_status(f"{state_section}## Summary\nAll done.\n\n## Blockers\nnone\n\n## Needs Human\nno\n")

    document_task.finalize()

    assert document_task.outcome == ("BLOCKED", "yes", "B")


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize("state", ["FINISHED", "DONE, push still open", "BACKLOG (requeued)", "BLOCKEDISH"])
def test_a_task_its_agent_left_with_no_valid_state_gets_one_block_record_that_says_so(document_task, state):
    document_task.leave(state)

    document_task.finalize()

    assert document_task.status.read_text(encoding="utf-8").count("## Block Record") == 1
    assert (document_task.record.reason_code, document_task.record.owner_role) == ("invalid_state", "CODER")


@pytest.mark.rule("BLOCK-01")
def test_a_block_with_a_remark_after_the_word_is_kept_as_a_block_and_its_remark_logged(document_task):
    document_task.leave("BLOCKED (needs the new host name)", blockers="Waits for the host name.", needs_human="yes")

    document_task.finalize()

    assert document_task.outcome == ("BLOCKED", "yes", "B")
    assert document_task.section("Blockers") == "Waits for the host name."
    assert document_task.record is None or document_task.record.reason_code != "invalid_state"
    assert [line for line in document_task.log if "BLOCKED (needs the new host name)" in line]


@pytest.mark.rule("BLOCK-02")
def test_a_block_with_a_remark_and_no_block_record_gets_one_as_the_agent_s_unclassified_block(document_task):
    document_task.leave("BLOCKED: waits for the host name", blockers="Waits for the host name.", needs_human="yes")

    document_task.finalize()

    assert document_task.outcome == ("BLOCKED", "yes", "B")
    assert document_task.status.read_text(encoding="utf-8").count("## Block Record") == 1
    assert (document_task.record.reason_code, document_task.record.owner_role) == ("agent_unclassified", "CODER")


@pytest.mark.rule("BLOCK-02")
def test_a_block_with_a_remark_keeps_the_block_record_its_session_left(document_task):
    document_task.leave("BLOCKED: the merge left a dirty tree", needs_human="yes", more=_requeued(1))

    document_task.finalize()

    assert document_task.outcome == ("BLOCKED", "yes", "B")
    assert document_task.status.read_text(encoding="utf-8").count("## Block Record") == 1
    assert (document_task.record.reason_code, document_task.record.requeues) == ("gate_dirty_worktree", 1)


@pytest.mark.rule("DISP-09")
@pytest.mark.parametrize("show_untracked", ["normal", "all"])
def test_a_merged_done_is_accepted_with_an_untracked_virtual_environment_in_the_worktree(coder, show_untracked):
    coder.repo.git("config", "status.showUntrackedFiles", show_untracked)
    coder.start_work(commit=True)
    coder.merge()
    (coder.worktree / "env/bin").mkdir(parents=True)
    (coder.worktree / "env/pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (coder.worktree / "env/bin/activate").write_text("# activate\n", encoding="utf-8")
    coder.leave("DONE")

    coder.finalize()

    assert coder.outcome == ("DONE", "no", "x")


@pytest.mark.rule("DISP-09")
@pytest.mark.parametrize("role", ["coder", "writer"])
@pytest.mark.parametrize(
    ("fault", "reason_code"),
    [
        ("not merged", "gate_merge_not_found"),
        ("changed file", "gate_dirty_worktree"),
        ("untracked file", "gate_dirty_worktree"),
    ],
)
def test_a_done_with_undelivered_work_is_blocked_and_its_worktree_kept(
    two_project_root, tmp_path, throwaway_repo, role, fault, reason_code
):
    task = EndedTask(two_project_root, tmp_path, role=role, repo=throwaway_repo)
    task.start_work(commit=True)
    if fault != "not merged":
        task.merge()
        name = "work.txt" if fault == "changed file" else "notes.txt"
        (task.worktree / name).write_text("not committed\n", encoding="utf-8")
    task.leave("DONE")

    task.finalize()

    assert task.outcome == ("BLOCKED", "yes", "B")
    assert task.record.reason_code == reason_code
    assert parse_evidence(task.record.evidence)["branch"] == task.feature
    assert (task.worktree / "work.txt").is_file()


@pytest.mark.rule("DISP-09")
def test_a_done_whose_branch_was_deleted_without_a_merge_is_blocked(coder):
    coder.start_work(commit=True)
    lost = coder.in_worktree("rev-parse", "HEAD").strip()
    coder.repo.git("checkout", "-q", "--detach")
    coder.in_worktree("checkout", "-q", BRANCH)
    coder.in_worktree("branch", "-q", "-D", coder.feature)
    coder.leave("DONE")

    coder.finalize()

    assert coder.outcome == ("BLOCKED", "yes", "B")
    assert lost in coder.section("Blockers")
    assert coder.record.reason_code == "gate_merge_evidence_not_found"


def _merge_saying(task: EndedTask, message: str) -> None:
    """Merge the feature branch with *message* and delete it, from the worktree."""
    task.repo.git("checkout", "-q", "--detach")
    task.in_worktree("checkout", "-q", BRANCH)
    task.in_worktree("merge", "-q", "--no-ff", "-m", message, task.feature)
    task.in_worktree("branch", "-q", "-d", task.feature)


@pytest.mark.rule("DISP-09")
@pytest.mark.parametrize("delivery", ["merge naming the branch", "merge not naming it", "nothing to merge", "amended"])
def test_a_done_whose_deleted_branch_is_in_the_source_branch_is_accepted(
    two_project_root, tmp_path, throwaway_repo, delivery
):
    role = "writer" if delivery == "amended" else "coder"
    task = EndedTask(two_project_root, tmp_path, role=role, repo=throwaway_repo)
    task.start_work(commit=delivery != "nothing to merge")
    if delivery == "amended":
        (task.worktree / "more.txt").write_text("more\n", encoding="utf-8")
        task.in_worktree("add", "more.txt")
        task.in_worktree("commit", "-q", "-m", "more")
        task.in_worktree("commit", "-q", "--amend", "-m", "more, reworded")
    if delivery == "merge not naming it":
        _merge_saying(task, "join the work")
    elif delivery == "nothing to merge":
        task.repo.git("checkout", "-q", "--detach")
        task.in_worktree("checkout", "-q", BRANCH)
        task.in_worktree("branch", "-q", "-d", task.feature)
    else:
        task.merge()
    task.leave("DONE")

    task.finalize()

    assert task.outcome == ("DONE", "no", "x")


# ---------------------------------------------------------------------------
# What a task left in the shared dev tree
# ---------------------------------------------------------------------------


def _quarantined(task: EndedTask) -> dict[str, str]:
    """The files in the task's quarantine folder: relative path to text."""
    folder = task.work / "temp/pollution" / task.task_id
    return {
        str(path.relative_to(folder)): path.read_text(encoding="utf-8") for path in folder.rglob("*") if path.is_file()
    }


_ODD_NAMES = ["left over.txt", "café.txt", "new folder/a file.txt"]


@pytest.mark.rule("DISP-10")
@pytest.mark.parametrize("name", ["out/left.txt", *_ODD_NAMES])
def test_an_untracked_file_the_task_left_in_the_dev_tree_is_moved_to_quarantine(coder, name):
    tree = coder.repo.tree
    (tree / "operator.txt").write_text("here before the task\n", encoding="utf-8")
    coder.leave("WONT-DO")

    coder.finalize(agent_did=f'mkdir -p "$TREE/out" "$TREE/new folder"; echo left > "$TREE/{name}"')

    assert not (tree / name).exists()
    assert _quarantined(coder) == {name: "left\n"}
    assert (tree / "operator.txt").read_text(encoding="utf-8") == "here before the task\n"
    assert [line for line in coder.log if "quarantined to" in line and line.endswith(f" {name}")], coder.log


@pytest.mark.rule("DISP-10")
def test_untracked_files_with_odd_names_that_were_there_before_the_task_stay(coder):
    tree = coder.repo.tree
    (tree / "new folder").mkdir()
    for name in _ODD_NAMES:
        (tree / name).write_text("here before the task\n", encoding="utf-8")
    coder.leave("WONT-DO")

    coder.finalize()

    assert {name: (tree / name).read_text(encoding="utf-8") for name in _ODD_NAMES} == dict.fromkeys(
        _ODD_NAMES, "here before the task\n"
    )
    assert _quarantined(coder) == {}


@pytest.mark.rule("DISP-10")
def test_a_tracked_file_with_a_space_a_tester_changed_is_reported(two_project_root, tmp_path, throwaway_repo):
    throwaway_repo.commit("tracked file.txt", "committed\n")
    task = EndedTask(two_project_root, tmp_path, role="tester", repo=throwaway_repo)
    task.leave("WONT-DO")

    task.finalize(agent_did='echo changed > "$TREE/tracked file.txt"')

    assert "tracked file.txt" in task.section("Summary")
    assert task.outcome == ("WONT-DO", "no", "x")


@pytest.mark.rule("DISP-10")
@pytest.mark.parametrize(
    ("role", "reported"), [("tester", True), ("pm", True), ("po", True), ("cm", False), ("coder", False)]
)
def test_a_tracked_file_changed_in_the_dev_tree_is_reported_for_the_roles_that_only_read_it(
    two_project_root, tmp_path, throwaway_repo, role, reported
):
    task = EndedTask(two_project_root, tmp_path, role=role, repo=throwaway_repo)
    task.leave("WONT-DO")

    task.finalize(agent_did='echo changed > "$TREE/base.txt"')

    assert ("base.txt" in task.section("Summary")) is reported
    assert task.outcome == ("WONT-DO", "no", "x")


@pytest.mark.rule("DISP-10")
@pytest.mark.parametrize(
    "failure",
    ['echo broken > "$TREE/.git/HEAD"', 'mkdir -p "$WORK/temp"; echo file > "$WORK/temp/pollution"'],
    ids=["the dev tree cannot be read", "the quarantine cannot be made"],
)
def test_a_sweep_that_fails_leaves_the_task_s_result_as_it_was(two_project_root, tmp_path, throwaway_repo, failure):
    task = EndedTask(two_project_root, tmp_path, role="tester", repo=throwaway_repo)
    task.leave("DONE")

    task.finalize(agent_did=f'echo left > "$TREE/left.txt"; {failure}')

    assert task.outcome == ("DONE", "no", "x")
    assert (throwaway_repo.tree / "left.txt").read_text(encoding="utf-8") == "left\n"
    assert [line for line in task.log if "WARNING: pollution sweep" in line], task.log


@pytest.mark.rule("DISP-10")
def test_a_dev_tree_the_wake_left_alone_is_not_swept(coder):
    tree = coder.repo.tree
    (tree / "base.txt").write_text("the operator's edit\n", encoding="utf-8")
    coder.leave("WONT-DO")

    coder.finalize(agent_did='echo new > "$TREE/new.txt"')

    assert (tree / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert _quarantined(coder) == {}


# ---------------------------------------------------------------------------
# Uncommitted work in a worktree the wake is about to remove
# ---------------------------------------------------------------------------

_UNCOMMITTED = {"base.txt": "edited\n", "notes.txt": "new\n"}


def _leave_uncommitted_work(task: EndedTask) -> None:
    """Edit one tracked file and add one untracked file in the task's worktree."""
    for name, text in _UNCOMMITTED.items():
        (task.worktree / name).write_text(text, encoding="utf-8")


def _work_still_there(task: EndedTask, task_dir: pathlib.Path | None = None) -> dict[str, str]:
    """The uncommitted files as the kept worktree holds them, or as the patch saved in *task_dir* restores them."""
    where = task.worktree
    if not where.is_dir():
        patches = list(((task_dir or task.dir) / "artifacts/block-evidence").glob("*.patch"))
        if not patches:
            return {}
        where = task.work / "restored"
        task.repo.git("worktree", "add", "-q", "--detach", str(where), BRANCH)
        task.repo.git("-C", str(where), "apply", *map(str, patches))
    return {name: (where / name).read_text(encoding="utf-8") for name in _UNCOMMITTED}


@pytest.mark.rule("DISP-20")
@pytest.mark.parametrize(
    ("role", "state"),
    [("coder", "WONT-DO"), ("coder", "BLOCKED"), ("writer", "no state"), ("tester", "WONT-DO")],
)
def test_uncommitted_work_of_a_session_that_did_not_end_done_is_saved_before_its_worktree_goes(
    two_project_root, tmp_path, throwaway_repo, role, state
):
    task = EndedTask(two_project_root, tmp_path, role=role, repo=throwaway_repo)
    task.start_work(commit=False)
    if role == "tester":
        task.in_worktree("checkout", "-q", "--detach")
    _leave_uncommitted_work(task)
    if state == "no state":
        task.write_status("## Summary\nStopped half way.\n")
    else:
        task.leave(state, needs_human="yes" if state == "BLOCKED" else "no")

    task.finalize()

    assert not task.worktree.exists()
    assert _work_still_there(task) == _UNCOMMITTED
    assert [line for line in task.log if "dirty.patch" in line]


@pytest.mark.rule("DISP-20")
@pytest.mark.parametrize("state", ["WONT-DO", "BLOCKED"])
def test_a_clean_worktree_of_a_session_that_did_not_end_done_goes_with_nothing_saved(coder, state):
    coder.start_work(commit=True)
    coder.leave(state)

    coder.finalize()

    assert not coder.worktree.exists()
    assert not (coder.dir / "artifacts/block-evidence").exists()
    assert coder.repo.git("rev-parse", "--verify", coder.feature)


@pytest.mark.rule("DISP-20")
def test_a_tester_done_loses_what_its_test_runs_left_with_no_patch(two_project_root, tmp_path, throwaway_repo):
    task = EndedTask(two_project_root, tmp_path, role="tester", repo=throwaway_repo)
    task.start_work(commit=False)
    task.in_worktree("checkout", "-q", "--detach")
    _leave_uncommitted_work(task)
    task.leave("DONE")

    task.finalize()

    assert not task.worktree.exists()
    assert not (task.dir / "artifacts/block-evidence").exists()


@pytest.mark.rule("DISP-20")
def test_a_worktree_whose_changes_cannot_all_be_saved_stays_and_the_log_says_why(coder):
    coder.start_work(commit=False)
    _leave_uncommitted_work(coder)
    with (coder.worktree / "big.bin").open("wb") as big:
        big.truncate(UNTRACKED_FILE_LIMIT + 1)
    coder.leave("WONT-DO")

    coder.finalize()

    assert _work_still_there(coder) == _UNCOMMITTED
    assert (coder.worktree / "big.bin").is_file()
    assert str(coder.worktree) in coder.repo.git("worktree", "list", "--porcelain")
    assert [line for line in coder.log if "WARNING" in line and str(coder.worktree) in line]


@pytest.mark.rule("DISP-20")
def test_a_coder_done_with_uncommitted_files_keeps_its_worktree_as_it_was(coder):
    coder.start_work(commit=True)
    coder.merge()
    _leave_uncommitted_work(coder)
    coder.leave("DONE")

    coder.finalize()

    assert coder.worktree.is_dir()
    assert _work_still_there(coder) == _UNCOMMITTED


# ---------------------------------------------------------------------------
# A task deleted during its session
# ---------------------------------------------------------------------------

# How process_one_task finishes a session: a task deleted meanwhile, or the usual finalize.
_FINALIZE_AS_THE_WAKE_DOES = "wd_finalize_deleted_task || wd_finalize_task"

# An operator deletes the task while its session runs; then the session and the wake write a record the
# archived folder holds, a file it does not hold, and the session's own status.md.
_DELETED_THEN_WRITTEN = """
scripts/delete.sh --project project-a --key "$TASK" --force >/dev/null
mkdir -p "$TASKS_ROOT/$TASK/logs" "$TASKS_ROOT/$TASK/artifacts"
echo '{"event": "returned"}' >> "$TASKS_ROOT/$TASK/logs/dispatch.jsonl"
echo 'late report' > "$TASKS_ROOT/$TASK/artifacts/report.md"
printf '# Status\\n\\n## State\\nDONE\\n' > "$TASKS_ROOT/$TASK/status.md"
"""


def _archive_once(task: EndedTask) -> pathlib.Path:
    """Put an earlier task of the same ID in the archive, with its ledger row, as an earlier delete left it."""
    first = task.root / "archive/project-a/tasks" / task.task_id
    first.mkdir(parents=True)
    (first / "README.md").write_text("the first task of this ID\n", encoding="utf-8")
    row = f"2026-01-10T00:00:00+00:00\tv0.0.0\ttasks\t{task.task_id}\tprojects/project-a/tasks/{task.task_id}"
    (task.root / "archive/project-a/ARCHIVE-LEDGER.tsv").write_text(
        f"{row}\tarchive/project-a/tasks/{task.task_id}\n", encoding="utf-8"
    )
    return first


@pytest.mark.rule("DISP-21")
@pytest.mark.parametrize("deleted_before", [False, True], ids=["first delete", "ID deleted once before"])
def test_a_task_deleted_during_its_session_stays_deleted_with_what_was_written_since(coder, deleted_before):
    first = _archive_once(coder) if deleted_before else None
    coder.start_work(commit=False)
    _leave_uncommitted_work(coder)
    coder.leave("WORKING")
    (coder.dir / "logs/dispatch.jsonl").write_text('{"event": "dispatched"}\n', encoding="utf-8")

    coder.finalize(agent_did=_DELETED_THEN_WRITTEN, stage=_FINALIZE_AS_THE_WAKE_DOES)

    archived = coder.root / "archive/project-a/tasks" / (coder.task_id + ("-2" if deleted_before else ""))
    assert not coder.dir.exists()
    assert (archived / "logs/dispatch.jsonl").read_text(encoding="utf-8").splitlines() == [
        '{"event": "dispatched"}',
        '{"event": "returned"}',
    ]
    assert (archived / "artifacts/report.md").read_text(encoding="utf-8") == "late report\n"
    assert "WONT-DO" in (archived / "status.md").read_text(encoding="utf-8")
    assert (archived / "status.md.after-delete").read_text(encoding="utf-8") == "# Status\n\n## State\nDONE\n"
    assert _work_still_there(coder, archived) == _UNCOMMITTED
    assert str(coder.worktree) not in coder.repo.git("worktree", "list")
    assert coder.task_id not in coder.queue_line
    if first is not None:
        assert [path.name for path in first.rglob("*")] == ["README.md"]


def _archive_tree(task: EndedTask) -> dict[str, bytes]:
    archive = task.root / "archive"
    return {str(path.relative_to(archive)): path.read_bytes() for path in archive.rglob("*") if path.is_file()}


@pytest.mark.rule("DISP-21")
@pytest.mark.parametrize(
    ("removed", "restored_before"),
    [("README.md", False), ("status.md", False), ("README.md", True)],
    ids=["README.md", "status.md", "README.md of a task restored from the archive"],
)
def test_a_task_file_removed_by_hand_is_not_taken_for_a_delete(document_task, removed, restored_before):
    document_task.leave("DONE")
    record = document_task.dir / "logs/dispatch.jsonl"
    record.write_text('{"event": "dispatched"}\n', encoding="utf-8")
    if restored_before:
        ledger = document_task.root / "archive/project-a/ARCHIVE-LEDGER.tsv"
        ledger.parent.mkdir(parents=True)
        live = f"projects/project-a/tasks/{document_task.task_id}"
        archived = f"archive/project-a/tasks/{document_task.task_id}"
        ledger.write_text(
            f"2026-01-10T00:00:00+00:00\tv0.0.0\ttasks\t{document_task.task_id}\t{live}\t{archived}\n"
            f"2026-01-11T00:00:00+00:00\tv0.0.0\trestore\t{document_task.task_id}\t{archived}\t{live}\n",
            encoding="utf-8",
        )
        # A folder of that name in the archive again, which the last ledger row does not name.
        (document_task.root / archived).mkdir(parents=True)
    archive_before = _archive_tree(document_task)

    # The finalize runs as it does today, which with no status.md ends the wake; the subshell keeps the test going.
    stage = "wd_finalize_deleted_task || (wd_finalize_task) || :"
    document_task.finalize(agent_did=f'rm "$TASKS_ROOT/$TASK/{removed}"', stage=stage)

    assert record.read_text(encoding="utf-8") == '{"event": "dispatched"}\n'
    assert _archive_tree(document_task) == archive_before
    assert not (document_task.root / f"archive/project-a/tasks/{document_task.task_id}/logs").exists()


@pytest.mark.rule("DISP-21")
def test_the_check_for_a_delete_starts_no_process_for_a_task_that_was_not_deleted(document_task):
    document_task.run("""
( PATH=""
  command_not_found_handle() { echo "$1" >> "$WORK/started"; return 127; }
  for _ in 1 2 3 4 5; do in_task wd_finalize_deleted_task && echo "taken for a delete" >> "$WORK/started" || :; done )
""")

    assert not (document_task.work / "started").exists()


# ---------------------------------------------------------------------------
# The copy of the task notes
# ---------------------------------------------------------------------------

_NOTES_ASKED_FOR = "reasoning_trace = true\ntraining_agents = pm, coder"


def _finish_with_notes(task: EndedTask, training: str, *, state: str = "DONE", agent_did: str = ":") -> None:
    """Finalize a task that left task notes, in a project with that ``[training]`` section."""
    task.set_project_cfg(f"\n[training]\n{training}\n")
    (task.dir / "artifacts/task-notes.md").write_text("The ticket was clear.\n", encoding="utf-8")
    task.leave(state)
    task.finalize(agent_did=agent_did)


def _copied_notes(task: EndedTask) -> list[tuple[str, str]]:
    """(role folder, text) of each file under the project's ``logs/training/``."""
    folder = task.project / "logs/training"
    return [
        (str(path.parent.relative_to(folder)), path.read_text(encoding="utf-8"))
        for path in folder.rglob("*")
        if path.is_file()
    ]


@pytest.mark.rule("DISP-19")
def test_the_notes_of_a_done_task_are_copied_to_its_role_s_folder(document_task):
    _finish_with_notes(document_task, _NOTES_ASKED_FOR)

    assert document_task.outcome == ("DONE", "no", "x")
    assert _copied_notes(document_task) == [("coder", "The ticket was clear.\n")]


@pytest.mark.rule("DISP-19")
@pytest.mark.parametrize(
    ("training", "state", "agent_did"),
    [
        pytest.param("reasoning_trace = false\ntraining_agents = coder", "DONE", ":", id="switch off"),
        pytest.param("reasoning_trace = true\ntraining_agents = pm,writer", "DONE", ":", id="role not listed"),
        pytest.param("reasoning_trace = true\ntraining_agents =", "DONE", ":", id="empty list"),
        pytest.param(_NOTES_ASKED_FOR, "WONT-DO", ":", id="not DONE"),
    ],
)
def test_task_notes_the_project_did_not_ask_for_are_not_copied(document_task, training, state, agent_did):
    _finish_with_notes(document_task, training, state=state, agent_did=agent_did)

    assert _copied_notes(document_task) == []


@pytest.mark.rule("DISP-19")
def test_the_deprecated_environment_switch_copies_the_notes_the_project_turned_off(document_task):
    _finish_with_notes(
        document_task,
        "reasoning_trace = false\ntraining_agents =",
        agent_did="export PGAI_REASONING_TRACE=1",
    )

    assert document_task.outcome == ("DONE", "no", "x")
    assert _copied_notes(document_task) == [("coder", "The ticket was clear.\n")]


@pytest.mark.rule("DISP-19")
def test_a_done_task_that_left_no_notes_copies_nothing(document_task):
    document_task.set_project_cfg(f"\n[training]\n{_NOTES_ASKED_FOR}\n")
    document_task.leave("DONE")

    document_task.finalize()

    assert document_task.outcome == ("DONE", "no", "x")
    assert _copied_notes(document_task) == []


# ---------------------------------------------------------------------------
# A chain that lost the repo lock before the queue write
# ---------------------------------------------------------------------------

# Another wake reaped the lock while the agent ran, and holds it now.
_LOCK_TAKEN_OVER = """
rm "$_project_lock_file"
printf '%s\n' holder=tester "pid=$PPID" op=wake-chain:project-a task=none acquired_at=2026-01-15T12:00:00Z \
  > "$_project_lock_file"
"""


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize(
    ("lock_event", "left_on"),
    [pytest.param(":", "ai_rc/v1.0.0", id="lock kept"), pytest.param(_LOCK_TAKEN_OVER, BRANCH, id="lock lost")],
)
def test_a_parked_dev_tree_is_put_back_unless_the_chain_lost_its_lock(coder, lock_event, left_on):
    coder.repo.git("checkout", "-q", "-b", "ai_rc/v1.0.0")
    coder.leave("WONT-DO")

    # The wake's exit clean-up runs too: it puts back any tree that is still remembered as parked.
    coder.finalize(
        agent_did=f"""
source scripts/lib/exit_trap.sh
exit_trap_add cleanup_on_exit
wd_devtree_park "$TASK" "$TREE" {BRANCH} ai_rc/v1.0.0
[[ "$(wd_devtree_branch "$TREE")" == {BRANCH} ]] || exit 9
{lock_event}"""
    )

    assert coder.repo.git("rev-parse", "--abbrev-ref", "HEAD") == left_on


@pytest.mark.rule("DISP-18")
def test_a_parked_dev_tree_is_put_back_with_its_task_and_not_only_when_the_wake_exits(coder):
    coder.repo.git("checkout", "-q", "-b", "ai_rc/v1.0.0")
    coder.leave("WONT-DO")

    # Read as finalize returns: the wake's exit clean-up puts a tree back too, but only after the whole batch.
    coder.finalize(
        agent_did=f"""
wd_devtree_park "$TASK" "$TREE" {BRANCH} ai_rc/v1.0.0
[[ "$(wd_devtree_branch "$TREE")" == {BRANCH} ]] || exit 9
eval "real_$(declare -f pgai_lock_release)"
pgai_lock_release() {{ wd_devtree_branch "$TREE" > "$WORK/left-on"; real_pgai_lock_release "$@"; }}"""
    )

    assert (coder.work / "left-on").read_text(encoding="utf-8").strip() == "ai_rc/v1.0.0"


def _set_marker(task: EndedTask, marker: str) -> None:
    (task.project / f"tasks/queues/{task.role}_backlog.md").write_text(
        f"- [{marker}] {task.task_id}\n", encoding="utf-8"
    )


@pytest.mark.rule("LOCK-04")
def test_a_finalize_that_lost_the_lock_writes_no_queue_line_and_goes_no_further(coder):
    coder.start_work(commit=False)
    _set_marker(coder, "A")
    coder.leave("WONT-DO")
    files = sorted((coder.project / "tasks").rglob("*"))

    coder.finalize(agent_did=_LOCK_TAKEN_OVER)

    assert coder.queue_line == f"- [A] {coder.task_id}"
    # Nor does it record the task as finalized or remove its worktree.
    assert sorted((coder.project / "tasks").rglob("*")) == files
    assert coder.worktree.is_dir()


@pytest.mark.rule("LOCK-04")
def test_the_chain_of_a_finalize_that_lost_the_lock_writes_nothing_after_its_last_task(document_task):
    document_task.set_kanban_cfg("max_tasks_per_wake = 1\n")
    # Its prerequisite is DONE when the lock is lost: the chain's closing re-check would promote it.
    waiting = document_task.dir.with_name("CODER-20260115-002-next")
    waiting.mkdir()
    (waiting / "README.md").write_text(
        f"# Next\n\n## Role\nCODER\n\n## Prerequisites\n- {document_task.task_id}\n", encoding="utf-8"
    )
    (waiting / "status.md").write_text(
        f"# Status\n\n## Task\n{waiting.name}\n\n## State\nWAITING\n\n## Summary\nnone\n\n## Blockers\nnone\n\n"
        "## Needs Human\nno\n",
        encoding="utf-8",
    )
    queue = document_task.project / "tasks/queues/coder_backlog.md"
    queue.write_text(f"- [ ] {document_task.task_id}\n- [W] {waiting.name}\n", encoding="utf-8")

    # The rollup refresh stands between the post-agent check of the lock and the queue write.
    document_task.run(f"""
wd_invoke_task() {{
  task_start_ts=20260115T120000Z agent_exit=0 _task_killed=false _litter_snapshot_file=""
  transition_task_state "$task_id" "$task_status" DONE
}}
metrics_rollup_refresh_for_task() {{
  cp "$BACKLOG" "$WORK/queue-at-loss"
{_LOCK_TAKEN_OVER}}}
run_project_chain project-a
""")

    assert document_task.section("State") == "DONE"
    assert "## State\nWAITING\n" in (waiting / "status.md").read_text(encoding="utf-8")
    assert queue.read_bytes() == (document_task.work / "queue-at-loss").read_bytes()


@pytest.mark.rule("LOCK-04")
def test_a_finalize_that_lost_the_lock_makes_no_tasks_of_a_pm_plan(two_project_root, tmp_path):
    task = EndedTask(two_project_root, tmp_path, role="pm")
    script = two_project_root / "pm-agent/pm_materialize.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(_MATERIALIZER.format(ending=_CREATES_TASKS), encoding="utf-8")
    (task.dir / "artifacts/plan.json").write_text("{}\n", encoding="utf-8")
    task.leave("DONE")

    task.finalize(agent_did=_LOCK_TAKEN_OVER)

    assert not script.with_name("ran-on").exists()
    assert task.queue_line == f"- [ ] {task.task_id}"


# ---------------------------------------------------------------------------
# The queue marker of a closed task
# ---------------------------------------------------------------------------


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize(("state", "stale_marker"), [("DONE", "A"), ("WONT-DO", "A"), ("DONE", "B")])
def test_the_queue_marker_of_a_closed_task_is_brought_to_x(document_task, state, stale_marker):
    _set_marker(document_task, stale_marker)
    document_task.leave(state)

    document_task.finalize()

    assert document_task.section("State") == state
    assert document_task.queue_line == f"- [x] {document_task.task_id}"


# ---------------------------------------------------------------------------
# The plan of a PM task
# ---------------------------------------------------------------------------

_MATERIALIZER = """\
import pathlib, sys
pathlib.Path(__file__).with_name("ran-on").write_text(sys.argv[1], encoding="utf-8")
{ending}
"""
_CREATES_TASKS = 'print("[pm-materialize] Tasks created: 1")'
_REFUSES = 'sys.exit("message: the plan has a cycle")'


@pytest.mark.rule("PM-11")
@pytest.mark.parametrize(
    ("role", "state", "materializer", "runs", "after"),
    [
        pytest.param("pm", "DONE", _CREATES_TASKS, True, ("DONE", "x"), id="plan became tasks"),
        pytest.param("pm", "DONE", _REFUSES, True, ("BLOCKED", "B"), id="plan refused"),
        pytest.param("pm", "WONT-DO", _REFUSES, False, ("WONT-DO", "x"), id="PM task not DONE"),
        pytest.param("tester", "DONE", _REFUSES, False, ("DONE", "x"), id="other role"),
    ],
)
def test_the_plan_of_a_done_pm_task_is_materialized_before_the_queue_marker_is_written(
    two_project_root, tmp_path, role, state, materializer, runs, after
):
    task = EndedTask(two_project_root, tmp_path, role=role)
    script = two_project_root / "pm-agent/pm_materialize.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(_MATERIALIZER.format(ending=materializer), encoding="utf-8")
    requirement = task.project / "requirements/v1.0.0.md"
    requirement.parent.mkdir(exist_ok=True)
    requirement.write_text("# v1.0.0\n\n## Status\nrunning\n\n## Target Version\nv1.0.0\n", encoding="utf-8")
    with (task.dir / "README.md").open("a", encoding="utf-8") as readme:
        readme.write(f"\n## Inputs\n- {requirement}\n")
    plan = task.dir / "artifacts/plan.json"
    plan.write_text("{}\n", encoding="utf-8")
    task.leave(state)

    task.finalize()

    ran_on = script.with_name("ran-on")
    assert (ran_on.read_text(encoding="utf-8") if ran_on.exists() else None) == (str(plan) if runs else None)
    assert (task.section("State"), task.queue_line[3]) == after


# ---------------------------------------------------------------------------
# The usage-limit requeues of a task
# ---------------------------------------------------------------------------


@pytest.mark.rule("PROV-05")
@pytest.mark.parametrize(("moved", "cycles"), [(True, 0), (False, 1)], ids=["it moved", "it did not move"])
def test_a_task_its_agent_moved_meets_its_next_usage_limit_free_of_charge(document_task, moved, cycles):
    used_up = "\n## Usage Limit Requeue\ncount: 3\nlimit: 3\nsignature: none\nresumes_at: none\n"
    document_task.leave("WAITING" if moved else "WORKING", more=used_up)
    if moved:
        document_task.finalize()
        text = document_task.status.read_text(encoding="utf-8")
        document_task.status.write_text(text.replace("## State\nWAITING", "## State\nWORKING"), encoding="utf-8")
    set_stub_mode(document_task.control, "usage-limit")

    document_task.finalize(agent_did='echo "Do the task." > "$WORK/body"; call_provider')

    assert document_task.outcome == ("BACKLOG", "no", " ")
    counted = re.search(r"^count: (\d+)$", document_task.section("Zero Progress"), re.MULTILINE)
    assert (int(counted[1]) if counted else 0) == cycles
