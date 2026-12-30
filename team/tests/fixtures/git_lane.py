"""
git_lane.py
===========
A ``Dispatch`` root (``dispatch_root.py``) whose project-a has a throwaway
repository as its dev tree, for a test of the branch and the checkout a
dispatch gives its agent.

    def test_a_task_gets_a_checkout(two_project_root, tmp_path, recording_shims, throwaway_repo):
        lane = GitLane(two_project_root, tmp_path, recording_shims, throwaway_repo, source="ai_rc/v0.2.0")
        lane.add_git_task("CODER-20260115-001-add-login")
        [worktree] = lane.dispatch("CODER-20260115-001-add-login")
        assert lane.head(worktree)[0] == "ai_feature/CODER-20260115-001-add-login"

``SETUP`` is the bash function ``setup_worktree <task>`` that ``dispatch``
and ``worktrees`` run, for a script that adds steps around it.
"""

from __future__ import annotations

import pathlib

from tests.fixtures.dispatch_root import Dispatch
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.throwaway_repo import ThrowawayRepo

_PROJECT = "project-a"

# One task's worktree stage in the frame its caller gives it; the last stdout line is the worktree's path.
SETUP = """\
setup_worktree() {
  local task_id="$1" SUBAGENT="${1%%-*}" role="${1%%-*}" role_reminder="" LAST_TASK_FINAL_STATE=""
  local task_readme="$TASKS_ROOT/$1/README.md" task_status="$TASKS_ROOT/$1/status.md" _chain_blocked_a_task=false
  local _task_feature_branch="" _task_worktree_path="" _task_workflow_type="" _task_source_branch=""
  local _canonical_dev_tree_path="$PP_dev_tree_path" _park_resting_branch=""
  SUBAGENT="${SUBAGENT,,}"
  wd_setup_task_worktree >&2
  printf '\\n%s\\n' "$_task_worktree_path"
}
"""


class GitLane(Dispatch):
    """A git project whose tasks start from the branch *source*."""

    def __init__(
        self,
        root: pathlib.Path,
        work: pathlib.Path,
        shims: RecordingShims,
        repo: ThrowawayRepo,
        *,
        source: str,
    ) -> None:
        super().__init__(root, work, shims)
        self.source = source
        self.repo = repo
        self.repo.git("branch", source)
        self.use_dev_tree(repo.tree)

    def use_dev_tree(self, tree: pathlib.Path, *, project: str = _PROJECT, prefix: str = "ai_") -> None:
        self.configure(project, workflow_type="release", branch_prefix=prefix, dev_tree_path=tree)

    def add_git_task(self, task_id: str, *, source: str | None = None, project: str = _PROJECT, **status: str) -> None:
        """Queue *task_id* to start from *source*, or from the lane's own source branch.

        *status* holds extra status.md sections (``_`` for a space).
        """
        self.add_task(
            task_id,
            project=project,
            readme={"Workflow Type": "release", "Source Branch": source or self.source},
            status={name.replace("_", " "): body for name, body in status.items()},
        )

    def advance(self, branch: str, *names: str) -> str:
        """Commit one file per name on *branch* in a tree of its own; the branch's new tip."""
        scratch = self.work / "scratch-tree"
        self.repo.git("worktree", "add", "-q", str(scratch), branch)
        for name in names:
            (scratch / name).write_text(f"{name}\n", encoding="utf-8")
            self.repo.git("-C", str(scratch), "add", name)
            self.repo.git("-C", str(scratch), "commit", "-q", "-m", name)
        self.repo.git("worktree", "remove", str(scratch))
        return self.tip(branch)

    def tip(self, branch: str) -> str:
        return self.repo.git("rev-parse", f"refs/heads/{branch}")

    def branches(self) -> dict[str, str]:
        """Every local branch and its tip."""
        lines = self.repo.git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads").splitlines()
        return dict(line.split() for line in lines)

    def dispatch(self, *task_ids: str) -> list[pathlib.Path]:
        """Run the worktree stage for each task in turn; the worktree each one got."""
        calls = "\n".join(f"setup_worktree {task_id}" for task_id in task_ids)
        return self.worktrees(calls)

    def worktrees(self, calls: str, **env: str) -> list[pathlib.Path]:
        result = self.run(f"{SETUP}{calls}", **env)
        found = [pathlib.Path(line) for line in result.stdout.splitlines() if line]
        assert found and all(path.is_absolute() and path.is_dir() for path in found), result.stderr
        return found

    def head(self, worktree: pathlib.Path) -> tuple[str, str]:
        """(checked-out branch or ``HEAD`` when detached, commit) of *worktree*."""
        return (
            self.repo.git("-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"),
            self.repo.git("-C", str(worktree), "rev-parse", "HEAD"),
        )
