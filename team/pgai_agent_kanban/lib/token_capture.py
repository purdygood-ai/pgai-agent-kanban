#!/usr/bin/env python3
"""
token_capture.py — the Python half of the wake's token-usage capture.

``team/scripts/lib/token_capture.sh`` and
``team/scripts/lib/wake_driver_finalize.sh`` call this module for the three
steps that read or write usage data: parsing a claude JSON response into a
usage record, writing that record into a task's ``tokens.json``, and naming
the model that produced most of a task's output tokens. ``write-tokens`` is
the one writer of ``tokens.json``: it merges by temp file and rename, keeps
an unreadable file as ``tokens.json.unreadable-<n>``, and appends one entry
per provider call to the ``dispatches`` list. The tokens.json schemas are
described in ``token_capture.sh``'s header and ``write_tokens_record``.

Usage:
    python3 -m pgai_agent_kanban.lib.token_capture parse-claude-json JSON_FILE RESULT_TEXT_FILE [REQUESTED_MODEL]
    python3 -m pgai_agent_kanban.lib.token_capture write-tokens [--session-id ID] [--exit-code N] [--killed]
        [--session-usage JSON] [--cost-source SOURCE]
        USAGE_JSON TOKENS_JSON MODEL PROVIDER AGENT ELAPSED_SECONDS [RC_VERSION] [EFFORT]
    python3 -m pgai_agent_kanban.lib.token_capture dominant-model TOKENS_JSON
    python3 -m pgai_agent_kanban.lib.token_capture unmerged-sessions [--call-ids FILE] SESSIONS_FILE TOKENS_JSON

Put ``--`` after the verb's options when an argument may start with ``-``.

Verbs:
  parse-claude-json  Write the agent's text from a ``claude -p
                     --output-format json`` response to RESULT_TEXT_FILE and
                     print the usage record as one line of JSON (see
                     ``pgai_agent_kanban.lib.provider_usage.parse_claude_json``).
                     Exit 0. When JSON_FILE cannot be read (RESULT_TEXT_FILE
                     is emptied) or holds no JSON (RESULT_TEXT_FILE gets the
                     raw text), one stderr line and a
                     ``{"captured": false, ...}`` record are printed and the
                     exit is 1. Any other malformed response exits 1 with one
                     stderr line and nothing on stdout.
  write-tokens       Merge the usage record USAGE_JSON into the tokens.json
                     at TOKENS_JSON, creating it when absent, and append this
                     call's ``dispatches`` entry (see
                     ``write_tokens_record``). The options are this call's
                     session id, exit status, kill flag, session reader
                     report (``claude_session_usage``'s JSON) and cost
                     source; each is optional and records null/false when
                     omitted. A captured call with no report whose usage
                     record carries token counts and no cost field (codex)
                     gets its counts, priced from ``token_pricing.json``,
                     in the entry's ``role_agent``. Prints nothing but the
                     one stderr line naming an unreadable file it kept or
                     pricing table it could not read; exit 0. Exit 1 with one
                     stderr line when the file cannot be written or the
                     record or existing file is malformed.
  dominant-model     Print the model with the greatest output_tokens in
                     TOKENS_JSON's model_usage map and exit 0; print nothing
                     and exit 1 when that cannot be determined (see
                     ``dominant_output_token_model``).
  unmerged-sessions  Print ``<session id><TAB><seconds since its call
                     started>`` for each id in the session ids file
                     SESSIONS_FILE (``<id><TAB><start time>`` lines) that no
                     ``dispatches`` entry in TOKENS_JSON names, in file
                     order, once each; exit 0, printing nothing when every
                     id is merged (see ``unmerged_session_ids``). With
                     ``--call-ids`` (the dispatch's call ids list), a line
                     with an empty id whose call no listed capture accounts
                     for is printed too, with an empty id. A line whose id
                     is ``unknown`` counts as one with an empty id.

``--help`` (on its own or after a verb) prints usage and exits 0.

Public API:
    WARNING_PREFIX
    TIMESTAMP_FORMAT
    UNREADABLE_SUFFIX
    COST_SOURCES, DISPATCH_PARTS, DISPATCH_PART_FIELDS, OWN_USAGE_PART, RECOVERED_REASON_SUFFIX
    coerce_elapsed_seconds(value) -> int
    load_usage_record(text) -> object
    write_tokens_record(usage, tokens_json_path, model, provider, agent,
                        elapsed_seconds, rc_version="none", effort="",
                        now=None, *, session_id=None, exit_code=None,
                        killed=False, session_usage=None, cost_source=None,
                        pricing=None, warn=...) -> dict
    dominant_output_token_model(tokens_json_path) -> str | None
    unmerged_session_ids(sessions_file, tokens_json_path, now=None, call_ids=None) -> list[tuple[str, int]]
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import sys
from collections.abc import Callable, Mapping
from typing import Any, Union

# Run by file path, this module has no parent package and only its own
# directory is on sys.path: put the package root this file sits in first,
# so the import below resolves from the same tree, never another. Imported
# as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib import provider_usage  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib.claude_session_usage import PARTS, TOKEN_FIELDS, model_rates, price_counts  # noqa: E402
from pgai_agent_kanban.lib.dispatch_prompt import parse_session_line  # noqa: E402
from pgai_agent_kanban.lib.metrics.common import load_json_object  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402
from pgai_agent_kanban.lib.token_pricing import find_pricing_table  # noqa: E402

__all__ = [
    "COST_SOURCES",
    "DISPATCH_PARTS",
    "DISPATCH_PART_FIELDS",
    "OWN_USAGE_PART",
    "RECOVERED_REASON_SUFFIX",
    "TIMESTAMP_FORMAT",
    "UNPRICED_KEY",
    "UNREADABLE_SUFFIX",
    "WARNING_PREFIX",
    "coerce_elapsed_seconds",
    "dominant_output_token_model",
    "load_usage_record",
    "main",
    "unmerged_session_ids",
    "write_tokens_record",
]

#: Prefix of every warning this module's command line writes to stderr.
WARNING_PREFIX = "token_capture"

#: strftime format of the tokens.json ``timestamp`` field (UTC).
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

#: An unreadable tokens.json is kept as ``tokens.json`` + this + ``<n>``.
UNREADABLE_SUFFIX = ".unreadable-"

#: The values a dispatches entry's ``cost_source`` takes: the CLI response's
#: own cost, the session record's ``cost-state`` total, a priced estimate,
#: or no cost at all.
COST_SOURCES = ("cli", "session-record", "estimated", "none")

#: The part objects of a dispatches entry, as the session reader names them.
DISPATCH_PARTS = PARTS

#: The figures each part object carries.
DISPATCH_PART_FIELDS = ("turns",) + TOKEN_FIELDS + ("cost_usd",)

#: The part object that carries a call's own usage record when the call has
#: no session reader report and its record holds token counts but no cost
#: field (a codex call): such a provider runs the role prompt in the call
#: itself, with no wrapper relaying it and no subagents.
OWN_USAGE_PART = "role_agent"

#: The part figures a call's own usage record cannot give: it counts no
#: turns and does not split cache writes by lifetime.
_UNSPLIT_FIELDS = ("turns", "cache_write_5m", "cache_write_1h")

#: Appended to a failed call's ``reason`` when its usage was taken from the
#: session reader's report (``write_tokens_record``).
RECOVERED_REASON_SUFFIX = "; usage recovered from the session record"

#: Scratch-file prefix of the tokens.json write, naming its writer.
_SCRATCH_PREFIX = ".tokens_json_tmp_"

PathLike = Union[str, "os.PathLike[str]"]

_TOKEN_COUNT_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)

#: The key a ``model_usage`` entry carries, set to true, when the pricing
#: table listed no row for its model as its counts were converted from the
#: flat schema: its ``cost_usd`` of 0.0 is no reported cost.
UNPRICED_KEY = "unpriced"


def coerce_elapsed_seconds(value: int | str) -> int:
    """Return *value* as whole elapsed seconds.

    An int is returned as is. A string counts only when ``str.isdigit()``
    holds for it; any other string -- empty, signed, fractional, words --
    reads as 0.
    """
    if isinstance(value, int):
        return value
    return int(value) if value.isdigit() else 0


def load_usage_record(text: str) -> object:
    """Parse a usage record passed as JSON text.

    Empty or whitespace-only text, ``{}``, and text that is not JSON all
    read as an empty record (``{}``); otherwise the parsed value is
    returned as is.
    """
    if text.strip() in ("", "{}"):
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def _read_existing_record(tokens_file: pathlib.Path) -> tuple[dict, str | None]:
    """Read the tokens.json at *tokens_file*.

    Returns ``(record, None)`` for a readable JSON object, ``({}, None)`` when
    the file is missing or empty, and ``({}, reason)`` when it is present but
    cannot be read, is not UTF-8 JSON, or is not a JSON object -- the caller
    keeps such a file under another name rather than overwrite it.
    """
    try:
        if not (tokens_file.is_file() and tokens_file.stat().st_size > 0):
            return {}, None
        data = json.loads(tokens_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, str(exc) or type(exc).__name__
    if not isinstance(data, dict):
        return {}, f"holds a JSON {type(data).__name__}, not an object"
    return data, None


def _keep_unreadable(tokens_file: pathlib.Path, reason: str, warn: Callable[[str], None]) -> pathlib.Path:
    """Rename the unreadable *tokens_file* to ``<name>.unreadable-<n>``, the
    first ``n`` from 1 not already taken, and name it in one *warn* line."""
    number = 1
    while True:
        kept = tokens_file.with_name(f"{tokens_file.name}{UNREADABLE_SUFFIX}{number}")
        if not kept.exists():
            break
        number += 1
    os.rename(tokens_file, kept)
    warn(f"{WARNING_PREFIX}: WARNING: {tokens_file} is unreadable ({reason}); kept as {kept}, starting a new record")
    return kept


def _write_record(tokens_file: pathlib.Path, record: dict) -> None:
    """Write *record* to *tokens_file* as ``indent=2`` JSON plus a newline,
    by temp file and rename (``atomic_write``): a reader, or a write
    interrupted before the rename, leaves the previous file whole."""
    atomic_write(tokens_file, json.dumps(record, indent=2) + "\n", prefix=_SCRATCH_PREFIX, preserve_mode=True)


def _warn_stderr(line: str) -> None:
    print(line, file=sys.stderr)


def _sum_model_usage(existing_mu: dict, new_mu: dict) -> dict:
    """Return *existing_mu* with each *new_mu* entry added to it: a model in
    both has its four token counts and ``cost_usd`` summed, a new model is
    added with those five fields copied as given (missing ones as 0).

    The ``unpriced`` mark (``UNPRICED_KEY``) is kept: the summed entry
    carries ``"unpriced": true`` when either side did."""
    fields = _TOKEN_COUNT_KEYS + ("cost_usd",)
    merged = dict(existing_mu)
    for model_name, entry in new_mu.items():
        previous = merged.get(model_name)
        if previous is not None:
            summed = {key: previous.get(key, 0) + entry.get(key, 0) for key in fields}
            unpriced = previous.get(UNPRICED_KEY) is True or entry.get(UNPRICED_KEY) is True
        else:
            summed = {key: entry.get(key, 0) for key in fields}
            unpriced = entry.get(UNPRICED_KEY) is True
        if unpriced:
            summed[UNPRICED_KEY] = True
        merged[model_name] = summed
    return merged


def _is_flat_record(existing: dict) -> bool:
    """True when *existing* is a flat-schema record: token counts at the top
    level and no ``model_usage`` map."""
    return "model_usage" not in existing and any(key in existing for key in _TOKEN_COUNT_KEYS)


def _figure(value: object) -> int | float | None:
    """*value* when it is a number (a bool is not), else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _dispatch_part(report: dict | None, part: str) -> dict:
    """One part object of a dispatches entry, read from the session reader's
    report: each of ``DISPATCH_PART_FIELDS``, None where the report gives no
    number."""
    source = report.get(part) if report else None
    if not isinstance(source, dict):
        source = {}
    return {field: _figure(source.get(field)) for field in DISPATCH_PART_FIELDS}


