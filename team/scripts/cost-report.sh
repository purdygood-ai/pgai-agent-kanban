#!/usr/bin/env bash
# team/scripts/cost-report.sh
# Cost report for a day, week, month, year, date range or RC.
#
# The human-readable output ends with a footer pointing to metrics-report.sh,
# which provides a per-RC JSON rollup, a cumulative CSV, JSONL streaming and
# a live tail of RC close events.
#
# Reads roll-up files produced by pm-agent/aggregate_tokens.py and
# pricing data from the kanban's scripts/lib/token_pricing.json to produce
# human-readable or CSV cost reports.
#
# USAGE:
#   cost-report.sh [--month YYYY-MM] [--day YYYY-MM-DD] [--rc <version>]
#                  [--week [YYYY-Www|current]] [--year [YYYY|current]]
#                  [--since YYYY-MM-DD] [--until YYYY-MM-DD]
#                  [--last N] [--last-N-days N]
#                  [--project <name>] [--csv]
#                  [--kanban-root <path>] [-h|--help]
#
# SCOPE FLAGS (at most one group; default is month-to-date):
#   --month YYYY-MM       Report on a specific calendar month.
#                         Default (no flag): current month-to-date.
#   --day YYYY-MM-DD      Report on a single day.
#   --rc <version>        Report on a single RC (e.g. v0.23.22).
#   --week [YYYY-Www|current]
#                         Report on an ISO week (Monday through Sunday).
#                         "current" or no argument = Monday through today.
#                         Example: --week 2026-W19
#   --year [YYYY|current]
#                         Report on a calendar year. "current" or no argument
#                         = Jan 1 through today. Example: --year 2026.
#   --since YYYY-MM-DD    Report from a specific date through today.
#                         May be combined with --until for an explicit range.
#   --until YYYY-MM-DD    Report from the earliest available day through the
#                         specified date. May be combined with --since.
#   --last N              Report on the N most recent days through today.
#                         --last 1 is today only; --last 7 is today + 6 prior.
#   --last-N-days N       Alias for --last N.
#
# OTHER FLAGS:
#   --project <name>      Project name (required; or set PGAI_PROJECT_NAME env).
#   --csv                 Emit machine-readable CSV rows instead of the
#                         human-readable block. Column order is stable.
#   --kanban-root <path>  Override PGAI_AGENT_KANBAN_ROOT_PATH.
#   -h, --help            Show this help and exit.
#
# AUTO-AGGREGATION:
#   If a roll-up the scope needs is missing, older than the newest task
#   tokens.json it is built from, still counts a task whose record has
#   since moved to another day or release, holds a task's row with a cost
#   and no tokens while that task's tokens.json records tokens, or names in
#   unpriced_models a model the pricing table, changed since the roll-up was
#   written, now lists while a task's tokens.json still has tokens on that
#   model priced from the table, the script invokes aggregate_tokens.py to
#   rebuild it on demand, then produces the report.
#   A roll-up is never rebuilt into less than it holds: a task it counts
#   whose folder has since been purged is carried into the rebuild from the
#   roll-up's own per-task figures. One that counts such a task without
#   holding its figures, or that names no tasks and has none in its scope
#   now, is read as saved, and one "NOTE:" line on stderr names it when its
#   inputs changed since it was written. Days are UTC days, and "today" is
#   the UTC date.
#
# PRICING:
#   Reads the kanban's own pricing table, the one aggregate_tokens.py prices
#   with: <kanban root>/scripts/lib/token_pricing.json, else the copy beside
#   this script's tree (team/scripts/lib/ in a source checkout). A project's
#   dev_tree_path is never read, so every project gets the comparison. With
#   no table the comparison is left out and a warning names the expected path.
#   Subscription comparison block values come from the "subscriptions" key.
#   Dollar amounts are never hardcoded in this script.
#
# AUTHORITATIVE COST SOURCE:
#   The Total cost displayed is sourced directly from the aggregator's cost_usd
#   field, which sums total_cost_usd from each tokens.json (the CLI's
#   authoritative per-invocation cost).  No recomputation from token counts
#   is performed at report time.  When legacy-schema tokens.json files are
#   present (legacy-schema data lacking total_cost_usd), the aggregator falls
#   back to pricing-table computation; a visible WARNING is shown at the top
#   of the report in that case.
#
# CODE-GRAPH QUERIES:
#   When the scope's roll-ups count code-graph verb runs made inside its
#   tasks, the human-readable report adds a "codegraph_queries:" line with
#   their total under "Total invocations:". A scope with no counted run
#   prints no such line. The --csv columns never change.
#
# GRACEFUL DEGRADATION:
#   - If a model in a roll-up lacks a pricing entry, a warning is emitted to
#     stderr and cost_usd for that entry is treated as 0.
#   - If no data is available for the requested scope, prints a clear message
#     and exits 0.
#
# EXIT CODES:
#   0 -- success (warnings may appear on stderr)
#   1 -- usage error or unrecoverable configuration failure

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# The whole report -- argument parsing, project and pricing resolution, the
# scope, the roll-up reads, the human-readable and CSV rendering -- is
# pgai_agent_kanban.lib.metrics.cost_report(), the same function GET /costs
# calls; this script hands it its own arguments unchanged. --help prints
# this file's header (line 2 up to the "set -euo pipefail" line).
#
# For a missing or stale roll-up the report runs the aggregator beside this script
# (../pm-agent/aggregate_tokens.py), else the kanban root's pm-agent/ copy.
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/pp_run_ops.sh
source "${SCRIPT_DIR}/lib/pp_run_ops.sh"

pp_run_ops pgai_agent_kanban.lib.metrics cost_report \
    --script="$0" \
    --aggregator="${SCRIPT_DIR}/../pm-agent/aggregate_tokens.py" \
    --default-kanban-root="${PGAI_AGENT_KANBAN_ROOT_PATH:-}" \
    --default-project="${PGAI_PROJECT_NAME:-}" \
    -- "$@"
