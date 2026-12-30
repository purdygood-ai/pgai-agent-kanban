"""Tests of reliability-backfill.sh: what the command itself adds to the module it calls."""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

START = '{"version":"v0.1.0", "kind":"block-start", "source":"task:X", "timestamp":"2026-01-01T00:00:00+00:00"}\n'
ROLLUP = {
    "rc": "v0.1.0",
    "outcome": "shipped",
    "opened_at": "2025-12-31T00:00:00+00:00",
    "closed_at": "2026-01-02T00:00:00+00:00",
}


@pytest.fixture
def metrics(two_project_root: pathlib.Path) -> pathlib.Path:
    """project-a's metrics folder: a ledger with a block left open by an RC that has closed."""
    folder = two_project_root / "projects/project-a/metrics"
    (folder / "blocked-intervals.jsonl").write_text(START, encoding="utf-8")
    (folder / "rc").mkdir()
    (folder / "rc/v0.1.0.json").write_text(json.dumps(ROLLUP), encoding="utf-8")
    return folder


def _backfill(root: pathlib.Path, tmp_path: pathlib.Path, options: str) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash scripts/reliability-backfill.sh {options}", base_env=env)


@pytest.mark.rule("BLOCK-14")
def test_the_script_changes_the_ledger_of_the_named_project_only_when_told_to_apply(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, metrics: pathlib.Path
) -> None:
    ledger = metrics / "blocked-intervals.jsonl"

    review = _backfill(two_project_root, tmp_path, "--project project-a")

    assert review.returncode == 0, review.stderr
    assert str(metrics / "blocked-intervals.backfill.jsonl") in review.stdout
    assert ledger.read_text(encoding="utf-8") == START

    apply = _backfill(two_project_root, tmp_path, "--project project-a --apply")

    assert apply.returncode == 0, apply.stderr
    text = ledger.read_text(encoding="utf-8")
    assert text.startswith(START)
    [added] = [json.loads(line) for line in text.removeprefix(START).splitlines()]
    assert (added["kind"], added["source"], added["timestamp"]) == ("block-end", "task:X", ROLLUP["closed_at"])


@pytest.mark.rule("BLOCK-14")
def test_the_script_refuses_to_apply_what_was_never_reviewed(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, metrics: pathlib.Path
) -> None:
    result = _backfill(two_project_root, tmp_path, "--project project-a --apply")

    assert (result.returncode, result.stdout) == (2, "")
    for part in ("error:", "message:", "remedy:"):
        assert part in result.stderr
    assert (metrics / "blocked-intervals.jsonl").read_text(encoding="utf-8") == START
