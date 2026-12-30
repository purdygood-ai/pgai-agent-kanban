#!/usr/bin/env bash
# team/scripts/lib/overwatch-checks/check-orphan-rc-branches.sh
#
# OVERWATCH detection module: find and delete orphan RC branches — local and
# remote rc/* branches for which a corresponding release tag already exists.
#
# Branch names and tag names use the project's branch_prefix from project.cfg.
# With branch_prefix=ai_, orphan detection looks for ai_rc/vX.Y.Z branches and
# ai_vX.Y.Z tags.  With an empty prefix the bare names (rc/vX.Y.Z, vX.Y.Z) are
# used (existing behavior preserved).
#
# A <prefix>rc/vX.Y.Z branch is "orphan" if:
#   1. The local branch <prefix>rc/vX.Y.Z exists, AND
#   2. A git tag named <prefix>vX.Y.Z exists in the dev tree.
#
# An orphan RC branch indicates that the release completed (tag cut) but the
# RC branch was not cleaned up. CM is responsible for branch cleanup as part
# of the release flow, but when that step is missed, this check catches it.
#
# Proof before deletion: releases squash the RC onto main, so the RC tip is
# never an ancestor of main and `git branch -d` always refuses. Instead the
# branch's work is proven released through the tag: the RC tip's tree equals
# the tagged commit's tree, or the RC tip is an ancestor of the tag. The
# proof is made against one commit, read from the branch once, and only that
# commit is deleted: under the repo lock the branch is removed with
# `git update-ref -d refs/heads/<branch> <proven commit>`, which deletes the
# ref only while it still points at the proven commit. A branch whose tip
# moved after the proof is kept, the move is logged, and the next sweep
# proves the new tip afresh. A branch checked out in a worktree is never
# deleted (its delete fails, as `git branch -D` would).
#
# Corrective action (per proven branch):
#   1. Touch HALT via overwatch_halt_first_fix before any mutation.
#   2. Delete the local branch at its proven commit (git update-ref -d).
#   3. Delete the branch on the project's remote (pp_git_remote_name) only
#      when the shared push decision (pp_push_decision) answers "push"; with
#      push_to_remote = false, or an unresolved project, no remote is
#      contacted and the skip is logged. The remote delete is leased on the
#      proven commit (git push --force-with-lease=refs/heads/<branch>:<proven>
#      <remote> :refs/heads/<branch>), so the remote refuses it unless its
#      branch still points at that commit. A refused lease keeps the remote
#      branch: the sweep output and the action log say "kept" with the proven
#      commit and the remote tip (read with git ls-remote), and one
#      operator-inbox entry names the branch (written once; the local branch
#      is already gone, so no later sweep reaches it again).
#   4. Log each step via overwatch_log_action.
#
# A branch that cannot be proven released, or whose proven delete fails,
# files one bug report through intake (overwatch_deposit_bug) and is
# recorded under overwatch/orphan-rc-reported/; later sweeps log it as
# already reported and make no further attempt while the branch tip is
# unchanged. A report for a branch whose earlier report is still live is
# refused by intake as the same defect, and no second bug is filed. A
# report that files nothing (bugs/ missing, intake refused or failed)
# records nothing, so the next sweep reports the branch again.
#
# Notes:
#   - The ACTIVE RC branch (the one currently being worked) is NOT deleted.
#     OVERWATCH resolves the active RC from release-state.md and skips it.
#   - Branch deletion goes through overwatch_halt_first_fix to honor HALT.
#   - In --dry-run, no branch is deleted, no remote is contacted and no bug
#     is filed.
#
# This script is both:
#   - Sourceable (for the OVERWATCH driver): source this file and call
#     overwatch_check_orphan_rc_branches [--dry-run]
#   - Directly invokable: bash check-orphan-rc-branches.sh [--dry-run]
#
# Required environment variables (when sourced by OVERWATCH driver):
#   KANBAN_ROOT      — absolute path to the kanban root
#   OVERWATCH_PROJECT — project name (e.g. "pgai-agent-kanban")
#
# For dev tree git plumbing, the script reads dev_tree_path from:
#   $KANBAN_ROOT/projects/$OVERWATCH_PROJECT/project.cfg (preferred)
#   $KANBAN_ROOT/projects/$OVERWATCH_PROJECT/PROJECT.cfg (legacy fallback)
# or falls back to $PGAI_DEV_TREE_PATH if set.
#
# When invoked directly, KANBAN_ROOT defaults to PGAI_AGENT_KANBAN_ROOT_PATH;
# with neither set the script exits non-zero with an error naming both.
# OVERWATCH_PROJECT is kept when set, else the one project projects.cfg
# registers; with several projects registered, or none, the check refuses
# (overwatch_resolve_check_project, overwatch_config.sh).
#
# Usage:
#   bash check-orphan-rc-branches.sh [--dry-run]
#
# Exit codes:
#   0 — completed successfully (no orphan branches, or branches deleted without error)
#   1 — internal error (missing dependencies, unreadable state dir, etc.)
#
# --dry-run: scans and logs findings but does NOT delete branches or contact a remote.

# This file's directory, and the lib directory above it, as absolute paths
# resolved once at load: no function depends on the caller's current
# directory or on whether this file was named by a relative path.
_CORB_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || _CORB_SELF_DIR=""
_CORB_LIB_DIR="${_CORB_SELF_DIR%/*}"

