#!/usr/bin/env bash
# team/scripts/lib/cm/release_record_once.sh
#
# Apply-once check for the records cm/release.sh appends to release-state.md
# after the tag: Step 12's post-writes (the Auto-Resolve Event, the Operator
# Override event, the Auto-Ship Events, the Campaign Spend Event) and Step
# 14's Push Lag Event. A run killed after one of those appends, but before
# release_close.sh's runner put its step on the close marker's finished
# list, runs that step again; each writer first asks this helper whether its
# own record for this version is already there, and writes only when it is
# not. The first write of an uninterrupted release is unchanged: the check
# prints nothing when the record is missing.
#
# Public entry point
# ------------------
#   cm_release_record_missing <release_state> <heading> <line>...
#       Status 0 when <release_state> holds no "## <heading>" section
#       carrying every <line> -- the caller writes its record. Status 1 when
#       one is already there, after one stdout line saying the record is not
#       appended again. A missing file has no record (status 0). Each <line>
#       is a line that makes the record this version's own, e.g.
#       "Version: v1.2.3"; pgai_agent_kanban.cm.release_state_records says
#       how lines compare. A reader that cannot run (no pp_run_ops.sh in
#       this tree, or the module exits other than 0 or 1) is a WARNING on
#       stderr and status 0, so the record is written as it was before this
#       check.
#
# Sourced by release_resolve.sh (and so by release_close.sh),
# release_ship_posture.sh and release_campaign_spend.sh, each below its own
# double-sourcing guard. Runs this tree's own pp_run_ops in a subshell, as
# read_md_field does, so a caller's pp_run_ops is neither used nor replaced.
# No inline Python: the check is a module.

# Guard against double-sourcing.
if declare -F cm_release_record_missing >/dev/null 2>&1; then
    return 0
fi

# This file's own directory, resolved once, now, while BASH_SOURCE[0] still
# names it relative to the directory it was opened from.
_CM_RELEASE_RECORD_ONCE_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

cm_release_record_missing() {
  local release_state="$1" heading="$2"
  shift 2
  local -a line_args=()
  local line
  for line in "$@"; do
    line_args+=(--line "$line")
  done
  local rc=3 ops="${_CM_RELEASE_RECORD_ONCE_DIR}/../pp_run_ops.sh"
  if [[ -f "$ops" ]]; then
    rc=0
    (
      # shellcheck source=../pp_run_ops.sh
      source "$ops" && pp_run_ops pgai_agent_kanban.cm.release_state_records has "$release_state" \
        --heading "$heading" "${line_args[@]}"
    ) || rc=$?
  fi
  case "$rc" in
    0)
      local shown
      shown="$(printf '%s; ' "$@")"
      echo "[cm-release] ${release_state} already holds this release's ## ${heading} (${shown%; }); not appended again."
      return 1
      ;;
    1) return 0 ;;
    *)
      echo "[cm-release] WARNING: could not check ${release_state} for an existing ## ${heading} (reader exit ${rc}); appending it." >&2
      return 0
      ;;
  esac
}
