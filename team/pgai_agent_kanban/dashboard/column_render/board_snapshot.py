"""
pgai_agent_kanban.dashboard.column_render.board_snapshot — one shared,
per-tick board snapshot that every mixed-project board column renders from.

The board's eight ``--all-projects`` columns (bugs, priorities,
requirements, and the pm/coder/writer/tester/cm queues) each used to gather
and classify every registered project's items on every tick.  Instead, the
first column to tick builds ONE snapshot: every column's per-project
entries, classified through ``pgai_agent_kanban.board`` exactly as
:func:`~pgai_agent_kanban.dashboard.column_render.multi.gather_project_entries`
classifies them for a single column.  Every column then reads its own slice
and only renders it (:func:`render_column`), so its output is byte-identical
to gathering and rendering that column directly.

The snapshot also holds the AGENTS column (``multi.AGENTS_COLUMN``, the
``queue`` subcommand): every task of each project's five role backlogs,
gathered from the role columns' own sources by
:func:`~pgai_agent_kanban.dashboard.column_render.multi.gather_agents_column`,
so it needs no gather of its own and renders exactly as a direct gather of
the same sources does.

Currentness
-----------
A snapshot is used only while it is current -- the rule
``team/scripts/dashboard/lib/snapshot.sh`` states for every dashboard
snapshot, applied here to the same precision:

1. its file is younger than the caller's TTL (the dashboard snapshot TTL,
   30 seconds by default), compared in whole microseconds;
2. it was built after the rendering pane's previous gather: when the
   refresh loop exported its gather stamp (:data:`GATHER_STAMP_ENV`), the
   snapshot is newer, to the nanosecond, than the previous gather's stamp
   the loop keeps at ``<stamp>.before`` during a render
   (:func:`previous_gather_stamp`).  Without an exported stamp, or with no
   ``<stamp>.before``, this test is skipped;
3. nothing in its input set changed since its build started: every path
   its input manifest (:func:`inputs_path`, ``<snapshot>.inputs``) lists
   still exists and is older than the snapshot (an equal time counts as
   changed).

The manifest lists the board columns' input set -- the Control, Work and
Tags kinds ``team/scripts/dashboard/lib/pane_inputs.sh`` declares for
column-render.sh -- as ``pgai_agent_kanban.dashboard.pane_inputs`` lists it
in the build's own process.  The bash caller writes a start stamp before
the build reads anything; :func:`write_snapshot` gives its time to the
manifest and the snapshot, so both carry the build's start and a snapshot
paired with another build's manifest is not current.  A
missing, unreadable, malformed, not-current or manifest-less snapshot -- or
one built for the other colour mode -- is a miss (:func:`read_snapshot`
returns ``None`` with the reason), and the caller builds a new one or
renders the column directly.

Both files are written atomically (``lib.atomic_write``, then a rename), so
a reader sees the previous complete snapshot or the new one, never a
partial file.

Gather count
------------
Every build increments ``gathers`` in a small stats file beside the snapshot
(``<snapshot>.stats``: ``gathers=<n>`` and ``last=<ISO-8601 UTC>``), so how
often the board's gather runs can be counted without reading CPU figures.

Pre-rendered columns
--------------------
A build also writes, beside the snapshot, each requested column already
rendered at a given width (:func:`write_prerender`, at
:func:`prerender_path`: ``<snapshot stem>.<column type>.w<width>.txt``, one
pane line per line).  The panes declare the widths of every board column
(column-render.sh ``--board-widths``, parsed by :func:`parse_board_widths`),
so one build renders the whole board and every other column of that tick
prints its file without starting Python.  A pre-render is only ever read
together with its snapshot: the bash reader serves it while the snapshot is
fresh and the pre-render is no older than the snapshot (written after it by
the same build), so a stale, rebuilt or replaced snapshot never pairs with
an older pre-render.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import pathlib
import time
from collections.abc import Iterable, Mapping

from pgai_agent_kanban.dashboard.column_render.cells import Palette
from pgai_agent_kanban.dashboard.column_render.multi import (
    AGENTS_COLUMN,
    DEFAULT_STATUS_GLYPH,
    Layout,
    gather_agents_column,
    gather_project_entries,
    render_project_entries,
    sources_from_env,
)
from pgai_agent_kanban.lib.atomic_write import atomic_write

__all__ = [
    "AGENTS_SUBCOMMAND",
    "BOARD_COLUMNS",
    "GATHER_STAMP_ENV",
    "MISS_MISSING",
    "MISS_STALE",
    "SNAPSHOT_FORMAT",
    "build_snapshot",
    "build_snapshot_from_env",
    "column_env_suffix",
    "column_subcommand",
    "inputs_path",
    "parse_board_widths",
    "previous_gather_stamp",
    "prerender_path",
    "read_snapshot",
    "read_stats",
    "record_gather",
    "render_column",
    "snapshot_unchanged",
    "stats_path",
    "write_prerender",
    "write_snapshot",
]

#: Bumped when the on-disk layout changes; a snapshot of another format is a miss.
SNAPSHOT_FORMAT = 1

#: Every mixed-project board column, as (subcommand, column type).
BOARD_COLUMNS = (
    ("input", "bugs"),
    ("input", "priorities"),
    ("input", "requirements"),
    ("queue", "pm"),
    ("queue", "coder"),
    ("queue", "writer"),
    ("queue", "tester"),
    ("queue", "cm"),
)

#: The subcommand the AGENTS column takes; its slice is derived from the
#: role columns' sources, so it is not one of the gathered BOARD_COLUMNS.
AGENTS_SUBCOMMAND = "queue"

#: Miss reasons :func:`read_snapshot` reports.
MISS_MISSING = "missing"
MISS_STALE = "stale"

#: The variable a refresh loop exports to its renderer: its gather stamp's path.
GATHER_STAMP_ENV = "PGAI_DASHBOARD_GATHER_STAMP"

#: Where, during a render, the loop keeps its previous gather's stamp.
_PREVIOUS_GATHER_SUFFIX = ".before"

_SCRATCH_PREFIX = ".board_snapshot_tmp_"


def column_env_suffix(column_type: str) -> str:
    """The suffix the bash gather stage appends to one column's exported lists."""
    return f"__{column_type}"


