#!/usr/bin/env bash
# data.sh
# Collects all dashboard metrics and outputs structured key=value data.
#
# Usage:
#   data.sh --project <name> [--kanban-root <path>]
#   data.sh --project=<name> [--kanban-root <path>]
#   data.sh -h|--help
#
# --project <name> (or --project=<name>, the same flag as one word) is
# required when PGAI_PROJECT_NAME is not set and wins over it when both are
# given; with neither, data.sh exits 1 with the dashboard_data.project_required
# block on stderr. The name (from either source) resolves by exact name, then
# unambiguous prefix, against projects.cfg; a name that does not resolve
# exits 1 with project_resolve.not_found (or .ambiguous) on stderr and
# nothing on stdout, and so does a --project with no value or an empty one,
# --project= included (dashboard_data.project_needs_value). A root with no
# projects.cfg passes the name through.
#
# Output (stdout): key=value pairs, one per line. Consumers source or eval
# this output to get variables, or they grep for specific keys.
#
# Keys produced:
#   KANBAN_VERSION        — VERSION file content (via get_kanban_version() in lib/version.sh)
#   KANBAN_ROOT           — absolute path to kanban root
#   ACTIVE_RC             — Active RC version from release-state.md, "none",
#                           or "unknown" when the file could not be read or
#                           its value is not a version
#   RC_OPENED_AT          — RC Opened At from release-state.md as written, or
#                           empty when the file, heading or value is missing
#   LAST_RELEASED         — pp_last_released_version's answer: release tag first,
#                           then release-state.md, then v0.0.0 ("none" if it fails)
#   HALT_FLAG             — "yes" if HALT sentinel present (project or global scope), "no" otherwise
#   HALT_OVERWATCH_FLAG    — "yes" if HALT_OVERWATCH file exists, "no" otherwise
#   HALT_TEXT             — per-project halt display string: "" (normal),
#                           "HALT-AFTER <event>" (draining), "HALT" (halted),
#                           "HALT, HALT-AFTER <event>" (a HALT -- the project's
#                           own or the fleet's -- over a pending HALT-AFTER),
#                           or "unknown" (halt_state.py failed: not read)
#   HALT_SUMMARY          — taskbar summary token: GLOBAL (global halt active),
#                           PROJECT (one or more per-project halts, no global),
#                           or "none" (no halts active).
#                           GLOBAL wins when both global and per-project halts are present.
#   HALT_SCOPES           — colon-separated named list of all active halt scopes.
#                           Contains "GLOBAL" if the global halt is active, plus
#                           one entry per halted project name, over the one
#                           project list every halt reader uses
#                           (lib/halt_scope.sh dashboard_halt_scope_projects).
#                           Empty when no halts.
#                           Example: "GLOBAL:pgai-chomp-man" or "pgai-chomp-man:pgai-three-bears"
#
#   TOTAL_TICKETS         — total task count (all states)
#   DONE_COUNT            — tasks in DONE or WONT-DO state
#   WORKING_COUNT         — tasks in WORKING state
#   BLOCKED_COUNT         — tasks in BLOCKED state
#   WAITING_COUNT         — tasks in WAITING state
#   BACKLOG_COUNT         — tasks in BACKLOG state
#
#   QUEUE_<ROLE>_TOTAL    — total tickets in queue for role
#   QUEUE_<ROLE>_DONE     — done tickets for role
#   QUEUE_<ROLE>_WORKING  — working tickets for role
#   QUEUE_<ROLE>_BLOCKED  — blocked tickets for role
#   QUEUE_<ROLE>_WAITING  — waiting tickets for role
#   (ROLE = PM, CODER, WRITER, TESTER, CM)
#
#   WORKING_TASK_ID       — ID of the currently-working task, or ""
#   WORKING_TASK_MTIME    — mtime of working task status.md (epoch seconds), or ""
#   WORKING_TASK_ROLE     — role of working task, or ""
#
#   LAST_DONE_1 .. LAST_DONE_5  — IDs of most-recently-done tasks (newest first)
#   LAST_DONE_ROLE_1 .. _5      — roles of those tasks
#
#   LAST_SHIPPED_1 .. LAST_SHIPPED_5    — semver tag names, newest first, from the
#                                        project's own dev tree (pp_dev_tree_path)
#   LAST_SHIPPED_AGO_1 .. _AGO_5       — human-readable elapsed time (e.g. "2m ago")
#   LAST_SHIPPED_NOTE                  — "" when that dev tree was read, else
#                                        "git tree not available: <path or reason>"
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH — kanban root override
#   PGAI_PROJECT_NAME           — project name (alternative to --project)

# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

# --- Argument parsing ---
KANBAN_ROOT_ARG=""
PROJECT_NAME=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT_ARG="${2:-}"
      shift 2
      ;;
    --project | --project=*)
      # --project=NAME is one word; --project NAME is two.
      if [[ "$1" == --project=* ]]; then
        PROJECT_NAME="${1#--project=}"
        _project_words=1
      else
        PROJECT_NAME="${2:-}"
        _project_words=2
      fi
      if [[ -z "$PROJECT_NAME" || "$PROJECT_NAME" == --* ]]; then
        source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/error_contract.sh"
        # BLOCK-WORTHY (docs/blocking-site-census.md): an empty --project would read another project
        PGAI_PROJECT_NAME="" pgai_emit_error_contract "dashboard_data.project_needs_value" \
          "data.sh: --project needs a value (see data.sh --help)" \
          "$(printf '%q' "$(readlink -f "${BASH_SOURCE[0]}")") --help"
        # CENSUS-ANCHOR: dashboard-data-project-needs-value-01
        exit 1
      fi
      shift "$_project_words"
      ;;
    *)
      shift
      ;;
  esac
done

# --- Resolve kanban root ---
KANBAN_ROOT="${KANBAN_ROOT_ARG:-${PGAI_AGENT_KANBAN_ROOT_PATH}}"

# --- Resolve script dir (the repo root follows lib/dev_tree.sh below) ---
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Source project_paths lib for pp_* helpers
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/../lib/project_paths.sh"

# Local-only render guard: this is a dashboard render path, so
# pp_last_released_version below must never perform a network git fetch.
# Honored by pp_last_released_version before its `git fetch origin --tags`
# call; local tags/refs already on disk are authoritative for LAST_RELEASED.
export PGAI_GIT_LOCAL_ONLY=1

# Source projects lib for projects_cfg_list (resolve project from registry)
# shellcheck source=lib/projects.sh
source "${SCRIPT_DIR}/../lib/projects.sh"
# Source shared Python-helper resolver (the install's own copy only)
# shellcheck source=lib/helper_resolver.sh
source "${SCRIPT_DIR}/lib/helper_resolver.sh"
# Source the shared halt-scope helper for dashboard_halt_scope_projects, the
# one project list every halt reader builds its scopes from.
# shellcheck source=lib/halt_scope.sh
source "${SCRIPT_DIR}/lib/halt_scope.sh"
# Source shared version helper (single tier-order decision point for framework version)
# shellcheck source=lib/version.sh
source "${SCRIPT_DIR}/lib/version.sh"
# Source dev_tree helper (resolve_global_dev_tree / require_dev_tree /
# resolve_script_repo_root)
# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/../lib/dev_tree.sh"
# The checkout this script runs from.
REPO_ROOT="$(resolve_script_repo_root "$SCRIPT_DIR" "$SCRIPT_DIR/../../..")"
# Source pp_run_ops for the task-count scan (pgai_agent_kanban.dashboard.task_counts)
# shellcheck source=lib/pp_run_ops.sh
source "${SCRIPT_DIR}/../lib/pp_run_ops.sh"
# Source the release-state.md field readers (release_state_section)
# shellcheck source=../lib/cm/common.sh
source "${SCRIPT_DIR}/../lib/cm/common.sh"

# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

set -euo pipefail

# Resolve the project name: explicit --project arg takes precedence,
# then the PGAI_PROJECT_NAME env var.  If neither is set, fail loud: a pane
# for a project nobody named would show counts that were never read.
_resolved_project="${PROJECT_NAME:-${PGAI_PROJECT_NAME:-}}"
if [[ -z "$_resolved_project" ]]; then
    _dd_registered=()
    while IFS= read -r _dd_name; do
        [[ -n "$_dd_name" ]] && _dd_registered+=("$_dd_name")
    done < <(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_list 2>/dev/null || true)
    if [[ "${#_dd_registered[@]}" -gt 0 ]]; then
        _dd_remedy="Name a registered project ($(_pp_join_names "${_dd_registered[@]}")): re-run with --project $(_pp_shell_quote "${_dd_registered[0]}"), or run: export PGAI_PROJECT_NAME=$(_pp_shell_quote "${_dd_registered[0]}")"
    else
        _dd_remedy="No project is registered yet; register one first: $(_pp_shell_quote "${KANBAN_ROOT}/scripts/create-project.sh") --project my-project"
    fi
    # BLOCK-WORTHY (docs/blocking-site-census.md): with no project named
    # there is no project directory to read, and a pane of zeros would be
    # indistinguishable from an idle project. The key's "required" segment
    # makes GET /dashboard/{pane} answer 422.
    # CENSUS-ANCHOR: dashboard-data-project-required-01
    pgai_emit_error_contract "dashboard_data.project_required" \
        "data.sh: no project specified; pass --project <name> or set PGAI_PROJECT_NAME. The dashboard panes show one project's state, so with none named nothing was read." \
        "$_dd_remedy"
    exit 1
fi
# A named project resolves by exact name, then unambiguous prefix, as
# show-queues.sh resolves it; a name projects.cfg does not register refuses
# here (project_resolve.not_found / .ambiguous, BLOCK-WORTHY per
# pp_resolve_project_name's own header) with nothing on stdout. A root with
# no projects.cfg passes the name through unchecked.
_resolved_project="$(pp_resolve_project_name "$_resolved_project")" || exit 1
TASKS_ROOT="$(pp_tasks_dir "$_resolved_project")"

# Resolve branch_prefix for the active project.  Used to filter git tag and
# branch listings so only project-owned refs appear in dashboard output.
# When prefix is empty all tags/branches are shown (legacy behaviour).
_BRANCH_PREFIX="$(pp_branch_prefix "$_resolved_project" 2>/dev/null || true)"

# Tag pattern for git tag --list:
#   - Empty prefix  → '*'  (passing '' to --list matches nothing)
#   - Non-empty prefix → '${PREFIX}*'
if [[ -z "$_BRANCH_PREFIX" ]]; then
  _TAG_PATTERN="*"
else
  _TAG_PATTERN="${_BRANCH_PREFIX}*"
fi

# Project-scoped release-state.md resolved via _resolved_project (always set above,
# either from the --project arg or PGAI_PROJECT_NAME).
RELEASE_STATE="$(pp_project_root "$_resolved_project")/release-state.md"

# HALT: per-project file if present (resolved via _resolved_project), else global.
# Multi-project orchestrator may treat them additively (per-project HALT halts
# that project, global HALT halts everything).
#
# Use _resolved_project (resolved from --project or PGAI_PROJECT_NAME) rather
# than the raw $PROJECT_NAME so that per-project HALT sentinels are found
# regardless of how the script is invoked.
_proj_root_for_halt="$(pp_project_root "$_resolved_project" 2>/dev/null || true)"
if [[ -n "$_proj_root_for_halt" ]] && [[ -f "${_proj_root_for_halt}/HALT" ]]; then
  HALT_FILE="${_proj_root_for_halt}/HALT"
