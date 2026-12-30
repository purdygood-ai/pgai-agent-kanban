#!/usr/bin/env bash
# status-bottom.sh
# Renderer for the dashboard's bottom status line — emits the bottom-line
# status string. create.sh does not run it from a tmux #() job: one
# background loop (status-bottom-loop.sh) runs it on the refresh cadence
# while a client is attached and stores the line in the session's
# @pgai_status_bottom option, which status-format[2] reads with no fork.
#
# Usage:
#   status-bottom.sh [--tmux-format] <KANBAN_ROOT> [<PROJECT_NAME>]
#   status-bottom.sh -h|--help   (print this usage and exit 0)
#
#   KANBAN_ROOT    Path to the live kanban install directory.
#                  Defaults to $PGAI_AGENT_KANBAN_ROOT_PATH, else read from
#                  this install's shell-env.
#   PROJECT_NAME   Optional project name override.  When omitted the global
#                  bar renders install-global info only.
#                  When supplied (e.g. from a per-project drill window), the
#                  bar also renders <project>:<version> | workflow:<type> for
#                  that specific project.
#   --tmux-format  Print the line for an option tmux expands with #{T:...}
#                  (status-format "#{T:@pgai_status_bottom}") instead of
#                  the finished text.  May appear anywhere on the command
#                  line.  It changes three things and nothing else:
#                    - the clock is written as its strftime form
#                      (%a %Y-%m-%dT%H:%M:%S), so tmux fills in the date and
#                      time when it draws the bar (the tmux server's local
#                      time);
#                    - every other % is doubled (%%), so strftime prints it
#                      as one %;
#                    - every # that comes from text (a project name, a HALT
#                      scope or event, a deferral path, a version, the
#                      workflow type, a glyph) is escaped, a #[ from text
#                      included, so no text becomes a #() job, a #{} format
#                      or a #[] style; only this renderer's own #[...]
#                      style markup stays live.  Once tmux has expanded and
#                      drawn it, the bar reads exactly as the text does.
#                  The width budget below is applied to the expanded line,
#                  so the flag keeps and drops the same segments as the
#                  plain line.  Without the flag the output is the finished
#                  text, unchanged.
#
# Output (single line, no trailing newline):
#
#   Global bar (PROJECT_NAME not supplied):
#     Normal:   📝 v<version> | 🟢 PM:auto | 📅 <day> <YYYY-MM-DD>T<HH:MM:SS>  (rich mode)
#               v<version> | PM:auto | <day> <YYYY-MM-DD>T<HH:MM:SS>                (NO_COLOR/dumb)
#     Draining: 📝 v<version> | 🟢 PM:auto | ⚠️ HALT-AFTER <proj> <event> | 📅 <day> <YYYY-MM-DD>T<HH:MM:SS>
#     Halted:   📝 v<version> | 🟢 PM:auto | 🛑 HALT GLOBAL | 📅 <day> <YYYY-MM-DD>T<HH:MM:SS>
#     Pending:  📝 v<version> | 🟢 PM:auto | ✋ APPROVAL(n) | 📅 <day> <YYYY-MM-DD>T<HH:MM:SS>
#     Deferring: 📝 v<version> | 🟢 PM:auto | ✋ DEFER <proj> <=low until vX.Y.Z (2 waiting) | 📅 <day> <YYYY-MM-DD>T<HH:MM:SS>
#               one DEFER segment per deferral scope in force — GLOBAL for a
#               kanban.cfg or root-campaign deferral, then each project whose
#               own settings defer its bugs — shown even at (0 waiting)
#     Simultaneous (a global HALT, a project's own HALT-AFTER, and a
#     project's own deferral all in force at once — every flag renders,
#     none suppresses another):
#               📝 v<version> | 🟢 PM:auto | 🛑 HALT GLOBAL | ⚠️ HALT-AFTER <proj> until vX.Y.Z | ✋ DEFER <proj> <=low (3 waiting) | 📅 <day> <YYYY-MM-DD>T<HH:MM:SS>
#
#   Per-project bar (PROJECT_NAME supplied):
#     Normal:   📝 v<ver> | 📝 <proj>:<ver> | workflow:<type> | 🟢 PM:auto | 📅 <day> <YYYY-MM-DD>T<HH:MM:SS>
#     (NO_COLOR/dumb forms are unchanged from pre-glyph baseline)
#
#   Glyphs are rendered in rich mode only; NO_COLOR / TERM=dumb output is
#   byte-identical to the pre-glyph baseline.  Glyph literals live exclusively
#   in team/scripts/lib/status_glyphs.sh (sourced below).
#
#   <version> is the live install's ${KANBAN_ROOT}/VERSION file content (D2 fix).
#
# HALT / HALT-AFTER — FULL ENUMERATION, not first-wins.
#   Every currently-active halt scope — the global kanban-root sentinel AND
#   every project with its own active sentinel — is reported by the one
#   pgai_agent_kanban.dashboard.status_line call below, which reads each
#   scope with the same compute_halt_state the shared halt-scope helper
#   (lib/halt_scope.sh) uses.  This script renders ONE segment per active
#   scope, in the order it passes the scopes: GLOBAL first, then projects
#   in the order lib/halt_scope.sh's dashboard_halt_scope_projects lists
#   them (the registered projects, alphabetical).  A global HALT and a project's own HALT-AFTER
#   are not mutually exclusive on the board: both render, each naming its
#   own scope.  The scope word is the SOP vocabulary exactly — "GLOBAL" for
#   the kanban-root sentinel, or the literal project name for a per-project
#   sentinel — never a generic placeholder.
#   A draining segment's event token is put into words by describe_token
#   (pgai_agent_kanban/halt_after/token.py) — the one shared "until vX.Y.Z"
#   describer for a version-pinned HALT-AFTER token; every other token
#   renders unchanged.
#   Segment order (fixed, deterministic across repeated renders of the same
#   state): info segments (version/project/workflow/PM), then every active
#   HALT/HALT-AFTER segment (GLOBAL first, then projects alphabetically),
#   then APPROVAL, then DEFER (global bar; GLOBAL first, then projects
#   alphabetically) or BUGS DEFERRED (drill bar), then the timestamp last.
#
# Color mode:
#   USE_COLOR (default): each HALT/HALT-AFTER segment rendered in tmux
#     native #[fg=red] / #[fg=yellow] / #[default] markup so tmux interprets
#     the color instead of displaying raw ANSI escape sequences.  APPROVAL
#     indicator rendered in tmux native #[fg=yellow] markup.
#   NO_COLOR / TERM=dumb: bracketed text marker per segment —
#     [HALT GLOBAL] / [HALT <project>] or
#     [HALT-AFTER:<project> <event>]; APPROVAL marker as [APPROVAL(n)].
#     The NO_COLOR form carries exactly the same set of segments as the
#     rich form — color mode never drops a segment the rich form would
#     have shown.
#   When no halt files exist anywhere, no halt segment is rendered at all.
#   When the facts call fails (prints no "approvals" line), one
#   "HALT: unknown" segment renders instead ([HALT: unknown] under
#   NO_COLOR) and each DEFER segment's count reads "(? waiting)". A scope
#   whose stops cannot be read renders "HALT <scope>: unknown".
#   When no pending approvals exist the APPROVAL segment is omitted.
#
# Width budget / truncation rule (PGAI_DASHBOARD_STATUS_MAX_WIDTH, else
# kanban.cfg [dashboard] status_max_width, default 320 characters): if the assembled line would exceed the budget, DROPPABLE
# (informational) segments are removed one at a time, starting from the
# RIGHTMOST droppable segment and working left, re-measuring after each
# removal, until the line fits or no droppable segment remains.  PROTECTED
# segments — every HALT/HALT-AFTER row, APPROVAL, and DEFER/BUGS DEFERRED — are
# NEVER removed by this rule: an active flag is never hidden to make room
# for the clock or the version string.  See _dsb_push_segment below for how
# each segment is marked protected (flag) vs. droppable (informational).
#
# Approval detection: scans $KANBAN_ROOT/projects/*/tasks/HUMAN-APPROVE-*/status.md
#   for tasks whose State field is WAITING or BACKLOG.  Cross-project scan.
#
# The facts in one Python call per render: the halt scopes, the approval count and the
#   deferred-bug counts all come from one
#   "pgai_agent_kanban.dashboard.status_line facts" call (through
#   pp_run_ops); the deferral posture itself is resolved first by
#   lib/defer_scope.sh's dashboard_defer_scopes (one Python process for
#   every scope on the global bar), which reads no bug file.
#
# Sources read (all optional — fallback values used if missing or unreadable):
#   $KANBAN_ROOT/VERSION                              — deployed version
#   $KANBAN_ROOT/projects/<PROJECT_NAME>/project.cfg  — workflow_type (falls back to PROJECT.cfg for legacy installs)
#   $KANBAN_ROOT/HALT                                 — global halt sentinel (a root HALT-AFTER is ignored)
#   $KANBAN_ROOT/projects/<name>/HALT[AFTER]          — per-project halt sentinels (every registered project, not just PROJECT_NAME)
#   $KANBAN_ROOT/bashrc, env, kanban.cfg              — PGAI_KANBAN_PM_MODE env var
#
# Truncation:
#   Project names longer than 20 characters are truncated to 20 chars with
#   an appended ellipsis ("...").  See "Width budget / truncation rule"
#   above for the separate whole-line width budget.
#
# Exit codes:
#   0   Rendered a line: missing sources produce fallback values. -h/--help
#       also exits 0 after printing this usage.
#   1   The root prelude (lib/env_bootstrap.sh) refused, e.g. a --kanban-root
#       with no directory after it; nothing is rendered.

