"""
pgai_agent_kanban.lib.metrics.costs — the token-usage and cost report.

``cost_report()`` is the one implementation of ``scripts/cost-report.sh``:
it parses the script's own arguments, resolves the project, pricing file
and scope, reads the roll-ups ``pm-agent/aggregate_tokens.py``
writes (``usage/daily/<YYYY-MM-DD>.json`` and
``usage/rc/<version>-tokens.json``) and renders the human-readable report
or the CSV rows. ``cost-report.sh`` reaches it through
``pp_run_ops pgai_agent_kanban.lib.metrics cost_report`` and ``GET /costs``
calls it in process with the route's query parameters as the same
arguments, so the two print the same bytes.

SCOPES
------
``--month YYYY-MM`` (default: the current month), ``--day YYYY-MM-DD``,
``--rc <version>`` (a missing leading ``v`` is added), and the date ranges
``--week [YYYY-Www|current]``, ``--year [YYYY|current]``, ``--since``,
``--until`` and ``--last N`` (alias ``--last-N-days``), which become one
``range`` scope whose value is ``START|END|LABEL``. At most one scope group
may be given; ``--since`` with ``--until`` is one group.

A ``--week YYYY-Www`` starts on the Monday that is ``(W-1)*7 - D + 1``
days after 1 January, D being 1 January's ISO weekday (1 = Monday); a week
or year that reaches past today ends today.

COST SOURCE
-----------
Totals are the aggregator's ``cost_usd`` fields, summed; nothing is
recomputed from token counts here. A roll-up carrying per-category costs
(``input_cost_usd`` and its siblings) was priced from the pricing table by
the aggregator, which the report announces with a warning block above its
header naming the table file, and shows as per-category cost columns. A
roll-up's ``unpriced_models`` (models the table has no rates for, counted at
cost 0) adds one line to that block naming each model.

CODE-GRAPH QUERIES
------------------
A roll-up whose tasks ran the code-graph verb carries a
``codegraph_queries`` block (``pm-agent/aggregate_tokens.py`` documents
it). The report sums the blocks' ``total`` over every roll-up the scope
absorbs and prints it as one ``codegraph_queries:`` line under ``Total
invocations:``; a scope whose roll-ups carry no block, or a zero total,
prints no line, so its report is unchanged. The CSV rows never carry it.

PRICING
-------
``token_pricing.json`` is the kanban's table, resolved by
:func:`pgai_agent_kanban.lib.token_pricing.find_pricing_table` -- the
resolver ``pm-agent/aggregate_tokens.py`` shares: ``<kanban
root>/scripts/lib/token_pricing.json`` (the install layout), else the copy
in the tree this package ships in (``team/scripts/lib/`` in a source
checkout). A project's ``dev_tree_path`` is never read, so every project
gets the same table. Only its ``subscriptions`` block is used, for the
subscription comparison, and its path, for the warning block; without the
file that block is left out and a warning naming the expected path goes to
stderr.

MISSING AND STALE ROLL-UPS
--------------------------
Before it reads a scope, ``cost_report()`` rebuilds every roll-up in it that
is stale -- missing, older than the newest task ``tokens.json`` it is built
from, or still counting a task whose record has moved to another day or
release (:mod:`pgai_agent_kanban.metrics.rollup_freshness` says which) -- so
a cost recorded after an earlier report is never left out and a task
dispatched again on a later day is counted on that day only. A roll-up is
never rebuilt into less than it holds: a task it counts whose folder has
since been purged is carried into the rebuild from the roll-up's own
per-task figures (:mod:`pgai_agent_kanban.metrics.saved_task_figures`). One
that counts such a task without holding its figures, or that names no tasks
and has none in its scope now, is read as saved; when its inputs changed
since it was written, so it would otherwise have been rebuilt, the report
says so in one ``NOTE:`` line on stderr naming it
(``rollup_freshness.kept_reason``). ``--rc`` and ``--day``
rebuild their one roll-up; ``--month`` and the ranges rebuild each stale
day in the scope, a day roll-up left with no task included, in one
aggregator run, and a month with no day roll-up at all builds every roll-up
(``--all``). It hands the aggregator's path and arguments to its *aggregate*
callable. The aggregator is the caller's when it exists, else the one
:func:`pgai_agent_kanban.lib.token_pricing.find_aggregator` resolves the
same way as the pricing table.

A caller that must not start a process (``GET /costs``) passes None:
nothing is rebuilt, the scope is reported as its roll-ups stand ("no data"
when they are missing), and each stale roll-up that a rebuild would change
gets one ``WARNING:`` line naming its path and the ``cost-report.sh``
command that rebuilds it (:func:`stale_rollup_warnings`), in the caller's
*warnings* list when it passes one, else on stderr.
"""

from __future__ import annotations

import calendar
import csv
import dataclasses
import datetime
import io
import pathlib
import re
from typing import TYPE_CHECKING, Any
from collections.abc import Callable, Sequence

from ..token_pricing import PRICING_REL_PATH, find_aggregator, find_pricing_table
from .common import TextOutput, TextResult, codegraph_query_total, load_json_object

if TYPE_CHECKING:
    from ...metrics.rollup_freshness import TokensInput

__all__ = [
    "CostReportArgs",
    "RollupRecord",
    "Aggregate",
    "cost_report",
    "parse_cost_report_args",
    "resolve_range",
    "script_help",
    "stale_rollup_warnings",
]

