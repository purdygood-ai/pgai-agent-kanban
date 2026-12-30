"""Tests of team/scripts/lib/overwatch-checks/check-transient-api-error.sh: the block it records at the retry ceiling."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.discovery.items import bug_severity
from pgai_agent_kanban.overwatch.block_record import load_block_record
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_TASK = "CODER-20260101-001-example"
_PROVIDER_ERROR = "API Error: 529 overloaded_error: Overloaded\n"
_STATUS = """# Status

## State
BLOCKED

## Summary
Stopped.

## Blockers
none

## Needs Human
no

## Transient Retry
reason_code: transient_api_error
retry_count: 3
retry_limit: 3
provider: claude
last_error: overloaded
"""
_EARLIER_RECORD = """
## Block Record
reason_code: agent_transient_provider_error
owner_role: CODER
attempts: 0
first_blocked_at: 2026-01-01T12:00:00+00:00
last_blocked_at: 2026-01-01T12:00:00+00:00
cooldown_until: none
evidence: none
resume: fresh
requeues: 0
requeue_reasons: none
"""


@pytest.fixture
def status(two_project_root) -> pathlib.Path:
    """The status.md of a blocked task out of transient retries whose last dispatch ended on a provider error."""
    project = add_registered_project(two_project_root, _PROJECT)
    (project / "bugs").mkdir()
    batch_log = two_project_root / "logs/agents/coder-batch-example.log"
    batch_log.write_text(_PROVIDER_ERROR, encoding="utf-8")
    task = project / "tasks" / _TASK
    (task / "logs").mkdir(parents=True)
    (task / "README.md").write_text(f"# Task: {_TASK}\n\n## Role\nCODER\n", encoding="utf-8")
    returned = {
        "recorded_at": "2026-01-01T12:00:00Z",
        "event": "returned",
        "agent": "coder",
        "provider": "claude",
        "batch_log": str(batch_log),
        "offset_start": 0,
        "offset_end": len(_PROVIDER_ERROR),
        "exit_code": 1,
        "session_ids": [None],
    }
    (task / "logs/dispatch.jsonl").write_text(json.dumps(returned) + "\n", encoding="utf-8")
    with (project / "tasks/queues/coder_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write(f"- [B] {_TASK}\n")
    return task / "status.md"


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize(
    "earlier_record",
    [pytest.param("", id="no-record-yet"), pytest.param(_EARLIER_RECORD, id="record-of-another-reason")],
)
def test_a_task_at_the_retry_ceiling_carries_one_record_naming_the_transient_error(
    tmp_path, two_project_root, status, earlier_record
):
    status.write_text(_STATUS + earlier_record, encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-transient-api-error.sh", base_env=env)

    assert result.returncode == 0, result.stderr
    text = status.read_text(encoding="utf-8")
    assert "## State\nBLOCKED\n" in text
    assert "## Needs Human\nyes\n" in text
    assert text.count("## Block Record") == 1
    record = load_block_record(status)
    assert (record.reason_code, record.owner_role) == ("transient_api_error", "CODER")


@pytest.mark.rule("OVW-27")
def test_two_sweeps_over_a_task_at_the_retry_ceiling_leave_one_bug_rated_medium(tmp_path, two_project_root, status):
    status.write_text(_STATUS, encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    for _ in range(2):
        result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-transient-api-error.sh", base_env=env)
        assert result.returncode == 0, result.stderr

    bugs = two_project_root / "projects" / _PROJECT / "bugs"
    [bug] = [path for path in bugs.glob("BUG-*.md") if _TASK in path.read_text(encoding="utf-8")]
    assert bug_severity(str(bug)) == "medium"