set -uo pipefail
# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

# ---------------------------------------------------------------------------
# Arguments
# --tmux-format is taken out wherever it appears; the rest stay positional.
# ---------------------------------------------------------------------------
_DSB_TMUX_FORMAT=false
_dsb_args=()
for _dsb_arg in "$@"; do
    if [[ "$_dsb_arg" == "--tmux-format" ]]; then
        _DSB_TMUX_FORMAT=true
    else
        _dsb_args+=("$_dsb_arg")
    fi
done
set -- ${_dsb_args[@]+"${_dsb_args[@]}"}
unset _dsb_arg _dsb_args

KANBAN_ROOT="${1:-${PGAI_AGENT_KANBAN_ROOT_PATH}}"
PROJECT_NAME="${2:-}"
# Track whether an explicit project name was provided.  When PROJECT_NAME is
# empty here (not provided as $2), HALT detection will scan all project roots.
# When PROJECT_NAME is explicit, HALT detection is scoped to that project only.
_DSB_EXPLICIT_PROJECT="${2:+yes}"

# ---------------------------------------------------------------------------
# Source optional config files so env-file variables (e.g. PGAI_KANBAN_PM_MODE)
# are available in fresh subshells (tmux status-format[1] #() syntax).
# ---------------------------------------------------------------------------
[[ -f "$KANBAN_ROOT/bashrc" ]]                 && source "$KANBAN_ROOT/bashrc"              2>/dev/null || true
[[ -f "$KANBAN_ROOT/env" ]]                    && source "$KANBAN_ROOT/env"                 2>/dev/null || true
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT" 2>/dev/null || true
# Source: kanban.cfg [paths] — INI format replaces legacy config.cfg
# Source ini_parser.sh for read_ini (project_paths.sh not available here).
# Source project_paths.sh and projects.sh for projects_cfg_list (project name resolution).
_DSB_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
[[ -f "${_DSB_SCRIPT_DIR}/../lib/ini_parser.sh" ]]    && source "${_DSB_SCRIPT_DIR}/../lib/ini_parser.sh"
[[ -f "${_DSB_SCRIPT_DIR}/../lib/project_paths.sh" ]] && source "${_DSB_SCRIPT_DIR}/../lib/project_paths.sh"
[[ -f "${_DSB_SCRIPT_DIR}/../lib/projects.sh" ]]      && source "${_DSB_SCRIPT_DIR}/../lib/projects.sh"
# Local-only render guard: this is a dashboard render path, so
# pp_last_released_version below (PROJECT_VERSION resolution) must never
# perform a network git fetch.
export PGAI_GIT_LOCAL_ONLY=1
# Source shared deferral-posture scope helper (single decision point for the
# BUGS DEFERRED segment — resolves through team/scripts/lib/defer_posture.sh,
# never re-derives its precedence here). It also sources pp_run_ops.sh, the
# cwd-independent package-module runner (pp_run_ops) used below.
source "${_DSB_SCRIPT_DIR}/lib/defer_scope.sh"
# Source the shared halt-scope helper for dashboard_halt_scope_projects (the
# one project list every halt reader builds its scopes from) and
# dashboard_halt_row_text (the unknown segment's wording).
# shellcheck source=lib/halt_scope.sh
source "${_DSB_SCRIPT_DIR}/lib/halt_scope.sh"
# Source shared version helper (single tier-order decision point)
# shellcheck source=lib/version.sh
source "${_DSB_SCRIPT_DIR}/lib/version.sh"
# shellcheck source=lib/dev_tree.sh
source "${_DSB_SCRIPT_DIR}/../lib/dev_tree.sh"
# Source glyph map (single home for all status-bar glyph literals)
# shellcheck source=../lib/status_glyphs.sh
source "${_DSB_SCRIPT_DIR}/../lib/status_glyphs.sh"
# Source shared semantic dashboard palette reader (single home for the
# halt/approval/defer tmux-markup color meanings below).
# shellcheck source=../lib/dashboard_palette.sh
source "${_DSB_SCRIPT_DIR}/../lib/dashboard_palette.sh"
unset _DSB_SCRIPT_DIR
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

