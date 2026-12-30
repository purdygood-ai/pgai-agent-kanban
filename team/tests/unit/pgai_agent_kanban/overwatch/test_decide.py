"""Tests of decide: what OVERWATCH does next about something that stopped."""

from __future__ import annotations

import dataclasses
import functools
import pathlib

import pytest

from pgai_agent_kanban.overwatch import block_classifier
from pgai_agent_kanban.overwatch.block_record import BlockRecord
from pgai_agent_kanban.overwatch.decide import DecisionInput, Outcome, TaskHistory, decide
from pgai_agent_kanban.overwatch.halt_provenance import HaltProvenance

_TASK = "CODER-20260101-001-example"
_ROOT = "/srv/kanban"
_NOW = "2026-01-15T12:00:00+00:00"


def _record(reason: str, **fields: object) -> BlockRecord:
    """A Block Record whose block began and last recurred two hours before the decision time."""
    blocked = "2026-01-15T10:00:00+00:00"
    base = BlockRecord(reason, "CODER", 0, blocked, blocked, "none", "none", "fresh")
    return dataclasses.replace(base, **fields)


def _block(record: BlockRecord | None, **inputs: object) -> DecisionInput:
    return DecisionInput(
        subject="block",
        project="demo",
        task_id=_TASK,
        task_state="BLOCKED",
        record=record,
        kanban_root=_ROOT,
        now=_NOW,
        **inputs,
    )


def _assert_asks_about_the_task(outcome: Outcome) -> None:
    """The outcome is one inbox question naming the task and the two commands that resolve the stop."""
    command = f"{_ROOT}/scripts/task-status.sh --project demo --key {_TASK} --state"
    assert outcome.kind == "inbox"
    assert outcome.source == _TASK
    assert _TASK in outcome.question
    assert f"{command} BACKLOG --needs-human no" in outcome.how_to_answer
    assert f"{command} WONT-DO --needs-human no" in outcome.how_to_answer


@pytest.mark.rule("OVW-07")
@pytest.mark.parametrize(
    "inputs",
    [
        pytest.param(_block(None), id="no-block-record"),
        pytest.param(_block(None, record_error="attempts is not a whole number"), id="unreadable-block-record"),
        pytest.param(
            _block(
                _record("gate_merge_not_found"),
                facts={
                    "branch_ancestor_of_source": False,
                    "merge_tree_clean": False,
                    "owner_is_coder_or_writer": True,
                },
            ),
            id="unmet-precondition",
        ),
        pytest.param(
            _block(_record("invalid_state"), history=TaskHistory(verb_uses={"reset-to-backlog": 1})),
            id="spent-budget",
        ),
        pytest.param(_block(_record("per_task_timeout", owner_role="JANITOR")), id="unknown-owner"),
        pytest.param(_block(_record("invalid_assignment", owner_role="PO")), id="po-task-wrongly-assigned"),
        pytest.param(_block(_record("invalid_assignment")), id="coder-task-wrongly-assigned"),
    ],
)
def test_a_block_that_cannot_be_decided_safely_is_asked_in_the_inbox_with_the_commands_that_resolve_it(inputs):
    _assert_asks_about_the_task(decide(inputs))


@pytest.mark.rule("OVW-07")
def test_a_classifier_table_that_does_not_load_asks_about_the_task(tmp_path: pathlib.Path, monkeypatch):
    broken = tmp_path / "table.yaml"
    broken.write_text("reason_codes: [\n", encoding="utf-8")
    monkeypatch.setattr(block_classifier, "load_table", functools.partial(block_classifier.load_table, broken))

    _assert_asks_about_the_task(decide(_block(_record("invalid_state"))))


@pytest.mark.rule("BLOCK-05")
def test_a_transient_block_is_left_to_its_retries_until_the_cap_is_reached():
    record = _record("transient_api_error")

    below, at_the_cap = (decide(_block(record, transient_retry=(count, 5))) for count in (4, 5))

    assert below.kind == "none"
    assert (at_the_cap.kind, at_the_cap.name) == ("verb", "reset-to-backlog")


@pytest.mark.rule("OVW-08")
def test_a_rows_verb_is_used_on_one_task_no_more_often_than_its_budget():
    record = _record("invalid_state")

    first = decide(_block(record))
    second = decide(_block(record, history=TaskHistory(verb_uses={"reset-to-backlog": 1})))

    assert (first.kind, first.name) == ("verb", "reset-to-backlog")
    assert second.kind == "inbox"


@pytest.mark.rule("OVW-08")
def test_a_task_whose_blocks_alternate_between_reasons_is_requeued_only_until_the_requeue_budget_is_spent():
    # Every block has a new reason, so each starts a new epoch with no attempts used.
    reasons = ["per_task_timeout", "gate_dirty_worktree"] * 2
    outcomes = [decide(_block(_record(reason, requeues=n), requeue_budget=3)) for n, reason in enumerate(reasons)]

    assert [(outcome.kind, outcome.name) for outcome in outcomes] == [("verb", "requeue")] * 3 + [("inbox", None)]


@pytest.mark.rule("OVW-11")
def test_a_halt_the_runaway_detector_wrote_is_left_for_the_operator():
    halt = HaltProvenance(
        path=f"{_ROOT}/projects/demo/HALT",
        origin="chain",
        writer="overwatch-runaway",
        reason="runaway.releases_per_hour",
        trigger=None,
        source="body",
        detail="written by the runaway detector",
    )

    outcome = decide(DecisionInput(subject="halt", project="demo", halt=halt, kanban_root=_ROOT, now=_NOW))

    assert outcome.kind == "none"
