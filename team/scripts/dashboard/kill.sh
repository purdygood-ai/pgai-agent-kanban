#!/usr/bin/env bash
# kill.sh
# Kill (destroy) the pgai-kanban tmux dashboard session.
#
# Idempotent: exits 0 if the session does not exist (nothing to kill).
#
# Removes only this session's own dashboard state -- its armed-pane folder
# and its panes' cadence-loop registry entries -- so another dashboard
# session on the same tmux server keeps working. The shared dashboard state
# folder, <kanban root>/logs/dashboard, is removed once no dashboard session
# of this install remains, and tmux's own prefix+p (previous-window) restored
# once no dashboard session of any install remains.
#
# Refuses (exit 1, error dashboard_kill.session_of_another_install) a session
# create.sh stamped with another install's kanban root, leaving it running; a
# session with no stamp (built by an earlier version) is killed as this
# install's.
#
# Usage:
#   kill.sh [--kanban-root <path>] [--session <name>] [-h|--help]
#
# Flags:
#   --kanban-root     Override the kanban root path (used to read kanban.cfg)
#   --session         Override the tmux session name. Resolved as --session,
#                     then PGAI_DASHBOARD_SESSION_NAME, then kanban.cfg
#                     [dashboard] session_name, then pgai-kanban-dashboard
#   -h, --help        Show this help and exit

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
# The dashboard state folder and its remover (dashboard_state_root,
# dashboard_state_remove). Sourced silently — kill.sh continues normally if
# the lib is unavailable.
# shellcheck source=lib/state_dir.sh
source "${_SCRIPT_DIR}/lib/state_dir.sh" 2>/dev/null || true
# Source the activation-hook lifecycle for dashboard_remove_activation_hook
# (mirrors create.sh's install call — see lib/activation_hook.sh).
# shellcheck source=lib/activation_hook.sh
source "${_SCRIPT_DIR}/lib/activation_hook.sh"
# And the schedule window's layout hooks (lib/schedule_layout.sh).
# shellcheck source=lib/schedule_layout.sh
source "${_SCRIPT_DIR}/lib/schedule_layout.sh"
# The one session-name resolution create, attach, detach and kill share.
# shellcheck source=lib/session_name.sh
source "${_SCRIPT_DIR}/lib/session_name.sh"
# The dual-channel error-contract emitter for the another-install refusal.
# shellcheck source=../lib/error_contract.sh
source "${_SCRIPT_DIR}/../lib/error_contract.sh"
# The cadence loops' registry naming (dashboard_cadence_loop_registry_path),
# so each killed pane's record is removed under the name its loop wrote.
# Sourced silently, like state_dir.sh above.
# shellcheck source=lib/cadence.sh
source "${_SCRIPT_DIR}/lib/cadence.sh" 2>/dev/null || true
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

# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"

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
# Kill the session (idempotent)
# ---------------------------------------------------------------------------
# "=NAME" targets exactly that session; a bare name would prefix-match another.
if ! tmux has-session -t "=$SESSION_NAME" 2>/dev/null; then
  echo "Session '$SESSION_NAME' does not exist — nothing to kill."
  exit 0
fi

# A session stamped with another install's root (@pgai_kanban_root, which
# create.sh sets) is that install's dashboard; an unstamped session, built
# by an earlier version, is read as this install's (lib/session_name.sh).
if _foreign_root="$(dashboard_session_foreign_root "$SESSION_NAME" "$KANBAN_ROOT")"; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): killing would destroy another
  # install's running dashboard and orphan its state. The remedy names this
  # install's own session, runnable as printed.
  pgai_emit_error_contract \
    "dashboard_kill.session_of_another_install" \
    "$(dashboard_foreign_session_message "$SESSION_NAME" "$_foreign_root" "$KANBAN_ROOT" "killing it")" \
    "$(dashboard_foreign_session_remedy kill.sh "$KANBAN_ROOT" "$SESSION_NAME")"
  # CENSUS-ANCHOR: dashboard-kill-session-of-another-install-01
  exit 1
fi