# overwatch_registered_projects and overwatch_branch_prefix: the shared
# projects.cfg and branch_prefix readers; overwatch_deposit_bug: filing
# through intake.
# shellcheck source=../overwatch_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/../overwatch_config.sh"

# ---------------------------------------------------------------------------
# _corb_resolve_env
# Resolve KANBAN_ROOT, OVERWATCH_PROJECT, and the dev tree path.
# Sets _CORB_DEV_TREE in the calling scope.
# Returns 0 on success, 1 on failure.
# ---------------------------------------------------------------------------
_corb_resolve_env() {
    overwatch_resolve_check_project check-orphan-rc-branches || return 1

    # Resolve dev tree path: project.cfg takes precedence over env (falls back to PROJECT.cfg for legacy installs)
    local _proj_root="${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}"
    local cfg_file=""
    if [[ -f "${_proj_root}/project.cfg" ]]; then
        cfg_file="${_proj_root}/project.cfg"
    elif [[ -f "${_proj_root}/PROJECT.cfg" ]]; then
        cfg_file="${_proj_root}/PROJECT.cfg"
    fi
    _CORB_DEV_TREE=""
    # The documented dev_tree_path chain (overwatch_dev_tree, overwatch_config.sh):
    # project.cfg, then PGAI_DEV_TREE_PATH, then kanban.cfg [paths].
    _CORB_DEV_TREE="$(overwatch_dev_tree "${OVERWATCH_PROJECT}")" || _CORB_DEV_TREE=""
    if [[ -z "${_CORB_DEV_TREE}" ]]; then
        echo "check-orphan-rc-branches: cannot resolve dev tree path (set PGAI_DEV_TREE_PATH or ensure project.cfg has dev_tree_path)" >&2
        return 1
    fi
    if [[ ! -d "${_CORB_DEV_TREE}" ]]; then
        echo "check-orphan-rc-branches: dev tree path does not exist: ${_CORB_DEV_TREE}" >&2
        return 1
    fi

    # Read branch_prefix through the shared reader (pp_branch_prefix): empty
    # when unset or `branch_prefix = ""` (no prefix); an invalid value refuses.
    _CORB_BRANCH_PREFIX=""
    if [[ -n "${cfg_file}" ]]; then
        _CORB_BRANCH_PREFIX="$(overwatch_branch_prefix "${OVERWATCH_PROJECT}")" || return 1
    fi

    return 0
}

# operator_inbox_notice: the one operator-inbox entry a remote branch kept
# by its lease gets (inbox module, write_entry --once).
# shellcheck source=../operator_inbox_notice.sh
source "$(dirname "${BASH_SOURCE[0]}")/../operator_inbox_notice.sh"

# release_state_value reads Active RC through the one release-state reader.
# shellcheck source=../cm/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/../cm/common.sh"

# ---------------------------------------------------------------------------
# _corb_read_active_rc <release_state_file>
# Echo the current Active RC value from release-state.md as written, or
# "none" when the file, the heading or a value is missing.
# ---------------------------------------------------------------------------
_corb_read_active_rc() {
    release_state_value "$1" "Active RC"
}

# ---------------------------------------------------------------------------
# _corb_tag_exists <dev_tree> <version> [prefix]
# Returns 0 if a git tag matching <prefix><version> exists in the dev tree.
# <version> is the bare version e.g. "v0.21.42".
# <prefix> is the optional branch_prefix (e.g. "ai_"); default is empty.
# ---------------------------------------------------------------------------
_corb_tag_exists() {
    local dev_tree="$1"
    local version="$2"
    local prefix="${3:-}"
    local result
    result="$(git -C "${dev_tree}" tag --list "${prefix}${version}" 2>/dev/null)" || return 1
    [[ -n "${result}" ]]
}

