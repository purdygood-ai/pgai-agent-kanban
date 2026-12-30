"""Tests of ``pgai_agent_kanban/overwatch/block_record.py``: the one record of why a task is blocked."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.overwatch import block_record

STATUS = """\
# Status

## Task
CODER-20260115-001-first

## State
BLOCKED

## Summary
Half done.

## Blockers
none
"""

#: The closed list, as the reason_code table of docs/overwatch.md gives it.
REASON_CODES = """
    per_task_timeout provider_refusal zero_progress transient_api_error gate_merge_not_found gate_dirty_worktree
    gate_empty_commit worktree_create_failed ship_policy_halt missing_readme invalid_assignment
    invalid_effort_config invalid_state branch_prefix_failed workflow_type_unparseable plugin_load_failed
    source_branch_missing gate_merge_evidence_not_found agent_operator_data_action
    agent_transient_provider_error agent_unclassified
""".split()

FIRST_BLOCK = "2026-01-15T10:00:00+00:00"
SECOND_BLOCK = "2026-01-15T11:00:00+00:00"
THIRD_BLOCK = "2026-01-15T12:00:00+00:00"


@pytest.fixture
def status(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "status.md"
    path.write_text(STATUS, encoding="utf-8")
    return path


def _run(*args: object) -> int:
    return block_record.main([str(arg) for arg in args])


def _block(status: pathlib.Path, reason_code: str, at: str) -> None:
    assert _run("write", "--now", at, status, reason_code, "CODER") == 0


def _requeue(status: pathlib.Path, reason_code: str) -> None:
    """Return the task to BACKLOG, as triage does: count the requeue, then move the state."""
    assert _run("update", status, "--record-requeue", reason_code) == 0
    status.write_text(status.read_text(encoding="utf-8").replace("\nBLOCKED\n", "\nBACKLOG\n"), encoding="utf-8")


def _record(status: pathlib.Path) -> dict[str, object]:
    """The fields of the one Block Record *status* must hold."""
    assert status.read_text(encoding="utf-8").count("## Block Record") == 1
    record = block_record.load_block_record(status)
    assert record is not None
    return record.as_dict()


@pytest.mark.rule("BLOCK-02")
def test_the_codes_command_lists_the_closed_vocabulary(capsys: pytest.CaptureFixture[str]):
    assert _run("codes") == 0
    assert sorted(capsys.readouterr().out.split()) == sorted(REASON_CODES)


@pytest.mark.rule("BLOCK-02")
def test_every_listed_code_is_stored_in_the_tasks_one_record(status: pathlib.Path):
    stored = []
    for code in REASON_CODES:
        _block(status, code, FIRST_BLOCK)
        stored.append(_record(status)["reason_code"])
    assert stored == REASON_CODES


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("write", "STATUS", "ran_out_of_ideas", "CODER"), id="block-with-an-unknown-code"),
        pytest.param(("write", "STATUS", "", "CODER"), id="block-with-no-code"),
        pytest.param(("write", "STATUS", "zero_progress", "XX"), id="block-with-an-unknown-owner-role"),
        pytest.param(("update", "STATUS", "--record-requeue", "ran_out_of_ideas"), id="requeue-with-an-unknown-code"),
    ],
)
def test_a_code_outside_the_list_is_refused_and_writes_nothing(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], args: tuple[str, ...]
):
    _block(status, "zero_progress", FIRST_BLOCK)
    before = status.read_bytes()

    code = _run(*(status if arg == "STATUS" else arg for arg in args))

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    refusal = parse_error_contract(captured.err)
    assert refusal and all(refusal[part] for part in ("error", "message", "remedy")), captured.err
    assert status.read_bytes() == before


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize("role", ["CODER", "WRITER", "TESTER", "CM", "PM", "PO"])
def test_a_task_of_every_role_with_a_queue_gets_a_record_naming_its_role(status: pathlib.Path, role: str):
    assert _run("write", "--now", FIRST_BLOCK, status, "invalid_assignment", role.lower()) == 0

    assert (_record(status)["owner_role"], _record(status)["reason_code"]) == (role, "invalid_assignment")


@pytest.mark.rule("BLOCK-02")
def test_a_code_outside_the_list_is_refused_when_the_record_is_written_with_the_state():
    with pytest.raises(block_record.BlockRecordError):
        block_record.render_block_record(STATUS, "ran_out_of_ideas", "CODER", now=FIRST_BLOCK)


@pytest.mark.rule("BLOCK-03")
def test_a_requeue_and_a_new_block_keep_the_history_and_name_the_new_reason(status: pathlib.Path):
    _block(status, "per_task_timeout", FIRST_BLOCK)
    assert _run("update", status, "--bump-attempts", "--cooldown-until", THIRD_BLOCK, "--resume", "branch") == 0
    _requeue(status, "per_task_timeout")
    _block(status, "zero_progress", SECOND_BLOCK)
    _requeue(status, "zero_progress")
    _block(status, "gate_dirty_worktree", THIRD_BLOCK)

    assert _record(status) == {
        "reason_code": "gate_dirty_worktree",
        "owner_role": "CODER",
        "attempts": 1,
        "first_blocked_at": FIRST_BLOCK,
        "last_blocked_at": THIRD_BLOCK,
        "cooldown_until": THIRD_BLOCK,
        "evidence": "none",
        "resume": "branch",
        "requeues": 2,
        "requeue_reasons": "per_task_timeout, zero_progress",
    }


@pytest.mark.rule("BLOCK-03")
@pytest.mark.parametrize(
    ("good", "damaged"),
    [("attempts: 0", "attempts: a few"), ("cooldown_until: none\n", ""), ("resume: fresh", "resume: maybe")],
    ids=["attempts-not-a-number", "a-line-lost", "unknown-resume-mode"],
)
def test_a_damaged_field_costs_a_new_block_none_of_the_history(status: pathlib.Path, good: str, damaged: str):
    _block(status, "per_task_timeout", FIRST_BLOCK)
    _requeue(status, "per_task_timeout")
    text = status.read_text(encoding="utf-8")
    assert good in text
    status.write_text(text.replace(good, damaged), encoding="utf-8")

    _block(status, "zero_progress", SECOND_BLOCK)

    record = _record(status)
    assert (record["first_blocked_at"], record["requeues"], record["requeue_reasons"]) == (
        FIRST_BLOCK,
        1,
        "per_task_timeout",
    )


@pytest.mark.rule("BLOCK-03")
def test_a_new_block_epoch_keeps_the_requeues(status: pathlib.Path):
    _block(status, "per_task_timeout", FIRST_BLOCK)
    _requeue(status, "per_task_timeout")
    _block(status, "zero_progress", SECOND_BLOCK)

    assert _run("update", status, "--restart-epoch") == 0

    record = _record(status)
    assert (record["requeues"], record["requeue_reasons"]) == (1, "per_task_timeout")


@pytest.mark.rule("BLOCK-03")
def test_the_removal_at_the_end_of_a_task_takes_the_record_and_nothing_else(status: pathlib.Path):
    _block(status, "per_task_timeout", FIRST_BLOCK)
    assert _run("remove", status) == 0
    assert status.read_text(encoding="utf-8") == STATUS


@pytest.mark.rule("BLOCK-11")
def test_the_removal_at_the_end_of_a_task_closes_its_blocked_interval(two_project_root: pathlib.Path):
    project = two_project_root / "projects" / "project-a"
    status = project / "tasks" / "CODER-20260115-001-first" / "status.md"
    status.parent.mkdir()
    status.write_text(STATUS, encoding="utf-8")
    _block(status, "per_task_timeout", FIRST_BLOCK)

    assert _run("remove", status) == 0

    lines = (project / "metrics" / "blocked-intervals.jsonl").read_text(encoding="utf-8").splitlines()
    source = "task:CODER-20260115-001-first"
    assert [(entry["kind"], entry["source"]) for entry in map(json.loads, lines)] == [
        ("block-start", source),
        ("block-end", source),
    ]