#: Runs the aggregator: called with its path and its arguments.
Aggregate = Callable[[str, list[str]], None]

#: Rebuilds roll-ups: called with the aggregator arguments and the roll-ups a
#: rebuild would change (missing ones with no task to build from left out).
Rebuild = Callable[[list[str], list[pathlib.Path]], None]

_USAGE_HINT = "Run with --help for usage."

#: A --month value: four year digits, a dash, and a month 01-12.
_MONTH_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")

_FOOTER = (
    "",
    "--- New metrics surface (per-RC rollup + streaming) ---",
    "  metrics-report.sh --rc <version>   per-RC JSON rollup",
    "  metrics-report.sh --csv             cumulative RC history CSV",
    "  metrics-report.sh --format jsonl    JSON Lines for streaming",
    "  metrics-report.sh --tail            live-tail RC close events",
    "  metrics-report.sh --help            full usage",
)

def _table_priced_banner(pricing_file: str, unpriced_models: Sequence[str]) -> list[str]:
    """The warning block above the header of a report holding costs priced from the price table.

    It names the table file to keep current and, when some records named a
    model the table has no rates for, each such model and that those records
    are counted at $0.00.
    """
    lines = [
        "*** WARNING: some or all costs in this report were computed from the price table",
        f"*** {pricing_file} -- keep its per-model rates current.",
    ]
    if unpriced_models:
        lines.append(f"*** No price in that table for: {', '.join(unpriced_models)} -- counted at $0.00.")
    lines.append("")
    return lines


_CSV_HEADER = (
    "scope_type",
    "scope_value",
    "project",
    "total_input_tokens",
    "total_output_tokens",
    "total_cache_create_tokens",
    "total_cache_read_tokens",
    "total_cost_usd",
    "total_invocations",
    "days_with_activity",
    "rcs_shipped",
    "agent",
    "agent_input_tokens",
    "agent_output_tokens",
    "agent_cost_usd",
    "agent_invocations",
    "model",
    "model_input_tokens",
    "model_output_tokens",
    "model_cost_usd",
    "model_invocations",
)


class _Stop(Exception):
    """Ends a run early with the given exit code (stdout/stderr already recorded)."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


class _Run(TextOutput):
    """The stdout and stderr lines one report run produces, and its two early exits."""

    def fail(self, *lines: str) -> _Stop:
        self.err.extend(lines)
        return _Stop(1)

    def no_data(self, scope_label: str) -> _Stop:
        self.out.append(f"no data for {scope_label}")
        return _Stop(0)


# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class CostReportArgs:
    """cost-report.sh's arguments, as parsed."""

    scope_type: str = "month"
    scope_value: str = ""
    project: str = ""
    csv_mode: bool = False
    kanban_root_override: str = ""
    scope_flag: str = ""
    since: str = ""
    until: str = ""
    week: str | None = None
    year: str | None = None
    last: str | None = None
    help: bool = False


def parse_cost_report_args(argv: Sequence[str], run: _Run, default_project: str = "") -> CostReportArgs:
    """Parse *argv* left to right, the way cost-report.sh always has.

    A usage error records its message on *run* and raises ``_Stop(1)``;
    ``-h``/``--help`` sets ``help`` and stops parsing.
    """
    args = CostReportArgs(project=default_project)
    argv = list(argv)

    def _set_scope_flag(flag: str) -> None:
        if args.scope_flag:
            if (args.scope_flag, flag) in (("--since", "--until"), ("--until", "--since")):
                args.scope_flag = f"{args.scope_flag}+{flag}"
                return
            raise run.fail(
                f"ERROR: conflicting scope flags: {args.scope_flag} and {flag} cannot be combined.",
                _USAGE_HINT,
            )
        args.scope_flag = flag

    def _value(i: int, message: str) -> str:
        value = argv[i + 1] if i + 1 < len(argv) else ""
        if not value:
            raise run.fail(message)
        return value

    def _optional_value(i: int) -> str | None:
        value = argv[i + 1] if i + 1 < len(argv) else ""
        return value if value and not value.startswith("--") else None

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--month":
            value = _value(i, "ERROR: --month requires YYYY-MM argument")
            if not _MONTH_RE.fullmatch(value):
                raise run.fail(f"ERROR: --month requires YYYY-MM with a month 01-12 (got '{value}')", _USAGE_HINT)
            _set_scope_flag("--month")
            args.scope_type, args.scope_value = "month", value
            i += 2
        elif arg == "--day":
            value = _value(i, "ERROR: --day requires YYYY-MM-DD argument")
            _set_scope_flag("--day")
            args.scope_type, args.scope_value = "day", value
            i += 2
        elif arg == "--rc":
            value = _value(i, "ERROR: --rc requires a version argument")
            _set_scope_flag("--rc")
            args.scope_type, args.scope_value = "rc", value
            i += 2
        elif arg in ("--week", "--year"):
            _set_scope_flag(arg)
            args.scope_type = "range"
            value = _optional_value(i)
            setattr(args, arg[2:], value if value is not None else "current")
            i += 2 if value is not None else 1
        elif arg in ("--since", "--until"):
            value = _value(i, f"ERROR: {arg} requires YYYY-MM-DD argument")
            _set_scope_flag(arg)
            args.scope_type = "range"
            setattr(args, arg[2:], value)
            i += 2
        elif arg in ("--last", "--last-N-days"):
            value = _value(i, f"ERROR: {arg} requires an integer argument")
            _set_scope_flag(arg)
            args.scope_type = "range"
            args.last = value
            i += 2
        elif arg == "--project":
            args.project = _value(i, "ERROR: --project requires a name argument")
            i += 2
        elif arg == "--csv":
            args.csv_mode = True
            i += 1
        elif arg == "--kanban-root":
            args.kanban_root_override = _value(i, "ERROR: --kanban-root requires a path argument")
            i += 2
        elif arg in ("-h", "--help"):
            args.help = True
            return args
        else:
            raise run.fail(f"ERROR: unknown argument: {arg}", _USAGE_HINT)
    return args


