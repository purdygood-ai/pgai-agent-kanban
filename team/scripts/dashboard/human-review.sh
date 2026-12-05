#!/usr/bin/env bash
# human-review.sh
# Window 14 — pending human-approval listing.
#
# Lists every pending HUMAN-APPROVE gate task across ALL registered projects.
# Each row shows:
#   project, target RC, age, show content (what is being approved / where the
#   report lives), plus the two verbatim copy-pasteable commands:
#     Approve:  scripts/close.sh  --project <proj> --key <task-id>
#     Reject:   scripts/wontdo.sh --project <proj> --key <task-id> --note '<reason>'
#   (--note records why the gate was rejected in its status.md ## Close Note)
#
# Empty state (no pending approvals): one line — "no approvals pending."
#
# A task is "pending" when its task ID starts with HUMAN-APPROVE and its
# status.md ## State is WAITING or BACKLOG.
#
# Designed to run under:
#   cadence-loop.sh --interval N -- human-review.sh [--kanban-root <path>]
#
# Usage:
#   human-review.sh [--kanban-root <path>] [-h|--help]
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)
#   NO_COLOR                     — set to suppress ANSI colors
#   TERM=dumb                    — also suppresses ANSI colors

set -euo pipefail
# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh"
# Source shared ANSI color primitive (single home for the color-name ->
# escape-code table -- see team/scripts/lib/script_common.sh).
# shellcheck source=../lib/script_common.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/script_common.sh"

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT="${2:-$KANBAN_ROOT}"
      shift 2
      ;;
    --*)
      shift
      ;;
    *)
      shift
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Color support (honor NO_COLOR and TERM=dumb)
# ---------------------------------------------------------------------------
USE_COLOR=true
if [[ -n "${NO_COLOR:-}" ]] || [[ "${TERM:-}" == "dumb" ]]; then
  USE_COLOR=false
fi

C_RED="$(ansi_code red)"
C_BOLD="$(ansi_code bold)"
C_RESET="$(ansi_code reset)"

# ---------------------------------------------------------------------------
# Resolve script directories
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Source project_paths lib for pp_* helpers
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/../lib/project_paths.sh"

# Source shared Python-helper resolver (the install's own copy only).
# shellcheck source=lib/helper_resolver.sh
source "${SCRIPT_DIR}/lib/helper_resolver.sh"

# Source dev_tree helper (resolve_global_dev_tree)
# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/../lib/dev_tree.sh"

# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
if [[ "$USE_COLOR" == "true" ]]; then
  DIVIDER="$(printf '%.0s\xe2\x94\x80' {1..68})"
  printf '%s%s✋ PENDING APPROVALS%s\n' "$C_RED" "$C_BOLD" "$C_RESET"
else
  DIVIDER="$(printf '%.0s-' {1..68})"
  printf '! PENDING APPROVALS\n'
fi
printf '%s\n' "$DIVIDER"

# ---------------------------------------------------------------------------
# Resolve scan_human_approvals.py via the shared helper resolver, then invoke
# it with the kanban root.  The resolver finds the install's own copy only
# (as attention.sh does for scan_attention.py).
# ---------------------------------------------------------------------------
_COLOR_ARG="--color"
if [[ "$USE_COLOR" != "true" ]]; then
  _COLOR_ARG="--no-color"
fi

_SCAN_APPROVALS_PY="$(resolve_dashboard_helper "$KANBAN_ROOT" "dashboard/scan_human_approvals.py")"

if [[ -n "$_SCAN_APPROVALS_PY" ]]; then
  # PYTHONPATH must point at the parent of pgai_agent_kanban/ so imports resolve.
  _PY_PYTHONPATH="$(dirname "$(dirname "$(dirname "$_SCAN_APPROVALS_PY")")")"
  PYTHONPATH="${_PY_PYTHONPATH}" python3 "$_SCAN_APPROVALS_PY" "$KANBAN_ROOT" "$_COLOR_ARG"
else
  # Fallback: scan_human_approvals.py not found — emit a clear diagnostic.
  printf '  (scan_human_approvals.py not found; run install.sh to install)\n'
fi
unset _SCAN_APPROVALS_PY _COLOR_ARG _PY_PYTHONPATH