def _carries_usage(usage: dict) -> bool:
    """True when the usage record *usage* holds a cost, a ``model_usage`` map
    or a non-zero token count of its own."""
    if _figure(usage.get("total_cost_usd")) is not None or isinstance(usage.get("model_usage"), dict):
        return True
    return any(_figure(usage.get(key)) for key in _TOKEN_COUNT_KEYS)


def _recovered_usage(report: dict | None, model: str, flat: bool) -> dict | None:
    """The usage a failed call's session report stands for, or None when the
    report has no ``total`` with a numeric ``cost_usd``.

    The report's ``total`` gives the four token counts (its five- and
    one-hour cache writes summed as ``cache_creation_input_tokens``); the
    session reader reports no per-model split, so the whole session is put
    under *model*. *flat* gives the flat schema's counts alone, for a file
    already in that shape; otherwise ``total_cost_usd`` and a one-model
    ``model_usage`` map come with them.
    """
    total = report.get("total") if report else None
    if not isinstance(total, dict) or _figure(total.get("cost_usd")) is None:
        return None

    def count(*fields: str) -> int:
        return sum(int(_figure(total.get(field)) or 0) for field in fields)

    counts = {
        "input_tokens": count("input"),
        "output_tokens": count("output"),
        "cache_creation_input_tokens": count("cache_write_5m", "cache_write_1h"),
        "cache_read_input_tokens": count("cache_read"),
    }
    if flat:
        return counts
    cost = float(total["cost_usd"])
    return {"total_cost_usd": cost, "model_usage": {model: {**counts, "cost_usd": cost}}}


