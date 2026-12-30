"""
rollup_freshness.py — which token roll-ups no longer match the tokens.json they are built from.

A roll-up (``usage/daily/<day>.json``, ``usage/rc/<version>-tokens.json``,
``metrics/day/<day>.json``) is a snapshot of the task ``tokens.json`` files
on disk when it was written. A task that lands its ``tokens.json`` later is
left out until the roll-up is rebuilt, and a task whose record moves to
another day or release (a later dispatch re-stamps its timestamp; its
README's ``## Release Version`` changes) is still counted where it was. The
reports ask this module which roll-ups in their scope need a rebuild before
they read them.

A roll-up's **inputs** are the tasks that map to it now: for a day roll-up
the tasks whose ``tokens.json`` timestamp falls on that UTC day, for an RC
roll-up the tasks whose README ``## Release Version`` names that release --
the attribution both aggregators use
(:mod:`pgai_agent_kanban.metrics.task_tokens`), live and archived task
folders alike.

A roll-up is never rebuilt into less than it holds. A task it counted whose
``tokens.json`` is gone from the project (its folder was purged) is carried
into a rebuild from the roll-up's own per-task figures -- each ``tasks``
entry of an RC roll-up, each ``task_figures`` entry of a day roll-up
(:mod:`pgai_agent_kanban.metrics.saved_task_figures`) -- while every other
task is recomputed, so such a roll-up is rebuilt by the rules below like any
other. An existing roll-up is **kept as saved** only when a rebuild would
drop history neither the task folders nor its per-task figures hold
(:func:`kept_reason` says why when its inputs have changed since it was
written, so a rule below would otherwise rebuild it) --

  * it names the tasks it counted (``task_ids`` in a day roll-up, the
    ``task_id`` of each ``tasks`` entry in an RC roll-up) and one of them
    has no ``tokens.json`` anywhere in the project now and no figures of
    its own in the roll-up; or
  * it does not name its tasks and the inputs that map to it now hold less
    than its saved totals: fewer tasks than its ``tasks.total``, fewer
    calls than its ``invocations`` total, fewer tokens than its token
    totals, or -- when every input records its own cost -- fewer dollars
    than its ``cost_usd`` total (a task it counted was purged, or no input
    maps to it at all).

Otherwise a roll-up is **stale** when:

  * its file is missing;
  * its mtime is older than the newest ``tokens.json`` among its inputs;
  * it names the tasks it counted and one of its inputs is not among them,
    or one of them is a task of the project that now maps elsewhere (a task
    dispatched again on a later day is counted on that day only);
  * it does not name its tasks, and a ``tokens.json`` of the project that
    does not map to it is newer than it -- a re-recorded task that may have
    left it. When it carries only a task count (``tasks.total``: a metrics
    day roll-up written before it named its tasks in ``task_ids``), it is
    stale on that only when the count differs from its inputs'.
  * it holds a row for one of its inputs (an RC roll-up's ``tasks`` entry, a
    day roll-up's ``task_figures`` entry) with a ``cost_usd`` above 0 and
    ``input``, ``output``, ``cache_creation_tokens`` and
    ``cache_read_tokens`` all 0, while that input's ``tokens.json`` records
    a token count above 0 (``TokensInput.carries_tokens``) -- the zero
    counts an older aggregator wrote. A task that recorded a cost and no
    tokens leaves its roll-up fresh.
  * given the price table, all three hold: its ``unpriced_models`` names a
    model the table now lists; one of its inputs has tokens on that model
    priced from the table (``TokensInput.table_priced_models``: the model of
    a flat record, a ``model_usage`` entry marked ``"unpriced": true``); and
    the table file was modified after the roll-up was written. A rebuild
    then prices those tokens; the last condition keeps a roll-up from being
    rebuilt on every run once it has been. A changed rate for a model that
    already had one makes nothing stale.

Everything here reads; nothing is written. The aggregators do the rebuilding.

Usage (CLI -- what ``metrics-report.sh --day`` and ``--rc`` run)::

    python3 -m pgai_agent_kanban.metrics.rollup_freshness day --tasks-dir DIR --day YYYY-MM-DD ROLLUP
    python3 -m pgai_agent_kanban.metrics.rollup_freshness inputs --tasks-dir DIR --rc vX.Y.Z

``day`` prints ``stale`` or ``fresh``; ``inputs`` prints how many task
``tokens.json`` files are attributed to the release (0 when none, so a
missing roll-up of it has nothing to be built from). Both exit 0; exit 2 is
a usage error.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import pathlib
import sys
from collections.abc import Iterable, Sequence

# Run by file path, this module has no parent package and only its own
# directory is on sys.path. Put this file's own package root -- the
# directory holding the pgai_agent_kanban/ this file sits in -- first, so
# the imports below resolve from the same tree, never another. Imported as
# a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.claude_session_usage import model_rates  # noqa: E402
from pgai_agent_kanban.lib.metrics.common import load_json_object  # noqa: E402
from pgai_agent_kanban.lib.token_capture import UNPRICED_KEY  # noqa: E402
from pgai_agent_kanban.metrics.saved_task_figures import FIGURES_KEY, held_task_ids  # noqa: E402
from pgai_agent_kanban.metrics.task_tokens import (  # noqa: E402
    TOKENS_JSON,
    normalise_version,
    record_timestamp,
    scan_tasks,
    timestamp_utc_day,
)

__all__ = [
    "TokensInput",
    "day_inputs",
    "kept_reason",
    "needs_rebuild",
    "rc_inputs",
    "recorded_tasks",
    "scan_inputs",
    "stale_days",
]

STALE = "stale"
FRESH = "fresh"


@dataclasses.dataclass(frozen=True)
class TokensInput:
    """One task's ``tokens.json`` as a roll-up input.

    Attributes:
        day:        The UTC day (``YYYY-MM-DD``) its timestamp falls on; None
                    when it has no parseable timestamp.
        rc_version: The release it is attributed to (``vX.Y.Z``); ``""`` when none.
        mtime:      The file's modification time.
        task_id:    The task folder's name, the ``task_id`` the roll-ups record.
        carries_tokens: True when it records a token count above 0 that the
                    aggregator counts: input, output, cache creation or cache
                    read, summed over ``model_usage`` for the per-model shape,
                    the top-level counts for the flat shape. False for an
                    uncaptured record, which the roll-ups count at zero.
        table_priced_models: The models whose tokens the aggregator prices
                    from the price table: the ``model`` of a flat record
                    (``unknown`` when it names none), each ``model_usage``
                    entry marked ``"unpriced": true``. Empty for an
                    uncaptured record.
        invocations: Its ``invocations`` count (1 when it records none), the
                    most calls a roll-up counts for it.
        token_total: Its input, output, cache creation and cache read
                    counts, summed: the most tokens a roll-up counts for it.
        cost_usd:   The cost it records: its ``total_cost_usd`` in the
                    per-model shape, 0 when uncaptured; None for a flat
                    record, which the aggregator prices from the table.
    """

    day: str | None
    rc_version: str
    mtime: float
    task_id: str = ""
    carries_tokens: bool = False
    table_priced_models: frozenset[str] = frozenset()
    invocations: int = 0
    token_total: float = 0.0
    cost_usd: float | None = None


#: The token counts the aggregator reads from a ``model_usage`` entry or a flat record.
_TOKEN_COUNT_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")

#: A roll-up row's token counts (an RC ``tasks`` entry, a day ``task_figures`` entry).
_ROW_TOKEN_KEYS = ("input", "output", "cache_creation_tokens", "cache_read_tokens")

#: The token counts of a roll-up's saved totals: a usage roll-up's ``totals``, a metrics one's ``tokens.total``.
_SAVED_TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
    "input",
    "output",
    "cache_read",
    "cache_write",
)


def _number(value: object) -> float:
    """*value* as a number; 0 for anything that is not one (a bool included)."""
    if isinstance(value, bool):
        return 0.0
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _record_carries_tokens(record: dict) -> bool:
    """True when a ``scan_tasks`` record holds a token count above 0 the aggregator counts.

    The per-model shape (``new_schema``) is read from its ``model_usage``
    entries, the flat shape from its top-level counts -- the counts each
    roll-up row is built from. An uncaptured record carries none.
    """
    if not record.get("captured", True):
        return False
    return any(_number(source.get(key)) > 0 for source in _token_sources(record) for key in _TOKEN_COUNT_KEYS)


def _token_sources(record: dict) -> list[dict]:
    """Where a ``scan_tasks`` record's token counts are: its ``model_usage`` entries, or itself when flat."""
    tokens = record.get("tokens")
    if not isinstance(tokens, dict):
        return []
    if record.get("new_schema"):
        model_usage = tokens.get("model_usage")
        return [e for e in model_usage.values() if isinstance(e, dict)] if isinstance(model_usage, dict) else []
    return [tokens]


