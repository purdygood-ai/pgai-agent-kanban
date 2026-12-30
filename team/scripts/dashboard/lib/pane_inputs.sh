#!/usr/bin/env bash
# team/scripts/dashboard/lib/pane_inputs.sh
#
# A dashboard pane's input sets, and the change test a refresh loop asks
# before it renders: has anything the pane shows changed since its last
# gather?
#
# INPUT SETS
# ----------
# Each set is files plus the folders holding them, so a removal, or a file
# moved in with an old modification time, changes a folder's time too. K is
# the kanban root, P each project registered in K/projects.cfg, G and C a
# project's dev-tree git dir and common dir:
#
#   Control    K, K/HALT, K/HALT_OVERWATCH, K/HALT-AFTER, K/DEFER-LOW-BUGS,
#              K/kanban.cfg, K/projects.cfg, K/VERSION, K/projects (the
#              folder holding the project roots), K/provider-pause and
#              its entries, this tree's config/default_palette.txt and its
#              folder; the wake stop file and its folder (STOP_FILE, else
#              K/kanban.cfg [wake] stop_file, else K/STOP; a blank
#              stop_file adds none) and, only for that default, the old
#              place <temp root>/wakeup/stop and its folder -- the paths
#              dashboard_stop_file_seen (lib/stop_file.sh) checks; per project P, P/HALT, P/HALT-AFTER,
#              P/DEFER-LOW-BUGS, P/project.cfg (or the legacy P/PROJECT.cfg),
#              release-state.md (pp_release_state), P/operator-inbox.md.
#              Part of every pane's set.
#   Work       per project: the tasks folder (pp_tasks_dir), each task
#              folder and its status.md and README.md; the queue folder (the
#              folder of pp_queue_path) and everything under it; the
#              requirements folder (pp_requirements_dir) and its entries; the
#              bugs folder (pp_bugs_dir) and its *.md; the priority folder
#              (pp_priority_dir) and its entries.
#   Attention  per project: P/auto-resolutions.md; the quarantine folders --
#              P/rejected (pp_rejected_dir's path; that resolver creates the
#              folder, so the path is built from P instead) and the legacy
#              .rejected folder of the bugs, priority and requirements
#              folders -- and their entries; P/.discovery-state and its
#              rejected-counts.tsv; P/overwatch and its actions.log and
#              resolving.md.
#   Tags       per dev tree D (pp_resolve_dev_tree; one entry per git dir
#              however many projects share it): D, D/.git, G, G/HEAD, C,
#              C/packed-refs (G and C hold the names git tries when it
#              resolves a short ref, and commondir; a git write of the
#              index moves their times too, which costs one render), and
#              C/refs/tags, C/refs/heads and C/refs/remotes with everything
#              under them; and the rest of what a git read opens: C/config,
#              C/shallow, the C/refs folder, C/info and its entries,
#              C/objects with its folders (a loose object is named by its
#              content and never rewritten, so a new one changes its
#              folder's time), C/objects/pack's entries, C/objects/info and
#              everything under it, and D/.mailmap. Read by modification
#              time only: no git runs, and the git dir is found through .git
#              and commondir (lib/git_dir_paths.sh).
#   Graph      per dev tree D: D, D/.git, P/codegraph, P/codegraph/health.json,
#              P/codegraph/roots, P/codegraph/roots/index.tsv, and the dev
#              tree's own cache folder and its files. The cache folder has
#              no bash resolver: expansion runs the code-graph builder's
#              locate verb (pgai_agent_kanban.codegraph.builder, through
#              pp_run_ops) once per dev tree.
#   Logs       the log files the pane reads and their folders, as
#              PANE_INPUTS_LOG_PATHS declares them for its renderer.
#   Metrics    the metrics files the pane reads and their folders, as
#              PANE_INPUTS_METRIC_PATHS declares them for its renderer.
#
# A path that does not exist is not a member until it does. Names starting
# with "." are not matched by a glob; the hidden paths above are named
# literally.
#
# DECLARATIONS
# ------------
# PANE_INPUTS_SETS holds, keyed by the renderer a pane runs, the set kinds
# it watches (Control is added to every one), or "periodic" for a pane
# whose inputs cannot be watched by modification time: that pane reads as
# changed on every query. The key is the renderer script's file name, and
# for show-multi.sh its --mode too ("show-multi.sh --mode header");
# pane_inputs_renderer_key derives it from a pane's command.
# PANE_INPUTS_LOG_PATHS and PANE_INPUTS_METRIC_PATHS hold, keyed the same
# way, the pane's Logs and Metrics paths: space-separated entries "K:<rel>"
# (under the kanban root) or "P:<rel>" (under each project root), where
# <rel> may be a glob. These three tables are the one place a pane's sets
# are declared.
#
# CHANGED
# -------
# A pane has changed since its gather stamp when
#   - the stamp is missing, or this loop has recorded no gather yet;
#   - the pane is declared "periodic";
#   - a member's modification time is not older than the stamp's (equal
#     counts as changed: a change made in the stamp's own tick is seen);
#   - a member present at the last gather is gone, or one is present now
#     that was not then.
# The test runs builtins only -- [[ -nt ]], [[ -e ]] and globs -- and
# starts no program and no subshell, unless an input of the expansion
# (below) changed since the last one: then the sets are expanded again
# first, so the answer covers a newly registered project's members, and a
# dev tree that appeared or that a project's config now names.
#
# EXPANSION
# ---------
# The sets are expanded into (base, glob) pairs once, by pane_inputs_init,
# and again only when one of the expansion's own inputs has appeared or
# gone since, or is not older than the expansion marker (<stamp>.expanded,
# written as each expansion starts; an expansion that finds an input in the
# marker's own tick runs once more before it returns). The inputs are
# K/projects.cfg, K/kanban.cfg ([wake] stop_file names the stop file;
# [paths] dev_tree_path a dev tree) and, for a pane watching Tags or Graph
# (whose members depend on where each project's dev tree is), each
# project's P/project.cfg and P/PROJECT.cfg (dev_tree_path), and by
# existence only, each project's dev tree D and D/.git (D/.git by its time
# too when it is a file); for a D that holds no git dir, also D/HEAD and
# D/refs, which make D a bare repository. Expansion calls the pp_*
# resolvers and may start programs.
# The globs themselves are evaluated by each query and each gather.
#
# The gather stamp and its marker must sit outside every folder of the
# pane's sets (the loop keeps them in the dashboard state folder's loops/,
# lib/state_dir.sh): writing either
# changes the time of the folder that holds it.
#
# SOURCE THIS FILE; do not execute it directly. Sourcing defines the
# variables and functions below and sources lib/project_paths.sh,
# lib/git_dir_paths.sh and lib/pp_run_ops.sh when their functions are not
# yet defined; the first expansion sources lib/config_loader.sh the same way
# (config_wake_stop_file). Every function is safe under set -euo pipefail.
#
#   pane_inputs_init <stamp> <renderer command>...
#       Name the pane's gather stamp and its renderer (a command as argv
#       words or as one string; see pane_inputs_renderer_key), then expand
#       its sets. Return 0; 1 when the renderer has no declaration (the
#       pane is then treated as periodic); 2 when no stamp or command is
#       given, or the kanban root cannot be resolved (nothing is expanded,
#       and every query reads as changed).
#
#   pane_inputs_gather
#       Set the gather stamp's time with a builtin redirection (it holds
#       the epoch second), then record which members exist. Call it just
#       before a render starts. Return 1, recording no gather, when the
#       stamp cannot be written.
#
#   pane_inputs_changed [stamp]
#       Return 0 when the pane changed since <stamp> (default: the stamp
#       pane_inputs_init named), 1 when nothing did. Sets
#       PANE_INPUTS_REASON to why it changed (empty when it did not).
#
#   pane_inputs_renderer_key <renderer command>...
#       Set PANE_INPUTS_KEY to the declaration key for a command: the file
#       name of its first word ending in ".sh" other than cadence-loop.sh
#       (env assignments, `bash -c` and the loop's own options are passed
#       over), with " --mode <m>" added when a later --mode names a
#       declared key. Empty when no word names a script. Builtins only.
#
#   pane_inputs_report_undeclared <pane command>...
#       Print "<key><TAB><command>" for each command whose renderer has no
#       declaration (key "-" when no script is named); return 1 when any is
#       printed, 0 when every one is declared. The census lint passes it
#       every refresh pane's command.
#
#   pane_inputs_members
#       Print every member that exists now, one per line, in set order.
#
#   pane_inputs_patterns
#       Print the expanded sets, one "<base><TAB><glob>" line per pair in
#       set order (glob empty for the base alone): every path the pane
#       watches, existing or not. The set-coverage test matches the files
#       a renderer opens against them.
#
# State left for the caller: PANE_INPUTS_STAMP, PANE_INPUTS_RENDERER (the
# key), PANE_INPUTS_KINDS (the kinds watched, Control first, or
# "periodic"), PANE_INPUTS_EXPANSIONS (how many expansions have run),
# PANE_INPUTS_NOTES (one line per input that could not be resolved: a dev
# tree that holds no git dir, a cache folder locate could not name).