def column_subcommand(column_type: str) -> str | None:
    """The subcommand (``input`` / ``queue``) a board column type takes, or None."""
    if column_type == AGENTS_COLUMN:
        return AGENTS_SUBCOMMAND
    for subcommand, board_column in BOARD_COLUMNS:
        if board_column == column_type:
            return subcommand
    return None


def parse_board_widths(spec: str) -> dict:
    """Parse a ``--board-widths`` value into ``{column type: width}``.

    *spec* is comma-separated ``KEY=WIDTH`` entries.  KEY is a board column
    type (``bugs`` ... ``cm``, or ``agents``) or a subcommand (``input`` /
    ``queue``), which sets every column of that kind in
    :data:`BOARD_COLUMNS`; a column-type entry wins over its kind's.  The
    AGENTS column is set only by its own ``agents`` key, so a pane set
    without that column never pre-renders it.  WIDTH is a positive integer.  Whitespace around keys, values
    and commas is ignored; an entry with an unknown key or a bad width is
    skipped, so a malformed value pre-renders less but never fails a pane.

    Examples:
        >>> parse_board_widths("input=29, queue=26, cm=30")["cm"]
        30
        >>> parse_board_widths("bugs=x,nope=3")
        {}
    """
    by_kind: dict = {}
    by_column: dict = {}
    for entry in (spec or "").split(","):
        key, sep, value = entry.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not value.isdigit() or int(value) <= 0:
            continue
        if key in ("input", "queue"):
            by_kind[key] = int(value)
        elif column_subcommand(key) is not None:
            by_column[key] = int(value)
    widths = {}
    for subcommand, column_type in BOARD_COLUMNS:
        if column_type in by_column:
            widths[column_type] = by_column[column_type]
        elif subcommand in by_kind:
            widths[column_type] = by_kind[subcommand]
    if AGENTS_COLUMN in by_column:
        widths[AGENTS_COLUMN] = by_column[AGENTS_COLUMN]
    return widths


def prerender_path(snapshot_path: pathlib.Path, column_type: str, width: int) -> pathlib.Path:
    """Where a build writes *column_type* pre-rendered at *width*.

    ``<snapshot stem>.<column type>.w<width>.txt`` beside the snapshot --
    the name ``column_render_board_prerender_path`` in
    ``team/scripts/lib/dashboard/column_render_board.sh`` reads.
    """
    return snapshot_path.with_name(f"{snapshot_path.stem}.{column_type}.w{int(width)}.txt")