# ---------------------------------------------------------------------------
# _corb_list_local_rc_branches <dev_tree> [prefix]
# Echo one local <prefix>rc/* branch name per line, as git prints it with
# --format, so a branch checked out in this or another worktree carries no
# "*" or "+" marker.
# Branch names are in full form: <prefix>rc/vX.Y.Z
# When prefix is empty, lists bare rc/* branches.
# ---------------------------------------------------------------------------
_corb_list_local_rc_branches() {
    local dev_tree="$1"
    local prefix="${2:-}"
    git -C "${dev_tree}" branch --list "${prefix}rc/*" --format='%(refname:short)' 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _corb_branch_tip <dev_tree> <branch>
# Echo the full commit SHA <branch> points at; empty (and return 1) when
# the branch does not exist.
# ---------------------------------------------------------------------------
_corb_branch_tip() {
    git -C "$1" rev-parse --verify --quiet "refs/heads/$2^{commit}" 2>/dev/null
}

# ---------------------------------------------------------------------------
# _corb_release_proven <dev_tree> <commit> <tag>
# Returns 0 when <commit>'s work is on the release <tag>: the commit's tree
# is the tagged commit's tree (a squash release), or the commit is an
# ancestor of the tag (a merge release). Returns 1 otherwise. The caller
# passes the branch tip it read, so the proof names one commit and the
# delete can be pinned to it.
# ---------------------------------------------------------------------------
_corb_release_proven() {
    local dev_tree="$1" commit="$2" tag="$3"
    local commit_tree tag_tree
    [[ -n "${commit}" ]] || return 1
    commit_tree="$(git -C "${dev_tree}" rev-parse --verify --quiet "${commit}^{tree}" 2>/dev/null)" || return 1
    tag_tree="$(git -C "${dev_tree}" rev-parse --verify --quiet "refs/tags/${tag}^{tree}" 2>/dev/null)" || return 1
    [[ -n "${commit_tree}" && "${commit_tree}" == "${tag_tree}" ]] && return 0
    git -C "${dev_tree}" merge-base --is-ancestor "${commit}" "refs/tags/${tag}" 2>/dev/null
}

# ---------------------------------------------------------------------------
# _corb_checked_out_at <dev_tree> <branch>
# Echo the path of the worktree that has <branch> checked out, and return
# 0; return 1 when no worktree has it checked out.
# ---------------------------------------------------------------------------
_corb_checked_out_at() {
    local dev_tree="$1" branch="$2" line wt_path=""
    while IFS= read -r line; do
        case "${line}" in
            "worktree "*) wt_path="${line#worktree }" ;;
            "branch refs/heads/${branch}")
                printf '%s\n' "${wt_path}"
                return 0
                ;;
        esac
    done < <(git -C "${dev_tree}" worktree list --porcelain 2>/dev/null)
    return 1
}

# ---------------------------------------------------------------------------
# _corb_keep_moved_branch <branch> <proven> <current> <tag>
# Narrate and log that <branch> is kept because its tip is no longer the
# <proven> commit (it is <current>, or empty when the branch is gone).
# Sets _CORB_TIP_MOVED=1.
# ---------------------------------------------------------------------------
_corb_keep_moved_branch() {
    local branch="$1" proven="$2" current="$3" tag="$4"
    local now="${current:-nothing (the branch no longer exists)}"
    _CORB_TIP_MOVED=1
    if ! declare -F pgai_emit_error_contract >/dev/null 2>&1 && [[ -f "${_CORB_LIB_DIR}/error_contract.sh" ]]; then
        # shellcheck source=../error_contract.sh
        source "${_CORB_LIB_DIR}/error_contract.sh"
    fi
    # CONVERT: a report, not a stop -- the branch is kept exactly as found
    # and the next sweep proves its new tip.
    # CENSUS-ANCHOR: orphan-rc-branches-tip-moved-01
    if declare -F pgai_emit_error_contract >/dev/null 2>&1; then
        pgai_emit_error_contract "overwatch.orphan_rc_branch_tip_moved" \
            "orphan RC branch ${branch} was kept, not deleted: its tip moved from ${proven} to ${now} after it was proven released on ${tag}; the next sweep checks the new tip." \
            "git -C $(printf '%q' "${_CORB_DEV_TREE}") for-each-ref $(printf '%q' "refs/heads/${branch}")" "${OVERWATCH_PROJECT:-}" || true
    else
        echo "check-orphan-rc-branches: ${branch} kept: its tip moved from ${proven} to ${now} after it was proven released on ${tag}" >&2
    fi
    overwatch_log_action \
        "check-orphan-rc-branches" \
        "${branch}" \
        "local-branch-kept-tip-moved" \
        "none" \
        "Orphan RC branch ${branch} kept: its tip moved from ${proven} to ${now} after it was proven released on ${tag}; only the proven commit is ever deleted, and the next sweep checks the new tip" \
    || true
}

# ---------------------------------------------------------------------------
# _corb_remote_tip <dev_tree> <remote> <branch>
# Echo the full commit SHA refs/heads/<branch> points at on <remote> (read
# with git ls-remote), or nothing when the remote has no such branch.
# Returns 1 when the remote could not be read.
# ---------------------------------------------------------------------------
_corb_remote_tip() {
    local dev_tree="$1" remote="$2" branch="$3"
    local listing sha ref
    listing="$(git -C "${dev_tree}" ls-remote "${remote}" "refs/heads/${branch}" 2>/dev/null)" || return 1
    while IFS=$' \t' read -r sha ref; do
        if [[ "${ref}" == "refs/heads/${branch}" ]]; then
            printf '%s\n' "${sha}"
            return 0
        fi
    done <<< "${listing}"
    return 0
}