else
  HALT_FILE="$KANBAN_ROOT/HALT"
fi

# Expose the resolved project name for downstream consumers
PROJECT_NAME_RESOLVED="$_resolved_project"

# -------------------------------------------------------------------
# Helper: emit a key=value line, quoting the value for safety.
# We use single-line values only; newlines in values are replaced with space.
# -------------------------------------------------------------------
emit() {
  local key="$1"
  local val="${2:-}"
  # Strip any newlines from val
  val="${val//$'\n'/ }"
  printf '%s=%s\n' "$key" "$val"
}

# -------------------------------------------------------------------
# Kanban version (single source: VERSION-file-first via shared helper)
# Tier order: $KANBAN_ROOT/VERSION > $REPO_ROOT/VERSION > git tag > unknown
# Do not add per-script tier-order logic here; get_kanban_version() in
# lib/version.sh is the single decision point for framework version resolution.
# LAST_RELEASED is not yet available here; tier 4 (last_released) is skipped —
# tier 1 ($KANBAN_ROOT/VERSION, written by install.sh) handles the normal case.
# -------------------------------------------------------------------
KANBAN_VERSION="$(get_kanban_version "$KANBAN_ROOT" "$REPO_ROOT" "")"
emit KANBAN_VERSION "$KANBAN_VERSION"
emit KANBAN_ROOT "$KANBAN_ROOT"
emit PROJECT_NAME "$PROJECT_NAME_RESOLVED"

