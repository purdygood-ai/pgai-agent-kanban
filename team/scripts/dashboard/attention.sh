#!/usr/bin/env bash
# attention.sh
# Window 3 (attention) panel — shows BLOCKED tasks, quarantine alerts, and
# active halt scopes.
#
# Designed to be run under `cadence-loop.sh --interval N -- attention.sh`.
#
# BLOCKED TASKS section (one block per blocked task across every registered
# project; "(no blocked tasks — system running normally)" once when none):
#   ⚠ BLOCKED TASKS
#   ──────────────────────────────────────────────────────────────
#   ▶ <project>: TASK-ID-HERE
#     Blocked since: HH:MM:SS (Xm ago)
#     Reason:
#       reason text here
#
#     Recommended next step:
#       next step text here
#
# QUARANTINE ALERTS section:
#
# Warning entry (count 1..threshold-1 — file approaching quarantine):
#   ⚠ QUARANTINE ALERTS
#   ──────────────────────────────────────────────────────────────
#   ⚠ pgai-chomp-man [priority]: 1 file(s) approaching quarantine
#       PRIORITY-foo.md  (2/3)  malformed filename (expected pattern: ...)
#
# Terminal entry (file already quarantined — in projects/<name>/rejected/, or a
# legacy <intake>/.rejected/ dir), grouped by the intake directory it came from:
#   🔴 pgai-chomp-man [bugs]: 1 file(s) quarantined
#       BUG-bad-name.md
#       Recover: scripts/recover-rejected.sh --project pgai-chomp-man --file <filename> [--rename NEW]
#
# Display when no quarantine signals:
#   ⚠ QUARANTINE ALERTS
#   ──────────────────────────────────────────────────────────────
#
#   (no quarantine alerts)
#
# HALTED section: omitted entirely when no halt files present.
# When one or more halts are active:
#   🛑 HALTED
#   ──────────────────────────────────────────────────────────────
#   GLOBAL
#   pgai-chomp-man
#
# Each line names one active halt scope: GLOBAL if $KANBAN_ROOT/HALT is present,
# then each projects/<name>/HALT by project name.
#
# NEEDS OPERATOR section: omitted entirely when no project has a bug or
# priority item at needs-operator. Otherwise one block per such project: its
# count, and the newest open inbox question whose source names one of them:
#   ❓ NEEDS OPERATOR
#   ──────────────────────────────────────────────────────────────
#
#     pgai-chomp-man: 2 needs-operator
#       Newest: INBOX-0004  2026-01-02T10:00:00+00:00  (BUG-NNNN-login-crash)  Which account should the fix log in with?
#       Answer: scripts/inbox.sh --project pgai-chomp-man list
#
#   The Newest line reads "(no open inbox question)" when no open entry names
#   one of the items, and "(inbox unreadable)" when the inbox cannot be read.
#
# OPERATOR INBOX section: omitted entirely when no inbox entry is open.
# Otherwise one block per project with open entries (projects/<name>/operator-inbox.md):
#   📥 OPERATOR INBOX
#   ──────────────────────────────────────────────────────────────
#
#     pgai-chomp-man: 2 open
#       INBOX-0002  2026-01-01T10:00:00+00:00  (rc:v1.2.3)  Cancel the RC or keep it open for the late fix?
#       INBOX-0001  2026-01-01T09:00:00+00:00  (pgai-chomp-man)  Will you fix the runaway threshold setting?
#       Answer: scripts/inbox.sh --project pgai-chomp-man list
#
#   One line per open entry, newest first, the question cut at 100 characters.
#
# Usage:
#   attention.sh [--kanban-root <path>] [-h|--help]
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)
#   NO_COLOR                            — set to suppress ANSI colors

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
C_GREEN="$(ansi_code green)"
C_YELLOW="$(ansi_code yellow)"
C_BOLD="$(ansi_code bold)"
C_RESET="$(ansi_code reset)"
C_GRAY_BG="$(ansi_code gray_bg)"

