#!/usr/bin/env python3
"""
claude_session_usage.py -- per-part usage and cost of one Claude CLI session,
read from the CLI's own session records.

The Claude CLI keeps a transcript of every session under the ``projects``
directory ``pgai_agent_kanban.lib.provider_home`` resolves for ``claude``
(``$CLAUDE_CONFIG_DIR/projects``, default ``$HOME/.claude/projects``):

    projects/<project dir>/<session id>.jsonl                  the wrapper
    projects/<project dir>/<session id>/subagents/agent-*.jsonl  each subagent,
        beside an ``agent-*.meta.json`` whose ``agentType`` names its type

Given a session id and the dispatched role, this module splits the session
into three parts and reports each:

    wrapper       the session's own record
    role_agent    every subagent record whose agentType is the role (a
                  wrapper restart gives more than one)
    other_agents  every other subagent record (helpers of another type, or
                  a record with no readable .meta.json)

Each part carries ``turns`` (distinct message ids), ``input``, ``output``,
``cache_read``, ``cache_write_5m``, ``cache_write_1h`` and ``cost_usd``.

Reading rules (the layout is the CLI's, not a contract, so missing fields
read as zero and unreadable lines are skipped):

- One turn's response is written as several assistant lines sharing one
  ``message.id``; its usage is the field-wise maximum over those lines, so
  a turn counts once. A message id seen in more than one record counts once,
  in the first part it was read in: role_agent, then other_agents, then
  wrapper. A line with usage and no id is its own turn.
- The cache-write split is ``usage.cache_creation.ephemeral_5m_input_tokens``
  and ``ephemeral_1h_input_tokens``; a line with no ``cache_creation`` object
  counts its whole ``cache_creation_input_tokens`` as five-minute writes.
- Every part's cost is priced from ``token_pricing.json`` by the model on
  each turn: ``input_per_1m``, ``output_per_1m``, ``cache_read_per_1m``,
  ``cache_creation_per_1m`` (five-minute writes) and
  ``cache_creation_1h_per_1m`` (one-hour writes; 1.6 times
  ``cache_creation_per_1m`` when a model has none). A model the table does
  not list is priced at 0 and named in ``unpriced_models``.
- The session total's tokens and turns are the sum of the parts. Its
  ``cost_usd`` is the ``totalCostUSD`` of the last ``cost-state`` line in the
  wrapper record (``cost_source`` ``cli``); with none it is the priced sum
  of the parts (``cost_source`` ``estimated``). The parts are always priced,
  never taken from the total.

Usage:
    python3 -m pgai_agent_kanban.lib.claude_session_usage SESSION_ID --role ROLE
        [--kanban-root PATH] [--pricing-table PATH]
    python3 team/pgai_agent_kanban/lib/claude_session_usage.py SESSION_ID --role ROLE   (same, by path)

Output: one JSON object on one stdout line, keys sorted (see ``--help``).

Exit codes: 0 report printed; 1 no session records for SESSION_ID under the
resolved directory (one line on stderr, nothing on stdout); 2 usage error,
including a SESSION_ID that is not letters, digits, ``.``, ``_`` and ``-``.

Public API:
    PARTS, TOKEN_FIELDS, ONE_HOUR_WRITE_FACTOR
    session_records_dir(env=None) -> pathlib.Path
    find_session_files(records_dir, session_id, role) -> SessionFiles
    record_lines(path) -> Iterator[(line number, dict)]
    model_rates(pricing, model) -> dict | None
    price_counts(rates, counts) -> float
    session_usage(session_id, role, records_dir, pricing, pricing_table=None) -> dict | None
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

# Run by file path, this module has no parent package and only its own
# directory is on sys.path: put the package root this file sits in first,
# so the imports below resolve from the same tree, never another. Imported
# as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib.metrics.common import load_json_object  # noqa: E402
from pgai_agent_kanban.lib.provider_home import provider_home_dir  # noqa: E402
from pgai_agent_kanban.lib.token_pricing import find_pricing_table  # noqa: E402

__all__ = [
    "ONE_HOUR_WRITE_FACTOR",
    "PARTS",
    "SessionFiles",
    "TOKEN_FIELDS",
    "find_session_files",
    "main",
    "model_rates",
    "price_counts",
    "record_lines",
    "session_records_dir",
    "session_usage",
]

#: The parts of a session, in report order.
PARTS = ("wrapper", "role_agent", "other_agents")

#: The token counts each part carries, besides ``turns`` and ``cost_usd``.
TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")

#: A one-hour cache write's price relative to a five-minute one, used when a
#: model's pricing row carries no ``cache_creation_1h_per_1m``.
ONE_HOUR_WRITE_FACTOR = 1.6

#: The per-1M price key for each token field.
_RATE_KEYS = {
    "input": "input_per_1m",
    "output": "output_per_1m",
    "cache_read": "cache_read_per_1m",
    "cache_write_5m": "cache_creation_per_1m",
    "cache_write_1h": "cache_creation_1h_per_1m",
}

# A session id is used inside a glob pattern and a path, so it is held to the
# characters the CLI's ids use; anything else is refused before any lookup.
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9._-]+")

# Subagents are read first, so a message id copied into the wrapper record
# stays with the subagent that produced it.
_READ_ORDER = ("role_agent", "other_agents", "wrapper")


@dataclasses.dataclass(frozen=True)
class SessionFiles:
    """The record files of one session, by part, each list in path order."""

    wrapper: tuple[pathlib.Path, ...] = ()
    role_agent: tuple[pathlib.Path, ...] = ()
    other_agents: tuple[pathlib.Path, ...] = ()

    def by_part(self) -> dict[str, tuple[pathlib.Path, ...]]:
        """``{part: files}`` for every part in :data:`PARTS`."""
        return {part: getattr(self, part) for part in PARTS}

    def is_empty(self) -> bool:
        """True when the session has no record file at all."""
        return not any(self.by_part().values())


def session_records_dir(env: Mapping[str, str] | None = None) -> pathlib.Path:
    """The directory the Claude CLI keeps its session records in.

    ``provider_home_dir("claude", "projects")``: ``$CLAUDE_CONFIG_DIR/projects``
    when the variable is set and non-empty, else ``$HOME/.claude/projects``.
    """
    return provider_home_dir("claude", "projects", env)


def _agent_type(record: pathlib.Path) -> str:
    """The ``agentType`` in *record*'s sibling ``.meta.json``, or "" when absent or unreadable."""
    meta = record.with_name(record.name.removesuffix(".jsonl") + ".meta.json")
    data, _reason = load_json_object(meta)
    value = (data or {}).get("agentType")
    return value.strip() if isinstance(value, str) else ""