def _record_token_total(record: dict) -> float:
    """The four token counts of a ``scan_tasks`` record, summed: the most tokens a roll-up counts for it."""
    return sum(_number(source.get(key)) for source in _token_sources(record) for key in _TOKEN_COUNT_KEYS)


def _record_table_priced_models(record: dict) -> frozenset[str]:
    """The models of a ``scan_tasks`` record whose tokens the aggregator prices from the price table.

    A flat record's ``model`` (``unknown`` when empty), or each per-model
    (``new_schema``) ``model_usage`` entry marked ``"unpriced": true``. An
    uncaptured record, which the roll-ups count at zero, has none.
    """
    tokens = record.get("tokens")
    if not record.get("captured", True) or not isinstance(tokens, dict):
        return frozenset()
    if not record.get("new_schema"):
        return frozenset({str(tokens.get("model") or "unknown")})
    model_usage = tokens.get("model_usage")
    if not isinstance(model_usage, dict):
        return frozenset()
    return frozenset(
        str(name) for name, entry in model_usage.items() if isinstance(entry, dict) and entry.get(UNPRICED_KEY) is True
    )


def _record_cost(record: dict) -> float | None:
    """The cost a ``scan_tasks`` record states (see ``TokensInput.cost_usd``); None when the table would price it."""
    tokens = record.get("tokens")
    if not record.get("captured", True) or not isinstance(tokens, dict):
        return 0.0
    if not record.get("new_schema"):
        return None
    return _number(tokens.get("total_cost_usd"))


