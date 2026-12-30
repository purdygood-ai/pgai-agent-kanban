"""Tests of team/scripts/reset.sh."""

from __future__ import annotations

import dataclasses
import pathlib

import pytest

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import BRANCH, ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash


@dataclasses.dataclass(frozen=True)
class Board:
    """A project with one CODER task and a dev tree."""

    parent: pathlib.Path
    sandbox: ArchiveSandbox
    repo: ThrowawayRepo
    task: pathlib.Path

    @property
    def branch(self) -> str:
        return f"ai_feature/{self.task.name}"

    @property
    def worktree(self) -> pathlib.Path:
        """Where the wake keeps the task's worktree."""
        return self.parent / "worktrees" / self.sandbox.project / self.task.name

    def worktree_repo(self) -> ThrowawayRepo:
        """The worktree, to run git and commit in."""
        return ThrowawayRepo(self.worktree, self.repo.remote)

    def commit_on_the_feature_branch(self) -> str:
        """Create the task's feature branch with one commit no other branch has; its hash."""
        self.repo.git("switch", "-q", "-c", self.branch)
        commit = self.repo.commit("work.txt", "work\n")
        self.repo.git("switch", "-q", BRANCH)
        return commit

    def branches(self) -> dict[str, str]:
        """Every local branch with its tip."""
        lines = self.repo.git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads").splitlines()
        return dict(line.split() for line in lines)

    def resume_mode(self) -> str | None:
        """The body of the task's ``## Resume Mode`` section, None without one."""
        parts = (self.task / "status.md").read_text(encoding="utf-8").split("\n## Resume Mode\n", 1)
        return parts[1].split("\n## ", 1)[0].strip() if len(parts) == 2 else None

    def is_pending(self) -> bool:
        """True when the task is back in BACKLOG with an open queue marker."""
        status = (self.task / "status.md").read_text(encoding="utf-8")
        queue = self.sandbox.queue_file("coder").read_text(encoding="utf-8")
        return "\n## State\nBACKLOG\n" in status and f"\n- [ ] {self.task.name}\n" in queue

    def reset(self, arguments: str = "") -> BashResult:
        env = build_scrubbed_env(
            home_dir=self.parent,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.sandbox.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.parent / "temp"),
                "PGAI_WORKTREE_BASE": str(self.parent / "worktrees"),
            },
        )
        command = f"bash scripts/reset.sh --project {self.sandbox.project} --key {self.task.name} {arguments}"
        return run_bash(self.parent, command, base_env=env)


def _board(tmp_path: pathlib.Path, repo: ThrowawayRepo, state: str, marker: str) -> Board:
    sandbox = ArchiveSandbox(tmp_path)
    (sandbox.root / "projects.cfg").write_text(
        f"[project:{sandbox.project}]\npriority=1\nenabled=true\n", encoding="utf-8"
    )
    with (sandbox.project_root / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"dev_tree_path = {repo.tree}\nbranch_prefix = ai_\n")
    task = sandbox.add_task(sandbox.task_id("CODER", 1), state)
    sandbox.add_queue_line("coder", task.name, marker=marker)
    return Board(tmp_path, sandbox, repo, task)


@pytest.fixture
def board(tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo) -> Board:
    """A board whose task is BLOCKED."""
    return _board(tmp_path, throwaway_repo, "BLOCKED", "B")


@pytest.mark.rule("TASK-13")
@pytest.mark.parametrize("arguments", ["", "--force --discard-branch"])
def test_a_working_task_is_refused_with_nothing_changed(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, arguments: str
) -> None:
    board = _board(tmp_path, throwaway_repo, "WORKING", "A")
    board.commit_on_the_feature_branch()
    before = (board.sandbox.snapshot(), board.branches())

    result = board.reset(arguments)

    assert result.returncode == 2, result.stderr
    assert (board.sandbox.snapshot(), board.branches()) == before


@pytest.mark.rule("TASK-13")
@pytest.mark.parametrize("left_behind", ["branch only", "dev tree detached at its tip", "worktree"])
def test_an_unmerged_feature_branch_is_kept_and_the_task_resumes_from_it(board: Board, left_behind: str) -> None:
    tip = board.commit_on_the_feature_branch()
    if left_behind == "worktree":
        board.repo.git("worktree", "add", "-q", str(board.worktree), board.branch)
    elif left_behind == "dev tree detached at its tip":
        board.repo.git("switch", "-q", "--detach", board.branch)

    result = board.reset("--force" if left_behind == "worktree" else "")

    assert result.returncode == 0, result.stderr
    assert board.branches()[board.branch] == tip
    assert (board.is_pending(), board.resume_mode()) == (True, "branch")
    assert not board.worktree.exists()


