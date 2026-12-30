#!/usr/bin/env bash
# team/scripts/lib/cm/release_set_aside.sh
#
# CM release stage: uncommitted changes in the development tree are set
# aside before the release checks out its RC branch and put back when the
# run exits, so a release neither ships nor deletes a change nobody
# committed, and does not stop on one. Sourced by release_preflight.sh.
#
# Public entry points
# -------------------
#   cm_release_free_rc_branch
#       Called by cm_release_preflight just before cm_release_set_aside_changes
#       at Step 4a. Detaches each linked worktree checked out on RC_BRANCH
#       (`git checkout --detach`, which keeps its files, uncommitted ones
#       included; a locked worktree is detached like any other), with one
#       line naming it, so the checkout of RC_BRANCH in the dev tree is not
#       refused. The dev tree itself, the main worktree, a worktree on any
#       other branch and a --decide-only run are left alone, and nothing is
#       printed when no worktree holds the branch. A worktree git cannot
#       detach (a merge in progress in it) is one WARNING naming it; the
#       checkout then stops as it would have.
#   cm_release_set_aside_changes
#       Called by cm_release_preflight just before Step 4a's checkout. When a
#       tracked file has a staged or unstaged change, puts the changes in a
#       git stash whose message names the project and the version
#       (cm_release_set_aside_message) and prints one line naming it. Left
#       alone: release-notes/<version>.md (the release itself leaves it
#       modified when it stops at Step 4e), untracked files, and a
#       --decide-only run. A file announced with `git add -N` is staged
#       with its content first, so the stash carries it. Whether a stash was
#       made is read from the stash list, not git's exit status. Staged
#       notes are taken out of the index for the push and staged again
#       after it, since git stash records the whole index whatever its
#       pathspec: the stash never holds them. A clean
#       tree, or one where only a submodule differs (git stash does not carry
#       it), makes no stash and prints nothing. A stash git refuses (an index
#       in the middle of a merge) is one WARNING, and the run goes on with
#       the changes in the tree.
#   cm_release_put_back_changes
#       Called by cm_release_cleanup_on_exit on every exit, after any
#       rollback. Puts back each stash whose message is this release's,
#       newest first, with one line each, staged changes staged again (or,
#       when the staged part does not apply, as unstaged changes); staged
#       release notes are out of the index while a stash is applied and are
#       staged again after. A stash is found by its message,
#       never its position, since every worktree of the repository shares
#       the list: the next run of a version puts back a stash a killed run
#       left behind, and a stash with any other message is never touched.
#       A stash that does not apply to the tree the release leaves is kept:
#       any conflict its apply left is cleared (the paths it touches return
#       to HEAD), and one operator inbox entry names its commit and the
#       command that applies it. First it settles the copies of ignored files
#       cm_release_resume_tagged_rc made (pgai_agent_kanban.cm.ignored_files
#       put-back): a file that is gone is put back with one line, and the copy
#       of a file the release replaced is kept and named in one line. Nothing
#       here changes the exit status.
#   cm_release_set_aside_message
#       Prints the stash message: "cm-release set aside uncommitted changes:
#       project <name>, release <version>".
#
# Globals read: PROJECT_NAME, ACTIVE_RC, RC_BRANCH, REPO_ROOT, KANBAN_ROOT
# (else PGAI_AGENT_KANBAN_ROOT_PATH), _CM_DECIDE_ONLY. Dependencies at call
# time: pp_run_ops (pp_run_ops.sh) for the inbox entry, narrated as not
# written when absent; git_checkout (git_checkout.sh) for the detach when
# loaded, so a failing post-checkout hook does not count as a refusal. No inline Python: the entry is written by
# pgai_agent_kanban.overwatch.inbox.

# Guard against double-sourcing.
if declare -F cm_release_set_aside_changes >/dev/null 2>&1; then
    return 0
fi

