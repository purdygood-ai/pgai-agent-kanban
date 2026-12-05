#!/usr/bin/env bash
# helper_resolver.sh — single-source Python-helper resolver for dashboard scripts.
#
# Provides one function:
#
#   resolve_dashboard_helper <kanban_root> <rel_path>
#
# Prints $kanban_root/pgai_agent_kanban/<rel_path> when that file exists:
# the install's own copy, which install.sh deposits. Nothing else is probed.
# A dev tree is data to the running dashboard, never code it runs, so a
# helper missing from the install is reported, not found elsewhere: stdout
# stays empty and stderr carries one line naming the missing install path.
#
# The legacy three-argument form <kanban_root> <dev_tree_path> <rel_path> is
# still accepted; its middle argument is ignored.
#
# Every call for a missing helper prints its notice. A script run by a pane
# that resolves the same helper itself (data.sh under show-header.sh) is run
# with PGAI_DASHBOARD_HELPER_NOTICE=quiet, leaving the one notice to the pane.
#
# This function is the single decision point for Python-helper resolution in
# scripts/dashboard/.  Do not add per-script probe logic to any sibling script.
#
# Callers source this file and call the function:
#
#   source "${SCRIPT_DIR}/lib/helper_resolver.sh"
#   _MY_PY="$(resolve_dashboard_helper "$KANBAN_ROOT" "dashboard/my_helper.py")"
#   if [[ -n "$_MY_PY" ]]; then
#       python3 "$_MY_PY" ...
#   fi
#
# Exit codes: always 0.  A missing helper is signalled by empty stdout.

resolve_dashboard_helper() {
    local _rdh_kanban_root="$1"
    local _rdh_rel="${2:-}"
    # Legacy form: <kanban_root> <dev_tree_path> <rel_path>.
    [[ $# -ge 3 ]] && _rdh_rel="$3"

    local _rdh_live="${_rdh_kanban_root}/pgai_agent_kanban/${_rdh_rel}"
    if [[ -f "$_rdh_live" ]]; then
        printf '%s\n' "$_rdh_live"
        return 0
    fi

    if [[ "${PGAI_DASHBOARD_HELPER_NOTICE:-}" != "quiet" ]]; then
        printf 'dashboard: helper missing from the install: %s (run install.sh to restore it)\n' \
            "$_rdh_live" >&2
    fi
    printf ''
    return 0
}
