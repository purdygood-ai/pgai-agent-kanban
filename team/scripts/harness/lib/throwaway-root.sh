#!/usr/bin/env bash
# team/scripts/harness/lib/throwaway-root.sh
#
# Generic throwaway-kanban-root builder for demo/behavioral harnesses.
#
# Not hard-wired to any one demo: a caller names a slug and gets back a
# fresh, unique directory suitable for use as PGAI_AGENT_KANBAN_ROOT_PATH,
# plus a helper to stand up a scratch git repo inside that same space. The
# helloworld-flow-check.sh harness is the first consumer; a later loop
# pointing a different demo at this file should not need to edit it.
#
# Public functions
# ----------------
#   harness_new_throwaway_root <slug>
#       Echoes the path of a freshly created, uniquely named directory
#       under $PGAI_AGENT_KANBAN_TEMP_DIR/harness/<slug>/ (resolved via
#       team/scripts/lib/temp.sh's pgai_temp_dir — never a bare tmp path).
#       Every call returns a brand-new directory, so consecutive runs never
#       collide and never require the caller to clean up a previous run's
#       output before starting a new one.
#
#   harness_init_scratch_repo <repo_path> <main_branch> <readme_path>
#       Creates <repo_path> by running the first fenced command block under
#       <readme_path>'s "### 1." setup heading -- the demo README's own
#       "make a local scratch repo" step, verbatim -- with HOME set to
#       <repo_path>'s parent, so the README's ~/<dir> is <repo_path> when
#       <dir> is its basename. Git runs with no global or system config and
#       a harness identity from the environment, so the result does not
#       depend on the host. Then sets repo-local user.name/user.email (never
#       touches ~/.gitconfig) and fails unless <repo_path> is a repository
#       holding branch <main_branch>: a README step that leaves the branch
#       out fails the harness instead of passing behind it.
#       Refuses rather than acting when <repo_path> already
#       resolves to a git repository -- fresh or not, born or unborn --
#       because that shape means the caller pointed this function at an
#       existing checkout instead of a throwaway scratch directory, and
#       the README's `git commit --allow-empty` step would otherwise plant a
#       real, unaccounted-for commit into whatever that checkout has
#       currently checked out. Always pass a directory this function (or
#       harness_new_throwaway_root) created fresh.
#
#   harness_readme_setup_block <readme_path> <step_number>
#       Prints the first fenced command block after the level-3 README
#       heading that starts with "<step_number>." ("### 1. ..."). Returns 1,
#       printing nothing, when there is no such heading or block.
#
# Sourcing
# --------
#   SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
#   source "${SCRIPT_DIR}/lib/throwaway-root.sh"
#
# This file sources team/scripts/lib/temp.sh itself (self-locating from its
# own path two directories up: harness/lib -> scripts/lib) so callers do not
# need to source it separately first.

[[ -n "${_HARNESS_THROWAWAY_ROOT_SH_LOADED:-}" ]] && return 0
_HARNESS_THROWAWAY_ROOT_SH_LOADED=1

_HARNESS_THROWAWAY_ROOT_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../lib/temp.sh
source "${_HARNESS_THROWAWAY_ROOT_LIB_DIR}/../../lib/temp.sh"

# ---------------------------------------------------------------------------
# harness_new_throwaway_root <slug>
# ---------------------------------------------------------------------------
harness_new_throwaway_root() {
  local slug="${1:?harness_new_throwaway_root: slug argument required}"
  local parent
  parent="$(pgai_temp_subdir "harness/${slug}")"
  local root
  root="$(mktemp -d "${parent}/run.XXXXXX")"
  printf '%s\n' "$root"
}

