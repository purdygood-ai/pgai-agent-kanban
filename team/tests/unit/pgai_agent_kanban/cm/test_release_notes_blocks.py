"""Tests of pgai_agent_kanban/cm/release_notes_blocks.py: the two records of a known-issue ship."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.cm.release_notes_blocks import (
    bugs_skipped_rows,
    known_issues_block,
    stamp_carry_forward,
    stamp_release_notes,
)
from pgai_agent_kanban.cm.skipped_bug_pairs import resolve_skipped_bug_pairs
from pgai_agent_kanban.task_status import read_section

_MARKER = "Known Issue Carry Forward"


@pytest.mark.rule("SHIP-04")
@pytest.mark.parametrize(
    ("public_id", "shown"),
    [
        pytest.param("KI-0007", True, id="disclosed"),
        pytest.param("", False, id="internal-only"),
    ],
)
def test_a_known_issue_is_told_by_its_substance_and_never_by_its_internal_id(tmp_path, public_id, shown):
    bug = tmp_path / "BUG-0090-legend.md"
    bug.write_text(
        "# BUG-0090-legend\n\n## Symptom\nThe board loses its legend (BUG-0090) on narrow terminals. More text.\n\n"
        f"## Public ID\n{public_id}\n",
        encoding="utf-8",
    )
    block = known_issues_block([str(bug)])
    assert "The board loses its legend" in block
    assert "on narrow terminals" in block
    assert "BUG-0090" not in block
    assert ("KI-0007" in block) is shown


@pytest.mark.rule("SHIP-04")
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("", "v1.4.0", id="no-section"),
        pytest.param(f"\n## {_MARKER}\n\n## Notes\nnone\n", "v1.4.0", id="empty-section"),
        pytest.param(f"\n## {_MARKER}\nv1.3.0\n", "v1.3.0", id="already-marked"),
    ],
)
def test_the_carry_forward_marker_is_written_once(tmp_path, body, expected):
    bug = tmp_path / "BUG-0090-legend.md"
    bug.write_text(f"# BUG-0090-legend\n\n## Status\nopen\n{body}", encoding="utf-8")
    for _run in range(2):
        stamp_carry_forward("v1.4.0", [str(bug)])
        text = bug.read_text(encoding="utf-8")
        assert text.count(f"## {_MARKER}") == 1
        assert read_section(text, _MARKER).strip() == expected
    stamp_carry_forward("v1.5.0", [str(bug)])
    assert bug.read_text(encoding="utf-8") == text


def _filed_bug(tmp_path, number, symptom, public_id=""):
    bug = tmp_path / "bugs" / f"BUG-{number:04d}-item.md"
    bug.parent.mkdir(exist_ok=True)
    bug.write_text(
        f"# BUG-{number:04d}-item\n\n## Symptom\n{symptom}\n\n## Public ID\n{public_id}\n\n## Severity\nmedium\n",
        encoding="utf-8",
    )
    return str(bug)


@pytest.mark.rule("REL-07")
def test_a_skipped_bug_is_one_row_of_symptom_public_id_severity_and_rationale(
    tmp_path,
):
    disclosed = _filed_bug(tmp_path, 91, "The clock\nis wrong.", "KI-1.2.0.1")
    internal = _filed_bug(tmp_path, 92, "The board freezes.")
    rows = bugs_skipped_rows([disclosed, "Deferred to a\nfollow-up release.", internal, "Rated low."])
    assert rows.lower().splitlines() == [
        "| the clock is wrong. | ki-1.2.0.1 | medium | deferred to a follow-up release. |",
        "| the board freezes. | internal-only | medium | rated low. |",
    ]


@pytest.mark.rule("REL-07")
@pytest.mark.parametrize(
    "authored",
    [
        pytest.param(
            "## Bugs Skipped\n| typed by hand | - | - | - |\n\nMore text.\n\n",
            id="over-an-authored-body",
        ),
        pytest.param("", id="where-the-notes-have-no-such-section"),
    ],
)
def test_the_stamp_writes_the_rendered_bugs_skipped_table_into_the_notes(tmp_path, authored):
    notes = tmp_path / "v1.4.0.md"
    notes.write_text(
        f"# Notes\n\n## Status\nPENDING-RELEASE\n\n{authored}## Features\n- Faster queue\n",
        encoding="utf-8",
    )
    table = "| Substance | Public ID | Severity | Rationale |\n|---|---|---|---|\n| The clock is wrong. | - | LOW | - |"

    stamp_release_notes(str(notes), "FUNCTIONAL", bugs_skipped_block=table)

    text = notes.read_text(encoding="utf-8")
    assert text.count("## Bugs Skipped") == 1
    assert read_section(text, "Bugs Skipped").strip() == table
    assert read_section(text, "Status").strip() == "FUNCTIONAL"
    assert read_section(text, "Features").strip() == "- Faster queue"


@pytest.mark.rule("REL-07")
def test_a_bug_under_known_issues_is_not_listed_again_under_bugs_skipped(tmp_path):
    known = _filed_bug(tmp_path, 90, "The board freezes.")
    _filed_bug(tmp_path, 91, "The clock is wrong.")
    report = tmp_path / "report.md"
    report.write_text(
        "# Verification Report\n\n## Findings\n\n"
        "### Finding 1: Board\n\n**Category:** bug\n**Systemic Risk:** high\n**Filed As:** BUG-0090\n\n"
        "### Finding 2: Clock\n\n**Category:** bug\n**Systemic Risk:** low\n**Filed As:** BUG-0091\n",
        encoding="utf-8",
    )

    pairs = resolve_skipped_bug_pairs(str(report), str(tmp_path / "bugs"), [known])
    rows = bugs_skipped_rows([value for pair in pairs for value in pair]).splitlines()

    assert "The board freezes." in known_issues_block([known])
    assert len(rows) == 1
    assert "The clock is wrong." in rows[0]


@pytest.mark.rule("SHIP-04")
def test_the_carry_forward_marker_is_written_into_a_section_that_holds_only_a_comment(tmp_path):
    bug = tmp_path / "BUG-0090-legend.md"
    bug.write_text(f"# BUG-0090-legend\n\n## {_MARKER}\n<!-- Set by the release. -->\n", encoding="utf-8")

    stamp_carry_forward("v1.4.0", [str(bug)])

    marker = read_section(bug.read_text(encoding="utf-8"), _MARKER)
    assert [line for line in marker.splitlines() if line and not line.startswith("<!--")] == ["v1.4.0"]


@pytest.mark.rule("SHIP-04")
def test_a_known_issue_ship_writes_the_bugs_substance_under_known_issues(tmp_path):
    notes = tmp_path / "v1.4.0.md"
    notes.write_text("# Notes\n\n## Status\nPENDING-RELEASE\n\n## Known Issues\nNone\n", encoding="utf-8")
    block = known_issues_block([_filed_bug(tmp_path, 90, "The board freezes.")])

    stamp_release_notes(str(notes), "KNOWN-ISSUE", known_issue_block=block)

    known_issues = read_section(notes.read_text(encoding="utf-8"), "Known Issues").strip()
    assert "The board freezes." in known_issues
    assert known_issues == block


@pytest.mark.rule("REL-07")
def test_no_cell_of_a_skipped_bug_shows_an_internal_id(tmp_path):
    bug = _filed_bug(tmp_path, 91, "The clock is wrong since BUG-0090.")
    row = bugs_skipped_rows([bug, "Same cause as BUG-0092, rated low."])
    assert "The clock is wrong" in row
    assert "rated low" in row
    assert "BUG-" not in row


@pytest.mark.rule("REL-07")
def test_a_second_run_over_stamped_notes_changes_no_byte(tmp_path):
    notes = tmp_path / "v1.4.0.md"
    notes.write_text("# Notes\n\n## Status\nPENDING-RELEASE\n\n## Features\n- Faster queue\n", encoding="utf-8")
    blocks = {
        "known_issue_block": "- The board freezes.",
        "bugs_skipped_block": "| The clock is wrong. | - | LOW | - |",
    }
    stamp_release_notes(str(notes), "KNOWN-ISSUE", **blocks)
    stamped = notes.read_bytes()

    stamp_release_notes(str(notes), "KNOWN-ISSUE", **blocks, keep_status=True)

    assert notes.read_bytes() == stamped