def _priced_by_its_own_counts(usage: dict, failed: bool, report: dict | None) -> bool:
    """True when a call's dispatches entry is read from its own usage record:
    the call is captured, has no session reader report, and its record holds
    a token count but no cost field at all -- neither ``total_cost_usd`` nor
    ``model_usage``, which a claude record always carries, null or not."""
    if failed or report is not None or "total_cost_usd" in usage or "model_usage" in usage:
        return False
    return any(_figure(usage.get(key)) is not None for key in _TOKEN_COUNT_KEYS)


def _load_pricing(warn: Callable[[str], None]) -> dict:
    """The kanban's ``token_pricing.json`` (``find_pricing_table`` for the
    kanban root, else the tree this module ships in), or ``{}`` when there
    is none; a table that cannot be read is named in one *warn* line.

    With ``PGAI_AGENT_KANBAN_ROOT_PATH`` unset only the tree this module
    ships in is read: a write-tokens call never fails for want of a root."""
    try:
        kanban_root: pathlib.Path | None = resolve_kanban_root(None)
    except RuntimeError:
        kanban_root = None  # No root set: find_pricing_table reads this module's own tree.
    table = find_pricing_table(kanban_root)
    if table is None:
        return {}
    loaded, reason = load_json_object(table)
    if loaded is None:
        warn(f"{WARNING_PREFIX}: WARNING: pricing table {table} not read ({reason}); the call's cost is null")
        return {}
    return loaded


def _table_cost(usage: Mapping[str, Any], model: str, provider: str, pricing: Mapping[str, Any]) -> float | None:
    """The cost of a usage record's four token counts at *model*'s row of *pricing*; None when no row lists it.

    Only the input ``provider_usage.fresh_input_tokens`` gives for
    *provider* is priced at the input rate (a codex record's cache reads,
    which its ``input_tokens`` includes, are priced once, at the cache-read
    rate), and ``cache_creation_input_tokens`` is priced as five-minute
    writes. An absent or non-numeric count is 0.
    """
    rates = model_rates(pricing, model)
    if rates is None:
        return None

    def count(key: str) -> int:
        return int(_figure(usage.get(key)) or 0)

    cache_read = count("cache_read_input_tokens")
    return price_counts(
        rates,
        {
            "input": provider_usage.fresh_input_tokens(provider, count("input_tokens"), cache_read),
            "output": count("output_tokens"),
            "cache_read": cache_read,
            "cache_write_5m": count("cache_creation_input_tokens"),
            "cache_write_1h": 0,
        },
    )


def _holds_per_model_totals(record: Mapping[str, Any]) -> bool:
    """True when *record* is in the per-model schema and carries something: a ``model_usage``
    entry or a non-zero ``total_cost_usd`` (a scripted run's or a failed first call's empty
    per-model totals do not count)."""
    model_usage = record.get("model_usage")
    return isinstance(model_usage, dict) and (bool(model_usage) or bool(_figure(record.get("total_cost_usd"))))


def _counts_tokens(record: Mapping[str, Any]) -> bool:
    """True when *record* holds a non-zero top-level token count."""
    return any(_figure(record.get(key)) for key in _TOKEN_COUNT_KEYS)


def _reports_usage(usage: Mapping[str, Any]) -> bool:
    """True when the usage record *usage* holds a ``model_usage`` map or a non-zero token count;
    a cost alone, with neither, reports no usage."""
    return isinstance(usage.get("model_usage"), dict) or _counts_tokens(usage)