def script_help(script: str) -> str:
    """The script's usage text: its header comment from line 2 up to ``set -euo pipefail``.

    Each line loses a leading ``#`` and the one space after it, if any.
    """
    lines = pathlib.Path(script).read_text(encoding="utf-8").splitlines(keepends=True)
    out: list[str] = []
    for index, line in enumerate(lines[1:], start=2):
        if index > 2 and line.startswith("set -euo pipefail"):
            break
        out.append(re.sub(r"^# ?", "", line))
    return "".join(out)


def resolve_range(args: CostReportArgs, today: datetime.date, run: _Run) -> str:
    """The ``START|END|LABEL`` value of a range scope; a bad value stops the run."""
    today_str = today.isoformat()
    if args.week is not None:
        if args.week == "current":
            start = today - datetime.timedelta(days=today.isoweekday() - 1)
            end = today_str
            label = f"Week {start.year}-W{start.isocalendar()[1]:02d} ({start.isoformat()} through {end})"
        else:
            year_part = args.week.rsplit("-W", 1)[0]
            week_part = args.week.rsplit("-W", 1)[-1]
            try:
                jan1 = datetime.date(int(year_part), 1, 1)
                offset = (int(week_part) - 1) * 7 - jan1.isoweekday() + 1
                start = jan1 + datetime.timedelta(days=offset)
            except (ValueError, OverflowError):
                raise run.fail(f"ERROR: --week requires YYYY-Www or current (got '{args.week}')")
            end = (start + datetime.timedelta(days=6)).isoformat()
            if end > today_str:
                end = today_str
            label = f"Week {args.week} ({start.isoformat()} through {end})"
        return f"{start.isoformat()}|{end}|{label}"
    if args.year is not None:
        if args.year == "current":
            start_str = f"{today.year}-01-01"
            return f"{start_str}|{today_str}|Year {today.year} YTD ({start_str} through {today_str})"
        start_str, end = f"{args.year}-01-01", f"{args.year}-12-31"
        if end > today_str:
            end = today_str
        return f"{start_str}|{end}|Year {args.year} ({start_str} through {end})"
    if args.last is not None:
        if not re.fullmatch(r"[0-9]+", args.last):
            raise run.fail(f"ERROR: --last requires a positive integer argument (got '{args.last}')")
        if int(args.last) < 1:
            raise run.fail(f"ERROR: --last requires N >= 1 (got {args.last}). Use --day today for a single day.")
        start = today - datetime.timedelta(days=int(args.last) - 1)
        return f"{start.isoformat()}|{today_str}|Last {args.last} days ({start.isoformat()} through {today_str})"
    if args.since and args.until:
        return f"{args.since}|{args.until}|Range {args.since} through {args.until}"
    if args.since:
        return f"{args.since}|{today_str}|Since {args.since} through {today_str}"
    return f"earliest|{args.until}|Through {args.until}"


# ---------------------------------------------------------------------------
# Roll-ups
# ---------------------------------------------------------------------------


def _blank_breakdown() -> dict[str, Any]:
    return {"input": 0, "output": 0, "cost_usd": 0.0, "invocations": 0}


