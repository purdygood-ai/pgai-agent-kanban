#!/usr/bin/env bash
# halt_scope.sh — single-source halt scope detection for dashboard scripts.
#
# Provides six functions:
#
#   dashboard_halt_scope_projects <KANBAN_ROOT>
#   dashboard_halt_scope <KANBAN_ROOT> <PGAI_DEV_TREE_PATH> [<EXPLICIT_PROJECT>]
#   dashboard_halt_rows <KANBAN_ROOT> [<EXPLICIT_PROJECT>]
#   dashboard_halt_row_text <state> <scope> <described_event>
#   dashboard_halt_label   (dashboard_halt_scope rows on stdin)
#   dashboard_halt_describe_event <KANBAN_ROOT> <PGAI_DEV_TREE_PATH> <event>
#
# The <PGAI_DEV_TREE_PATH> argument holds its place for existing callers and
# is not read: every Python helper here resolves from <KANBAN_ROOT>'s install
# (lib/helper_resolver.sh), never from a dev tree.
#
# dashboard_halt_scope_projects — the one project list every halt reader uses.
# -----------------------------------------------------------------------
# Prints one project name per line: each project projects.cfg registers
# (projects_cfg_list, the registry the wake runs) that has a folder under
# $KANBAN_ROOT/projects/, in projects/*/ glob (alphabetical) order. A folder
# projects.cfg does not register is not listed: the wake never runs it, so
# a HALT inside it stops nothing. When projects.cfg lists no project at all
# (absent or empty -- a single-project install), every projects/*/ folder
# is listed instead. The status bar, the fleet header, the drill header,
# status-right.sh, attention.sh and data.sh's HALT_SUMMARY all build their
# scopes from this list, so no two of them disagree about the same file.
#
# dashboard_halt_scope — FULL ENUMERATION, not first-wins.
# -----------------------------------------------------------------------
# Writes ZERO OR MORE lines to stdout, one per stop in force (a project with
# a HALT and a pending HALT-AFTER gets two lines, the halted one first), or
# one unknown line per scope that could not be read, each a tab-separated
# triple:
#
#   state<TAB>scope<TAB>event
#
# Tokens:
#   state  — "halted" | "draining" | "unknown" (the scope's probe failed or
#            printed something unreadable -- never read as "normal")
#   scope  — "GLOBAL" | <project_name>   (the project's own directory name —
#            SOP-core.md vocabulary exactly; never the placeholder word
#            "PROJECT")
#   event  — the raw halt/halt-after event token (e.g. "rc", "rc:v2.9.15"),
#            or "" when no event was recorded
#
# When NOTHING is active anywhere, exactly one line is printed:
#
#   normal<TAB><TAB>
#
# Detection (every call checks ALL of the following — no early return):
#   1. Global kanban root ($KANBAN_ROOT/HALT) — GLOBAL scope, one file test.
#      Always checked, regardless of EXPLICIT_PROJECT. HALT-AFTER is for one
#      project: a $KANBAN_ROOT/HALT-AFTER is not a stop and gives no row.
#   2. Per-project directories ($KANBAN_ROOT/projects/<name>/HALT[AFTER]),
#      checked via halt_state.py (one call per scope) when available;
#      file-existence fallback otherwise:
#      a. When EXPLICIT_PROJECT is non-empty: check only that project.
#      b. When EXPLICIT_PROJECT is empty: every project
#         dashboard_halt_scope_projects lists, in its (alphabetical) order.
#      Scope is the project directory basename (i.e. project name).
#
# GLOBAL and one or more per-project sentinels MAY all be active
# simultaneously — every active line is emitted. This is the whole point:
# an operator must see a global HALT and a project's own HALT-AFTER at the
# same time, and a project's HALT and the HALT-AFTER pending beside it,
# never just the first one a first-wins search happened to find.
#
# Usage from callers (loop over every active row — do not assume one line):
#   while IFS=$'\t' read -r _hs_state _hs_scope _hs_event; do
#       [[ "$_hs_state" == "normal" ]] && continue
#       # ... compose one display segment per (state, scope, event) ...
#   done < <(dashboard_halt_scope "$KANBAN_ROOT" "$PGAI_DEV_TREE_PATH" "${_EXPLICIT_PROJECT:-}")
#
# Callers then compose display strings (scope is the literal word GLOBAL or
# the literal project name — never a generic placeholder):
#   halted   + GLOBAL     → "HALT GLOBAL"
#   halted   + <project>  → "HALT <project>"
#   draining + <project>  → "HALT-AFTER <project> <described-event>"
#   unknown  + <scope>    → "HALT <scope>: unknown"
#   nothing active        → no halt display at all (no "normal" line ever
#                            rendered — the empty display IS the "normal"
#                            signal)
#
# dashboard_halt_rows — the status bar's own reader, for the other panes.
# -----------------------------------------------------------------------
# Runs the one "pgai_agent_kanban.dashboard.status_line facts" call the
# status bar (status-bottom.sh) makes, over GLOBAL and either the one
# EXPLICIT_PROJECT or every dashboard_halt_scope_projects project, and
# prints the same rows the bar renders, tab-separated:
#
#   state<TAB>scope<TAB>described_event
#
# state is "halted", "draining" or "unknown" (that scope could not be
# read); described_event is the draining token already in words
# ("until v1.2.3", "coder"), "" otherwise. Nothing active
# prints the one line "normal<TAB><TAB>". A facts call that did not print
# its "approvals" line (the call failed) prints the one line
# "unknown<TAB><TAB>": the state was not read, and no pane may show it as
# off. One Python start per call, whatever the number of scopes.
#
# dashboard_halt_row_text — the plain text of one row, as the bar words it:
#   halted   + S  → "HALT S"
#   draining + S  → "HALT-AFTER S[ <described_event>]"
#   unknown  + "" → "HALT: unknown";  unknown + S → "HALT S: unknown"
#   normal        → ""
#
# dashboard_halt_label — every dashboard_halt_scope row summarised in one
# label (the attention pane's [HALT:...]), by the window 0 header's
# precedence; see its own header comment below.
#
# dashboard_halt_describe_event — the one shared "until vX.Y.Z" describer.
# -----------------------------------------------------------------------
# See its own header comment below. Every caller that renders a draining
# event token calls this instead of locally formatting "until <version>" —
# the literal phrase is composed in exactly one place in the tree:
# pgai_agent_kanban.halt_after.token.describe_token.
#
# This function is the single decision point for halt scope in scripts/dashboard/.
# Do not add a fourth private halt-detection ladder to any sibling script.
#
# Constraints:
#   - MUST NOT modify halt_state.py or any chain-execution code path.
#   - MUST NOT change data.sh's emitted key names.
#   - All tmux verification sessions MUST use a private socket (tmux -L <private>).