# ---------------------------------------------------------------------------
# harness_readme_setup_block <readme_path> <step_number>
# ---------------------------------------------------------------------------
harness_readme_setup_block() {
  local readme="${1:?harness_readme_setup_block: readme_path argument required}"
  local step="${2:?harness_readme_setup_block: step_number argument required}"
  [[ -f "$readme" ]] || return 1
  # The demo READMEs number their setup steps as level-3 headings
  # ("### 1. ..."); level-2 sections are the shared section reader's, and
  # this reads none. Loose on spacing. Fence: ``` with an optional language
  # word, leading spaces allowed.
  awk -v step="$step" '
    BEGIN { in_step = 0; in_block = 0; found = 0 }
    in_block {
      if ($0 ~ /^[[:space:]]*```[[:space:]]*$/) { found = 1; exit }
      print
      next
    }
    /^#{3}[[:space:]]/ {
      line = $0
      sub(/^#{3}[[:space:]]+/, "", line)
      in_step = (index(line, step ".") == 1)
      next
    }
    in_step && /^[[:space:]]*```[A-Za-z]*[[:space:]]*$/ { in_block = 1; next }
    END { exit(found ? 0 : 1) }
  ' "$readme"
}

# ---------------------------------------------------------------------------
# harness_init_scratch_repo <repo_path> <main_branch> <readme_path>
# ---------------------------------------------------------------------------
harness_init_scratch_repo() {
  local repo_path="${1:?harness_init_scratch_repo: repo_path argument required}"
  local main_branch="${2:?harness_init_scratch_repo: main_branch argument required}"
  local readme="${3:?harness_init_scratch_repo: readme_path argument required}"

  mkdir -p "$repo_path"

  # Refuse a directory that is already inside a git repository:
  # `git -C <dir> rev-parse --git-dir` succeeds whether <dir> IS a repo
  # root or is merely NESTED inside one, so this catches both "repo_path
  # is the caller's real checkout" and "repo_path is a subdirectory of
  # it" -- the two shapes that let the README's empty commit land
  # somewhere it does not belong. A directory this function has never
  # touched (the only contract it promises) has no .git anywhere above
  # it, so the check never false-positives on the normal call pattern.
  if git -C "$repo_path" rev-parse --git-dir >/dev/null 2>&1; then
    echo "harness_init_scratch_repo: refusing -- '${repo_path}' is already inside a git repository." >&2
    echo "This function only initializes a FRESH scratch repo; it must never run against an existing checkout." >&2
    echo "Pass a fresh, empty directory instead (e.g. one returned by harness_new_throwaway_root)." >&2
    return 1
  fi

  local block
  if ! block="$(harness_readme_setup_block "$readme" 1)" || [[ -z "$block" ]]; then
    echo "harness_init_scratch_repo: no command block under a '1.' setup heading in ${readme}." >&2
    echo "The scratch repo is built from the demo README's own setup step; restore that step's fenced block." >&2
    return 1
  fi

  # The README's block runs as written. HOME is the repo's parent, so its
  # ~/<basename> path is repo_path; no global or system git config is read
  # (init.defaultBranch on the host cannot supply a branch the README left
  # out), and the commit identity comes from the environment.
  local parent output
  parent="$(cd "$(dirname "$repo_path")" && pwd)"
  if ! output="$(
    cd "$parent" && env -u XDG_CONFIG_HOME -u GIT_DIR -u GIT_WORK_TREE \
      HOME="$parent" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
      GIT_AUTHOR_NAME="PGAI Harness" GIT_AUTHOR_EMAIL="harness@pgai.local" \
      GIT_COMMITTER_NAME="PGAI Harness" GIT_COMMITTER_EMAIL="harness@pgai.local" \
      bash -euo pipefail -c "$block" 2>&1
  )"; then
    echo "harness_init_scratch_repo: the setup step in ${readme} failed:" >&2
    printf '%s\n' "$output" >&2
    return 1
  fi

  local toplevel
  toplevel="$(git -C "$repo_path" rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ "$toplevel" != "$(cd "$repo_path" && pwd -P)" ]]; then
    echo "harness_init_scratch_repo: the setup step in ${readme} did not create a repository at ${repo_path}." >&2
    echo "Its output was:" >&2
    printf '%s\n' "$output" >&2
    return 1
  fi

  git -C "$repo_path" config --local user.email "harness@pgai.local"
  git -C "$repo_path" config --local user.name "PGAI Harness"

  if ! git -C "$repo_path" rev-parse --verify -q "refs/heads/${main_branch}" >/dev/null; then
    echo "harness_init_scratch_repo: the setup step in ${readme} did not create branch '${main_branch}' in ${repo_path}." >&2
    echo "Branches it made: $(git -C "$repo_path" for-each-ref --format='%(refname:short)' refs/heads | tr '\n' ' ')" >&2
    echo "The first release is cut from '${main_branch}'; the README's step must create it." >&2
    return 1
  fi
}