# ---------------------------------------------------------------------------
# _corb_keep_remote_branch <branch> <remote> <proven> <remote_tip> <tag> <version>
# Narrate and log that <remote>/<branch> is kept because the remote refused
# the delete leased on the <proven> commit: the remote branch points at
# <remote_tip> (or a tip that could not be read). Writes one operator-inbox
# entry naming the branch (write_entry --once, so a repeat leaves the one
# open entry) and names the entry, or why none was written, in the output
# and the action log.
# ---------------------------------------------------------------------------
_corb_keep_remote_branch() {
    local branch="$1" remote="$2" proven="$3" remote_tip="$4" tag="$5" version="$6"
    local dev_tree="${_CORB_DEV_TREE}" project="${OVERWATCH_PROJECT:-}"
    local root="${KANBAN_ROOT:-}"
    local question meanwhile how_to_answer entry inbox_note
    if ! declare -F pgai_emit_error_contract >/dev/null 2>&1 && [[ -f "${_CORB_LIB_DIR}/error_contract.sh" ]]; then
        # shellcheck source=../error_contract.sh
        source "${_CORB_LIB_DIR}/error_contract.sh"
    fi

    question="OVERWATCH kept the remote branch ${remote}/${branch}: its tip is not the commit proven released on ${tag}, so the later work on it may be wanted. Keep it, or delete it?"
    meanwhile="OVERWATCH deleted the local branch ${branch} at its proven commit ${proven}. The remote delete was leased on that commit and the remote refused it: ${remote}/${branch} points at ${remote_tip}. The remote branch is left exactly as found, and OVERWATCH does not touch it again."
    how_to_answer="See the later work: git -C $(printf '%q' "${dev_tree}") fetch $(printf '%q' "${remote}") $(printf '%q' "refs/heads/${branch}") && git -C $(printf '%q' "${dev_tree}") log --oneline $(printf '%q' "${proven}")..FETCH_HEAD. To keep it, leave the branch. To discard it: git -C $(printf '%q' "${dev_tree}") push $(printf '%q' "${remote}") --delete $(printf '%q' "${branch}"). Close this entry with \`$(printf '%q' "${root}/scripts/inbox.sh") --project $(printf '%q' "${project}") close --id\` and the entry ID."
    if entry="$(operator_inbox_notice "${root}" "${project}" "rc:${version}" \
        "${question}" "${meanwhile}" "${how_to_answer}")"; then
        inbox_note="operator inbox ${entry} names it"
    else
        inbox_note="no operator-inbox entry: ${entry}"
    fi

    # CONVERT: a report, not a stop -- the remote branch is kept exactly as
    # found and the local delete already done stands.
    # CENSUS-ANCHOR: orphan-rc-branches-remote-kept-01
    if declare -F pgai_emit_error_contract >/dev/null 2>&1; then
        pgai_emit_error_contract "overwatch.orphan_rc_remote_branch_kept" \
            "remote branch ${remote}/${branch} was kept, not deleted: the delete was leased on ${proven}, the commit proven released on ${tag}, and the remote branch points at ${remote_tip}." \
            "git -C $(printf '%q' "${dev_tree}") ls-remote $(printf '%q' "${remote}") $(printf '%q' "refs/heads/${branch}")" "${project}" || true
    fi
    echo "check-orphan-rc-branches: remote branch kept: ${remote}/${branch} is at ${remote_tip}, not the proven commit ${proven}; ${inbox_note}" >&2
    overwatch_log_action \
        "check-orphan-rc-branches" \
        "${branch}" \
        "remote-branch-kept-tip-differs" \
        "none" \
        "Remote branch ${remote}/${branch} kept: the delete was leased on the proven commit ${proven} and the remote tip is ${remote_tip}; ${inbox_note}" \
    || true
}

# ---------------------------------------------------------------------------
# _corb_report_marker <project_root> <branch>
# Echo the path recording that <branch> was reported (one file per branch,
# '/' in the name written as '__').
# ---------------------------------------------------------------------------
_corb_report_marker() {
    local project_root="$1" branch="$2"
    printf '%s/overwatch/orphan-rc-reported/%s\n' "${project_root}" "${branch//\//__}"
}

# ---------------------------------------------------------------------------
# _corb_already_reported <project_root> <dev_tree> <branch>
# Returns 0 when <branch> was reported at its current tip (the marker's
# first line is that commit), 1 otherwise.
# ---------------------------------------------------------------------------
_corb_already_reported() {
    local project_root="$1" dev_tree="$2" branch="$3"
    local marker tip recorded=""
    marker="$(_corb_report_marker "${project_root}" "${branch}")"
    [[ -f "${marker}" ]] || return 1
    tip="$(git -C "${dev_tree}" rev-parse --verify --quiet "refs/heads/${branch}" 2>/dev/null)" || return 1
    IFS= read -r recorded < "${marker}" || true
    [[ "${recorded}" == "${tip}" ]]
}

# ---------------------------------------------------------------------------
# _corb_bug_text <branch> <tag> <reason>
# Print the body (everything after the title line) of the bug report
# _corb_report_unresolved files.
# ---------------------------------------------------------------------------
_corb_bug_text() {
    local branch="$1" tag="$2" reason="$3"
    printf '%s\n' \
        "**Severity:** low" \
        "" \
        "## Status" \
        "open" \
        "" \
        "## Category" \
        "bugfix" \
        "" \
        "## Symptom" \
        "The RC branch ${branch} still exists although its release tag ${tag} does; OVERWATCH did not delete it: ${reason}." \
        "" \
        "## Expected" \
        "An RC branch is removed once its release is tagged, and only when the tag provably holds its work." \
        "" \
        "## Detected At" \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        "" \
        "## Detected By" \
        "check-orphan-rc-branches (OVERWATCH)"
}

