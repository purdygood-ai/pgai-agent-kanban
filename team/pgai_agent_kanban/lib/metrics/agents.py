"""
pgai_agent_kanban.lib.metrics.agents -- the agent-metrics text renderer:
per-agent, per-project averages.

Computes the CLI twin of the metrics window's per-agent breakdown: instead
of a single RC's raw token counts (team/scripts/dashboard/show-metrics.sh
--per-agent), this module averages wall time, tokens, and task count per
agent, per project, and totals tokens and tasks, across a SPAN of SHIPPED
per-RC metrics rollups (projects/<name>/metrics/rc/v*.json, produced by
team/scripts/lib/metrics_aggregator.py -- read that module for the exact
tokens.by_agent / tasks.by_agent / wall.by_agent field shapes; this module
does not change that schema). Avg Wall is a mean per TASK; Avg Tokens and
Avg Tasks are each a mean per invocation RC -- the rendered column headers
name each column's own denominator so "Avg Tasks" is never misread as a
window total. Total Tokens and Total Tasks are the plain sums over the
same invocation RCs.

RENDERED BLOCK (one per project)
================================

    === Agent Metrics: <project> (<span>) ===
    <blank>
    Agent  Avg Wall (min/task)  Avg Tokens (/RC)  Avg Tasks (/RC)  Total Tokens  Total Tasks
    <one row per agent, sorted by agent name>
    <span label>: <N> shipped RCs (<M> cancelled excluded)
    <blank>

Averages print with exactly one decimal and thousands separators
(2.0, 4.7, 41,000.0), rounded by the shared one-decimal rule
(pgai_agent_kanban.lib.agent_metrics.round_one_decimal(), the same rule
the REST twin applies) and formatted by number_format.format_one_decimal();
totals print as thousands-separated integers via number_format.format_int().
An absent average (an agent with no per-task wall data) prints '--'.

The span and its header/footer wording:

    span                  header span               footer label
    last N (default 10)   last N RCs                window
    all shipped           all shipped RCs           all
    since vX.Y.Z          shipped RCs since vX.Y.Z  since vX.Y.Z

The footer's N is the number of shipped RCs the span selected (it can be
below the requested window when fewer have shipped) and M the number of
non-shipped rollups inside the span's range, which contribute to no figure.
The footer prints whenever the table does, including when M is 0. A
project with no shipped rollup in the span prints "(no metrics yet)", plus
the footer when M is above 0.

THE CODE GRAPH BLOCK (one per run, after every project block)
=============================================================

When the run knows its kanban root (``--kanban-root``), the project blocks
are followed by one block covering every project, read from the shared
code-graph rows (``pgai_agent_kanban.lib.agent_metrics.code_graph_rows()``,
the rows ``GET /agent-metrics`` returns as ``code_graph``), in the order the
projects were given. A project with a graph (``available`` or ``partial``)
prints its name, then stacked, labelled rows (example values):

    === CODE GRAPH (<span>) ===
    <blank>
    <project>
      graph     state       nodes    edges     files         refreshed
                available   61,924   306,578   1,862/1,862   1h ago
      coverage  python 100% · bash 100%
      health    healthy, checked 38m ago
      docs      files   mentions   unresolved
                316     16,079     369
      queries   total   pm   coder   writer   tester
                147     50   93      2        2
    <blank>

graph is the state, nodes, edges, files indexed over files seen (``--``
without a size census) and the age of the last build or refresh
(``12m ago``); coverage the per-language coverage; health the row's
``health`` field, the last health check of the dev-tree graph as its
health record holds it: ``healthy, checked 14m ago``, ``repaired, checked
14m ago``, ``degraded (<reason>)``, ``n/a`` or ``not checked`` (no record);
docs the row's ``docs`` figures, ``off`` under ``doc_links = false``, else
``not indexed``; queries the project's ``codegraph_queries`` total over the
same span as the averages, then its ``queries_by_role`` totals, every role
the row always names (pm, coder, writer, tester) and any other it names.
A row from a reader that carries no ``health`` has no health row, one with
no ``docs`` no docs row, and one with no ``queries_by_role`` prints the
total alone. Each table's columns are as wide as their widest cell, three
spaces apart.

A project with no graph prints one line, its name and its state:
``<project>  unavailable (<reason>)`` or, dimmed, ``<project>  not built``;
a health other than ``not checked`` or ``n/a`` follows the state as
`` · health <health>``. One-line projects follow each other directly; a
stacked project has a blank line before it.

No line is wider than the agent table's column header (:data:`TABLE_WIDTH`)
and nothing is cut at that width: a long coverage list wraps between
languages, and a long health or unavailable reason wraps onto continuation
lines indented under its start. Only at a narrower width than the tables
need are a table line and a project name cut, with an ellipsis. Reading the
rows never probes, builds, refreshes or runs git.

THE METADATA PANE'S SIZE ROWS (one set per project)
===================================================

``size_lines()`` renders one code-graph row as the lines
``scripts/dashboard/metadata.sh`` prints in each project's block, after its
version ceilings (``pp_run_ops pgai_agent_kanban.lib.metrics size_lines
--kanban-root PATH PROJECT...`` prints them as ``PROJECT<TAB>LINE``, one
record per line, the spaces that align the tables kept):

    code     language   lines     files   in graph
             python     512,354   1,441   100%
             bash        68,917     421   100%
    tests    lines     files   functions
             460,244   1,126   14,279
    graph    state       nodes    edges     files         refreshed
             available   61,924   306,578   1,862/1,862   1h ago

code has one row per language of the size census -- its code lines, files
and graph coverage (``--`` for a language the coverage does not name), the
figures right-aligned among themselves -- or reads ``no source files``;
tests is the test lines, test files and test functions; graph the state,
nodes, edges, files indexed over files seen and refresh age of a graph
(``available`` or ``partial``). An ``unavailable`` row's graph row is the
state alone, ``graph    unavailable (<reason>)``, after the code and tests
tables of the census its last build recorded, or alone when none is
recorded. A ``not built`` row prints the one line ``size: not built``, its
label padded as the pane pads its own ``label:`` rows. Figures are
thousands-separated.

THE AVERAGING ARITHMETIC LIVES IN pgai_agent_kanban.lib.agent_metrics
====================================================================

`select_rc_span()`, `compute_agent_averages()` and `round_one_decimal()`
come from `pgai_agent_kanban.lib.agent_metrics` -- the ONE place the span
selection and averaging arithmetic are defined. The REST twin
(`GET /agent-metrics` in `team/pgai_agent_kanban/api/reads.py`) calls the
exact same functions. This module never re-derives the arithmetic; it is
the text renderer (thousands separation, column layout, argument parsing)
that a REST JSON response has no use for. See that module's docstring for
the full averaging-window contract (which RCs enter which average, the
absent-agent and absent-wall-time contracts).

`scripts/dashboard/agent-metrics.sh` reaches :func:`main` through
`pp_run_ops pgai_agent_kanban.lib.metrics compute_agent_averages`, the
verb named for the shared function every rendered figure goes through.
`team/scripts/lib/agent_metrics.py` re-exports this module (and the
arithmetic) for a caller that puts `team/scripts/lib/` on `sys.path`, and
runs :func:`main` when executed directly.

USAGE (CLI; either entry point takes the same arguments):

    pp_run_ops pgai_agent_kanban.lib.metrics compute_agent_averages ARGS...
    python3 team/scripts/lib/agent_metrics.py ARGS...

    ARGS is one of:
        --kanban-root PATH --project NAME [SPAN]
        --kanban-root PATH [SPAN]
            (no --project: iterates every subdirectory of PATH/projects/)
        --projects-json '[{"name":"p","rc_dir":"/abs/path"}]' [--kanban-root PATH] [SPAN]
            (what team/scripts/dashboard/agent-metrics.sh passes: it
            resolves the registered-project list and each project's rc_dir
            via the shared bash projects.cfg reader; its --kanban-root names
            the root the CODE GRAPH block reads, and without it the block
            is not printed)

    SPAN is at most one of:
        --window N       newest N shipped RCs (default: --window 10)
        --last N         newest N shipped RCs (same span as --window N)
        --all            every shipped RC
        --since vX.Y.Z   every shipped RC at or above vX.Y.Z (semver order;
                         the leading "v" is optional)

--project and --projects-json are mutually exclusive.

Exit codes:
    0 -- always (read-only; missing/malformed metrics render placeholders)
    1 -- usage error: neither or both of --project/--projects-json given,
         more than one SPAN flag given, --window or --last not a positive
         integer, or --since not a version of the form vX.Y.Z. The message
         is one "ERROR: ..." line on stderr naming the flag.
"""