# -------------------------------------------------------------------
# Release state
# -------------------------------------------------------------------
# Active RC and RC Opened At in one read through the one release-state
# reader. ACTIVE_RC is a vX.Y.Z version; "none" for a missing file or
# heading, an empty value, or "none"; "unknown" for a file that could not be
# read (release_state_section's 2) or a value that is not a version, which
# may hide an open RC. RC_OPENED_AT is the value as written with whitespace
# removed, or empty when the file, heading or value is missing or unread.
_rs_status=0
_rs_fields="$(release_state_section "$RELEASE_STATE" "Active RC" "RC Opened At")" || _rs_status=$?
_rs_arc=""
RC_OPENED_AT=""
{ IFS= read -r _rs_arc || true; IFS= read -r RC_OPENED_AT || true; } <<< "$_rs_fields"
_rs_arc="${_rs_arc//[[:space:]]/}"
RC_OPENED_AT="${RC_OPENED_AT//[[:space:]]/}"
if [[ "$_rs_arc" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  ACTIVE_RC="$_rs_arc"
elif (( _rs_status == 2 )) || [[ -n "$_rs_arc" && "$_rs_arc" != "none" ]]; then
  ACTIVE_RC="unknown"
else
  ACTIVE_RC="none"
fi
# Last Released comes from pp_last_released_version, not a direct read of
# release-state.md: a matching branch-prefixed release tag in the project's dev
# tree first, then release-state.md's ## Last Released when no tag matches or
# there is no git dev tree, then v0.0.0. The full order is in the helper's
# header comment in team/scripts/lib/project_paths.sh.
LAST_RELEASED="$(pp_last_released_version "$_resolved_project" 2>/dev/null || echo "none")"
[[ -z "$LAST_RELEASED" ]] && LAST_RELEASED="none"
emit ACTIVE_RC "$ACTIVE_RC"
emit RC_OPENED_AT "$RC_OPENED_AT"
emit LAST_RELEASED "$LAST_RELEASED"

# -------------------------------------------------------------------
# HALT_FLAG, HALT_TEXT — detect halt state via the shared halt_state.py
# helper (same helper used by attention.sh and the wake path).
#
# halt_state.py prints one "state<TAB>event" line per stop (halted first),
# or "normal<TAB>None":
#   normal   — no halt sentinel present
#   draining — HALT-AFTER sentinel present with valid token (chain still running)
#   halted   — HALT sentinel present (chain stopped)
#
# HALT_FLAG:
#   "yes" when state=halted (HALT sentinel present at project or global scope);
#         a global HALT stops every project, so it sets the flag for a
#         draining project too
#   "no"  when state=draining or normal and no global HALT is present
# HALT_TEXT (display string consumed by show-header.sh coloring):
#   ""               when normal
#   "HALT-AFTER <event>" when draining  → show-header renders yellow
#   "HALT"               when halted    → show-header renders red
#   "HALT, HALT-AFTER <event>" when a HALT-AFTER is pending under the
#                        project's own HALT or a global HALT
#   "unknown"            when halt_state.py ran and failed (the state was
#                        not read; HALT_FLAG stays "no" unless a HALT file
#                        is present)
#
# Global-scope fallback: if halt_state.py is unavailable or the project root
# cannot be resolved, fall back to the file-existence check against HALT_FILE
# (which is set to $KANBAN_ROOT/HALT when no per-project HALT is present).
# -------------------------------------------------------------------
_HALT_TEXT=""
_HALT_FLAG="no"
# Resolve halt_state.py from the install through the shared helper resolver.
_HS_PY="$(resolve_dashboard_helper "$KANBAN_ROOT" "dashboard/halt_state.py")"
if [[ -n "$_proj_root_for_halt" && -n "$_HS_PY" ]]; then
  # PYTHONPATH must point at the parent of pgai_agent_kanban/ so imports resolve.
  _HS_PY_PYTHONPATH="$(dirname "$(dirname "$(dirname "$_HS_PY")")")"
  _hs_raw="$(PYTHONPATH="$_HS_PY_PYTHONPATH" python3 "$_HS_PY" "$_proj_root_for_halt" 2>/dev/null)" \
    || _hs_raw="unknown	None"
  # One line per stop, the halted one first: a HALT keeps the state halted
  # and a HALT-AFTER beside it is kept to name (_hs_drain).
  _hs_state="" _hs_drain=""
  while IFS=$'\t' read -r _hs_line_state _hs_event; do
    [[ "$_hs_event" == "None" ]] && _hs_event=""
    case "$_hs_line_state" in
      draining) _hs_drain="HALT-AFTER${_hs_event:+ ${_hs_event}}"; _hs_state="${_hs_state:-draining}" ;;
      halted | normal) _hs_state="$_hs_line_state" ;;
      *) _hs_state="unknown"; break ;;
    esac
  done <<< "$_hs_raw"
  if [[ "$_hs_state" != "halted" && "$_hs_state" != "draining" && "$_hs_state" != "normal" ]]; then
    # The probe failed or printed a state it does not define: not read, so
    # never shown as normal. A HALT file the shell can see still flags it.
    _HALT_TEXT="unknown"
    if [[ -f "$HALT_FILE" ]]; then
      _HALT_FLAG="yes"
      _HALT_TEXT="HALT"
    fi
  elif [[ "$_hs_state" == "halted" ]]; then
    _HALT_FLAG="yes"
    _HALT_TEXT="HALT${_hs_drain:+, ${_hs_drain}}"
  elif [[ "$_hs_state" == "draining" ]]; then
    _HALT_TEXT="$_hs_drain"
    # A global HALT stops every project, a draining one included: it halts
    # this project too, and the text keeps the pending HALT-AFTER beside it
    # (halt_state.halt_flag_and_text, the same pair).
    if [[ -f "$KANBAN_ROOT/HALT" ]]; then
      _HALT_FLAG="yes"
      _HALT_TEXT="HALT, ${_HALT_TEXT}"
    fi
  else
    # state=normal: fall back to global HALT file check (catches $KANBAN_ROOT/HALT
    # when the project root has no sentinel of its own).
    if [[ -f "$HALT_FILE" ]]; then
      _HALT_FLAG="yes"
      _HALT_TEXT="HALT"
    fi
  fi
