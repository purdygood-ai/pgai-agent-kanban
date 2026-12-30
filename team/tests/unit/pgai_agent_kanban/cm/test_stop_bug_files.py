"""Tests of pgai_agent_kanban/cm/stop_bug_files.py: the bug files behind a report's findings."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.cm.stop_bug_files import CAUSE_SYSTEMIC_RISK_HIGH, stop_bug_paths


@pytest.mark.rule("SHIP-04")
def test_every_high_risk_finding_gives_its_bug_file_and_one_that_names_no_file_is_skipped(tmp_path, capsys):
    bugs = tmp_path / "bugs"
    bugs.mkdir()
    for name in ("BUG-0001-first.md", "BUG-0003-low.md", "BUG-0004-second.md"):
        (bugs / name).write_text("# Bug\n", encoding="utf-8")
    report = tmp_path / "report.md"
    rows = (
        ("high", "BUG-0001"),
        ("high", "BUG-0002"),
        ("low", "BUG-0003"),
        ("high", "BUG-0004"),
    )
    report.write_text(
        "\n".join(
            f"### Finding {number}: Something\n\n**Systemic Risk:** {risk}\n**Filed As:** {bug}\n"
            for number, (risk, bug) in enumerate(rows, start=1)
        ),
        encoding="utf-8",
    )
    paths = stop_bug_paths(str(report), str(bugs), CAUSE_SYSTEMIC_RISK_HIGH)
    assert [path.name for path in paths] == ["BUG-0001-first.md", "BUG-0004-second.md"]
    assert "BUG-0002" in capsys.readouterr().err


@pytest.mark.rule("SHIP-04")
def test_a_high_risk_finding_nested_in_a_lower_one_gives_its_bug_file_too(tmp_path):
    bugs = tmp_path / "bugs"
    bugs.mkdir()
    for name in ("BUG-0001-outer.md", "BUG-0002-nested.md"):
        (bugs / name).write_text("# Bug\n", encoding="utf-8")
    report = tmp_path / "report.md"
    report.write_text(
        "### Finding 1: Outer\n\n**Systemic Risk:** low\n**Filed As:** BUG-0001\n\n"
        "#### Finding 1a: Nested\n\n**Systemic Risk:** high\n**Filed As:** BUG-0002\n",
        encoding="utf-8",
    )

    paths = stop_bug_paths(str(report), str(bugs), CAUSE_SYSTEMIC_RISK_HIGH)

    assert [path.name for path in paths] == ["BUG-0002-nested.md"]