from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import re
import sys
import textwrap
from typing import NoReturn

from ..agent_metrics import (
    CODE_GRAPH_NOT_BUILT,
    CODE_GRAPH_NOT_CHECKED,
    CODE_GRAPH_ROLES,
    RcSpan,
    code_graph_row,
    code_graph_rows,
    compute_agent_averages,
    load_rc_window,
    round_one_decimal,
    select_rc_span,
    state_label,
    total_tokens,
)
from ..number_format import format_int, format_one_decimal
from ..text import one_line
from ..timeutil import moment_or_now, try_parse_iso

__all__ = [
    "total_tokens",
    "compute_agent_averages",
    "load_rc_window",
    "span_header",
    "span_footer",
    "render_project_block",
    "TABLE_WIDTH",
    "refresh_age",
    "coverage_text",
    "render_code_graph_block",
    "size_lines",
    "size_lines_main",
    "main",
]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

# Every averaged column names its own denominator so "Avg Tasks" can never
# be misread as a window total: Avg Wall is a mean per TASK (pooled from
# wall.by_agent across the agent's invocation RCs -- see this module's
# docstring and pgai_agent_kanban.lib.agent_metrics's docstring for why
# that is a different, and different-shaped, average from the other two);
# Avg Tokens and Avg Tasks are each a mean per invocation RC. The two
# totals sit right of the averages and are sums over the same RCs.
_COLUMNS = (
    "Agent",
    "Avg Wall (min/task)",
    "Avg Tokens (/RC)",
    "Avg Tasks (/RC)",
    "Total Tokens",
    "Total Tasks",
)
_COL_WIDTHS = (12, 20, 17, 16, 14, 12)