# ---------------------------------------------------------------------------
# Status bar: [PM:mode] [HALT:<state>]
# HALT state values: off (normal), HALT (halted), HALT-AFTER <event> (draining),
#   unknown (the halt probe failed)
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
TEAM_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_DIR="$(cd "$TEAM_DIR/.." && pwd)"

# Source project_paths lib for pp_* helpers
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/../lib/project_paths.sh"

# Source dev_tree helper (resolve_global_dev_tree / require_dev_tree)
# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/../lib/dev_tree.sh"

# Source semver helpers (needed for discovery_scan_stale_requirements)
# shellcheck source=lib/semver.sh
source "${SCRIPT_DIR}/../lib/semver.sh"

# Source projects helpers (needed for projects_cfg_list)
# shellcheck source=lib/projects.sh
source "${SCRIPT_DIR}/../lib/projects.sh"

# Source shared Python-helper resolver (the install's own copy only).
# halt_scope.sh also sources this; guard against double-sourcing via sentinel.
# shellcheck source=lib/helper_resolver.sh
source "${SCRIPT_DIR}/lib/helper_resolver.sh"
# Source shared halt scope helper (single decision point for halt scope)
source "${SCRIPT_DIR}/lib/halt_scope.sh"
# pgai_halt_after_root_warning: the one warning a HALT-AFTER at the kanban root gets.
# shellcheck source=../lib/halt_after_invoke.sh
source "${SCRIPT_DIR}/../lib/halt_after_invoke.sh"

# Local-only render guard: this is a dashboard render path, so it must never
# perform a network git operation (ls-remote/fetch/pull/push/clone).
# PGAI_GIT_LOCAL_ONLY is honored by _disc_git_tag_exists (before
# its ls-remote fallthrough) and by pp_last_released_version (before its
# fetch), both of which discovery_scan_stale_requirements below depends on
# transitively.  Exported before sourcing discovery.sh so every git-touching
# helper it defines or calls picks up the flag from process start.
export PGAI_GIT_LOCAL_ONLY=1

# Source discovery helpers (provides discovery_scan_stale_requirements and deps)
# TEAM_ROOT must be set before sourcing discovery.sh (used by log shim).
TEAM_ROOT="${TEAM_DIR}"
# shellcheck source=lib/discovery.sh
source "${SCRIPT_DIR}/../lib/discovery.sh"

# Source optional config files so env-file variables (e.g. PGAI_KANBAN_PM_MODE)
# are available in fresh subshells (one per cadence-loop.sh render).
# Pattern matches wake/claude.sh lines ~136-139.
[[ -f "$KANBAN_ROOT/bashrc" ]] && source "$KANBAN_ROOT/bashrc" 2>/dev/null || true
[[ -f "$KANBAN_ROOT/env" ]] && source "$KANBAN_ROOT/env" 2>/dev/null || true
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT" 2>/dev/null || true
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

# PM mode
PM_RAW="${PGAI_KANBAN_PM_MODE:-automatic}"
if [[ "$PM_RAW" == "manual" ]]; then
  PM_LABEL="manual"
else
  PM_LABEL="auto"
fi

# HALT state — via shared halt_scope.sh helper (single decision point).
# dashboard_halt_scope prints one state<TAB>scope<TAB>event row per stop in
# force (the root HALT, then each registered project's HALT and HALT-AFTER);
# dashboard_halt_label reads every row and prints the one label the window 0
# header would show, by the same precedence: unknown, then HALT GLOBAL, then
# HALT PROJECT, then a drain (HALT-AFTER PROJECT, with the event when one
# project drains), else off.  The HALTED section below lists each row.
# Passes empty explicit-project so ALL projects are scanned.
_hs_rows="$(dashboard_halt_scope "$KANBAN_ROOT" "$PGAI_DEV_TREE_PATH" "")" || _hs_rows=$'unknown\t\t'
HALT_LABEL="$(dashboard_halt_label <<< "$_hs_rows")"

