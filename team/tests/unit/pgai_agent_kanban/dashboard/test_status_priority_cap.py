"""Tests of ``pgai_agent_kanban/dashboard/status_priority_cap.py``: which items a full board column keeps."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.dashboard.status_priority_cap import status_priority_cap

#: One item of each need, the neediest oldest, so an order by age alone keeps the wrong ones.
BY_NEED = ["running", "blocked", "needs-operator", "open", "done"]


def _items(*statuses: str) -> list[dict]:
    """One item per status, oldest first in *statuses*, listed newest first as a column lists them."""
    return [{"status": status, "id_sort_key": number} for number, status in enumerate(statuses, start=1)][::-1]


def _kept(items: list[dict], cap: int) -> list[tuple[int, str]]:
    return [(item["id_sort_key"], item["status"]) for item in status_priority_cap(items, cap)]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("cap", [1, 2, 3, 4])
def test_a_full_column_keeps_the_neediest_items_in_the_usual_order(cap: int):
    neediest = list(enumerate(BY_NEED, start=1))[:cap]

    assert _kept(_items(*BY_NEED), cap) == neediest[::-1]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("closed", ["done", "wont-do", "duplicate"])
def test_an_old_open_item_is_not_hidden_behind_newer_closed_ones(closed: str):
    assert _kept(_items("open", closed, closed, closed), 2) == [(4, closed), (1, "open")]


@pytest.mark.rule("DASH-17")
def test_the_newest_items_of_one_need_are_kept_first():
    assert _kept(_items("open", "open", "open"), 2) == [(3, "open"), (2, "open")]


@pytest.mark.rule("DASH-17")
def test_a_column_that_fits_keeps_every_item_in_its_order():
    items = _items(*BY_NEED)

    assert status_priority_cap(items, len(items)) == items
