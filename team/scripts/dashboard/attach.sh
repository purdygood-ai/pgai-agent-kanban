#!/usr/bin/env bash
# attach.sh
# Attach to an existing pgai-kanban tmux dashboard session.
#
# Usage:
#   attach.sh [--kanban-root <path>] [--session <name>] [-h|--help]
#
# Flags:
#   --kanban-root     Override the kanban root path (used to read kanban.cfg)
#   --session         Override the tmux session name. Resolved as --session,
#                     then PGAI_DASHBOARD_SESSION_NAME, then kanban.cfg
#                     [dashboard] session_name, then pgai-kanban-dashboard
#   -h, --help        Show this help and exit
#
# Exits non-zero if the session does not exist, or if it exists but its
# dashboard build never finished (no @pgai_build_complete marker): it then
# prints the kill.sh and create.sh commands that rebuild it and does not
# attach. To create a new session use dashboard/create.sh instead.
#
# Run from inside a tmux session ($TMUX set) on the same server, it switches
# that client to the dashboard instead of attaching a nested client.
#
# Refuses (exit 1, error dashboard_attach.session_of_another_install) a
# session create.sh stamped with another install's kanban root; a session
# with no stamp (built by an earlier version) is attached as this install's.

set -euo pipefail
# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh"

# Source project_paths lib for pp_* helpers
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/project_paths.sh
source "${_SCRIPT_DIR}/../lib/project_paths.sh"
# shellcheck source=lib/dev_tree.sh
source "${_SCRIPT_DIR}/../lib/dev_tree.sh"
# The one session-name resolution create, attach, detach and kill share.
# shellcheck source=lib/session_name.sh
source "${_SCRIPT_DIR}/lib/session_name.sh"
# The dual-channel error-contract emitter for the incomplete-session refusal.
# shellcheck source=../lib/error_contract.sh
source "${_SCRIPT_DIR}/../lib/error_contract.sh"
unset _SCRIPT_DIR

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
# The --session value; the session name is resolved after argument parsing
# (dashboard_resolve_session_name, below).
SESSION_FLAG=""

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT="${2:-$KANBAN_ROOT}"
      shift 2
      ;;
    --session)
      SESSION_FLAG="${2:-$SESSION_FLAG}"
      shift 2
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      echo "Usage: $0 [--kanban-root <path>] [--session <name>]" >&2
      exit 1
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Operator user config, then [chain] pm_mode (config_loader.sh).
# ---------------------------------------------------------------------------
# shellcheck source=../lib/config_loader.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

# Session name: --session, then PGAI_DASHBOARD_SESSION_NAME, then kanban.cfg
# [dashboard] session_name, then the default (lib/session_name.sh).
SESSION_NAME="$(dashboard_resolve_session_name "$SESSION_FLAG" "$KANBAN_ROOT")"
unset SESSION_FLAG

# ---------------------------------------------------------------------------
# Verify tmux is available
# ---------------------------------------------------------------------------
if ! command -v tmux &>/dev/null; then
  echo "ERROR: tmux is not installed or not in PATH." >&2
  echo "  On RHEL/Rocky Linux: sudo dnf install -y tmux" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# Attach to the session
# ---------------------------------------------------------------------------
# "=NAME" targets exactly that session; a bare name would prefix-match another.
if ! tmux has-session -t "=$SESSION_NAME" 2>/dev/null; then
  echo "ERROR: tmux session '$SESSION_NAME' does not exist." >&2
  echo "  Create it first with: dashboard/create.sh" >&2
  exit 1
fi

# A session stamped with another install's root (@pgai_kanban_root, which
# create.sh sets) is that install's dashboard; an unstamped session, built
# by an earlier version, is read as this install's (lib/session_name.sh).
if _foreign_root="$(dashboard_session_foreign_root "$SESSION_NAME" "$KANBAN_ROOT")"; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): attaching would hand this
  # install's operator another install's dashboard. The remedy names this
  # install's own session, runnable as printed.
  pgai_emit_error_contract \
    "dashboard_attach.session_of_another_install" \
    "$(dashboard_foreign_session_message "$SESSION_NAME" "$_foreign_root" "$KANBAN_ROOT" "attaching to it")" \
    "$(dashboard_foreign_session_remedy attach.sh "$KANBAN_ROOT" "$SESSION_NAME")"
  # CENSUS-ANCHOR: dashboard-attach-session-of-another-install-01
  exit 1
fi

# create.sh's last build step sets the session's @pgai_build_complete option
# to 1. A session without it is one whose build stopped after new-session --
# a pane-arm timeout, any failure, an interrupt -- or is still running in
# another terminal: missing panes, no activation hook. It is never attached
# to; the run names the rebuild, exactly as create.sh does.
if [[ "$(tmux show-options -qv -t "=${SESSION_NAME}:" @pgai_build_complete 2>/dev/null)" != "1" ]]; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): attaching would hand the
  # operator a session that does not satisfy the dashboard's invariants
  # (every pane built and armed, the activation hook installed), and tearing
  # it down unasked could kill a build still running elsewhere or the state
  # an operator is inspecting. The remedy is the rebuild, runnable as printed.
  _incomplete_create_cmd="$(printf '%q' "${KANBAN_ROOT}/scripts/dashboard/create.sh") --session $(printf '%q' "${SESSION_NAME}")"
  pgai_emit_error_contract \
    "dashboard_attach.session_incomplete" \
    "tmux session '${SESSION_NAME}' exists but its dashboard build never finished (no @pgai_build_complete marker): an earlier create.sh stopped after creating it, or one is still building it, so it may be missing panes and the activation hook. Not attaching." \
    "If no other create.sh is still building it, rebuild it: $(printf '%q' "${KANBAN_ROOT}/scripts/dashboard/kill.sh") --session $(printf '%q' "${SESSION_NAME}") && ${_incomplete_create_cmd}"
  # CENSUS-ANCHOR: dashboard-attach-session-incomplete-01
  exit 1
fi

# Inside another tmux session the client is switched instead of nested.
dashboard_attach_session "$SESSION_NAME"
