#!/usr/bin/env bash
# team/scripts/lib/discovery_step_requirements.sh
#
# Discovery pipeline step stage: Step 3 of the pipeline
# (discovery_step_requirements) on its own. Sourced by
# team/scripts/lib/discovery.sh; extracted from
# team/scripts/lib/discovery_steps.sh's own former body so that file's two
# bundle-minting steps (bugs, priority) and their shared
# discovery_compute_next_patch primitive are not sharing a file with this
# considerably larger, single-purpose PM-queueing step -- the split keeps
# both files single-purpose lib stages under the engine-decomposition's
# line ceiling (docs/blocking-site-census.md row 53). This is a
# behavior-preserving move: no stdout/stderr line, exit code, bundle
# filename, or bundle body text changes as a result of this file existing.
#
# Public entry point
# -------------------
#   discovery_step_requirements <project_name>
#       Step 3 of the pipeline. Scans requirements/ for the lowest-version
#       (or filename-lexical, on label projects) unprocessed bundle and
#       queues a PM ticket for it, using each bundle's own ## Status field
#       as the idempotency gate (open / running / done — see the function's
#       own header comment below for the full state machine). Only reached
#       when discovery_step_bugs and discovery_step_priority (in
#       team/scripts/lib/discovery_steps.sh) produced no work, and only on
#       an idle chain (discovery_guards.sh's _disc_chain_idle, which
#       discovery_run_pipeline runs before any scan). The requirements scan
#       runs without the repo lock; the step takes it through
#       _disc_enter_write_phase (discovery.sh) just before it queues PM.
#       Called directly by discovery_run_pipeline in discovery.sh.
#
# Dependencies (must already be sourced/defined by the caller before this
# file's functions are called)
# -----------------------------------------------------------------------
#   team/scripts/lib/project_paths.sh — pp_require_project_context,
#     pp_requirements_dir, pp_last_released_version, pp_max_minor,
#     pp_max_major, pp_max_patch, pp_workflow_type, pp_queue_path.
#   team/scripts/lib/workflow.sh — wf_load_plugin, wf_version_semantics,
#     WF_LOAD_ERROR.
#   team/scripts/lib/discovery_guards.sh — _disc_active_rc_value (the
#     belt-and-suspenders Active-RC guard), _disc_chain_idle (the caller's
#     own gate before this step is reached, re-run under the repo lock by
#     _disc_enter_write_phase).
#   team/scripts/lib/discovery.sh — _disc_enter_write_phase (repo lock
#     before the PM ticket is queued).
#   team/scripts/lib/discovery_eligibility.sh — _disc_list_all_eligible_requirements.
#   team/scripts/lib/discovery_steps.sh — discovery_compute_next_patch (for
#     auto-sentinel Target Version resolution).
#   team/scripts/lib/discovery_guards.sh — _disc_check_ceiling_and_log (the
#     ceiling check on a resolved auto-sentinel version).
#   team/scripts/lib/discovery_state.sh — _disc_read_bundle_field,
#     _disc_update_bundle_pm_queued, and the pp_run_ops / pgai_atomic_write
#     pair it loads (the resolved Target Version write, and
#     pgai_agent_kanban.lib.filename_contract's resolved-name for the name
#     a resolved auto file takes).
#   team/scripts/lib/error_contract.sh — pgai_emit_error_contract (the
#     Target Version write refusal, the rename refusal and the
#     version-mismatch refusal);
#     self-sourced below when absent, as discovery_steps.sh does.
#   team/scripts/lib/discovery.sh itself — the log() shim, and TEAM_ROOT
#     for locating pm-agent.sh.
#   team/scripts/pm-agent.sh — invoked as a subprocess to decompose the
#     queued bundle into tickets.
#
# Functions in this file are defined at source time (available as soon as
# this file is sourced, independent of when discovery_step_requirements
# itself is invoked) -- bash resolves the cross-file calls above at call
# time, not source time, so sourcing order among the sibling stage files
# does not matter as long as every stage is sourced before the pipeline
# actually runs.

# Guard against double-sourcing.
if declare -F discovery_step_requirements >/dev/null 2>&1; then
    return 0
fi

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as an absolute path, resolved once at load.
_DISC_STEP_REQ_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_DISC_STEP_REQ_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _DISC_STEP_REQ_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_DISC_STEP_REQ_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _DISC_STEP_REQ_LIB_DIR "${BASH_SOURCE[0]}"
if ! declare -F pgai_emit_error_contract >/dev/null 2>&1; then
    # shellcheck source=error_contract.sh
    source "${_DISC_STEP_REQ_LIB_DIR}/error_contract.sh"
fi
# The operator reset tool in this file's own tree, named by the
# stuck-requirement report so the printed command runs as shown.
path_abs_dir_into _DISC_RESET_SCRIPT "${_DISC_STEP_REQ_LIB_DIR}/../reset.sh"
_DISC_RESET_SCRIPT+="/reset.sh"
unset _DISC_STEP_REQ_LIB_DIR

