"""Tests of pgai_agent_kanban/cm/auto_ship_notes.py: the Known Issues line of a stop shipped through."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.auto_ship_notes import stamp_notes_file
from pgai_agent_kanban.task_status import read_section

pytestmark = pytest.mark.rule("SHIP-08")

KEY_8 = "cm-release.trigger-8.last-3-rcs-non-functional"
KEY_2 = "cm-release.trigger-2.systemic-risk-high"
LINE_8 = f"Auto-shipped under ship_posture=always (would have halted: trigger 8 — {KEY_8})"
LINE_2 = f"Auto-shipped under ship_posture=always (would have halted: trigger 2 — {KEY_2})"
HEAD = "# Release Notes\n\n## Status\nNON-FUNCTIONAL\n\n"


def test_the_line_goes_first_and_a_second_run_leaves_the_notes_byte_identical(tmp_path: pathlib.Path):
    notes = tmp_path / "v1.4.0.md"
    notes.write_text(HEAD + "## Known Issues\nA known defect.\n\n## Features\n- One\n", encoding="utf-8")
    stamp_notes_file(notes, [("8", KEY_8), ("2", KEY_2)])
    first = notes.read_text(encoding="utf-8")
    assert first == HEAD + f"## Known Issues\n{LINE_8}\n{LINE_2}\n\nA known defect.\n\n## Features\n- One\n"
    stamp_notes_file(notes, [("8", KEY_8), ("2", KEY_2)])
    assert notes.read_text(encoding="utf-8") == first


def test_notes_without_a_known_issues_section_get_one_with_the_line(tmp_path: pathlib.Path):
    notes = tmp_path / "v1.4.0.md"
    notes.write_text(HEAD + "## Features\n- One\n", encoding="utf-8")

    stamp_notes_file(notes, [("2", KEY_2)])

    text = notes.read_text(encoding="utf-8")
    assert read_section(text, "Known Issues").strip() == LINE_2
    assert read_section(text, "Features").strip() == "- One"