# Source the shared Python-helper resolver (live-install-first probe order).
# Guard against double-sourcing via PGAI_HELPER_RESOLVER_LOADED sentinel.
if [[ -z "${PGAI_HELPER_RESOLVER_LOADED:-}" ]]; then
    _dhs_self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    # shellcheck source=helper_resolver.sh
    source "${_dhs_self_dir}/helper_resolver.sh"
    PGAI_HELPER_RESOLVER_LOADED=1
    unset _dhs_self_dir
fi

# Source pp_run_ops, the cwd-independent bridge to pgai_agent_kanban modules
# that dashboard_halt_describe_event reaches the token describer through.
# Skipped when a caller already loaded it; sourced by absolute path so the
# helper can locate its own tree whatever the caller's working directory.
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=../../lib/pp_run_ops.sh
    source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../../lib" && pwd)/pp_run_ops.sh"
fi

# Source projects_cfg_list (the registry the wake runs), unless the caller
# already loaded it; by absolute path, as pp_run_ops.sh above.
if ! declare -F projects_cfg_list >/dev/null 2>&1; then
    # shellcheck source=../../lib/projects.sh
    source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../../lib" && pwd)/projects.sh"
fi

# ---------------------------------------------------------------------------
# dashboard_halt_scope_projects <KANBAN_ROOT>
# See the file header: the one project list every dashboard halt reader
# builds its scopes from. Always returns 0.
# ---------------------------------------------------------------------------
dashboard_halt_scope_projects() {
    local _dsp_root="$1"
    local -A _dsp_registered=()
    local _dsp_name _dsp_dir _dsp_any=0
    while IFS= read -r _dsp_name; do
        [[ -z "$_dsp_name" ]] && continue
        _dsp_registered["$_dsp_name"]=1
        _dsp_any=1
    done < <(KANBAN_ROOT="$_dsp_root" projects_cfg_list 2>/dev/null || true)

    for _dsp_dir in "${_dsp_root}/projects"/*/; do
        [[ -d "$_dsp_dir" ]] || continue
        _dsp_name="${_dsp_dir%/}"
        _dsp_name="${_dsp_name##*/}"
        if [[ "$_dsp_any" -eq 0 || -n "${_dsp_registered[$_dsp_name]:-}" ]]; then
            printf '%s\n' "$_dsp_name"
        fi
    done
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_halt_rows <KANBAN_ROOT> [<EXPLICIT_PROJECT>]
# See the file header. Always returns 0.
# ---------------------------------------------------------------------------
dashboard_halt_rows() {
    local _dhr_root="$1" _dhr_explicit="${2:-}"
    local _dhr_sep=$'\x1f'
    local -a _dhr_args=(--halt-scope GLOBAL "$_dhr_root")
    local _dhr_proj
    if [[ -n "$_dhr_explicit" ]]; then
        _dhr_args+=(--halt-scope "$_dhr_explicit" "${_dhr_root}/projects/${_dhr_explicit}")
    else
        while IFS= read -r _dhr_proj; do
            [[ -z "$_dhr_proj" ]] && continue
            _dhr_args+=(--halt-scope "$_dhr_proj" "${_dhr_root}/projects/${_dhr_proj}")
        done < <(dashboard_halt_scope_projects "$_dhr_root")
    fi

    local _dhr_facts
    _dhr_facts="$(pp_run_ops pgai_agent_kanban.dashboard.status_line facts "$_dhr_root" "${_dhr_args[@]}" 2>/dev/null)" \
        || _dhr_facts=""
    if [[ $'\n'"$_dhr_facts" != *$'\n'"approvals${_dhr_sep}"* ]]; then
        printf 'unknown\t\t\n'
        return 0
    fi

    local _dhr_kind _dhr_state _dhr_scope _dhr_described _dhr_emitted=0
    while IFS="$_dhr_sep" read -r _dhr_kind _dhr_state _dhr_scope _dhr_described; do
        [[ "$_dhr_kind" == "halt" && -n "$_dhr_scope" ]] || continue
        [[ "$_dhr_state" == "halted" || "$_dhr_state" == "draining" || "$_dhr_state" == "unknown" ]] || continue
        printf '%s\t%s\t%s\n' "$_dhr_state" "$_dhr_scope" "$_dhr_described"
        _dhr_emitted=1
    done <<< "$_dhr_facts"
    [[ "$_dhr_emitted" -eq 1 ]] || printf 'normal\t\t\n'
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_halt_row_text <state> <scope> <described_event>
# See the file header. Prints no trailing newline; always returns 0.
# ---------------------------------------------------------------------------
dashboard_halt_row_text() {
    local _dht_state="$1" _dht_scope="${2:-}" _dht_described="${3:-}"
    case "$_dht_state" in
        halted)   printf 'HALT %s' "$_dht_scope" ;;
        draining) printf 'HALT-AFTER %s%s' "$_dht_scope" "${_dht_described:+ ${_dht_described}}" ;;
        unknown)
            if [[ -n "$_dht_scope" ]]; then
                printf 'HALT %s: unknown' "$_dht_scope"
            else
                printf 'HALT: unknown'
            fi
            ;;
    esac
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_halt_label
# Reads dashboard_halt_scope rows (state<TAB>scope<TAB>event) on stdin and
# prints, with no trailing newline, the one label that summarises them all,
# by the window 0 header's precedence (fleet_halt, main_window.py):
#   any unknown row        -> "unknown"
#   halted GLOBAL          -> "HALT GLOBAL"
#   any project halted     -> "HALT PROJECT"
#   one project draining   -> "HALT-AFTER PROJECT[ <event>]"
#   projects draining      -> "HALT-AFTER PROJECT"
#   nothing active         -> "off"
# The attention pane's [HALT:...] label. Always returns 0.
# ---------------------------------------------------------------------------
dashboard_halt_label() {
    local _dhl_state _dhl_scope _dhl_event
    local _dhl_unknown=0 _dhl_global_halt=0 _dhl_project_halt=0
    local _dhl_drains=0 _dhl_drain_event=""
    while IFS=$'\t' read -r _dhl_state _dhl_scope _dhl_event; do
        case "$_dhl_state" in
            unknown) _dhl_unknown=1 ;;
            halted)
                if [[ "$_dhl_scope" == "GLOBAL" ]]; then
                    _dhl_global_halt=1
                elif [[ -n "$_dhl_scope" ]]; then
                    _dhl_project_halt=1
                fi
                ;;
            draining)
                if [[ -n "$_dhl_scope" && "$_dhl_scope" != "GLOBAL" ]]; then
                    _dhl_drains=$(( _dhl_drains + 1 ))
                    _dhl_drain_event="$_dhl_event"
                fi
                ;;
        esac
    done
    if [[ "$_dhl_unknown" -eq 1 ]]; then
        printf 'unknown'
    elif [[ "$_dhl_global_halt" -eq 1 ]]; then
        printf 'HALT GLOBAL'
    elif [[ "$_dhl_project_halt" -eq 1 ]]; then
        printf 'HALT PROJECT'
    elif [[ "$_dhl_drains" -eq 1 ]]; then
        printf 'HALT-AFTER PROJECT%s' "${_dhl_drain_event:+ ${_dhl_drain_event}}"
    elif [[ "$_dhl_drains" -gt 1 ]]; then
        printf 'HALT-AFTER PROJECT'
    else
        printf 'off'
    fi
    return 0
}

