"""Tests of ``pgai_agent_kanban/dashboard/column_render/multi.py``: which rows a project's block of the board shows."""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.dashboard.column_render.cells import Palette
from pgai_agent_kanban.dashboard.column_render.multi import Layout, ProjectSource, render_multi_project_column

#: The columns that end in a "... and N more" row: two intake columns and one agent queue.
CAPPED_COLUMNS = ["bugs", "priorities", "coder"]

_MARKERS = {"open": " ", "running": "A", "blocked": "B"}
_FILE_PREFIXES = {"bugs": "BUG", "priorities": "PRIORITY"}


def _source(folder: pathlib.Path, column: str, statuses: list[str], max_rows: int = 20) -> ProjectSource:
    """A project whose *column* holds one item per status, numbered from 1, the first the oldest."""
    folder.mkdir()
    if column in _FILE_PREFIXES:
        for number, status in enumerate(statuses, start=1):
            item = folder / f"{_FILE_PREFIXES[column]}-{number:04d}-item.md"
            item.write_text(f"# Item\n\n## Status\n{status}\n", encoding="utf-8")
        return ProjectSource(folder.name, "#888780", max_rows=max_rows, input_dir=str(folder))
    lines = [f"- [{_MARKERS[status]}] CODER-20260115-{n:03d}-item\n" for n, status in enumerate(statuses, start=1)]
    backlog = folder / "coder_backlog.md"
    backlog.write_text("".join(lines), encoding="utf-8")
    return ProjectSource(folder.name, "#888780", max_rows=max_rows, backlog_file=str(backlog), tasks_dir=str(folder))


def _render(column: str, sources: list[ProjectSource], rows: int) -> list[str]:
    """The lines of *column* with *rows* rows for each project."""
    return render_multi_project_column(
        sources,
        subcommand="queue" if column == "coder" else "input",
        column_type=column,
        width=60,
        palette=Palette(use_color=False),
        layout=Layout(min_rows_per_project=rows, max_rows_per_project=rows),
    )


def _items(lines: list[str]) -> list[int | str]:
    """Each line as its item's number, or as its text when it shows no item."""
    numbers = [re.search(r"-(\d+)$", line) for line in lines]
    return [int(found.group(1)) if found else line for found, line in zip(numbers, lines, strict=True)]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("column", CAPPED_COLUMNS)
def test_a_block_that_hides_items_ends_with_one_row_counting_them(tmp_path: pathlib.Path, column: str):
    full = _source(tmp_path / "full", column, ["open"] * 7)
    fits = _source(tmp_path / "fits", column, ["open"] * 3)

    # The project whose three items fill its three rows has no such row.
    assert _items(_render(column, [full, fits], rows=3)) == [7, 6, "... and 5 more", 3, 2, 1]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("column", CAPPED_COLUMNS)
def test_the_items_a_projects_own_row_limit_hides_are_counted_too(tmp_path: pathlib.Path, column: str):
    source = _source(tmp_path / "limited", column, ["open"] * 7, max_rows=4)

    assert _items(_render(column, [source], rows=6)) == [7, 6, 5, "... and 4 more"]


@pytest.mark.rule("DASH-17")
@pytest.mark.parametrize("column", CAPPED_COLUMNS)
def test_a_blocked_item_is_not_hidden_behind_newer_open_ones(tmp_path: pathlib.Path, column: str):
    source = _source(tmp_path / "project", column, ["blocked"] + ["open"] * 7)

    assert _items(_render(column, [source], rows=3)) == [8, 1, "... and 6 more"]


@pytest.mark.rule("DASH-17")
def test_the_running_task_of_an_agent_column_is_not_hidden_behind_newer_open_ones(tmp_path: pathlib.Path):
    source = _source(tmp_path / "project", "coder", ["running"] + ["open"] * 7)

    assert _items(_render("coder", [source], rows=3)) == [8, 1, "... and 6 more"]


@pytest.mark.rule("DASH-17")
def test_an_agent_column_keeps_the_running_and_the_blocked_task_with_the_newest_open_one(tmp_path: pathlib.Path):
    source = _source(tmp_path / "project", "coder", ["running", "blocked"] + ["open"] * 9)

    # The rows chosen keep the agent queue's order: open and running tasks newest first, a blocked one below.
    assert _items(_render("coder", [source], rows=4)) == [11, 1, 2, "... and 8 more"]


@pytest.mark.rule("DASH-17")
def test_an_agent_column_that_fits_keeps_its_order(tmp_path: pathlib.Path):
    lines = [
        "- [ ] CODER-20260115-001-item\n",
        "- [A] CODER-20260115-002-item\n",
        "- [B] CODER-20260115-003-item\n",
        "- [x] CODER-20260115-004-item\n",
    ]
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "coder_backlog.md").write_text("".join(lines), encoding="utf-8")
    source = ProjectSource("project", "#888780", backlog_file=str(folder / "coder_backlog.md"), tasks_dir=str(folder))

    assert _items(_render("coder", [source], rows=4)) == [2, 1, 4, 3]


@pytest.mark.rule("DASH-17")
def test_a_requirements_column_that_overflows_is_a_window_around_the_active_rc(tmp_path: pathlib.Path):
    folder = tmp_path / "requirements"
    folder.mkdir()
    for minor in range(1, 10):
        text = f"# Requirement\n\n## Target Version\nv1.{minor}.0\n"
        (folder / f"v1.{minor}.0-work.md").write_text(text, encoding="utf-8")
    source = ProjectSource("project", "#888780", input_dir=str(folder), active_rc="v1.5.0", last_released="v1.4.0")

    lines = _render("requirements", [source], rows=5)

    assert len(lines) <= 5
    shown = [int(minor) for minor in re.findall(r"v1\.(\d)\.0", "\n".join(lines))]
    assert {6, 5, 4} <= set(shown), "the active RC is not shown between its neighbors"
    assert shown == list(range(shown[0], shown[-1] - 1, -1)), "the window has a gap"
