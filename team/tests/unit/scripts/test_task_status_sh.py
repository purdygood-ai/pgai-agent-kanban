"""Tests of scripts/task-status.sh: what the wrapper passes on to the status writer and hands back."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

PROJECT = "project-a"
KEY = "CODER-20260115-001-add-login"
STATUS = """# Status

## Role
CODER

## State
{state}

## Summary
{summary}

## Artifacts
none
"""
SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "task-status.sh"


@pytest.fixture
def status(two_project_root: pathlib.Path) -> pathlib.Path:
    """The status.md of one WORKING task of the first project."""
    task = two_project_root / "projects" / PROJECT / "tasks" / KEY
    task.mkdir()
    (task / "status.md").write_text(STATUS.format(state="WORKING", summary="Half done."), encoding="utf-8")
    return task / "status.md"


def _write(root: pathlib.Path, tmp_path: pathlib.Path, state: str, summary: str) -> BashResult:
    """Run the script from a folder outside the kanban; *state* and *summary* reach it whole."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "NEW_STATE": state,
            "NEW_SUMMARY": summary,
        },
    )
    command = f'bash \'{SCRIPT}\' --project {PROJECT} --key {KEY} --state "$NEW_STATE" --summary "$NEW_SUMMARY"'
    return run_bash(tmp_path, command, base_env=env, cwd=tmp_path)


@pytest.mark.rule("TASK-01")
def test_the_script_passes_every_argument_on_unchanged(
    two_project_root: pathlib.Path, status: pathlib.Path, tmp_path: pathlib.Path
):
    summary = "Two  spaces, a * and a $HOME.\nSecond line."

    result = _write(two_project_root, tmp_path, " done ", summary)

    assert (result.returncode, result.stderr) == (0, "")
    assert status.read_text(encoding="utf-8") == STATUS.format(state="DONE", summary=summary)


@pytest.mark.rule("TASK-01")
def test_a_refusal_reaches_the_caller_on_stderr_with_exit_1(
    two_project_root: pathlib.Path, status: pathlib.Path, tmp_path: pathlib.Path
):
    before = status.read_bytes()

    result = _write(two_project_root, tmp_path, "COMPLETED", "All done.")

    assert (result.returncode, result.stdout) == (1, "")
    refusal = parse_error_contract(result.stderr)
    assert refusal and all(refusal[part] for part in ("error", "message", "remedy")), result.stderr
    assert "COMPLETED" in refusal["message"]
    assert status.read_bytes() == before