_PANE_INPUTS_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# lib/ -> dashboard/ -> scripts/ -> the tree's root, which holds config/.
_PANE_INPUTS_CONFIG_DIR="$(cd "${_PANE_INPUTS_LIB_DIR}/../../../config" 2>/dev/null && pwd)" \
    || _PANE_INPUTS_CONFIG_DIR="${_PANE_INPUTS_LIB_DIR}/../../../config"

if ! declare -F pp_project_root >/dev/null 2>&1; then
    # shellcheck source=../../lib/project_paths.sh
    source "${_PANE_INPUTS_LIB_DIR}/../../lib/project_paths.sh"
fi
if ! declare -F git_dir_paths_resolve >/dev/null 2>&1; then
    # shellcheck source=../../lib/git_dir_paths.sh
    source "${_PANE_INPUTS_LIB_DIR}/../../lib/git_dir_paths.sh"
fi
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=../../lib/pp_run_ops.sh
    source "${_PANE_INPUTS_LIB_DIR}/../../lib/pp_run_ops.sh"
fi

# The set kinds each refresh pane's renderer watches; Control is added to
# every one. Each declaration covers every file under the kanban root or a
# dev tree its renderer opens (tests/unit/test_dashboard_pane_set_coverage.py
# traces each census pane and the status line to prove it): the headers,
# metadata and the cron pane watch Work as well as their redraw class's
# kinds, because the status facts they print (pending approvals) and the
# drill header's task counts are read from the task folders; metadata also
# watches Metrics, whose rc records its size rows read. status-bottom.sh is
# no pane's renderer: it is the bottom status line status-bottom-loop.sh
# renders in its change mode; its pending approvals and deferred-bug counts
# are read from the task and bugs folders, and a project's own bar (or a
# root with no VERSION file) reads its version from the dev tree's tags.
# The three show-multi.sh modes declare one set: whichever of them first
# finds no current main-window snapshot runs the build that gathers all
# three (dashboard.main_window), so each reads what the others show.
declare -gA PANE_INPUTS_SETS=(
    ["column-render.sh"]="Work Tags"
    ["legend-render.sh"]="Work Tags"
    ["git-recent-tags.sh"]="Tags"
    ["training-logs.sh"]="Logs"
    ["show-multi.sh --mode header"]="Work Attention Tags"
    ["show-header.sh"]="Work Tags"
    ["next-cron-firings.sh"]="Work"
    ["show-multi.sh --mode queues"]="Work Attention Tags"
    ["show-multi.sh --mode progress"]="Work Attention Tags"
    ["show-queues.sh"]="Work Attention Tags"
    ["show-progress.sh"]="Work Attention Tags"
    ["show-document-drill.sh"]="Work Attention Tags"
    ["attention.sh"]="Work Attention Tags"
    ["human-review.sh"]="Work Attention Tags"
    ["auto-resolutions.sh"]="Attention"
    ["metadata.sh"]="Work Tags Graph Metrics"
    ["agent-metrics.sh"]="Metrics Graph"
    ["metrics.sh"]="Work Metrics"
    ["show-metrics.sh"]="Work Metrics"
    ["status-band.sh"]="Logs"
    ["event-band.sh"]="Logs"
    ["git-status.sh"]="periodic"
    ["status-bottom.sh"]="Work Tags"
)