def _per_model_form(flat: Mapping[str, Any], model: str, provider: str, pricing: Mapping[str, Any]) -> dict:
    """A flat-schema record's top-level token counts in the per-model schema: ``total_cost_usd``
    and a one-entry ``model_usage`` map under *model*.

    The cost is the counts priced from *pricing* (``_table_cost``). When it
    lists no row for *model* the cost is 0.0 and the entry carries
    ``"unpriced": true`` (``UNPRICED_KEY``), so the token roll-up can name the
    model, or price the entry once the table lists it, rather than read the
    0.0 as a reported cost; a priced entry has no such key. The entry's ``input_tokens`` is the input
    not served from cache (``provider_usage.fresh_input_tokens``), the count
    a claude per-model entry carries, so the roll-ups that sum the map read
    the same uncached input for every provider.
    """

    def count(key: str) -> int:
        return int(_figure(flat.get(key)) or 0)

    priced = _table_cost(flat, model, provider, pricing)
    cost = 0.0 if priced is None else priced
    entry = {
        "input_tokens": provider_usage.fresh_input_tokens(
            provider, count("input_tokens"), count("cache_read_input_tokens")
        ),
        "output_tokens": count("output_tokens"),
        "cache_creation_input_tokens": count("cache_creation_input_tokens"),
        "cache_read_input_tokens": count("cache_read_input_tokens"),
        "cost_usd": cost,
    }
    if priced is None:
        entry[UNPRICED_KEY] = True
    return {"total_cost_usd": cost, "model_usage": {model: entry}}


def _own_usage_report(usage: dict, model: str, provider: str, pricing: Mapping[str, Any]) -> dict:
    """The part objects and ``cost_source`` a call's own usage record stands for.

    ``OWN_USAGE_PART`` carries ``input``, ``output`` and ``cache_read`` from
    the record's ``input_tokens``, ``output_tokens`` and
    ``cache_read_input_tokens`` as recorded, and ``cost_usd``: the counts
    priced from *model*'s row of *pricing* (its
    ``cache_creation_input_tokens`` as five-minute writes), the way the
    token roll-up prices a flat record. Only the input that
    ``provider_usage.fresh_input_tokens`` gives for *provider* is priced at
    the input rate, so a codex call's cache reads, which its
    ``input_tokens`` includes, are priced once, at the cache-read rate.
    The other parts carry zeros. ``_UNSPLIT_FIELDS`` are None in every part.
    ``cost_source`` is ``estimated``; when *pricing* lists no row for
    *model*, every ``cost_usd`` is None and ``cost_source`` is ``none``.
    """

    def count(key: str) -> int:
        return int(_figure(usage.get(key)) or 0)

    counts = {
        "input": count("input_tokens"),
        "output": count("output_tokens"),
        "cache_read": count("cache_read_input_tokens"),
    }
    cost = _table_cost(usage, model, provider, pricing)
    report: dict = {"cost_source": "estimated" if cost is not None else "none"}
    for part in DISPATCH_PARTS:
        figures = counts if part == OWN_USAGE_PART else dict.fromkeys(counts, 0)
        part_cost = cost if part == OWN_USAGE_PART or cost is None else 0.0
        report[part] = {**dict.fromkeys(_UNSPLIT_FIELDS), **figures, "cost_usd": part_cost}
    return report


def _dispatch_cost_source(usage: dict, failed: bool, report: dict | None) -> str:
    """The ``cost_source`` of a dispatches entry when the caller names none:
    ``cli`` for a captured response carrying the CLI's own cost; otherwise,
    with a session report, ``session-record`` when its total came from the
    session's ``cost-state`` line and ``estimated`` when it was priced; a
    failed call whose usage still carries a cost is ``estimated``; ``none``
    when there is no cost at all."""
    has_cost = isinstance(usage.get("total_cost_usd"), float)
    if has_cost and not failed:
        return "cli"
    if report:
        return "session-record" if report.get("cost_source") == "cli" else "estimated"
    return "estimated" if has_cost else "none"


def _dispatch_entry(
    usage: dict,
    failed: bool,
    provider: str,
    elapsed: int,
    session_id: str | None,
    exit_code: int | None,
    killed: bool,
    session_usage: dict | None,
    cost_source: str | None,
    model: str,
    pricing: Mapping[str, Any] | None,
    warn: Callable[[str], None],
) -> dict:
    """The dispatches entry for one provider call (see ``write_tokens_record``)."""
    if cost_source is not None and cost_source not in COST_SOURCES:
        raise ValueError(f"cost_source {cost_source!r} is not one of {', '.join(COST_SOURCES)}")
    parts_report = session_usage
    if _priced_by_its_own_counts(usage, failed, session_usage):
        parts_report = _own_usage_report(usage, model, provider, _load_pricing(warn) if pricing is None else pricing)
        if cost_source is None:
            cost_source = parts_report["cost_source"]
    if cost_source is None:
        cost_source = _dispatch_cost_source(usage, failed, session_usage)
    if not session_id and session_usage and isinstance(session_usage.get("session_id"), str):
        session_id = session_usage["session_id"]
    entry: dict = {
        "session_id": session_id or None,
        "provider": provider,
        "exit_code": exit_code,
        "killed": bool(killed),
        "elapsed_seconds": elapsed,
        "cost_source": cost_source,
    }
    for part in DISPATCH_PARTS:
        entry[part] = _dispatch_part(parts_report, part)
    return entry