else
  # halt_state.py unavailable: fall back to file-existence check.
  if [[ -f "$HALT_FILE" ]]; then
    _HALT_FLAG="yes"
    _HALT_TEXT="HALT"
  fi
fi
emit HALT_FLAG "$_HALT_FLAG"
emit HALT_TEXT "$_HALT_TEXT"
unset _HALT_TEXT _HALT_FLAG _HS_PY _HS_PY_PYTHONPATH _hs_raw _hs_state _hs_event _hs_line_state _hs_drain

# -------------------------------------------------------------------
# HALT_SUMMARY, HALT_SCOPES — enumerate ALL active halts across every
# registered project plus the global HALT sentinel.
#
# HALT_SUMMARY: GLOBAL | PROJECT | none
#   GLOBAL  — $KANBAN_ROOT/HALT is present (global master switch).
#             GLOBAL wins even when per-project halts are also active.
#   PROJECT — no global halt, but one or more projects/<name>/HALT files exist.
#   none    — no halt files found anywhere.
#
# HALT_SCOPES: colon-separated list of named scopes (order: GLOBAL first,
#   then alphabetical project names).  Empty string when no halts.
#   Downstream consumers split on ':' to render the full set.
#   Project names are filesystem directory names and cannot contain ':'.
# -------------------------------------------------------------------
_halt_global="no"
_halt_scopes=""

# Check global halt first
if [[ -f "${KANBAN_ROOT}/HALT" ]]; then
  _halt_global="yes"
  _halt_scopes="GLOBAL"
fi

# Check every project in the one halt-scope list for a per-project HALT
# file (dashboard_halt_scope_projects, lib/halt_scope.sh -- the list the
# status bar and every other halt reader use).
while IFS= read -r _halt_proj; do
  [[ -z "$_halt_proj" ]] && continue
  _halt_proj_root="$(pp_project_root "$_halt_proj" 2>/dev/null || true)"
  if [[ -n "$_halt_proj_root" ]] && [[ -f "${_halt_proj_root}/HALT" ]]; then
    if [[ -z "$_halt_scopes" ]]; then
      _halt_scopes="$_halt_proj"
    else
      _halt_scopes="${_halt_scopes}:${_halt_proj}"
    fi
  fi
done < <(dashboard_halt_scope_projects "$KANBAN_ROOT")

# Determine HALT_SUMMARY
if [[ "$_halt_global" == "yes" ]]; then
  _halt_summary="GLOBAL"
elif [[ -n "$_halt_scopes" ]]; then
  _halt_summary="PROJECT"
else
  _halt_summary="none"
fi

emit HALT_SUMMARY "$_halt_summary"
emit HALT_SCOPES  "$_halt_scopes"
unset _halt_global _halt_scopes _halt_summary _halt_proj _halt_proj_root

# -------------------------------------------------------------------
# HALT_OVERWATCH flag
# -------------------------------------------------------------------
HALT_OVERWATCH_FILE="$KANBAN_ROOT/HALT_OVERWATCH"
if [[ -f "$HALT_OVERWATCH_FILE" ]]; then
  emit HALT_OVERWATCH_FLAG "yes"
else
  emit HALT_OVERWATCH_FLAG "no"
fi

# -------------------------------------------------------------------
# Last 5 shipped releases — git tags sorted by version (newest first),
# with a human-readable elapsed-time hint next to each tag. The tags are the
# project's own: its dev tree (pp_dev_tree_path, the repository
# pp_last_released_version reads LAST_RELEASED from) and its tag prefix, read
# locally only.
#
# Keys produced:
#   LAST_SHIPPED_1 .. LAST_SHIPPED_5  — semver tag name (e.g. "v0.21.28")
#   LAST_SHIPPED_AGO_1 .. _5         — elapsed time string (e.g. "2 min ago")
#   LAST_SHIPPED_NOTE                — why no tags could be read, or "":
#                                      "git tree not available: <path>" for
#                                      a missing tree or one that is not a
#                                      repository, "git tags could not be
#                                      read: <path>" when git tag fails
# When fewer than 5 tags exist the remaining slots are emitted as empty.
#
# Elapsed-time granularity (coarse-grained, no millisecond precision):
#   < 60 s        → "Ns ago"
#   < 3600 s      → "Nm ago"
#   < 86400 s     → "Nh ago"
#   >= 86400 s    → "Nd ago"
# -------------------------------------------------------------------
_shipped_tree="$(pp_dev_tree_path "$_resolved_project" 2>/dev/null)" || _shipped_tree=""
_shipped_out=""
_shipped_note=""
if [[ -z "$_shipped_tree" ]]; then
  _shipped_note="git tree not available: (dev tree path not configured for project ${_resolved_project})"
