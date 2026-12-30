"""Tests of agent-timing.sh: what the command itself adds to the report it calls."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.report_command import run_report, snapshot

pytestmark = pytest.mark.rule("TOK-10")

SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "agent-timing.sh"


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root whose only wake is far older than the default window."""
    log = tmp_path / "root" / "logs" / "agents" / "coder-batch-1.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        "[2001-01-15T10:00:00+00:00] wake(coder): project demo: done: completed=1 "
        'project_elapsed=40s batch_elapsed=45s reason="no more work"\n',
        encoding="utf-8",
    )
    return tmp_path / "root"


def test_the_command_passes_its_root_and_days_to_the_report_and_writes_nothing(
    tmp_path: pathlib.Path, root: pathlib.Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    before = snapshot(root)

    # The environment names an empty root, so the row can only come from the one the flag names.
    result = run_report(tmp_path, other, SCRIPT, f"--kanban-root '{root}' --days 36500")

    assert result.returncode == 0, result.stderr
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in result.stdout.splitlines()]
    assert ["coder", "demo", "40.0", "1", "40"] in rows
    assert snapshot(root) == before
    assert snapshot(other) == {}


def test_a_days_value_that_is_no_number_ends_with_exit_1_and_no_table(
    tmp_path: pathlib.Path, root: pathlib.Path
) -> None:
    result = run_report(tmp_path, root, SCRIPT, "--days soon")

    assert result.returncode == 1
    assert result.stdout == ""
    assert "--days" in result.stderr
