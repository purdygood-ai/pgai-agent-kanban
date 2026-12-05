"""
test_wake_requeue_keeps_committed_branch.py
===========================================
The wake's other requeues -- a transient-error retry
(handle_working_after_exit, wake_lifecycle.sh), a usage-limit pause
(wake_record_usage_limit_pause, wake_provider_pause.sh) and a zero-progress
requeue (zero_progress_advance_or_escalate, overwatch_protocol.sh) -- keep
the commits an interrupted session made: each records resume mode branch
through wd_record_branch_resume_if_committed (wake_task_budget.sh) when the
task's feature branch holds commits of its own, so the next dispatch's
worktree stage attaches that branch instead of deleting it. A branch with no
commits of its own stays fresh and is re-created from the source branch.

Each case runs the real requeue function, the finalize teardown and the
real worktree stage in one bash process against a throwaway git repository
and a sandbox kanban root under pytest's tmp_path (the harness of
test_wake_budget_stop_keeps_feature_branch.py). No provider runs.

Naming: function names describe behaviour under test, never bug IDs or task
IDs (roles/TESTER.md "Test Authoring Guidelines").
"""

from __future__ import annotations

import pathlib
import textwrap

import pytest

from pgai_agent_kanban.overwatch.block_record import load_block_record
from tests.unit.test_wake_budget_stop_keeps_feature_branch import (
    _budget_stop_then_prep,
    _dispatched,
    _explain,
    _section,
)
from tests.unit.test_worktree_resume_branch import (
    _FEATURE_BRANCH,
    _LIB,
    _RC_BRANCH,
    _assert_branch_recreated_from_rc,
    _assert_no_branch_delete_or_create,
    _git,
    _git_calls,
    _make_sandbox,
)

_TEARDOWN = 'teardown_task_worktree "$task_id" "$_canonical_dev_tree_path" >/dev/null 2>&1 || true\n'

#: Bash for each requeue path, run where the stopped session's finalize would run it.
_REQUEUES = {
    "zero-progress": textwrap.dedent(f"""\
        source '{_LIB}/overwatch_protocol.sh'
        echo "STATE=$(zero_progress_advance_or_escalate "$task_id" "$task_status" \\
            clean_exit_no_progress "agent exited without moving task state" wake.test.zero-progress-cap)"
        """),
    "usage-limit": textwrap.dedent(f"""\
        source '{_LIB}/overwatch_protocol.sh'
        source '{_LIB}/wake_provider_pause.sh'
        ACTIVE_PROVIDER=claude; USAGE_LIMIT_PAUSE_SECONDS=60
        echo "Claude usage limit reached." >> "$LOG_FILE"
        echo "STATE=$(wake_record_usage_limit_pause "$task_id" "$task_status" "$LOG_FILE")"
        """),
    "transient": textwrap.dedent(f"""\
        source '{_LIB}/overwatch_protocol.sh'
        source '{_LIB}/wake_lifecycle.sh'
        echo "API Error: 529 overloaded_error" >> "$LOG_FILE"
        echo "STATE=$(handle_working_after_exit "$task_id" "$task_status" "$LOG_FILE" 1)"
        """),
}


def _requeue_then_prep(sb, path: str):
    return _budget_stop_then_prep(sb, budget_stop=False, between=_REQUEUES[path] + _TEARDOWN)


@pytest.mark.parametrize("path", sorted(_REQUEUES))
def test_a_requeue_after_committed_work_attaches_the_feature_branch_at_its_tip(tmp_path: pathlib.Path, path) -> None:
    commits = 2
    sb = _make_sandbox(tmp_path, feature_commits=commits)
    _dispatched(sb)
    tip_before = _git(sb.repo, "rev-parse", _FEATURE_BRANCH)

    result = _requeue_then_prep(sb, path)

    expected = "BLOCKED" if path == "transient" else "BACKLOG"
    assert result.returncode == 0 and f"STATE={expected}\n" in result.stdout, _explain(result)
    assert "FINAL=[]" in result.stdout and f"PATH_OUT=[{sb.worktree}]" in result.stdout, _explain(result)
    assert _git(sb.worktree, "rev-parse", "HEAD") == tip_before, _explain(result)
    assert _git(sb.repo, "rev-list", "--count", f"{_RC_BRANCH}..{_FEATURE_BRANCH}") == str(commits)
    _assert_no_branch_delete_or_create(sb)
    record = load_block_record(sb.status)
    text = sb.status.read_text(encoding="utf-8")
    assert (record.resume if record else _section(text, "Resume Mode")) == "branch", text


@pytest.mark.parametrize("path", sorted(_REQUEUES))
def test_a_requeue_whose_branch_holds_no_commits_of_its_own_stays_fresh(tmp_path: pathlib.Path, path) -> None:
    sb = _make_sandbox(tmp_path, feature_commits=0)
    _git(sb.repo, "branch", _FEATURE_BRANCH, _RC_BRANCH)
    _dispatched(sb)

    result = _requeue_then_prep(sb, path)

    assert result.returncode == 0 and "FINAL=[]" in result.stdout, _explain(result)
    text = sb.status.read_text(encoding="utf-8")
    record = load_block_record(sb.status)
    assert (record.resume if record else _section(text, "Resume Mode") or "fresh") == "fresh", text
    assert ["-C", str(sb.repo), "branch", "-D", _FEATURE_BRANCH] in _git_calls(sb)
    _assert_branch_recreated_from_rc(sb)