def write_tokens_record(
    usage: object,
    tokens_json_path: PathLike,
    model: str,
    provider: str,
    agent: str,
    elapsed_seconds: int | str,
    rc_version: str = "none",
    effort: str = "",
    now: str | None = None,
    *,
    session_id: str | None = None,
    exit_code: int | None = None,
    killed: bool = False,
    session_usage: dict | None = None,
    cost_source: str | None = None,
    pricing: Mapping[str, Any] | None = None,
    warn: Callable[[str], None] = _warn_stderr,
) -> dict:
    """Merge one provider call's usage record into a task's ``tokens.json``.

    The file is written as indented JSON (``indent=2``) plus a newline, by
    temp file and rename, and the written record is returned. An existing
    file that cannot be read, is not JSON or is not a JSON object is never
    overwritten: it is renamed to ``tokens.json.unreadable-<n>`` (the first
    free ``n`` from 1), named in one *warn* line, and the new file holds
    only this call. A missing or empty file reads as no prior record.

    Top-level totals, two shapes:

    * **Per-model schema** -- *usage* has a float ``total_cost_usd`` and a
      ``model_usage`` object: ``provider``, ``agent``, ``rc_version``,
      ``invocations``, ``elapsed_seconds``, ``timestamp``,
      ``total_cost_usd`` (summed with the existing file's) and
      ``model_usage`` (summed per model with the existing file's).
    * **Flat schema** -- otherwise: ``model``, ``provider``, ``agent``,
      ``rc_version``, the four token counts (summed), ``invocations``,
      ``elapsed_seconds`` and ``timestamp``. ``model`` is the call's
      *model*, except that a call reporting no tokens keeps the existing
      file's ``model``.

    The totals sum every call whatever shape each came in, so a task whose
    calls ran on two providers keeps both. When the two shapes meet -- a
    flat call (codex) into a file holding per-model totals, or a per-model
    call (claude) into a flat file holding token counts -- the flat side is
    converted to the per-model schema before summing: its counts become a
    ``model_usage`` entry under its model (the call's *model*, or the flat
    file's ``model``), its input counted as the part not served from cache,
    and its cost, added to ``total_cost_usd``, is those counts priced from
    *pricing* the way a codex call's dispatches entry is (0.0 when the table
    lists no row for the model, and the entry is marked ``"unpriced": true``,
    ``UNPRICED_KEY``, a mark the entry keeps as later calls are summed into
    it). The record is then per-model. A flat call that reports tokens into
    a flat file of another model holding tokens converts both sides the
    same way, so each model keeps its own counts and cost and
    ``total_cost_usd`` is their sum: one model's tokens are never priced at
    another's rates. A task whose calls all ran on one model of one provider
    keeps its shape: per-model totals that are still empty (a scripted
    run's, or a failed first call's) are not converted into.

    A call that reports no usage -- neither a ``model_usage`` map nor a
    non-zero token count -- never lowers a file holding per-model totals:
    the record stays per-model, ``model_usage`` is unchanged and
    ``total_cost_usd`` grows only by the call's own ``total_cost_usd`` (0
    when it reports none), for every provider and whether or not the call
    is marked ``captured: false``. Into a flat file, or into per-model
    totals that are still empty, such a call merges as the shapes above say.
    A call with a ``model_usage`` map but no float ``total_cost_usd`` and no
    top-level token count stays per-model in a file holding per-model
    totals too: its entries are summed into ``model_usage`` and
    ``total_cost_usd`` grows by its own ``total_cost_usd`` when that is a
    number, else by the ``cost_usd`` its entries carry.

    A failed call -- *usage* has ``"captured": false`` -- merges like any
    other: its record starts with ``captured: false`` and ``reason`` (the
    usage record's, default ``no usage emitted``), which describe this call
    only and are dropped by the next captured merge. Any usage the failure
    record carries is summed; without any, the existing totals are kept as
    they are, in the existing file's shape (per-model, with
    ``total_cost_usd: 0`` and ``model_usage: {}`` for a new file).

    A failed call that carries no usage of its own but is given a
    *session_usage* report whose ``total`` has a cost is recovered from that
    report: its tokens and cost are summed as if the call had printed them
    (all under *model*; flat counts alone into a flat-schema file), and
    ``RECOVERED_REASON_SUFFIX`` is appended to ``reason``, which with
    ``captured: false`` still says the call's own output was not captured.

    ``invocations`` is the existing count plus 1 and ``elapsed_seconds`` the
    existing total plus this one. The ``rc_version`` written is
    *rc_version* unless it is empty or ``none``, in which case the existing
    file's value is kept (default ``none``). ``effort`` follows, when
    *effort*, or failing that the existing file's ``effort``, is non-empty,
    and is otherwise absent.

    ``dispatches`` comes last: the existing file's list (an old-shape file
    with none starts an empty one) with one entry appended for this call;
    earlier entries are copied unchanged. An entry holds ``session_id``,
    ``provider``, ``exit_code``, ``killed``, ``elapsed_seconds``,
    ``cost_source`` (one of ``COST_SOURCES``) and the part objects
    ``wrapper``, ``role_agent`` and ``other_agents``, each with
    ``DISPATCH_PART_FIELDS`` read from *session_usage*; a figure it does
    not give is None. A captured call with no *session_usage* whose usage
    record holds token counts and no cost field at all (neither
    ``total_cost_usd`` nor ``model_usage``: a codex call) is read from that
    record instead: ``OWN_USAGE_PART`` carries its input, output and
    cache-read counts as recorded and their cost priced from *pricing* for
    *model* (a codex call's cache reads, which its input count includes,
    priced once, at the cache-read rate), the other parts zeros, and every part's ``turns``, ``cache_write_5m`` and
    ``cache_write_1h`` None; ``cost_source`` is ``estimated``, or ``none``
    with every ``cost_usd`` None when *pricing* does not list *model*.

    Args:
        usage:            The usage record (``load_usage_record`` of the
                          text the provider parse printed).
        tokens_json_path: The task's ``tokens.json``.
        model:            Model name written by the flat schema, and the
                          pricing row a call's own usage record is priced at
                          (its dispatches entry, and its cost when it is
                          converted to the per-model schema).
        provider, agent:  Written as given.
        elapsed_seconds:  This call's seconds; a string is read with
                          ``coerce_elapsed_seconds``.
        rc_version:       The RC version in scope, or ``none``.
        effort:           The reasoning effort in force, or empty.
        now:              The ``timestamp`` to write; default is the current
                          UTC time in ``TIMESTAMP_FORMAT``.
        session_id:       The call's provider session id; default the
                          *session_usage* report's, else None.
        exit_code:        The provider's exit status, or None.
        killed:           True when the call was ended by a signal.
        session_usage:    The session reader's report for this call
                          (``claude_session_usage``), or None.
        cost_source:      The entry's ``cost_source``; default ``cli`` for a
                          captured response with a CLI cost, else
                          ``session-record`` or ``estimated`` from
                          *session_usage*'s own ``cost_source``, else
                          ``estimated`` for a failed call whose usage
                          carries a cost, else ``none``; a call priced from
                          its own usage record takes ``estimated`` or
                          ``none`` as above.
        pricing:          A parsed ``token_pricing.json`` that prices a
                          call's own usage record and a flat side converted
                          to the per-model schema; default the kanban's
                          table, read once and only when needed (none found
                          prices nothing).
        warn:             Receives the one line naming a kept unreadable
                          file or an unreadable pricing table; default
                          prints it to stderr.

    Raises:
        OSError: The file cannot be written, or an unreadable one cannot be
            renamed; either way the existing file is left in place.
        AttributeError: *usage* is JSON but not an object.
        TypeError, ValueError: A count in *usage* or the existing file is
            not a number, or *cost_source* is not one of ``COST_SOURCES``.
    """
    tokens_file = pathlib.Path(tokens_json_path)
    elapsed = coerce_elapsed_seconds(elapsed_seconds)
    rc_version = rc_version or "none"
    if now is None:
        now = datetime.datetime.now(tz=datetime.UTC).strftime(TIMESTAMP_FORMAT)

    failed = usage.get("captured") is False
    existing, unreadable_reason = _read_existing_record(tokens_file)
    if failed and not _carries_usage(usage):
        recovered = _recovered_usage(session_usage, model, flat=_is_flat_record(existing))
        if recovered is not None:
            reason = str(usage.get("reason", "no usage emitted")) + RECOVERED_REASON_SUFFIX
            usage = {**usage, **recovered, "reason": reason}
    effective_rc_version = rc_version if rc_version != "none" else existing.get("rc_version", "none") or "none"
    new_total_cost = usage.get("total_cost_usd")
    new_model_usage = usage.get("model_usage")
    per_model = isinstance(new_total_cost, float) and isinstance(new_model_usage, dict)
    resolved_pricing: list[Mapping[str, Any]] = []

    def table() -> Mapping[str, Any]:
        if not resolved_pricing:
            resolved_pricing.append(_load_pricing(warn) if pricing is None else pricing)
        return resolved_pricing[0]

    flat_model = str(existing.get("model") or model)
    if not per_model and _holds_per_model_totals(existing) and _counts_tokens(usage):
        # A flat call (another provider's) merged into per-model totals: the call in the common shape.
        converted = _per_model_form(usage, model, provider, table())
        new_total_cost, new_model_usage, per_model = converted["total_cost_usd"], converted["model_usage"], True
    elif not per_model and _is_flat_record(existing) and _counts_tokens(existing) and _counts_tokens(usage) and (
        flat_model != model
    ):
        # A flat call merged into a flat record of another model: both in the per-model shape,
        # each model's counts priced at its own rates.
        flat_provider = str(existing.get("provider") or provider)
        existing = {**existing, **_per_model_form(existing, flat_model, flat_provider, table())}
        converted = _per_model_form(usage, model, provider, table())
        new_total_cost, new_model_usage, per_model = converted["total_cost_usd"], converted["model_usage"], True
    elif not per_model and _holds_per_model_totals(existing) and isinstance(new_model_usage, dict) and (
        not _counts_tokens(usage)
    ):
        # A per-model split with no total cost and no top-level counts stays per-model: its entries are
        # summed in, and the total grows by its own cost, else by the cost its entries carry.
        new_model_usage = {name: entry for name, entry in new_model_usage.items() if isinstance(entry, dict)}
        own_cost = _figure(new_total_cost)
        if own_cost is None:
            own_cost = sum(_figure(entry.get("cost_usd")) or 0 for entry in new_model_usage.values())
        new_total_cost, per_model = own_cost, True
    elif not per_model and _holds_per_model_totals(existing) and not _reports_usage(usage):
        # A call that reports no tokens never lowers per-model totals: they stay per-model, and grow by
        # the call's own cost alone.
        new_total_cost, new_model_usage, per_model = _figure(usage.get("total_cost_usd")) or 0, {}, True
    elif failed and not per_model and not _is_flat_record(existing):
        new_total_cost, new_model_usage, per_model = 0, {}, True
    elif per_model and _is_flat_record(existing) and _counts_tokens(existing):
        # Per-model totals merged into a flat record (another provider's): the record in the common shape.
        flat_provider = str(existing.get("provider") or provider)
        existing = {**existing, **_per_model_form(existing, flat_model, flat_provider, table())}

    record: dict = {}
    if failed:
        record["captured"] = False
        record["reason"] = usage.get("reason", "no usage emitted")
    if per_model:
        existing_cost = existing.get("total_cost_usd", 0)
        if not isinstance(existing_cost, (int, float)):
            existing_cost = 0
        existing_mu = existing.get("model_usage", {})
        if not isinstance(existing_mu, dict):
            existing_mu = {}
        record.update(
            {
                "provider": provider,
                "agent": agent,
                "rc_version": effective_rc_version,
                "invocations": existing.get("invocations", 0) + 1,
                "elapsed_seconds": existing.get("elapsed_seconds", 0) + elapsed,
                "timestamp": now,
                "total_cost_usd": existing_cost + new_total_cost,
                "model_usage": _sum_model_usage(existing_mu, new_model_usage),
            }
        )
    else:
        # A call that reports no tokens leaves the record's model as it was.
        record_model = model if _counts_tokens(usage) else flat_model
        record.update(
            {"model": record_model, "provider": provider, "agent": agent, "rc_version": effective_rc_version}
        )
        for key in _TOKEN_COUNT_KEYS:
            record[key] = existing.get(key, 0) + int(usage.get(key, 0))
        record["invocations"] = existing.get("invocations", 0) + 1
        record["elapsed_seconds"] = existing.get("elapsed_seconds", 0) + elapsed
        record["timestamp"] = now

    effective_effort = effort or existing.get("effort", "")
    if effective_effort:
        record["effort"] = effective_effort

    earlier = existing.get("dispatches")
    record["dispatches"] = (list(earlier) if isinstance(earlier, list) else []) + [
        _dispatch_entry(
            usage,
            failed,
            provider,
            elapsed,
            session_id,
            exit_code,
            killed,
            session_usage,
            cost_source,
            model,
            resolved_pricing[0] if resolved_pricing else pricing,
            warn,
        )
    ]

    if unreadable_reason is not None:
        _keep_unreadable(tokens_file, unreadable_reason, warn)
    _write_record(tokens_file, record)
    return record