# Render status bar
if [[ "$USE_COLOR" == "true" ]]; then
  if [[ "$PM_LABEL" == "auto" ]]; then
    PM_COLOR="$C_GREEN"
  else
    PM_COLOR="$C_YELLOW"
  fi

  if [[ "$HALT_LABEL" == "off" ]]; then
    HALT_COLOR="$C_GREEN"
  elif [[ "$HALT_LABEL" == HALT\ GLOBAL || "$HALT_LABEL" == HALT\ PROJECT ]]; then
    HALT_COLOR="$C_RED"
  else
    # draining (HALT-AFTER PROJECT <event>) or unknown: use yellow
    HALT_COLOR="$C_YELLOW"
  fi

  printf '%s [%sPM:%s%s] [%sHALT:%s%s] %s\n\n' \
    "$C_GRAY_BG" \
    "$PM_COLOR" "$PM_LABEL" "$C_GRAY_BG" \
    "$HALT_COLOR" "$HALT_LABEL" "$C_GRAY_BG" \
    "$C_RESET"
else
  printf '[PM:%s] [HALT:%s]\n\n' "$PM_LABEL" "$HALT_LABEL"
fi

# ---------------------------------------------------------------------------
# Print header
# ---------------------------------------------------------------------------
if [[ "$USE_COLOR" == "true" ]]; then
  DIVIDER="$(printf '%.0s\xe2\x94\x80' {1..68})"
  printf '%s%s\u26a0 BLOCKED TASKS%s\n' "$C_RED" "$C_BOLD" "$C_RESET"
else
  DIVIDER="$(printf '%.0s-' {1..68})"
  printf '! BLOCKED TASKS\n'
fi
printf '%s\n' "$DIVIDER"

# ---------------------------------------------------------------------------
# Collect every registered project's task directory, in registry order, as
# "--root <project> <tasks_dir>" pairs.  Each of the BLOCKED, TRANSIENT and
# STALE WORKING sections is one scan_attention.py call over all of them: a
# task prints as "<project>: <task id>" and the section's empty line prints
# once, only when no project has an item in it.  With no project registered
# the calls get no root and print the empty line.
# ---------------------------------------------------------------------------
_ATTN_ROOT_ARGS=()
while IFS= read -r _attn_proj; do
    [[ -z "$_attn_proj" ]] && continue
    _attn_root="$(KANBAN_ROOT="$KANBAN_ROOT" pp_tasks_dir "$_attn_proj" 2>/dev/null || true)"
    [[ -n "$_attn_root" ]] && _ATTN_ROOT_ARGS+=(--root "$_attn_proj" "$_attn_root")
done < <(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_list 2>/dev/null || true)
unset _attn_proj _attn_root

_COLOR_ARG="--color"
if [[ "$USE_COLOR" != "true" ]]; then
  _COLOR_ARG="--no-color"
fi
# Resolve scan_attention.py from the install through the shared helper resolver.
_SCAN_ATTENTION_PY="$(resolve_dashboard_helper "$KANBAN_ROOT" "dashboard/scan_attention.py")"
# PYTHONPATH must point at the parent of pgai_agent_kanban/ so the scanner's
# package imports (task_status) resolve; same idiom as human-review.sh.
_ATTN_PYTHONPATH="$(dirname "$(dirname "$(dirname "$_SCAN_ATTENTION_PY")")")"
PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  blocked-tasks ${_ATTN_ROOT_ARGS[@]+"${_ATTN_ROOT_ARGS[@]}"} "$_COLOR_ARG"

# ---------------------------------------------------------------------------
# Transient API error tasks: surface tasks blocked by transient
# provider errors (529/5xx/rate-limit) that are queued for auto-retry.
# These have Needs Human=no and are visually distinct from real BLOCKED tasks.
# ---------------------------------------------------------------------------
if [[ "$USE_COLOR" == "true" ]]; then
  printf '\n%s%s\u27f3 TRANSIENT / RETRYABLE%s\n' "$C_YELLOW" "$C_BOLD" "$C_RESET"
else
  printf '\n> TRANSIENT / RETRYABLE\n'
fi
printf '%s\n' "$DIVIDER"
PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  transient-tasks ${_ATTN_ROOT_ARGS[@]+"${_ATTN_ROOT_ARGS[@]}"} "$_COLOR_ARG"

