"""Tests of the decision executor: a decided outcome carried out, or told to the operator when it cannot run."""

from __future__ import annotations

import datetime
import json
import pathlib

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import OpsError
from pgai_agent_kanban.overwatch import decide, decision_executor, decision_wake, inbox, resolution_stage
from pgai_agent_kanban.overwatch.halt_provenance import provenance_lines
from tests.fixtures.fixed_clock import FIXED_NOW
from tests.fixtures.two_project import add_registered_project

_PROJECT = "demo"
_REFUSAL = "unhalt: failed to remove HALT sentinel: Operation not permitted"


@pytest.fixture
def root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A kanban root whose project has a release HALT and a canceled release, so the HALT's cause is resolved."""
    add_registered_project(two_project_root, _PROJECT)
    project = two_project_root / "projects" / _PROJECT
    halt = ["# HALT created by CM at 2026-01-15T10:00:00Z", *provenance_lines("cm-release", "hook failed", "4")]
    (project / "HALT").write_text("\n".join(halt) + "\n", encoding="utf-8")
    (project / "release-state").mkdir()
    record = {"rc": "v1.0.0", "outcome": "cancelled", "closed_at": "2026-01-15T11:00:00Z", "cargo": []}
    (project / "release-state" / "v1.0.0.json").write_text(json.dumps(record), encoding="utf-8")
    return two_project_root


def _halt(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "HALT"


def _decided(root: pathlib.Path, minutes: int) -> tuple:
    """The HALT stop as the decision wake gathers it, and what was decided for it."""
    now = FIXED_NOW + datetime.timedelta(minutes=minutes)
    (stop,) = decision_wake.gather(root, _PROJECT, now=now)
    outcome = decide.decide(stop.inputs)
    assert outcome.name == decide.VERB_CLEAR_CHAIN_HALT
    return stop, outcome, now


def _carry_out(root: pathlib.Path, minutes: int = 0) -> decision_executor.ExecutionResult:
    stop, outcome, now = _decided(root, minutes)
    return decision_executor.execute(outcome, stop.inputs, kanban_root=root, now=now, env={})


def _entries(root: pathlib.Path) -> tuple:
    return inbox.list_open(OpsContext(kanban_root=root), _PROJECT)


def _decision_events(root: pathlib.Path) -> int:
    text = (root / "projects" / _PROJECT / "release-state.md").read_text(encoding="utf-8")
    return text.count("## OVERWATCH Decision")


def _action_rows(root: pathlib.Path) -> list:
    log = root / "projects" / _PROJECT / "overwatch" / "actions.log"
    return [line for line in log.read_text(encoding="utf-8").splitlines() if "auto-fix:clear-chain-halt" in line]


def _refuse(_ctx: OpsContext, _project: str) -> None:
    raise OpsError(_REFUSAL)


@pytest.mark.rule("OVW-07")
def test_a_resolved_halt_that_cannot_be_removed_is_one_open_entry_and_the_next_sweep_that_can_clears_it(
    root, monkeypatch
):
    monkeypatch.setattr(resolution_stage, "unhalt", _refuse)

    results = [_carry_out(root, minutes) for minutes in (0, 60, 120)]

    (entry,) = _entries(root)
    assert [result.status for result in results] == ["inbox", "nothing", "nothing"]
    assert all(entry.entry_id in result.detail for result in results[1:])
    assert entry.source == _PROJECT
    assert str(_halt(root)) in entry.question
    assert _REFUSAL in entry.question
    assert "resolved" in entry.question
    assert f"{root}/scripts/unhalt.sh --project {_PROJECT}" in entry.how_to_answer
    assert _halt(root).is_file()
    assert _decision_events(root) == 0

    monkeypatch.undo()
    cleared = _carry_out(root, 180)

    assert cleared.status == "executed"
    assert not _halt(root).exists()
    assert [e.entry_id for e in _entries(root)] == [entry.entry_id]


@pytest.mark.rule("OVW-07")
def test_a_resolved_halt_cleared_at_the_first_try_is_one_event_one_action_row_and_no_entry(root):
    result = _carry_out(root)

    assert result.status == "executed"
    assert not _halt(root).exists()
    assert _decision_events(root) == 1
    assert len(_action_rows(root)) == 1
    assert _entries(root) == ()


@pytest.mark.rule("OVW-07")
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda halt: halt.unlink(), id="removed"),
        pytest.param(lambda halt: halt.write_text("stopped by hand\n", encoding="utf-8"), id="an-operators-halt"),
    ],
)
def test_a_halt_that_changed_after_the_decision_read_it_is_left_and_asks_nothing(root, change):
    stop, outcome, now = _decided(root, 0)
    change(_halt(root))
    before = _halt(root).read_bytes() if _halt(root).exists() else None

    result = decision_executor.execute(outcome, stop.inputs, kanban_root=root, now=now, env={})

    assert result.status == "nothing"
    assert _entries(root) == ()
    assert (_halt(root).read_bytes() if _halt(root).exists() else None) == before
    assert _decision_events(root) == 0