def dominant_output_token_model(tokens_json_path: PathLike) -> str | None:
    """Return the model whose tokens.json ``model_usage`` entry has the
    greatest ``output_tokens``, or None when that cannot be determined.

    Ranking is on output tokens alone. Keys are visited in sorted order and
    only a strictly greater count replaces the leader, so a tie goes to the
    alphabetically first model. An entry that is not an object, or whose
    ``output_tokens`` is not a whole number (``int()`` fails), is skipped.

    None when the file cannot be read, is not UTF-8 JSON, is not a JSON
    object, has no non-empty ``model_usage`` object (the flat schema and
    the failure record), or no entry has positive output tokens.
    """
    try:
        with open(tokens_json_path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    model_usage = data.get("model_usage")
    if not isinstance(model_usage, dict) or not model_usage:
        return None

    best_model = None
    best_output = 0
    for model_name in sorted(model_usage):
        entry = model_usage[model_name]
        if not isinstance(entry, dict):
            continue
        try:
            output_tokens = int(entry.get("output_tokens", 0))
        except (TypeError, ValueError):
            continue
        if output_tokens > best_output:
            best_output = output_tokens
            best_model = model_name
    return best_model


def unmerged_session_ids(
    sessions_file: PathLike,
    tokens_json_path: PathLike,
    now: datetime.datetime | None = None,
    call_ids: list[str] | None = None,
) -> list[tuple[str, int]]:
    """The calls in a session ids file that no ``dispatches`` entry names.

    *sessions_file* holds one ``<session id><TAB><start time>`` line per
    provider call (``dispatch_prompt_files.sh``); a line without a tab is an
    id alone, and the id ``unknown`` reads as an empty id
    (``dispatch_prompt.parse_session_line``). Each non-empty id that no entry in the tokens.json at
    *tokens_json_path* carries as its ``session_id`` is returned once, in
    file order, with the whole seconds from its ISO-8601 start time to *now*
    (default the current time; 0 when the start time does not parse or lies
    ahead). A missing sessions file gives an empty list; a missing or
    unreadable tokens.json names no id, so every id is returned.

    A line with an empty id is a call whose provider learns its session id
    from its own output (codex) and that did not report one, so no entry
    can name it. It is returned
    only with *call_ids*, the dispatch's call ids list -- one id, or an
    empty string, per call whose own capture ran, in call order: each
    listed id that is not a non-empty id of *sessions_file* accounts for
    one empty-id line, the earliest first, and every empty-id line left
    over is returned with ``""`` as its id. Without *call_ids*, empty-id
    lines are skipped.
    """
    try:
        lines = pathlib.Path(sessions_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    existing, _reason = _read_existing_record(pathlib.Path(tokens_json_path))
    entries = existing.get("dispatches")
    if not isinstance(entries, list):
        entries = []
    merged = {entry.get("session_id") for entry in entries if isinstance(entry, dict)}
    calls = [parse_session_line(line) for line in lines if line.strip()]
    named = {session_id for session_id, _started in calls if session_id}
    captured_unnamed = sum(1 for call_id in call_ids or () if call_id.strip() not in named)
    now = now or datetime.datetime.now(tz=datetime.UTC)
    unmerged: list[tuple[str, int]] = []
    for session_id, started in calls:
        if not session_id:
            if call_ids is None or captured_unnamed > 0:
                captured_unnamed -= 1
                continue
        elif session_id in merged:
            continue
        else:
            merged.add(session_id)
        try:
            start = datetime.datetime.fromisoformat(started.strip())
            seconds = max(int((now - start).total_seconds()), 0)
        except (TypeError, ValueError):
            seconds = 0
        unmerged.append((session_id, seconds))
    return unmerged


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _cmd_parse_claude_json(args: argparse.Namespace) -> int:
    prefix = provider_usage.CLAUDE_WARNING_PREFIX
    try:
        record = provider_usage.parse_claude_json(args.json_file, args.result_text_file, args.requested_model)
    except OSError as exc:
        print(f"{prefix}: cannot read json_file: {exc}", file=sys.stderr)
        print(json.dumps({"captured": False, "reason": f"cannot read json_file: {exc}"}))
        return 1
    except provider_usage.UnparseableOutputError as exc:
        print(f"{prefix}: {exc}", file=sys.stderr)
        print(json.dumps({"captured": False, "reason": str(exc)}))
        return 1
    except (ValueError, TypeError, AttributeError) as exc:
        print(f"{prefix}: cannot parse usage in {args.json_file}: {exc}", file=sys.stderr)
        return 1
    print(provider_usage.compact_json(record))
    return 0


def _optional_exit_code(text: str) -> int | None:
    """*text* as a whole (possibly negative) number, or None when it is not one."""
    try:
        return int(text.strip())
    except ValueError:
        return None


def _optional_report(text: str) -> dict | None:
    """The session reader's report from its JSON text, or None when *text*
    is empty or not a JSON object."""
    report = load_usage_record(text)
    return report if isinstance(report, dict) and report else None


def _cmd_write_tokens(args: argparse.Namespace) -> int:
    try:
        write_tokens_record(
            load_usage_record(args.usage_json),
            args.tokens_json,
            args.model,
            args.provider,
            args.agent,
            args.elapsed_seconds,
            args.rc_version,
            args.effort,
            session_id=args.session_id or None,
            exit_code=_optional_exit_code(args.exit_code),
            killed=args.killed,
            session_usage=_optional_report(args.session_usage),
            cost_source=args.cost_source or None,
        )
    except OSError as exc:
        print(f"{WARNING_PREFIX}: cannot write tokens.json: {exc}", file=sys.stderr)
        return 1
    except (AttributeError, TypeError, ValueError) as exc:
        print(f"{WARNING_PREFIX}: cannot merge usage into {args.tokens_json}: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_dominant_model(args: argparse.Namespace) -> int:
    model = dominant_output_token_model(args.tokens_json)
    if model is None:
        return 1
    print(model)
    return 0


def _cmd_unmerged_sessions(args: argparse.Namespace) -> int:
    call_ids = None
    if args.call_ids:
        try:
            call_ids = pathlib.Path(args.call_ids).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            print(f"{WARNING_PREFIX}: cannot read the call ids list {args.call_ids}: {exc}", file=sys.stderr)
    for session_id, seconds in unmerged_session_ids(args.sessions_file, args.tokens_json, call_ids=call_ids):
        print(f"{session_id}\t{seconds}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.token_capture",
        description="Parse, record and read the wake's per-task token usage.",
    )
    verbs = parser.add_subparsers(dest="verb", metavar="VERB")
    verbs.required = True

    parse = verbs.add_parser(
        "parse-claude-json",
        help="Write the agent text and print the usage record of a claude JSON response.",
        description="Write the agent's text to RESULT_TEXT_FILE and print the usage record as one line of JSON.",
    )
    parse.add_argument("json_file", help="The captured 'claude -p --output-format json' response.")
    parse.add_argument("result_text_file", help="Where the agent's text is written.")
    parse.add_argument(
        "requested_model",
        nargs="?",
        default="",
        help="The model the wake requested; preferred as canonical_model_id when the response used it.",
    )
    parse.set_defaults(func=_cmd_parse_claude_json)

    write = verbs.add_parser(
        "write-tokens",
        help="Create or merge a task's tokens.json from one usage record.",
        description=(
            "Merge the usage record USAGE_JSON into TOKENS_JSON, creating it when absent, and append one "
            "'dispatches' entry for this provider call. The file is written by temp file and rename; an "
            "unreadable existing file is kept as TOKENS_JSON.unreadable-N (the first free N), named in one "
            "stderr line, and the new file holds only this call."
        ),
    )
    write.add_argument(
        "--session-id", default="", metavar="ID", help="This call's provider session id (default: null)."
    )
    write.add_argument(
        "--exit-code",
        default="",
        metavar="N",
        help="The provider's exit status; write --exit-code=-9 for a negative one (default: null).",
    )
    write.add_argument("--killed", action="store_true", help="The call was ended by a signal (default: false).")
    write.add_argument(
        "--session-usage",
        default="",
        metavar="JSON",
        help=(
            "The session reader's report for this call (claude_session_usage's one-line JSON); its wrapper, "
            "role_agent and other_agents figures fill the entry's part objects (default: every figure null, "
            "except for a captured usage record with token counts and no cost field, such as codex's, whose "
            "counts and token_pricing.json cost fill role_agent, the other parts zero, turns and the "
            "cache-write split null)."
        ),
    )
    write.add_argument(
        "--cost-source",
        default="",
        choices=("",) + COST_SOURCES,
        metavar="SOURCE",
        help=(
            "The entry's cost_source: " + ", ".join(COST_SOURCES) + " (default: cli for a captured response "
            "with a CLI cost, else session-record or estimated from --session-usage, else estimated for a "
            "failed call whose usage carries a cost or a call priced from its own token counts, else none)."
        ),
    )
    write.add_argument("usage_json", help="The usage record, as JSON text ('' or '{}' for none).")
    write.add_argument("tokens_json", help="The task's tokens.json path.")
    write.add_argument("model", help="Model name the flat schema records.")
    write.add_argument("provider", help="Provider name, e.g. claude.")
    write.add_argument("agent", help="Agent role, e.g. coder.")
    write.add_argument("elapsed_seconds", help="Seconds this invocation took; anything but digits reads as 0.")
    write.add_argument(
        "rc_version",
        nargs="?",
        default="none",
        help="RC version in scope, e.g. v1.2.3; empty or 'none' keeps the existing value (default: none).",
    )
    write.add_argument(
        "effort",
        nargs="?",
        default="",
        help="Reasoning effort in force, e.g. high; empty keeps the existing value or omits the key.",
    )
    write.set_defaults(func=_cmd_write_tokens)

    dominant = verbs.add_parser(
        "dominant-model",
        help="Print the model with the most output tokens in a tokens.json.",
        description="Print the model_usage key with the greatest output_tokens; exit 1 when undeterminable.",
    )
    dominant.add_argument("tokens_json", help="The task's tokens.json path.")
    dominant.set_defaults(func=_cmd_dominant_model)

    unmerged = verbs.add_parser(
        "unmerged-sessions",
        help="List the session ids file's calls that tokens.json has no dispatches entry for.",
        description=(
            "Print '<session id><TAB><seconds since its call started>' for each id in SESSIONS_FILE that no "
            "dispatches entry in TOKENS_JSON names, in file order, once each. Exit 0; nothing is printed when "
            "every id is merged or SESSIONS_FILE is absent."
        ),
    )
    unmerged.add_argument(
        "--call-ids",
        default="",
        metavar="FILE",
        help=(
            "The dispatch's call ids list: one line, an id or blank, per call whose own capture ran. With it, "
            "each SESSIONS_FILE line with an empty id that no listed call accounts for is printed too, with "
            "an empty id (default: lines with an empty id are skipped; an unreadable FILE is one stderr line "
            "and the same)."
        ),
    )
    unmerged.add_argument("sessions_file", help="The session ids file: '<session id><TAB><start time>' lines.")
    unmerged.add_argument("tokens_json", help="The task's tokens.json path (absent or unreadable names no id).")
    unmerged.set_defaults(func=_cmd_unmerged_sessions)

    return parser


main = subcommand_main(_build_parser)


if __name__ == "__main__":
    sys.exit(main())
