"""Tests of team/pgai_agent_kanban/lib/dispatch_ledger.py."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.lib.dispatch_ledger import main

pytestmark = pytest.mark.rule("TOK-05")


@pytest.fixture
def ledger(tmp_path: pathlib.Path) -> pathlib.Path:
    """The path of a task's dispatch ledger, not written yet."""
    return tmp_path / "dispatch.jsonl"


def append(ledger: pathlib.Path, event: str, *session_ids: str) -> None:
    """Append one record of *event* the way the wake does."""
    end = ["", ""] if event == "dispatched" else ["900", "0"]
    assert (
        main(["append", "--", str(ledger), event, "coder", "claude", "/logs/batch.log", "100", *end, *session_ids]) == 0
    )


def records(ledger: pathlib.Path) -> list[dict]:
    """Every record of *ledger*, in file order."""
    return [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]


def test_a_dispatch_with_a_safeguard_retry_lists_both_session_ids_in_order(ledger: pathlib.Path):
    append(ledger, "dispatched", "session-b")
    append(ledger, "returned", "session-b", "session-a")
    dispatched, returned = records(ledger)
    assert (dispatched["event"], dispatched["session_id"]) == ("dispatched", "session-b")
    assert (returned["event"], returned["session_ids"]) == ("returned", ["session-b", "session-a"])


def test_a_call_without_a_session_id_is_null_and_keeps_its_place(ledger: pathlib.Path):
    append(ledger, "dispatched")
    append(ledger, "returned", "", "session-a")
    dispatched, returned = records(ledger)
    assert dispatched["session_id"] is None
    assert returned["session_ids"] == [None, "session-a"]


@pytest.mark.parametrize(("ran_under", "recorded"), [("session-b", "session-b"), ("", None)], ids=["other-id", "no-id"])
def test_a_reserved_id_the_first_call_did_not_use_is_corrected(
    ledger: pathlib.Path, ran_under: str, recorded: str | None
):
    append(ledger, "dispatched", "reserved")
    append(ledger, "returned", "reserved")
    append(ledger, "dispatched", "reserved")
    earlier = records(ledger)[:2]
    assert main(["amend-session", "--", str(ledger), "reserved", ran_under]) == 0
    after = records(ledger)
    assert after[:2] == earlier
    assert after[2]["session_id"] == recorded


def test_a_returned_dispatch_is_never_corrected(ledger: pathlib.Path):
    append(ledger, "dispatched", "session-a")
    append(ledger, "returned", "session-a")
    before = ledger.read_bytes()
    assert main(["amend-session", "--", str(ledger), "session-a", "session-b"]) == 0
    assert ledger.read_bytes() == before