# The Logs paths of each renderer that watches Logs.
declare -gA PANE_INPUTS_LOG_PATHS=(
    ["training-logs.sh"]="P:logs/training P:logs/training/**"
    ["status-band.sh"]="K:logs K:logs/cron-*.log"
    ["event-band.sh"]="K:logs K:logs/cron-*.log"
)

# The Metrics paths of each renderer that watches Metrics.
declare -gA PANE_INPUTS_METRIC_PATHS=(
    ["agent-metrics.sh"]="P:metrics P:metrics/rc P:metrics/rc/*.json"
    ["metadata.sh"]="P:metrics P:metrics/rc P:metrics/rc/*.json"
    ["metrics.sh"]="P:metrics P:metrics/day P:metrics/day/*.json P:metrics/rc P:metrics/rc/*.json P:metrics/reliability.json P:tasks/*/artifacts P:tasks/*/artifacts/tokens.json"
    ["show-metrics.sh"]="P:metrics P:metrics/history.csv P:metrics/rc P:metrics/rc/*.json"
)

PANE_INPUTS_STAMP=""
PANE_INPUTS_RENDERER=""
PANE_INPUTS_KINDS=""
PANE_INPUTS_KEY=""
PANE_INPUTS_REASON=""
PANE_INPUTS_EXPANSIONS=0
declare -ga PANE_INPUTS_NOTES=()
# The expanded sets: a literal base and a glob appended to it ("" for the
# base alone), one pair per index.
declare -ga _PANE_INPUTS_BASES=()
declare -ga _PANE_INPUTS_GLOBS=()
# The members recorded at the last gather, and whether one was recorded.
declare -gA _PANE_INPUTS_SEEN=()
_PANE_INPUTS_GATHERED=0
# K, and whether the sets have been expanded.
_PANE_INPUTS_KANBAN_ROOT=""
_PANE_INPUTS_EXPANDED=0
# The expansion's inputs (see EXPANSION), one per index: the path, whether
# it existed when the sets were last expanded (1/0), and whether its
# modification time counts as well as its existence (1/0).
declare -ga _PANE_INPUTS_INPUT_PATHS=()
declare -ga _PANE_INPUTS_INPUT_PRESENT=()
declare -ga _PANE_INPUTS_INPUT_TIMED=()
declare -ga _PANE_INPUTS_SHOPT_RESTORE=()
_PANE_INPUTS_NOGLOB_WAS_SET=0

