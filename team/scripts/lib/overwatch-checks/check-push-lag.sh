#!/usr/bin/env bash
# team/scripts/lib/overwatch-checks/check-push-lag.sh
#
# OVERWATCH detection module: detect and correct push lag on the project's
# own main branch and release tags that have not yet been propagated to its
# remote: project.cfg [project] git_remote_name, origin when absent or blank
# (pp_git_remote_name). Every ref, ls-remote and push below names that
# remote; "origin" in this header means it. A git_remote_name that is not a
# valid remote name skips the check this time, with one line naming the
# key, rather than guessing a destination.
#
# The project's own refs are the ones the release cuts, read through the
# shared release_refs.sh (the same rule CM's push-watchdog.sh applies): its
# main branch is <branch_prefix>main and its release tags are
# <branch_prefix>vX.Y.Z (ai_main and ai_v1.2.3 with branch_prefix = ai_; main
# and v1.2.3 with none). In a repository shared with another lane, that
# lane's main and tags are never compared and never pushed. A branch_prefix
# that cannot be read skips the check this time rather than guessing.
#
# Push lag is defined as:
#   - The local <prefix>main is ahead of origin/<prefix>main by at least one
#     commit (two local refs: the remote-tracking ref is whatever the last
#     fetch left, so no remote is contacted), OR
#   - One or more local <prefix>vX.Y.Z release tags do not exist on origin
#     (read with ls-remote, and only when the check may push -- see below).
#
# Before any git call the check asks the shared push-decision resolver
# (pp_push_decision, team/scripts/lib/push_decision.sh) about the project.
# The resolver answers from the project's own registration and config only:
#
#   unresolved — the project is not registered in projects.cfg, has no
#                project.cfg (or legacy PROJECT.cfg), or that file names no
#                dev_tree_path. The check prints one line with the status
#                'skipped-unresolved-project' naming the missing piece, runs
#                no git command at all (no ls-remote, no push), and exits 0.
#   no-push    — push_to_remote = false: the check makes no git network call
#                (no ls-remote, fetch or push). It prints one line naming the
#                setting and stating that tag lag against the remote is not
#                measured because the project does not push. Local
#                <prefix>main is still compared with its remote-tracking ref;
#                when it is ahead, local-ahead state is by design, the action
#                log receives a 'staged-by-design' entry naming the setting
#                and main's lag, and no push is attempted.
#   push       — the resolver's answer when push_to_remote is true or absent.
#                This check pushes only on an explicit push_to_remote = true
#                in the project's config: an absent (or any other) value is
#                treated exactly like false above -- no remote is contacted
#                and nothing is pushed. With push_to_remote = true, the
#                remote's tags are read with ls-remote, and when lag is found
#                and no CM agent flock is contended, OVERWATCH pushes via
#                overwatch_halt_first_fix to keep origin in sync, each ref by
#                its explicit name (refs/heads/<prefix>main, refs/tags/<tag>).
#
# Remote unreachable: when that ls-remote exits non-zero (the remote cannot
# be resolved, reached or read), the remote's tag set is unknown, not empty.
# The check writes exactly one action-log row with the action key
# 'remote-unreachable', whose target is the remote name and whose detail
# carries the remote, git's exit status and its error text; it then compares
# no tags, pushes nothing (neither main nor any tag) and returns 0. The
# --dry-run branch writes the same row instead of an unpushed-tag count. Only
# a successful listing feeds the unpushed-tag count. With no local release
# tags the remote is not read, so this outcome cannot arise.
#
# An unfinished release is never pushed: while release-state.md names an
# Active RC and no <prefix>vX.Y.Z tag points at local <prefix>main's tip,
# main is held until the release closes. That tip may be a release commit
# not yet tagged (a release stopped between the squash and the tag, or still
# running) or any other commit, such as an operator's own; the check does not
# tell them apart and its log claims neither. It leaves main unpushed,
# writes one 'held-untagged-release' action-log row naming the Active RC and
# the tip and saying main is pushed after the release closes, and still
# pushes any unpushed release tag. It decides from the Active RC and the
# tags alone, read again under the per-repo lock just before the push. With
# no Active RC, a main that is ahead is pushed as before.
#
# The per-repo flock ($KANBAN_ROOT/locks/repo-wake-<project-repo-id>.lock,
# resolved via pp_repo_lock_path in project_paths.sh) is the proxy for "a CM
# or other agent is actively running." If that lock is held, OVERWATCH backs
# off and lets the live agent finish before touching origin.
#
# This script is both:
#   - Sourceable (for the OVERWATCH driver): source this file and call
#     overwatch_check_push_lag [--dry-run]
#   - Directly invokable: bash check-push-lag.sh [--dry-run]
#
# Required environment variables (when sourced by OVERWATCH driver):
#   KANBAN_ROOT      — absolute path to the kanban root
#   OVERWATCH_PROJECT — project name (e.g. "pgai-agent-kanban")
#
# The dev tree is the resolver's: dev_tree_path from the project's own
# config and nowhere else:
#   $KANBAN_ROOT/projects/$OVERWATCH_PROJECT/project.cfg (preferred)
#   $KANBAN_ROOT/projects/$OVERWATCH_PROJECT/PROJECT.cfg (legacy fallback)
# PGAI_DEV_TREE_PATH is never consulted -- it names one global checkout, and
# pushing that checkout's tags under another project's push_to_remote
# setting would publish the wrong repository's refs. A sandbox root built by
# a test, a no-git project, or a half-built config therefore resolves to
# 'unresolved' and the check declines without contacting any remote.
#
# When invoked directly, KANBAN_ROOT defaults to PGAI_AGENT_KANBAN_ROOT_PATH;
# with neither set the script exits non-zero with an error naming both.
# OVERWATCH_PROJECT is kept when set, else the one project projects.cfg
# registers; with several projects registered, or none, the check refuses
# (overwatch_resolve_check_project, overwatch_config.sh).
#
# Usage:
#   bash check-push-lag.sh [--dry-run]
#
# Exit codes:
#   0 — completed successfully (no lag, lag corrected without error, the
#       remote could not be read: remote-unreachable, or the project did
#       not resolve: skipped-unresolved-project)
#   1 — internal error (missing dependencies, unreadable state dir, etc.)
#
# --dry-run: scans and logs findings but does NOT push to origin.