# ---------------------------------------------------------------------------
# _disc_write_target_version <project_name> <requirements_file> <version>
#
# Write <version> into <requirements_file>'s ## Target Version (md_fields
# render-value, committed by pgai_atomic_write). The caller holds the repo
# lock. Returns 0 when the file now carries <version>; returns 1, the file
# unchanged, when the write fails (refused here, dual-channel).
# ---------------------------------------------------------------------------
_disc_write_target_version() {
    local project_name="$1"
    local requirements_file="$2"
    local version="$3"
    if ! pgai_atomic_write "$requirements_file" pp_run_ops pgai_agent_kanban.lib.md_fields \
            render-value "$requirements_file" "Target Version" "$version"; then
        # BLOCK-WORTHY: state-corrupting -- queueing PM for a file that does
        # not carry an explicit version would hand the materializer a
        # version it refuses; the file is untouched and the next wake retries.
        pgai_emit_error_contract \
            "discovery.target-version-write-failed" \
            "discovery chose Target Version ${version} for ${requirements_file} in project '${project_name}' but could not write it into the file, so PM was not queued; the file is unchanged" \
            "Check that $(dirname "$requirements_file") is writable (ls -ld $(dirname "$requirements_file")); discovery retries on the next wake." \
            "${project_name}"
        # CENSUS-ANCHOR: discovery-step-requirements-01
        return 1
    fi
    log "discovery_step_requirements: wrote Target Version ${version} into ${requirements_file}"
    return 0
}

# ---------------------------------------------------------------------------
# _disc_rename_requirements_file <project_name> <from> <to>
#
# Rename requirements file <from> to <to>, never over an existing file. The
# caller holds the repo lock. Returns 0 when <to> now holds the file;
# returns 1, nothing moved, when <to> already exists or the rename fails
# (refused here, dual-channel).
# ---------------------------------------------------------------------------
_disc_rename_requirements_file() {
    local project_name="$1" from="$2" to="$3" _why=""
    if [[ -e "$to" ]]; then
        _why="$(basename "$to") already exists"
    elif ! mv -n -- "$from" "$to" 2>/dev/null || [[ -e "$from" || ! -e "$to" ]]; then
        _why="the rename failed"
    fi
    if [[ -n "$_why" ]]; then
        # BLOCK-WORTHY: state-corrupting -- renaming over another file would
        # destroy a requirement, and a file left under a name that differs from
        # its version is lost to every lookup by version; nothing was moved.
        pgai_emit_error_contract \
            "discovery.requirements-rename-failed" \
            "discovery could not rename $(basename "$from") to $(basename "$to") in project '${project_name}' (${_why}), so PM was not queued; the file is unchanged" \
            "Inspect both names and the folder's permissions: ls -ld $(printf '%q' "$(dirname "$from")") && ls -l $(printf '%q' "$from") $(printf '%q' "$to"); discovery retries on the next wake." \
            "${project_name}"
        # CENSUS-ANCHOR: discovery-step-requirements-rename-01
        return 1
    fi
    log "discovery_step_requirements: renamed ${from} to ${to}"
    return 0
}

