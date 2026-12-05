#!/usr/bin/env bash
# team/scripts/project-summary.sh
# Comprehensive historical audit report for a named project.
#
# Thin bash wrapper around team/pgai_agent_kanban/reports/project_summary.py.
# The wrapper itself answers -h/--help with this header (no kanban root
# needed) and parses --kanban-root; it resolves the kanban root, activates the
# venv when present, and passes every other argument to the Python module,
# which does the remaining argument parsing, data loading, and rendering.
#
# Usage:
#   project-summary.sh [options]
#
# Options:
#   --project <name>      Project to report on (required when multiple projects
#                         are registered; auto-detected when only one exists).
#   --project all         Report on every registered project plus aggregate totals.
#   --days N              Limit "recent" sections to the last N days.
#   --brief               Counts only — no per-item summaries.
#   --all                 Show all items in every section (override truncation).
#   --llm                 Use LLM mode for summaries. Requires ANTHROPIC_API_KEY.
#   --format text|md|json Output format (default: text).
#   --output FILE         Write to FILE instead of stdout.
#   --kanban-root <path>  Override PGAI_AGENT_KANBAN_ROOT_PATH.
#   -h, --help            Show this help and exit.
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH         Kanban root (when unset, read from this install's shell-env).
#   ANTHROPIC_API_KEY                   Required when --llm is used.
#
# Exit codes:
#   0  Success.
#   1  Usage error or unrecoverable configuration failure.

set -euo pipefail

# -h/--help prints this header and exits 0 before anything needs a kanban
# root, so the usage is readable with PGAI_AGENT_KANBAN_ROOT_PATH unset.
# shellcheck source=lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/header_help.sh"
header_help_exit_if_requested "$(readlink -f "${BASH_SOURCE[0]}")" "$@"

ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Resolve script location and module path
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
TEAM_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${TEAM_DIR}/.." && pwd)"

# Source shared Python-helper resolver (the install's own copy only).
# The resolver lives in dashboard/lib/ relative to scripts/.
# shellcheck source=dashboard/lib/helper_resolver.sh
source "${SCRIPT_DIR}/dashboard/lib/helper_resolver.sh"

# ---------------------------------------------------------------------------
# Parse --kanban-root early (before delegating to Python)
# ---------------------------------------------------------------------------
KANBAN_ROOT_OVERRIDE=""
PASS_THROUGH_ARGS=()
_i=0
_args=("$@")
while [[ $_i -lt ${#_args[@]} ]]; do
    arg="${_args[$_i]}"
    if [[ "$arg" == "--kanban-root" ]]; then
        _i=$(( _i + 1 ))
        if [[ $_i -ge ${#_args[@]} ]]; then
            echo "ERROR: --kanban-root requires a path argument" >&2
            exit 1
        fi
        KANBAN_ROOT_OVERRIDE="${_args[$_i]}"
    else
        PASS_THROUGH_ARGS+=("$arg")
    fi
    _i=$(( _i + 1 ))
done

# ---------------------------------------------------------------------------
# Export kanban root for the Python module
# ---------------------------------------------------------------------------
_KANBAN_ROOT_RESOLVED="${KANBAN_ROOT_OVERRIDE:-${PGAI_AGENT_KANBAN_ROOT_PATH}}"
export PGAI_AGENT_KANBAN_ROOT_PATH="$_KANBAN_ROOT_RESOLVED"
unset _KANBAN_ROOT_RESOLVED

# ---------------------------------------------------------------------------
# Activate venv when available (mirrors the pattern used by other scripts)
# ---------------------------------------------------------------------------
VENV_ACTIVATE="${PGAI_AGENT_KANBAN_ROOT_PATH}/venv/bin/activate"
if [[ -f "$VENV_ACTIVATE" ]]; then
    # shellcheck source=/dev/null
    source "$VENV_ACTIVATE"
fi

# ---------------------------------------------------------------------------
# Locate the Python module in the install through the shared helper resolver.
# ---------------------------------------------------------------------------
# resolve_dashboard_helper finds $PGAI_AGENT_KANBAN_ROOT_PATH/pgai_agent_kanban/<rel>
# only; a dev tree is never searched. When the module is missing it prints one
# stderr line naming the missing install path, and this script exits 1.
MODULE_PATH="$(resolve_dashboard_helper \
    "$PGAI_AGENT_KANBAN_ROOT_PATH" \
    "reports/project_summary.py")"

if [[ -z "$MODULE_PATH" ]]; then
    exit 1
fi

# ---------------------------------------------------------------------------
# Delegate to Python
# ---------------------------------------------------------------------------
# PYTHONPATH must point at the parent of pgai_agent_kanban/ so the module's
# package imports (task_status) resolve.
PYTHONPATH="$(dirname "$(dirname "$(dirname "$MODULE_PATH")")")${PYTHONPATH:+:${PYTHONPATH}}" \
    exec python3 "$MODULE_PATH" "${PASS_THROUGH_ARGS[@]+"${PASS_THROUGH_ARGS[@]}"}"