# ---------------------------------------------------------------------------
# _corb_bug_slug <branch>
# Echo the slug <branch>'s report is filed under: the branch name in
# lower-case kebab, ending in a word, so reports for two versions
# (ai_rc/v1.0.0, ai_rc/v1.0.1) never read to intake as the same defect
# filed again with a trailing counter.
# ---------------------------------------------------------------------------
_corb_bug_slug() {
    local slug="orphan-rc-branch-${1//[^A-Za-z0-9]/-}-not-deleted"
    slug="${slug,,}"
    while [[ "${slug}" == *--* ]]; do
        slug="${slug//--/-}"
    done
    printf '%s\n' "${slug}"
}

# ---------------------------------------------------------------------------
# _corb_report_unresolved <project_root> <dev_tree> <branch> <tag> <reason>
# File one bug report for an orphan RC branch OVERWATCH will not delete,
# through intake (overwatch_deposit_bug), and record the branch tip so later
# sweeps do not retry it. Intake claims the bug's number; a report the
# branch already has a live bug for is refused as the same defect, and the
# marker then names that bug. A report that files nothing writes no marker:
# the next sweep retries it, so the branch is never silenced without a bug.
# ---------------------------------------------------------------------------
_corb_report_unresolved() {
    local project_root="$1" dev_tree="$2" branch="$3" tag="$4" reason="$5"
    local bugs_dir="${project_root}/bugs"
    local marker tip bug_file="" outcome="no bug filed (bugs/ missing)" deposit_rc=0 reported=0
    marker="$(_corb_report_marker "${project_root}" "${branch}")"
    tip="$(git -C "${dev_tree}" rev-parse --verify --quiet "refs/heads/${branch}" 2>/dev/null)" || tip=""
    if [[ -d "${bugs_dir}" ]]; then
        bug_file="$(_corb_bug_text "${branch}" "${tag}" "${reason}" \
            | overwatch_deposit_bug check-orphan-rc-branches "${project_root##*/}" \
                "$(_corb_bug_slug "${branch}")" "Orphan RC branch ${branch} not deleted")" || deposit_rc=$?
        case "${deposit_rc}" in
            0) reported=1; outcome="bug filed: ${bug_file}" ;;
            2) reported=1; outcome="already filed: ${bug_file}" ;;
            *) bug_file=""; outcome="no bug filed (intake refused or failed)" ;;
        esac
    fi
    if (( reported == 0 )); then
        echo "check-orphan-rc-branches: ${branch} left in place (${reason}); ${outcome}; not recorded as reported, so the next sweep reports it again" >&2
        overwatch_log_action \
            "check-orphan-rc-branches" \
            "${branch}" \
            "orphan-rc-branch-report-failed" \
            "none" \
            "Orphan RC branch ${branch} not deleted: ${reason}; ${outcome}; the next sweep reports it again" \
        2>/dev/null || true
        return 0
    fi
    mkdir -p "$(dirname "${marker}")" 2>/dev/null || true
    printf '%s\n%s\n' "${tip}" "${bug_file:-${outcome}}" > "${marker}" 2>/dev/null || true
    echo "check-orphan-rc-branches: ${branch} left in place (${reason}); reported once (${outcome})" >&2
    overwatch_log_action \
        "check-orphan-rc-branches" \
        "${branch}" \
        "orphan-rc-branch-reported" \
        "none" \
        "Orphan RC branch ${branch} not deleted: ${reason}; ${outcome}; no further attempts while its tip is unchanged" \
    2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _corb_do_delete_branch