def write_prerender(path: pathlib.Path, lines: list) -> None:
    """Write a pre-rendered column atomically, one pane line per line.  Raises ``OSError``."""
    atomic_write(path, "".join(f"{line}\n" for line in lines), prefix=_SCRATCH_PREFIX)


def build_snapshot(sources_by_column: Mapping[str, list], *, use_color: bool) -> dict:
    """Gather and classify every board column's entries for every project.

    *sources_by_column* maps each column type in :data:`BOARD_COLUMNS` to
    its per-project ``ProjectSource`` list (registry order).  Each column
    holds one entry list per project, as ``gather_project_entries`` returns
    it -- the same entries a direct render of that column would draw -- and
    the AGENTS column the entries ``gather_agents_column`` returns for the
    five role columns' sources.
    """
    columns = {}
    for subcommand, column_type in BOARD_COLUMNS:
        columns[column_type] = {
            "subcommand": subcommand,
            "projects": [
                gather_project_entries(
                    source,
                    subcommand=subcommand,
                    column_type=column_type,
                    use_color=use_color,
                )
                for source in sources_by_column.get(column_type, [])
            ],
        }
    columns[AGENTS_COLUMN] = {
        "subcommand": AGENTS_SUBCOMMAND,
        "projects": gather_agents_column(sources_by_column),
    }
    return {"format": SNAPSHOT_FORMAT, "use_color": bool(use_color), "columns": columns}


def build_snapshot_from_env(environ: Mapping[str, str] | None = None, *, use_color: bool) -> dict:
    """:func:`build_snapshot` over the per-column lists the bash gather exported."""
    env = os.environ if environ is None else environ
    return build_snapshot(
        {
            column_type: sources_from_env(env, column_env_suffix(column_type))
            for _subcommand, column_type in BOARD_COLUMNS
        },
        use_color=use_color,
    )


def inputs_path(snapshot_path: pathlib.Path) -> pathlib.Path:
    """The input manifest beside *snapshot_path* (``<snapshot>.inputs``)."""
    return snapshot_path.with_name(snapshot_path.name + ".inputs")


def previous_gather_stamp(gather_stamp: str | os.PathLike | None) -> pathlib.Path | None:
    """The previous gather's stamp for a loop whose gather stamp is *gather_stamp*, or None without one."""
    if not gather_stamp:
        return None
    return pathlib.Path(f"{os.fspath(gather_stamp)}{_PREVIOUS_GATHER_SUFFIX}")


def write_snapshot(
    path: pathlib.Path,
    snapshot: dict,
    *,
    members: Iterable[str] = (),
    started: pathlib.Path | None = None,
) -> None:
    """Write *snapshot* to *path* atomically, with its input manifest beside it.

    *members* are the build's input-set members, one manifest line each.
    *started* is a file the caller wrote as the build started: its
    modification time -- the build's start -- is given to the manifest and
    the snapshot, and the file is removed.  Without *started* the build's
    start is the manifest's write.  The manifest is written before the
    snapshot, so a reader between the two sees times that differ and
    misses.  Raises ``OSError`` on failure (a missing *started* included),
    leaving any previous snapshot in place.
    """
    started_ns = started.stat().st_mtime_ns if started is not None else None
    manifest = inputs_path(path)
    atomic_write(manifest, "".join(f"{member}\n" for member in members), prefix=_SCRATCH_PREFIX)
    if started_ns is None:
        started_ns = manifest.stat().st_mtime_ns
    else:
        os.utime(manifest, ns=(started_ns, started_ns))
    scratch = path.with_name(f"{_SCRATCH_PREFIX}{path.name}.{os.getpid()}")
    try:
        atomic_write(scratch, json.dumps(snapshot, separators=(",", ":")), prefix=_SCRATCH_PREFIX)
        os.utime(scratch, ns=(started_ns, started_ns))
        os.replace(scratch, path)
    except OSError:
        with contextlib.suppress(OSError):
            scratch.unlink()
        raise
    if started is not None:
        with contextlib.suppress(OSError):
            started.unlink()


