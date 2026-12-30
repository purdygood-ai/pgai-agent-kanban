"""Tests of ``pgai_agent_kanban/dashboard/column_render/single.py``: which rows one project's own column shows."""

from __future__ import annotations

import os
import pathlib
import re

import pytest

from pgai_agent_kanban.dashboard.column_render.cells import Palette
from pgai_agent_kanban.dashboard.column_render.single import render_input_column, render_queue_column

#: The columns that end in a "... and N more" row: two intake columns and one agent queue.
CAPPED_COLUMNS = ["bugs", "priorities", "coder"]

_MARKERS = {"open": " ", "done": "x", "running": "A", "blocked": "B"}
_FILE_PREFIXES = {"bugs": "BUG", "priorities": "PRIORITY"}


def _write_dated(path: pathlib.Path, text: str, number: int) -> None:
    """Write *path* with a modification time that rises with *number*."""
    path.write_text(text, encoding="utf-8")
    os.utime(path, (1_700_000_000 + number, 1_700_000_000 + number))


def _render_input(folder: pathlib.Path, *, rows: int, max_rows: int = 20, requirements: bool = False) -> list[str]:
    return render_input_column(
        folder,
        rows=rows,
        width=60,
        is_requirements=requirements,
        active_rc="v1.5.0",
        last_released="v1.4.0",
        max_rows=max_rows,
        palette=Palette(use_color=False),
    )


def _shown(folder: pathlib.Path, column: str, statuses: list[str], *, rows: int, max_rows: int = 20) -> list[int | str]:
    """The lines of *column* over one item per status, numbered from 1, the first the oldest.

    Each line is its item's number, or its text when it shows no item.
    """
    if column in _FILE_PREFIXES:
        for number, status in enumerate(statuses, start=1):
            text = f"# Item\n\n## Status\n{status}\n"
            _write_dated(folder / f"{_FILE_PREFIXES[column]}-{number:04d}-item.md", text, number)
        lines = _render_input(folder, rows=rows, max_rows=max_rows)
    else:
        queue = [f"- [{_MARKERS[status]}] CODER-20260115-{n:03d}-item\n" for n, status in enumerate(statuses, start=1)]
        backlog = folder / "coder_backlog.md"
        backlog.write_text("".join(queue), encoding="utf-8")
        lines = render_queue_column(
            backlog, rows=rows, width=60, tasks_dir=folder, max_rows=max_rows, palette=Palette(use_color=False)
        )
    numbers = [re.search(r"-(\d+)$", line) for line in lines]
    return [int(found.group(1)) if found else line for found, line in zip(numbers, lines, strict=True)]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("column", CAPPED_COLUMNS)
def test_a_column_that_hides_items_ends_with_one_row_counting_them(tmp_path: pathlib.Path, column: str):
    assert _shown(tmp_path, column, ["open"] * 7, rows=4) == [7, 6, 5, "... and 4 more"]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("column", CAPPED_COLUMNS)
def test_the_items_the_projects_own_row_limit_hides_are_counted_too(tmp_path: pathlib.Path, column: str):
    assert _shown(tmp_path, column, ["open"] * 7, rows=6, max_rows=3) == [7, 6, "... and 5 more"]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("column", CAPPED_COLUMNS)
def test_a_column_whose_items_fill_it_exactly_has_no_counting_row(tmp_path: pathlib.Path, column: str):
    assert _shown(tmp_path, column, ["open"] * 4, rows=4) == [4, 3, 2, 1]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("column", ["bugs", "priorities"])
def test_a_column_shows_the_newest_items_whatever_their_status(tmp_path: pathlib.Path, column: str):
    assert _shown(tmp_path, column, ["open"] + ["done"] * 6, rows=4) == [7, 6, 5, "... and 4 more"]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize(
    ("statuses", "rows", "expected"),
    [
        pytest.param(["done"] * 5 + ["open"] * 12, 8, [17, 16, 15, 14, 5, 4, 3, "... and 10 more"], id="three-finished"),
        pytest.param(["open"] * 9 + ["done"] * 9, 4, [9, 8, 18, "... and 15 more"], id="half-the-rows-finished"),
        pytest.param(["open"] + ["done"] * 6, 4, [1, 7, 6, "... and 4 more"], id="spare-rows-go-to-finished"),
        pytest.param(["done"] + ["open"] * 9, 8, [10, 9, 8, 7, 6, 5, 1, "... and 3 more"], id="spare-rows-go-to-open"),
    ],
)
def test_an_agent_column_mixes_finished_tasks_and_tasks_to_do(
    tmp_path: pathlib.Path, statuses: list[str], rows: int, expected: list[int | str]
):
    assert _shown(tmp_path, "coder", statuses, rows=rows) == expected


@pytest.mark.rule("DASH-17")
def test_an_agent_column_keeps_the_running_and_the_blocked_task_among_those_to_do(tmp_path: pathlib.Path):
    statuses = ["running", "blocked"] + ["open"] * 12 + ["done"] * 6

    # Open and running tasks newest first, then the finished and blocked ones below them.
    assert _shown(tmp_path, "coder", statuses, rows=8) == [14, 13, 1, 20, 19, 18, 2, "... and 13 more"]


@pytest.mark.rule("DASH-17")
def test_an_agent_column_counts_the_tasks_its_row_limit_hides_with_the_mix(tmp_path: pathlib.Path):
    shown = _shown(tmp_path, "coder", ["open"] * 10 + ["done"] * 10, rows=12, max_rows=5)

    assert shown == [10, 9, 20, 19, "... and 16 more"]


@pytest.mark.rule("DASH-17")
def test_an_agent_column_that_fits_keeps_its_order(tmp_path: pathlib.Path):
    assert _shown(tmp_path, "coder", ["open", "done", "open", "open"], rows=4) == [4, 3, 1, 2]


@pytest.mark.rule("DASH-17")
def test_a_requirements_column_that_overflows_is_a_window_around_the_active_rc(tmp_path: pathlib.Path):
    for minor in range(1, 10):
        text = f"# Requirement\n\n## Target Version\nv1.{minor}.0\n"
        _write_dated(tmp_path / f"v1.{minor}.0-work.md", text, minor)

    lines = _render_input(tmp_path, rows=5, requirements=True)

    assert len(lines) <= 5
    shown = [int(minor) for minor in re.findall(r"v1\.(\d)\.0", "\n".join(lines))]
    assert {6, 5, 4} <= set(shown), "the active RC is not shown between its neighbors"
    assert shown == list(range(shown[0], shown[-1] - 1, -1)), "the window has a gap"