def _fmt_row(values: tuple[str, ...]) -> str:
    fmt = f"{{:<{_COL_WIDTHS[0]}}}" + "".join(f" {{:>{w}}}" for w in _COL_WIDTHS[1:])
    return fmt.format(*values)


def _fmt_average(value: float | None) -> str:
    """One average cell: shared one-decimal rounding, then the shared
    one-decimal formatter ('--' for an absent average)."""
    return format_one_decimal(round_one_decimal(value))


def _as_span(span: RcSpan | int) -> RcSpan:
    """Accept a bare window size as shorthand for RcSpan.last(window)."""
    if isinstance(span, RcSpan):
        return span
    return RcSpan.last(span)


def span_header(span: RcSpan | int) -> str:
    """The span phrase in a block's header: "last 10 RCs", "all shipped
    RCs", or "shipped RCs since vX.Y.Z" (the span's own bound)."""
    span = _as_span(span)
    if span.kind == "all":
        return "all shipped RCs"
    if span.kind == "since":
        return f"shipped RCs since {span.since}"
    return f"last {format_int(span.count)} RCs"


def span_footer(span: RcSpan | int, shipped_count: int, excluded_count: int) -> str:
    """The footer line narrating what the span selected, e.g.
    "window: 5 shipped RCs (1 cancelled excluded)"; the label is "all" or
    "since vX.Y.Z" for those spans."""
    span = _as_span(span)
    if span.kind == "all":
        label = "all"
    elif span.kind == "since":
        label = f"since {span.since}"
    else:
        label = "window"
    return f"{label}: {format_int(shipped_count)} shipped RCs " f"({format_int(excluded_count)} cancelled excluded)"


def render_project_block(
    project: str,
    rc_dir: pathlib.Path,
    span: RcSpan | int,
    colors: dict[str, str],
) -> list[str]:
    """Return the printable lines for one project's agent-metrics block.

    `span` selects the shipped rollups (an RcSpan; a bare int N means the
    newest N, RcSpan.last(N)). The block layout is documented in this
    module's docstring ("RENDERED BLOCK").

    `colors` carries the four ANSI escapes this renderer uses (reset, bold,
    dim, cyan), pre-computed by the caller (empty strings when color is
    disabled) -- the same argv-threading convention used throughout
    team/scripts/dashboard/ so the ANSI escape table stays single-sourced
    in team/scripts/lib/script_common.sh rather than re-transcribed here.
    """
    reset = colors.get("reset", "")
    bold = colors.get("bold", "")
    dim = colors.get("dim", "")
    cyan = colors.get("cyan", "")

    span = _as_span(span)
    lines: list[str] = []
    lines.append(f"{cyan}{bold}=== Agent Metrics: {project} ({span_header(span)}) ==={reset}")
    lines.append("")

    selection = select_rc_span(rc_dir, span)
    footer = f"{dim}{span_footer(span, selection.shipped_count, selection.excluded_count)}{reset}"
    if not selection.rollups:
        lines.append(f"  {dim}(no metrics yet){reset}")
        if selection.excluded_count:
            lines.append(footer)
        lines.append("")
        return lines

    averages = compute_agent_averages(selection.rollups)
    if not averages:
        lines.append(f"  {dim}(no agent invocations in this window){reset}")
        lines.append(footer)
        lines.append("")
        return lines

    lines.append(bold + _fmt_row(_COLUMNS) + reset)
    for agent in sorted(averages.keys()):
        a = averages[agent]
        lines.append(
            _fmt_row(
                (
                    agent,
                    _fmt_average(a["avg_wall_minutes"]),
                    _fmt_average(a["avg_tokens"]),
                    _fmt_average(a["avg_tasks"]),
                    format_int(a["total_tokens"]),
                    format_int(a["total_tasks"]),
                )
            )
        )

    lines.append(footer)
    lines.append("")
    return lines


# ---------------------------------------------------------------------------
# The CODE GRAPH block
# ---------------------------------------------------------------------------