elif ! GIT_OPTIONAL_LOCKS=0 git -C "$_shipped_tree" rev-parse --git-dir >/dev/null 2>&1; then
  _shipped_note="git tree not available: ${_shipped_tree}"
elif _shipped_out="$(GIT_OPTIONAL_LOCKS=0 git -C "$_shipped_tree" tag --list "$_TAG_PATTERN" \
       --sort=-version:refname 2>/dev/null)"; then
  # Cut to the newest five after git has exited, so the status tested is git's.
  mapfile -t -n 5 _shipped_newest <<< "$_shipped_out"
  printf -v _shipped_out '%s\n' "${_shipped_newest[@]}"
  unset _shipped_newest
else
  _shipped_out=""
  _shipped_note="git tags could not be read: ${_shipped_tree}"
fi
emit LAST_SHIPPED_NOTE "$_shipped_note"
_now="$(date +%s)"
_shipped_idx=1
if [[ -n "$_shipped_out" ]]; then
  while IFS= read -r _tag; do
    [[ -z "$_tag" ]] && continue
    # Get the tagger/commit timestamp for this tag
    _tag_epoch="$(GIT_OPTIONAL_LOCKS=0 git -C "$_shipped_tree" log -1 --format="%ct" "$_tag" 2>/dev/null || echo "")"
    _ago=""
    if [[ -n "$_tag_epoch" ]] && [[ "$_tag_epoch" =~ ^[0-9]+$ ]]; then
      _diff=$(( _now - _tag_epoch ))
      if [[ $_diff -lt 60 ]]; then
        _ago="${_diff}s ago"
      elif [[ $_diff -lt 3600 ]]; then
        _ago="$(( _diff / 60 ))m ago"
      elif [[ $_diff -lt 86400 ]]; then
        _ago="$(( _diff / 3600 ))h ago"
      else
        _ago="$(( _diff / 86400 ))d ago"
      fi
    fi
    emit "LAST_SHIPPED_${_shipped_idx}" "$_tag"
    emit "LAST_SHIPPED_AGO_${_shipped_idx}" "$_ago"
    _shipped_idx=$(( _shipped_idx + 1 ))
  done <<< "$_shipped_out"
fi
# Pad empty slots up to 5
while [[ $_shipped_idx -le 5 ]]; do
  emit "LAST_SHIPPED_${_shipped_idx}" ""
  emit "LAST_SHIPPED_AGO_${_shipped_idx}" ""
  _shipped_idx=$(( _shipped_idx + 1 ))
done

# -------------------------------------------------------------------
# Task state counts, per-role queue counters, the working task and the last
# five done tasks -- one scan by pgai_agent_kanban.dashboard.task_counts,
# the same function the queue pane (show-queues.sh / GET /show-queues)
# reads its counters from. It prints the KEY=value lines emitted below.
# -------------------------------------------------------------------

METRICS="$(pp_run_ops pgai_agent_kanban.dashboard.task_counts "$TASKS_ROOT")"

# Emit all metrics from Python output
while IFS='=' read -r key val; do
  [[ -n "$key" ]] || continue
  emit "$key" "$val"
done <<< "$METRICS"