def snapshot_unchanged(path: pathlib.Path, *, gather_stamp: str | os.PathLike | None = None) -> str | None:
    """Tests 2 and 3 of the currentness rule: ``None`` when they pass, else the miss reason.

    :data:`MISS_MISSING` when the snapshot or its manifest is absent or
    unreadable; :data:`MISS_STALE` when the manifest has another build's
    time, the snapshot is not newer than the previous gather's stamp, or a
    listed member is gone or not older than the snapshot.  The twin of
    ``dashboard_snapshot_unchanged`` in ``team/scripts/dashboard/lib/snapshot.sh``.
    """
    manifest = inputs_path(path)
    try:
        snapshot_ns = path.stat().st_mtime_ns
        manifest_ns = manifest.stat().st_mtime_ns
    except OSError:
        return MISS_MISSING
    if manifest_ns != snapshot_ns:
        return MISS_STALE
    previous = previous_gather_stamp(gather_stamp)
    if previous is not None:
        try:
            previous_ns = previous.stat().st_mtime_ns
        except OSError:
            previous_ns = None
        if previous_ns is not None and snapshot_ns <= previous_ns:
            return MISS_STALE
    try:
        members = manifest.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return MISS_MISSING
    for member in members:
        try:
            if os.stat(member).st_mtime_ns >= snapshot_ns:
                return MISS_STALE
        except (OSError, ValueError):
            return MISS_STALE
    return None


def read_snapshot(
    path: pathlib.Path,
    *,
    ttl_seconds: float,
    use_color: bool,
    now: float | None = None,
    gather_stamp: str | os.PathLike | None = None,
) -> tuple:
    """Return ``(snapshot, None)`` for a current, usable snapshot, else ``(None, reason)``.

    *reason* is :data:`MISS_STALE` when the file exists but is at least
    *ttl_seconds* old or is otherwise not current (:func:`snapshot_unchanged`,
    with *gather_stamp* the path the refresh loop exported), and
    :data:`MISS_MISSING` when it is absent, unreadable, malformed, of
    another format, built for the other colour mode, or has no manifest.
    Ages are compared in whole microseconds, as the bash reader compares
    them.
    """
    try:
        mtime_us = path.stat().st_mtime_ns // 1000
    except OSError:
        return None, MISS_MISSING
    now_us = time.time_ns() // 1000 if now is None else int(now * 1_000_000)
    if now_us - mtime_us >= ttl_seconds * 1_000_000:
        return None, MISS_STALE
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, MISS_MISSING
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("format") != SNAPSHOT_FORMAT
        or snapshot.get("use_color") is not bool(use_color)
        or not isinstance(snapshot.get("columns"), dict)
    ):
        return None, MISS_MISSING
    reason = snapshot_unchanged(path, gather_stamp=gather_stamp)
    if reason is not None:
        return None, reason
    return snapshot, None


def render_column(
    snapshot: dict,
    *,
    subcommand: str,
    column_type: str,
    width: int,
    palette: Palette,
    layout: Layout = Layout(),
    status_glyph: str = DEFAULT_STATUS_GLYPH,
) -> list | None:
    """Render one column's slice of *snapshot*; ``None`` when it has no such slice."""
    column = snapshot.get("columns", {}).get(column_type)
    if not isinstance(column, dict) or column.get("subcommand") != subcommand:
        return None
    projects = column.get("projects")
    if not isinstance(projects, list):
        return None
    return render_project_entries(
        projects,
        subcommand=subcommand,
        column_type=column_type,
        width=width,
        palette=palette,
        layout=layout,
        status_glyph=status_glyph,
    )


def stats_path(snapshot_path: pathlib.Path) -> pathlib.Path:
    """The gather-count stats file beside *snapshot_path*."""
    return snapshot_path.with_name(snapshot_path.name + ".stats")


def read_stats(snapshot_path: pathlib.Path) -> dict:
    """Return the stats file's ``key=value`` fields (empty when absent or unreadable)."""
    try:
        text = stats_path(snapshot_path).read_text(encoding="utf-8")
    except OSError:
        return {}
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def record_gather(snapshot_path: pathlib.Path, now: datetime.datetime | None = None) -> int:
    """Increment the gather count beside *snapshot_path*; return the new count.

    The caller holds the board-build lock, so the read-increment-write is
    not raced by another builder.  Raises ``OSError`` when it cannot write.
    """
    try:
        count = int(read_stats(snapshot_path).get("gathers", "0"))
    except ValueError:
        count = 0
    count += 1
    stamp = (now or datetime.datetime.now(datetime.UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    atomic_write(stats_path(snapshot_path), f"gathers={count}\nlast={stamp}\n", prefix=_SCRATCH_PREFIX)
    return count