#: The width the CODE GRAPH block fits its lines to: the agent table's column-header width. Text rows wrap to it;
#: only a figures table that is itself wider than the width is cut, with an ellipsis.
TABLE_WIDTH = len(_fmt_row(_COLUMNS))

_NO_FIGURE = "--"
_ELLIPSIS = "…"
# The states that have a graph, and so nodes, edges and coverage to show.
_GRAPH_STATES = ("available", "partial")
_DOCS_INDEXED = "indexed"
_DOCS_OFF = "off"
# A project's stacked rows: indented under its name, each label in a column of its own, then the row's value.
_ROW_INDENT = "  "
_BLOCK_LABEL_WIDTH = len("coverage  ")
# Between a table's columns; between a one-line row's project name and its state; between list items.
_COLUMN_GAP = "   "
_NAME_GAP = "  "
_ITEM_SEPARATOR = " · "
# A figure cell: a thousands-separated number, a fraction, a percentage, or the no-figure dashes.
_FIGURE_RE = re.compile(r"^(--|[0-9][0-9,./]*%?)$")
# A health text that ends in the age of its check: ``healthy 38m ago``.
_AGED_HEALTH_RE = re.compile(r"^\s*(\S+)\s+([0-9]+[smhd]\s+ago)\s*$")
# Health texts a one-line row leaves out: they say nothing the state does not.
_QUIET_HEALTH = frozenset({CODE_GRAPH_NOT_CHECKED, "n/a"})


def _clip(text: str, width: int) -> str:
    """*text* cut to *width* characters, its last kept character an ellipsis when anything was cut."""
    if len(text) <= width:
        return text
    if width <= 0:
        return ""
    return text[: width - 1] + _ELLIPSIS


def refresh_age(updated_at: str, now: datetime.datetime | str | None = None) -> str:
    """How long before *now* (default: the current time) *updated_at* was: ``45s ago``, ``12m ago``,
    ``3h ago`` or ``2d ago``, in the largest whole unit. ``--`` when *updated_at* is empty or not an
    ISO-8601 time; a time after *now* reads ``0s ago``."""
    moment = try_parse_iso(updated_at) if updated_at else None
    if moment is None:
        return _NO_FIGURE
    seconds = max(0, int((moment_or_now(now) - moment).total_seconds()))
    for unit_seconds, unit in ((86_400, "d"), (3_600, "h"), (60, "m")):
        if seconds >= unit_seconds:
            return f"{seconds // unit_seconds}{unit} ago"
    return f"{seconds}s ago"


def _percent(pct: object) -> str:
    """A coverage percentage as the panes print it: ``100%``, ``66.6%`` (the one decimal status --json keeps)."""
    return f"{float(pct):.1f}".removesuffix(".0") + "%"


def coverage_text(coverage: dict | None) -> str:
    """A row's per-language coverage as the block prints it, ``python 100% · bash 100%`` (``ruby 66.6%``
    keeps the one decimal status --json carries); ``--`` when no language is known."""
    return _ITEM_SEPARATOR.join(_coverage_entries(coverage)) or _NO_FIGURE


def _coverage_entries(coverage: dict | None) -> list[str]:
    """``python 100%``, ``bash 100%``: one entry per language the row's coverage names, in its order."""
    return [f"{entry['language']} {_percent(entry['pct'])}" for entry in (coverage or {}).get("languages") or []]


def _coverage_by_language(coverage: dict | None) -> dict[str, str]:
    """Each language the row's coverage names, mapped to its printed percentage."""
    return {str(entry["language"]): _percent(entry["pct"]) for entry in (coverage or {}).get("languages") or []}


def _table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    """*header* and *rows* as aligned columns: the header line, then one line per row.

    Each column is as wide as its widest cell, columns are three spaces apart and cells align left, except that
    in a column whose every value is a figure the values align right among themselves (``512,354`` over
    `` 68,917``), so one figure under a longer header still starts under it.
    """
    columns = list(zip(header, *rows))
    widths = [max(len(cell) for cell in column) for column in columns]
    figure_widths = [
        max(len(cell) for cell in column[1:]) if column[1:] and all(_FIGURE_RE.match(c) for c in column[1:]) else 0
        for column in columns
    ]
    lines = [_COLUMN_GAP.join(cell.ljust(w) for cell, w in zip(header, widths)).rstrip()]
    for row in rows:
        cells = (cell.rjust(f).ljust(w) for cell, w, f in zip(row, widths, figure_widths))
        lines.append(_COLUMN_GAP.join(cells).rstrip())
    return lines


def _wrap_items(items: list[str], width: int) -> list[str]:
    """*items* joined by a middle dot, wrapped between items onto as many lines of at most *width* as they need."""
    lines: list[str] = []
    for item in items:
        if lines and len(lines[-1]) + len(_ITEM_SEPARATOR) + len(item) <= width:
            lines[-1] += _ITEM_SEPARATOR + item
        else:
            lines.append(item)
    return lines


