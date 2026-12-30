"""Tests of ``pgai_agent_kanban/dashboard/column_render/cells.py``: how a board row shows its item's status."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.dashboard.column_render.cells import Palette, display_status, status_color, status_marker

PALETTE = Palette(
    use_color=True, blocked="<red>", working="<yellow>", done="<green>", white="<white>", needs_operator="<magenta>"
)


@pytest.mark.rule("DASH-05")
def test_items_waiting_on_the_operator_are_marked_apart_from_open_ones():
    needs_operator, carried = display_status("needs-operator"), display_status("carried")

    assert status_color(needs_operator, PALETTE) == "<magenta>"
    assert status_marker(carried, True) == " ↻"
    assert status_marker(needs_operator, False) == " [needs-op]"
    assert status_marker(carried, False) == " [carried]"
    assert status_marker(display_status("open"), True) == status_marker(display_status("open"), False) == ""


@pytest.mark.rule("DASH-05")
def test_an_item_that_was_not_done_is_not_shown_as_done():
    assert [display_status(status) for status in ("done", "wont-do", "duplicate")] == ["done", "wont-do", "duplicate"]
