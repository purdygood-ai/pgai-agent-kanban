"""Tests of the back-fill of a project's block ledger: review first, then append what is missing."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.metrics import reliability_backfill

PROJECT = "alpha"
VERSION = "v0.1.0"
ENDED_TASK = "task:CODER-20260101-001-closed"
OPEN_TASK = "task:CODER-20260103-001-left-open"
UNRECORDED = "CODER-20260104-001-unrecorded"

# Spaced and ordered as no writer of today does it: a rewrite of the file would show.
LEDGER = (
    f'{{"version":"{VERSION}","kind":"block-start","source":"{ENDED_TASK}", "timestamp":"2026-01-01T00:00:00+00:00"}}\n'
    f'{{"version":"{VERSION}","kind":"block-end","source":"{ENDED_TASK}", "timestamp":"2026-01-02T00:00:00+00:00"}}\n'
    f'{{"version":"{VERSION}","kind":"block-start","source":"{OPEN_TASK}", "timestamp":"2026-01-03T00:00:00+00:00"}}\n'
)

# The left-open block ends at the close of its RC; the task the ledger never named has a triage file.
MISSING = {
    ("block-end", OPEN_TASK, "2026-01-05T00:00:00+00:00"),
    ("block-start", f"task:{UNRECORDED}", "2026-01-04T00:00:00+00:00"),
    ("block-end", f"task:{UNRECORDED}", "2026-01-04T06:00:00+00:00"),
}


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root whose project's ledger lacks one block's end and one whole block."""
    project = tmp_path / "root/projects" / PROJECT
    rollup = {
        "rc": VERSION,
        "outcome": "shipped",
        "opened_at": "2025-12-31T00:00:00+00:00",
        "closed_at": "2026-01-05T00:00:00+00:00",
    }
    triage = {
        "task_id": UNRECORDED,
        "outcome": "act",
        "block_epoch": "2026-01-04T00:00:00+00:00",
        "recorded_at": "2026-01-04T06:00:00+00:00",
    }
    for path, text in (
        (project / "metrics/blocked-intervals.jsonl", LEDGER),
        (project / f"metrics/rc/{VERSION}.json", json.dumps(rollup)),
        (project / "tasks" / UNRECORDED / "artifacts/block-evidence/triage-1.json", json.dumps(triage)),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path / "root"


def _ledger(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / PROJECT / "metrics/blocked-intervals.jsonl"


def _backfill(root: pathlib.Path, *options: str) -> None:
    assert reliability_backfill.main(["--project", PROJECT, "--kanban-root", str(root), *options]) == 0


def _keys(lines: list[str]) -> list[tuple[str, str, str]]:
    return [(record["kind"], record["source"], record["timestamp"]) for record in map(json.loads, lines)]


@pytest.mark.rule("BLOCK-14")
def test_the_review_step_names_the_missing_records_and_leaves_the_ledger_byte_identical(root: pathlib.Path) -> None:
    _backfill(root)

    assert _ledger(root).read_bytes() == LEDGER.encode()
    sidecar = _ledger(root).with_name("blocked-intervals.backfill.jsonl").read_text(encoding="utf-8").splitlines()
    assert set(_keys([line for line in sidecar if not json.loads(line)["backfill"]["in_ledger"]])) == MISSING


@pytest.mark.rule("BLOCK-14")
def test_apply_appends_only_the_missing_records(root: pathlib.Path) -> None:
    _backfill(root)
    _backfill(root, "--apply")

    text = _ledger(root).read_text(encoding="utf-8")
    assert text.startswith(LEDGER)
    appended = _keys(text.removeprefix(LEDGER).splitlines())
    assert len(appended) == len(MISSING)
    assert set(appended) == MISSING


@pytest.mark.rule("BLOCK-14")
@pytest.mark.parametrize("review_again", [False, True], ids=["same-sidecar", "after-a-new-review"])
def test_apply_twice_adds_nothing(root: pathlib.Path, review_again: bool) -> None:
    _backfill(root)
    _backfill(root, "--apply")
    after_first = _ledger(root).read_bytes()
    assert after_first != LEDGER.encode()

    if review_again:
        _backfill(root)
    _backfill(root, "--apply")

    assert _ledger(root).read_bytes() == after_first