def _wrap_text(text: str, width: int, *, first: str = "", rest: str = "") -> list[str]:
    """*text* wrapped at spaces onto lines of at most *width*, the first led by *first*, the others by *rest*;
    a word longer than a line is broken across lines rather than cut."""
    return textwrap.wrap(
        one_line(text),
        width=max(width, len(rest) + 1),
        initial_indent=first,
        subsequent_indent=rest,
        break_long_words=True,
        break_on_hyphens=False,
    ) or [first.rstrip()]


def _health_text(health: str) -> str:
    """A row's health as a stacked row prints it: ``healthy, checked 38m ago`` of ``healthy 38m ago``; any other
    health (``degraded (<reason>)``, ``n/a``, ``not checked``) as the row carries it."""
    health = one_line(health)
    aged = _AGED_HEALTH_RE.match(health)
    return f"{aged.group(1)}, checked {aged.group(2)}" if aged else health


def _graph_table(row: dict, now: datetime.datetime | str | None) -> list[str]:
    """The ``state nodes edges files refreshed`` table of a row with a graph, files indexed over files seen."""
    files = row.get("files") or {}
    has_census = row.get("census_source", "none") != "none"
    values = (
        state_label(row),
        format_int(row.get("nodes", 0)),
        format_int(row.get("edges", 0)),
        f"{format_int(files.get('indexed', 0))}/{format_int(files.get('seen', 0))}" if has_census else _NO_FIGURE,
        refresh_age(str(row.get("updated_at") or ""), now),
    )
    return _table(("state", "nodes", "edges", "files", "refreshed"), [values])


def _docs_rows(docs: dict | None) -> list[str]:
    """A row's ``docs`` object as its docs row prints it: the ``files mentions unresolved`` table when indexed,
    ``off`` under ``doc_links = false``, else ``not indexed``."""
    docs = docs or {}
    state = docs.get("state")
    if state == _DOCS_INDEXED:
        keys = ("files", "mentions", "unresolved")
        return _table(keys, [tuple(format_int(docs.get(key) or 0) for key in keys)])
    if state == _DOCS_OFF:
        return ["off"]
    return ["not indexed"]


def _queries_rows(row: dict) -> list[str]:
    """A row's code-graph queries over the span as a table: the total, then each role in
    :data:`CODE_GRAPH_ROLES` order (0 for one the row does not name) and any other role the row names, sorted.
    The total alone for a row from a reader that carries no ``queries_by_role``."""
    total = format_int(row.get("codegraph_queries") or 0)
    if "queries_by_role" not in row:
        return _table(("total",), [(total,)])
    by_role = row.get("queries_by_role") or {}
    roles = [*CODE_GRAPH_ROLES, *sorted(str(role) for role in by_role if role not in CODE_GRAPH_ROLES)]
    counts = tuple(format_int(by_role.get(role) or 0) for role in roles)
    return _table(("total", *roles), [(total, *counts)])


def _labelled(label: str, lines: list[str], width: int) -> list[str]:
    """*lines* as one stacked row: *label* in the label column of the first, the others indented under it."""
    lead = _ROW_INDENT + label.ljust(_BLOCK_LABEL_WIDTH)
    pad = " " * len(lead)
    return [_clip((lead if i == 0 else pad) + line, width) for i, line in enumerate(lines)]


def _stacked_rows(row: dict, width: int, now: datetime.datetime | str | None) -> list[str]:
    """The labelled rows under a project with a graph: graph, coverage, then health, docs and queries."""
    room = width - len(_ROW_INDENT) - _BLOCK_LABEL_WIDTH
    lines = _labelled("graph", _graph_table(row, now), width)
    lines += _labelled("coverage", _wrap_items(_coverage_entries(row.get("coverage")), room) or [_NO_FIGURE], width)
    health = one_line(row.get("health") or "")
    if health:
        lines += _labelled("health", _wrap_text(_health_text(health), room), width)
    if "docs" in row:
        lines += _labelled("docs", _docs_rows(row.get("docs")), width)
    lines += _labelled("queries", _queries_rows(row), width)
    return lines


def _one_line_form(row: dict, width: int) -> list[str]:
    """A project with no graph (unavailable or not built): its name and state on one line, a long state wrapping
    onto continuation lines under its start. A health other than ``not checked`` or ``n/a`` follows the state."""
    project = str(row.get("project", ""))
    text = one_line(state_label(row))
    health = one_line(row.get("health") or "")
    if health and health not in _QUIET_HEALTH:
        text += f"{_ITEM_SEPARATOR}health {_health_text(health)}"
    first = project + _NAME_GAP
    rest = " " * len(first) if len(first) <= width // 2 else _ROW_INDENT
    return [_clip(line, width) for line in _wrap_text(text, width, first=first, rest=rest)]