pane_inputs_renderer_key() {
    local word part base="" index=-1 i
    local -a parts=() words=()
    PANE_INPUTS_KEY=""
    # Each argument may be one argv word or a whole command line (the
    # census's standalone command, a `bash -c` string): split on blanks.
    for word in "$@"; do
        IFS=$' \t\n' read -r -a parts <<< "$word" || true
        words+=(${parts[@]+"${parts[@]}"})
    done
    for (( i = 0; i < ${#words[@]}; i++ )); do
        part="${words[i]##*/}"
        [[ "$part" == *.sh && "$part" != "cadence-loop.sh" ]] || continue
        base="$part"
        index=$i
        break
    done
    [[ -n "$base" ]] || return 0
    PANE_INPUTS_KEY="$base"
    for (( i = index + 1; i + 1 < ${#words[@]}; i++ )); do
        if [[ "${words[i]}" == "--mode" && -n "${PANE_INPUTS_SETS["$base --mode ${words[i + 1]}"]+set}" ]]; then
            PANE_INPUTS_KEY="$base --mode ${words[i + 1]}"
            break
        fi
    done
    return 0
}

pane_inputs_report_undeclared() {
    local command rc=0
    for command in "$@"; do
        pane_inputs_renderer_key "$command"
        if [[ -z "$PANE_INPUTS_KEY" || -z "${PANE_INPUTS_SETS[$PANE_INPUTS_KEY]+set}" ]]; then
            printf '%s\t%s\n' "${PANE_INPUTS_KEY:--}" "$command"
            rc=1
        fi
    done
    return "$rc"
}

pane_inputs_init() {
    local stamp="${1:-}"
    shift || true
    PANE_INPUTS_STAMP="$stamp"
    PANE_INPUTS_RENDERER="" PANE_INPUTS_KINDS="periodic" PANE_INPUTS_REASON=""
    PANE_INPUTS_NOTES=()
    _PANE_INPUTS_BASES=() _PANE_INPUTS_GLOBS=()
    _PANE_INPUTS_SEEN=() _PANE_INPUTS_GATHERED=0 _PANE_INPUTS_EXPANDED=0
    if [[ -z "$stamp" || $# -eq 0 ]]; then
        echo "pane_inputs.sh: pane_inputs_init needs a gather stamp path and the pane's renderer command" >&2
        return 2
    fi
    pane_inputs_renderer_key "$@"
    PANE_INPUTS_RENDERER="$PANE_INPUTS_KEY"
    if [[ -z "$PANE_INPUTS_RENDERER" || -z "${PANE_INPUTS_SETS[$PANE_INPUTS_RENDERER]+set}" ]]; then
        echo "pane_inputs.sh: renderer '${PANE_INPUTS_RENDERER:-$*}' has no declared input sets in PANE_INPUTS_SETS; the pane renders on every tick" >&2
        return 1
    fi
    if [[ "${PANE_INPUTS_SETS[$PANE_INPUTS_RENDERER]}" == "periodic" ]]; then
        return 0
    fi
    PANE_INPUTS_KINDS="Control${PANE_INPUTS_SETS[$PANE_INPUTS_RENDERER]:+ ${PANE_INPUTS_SETS[$PANE_INPUTS_RENDERER]}}"
    if ! _PANE_INPUTS_KANBAN_ROOT="$(_pp_kanban_root)"; then
        PANE_INPUTS_KINDS="periodic"
        return 2
    fi
    _pane_inputs_expand
    return 0
}

# _pane_inputs_add <base> [glob...]: add the pair (base, glob) for each
# glob, or (base, "") with none.
_pane_inputs_add() {
    local base="$1" glob
    shift
    [[ -n "$base" ]] || return 0
    if [[ $# -eq 0 ]]; then
        _PANE_INPUTS_BASES+=("$base")
        _PANE_INPUTS_GLOBS+=("")
        return 0
    fi
    for glob in "$@"; do
        _PANE_INPUTS_BASES+=("$base")
        _PANE_INPUTS_GLOBS+=("$glob")
    done
}

# _pane_inputs_add_declared <entries> <project root>: add each "K:<rel>"
# and "P:<rel>" entry of a Logs or Metrics declaration.
_pane_inputs_add_declared() {
    local entries="$1" root="$2" entry
    local -a list=()
    IFS=$' \t\n' read -r -a list <<< "$entries" || true
    for entry in ${list[@]+"${list[@]}"}; do
        case "$entry" in
            K:*) [[ -n "$root" ]] || _pane_inputs_add "$_PANE_INPUTS_KANBAN_ROOT" "/${entry#K:}" ;;
            P:*) [[ -z "$root" ]] || _pane_inputs_add "$root" "/${entry#P:}" ;;
        esac
    done
}

# _pane_inputs_watches <kind>: whether the pane's kinds include <kind>.
_pane_inputs_watches() {
    [[ " ${PANE_INPUTS_KINDS} " == *" $1 "* ]]
}

# _pane_inputs_add_input <timed> <path>...: record each path as an input of
# this expansion, with whether it exists now; <timed> 1 when its
# modification time counts too, 0 when only its existence does.
_pane_inputs_add_input() {
    local timed="$1" path
    shift
    for path in "$@"; do
        [[ -n "$path" ]] || continue
        _PANE_INPUTS_INPUT_PATHS+=("$path")
        _PANE_INPUTS_INPUT_TIMED+=("$timed")
        if [[ -e "$path" ]]; then
            _PANE_INPUTS_INPUT_PRESENT+=(1)
        else
            _PANE_INPUTS_INPUT_PRESENT+=(0)
        fi
    done
}

# _pane_inputs_inputs_changed [ref]: return 0 when an input of the last
# expansion has appeared or gone since, or is timed, exists, and is not
# older than <ref> (no time is compared when <ref> is empty or missing);
# 1 otherwise. Builtins only.
_pane_inputs_inputs_changed() {
    local ref="${1:-}" i path present
    [[ -n "$ref" && -e "$ref" ]] || ref=""
    for (( i = 0; i < ${#_PANE_INPUTS_INPUT_PATHS[@]}; i++ )); do
        path="${_PANE_INPUTS_INPUT_PATHS[i]}"
        present=0
        [[ -e "$path" ]] && present=1
        [[ "$present" == "${_PANE_INPUTS_INPUT_PRESENT[i]}" ]] || return 0
        [[ -n "$ref" && "$present" == "1" && "${_PANE_INPUTS_INPUT_TIMED[i]}" == "1" ]] || continue
        [[ "$ref" -nt "$path" ]] || return 0
    done
    return 1
}

# _pane_inputs_expand: expand the pane's kinds into (base, glob) pairs,
# counting one expansion. Each pass writes the expansion marker before it
# reads its inputs; when one is not older than the marker it may have
# changed after the read, so the pass runs again (at most three passes),
# and a later query never has to.
_pane_inputs_expand() {
    local marker="${PANE_INPUTS_STAMP}.expanded" pass
    PANE_INPUTS_EXPANSIONS=$(( PANE_INPUTS_EXPANSIONS + 1 ))
    _PANE_INPUTS_EXPANDED=1
    for pass in 1 2 3; do
        _pane_inputs_expand_pass
        [[ -e "$marker" ]] && _pane_inputs_inputs_changed "$marker" || break
    done
    return 0
}

_pane_inputs_expand_pass() {
    local k="$_PANE_INPUTS_KANBAN_ROOT" project root tasks queue req bugs prio dev graph_dir dot_git_timed
    local -a projects=()
    local -A git_dirs=()
    _PANE_INPUTS_BASES=() _PANE_INPUTS_GLOBS=() PANE_INPUTS_NOTES=()
    _PANE_INPUTS_INPUT_PATHS=() _PANE_INPUTS_INPUT_PRESENT=() _PANE_INPUTS_INPUT_TIMED=()
    { printf '%s\n' "${EPOCHSECONDS:-0}" >| "${PANE_INPUTS_STAMP}.expanded"; } 2>/dev/null \
        || PANE_INPUTS_NOTES+=("the expansion marker ${PANE_INPUTS_STAMP}.expanded could not be written; the expansion's inputs are compared with the gather stamp instead")
    # kanban.cfg [wake] stop_file names the stop file, and [paths]
    # dev_tree_path the dev tree of a project that names none of its own.
    _pane_inputs_add_input 1 "${k}/projects.cfg" "${k}/kanban.cfg"

    _pane_inputs_add "$k" "" /HALT /HALT_OVERWATCH /HALT-AFTER /DEFER-LOW-BUGS /kanban.cfg /projects.cfg /VERSION \
        /projects /provider-pause "/provider-pause/*"
    _pane_inputs_add "$_PANE_INPUTS_CONFIG_DIR" "" /default_palette.txt
    _pane_inputs_add_stop_files "$k"
    if _pane_inputs_watches Logs; then
        _pane_inputs_add_declared "${PANE_INPUTS_LOG_PATHS[$PANE_INPUTS_RENDERER]:-}" ""
    fi
    if _pane_inputs_watches Metrics; then
        _pane_inputs_add_declared "${PANE_INPUTS_METRIC_PATHS[$PANE_INPUTS_RENDERER]:-}" ""
    fi

    mapfile -t projects < <(_pp_registered_project_names "${k}/projects.cfg" 2>/dev/null) || true
    for project in ${projects[@]+"${projects[@]}"}; do
        [[ "$project" =~ ^[a-z0-9][a-z0-9-]*$ ]] || continue
        root="$(KANBAN_ROOT="$k" pp_project_root "$project" 2>/dev/null)" || continue
        [[ -n "$root" ]] || continue
        _pane_inputs_add "$root" "" /HALT /HALT-AFTER /DEFER-LOW-BUGS /project.cfg /PROJECT.cfg /operator-inbox.md
        _pane_inputs_add "$(KANBAN_ROOT="$k" pp_release_state "$project" 2>/dev/null)"
        tasks="$(KANBAN_ROOT="$k" pp_tasks_dir "$project" 2>/dev/null)" || tasks=""
        queue="$(KANBAN_ROOT="$k" pp_queue_path "$project" pm 2>/dev/null)" || queue=""
        req="$(KANBAN_ROOT="$k" pp_requirements_dir "$project" 2>/dev/null)" || req=""
        bugs="$(KANBAN_ROOT="$k" pp_bugs_dir "$project" 2>/dev/null)" || bugs=""
        prio="$(KANBAN_ROOT="$k" pp_priority_dir "$project" 2>/dev/null)" || prio=""
        if _pane_inputs_watches Work; then
            _pane_inputs_add "$tasks" "" "/*/" "/*/status.md" "/*/README.md"
            [[ -z "$queue" ]] || _pane_inputs_add "${queue%/*}" "" "/**"
            _pane_inputs_add "$req" "" "/*"
            _pane_inputs_add "$bugs" "" "/*.md"
            _pane_inputs_add "$prio" "" "/*"
        fi
        if _pane_inputs_watches Attention; then
            _pane_inputs_add "$root" /auto-resolutions.md /rejected "/rejected/*" /.discovery-state \
                /.discovery-state/rejected-counts.tsv /overwatch /overwatch/actions.log /overwatch/resolving.md
            _pane_inputs_add "$bugs" /.rejected "/.rejected/*"
            _pane_inputs_add "$prio" /.rejected "/.rejected/*"
            _pane_inputs_add "$req" /.rejected "/.rejected/*"
        fi
        if _pane_inputs_watches Logs; then
            _pane_inputs_add_declared "${PANE_INPUTS_LOG_PATHS[$PANE_INPUTS_RENDERER]:-}" "$root"
        fi
        if _pane_inputs_watches Metrics; then
            _pane_inputs_add_declared "${PANE_INPUTS_METRIC_PATHS[$PANE_INPUTS_RENDERER]:-}" "$root"
        fi
        if _pane_inputs_watches Graph; then
            _pane_inputs_add "$root" /codegraph /codegraph/health.json /codegraph/roots /codegraph/roots/index.tsv
        fi
        _pane_inputs_watches Tags || _pane_inputs_watches Graph || continue
        # Where the dev tree is: its dev_tree_path, and whether it and its
        # .git exist. A tree that appears, goes, or is renamed by a config
        # edit expands the sets again.
        _pane_inputs_add_input 1 "${root}/project.cfg" "${root}/PROJECT.cfg"
        dev="$(KANBAN_ROOT="$k" pp_resolve_dev_tree "$project" 2>/dev/null)" || dev=""
        [[ -n "$dev" ]] || continue
        dot_git_timed=1
        [[ -d "${dev}/.git" ]] && dot_git_timed=0
        _pane_inputs_add_input 0 "$dev"
        _pane_inputs_add_input "$dot_git_timed" "${dev}/.git"
        if [[ ! -d "$dev" ]]; then
            PANE_INPUTS_NOTES+=("project ${project}: the dev tree ${dev} is not on disk")
            continue
        fi
        _pane_inputs_add "$dev" "" /.git
        if _pane_inputs_watches Graph; then
            if graph_dir="$(pp_run_ops pgai_agent_kanban.codegraph.builder locate --project "$project" \
                --root "$dev" --kanban-root "$k" 2>/dev/null)" && [[ -n "$graph_dir" ]]; then
                _pane_inputs_add "$graph_dir" "" "/*"
            else
                PANE_INPUTS_NOTES+=("project ${project}: the code-graph cache folder of ${dev} could not be located")
            fi
        fi
        _pane_inputs_watches Tags || continue
        if ! git_dir_paths_resolve "$dev"; then
            PANE_INPUTS_NOTES+=("project ${project}: the dev tree ${dev} holds no git dir")
            _pane_inputs_add_input 0 "${dev}/HEAD" "${dev}/refs"
            continue
        fi
        [[ -z "${git_dirs["${GIT_DIR_PATHS_GIT_DIR}"]+set}" ]] || continue
        git_dirs["${GIT_DIR_PATHS_GIT_DIR}"]=1
        _pane_inputs_add "$GIT_DIR_PATHS_GIT_DIR" "" /HEAD
        _pane_inputs_add "$GIT_DIR_PATHS_COMMON_DIR" "" /packed-refs "/refs/tags/**" "/refs/heads/**" "/refs/remotes/**" \
            /config /shallow /refs /info "/info/*" /objects "/objects/*/" "/objects/pack/*" "/objects/info/**"
        _pane_inputs_add "$dev" /.mailmap
    done
    return 0
}

# _pane_inputs_add_stop_files <kanban root>: add the wake stop file and the
# folder holding it, resolved as dashboard_stop_file_seen (lib/stop_file.sh)
# resolves it, and for the default stop file the old place
# <temp root>/wakeup/stop and its folder. Each path is a base of its own, so
# no character of it is read as a glob. A blank stop_file adds nothing.
_pane_inputs_add_stop_files() {
    local k="$1" cfg path origin old
    if ! declare -F config_wake_stop_file >/dev/null 2>&1; then
        # shellcheck source=../../lib/config_loader.sh
        source "${_PANE_INPUTS_LIB_DIR}/../../lib/config_loader.sh" 2>/dev/null || {
            PANE_INPUTS_NOTES+=("the stop file path could not be resolved: lib/config_loader.sh did not load")
            return 0
        }
    fi
    cfg="${k%/}/kanban.cfg"
    path="$(KANBAN_ROOT="$k" config_wake_stop_file "$cfg" 2>/dev/null)" || path=""
    [[ -n "$path" ]] || return 0
    _pane_inputs_add "$path"
    [[ "$path" != */* ]] || _pane_inputs_add "${path%/*}"
    origin="$(KANBAN_ROOT="$k" config_wake_stop_file_source "$cfg" 2>/dev/null)" || origin=""
    [[ "$origin" == "default" && -n "${PGAI_AGENT_KANBAN_TEMP_DIR:-}" ]] || return 0
    old="${PGAI_AGENT_KANBAN_TEMP_DIR%/}/wakeup"
    _pane_inputs_add "${old}/stop"
    _pane_inputs_add "$old"
    return 0
}

# _pane_inputs_reexpand_if_inputs_changed: expand again when an input of
# the last expansion appeared or went since, or is timed and not older
# than the expansion marker (the gather stamp when there is no marker;
# neither: existence alone is compared).
_pane_inputs_reexpand_if_inputs_changed() {
    local ref="${PANE_INPUTS_STAMP}.expanded"
    [[ "$_PANE_INPUTS_EXPANDED" == "1" ]] || return 0
    [[ -e "$ref" ]] || ref="$PANE_INPUTS_STAMP"
    _pane_inputs_inputs_changed "$ref" || return 0
    _pane_inputs_expand
    return 0
}

# _pane_inputs_glob_on / _pane_inputs_glob_off: set the glob options the
# sets are written for (nullglob, globstar; no dotglob, failglob,
# nocaseglob or noglob) and put the caller's back, without a subshell.
_pane_inputs_glob_on() {
    local opt
    _PANE_INPUTS_SHOPT_RESTORE=()
    for opt in nullglob globstar; do
        shopt -q "$opt" || { _PANE_INPUTS_SHOPT_RESTORE+=("-u" "$opt"); shopt -s "$opt"; }
    done
    for opt in dotglob failglob nocaseglob; do
        ! shopt -q "$opt" || { _PANE_INPUTS_SHOPT_RESTORE+=("-s" "$opt"); shopt -u "$opt"; }
    done
    _PANE_INPUTS_NOGLOB_WAS_SET=0
    if [[ "$-" == *f* ]]; then
        _PANE_INPUTS_NOGLOB_WAS_SET=1
        set +f
    fi
}

_pane_inputs_glob_off() {
    local i
    for (( i = 0; i + 1 < ${#_PANE_INPUTS_SHOPT_RESTORE[@]}; i += 2 )); do
        shopt "${_PANE_INPUTS_SHOPT_RESTORE[i]}" "${_PANE_INPUTS_SHOPT_RESTORE[i + 1]}"
    done
    [[ "$_PANE_INPUTS_NOGLOB_WAS_SET" != "1" ]] || set -f
    _PANE_INPUTS_SHOPT_RESTORE=()
}

# _pane_inputs_scan <assoc name> [stamp]: put every member that exists now
# in the named associative array (and _PANE_INPUTS_ORDER, in set order).
# With <stamp>, return 0 at the first member not older than it or not
# recorded at the last gather, setting PANE_INPUTS_REASON; 1 otherwise.
_pane_inputs_scan() {
    local -n _pis_now="$1"
    local stamp="${2:-}" i base glob member IFS=$' \t\n'
    _pis_now=()
    _PANE_INPUTS_ORDER=()
    _pane_inputs_glob_on
    for (( i = 0; i < ${#_PANE_INPUTS_BASES[@]}; i++ )); do
        base="${_PANE_INPUTS_BASES[i]}"
        glob="${_PANE_INPUTS_GLOBS[i]}"
        # The base is quoted, so only the glob's own characters match.
        # shellcheck disable=SC2086
        for member in "$base"$glob; do
            [[ "$member" == */ ]] && member="${member%/}"
            [[ -e "$member" && -z "${_pis_now[$member]+set}" ]] || continue
            _pis_now["$member"]=1
            _PANE_INPUTS_ORDER+=("$member")
            [[ -n "$stamp" ]] || continue
            if [[ ! "$stamp" -nt "$member" ]]; then
                PANE_INPUTS_REASON="${member} was modified at or after the gather stamp"
                _pane_inputs_glob_off
                return 0
            fi
            if [[ -z "${_PANE_INPUTS_SEEN[$member]+set}" ]]; then
                PANE_INPUTS_REASON="${member} appeared since the last gather"
                _pane_inputs_glob_off
                return 0
            fi
        done
    done
    _pane_inputs_glob_off
    return 1
}

declare -ga _PANE_INPUTS_ORDER=()
declare -gA _PANE_INPUTS_NOW=()

pane_inputs_gather() {
    local stamp="$PANE_INPUTS_STAMP"
    _PANE_INPUTS_GATHERED=0
    [[ -n "$stamp" ]] || return 1
    _pane_inputs_reexpand_if_inputs_changed
    { printf '%s\n' "${EPOCHSECONDS:-0}" >| "$stamp"; } 2>/dev/null || return 1
    _pane_inputs_scan _PANE_INPUTS_SEEN || true
    _PANE_INPUTS_GATHERED=1
    return 0
}

pane_inputs_changed() {
    local stamp="${1:-$PANE_INPUTS_STAMP}" member
    PANE_INPUTS_REASON=""
    if [[ "$PANE_INPUTS_KINDS" == "periodic" ]]; then
        PANE_INPUTS_REASON="the pane is periodic: it renders on every tick"
        return 0
    fi
    if [[ -z "$stamp" || ! -e "$stamp" ]]; then
        PANE_INPUTS_REASON="there is no gather stamp${stamp:+ at ${stamp}}"
        return 0
    fi
    _pane_inputs_reexpand_if_inputs_changed
    if [[ "$_PANE_INPUTS_GATHERED" != "1" ]]; then
        PANE_INPUTS_REASON="this loop has recorded no gather"
        return 0
    fi
    _pane_inputs_scan _PANE_INPUTS_NOW "$stamp" && return 0
    # Every member now was there at the gather; a larger record means one
    # of its members is gone.
    if [[ ${#_PANE_INPUTS_SEEN[@]} -ne ${#_PANE_INPUTS_NOW[@]} ]]; then
        for member in "${!_PANE_INPUTS_SEEN[@]}"; do
            if [[ -z "${_PANE_INPUTS_NOW[$member]+set}" ]]; then
                PANE_INPUTS_REASON="${member} is gone since the last gather"
                break
            fi
        done
        return 0
    fi
    return 1
}

pane_inputs_members() {
    local member
    _pane_inputs_scan _PANE_INPUTS_NOW || true
    for member in ${_PANE_INPUTS_ORDER[@]+"${_PANE_INPUTS_ORDER[@]}"}; do
        printf '%s\n' "$member"
    done
}

pane_inputs_patterns() {
    local i
    for (( i = 0; i < ${#_PANE_INPUTS_BASES[@]}; i++ )); do
        printf '%s\t%s\n' "${_PANE_INPUTS_BASES[i]}" "${_PANE_INPUTS_GLOBS[i]}"
    done
}