# Inner function invoked via overwatch_halt_first_fix for one proven orphan
# branch. Reads from environment:
#   _CORB_BRANCH_NAME — the <prefix>rc/vX.Y.Z branch name
#   _CORB_VERSION     — the version string vX.Y.Z
#   _CORB_TAG         — the release tag the branch was proven on
#   _CORB_PROVEN_TIP  — the full SHA of the commit that was proven released
#   _CORB_PUSH        — "push" when the shared push decision allows the
#                       remote delete; anything else skips it
#   _CORB_REMOTE      — the project's remote name
#
# Actions:
#   1. Under the lock, re-read the branch tip: when it is no longer
#      _CORB_PROVEN_TIP the branch is kept, the move is logged, and
#      _CORB_TIP_MOVED is set to 1 (return 0: nothing failed)
#   2. Delete the local branch at the proven commit only:
#      git update-ref -d refs/heads/<branch> <proven> (its work is proven on
#      the release tag; a squash release never makes it an ancestor of main,
#      so `git branch -d` would always refuse). A branch checked out in a
#      worktree is not deleted
#   3. Delete the branch on the remote, only when _CORB_PUSH is "push" and
#      the local delete succeeded, leased on the proven commit; a refused
#      lease whose remote tip differs keeps the remote branch, says so with
#      both commits, and writes one operator-inbox entry
#   4. Log each action via overwatch_log_action
# Sets _CORB_DELETE_ERROR to git's message when the local delete fails.
# ---------------------------------------------------------------------------
_corb_do_delete_branch() {
    local branch="${_CORB_BRANCH_NAME}"
    local version="${_CORB_VERSION}"
    local dev_tree="${_CORB_DEV_TREE}"
    local remote="${_CORB_REMOTE:-}"
    local tag="${_CORB_TAG:-${version}}"
    local proven="${_CORB_PROVEN_TIP:-}"
    local current="" checked_out=""
    _CORB_DELETE_ERROR=""
    _CORB_TIP_MOVED=0

    if [[ -z "${proven}" ]]; then
        _CORB_DELETE_ERROR="no proven commit was recorded for ${branch}, so there is nothing safe to delete"
        echo "check-orphan-rc-branches: ${branch}: ${_CORB_DELETE_ERROR}" >&2
        return 1
    fi

    # Step 1: the tip must still be the commit the proof named.
    current="$(_corb_branch_tip "${dev_tree}" "${branch}")" || current=""
    if [[ "${current}" != "${proven}" ]]; then
        _corb_keep_moved_branch "${branch}" "${proven}" "${current}" "${tag}"
        return 0
    fi

    # Step 2: Delete the local branch at the proven commit only.
    local local_del_output=""
    if checked_out="$(_corb_checked_out_at "${dev_tree}" "${branch}")"; then
        local_del_output="branch ${branch} is checked out at ${checked_out}; it is not deleted"
    else
        echo "check-orphan-rc-branches: deleting local branch ${branch} at ${proven}" >&2
        if local_del_output="$(git -C "${dev_tree}" update-ref -d "refs/heads/${branch}" "${proven}" 2>&1)"; then
            # What `git branch -D` also removes: the branch's own config section.
            git -C "${dev_tree}" config --remove-section "branch.${branch}" >/dev/null 2>&1 || true
            echo "check-orphan-rc-branches: local branch deleted: ${branch} (was ${proven})" >&2
            overwatch_log_action \
                "check-orphan-rc-branches" \
                "${branch}" \
                "local-branch-deleted" \
                "none" \
                "Orphan RC branch deleted locally: release tag ${tag} holds its work; branch ${branch} removed at its proven tip ${proven}" \
            || true
            local_del_output=""
        else
            # A commit that landed after the re-read makes the delete refuse.
            current="$(_corb_branch_tip "${dev_tree}" "${branch}")" || current=""
            if [[ "${current}" != "${proven}" ]]; then
                _corb_keep_moved_branch "${branch}" "${proven}" "${current}" "${tag}"
                return 0
            fi
            [[ -n "${local_del_output}" ]] || local_del_output="git update-ref -d failed"
        fi
    fi
    if [[ -n "${local_del_output}" ]]; then
        echo "check-orphan-rc-branches: local branch delete failed for ${branch}: ${local_del_output}" >&2
        overwatch_log_action \
            "check-orphan-rc-branches" \
            "${branch}" \
            "local-branch-delete-failed" \
            "none" \
            "Failed to delete local branch ${branch}: ${local_del_output}" \
        || true
        _CORB_DELETE_ERROR="${local_del_output}"
        # Do not attempt remote delete if local failed
        return 1
    fi

    # Step 3: Delete the remote branch (only if local delete succeeded, and
    # only for a project whose push decision is "push").
    if [[ "${_CORB_PUSH:-}" != "push" || -z "${remote}" ]]; then
        echo "check-orphan-rc-branches: push_to_remote is not in effect for this project; ${remote:-the remote} not contacted" >&2
        overwatch_log_action \
            "check-orphan-rc-branches" \
            "${branch}" \
            "remote-branch-delete-skipped" \
            "none" \
            "Remote delete of ${branch} skipped: push decision '${_CORB_PUSH:-unresolved}' (OVERWATCH contacts a remote only when the project pushes)" \
        || true
        return 0
    fi
    # Leased on the proven commit: the remote deletes its branch only while
    # it still points there, so a commit another clone pushed is never lost.
    echo "check-orphan-rc-branches: deleting remote branch ${remote}/${branch} at ${proven}" >&2
    local remote_del_output remote_tip=""
    if remote_del_output="$(git -C "${dev_tree}" push "--force-with-lease=refs/heads/${branch}:${proven}" \
        "${remote}" ":refs/heads/${branch}" 2>&1)"; then
        echo "check-orphan-rc-branches: remote branch deleted: ${remote}/${branch} (was ${proven})" >&2
        overwatch_log_action \
            "check-orphan-rc-branches" \
            "${branch}" \
            "remote-branch-deleted" \
            "none" \
            "Orphan RC branch deleted from ${remote} at its proven tip ${proven}: git push --force-with-lease=refs/heads/${branch}:${proven} ${remote} :refs/heads/${branch}" \
        || true
        return 0
    fi

    # Refused: a remote branch at another commit is kept; one that is gone
    # needs nothing; anything else is a failed delete, as before.
    if remote_tip="$(_corb_remote_tip "${dev_tree}" "${remote}" "${branch}")"; then
        if [[ -z "${remote_tip}" ]]; then
            echo "check-orphan-rc-branches: remote branch ${remote}/${branch} does not exist; nothing to delete" >&2
            overwatch_log_action \
                "check-orphan-rc-branches" \
                "${branch}" \
                "remote-branch-absent" \
                "none" \
                "Remote delete of ${branch} not needed: ${remote} has no branch ${branch}" \
            || true
            return 0
        fi
        if [[ "${remote_tip}" != "${proven}" ]]; then
            _corb_keep_remote_branch "${branch}" "${remote}" "${proven}" "${remote_tip}" "${tag}" "${version}"
            return 0
        fi
    elif [[ "${remote_del_output}" == *"stale info"* ]]; then
        _corb_keep_remote_branch "${branch}" "${remote}" "${proven}" \
            "a commit other than the proven one (its tip could not be read)" "${tag}" "${version}"
        return 0
    fi
    echo "check-orphan-rc-branches: remote branch delete failed for ${remote}/${branch}: ${remote_del_output}" >&2
    overwatch_log_action \
        "check-orphan-rc-branches" \
        "${branch}" \
        "remote-branch-delete-failed" \
        "none" \
        "Failed to delete remote branch ${remote}/${branch}: ${remote_del_output}" \
    || true
    # Local delete already succeeded; log warning but return 0 so the local
    # deletion is counted as a success — partial success is better than none.
    echo "check-orphan-rc-branches: WARNING: local branch ${branch} deleted but remote delete failed" >&2

    return 0
}