def render_code_graph_block(
    rows: list[dict],
    span: RcSpan | int,
    colors: dict[str, str],
    *,
    width: int = TABLE_WIDTH,
    now: datetime.datetime | str | None = None,
) -> list[str]:
    """Return the printable lines of the CODE GRAPH block for the code-graph *rows* of *span*.

    *rows* are ``code_graph_rows()`` rows; the layout is this module's docstring's "THE CODE GRAPH BLOCK".
    No line is wider than *width* characters, color escapes aside: text rows wrap, and only a figures table
    wider than *width* itself is cut. *now* is the time refresh ages are measured to (default: the current
    time); a row's ``health`` prints as the row carries it, its age measured when the row was read. No rows,
    no block: an empty list.
    """
    if not rows:
        return []
    reset = colors.get("reset", "")
    bold = colors.get("bold", "")
    dim = colors.get("dim", "")
    cyan = colors.get("cyan", "")
    lines = [f"{cyan}{bold}{_clip(f'=== CODE GRAPH ({span_header(span)}) ===', width)}{reset}"]
    stacked_before = True
    for row in rows:
        stacked = row.get("state") in _GRAPH_STATES
        # A stacked project stands apart from its neighbours; one-line projects follow each other directly.
        if stacked or stacked_before:
            lines.append("")
        if stacked:
            lines.append(f"{bold}{_clip(str(row.get('project', '')), width)}{reset}")
            lines += _stacked_rows(row, width, now)
        else:
            tone = dim if row.get("state") == CODE_GRAPH_NOT_BUILT else ""
            lines += [f"{tone}{line}{reset}" if tone else line for line in _one_line_form(row, width)]
        stacked_before = stacked
    lines.append("")
    return lines


def _code_graph_lines(kanban_root: str, projects: list[str], span: RcSpan, colors: dict[str, str]) -> list[str]:
    """The CODE GRAPH block for *projects* under *kanban_root*; one placeholder line when the rows cannot be read.

    The pane is read-only and exits 0 on anything unreadable, so a failure reading the rows prints its
    reason in place of the block instead of ending the run.
    """
    try:
        rows = code_graph_rows(pathlib.Path(kanban_root).expanduser(), span, projects=projects)
    except Exception as exc:  # noqa: BLE001 -- any unreadable cache leaves a placeholder, never a failed pane
        dim, reset = colors.get("dim", ""), colors.get("reset", "")
        return [f"  {dim}{_clip(f'(code graph rows unreadable: {exc})', TABLE_WIDTH - 2)}{reset}", ""]
    return render_code_graph_block(rows, span, colors)


# ---------------------------------------------------------------------------
# The metadata pane's size rows
# ---------------------------------------------------------------------------

# The label column of the size tables, and the width metadata.sh pads its own ``label:`` rows to (which the
# one-line ``size:`` row shares, so it lines up with the rows above it).
_SIZE_LABEL_WIDTH = len("code     ")
_PANE_LABEL_WIDTH = 16


def _size_labelled(label: str, lines: list[str]) -> list[str]:
    """*lines* as one size table: *label* in the label column of the first, the others indented under it."""
    return [(label if i == 0 else "").ljust(_SIZE_LABEL_WIDTH) + line for i, line in enumerate(lines)]


def _code_table(languages: list[dict], coverage: dict | None) -> list[str]:
    """The ``language lines files in graph`` table: one row per language of the size census, its code lines and
    files, and its graph coverage (``--`` for a language the coverage does not name); ``no source files`` when
    no language is known."""
    if not languages:
        return ["no source files"]
    percents = _coverage_by_language(coverage)
    rows = [
        (
            str(entry.get("language", "")),
            format_int(entry.get("code_lines", 0)),
            format_int(entry.get("files", 0)),
            percents.get(str(entry.get("language", "")), _NO_FIGURE),
        )
        for entry in languages
    ]
    return _table(("language", "lines", "files", "in graph"), rows)


def _tests_table(tests: dict) -> list[str]:
    """The ``lines files functions`` table: test lines, test files and test functions."""
    keys = ("lines", "files", "functions")
    return _table(keys, [tuple(format_int(tests.get(key, 0)) for key in keys)])