# ---------------------------------------------------------------------------
# _dhs_check_scope_python <hs_py> <hs_team> <root> <scope_name>
#
# Checks one root directory via halt_state.py (one call) and prints a
# "state<TAB>scope<TAB>event" line for each stop it lists -- the halted one
# first. A run that fails, prints nothing, or prints a state it does not
# define, prints the one line "unknown<TAB>scope<TAB>" -- an unread state is
# never reported as normal. Prints nothing and returns 1 when normal or the
# root does not exist.
# ---------------------------------------------------------------------------
_dhs_check_scope_python() {
    local _dcs_hs_py="$1" _dcs_hs_team="$2" _dcs_root="$3" _dcs_scope="$4"
    [[ -d "$_dcs_root" ]] || return 1

    local _dcs_raw _dcs_state _dcs_event _dcs_rows=""
    _dcs_raw="$(PYTHONPATH="$_dcs_hs_team" python3 "$_dcs_hs_py" "$_dcs_root" 2>/dev/null)" || _dcs_raw=""
    while IFS=$'\t' read -r _dcs_state _dcs_event; do
        [[ "$_dcs_event" == "None" ]] && _dcs_event=""
        case "$_dcs_state" in
            halted|draining) _dcs_rows+="${_dcs_state}"$'\t'"${_dcs_scope}"$'\t'"${_dcs_event}"$'\n' ;;
            normal) ;;
            *) _dcs_rows=""; _dcs_raw=""; break ;;
        esac
    done <<< "$_dcs_raw"
    if [[ -z "$_dcs_raw" ]]; then
        printf 'unknown\t%s\t\n' "$_dcs_scope"
        return 0
    fi
    [[ -n "$_dcs_rows" ]] || return 1
    printf '%s' "$_dcs_rows"
    return 0
}

