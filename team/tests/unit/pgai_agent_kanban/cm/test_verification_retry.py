"""Tests of pgai_agent_kanban/cm/verification_retry.py: the one requeue a release's verification gets."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.cm import verification_retry
from pgai_agent_kanban.cm.verification_retry import (
    CASE_REPORT_MISSING,
    CASE_TESTER_BLOCKED,
)
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox

_PROJECT = "demo"
_VERSION = "v1.2.3"
_TASK = "TESTER-20260101-001-verify"
_CAUSE = "the suite runner could not start"


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root whose project has one BLOCKED TESTER task and its queue line."""
    task = _task(tmp_path)
    (task / "artifacts").mkdir(parents=True)
    (task / "README.md").write_text(
        f"# Task: {_TASK}\n\n## Role\nTESTER\n\n## Release Version\n{_VERSION}\n",
        encoding="utf-8",
    )
    _set_state(tmp_path, "BLOCKED", _CAUSE)
    _queue(tmp_path).parent.mkdir(parents=True)
    _queue(tmp_path).write_text(f"# Queue\n\n- [B] {_TASK}\n", encoding="utf-8")
    return tmp_path


def _task(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "tasks" / _TASK


def _queue(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "tasks" / "queues" / "tester_backlog.md"


def _set_state(root: pathlib.Path, state: str, blockers: str = "none", extra: str = "") -> None:
    needs_human = "yes" if state == "BLOCKED" else "no"
    (_task(root) / "status.md").write_text(
        f"# Status\n\n## State\n{state}\n\n## Summary\nnone\n\n## Blockers\n{blockers}\n\n"
        f"## Needs Human\n{needs_human}\n{extra}",
        encoding="utf-8",
    )


def _requeue(root: pathlib.Path, case: str = CASE_TESTER_BLOCKED) -> verification_retry.RetryRecord | None:
    return verification_retry.requeue_task(
        root,
        _PROJECT,
        _VERSION,
        _TASK,
        case=case,
        cause=verification_retry.block_cause(_task(root), case),
    )


def _files(root: pathlib.Path) -> dict[pathlib.Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.rule("SHIP-05")
@pytest.mark.parametrize(
    ("state", "case", "cause"),
    [
        pytest.param("BLOCKED", CASE_TESTER_BLOCKED, _CAUSE, id="blocked"),
        pytest.param(
            "DONE",
            CASE_REPORT_MISSING,
            "artifacts/report.md",
            id="done-without-a-report",
        ),
    ],
)
def test_verification_that_did_not_run_goes_back_to_backlog_with_its_cause(root, state, case, cause):
    _set_state(root, state, _CAUSE if state == "BLOCKED" else "none")
    assert _requeue(root, case) is not None
    status = (_task(root) / "status.md").read_text(encoding="utf-8")
    assert task_status.section_value(status, "State") == "BACKLOG"
    assert task_status.section_value(status, "Needs Human") == "no"
    assert f"[ ] {_TASK}" in _queue(root).read_text(encoding="utf-8")
    readme = (_task(root) / "README.md").read_text(encoding="utf-8")
    assert cause in task_status.read_section(readme, "Triage Note")


@pytest.mark.rule("SHIP-05")
@pytest.mark.parametrize(
    ("state", "extra"),
    [
        pytest.param("BLOCKED", "", id="blocked-again"),
        pytest.param(
            "BACKLOG",
            "\n## Budget Stop\ntip: none\nstops: 1\n",
            id="returned-by-a-budget-stop",
        ),
    ],
)
def test_a_second_requeue_of_the_same_release_writes_nothing(root, state, extra):
    assert _requeue(root) is not None
    _set_state(root, state, _CAUSE if state == "BLOCKED" else "none", extra)
    before = _files(root)
    assert _requeue(root) is None
    assert _files(root) == before


@pytest.mark.rule("SHIP-05")
def test_a_retry_record_that_cannot_be_read_still_counts_as_the_spent_requeue(root):
    record = verification_retry.record_path(root / "projects" / _PROJECT, _VERSION)
    record.parent.mkdir()
    record.write_bytes(b"\xff\xfe no fields here")
    before = _files(root)
    assert _requeue(root) is None
    assert _files(root) == before


@pytest.mark.rule("SHIP-05")
@pytest.mark.parametrize("case", verification_retry.CASES)
def test_the_notes_of_an_unverified_ship_say_verification_did_not_run(case):
    assert "Verification did not run" in verification_retry.notes_block(case)


@pytest.mark.rule("SHIP-05")
def test_an_unverified_ship_leaves_one_inbox_entry_however_often_it_is_written(root):
    for _attempt in range(2):
        verification_retry.write_inbox_entry(root, _PROJECT, _VERSION, _TASK, case=CASE_TESTER_BLOCKED, cause=_CAUSE)
    (entry,) = inbox.list_open(OpsContext(kanban_root=root), _PROJECT)
    assert entry.source == _TASK
    assert _VERSION in entry.question and _CAUSE in entry.question


@pytest.mark.rule("SHIP-05")
def test_the_requeue_command_tells_the_release_when_the_one_requeue_is_spent(root, capsys):
    argv = ["requeue", "--kanban-root", str(root), "--project", _PROJECT, "--version", _VERSION]
    argv += ["--task", _TASK, "--case", CASE_TESTER_BLOCKED, "--cause", _CAUSE]
    outcomes = []
    for _attempt in range(2):
        assert verification_retry.main(argv) == 0
        outcomes.append(capsys.readouterr().out.splitlines()[0])

    assert outcomes == ["outcome=requeued", "outcome=spent"]


@pytest.mark.rule("SHIP-05")
def test_the_facts_of_a_blocked_verification_say_whether_its_one_requeue_is_spent(root):
    def spent() -> bool:
        return verification_retry.verification_facts(_task(root), _VERSION)["verification_retry_spent"]

    before = spent()
    assert _requeue(root) is not None
    _set_state(root, "BLOCKED", _CAUSE)

    assert (before, spent()) == (False, True)