def size_lines(row: dict, now: datetime.datetime | str | None = None) -> list[str]:
    """The metadata pane's size rows for one code-graph *row*: the lines it prints, after its two-space indent.

    *row* is a ``code_graph_rows()`` row; the layout is this module's docstring's "THE METADATA PANE'S SIZE
    ROWS". *now* is the time the refresh age is measured to (default: the current time).
    """
    if row.get("state") == CODE_GRAPH_NOT_BUILT:
        return [f"{'size:':<{_PANE_LABEL_WIDTH}} {CODE_GRAPH_NOT_BUILT}"]
    lines = []
    sizes = row.get("sizes")
    if sizes:
        lines += _size_labelled("code", _code_table(sizes.get("languages") or [], row.get("coverage")))
        lines += _size_labelled("tests", _tests_table(sizes.get("tests") or {}))
    if row.get("state") in _GRAPH_STATES:
        lines += _size_labelled("graph", _graph_table(row, now))
    else:
        lines += _size_labelled("graph", [one_line(state_label(row))])
    return lines


def size_lines_main(argv: list[str] | None = None) -> int:
    """Print every named project's size rows as ``PROJECT<TAB>LINE``, one record per printed line, projects in
    the order given; ``--kanban-root PATH`` names the root whose caches are read. Always exits 0 once the
    arguments parse: a project whose row cannot be read prints ``size:`` with the reason instead."""
    parser = _ArgumentParser(
        prog="size_lines",
        description=(
            "Print the metadata pane's code, tests and graph tables (or 'size: not built') of each PROJECT, "
            "one PROJECT<TAB>LINE record per printed line, read from the project's dev-tree code-graph cache. "
            "Never builds, refreshes or runs git."
        ),
    )
    parser.add_argument("--kanban-root", metavar="PATH", required=True, help="Kanban root the caches are read under.")
    parser.add_argument("projects", metavar="PROJECT", nargs="*", help="Project names, printed in this order.")
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    kanban = pathlib.Path(args.kanban_root).expanduser()
    for project in args.projects:
        try:
            lines = size_lines(code_graph_row(kanban, project, RcSpan.last(_DEFAULT_WINDOW)))
        except Exception as exc:  # noqa: BLE001 -- an unreadable cache prints its reason, never a failed pane
            lines = [f"{'size:':<{_PANE_LABEL_WIDTH}} unreadable ({one_line(exc)})"]
        for line in lines:
            # One record per line: a tab or newline inside a reason would split the record the pane reads, and
            # the spaces that align the tables are kept.
            record = re.sub(r"[\t\r\n]+", " ", line).rstrip()
            print(f"{project}\t{record}")
    return 0


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


_DEFAULT_WINDOW = 10

# The span flags; at most one may be given. --window and --last select the
# same span (the newest N shipped RCs); --window is the long-standing name
# the dashboard's cadence command and the REST twin's ``window`` parameter
# use, --last the name that sits beside --all and --since.
_SPAN_FLAGS = ("--window", "--last", "--all", "--since")

_POSITIVE_INT_RE = re.compile(r"^\s*[0-9]+\s*$")


class _UsageError(Exception):
    """A command-line usage error; main() prints it as one "ERROR: ..."
    line on stderr and exits 1."""


class _ArgumentParser(argparse.ArgumentParser):
    """argparse, but a parse failure is a usage error with exit 1 (the
    shape every flag check in this module uses) instead of argparse's own
    exit 2."""

    def error(self, message: str) -> NoReturn:  # type: ignore[override]
        raise _UsageError(message)


def _positive_int(flag: str, raw: str) -> int:
    if not _POSITIVE_INT_RE.match(raw) or int(raw) == 0:
        raise _UsageError(f"{flag} must be a positive integer (got: {raw})")
    return int(raw)


def span_from_args(
    window: str | None,
    last: str | None,
    all_shipped: bool,
    since: str | None,
) -> RcSpan:
    """Build the RcSpan the span flags name, validating them.

    At most one of the four may be given; with none, the span is the
    newest 10 shipped RCs. Raises _UsageError naming the offending flag(s)
    for a conflicting combination, a non-positive or non-integer --window
    or --last, or a --since that is not a version of the form vX.Y.Z.
    """
    given = [
        flag
        for flag, present in zip(_SPAN_FLAGS, (window is not None, last is not None, all_shipped, since is not None))
        if present
    ]
    if len(given) > 1:
        raise _UsageError(
            "--window, --last, --all and --since are mutually exclusive; give at most one " f"(got: {' '.join(given)})"
        )
    if window is not None:
        return RcSpan.last(_positive_int("--window", window))
    if last is not None:
        return RcSpan.last(_positive_int("--last", last))
    if all_shipped:
        return RcSpan.all_shipped()
    if since is not None:
        try:
            return RcSpan.since_version(since)
        except ValueError:
            raise _UsageError(f"--since must be a version of the form vX.Y.Z (got: {since})") from None
    return RcSpan.last(_DEFAULT_WINDOW)