def find_session_files(records_dir: pathlib.Path, session_id: str, role: str) -> SessionFiles:
    """Locate *session_id*'s record files under *records_dir*, split by part.

    The wrapper is every ``<project dir>/<session id>.jsonl``; the subagents
    are every ``agent-*.jsonl`` below ``<project dir>/<session id>/subagents``.
    A subagent whose ``agentType`` equals *role* (case-insensitive) belongs
    to ``role_agent``, any other to ``other_agents``.
    """
    wrapper = tuple(sorted(p for p in records_dir.glob(f"*/{session_id}.jsonl") if p.is_file()))
    wanted = role.strip().lower()
    role_agent: list[pathlib.Path] = []
    other_agents: list[pathlib.Path] = []
    for subagents in sorted(records_dir.glob(f"*/{session_id}/subagents")):
        for record in sorted(subagents.rglob("agent-*.jsonl")):
            if not record.is_file():
                continue
            kind = _agent_type(record).lower()
            (role_agent if wanted and kind == wanted else other_agents).append(record)
    return SessionFiles(wrapper=wrapper, role_agent=tuple(role_agent), other_agents=tuple(other_agents))


def record_lines(path: pathlib.Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield ``(line number, object)`` for each line of *path* that is a JSON object.

    A line that is not JSON, or JSON that is not an object, is skipped; an
    unreadable *path* yields nothing.
    """
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, start=1):
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    yield number, obj
    except OSError:
        return


def _count(value: Any) -> int:
    """A token count as a non-negative int; anything that is not a number reads as 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(int(value), 0)


def _turn_counts(usage: Mapping[str, Any]) -> dict[str, int]:
    """The five token counts of one assistant line's ``message.usage``."""
    split = usage.get("cache_creation")
    if isinstance(split, Mapping):
        write_5m = _count(split.get("ephemeral_5m_input_tokens"))
        write_1h = _count(split.get("ephemeral_1h_input_tokens"))
    else:
        write_5m, write_1h = _count(usage.get("cache_creation_input_tokens")), 0
    return {
        "input": _count(usage.get("input_tokens")),
        "output": _count(usage.get("output_tokens")),
        "cache_read": _count(usage.get("cache_read_input_tokens")),
        "cache_write_5m": write_5m,
        "cache_write_1h": write_1h,
    }


def _record_turns(path: pathlib.Path) -> Iterator[tuple[str, str, dict[str, int]]]:
    """Yield ``(turn key, model, counts)`` for each assistant line of *path* that carries usage."""
    for number, obj in record_lines(path):
        if obj.get("type") != "assistant":
            continue
        message = obj.get("message")
        if not isinstance(message, Mapping) or not isinstance(message.get("usage"), Mapping):
            continue
        msg_id = message.get("id")
        key = msg_id if isinstance(msg_id, str) and msg_id else f"{path}:{number}"
        model = message.get("model")
        yield key, model if isinstance(model, str) else "", _turn_counts(message["usage"])


def _last_cost_state_total(paths: Sequence[pathlib.Path]) -> float | None:
    """``totalCostUSD`` of the last ``cost-state`` line across *paths*, or None when there is none."""
    total: float | None = None
    for path in paths:
        for _number, obj in record_lines(path):
            value = obj.get("totalCostUSD")
            if obj.get("type") == "cost-state" and isinstance(value, (int, float)) and not isinstance(value, bool):
                total = float(value)
    return total


def model_rates(pricing: Mapping[str, Any], model: str) -> dict[str, Any] | None:
    """*model*'s pricing row from a ``token_pricing.json`` object, or None when no provider lists it.

    The ``claude`` provider is searched first, then the others in table order.
    """
    providers = pricing.get("providers")
    if not model or not isinstance(providers, Mapping):
        return None
    ordered = [providers.get("claude")] + [block for name, block in providers.items() if name != "claude"]
    for block in ordered:
        models = block.get("models") if isinstance(block, Mapping) else None
        row = models.get(model) if isinstance(models, Mapping) else None
        if isinstance(row, Mapping):
            return dict(row)
    return None


def _rate(rates: Mapping[str, Any], field: str) -> float:
    """The per-1M price for *field*; a one-hour write without its own price is 1.6x the five-minute one."""
    raw = rates.get(_RATE_KEYS[field])
    if field == "cache_write_1h" and not isinstance(raw, (int, float)):
        raw = _rate(rates, "cache_write_5m") * ONE_HOUR_WRITE_FACTOR
    try:
        return float(raw or 0)
    except (TypeError, ValueError):
        return 0.0


def price_counts(rates: Mapping[str, Any], counts: Mapping[str, int]) -> float:
    """The dollar cost of *counts* (one count per ``TOKEN_FIELDS`` name) at the pricing row *rates*."""
    return sum(counts[field] * _rate(rates, field) for field in TOKEN_FIELDS) / 1_000_000


def _empty_part() -> dict[str, Any]:
    return {"turns": 0, **dict.fromkeys(TOKEN_FIELDS, 0), "cost_usd": 0.0}


def session_usage(
    session_id: str,
    role: str,
    records_dir: pathlib.Path,
    pricing: Mapping[str, Any],
    pricing_table: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    """Report *session_id*'s usage by part, or None when it has no records under *records_dir*.

    Args:
        session_id:    the CLI session id (the wrapper record's file stem).
        role:          the dispatched role; subagents of this ``agentType``
                       are the role agent.
        records_dir:   the CLI's ``projects`` directory
                       (:func:`session_records_dir`).
        pricing:       a parsed ``token_pricing.json`` object; ``{}`` prices
                       everything at 0.
        pricing_table: the table's path, echoed in the report; None when no
                       table was read.

    Returns:
        ``{"session_id", "provider", "role", "records_dir", "record_files",
        "wrapper", "role_agent", "other_agents", "total", "priced_cost_usd",
        "cost_source", "pricing_table", "unpriced_models"}`` -- the fields
        ``--help`` lists.
    """
    files = find_session_files(records_dir, session_id, role)
    if files.is_empty():
        return None
    by_part = files.by_part()

    # turn key -> [part, model, counts]; the first part to read a key keeps it.
    turns: dict[str, list[Any]] = {}
    for part in _READ_ORDER:
        for path in by_part[part]:
            for key, model, counts in _record_turns(path):
                held = turns.setdefault(key, [part, model, dict.fromkeys(TOKEN_FIELDS, 0)])
                held[1] = held[1] or model
                for field in TOKEN_FIELDS:
                    held[2][field] = max(held[2][field], counts[field])

    parts = {part: _empty_part() for part in PARTS}
    unpriced: set[str] = set()
    for part, model, counts in turns.values():
        report = parts[part]
        report["turns"] += 1
        for field in TOKEN_FIELDS:
            report[field] += counts[field]
        rates = model_rates(pricing, model)
        if rates is None:
            if any(counts.values()):
                unpriced.add(model or "(none)")
            continue
        report["cost_usd"] += price_counts(rates, counts)
    for report in parts.values():
        report["cost_usd"] = round(report["cost_usd"], 6)

    priced = round(sum(report["cost_usd"] for report in parts.values()), 6)
    cli_total = _last_cost_state_total(files.wrapper)
    total = {"turns": sum(report["turns"] for report in parts.values())}
    for field in TOKEN_FIELDS:
        total[field] = sum(report[field] for report in parts.values())
    total["cost_usd"] = round(cli_total, 6) if cli_total is not None else priced

    return {
        "session_id": session_id,
        "provider": "claude",
        "role": role,
        "records_dir": str(records_dir.absolute()),
        "record_files": {part: len(paths) for part, paths in by_part.items()},
        **parts,
        "total": total,
        "priced_cost_usd": priced,
        "cost_source": "cli" if cli_total is not None else "estimated",
        "pricing_table": str(pricing_table) if pricing_table is not None else None,
        "unpriced_models": sorted(unpriced),
    }


_DESCRIPTION = """\
Report one Claude CLI session's turns, tokens, cache writes and cost, split
into the wrapper, the role agent and other subagents, plus a session total,
read from the CLI's own session records.

Inputs:
  SESSION_ID   the session id; its records are <dir>/*/SESSION_ID.jsonl (the
               wrapper) and <dir>/*/SESSION_ID/subagents/agent-*.jsonl, where
               <dir> is $CLAUDE_CONFIG_DIR/projects (default
               $HOME/.claude/projects).
  --role       the dispatched role: a subagent whose .meta.json agentType is
               ROLE (any case) is the role agent; every other subagent is in
               other_agents.
  pricing      token_pricing.json, from --pricing-table, else
               <kanban root>/scripts/lib/token_pricing.json, else the copy in
               the kanban tree this module ships in. The kanban root is
               --kanban-root, else $PGAI_AGENT_KANBAN_ROOT_PATH; with
               neither set and no --pricing-table the run refuses (exit 2).
               With no table every cost is 0.
"""

_EPILOG = """\
Output: one JSON object on one stdout line, keys sorted:
  session_id, provider ("claude"), role, records_dir
  record_files      {wrapper, role_agent, other_agents}: record files read
  wrapper, role_agent, other_agents, total
                    each {turns, input, output, cache_read, cache_write_5m,
                    cache_write_1h, cost_usd}. turns counts distinct message
                    ids; a turn's lines count once. cache_write_5m/1h come
                    from usage.cache_creation (a line without it counts all
                    its cache writes as five-minute). The parts' cost_usd is
                    always priced from the table; a model's one-hour write
                    price is cache_creation_1h_per_1m, else 1.6 times
                    cache_creation_per_1m. total sums the parts' tokens and
                    turns; its cost_usd is the wrapper's last cost-state
                    totalCostUSD, else the priced sum of the parts.
  cost_source       "cli" when total.cost_usd is the CLI's cost-state total,
                    "estimated" when it is the priced sum of the parts
  priced_cost_usd   the priced sum of the parts
  pricing_table     the table read, or null
  unpriced_models   models with tokens the table does not list (priced at 0)

Exit codes:
  0  report printed
  1  no session records for SESSION_ID under the resolved directory: one
     line on stderr, nothing on stdout
  2  usage error, including a SESSION_ID other than letters, digits, . _ -,
     or no kanban root (no --kanban-root, PGAI_AGENT_KANBAN_ROOT_PATH unset)
     and no --pricing-table

Example:
  python3 -m pgai_agent_kanban.lib.claude_session_usage 0f1e2d3c-4b5a-4968-8776-655443322110 --role coder
"""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.claude_session_usage",
        description=_DESCRIPTION,
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("session_id", metavar="SESSION_ID", help="The Claude CLI session id to report on.")
    parser.add_argument("--role", required=True, help="The dispatched role, e.g. coder; matched to agentType.")
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="Kanban root whose scripts/lib/token_pricing.json prices the report "
        "(default $PGAI_AGENT_KANBAN_ROOT_PATH; no fallback root).",
    )
    parser.add_argument(
        "--pricing-table",
        metavar="PATH",
        help="A token_pricing.json to price with, instead of the kanban root's.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Print the session report as one JSON line; return the exit code (0, 1 or 2)."""
    parser = _parser()
    try:
        args = parser.parse_args(None if argv is None else list(argv))
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else 2
    if not _SESSION_ID_RE.fullmatch(args.session_id):
        parser.print_usage(sys.stderr)
        print(
            f"claude_session_usage: SESSION_ID {args.session_id!r} must be letters, digits, '.', '_' or '-'",
            file=sys.stderr,
        )
        return 2

    if args.pricing_table:
        table: pathlib.Path | None = pathlib.Path(args.pricing_table)
    else:
        try:
            kanban_root = resolve_kanban_root(args.kanban_root)
        except RuntimeError as exc:
            parser.print_usage(sys.stderr)
            print(f"claude_session_usage: {exc}; pass --kanban-root PATH or --pricing-table PATH", file=sys.stderr)
            return 2
        table = find_pricing_table(kanban_root)
    pricing: dict[str, Any] = {}
    if table is not None:
        loaded, reason = load_json_object(table)
        if loaded is None:
            print(f"claude_session_usage: pricing table {table} not read ({reason}); costs are 0", file=sys.stderr)
            table = None
        else:
            pricing = loaded

    records_dir = session_records_dir()
    report = session_usage(args.session_id, args.role, records_dir, pricing, table)
    if report is None:
        print(
            f"claude_session_usage: no session records for {args.session_id} under {records_dir.absolute()}",
            file=sys.stderr,
        )
        return 1
    sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