# cm_release_set_aside_message -- entry point (see header doc above).
cm_release_set_aside_message() {
  printf 'cm-release set aside uncommitted changes: project %s, release %s\n' "${PROJECT_NAME:-}" "${ACTIVE_RC:-}"
}

# cm_release_free_rc_branch -- entry point (see header doc above).
cm_release_free_rc_branch() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  local line path="" own out rc first=true
  local -a pinned=()
  own="$(cd "$REPO_ROOT" 2>/dev/null && pwd -P)" || own="$REPO_ROOT"
  # The first record is the main worktree, which is never detached here.
  while IFS= read -r line; do
    case "$line" in
      "worktree "*) path="${line#worktree }" ;;
      "branch refs/heads/${RC_BRANCH}") [[ "$first" == true ]] || pinned+=("$path") ;;
      "") first=false ;;
    esac
  done < <(git -C "$REPO_ROOT" worktree list --porcelain 2>/dev/null)
  for path in ${pinned[@]+"${pinned[@]}"}; do
    [[ "$(cd "$path" 2>/dev/null && pwd -P)" != "$own" ]] || continue
    rc=0
    if declare -F git_checkout >/dev/null 2>&1; then
      out="$(git_checkout "$path" --quiet --detach 2>&1)" || rc=$?
    else
      out="$(git -C "$path" checkout --quiet --detach 2>&1)" || rc=$?
    fi
    if [[ $rc -eq 0 ]]; then
      [[ -z "$out" ]] || printf '%s\n' "$out" >&2
      echo "[Step 4a] Detached the worktree at ${path} from ${RC_BRANCH}; its files are left as they are."
    else
      echo "[Step 4a] WARNING: the worktree at ${path} is checked out on ${RC_BRANCH} and could not be detached (git exit ${rc}: ${out//$'\n'/ }); the checkout of ${RC_BRANCH} below stops on it." >&2
    fi
  done
  return 0
}

# _cm_release_set_aside_unstage_notes: when release-notes/<version>.md is
# staged, prints its index entry as `git ls-files --stage` gives it ("-"
# for a staged deletion) and unstages it, its file in the tree left as it
# is. git stash push records the whole index whatever its pathspec, so the
# notes are out of the index around the push and around each apply.
_cm_release_set_aside_unstage_notes() {
  local notes="release-notes/${ACTIVE_RC}.md" entry rc=0
  git -C "$REPO_ROOT" diff --cached --quiet -- "$notes" >/dev/null 2>&1 || rc=$?
  [[ $rc -eq 1 ]] || return 0
  entry="$(git -C "$REPO_ROOT" ls-files --stage -- "$notes" 2>/dev/null)"
  git -C "$REPO_ROOT" reset --quiet -- "$notes" >/dev/null 2>&1 || return 0
  printf '%s\n' "${entry:--}"
}

# _cm_release_set_aside_restage_notes <entry>: stages the notes again as
# _cm_release_set_aside_unstage_notes printed them; an empty <entry> does nothing.
_cm_release_set_aside_restage_notes() {
  local entry="$1"
  if [[ "$entry" == "-" ]]; then
    git -C "$REPO_ROOT" update-index --force-remove -- "release-notes/${ACTIVE_RC}.md" >/dev/null 2>&1
  elif [[ -n "$entry" ]]; then
    printf '%s\n' "$entry" | git -C "$REPO_ROOT" update-index --index-info >/dev/null 2>&1
  fi
  return 0
}

