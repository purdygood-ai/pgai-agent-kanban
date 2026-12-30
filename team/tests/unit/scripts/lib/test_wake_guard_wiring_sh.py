"""Tests of ``scripts/lib/wake_guard_wiring.sh``: which roles a dispatch puts behind the git wrapper."""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.wake_task import WakeTask

# What a role's session does with git once the dispatch has set its environment.
PUSH = 'git -C "$TREE" push -q origin "HEAD:refs/heads/by-$AGENT" 2> /dev/null || true'


@pytest.fixture
def task(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> WakeTask:
    """A task beside a repository whose remote lies outside every temp root, so the wrapper has a push to refuse."""
    task = WakeTask(two_project_root, tmp_path)
    task.set_kanban_cfg(f"[paths]\ntmp_root = {tmp_path / 'configured-temp'}\n")
    return task


def _refused_roles(task: WakeTask) -> list[str]:
    """The role of each refused call in the task's own log."""
    log = task.dir / "logs/git-boundary-guard.jsonl"
    return [json.loads(line)["role"] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _pushed_branches(repo: ThrowawayRepo) -> set[str]:
    """The branches the remote got after the repository was made."""
    return set(repo.remote_git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads").split()) - {"ai_main"}


@pytest.mark.rule("GIT-01")
def test_every_role_but_cm_gets_the_git_wrapper(task: WakeTask, throwaway_repo: ThrowawayRepo):
    script = f"""
source scripts/lib/wake_agents.sh
session() {{ wd_install_git_boundary_guard; echo "session: $AGENT $(command -v git)"; {PUSH}; }}
for AGENT in $WAKE_VALID_AGENTS; do ( in_task session ); done
"""

    result = task.run(script, TREE=str(throwaway_repo.tree))

    sessions = [line.split() for line in result.stdout.splitlines() if line.startswith("session: ")]
    git_of = {role: pathlib.Path(git) for _, role, git in sessions}
    assert {"pm", "coder", "writer", "tester", "cm"} <= set(git_of)
    assert [role for role, git in git_of.items() if git.parent.name != "git-guard"] == ["cm"]
    assert _refused_roles(task) == [role for role in git_of if role != "cm"]
    assert _pushed_branches(throwaway_repo) == {"by-cm"}


@pytest.mark.rule("GIT-01")
def test_a_dispatched_session_runs_behind_the_git_wrapper(task: WakeTask, throwaway_repo: ThrowawayRepo):
    script = f"""
_wd_run_provider_with_telemetry_safeguard_retry() {{ {PUSH}; }}  # the session, in place of the provider call
in_task wd_invoke_task
"""

    task.run(script, TREE=str(throwaway_repo.tree))

    assert _refused_roles(task) == [task.role]
    assert _pushed_branches(throwaway_repo) == set()