# ---------------------------------------------------------------------------
# _dhs_check_scope_files <root> <scope_name>
#
# Fallback when halt_state.py is unavailable — plain file-existence checks,
# a HALT line first and then a HALT-AFTER line, each when its file exists.
# Same output contract as _dhs_check_scope_python above.
# ---------------------------------------------------------------------------
_dhs_check_scope_files() {
    local _dcf_root="$1" _dcf_scope="$2" _dcf_found=1

    if [[ -f "${_dcf_root}/HALT" ]]; then
        printf 'halted\t%s\t\n' "$_dcf_scope"
        _dcf_found=0
    fi
    if [[ -f "${_dcf_root}/HALT-AFTER" ]]; then
        local _dcf_content
        _dcf_content="$(head -1 "${_dcf_root}/HALT-AFTER" 2>/dev/null | tr -d '[:space:]')"
        printf 'draining\t%s\t%s\n' "$_dcf_scope" "$_dcf_content"
        _dcf_found=0
    fi
    return "$_dcf_found"
}

# ---------------------------------------------------------------------------
# dashboard_halt_scope <KANBAN_ROOT> <PGAI_DEV_TREE_PATH> [<EXPLICIT_PROJECT>]
# See the file header for the full contract.
# ---------------------------------------------------------------------------
dashboard_halt_scope() {
    local _dhs_kanban_root="$1"
    # $2 (PGAI_DEV_TREE_PATH) is positional only; see the file header.
    local _dhs_explicit_proj="${3:-}"

    # Resolve halt_state.py from the install through the shared helper resolver.
    local _dhs_hs_py
    _dhs_hs_py="$(resolve_dashboard_helper "$_dhs_kanban_root" "dashboard/halt_state.py")"
    local _dhs_use_python=0
    local _dhs_hs_team=""
    if [[ -n "$_dhs_hs_py" && -f "$_dhs_hs_py" ]]; then
        # Derive team/ directory from the resolved halt_state.py path for PYTHONPATH.
        # halt_state.py lives at <anchor>/pgai_agent_kanban/dashboard/halt_state.py;
        # three dirname calls yield <anchor>.  The PYTHONPATH must be the parent of
        # pgai_agent_kanban/, i.e. <anchor>, so Python can import pgai_agent_kanban.*.
        _dhs_hs_team="$(dirname "$(dirname "$(dirname "$_dhs_hs_py")")")"
        _dhs_use_python=1
    fi

    local _dhs_emitted=0
    local _dhs_out

    # --- Step 1: global kanban root (GLOBAL scope) — ALWAYS checked ---
    # The root HALT alone: a HALT-AFTER at the kanban root is not a stop.
    #
    # Every capture below is followed by "|| true": _dhs_check_scope_python
    # / _dhs_check_scope_files return 1 (with no output) for the extremely
    # common "this scope is not active" case. That is a normal, expected
    # result here, not an error -- but a bare "var=$(cmd)" assignment whose
    # command exits non-zero WILL trip errexit in any caller that invoked
    # dashboard_halt_scope from a "set -e" context (show-header.sh,
    # attention.sh). Without "|| true" a single non-halted scope partway
    # through the enumeration silently aborts the whole function inside its
    # <(...)  process-substitution subshell -- every scope after it (and
    # even the final "normal" fallback line) never gets checked, which is
    # the opposite of "full enumeration". "|| true" makes a "not active"
    # result a normal, zero-exit-status outcome so the loop below always
    # runs to completion regardless of the caller's own shell options.
    if [[ -f "${_dhs_kanban_root}/HALT" ]]; then
        printf 'halted\tGLOBAL\t\n'
        _dhs_emitted=1
    fi

    # --- Step 2: per-project roots (scope = actual project name) ---
    if [[ -n "$_dhs_explicit_proj" ]]; then
        # Explicit project: check only that one.
        local _dhs_proj_root="${_dhs_kanban_root}/projects/${_dhs_explicit_proj}"
        if [[ "$_dhs_use_python" -eq 1 ]]; then
            _dhs_out="$(_dhs_check_scope_python "$_dhs_hs_py" "$_dhs_hs_team" "$_dhs_proj_root" "$_dhs_explicit_proj" || true)"
        else
            if [[ -d "$_dhs_proj_root" ]]; then
                _dhs_out="$(_dhs_check_scope_files "$_dhs_proj_root" "$_dhs_explicit_proj" || true)"
            else
                _dhs_out=""
            fi
        fi
        if [[ -n "$_dhs_out" ]]; then
            printf '%s\n' "$_dhs_out"
            _dhs_emitted=1
        fi
    else
        # No explicit project: every project in the one halt-scope list
        # (dashboard_halt_scope_projects -- alphabetical, deterministic
        # emission order).
        local _dhs_proj_dir _dhs_proj_name
        while IFS= read -r _dhs_proj_name; do
            [[ -z "$_dhs_proj_name" ]] && continue
            _dhs_proj_dir="${_dhs_kanban_root}/projects/${_dhs_proj_name}"
            if [[ "$_dhs_use_python" -eq 1 ]]; then
                _dhs_out="$(_dhs_check_scope_python "$_dhs_hs_py" "$_dhs_hs_team" "$_dhs_proj_dir" "$_dhs_proj_name" || true)"
            else
                _dhs_out="$(_dhs_check_scope_files "$_dhs_proj_dir" "$_dhs_proj_name" || true)"
            fi
            if [[ -n "$_dhs_out" ]]; then
                printf '%s\n' "$_dhs_out"
                _dhs_emitted=1
            fi
        done < <(dashboard_halt_scope_projects "$_dhs_kanban_root")
    fi

    if [[ "$_dhs_emitted" -eq 0 ]]; then
        printf 'normal\t\t\n'
    fi
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_halt_describe_event <KANBAN_ROOT> <PGAI_DEV_TREE_PATH> <event>
#
# Renders a raw halt-after event token as operator-facing text through the
# ONE shared definition of "what does this token mean" —
# pgai_agent_kanban.halt_after.token.describe_token. A version-pinned token
# ("rc:vX.Y.Z") renders as "until vX.Y.Z"; every other token (the bare "rc",
# or a role token such as "coder") renders unchanged.
#
# This is the single call site every dashboard renderer (status-bottom.sh,
# status-right.sh, show-header.sh) uses for this — none of them locally
# compose the "until " phrase themselves. why.sh --details' posture section
# (pgai_agent_kanban.ops.verdict) calls the same shared function, so the
# phrase is composed in exactly one place in the tree
# (pgai_agent_kanban/halt_after/token.py).
#
# Falls back to the raw token unchanged when python3 or the module is
# unavailable — matches halt_state.py's own fallback doctrine above (never
# refuse the render over an optional dependency).
#
# An empty <event> prints an empty string (no-op) — callers only need to
# call this for a "draining" row whose event is non-empty.
# ---------------------------------------------------------------------------
dashboard_halt_describe_event() {
    local _dhd_kanban_root="$1"
    # $2 (PGAI_DEV_TREE_PATH) is positional only; see the file header.
    local _dhd_event="${3:-}"

    if [[ -z "$_dhd_event" ]]; then
        printf ''
        return 0
    fi

    local _dhd_token_py
    _dhd_token_py="$(resolve_dashboard_helper "$_dhd_kanban_root" "halt_after/token.py")"
    if [[ -z "$_dhd_token_py" || ! -f "$_dhd_token_py" ]]; then
        printf '%s' "$_dhd_event"
        return 0
    fi

    local _dhd_token_team
    _dhd_token_team="$(dirname "$(dirname "$(dirname "$_dhd_token_py")")")"
    # The resolved anchor goes first on PYTHONPATH, so pp_run_ops imports the
    # describer from the same tree token.py was found in.
    PYTHONPATH="$_dhd_token_team" pp_run_ops pgai_agent_kanban.halt_after.describe describe "$_dhd_event" 2>/dev/null \
        || printf '%s' "$_dhd_event"
}