# cm_release_set_aside_changes -- entry point (see header doc above).
cm_release_set_aside_changes() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  local message out="" rc=0 sha="" before="" entry notes
  local -a spec=(":/" ":(top,exclude)release-notes/${ACTIVE_RC}.md") announced=()
  [[ -n "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=no -- "${spec[@]}" 2>/dev/null)" ]] || return 0
  message="$(cm_release_set_aside_message)"
  # git stash refuses every change while a file announced with `git add -N`
  # is in the index; staged with its content, the file is carried and comes
  # back staged. --force: an ignore rule may match a file announced that way.
  mapfile -d '' -t announced < <(git -C "$REPO_ROOT" diff -z --name-only --diff-filter=A -- "${spec[@]}" 2>/dev/null)
  if [[ ${#announced[@]} -gt 0 ]]; then
    git --literal-pathspecs -C "$REPO_ROOT" add --force -- "${announced[@]}" >/dev/null 2>&1 || true
  fi
  # Whether the changes were set aside is read from the stash list, never
  # from the exit status: git may store the entry and still exit 1, or exit
  # 0 and store nothing when only a submodule differs.
  before="$(_cm_release_set_aside_stashes)"
  notes="$(_cm_release_set_aside_unstage_notes)"
  out="$(git -C "$REPO_ROOT" stash push --quiet --message "$message" -- "${spec[@]}" 2>&1)" || rc=$?
  _cm_release_set_aside_restage_notes "$notes"
  while IFS= read -r entry; do
    if [[ -n "$entry" && $'\n'"${before}"$'\n' != *$'\n'"${entry}"$'\n'* ]]; then
      sha="$entry"
      break
    fi
  done < <(_cm_release_set_aside_stashes)
  if [[ -z "$sha" ]]; then
    # Nothing stored and git exited 0: only a submodule differs, which git
    # stash does not carry and the release never touches.
    [[ $rc -eq 0 ]] && return 0
    echo "[cm-release] WARNING: the uncommitted changes to tracked files in ${REPO_ROOT} could not be set aside (git stash exit ${rc}: ${out//$'\n'/ }); the release goes on with them in the tree." >&2
    return 0
  fi
  echo "[cm-release] Set aside the uncommitted changes to tracked files in ${REPO_ROOT} as git stash ${sha:0:7} (\"${message}\"); they are put back when this run exits."
  return 0
}

# _cm_release_set_aside_stashes: the commit of each stash whose message is
# this release's, newest first, one per line.
_cm_release_set_aside_stashes() {
  local message sha subject list
  message="$(cm_release_set_aside_message)"
  list="$(git -C "$REPO_ROOT" stash list --format='%H%x09%gs' 2>/dev/null)" || return 0
  while IFS=$'\t' read -r sha subject; do
    [[ -n "$sha" && "$subject" == *": ${message}" ]] && printf '%s\n' "$sha"
  done <<<"$list"
  return 0
}

# _cm_release_set_aside_drop <sha>: drops the stash entry holding commit
# <sha>, re-found by commit since another worktree may have moved it.
_cm_release_set_aside_drop() {
  local sha="$1" ref commit list
  list="$(git -C "$REPO_ROOT" stash list --format='%gd%x09%H' 2>/dev/null)" || return 0
  while IFS=$'\t' read -r ref commit; do
    if [[ "$commit" == "$sha" ]]; then
      git -C "$REPO_ROOT" stash drop --quiet "$ref" >/dev/null 2>&1
      return 0
    fi
  done <<<"$list"
  return 0
}

# _cm_release_set_aside_report <sha>: the one operator inbox entry, and the
# one line, for a stash that was kept because it does not apply.
_cm_release_set_aside_report() {
  local sha="$1" branch remedy root inbox_list out="" rc=0 entry=""
  branch="$(git -C "$REPO_ROOT" symbolic-ref --quiet --short HEAD 2>/dev/null)" || branch="the detached HEAD"
  remedy="git -C $(printf '%q' "$REPO_ROOT") stash apply ${sha}"
  root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
  inbox_list="$(printf '%q' "${root}/scripts/inbox.sh") --project $(printf '%q' "${PROJECT_NAME:-}") list"
  local -a args=(write_entry --kanban-root "$root" --project "${PROJECT_NAME:-}" --source "rc:${ACTIVE_RC}"
    --question "The release of ${ACTIVE_RC} set aside uncommitted changes in ${REPO_ROOT} as git stash ${sha}, and they do not apply to ${branch} as the release left it. Apply the stash by hand and resolve the conflict?"
    --meanwhile "The release kept its own exit status. The stash is kept, and the development tree holds none of its changes."
    --how-to-answer "Remedy: ${remedy}"$'\n'"Then drop the entry from \`git -C $(printf '%q' "$REPO_ROOT") stash list\`. List this inbox entry with \`${inbox_list}\` and close it with the same script's close command."
    --once)
  if declare -F pp_run_ops >/dev/null 2>&1; then
    out="$(pp_run_ops pgai_agent_kanban.overwatch.inbox "${args[@]}" 2>&1)" || rc=$?
  else
    out="pp_run_ops is not loaded"; rc=127
  fi
  [[ $rc -eq 0 && "$out" =~ (INBOX-[0-9]+) ]] && entry="${BASH_REMATCH[1]}"
  local where="operator inbox ${entry} names it"
  [[ -n "$entry" ]] || where="its operator inbox entry could not be written (exit ${rc}: ${out//$'\n'/ })"
  echo "[cm-release] WARNING: kept git stash ${sha} (\"$(cm_release_set_aside_message)\"): its changes do not apply to ${branch}, so the tree holds none of them, and ${where}. Apply it with: ${remedy}" >&2
  return 0
}

# _cm_release_set_aside_put_back <sha>: puts one stash back, or keeps and
# reports it (see the header). An apply is tried only when every path the
# stash touches is unchanged from HEAD, so clearing a failed apply returns
# those paths to HEAD and loses nothing. The index is put back with the
# files; when its part does not apply, the files alone are put back.
_cm_release_set_aside_put_back() {
  local sha="$1" p
  local -a paths=()
  mapfile -d '' -t paths < <(git -C "$REPO_ROOT" diff -z --name-only "${sha}^1" "$sha" 2>/dev/null
    git -C "$REPO_ROOT" diff -z --name-only "${sha}^1" "${sha}^2" 2>/dev/null)
  if [[ ${#paths[@]} -gt 0 \
        && -z "$(git --literal-pathspecs -C "$REPO_ROOT" status --porcelain --ignored -- "${paths[@]}" 2>/dev/null)" ]]; then
    if git -C "$REPO_ROOT" stash apply --index --quiet "$sha" >/dev/null 2>&1 \
        || git -C "$REPO_ROOT" stash apply --quiet "$sha" >/dev/null 2>&1; then
      _cm_release_set_aside_drop "$sha"
      echo "[cm-release] Put back the uncommitted changes set aside in git stash ${sha:0:7} (\"$(cm_release_set_aside_message)\")."
      return 0
    fi
    for p in "${paths[@]}"; do
      if git -C "$REPO_ROOT" cat-file -e "HEAD:${p}" 2>/dev/null; then
        git --literal-pathspecs -C "$REPO_ROOT" checkout --quiet HEAD -- "$p" >/dev/null 2>&1
      else
        git --literal-pathspecs -C "$REPO_ROOT" rm --quiet --cached --ignore-unmatch -- "$p" >/dev/null 2>&1
        rm -f -- "${REPO_ROOT}/${p}"
      fi
    done
  fi
  _cm_release_set_aside_report "$sha"
}

# cm_release_put_back_changes -- entry point (see header doc above).
cm_release_put_back_changes() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  [[ -n "${REPO_ROOT:-}" && -n "${ACTIVE_RC:-}" && -n "${PROJECT_NAME:-}" ]] || return 0
  pp_run_ops pgai_agent_kanban.cm.ignored_files put-back --repo "$REPO_ROOT" --label "[cm-release]"
  local sha notes
  local -a shas=()
  mapfile -t shas < <(_cm_release_set_aside_stashes)
  [[ ${#shas[@]} -gt 0 ]] || return 0
  notes="$(_cm_release_set_aside_unstage_notes)"
  for sha in "${shas[@]}"; do
    _cm_release_set_aside_put_back "$sha"
  done
  _cm_release_set_aside_restage_notes "$notes"
  return 0
}
