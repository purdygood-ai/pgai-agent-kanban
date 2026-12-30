"""Tests of scripts/lib/cm/release_verification_retry.sh: a release whose verification did not finish."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.archive.apply import archive_deleted_task
from pgai_agent_kanban.cm.verification_retry import CASE_TESTER_BLOCKED, record_requeue
from tests.fixtures.ship_policy_sandbox import (
    PROJECT,
    TESTER_TASK,
    VERSION,
    ShipPolicyLane,
    build_lane,
    run_ship_policy,
    section,
)

_TRUNCATED = "# Status\n\n## Sta"


def _spend_the_requeue(lane: ShipPolicyLane) -> None:
    record_requeue(
        lane.project_root,
        VERSION,
        TESTER_TASK,
        case=CASE_TESTER_BLOCKED,
        cause="the suite runner could not start",
        requeued_by="cm-release",
        now="2026-01-15T12:00:00Z",
    )


def _set_state(lane: ShipPolicyLane, state: str) -> pathlib.Path:
    """Write the TESTER task's status.md; *state* is a State value, or a whole file that has none."""
    status = lane.project_root / "tasks" / TESTER_TASK / "status.md"
    status.write_text(state if "\n" in state else f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    return status


@pytest.mark.rule("SHIP-06")
@pytest.mark.parametrize("state", ["WORKING", "WONT-DO", pytest.param(_TRUNCATED, id="truncated-status")])
def test_a_state_without_a_row_ships_known_bugs_with_one_bug_that_quotes_it(tmp_path, state):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    status = _set_state(lane, state)
    result = run_ship_policy(tmp_path, lane)
    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "KNOWN-BUGS"
    (bug,) = (lane.project_root / "bugs").glob("BUG-*.md")
    text = bug.read_text(encoding="utf-8")
    assert str(status) in text
    if state != _TRUNCATED:
        assert state in text


@pytest.mark.rule("SHIP-05")
@pytest.mark.parametrize("state", ["BLOCKED", pytest.param("DONE", id="DONE-without-a-report")])
def test_verification_that_did_not_run_requeues_the_tester_task_once_and_ships_nothing(tmp_path, state):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    status = _set_state(lane, state)
    (lane.project_root / "tasks" / TESTER_TASK / "artifacts" / "report.md").unlink()
    queue = lane.project_root / "tasks" / "queues" / "tester_backlog.md"
    queue.parent.mkdir()
    queue.write_text(f"- [{'B' if state == 'BLOCKED' else 'x'}] {TESTER_TASK}\n", encoding="utf-8")
    notes = lane.notes_file.read_bytes()

    decisions = []
    for _ in range(2):
        result = run_ship_policy(tmp_path, lane, 'printf "\\n%s\\n" "$_SHIP_DECISION"')
        assert result.returncode == 0, result.stderr
        decisions.append(result.stdout.splitlines()[-1])
        assert task_status.section_value(status.read_text(encoding="utf-8"), "State") == "BACKLOG"
        assert queue.read_text(encoding="utf-8") == f"- [ ] {TESTER_TASK}\n"

    assert decisions == ["REQUEUE-VERIFICATION", "VERIFICATION-PENDING"]
    assert lane.notes_file.read_bytes() == notes
    assert not lane.halt_file.exists()


@pytest.mark.rule("SHIP-05", "SHIP-06")
@pytest.mark.parametrize("state", ["BLOCKED", pytest.param("DONE", id="DONE-without-a-report"), "WONT-DO"])
def test_after_the_requeue_an_unverified_release_ships_marked_with_one_inbox_entry(tmp_path, state):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    _set_state(lane, state)
    (lane.project_root / "tasks" / TESTER_TASK / "artifacts" / "report.md").unlink()
    _spend_the_requeue(lane)
    result = run_ship_policy(tmp_path, lane, "cm_verification_retry_after_ship")
    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    notes = lane.notes_file.read_text(encoding="utf-8")
    assert section(notes, "Status") == "NON-FUNCTIONAL"
    assert "Verification did not run" in section(notes, "Known Issues")
    inbox = (lane.project_root / "operator-inbox.md").read_text(encoding="utf-8")
    assert inbox.count("### INBOX-") == 1
    assert VERSION in inbox and TESTER_TASK in inbox


def _release_as_it_stands(lane: ShipPolicyLane) -> dict[str, object]:
    """What a re-run must leave alone: notes, release state, inbox, the TESTER task, HALT and the tags."""

    def text_of(path: pathlib.Path) -> bytes | None:
        return path.read_bytes() if path.is_file() else None

    task_dir = lane.project_root / "tasks" / TESTER_TASK
    tags = subprocess.run(["git", "-C", str(lane.repo), "tag", "--list"], check=True, capture_output=True, text=True)
    return {
        "notes": text_of(lane.notes_file),
        "release-state": text_of(lane.project_root / "release-state.md"),
        "inbox": text_of(lane.project_root / "operator-inbox.md"),
        "tester task": {
            str(path.relative_to(task_dir)): path.read_bytes() for path in task_dir.rglob("*") if path.is_file()
        },
        "halt": lane.halt_file.exists(),
        "tags": tags.stdout.split(),
    }


@pytest.mark.rule("SHIP-05")
def test_a_rerun_while_the_requeued_verification_is_open_changes_nothing_of_the_release(tmp_path):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    _set_state(lane, "BACKLOG")
    _spend_the_requeue(lane)
    before = _release_as_it_stands(lane)

    result = run_ship_policy(tmp_path, lane, 'printf "decision=%s\\n" "$_SHIP_DECISION"')

    assert result.returncode == 0, result.stderr
    assert "decision=VERIFICATION-PENDING" in result.stdout
    assert _release_as_it_stands(lane) == before


def _delete_the_tester_task(lane: ShipPolicyLane) -> pathlib.Path:
    """Move the TESTER task to the project's archive as ``delete.sh`` does; return its archived status.md."""
    archive_deleted_task(PROJECT, lane.project_root / "tasks" / TESTER_TASK, kanban_root=lane.root, log=lambda _: None)
    return lane.root / "archive" / PROJECT / "tasks" / TESTER_TASK / "status.md"


@pytest.mark.rule("SHIP-05")
def test_a_deleted_tester_task_without_a_report_ships_unverified_and_names_its_archived_status(tmp_path):
    """The requeue cannot bring back a deleted task, so the release does not wait for one."""
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    (lane.project_root / "tasks" / TESTER_TASK / "artifacts" / "report.md").unlink()
    status = _delete_the_tester_task(lane)

    result = run_ship_policy(tmp_path, lane, 'printf "\\ndecision=%s\\n" "$_SHIP_DECISION"')

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "decision=SHIP-NON-FUNCTIONAL"
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "NON-FUNCTIONAL"
    assert f"cat {status}" in result.stderr and status.is_file()
    assert not (lane.project_root / "tasks" / TESTER_TASK).exists()


@pytest.mark.rule("SHIP-06")
def test_a_tester_task_deleted_unfinished_ships_known_bugs_with_one_bug_that_quotes_its_archived_state(tmp_path):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    _set_state(lane, "WONT-DO")  # what delete.sh --force writes on an unfinished task
    status = _delete_the_tester_task(lane)

    result = run_ship_policy(tmp_path, lane)

    assert result.returncode == 0, result.stderr
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "KNOWN-BUGS"
    (bug,) = (lane.project_root / "bugs").glob("BUG-*.md")
    text = bug.read_text(encoding="utf-8")
    assert str(status) in text and "WONT-DO" in text
