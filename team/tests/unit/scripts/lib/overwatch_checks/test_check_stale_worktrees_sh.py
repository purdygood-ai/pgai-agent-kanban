"""Tests of team/scripts/lib/overwatch-checks/check-stale-worktrees.sh: whose worktree it removes."""

from __future__ import annotations

import os
import pathlib
import time

import pytest

from pgai_agent_kanban.discovery.items import bug_severity
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_TASK = "CODER-20260101-001-example"
_CHECK = "scripts/lib/overwatch-checks/check-stale-worktrees.sh"
_DAY = 24 * 60 * 60


@pytest.fixture
def project(two_project_root, throwaway_repo) -> pathlib.Path:
    """A project over the test's repository, with an empty task folder."""
    folder = add_registered_project(two_project_root, _PROJECT)
    (folder / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\n", encoding="utf-8"
    )
    (folder / "tasks" / _TASK).mkdir()
    return folder


@pytest.fixture
def worktree(tmp_path, throwaway_repo) -> pathlib.Path:
    """The task's clean worktree, its branch fully on main, last changed eight days ago."""
    path = tmp_path / "worktrees" / _TASK
    throwaway_repo.git("worktree", "add", "-q", "-b", f"feature/{_TASK}", str(path))
    _age(path, days=8)
    return path


def _age(path: pathlib.Path, *, days: int) -> None:
    changed = time.time() - days * _DAY
    os.utime(path, (changed, changed))


def _set_state(project: pathlib.Path, state: str) -> pathlib.Path:
    status = project / "tasks" / _TASK / "status.md"
    status.write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    return status


def _run_check(tmp_path: pathlib.Path, project: pathlib.Path, script: str = f"bash {_CHECK}") -> None:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, script, base_env=env)
    assert result.returncode == 0, result.stderr


@pytest.mark.rule("OVW-15")
@pytest.mark.parametrize(
    ("state", "kept"),
    [("DONE", False), ("WONT-DO", False), ("BLOCKED", True), ("WORKING", True), ("BACKLOG", True), ("WAITING", True)],
)
def test_only_a_finished_tasks_old_worktree_is_removed(tmp_path, project, worktree, state, kept):
    _set_state(project, state)

    _run_check(tmp_path, project)

    assert worktree.exists() is kept


@pytest.mark.rule("OVW-15")
def test_a_finished_tasks_worktree_younger_than_the_threshold_is_kept(tmp_path, project, worktree):
    _set_state(project, "DONE")
    _age(worktree, days=6)

    _run_check(tmp_path, project)

    assert worktree.exists()


@pytest.mark.rule("OVW-15")
def test_a_task_requeued_after_the_scan_keeps_its_worktree(tmp_path, project, worktree):
    status = _set_state(project, "DONE")
    # The requeue lands between the scan and the repair that takes the repo lock.
    script = f"""
        source scripts/lib/overwatch_protocol.sh; source {_CHECK}
        eval "real_$(declare -f overwatch_halt_first_fix)"
        overwatch_halt_first_fix() {{
            sed -i s/DONE/BACKLOG/ {status}
            real_overwatch_halt_first_fix "$@"
        }}
        overwatch_check_stale_worktrees"""

    _run_check(tmp_path, project, script)

    assert "BACKLOG" in status.read_text(encoding="utf-8")
    assert worktree.exists()


@pytest.mark.rule("OVW-15")
def test_the_old_worktree_of_a_task_whose_state_cannot_be_read_is_kept(tmp_path, project, worktree):
    assert not (project / "tasks" / _TASK / "status.md").exists()

    _run_check(tmp_path, project)

    assert worktree.exists()


@pytest.mark.rule("OVW-15", "OVW-27")
def test_a_finished_tasks_worktree_carrying_commits_is_kept_and_reported_once_as_medium(
    tmp_path, project, worktree, throwaway_repo
):
    _set_state(project, "DONE")
    (worktree / "work.txt").write_text("unmerged work\n", encoding="utf-8")
    throwaway_repo.git("-C", str(worktree), "add", "work.txt")
    throwaway_repo.git("-C", str(worktree), "commit", "-q", "-m", "unmerged work")
    _age(worktree, days=8)
    (project / "bugs").mkdir(exist_ok=True)

    _run_check(tmp_path, project)
    _run_check(tmp_path, project)

    assert worktree.exists()
    [bug] = [path for path in (project / "bugs").glob("BUG-*.md") if _TASK in path.read_text(encoding="utf-8")]
    assert bug_severity(str(bug)) == "medium"