def scan_inputs(tasks_dir: pathlib.Path) -> list[TokensInput]:
    """Every task ``tokens.json`` under *tasks_dir* (and the project's archive), as roll-up inputs."""
    inputs: list[TokensInput] = []
    for record in scan_tasks(pathlib.Path(tasks_dir)):
        try:
            mtime = (record["task_dir"] / TOKENS_JSON).stat().st_mtime
        except OSError:
            continue
        day = timestamp_utc_day(record_timestamp(record))
        version = normalise_version(record.get("rc_version") or "")
        inputs.append(
            TokensInput(
                day.isoformat() if day else None,
                version,
                mtime,
                str(record["task_id"]),
                _record_carries_tokens(record),
                _record_table_priced_models(record),
                int(_number(record["tokens"].get("invocations", 1)) or 1),
                _record_token_total(record),
                _record_cost(record),
            )
        )
    return inputs


@dataclasses.dataclass(frozen=True)
class _Recorded:
    """What a roll-up says about the tasks it counted: their IDs, or only how many.

    ``held`` names the tasks whose own figures it holds, which a rebuild can
    carry when their folder is gone; ``zero_token_rows`` those whose row
    records a cost above 0 and no tokens at all. ``unpriced_models`` is its
    own ``unpriced_models`` list: the models it counted at $0.00 for want of
    a price. ``invocations``, ``token_total`` and ``cost_usd`` are the
    saved totals of a roll-up that does not name its tasks (None when it
    records none).
    """

    task_ids: frozenset[str] | None = None
    count: int | None = None
    invocations: float | None = None
    token_total: float | None = None
    cost_usd: float | None = None
    held: frozenset[str] = frozenset()
    zero_token_rows: frozenset[str] = frozenset()
    unpriced_models: frozenset[str] = frozenset()