@dataclasses.dataclass
class RollupRecord:
    """The totals and breakdowns of every roll-up absorbed for one scope."""

    total_input: int = 0
    total_output: int = 0
    total_cache_create: int = 0
    total_cache_read: int = 0
    total_cost: float = 0.0
    total_input_cost: float = 0.0
    total_cache_create_cost: float = 0.0
    total_cache_read_cost: float = 0.0
    total_output_cost: float = 0.0
    total_invocations: int = 0
    by_agent: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    by_model: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    days_with_activity: int = 0
    rcs_shipped: int = 0
    days_observed: int = 0
    scope_label: str = ""
    daily_costs: list[float] = dataclasses.field(default_factory=list)
    # True once an absorbed roll-up carried per-category costs, which the
    # aggregator writes only when it priced tokens from the pricing table.
    has_legacy_data: bool = False
    # Models the absorbed roll-ups' "unpriced_models" named: table-priced
    # records the table had no rates for, counted at cost 0.
    unpriced_models: set[str] = dataclasses.field(default_factory=set)
    # The code-graph verb runs the absorbed roll-ups counted (CODE-GRAPH QUERIES above).
    codegraph_queries: int = 0

    def _add_totals(self, i: int, o: int, cc: int, cr: int, cost: float, inv: int, category: tuple) -> None:
        i_cost, cc_cost, cr_cost, o_cost = category
        if i_cost + cc_cost + cr_cost + o_cost > 0:
            self.has_legacy_data = True
        self.total_input += i
        self.total_output += o
        self.total_cache_create += cc
        self.total_cache_read += cr
        self.total_input_cost += i_cost
        self.total_cache_create_cost += cc_cost
        self.total_cache_read_cost += cr_cost
        self.total_output_cost += o_cost
        self.total_cost += cost
        self.total_invocations += inv

    @staticmethod
    def _add(table: dict[str, dict[str, Any]], key: str, i: int, o: int, cost: float, inv: int) -> None:
        entry = table.setdefault(key, _blank_breakdown())
        entry["input"] += i
        entry["output"] += o
        entry["cost_usd"] += cost
        entry["invocations"] += inv

    def absorb_rc_file(self, data: dict[str, Any]) -> None:
        """Absorb an RC roll-up: one entry per task, then one RC shipped."""
        for task in data.get("tasks", []):
            i = int(task.get("input", 0) or 0)
            o = int(task.get("output", 0) or 0)
            cc = int(task.get("cache_creation_tokens", 0) or 0)
            cr = int(task.get("cache_read_tokens", 0) or 0)
            inv = int(task.get("invocations", 1) or 1)
            agent = str(task.get("agent", "unknown")).lower()
            model = str(task.get("model", "unknown"))
            cost = float(task.get("cost_usd", 0) or 0)
            self._add_totals(i, o, cc, cr, cost, inv, _category_costs(task))
            self._add(self.by_agent, agent, i, o, cost, inv)
            self._add(self.by_model, model, i, o, cost, inv)
        self.codegraph_queries += codegraph_query_total(data)
        self._add_unpriced(data)
        self.rcs_shipped += 1

    def _add_unpriced(self, data: dict[str, Any]) -> None:
        models = data.get("unpriced_models")
        if isinstance(models, list):
            self.unpriced_models.update(str(m) for m in models if str(m).strip())

    def absorb_day_file(self, data: dict[str, Any]) -> None:
        """Absorb a daily roll-up: its totals, its by-agent and by-model tables, its shipped RCs."""
        totals = data.get("totals", {})
        i = int(totals.get("input_tokens", 0) or 0)
        o = int(totals.get("output_tokens", 0) or 0)
        cc = int(totals.get("cache_creation_tokens", 0) or 0)
        cr = int(totals.get("cache_read_tokens", 0) or 0)
        cost = float(totals.get("cost_usd", 0) or 0)
        inv = int(totals.get("invocations", 0) or 0)
        self._add_totals(i, o, cc, cr, cost, inv, _category_costs(totals))
        self.codegraph_queries += codegraph_query_total(data)
        self._add_unpriced(data)
        if i > 0 or o > 0 or cc > 0 or cr > 0 or cost > 0:
            self.days_with_activity += 1
            self.daily_costs.append(cost)
        for agent, entry in data.get("by_agent", {}).items():
            self._add(
                self.by_agent,
                agent.lower(),
                int(entry.get("input", 0) or 0),
                int(entry.get("output", 0) or 0),
                float(entry.get("cost_usd", 0) or 0),
                int(entry.get("invocations", 0) or 0),
            )
        for model, entry in data.get("by_model", {}).items():
            self._add(
                self.by_model,
                model,
                int(entry.get("input", 0) or 0),
                int(entry.get("output", 0) or 0),
                float(entry.get("cost_usd", 0) or 0),
                int(entry.get("invocations", 0) or 0),
            )
        for rc in data.get("rcs_shipped", []):
            if rc:
                self.rcs_shipped += 1


def _category_costs(entry: dict[str, Any]) -> tuple[float, float, float, float]:
    """(input, cache creation, cache read, output) cost fields; 0 where absent."""
    return (
        float(entry.get("input_cost_usd", 0) or 0),
        float(entry.get("cache_creation_cost_usd", 0) or 0),
        float(entry.get("cache_read_cost_usd", 0) or 0),
        float(entry.get("output_cost_usd", 0) or 0),
    )


def _load(path: pathlib.Path, run: _Run) -> dict[str, Any] | None:
    """A roll-up file's object; None when absent, a warning on stderr when unreadable."""
    if not path.is_file():
        return None
    data, reason = load_json_object(path)
    if data is None:
        run.err.append(f"WARNING: cannot read {path}: {reason}")
    return data


def _json_files(directory: pathlib.Path, keep: Callable[[pathlib.Path], bool]) -> list[pathlib.Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if keep(p))


def _freshness():
    """:mod:`pgai_agent_kanban.metrics.rollup_freshness`, imported when first needed.

    Its task readers import :mod:`pgai_agent_kanban.lib.token_capture`, which
    imports this package, so a module-level import here would be circular.
    """
    from ...metrics import rollup_freshness

    return rollup_freshness


def _day_args(days: Sequence[str]) -> list[str]:
    """The aggregator arguments that rebuild each of *days*: ``--day D`` per day."""
    return [arg for day in days for arg in ("--day", day)]


def _rollup_scope(rollup: pathlib.Path) -> tuple[str, str] | None:
    """The cost-report scope flag and value of a roll-up path; None for a file that is neither kind."""
    if rollup.parent.name == "daily" and rollup.suffix == ".json":
        return "--day", rollup.stem
    if rollup.parent.name == "rc" and rollup.name.endswith("-tokens.json"):
        return "--rc", rollup.name.removesuffix("-tokens.json")
    return None


def _rollup_inputs(rollup: pathlib.Path, everything: Sequence[TokensInput]) -> list[TokensInput]:
    """The inputs that map to *rollup* now."""
    scope = _rollup_scope(rollup)
    if scope is None:
        return []
    flag, value = scope
    if flag == "--day":
        return _freshness().day_inputs(everything, value)
    return _freshness().rc_inputs(everything, value)


