"""Tests of scripts/lib/block_record.sh: the Block Record entry points a wake block site calls."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.overwatch import block_record
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

STATUS = """# Status

## Role
CODER

## State
BLOCKED

## Blockers
none
"""


@pytest.fixture
def status(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "status.md"
    path.write_text(STATUS, encoding="utf-8")
    return path


def _call(tmp_path: pathlib.Path, script: str) -> BashResult:
    """Run *script* in a strict shell with the library loaded and ``$STATUS`` the task's status.md."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "root"),
            "KANBAN_ROOT": str(tmp_path / "root"),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "STATUS": str(tmp_path / "status.md"),
        },
    )
    return run_bash(tmp_path, f"set -euo pipefail\nsource scripts/lib/block_record.sh\n{script}", base_env=env)


@pytest.mark.rule("BLOCK-02")
def test_two_blocks_of_a_task_leave_one_record_with_the_last_code(status: pathlib.Path, tmp_path: pathlib.Path):
    result = _call(
        tmp_path,
        """
        block_record_write "$STATUS" zero_progress CODER
        block_record_write "$STATUS" per_task_timeout CODER "worktree=gone" "branch=ai_feature/add login" "ahead=2"
        block_record_field "$STATUS" reason_code
        """,
    )

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.splitlines()[-1] == "per_task_timeout"
    text = status.read_text(encoding="utf-8")
    assert text.startswith(STATUS)
    assert text.count("## Block Record") == 1
    record = block_record.load_block_record(status)
    assert (record.reason_code, record.owner_role) == ("per_task_timeout", "CODER")
    assert record.evidence == "worktree=gone; branch=ai_feature/add login; ahead=2"


@pytest.mark.rule("BLOCK-02")
def test_an_unknown_code_is_refused_with_exit_1_and_writes_nothing(status: pathlib.Path, tmp_path: pathlib.Path):
    result = _call(tmp_path, 'block_record_write "$STATUS" ran_out_of_ideas CODER')

    assert (result.returncode, result.stdout) == (1, "")
    refusal = parse_error_contract(result.stderr)
    assert refusal and all(refusal[part] for part in ("error", "message", "remedy")), result.stderr
    assert "ran_out_of_ideas" in refusal["message"]
    assert status.read_text(encoding="utf-8") == STATUS


@pytest.mark.rule("BLOCK-02")
def test_the_code_a_block_site_asks_for_names_its_own_cause(
    status: pathlib.Path, tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    result = _call(
        tmp_path,
        f"""
        block_record_worktree_failure_code "{throwaway_repo.tree}" no-such-branch
        block_record_worktree_failure_code "{throwaway_repo.tree}" ai_main
        block_record_zero_progress_code "{status.parent}"
        """,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["source_branch_missing", "worktree_create_failed", "zero_progress"]