@pytest.mark.rule("TASK-13")
def test_discard_branch_deletes_the_unmerged_branch_and_the_task_starts_over(board: Board) -> None:
    board.commit_on_the_feature_branch()

    result = board.reset("--discard-branch")

    assert result.returncode == 0, result.stderr
    assert list(board.branches()) == [BRANCH]
    assert (board.is_pending(), board.resume_mode()) == (True, None)


@pytest.mark.rule("TASK-13")
def test_a_merged_feature_branch_is_deleted_and_the_task_starts_over(board: Board) -> None:
    board.commit_on_the_feature_branch()
    board.repo.git("merge", "-q", "--no-ff", "-m", "merge", board.branch)

    result = board.reset()

    assert result.returncode == 0, result.stderr
    assert list(board.branches()) == [BRANCH]
    assert (board.is_pending(), board.resume_mode()) == (True, None)


@pytest.mark.rule("TASK-13")
@pytest.mark.parametrize("feature_branch", ["without own commits", "moved elsewhere"])
def test_a_forced_reset_keeps_the_commits_only_a_detached_worktree_holds(board: Board, feature_branch: str) -> None:
    if feature_branch == "moved elsewhere":
        board.commit_on_the_feature_branch()
    else:
        board.repo.git("branch", board.branch)
    tip = board.branches()[board.branch]
    board.repo.git("worktree", "add", "-q", "--detach", str(board.worktree), BRANCH)
    detached = board.worktree_repo().commit("detached.txt", "detached\n")

    result = board.reset("--force")

    assert result.returncode == 0, result.stderr
    assert not board.worktree.exists()
    branches = board.branches()
    assert detached in branches.values()
    assert branches[board.branch] == (tip if feature_branch == "moved elsewhere" else detached)
    assert board.resume_mode() == "branch"


@pytest.mark.rule("TASK-13")
def test_a_forced_reset_saves_uncommitted_work_as_a_patch_that_restores_it(board: Board) -> None:
    board.commit_on_the_feature_branch()
    board.repo.git("worktree", "add", "-q", str(board.worktree), board.branch)
    (board.worktree / "base.txt").write_text("changed\n", encoding="utf-8")
    (board.worktree / "new.txt").write_text("new\n", encoding="utf-8")

    result = board.reset("--force")

    assert result.returncode == 0, result.stderr
    assert not board.worktree.exists()
    board.repo.git("apply", str(board.task / "artifacts/block-evidence/dirty.patch"))
    restored = [(board.repo.tree / name).read_text(encoding="utf-8") for name in ("base.txt", "new.txt")]
    assert restored == ["changed\n", "new\n"]


@pytest.mark.rule("TASK-13")
def test_a_forced_reset_stops_before_removing_work_it_cannot_save(board: Board) -> None:
    board.commit_on_the_feature_branch()
    board.repo.git("worktree", "add", "-q", str(board.worktree), board.branch)
    too_big = board.worktree / "big.bin"
    too_big.write_bytes(b"x" * (6 * 1024 * 1024))
    before = (board.sandbox.snapshot(), board.branches())

    result = board.reset("--force")

    assert result.returncode == 1, result.stderr
    assert "reset.uncommitted_not_saved" in result.stderr
    assert too_big.exists()
    assert (board.sandbox.snapshot(), board.branches()) == before


@pytest.mark.rule("TASK-13")
def test_a_patch_of_uncommitted_work_saved_earlier_survives_a_reset(board: Board) -> None:
    evidence = board.task / "artifacts/block-evidence"
    evidence.mkdir()
    (evidence / "dirty.patch").write_text("saved work\n", encoding="utf-8")
    (board.task / "artifacts/report.md").write_text("old report\n", encoding="utf-8")

    result = board.reset()

    assert (result.returncode, board.is_pending()) == (0, True), result.stderr
    assert (evidence / "dirty.patch").read_text(encoding="utf-8") == "saved work\n"
    assert not (board.task / "artifacts/report.md").exists()