# ---------------------------------------------------------------------------
# Stale WORKING tasks: surface tasks stuck in WORKING longer than
# max_task_seconds BEFORE the watchdog kill lands so the operator can
# intervene.  Reads max_task_seconds from MAX_TASK_SECONDS, else kanban.cfg,
# else the [wake] max_task_seconds default (config_wake_max_task_seconds_default).
# ---------------------------------------------------------------------------
_MAX_TASK_SEC="${MAX_TASK_SECONDS:-}"
if [[ -z "$_MAX_TASK_SEC" && -f "$KANBAN_ROOT/kanban.cfg" ]]; then
  _MAX_TASK_SEC="$(read_ini "$KANBAN_ROOT/kanban.cfg" wake max_task_seconds "" 2>/dev/null || true)"
fi
if [[ -z "$_MAX_TASK_SEC" ]]; then
  _MAX_TASK_SEC="$(config_wake_max_task_seconds_default)" || _MAX_TASK_SEC=""
fi
# An unreadable default leaves the flag off: scan_attention.py then applies
# the same [wake] max_task_seconds default itself.
_MAX_TASK_ARGS=()
[[ -n "$_MAX_TASK_SEC" ]] && _MAX_TASK_ARGS=(--max-task-seconds "${_MAX_TASK_SEC}")

if [[ "$USE_COLOR" == "true" ]]; then
  printf '\n%s%s⏰ STALE WORKING TASKS%s\n' "$C_YELLOW" "$C_BOLD" "$C_RESET"
else
  printf '\n~ STALE WORKING TASKS\n'
fi
printf '%s\n' "$DIVIDER"
PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  stale-working-tasks ${_ATTN_ROOT_ARGS[@]+"${_ATTN_ROOT_ARGS[@]}"} "$_COLOR_ARG" \
  ${_MAX_TASK_ARGS[@]+"${_MAX_TASK_ARGS[@]}"}
unset _MAX_TASK_SEC _MAX_TASK_ARGS _ATTN_ROOT_ARGS

# ---------------------------------------------------------------------------
# Quarantined files: list files in each project's rejected/ directory with
# type, filename, reason, and retry count.
# Section is suppressed entirely when no files are quarantined.
# ---------------------------------------------------------------------------
PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  rejected-files "$KANBAN_ROOT" "$_COLOR_ARG"

# ---------------------------------------------------------------------------
# Quarantine alerts: scan all projects for rejected files
# ---------------------------------------------------------------------------
if [[ "$USE_COLOR" == "true" ]]; then
  printf '\n%s%s\u26a0 QUARANTINE ALERTS%s\n' "$C_YELLOW" "$C_BOLD" "$C_RESET"
else
  printf '\n! QUARANTINE ALERTS\n'
fi
printf '%s\n' "$DIVIDER"

# The threshold is discovery's own: environment first, then kanban.cfg
# [discovery] reject_threshold (config_export_tunables, config_loader.sh).
config_export_tunables "$KANBAN_ROOT/kanban.cfg"
PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  quarantine "$KANBAN_ROOT" "$_COLOR_ARG" \
  --threshold "$PGAI_DISCOVERY_REJECT_THRESHOLD"

# ---------------------------------------------------------------------------
# HALTED section: every stop the header rows above name -- GLOBAL for the
# root HALT, then one entry per project HALT and one per project HALT-AFTER
# (a project with both gets both). A HALT-AFTER at the kanban root is no
# stop: it is ignored, and the one warning that says so is shown above the
# section while the file exists (pgai_halt_after_root_warning).
# Section is omitted entirely when nothing is halted or draining.
# ---------------------------------------------------------------------------
if _root_ha_warning="$(pgai_halt_after_root_warning "$KANBAN_ROOT")"; then
  if [[ "$USE_COLOR" == "true" ]]; then
    printf '\n%s%s%s\n' "$C_YELLOW" "$_root_ha_warning" "$C_RESET"
  else
    printf '\n%s\n' "$_root_ha_warning"
  fi
fi
unset _root_ha_warning

