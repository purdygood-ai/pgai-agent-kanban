#!/usr/bin/env bash
# team/scripts/lib/git_checkout.sh
# A branch checkout and a `git worktree add` whose result is what git did,
# not what the repository's post-checkout hook returned.
#
# git runs a repository's `post-checkout` hook after the checkout is
# complete and returns the hook's failure as its own exit status: 1 for a
# `git checkout` whatever the hook's own status was, the hook's status for a
# `git worktree add`. These functions run the git command as given; when it
# exits with a status other than 0 they look at where git ended and count a
# checkout or a worktree that git has made as made. The hook still runs, as
# often as before; hooks are never turned off (a hook may install packages
# or fetch files the work needs).
#
# Public functions
# ----------------
#   git_checkout [--silent] <tree> <git checkout arguments...>
#       Runs `git -C <tree> checkout <arguments...>`. Returns 0 when git
#       exits 0, or when it exits with another status but the checkout was
#       made: HEAD is on the wanted branch (the branch argument, or the name
#       given to -b, -B or --orphan), or is detached when --detach was asked,
#       and the index has no unmerged path. Otherwise it returns git's own
#       status. Exit status 128 is always git's own refusal (a locked index,
#       a branch another worktree holds). A call that restores files (one
#       with `--` or more than one path or branch argument) gets git's own
#       status back unexamined.
#   git_worktree_add [--silent] <repo> <git worktree add arguments...>
#       Runs `git -C <repo> worktree add <arguments...>`, the arguments in
#       the order given. Returns 0 when git exits 0, or when it exits with
#       another status other than 128 but the worktree was made: the `.git`
#       file at its path is there and the worktree's entry has no `locked`
#       file (git deletes the folder of an add it could not finish; a killed
#       add leaves the lock). Otherwise it returns git's own status.
#
#   --silent   git's own stdout and stderr (the hook's output included) go to
#              /dev/null; the line below still goes to stderr.
#
# A missing <tree> or <repo> argument returns 2 with one stderr line; git is
# not started.
#
# When a checkout or a worktree counts as made after a status other than 0,
# both functions print one stderr line that names the post-checkout hook and
# git's exit status, and leave the same line in GIT_CHECKOUT_HOOK_NOTE (empty
# after every other call), so a caller with a log of its own can record it
# there. git's own output is never redirected without --silent.
#
# Cost: one git start when git exits 0, as a plain `git checkout` or
# `git worktree add`; one more `git status` after a checkout that exited with
# another status (other than 128); no more process after a worktree add.
# No subshell otherwise.
#
# Function-only file with an include guard: sourcing it has no other effect.
#
# Usage:
#   source "$(dirname "${BASH_SOURCE[0]}")/git_checkout.sh"
#   git_checkout "$tree" -q "$branch" >/dev/null || return 1
#   git_worktree_add "$repo" --detach "$path" "$ref" >/dev/null || return 1

[[ -n "${_PGAI_GIT_CHECKOUT_SH_LOADED:-}" ]] && return 0
_PGAI_GIT_CHECKOUT_SH_LOADED=1

GIT_CHECKOUT_HOOK_NOTE=""

# _gco_hook_note <exit status> <where> <what was made> <git words...>
# Prints the one line naming the hook and keeps it in GIT_CHECKOUT_HOOK_NOTE.
_gco_hook_note() {
    local _rc="$1" _where="$2" _made="$3"
    shift 3
    GIT_CHECKOUT_HOOK_NOTE="git_checkout.sh: 'git $*' in ${_where} exited ${_rc} after the ${_made} was made: the repository's post-checkout hook failed; going on with the ${_made}"
    printf '%s\n' "$GIT_CHECKOUT_HOOK_NOTE" >&2
}