# ---------------------------------------------------------------------------
# overwatch_check_orphan_rc_branches [--dry-run]
# Main detection function. Scans local rc/* branches for orphans.
# Returns 0 on success, 1 on internal error.
# ---------------------------------------------------------------------------
overwatch_check_orphan_rc_branches() {
    local dry_run=0
    local arg
    for arg in "$@"; do
        if [[ "${arg}" == "--dry-run" ]]; then
            dry_run=1
        fi
    done

    _corb_resolve_env || return 1

    local project_name="${OVERWATCH_PROJECT}"
    local project_root="${KANBAN_ROOT}/projects/${project_name}"
    local rs_file="${project_root}/release-state.md"

    if [[ ! -d "${project_root}" ]]; then
        echo "check-orphan-rc-branches: project root does not exist: ${project_root}" >&2
        return 1
    fi

    # Source overwatch_protocol.sh if not already loaded
    if ! declare -f overwatch_log_action >/dev/null 2>&1; then
        local lib_dir
        lib_dir="${_CORB_SELF_DIR}"
        [[ -n "${lib_dir}" ]] || {
            echo "check-orphan-rc-branches: cannot resolve lib dir" >&2
            return 1
        }
        if [[ -f "${lib_dir}/../overwatch_protocol.sh" ]]; then
            # shellcheck source=/dev/null
            source "${lib_dir}/../overwatch_protocol.sh"
        else
            echo "check-orphan-rc-branches: overwatch_protocol.sh not found relative to ${lib_dir}" >&2
            return 1
        fi
    fi

    if (( dry_run == 0 )); then
        local state_dir="${KANBAN_ROOT}/projects/${project_name}/overwatch"
        if [[ ! -d "${state_dir}" ]]; then
            echo "check-orphan-rc-branches: overwatch state dir missing: ${state_dir}" >&2
            return 1
        fi
    fi

    local branch_prefix="${_CORB_BRANCH_PREFIX:-}"
    echo "check-orphan-rc-branches: project=${project_name} branch_prefix='${branch_prefix}'" >&2

    # Whether the remote delete may run: the shared push decision, and the
    # project's own remote name. Neither is consulted for a dry run.
    local push_decision="unresolved" remote=""
    if (( dry_run == 0 )); then
        local _corb_lib
        _corb_lib="${_CORB_LIB_DIR}"
        if ! declare -F pp_git_remote_name >/dev/null 2>&1 && [[ -f "${_corb_lib}/project_paths.sh" ]]; then
            # shellcheck source=../project_paths.sh
            source "${_corb_lib}/project_paths.sh"
        fi
        if ! declare -F pp_push_decision >/dev/null 2>&1 && [[ -f "${_corb_lib}/push_decision.sh" ]]; then
            # shellcheck source=../push_decision.sh
            source "${_corb_lib}/push_decision.sh"
        fi
        if declare -F pp_push_decision >/dev/null 2>&1; then
            pp_push_decision "${project_name}"
            push_decision="${PP_PUSH_DECISION}"
            [[ "${push_decision}" == "unresolved" ]] && echo "check-orphan-rc-branches: ${PP_PUSH_STATUS_LINE}" >&2
        fi
        if [[ "${push_decision}" == "push" ]] && declare -F pp_git_remote_name >/dev/null 2>&1; then
            remote="$(pp_git_remote_name --quiet "${project_name}" 2>/dev/null)" || remote=""
        fi
        echo "check-orphan-rc-branches: push decision: ${push_decision}${remote:+ (remote ${remote})}" >&2
    fi

    # Read current Active RC — never delete the currently active RC branch
    local active_rc
    active_rc="$(_corb_read_active_rc "${rs_file}")"
    echo "check-orphan-rc-branches: Active RC from release-state.md: ${active_rc}" >&2

    # List all local <prefix>rc/* branches
    local rc_branches
    rc_branches="$(_corb_list_local_rc_branches "${_CORB_DEV_TREE}" "${branch_prefix}")"

    if [[ -z "${rc_branches}" ]]; then
        echo "check-orphan-rc-branches: no local ${branch_prefix}rc/* branches found" >&2
        return 0
    fi

    echo "check-orphan-rc-branches: scanning local ${branch_prefix}rc/* branches for orphans" >&2

    # rc_prefix is the full prefix up to the version: e.g. "ai_rc/" or "rc/"
    local rc_prefix="${branch_prefix}rc/"

    local orphan_count=0
    local deleted_count=0
    local branch

    while IFS= read -r branch; do
        [[ -z "${branch}" ]] && continue

        # Extract version from branch name (<prefix>rc/vX.Y.Z -> vX.Y.Z)
        local version="${branch#"${rc_prefix}"}"
        if [[ "${version}" == "${branch}" ]]; then
            echo "check-orphan-rc-branches: skipping non-rc branch: ${branch}" >&2
            continue
        fi

        # Skip the currently active RC branch
        if [[ "${active_rc}" != "none" ]] && [[ "${version}" == "${active_rc}" ]]; then
            echo "check-orphan-rc-branches: skipping active RC branch: ${branch}" >&2
            continue
        fi

        # Check if a release tag exists for this version (with prefix applied)
        if ! _corb_tag_exists "${_CORB_DEV_TREE}" "${version}" "${branch_prefix}"; then
            local prefixed_tag="${branch_prefix}${version}"
            echo "check-orphan-rc-branches: branch ${branch}: no tag ${prefixed_tag}; not an orphan" >&2
            continue
        fi

        orphan_count=$(( orphan_count + 1 ))
        local prefixed_tag_for_log="${branch_prefix}${version}"
        echo "check-orphan-rc-branches: orphan confirmed: branch ${branch} has matching tag ${prefixed_tag_for_log}" >&2

        if _corb_already_reported "${project_root}" "${_CORB_DEV_TREE}" "${branch}"; then
            echo "check-orphan-rc-branches: ${branch} already reported at its current tip; not retried" >&2
            continue
        fi

        # The proof and the delete name one commit: the tip read here.
        local proven_tip
        proven_tip="$(_corb_branch_tip "${_CORB_DEV_TREE}" "${branch}")" || proven_tip=""
        if [[ -z "${proven_tip}" ]]; then
            echo "check-orphan-rc-branches: ${branch} no longer exists; nothing to do" >&2
            continue
        fi

        if ! _corb_release_proven "${_CORB_DEV_TREE}" "${proven_tip}" "${prefixed_tag_for_log}"; then
            local unproven_reason="its tip's tree differs from ${prefixed_tag_for_log} and it is not an ancestor of the tag, so its work cannot be proven released"
            if (( dry_run == 1 )); then
                echo "check-orphan-rc-branches: [dry-run] would report ${branch}: ${unproven_reason}" >&2
                continue
            fi
            _corb_report_unresolved "${project_root}" "${_CORB_DEV_TREE}" "${branch}" "${prefixed_tag_for_log}" "${unproven_reason}"
            continue
        fi

        if (( dry_run == 1 )); then
            echo "check-orphan-rc-branches: [dry-run] would delete local branch ${branch} (and the remote one when the project pushes)" >&2
            overwatch_log_action \
                "check-orphan-rc-branches" \
                "${branch}" \
                "dry-run-orphan-rc-branch-detected" \
                "none" \
                "Orphan RC branch detected: tag ${prefixed_tag_for_log} exists; dry-run, no deletion attempted" \
            2>/dev/null || true
            continue
        fi

        # Live mode: delete branch via overwatch_halt_first_fix
        export _CORB_BRANCH_NAME="${branch}"
        export _CORB_VERSION="${version}"
        export _CORB_TAG="${prefixed_tag_for_log}"
        export _CORB_PROVEN_TIP="${proven_tip}"
        export _CORB_DEV_TREE="${_CORB_DEV_TREE}"
        export _CORB_PUSH="${push_decision}"
        export _CORB_REMOTE="${remote}"
        _CORB_DELETE_ERROR=""
        _CORB_TIP_MOVED=0

        local fix_exit=0
        overwatch_halt_first_fix _corb_do_delete_branch || fix_exit=$?

        unset _CORB_BRANCH_NAME _CORB_VERSION _CORB_TAG _CORB_PROVEN_TIP _CORB_PUSH _CORB_REMOTE

        if (( fix_exit == 3 )); then
            echo "check-orphan-rc-branches: HALT_OVERWATCH guard tripped; aborting" >&2
            return 0
        elif (( fix_exit == 4 )); then
            echo "check-orphan-rc-branches: per-repo flock contended; aborting" >&2
            return 0
        elif (( fix_exit == 5 )); then
            echo "check-orphan-rc-branches: fix deferred: HALT present; aborting" >&2
            return 0
        elif (( fix_exit != 0 )); then
            echo "check-orphan-rc-branches: delete failed for ${branch} (exit ${fix_exit})" >&2
            _corb_report_unresolved "${project_root}" "${_CORB_DEV_TREE}" "${branch}" "${prefixed_tag_for_log}" \
                "deleting it failed: ${_CORB_DELETE_ERROR:-exit ${fix_exit}}"
            continue
        elif [[ "${_CORB_TIP_MOVED:-0}" == "1" ]]; then
            continue
        fi

        deleted_count=$(( deleted_count + 1 ))

    done <<< "${rc_branches}"

    echo "check-orphan-rc-branches: complete; found ${orphan_count} orphan(s), deleted ${deleted_count}" >&2
    return 0
}

# ---------------------------------------------------------------------------
# Standalone invocation entry point.
# When this script is executed directly (not sourced), call the main function.
# ---------------------------------------------------------------------------
if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
    overwatch_check_orphan_rc_branches "$@"
    exit $?
fi