# ---------------------------------------------------------------------------
# Per-project segment resolution — only needed when an explicit PROJECT_NAME
# was supplied ($2 set).  The global bar renders install-global
# info only and does not need project/version/workflow resolution.
#
# When PROJECT_NAME was not supplied (global bar), skip all resolution below.
# When it was supplied (per-project drill caller), resolve the full set.
# ---------------------------------------------------------------------------
DISPLAY_PROJECT=""
PROJECT_VERSION=""
WORKFLOW_TYPE="unknown"
VERSION=""

# ---------------------------------------------------------------------------
# Framework version — always resolved (global bar and per-project bar both
# display the live install version).  VERSION-file-first tier order:
#   Tier 1: $KANBAN_ROOT/VERSION (install-generated canonical value — D2 fix)
#   Tier 2: $PGAI_DEV_TREE_PATH/VERSION (dev-tree fallback)
#   Tier 3: git describe / unknown (no VERSION file present)
# MUST NOT call pp_last_released_version (avoids B315/B319/B320 self-
# privileging bug class).
# ---------------------------------------------------------------------------
FRAMEWORK_VERSION="$(get_kanban_version "$KANBAN_ROOT" "${PGAI_DEV_TREE_PATH:-}" "")"

if [[ -n "${_DSB_EXPLICIT_PROJECT}" ]]; then
    # Explicit project supplied — resolve project display name, version, workflow.

    # Project name (truncate to 20 chars + ellipsis if longer)
    if [[ ${#PROJECT_NAME} -gt 20 ]]; then
        DISPLAY_PROJECT="${PROJECT_NAME:0:20}..."
    else
        DISPLAY_PROJECT="$PROJECT_NAME"
    fi

    # Deployed VERSION (via shared helper)
    # Tier order: KANBAN_ROOT/VERSION > REPO_ROOT/VERSION > git tag --merged > unknown
    VERSION="$(get_kanban_version "$KANBAN_ROOT" "${PGAI_DEV_TREE_PATH:-}" "")"

    # Per-project taskbar version: the taskbar pairs DISPLAY_PROJECT with the
    # project's OWN last-released version, not the kanban framework VERSION.
    # pp_last_released_version with v0.0.0 fallback matches the resolution used
    # in show-multi.sh so the two render paths agree.
    PROJECT_VERSION="$(KANBAN_ROOT="$KANBAN_ROOT" pp_last_released_version "$PROJECT_NAME" 2>/dev/null || echo "v0.0.0")"
    [[ -z "$PROJECT_VERSION" ]] && PROJECT_VERSION="v0.0.0"

    # Workflow type (from project.cfg; falls back to PROJECT.cfg for legacy installs)
    _proj_cfg_dir="${KANBAN_ROOT}/projects/${PROJECT_NAME}"
    PROJECT_CFG=""
    if [[ -f "${_proj_cfg_dir}/project.cfg" ]]; then
        PROJECT_CFG="${_proj_cfg_dir}/project.cfg"
    elif [[ -f "${_proj_cfg_dir}/PROJECT.cfg" ]]; then
        PROJECT_CFG="${_proj_cfg_dir}/PROJECT.cfg"
    fi
    unset _proj_cfg_dir
    if [[ -n "$PROJECT_CFG" && -f "$PROJECT_CFG" ]]; then
        _wf="$(grep -E '^[[:space:]]*workflow_type[[:space:]]*=' "$PROJECT_CFG" 2>/dev/null \
               | head -n1 \
               | sed 's/^[^=]*=[[:space:]]*//; s/^["'"'"']//; s/["'"'"']$//')"
        [[ -n "$_wf" ]] && WORKFLOW_TYPE="$_wf"
        unset _wf
    fi
fi

# ---------------------------------------------------------------------------
# PM mode (PGAI_KANBAN_PM_MODE env var — sourced from config above)
# ---------------------------------------------------------------------------
PM_RAW="${PGAI_KANBAN_PM_MODE:-automatic}"
if [[ "$PM_RAW" == "manual" ]]; then
    PM_MODE="manual"
else
    PM_MODE="auto"
fi

# ---------------------------------------------------------------------------
# Rich-mode glyph detection — re-evaluated here (before HALT rendering).
# Glyphs are prepended in rich (color-capable) mode only; NO_COLOR / TERM=dumb
# output is byte-identical to the pre-glyph baseline (regression lock).
# ---------------------------------------------------------------------------
_DSB_RICH=false
if [[ -z "${NO_COLOR:-}" ]] && [[ "${TERM:-}" != "dumb" ]]; then
    _DSB_RICH=true
fi

# ---------------------------------------------------------------------------
# Color mode detection (matches column-render.sh USE_COLOR convention).
# Honors NO_COLOR env var and TERM=dumb, both of which indicate a terminal
# that cannot render ANSI escape codes.  When color is disabled, halt
# indicators fall back to bracketed text markers ([HALT], [HALT-AFTER:token]).
# ---------------------------------------------------------------------------
_DSB_USE_COLOR=true
if [[ -n "${NO_COLOR:-}" ]] || [[ "${TERM:-}" == "dumb" ]]; then
    _DSB_USE_COLOR=false
fi

# ---------------------------------------------------------------------------
# --tmux-format escaping.  Every segment is built twice: the finished text
# (printed without the flag, and the form the width budget measures) and,
# under --tmux-format only, the form tmux turns back into that text.
#
# tmux reads #{T:@option} in three passes, and the escapes answer each:
#   1. strftime over the whole value          -> a literal % is written %%.
#   2. format expansion: ## becomes #, a #x is an alias or format, and a
#      run of two or more # directly before [ is copied unchanged.
#   3. drawing: ## draws one #, a lone # draws as itself, and before [ an
#      even run draws half its #s and a literal [, an odd run half of the
#      rest and then starts a style.
# So, for a run of k # in text:
#   - directly before a [ of the text, or before the renderer's own closing
#     markup:  2k  (kept by pass 2; pass 3 draws k, then the [ or style);
#   - anywhere else:  4k-2  (pass 2 halves it to 2k-1; pass 3 draws k).
# A single # therefore always becomes ##.  The renderer's own markup keeps
# its leading #[ and doubles every other # and every %, so it reaches the
# drawing pass exactly as the finished text writes it.
# ---------------------------------------------------------------------------
_DSB_CLOCK_FORMAT='%a %Y-%m-%dT%H:%M:%S'

# _dsb_hashes <var> <n> -- set <var> to a run of <n> '#'.
_dsb_hashes() {
    local _dsb_spaces=""
    (( $2 > 0 )) && printf -v _dsb_spaces '%*s' "$2" ''
    printf -v "$1" '%s' "${_dsb_spaces// /#}"
}

# _dsb_tmux_markup <var> <markup> -- this renderer's own style markup.
_dsb_tmux_markup() {
    local _m="${2//%/%%}"
    _m="${_m//"#"/"##"}"
    printf -v "$1" '%s' "${_m//"##["/"#["}"
}

# _dsb_tmux_text <var> <text> [markup] -- text from any field; pass
# "markup" when the renderer's own closing markup follows it directly.
_dsb_tmux_text() {
    local _in="${2//%/%%}" _out="" _run=0 _c="" _h="" _i
    if [[ "$_in" != *"#"* ]]; then
        printf -v "$1" '%s' "$_in"
        return 0
    fi
    for (( _i = 0; _i < ${#_in}; _i++ )); do
        _c="${_in:_i:1}"
        if [[ "$_c" == "#" ]]; then
            _run=$(( _run + 1 ))
            continue
        fi
        if (( _run > 0 )); then
            if [[ "$_c" == "[" ]]; then
                _dsb_hashes _h $(( 2 * _run ))
            else
                _dsb_hashes _h $(( 4 * _run - 2 ))
            fi
            _out+="$_h"
            _run=0
        fi
        _out+="$_c"
    done
    if (( _run > 0 )); then
        if [[ "${3:-}" == "markup" ]]; then
            _dsb_hashes _h $(( 2 * _run ))
        else
            _dsb_hashes _h $(( 4 * _run - 2 ))
        fi
        _out+="$_h"
    fi
    printf -v "$1" '%s' "$_out"
}

# _dsb_tmux_styled <var> <open-markup> <text> <close-markup> -- the
# --tmux-format form of "<open><text><close>"; empty without the flag.
_dsb_tmux_styled() {
    local _o="" _t="" _x=""
    if [[ "$_DSB_TMUX_FORMAT" != "true" ]]; then
        printf -v "$1" '%s' ""
        return 0
    fi
    [[ -n "$2" ]] && _dsb_tmux_markup _o "$2"
    if [[ -n "$4" ]]; then
        _dsb_tmux_text _t "$3" markup
        _dsb_tmux_markup _x "$4"
    else
        _dsb_tmux_text _t "$3"
    fi
    printf -v "$1" '%s' "${_o}${_t}${_x}"
}

# _dsb_add_display <text-array> <tmux-array> <open-markup> <text> <close-markup>
# -- append "<open><text><close>" to <text-array> and its --tmux-format form
# to <tmux-array>, so the two stay index-aligned.
_dsb_add_display() {
    local -n _dsb_text_ref="$1" _dsb_tmux_ref="$2"
    local _f
    _dsb_text_ref+=("${3}${4}${5}")
    _dsb_tmux_styled _f "$3" "$4" "$5"
    _dsb_tmux_ref+=("$_f")
}

# ---------------------------------------------------------------------------
# Facts — one Python call for every file-system fact the flag segments need.
#
# Halt scopes, in display order: GLOBAL (the kanban root) first, then either
# the one explicit project or every project dashboard_halt_scope_projects
# lists (the registered projects, alphabetically -- lib/halt_scope.sh).
# Deferral scopes come from dashboard_defer_scopes (the posture resolved
# first, no bug file read); each scope that is "on" is counted by the same
# call. The call prints DFS_SEP-joined lines:
#   halt<SEP>state<SEP>scope<SEP>described_event
#   approvals<SEP>n
#   defer<SEP>scope<SEP>n
# ---------------------------------------------------------------------------
_dsb_fact_args=(--halt-scope GLOBAL "$KANBAN_ROOT")
if [[ -n "${_DSB_EXPLICIT_PROJECT}" ]]; then
    _dsb_fact_args+=(--halt-scope "$PROJECT_NAME" "${KANBAN_ROOT}/projects/${PROJECT_NAME}")
else
    while IFS= read -r _dsb_proj_name; do
        [[ -z "$_dsb_proj_name" ]] && continue
        _dsb_fact_args+=(--halt-scope "$_dsb_proj_name" "${KANBAN_ROOT}/projects/${_dsb_proj_name}")
    done < <(dashboard_halt_scope_projects "$KANBAN_ROOT")
    unset _dsb_proj_name
fi

_DSB_DEFER_SCOPES=()
while IFS= read -r _dsb_scope_line; do
    [[ -z "$_dsb_scope_line" ]] && continue
    _DSB_DEFER_SCOPES+=("$_dsb_scope_line")
    IFS="$DFS_SEP" read -r -a _dsb_scope_fields <<< "$_dsb_scope_line"
    if [[ "${_dsb_scope_fields[0]:-}" == "on" ]]; then
        _dsb_fact_args+=(--defer-count "${_dsb_scope_fields[1]}" "${_dsb_scope_fields[2]}" \
            "${_dsb_scope_fields[@]:5}")
    fi
done < <(dashboard_defer_scopes "$KANBAN_ROOT" "${_DSB_EXPLICIT_PROJECT:+$PROJECT_NAME}")
unset _dsb_scope_line _dsb_scope_fields

# The call always prints exactly one "approvals" line; without it the facts
# were not read (the call failed), so the halt state is unknown -- one
# "HALT: unknown" segment, never a bar with no HALT -- and each deferral
# scope's waiting count reads "?" rather than 0.
_DSB_HALT_ROWS=()
_DSB_APPROVAL_COUNT=0
_DSB_FACTS_READ=false
declare -A _DSB_DEFER_COUNTS=()
while IFS="$DFS_SEP" read -r _dsb_kind _dsb_f1 _dsb_f2 _dsb_f3; do
    case "$_dsb_kind" in
        halt)      _DSB_HALT_ROWS+=("${_dsb_f1}${DFS_SEP}${_dsb_f2}${DFS_SEP}${_dsb_f3}") ;;
        approvals) _DSB_APPROVAL_COUNT="${_dsb_f1:-0}"; _DSB_FACTS_READ=true ;;
        defer)     _DSB_DEFER_COUNTS["$_dsb_f1"]="${_dsb_f2:-0}" ;;
    esac
done < <(pp_run_ops pgai_agent_kanban.dashboard.status_line facts "$KANBAN_ROOT" "${_dsb_fact_args[@]}" 2>/dev/null)
unset _dsb_kind _dsb_f1 _dsb_f2 _dsb_f3 _dsb_fact_args
if [[ "$_DSB_FACTS_READ" != "true" ]]; then
    _DSB_HALT_ROWS=("unknown${DFS_SEP}${DFS_SEP}")
fi

# ---------------------------------------------------------------------------
# HALT / HALT-AFTER state — taskbar halt segments.  FULL ENUMERATION: one
# row per ACTIVE scope (GLOBAL and/or any number of projects) rather than
# the first one found.  Every row becomes its own entry in
# _DSB_HALT_DISPLAYS, in the scope order passed to the facts call above
# (GLOBAL first, then projects alphabetically) — this is what keeps segment
# order identical across repeated renders of the same state.
#
# Scope word rendered is the SOP vocabulary exactly ("GLOBAL" or the
# literal project name) — never a generic placeholder.  A draining row's
# event token arrives already described by describe_token (the one shared
# "until vX.Y.Z" describer) rather than as the raw token.
# ---------------------------------------------------------------------------
_DSB_HALT_DISPLAYS=()
_DSB_HALT_TMUX=()

# Save whether an explicit project was supplied ($2) before
# _DSB_EXPLICIT_PROJECT is cleared below (used to gate the project segment).
_DSB_HAS_EXPLICIT_PROJECT="${_DSB_EXPLICIT_PROJECT}"

for _dsb_hs_row in ${_DSB_HALT_ROWS[@]+"${_DSB_HALT_ROWS[@]}"}; do
    IFS="$DFS_SEP" read -r _dsb_hs_state _dsb_hs_scope _dsb_hs_described <<< "$_dsb_hs_row"
    [[ "$_dsb_hs_state" == "normal" ]] && continue
    if [[ "$_dsb_hs_state" == "unknown" ]]; then
        # The facts call failed (no scope) or one scope could not be read.
        _dsb_hs_text="$(dashboard_halt_row_text unknown "$_dsb_hs_scope" "")"
        if [[ "$_DSB_USE_COLOR" == "true" ]]; then
            USE_COLOR="$_DSB_USE_COLOR"
            _dsb_add_display _DSB_HALT_DISPLAYS _DSB_HALT_TMUX "$(dashboard_semantic_tmux_fg halt_active)" \
                "${GLYPH_HALT_AFTER} ${_dsb_hs_text}" "#[default]"
        else
            _dsb_add_display _DSB_HALT_DISPLAYS _DSB_HALT_TMUX "" "[${_dsb_hs_text}]" ""
        fi
        continue
    fi
    [[ -z "$_dsb_hs_scope" ]] && continue

    _dsb_hs_text=""
    if [[ "$_dsb_hs_state" == "halted" ]]; then
        _dsb_hs_text="HALT ${_dsb_hs_scope}"
    else
        if [[ -n "$_dsb_hs_described" ]]; then
            _dsb_hs_text="HALT-AFTER ${_dsb_hs_scope} ${_dsb_hs_described}"
        else
            _dsb_hs_text="HALT-AFTER ${_dsb_hs_scope}"
        fi
    fi

    if [[ "$_DSB_USE_COLOR" == "true" ]]; then
        # dashboard_semantic_tmux_fg() reads the USE_COLOR global exactly
        # like ansi_code() does; _DSB_USE_COLOR is already "true" in this
        # branch, so this assignment just makes it visible under the
        # conventional name.
        USE_COLOR="$_DSB_USE_COLOR"
        if [[ "$_dsb_hs_state" == "halted" ]]; then
            _dsb_add_display _DSB_HALT_DISPLAYS _DSB_HALT_TMUX "$(dashboard_semantic_tmux_fg halt_active)" \
                "${GLYPH_HALT} ${_dsb_hs_text}" "#[default]"
        else
            _dsb_add_display _DSB_HALT_DISPLAYS _DSB_HALT_TMUX "$(dashboard_semantic_tmux_fg halt_draining)" \
                "${GLYPH_HALT_AFTER} ${_dsb_hs_text}" "#[default]"
        fi
    else
        # NO_COLOR / dumb terminal: bracketed text marker — byte-identical
        # in shape to the pre-enumeration baseline, one per active scope.
        # "HALT GLOBAL"                    → [HALT GLOBAL]
        # "HALT <project>"                 → [HALT <project>]
        # "HALT-AFTER <project> <event>"   → [HALT-AFTER:<project> <event>]
        if [[ "$_dsb_hs_state" == "halted" ]]; then
            _dsb_add_display _DSB_HALT_DISPLAYS _DSB_HALT_TMUX "" "[${_dsb_hs_text}]" ""
        else
            _dsb_ha_rest="${_dsb_hs_text#HALT-AFTER }"
            _dsb_add_display _DSB_HALT_DISPLAYS _DSB_HALT_TMUX "" "[HALT-AFTER:${_dsb_ha_rest}]" ""
            unset _dsb_ha_rest
        fi
    fi
done
unset _dsb_hs_row _dsb_hs_state _dsb_hs_scope _dsb_hs_text _dsb_hs_described _DSB_EXPLICIT_PROJECT _DSB_HALT_ROWS
unset _DSB_USE_COLOR USE_COLOR
# Note: _DSB_HAS_EXPLICIT_PROJECT is retained here — used in the printf block below.

# ---------------------------------------------------------------------------
# APPROVAL state — count pending HUMAN-APPROVE tasks (WAITING or BACKLOG)
# across all registered projects.  Uses a cross-project filesystem glob over
# the standard layout (projects/*/tasks/HUMAN-APPROVE-*/status.md) — matches
# HALT detection's pattern of direct file inspection rather than registry lookup.
#
# The count comes from the facts call above, which reads each State field
# with the canonical status.md reader (task_status.read_state).
# WAITING and BACKLOG both indicate the gate is pending operator action.
#
# APPROVAL_DISPLAY is set to one of:
#   ""                       — no pending approvals (n=0; segment omitted)
#   "#[fg=yellow]✋ APPROVAL(n)#[default]" — n pending (USE_COLOR mode; tmux markup)
#   "[APPROVAL(n)]"          — n pending (NO_COLOR / dumb terminal mode)
# ---------------------------------------------------------------------------
APPROVAL_DISPLAY=""
APPROVAL_TMUX=""
_dsb_approval_count="${_DSB_APPROVAL_COUNT:-0}"
[[ "$_dsb_approval_count" =~ ^[0-9]+$ ]] || _dsb_approval_count=0

# Re-read color mode (USE_COLOR was unset above).
_dsb_approval_use_color=true
if [[ -n "${NO_COLOR:-}" ]] || [[ "${TERM:-}" == "dumb" ]]; then
    _dsb_approval_use_color=false
fi

if [[ "$_dsb_approval_count" -ge 1 ]]; then
    if [[ "$_dsb_approval_use_color" == "true" ]]; then
        USE_COLOR="$_dsb_approval_use_color"
        _dsb_approval_open="$(dashboard_semantic_tmux_fg approval_pending)"
        APPROVAL_DISPLAY="${_dsb_approval_open}${GLYPH_APPROVAL} APPROVAL(${_dsb_approval_count})#[default]"
        _dsb_tmux_styled APPROVAL_TMUX "$_dsb_approval_open" "${GLYPH_APPROVAL} APPROVAL(${_dsb_approval_count})" \
            "#[default]"
        unset _dsb_approval_open
        unset USE_COLOR
    else
        # NO_COLOR / dumb: bracketed text — byte-identical to pre-RC (no glyph).
        APPROVAL_DISPLAY="[APPROVAL(${_dsb_approval_count})]"
        _dsb_tmux_styled APPROVAL_TMUX "" "$APPROVAL_DISPLAY" ""
    fi
fi
unset _dsb_approval_count _dsb_approval_use_color _DSB_APPROVAL_COUNT

# ---------------------------------------------------------------------------
# DEFER / BUGS DEFERRED — status-bar segments for the deferral posture in
# force. Resolves via dashboard/lib/defer_scope.sh (single-source; never
# re-derives defer_posture.sh's tier precedence or discovery_defer.sh's
# severity decision here); the posture comes from dashboard_defer_scopes and
# the counts from the facts call above.
#
# Per-project drill bar (explicit PROJECT_NAME): that project's own posture,
# counting only its own bugs/ dir, as one segment:
#   ""                                        — nothing deferred; omitted
#   "<glyph> BUGS DEFERRED n (<=level)[ until vX.Y.Z]" — rich mode
#   "BUGS DEFERRED n (<=level)[ until vX.Y.Z]"          — NO_COLOR/dumb;
#       byte-identical to the rich text minus its "<glyph> " prefix
#
# Global bar: one segment per scope dashboard_defer_scopes reports — GLOBAL
# first (a kanban.cfg or root-campaign deferral, counting every project that
# inherits it), then each project whose own settings defer its bugs,
# alphabetically — shown whether or not any bug is waiting:
#   "<glyph> DEFER <scope> <=level[ until vX.Y.Z] (n waiting)" — rich mode
#   "DEFER <scope> <=level[ until vX.Y.Z] (n waiting)"          — NO_COLOR/dumb
#
# Either bar, when resolve_defer_posture refused:
#   "<glyph> DEFER CONFIG UNREADABLE: <path>" (rich) /
#   "DEFER CONFIG UNREADABLE: <path>" (NO_COLOR) — never the deferral glyph,
#       never a silently omitted segment
# ---------------------------------------------------------------------------
_DSB_DEFER_DISPLAYS=()
_DSB_DEFER_TMUX=()
_dsb_defer_use_color=true
if [[ -n "${NO_COLOR:-}" ]] || [[ "${TERM:-}" == "dumb" ]]; then
    _dsb_defer_use_color=false
fi

for _dsb_defer_line in ${_DSB_DEFER_SCOPES[@]+"${_DSB_DEFER_SCOPES[@]}"}; do
    _dsb_defer_mode="" _dsb_defer_scope="" _dsb_defer_level="" _dsb_defer_until="" _dsb_defer_errfile=""
    IFS="$DFS_SEP" read -r _dsb_defer_mode _dsb_defer_scope _dsb_defer_level _dsb_defer_until _dsb_defer_errfile _ \
        <<< "$_dsb_defer_line"
    _dsb_defer_count=0
    [[ -n "$_dsb_defer_scope" ]] && _dsb_defer_count="${_DSB_DEFER_COUNTS[$_dsb_defer_scope]:-0}"
    [[ "$_DSB_FACTS_READ" == "true" ]] || _dsb_defer_count="?"

    _dsb_defer_text=""
    if [[ "$_dsb_defer_mode" == "malformed" ]]; then
        _dsb_defer_text="DEFER CONFIG UNREADABLE: ${_dsb_defer_errfile}"
        if [[ "$_dsb_defer_use_color" == "true" ]]; then
            USE_COLOR="$_dsb_defer_use_color"
            _dsb_add_display _DSB_DEFER_DISPLAYS _DSB_DEFER_TMUX "$(dashboard_semantic_tmux_fg defer_warning)" \
                "${GLYPH_DEFER_WARNING} ${_dsb_defer_text}" "#[default]"
            unset USE_COLOR
        else
            _dsb_add_display _DSB_DEFER_DISPLAYS _DSB_DEFER_TMUX "" "$_dsb_defer_text" ""
        fi
        continue
    fi
    [[ "$_dsb_defer_mode" == "on" ]] || continue

    if [[ -n "$_DSB_HAS_EXPLICIT_PROJECT" ]]; then
        [[ "$_dsb_defer_count" == "?" || "${_dsb_defer_count:-0}" -ge 1 ]] || continue
        _dsb_defer_text="BUGS DEFERRED ${_dsb_defer_count} (<=${_dsb_defer_level})"
        [[ -n "$_dsb_defer_until" ]] && _dsb_defer_text="${_dsb_defer_text} until ${_dsb_defer_until}"
    else
        _dsb_defer_text="$(dashboard_defer_segment_text on "$_dsb_defer_scope" "$_dsb_defer_level" \
            "$_dsb_defer_until" "${_dsb_defer_count:-0}" "")"
    fi
    if [[ "$_dsb_defer_use_color" == "true" ]]; then
        _dsb_add_display _DSB_DEFER_DISPLAYS _DSB_DEFER_TMUX "" "${GLYPH_DEFERRED_BUG} ${_dsb_defer_text}" ""
    else
        _dsb_add_display _DSB_DEFER_DISPLAYS _DSB_DEFER_TMUX "" "$_dsb_defer_text" ""
    fi
done
unset _dsb_defer_line _dsb_defer_scope _dsb_defer_mode _dsb_defer_count _dsb_defer_level _dsb_defer_until _dsb_defer_errfile
unset _dsb_defer_use_color _dsb_defer_text _DSB_DEFER_SCOPES _DSB_DEFER_COUNTS _DSB_FACTS_READ

# ---------------------------------------------------------------------------
# Day + time — ISO 8601 with day-of-week prefix (e.g. Sun 2026-05-10T04:55:23)
# ---------------------------------------------------------------------------
DATETIME="$(date "+${_DSB_CLOCK_FORMAT}")"

# ---------------------------------------------------------------------------
# Rich-mode display variants for version, PM mode, and timestamp segments.
# Glyphs are prepended in rich (color-capable) mode; NO_COLOR / dumb output
# is the plain text form — byte-identical to the pre-RC baseline.
#
# _DSB_RICH was set in the PM mode block above.
# ---------------------------------------------------------------------------
if [[ "$_DSB_RICH" == "true" ]]; then
    _DSB_FRAMEWORK_DISPLAY="${GLYPH_VERSION} ${FRAMEWORK_VERSION}"
    _DSB_PROJECT_VER_PREFIX="${GLYPH_VERSION} "
    if [[ "$PM_MODE" == "manual" ]]; then
        _DSB_PM_DISPLAY="${GLYPH_PM_MANUAL} PM:manual"
    else
        _DSB_PM_DISPLAY="${GLYPH_PM_AUTO} PM:auto"
    fi
    _DSB_DATETIME_PREFIX="${GLYPH_TIMESTAMP} "
else
    # NO_COLOR / dumb: plain text — no glyph prefix (regression lock).
    _DSB_FRAMEWORK_DISPLAY="${FRAMEWORK_VERSION}"
    _DSB_PROJECT_VER_PREFIX=""
    _DSB_PM_DISPLAY="PM:${PM_MODE}"
    _DSB_DATETIME_PREFIX=""
fi
_DSB_DATETIME_DISPLAY="${_DSB_DATETIME_PREFIX}${DATETIME}"
unset _DSB_RICH

# ---------------------------------------------------------------------------
# Emit single formatted line — no trailing newline.
#
# The global bottom bar (PROJECT_NAME not explicitly supplied)
# renders install-global info only: framework version, PM mode, every
# active HALT/HALT-AFTER segment, APPROVAL flag (when pending), BUGS
# DEFERRED (when in force), and date+time.  The per-project segment is
# suppressed in the global bar.
#
# D2 fix: the live framework version (v<FRAMEWORK_VERSION>) is prepended to
# BOTH the global bar and the per-project bar.  FRAMEWORK_VERSION is resolved
# via get_kanban_version (VERSION-file-first — see above).
#
# When PROJECT_NAME was explicitly supplied (per-project drill window caller),
# the project segment is included — preserving B319/B320 behavior.
#
# Segment order (fixed, deterministic across repeated renders of the same
# state — see module header "HALT / HALT-AFTER state" above):
#   info segments -> every active HALT/HALT-AFTER segment (GLOBAL first,
#   then projects alphabetically) -> APPROVAL -> DEFER / BUGS DEFERRED ->
#   timestamp.
# Every HALT/HALT-AFTER/APPROVAL/DEFER segment is independently optional and
# they may appear in ANY combination simultaneously — assembled via an
# array join (with a protected/droppable flag per entry) rather than one
# printf branch per presence combination.
#
# Width budget: see the module header "Width budget / truncation rule"
# above.  _dsb_push_segment below tags each entry "1" (protected — never
# dropped: every HALT/HALT-AFTER/APPROVAL/DEFER flag) or "0" (droppable —
# informational: version/project/workflow/PM/timestamp).
# ---------------------------------------------------------------------------
_DSB_SEGMENTS=()
_DSB_SEGMENT_PROTECTED=()
_DSB_SEGMENTS_TMUX=()

_dsb_push_segment() {
    # $1 = segment text, $2 = "1" (protected/flag) or "0" (droppable/info),
    # $3 = its --tmux-format form when already built (a segment carrying
    #      the renderer's own markup, or the clock); omitted for plain text,
    #      which is escaped here.
    local _f=""
    [[ -z "$1" ]] && return 0
    _DSB_SEGMENTS+=("$1")
    _DSB_SEGMENT_PROTECTED+=("$2")
    if [[ $# -ge 3 ]]; then
        _f="$3"
    else
        _dsb_tmux_styled _f "" "$1" ""
    fi
    _DSB_SEGMENTS_TMUX+=("$_f")
}

if [[ -n "$_DSB_HAS_EXPLICIT_PROJECT" ]]; then
    # Per-project drill bar: <version> | <project>:<version> | workflow:<type> | ...
    # _DSB_FRAMEWORK_DISPLAY, _DSB_PROJECT_VER_PREFIX, _DSB_PM_DISPLAY, and
    # _DSB_DATETIME_DISPLAY carry rich-mode glyphs or plain text (NO_COLOR).
    _dsb_push_segment "$_DSB_FRAMEWORK_DISPLAY" "0"
    _dsb_push_segment "${_DSB_PROJECT_VER_PREFIX}${DISPLAY_PROJECT}:${PROJECT_VERSION}" "0"
    _dsb_push_segment "workflow:${WORKFLOW_TYPE}" "0"
    _dsb_push_segment "$_DSB_PM_DISPLAY" "0"
else
    # Global bar: install-global info only — no per-project segment.
    # Prepends live framework version (VERSION-file-first via get_kanban_version).
    _dsb_push_segment "$_DSB_FRAMEWORK_DISPLAY" "0"
    _dsb_push_segment "$_DSB_PM_DISPLAY" "0"
fi
for _dsb_hd in "${!_DSB_HALT_DISPLAYS[@]}"; do
    _dsb_push_segment "${_DSB_HALT_DISPLAYS[$_dsb_hd]}" "1" "${_DSB_HALT_TMUX[$_dsb_hd]}"
done
_dsb_push_segment "$APPROVAL_DISPLAY" "1" "$APPROVAL_TMUX"
for _dsb_dd in "${!_DSB_DEFER_DISPLAYS[@]}"; do
    _dsb_push_segment "${_DSB_DEFER_DISPLAYS[$_dsb_dd]}" "1" "${_DSB_DEFER_TMUX[$_dsb_dd]}"
done
# The clock's --tmux-format form is its strftime form, for tmux to fill in.
_dsb_tmux_styled _dsb_clock_tmux "" "$_DSB_DATETIME_PREFIX" ""
_dsb_push_segment "$_DSB_DATETIME_DISPLAY" "0" "${_dsb_clock_tmux}${_DSB_CLOCK_FORMAT}"
unset _dsb_hd _dsb_dd _dsb_clock_tmux _DSB_DEFER_DISPLAYS _DSB_DEFER_TMUX _DSB_HALT_TMUX APPROVAL_TMUX

# _dsb_assemble [tmux] -- join the segments still in the line with " | ".
# The width budget always measures the finished text; "tmux" prints the
# --tmux-format form of those same segments instead.
_dsb_assemble() {
    local out="" i seg
    for i in "${!_DSB_SEGMENTS[@]}"; do
        [[ -z "${_DSB_SEGMENTS[$i]}" ]] && continue
        seg="${_DSB_SEGMENTS[$i]}"
        [[ "${1:-}" == "tmux" ]] && seg="${_DSB_SEGMENTS_TMUX[$i]}"
        if [[ -z "$out" ]]; then
            out="$seg"
        else
            out="${out} | ${seg}"
        fi
    done
    printf '%s' "$out"
}

config_export_tunables "$KANBAN_ROOT/kanban.cfg"
_DSB_MAX_WIDTH="$PGAI_DASHBOARD_STATUS_MAX_WIDTH"
_DSB_OUT="$(_dsb_assemble)"
while [[ "${#_DSB_OUT}" -gt "$_DSB_MAX_WIDTH" ]]; do
    _dsb_dropped=0
    for (( _dsb_i=${#_DSB_SEGMENTS[@]}-1; _dsb_i>=0; _dsb_i-- )); do
        if [[ "${_DSB_SEGMENT_PROTECTED[$_dsb_i]}" == "0" && -n "${_DSB_SEGMENTS[$_dsb_i]}" ]]; then
            _DSB_SEGMENTS[$_dsb_i]=""
            _dsb_dropped=1
            break
        fi
    done
    [[ "$_dsb_dropped" -eq 0 ]] && break
    _DSB_OUT="$(_dsb_assemble)"
done
unset _dsb_dropped _dsb_i _DSB_MAX_WIDTH

[[ "$_DSB_TMUX_FORMAT" == "true" ]] && _DSB_OUT="$(_dsb_assemble tmux)"
printf '%s' "$_DSB_OUT"
unset _DSB_HAS_EXPLICIT_PROJECT _DSB_FRAMEWORK_DISPLAY _DSB_PROJECT_VER_PREFIX _DSB_PM_DISPLAY _DSB_DATETIME_DISPLAY
unset _DSB_SEGMENTS _DSB_SEGMENT_PROTECTED _DSB_SEGMENTS_TMUX _DSB_HALT_DISPLAYS _DSB_OUT _DSB_DATETIME_PREFIX