# _gco_checkout_made <tree> <git checkout arguments...>
# 0 when the checkout the arguments ask for is in place in <tree>; one
# `git status` start.
_gco_checkout_made() {
    local _tree="$1" _want="" _detach=0 _positionals=0 _arg _line _head="" _unmerged=0 _status
    shift
    while [[ $# -gt 0 ]]; do
        _arg="$1"
        shift
        case "$_arg" in
            --) return 1 ;;
            --detach) _detach=1 ;;
            -b|-B|--orphan)
                [[ $# -gt 0 ]] || return 1
                _want="$1"
                shift
                ;;
            -*) ;;
            *)
                _positionals=$((_positionals + 1))
                [[ -n "$_want" || $_detach -eq 1 ]] || _want="$_arg"
                ;;
        esac
    done
    # More than one path or branch argument restores files.
    if [[ $_positionals -gt 1 ]]; then
        return 1
    fi
    if [[ $_detach -eq 1 ]]; then
        _want=""
    elif [[ -z "$_want" ]]; then
        return 1
    fi
    _status="$(git --no-optional-locks -C "$_tree" status --porcelain=v2 --branch --untracked-files=no \
        --ignore-submodules=all 2>/dev/null)" || return 1
    while IFS= read -r _line; do
        case "$_line" in
            "# branch.head "*) _head="${_line#"# branch.head "}" ;;
            "u "*) _unmerged=1 ;;
        esac
    done <<< "$_status"
    [[ $_unmerged -eq 0 ]] || return 1
    if [[ $_detach -eq 1 ]]; then
        [[ "$_head" == "(detached)" ]]
    else
        [[ "$_head" == "$_want" ]]
    fi
}

# _gco_worktree_made <repo> <git worktree add arguments...>
# 0 when the worktree the arguments name has its .git file and no lock;
# reads files only, starts no process.
_gco_worktree_made() {
    local _repo="$1" _path="" _keep_lock=0 _arg _gitdir=""
    shift
    while [[ $# -gt 0 ]]; do
        _arg="$1"
        shift
        case "$_arg" in
            -b|-B|--orphan|--reason)
                [[ $# -gt 0 ]] || return 1
                shift
                ;;
            --lock) _keep_lock=1 ;;
            --) ;;
            -*) ;;
            *) [[ -n "$_path" ]] || _path="$_arg" ;;
        esac
    done
    [[ -n "$_path" ]] || return 1
    [[ "$_path" == /* ]] || _path="${_repo}/${_path}"
    [[ -f "${_path}/.git" ]] || return 1
    IFS= read -r _gitdir < "${_path}/.git" || [[ -n "$_gitdir" ]] || return 1
    [[ "$_gitdir" == "gitdir: "* ]] || return 1
    _gitdir="${_gitdir#gitdir: }"
    [[ "$_gitdir" == /* ]] || _gitdir="${_path}/${_gitdir}"
    [[ -f "${_gitdir}/HEAD" ]] || return 1
    [[ $_keep_lock -eq 1 || ! -e "${_gitdir}/locked" ]]
}

git_checkout() {
    local _silent=0 _rc=0
    GIT_CHECKOUT_HOOK_NOTE=""
    if [[ "${1:-}" == "--silent" ]]; then
        _silent=1
        shift
    fi
    local _tree="${1:-}"
    if [[ -z "$_tree" ]]; then
        echo "git_checkout.sh: git_checkout: the tree argument is required" >&2
        return 2
    fi
    shift
    if [[ $_silent -eq 1 ]]; then
        git -C "$_tree" checkout "$@" >/dev/null 2>&1 || _rc=$?
    else
        git -C "$_tree" checkout "$@" || _rc=$?
    fi
    [[ $_rc -ne 0 ]] || return 0
    [[ $_rc -ne 128 ]] || return "$_rc"
    _gco_checkout_made "$_tree" "$@" || return "$_rc"
    _gco_hook_note "$_rc" "$_tree" checkout checkout "$@"
    return 0
}

git_worktree_add() {
    local _silent=0 _rc=0
    GIT_CHECKOUT_HOOK_NOTE=""
    if [[ "${1:-}" == "--silent" ]]; then
        _silent=1
        shift
    fi
    local _repo="${1:-}"
    if [[ -z "$_repo" ]]; then
        echo "git_checkout.sh: git_worktree_add: the repository argument is required" >&2
        return 2
    fi
    shift
    if [[ $_silent -eq 1 ]]; then
        git -C "$_repo" worktree add "$@" >/dev/null 2>&1 || _rc=$?
    else
        git -C "$_repo" worktree add "$@" || _rc=$?
    fi
    [[ $_rc -ne 0 ]] || return 0
    [[ $_rc -ne 128 ]] || return "$_rc"
    _gco_worktree_made "$_repo" "$@" || return "$_rc"
    _gco_hook_note "$_rc" "$_repo" worktree worktree add "$@"
    return 0
}
