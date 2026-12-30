#!/usr/bin/env python3
"""
metrics_aggregator.py -- Per-RC and per-day metrics rollup aggregator.

Provides aggregate_rc(), aggregate_day() and day_rollup() (the day payload,
written nowhere) as importable functions and as a stand-alone CLI.

OUTPUT SCHEMA
=============

Per-RC rollup (projects/<name>/metrics/rc/<v>.json):

  {
    "rc": "v0.24.7",
    "project": "pgai-agent-kanban",
    "workflow_type": "release",
    "opened_at": null,
    "closed_at": null,
    "wall_time_minutes": null,
    "blocked_minutes": null,
    "outcome": "UNKNOWN",
    "tasks": {
      "total": <int>,
      "by_agent": { "coder": <int>, ... }
    },
    "tokens": {
      "total": {
        "input": <int>,
        "output": <int>,
        "cache_read": <int>,
        "cache_write": <int>,
        "invocations": <int>
      },
      "by_model": {
        "claude-sonnet-5-5": {
          "input": <int>, "output": <int>,
          "cache_read": <int>, "cache_write": <int>,
          "invocations": <int>
        }, ...
      },
      "by_agent": {
        "coder": {
          "input": <int>, "output": <int>,
          "cache_read": <int>, "cache_write": <int>,
          "invocations": <int>
        }, ...
      }
    },
    "wall": {
      "by_agent": {
        "coder": {
          "seconds": <number>,   -- sum of elapsed_seconds across this
                                  -- agent's tasks in this RC
          "task_count": <int>    -- count of that agent's tasks that had a
                                  -- usable elapsed_seconds (the averaging
                                  -- denominator; not the same as
                                  -- tasks.by_agent, which counts every
                                  -- task regardless of timing data)
        }, ...
      }
    },
    "bugs_filed_during_verification": ["BUG-NNNN", ...],
                                  -- see BUGS AND OPERATOR INTERVENTIONS
    "operator_interventions": [
      {"timestamp": "...", "stop_overridden": "...", "reason": "..."}, ...
    ],
    "input_files": {},
    "task_figures": {             -- what each counted task added, by task
      "ROLE-YYYYMMDD-NNN-slug": { -- ID (see PURGED TASKS): its "agent", its
        "agent": "coder",         -- "tokens" and "by_model" (the token
        "tokens": {...},          -- entry shape above), and, when it has
        "by_model": {...},        -- them, its "seconds" and its
        "seconds": <number>,      -- "codegraph_queries" block
        "codegraph_queries": {...}
      }, ...
    },
    "codegraph_queries": {        -- present only when a task of this RC
      "total": <int>,             -- counted a code-graph verb run; absent
      "by_subcommand": {          -- otherwise (see CODE-GRAPH QUERIES)
        "where": <int>, "callers": <int>, "callees": <int>, "file": <int>,
        "tests-for": <int>, "impact": <int>, "status": <int>, "refresh": <int>,
        "rebuild": <int>
      },
      "by_agent": {               -- each agent whose tasks counted a run
        "coder": <int>, ...
      }
    }
  }

Per-day rollup (projects/<name>/metrics/day/<YYYY-MM-DD>.json):

  {
    "date": "2026-05-17",
    "project": "pgai-agent-kanban",
    "rcs_included": ["v0.24.7"],  -- the RCs the day's tasks belong to
    "rcs_shipped": ["v0.24.6"],   -- the RCs whose release-state/<v>.json
                                  -- reads "outcome": "shipped" with a
                                  -- "closed_at" on this UTC day
    "tasks": {
      "total": <int>,
      "by_agent": { "coder": <int>, ... }
    },
    "task_ids": ["ROLE-YYYYMMDD-NNN-slug", ...],  -- every task counted, sorted;
                                  -- one ID per task in tasks.total
    "tokens": {
      "total": { "input": ..., "output": ..., "cache_read": ..., "cache_write": ..., "invocations": ... },
      "by_model": { ... },
      "by_agent": { ... }
    },
    "wall": {
      "seconds": <number>,        -- sum of elapsed_seconds across the day's
                                  -- tasks (the per-RC "wall" block's source)
      "task_count": <int>         -- the day's tasks that carried a usable
                                  -- elapsed_seconds; 0 means no duration
    }
  }

BUGS AND OPERATOR INTERVENTIONS
===============================

"bugs_filed_during_verification" lists the bug IDs claimed in the project's
bugs/.bug-claims.log between the RC's "opened_at" and "closed_at", both
inclusive (no upper bound when "closed_at" is absent; empty when "opened_at"
is), in file order, each ID once. "operator_interventions" holds one object
per "## Operator Override" block in the project's release-state.md whose
"Version:" is the RC. A missing claims log or override block gives []. Both
are read by pgai_agent_kanban.metrics.rc_events, which documents the formats.
history.csv counts the two lists as "bugs_filed_during" and
"operator_waivers".

CODE-GRAPH QUERIES
==================

"codegraph_queries" totals the code-graph verb runs counted in each task's
artifacts/codegraph_queries.json (pgai_agent_kanban.metrics.codegraph_queries,
which documents that record) over the same tasks "tasks" counts: "total" is
every run, "by_subcommand" names all fourteen subcommands, and "by_agent"
names each agent whose tasks counted a run with its share of the total, the
agent "tasks.by_agent" counts the task under. An RC none of whose
tasks counted a run carries no "codegraph_queries" key at all, so its rollup
is byte-identical to one written before the field existed. The per-day
rollup does not carry the field.

READ-TIME CANONICALIZATION
==========================

Shortname model IDs written by legacy subagent token capture are mapped at
read time to canonical model IDs.  Existing tokens.json files are NOT modified.

  opus   -> claude-opus-4-8
  sonnet -> claude-sonnet-4-6
  haiku  -> claude-haiku-4-5-20251001

Any model string not in the shortname map and not starting with "claude-" or a
known provider prefix is left unchanged (and a single warning is emitted).

Every "by_agent" key is an agent name normalised by
pgai_agent_kanban.lib.agent_metrics.normalise_agent_name(): a recorded agent
field of "- agent: tester" is written as "tester".

PURGED TASKS
============

"task_figures" saves what each counted task added. A rewrite counts every
task that has a tokens.json from that file and carries over, as saved, the
entries of tasks the saved rollup counted that have no tokens.json anywhere
in the project now (a purged folder), so a purged task stays counted in
"tasks", "tokens", "wall" and "codegraph_queries". A task that now names
another release is counted only there. A saved rollup without
"task_figures" that counts more tasks than are left is kept as saved, with
one WARNING line naming it: nothing says what the missing tasks added.

UNKNOWN RELEASE
===============

A version no task names and with no release-state/<version>.json gets no
rollup: the run writes nothing, prints the
metrics_aggregator.unknown_release refusal and exits 1. A saved rollup of
such a version (its tasks all purged since) is kept as it is.

ARCHIVED TASKS
==============

Every scan reads the project's live task folders and its archived ones
(archive/<project>/tasks/<ID>/, written by the archive run after a release
ships), merged in task-ID order. A task folder keeps its README.md,
status.md and artifacts/tokens.json when it is archived, so a rollup
rebuilt after an archive run -- --all, a missing --rc/--day file built on
demand, or the late-landing refresh -- is byte-identical to one built
before. A task that is live is read from its live folder only.

RC ATTRIBUTION
==============

Each task is attributed to an RC by reading the "## Release Version" field from
the task's README.md.  This matches the approach used in aggregate_tokens.py
(the cost aggregator) so the two tools are consistent.

Fallback: if README.md is absent or the field is missing, the task is attributed
to the version "unknown" for RC roll-ups and is included in per-day roll-ups
based on its tokens.json timestamp.

PER-AGENT WALL TIME
====================

The RC-level "wall_time_minutes" field is the elapsed time of the whole RC --
every agent that touched the RC shares that one number, so it cannot answer
"how long does coder's own work typically take." The "wall"."by_agent" block
answers that: it sums each task's own tokens.json "elapsed_seconds" per
agent, alongside a "task_count" of how many of that agent's tasks actually
carried a usable value. A task whose tokens.json has no "elapsed_seconds", or
a non-numeric one, is left out of both the sum and the count -- it is never
folded in as a zero, which would silently drag the agent's average down.
Downstream averaging (e.g. the per-agent metrics window) divides
"seconds" by "task_count" itself; this rollup only carries the raw sums.

BLOCKED MINUTES
===============

"wall_time_minutes" is honest open-to-ship elapsed time and is never
touched by this field. "blocked_minutes" is the second number: how many
of those minutes the RC spent unable to proceed at all, read exclusively
through team/pgai_agent_kanban/metrics/blocked_ledger.py's blocked_minutes()
-- the single reader for that ledger, never re-derived here from HALT
files, logs, or task-folder scans. It is computed only when the RC has
both opened_at and closed_at (the same window wall_time_minutes uses);
without a window there is nothing to clamp against and the field is left
None, exactly like wall_time_minutes itself. Given a window: an RC with
no ledger, or no boundaries recorded for its own version, reads back as
the real number 0 (never an empty value) -- absence of blocking is a
measured zero, not missing data. A ledger that fails to parse degrades
the field to None with a stderr warning instead of failing this
aggregator or any of its callers -- CENSUS CLASS CONVERT
(docs/blocking-site-census.md): a malformed ledger must never gate a
release rollup. Whole-minute totals are recorded as plain integers
(e.g. 50, not 50.0); a boundary landing off the minute keeps two decimal
places, matching wall_time_minutes' own rounding.

ONE-RELEASE LAG BETWEEN A FIELD MERGING HERE AND IT APPEARING IN ROLLUPS
==========================================================================

This aggregator is invoked at release-finalize time from the LIVE INSTALL
copy of this file (the finalize steps in
team/scripts/lib/cm/release_close.sh and team/scripts/cm/finalize.sh both
shell out to "$KANBAN_ROOT/scripts/lib/metrics_aggregator.py", never to the
dev-tree copy), so a field added or changed here does not take effect the
moment the change merges to an RC branch. It takes effect once the LIVE
INSTALL is refreshed to a version carrying the change -- which normally
happens as part of shipping that very release, and the refresh happens
AFTER that release's own RC rollup has already been produced by the OLD
(pre-change) aggregator. Concretely: the release whose merge adds a new
output field (as "wall" was added) ships an RC rollup written by the
pre-change aggregator and therefore WITHOUT that field; only RCs finalized
in a later release, once the live install has been refreshed past the
merging one, carry it. The lag is invisible from the dev tree -- the new
code reads as present and correct there the whole time -- and is purely a
live-install-refresh timing effect, not a code defect; do not mistake a
field's absence from the RC that introduced it for a bug in the write path.

A TOKENS.JSON THAT LANDS AFTER ITS RC'S ROLLUP
===============================================

aggregate_rc() counts only the tasks that have a tokens.json when it runs,
and it runs from release finalize while the CM release task driving that
finalize is still in its agent session. The wake driver writes a task's
tokens.json only after the session ends, so the release task's own usage
lands minutes after the rollup it caused to be written -- left alone, every
shipped RC's rollup omits the task that shipped it, along with that task's
tokens and elapsed_seconds. The wake driver closes the gap at its finalize
stage: once a task's tokens.json is final, metrics_rollup_refresh.sh's
metrics_rollup_refresh_for_task reads the task's "## Release Version" and,
when a rollup for that version already exists, re-runs this CLI for that
one version (passing the rollup's own workflow_type back through
--workflow-type) so the rollup is recomputed from every tokens.json now on
disk. The refresh is the same deterministic recompute as the original
write, so the result is exactly what finalize would have produced had the
task's tokens.json existed then. It runs from the live-install copy of the
wake driver, so it carries the same one-release lag described above: the
RC whose release first ships the refresh is finalized by the pre-refresh
driver and its own rollup is not refreshed; the next RC's is.

The history.csv row appended at finalize is not revisited by the refresh --
that file is append-only and its writer skips an RC that already has a
row, so the row keeps the finalize-time figures.

BACKFILL DECISION FOR A NEWLY ADDED FIELD
===========================================

Historical per-RC rollups are NOT backfilled when a new field is added to
this schema (this was the explicit decision for "wall"."by_agent" and is
the standing policy for any future field), and they are likewise NOT
backfilled by the late-landing tokens.json refresh described in the
section above: that refresh fires only for a tokens.json written while the
refresh is live, and never scans for rollups older than their tasks'
tokens.json files. Every rollup written before the refresh existed keeps
the task count and token totals it was written with. An operator who wants
one specific historical rollup corrected re-runs this CLI for that version
by hand (--rc), which is the supported regeneration path. Two reasons
converge on not backfilling automatically:

  1. aggregate_rc() always recomputes a rollup from its source
     tokens.json files (see IDEMPOTENCY below); from a prior rollup it reads
     only the "task_figures" of purged tasks -- there is no code path that
     could patch a field into an existing file even if backfilling were
     wanted.
  2. projects/<name>/metrics/rc/*.json is the only per-RC, per-agent
     source that exists. The other persisted metrics record,
     metrics/history.csv, carries only an RC-level figure with no
     per-agent breakdown. For a rollup written before a field existed,
     nothing else on disk carries the missing data to backfill FROM.

The consequence a caller must expect: a reader averaging over a window that
spans both pre-field and post-field rollups (e.g. compute_agent_averages()
in team/pgai_agent_kanban/lib/agent_metrics.py) simply excludes the
field-less RCs from that one average rather than erroring or treating the
absence as zero -- see that module's docstring for the full reader-side
contract. The window self-heals with no further action, one RC at a time,
as wall-bearing rollups enter the window and pre-field ones age out the
tail. No manual backfill step exists or is planned.

IDEMPOTENCY
===========

The rollup is fully recomputed from source tokens.json (and
codegraph_queries.json) files on each call, plus the saved "task_figures"
entries of purged tasks (PURGED TASKS above).
Writing is done atomically: the payload is serialised with deterministic key
ordering (sort_keys=True) and written through the shared atomic writer
(pgai_agent_kanban.lib.atomic_write: a same-directory temp file, fsync, then
os.replace()), so concurrent writers can't corrupt the file.  Because the input
is stable (existing tokens.json files are not modified) and the output is
deterministic JSON (sort_keys=True, fixed indent), running aggregate_rc() twice
on the same input produces byte-identical output.

USAGE (CLI)
===========

  python3 metrics_aggregator.py --project pgai-agent-kanban --rc v0.24.7
  python3 metrics_aggregator.py --project pgai-agent-kanban --day 2026-05-17
  python3 metrics_aggregator.py --project pgai-agent-kanban --day 2026-05-17 --print
  python3 metrics_aggregator.py --project pgai-agent-kanban --all

  Optional:
    --kanban-root PATH   Override PGAI_AGENT_KANBAN_ROOT_PATH; with neither
                         set the run refuses (no default root)
    --print              With --day only: print the day rollup as one JSON
                         line on stdout and write no file

  Exit codes:
    0 -- success (warnings may be emitted to stderr)
    1 -- a missing project directory, a --day that is not YYYY-MM-DD, or an
         --rc no task and no release-state file names (UNKNOWN RELEASE)
    2 -- usage error, including no kanban root: one line naming --kanban-root
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
from datetime import date, datetime
from typing import Any

# Import the blocked-interval ledger reader from the pgai_agent_kanban
# package -- the ONE place blocked_minutes() is defined
# (team/pgai_agent_kanban/metrics/blocked_ledger.py). This module runs from
# within the full kanban tree (dev tree or live install), where
# team/pgai_agent_kanban/ is always a sibling of team/scripts/, so reaching
# INTO the package from here is the same safe self-location direction
# team/scripts/lib/agent_metrics.py already uses for its own package import.
_THIS_FILE = pathlib.Path(__file__).resolve()
_TEAM_DIR = _THIS_FILE.parent.parent.parent  # lib/ -> scripts/ -> team/
_team_dir_str = str(_TEAM_DIR)
if _team_dir_str not in sys.path:
    sys.path.insert(0, _team_dir_str)
from pgai_agent_kanban.metrics.blocked_ledger import (  # noqa: E402
    LedgerError,
    blocked_minutes as read_blocked_minutes,
    ledger_path_for_project,
)
from pgai_agent_kanban.env import no_root_line, resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib.agent_metrics import normalise_agent_name  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.provider_usage import SCRIPT_PROVIDER, record_fresh_input_tokens  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, shell_quote  # noqa: E402
from pgai_agent_kanban.lib.metrics.common import load_json_object  # noqa: E402
from pgai_agent_kanban.metrics.codegraph_queries import rollup_query_counts  # noqa: E402
from pgai_agent_kanban.metrics.rc_events import (  # noqa: E402
    CLAIMS_LOG_NAME,
    bugs_claimed_during,
    operator_overrides_for,
)
from pgai_agent_kanban.metrics.saved_task_figures import (  # noqa: E402
    FIGURES_KEY,
    held_task_ids,
    merge_query_counts,
)
from pgai_agent_kanban.metrics.task_tokens import (  # noqa: E402
    README_MD,
    all_days,
    all_rc_versions,
    is_scripted,
    load_tokens_json,
    normalise_version,
    read_agent,
    read_field_from_markdown,
    read_rc_version,
    record_timestamp,
    scan_tasks,
    ts_in_day,
)

# ---------------------------------------------------------------------------
# Canonical model ID map (shortname -> canonical)
# Applied at read time; existing tokens.json files are NOT modified.
# Each target is the model a recorded shortname stood for, so a record's
# tokens land in that model's by_model bucket. They are not the current
# defaults (kanban.cfg [models.<provider>] default) and do not follow them.
# ---------------------------------------------------------------------------
SHORTNAME_TO_CANONICAL: dict[str, str] = {
    "opus": "claude-opus-4-8",
    "sonnet": "claude-sonnet-4-6",
    "haiku": "claude-haiku-4-5-20251001",
}

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
# Track which unrecognised shortnames we've already warned about (once per run).
_SHORTNAME_WARNED: set[str] = set()

# ---------------------------------------------------------------------------
# Helpers: project directory resolution
# ---------------------------------------------------------------------------


def resolve_project_dir(kanban_root: pathlib.Path, project: str) -> pathlib.Path:
    """Return the project directory, exiting with code 1 if it does not exist."""
    d = kanban_root / "projects" / project
    if not d.is_dir():
        print(f"ERROR: project directory not found: {d}", file=sys.stderr)
        sys.exit(1)
    return d


# ---------------------------------------------------------------------------
# Read-time canonicalization
# ---------------------------------------------------------------------------


def canonicalize_model(model: str) -> str:
    """Map a model shortname to its canonical ID at read time.

    If `model` is already a canonical ID (starts with a known provider prefix
    or contains a dash), it is returned unchanged.  Only the three known
    shortnames ('opus', 'sonnet', 'haiku') are mapped.

    A one-time warning is emitted for any unrecognised bare shortname (one
    without dashes that isn't in the known map).
    """
    global _SHORTNAME_WARNED

    if not model:
        return model

    canonical = SHORTNAME_TO_CANONICAL.get(model)
    if canonical is not None:
        return canonical

    # If the model ID contains a dash it's almost certainly already canonical.
    if "-" in model:
        return model

    # Unknown bare word (no dash, not in shortname map) — warn once.
    if model not in _SHORTNAME_WARNED:
        print(
            f"WARNING: unrecognised model shortname '{model}'; "
            "using it as-is. Add it to SHORTNAME_TO_CANONICAL if needed.",
            file=sys.stderr,
        )
        _SHORTNAME_WARNED.add(model)
    return model


# ---------------------------------------------------------------------------
# Helpers: task metadata reading
# ---------------------------------------------------------------------------


def read_workflow_type(task_dir: pathlib.Path) -> str:
    """Read '## Workflow Type' from the task README.md.

    Returns the lowercased value or 'release' as default.
    """
    readme = task_dir / README_MD
    if readme.is_file():
        try:
            text = readme.read_text(encoding="utf-8")
            val = read_field_from_markdown(text, "Workflow Type")
            if val:
                return val.lower()
        except OSError:
            pass
    return "release"


# ---------------------------------------------------------------------------
# Token accounting helpers
# ---------------------------------------------------------------------------


def _zero_token_entry() -> dict[str, Any]:
    """Return an empty token accumulator dict."""
    return {
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "invocations": 0,
    }


def _add_tokens(
    target: dict[str, Any],
    input_tok: int,
    output_tok: int,
    cache_read: int,
    cache_write: int,
    invocations: int,
) -> None:
    """Accumulate token counts into a mutable target dict in place."""
    target["input"] += input_tok
    target["output"] += output_tok
    target["cache_read"] += cache_read
    target["cache_write"] += cache_write
    target["invocations"] += invocations


def _record_model(tok: dict[str, Any]) -> str:
    """The canonical model of a record with no model_usage entry: its top-level ``model``.

    A scripted run's record (``task_tokens.is_scripted``) made no model call
    and names none; it counts under ``script``, never canonicalized or warned about.
    """
    if is_scripted(tok):
        return SCRIPT_PROVIDER
    return canonicalize_model(str(tok.get("model", "unknown")))


def _extract_token_counts(tok: dict[str, Any]) -> tuple[str, int, int, int, int, int]:
    """Extract and canonicalize token counts from a tokens.json record.

    Handles both schema variants:

    New schema (has 'model_usage' dict):
      Token counts are summed across model_usage entries.
      Read-time canonicalization is applied to each model key.

    Legacy schema (has top-level model/input_tokens/etc. fields):
      Read-time canonicalization is applied to the 'model' field. A scripted
      run's record (provider 'script', no tokens) counts under model 'script'.
      The input count is the part not served from cache: a codex record's
      input_tokens less its cache_read_input_tokens (record_fresh_input_tokens).

    Only the top-level totals are read, in both the old shape and the
    dispatch shape (a ``dispatches`` list beside the same totals, which
    already sum every call); the entries are never added on top, and a
    ``captured: false`` latest call leaves the totals counted.

    Returns:
      (canonical_model, input_tok, output_tok, cache_read, cache_write, invocations)

    For new-schema records, canonical_model is the first model key in model_usage
    (or 'unknown').  All individual model data is also available via
    _extract_model_usage_entries() for by_model breakdown.
    """
    invocations = int(tok.get("invocations", 1) or 1)

    model_usage: dict[str, Any] | None = tok.get("model_usage")
    if isinstance(model_usage, dict) and model_usage:
        # New schema: sum token counts across model entries
        total_input = 0
        total_output = 0
        total_cache_read = 0
        total_cache_write = 0
        first_model = "unknown"
        for idx, (raw_model, mu) in enumerate(model_usage.items()):
            if not isinstance(mu, dict):
                continue
            canonical = canonicalize_model(raw_model)
            if idx == 0:
                first_model = canonical
            total_input += int(mu.get("input_tokens", 0) or 0)
            total_output += int(mu.get("output_tokens", 0) or 0)
            total_cache_read += int(mu.get("cache_read_input_tokens", 0) or 0)
            total_cache_write += int(mu.get("cache_creation_input_tokens", 0) or 0)
        return (first_model, total_input, total_output, total_cache_read, total_cache_write, invocations)
    else:
        # Legacy schema (or a scripted run's record, which names no model)
        canonical = _record_model(tok)
        input_tok = record_fresh_input_tokens(tok)
        output_tok = int(tok.get("output_tokens", 0) or 0)
        cache_read = int(tok.get("cache_read_input_tokens", 0) or 0)
        cache_write = int(tok.get("cache_creation_input_tokens", 0) or 0)
        return (canonical, input_tok, output_tok, cache_read, cache_write, invocations)


def _extract_model_usage_entries(
    tok: dict[str, Any],
    invocations: int,
) -> list[tuple[str, int, int, int, int, int]]:
    """Return a list of (canonical_model, input, output, cache_read, cache_write, invocations)
    for each model in this record, for populating the by_model breakdown.

    For legacy schema, returns a single entry with the top-level model and
    the record's uncached input count (record_fresh_input_tokens).
    For new schema, returns one entry per model in model_usage.
    """
    model_usage: dict[str, Any] | None = tok.get("model_usage")
    if isinstance(model_usage, dict) and model_usage:
        entries = []
        for raw_model, mu in model_usage.items():
            if not isinstance(mu, dict):
                continue
            canonical = canonicalize_model(raw_model)
            entries.append(
                (
                    canonical,
                    int(mu.get("input_tokens", 0) or 0),
                    int(mu.get("output_tokens", 0) or 0),
                    int(mu.get("cache_read_input_tokens", 0) or 0),
                    int(mu.get("cache_creation_input_tokens", 0) or 0),
                    invocations,
                )
            )
        return entries
    else:
        canonical = _record_model(tok)
        return [
            (
                canonical,
                record_fresh_input_tokens(tok),
                int(tok.get("output_tokens", 0) or 0),
                int(tok.get("cache_read_input_tokens", 0) or 0),
                int(tok.get("cache_creation_input_tokens", 0) or 0),
                invocations,
            )
        ]


def _extract_elapsed_seconds(tok: dict[str, Any]) -> float | None:
    """Return a task's tokens.json 'elapsed_seconds' as a number, or None.

    None is returned -- with no exception raised -- when the field is
    absent, is a bool (which json.loads would otherwise happily hand back
    as an int subclass), or is any other non-numeric value (string, list,
    dict, null). Callers treat None as "this task contributes nothing to
    per-agent wall aggregation," never as zero.
    """
    val = tok.get("elapsed_seconds")
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return val


# ---------------------------------------------------------------------------
# Atomic write helper
# ---------------------------------------------------------------------------


def _write_rollup_json(path: pathlib.Path, payload: dict[str, Any]) -> None:
    """Write payload as deterministic JSON to path through the shared writer.

    The parent directory is created first. ``atomic_write`` writes a scratch
    file in the same directory, fsyncs it, and renames it over *path*, so a
    reader sees the previous rollup or the new one, never a partial file,
    and a failed write leaves the previous rollup in place with no scratch
    file behind. sort_keys=True, indent=2 and the trailing newline make the
    output byte-identical for identical inputs (idempotency guarantee).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    atomic_write(path, content, prefix=".tmp-metrics-")


# ---------------------------------------------------------------------------
# Outcome detection
# ---------------------------------------------------------------------------


def _detect_outcome(rc_version: str, project_dir: pathlib.Path) -> str:
    """Detect the outcome of an RC by inspecting git tags and release-state JSON.

    Resolution order:
      1. Local git tag matching rc_version exists -> 'shipped'
      2. projects/<name>/release-state/<version>.json exists and has a
         recognised outcome field -> use that value
      3. Fallback -> 'unknown'

    Args:
      rc_version:   The normalised RC version string (e.g. 'v0.29.15').
      project_dir:  Absolute Path to the project directory (used both as the
                    git cwd and as the base for the release-state file lookup).

    Returns:
      One of: 'shipped', 'cancelled', 'failed', 'in_progress', 'unknown'.
    """
    # 1. Check for a local git tag (shipped RCs always have a tag).
    try:
        result = subprocess.run(
            ["git", "tag", "-l", rc_version],
            cwd=str(project_dir),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip() == rc_version:
            return "shipped"
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        pass

    # 2. Check the release-state JSON for a recorded outcome.
    state_path = project_dir / "release-state" / f"{rc_version}.json"
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            recorded = state.get("outcome")
            if recorded in ("shipped", "cancelled", "failed", "in_progress"):
                return recorded
        except (json.JSONDecodeError, OSError):
            pass

    # 3. Fallback.
    return "unknown"


# ---------------------------------------------------------------------------
# Per-task figures and the saved rollup
# ---------------------------------------------------------------------------


def _task_figures(record: dict[str, Any]) -> dict[str, Any]:
    """What one task adds to its RC rollup, as saved under ``task_figures``.

    ``agent`` (its role), ``tokens`` (its totals), ``by_model`` (its tokens
    by canonical model), and, when it has them, ``seconds`` (its usable
    elapsed_seconds) and ``codegraph_queries`` (its code-graph verb runs).
    """
    tok = record["tokens"]
    invocations = int(tok.get("invocations", 1) or 1)
    _, inp, out, cr, cw, inv = _extract_token_counts(tok)
    by_model: dict[str, dict[str, Any]] = {}
    for canonical_model, m_inp, m_out, m_cr, m_cw, m_inv in _extract_model_usage_entries(tok, invocations):
        if canonical_model not in by_model:
            by_model[canonical_model] = _zero_token_entry()
        _add_tokens(by_model[canonical_model], m_inp, m_out, m_cr, m_cw, m_inv)
    entry: dict[str, Any] = {
        "agent": normalise_agent_name(record["agent"]),
        "tokens": {"input": inp, "output": out, "cache_read": cr, "cache_write": cw, "invocations": inv},
        "by_model": by_model,
    }
    elapsed = _extract_elapsed_seconds(tok)
    if elapsed is not None:
        entry["seconds"] = elapsed
    task_dir = record.get("task_dir")
    queries = rollup_query_counts([task_dir]) if task_dir is not None else None
    if queries is not None:
        entry["codegraph_queries"] = queries
    return entry


def _token_entry_from(counts: Any) -> tuple[int, int, int, int, int]:
    """The five token counts of a saved token entry, in ``_add_tokens`` order; zeros where absent."""
    counts = counts if isinstance(counts, dict) else {}
    return tuple(  # type: ignore[return-value]
        int(counts.get(key, 0) or 0) for key in ("input", "output", "cache_read", "cache_write", "invocations")
    )


def _saved_task_total(saved: dict[str, Any]) -> int:
    """The ``tasks.total`` a saved rollup records; 0 when it records none."""
    tasks = saved.get("tasks")
    total = tasks.get("total") if isinstance(tasks, dict) else None
    return total if isinstance(total, int) and not isinstance(total, bool) else 0


def _refuse_unknown_release(project: str, rc_version: str, project_dir: pathlib.Path) -> None:
    """Refuse to save a rollup for a version no task and no release-state file names; exits 1."""
    # BLOCK-WORTHY (docs/blocking-site-census.md): a version nothing records
    # (a typo) has nothing to aggregate, and saving its empty rollup would
    # leave a release that never was among the real ones; nothing is written.
    emit_error_contract(
        "metrics_aggregator.unknown_release",
        f"no task names release {rc_version} and {project_dir / 'release-state' / (rc_version + '.json')} "
        "does not exist; no rollup was written.",
        f"ls -1 {shell_quote(project_dir / 'release-state')} {shell_quote(project_dir / 'metrics' / 'rc')}",
        project=project,
    )
    # CENSUS-ANCHOR: metrics-aggregator-unknown-release-01
    sys.exit(1)


# ---------------------------------------------------------------------------
# Core: aggregate_rc
# ---------------------------------------------------------------------------


def aggregate_rc(
    project: str,
    version: str,
    kanban_root: pathlib.Path | None = None,
    workflow_type: str = "release",
) -> pathlib.Path:
    """Produce a per-RC JSON rollup at projects/<project>/metrics/rc/<version>.json.

    Reads all tasks under projects/<project>/tasks/ and
    archive/<project>/tasks/ (see scan_tasks) that have a tokens.json
    file and whose README.md ## Release Version matches `version`.

    Applies read-time canonicalization to model shortnames so legacy
    tokens.json files (e.g., model='opus') contribute to the same by_model
    bucket as canonical-ID files (e.g., model='claude-opus-4-8').

    Idempotent: running twice on the same input produces byte-identical output.

    Args:
      project:       Project name under projects/ in the kanban root.
      version:       RC or document version string (e.g. 'v0.24.7' or '0.24.7').
      kanban_root:   Override the kanban root path (default: auto-resolve).
      workflow_type: Workflow type to record in the rollup JSON (default: 'release').
                     Pass 'document' for document-workflow versions so that
                     history.csv rows for document projects carry the correct
                     workflow_type rather than the hardcoded 'release' default.

    Returns:
      The absolute Path of the written JSON file.
    """
    root = kanban_root or resolve_kanban_root()
    project_dir = resolve_project_dir(root, project)
    tasks_dir = project_dir / "tasks"
    out_dir = project_dir / "metrics" / "rc"

    rc_version = normalise_version(version)
    out_path = out_dir / f"{rc_version}.json"
    state_path = project_dir / "release-state" / f"{rc_version}.json"

    records = scan_tasks(tasks_dir)

    # Filter to tasks attributed to this RC
    matching = [r for r in records if normalise_version(r.get("rc_version") or "") == rc_version]

    # A release nothing records -- no task names it and it has no
    # release-state file -- gets no rollup; one saved earlier whose tasks
    # were all purged since is kept exactly as it is.
    if not matching and not state_path.exists():
        if out_path.exists():
            print(
                f"[metrics_aggregator] no task names {rc_version} any more; its saved rollup is kept: {out_path}",
                file=sys.stderr,
            )
            return out_path
        _refuse_unknown_release(project, rc_version, project_dir)

    # Each task's own figures, then the saved figures of the tasks the
    # existing rollup counted that have no tokens.json anywhere in the
    # project now (a purged folder): a rewrite never drops what was counted.
    saved = load_json_object(out_path)[0] or {}
    if saved and not isinstance(saved.get(FIGURES_KEY), dict) and _saved_task_total(saved) > len(matching):
        print(
            f"WARNING: {out_path} counts more tasks than are left and does not record what each added; "
            "it is kept as saved.",
            file=sys.stderr,
        )
        return out_path
    figures: dict[str, dict[str, Any]] = {str(r["task_id"]): _task_figures(r) for r in matching}
    live_task_ids = {str(r["task_id"]) for r in records}
    for task_id in sorted(held_task_ids(saved) - live_task_ids):
        figures[task_id] = saved[FIGURES_KEY][task_id]

    # Counters
    tasks_total = len(figures)
    tasks_by_agent: dict[str, int] = {}
    total_tok = _zero_token_entry()
    by_model: dict[str, dict[str, Any]] = {}
    by_agent: dict[str, dict[str, Any]] = {}
    wall_by_agent: dict[str, dict[str, Any]] = {}

    for task_id in sorted(figures):
        entry = figures[task_id]
        agent = str(entry.get("agent") or "unknown")
        tasks_by_agent[agent] = tasks_by_agent.get(agent, 0) + 1

        # A task with no usable elapsed_seconds contributes nothing to the
        # wall block -- it is never counted as a zero-second task, since
        # that would silently pull an agent's average down.
        elapsed = entry.get("seconds")
        if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool):
            if agent not in wall_by_agent:
                wall_by_agent[agent] = {"seconds": 0, "task_count": 0}
            wall_by_agent[agent]["seconds"] += elapsed
            wall_by_agent[agent]["task_count"] += 1

        task_tok = _token_entry_from(entry.get("tokens"))
        _add_tokens(total_tok, *task_tok)
        if agent not in by_agent:
            by_agent[agent] = _zero_token_entry()
        _add_tokens(by_agent[agent], *task_tok)

        models = entry.get("by_model")
        for canonical_model, counts in sorted(models.items() if isinstance(models, dict) else []):
            if canonical_model not in by_model:
                by_model[canonical_model] = _zero_token_entry()
            _add_tokens(by_model[canonical_model], *_token_entry_from(counts))

    # --- Outcome and timestamps from release-state JSON ---
    # Read projects/<name>/release-state/<version>.json when present.
    # For historical RCs that predate this fix the file may not exist; in
    # that case all three fields remain None and outcome falls back to 'unknown'.
    opened_at: str | None = None
    closed_at: str | None = None
    wall_time_minutes: float | None = None

    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            opened_at = state.get("opened_at") or None
            closed_at = state.get("closed_at") or None
            if opened_at and closed_at:
                try:
                    opened_dt = datetime.fromisoformat(opened_at.replace("Z", "+00:00"))
                    closed_dt = datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
                    wall_time_minutes = round((closed_dt - opened_dt).total_seconds() / 60.0, 2)
                except (ValueError, OverflowError) as exc:
                    print(
                        f"WARNING: could not compute wall_time_minutes for {rc_version}: {exc}",
                        file=sys.stderr,
                    )
        except (json.JSONDecodeError, OSError) as exc:
            print(
                f"WARNING: could not read release-state for {rc_version}: {exc}",
                file=sys.stderr,
            )

    # Detect outcome: git tag takes priority, then state JSON, then 'unknown'.
    outcome = _detect_outcome(rc_version, project_dir)

    # --- Blocked minutes from the per-project blocked-interval ledger ---
    # See the module docstring's "BLOCKED MINUTES" section for the full
    # contract. Read exclusively through blocked_ledger.blocked_minutes()
    # -- never re-derived here -- and only when a window (opened_at AND
    # closed_at) exists to clamp against; without one the field stays
    # None, exactly like wall_time_minutes does in the same situation.
    blocked_minutes_value: float | int | None = None
    if opened_at and closed_at:
        ledger_path = ledger_path_for_project(str(root), project)
        try:
            raw_blocked = read_blocked_minutes(ledger_path, rc_version, opened_at, closed_at)
            blocked_minutes_value = int(raw_blocked) if raw_blocked == int(raw_blocked) else round(raw_blocked, 2)
        except LedgerError as exc:
            # CENSUS CLASS: CONVERT (docs/blocking-site-census.md) -- a
            # malformed ledger degrades this one field to an absent value;
            # it never fails the aggregator or any of its callers.
            print(
                f"WARNING: could not read blocked-interval ledger for {rc_version}: {exc}",
                file=sys.stderr,
            )
            blocked_minutes_value = None

    payload: dict[str, Any] = {
        "rc": rc_version,
        "project": project,
        "workflow_type": workflow_type,
        "opened_at": opened_at,
        "closed_at": closed_at,
        "wall_time_minutes": wall_time_minutes,
        "blocked_minutes": blocked_minutes_value,
        "outcome": outcome,
        "tasks": {
            "total": tasks_total,
            "by_agent": tasks_by_agent,
        },
        "tokens": {
            "total": total_tok,
            "by_model": by_model,
            "by_agent": by_agent,
        },
        "wall": {
            "by_agent": wall_by_agent,
        },
        # Both lists come from records the kanban already keeps (BUGS AND
        # OPERATOR INTERVENTIONS in the module docstring); either source
        # absent gives [].
        "bugs_filed_during_verification": bugs_claimed_during(
            project_dir / "bugs" / CLAIMS_LOG_NAME, opened_at, closed_at
        ),
        "operator_interventions": operator_overrides_for(project_dir / "release-state.md", rc_version),
        "input_files": {},
        FIGURES_KEY: {task_id: figures[task_id] for task_id in sorted(figures)},
    }
    # Absent, not zero, for an RC with no counted query (CODE-GRAPH QUERIES above).
    codegraph_queries = merge_query_counts(figures[task_id].get("codegraph_queries") for task_id in sorted(figures))
    if codegraph_queries is not None:
        payload["codegraph_queries"] = codegraph_queries

    _write_rollup_json(out_path, payload)
    print(f"[metrics_aggregator] RC rollup written: {out_path}", file=sys.stderr)
    return out_path


# ---------------------------------------------------------------------------
# Core: aggregate_day
# ---------------------------------------------------------------------------


def _rcs_shipped_on(project_dir: pathlib.Path, day_obj: date) -> list[str]:
    """Return the sorted RCs of *project_dir* that shipped on the UTC day *day_obj*.

    An RC shipped that day when its ``release-state/<version>.json`` reads
    ``"outcome": "shipped"`` and its ``closed_at`` falls on the day. A
    record that cannot be read or parsed is skipped; a missing
    ``release-state/`` directory reads as none shipped.
    """
    state_dir = project_dir / "release-state"
    try:
        paths = sorted(state_dir.glob("*.json"))
    except OSError:
        return []
    shipped: set[str] = set()
    for path in paths:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        if str(state.get("outcome") or "").strip().lower() != "shipped":
            continue
        if ts_in_day(state.get("closed_at"), day_obj):
            shipped.add(normalise_version(str(state.get("rc") or path.stem)))
    return sorted(shipped)


def day_rollup(
    project: str,
    day: str,
    kanban_root: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Return the per-day rollup payload for *project* on the UTC *day*, writing nothing.

    Includes all tasks whose tokens.json 'timestamp' falls within the named
    UTC day (YYYY-MM-DD format), read directly from the tokens.json files
    (same as aggregate_rc), with the RC of each counted task listed in
    rcs_included, the RCs that shipped that day in rcs_shipped, the
    counted tasks' IDs, sorted, in task_ids (so a rebuild after some of the
    day's task folders were purged is told apart from one after a task was
    recorded again on a later day), and the tasks' summed elapsed_seconds
    in wall. This is the computation
    aggregate_day() writes to
    metrics/day/<day>.json; the dashboard Metrics pane reads it through
    ``--day DAY --print`` so it can show the day without writing a file.

    Args:
      project:     Project name under projects/ in the kanban root.
      day:         UTC day string in YYYY-MM-DD format.
      kanban_root: Override the kanban root path (default: auto-resolve).

    Returns:
      The payload dict: date, project, rcs_included, rcs_shipped, tasks,
      task_ids, tokens, wall. Exits 1
      (as the CLI does) when the project directory is missing or *day* is
      not YYYY-MM-DD.
    """
    root = kanban_root or resolve_kanban_root()
    project_dir = resolve_project_dir(root, project)
    tasks_dir = project_dir / "tasks"

    try:
        day_obj = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        print(f"ERROR: invalid day format '{day}' (expected YYYY-MM-DD)", file=sys.stderr)
        sys.exit(1)

    records = scan_tasks(tasks_dir)
    matching = [r for r in records if ts_in_day(record_timestamp(r), day_obj)]

    tasks_by_agent: dict[str, int] = {}
    total_tok = _zero_token_entry()
    by_model: dict[str, dict[str, Any]] = {}
    by_agent: dict[str, dict[str, Any]] = {}
    rcs_seen: set[str] = set()
    wall_seconds: int | float = 0
    wall_task_count = 0

    for r in matching:
        tok = r["tokens"]
        agent = normalise_agent_name(r["agent"])
        invocations = int(tok.get("invocations", 1) or 1)
        tasks_by_agent[agent] = tasks_by_agent.get(agent, 0) + 1

        # The same per-task elapsed_seconds the per-RC "wall" block sums; a
        # task without a usable value adds nothing to the sum or the count.
        elapsed = _extract_elapsed_seconds(tok)
        if elapsed is not None:
            wall_seconds += elapsed
            wall_task_count += 1

        rc_ver = r.get("rc_version")
        if rc_ver:
            rcs_seen.add(normalise_version(rc_ver))

        # Extract token counts (with canonicalization)
        _, inp, out, cr, cw, inv = _extract_token_counts(tok)
        _add_tokens(total_tok, inp, out, cr, cw, inv)

        # by_agent
        if agent not in by_agent:
            by_agent[agent] = _zero_token_entry()
        _add_tokens(by_agent[agent], inp, out, cr, cw, inv)

        # by_model
        model_entries = _extract_model_usage_entries(tok, invocations)
        for canonical_model, m_inp, m_out, m_cr, m_cw, m_inv in model_entries:
            if canonical_model not in by_model:
                by_model[canonical_model] = _zero_token_entry()
            _add_tokens(by_model[canonical_model], m_inp, m_out, m_cr, m_cw, m_inv)

    return {
        "date": day,
        "project": project,
        "rcs_included": sorted(rcs_seen),
        "rcs_shipped": _rcs_shipped_on(project_dir, day_obj),
        "tasks": {
            "total": len(matching),
            "by_agent": tasks_by_agent,
        },
        "task_ids": sorted(str(r["task_id"]) for r in matching),
        "tokens": {
            "total": total_tok,
            "by_model": by_model,
            "by_agent": by_agent,
        },
        "wall": {
            "seconds": wall_seconds,
            "task_count": wall_task_count,
        },
    }


def aggregate_day(
    project: str,
    day: str,
    kanban_root: pathlib.Path | None = None,
) -> pathlib.Path:
    """Write the per-day JSON rollup at projects/<project>/metrics/day/<day>.json.

    The payload is day_rollup()'s: every task whose tokens.json 'timestamp'
    falls within the named UTC day (YYYY-MM-DD format).

    Args:
      project:     Project name under projects/ in the kanban root.
      day:         UTC day string in YYYY-MM-DD format.
      kanban_root: Override the kanban root path (default: auto-resolve).

    Returns:
      The absolute Path of the written JSON file.
    """
    root = kanban_root or resolve_kanban_root()
    payload = day_rollup(project, day, kanban_root=root)
    out_path = resolve_project_dir(root, project) / "metrics" / "day" / f"{day}.json"
    _write_rollup_json(out_path, payload)
    print(f"[metrics_aggregator] Day rollup written: {out_path}", file=sys.stderr)
    return out_path


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main() -> None:
    """Run the metrics aggregator CLI: build per-RC and per-day metrics roll-ups.

    ``--project NAME`` with at least one of ``--rc VERSION``, ``--day DATE`` or
    ``--all`` (``--kanban-root`` and ``--workflow-type`` optional);
    ``--day DATE --print`` prints that day's rollup as one JSON line instead
    of writing it. Exit codes: 0 success, warnings possibly on stderr; 1 the
    project directory is missing, or ``--day`` is not YYYY-MM-DD; 2 usage
    error (argparse, including none of --rc/--day/--all, --print with --rc or
    --all, or no kanban root named -- one line naming ``--kanban-root``).
    """
    parser = argparse.ArgumentParser(
        description=(
            "Aggregate per-task token usage into per-RC and per-day metrics rollups.\n"
            "Rollups are fixed-schema, append-only summaries keyed by RC and by day."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--project",
        required=True,
        metavar="NAME",
        help="Project name (subdirectory of projects/ in the kanban root).",
    )
    parser.add_argument(
        "--rc",
        metavar="VERSION",
        help="Produce a per-RC rollup for the named version (e.g. v0.24.7).",
    )
    parser.add_argument(
        "--day",
        metavar="YYYY-MM-DD",
        help="Produce a per-day rollup for the named UTC day.",
    )
    parser.add_argument(
        "--print",
        action="store_true",
        dest="print_only",
        help=(
            "With --day: print the day rollup as one JSON line on stdout and write no file "
            "(what the dashboard Metrics pane shows as Today)."
        ),
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="all_rollups",
        help="Rebuild ALL per-RC and per-day rollups for the project.",
    )
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="Override PGAI_AGENT_KANBAN_ROOT_PATH.",
    )
    parser.add_argument(
        "--workflow-type",
        metavar="TYPE",
        default="release",
        help=(
            "Workflow type to record in the rollup JSON (default: 'release'). "
            "Pass 'document' when aggregating a document-workflow version so that "
            "history.csv rows carry the correct workflow_type. "
            "Has no effect when --day or --all is used."
        ),
    )

    args = parser.parse_args()

    if not args.rc and not args.day and not args.all_rollups:
        parser.error("at least one of --rc, --day, or --all is required")
    if args.print_only and (args.rc or args.all_rollups or not args.day):
        parser.error("--print goes with --day alone (it prints one day rollup and writes nothing)")

    try:
        kanban_root = resolve_kanban_root(args.kanban_root)
    except RuntimeError:
        # BLOCK-WORTHY (docs/blocking-site-census.md): with no root named there
        # is no task data to read and nowhere to write a rollup; a usage error,
        # one line naming --kanban-root, exit 2.
        # CENSUS-ANCHOR: metrics-aggregator-no-root-01
        parser.exit(2, no_root_line(parser.prog))
    project = args.project

    if args.print_only:
        print(json.dumps(day_rollup(project, args.day, kanban_root=kanban_root), sort_keys=True))
    elif args.all_rollups:
        project_dir = resolve_project_dir(kanban_root, project)
        tasks_dir = project_dir / "tasks"
        records = scan_tasks(tasks_dir)
        print(
            f"[metrics_aggregator] --all: found {len(records)} task(s) with tokens.json",
            file=sys.stderr,
        )
        versions = all_rc_versions(records)
        days = all_days(records)
        print(
            f"[metrics_aggregator] --all: building {len(versions)} RC rollup(s)" f" and {len(days)} day rollup(s).",
            file=sys.stderr,
        )
        for ver in versions:
            aggregate_rc(project, ver, kanban_root=kanban_root)
        for day in days:
            aggregate_day(project, day, kanban_root=kanban_root)
    else:
        if args.rc:
            aggregate_rc(
                project,
                args.rc,
                kanban_root=kanban_root,
                workflow_type=args.workflow_type,
            )
        if args.day:
            aggregate_day(project, args.day, kanban_root=kanban_root)

    sys.exit(0)


if __name__ == "__main__":
    main()