def _worth_rebuilding(rollups: Sequence[pathlib.Path], everything: Sequence[TokensInput]) -> list[pathlib.Path]:
    """The roll-ups a rebuild would change: each that exists or has a task to build from."""
    return [r for r in rollups if r.is_file() or _rollup_inputs(r, everything)]


def _stale_warning(project_dir: pathlib.Path, rollup: pathlib.Path) -> str:
    """One ``WARNING:`` line naming a stale roll-up and the command that rebuilds it."""
    flag, value = _rollup_scope(rollup) or ("--day", rollup.stem)
    command = f"{project_dir.parent.parent}/scripts/cost-report.sh --project {project_dir.name} {flag} {value}"
    return (
        f"WARNING: {rollup} is stale (missing, or out of date with the task tokens.json files it counts) "
        f"and was not rebuilt, so figures read from it may be wrong. Rebuild it: {command}"
    )


def stale_rollup_warnings(
    project_dir: str | pathlib.Path,
    rollups: Sequence[str | pathlib.Path],
    inputs: Sequence[TokensInput] | None = None,
) -> list[str]:
    """One warning per roll-up in *rollups* that is stale and that a rebuild would change.

    Each roll-up is a project's ``usage/daily/<day>.json`` or
    ``usage/rc/<version>-tokens.json``; staleness is
    :func:`pgai_agent_kanban.metrics.rollup_freshness.needs_rebuild`'s. A
    missing roll-up with no task to build it from has nothing to rebuild and
    gets no warning. *inputs* are the project's task ``tokens.json`` files
    (default: scanned from *project_dir*'s ``tasks/``). Reads only.
    """
    project_dir = pathlib.Path(project_dir)
    everything = list(inputs) if inputs is not None else _freshness().scan_inputs(project_dir / "tasks")
    warnings: list[str] = []
    for rollup in dict.fromkeys(pathlib.Path(r) for r in rollups):
        if _rollup_scope(rollup) is None or not _worth_rebuilding([rollup], everything):
            continue
        if _freshness().needs_rebuild(rollup, _rollup_inputs(rollup, everything), everything):
            warnings.append(_stale_warning(project_dir, rollup))
    return warnings


def _note_if_kept(
    run: _Run, rollup: pathlib.Path, own: Sequence[TokensInput], everything: Sequence[TokensInput]
) -> None:
    """One ``NOTE:`` line on stderr when *rollup* is read as saved instead of rebuilt, saying why."""
    reason = _freshness().kept_reason(rollup, own, everything)
    if reason is not None:
        run.err.append(
            f"NOTE: figures read from the saved roll-up {rollup}: {reason}, so it is not rebuilt "
            "(a rebuild would drop their recorded cost)."
        )