# This file's directory, and the lib directory above it, as absolute paths
# resolved once at load: no function depends on the caller's current
# directory or on whether this file was named by a relative path.
_CPL_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || _CPL_SELF_DIR=""
_CPL_LIB_DIR="${_CPL_SELF_DIR%/*}"

# overwatch_registered_projects: the shared projects.cfg reader.
# shellcheck source=../overwatch_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/../overwatch_config.sh"
# release_state_active_rc reads Active RC through the one release-state reader.
# shellcheck source=../cm/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/../cm/common.sh"

# ---------------------------------------------------------------------------
# _cpl_resolve_env
# Resolve KANBAN_ROOT, OVERWATCH_PROJECT, and the push decision.
# Sets in the calling scope:
#   _CPL_DECISION     push | no-push | unresolved (from pp_push_decision)
#   _CPL_DEV_TREE     the project config's dev_tree_path; empty unless resolved
#   _CPL_CFG_FILE     the project config file read ("" when none)
#   _CPL_SKIP_LINE    the skipped-unresolved-project line when unresolved
#   _CPL_PUSH_SETTING "true" only for an explicit push_to_remote = true;
#                     otherwise the value read ("false", "unset", ...), and
#                     _CPL_DECISION is then no-push
#   _CPL_REMOTE       the project's git remote (pp_git_remote_name --quiet);
#                     empty when its git_remote_name is invalid
# Returns 0 on success (an unresolved project included -- the caller
# declines), 1 on failure.
# ---------------------------------------------------------------------------
_cpl_resolve_env() {
    overwatch_resolve_check_project check-push-lag || return 1

    # Ask the shared resolver. It reads the project's registration and its
    # own config only; an inherited PGAI_DEV_TREE_PATH plays no part.
    if ! declare -F pp_push_decision >/dev/null 2>&1; then
        local _cpl_lib_dir
        _cpl_lib_dir="${_CPL_LIB_DIR}"
        [[ -n "${_cpl_lib_dir}" ]] || {
            echo "check-push-lag: cannot resolve lib dir" >&2
            return 1
        }
        if [[ ! -f "${_cpl_lib_dir}/push_decision.sh" ]]; then
            echo "check-push-lag: push_decision.sh not found in ${_cpl_lib_dir}" >&2
            return 1
        fi
        # shellcheck source=../push_decision.sh
        source "${_cpl_lib_dir}/push_decision.sh"
    fi
    if ! declare -F release_refs_local_release_tags >/dev/null 2>&1; then
        local _cpl_refs_dir
        _cpl_refs_dir="${_CPL_LIB_DIR}"
        [[ -n "${_cpl_refs_dir}" ]] || return 1
        if [[ ! -f "${_cpl_refs_dir}/release_refs.sh" ]]; then
            echo "check-push-lag: release_refs.sh not found in ${_cpl_refs_dir}" >&2
            return 1
        fi
        # shellcheck source=../release_refs.sh
        source "${_cpl_refs_dir}/release_refs.sh"
    fi
    pp_push_decision "${OVERWATCH_PROJECT}"
    _CPL_DECISION="${PP_PUSH_DECISION}"
    _CPL_CFG_FILE="${PP_PUSH_CFG_FILE}"
    _CPL_SKIP_LINE="${PP_PUSH_STATUS_LINE}"
    _CPL_DEV_TREE=""
    if [[ "${_CPL_DECISION}" != "push" && "${_CPL_DECISION}" != "no-push" ]]; then
        return 0
    fi
    _CPL_DEV_TREE="${PP_PUSH_DEV_TREE}"
    _CPL_REMOTE="$(pp_git_remote_name --quiet "${OVERWATCH_PROJECT}" 2>/dev/null)" || _CPL_REMOTE=""
    if [[ ! -d "${_CPL_DEV_TREE}" ]]; then
        echo "check-push-lag: dev tree path does not exist: ${_CPL_DEV_TREE}" >&2
        return 1
    fi

    # This check pushes only on an explicit push_to_remote = true (see the
    # header); the resolver also answers "push" for an absent key. The
    # setting is read by pp_push_lag_setting, which the release reads too
    # before it says whether a refused push is retried.
    _CPL_PUSH_SETTING="false"
    if [[ "${_CPL_DECISION}" == "push" ]]; then
        _CPL_PUSH_SETTING="$(pp_push_lag_setting "${_CPL_CFG_FILE}")"
        [[ "${_CPL_PUSH_SETTING}" == "true" ]] || _CPL_DECISION="no-push"
    fi

    return 0
}