def _zero_token_rows(data: dict) -> frozenset[str]:
    """The task IDs whose roll-up row has a ``cost_usd`` above 0 and all four token counts 0."""
    figures = data.get(FIGURES_KEY)
    if isinstance(figures, dict):
        rows = [(str(task_id), row) for task_id, row in figures.items() if isinstance(row, dict)]
    elif isinstance(data.get("tasks"), list):
        rows = [(str(row.get("task_id")), row) for row in data["tasks"] if isinstance(row, dict)]
    else:
        return frozenset()
    return frozenset(
        task_id
        for task_id, row in rows
        if _number(row.get("cost_usd")) > 0 and all(_number(row.get(key)) == 0 for key in _ROW_TOKEN_KEYS)
    )


def _read_recorded(rollup: pathlib.Path) -> _Recorded:
    """The tasks *rollup* records; both fields None when it records neither or cannot be read."""
    try:
        data = json.loads(pathlib.Path(rollup).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return _Recorded()
    if not isinstance(data, dict):
        return _Recorded()
    listed = data.get("unpriced_models")
    unpriced = frozenset(str(m) for m in listed) if isinstance(listed, list) else frozenset()
    ids = data.get("task_ids")
    if isinstance(ids, list):
        return _Recorded(
            task_ids=frozenset(str(i) for i in ids),
            held=held_task_ids(data),
            zero_token_rows=_zero_token_rows(data),
            unpriced_models=unpriced,
        )
    tasks = data.get("tasks")
    if isinstance(tasks, list):
        return _Recorded(
            task_ids=frozenset(str(t.get("task_id")) for t in tasks if isinstance(t, dict)),
            held=held_task_ids(data),
            zero_token_rows=_zero_token_rows(data),
            unpriced_models=unpriced,
        )
    count = tasks.get("total") if isinstance(tasks, dict) else None
    # The saved totals: ``totals`` in a usage roll-up, ``tokens.total`` in a metrics one.
    totals = data.get("totals")
    if not isinstance(totals, dict):
        tokens = data.get("tokens")
        totals = tokens.get("total") if isinstance(tokens, dict) else None
    totals = totals if isinstance(totals, dict) else {}
    token_keys = [key for key in _SAVED_TOKEN_KEYS if key in totals]
    return _Recorded(
        count=count if isinstance(count, int) and not isinstance(count, bool) else None,
        invocations=_number(totals["invocations"]) if "invocations" in totals else None,
        token_total=sum(_number(totals[key]) for key in token_keys) if token_keys else None,
        cost_usd=_number(totals["cost_usd"]) if "cost_usd" in totals else None,
    )


def recorded_tasks(rollup: pathlib.Path) -> frozenset[str] | None:
    """The task IDs *rollup* says it counted; None when it does not name them."""
    return _read_recorded(rollup).task_ids


def _shrink_reason(rollup: pathlib.Path, own: list[TokensInput], project_inputs: list[TokensInput]) -> str | None:
    """Why a rebuild of the existing *rollup* would drop history nothing else holds; None if not.

    A task it counted that is gone from the project but whose own figures
    it holds is carried by the rebuild, so it is no reason to keep it.
    """
    if not pathlib.Path(rollup).is_file():
        return None
    recorded = _read_recorded(rollup)
    if recorded.task_ids is not None:
        existing = {i.task_id for i in own} | {i.task_id for i in project_inputs}
        lost = recorded.task_ids - existing - recorded.held
        if lost:
            return (
                f"{len(lost)} of the {len(recorded.task_ids)} task(s) it counts no longer exist "
                "and it holds no figures of their own to carry"
            )
        return None
    if not own:
        return "it names no tasks and no task tokens.json falls in its scope now"
    # It cannot say which task is missing, so a rebuild holding less than
    # its saved totals is taken to have lost one.
    if recorded.count is not None and recorded.count > len(own):
        return f"it names no tasks and counts {recorded.count} task(s); {len(own)} fall in its scope now"
    if recorded.invocations is not None and recorded.invocations > sum(i.invocations for i in own):
        return "it names no tasks and the tasks in its scope now hold fewer calls than it counts"
    if recorded.token_total is not None and recorded.token_total > sum(i.token_total for i in own):
        return "it names no tasks and the tasks in its scope now hold fewer tokens than it counts"
    costs = [i.cost_usd for i in own]
    if recorded.cost_usd is not None and None not in costs and round(recorded.cost_usd - sum(costs), 6) > 0:
        return "it names no tasks and the tasks in its scope now hold less cost than it counts"
    return None


@functools.lru_cache(maxsize=4)
def _price_table(path: str, version: tuple[int, int, int]) -> dict:
    """The price table at *path*; ``{}`` when it cannot be read.

    *version* is the file's inode, size and modification time: the cache
    key, so a report that checks many roll-ups parses the table once and a
    replaced or edited table is read again.
    """
    loaded, _reason = load_json_object(pathlib.Path(path))
    return loaded or {}


def _newly_priced(
    written: float, recorded: _Recorded, own: list[TokensInput], pricing_table: pathlib.Path | None
) -> bool:
    """True when the price table, modified after the roll-up was *written*, now lists a model the
    roll-up counted at $0.00 and one of its inputs *own* has tokens on that model priced from the table."""
    if pricing_table is None or not recorded.unpriced_models:
        return False
    candidates = recorded.unpriced_models & frozenset().union(*(i.table_priced_models for i in own))
    if not candidates:
        return False
    try:
        stat = pathlib.Path(pricing_table).stat()
    except OSError:
        return False
    if stat.st_mtime <= written:
        return False
    table = _price_table(str(pricing_table), (stat.st_ino, stat.st_size, stat.st_mtime_ns))
    return any(model_rates(table, model) is not None for model in candidates)


def _stale(
    rollup: pathlib.Path,
    own: list[TokensInput],
    project_inputs: list[TokensInput],
    pricing_table: pathlib.Path | None = None,
) -> bool:
    """True when *rollup* no longer matches its inputs or the price table (the module docstring's staleness rules)."""
    try:
        written = pathlib.Path(rollup).stat().st_mtime
    except OSError:
        return True
    recorded = _read_recorded(rollup)
    return _out_of_date(written, recorded, own, project_inputs) or _newly_priced(written, recorded, own, pricing_table)


def _out_of_date(
    written: float, recorded: _Recorded, own: list[TokensInput], project_inputs: list[TokensInput]
) -> bool:
    """True when a roll-up *written* then, recording *recorded*, no longer matches its inputs."""
    newest = max((i.mtime for i in own), default=None)
    if newest is not None and written < newest:
        return True
    own_ids = {i.task_id for i in own}
    elsewhere = [i for i in project_inputs if i.task_id not in own_ids]
    if any(i.carries_tokens and i.task_id in recorded.zero_token_rows for i in own):
        return True
    if recorded.task_ids is not None:
        if own_ids - recorded.task_ids:
            return True
        return any(i.task_id in recorded.task_ids for i in elsewhere)
    if recorded.count is not None and recorded.count == len(own):
        return False
    return any(i.mtime > written for i in elsewhere)


def kept_reason(
    rollup: pathlib.Path,
    inputs: Iterable[TokensInput],
    project_inputs: Iterable[TokensInput] = (),
    *,
    pricing_table: pathlib.Path | None = None,
) -> str | None:
    """Why *rollup* is read as saved although it is stale (its inputs or the price table changed); None otherwise.

    It is kept rather than rebuilt when a rebuild would shrink it (the
    module docstring's rules); a roll-up that still matches its inputs, or
    that a rebuild would not shrink, gets None.

    Args:
        rollup:         The roll-up file; a missing one is never kept.
        inputs:         The tasks that map to it now.
        project_inputs: Every task ``tokens.json`` of the project (may include
                        *inputs*); a task it names that is in neither is gone.
        pricing_table:  The price table the aggregator prices from; without
                        it a model the table has come to list makes nothing
                        stale.
    """
    own, everything = list(inputs), list(project_inputs)
    reason = _shrink_reason(rollup, own, everything)
    return reason if reason is not None and _stale(rollup, own, everything, pricing_table) else None


def needs_rebuild(
    rollup: pathlib.Path,
    inputs: Iterable[TokensInput],
    project_inputs: Iterable[TokensInput] = (),
    *,
    pricing_table: pathlib.Path | None = None,
) -> bool:
    """True when *rollup* is stale and a rebuild would not shrink it (the module docstring's rules).

    Args:
        rollup:         The roll-up file.
        inputs:         The tasks that map to it now.
        project_inputs: Every task ``tokens.json`` of the project (may include
                        *inputs*); without them a task that moved away from
                        the roll-up is not noticed, and every task it names
                        outside *inputs* reads as gone.
        pricing_table:  The price table the aggregator prices from; without
                        it a model the table has come to list makes nothing
                        stale.
    """
    own, everything = list(inputs), list(project_inputs)
    return _stale(rollup, own, everything, pricing_table) and _shrink_reason(rollup, own, everything) is None


def day_inputs(inputs: Iterable[TokensInput], day: str) -> list[TokensInput]:
    """The inputs whose timestamp falls on the UTC *day*."""
    return [i for i in inputs if i.day == day]


def rc_inputs(inputs: Iterable[TokensInput], version: str) -> list[TokensInput]:
    """The inputs attributed to the release *version* (a missing ``v`` is added)."""
    wanted = normalise_version(version)
    return [i for i in inputs if i.rc_version == wanted]


def stale_days(
    rollup_dir: pathlib.Path,
    inputs: Sequence[TokensInput],
    first: str,
    last: str,
    *,
    pricing_table: pathlib.Path | None = None,
) -> list[str]:
    """The days from *first* to *last* (inclusive) whose roll-up is stale.

    The roll-up of day D is ``<rollup_dir>/<D>.json``. A day is considered
    when it has inputs or a roll-up file; a day with neither has nothing to
    build. A roll-up file left with no input -- every task it counted now
    maps to another day -- is stale, so its rebuild empties it; one that
    :func:`kept_reason` keeps (a task it counted is gone, or it names no
    tasks) is not. *pricing_table* is :func:`needs_rebuild`'s.
    """
    inputs = list(inputs)
    rollup_dir = pathlib.Path(rollup_dir)
    days = {i.day for i in inputs if i.day is not None and first <= i.day <= last}
    if rollup_dir.is_dir():
        days.update(
            p.stem for p in rollup_dir.glob("*.json") if len(p.stem) == 10 and first <= p.stem <= last
        )
    return [
        day
        for day in sorted(days)
        if needs_rebuild(rollup_dir / f"{day}.json", day_inputs(inputs, day), inputs, pricing_table=pricing_table)
    ]


def main(argv: list[str] | None = None) -> int:
    """Print ``stale`` or ``fresh`` for one day roll-up, or one release's input count (see the module docstring)."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.metrics.rollup_freshness",
        description="Say whether a token roll-up no longer matches the tokens.json files it is built from.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    day = subparsers.add_parser(
        "day",
        help="one day's roll-up",
        description=(
            "Print 'stale' when ROLLUP is missing, older than the newest tokens.json whose "
            "timestamp falls on DAY, still counts a task now recorded on another day, or holds a task's row "
            "with a cost and no tokens while that task's tokens.json records tokens; else 'fresh'. "
            "A roll-up a rebuild would shrink -- a task it counts is gone and it holds no figures of that "
            "task's own, or it names no tasks and no tokens.json falls on DAY -- is 'fresh'."
        ),
    )
    day.add_argument("rollup", metavar="ROLLUP", help="the roll-up, e.g. projects/<name>/metrics/day/2026-11-22.json")
    day.add_argument("--tasks-dir", required=True, help="the project's tasks/ directory")
    day.add_argument("--day", required=True, metavar="YYYY-MM-DD", help="the UTC day the roll-up covers")
    count = subparsers.add_parser(
        "inputs",
        help="how many task tokens.json files one release's roll-up is built from",
        description=(
            "Print how many task tokens.json files (live and archived) are attributed to the release VERSION "
            "by their README's '## Release Version'; 0 when none."
        ),
    )
    count.add_argument("--tasks-dir", required=True, help="the project's tasks/ directory")
    count.add_argument(
        "--rc", required=True, metavar="VERSION", help="the release, e.g. v1.4.0 (a missing 'v' is added)"
    )
    args = parser.parse_args(argv)
    inputs = scan_inputs(pathlib.Path(args.tasks_dir))
    if args.command == "inputs":
        print(len(rc_inputs(inputs, args.rc)))
        return 0
    print(STALE if needs_rebuild(pathlib.Path(args.rollup), day_inputs(inputs, args.day), inputs) else FRESH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