def _build_record(
    args: CostReportArgs,
    usage_rc_dir: pathlib.Path,
    usage_daily_dir: pathlib.Path,
    today: datetime.date,
    aggregate: Rebuild,
    run: _Run,
    inputs: Callable[[], list[TokensInput]] = list,
) -> RollupRecord:
    """Absorb every roll-up the scope covers; "no data" stops the run with exit 0.

    *inputs* returns the project's task ``tokens.json`` files as roll-up
    inputs; a roll-up in the scope that is stale (the module docstring's
    MISSING AND STALE ROLL-UPS) is rebuilt through *aggregate* before it is
    read.
    """
    rec = RollupRecord()
    scope_type, scope_value = args.scope_type, args.scope_value
    fresh = _freshness()

    if scope_type == "rc":
        rc_file = usage_rc_dir / f"{scope_value}-tokens.json"
        if fresh.needs_rebuild(rc_file, fresh.rc_inputs(inputs(), scope_value), inputs()):
            aggregate(["--rc", scope_value], _worth_rebuilding([rc_file], inputs()))
        else:
            _note_if_kept(run, rc_file, fresh.rc_inputs(inputs(), scope_value), inputs())
        data = _load(rc_file, run)
        if data is None:
            raise run.no_data(f"rc={scope_value}")
        if not data.get("tasks") and int(data.get("totals", {}).get("invocations", 0)) == 0:
            raise run.no_data(f"rc={scope_value}")
        rec.absorb_rc_file(data)
        rec.scope_label = f"RC {scope_value}"
        return rec

    if scope_type == "day":
        day_file = usage_daily_dir / f"{scope_value}.json"
        if fresh.needs_rebuild(day_file, fresh.day_inputs(inputs(), scope_value), inputs()):
            aggregate(["--day", scope_value], _worth_rebuilding([day_file], inputs()))
        else:
            _note_if_kept(run, day_file, fresh.day_inputs(inputs(), scope_value), inputs())
        data = _load(day_file, run)
        if data is None:
            raise run.no_data(f"day={scope_value}")
        totals = data.get("totals", {})
        if int(totals.get("invocations", 0)) == 0 and float(totals.get("cost_usd", 0)) == 0:
            raise run.no_data(f"day={scope_value}")
        rec.absorb_day_file(data)
        rec.scope_label = f"Day {scope_value}"
        return rec

    if scope_type == "month":
        month_prefix = scope_value

        def _in_month(p: pathlib.Path) -> bool:
            return p.name.startswith(month_prefix) and p.name.endswith(".json")

        day_files = _json_files(usage_daily_dir, _in_month)
        if not day_files:
            month_days = sorted({i.day for i in inputs() if i.day and i.day.startswith(month_prefix)})
            aggregate(["--all"], [usage_daily_dir / f"{day}.json" for day in month_days])
        else:
            stale = fresh.stale_days(usage_daily_dir, inputs(), f"{month_prefix}-01", f"{month_prefix}-31")
            if stale:
                aggregate(_day_args(stale), [usage_daily_dir / f"{day}.json" for day in stale])
        day_files = _json_files(usage_daily_dir, _in_month)
        try:
            month_year, month_m = int(month_prefix[:4]), int(month_prefix[5:7])
        except ValueError:
            raise run.fail(f"ERROR: --month requires YYYY-MM (got '{month_prefix}')")
        if today.year == month_year and today.month == month_m:
            rec.days_observed = today.day
            rec.scope_label = today.strftime("%B %Y")
        else:
            rec.days_observed = calendar.monthrange(month_year, month_m)[1]
            rec.scope_label = f"{month_prefix[:4]}-{month_prefix[5:7]}"
        found_any = False
        for day_file in day_files:
            data = _load(day_file, run)
            if data is None:
                continue
            _note_if_kept(run, day_file, fresh.day_inputs(inputs(), day_file.stem), inputs())
            rec.absorb_day_file(data)
            found_any = True
        rc_seen: set[str] = set()
        for rc_file in _json_files(usage_rc_dir, lambda p: p.name.endswith("-tokens.json")):
            rd = _load(rc_file, run)
            if rd is None:
                continue
            if rd.get("shipped_at", "").startswith(month_prefix):
                rc_seen.add(rd.get("version", ""))
        rec.rcs_shipped = len(rc_seen)
        if not found_any:
            raise run.no_data(f"month={scope_value}")
        return rec

    if scope_type == "range":
        parts = scope_value.split("|", 2)
        if len(parts) != 3:
            raise run.fail(f"ERROR: malformed range scope_value: {scope_value!r}")
        range_start, range_end, range_label = parts

        def _is_day_file(p: pathlib.Path) -> bool:
            return p.suffix == ".json" and len(p.stem) == 10

        all_day_files = _json_files(usage_daily_dir, _is_day_file)
        if range_start == "earliest":
            known_days = [p.stem for p in all_day_files] + [i.day for i in inputs() if i.day]
            if not known_days:
                raise run.no_data("range (no day-rollup files found)")
            range_start = min(known_days)
        stale = fresh.stale_days(usage_daily_dir, inputs(), range_start, range_end)
        if stale:
            aggregate(_day_args(stale), [usage_daily_dir / f"{day}.json" for day in stale])
            all_day_files = _json_files(usage_daily_dir, _is_day_file)
        found_any = False
        for day_file in all_day_files:
            if not range_start <= day_file.stem <= range_end:
                continue
            data = _load(day_file, run)
            if data is None:
                continue
            _note_if_kept(run, day_file, fresh.day_inputs(inputs(), day_file.stem), inputs())
            rec.absorb_day_file(data)
            found_any = True
        if not found_any:
            raise run.no_data(f"range ({range_start} through {range_end})")
        rec.scope_label = range_label
        try:
            rec.days_observed = (
                datetime.date.fromisoformat(range_end) - datetime.date.fromisoformat(range_start)
            ).days + 1
        except (ValueError, AttributeError):
            rec.days_observed = 0
        return rec

    raise run.fail(f"ERROR: unknown scope_type '{scope_type}'")


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _fmt_tokens(n: int) -> str:
    return f"{n:,}"


def _fmt_usd(v: float) -> str:
    if v >= 1000:
        return f"${v:,.0f}"
    return f"${v:.2f}"


def _fmt_pct(part: float, total: float) -> str:
    if total == 0:
        return " 0%"
    return f"{part / total * 100:.0f}%"


def _render_csv(args: CostReportArgs, project: str, rec: RollupRecord) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_CSV_HEADER)
    totals = [
        args.scope_type,
        args.scope_value,
        project,
        rec.total_input,
        rec.total_output,
        rec.total_cache_create,
        rec.total_cache_read,
        round(rec.total_cost, 6),
        rec.total_invocations,
        rec.days_with_activity,
        rec.rcs_shipped,
    ]
    everything = [rec.total_input, rec.total_output, round(rec.total_cost, 6), rec.total_invocations]
    writer.writerow(totals + ["ALL", *everything, "ALL", *everything])
    for agent in sorted(rec.by_agent):
        entry = rec.by_agent[agent]
        writer.writerow(
            totals
            + [agent, entry["input"], entry["output"], round(entry["cost_usd"], 6), entry["invocations"]]
            + [""] * 5
        )
    for model in sorted(rec.by_model):
        entry = rec.by_model[model]
        writer.writerow(
            totals
            + [""] * 5
            + [model, entry["input"], entry["output"], round(entry["cost_usd"], 6), entry["invocations"]]
        )
    return buf.getvalue()


def _shortfall(credit: float, cost: float) -> str:
    diff = credit - cost
    if diff >= 0:
        return f"${diff:.0f} surplus"
    return f"${abs(diff):,.0f} short"