# ---------------------------------------------------------------------------
# Remove the session-scoped activation hook (mirrors create.sh's install —
# see lib/activation_hook.sh). `tmux kill-session` below would also destroy
# any session-scoped hook along with the session object it belongs to, but
# this explicit removal makes it an action this script owns and verifies
# rather than an incidental side effect, and keeps the step correct even if
# a future teardown path is added that does not go through kill-session.
# dashboard_remove_activation_hook already swallows a missing-hook/missing-
# session failure internally, so this call is idempotent on every exit path
# kill.sh owns.
# ---------------------------------------------------------------------------
dashboard_remove_schedule_layout_hook "$SESSION_NAME"
dashboard_remove_activation_hook "$SESSION_NAME"

# Pane ids (%N) are unique across the server, so the cadence-loop registry
# entries keyed by this session's pane ids are this session's alone. Read
# them before the session (and its panes) are gone. Each entry is named by
# dashboard_cadence_loop_registry_path, which sanitises the id ("%12" ->
# "_12"), never by the raw id.
_KILLED_PANE_IDS=()
mapfile -t _KILLED_PANE_IDS < <(tmux list-panes -s -t "$SESSION_NAME" -F '#{pane_id}' 2>/dev/null || true)

tmux kill-session -t "=$SESSION_NAME"
echo "Killed session '${SESSION_NAME}'."

# ---------------------------------------------------------------------------
# _kill_remaining_dashboards <armed_root> [own_root]
# Print each live tmux session that is still a dashboard: marked
# @pgai_dashboard by create.sh, or holding an armed-pane folder in the
# dashboard state folder (a dashboard created before the marker existed).
# With <own_root>, only this install's: a session stamped with another
# install's root (@pgai_kanban_root) is left out; an unstamped one counts.
# ---------------------------------------------------------------------------
_kill_remaining_dashboards() {
  local armed_root="$1" own_root="${2:-}" name marker stamp
  while IFS=$'\t' read -r name marker stamp; do
    [[ -n "$name" ]] || continue
    if [[ -n "$own_root" && -n "$stamp" ]] \
      && [[ "$(dashboard_root_stamp_value "$stamp")" != "$(dashboard_root_stamp_value "$own_root")" ]]; then
      continue
    fi
    if [[ -n "$marker" && "$marker" != "0" ]] || [[ -n "$armed_root" && -d "${armed_root}/${name}" ]]; then
      printf '%s\n' "$name"
    fi
  done < <(tmux list-sessions -F "#{session_name}	#{@pgai_dashboard}	#{${DASHBOARD_ROOT_STAMP_OPTION}}" 2>/dev/null || true)
}

# ---------------------------------------------------------------------------
# Remove this session's dashboard state (deliberate-exit path only): its
# armed-pane folder and its panes' loop-registry entries. The whole state
# folder -- snapshots, logs, every session's state -- goes only when no
# dashboard session of this install remains, and tmux's own prefix+p
# (previous-window) is restored in place of create.sh's conditional binding
# only when no dashboard session of any install remains. Every removal
# goes through dashboard_state_remove, which refuses any path outside the
# state folder. If state_dir.sh was not sourced above, skip silently.
# ---------------------------------------------------------------------------
if declare -f dashboard_state_remove >/dev/null 2>&1; then
    # The same root create.sh's armed folder was resolved under
    # (--kanban-root), for the folder and for the remover's guard.
    export PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT"
    _DASH_DIR="$(dashboard_state_root 2>/dev/null || true)"
    if [[ -n "$_DASH_DIR" ]]; then
        dashboard_state_remove "${_DASH_DIR}/armed/${SESSION_NAME}" || true
        if declare -f dashboard_cadence_loop_registry_path >/dev/null 2>&1; then
            for _pane_id in "${_KILLED_PANE_IDS[@]}"; do
                [[ "$_pane_id" =~ ^%[0-9]+$ ]] || continue
                _registry="$(dashboard_cadence_loop_registry_path "$_pane_id" 2>/dev/null)" || continue
                dashboard_state_remove "$_registry" || true
            done
        fi
        if [[ -z "$(_kill_remaining_dashboards "${_DASH_DIR}/armed" "$KANBAN_ROOT")" ]]; then
            dashboard_state_remove "$_DASH_DIR" || true
        fi
        if [[ -z "$(_kill_remaining_dashboards "${_DASH_DIR}/armed")" ]]; then
            tmux bind-key -T prefix p previous-window 2>/dev/null || true
        fi
    fi
fi