# ---------------------------------------------------------------------------
# _disc_resolve_auto_target_version <project_name> <requirements_file>
#
# Resolve an auto ## Target Version (auto or next-patch; empty or absent
# only on a file whose name carries no version) to the next free patch slot
# through discovery_compute_next_patch (prefix-aware tags, the project's own
# dev tree; <requirements_file> itself never takes a slot) and check it
# against the project's max_* ceilings with _disc_check_ceiling_and_log.
# Then rename the file to the name that carries the resolved version
# (filename_contract resolved-name: <version>-<slug>.md, or
# <version>-<whole stem in lower case>.md for a name carrying no version; a
# name already carrying it is kept) and write the version into its
# ## Target Version (_disc_write_target_version). The rename comes first: a
# stop between the two leaves an auto file named for the version, which the
# next pass resolves to that same version. The caller holds the repo lock.
#
# Sets _DISC_AUTO_RESOLVED_FILE to the file's path from here on (its new
# name, or <requirements_file> when it kept its name or nothing changed).
# Returns 0 when the file now carries the resolved version in its name and
# its section. Returns 1, the file unchanged, when the version exceeds a
# ceiling (the ceiling rejection log line and its dual-channel refusal come
# from _disc_check_ceiling_and_log), the rename is refused, or the write
# fails.
# ---------------------------------------------------------------------------
_disc_resolve_auto_target_version() {
    local project_name="$1"
    local requirements_file="$2"
    _DISC_AUTO_RESOLVED_FILE="$requirements_file"
    local _resolved_version
    _resolved_version="$(discovery_compute_next_patch "$project_name" "$requirements_file")" || _resolved_version=""
    log "discovery_step_requirements: auto-sentinel Target Version in ${requirements_file} resolved to ${_resolved_version:-(nothing)} via discovery_compute_next_patch"

    if ! _disc_check_ceiling_and_log "$project_name" "$_resolved_version" "discovery_step_requirements"; then
        log "discovery_step_requirements: ceiling-blocked, skipping ${requirements_file}"
        return 1
    fi

    local _new_name _renamed_file
    _new_name="$(pp_run_ops pgai_agent_kanban.lib.filename_contract resolved-name \
        "$(basename "$requirements_file")" "$_resolved_version")" || _new_name=""
    _renamed_file="$(dirname "$requirements_file")/${_new_name:-$(basename "$requirements_file")}"
    if [[ -z "$_new_name" ]]; then
        log "discovery_step_requirements: ERROR could not compute the ${_resolved_version} name for ${requirements_file}; skipping"
        return 1
    fi
    if [[ "$_renamed_file" != "$requirements_file" ]]; then
        if ! _disc_rename_requirements_file "$project_name" "$requirements_file" "$_renamed_file"; then
            return 1
        fi
    fi

    if ! _disc_write_target_version "$project_name" "$_renamed_file" "$_resolved_version"; then
        if [[ "$_renamed_file" != "$requirements_file" ]]; then
            _disc_rename_requirements_file "$project_name" "$_renamed_file" "$requirements_file" || true
        fi
        return 1
    fi
    _DISC_AUTO_RESOLVED_FILE="$_renamed_file"
    return 0
}