_halted_scopes=()
while IFS=$'\t' read -r _halt_state _halt_scope _halt_event; do
  [[ -n "$_halt_scope" ]] || continue
  case "$_halt_state" in
    halted) _halted_scopes+=("$_halt_scope") ;;
    draining) _halted_scopes+=("${_halt_scope} (draining${_halt_event:+: ${_halt_event}})") ;;
  esac
done <<< "$_hs_rows"
unset _hs_rows _halt_state _halt_scope _halt_event

if [[ "${#_halted_scopes[@]}" -gt 0 ]]; then
  if [[ "$USE_COLOR" == "true" ]]; then
    printf '\n%s%s\U0001F6D1 HALTED%s\n' "$C_RED" "$C_BOLD" "$C_RESET"
  else
    printf '\n! HALTED\n'
  fi
  printf '%s\n' "$DIVIDER"

  for _scope in "${_halted_scopes[@]}"; do
    # Draining scopes contain "(draining:" — render in yellow; full halts in red.
    if [[ "$USE_COLOR" == "true" ]]; then
      if [[ "$_scope" == *"(draining"* ]]; then
        printf '  %s%s%s\n' "$C_YELLOW" "$_scope" "$C_RESET"
      else
        printf '  %s%s%s\n' "$C_RED" "$_scope" "$C_RESET"
      fi
    else
      printf '  %s\n' "$_scope"
    fi
  done
fi
unset _halted_scopes _scope

# ---------------------------------------------------------------------------
# Stale requirements scan: scan all projects for orphaned operator-authored
# requirements files whose target_version <= current_live and have no
# matching release-notes entry.
# ---------------------------------------------------------------------------
if [[ "$USE_COLOR" == "true" ]]; then
  printf '\n%s%s⚠ STALE REQUIREMENTS%s\n' "$C_YELLOW" "$C_BOLD" "$C_RESET"
else
  printf '\n! STALE REQUIREMENTS\n'
fi
printf '%s\n' "$DIVIDER"

# Build list of all registered projects.  A projects_cfg_list failure means the
# project registry is unreadable — a real error, not an occasion to fall back to
# a single guessed project.  Fail loudly so the operator knows the registry is broken.
# The discovery_scan_stale_requirements function requires KANBAN_ROOT to be set,
# which it is (set at the top of this script).
KANBAN_ROOT="$KANBAN_ROOT"
export KANBAN_ROOT

_stale_project_list=()
if ! mapfile -t _stale_project_list < <(projects_cfg_list 2>/dev/null); then
  printf 'ERROR: projects_cfg_list failed — projects.cfg may be missing or unreadable\n' >&2
  exit 1
fi

_stale_found_any=false

for _proj in "${_stale_project_list[@]}"; do
  [[ -z "$_proj" ]] && continue

  # Collect stale entries for this project into an array.
  # Each line: fname<TAB>target_version<TAB>current_live<TAB>hint
  _stale_entries=()
  while IFS=$'\t' read -r _fname _tver _clive _hint; do
    [[ -z "$_fname" ]] && continue
    _stale_entries+=("${_fname}	${_tver}	${_clive}	${_hint}")
  done < <(discovery_scan_stale_requirements "$_proj" --registered "${_stale_project_list[@]}" 2>/dev/null || true)

  if [[ "${#_stale_entries[@]}" -eq 0 ]]; then
    continue
  fi

  _stale_found_any=true

  # Render header line for this project.
  _proj_upper="$(printf '%s' "$_proj" | tr '[:lower:]' '[:upper:]' | tr '-' '_')"
  _count="${#_stale_entries[@]}"
  if [[ "$USE_COLOR" == "true" ]]; then
    printf '\n  %s%s⚠ %s: %d stale requirements file(s) (target_version <= current_live)%s\n' \
      "$C_YELLOW" "$C_BOLD" "$_proj_upper" "$_count" "$C_RESET"
  else
    printf '\n  ! %s: %d stale requirements file(s) (target_version <= current_live)\n' \
      "$_proj_upper" "$_count"
  fi

  for _entry in "${_stale_entries[@]}"; do
    IFS=$'\t' read -r _fname _tver _clive _hint <<< "$_entry"

    if [[ "$USE_COLOR" == "true" ]]; then
      printf '      %s%s%s\n' "$C_BOLD" "$_fname" "$C_RESET"
      printf '      target=%s  current_live=%s  (will never be picked up)\n' "$_tver" "$_clive"
    else
      printf '      %s\n' "$_fname"
      printf '      target=%s  current_live=%s  (will never be picked up)\n' "$_tver" "$_clive"
    fi

    if [[ -n "$_hint" ]]; then
      # Resolve the project's requirements dir for the move hint.
      _hint_req_dir="$(pp_requirements_dir "$_hint" 2>/dev/null || true)"
      if [[ "$USE_COLOR" == "true" ]]; then
        printf '      %sHint:%s filename references '\''%s'\'' -- may belong to %s\n' \
          "$C_YELLOW" "$C_RESET" "$_hint" "$_hint"
      else
        printf '      Hint: filename references '\''%s'\'' -- may belong to %s\n' \
          "$_hint" "$_hint"
      fi
      if [[ -n "$_hint_req_dir" ]]; then
        printf '      Recover: mv projects/%s/requirements/%s %s/\n' \
          "$_proj" "$_fname" "$_hint_req_dir"
      else
        printf '      Recover: mv file to the correct project'\''s requirements/ directory\n'
      fi
    else
      printf '      Recover: mv or delete if obsolete\n'
    fi
    printf '\n'
  done