def _render_text(
    args: CostReportArgs, project: str, rec: RollupRecord, pricing: dict[str, Any], pricing_file: str
) -> list[str]:
    scope_type = args.scope_type
    subs = pricing.get("subscriptions", {})
    have_category_costs = (
        rec.total_input_cost != 0
        or rec.total_cache_create_cost != 0
        or rec.total_cache_read_cost != 0
        or rec.total_output_cost != 0
    )
    display_total = rec.total_cost
    proj_monthly: float | None = None
    if scope_type == "month" and rec.days_with_activity:
        proj_monthly = display_total / rec.days_with_activity * 30
    daily_avg = display_total / max(rec.days_with_activity, 1) if scope_type == "month" else None
    if scope_type in ("month", "range") and rec.days_with_activity > 0:
        days_denom: int | None = rec.days_with_activity
    elif scope_type == "day":
        days_denom = 1
    else:
        days_denom = None

    lines: list[str] = []
    if rec.has_legacy_data or rec.unpriced_models:
        lines.extend(_table_priced_banner(pricing_file, sorted(rec.unpriced_models)))
    lines.append(f"=== Token Usage: {rec.scope_label} — {project} ===")
    if scope_type in ("month", "range"):
        lines.append(f"Days with activity: {rec.days_with_activity} / {rec.days_observed or '?'}")
        if scope_type == "month":
            lines.append(f"RCs shipped:        {rec.rcs_shipped}")
    elif scope_type == "day":
        lines.append(f"RCs on this day:    {rec.rcs_shipped}")
    elif scope_type == "rc":
        lines.append(f"RC:                 {args.scope_value}")
    lines.append(f"Total invocations:  {rec.total_invocations:,}")
    if rec.codegraph_queries:
        lines.append(f"codegraph_queries:  {rec.codegraph_queries:,}")
    lines.append("")

    lines.append("Token totals:")
    categories = (
        ("Input (new):", rec.total_input, rec.total_input_cost),
        ("Cache writes:", rec.total_cache_create, rec.total_cache_create_cost),
        ("Cache reads:", rec.total_cache_read, rec.total_cache_read_cost),
        ("Output:", rec.total_output, rec.total_output_cost),
    )
    for label, tokens, cost in categories:
        if have_category_costs:
            lines.append(f"  {label:<16} {_fmt_tokens(tokens):>15} tokens    {_fmt_usd(cost)}")
        else:
            lines.append(f"  {label:<25} {_fmt_tokens(tokens):>15} tokens")
    lines.append("")

    if rec.by_agent:
        lines.append("By agent (cost share):")
        for agent, entry in sorted(rec.by_agent.items(), key=lambda kv: kv[1]["cost_usd"], reverse=True):
            share = f"{agent.upper():<7} {_fmt_usd(entry['cost_usd'])} ({_fmt_pct(entry['cost_usd'], display_total)})"
            if days_denom is not None and days_denom > 0:
                lines.append(f"  {share}  — {entry['invocations'] / days_denom:.0f} invocations/day avg")
            else:
                lines.append(f"  {share}  — {entry['invocations']} invocations")
        lines.append("")

    if rec.by_model:
        lines.append("By model:")
        for model, entry in sorted(rec.by_model.items(), key=lambda kv: kv[1]["cost_usd"], reverse=True):
            lines.append(f"  {model:<28} {_fmt_usd(entry['cost_usd'])} ({_fmt_pct(entry['cost_usd'], display_total)})")
        lines.append("")

    lines.append(f"Total cost:         {_fmt_usd(display_total)}")
    if daily_avg is not None:
        lines.append(f"Daily average:      {_fmt_usd(daily_avg)}")
    if proj_monthly is not None:
        lines.append(f"Projected monthly:  {_fmt_usd(proj_monthly)} (extrapolated from observed days)")
    lines.append("")

    if subs:
        pro_credit = float(subs.get("claude_pro_programmatic_credit", 0))
        max_credit = float(subs.get("claude_max_programmatic_credit", 0))
        plus_credit = float(subs.get("chatgpt_plus", 0))
        pro2_credit = float(subs.get("chatgpt_pro", 0))
        # The projection when there is one, else the scope's own total.
        compare_cost = proj_monthly if proj_monthly is not None else display_total
        lines.append("Subscription comparison:")
        lines.append(
            f"  Anthropic Pro programmatic credit ({_fmt_usd(pro_credit)}):   {_shortfall(pro_credit, compare_cost)}"
        )
        lines.append(
            f"  Anthropic Max programmatic credit ({_fmt_usd(max_credit)}):  {_shortfall(max_credit, compare_cost)}"
        )
        lines.append(f"  Anthropic API direct (pay-as-you-go):           {_fmt_usd(compare_cost)}")
        lines.append(
            f"  Codex via ChatGPT Plus ({_fmt_usd(plus_credit)}):              {_shortfall(plus_credit, compare_cost)}"
        )
        lines.append(
            f"  Codex via ChatGPT Pro ({_fmt_usd(pro2_credit)}):               {_shortfall(pro2_credit, compare_cost)}"
        )
        lines.append("")
        # The Max subscription is prepaid and its credit covers usage up to
        # its own value; usage above it is paid at API rates.
        operator_cost = max_credit + max(0, compare_cost - max_credit)
        if compare_cost > max_credit:
            savings_vs_pure_api = compare_cost - operator_cost
        else:
            savings_vs_pure_api = compare_cost - max_credit
        lines.append("Cheapest if mixed:")
        if savings_vs_pure_api < 0:
            lines.append(
                f"  Max subscription + API overflow: {_fmt_usd(operator_cost)}"
                f" (costs ${abs(savings_vs_pure_api):.0f} MORE vs. pure API at low usage)"
            )
        else:
            lines.append(
                f"  Max subscription + API overflow: {_fmt_usd(operator_cost)}"
                f" (saves {_fmt_usd(savings_vs_pure_api)} vs. pure API)"
            )

    lines.extend(_FOOTER)
    return lines


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


