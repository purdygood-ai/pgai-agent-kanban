#!/usr/bin/env python3
"""
aggregate_tokens.py -- Token usage roll-up aggregator for pgai-agent-kanban.

Produces per-RC and per-day token usage roll-up files from per-task tokens.json
artifacts written by the wake script (via team/scripts/lib/token_capture.sh).

ARCHIVED TASKS:
  Every scan reads the project's live task folders and its archived ones
  (archive/<project>/tasks/<ID>/, written by the archive run after a
  release ships), merged in task-ID order. An archived task folder keeps
  its README.md, status.md and artifacts/tokens.json, so a roll-up rebuilt
  after an archive run (--all, or a missing roll-up cost-report.sh builds
  on demand) carries the same totals as one built before. A task that is
  live is read from its live folder only.

RC ATTRIBUTION SIGNAL:
  A task is attributed to a release candidate (RC) by reading the
  "## Release Version" field from the task's README.md file.  This field
  is populated by the PM agent when it materialises task folders, and
  matches the RC branch name (e.g., "v0.23.22").

  Why this signal:
    - README.md is written by PM at task creation time, before any code lands.
      It is therefore stable: it cannot be contaminated by later status changes
      or branch operations.
    - It is project-scope independent: works for any project under
      projects/<name>/tasks/
    - It is human-readable and auditable without running git commands.
    - The alternative (inspecting git branch names or merge commits) would
      require the aggregator to have access to the git repo and would couple
      it to the CM workflow.  The README.md field is simpler and more robust
      for an aggregation use case.

  Fallback: if README.md is absent or the field is missing, the task is
  attributed to the version "unknown" for RC roll-ups and is included for
  per-day roll-ups (its timestamp falls wherever the tokens.json says it does).

TOKEN SCHEMA (two schemas are supported):

  NEW SCHEMA (written by token_capture.sh when the claude CLI provides
  total_cost_usd and modelUsage):
    {
      "provider":       "claude",
      "agent":          "coder",
      "rc_version":     "v0.24.3",
      "invocations":    2,
      "elapsed_seconds": 90,
      "timestamp":      "2026-05-17T03:24:46Z",
      "total_cost_usd": 0.027,
      "model_usage": {
        "claude-opus-4-7": {
          "input_tokens": 12,
          "output_tokens": 14,
          "cache_creation_input_tokens": 0,
          "cache_read_input_tokens": 52366,
          "cost_usd": 0.026593
        },
        ...
      }
    }
    The aggregator uses total_cost_usd as the authoritative per-file cost,
    reads per-model cost from model_usage[<model>].cost_usd, and sums the
    file's four token counts across its model_usage entries. An entry marked
    "unpriced": true is the exception (see UNPRICED MODELS).

  LEGACY SCHEMA (written by token_capture.sh when the old CLI or fallback path
  is used; also present in all historical tokens.json files):
    {
      "model":                       "claude-sonnet-4-6",
      "provider":                    "claude",
      "agent":                       "coder",
      "input_tokens":                N,
      "output_tokens":               N,
      "cache_creation_input_tokens": N,
      "cache_read_input_tokens":     N,
      "invocations":                 N,
      "elapsed_seconds":             N,
      "timestamp":                   "..."
    }
    The aggregator computes cost from token_pricing.json using the four token
    categories.  A single aggregated fallback warning is emitted once per run
    noting the count of files that used the legacy path.

  SCRIPTED RUN (a CM operation the wake ran itself, written by
  pgai_agent_kanban.cm.scripted_run): "provider": "script",
  "total_cost_usd": 0.0 and an empty "model_usage". Read as the new schema:
  cost 0.0, no tokens, its invocations counted under the model "script".
  A diagnosis call merged after it makes the file that call's new-schema
  (or legacy) record, with "invocations" 2.

TOKEN CATEGORY ACCOUNTING (legacy schema only):
  Anthropic bills input tokens in three distinct categories, each with its own
  per-1M rate:

    input_tokens                  -- regular (non-cached) new input tokens
    cache_creation_input_tokens   -- tokens written to the prompt cache this turn
    cache_read_input_tokens       -- tokens read from the prompt cache this turn

  Output tokens are a fourth category with their own rate.

  The aggregator sums all four categories separately and computes per-category
  cost from the matching rate field in token_pricing.json:

    input_per_1m              -- rate for input_tokens
    cache_creation_per_1m     -- rate for cache_creation_input_tokens (1.25x input)
    cache_read_per_1m         -- rate for cache_read_input_tokens (0.10x input)
    output_per_1m             -- rate for output_tokens

  Codex counts its cache reads inside input_tokens as well as in
  cache_read_input_tokens, so for a codex record the input_per_1m charge is
  on input_tokens less cache_read_input_tokens (never below 0), and each cache
  read is priced once, at cache_read_per_1m. The roll-ups' input counts
  (a task's "input", "input_tokens" in totals, "input" in by_agent and
  by_model) are that same uncached count, so count times input_per_1m is
  input_cost_usd for both providers
  (pgai_agent_kanban.lib.provider_usage.record_fresh_input_tokens). The
  task's tokens.json keeps the provider's own input_tokens.

  Older tokens.json files written before cache-field capture was added will
  simply have 0 for the cache fields, which is correct (they incurred no cache
  charges because they were not captured).

OUTPUT SCHEMA (stable -- downstream consumers depend on this):
  RC roll-up (usage/rc/<version>-tokens.json):
    {
      "version": "v0.23.22",
      "shipped_at": "2026-05-16T12:00:00Z",
      "tasks": [
        {
          "task_id": "ROLE-YYYYMMDD-NNN-slug",
          "agent": "coder",
          "model": "claude-sonnet-4-6",
          "input": <int>,
          "output": <int>,
          "cache_creation_tokens": <int>,
          "cache_read_tokens": <int>,
          "cost_usd": <float>,
          "input_cost_usd": <float>,
          "cache_creation_cost_usd": <float>,
          "cache_read_cost_usd": <float>,
          "output_cost_usd": <float>,
          "invocations": <int>,
          "unpriced_models": ["<model>", ...],   -- optional: this task's own
          "codegraph_queries": {...}   -- optional: this task's own counts
        }, ...
      ],
      "totals": {
        "input_tokens": <int>,
        "output_tokens": <int>,
        "cache_creation_tokens": <int>,
        "cache_read_tokens": <int>,
        "cost_usd": <float>,
        "input_cost_usd": <float>,
        "cache_creation_cost_usd": <float>,
        "cache_read_cost_usd": <float>,
        "output_cost_usd": <float>,
        "invocations": <int>
      },
      "codegraph_queries": {        -- optional (see CODE-GRAPH QUERIES)
        "total": <int>,
        "by_subcommand": {"where": <int>, "callers": <int>, ...},
        "by_agent": {"coder": <int>, ...}
      },
      "unpriced_models": ["<model>", ...]   -- optional (see UNPRICED MODELS)
    }

  Daily roll-up (usage/daily/YYYY-MM-DD.json):
    {
      "date": "2026-05-16",
      "project": "pgai-agent-kanban",
      "rcs_shipped": ["v0.23.22"],
      "task_ids": ["ROLE-YYYYMMDD-NNN-slug", ...],   -- every task counted, sorted
      "totals": {
        "input_tokens": <int>,
        "output_tokens": <int>,
        "cache_creation_tokens": <int>,
        "cache_read_tokens": <int>,
        "cost_usd": <float>,
        "input_cost_usd": <float>,
        "cache_creation_cost_usd": <float>,
        "cache_read_cost_usd": <float>,
        "output_cost_usd": <float>,
        "invocations": <int>
      },
      "by_agent": {
        "<agent>": {
          "input": <int>, "output": <int>,
          "cache_creation_tokens": <int>, "cache_read_tokens": <int>,
          "cost_usd": <float>,
          "input_cost_usd": <float>, "cache_creation_cost_usd": <float>,
          "cache_read_cost_usd": <float>, "output_cost_usd": <float>,
          "invocations": <int>
        }, ...
      },
      "by_model": {
        "<model>": {
          "input": <int>, "output": <int>,
          "cache_creation_tokens": <int>, "cache_read_tokens": <int>,
          "cost_usd": <float>,
          "input_cost_usd": <float>, "cache_creation_cost_usd": <float>,
          "cache_read_cost_usd": <float>, "output_cost_usd": <float>,
          "invocations": <int>
        }, ...
      },
      "task_figures": {             -- each counted task's own contribution
        "<task_id>": {
          "agent": "<agent>", "rc_version": "<vX.Y.Z>" or "", "captured": <bool>,
          "input": <int>, "output": <int>,
          "cache_creation_tokens": <int>, "cache_read_tokens": <int>,
          "cost_usd": <float>, ... the four category costs ...,
          "invocations": <int>,
          "by_model": {"<model>": {... as a by_model entry ...}},
          "unpriced_models": [...],      -- optional
          "codegraph_queries": {...}     -- optional
        }, ...
      },
      "codegraph_queries": {...},   -- optional, as in the RC roll-up
      "unpriced_models": [...]      -- optional, as in the RC roll-up
    }

PURGED TASKS:
  A rebuild of an existing roll-up carries the saved figures of every task
  it counted whose tokens.json is gone from the project -- no live or
  archived task folder holds it -- and recomputes every other task: an RC
  roll-up's "tasks" entry, a day roll-up's "task_figures" entry
  (pgai_agent_kanban.metrics.saved_task_figures). A task that only moved to
  another day or release is recomputed where it now falls, never carried.
  A day roll-up written without "task_figures" has nothing to carry, so the
  cost report keeps such a roll-up as saved instead of rebuilding it
  (pgai_agent_kanban.metrics.rollup_freshness).

UNPRICED MODELS:
  "unpriced_models" lists, sorted, every model token_pricing.json has no rates
  for that the roll-up prices from the table: the model a legacy-schema record
  names ("unknown" for a record with no model), and the model of each
  new-schema model_usage entry marked "unpriced": true (an entry whose counts
  were converted from the flat schema when the table had no row for its
  model). Those tokens are counted at cost 0. Each entry of an RC roll-up's
  "tasks" list names its own task's such models in its own "unpriced_models"
  list, left out when there are none, so a rebuild that carries the entry of
  a purged task keeps naming them. A marked entry whose model the
  table now lists is priced from it instead: its four token counts at the
  model's rates replace its cost_usd, and the task's cost changes by the
  difference. An entry without the mark keeps its own cost_usd, 0.0 or not.
  The cost report names each unpriced model and the table file. A roll-up
  whose table-priced records were all priced, or built with no table at all
  (its own warning says so), carries no "unpriced_models" key.

CODE-GRAPH QUERIES:
  "codegraph_queries" totals the code-graph verb runs counted in each task's
  artifacts/codegraph_queries.json (pgai_agent_kanban.metrics.codegraph_queries
  documents the record) over the tasks the roll-up reads: an RC roll-up's
  tasks, or the tasks whose tokens.json timestamp falls on the day. "total" is
  every run; "by_subcommand" names all fourteen subcommands; "by_agent" names
  each agent whose tasks counted a run, with its share. A roll-up none of
  whose tasks counted a run carries no "codegraph_queries" key, so its shape
  is the one written before the field existed.

USAGE:
  python3 aggregate_tokens.py --project <name> [--rc <version>] [--day YYYY-MM-DD ...] [--all]

  Flags (at least one roll-up target is required):
    --project <name>    Project name under $KANBAN_ROOT/projects/<name>/
    --rc <version>      Produce a per-RC roll-up for the named version.
                        Version may include or omit the leading "v"
                        (e.g., "v0.23.22" and "0.23.22" are both accepted).
    --day YYYY-MM-DD    Produce a per-day roll-up for the named UTC day. May be
                        repeated: each named day is rebuilt in the one run.
    --all               Rebuild ALL per-RC and per-day roll-ups for the project
                        (scans every task's tokens.json).
    --kanban-root <p>   Override PGAI_AGENT_KANBAN_ROOT_PATH; with neither
                        set the run refuses (no default root).

  Output paths (relative to kanban root):
    projects/<name>/usage/rc/<version>-tokens.json
    projects/<name>/usage/daily/YYYY-MM-DD.json

  Exit codes:
    0 -- success (warnings may have been emitted to stderr)
    1 -- a missing project directory, or a --day that is not YYYY-MM-DD
    2 -- usage error, including no kanban root: one line naming --kanban-root

  Pricing table:
    scripts/lib/token_pricing.json beside this script's own pm-agent/ directory:
    <kanban root>/scripts/lib/ in an installed kanban, team/scripts/lib/ in a
    source checkout. A project's dev tree is never consulted, so every project
    is priced from the same kanban-side table.

  Graceful degradation:
    - Missing or malformed tokens.json: skip with a single stderr warning, continue.
    - Missing token_pricing.json or unknown model: set cost_usd to 0 for that task,
      emit ONE stderr warning per missing-pricing-file event (not per task), continue.
    - Unknown model: emit ONE stderr warning per unknown model ID, continue with cost=0;
      the roll-up's "unpriced_models" names it.
    - Legacy-schema files: emit ONE aggregated warning per run noting how many files
      used the fallback pricing-table path.
    - Output directories are created automatically (mkdir -p semantics).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from datetime import datetime, UTC
from typing import Any, NamedTuple

# The pgai_agent_kanban package sits one level up from pm-agent/ in the same
# tree (the pm_status.py idiom), dev tree and live install alike; the task
# readers there (task_tokens) walk the live and archived task folders and
# read every markdown field, and env resolves the kanban root.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from pgai_agent_kanban.env import no_root_line, resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib import provider_usage, token_pricing  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.provider_usage import SCRIPT_PROVIDER  # noqa: E402
from pgai_agent_kanban.lib.token_capture import UNPRICED_KEY  # noqa: E402
from pgai_agent_kanban.metrics.codegraph_queries import rollup_query_counts  # noqa: E402
from pgai_agent_kanban.metrics.saved_task_figures import (  # noqa: E402
    FIGURES_KEY,
    carried_day_figures,
    carried_rc_entries,
    merge_query_counts,
)
from pgai_agent_kanban.metrics.task_tokens import (  # noqa: E402
    README_MD,
    all_days,
    all_rc_versions,
    is_captured,
    is_new_schema,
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
# Constants
# ---------------------------------------------------------------------------
# The pricing table ships beside this module: <tree>/scripts/lib/ next to
# <tree>/pm-agent/. In the live install <tree> is the kanban root; in a
# source checkout it is the repository's team/ directory. The layout rule is
# pgai_agent_kanban.lib.token_pricing's, shared with the cost report; a
# project's own repository is never consulted.
PRICING_REL_PATH = token_pricing.PRICING_REL_PATH
_OWN_TREE_ROOT = pathlib.Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Helpers: pricing
# ---------------------------------------------------------------------------

# Emit one warning per run (not per task) when pricing data is absent/unknown.
_PRICING_WARNED = False

# Track which model IDs have already triggered a "not found" warning (one per run).
_MODEL_WARNED: set[str] = set()


def _emit_legacy_fallback_warning(count: int) -> None:
    """
    Emit, once per run, the warning that some token files were priced from the table.
    count -- number of token files met during this run that carry no cost of
    their own (no total_cost_usd / model_usage fields): every Codex record, and
    older Claude records. Emits only when count > 0.
    """
    if count > 0:
        print(
            f"WARNING: {count} token file(s) carry no cost of their own "
            "(no total_cost_usd / model_usage fields); their cost was computed from the "
            "token_pricing.json price table. This is normal for Codex records and older Claude records.",
            file=sys.stderr,
        )


def pricing_table_path(install_root: pathlib.Path | None = None) -> pathlib.Path:
    """Return the path of the kanban's token_pricing.json.

    install_root -- the tree that holds pm-agent/ and scripts/lib/; defaults
    to the tree this module itself ships in (the kanban root of a live
    install, the repository's team/ directory in a source checkout). The
    table belongs to the kanban, so no project's dev tree is ever a candidate.
    """
    return token_pricing.pricing_table_path(_OWN_TREE_ROOT if install_root is None else install_root)


def load_pricing(install_root: pathlib.Path | None = None) -> dict[str, Any]:
    """
    Load the kanban's token_pricing.json from pricing_table_path(install_root).

    Returns an empty dict if the file is absent or malformed (caller handles
    gracefully); either case emits one stderr warning per run naming the
    kanban-side path that was read.
    """
    global _PRICING_WARNED

    path = pricing_table_path(install_root)
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            if not _PRICING_WARNED:
                print(
                    f"WARNING: token_pricing.json is malformed ({path}): {exc}; " "cost_usd will be 0 for all tasks.",
                    file=sys.stderr,
                )
                _PRICING_WARNED = True
            return {}

    if not _PRICING_WARNED:
        print(
            "WARNING: token_pricing.json not found; " "cost_usd will be 0 for all tasks. " f"Expected at: {path}",
            file=sys.stderr,
        )
        _PRICING_WARNED = True
    return {}


class CategoryCosts(NamedTuple):
    """Per-category cost breakdown for a single token record."""

    input_cost_usd: float
    cache_creation_cost_usd: float
    cache_read_cost_usd: float
    output_cost_usd: float

    @property
    def total_cost_usd(self) -> float:
        """Return the sum of the input, cache-creation, cache-read and output costs, in USD."""
        return self.input_cost_usd + self.cache_creation_cost_usd + self.cache_read_cost_usd + self.output_cost_usd


_ZERO_COSTS = CategoryCosts(0.0, 0.0, 0.0, 0.0)


def model_rates_for(pricing: dict[str, Any], tok: dict[str, Any]) -> dict[str, Any] | None:
    """Return the pricing table's rates for a legacy-schema record's model, or None when it lists none.

    The record's own provider block is tried first, then every other
    provider's, so a model recorded under the wrong provider is still priced.
    """
    provider = tok.get("provider", "claude")
    model = tok.get("model", "")
    providers_block = pricing.get("providers", {}) if isinstance(pricing, dict) else {}
    rates = providers_block.get(provider, {}).get("models", {}).get(model)
    if rates is None and model:
        for block in providers_block.values():
            if not isinstance(block, dict):
                continue
            rates = block.get("models", {}).get(model)
            if rates is not None:
                break
    return rates if isinstance(rates, dict) else None


def _entry_table_cost(rates: dict[str, Any], entry: dict[str, Any]) -> float:
    """The cost of one ``model_usage`` entry's four token counts at *rates*.

    The entry's ``input_tokens`` is already the input not served from cache
    (a converted flat record's entry is written that way), so it is priced
    at the input rate in full; an absent or null count is 0.
    """

    def count(key: str) -> int:
        return int(entry.get(key, 0) or 0)

    return (
        count("input_tokens") * float(rates.get("input_per_1m", 0))
        + count("output_tokens") * float(rates.get("output_per_1m", 0))
        + count("cache_creation_input_tokens") * float(rates.get("cache_creation_per_1m", 0))
        + count("cache_read_input_tokens") * float(rates.get("cache_read_per_1m", 0))
    ) / 1_000_000


def price_marked_entries(pricing: dict[str, Any], tok: dict[str, Any]) -> tuple[dict[str, float], set[str]]:
    """Price a new-schema record's ``model_usage`` entries marked ``"unpriced": true``.

    The mark (``token_capture.UNPRICED_KEY``) says the table listed no row
    for the entry's model when its counts were written, so its ``cost_usd``
    of 0.0 is no reported cost. Returns ``(repriced, unpriced)``: each marked
    model *pricing* now lists, mapped to its entry's whole token counts priced
    from the table (the cost that replaces the entry's ``cost_usd``), and
    the marked models *pricing* still lists no rates for, which the roll-up
    names in ``unpriced_models``. A record built with no table at all
    reprices and names nothing; an entry without the mark is never read.
    """
    repriced: dict[str, float] = {}
    unpriced: set[str] = set()
    model_usage = tok.get("model_usage")
    if not pricing or not isinstance(model_usage, dict):
        return repriced, unpriced
    provider = str(tok.get("provider") or "claude")
    for model_name, entry in model_usage.items():
        if not isinstance(entry, dict) or entry.get(UNPRICED_KEY) is not True:
            continue
        rates = model_rates_for(pricing, {"provider": provider, "model": model_name})
        if rates is None:
            unpriced.add(str(model_name) or "unknown")
        else:
            repriced[model_name] = _entry_table_cost(rates, entry)
    return repriced, unpriced


def _repriced_delta(tok: dict[str, Any], repriced: dict[str, float]) -> float:
    """What *repriced* adds to a record's cost: each new cost less the entry's recorded ``cost_usd``."""
    model_usage = tok.get("model_usage") or {}
    return sum(cost - float(model_usage[name].get("cost_usd", 0.0) or 0.0) for name, cost in repriced.items())


def _add_unpriced_models(payload: dict[str, Any], unpriced: set[str]) -> None:
    """Set *payload*'s "unpriced_models" list (sorted); absent when every table-priced model had rates."""
    if unpriced:
        payload["unpriced_models"] = sorted(unpriced)


def compute_cost(pricing: dict[str, Any], tok: dict[str, Any]) -> CategoryCosts:
    """
    Compute per-category cost_usd for a legacy-schema tokens.json record given
    the pricing table.

    Returns CategoryCosts(0, 0, 0, 0) if pricing is absent.
    Returns CategoryCosts(0, 0, 0, 0) and emits a ONE-TIME stderr warning if
    the model is not found in the pricing table.

    Each category is computed using its own per-1M rate:
      fresh input               * input_per_1m
      cache_creation_input_tokens * cache_creation_per_1m
      cache_read_input_tokens   * cache_read_per_1m
      output_tokens             * output_per_1m

    Fresh input is input_tokens for a claude record and input_tokens less
    cache_read_input_tokens, never below 0, for a codex record, whose
    input_tokens includes its cache reads (provider_usage.record_fresh_input_tokens).

    This function is only called for legacy-schema records; new-schema records
    use the authoritative total_cost_usd field and model_usage.cost_usd instead.
    """
    if not pricing:
        return _ZERO_COSTS

    provider = tok.get("provider", "claude")
    model = tok.get("model", "")

    model_rates = model_rates_for(pricing, tok)
    if model_rates is None:
        # Emit a one-time warning per unknown model ID so the operator knows
        # the pricing table needs updating — silently returning 0 hides the gap.
        model_key = f"{provider}/{model}" if model else f"{provider}/<empty>"
        if model_key not in _MODEL_WARNED:
            print(
                f"WARNING: model '{model}' (provider='{provider}') not found in "
                "token_pricing.json; cost_usd=0 for this task. "
                "Update token_pricing.json to add this model's rates.",
                file=sys.stderr,
            )
            _MODEL_WARNED.add(model_key)
        return _ZERO_COSTS

    output_tok = int(tok.get("output_tokens", 0) or 0)
    cache_create = int(tok.get("cache_creation_input_tokens", 0) or 0)
    cache_read = int(tok.get("cache_read_input_tokens", 0) or 0)

    fresh_input = provider_usage.record_fresh_input_tokens(tok)
    input_cost = fresh_input * float(model_rates.get("input_per_1m", 0)) / 1_000_000
    cache_create_cost = cache_create * float(model_rates.get("cache_creation_per_1m", 0)) / 1_000_000
    cache_read_cost = cache_read * float(model_rates.get("cache_read_per_1m", 0)) / 1_000_000
    output_cost = output_tok * float(model_rates.get("output_per_1m", 0)) / 1_000_000

    return CategoryCosts(
        input_cost_usd=round(input_cost, 6),
        cache_creation_cost_usd=round(cache_create_cost, 6),
        cache_read_cost_usd=round(cache_read_cost, 6),
        output_cost_usd=round(output_cost, 6),
    )


def model_usage_token_counts(tok: dict[str, Any]) -> tuple[int, int, int, int]:
    """Return a new-schema record's (input, output, cache_creation, cache_read) token counts.

    Each count is the sum of that count across the record's ``model_usage``
    entries; an entry that is not an object, or a count that is absent or
    null, contributes 0.
    """
    model_usage = tok.get("model_usage")
    if not isinstance(model_usage, dict):
        return (0, 0, 0, 0)
    entries = [entry for entry in model_usage.values() if isinstance(entry, dict)]
    return (
        sum(int(entry.get("input_tokens", 0) or 0) for entry in entries),
        sum(int(entry.get("output_tokens", 0) or 0) for entry in entries),
        sum(int(entry.get("cache_creation_input_tokens", 0) or 0) for entry in entries),
        sum(int(entry.get("cache_read_input_tokens", 0) or 0) for entry in entries),
    )


# ---------------------------------------------------------------------------
# Per-RC roll-up
# ---------------------------------------------------------------------------


#: The scratch-file prefix of a roll-up write, naming this writer when a killed run leaves one.
_ROLLUP_SCRATCH_PREFIX = ".aggregate_tokens_tmp_"


def _write_rollup(out_path: pathlib.Path, payload: dict[str, Any]) -> None:
    """Write a roll-up's JSON to *out_path* through the shared atomic writer.

    A scratch file in the same folder is renamed over the target, so a
    reader -- another rebuild reading the saved figures it carries -- sees
    the previous roll-up or the new one, never a partial file; a failed
    write leaves the previous roll-up whole and no scratch file behind. The
    bytes are ``json.dumps(payload, indent=2)`` and a newline, and an
    existing roll-up keeps its permission bits.
    """
    atomic_write(out_path, json.dumps(payload, indent=2) + "\n", prefix=_ROLLUP_SCRATCH_PREFIX, preserve_mode=True)


def _existing_shipped_at(path: pathlib.Path) -> str:
    """The ``shipped_at`` of the RC roll-up already at *path*; ``""`` when there is none to keep.

    A rebuild keeps the time the roll-up was first written, so refreshing it
    after a straggler's tokens.json lands never moves that time.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    value = data.get("shipped_at") if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


def build_rc_rollup(
    project: str,
    rc_version: str,
    records: list[dict[str, Any]],
    pricing: dict[str, Any],
    usage_rc_dir: pathlib.Path,
) -> pathlib.Path:
    """
    Build and write the per-RC roll-up JSON file.

    Writes to: usage_rc_dir/<rc_version>-tokens.json
    Returns the path written. "shipped_at" is the time the roll-up was first
    written: a rebuild keeps the existing file's value.

    Output schema:
      See module docstring "OUTPUT SCHEMA" section for the full field list.
      Per-category cost fields (input_cost_usd, cache_creation_cost_usd,
      cache_read_cost_usd, output_cost_usd) are present in both task entries
      and the totals block.

    Schema handling:
      New-schema files: cost_usd comes from total_cost_usd (authoritative).
        Token counts are summed across the file's model_usage entries.
        Per-category costs are not available from the new schema; they are
        reported as 0.0 individually while cost_usd reflects the true total.
      Legacy-schema files: cost_usd computed from pricing table using per-
        category token counts; per-category costs are populated normally.
    """
    rc_version = normalise_version(rc_version)

    matching = [r for r in records if normalise_version(r.get("rc_version") or "") == rc_version]

    tasks_array: list[dict[str, Any]] = []
    total_input = 0
    total_output = 0
    total_cache_create = 0
    total_cache_read = 0
    total_input_cost = 0.0
    total_cache_create_cost = 0.0
    total_cache_read_cost = 0.0
    total_output_cost = 0.0
    total_invocations = 0
    total_cost_accumulator = 0.0
    total_uncaptured = 0
    unpriced: set[str] = set()

    for r in matching:
        tok = r["tokens"]
        invocations = int(tok.get("invocations", 1) or 1)
        new_schema = r["new_schema"]

        # Uncaptured records are counted but excluded from token/cost totals —
        # their zeroed counts would silently under-report the gap. The flag is
        # task_tokens.is_captured's: an old-shape captured:false file, or a
        # dispatch-shape file none of whose calls captured usage. A dispatch-shape
        # file whose latest call alone failed is counted from its top-level
        # totals below; its dispatches entries are never added on top.
        if not r.get("captured", True):
            total_uncaptured += 1
            tasks_array.append(
                {
                    "task_id": r["task_id"],
                    "agent": r["agent"],
                    "model": "unknown",
                    "input": 0,
                    "output": 0,
                    "cache_creation_tokens": 0,
                    "cache_read_tokens": 0,
                    "cost_usd": 0.0,
                    "input_cost_usd": 0.0,
                    "cache_creation_cost_usd": 0.0,
                    "cache_read_cost_usd": 0.0,
                    "output_cost_usd": 0.0,
                    "invocations": invocations,
                    "captured": False,
                    "reason": tok.get("reason", "no usage emitted"),
                }
            )
            continue

        if new_schema:
            # New schema: authoritative cost from total_cost_usd; the token
            # counts are the sums across the file's model_usage entries.
            # An entry marked unpriced is priced from the table when it lists the
            # model now, else the model is named in unpriced_models.
            repriced, task_unpriced = price_marked_entries(pricing, tok)
            file_cost = float(tok.get("total_cost_usd", 0.0)) + _repriced_delta(tok, repriced)
            input_tok, output_tok, cache_create, cache_read = model_usage_token_counts(tok)
            input_cost_usd = 0.0
            cache_creation_cost_usd = 0.0
            cache_read_cost_usd = 0.0
            output_cost_usd = 0.0
            # Derive a representative model name from model_usage keys; a
            # scripted run's record (no model call) counts under "script".
            model_usage_block: dict[str, Any] = tok.get("model_usage", {})
            model = next(iter(model_usage_block), "unknown") if model_usage_block else _usage_free_model(tok)
        else:
            # Legacy schema: compute cost from pricing table. The input count is
            # the uncached part, the count compute_cost prices at the input rate.
            input_tok = provider_usage.record_fresh_input_tokens(tok)
            output_tok = int(tok.get("output_tokens", 0) or 0)
            cache_create = int(tok.get("cache_creation_input_tokens", 0) or 0)
            cache_read = int(tok.get("cache_read_input_tokens", 0) or 0)
            costs = compute_cost(pricing, tok)
            file_cost = costs.total_cost_usd
            input_cost_usd = costs.input_cost_usd
            cache_creation_cost_usd = costs.cache_creation_cost_usd
            cache_read_cost_usd = costs.cache_read_cost_usd
            output_cost_usd = costs.output_cost_usd
            model = str(tok.get("model", "unknown"))
            task_unpriced = {model or "unknown"} if pricing and model_rates_for(pricing, tok) is None else set()

            total_input_cost += input_cost_usd
            total_cache_create_cost += cache_creation_cost_usd
            total_cache_read_cost += cache_read_cost_usd
            total_output_cost += output_cost_usd

        total_input += input_tok
        total_output += output_tok
        total_cache_create += cache_create
        total_cache_read += cache_read
        total_cost_accumulator += file_cost
        total_invocations += invocations
        unpriced |= task_unpriced

        task_entry: dict[str, Any] = {
            "task_id": r["task_id"],
            "agent": r["agent"],
            "model": model,
            "input": input_tok,
            "output": output_tok,
            "cache_creation_tokens": cache_create,
            "cache_read_tokens": cache_read,
            "cost_usd": round(file_cost, 6),
            "input_cost_usd": 0.0 if new_schema else round(input_cost_usd, 6),
            "cache_creation_cost_usd": 0.0 if new_schema else round(cache_creation_cost_usd, 6),
            "cache_read_cost_usd": 0.0 if new_schema else round(cache_read_cost_usd, 6),
            "output_cost_usd": 0.0 if new_schema else round(output_cost_usd, 6),
            "invocations": invocations,
        }
        # The task's own unpriced models ride on its entry, so a rebuild that
        # carries it after its folder is purged keeps naming them.
        _add_unpriced_models(task_entry, task_unpriced)
        tasks_array.append(task_entry)

    out_path = usage_rc_dir / f"{rc_version}-tokens.json"
    shipped_at = _existing_shipped_at(out_path) or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Each live task's code-graph query counts ride on its entry, so a later
    # rebuild can carry them with the rest of its figures.
    for entry, r in zip(tasks_array, matching):
        queries = rollup_query_counts([r["task_dir"]]) if r.get("task_dir") is not None else None
        if queries is not None:
            entry["codegraph_queries"] = queries

    # The saved entries of tasks the existing roll-up counted whose
    # tokens.json is gone from the project (a purged folder) are carried as
    # saved: a rebuild never drops their cost.
    carried, carried_unpriced = carried_rc_entries(out_path, (str(r["task_id"]) for r in records))
    for entry in carried:
        tasks_array.append(entry)
        if entry.get("captured", True) is False:
            total_uncaptured += 1
            continue
        total_input += int(entry.get("input", 0) or 0)
        total_output += int(entry.get("output", 0) or 0)
        total_cache_create += int(entry.get("cache_creation_tokens", 0) or 0)
        total_cache_read += int(entry.get("cache_read_tokens", 0) or 0)
        total_cost_accumulator += float(entry.get("cost_usd", 0.0) or 0.0)
        total_input_cost += float(entry.get("input_cost_usd", 0.0) or 0.0)
        total_cache_create_cost += float(entry.get("cache_creation_cost_usd", 0.0) or 0.0)
        total_cache_read_cost += float(entry.get("cache_read_cost_usd", 0.0) or 0.0)
        total_output_cost += float(entry.get("output_cost_usd", 0.0) or 0.0)
        total_invocations += int(entry.get("invocations", 0) or 0)
    unpriced |= carried_unpriced

    payload: dict[str, Any] = {
        "version": rc_version,
        "shipped_at": shipped_at,
        "tasks": tasks_array,
        "totals": {
            "input_tokens": total_input,
            "output_tokens": total_output,
            "cache_creation_tokens": total_cache_create,
            "cache_read_tokens": total_cache_read,
            "cost_usd": round(total_cost_accumulator, 6),
            "input_cost_usd": round(total_input_cost, 6),
            "cache_creation_cost_usd": round(total_cache_create_cost, 6),
            "cache_read_cost_usd": round(total_cache_read_cost, 6),
            "output_cost_usd": round(total_output_cost, 6),
            "invocations": total_invocations,
            "uncaptured_tasks": total_uncaptured,
        },
    }
    queries = merge_query_counts(entry.get("codegraph_queries") for entry in tasks_array)
    if queries is not None:
        payload["codegraph_queries"] = queries
    _add_unpriced_models(payload, unpriced)

    usage_rc_dir.mkdir(parents=True, exist_ok=True)
    _write_rollup(out_path, payload)
    print(f"[aggregate_tokens] RC roll-up written: {out_path}", file=sys.stderr)
    return out_path


# ---------------------------------------------------------------------------
# Per-day roll-up
# ---------------------------------------------------------------------------


def _usage_free_model(tok: dict[str, Any]) -> str:
    """The model a new-schema record with no model_usage entry counts under: "script" for a scripted run."""
    return SCRIPT_PROVIDER if is_scripted(tok) else "unknown"


def _zero_agent_entry() -> dict[str, Any]:
    """Return an empty per-agent/per-model accumulator dict."""
    return {
        "input": 0,
        "output": 0,
        "cache_creation_tokens": 0,
        "cache_read_tokens": 0,
        "cost_usd": 0.0,
        "input_cost_usd": 0.0,
        "cache_creation_cost_usd": 0.0,
        "cache_read_cost_usd": 0.0,
        "output_cost_usd": 0.0,
        "invocations": 0,
    }


_COST_FIELDS = ("cost_usd", "input_cost_usd", "cache_creation_cost_usd", "cache_read_cost_usd", "output_cost_usd")
_COUNT_FIELDS = ("input", "output", "cache_creation_tokens", "cache_read_tokens", "invocations")


def _day_contribution(r: dict[str, Any], pricing: dict[str, Any]) -> dict[str, Any]:
    """One task record's contribution to its day roll-up (the ``task_figures`` entry shape).

    Its figures under the agent-entry keys, its ``by_model`` entries, the
    agent, release and captured flag, and -- when they apply -- the models
    the pricing table lacks and the task's code-graph query counts. An
    uncaptured record contributes no figures (see build_day_rollup).
    """
    tok = r["tokens"]
    invocations = int(tok.get("invocations", 1) or 1)
    figures = _zero_agent_entry()
    by_model: dict[str, dict[str, Any]] = {}
    unpriced: list[str] = []
    captured = bool(r.get("captured", True))
    if captured and r["new_schema"]:
        # Authoritative cost from total_cost_usd; per-model from model_usage.
        mu_block: dict[str, Any] = tok.get("model_usage", {})
        if not mu_block and is_scripted(tok):
            # A scripted run's record: its invocation counts under "script", at no cost.
            mu_block = {SCRIPT_PROVIDER: {}}
        repriced, marked_unpriced = price_marked_entries(pricing, tok)
        unpriced.extend(sorted(marked_unpriced))
        input_tok, output_tok, cache_create, cache_read = model_usage_token_counts(tok)
        figures.update(
            input=input_tok,
            output=output_tok,
            cache_creation_tokens=cache_create,
            cache_read_tokens=cache_read,
            cost_usd=float(tok.get("total_cost_usd", 0.0)) + _repriced_delta(tok, repriced),
            invocations=invocations,
        )
        for model_name, mu in mu_block.items():
            if not isinstance(mu, dict):
                continue
            entry = by_model.setdefault(model_name, _zero_agent_entry())
            entry["input"] += int(mu.get("input_tokens", 0) or 0)
            entry["output"] += int(mu.get("output_tokens", 0) or 0)
            entry["cache_creation_tokens"] += int(mu.get("cache_creation_input_tokens", 0) or 0)
            entry["cache_read_tokens"] += int(mu.get("cache_read_input_tokens", 0) or 0)
            entry["cost_usd"] += repriced.get(model_name, float(mu.get("cost_usd", 0.0)))
            entry["invocations"] += invocations
    elif captured:
        # The input count is the uncached part, the count compute_cost prices at the input rate.
        costs = compute_cost(pricing, tok)
        model = str(tok.get("model", "unknown"))
        if pricing and model_rates_for(pricing, tok) is None:
            unpriced.append(model or "unknown")
        figures.update(
            input=provider_usage.record_fresh_input_tokens(tok),
            output=int(tok.get("output_tokens", 0) or 0),
            cache_creation_tokens=int(tok.get("cache_creation_input_tokens", 0) or 0),
            cache_read_tokens=int(tok.get("cache_read_input_tokens", 0) or 0),
            cost_usd=costs.total_cost_usd,
            input_cost_usd=costs.input_cost_usd,
            cache_creation_cost_usd=costs.cache_creation_cost_usd,
            cache_read_cost_usd=costs.cache_read_cost_usd,
            output_cost_usd=costs.output_cost_usd,
            invocations=invocations,
        )
        by_model[model] = dict(figures)
    contribution: dict[str, Any] = {
        "agent": r["agent"],
        "rc_version": normalise_version(r["rc_version"]) if r.get("rc_version") else "",
        "captured": captured,
        **figures,
        "by_model": by_model,
    }
    if unpriced:
        contribution["unpriced_models"] = unpriced
    queries = rollup_query_counts([r["task_dir"]]) if r.get("task_dir") is not None else None
    if queries is not None:
        contribution["codegraph_queries"] = queries
    return contribution


def _rounded_contribution(contribution: dict[str, Any]) -> dict[str, Any]:
    """*contribution* as written to the roll-up: each cost rounded to 6 places."""
    out = dict(contribution)
    for field in _COST_FIELDS:
        out[field] = round(float(out.get(field, 0.0) or 0.0), 6)
    out["by_model"] = {
        name: {**entry, **{f: round(float(entry.get(f, 0.0) or 0.0), 6) for f in _COST_FIELDS}}
        for name, entry in (contribution.get("by_model") or {}).items()
        if isinstance(entry, dict)
    }
    return out


class _DayTotals:
    """The day roll-up's sums, built one task contribution at a time.

    Totals sum each figure and are rounded once when written; every
    by_agent and by_model cost is rounded as it is added, as the roll-up
    has always been built.
    """

    def __init__(self) -> None:
        self.input = self.output = self.cache_create = self.cache_read = self.invocations = 0
        self.cost = self.input_cost = self.cache_create_cost = self.cache_read_cost = self.output_cost = 0.0
        self.uncaptured = 0
        self.by_agent: dict[str, dict[str, Any]] = {}
        self.by_model: dict[str, dict[str, Any]] = {}
        self.rcs_seen: set[str] = set()
        self.unpriced: set[str] = set()

    @staticmethod
    def _add_entry(table: dict[str, dict[str, Any]], name: str, figures: dict[str, Any]) -> None:
        entry = table.setdefault(name, _zero_agent_entry())
        for field in _COUNT_FIELDS:
            entry[field] += int(figures.get(field, 0) or 0)
        for field in _COST_FIELDS:
            entry[field] = round(entry[field] + float(figures.get(field, 0.0) or 0.0), 6)

    def add(self, contribution: dict[str, Any]) -> None:
        """Add one task's contribution (fresh, or carried from the saved roll-up)."""
        if contribution.get("rc_version"):
            self.rcs_seen.add(str(contribution["rc_version"]))
        if not contribution.get("captured", True):
            self.uncaptured += 1
            return
        self.input += int(contribution.get("input", 0) or 0)
        self.output += int(contribution.get("output", 0) or 0)
        self.cache_create += int(contribution.get("cache_creation_tokens", 0) or 0)
        self.cache_read += int(contribution.get("cache_read_tokens", 0) or 0)
        self.invocations += int(contribution.get("invocations", 0) or 0)
        self.cost += float(contribution.get("cost_usd", 0.0) or 0.0)
        self.input_cost += float(contribution.get("input_cost_usd", 0.0) or 0.0)
        self.cache_create_cost += float(contribution.get("cache_creation_cost_usd", 0.0) or 0.0)
        self.cache_read_cost += float(contribution.get("cache_read_cost_usd", 0.0) or 0.0)
        self.output_cost += float(contribution.get("output_cost_usd", 0.0) or 0.0)
        self._add_entry(self.by_agent, str(contribution.get("agent", "unknown")), contribution)
        for name, entry in (contribution.get("by_model") or {}).items():
            if isinstance(entry, dict):
                self._add_entry(self.by_model, name, entry)
        self.unpriced.update(str(m) for m in contribution.get("unpriced_models") or [])


def build_day_rollup(
    project: str,
    day: str,
    records: list[dict[str, Any]],
    pricing: dict[str, Any],
    usage_daily_dir: pathlib.Path,
) -> pathlib.Path:
    """
    Build and write the per-day roll-up JSON file.

    A task is included if its tokens.json 'timestamp' field (UTC ISO-8601)
    falls within the named UTC day. "task_ids" names every included task,
    captured or not, so a later report can tell when a task has moved to
    another day (pgai_agent_kanban.metrics.rollup_freshness).

    Writes to: usage_daily_dir/<day>.json
    Returns the path written.

    Output schema:
      See module docstring "OUTPUT SCHEMA" section for the full field list.
      Per-category cost fields are present in totals, by_agent entries, and
      by_model entries.  Cache token counts are tracked in by_agent and by_model.

    Schema handling:
      New-schema files: total cost comes from total_cost_usd (authoritative).
        Per-model cost comes from model_usage[<model>].cost_usd.
        Per-agent cost = sum of total_cost_usd for that agent.
        Token counts in totals and by_agent are the sums across each file's
        model_usage entries, as by_model counts them per model.
      Legacy-schema files: cost computed from pricing table; a single
        aggregated fallback warning is emitted once per run by main().
    """
    try:
        day_obj = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        print(f"ERROR: invalid day format '{day}' (expected YYYY-MM-DD)", file=sys.stderr)
        sys.exit(1)

    matching = [r for r in records if ts_in_day(record_timestamp(r), day_obj)]
    out_path = usage_daily_dir / f"{day}.json"

    # Each task's own contribution to the day, then the saved contributions
    # of the tasks the existing roll-up counted whose tokens.json is gone
    # from the project (a purged folder): a rebuild never drops their cost.
    figures: dict[str, dict[str, Any]] = {str(r["task_id"]): _day_contribution(r, pricing) for r in matching}
    figures.update(carried_day_figures(out_path, (str(r["task_id"]) for r in records)))

    acc = _DayTotals()
    for task_id in sorted(figures):
        acc.add(figures[task_id])

    payload: dict[str, Any] = {
        "date": day,
        "project": project,
        "rcs_shipped": sorted(acc.rcs_seen),
        "task_ids": sorted(figures),
        "totals": {
            "input_tokens": acc.input,
            "output_tokens": acc.output,
            "cache_creation_tokens": acc.cache_create,
            "cache_read_tokens": acc.cache_read,
            "cost_usd": round(acc.cost, 6),
            "input_cost_usd": round(acc.input_cost, 6),
            "cache_creation_cost_usd": round(acc.cache_create_cost, 6),
            "cache_read_cost_usd": round(acc.cache_read_cost, 6),
            "output_cost_usd": round(acc.output_cost, 6),
            "invocations": acc.invocations,
            "uncaptured_tasks": acc.uncaptured,
        },
        "by_agent": acc.by_agent,
        "by_model": acc.by_model,
        FIGURES_KEY: {task_id: _rounded_contribution(figures[task_id]) for task_id in sorted(figures)},
    }
    queries = merge_query_counts(figures[task_id].get("codegraph_queries") for task_id in sorted(figures))
    if queries is not None:
        payload["codegraph_queries"] = queries
    _add_unpriced_models(payload, acc.unpriced)

    usage_daily_dir.mkdir(parents=True, exist_ok=True)
    _write_rollup(out_path, payload)
    print(f"[aggregate_tokens] Daily roll-up written: {out_path}", file=sys.stderr)
    return out_path


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main() -> None:
    """Run the token aggregator CLI: build per-RC and per-day token roll-ups.

    ``--project NAME`` with at least one of ``--rc VERSION``, ``--day DATE`` or
    ``--all`` (``--kanban-root`` overrides the root). Exit codes: 0 success,
    warnings possibly on stderr; 1 the project directory is missing, or
    ``--day`` is not YYYY-MM-DD; 2 usage error (argparse, including none of
    --rc/--day/--all, or no kanban root named -- one line naming
    ``--kanban-root``).
    """
    parser = argparse.ArgumentParser(
        description=("Aggregate per-task token usage into per-RC and per-day roll-ups."),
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
        help="Produce a per-RC roll-up for the named version (e.g. v0.23.22).",
    )
    parser.add_argument(
        "--day",
        metavar="YYYY-MM-DD",
        action="append",
        help="Produce a per-day roll-up for the named UTC day; repeat it for more days.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="all_rollups",
        help="Rebuild ALL per-RC and per-day roll-ups for the project.",
    )
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="Override PGAI_AGENT_KANBAN_ROOT_PATH.",
    )

    args = parser.parse_args()

    if not args.rc and not args.day and not args.all_rollups:
        parser.error("at least one of --rc, --day, or --all is required")

    try:
        kanban_root = resolve_kanban_root(args.kanban_root)
    except RuntimeError:
        # BLOCK-WORTHY (docs/blocking-site-census.md): with no root named there
        # is no task data to read and nowhere to write a rollup; a usage error,
        # one line naming --kanban-root, exit 2.
        # CENSUS-ANCHOR: aggregate-tokens-no-root-01
        parser.exit(2, no_root_line(parser.prog))
    project = args.project

    project_dir = kanban_root / "projects" / project
    if not project_dir.is_dir():
        print(f"ERROR: project directory not found: {project_dir}", file=sys.stderr)
        sys.exit(1)

    tasks_dir = project_dir / "tasks"
    usage_rc_dir = project_dir / "usage" / "rc"
    usage_daily_dir = project_dir / "usage" / "daily"

    # Load pricing (graceful: returns {} if absent or malformed)
    pricing = load_pricing()

    # Scan all tasks for token data
    records = scan_tasks(tasks_dir)
    print(
        f"[aggregate_tokens] Found {len(records)} task(s) with tokens.json under {tasks_dir}",
        file=sys.stderr,
    )

    # Count legacy-schema files once (schema tag set by scan_tasks); emit one
    # aggregated fallback warning per run rather than per file or per rollup.
    legacy_count = sum(1 for r in records if not r["new_schema"])

    if args.all_rollups:
        versions = all_rc_versions(records)
        days = all_days(records)
        print(
            f"[aggregate_tokens] --all: building {len(versions)} RC roll-up(s)" f" and {len(days)} daily roll-up(s).",
            file=sys.stderr,
        )
        for ver in versions:
            build_rc_rollup(project, ver, records, pricing, usage_rc_dir)
        for day in days:
            build_day_rollup(project, day, records, pricing, usage_daily_dir)
    else:
        if args.rc:
            build_rc_rollup(project, args.rc, records, pricing, usage_rc_dir)
        for day in args.day or []:
            build_day_rollup(project, day, records, pricing, usage_daily_dir)

    # Emit the aggregated legacy-fallback warning once, after all rollups complete.
    _emit_legacy_fallback_warning(legacy_count)

    sys.exit(0)


if __name__ == "__main__":
    main()