done

if [[ "$_stale_found_any" == "false" ]]; then
  if [[ "$USE_COLOR" == "true" ]]; then
    printf '\n  %s(no stale requirements)%s\n' "$(ansi_code dim)" "$(ansi_code reset)"
  else
    printf '\n  (no stale requirements)\n'
  fi
fi
printf '\n'

# ---------------------------------------------------------------------------
# Needs operator: each project's count of needs-operator bug and priority
# items and the newest open inbox question naming one, read through the
# inbox module.  The scanner prints its own header and divider, and nothing
# at all when no project has a needs-operator item.
# ---------------------------------------------------------------------------
PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  needs-operator "$KANBAN_ROOT" "$_COLOR_ARG"

# ---------------------------------------------------------------------------
# Operator inbox: each project's open inbox count and newest open question,
# read through the inbox module.  The scanner prints its own header and
# divider, and nothing at all when no entry is open in any project.
# ---------------------------------------------------------------------------
PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  inbox "$KANBAN_ROOT" "$_COLOR_ARG"

# ---------------------------------------------------------------------------
# Pending-approvals needs-human stratum: render each pending HUMAN-APPROVE
# gate task with the raised-hand class and project label.  Placed ABOVE the
# OVERWATCH ledger so approval gates are immediately visible.
# ---------------------------------------------------------------------------
if [[ "$USE_COLOR" == "true" ]]; then
  printf '\n%s%s✋ PENDING APPROVALS%s\n' "$C_RED" "$C_BOLD" "$C_RESET"
else
  printf '\n! PENDING APPROVALS\n'
fi
printf '%s\n' "$DIVIDER"

PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  pending-approvals "$KANBAN_ROOT" "$_COLOR_ARG"

# ---------------------------------------------------------------------------
# OVERWATCH section: surface sweep results from the per-project OVERWATCH
# action logs.  TRANSIENT items (auto-requeued transient API errors) are
# rendered distinctly from needs-human items (ceiling reached, bug filed).
# Section is always present so operators can verify OVERWATCH is running.
# ---------------------------------------------------------------------------
if [[ "$USE_COLOR" == "true" ]]; then
  printf '\n%s%s\U0001f6e1 OVERWATCH%s\n' "$C_YELLOW" "$C_BOLD" "$C_RESET"
else
  printf '\n[W] OVERWATCH\n'
fi
printf '%s\n' "$DIVIDER"

PYTHONPATH="$_ATTN_PYTHONPATH" python3 "$_SCAN_ATTENTION_PY" \
  overwatch-section "$KANBAN_ROOT" "$_COLOR_ARG"
unset _SCAN_ATTENTION_PY _ATTN_PYTHONPATH