# ---------------------------------------------------------------------------
# _cpl_main_commits_ahead <dev_tree> <main_branch> <remote>
# Echo the number of commits that local <main_branch> is ahead of
# <remote>/<main_branch>. Echoes 0 if either ref does not exist or local is
# not ahead.
# ---------------------------------------------------------------------------
_cpl_main_commits_ahead() {
    local dev_tree="$1" main_branch="$2" remote="$3"

    # Verify the local branch exists
    if ! git -C "${dev_tree}" rev-parse --verify --quiet "refs/heads/${main_branch}" >/dev/null 2>&1; then
        echo "0"
        return 0
    fi

    # Verify <remote>/<main_branch> exists (it may not in a fresh clone without fetch)
    if ! git -C "${dev_tree}" rev-parse --verify --quiet "refs/remotes/${remote}/${main_branch}" >/dev/null 2>&1; then
        echo "0"
        return 0
    fi

    local ahead
    ahead="$(git -C "${dev_tree}" rev-list --count "refs/remotes/${remote}/${main_branch}..refs/heads/${main_branch}" 2>/dev/null)" || {
        echo "0"
        return 0
    }
    echo "${ahead}"
}

# ---------------------------------------------------------------------------
# _cpl_unpushed_tags <dev_tree> <tag_prefix> <remote>
# Find the project's local release tags (<tag_prefix>vX.Y.Z,
# release_refs_local_release_tags) that do not exist on <remote>. Reads the
# remote (ls-remote), so it is called only when the check may push. Runs in
# the caller's shell (not a command substitution) so it can set:
#   _CPL_TAGS_ABSENT_ON_REMOTE  one tag name per line; empty when every
#                               local release tag exists on <remote>
#   _CPL_REMOTE_READ_ERROR      one line: the ls-remote command, its exit
#                               status and git's error text; empty on success
# Returns 0 when the remote's tags were read (or there are no local release
# tags, so the remote is not contacted), 2 when ls-remote exited non-zero:
# the remote's tag set is then unknown and no tag is reported absent.
# ---------------------------------------------------------------------------
_cpl_unpushed_tags() {
    local dev_tree="$1" tag_prefix="$2" remote="$3"
    _CPL_TAGS_ABSENT_ON_REMOTE=""
    _CPL_REMOTE_READ_ERROR=""

    # The project's own local release tags only
    local local_tags
    local_tags="$(release_refs_local_release_tags "${dev_tree}" "${tag_prefix}")"

    if [[ -z "${local_tags}" ]]; then
        return 0
    fi

    # stdout and stderr together: on success only "<sha> refs/tags/<name>"
    # lines are tags (anything else is a git diagnostic); on failure the
    # whole text is git's error.
    local listing ls_rc=0
    listing="$(git -C "${dev_tree}" ls-remote --tags "${remote}" 2>&1)" || ls_rc=$?
    if (( ls_rc != 0 )); then
        local git_error
        git_error="$(printf '%s' "${listing}" | tr '\t\r\n' '   ' | sed -e 's/  */ /g' -e 's/^ //' -e 's/ $//')"
        _CPL_REMOTE_READ_ERROR="git ls-remote --tags ${remote} exited ${ls_rc}: ${git_error:-no error output}"
        return 2
    fi

    # Remote tag names (refs/tags/*), peeled ^{} entries dropped
    local remote_tags
    remote_tags="$(awk '$1 ~ /^[0-9a-fA-F]+$/ && $2 ~ /^refs\/tags\// && $2 !~ /\^\{\}$/ {
        sub(/^refs\/tags\//, "", $2); print $2 }' <<< "${listing}")"

    # Collect local tags not present on the remote
    local tag absent=""
    while IFS= read -r tag; do
        [[ -z "${tag}" ]] && continue
        if ! grep -qxF "${tag}" <<< "${remote_tags}" 2>/dev/null; then
            absent+="${tag}"$'\n'
        fi
    done <<< "${local_tags}"
    _CPL_TAGS_ABSENT_ON_REMOTE="${absent%$'\n'}"
    return 0
}

# ---------------------------------------------------------------------------
# _cpl_untagged_release_rc <dev_tree> <main_branch> <tag_prefix> <release_state>
# Echo the Active RC and return 0 when <release_state> names an Active RC
# (vX.Y.Z) and no <tag_prefix>vX.Y.Z tag points at local <main_branch>'s tip,
# whatever commit that tip is. Return 1 when no RC is open or the tip
# carries a release tag.
# ---------------------------------------------------------------------------
_cpl_untagged_release_rc() {
    local dev_tree="$1" main_branch="$2" tag_prefix="$3" release_state="$4"
    local active_rc tag
    active_rc="$(release_state_active_rc "${release_state}" "")"
    [[ -n "${active_rc}" ]] || return 1
    while IFS= read -r tag; do
        [[ "${tag}" == "${tag_prefix}"v* && "${tag#"${tag_prefix}"}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] && return 1
    done < <(git -C "${dev_tree}" tag --points-at "refs/heads/${main_branch}" 2>/dev/null)
    printf '%s\n' "${active_rc}"
    return 0
}

# ---------------------------------------------------------------------------
# _cpl_do_push
# Inner function invoked via overwatch_halt_first_fix.
# Reads from environment:
#   _CPL_DEV_TREE       — dev tree path
#   _CPL_REMOTE         — the project's git remote (pp_git_remote_name)
#   _CPL_MAIN_BRANCH    — the project's main branch (<branch_prefix>main)
#   _CPL_PUSH_MAIN      — "1" if that branch needs pushing, "0" otherwise
#   _CPL_UNPUSHED_TAGS  — newline-separated list of release tags to push (may be empty)
#   _CPL_TAG_PREFIX     — the project's branch_prefix (release tags are <prefix>vX.Y.Z)
#   _CPL_RELEASE_STATE  — the project's release-state.md
# Sets _CPL_MAIN_HELD to 1 when main was held back, 0 otherwise.
#
# Actions:
#   1. Push refs/heads/<main_branch> to the remote if _CPL_PUSH_MAIN == 1,
#      unless an Active RC is open and main's tip carries no release tag
#      (_cpl_untagged_release_rc): main is then held and the reason logged
#   2. Push each tag in _CPL_UNPUSHED_TAGS to the remote by refs/tags/<tag>
#   3. Log each successful push via overwatch_log_action
# ---------------------------------------------------------------------------
_cpl_do_push() {
    local dev_tree="${_CPL_DEV_TREE}"
    local remote="${_CPL_REMOTE:?_CPL_REMOTE must name the project remote}"
    local main_branch="${_CPL_MAIN_BRANCH:-main}"
    local push_main="${_CPL_PUSH_MAIN:-0}"
    local unpushed_tags="${_CPL_UNPUSHED_TAGS:-}"
    local push_errors=0

    # While a release is open, a main whose tip carries no release tag is
    # held back: read under the lock, just before the push, so a release
    # stopped since detection is still seen.
    local held_rc tip
    _CPL_MAIN_HELD=0
    if [[ "${push_main}" == "1" ]] && held_rc="$(_cpl_untagged_release_rc "${dev_tree}" "${main_branch}" \
            "${_CPL_TAG_PREFIX:-}" "${_CPL_RELEASE_STATE:-}")"; then
        push_main=0 _CPL_MAIN_HELD=1
        tip="$(git -C "${dev_tree}" rev-parse --short "refs/heads/${main_branch}" 2>/dev/null)" || tip="unknown"
        echo "check-push-lag: not pushing ${main_branch}: Active RC ${held_rc} is open and its tip ${tip} carries no ${_CPL_TAG_PREFIX:-}vX.Y.Z release tag; ${main_branch} is pushed after the release closes" >&2
        overwatch_log_action \
            "check-push-lag" \
            "${main_branch}" \
            "held-untagged-release" \
            "none" \
            "Active RC ${held_rc} is open and local ${main_branch} tip ${tip} carries no release tag, so ${main_branch} was not pushed to ${remote}; it is pushed after the release closes" \
        || true
    fi

    # Push the project's main branch, by its explicit ref
    if [[ "${push_main}" == "1" ]]; then
        echo "check-push-lag: pushing ${main_branch} to ${remote}" >&2
        local push_output
        if push_output="$(git -C "${dev_tree}" push "${remote}" "refs/heads/${main_branch}:refs/heads/${main_branch}" 2>&1)"; then
            echo "check-push-lag: pushed ${main_branch} to ${remote}: ${push_output}" >&2
            overwatch_log_action \
                "check-push-lag" \
                "${main_branch}" \
                "pushed-main-to-origin" \
                "none" \
                "Local ${main_branch} was ahead of ${remote}/${main_branch}; pushed to ${remote}" \
            || true
        else
            echo "check-push-lag: push ${main_branch} failed: ${push_output}" >&2
            overwatch_log_action \
                "check-push-lag" \
                "${main_branch}" \
                "push-main-failed" \
                "none" \
                "Failed to push ${main_branch} to ${remote}: ${push_output}" \
            || true
            push_errors=$(( push_errors + 1 ))
        fi
    fi

    # Push unpushed tags
    if [[ -n "${unpushed_tags}" ]]; then
        local tag
        while IFS= read -r tag; do
            [[ -z "${tag}" ]] && continue
            echo "check-push-lag: pushing tag ${tag} to ${remote}" >&2
            local tag_push_output
            if tag_push_output="$(git -C "${dev_tree}" push "${remote}" "refs/tags/${tag}" 2>&1)"; then
                echo "check-push-lag: pushed tag ${tag} to ${remote}: ${tag_push_output}" >&2
                overwatch_log_action \
                    "check-push-lag" \
                    "${tag}" \
                    "pushed-tag-to-origin" \
                    "none" \
                    "Local tag ${tag} was absent from ${remote}; pushed" \
                || true
            else
                echo "check-push-lag: push tag ${tag} failed: ${tag_push_output}" >&2
                overwatch_log_action \
                    "check-push-lag" \
                    "${tag}" \
                    "push-tag-failed" \
                    "none" \
                    "Failed to push tag ${tag} to ${remote}: ${tag_push_output}" \
                || true
                push_errors=$(( push_errors + 1 ))
            fi
        done <<< "${unpushed_tags}"
    fi

    if (( push_errors > 0 )); then
        echo "check-push-lag: ${push_errors} push error(s) encountered" >&2
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# overwatch_check_push_lag [--dry-run]
# Main detection function.
# Returns 0 on success, 1 on internal error.
# ---------------------------------------------------------------------------
overwatch_check_push_lag() {
    local dry_run=0
    local arg
    for arg in "$@"; do
        if [[ "${arg}" == "--dry-run" ]]; then
            dry_run=1
        fi
    done

    _cpl_resolve_env || return 1

    # The project did not resolve (unregistered, no project.cfg, or no
    # dev_tree_path in it): decline before any git call, so no remote is
    # contacted. One line, naming the missing piece.
    if [[ "${_CPL_DECISION}" != "push" && "${_CPL_DECISION}" != "no-push" ]]; then
        echo "check-push-lag: ${_CPL_SKIP_LINE}" >&2
        return 0
    fi

    local project_name="${OVERWATCH_PROJECT}"
    local project_root="${KANBAN_ROOT}/projects/${project_name}"

    if [[ ! -d "${project_root}" ]]; then
        echo "check-push-lag: project root does not exist: ${project_root}" >&2
        return 1
    fi

    # Source overwatch_protocol.sh if not already loaded
    if ! declare -f overwatch_log_action >/dev/null 2>&1; then
        local lib_dir
        lib_dir="${_CPL_SELF_DIR}"
        [[ -n "${lib_dir}" ]] || {
            echo "check-push-lag: cannot resolve lib dir" >&2
            return 1
        }
        if [[ -f "${lib_dir}/../overwatch_protocol.sh" ]]; then
            # shellcheck source=/dev/null
            source "${lib_dir}/../overwatch_protocol.sh"
        else
            echo "check-push-lag: overwatch_protocol.sh not found relative to ${lib_dir}" >&2
            return 1
        fi
    fi

    if (( dry_run == 0 )); then
        # Verify overwatch state dir exists for live mode
        local state_dir="${KANBAN_ROOT}/projects/${project_name}/overwatch"
        if [[ ! -d "${state_dir}" ]]; then
            echo "check-push-lag: overwatch state dir missing: ${state_dir}" >&2
            return 1
        fi
    fi

    local dev_tree="${_CPL_DEV_TREE}"

    # The project's own refs (release_refs.sh): <prefix>main and <prefix>vX.Y.Z.
    local tag_prefix main_branch
    if ! tag_prefix="$(release_refs_tag_prefix "${project_name}")"; then
        echo "check-push-lag: branch_prefix for ${project_name} could not be read from ${_CPL_CFG_FILE}; its main branch and release tags are not checked this time (fix [project] branch_prefix)" >&2
        return 0
    fi
    main_branch="$(release_refs_main_branch "${tag_prefix}")"

    # The project's remote (pp_git_remote_name); an invalid git_remote_name
    # skips the check this time rather than guessing a destination.
    local remote="${_CPL_REMOTE:-}"
    if [[ -z "${remote}" ]]; then
        echo "check-push-lag: git_remote_name for ${project_name} in ${_CPL_CFG_FILE} is not a valid git remote name; its main branch and release tags are not checked this time (fix [project] git_remote_name)" >&2
        return 0
    fi

    # Detect main branch lag. Both refs are local -- the remote-tracking ref
    # is whatever the last fetch left -- so this never contacts the remote.
    local ahead
    ahead="$(_cpl_main_commits_ahead "${dev_tree}" "${main_branch}" "${remote}")"

    echo "check-push-lag: local ${main_branch} is ${ahead} commit(s) ahead of ${remote}/${main_branch}" >&2

    # Detect unpushed release tags. Only under push is the remote read
    # (ls-remote; nothing is fetched). Under no-push the project does not
    # push, so the remote is not contacted at all: tag lag against it is not
    # measured, and only main's local lag can record a row.
    local unpushed_tags=""
    local tag_count=0
    local tag_summary
    if [[ "${_CPL_DECISION}" != "push" ]]; then
        tag_summary="tag lag against ${remote} not measured"
        echo "check-push-lag: push_to_remote=${_CPL_PUSH_SETTING:-false} (not true); tag lag against ${remote} is not measured because the project does not push; ${remote} is not contacted" >&2
    else
        local read_rc=0
        _cpl_unpushed_tags "${dev_tree}" "${tag_prefix}" "${remote}" || read_rc=$?

        # The remote could not be read: its tag set is unknown, not empty.
        # One narrated row, no tag comparison and no push this run; exit 0.
        if (( read_rc != 0 )); then
            local mode_note=""
            if (( dry_run == 1 )); then
                mode_note="; dry-run"
            fi
            echo "check-push-lag: ${remote} could not be read (${_CPL_REMOTE_READ_ERROR}); tag lag not measured, nothing pushed this run" >&2
            overwatch_log_action \
                "check-push-lag" \
                "${remote}" \
                "remote-unreachable" \
                "none" \
                "Could not list release tags on remote ${remote} for project ${project_name}: ${_CPL_REMOTE_READ_ERROR}; tag lag not measured, no push attempted (${main_branch} ahead=${ahead})${mode_note}" \
            2>/dev/null || true
            return 0
        fi
        unpushed_tags="${_CPL_TAGS_ABSENT_ON_REMOTE}"

        if [[ -n "${unpushed_tags}" ]]; then
            tag_count="$(printf '%s\n' "${unpushed_tags}" | grep -c '.' 2>/dev/null)" || tag_count=0
            echo "check-push-lag: ${tag_count} unpushed local tag(s) detected" >&2
            local tag
            while IFS= read -r tag; do
                [[ -z "${tag}" ]] && continue
                echo "check-push-lag:   unpushed tag: ${tag}" >&2
            done <<< "${unpushed_tags}"
        else
            echo "check-push-lag: no unpushed tags detected" >&2
        fi
        tag_summary="unpushed tags=${tag_count}"
    fi

    # Nothing to do?
    local push_main=0
    if (( ahead > 0 )); then
        push_main=1
    fi

    if (( push_main == 0 && tag_count == 0 )); then
        if [[ "${_CPL_DECISION}" != "push" ]]; then
            echo "check-push-lag: local ${main_branch} is not ahead of ${remote}/${main_branch}; nothing staged" >&2
        else
            echo "check-push-lag: local matches ${remote}; no push needed" >&2
        fi
        return 0
    fi

    echo "check-push-lag: push lag detected (${main_branch} ahead=${ahead}, ${tag_summary})" >&2

    # The no-push decision (push_to_remote = false, or anything but an
    # explicit true): the local-ahead state is by design (local-only mode),
    # so log 'staged-by-design' and exit without pushing. This is the gate
    # that prevents OVERWATCH from pushing deliberately staged local work to
    # the remote repository on installs configured for operator-controlled
    # pushes. The row names main's local lag only; tag lag was not measured.
    if [[ "${_CPL_DECISION}" != "push" ]]; then
        echo "check-push-lag: push_to_remote=${_CPL_PUSH_SETTING:-false} (not true); local-ahead state is by design; skipping push" >&2
        overwatch_log_action \
            "check-push-lag" \
            "${dev_tree}" \
            "staged-by-design" \
            "none" \
            "push_to_remote=${_CPL_PUSH_SETTING:-false} for project ${project_name}; OVERWATCH pushes only on push_to_remote = true, so the local-ahead state is by design (${main_branch} ahead=${ahead}, ${tag_summary}); no push attempted" \
        2>/dev/null || true
        return 0
    fi

    if (( dry_run == 1 )); then
        echo "check-push-lag: [dry-run] would push ${main_branch}=${push_main} tag_count=${tag_count} to ${remote}" >&2
        overwatch_log_action \
            "check-push-lag" \
            "${dev_tree}" \
            "dry-run-push-lag-detected" \
            "none" \
            "Push lag: ${main_branch} ahead=${ahead}, unpushed tags=${tag_count}; dry-run, no action taken" \
        2>/dev/null || true
        return 0
    fi

    # Live mode: push via overwatch_halt_first_fix
    export _CPL_DEV_TREE="${dev_tree}"
    export _CPL_REMOTE="${remote}"
    export _CPL_MAIN_BRANCH="${main_branch}"
    export _CPL_PUSH_MAIN="${push_main}"
    export _CPL_UNPUSHED_TAGS="${unpushed_tags}"
    export _CPL_TAG_PREFIX="${tag_prefix}"
    export _CPL_RELEASE_STATE="${project_root}/release-state.md"

    local fix_exit=0
    overwatch_halt_first_fix _cpl_do_push || fix_exit=$?

    unset _CPL_MAIN_BRANCH _CPL_PUSH_MAIN _CPL_UNPUSHED_TAGS _CPL_TAG_PREFIX _CPL_RELEASE_STATE
    # Note: _CPL_DEV_TREE is kept (set by _cpl_resolve_env) — do not unset here

    if (( fix_exit == 3 )); then
        echo "check-push-lag: HALT_OVERWATCH guard tripped; aborting push" >&2
        return 0
    elif (( fix_exit == 4 )); then
        echo "check-push-lag: per-repo flock contended; aborting push (CM agent likely running)" >&2
        return 0
    elif (( fix_exit == 5 )); then
        echo "check-push-lag: fix deferred: HALT present; aborting push" >&2
        return 0
    elif (( fix_exit != 0 )); then
        echo "check-push-lag: push operation failed (exit ${fix_exit})" >&2
        return 1
    fi

    if [[ "${_CPL_MAIN_HELD:-0}" == "1" ]]; then
        echo "check-push-lag: push complete (${main_branch} ahead=${ahead} held: no release tag on its tip while an RC is open, tags=${tag_count} pushed)" >&2
    else
        echo "check-push-lag: push complete (${main_branch} ahead=${ahead} fixed, tags=${tag_count} pushed)" >&2
    fi
    return 0
}

# ---------------------------------------------------------------------------
# Standalone invocation entry point.
# When this script is executed directly (not sourced), call the main function.
# ---------------------------------------------------------------------------
if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
    overwatch_check_push_lag "$@"
    exit $?
fi