# ---------------------------------------------------------------------------
# _disc_refuse_target_version_mismatch <project_name> <requirements_file> <section_version> <name_version>
#
# Refuse, dual-channel, a requirements file not yet handed to PM whose
# ## Target Version names <section_version> while its file name carries
# <name_version> (empty when it carries none). A <section_version> without
# exactly three numbers (v0.4) names no version to rename to: the remedy
# sets the section to <name_version>, or to auto when that is empty.
# Nothing is written; the step moves on to the next file.
# ---------------------------------------------------------------------------
_disc_refuse_target_version_mismatch() {
    local project_name="$1" requirements_file="$2" section_version="$3" name_version="$4"
    local _base _renamed _fix _digits _sed _to_name="" _message _remedy
    _base="$(basename "$requirements_file")"
    if [[ "$section_version" =~ ^[vV]?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        _renamed="$(dirname "$requirements_file")/${section_version}-${_base#*-}"
        log "discovery_step_requirements: version mismatch, not queueing ${requirements_file}: ## Target Version ${section_version} differs from the file name's ${name_version}"
        _message="discovery: not queueing ${_base} for project '${project_name}': it asks for two versions: its ## Target Version is ${section_version} but its file name carries ${name_version}. The version in the file name is the target version; set ## Target Version to ${name_version} (or leave it empty, or write auto for the next patch), or rename the file to $(basename "$_renamed")."
        _remedy="Rename the file to the version its ## Target Version names: mv $(printf '%q' "$requirements_file") $(printf '%q' "$_renamed")"
    else
        _fix="${name_version:-auto}"
        [[ -n "$name_version" ]] && _to_name="the file name's version ${name_version}, to "
        _digits="${section_version#[vV]}"
        _digits="${_digits//./\\.}"
        _sed="/^##[[:space:]]+Target[[:space:]]+Version/,/^##[[:space:]]/ s/^([[:space:]]*)[vV]?${_digits}([[:space:]].*)?\$/\\1${_fix}/"
        log "discovery_step_requirements: version mismatch, not queueing ${requirements_file}: ## Target Version ${section_version} is not a version of three numbers"
        _message="discovery: not queueing ${_base} for project '${project_name}': its ## Target Version ${section_version} is not a version of three numbers (vX.Y.Z), and its file name carries ${name_version:-none}; set ## Target Version to ${_to_name}a version of three numbers, or to auto for the next patch."
        _remedy="Set its ## Target Version to ${_fix}: sed -i -E $(printf '%q' "$_sed") $(printf '%q' "$requirements_file")"
    fi
    # BLOCK-WORTHY: approval/invariant-by-design -- the file asks for two
    # versions, or for one no version can be planned from; planning the
    # name's releases the work under a version the operator did not name.
    # Nothing is queued or written.
    pgai_emit_error_contract \
        "requirements.target_version_mismatch" \
        "$_message" \
        "$_remedy" \
        "${project_name}"
    # CENSUS-ANCHOR: discovery-step-requirements-version-mismatch-01
    return 0
}

# ---------------------------------------------------------------------------
# _disc_report_stuck_requirement <project_name> <requirements_file> <pm_task_id>
#
# Report, dual-channel (discovery.requirement-stuck), a requirements file at
# '## Status running' whose PM task ended or no longer exists: nothing will
# ship it. Names the file, the PM task, that task's state (DELETED when the
# project has no task folder of that name) and the reset.sh command that has
# it planned again. Writes nothing; the caller goes on with the scan.
# ---------------------------------------------------------------------------
_disc_report_stuck_requirement() {
    local project_name="$1" requirements_file="$2" pm_task_id="$3"
    local _stem="${requirements_file##*/}" _state="deleted" _task_dir
    _stem="${_stem%.md}"
    _task_dir="$(pp_tasks_dir "$project_name")/${pm_task_id}"
    if [[ -e "$_task_dir" ]]; then
        _state="$(_disc_read_bundle_field "${_task_dir}/status.md" "State" 2>/dev/null)" || _state="unknown"
        _state="${_state%%[[:space:]]*}"
    fi
    # CONVERT (docs/blocking-site-census.md): a report, not a refusal -- the
    # scan passes over the file and plans the next requirement; nothing
    # halts and no file changes. The file stays running until the operator
    # resets it (the remedy) or closes it.
    # CENSUS-ANCHOR: discovery-step-requirements-stuck-01
    pgai_emit_error_contract \
        "discovery.requirement-stuck" \
        "the requirements file ${requirements_file} reads '## Status running', but its PM task ${pm_task_id} is ${_state^^} and no release is open for it, so nothing will ship it; discovery passes over it, and it stays running until it is reset or closed." \
        "${_DISC_RESET_SCRIPT} --project ${project_name} --key ${_stem}" \
        "${project_name}" || true
}

# ---------------------------------------------------------------------------
# discovery_step_requirements <project_name>
#
# Step 3 of the pipeline. Scans requirements/ for *.md files that are eligible
# for PM pickup, iterating them in order (semver ascending for semver projects,
# filename-lexical ascending for label projects), applying per-file rules.
# The file's own ## Status decides, then its ## PM Task:
#
#   - ## Status done: skip it and continue to the next file — this is a
#     historical record, not an obstacle.
#   - ## Status running: look up the exact ## PM Task ID in pm_backlog. Marked
#     [x] (finished), with no line at all (deleted, or moved to the archive),
#     or with a line whose task folder does not exist (left by a delete that
#     stopped half way, _disc_pm_task_folder_gone) -- a missing PM task plans
#     nothing, so a line without a task folder does not hold the scan: skip
#     it with a log line naming the PM task and the reset.sh command that
#     has it planned again, and continue. The scan runs only
#     on an idle chain with no Active RC and lists only versions above the
#     last release, so nothing will ship such a file: the first one of the
#     pass that is not a generated bundle is reported once
#     (_disc_report_stuck_requirement, discovery.requirement-stuck); a
#     generated bundle is reported by the bundling steps instead
#     (discovery.bundle-stuck). Present but not [x] with its task folder
#     there (whatever that task's status.md reads), or ## PM Task absent or
#     'none': exit with a 'PM in flight' (or stuck-state) log line. Only one
#     PM task is allowed at a time.
#   - ## Status open, absent or unrecognised: queue a PM ticket and return 0.
#
# Semver projects (version_semantics = semver):
#   The version in a vX.Y.Z-<slug>.md file name is the target version. A
#   file whose ## Target Version is absent, empty or not a dotted version
#   (the template's vX.Y.Z placeholder) is listed ":from-name:<version>" and
#   that version is written into its ## Target Version before pm-agent.sh
#   runs (_disc_write_target_version). A dotted section written without the
#   v (0.2.0) is listed ":normalize:<version>" and written back as vX.Y.Z
#   the same way; one already in that form is left as it is.
#   Files with Target Version set to 'auto' or 'next-patch' (or no version
#   anywhere, as on a BUG-/PRIORITY- named bundle) are auto-sentinel files.
#   Their effective version is computed via discovery_compute_next_patch at
#   pickup time, under the repo lock, and checked against the project
#   ceiling; the file is renamed to <version>-<slug>.md and the version
#   written into its ## Target Version before pm-agent.sh runs on the new
#   path (_disc_resolve_auto_target_version); a log line records the
#   computed version and the source file path. An auto file whose resolved
#   version exceeds the ceiling is skipped with the ceiling rejection log
#   line; one whose PM launch fails gets its first name and its sentinel
#   back for the retry.
#   Auto-sentinel files are sorted AFTER all explicit-version files.
#
#   Version mismatch: a file not yet handed to PM whose ## Target Version
#   names a dotted version other than its file name's, or is written as a
#   version without exactly three numbers (v0.4), is listed
#   ":version-mismatch:<section>:<name>", refused dual-channel
#   (requirements.target_version_mismatch) and never queued.
#
#   Ceiling gate: files whose target_version exceeds the project ceiling are
#   logged as 'ceiling-blocked, skipping' and skipped during iteration.
#   If no eligible file survives the ceiling+backlog checks, Step 3 produces no
#   work (pipeline returns idle).
#
# Label projects (version_semantics = label or none):
#   All unhandled items in requirements/ are eligible.  No semver parse, no
#   ceiling filter.  Auto-sentinel values (auto, next-patch, absent Target
#   Version) are invalid on label projects and fail loud with a named reason.
#
# Returns 0 if a PM ticket was queued. Returns 1 if nothing eligible.
# ---------------------------------------------------------------------------
discovery_step_requirements() {
    local project_name="$1"
    project_name="$(pp_require_project_context "${project_name:-}")" || return 1

    # Belt-and-suspenders guard: refuse to queue PM when Active RC is in flight.
    # The pipeline orchestration in discovery_run_pipeline gates this step more
    # strictly via _disc_chain_idle (which also checks every agent backlog entry), but
    # any direct caller bypassing the pipeline is caught here by the Active RC
    # check alone, which is the critical single-RC-in-flight invariant. A
    # release-state.md that exists but cannot be read refuses too.
    local _guard_active_rc
    _guard_active_rc="$(_disc_active_rc_value "$project_name")" || _guard_active_rc="unreadable"
    if [[ -n "$_guard_active_rc" && "$_guard_active_rc" != "none" ]]; then
        log "discovery_step_requirements: ERROR Active RC=${_guard_active_rc}; refusing to queue PM (single-RC-in-flight invariant)"
        return 1
    fi

    local requirements_dir last_released
    requirements_dir="$(pp_requirements_dir "$project_name")"
    last_released="$(pp_last_released_version "$project_name" 2>/dev/null || echo "v0.0.0")"
    [[ -z "$last_released" || "$last_released" == "none" ]] && last_released="v0.0.0"

    if [[ ! -d "$requirements_dir" ]]; then
        return 1
    fi

    # Resolve ceiling values for this project: a number (configured or the
    # documented default), or an empty string for an explicit `none`. A
    # malformed value makes the accessor print its one narrated line (file,
    # key, value) on stderr -- left visible here -- and fail; the project is
    # then ceiling-blocked for this run, never treated as "no ceiling".
    local max_minor max_major max_patch _ceiling_unreadable=0
    max_minor="$(pp_max_minor "$project_name")" || _ceiling_unreadable=1
    max_major="$(pp_max_major "$project_name")" || _ceiling_unreadable=1
    max_patch="$(pp_max_patch "$project_name")" || _ceiling_unreadable=1
    if (( _ceiling_unreadable )); then
        log "discovery_step_requirements: ceiling-blocked for ${project_name}: a version ceiling is unreadable (named above); no requirement is queued this run"
        # BLOCK-WORTHY: approval/invariant-by-design -- an unreadable
        # ceiling cannot be compared against, and reading it as "no ceiling"
        # would remove the operator's version gate without a word.
        pgai_emit_error_contract \
            "discovery.ceiling-unreadable" \
            "discovery will not queue PM for project '${project_name}' this run because a version ceiling in its project config is unreadable (one line printed above names the file, key and value)." \
            "Inspect and correct the ceiling lines (max_patch, max_minor, max_major): $(pp_version_ceiling_inspect_command "$project_name")" \
            "${project_name}"
        # CENSUS-ANCHOR: discovery-step-requirements-ceiling-unreadable-01
        return 1
    fi

    # Resolve the project's version_semantics by loading its workflow plugin.
    # The plugin's manifest [capabilities] version_semantics field controls
    # how eligibility is computed — engine queries the capability flag;
    # zero workflow-type string comparisons occur here.
    local _wf_type _version_semantics
    _wf_type="$(pp_workflow_type "$project_name" 2>/dev/null)" || _wf_type="release"
    local _wf_load_exit=0
    set +e
    wf_load_plugin "$_wf_type"
    _wf_load_exit=$?
    set -e
    if [[ $_wf_load_exit -ne 0 ]]; then
        log "discovery_step_requirements: WARNING cannot load workflow plugin '${_wf_type}': ${WF_LOAD_ERROR}; defaulting to semver eligibility"
        _version_semantics="semver"
    else
        _version_semantics="$(wf_version_semantics)"
    fi

    # Get ALL eligible requirements files in order appropriate for the semantics.
    # Each line is either an absolute path or a path with a special suffix:
    #   ":auto"          — auto-sentinel (semver path only)
    #   ":auto-invalid"  — auto-sentinel on a label project (fails loud on pickup)
    #   ":ceiling-blocked:<version>:..." — exceeds project ceiling (semver only)
    # Ceiling-blocked and auto-invalid files are NOT filtered here — we want
    # the shell caller to log them with named reasons and continue iterating.
    local all_eligible
    all_eligible="$(_disc_list_all_eligible_requirements "$requirements_dir" "$last_released" "$max_minor" "$max_major" "$max_patch" "$_version_semantics")"

    if [[ -z "$all_eligible" ]]; then
        return 1
    fi

    # pm_backlog for in-flight checks (used only when bundle ## Status is "running").
    # The PM task folders sit beside queues/ (<tasks dir>/queues/pm_backlog.md).
    local pm_backlog_file pm_tasks_dir _stuck_reported=0
    pm_backlog_file="$(pp_queue_path "$project_name" "pm")"
    pm_tasks_dir="${pm_backlog_file%/*/*}"

    # Iterate all eligible files in order (semver ascending or filename-lexical
    # ascending, depending on version_semantics; ordered by the Python caller).
    while IFS= read -r file_raw; do
        [[ -z "$file_raw" ]] && continue

        local chosen_file _auto_sentinel _name_version="" _normal_version=""
        if [[ "$file_raw" == *:auto ]]; then
            chosen_file="${file_raw%:auto}"
            _auto_sentinel=1
        else
            chosen_file="$file_raw"
            _auto_sentinel=0
        fi
        if [[ "$file_raw" == *:from-name:* ]]; then
            chosen_file="${file_raw%%:from-name:*}"
            _name_version="${file_raw##*:from-name:}"
        fi
        if [[ "$file_raw" == *:normalize:* ]]; then
            chosen_file="${file_raw%%:normalize:*}"
            _normal_version="${file_raw##*:normalize:}"
        fi

        # Version mismatch: path:version-mismatch:<section version>:<name version>.
        if [[ "$file_raw" == *:version-mismatch:* ]]; then
            local _mm_section _mm_name
            chosen_file="${file_raw%%:version-mismatch:*}"
            IFS=: read -r _mm_section _mm_name <<< "${file_raw##*:version-mismatch:}"
            _disc_refuse_target_version_mismatch "$project_name" "$chosen_file" "$_mm_section" "$_mm_name"
            continue
        fi

        # Ceiling-blocked files are passed through by _disc_list_all_eligible_requirements
        # with a ":ceiling-blocked:<version>:<component>:<value>:<cname>:<cvalue>" suffix
        # (or bare ":ceiling-blocked") so we can emit the structured rejection log
        # line here and continue iterating.
        if [[ "$file_raw" == *:ceiling-blocked:* ]]; then
            # Structured format: path:ceiling-blocked:<version>:<component>:<value>:<cname>:<cvalue>
            local _cb_rest="${file_raw#*:ceiling-blocked:}"
            chosen_file="${file_raw%%:ceiling-blocked:*}"
            local _cb_ver _cb_comp _cb_val _cb_cname _cb_cval
            IFS=: read -r _cb_ver _cb_comp _cb_val _cb_cname _cb_cval <<< "$_cb_rest"
            log "PM not queued for ${_cb_ver}: ${_cb_comp} version ${_cb_val} exceeds ${_cb_cname}=${_cb_cval} (file: ${chosen_file})"
            continue
        fi
        if [[ "$file_raw" == *:ceiling-blocked ]]; then
            chosen_file="${file_raw%:ceiling-blocked}"
            log "discovery_step_requirements: ceiling-blocked, skipping ${chosen_file}"
            continue
        fi

        # Auto-sentinel on a label-semantics project: fail loud and skip.
        # Auto-sentinel values (auto / next-patch / absent Target Version) compute
        # a next semver patch slot, which has no meaning for label projects.
        if [[ "$file_raw" == *:auto-invalid ]]; then
            chosen_file="${file_raw%:auto-invalid}"
            log "discovery_step_requirements: skipping $(basename "${chosen_file}"): auto-sentinel Target Version is not valid for label-semantics projects (version_semantics=${_version_semantics})"
            continue
        fi

        # -------------------------------------------------------------------
        # Idempotency gate: read ## Status from the bundle file itself.
        #
        # This replaces the former slug-grep against pm_backlog filenames,
        # which was fragile when bundle version numbers shared a numeric prefix
        # (e.g. v0.1.6 matching inside v0.1.16).  The ## Status field written
        # into each bundle by _disc_write_bundle is the authoritative gate:
        #
        #   open    — bundle not yet queued for PM → eligible
        #   running — bundle already queued; use ## PM Task for exact pm_backlog
        #             lookup to distinguish in-flight from done
        #   done    — RC shipped; skip forever
        #
        # Bundles that lack a ## Status field are treated as 'open'.  The
        # status is the first word of the line, so 'running (PM queued)' is
        # running.
        # -------------------------------------------------------------------
        local _bundle_status
        _bundle_status="$(_disc_read_status_word "$chosen_file")"

        if [[ "$_bundle_status" == "done" ]]; then
            log "discovery_step_requirements: PM already done for ${chosen_file} (bundle ## Status: done), skipping"
            continue
        fi

        if [[ "$_bundle_status" == "running" ]]; then
            # Bundle was queued for PM.  Read the exact task ID written at queue
            # time and do a precise pm_backlog lookup — no slug guessing required.
            local _pm_task_id
            _pm_task_id="$(_disc_read_bundle_field "$chosen_file" "PM Task" 2>/dev/null || echo "")"

            if [[ -n "$_pm_task_id" && "$_pm_task_id" != "none" && -f "$pm_backlog_file" ]]; then
                # Exact task-ID match: look for a line containing the task ID token.
                local _pm_marker_line _req_stem="${chosen_file##*/}" _pm_gone_why="no pm_backlog line"
                _req_stem="${_req_stem%.md}"
                _pm_marker_line="$(grep -F "${_pm_task_id}" "$pm_backlog_file" | head -n1 || true)"
                # A line not [x] whose task folder is gone is read as no line.
                if _disc_pm_task_folder_gone "$_pm_marker_line" "${pm_tasks_dir}/${_pm_task_id}"; then
                    _pm_marker_line=""
                    _pm_gone_why="its pm_backlog line names no task folder"
                fi
                if [[ -z "$_pm_marker_line" ]] || grep -qE '^\s*-\s+\[x\]' <<< "$_pm_marker_line"; then
                    # PM task is marked [x] (finished), has no line (deleted
                    # or archived) or a line without its folder. This scan
                    # runs only with no Active RC and no unfinished task, so
                    # no release will close the file:
                    # pass over it, report the first one, and go on.
                    if [[ -z "$_pm_marker_line" ]]; then
                        log "discovery_step_requirements: PM task ${_pm_task_id} of ${chosen_file} no longer exists (${_pm_gone_why}), so it plans nothing; skipping. To have it planned again: ${_DISC_RESET_SCRIPT} --project ${project_name} --key ${_req_stem}"
                    else
                        log "discovery_step_requirements: PM already done for ${chosen_file} (pm_backlog [x] for ${_pm_task_id}), skipping. To have it planned again: ${_DISC_RESET_SCRIPT} --project ${project_name} --key ${_req_stem}"
                    fi
                    if [[ $_stuck_reported -eq 0 && "$_req_stem" != *-bundle-* ]]; then
                        _disc_report_stuck_requirement "$project_name" "$chosen_file" "$_pm_task_id"
                        _stuck_reported=1
                    fi
                    continue
                else
                    # PM task present, its folder there, and not [x] — in flight.
                    log "discovery_step_requirements: PM in flight for ${chosen_file} (${_pm_task_id} not [x] in pm_backlog), aborting scan"
                    return 1
                fi
            else
                # ## PM Task field is absent or 'none'.  Distinguish two sub-cases:
                #
                # Stuck state: Status=running + PM Task absent/none + no pm_backlog
                # entry — this is a half-write left by a pm-agent failure.  The
                # item will never self-recover under the old generic deferral.
                # Emit a stuck-state diagnosis naming the reset recovery so an
                # operator (or OVERWATCH) knows exactly what action unblocks it.
                #
                # Conservative deferral (fallback): Status=running + PM Task absent/none
                # + pm_backlog file does not exist yet — treat as in-flight to avoid
                # re-queueing a PM task whose backlog file may not have been written yet.
                if [[ -f "$pm_backlog_file" ]]; then
                    # Backlog file exists but contains no entry matching this bundle —
                    # definitively a stuck state from a failed or incomplete pm-agent run.
                    log "discovery_step_requirements: stuck-state detected for ${chosen_file} (## Status: running, ## PM Task not set, no pm_backlog match) — reset ## Status to open to recover"
                    return 1
                else
                    # No backlog file at all — defer conservatively; pm-agent may not
                    # have written it yet.
                    log "discovery_step_requirements: PM in flight for ${chosen_file} (## Status: running, ## PM Task not set), aborting scan"
                    return 1
                fi
            fi
        fi

        # ## Status is 'open' (or absent/unrecognised) — bundle not yet queued.
        # Take the repo lock before queueing (pm-agent.sh writes the PM task
        # folder and pm_backlog entry, and the bundle's ## Status flips
        # below); the scan above ran unlocked. A deferred write phase queues
        # nothing.
        if ! _disc_enter_write_phase "$project_name" "discovery_step_requirements"; then
            return 1
        fi

        # Auto-sentinel: resolve the version here, once, under the repo lock,
        # rename the file to carry it and write it into the file, so
        # pm-agent.sh, PM and the materializer only ever see an explicit
        # ## Target Version (the materializer refuses a sentinel) that its
        # name agrees with, and every later lookup by <version>-*.md finds it.
        # The ceiling check the explicit-version files got in the eligibility
        # scan applies to the resolved value too.
        # A file whose section names no version takes the one in its file
        # name, written the same way, and so is a dotted section written
        # without the v (0.2.0 -> v0.2.0). An auto file whose PM launch fails gets
        # its first name and its sentinel back, so the retry starts from the
        # file as the operator wrote it.
        local _auto_value="" _auto_first_file=""
        if [[ "$_auto_sentinel" -eq 1 ]]; then
            _auto_value="$(_disc_read_bundle_field "$chosen_file" "Target Version" 2>/dev/null)" || _auto_value=""
            if ! _disc_resolve_auto_target_version "$project_name" "$chosen_file"; then
                continue
            fi
            _auto_first_file="$chosen_file"
            chosen_file="$_DISC_AUTO_RESOLVED_FILE"
        elif [[ -n "$_name_version" ]]; then
            log "discovery_step_requirements: Target Version in ${chosen_file} names no version; taking ${_name_version} from its file name"
            if ! _disc_write_target_version "$project_name" "$chosen_file" "$_name_version"; then
                continue
            fi
        elif [[ -n "$_normal_version" ]]; then
            log "discovery_step_requirements: Target Version in ${chosen_file} is not in the vX.Y.Z form; writing it as ${_normal_version}"
            if ! _disc_write_target_version "$project_name" "$chosen_file" "$_normal_version"; then
                continue
            fi
        fi

        # Queue a PM ticket for this bundle.
        log "discovery_step_requirements: queueing PM for ${chosen_file}"

        local pm_agent_script
        pm_agent_script="${TEAM_ROOT}/scripts/pm-agent.sh"
        if [[ ! -x "$pm_agent_script" ]]; then
            log "discovery_step_requirements: ERROR pm-agent.sh not executable at ${pm_agent_script}"
            return 1
        fi

        # Capture pm_agent.sh stdout to extract the task ID for the bundle's
        # ## PM Task field.  Diagnostic output from pm_agent.sh goes to stderr
        # (2>&2 is its default for log lines) — we only parse stdout here.
        #
        # Pass the active project name via PGAI_PROJECT_NAME so that pm-agent.sh
        # creates the PM task folder and pm_backlog entry under the correct
        # project's tasks/ directory.
        local _pm_output _pm_exit _queued_task_id
        _pm_output="$(PGAI_PROJECT_NAME="$project_name" "$pm_agent_script" "$chosen_file" 2>&1)" || _pm_exit=$?
        _pm_exit="${_pm_exit:-0}"
        echo "$_pm_output" >&2  # re-emit so it appears in caller's log

        # Extract task ID from "  Folder  : <path>" line produced by pm-agent.sh.
        # The task ID is the basename of the folder path.
        _queued_task_id="$(echo "$_pm_output" \
            | grep -E '^\s*Folder\s*:' \
            | head -n1 \
            | sed -E 's|.*Folder\s*:\s*||; s|/[[:space:]]*$||; s|.*/||')" || true

        # Mark running ONLY when pm-agent succeeded: exit 0, non-empty task ID
        # parsed from the Folder line, AND the pm_backlog entry is present.
        # On any failure, emit a fail-loud ERROR and leave ## Status unchanged
        # so the next discovery tick re-selects this bundle and retries.
        local _pm_backlog_entry_present=0
        if [[ -n "$_queued_task_id" && -f "$pm_backlog_file" ]] \
            && grep -qF "$_queued_task_id" "$pm_backlog_file" 2>/dev/null; then
            _pm_backlog_entry_present=1
        fi

        if [[ "$_pm_exit" -eq 0 && -n "$_queued_task_id" && "$_pm_backlog_entry_present" -eq 1 ]]; then
            # Verified success: task ID obtained and pm_backlog entry confirmed present.
            if _disc_update_bundle_pm_queued "$chosen_file" "$_queued_task_id"; then
                log "discovery_step_requirements: bundle marked running (PM task: ${_queued_task_id})"
            else
                log "discovery_step_requirements: WARNING PM ticket ${_queued_task_id} is queued, but ${chosen_file} could not be marked running; set its ## Status to running and its ## PM Task to ${_queued_task_id}"
            fi
        else
            # pm-agent failed or produced no verifiable output — leave ## Status
            # unchanged so the next tick retries this bundle.
            log "discovery_step_requirements: ERROR pm-agent failed for ${chosen_file} (exit ${_pm_exit}) — leaving status 'open' for retry"
            if [[ -n "$_auto_first_file" ]]; then
                if [[ -n "$_auto_value" ]]; then
                    _disc_write_target_version "$project_name" "$chosen_file" "$_auto_value" || true
                fi
                if [[ "$chosen_file" != "$_auto_first_file" ]]; then
                    _disc_rename_requirements_file "$project_name" "$chosen_file" "$_auto_first_file" || true
                fi
            fi
        fi

        return 0
    done <<< "$all_eligible"

    # Exhausted all eligible files without finding unprocessed work.
    return 1
}
