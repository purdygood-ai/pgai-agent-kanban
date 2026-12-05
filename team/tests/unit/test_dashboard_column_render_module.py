"""
test_dashboard_column_render_module.py — Unit tests for
pgai_agent_kanban.dashboard.column_render, the renderer behind the
dashboard's board column panes (team/scripts/dashboard/column-render.sh).

Coverage:

  1. cells — display status and colour for every board status (WONT-DO and
     duplicate drawn like DONE but kept distinct, needs-operator in its own
     palette colour), the carried and needs-operator status markers,
     ANSI-aware truncation, compact IDs, and the two row-window selections.
  2. single — the input column (mtime order, requirements active window,
     max_rows and height cuts, deferral glyph, needs-operator / duplicate /
     carried rows) and the queue column (status.md wins over the queue
     marker, middle-position window, max_rows and height cuts).
  3. multi — row allocation, the environment contract, project tags,
     needs-operator / duplicate / carried rows, requirements classified
     by target version alone, as GET /board does, and the "... and N more"
     row closing every bugs, priorities and queue block that hides items.
  4. The command line — each mode prints the pane; --help exits 0, and
     column-render.sh --help prints its usage and exits 0 with no kanban
     root variable set.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.dashboard.column_render import (  # noqa: E402
    DeferCards,
    Layout,
    Palette,
    ProjectSource,
    display_status,
    render_input_column,
    render_multi_project_column,
    render_queue_column,
    sources_from_env,
    status_color,
)
from pgai_agent_kanban.dashboard.column_render import __main__ as cli  # noqa: E402
from pgai_agent_kanban.dashboard.column_render.cells import (  # noqa: E402
    active_window,
    compact_id,
    middle_position_window,
    status_marker,
    truncate_ansi,
    visible_len,
)
from pgai_agent_kanban.dashboard.column_render.multi import compute_layout  # noqa: E402
from pgai_agent_kanban.lib.palette import resolve_semantic_color  # noqa: E402

RED, YELLOW, GREEN, WHITE, DIM, RESET, MAGENTA = (
    "\033[0;31m",
    "\033[0;33m",
    "\033[0;32m",
    "\033[0;37m",
    "\033[2m",
    "\033[0m",
    "\033[0;35m",
)
COLOR = Palette(True, RED, YELLOW, GREEN, WHITE, DIM, RESET, needs_operator=MAGENTA)
PLAIN = Palette(False)
_SGR_RE = re.compile(r"\033\[[0-9;]*m")


def _write(path: pathlib.Path, text: str, mtime: int = 0) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (1_700_000_000 + mtime, 1_700_000_000 + mtime))
    return path


def _plain(lines: list) -> list:
    return [_SGR_RE.sub("", line) for line in lines]


# ---------------------------------------------------------------------------
# 1. cells
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "board_status, shown, colour",
    [
        ("working", "running", YELLOW),
        ("label", "running", YELLOW),
        ("done", "done", GREEN),
        ("wont-do", "wont-do", GREEN),
        ("duplicate", "duplicate", GREEN),
        ("blocked", "blocked", RED),
        ("needs-operator", "needs-operator", MAGENTA),
        ("carried", "carried", WHITE),
        ("open", "open", WHITE),
        ("anything-else", "open", WHITE),
    ],
)
def test_each_board_status_has_one_display_status_and_colour(board_status, shown, colour) -> None:
    assert display_status(board_status) == shown
    assert status_color(display_status(board_status), COLOR) == colour


def test_the_palette_gives_needs_operator_a_colour_of_its_own() -> None:
    needs_operator = resolve_semantic_color("status_needs_operator", True)
    others = {resolve_semantic_color(f"status_{key}", True) for key in ("open", "running", "done", "blocked")}
    assert needs_operator and needs_operator not in others
    assert resolve_semantic_color("status_needs_operator", False) == ""


@pytest.mark.parametrize(
    "status, colour_on, colour_off",
    [
        ("carried", " ↻", " [carried]"),
        ("needs-operator", "", " [needs-op]"),
        ("open", "", ""),
        ("running", "", ""),
        ("duplicate", "", ""),
    ],
)
def test_status_marker_marks_carried_always_and_needs_operator_without_colour(status, colour_on, colour_off) -> None:
    assert status_marker(status, True) == colour_on
    assert status_marker(status, False) == colour_off


def test_wont_do_stays_distinct_from_done_but_shares_its_colour() -> None:
    assert display_status("wont-do") != display_status("done")
    assert status_color(display_status("wont-do"), COLOR) == status_color(display_status("done"), COLOR)


def test_truncate_keeps_short_text_and_cuts_long_text_to_width() -> None:
    assert truncate_ansi("BUG-0001", 8, PLAIN) == "BUG-0001"
    cut = truncate_ansi("BUG-0001-long", 6, PLAIN)
    assert cut == "BUG-0…"
    assert visible_len(cut) == 6


def test_truncate_ignores_escapes_for_width_and_resets_before_the_ellipsis() -> None:
    text = f"{GREEN}20260101-005{RESET}"
    assert truncate_ansi(text, 12, COLOR) == text
    cut = truncate_ansi(text, 6, COLOR)
    assert cut == f"{GREEN}20260{RESET}…"
    assert visible_len(cut) == 6


@pytest.mark.parametrize(
    "stem, is_req, expected",
    [
        ("BUG-0042-some-slug", False, "BUG-0042"),
        ("PRIORITY-007-x", False, "PRIORITY-007"),
        ("notes", False, "notes"),
        ("v1.2.3-bundle-name", True, "v1.2.3"),
        ("unversioned", True, "unversioned"),
    ],
)
def test_compact_id_shows_the_id_part_of_a_stem(stem, is_req, expected) -> None:
    assert compact_id(stem, is_req) == expected


def test_middle_position_window_puts_open_above_active_above_closed() -> None:
    items = [("o1", "UNKNOWN"), ("a1", "WORKING"), ("c1", "DONE"), ("a2", "BACKLOG"), ("c2", "WONT-DO")]
    window = middle_position_window(items, lambda e: e[1], 5)
    assert [e[0] for e in window] == ["o1", "a1", "a2", "c1", "c2"]


def test_middle_position_window_gives_unused_rows_to_the_other_bucket() -> None:
    closed = [(f"c{i}", "DONE") for i in range(6)]
    window = middle_position_window([("a", "WORKING")] + closed, lambda e: e[1], 4)
    assert [e[0] for e in window] == ["a", "c0", "c1", "c2"]


@pytest.mark.parametrize(
    "n, rows, active, expected",
    [
        (20, 5, 1, (0, 4)),  # near the start: pinned to the top, one marker below
        (20, 5, 18, (16, 20)),  # near the end: pinned to the bottom, one marker above
        (20, 5, 10, (9, 12)),  # middle: centred, markers on both sides
    ],
)
def test_active_window_keeps_the_active_item_visible(n, rows, active, expected) -> None:
    start, end = active_window(n, rows, active)
    assert (start, end) == expected
    assert start <= active < end
    markers = (1 if start > 0 else 0) + (1 if end < n else 0)
    assert (end - start) + markers <= rows


# ---------------------------------------------------------------------------
# 2. single
# ---------------------------------------------------------------------------


def test_input_column_lists_newest_first_and_colours_by_status(tmp_path) -> None:
    bugs = tmp_path / "bugs"
    _write(bugs / "BUG-0001-a.md", "## Status\nopen\n", 1)
    _write(bugs / "BUG-0002-b.md", "## Status\nwont-do\n", 3)
    _write(bugs / "BUG-0003-c.md", "## Status\nrunning\n", 2)
    _write(bugs / "README.md", "## Status\nrunning\n", 9)
    lines = render_input_column(
        bugs,
        rows=10,
        width=38,
        is_requirements=False,
        active_rc="",
        last_released="",
        max_rows=20,
        palette=COLOR,
    )
    assert lines == [f"{GREEN}BUG-0002{RESET}", f"{YELLOW}BUG-0003{RESET}", f"{WHITE}BUG-0001{RESET}"]


@pytest.mark.parametrize(
    "n_files, rows, max_rows, expected",
    [
        (5, 10, 3, ["BUG-0004", "BUG-0003", "... and 3 more"]),  # cut by max_rows
        (5, 3, 20, ["BUG-0004", "BUG-0003", "... and 3 more"]),  # cut by the pane's height
        (3, 3, 3, ["BUG-0002", "BUG-0001", "BUG-0000"]),  # every file fits: no marker row
    ],
)
def test_input_column_cuts_to_max_rows_with_a_more_row(tmp_path, n_files, rows, max_rows, expected) -> None:
    for i in range(n_files):
        _write(tmp_path / "bugs" / f"BUG-000{i}.md", "", i)
    lines = render_input_column(
        tmp_path / "bugs",
        rows=rows,
        width=38,
        is_requirements=False,
        active_rc="",
        last_released="",
        max_rows=max_rows,
        palette=PLAIN,
    )
    assert lines == expected


def test_requirements_window_follows_the_active_rc_and_ignores_file_status(tmp_path) -> None:
    reqs = tmp_path / "requirements"
    for minor in range(10):
        status = "running" if minor == 2 else "done"
        _write(reqs / f"v1.{minor}.0-req.md", f"## Target Version\nv1.{minor}.0\n\n## Status\n{status}\n", 10 - minor)
    lines = render_input_column(
        reqs,
        rows=4,
        width=38,
        is_requirements=True,
        active_rc="v1.6.0",
        last_released="v1.3.0",
        max_rows=20,
        palette=COLOR,
    )
    assert lines == [
        "... (5 more above)",
        f"{WHITE}v1.5.0{RESET}",
        f"{YELLOW}v1.6.0 [active]{RESET}",
        "... (3 more below)",
    ]
    full = render_input_column(
        reqs,
        rows=20,
        width=38,
        is_requirements=True,
        active_rc="v1.6.0",
        last_released="v1.3.0",
        max_rows=20,
        palette=COLOR,
    )
    # v1.2.0's own "## Status running" plays no part: it is shipped, so green.
    assert f"{GREEN}v1.2.0{RESET}" in full
    assert f"{WHITE}v1.9.0{RESET}" in full


def test_missing_or_empty_input_directory_renders_empty(tmp_path) -> None:
    (tmp_path / "empty").mkdir()
    for path in (tmp_path / "absent", tmp_path / "empty"):
        assert render_input_column(
            path,
            rows=5,
            width=20,
            is_requirements=False,
            active_rc="",
            last_released="",
            max_rows=20,
            palette=PLAIN,
        ) == ["(empty)"]


def test_malformed_posture_warns_only_on_cards_whose_file_says_open(tmp_path) -> None:
    bugs = tmp_path / "bugs"
    _write(bugs / "BUG-0001.md", "## Status\nopen\n", 3)
    _write(bugs / "BUG-0002.md", "no status heading\n", 2)
    _write(bugs / "BUG-0003.md", "## Status\ndone\n", 1)
    defer = DeferCards(mode="malformed", glyph_defer_warning="!")
    lines = _plain(
        render_input_column(
            bugs,
            rows=5,
            width=38,
            is_requirements=False,
            active_rc="",
            last_released="",
            max_rows=20,
            palette=COLOR,
            defer=defer,
        )
    )
    assert lines == ["BUG-0001 !", "BUG-0002", "BUG-0003"]


def _intake_states(project: pathlib.Path) -> pathlib.Path:
    """Write bugs at needs-operator, duplicate, carried and running; return bugs/.

    The first running bug is carried: it is listed only by a done bundle in
    the requirements/ directory beside bugs/.  The second running bug has
    no bundle listing it, so it stays running.
    """
    bugs = project / "bugs"
    for mtime, (number, status) in enumerate(
        (("9001", "needs-operator"), ("9002", "duplicate"), ("9003", "running"), ("9004", "running")), start=1
    ):
        _write(bugs / f"BUG-{number}-state.md", f"# BUG-{number}\n\n## Status\n{status}\n", mtime)
    _write(
        project / "requirements" / "v0.1.0-bugfix-bundle.md",
        "# Requirements: v0.1.0\n\n## Status\ndone\n\n## Target Version\nv0.1.0\n\n"
        f"## Bundled Items\n\n- BUG-9003-state.md (`{bugs / 'BUG-9003-state.md'}`)\n",
    )
    return bugs


def test_input_column_draws_needs_operator_duplicate_and_carried(tmp_path) -> None:
    bugs = _intake_states(tmp_path)
    coloured = render_input_column(
        bugs,
        rows=10,
        width=38,
        is_requirements=False,
        active_rc="",
        last_released="",
        max_rows=20,
        palette=COLOR,
    )
    assert coloured == [
        f"{YELLOW}BUG-9004{RESET}",
        f"{WHITE}BUG-9003{RESET} ↻",
        f"{GREEN}BUG-9002{RESET}",
        f"{MAGENTA}BUG-9001{RESET}",
    ]
    plain = render_input_column(
        bugs,
        rows=10,
        width=38,
        is_requirements=False,
        active_rc="",
        last_released="",
        max_rows=20,
        palette=PLAIN,
    )
    assert plain == ["BUG-9004", "BUG-9003 [carried]", "BUG-9002", "BUG-9001 [needs-op]"]


def _queue(tmp_path: pathlib.Path, entries: list) -> tuple:
    """Write a backlog of (marker, task_id, state-or-None) and return (backlog, tasks_dir)."""
    tasks = tmp_path / "tasks"
    lines = ["# CODER backlog", ""]
    for marker, task_id, state in entries:
        lines.append(f"- [{marker}] {task_id} — x")
        if state is not None:
            _write(tasks / task_id / "status.md", f"## State\n{state}\n")
    backlog = _write(tasks / "queues" / "coder_backlog.md", "\n".join(lines) + "\n")
    return backlog, tasks


def test_queue_column_reads_state_from_status_md_before_the_marker(tmp_path) -> None:
    backlog, tasks = _queue(
        tmp_path,
        [
            (" ", "CODER-20260101-001-stale-marker", "BLOCKED"),
            ("x", "CODER-20260101-002-wont-do", "WONT-DO"),
            ("x", "CODER-20260101-003-done", "DONE"),
            ("A", "CODER-20260101-004-no-status", None),
        ],
    )
    lines = render_queue_column(backlog, rows=10, width=22, tasks_dir=tasks, max_rows=20, palette=COLOR)
    assert lines == [
        f"{YELLOW}20260101-004{RESET}",
        f"{GREEN}20260101-003{RESET}",
        f"{GREEN}20260101-002{RESET}",
        f"{RED}20260101-001{RESET}",
    ]


@pytest.mark.parametrize(
    "n_tasks, rows, max_rows, expected",
    [
        (5, 10, 3, ["20260101-005", "20260101-004", "... and 3 more"]),  # cut by max_rows
        (5, 3, 20, ["20260101-005", "20260101-004", "... and 3 more"]),  # cut by the pane's height
        (16, 20, 20, [f"20260101-{n:03d}" for n in range(16, 4, -1)] + ["... and 4 more"]),  # the 13-row ceiling
        (3, 3, 3, ["20260101-003", "20260101-002", "20260101-001"]),  # every task fits: no marker row
    ],
)
def test_queue_column_cuts_to_max_rows_with_a_more_row(tmp_path, n_tasks, rows, max_rows, expected) -> None:
    backlog, tasks = _queue(tmp_path, [(" ", f"CODER-20260101-{i:03d}-t", None) for i in range(1, n_tasks + 1)])
    lines = render_queue_column(backlog, rows=rows, width=22, tasks_dir=tasks, max_rows=max_rows, palette=PLAIN)
    assert lines == expected


def test_missing_backlog_renders_empty(tmp_path) -> None:
    assert render_queue_column(
        tmp_path / "nope.md",
        rows=5,
        width=22,
        tasks_dir=tmp_path,
        max_rows=20,
        palette=PLAIN,
    ) == ["(empty)"]


# ---------------------------------------------------------------------------
# 3. multi
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "n_projects, expected",
    [(1, (8, 13)), (4, (8, 32)), (5, (6, 30)), (20, (3, 34))],
)
def test_compute_layout_shrinks_blocks_to_fit_the_column(n_projects, expected) -> None:
    assert compute_layout(n_projects, Layout()) == expected


def test_sources_from_env_pads_short_lists_by_position() -> None:
    env = {
        "_PROJ_NAMES_STR": "alpha\nbeta\n",
        "_PROJ_COLORS_STR": "#378ADD\n",
        "_PROJ_MAX_ROWS_STR": "5\nzero\n",
        "_PROJ_BACKLOG_FILES_STR": "/a/q.md\n",
        "_ALL_ACTIVE_RCS": "v1.0.0\nnone\n",
        "_PROJ_DEFER_INFO_STR": "on\x1f\x1fBUG-0001|BUG-0002\n",
        "DFS_SEP": "\x1f",
        "GLYPH_DEFERRED_BUG": "D",
    }
    alpha, beta = sources_from_env(env)
    assert (alpha.name, alpha.color, alpha.max_rows, alpha.backlog_file, alpha.active_rc) == (
        "alpha",
        "#378ADD",
        5,
        "/a/q.md",
        "v1.0.0",
    )
    assert alpha.defer.mode == "on" and alpha.defer.ids == {"BUG-0001", "BUG-0002"}
    assert beta.color.startswith("#") and beta.max_rows == 20
    assert (beta.backlog_file, beta.active_rc, beta.defer.mode) == ("none", "", "off")


def test_multi_column_renders_one_tagged_block_per_project(tmp_path) -> None:
    a_backlog, a_tasks = _queue(tmp_path / "a", [("x", "CODER-20260101-001-a", "WONT-DO")])
    b_backlog, b_tasks = _queue(tmp_path / "b", [("A", "CODER-20260102-001-b", "WORKING")])
    sources = [
        ProjectSource("alpha", "#378ADD", backlog_file=str(a_backlog), tasks_dir=str(a_tasks)),
        ProjectSource("betaproject", "#D85A30", backlog_file=str(b_backlog), tasks_dir=str(b_tasks)),
    ]
    plain = render_multi_project_column(sources, subcommand="queue", column_type="coder", width=22, palette=PLAIN)
    assert plain == ["[alph] 20260101-001", "[beta] 20260102-001"]
    coloured = render_multi_project_column(sources, subcommand="queue", column_type="coder", width=22, palette=COLOR)
    assert coloured[0] == f"\033[38;2;55;138;221m■{RESET} {GREEN}20260101-001{RESET}"
    assert coloured[1].endswith(f"{YELLOW}20260102-001{RESET}")


def test_multi_requirements_classify_by_target_version_alone(tmp_path) -> None:
    reqs = tmp_path / "requirements"
    _write(reqs / "v1.0.0-shipped.md", "## Target Version\nv1.0.0\n\n## Status\nopen\n")
    _write(reqs / "v1.1.0-active.md", "## Target Version\nv1.1.0\n\n## Status\nopen\n")
    _write(reqs / "v1.2.0-decomposing.md", "## Target Version\nv1.2.0\n\n## Status\nrunning\n")
    source = ProjectSource("alpha", "#378ADD", input_dir=str(reqs), active_rc="v1.1.0", last_released="v1.0.0")
    lines = render_multi_project_column(
        [source],
        subcommand="input",
        column_type="requirements",
        width=38,
        palette=COLOR,
    )
    assert [line.split(" ", 1)[1] for line in lines] == [
        f"{WHITE}v1.2.0{RESET}",
        f"{YELLOW}v1.1.0 [active]{RESET}",
        f"{GREEN}v1.0.0{RESET}",
    ]


@pytest.mark.parametrize(
    "active_rc, expected",
    [
        ("", ["v1.7.0", "v1.6.0", "v1.5.0", "v1.4.0", "... (4 more below)"]),
        ("v1.3.0", ["... (3 more above)", "v1.4.0", "v1.3.0 [active]", "v1.2.0", "... (2 more below)"]),
    ],
)
def test_multi_requirements_block_stays_within_its_rows(tmp_path, active_rc, expected) -> None:
    reqs = tmp_path / "requirements"
    for minor in range(8):
        _write(reqs / f"v1.{minor}.0-req.md", f"## Target Version\nv1.{minor}.0\n\n## Status\nopen\n", minor)
    source = ProjectSource("alpha", "#378ADD", input_dir=str(reqs), active_rc=active_rc)
    lines = render_multi_project_column(
        [source],
        subcommand="input",
        column_type="requirements",
        width=38,
        palette=PLAIN,
        layout=Layout(max_rows_per_project=5),
    )
    # One project gets a 5-row block; the marker rows count within it.
    assert [line.removeprefix("[alph] ") for line in lines] == expected


def test_multi_column_draws_needs_operator_duplicate_and_carried(tmp_path) -> None:
    source = ProjectSource("alpha", "#378ADD", input_dir=str(_intake_states(tmp_path)))
    coloured = render_multi_project_column([source], subcommand="input", column_type="bugs", width=29, palette=COLOR)
    assert [line.split(" ", 1)[1] for line in coloured] == [
        f"{YELLOW}BUG-9004{RESET}",
        f"{WHITE}BUG-9003{RESET} ↻",
        f"{GREEN}BUG-9002{RESET}",
        f"{MAGENTA}BUG-9001{RESET}",
    ]
    plain = render_multi_project_column([source], subcommand="input", column_type="bugs", width=29, palette=PLAIN)
    assert plain == ["[alph] BUG-9004", "[alph] BUG-9003 [carried]", "[alph] BUG-9002", "[alph] BUG-9001 [needs-op]"]


def test_multi_column_marker_survives_truncation_of_a_narrow_pane(tmp_path) -> None:
    source = ProjectSource("alpha", "#378ADD", input_dir=str(_intake_states(tmp_path)))
    lines = render_multi_project_column([source], subcommand="input", column_type="bugs", width=20, palette=PLAIN)
    assert lines[1] == "[alph] BU… [carried]"
    assert all(visible_len(line) <= 20 for line in lines)


#: A block tall enough for 24 rows: one project gets the whole 24-row column.
_TALL_LAYOUT = Layout(min_rows_per_column=13, max_rows_per_column=34, min_rows_per_project=3, max_rows_per_project=24)


def _intake_items(directory: pathlib.Path, prefix: str, n_running: int, n_open: int) -> pathlib.Path:
    """Write *n_running* running items (the oldest IDs) then *n_open* open ones; return *directory*."""
    for number in range(1, n_running + n_open + 1):
        status = "running" if number <= n_running else "open"
        _write(directory / f"{prefix}-{number:04d}-item.md", f"## Status\n{status}\n", number)
    return directory


@pytest.mark.parametrize("column_type, dirname, prefix", [("bugs", "bugs", "BUG"), ("priorities", "priority", "PRIORITY")])
def test_multi_intake_column_cut_by_max_rows_ends_in_a_more_row(tmp_path, column_type, dirname, prefix) -> None:
    items = _intake_items(tmp_path / dirname, prefix, n_running=14, n_open=52)
    source = ProjectSource("alpha", "#378ADD", max_rows=24, input_dir=str(items))
    lines = render_multi_project_column(
        [source], subcommand="input", column_type=column_type, width=29, palette=PLAIN, layout=_TALL_LAYOUT
    )
    assert len(lines) == 24
    assert lines[-1] == "... and 43 more"
    ids = [line.split(" ", 1)[1] for line in lines[:-1]]
    # Every running item is kept though all are older than the open ones; rows stay newest first.
    assert ids[-14:] == [f"{prefix}-{n:04d}" for n in range(14, 0, -1)]
    assert ids[:9] == [f"{prefix}-{n:04d}" for n in range(66, 57, -1)]


@pytest.mark.parametrize("column_type, dirname, prefix", [("bugs", "bugs", "BUG"), ("priorities", "priority", "PRIORITY")])
def test_multi_intake_column_at_max_rows_shows_no_more_row(tmp_path, column_type, dirname, prefix) -> None:
    items = _intake_items(tmp_path / dirname, prefix, n_running=4, n_open=20)
    source = ProjectSource("alpha", "#378ADD", max_rows=24, input_dir=str(items))
    lines = render_multi_project_column(
        [source], subcommand="input", column_type=column_type, width=29, palette=PLAIN, layout=_TALL_LAYOUT
    )
    assert len(lines) == 24
    assert not any("more" in line for line in lines)


def test_multi_intake_column_cut_by_block_height_keeps_running_items(tmp_path) -> None:
    items = _intake_items(tmp_path / "bugs", "BUG", n_running=2, n_open=10)
    source = ProjectSource("alpha", "#378ADD", max_rows=20, input_dir=str(items))
    lines = render_multi_project_column([source], subcommand="input", column_type="bugs", width=29, palette=PLAIN)
    # The default layout gives one project an 8-row block.
    assert lines == [f"[alph] BUG-{n:04d}" for n in (12, 11, 10, 9, 8, 2, 1)] + ["... and 5 more"]


@pytest.mark.parametrize(
    "n_tasks, max_rows, layout, expected_shown",
    [
        (30, 24, _TALL_LAYOUT, 23),  # cut by max_rows in a block tall enough for it
        (12, 20, Layout(), 7),  # cut by the default 8-row block
        (24, 24, _TALL_LAYOUT, 24),  # every task fits: no marker row
    ],
)
def test_multi_queue_column_ends_in_a_more_row_whenever_tasks_are_hidden(
    tmp_path, n_tasks, max_rows, layout, expected_shown
) -> None:
    backlog, tasks = _queue(tmp_path, [(" ", f"CODER-20260101-{i:03d}-t", None) for i in range(1, n_tasks + 1)])
    source = ProjectSource("alpha", "#378ADD", max_rows=max_rows, backlog_file=str(backlog), tasks_dir=str(tasks))
    lines = render_multi_project_column(
        [source], subcommand="queue", column_type="coder", width=22, palette=PLAIN, layout=layout
    )
    rows = [line for line in lines if not line.startswith("...")]
    assert len(rows) == expected_shown
    if expected_shown < n_tasks:
        assert lines[-1] == f"... and {n_tasks - expected_shown} more"
    else:
        assert len(lines) == n_tasks


def test_multi_column_with_no_rows_renders_empty() -> None:
    source = ProjectSource("alpha", "#378ADD")
    assert render_multi_project_column([source], subcommand="input", column_type="bugs", width=20, palette=PLAIN) == [
        "(empty)"
    ]


# ---------------------------------------------------------------------------
# 4. The command line
# ---------------------------------------------------------------------------


def test_cli_queue_mode_prints_the_pane(tmp_path, capsys) -> None:
    backlog, tasks = _queue(tmp_path, [("x", "CODER-20260101-001-a", "WONT-DO")])
    assert (
        cli.main(
            [
                "queue",
                f"--backlog-file={backlog}",
                "--rows=5",
                "--width=22",
                f"--tasks-dir={tasks}",
                "--max-rows=20",
                "--use-color=true",
                f"--green={GREEN}",
                f"--reset={RESET}",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out == f"{GREEN}20260101-001{RESET}\n"


def test_cli_input_mode_reads_a_non_numeric_max_rows_as_twenty(tmp_path, capsys) -> None:
    for i in range(3):
        _write(tmp_path / "bugs" / f"BUG-000{i}.md", "", i)
    assert cli.main(["input", f"--input-dir={tmp_path / 'bugs'}", "--rows=5", "--width=20", "--max-rows=bogus"]) == 0
    assert capsys.readouterr().out == "BUG-0002\nBUG-0001\nBUG-0000\n"


def test_cli_multi_mode_reads_projects_from_the_environment(tmp_path, capsys, monkeypatch) -> None:
    backlog, tasks = _queue(tmp_path, [(" ", "CODER-20260101-001-a", "BACKLOG")])
    monkeypatch.setenv("_PROJ_NAMES_STR", "alpha\n")
    monkeypatch.setenv("_PROJ_COLORS_STR", "#378ADD\n")
    monkeypatch.setenv("_PROJ_BACKLOG_FILES_STR", f"{backlog}\n")
    monkeypatch.setenv("_PROJ_TASKS_DIRS_STR", f"{tasks}\n")
    assert cli.main(["multi", "--subcommand=queue", "--column-type=coder", "--width=22"]) == 0
    assert capsys.readouterr().out == "[alph] 20260101-001\n"


def test_cli_input_mode_draws_needs_operator_in_the_palette_colour(tmp_path, capsys) -> None:
    bugs = _intake_states(tmp_path)
    assert (
        cli.main(
            [
                "input",
                f"--input-dir={bugs}",
                "--rows=10",
                "--width=38",
                "--use-color=true",
                f"--reset={RESET}",
            ]
        )
        == 0
    )
    last = capsys.readouterr().out.splitlines()[-1]
    assert last == f"{resolve_semantic_color('status_needs_operator', True)}BUG-9001{RESET}"


def test_cli_help_exits_zero(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    assert "input" in capsys.readouterr().out


def test_column_render_script_help_needs_no_kanban_root(tmp_path) -> None:
    """column-render.sh --help prints its usage and exits 0 with neither root variable set."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("PGAI_")}
    for key in ("KANBAN_ROOT", "TMUX", "TMUX_PANE"):
        env.pop(key, None)
    env["HOME"] = str(tmp_path)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "tmp")
    script = _TEAM_DIR / "scripts" / "dashboard" / "column-render.sh"
    result = subprocess.run(
        ["bash", str(script), "--help"], env=env, capture_output=True, text=True, timeout=30, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "column-render.sh" in result.stdout, result.stdout
    assert "unbound variable" not in result.stderr, result.stderr