def cost_report(
    argv: Sequence[str],
    *,
    default_kanban_root: str,
    default_project: str = "",
    aggregator: str = "",
    aggregate: Aggregate | None = None,
    help_source: str = "",
    today: datetime.date | None = None,
    warnings: list[str] | None = None,
) -> TextResult:
    """Run cost-report.sh's report for *argv*; return its exit code, stdout and stderr.

    Args:
        argv:                cost-report.sh's arguments, unchanged.
        default_kanban_root: The kanban root when ``--kanban-root`` is not
            given (the CLI passes ``PGAI_AGENT_KANBAN_ROOT_PATH``).
        default_project:     The project when ``--project`` is not given
            (``PGAI_PROJECT_NAME``).
        aggregator:          The aggregator the caller found beside itself;
            when this is empty or missing, the kanban tree's own copy
            (``find_aggregator``) is used.
        aggregate:           Runs the aggregator for a missing or stale
            roll-up, or None to report the scope as it stands.
        help_source:         The script whose header is printed for
            ``--help``.
        today:               "Today" for the default month and the ranges
            (default: the UTC date, the calendar the day roll-ups use).
        warnings:            Receives one ``WARNING:`` line per stale
            roll-up that was not rebuilt (no aggregator ran); when None,
            those lines go to stderr.

    Returns:
        Exit 0 with the report (or a "no data for <scope>" line), or exit 1
        with an ``ERROR:`` line on stderr for a usage or configuration error.
    """
    run = _Run()
    try:
        return _report(
            argv,
            run,
            default_kanban_root,
            default_project,
            aggregator,
            aggregate,
            help_source,
            today or datetime.datetime.now(datetime.UTC).date(),
            warnings,
        )
    except _Stop as stop:
        return run.result(stop.exit_code)


def _report(
    argv: Sequence[str],
    run: _Run,
    default_kanban_root: str,
    default_project: str,
    aggregator: str,
    aggregate: Aggregate | None,
    help_source: str,
    today: datetime.date,
    warnings: list[str] | None = None,
) -> TextResult:
    args = parse_cost_report_args(argv, run, default_project)
    if args.help:
        return TextResult(0, script_help(help_source) if help_source else "")

    kanban_root = args.kanban_root_override or default_kanban_root
    if not kanban_root or not pathlib.Path(kanban_root).is_dir():
        raise run.fail(f"ERROR: kanban root not found: {kanban_root}")
    if not args.project:
        raise run.fail("ERROR: no project specified. Pass --project <name> or set PGAI_PROJECT_NAME.", _USAGE_HINT)
    project_dir = pathlib.Path(f"{kanban_root}/projects/{args.project}")
    if not project_dir.is_dir():
        raise run.fail(f"ERROR: project directory not found: {kanban_root}/projects/{args.project}")

    found_pricing = find_pricing_table(kanban_root)
    pricing_file = str(found_pricing) if found_pricing is not None else ""
    expected_pricing_file = pathlib.Path(kanban_root) / PRICING_REL_PATH
    if not pricing_file:
        run.err.append(
            "WARNING: token_pricing.json not found; subscription comparison unavailable. "
            f"Expected at: {expected_pricing_file}"
        )

    if not (aggregator and pathlib.Path(aggregator).is_file()):
        found_aggregator = find_aggregator(kanban_root)
        aggregator = str(found_aggregator) if found_aggregator is not None else ""

    if not args.scope_value and args.scope_type == "month" and not args.scope_flag:
        args.scope_value = today.strftime("%Y-%m")
    if args.scope_type == "range":
        args.scope_value = resolve_range(args, today, run)
    if args.scope_type == "rc" and not args.scope_value.startswith("v"):
        args.scope_value = f"v{args.scope_value}"

    def _aggregate(extra: list[str], rollups: list[pathlib.Path]) -> None:
        if aggregate is None or not aggregator:
            notes = [_stale_warning(project_dir, rollup) for rollup in rollups]
            (warnings if warnings is not None else run.err).extend(notes)
            return
        cmd = ["--project", args.project, *extra]
        if args.kanban_root_override:
            cmd += ["--kanban-root", args.kanban_root_override]
        aggregate(aggregator, cmd)

    pricing: dict[str, Any] = {}
    if pricing_file:
        try:
            loaded, reason = load_json_object(pathlib.Path(pricing_file))
        except UnicodeDecodeError as exc:
            loaded, reason = None, str(exc)
        if loaded is None:
            run.err.append(f"WARNING: malformed token_pricing.json: {reason}")
        else:
            pricing = loaded

    # The roll-up inputs are read once, when the first freshness check needs them.
    scanned: list[list[TokensInput]] = []

    def _inputs() -> list[TokensInput]:
        if not scanned:
            scanned.append(_freshness().scan_inputs(project_dir / "tasks"))
        return scanned[0]

    rec = _build_record(
        args, project_dir / "usage" / "rc", project_dir / "usage" / "daily", today, _aggregate, run, _inputs
    )
    if args.csv_mode:
        return TextResult(0, _render_csv(args, args.project, rec), run.result(0).stderr)
    run.out.extend(_render_text(args, args.project, rec, pricing, pricing_file or str(expected_pricing_file)))
    return run.result(0)