def main(argv: list[str] | None = None) -> int:
    """Render the agent-metrics blocks for *argv* (default: ``sys.argv[1:]``); return the exit code."""
    try:
        return _run(argv)
    except _UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def _run(argv: list[str] | None) -> int:
    parser = _ArgumentParser(
        prog="agent_metrics.py",
        description=(
            "Print average wall time, average tokens and average tasks (one "
            "decimal) and total tokens and total tasks per agent per project, "
            "computed over a span of shipped per-RC metrics rollups, with a "
            "footer counting the shipped RCs used and the cancelled ones "
            "excluded. Read-only; exits 0 on missing or malformed metrics "
            "files, rendering placeholders instead. Usage errors exit 1."
        ),
    )
    parser.add_argument(
        "--project",
        metavar="NAME",
        help="Single project name. Requires --kanban-root. Mutually exclusive with --projects-json.",
    )
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help=(
            "Kanban root directory. Projects are read from PATH/projects/; with --projects-json it names "
            "only the root the CODE GRAPH block reads, and without it that block is not printed."
        ),
    )
    parser.add_argument(
        "--projects-json",
        metavar="JSON",
        help=(
            'JSON array of {"name": <project>, "rc_dir": <path>} descriptors. '
            "Mutually exclusive with --project. When omitted and "
            "--project is also omitted, --kanban-root's PATH/projects/ subdirectories "
            "are each treated as a project."
        ),
    )
    span_group = parser.add_argument_group(
        "span (at most one of --window, --last, --all, --since; default: --window 10)"
    )
    span_group.add_argument(
        "--window",
        metavar="N",
        help="Average over the newest N shipped RCs (default: 10).",
    )
    span_group.add_argument(
        "--last",
        metavar="N",
        help="Average over the newest N shipped RCs (the same span as --window N).",
    )
    span_group.add_argument(
        "--all",
        action="store_true",
        dest="all_shipped",
        help="Average over every shipped RC.",
    )
    span_group.add_argument(
        "--since",
        metavar="vX.Y.Z",
        help="Average over every shipped RC at or above vX.Y.Z (semantic-version order).",
    )
    parser.add_argument(
        "--color",
        choices=("true", "false"),
        default="false",
        help="Enable ANSI color output (default: false).",
    )
    parser.add_argument(
        "--color-reset",
        default="",
        metavar="ESC",
        help="escape sequence that resets colour, used with --color true (default: empty)",
    )
    parser.add_argument(
        "--color-bold",
        default="",
        metavar="ESC",
        help="escape sequence for bold text, used with --color true (default: empty)",
    )
    parser.add_argument(
        "--color-dim",
        default="",
        metavar="ESC",
        help="escape sequence for dim text, used with --color true (default: empty)",
    )
    parser.add_argument(
        "--color-cyan",
        default="",
        metavar="ESC",
        help="escape sequence for cyan text, used with --color true (default: empty)",
    )

    args = parser.parse_args(argv)

    span = span_from_args(args.window, args.last, args.all_shipped, args.since)

    if args.projects_json and args.project:
        parser.error("--project and --projects-json are mutually exclusive")

    colors = {
        "reset": args.color_reset,
        "bold": args.color_bold,
        "dim": args.color_dim,
        "cyan": args.color_cyan,
    }

    descriptors: list[dict[str, str]] = []

    if args.projects_json:
        try:
            parsed = json.loads(args.projects_json)
        except json.JSONDecodeError as exc:
            parser.error(f"--projects-json is not valid JSON: {exc}")
            return 1  # unreachable; parser.error() raises, but satisfies type-checkers
        if not isinstance(parsed, list):
            parser.error("--projects-json must decode to a JSON array")
        descriptors = parsed
    else:
        if not args.kanban_root:
            parser.error("--kanban-root is required with --project (or omit --project to scan PATH/projects/)")
        root = pathlib.Path(args.kanban_root).expanduser()
        projects_dir = root / "projects"
        if args.project:
            descriptors = [{"name": args.project, "rc_dir": str(projects_dir / args.project / "metrics" / "rc")}]
        else:
            if projects_dir.is_dir():
                for entry in sorted(projects_dir.iterdir()):
                    if entry.is_dir():
                        descriptors.append({"name": entry.name, "rc_dir": str(entry / "metrics" / "rc")})

    if not descriptors:
        print(f"{colors['cyan']}{colors['bold']}=== Agent Metrics ==={colors['reset']}")
        print()
        print(f"  {colors['dim']}(no projects found){colors['reset']}")
        print()
        return 0

    for desc in descriptors:
        name = desc.get("name", "unknown")
        rc_dir_str = desc.get("rc_dir") or ""
        rc_dir = pathlib.Path(rc_dir_str) if rc_dir_str else pathlib.Path("/nonexistent")
        for line in render_project_block(name, rc_dir, span, colors):
            print(line)

    if args.kanban_root:
        names = [str(desc.get("name", "unknown")) for desc in descriptors]
        for line in _code_graph_lines(args.kanban_root, names, span, colors):
            print(line)

    return 0
