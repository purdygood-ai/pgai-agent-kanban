#!/usr/bin/env bash
# team/scripts/cleanup/test-stale-artifact-branches.sh
#
# Smoke tests for cleanup-stale-artifact-only-branches.sh.
#
# Verifies that the cleanup script:
#   1. Reports stale artifact-only feature branches as candidates (dry-run).
#   2. Rejects protected branches (rc/*, ai_rc/*, main, ai_main, develop,
#      ai_develop) even when the task meets all other detection criteria.
#   3. Refuses --apply when a candidate branch is checked out in a worktree.
#
# Usage:
#   test-stale-artifact-branches.sh [--worktree DIR] [--kanban-root DIR]
#                                   [--project-root DIR] [--help]
#
# Options:
#   --worktree DIR      Path to the dev-tree worktree (default: CWD); a value
#                       starting with `-`, or a directory (given or the CWD
#                       default) that does not exist or is not inside a git
#                       work tree, is refused before any check runs
#                       (test-stale-artifact-branches.worktree-not-a-work-tree, exit 1)
#   --kanban-root DIR   PGAI_AGENT_KANBAN_ROOT_PATH (default: env, else the root
#                       this script is installed in, through lib/env_bootstrap.sh,
#                       which stops the run with its error when none resolves);
#                       nothing after it, an empty word or a word starting
#                       with `-` is refused (kanban_root.needs_directory, exit 1)
#   --project-root DIR  PGAI_PROJECT_ROOT (default: kanban-root/projects/$PGAI_PROJECT_NAME;
#                       with neither it nor PGAI_PROJECT_NAME the run is refused
#                       (test-stale-artifact-branches.project-unnamed, exit 1))
#                       --worktree or --project-root with nothing after it or
#                       an empty word is refused
#                       (test-stale-artifact-branches.option-needs-directory, exit 1)
#   --help              Print this usage text and exit 0
#
# Environment:
#   PGAI_PROJECT_NAME           The project the run is for; names the default
#                               --project-root
#   PGAI_AGENT_KANBAN_TEMP_DIR  Overrides the framework temp root (resolved by
#                               team/scripts/lib/temp.sh) that the synthetic
#                               task folders are built under and removed from
#
# Exit codes:
#   0  — all smoke tests passed
#   1  — one or more tests failed

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
SCRIPT_UNDER_TEST="$(dirname "$SCRIPT_DIR")/cleanup-stale-artifact-only-branches.sh"

WORKTREE="${PWD}"
_SMOKE_WORKTREE_GIVEN=""
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
PROJECT_ROOT=""

# shellcheck source=../lib/kanban_root_option.sh
source "$(dirname "$SCRIPT_DIR")/lib/kanban_root_option.sh"
# A --kanban-root with no directory after it (nothing, an empty word, or a
# word starting with `-`) is refused before any other argument is read, so
# `--kanban-root --worktree DIR` never takes --worktree as the root.
# BLOCK-WORTHY (docs/blocking-site-census.md): the operator meant to name a
# root and named none; running on another root would build and delete branches
# and task folders against an install the operator did not mean.
if kanban_root_option_problem "$@"; then
  kanban_root_option_refuse "$0" "$@"
  # CENSUS-ANCHOR: test-stale-artifact-branches-kanban-root-value-01
  exit 1
fi

# The command line as given, for the remedy a refused option prints.
_SMOKE_ARGS=("$@")

# option_value_refuse OPTION INDEX DEFAULT_TEXT: print the dual-channel
# refusal for OPTION, found at INDEX of _SMOKE_ARGS with nothing or an empty
# word after it. The remedy is the same command with that option (and its
# empty word) left out, so the default named by DEFAULT_TEXT applies.
option_value_refuse() {
  local option="$1" index="$2" default_text="$3" got remedy i
  if (( index + 1 < ${#_SMOKE_ARGS[@]} )); then
    got="it got an empty value"
  else
    got="nothing followed it"
  fi
  printf -v remedy '%q' "$0"
  for (( i = 0; i < ${#_SMOKE_ARGS[@]}; i++ )); do
    (( i == index || i == index + 1 )) && continue
    remedy+=" $(printf '%q' "${_SMOKE_ARGS[i]}")"
  done
  (
    unset PGAI_PROJECT_NAME  # no kanban root is resolved yet: record nothing
    # shellcheck source=../lib/error_contract.sh
    source "$(dirname "$SCRIPT_DIR")/lib/error_contract.sh"
    pgai_emit_error_contract "test-stale-artifact-branches.option-needs-directory" \
      "${option} needs a directory, but ${got}. Nothing was run. The remedy re-runs without ${option}, so ${default_text} is used; add ${option} with the directory you meant instead if that is not it." \
      "${remedy}"
  )
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --worktree)
      if [[ $# -lt 2 || -z "$2" ]]; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): the operator meant to
        # name a dev tree and named none; nothing has been created yet.
        option_value_refuse --worktree "$(( ${#_SMOKE_ARGS[@]} - $# ))" "the current directory, ${PWD}"
        # CENSUS-ANCHOR: test-stale-artifact-branches-worktree-value-01
        exit 1
      fi
      WORKTREE="$2"; _SMOKE_WORKTREE_GIVEN=1
      # An option-shaped word is not a directory: stop reading here so the
      # worktree check below refuses it before the next option is misread.
      [[ "$2" == -* ]] && break
      shift 2 ;;
    --kanban-root)  KANBAN_ROOT="$2";  shift 2 ;;
    --project-root)
      if [[ $# -lt 2 || -z "$2" ]]; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): the operator meant to
        # name a project root and named none; nothing has been created yet.
        option_value_refuse --project-root "$(( ${#_SMOKE_ARGS[@]} - $# ))" "the kanban root's projects/\$PGAI_PROJECT_NAME"
        # CENSUS-ANCHOR: test-stale-artifact-branches-project-root-value-01
        exit 1
      fi
      PROJECT_ROOT="$2"; shift 2 ;;
    --help|-h)      sed -n '/^# Usage:/,/^# Exit codes:/{ /^# Exit codes:/d; s/^# \{0,1\}//; p }' "$0"; exit 0 ;;
    *) echo "[ERROR] Unknown argument: $1" >&2; exit 1 ;;
  esac
done

# worktree_refuse REASON: print the dual-channel refusal for a WORKTREE that
# cannot be used, REASON saying why. When the current directory is a git work
# tree the remedy is the same command with every --worktree (and its value)
# left out, so the current directory is used; otherwise the remedy runs the
# work-tree check this script makes, so git prints its own reason.
worktree_refuse() {
  local reason="$1" named remedy fix i
  if [[ -n "${_SMOKE_WORKTREE_GIVEN}" ]]; then
    printf -v named -- '--worktree names %q, which %s' "${WORKTREE}" "${reason}"
  else
    printf -v named 'No --worktree was given, so the current directory %q is the worktree, and it %s' \
      "${WORKTREE}" "${reason}"
  fi
  if [[ -n "${_SMOKE_WORKTREE_GIVEN}" ]] \
    && [[ "$(git rev-parse --is-inside-work-tree 2>/dev/null)" == "true" ]]; then
    printf -v remedy '%q' "$0"
    for (( i = 0; i < ${#_SMOKE_ARGS[@]}; i++ )); do
      if [[ "${_SMOKE_ARGS[i]}" == "--worktree" ]]; then
        # Its value goes too, unless that is an option word the operator meant.
        [[ "${_SMOKE_ARGS[i + 1]:-}" == -* ]] || i=$(( i + 1 ))
        continue
      fi
      remedy+=" $(printf '%q' "${_SMOKE_ARGS[i]}")"
    done
    fix="The remedy re-runs without --worktree, so the current directory, ${PWD}, which is a git work tree, is used; add --worktree with the checkout you meant instead if that is not it."
  else
    printf -v remedy 'git -C %q rev-parse --is-inside-work-tree' "${WORKTREE}"
    fix="The remedy runs the same work-tree check, so git prints why it failed; re-run with --worktree naming a git checkout, or from inside one."
  fi
  (
    unset PGAI_PROJECT_NAME  # no kanban root is resolved yet: record nothing
    # shellcheck source=../lib/error_contract.sh
    source "$(dirname "$SCRIPT_DIR")/lib/error_contract.sh"
    pgai_emit_error_contract "test-stale-artifact-branches.worktree-not-a-work-tree" \
      "${named}. Every smoke check creates and inspects branches there, so none could run; nothing was run or created. ${fix}" \
      "${remedy}"
  )
}

# The worktree must be an existing git work tree before anything runs: every
# check is `(cd "$WORKTREE" && ...) || true` and asserts a branch is absent,
# so a check that could not cd there would read as a pass.
_SMOKE_WORKTREE_PROBLEM=""
if [[ "${WORKTREE}" == -* ]]; then
  _SMOKE_WORKTREE_PROBLEM="is an option word, not a directory"
elif [[ ! -d "${WORKTREE}" ]]; then
  _SMOKE_WORKTREE_PROBLEM="is not an existing directory"
elif [[ "$(git -C "${WORKTREE}" rev-parse --is-inside-work-tree 2>/dev/null)" != "true" ]]; then
  _SMOKE_WORKTREE_PROBLEM="is not inside a git work tree"
fi
if [[ -n "${_SMOKE_WORKTREE_PROBLEM}" ]]; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): verification cannot run in a
  # directory that is not a git work tree, and reporting its checks as passed
  # would certify a guard that was never exercised; nothing has been created.
  worktree_refuse "${_SMOKE_WORKTREE_PROBLEM}"
  # CENSUS-ANCHOR: test-stale-artifact-branches-worktree-unusable-01
  exit 1
fi
unset _SMOKE_WORKTREE_PROBLEM

# No --kanban-root and no PGAI_AGENT_KANBAN_ROOT_PATH: the shared prelude
# finds the install this script lives in (<root>/scripts/cleanup/) and
# sources its shell-env, or prints its error and stops the run before any
# branch or task folder is made.
if [[ -z "$KANBAN_ROOT" ]]; then
  ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
  # shellcheck source=../lib/env_bootstrap.sh
  # BLOCK-WORTHY (docs/blocking-site-census.md): no kanban root resolves, so
  # there is nothing to run against; env_bootstrap.sh printed its own refusal.
  # CENSUS-ANCHOR: test-stale-artifact-branches-root-unresolved-01
  source "$(dirname "$SCRIPT_DIR")/lib/env_bootstrap.sh" || exit 1
  KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH"
fi

# No --project-root: the project the run is for, PGAI_PROJECT_NAME. A script
# never assumes a project's name, so with neither the run is refused.
if [[ -z "$PROJECT_ROOT" ]]; then
  if [[ -z "${PGAI_PROJECT_NAME:-}" ]]; then
    printf -v _smoke_rerun '%q' "$0"
    (( ${#_SMOKE_ARGS[@]} == 0 )) || _smoke_rerun+=" $(printf '%q ' "${_SMOKE_ARGS[@]}")"
    # shellcheck source=../lib/error_contract.sh
    source "$(dirname "$SCRIPT_DIR")/lib/error_contract.sh"
    # BLOCK-WORTHY (docs/blocking-site-census.md): no project is named, so
    # there is no project root to run against; guessing one could act on a
    # project the run is not for. Nothing has been created yet.
    pgai_emit_error_contract "test-stale-artifact-branches.project-unnamed" \
      "No --project-root was given and PGAI_PROJECT_NAME is not set, so there is no project to run the smoke tests for; nothing was run. The remedy sets PGAI_PROJECT_NAME to the product's own project as an example; name your project there, or pass --project-root DIR." \
      "env PGAI_PROJECT_NAME=pgai-agent-kanban ${_smoke_rerun% }"
    # CENSUS-ANCHOR: test-stale-artifact-branches-project-unnamed-01
    exit 1
  fi
  PROJECT_ROOT="$KANBAN_ROOT/projects/$PGAI_PROJECT_NAME"
fi

if [[ ! -f "$SCRIPT_UNDER_TEST" ]]; then
  # shellcheck source=../lib/error_contract.sh
  source "$(dirname "$SCRIPT_DIR")/lib/error_contract.sh"
  # BLOCK-WORTHY: the cleanup script these smoke tests drive is missing, so
  # verification cannot run; nothing was created.
  pgai_emit_error_contract "test-stale-artifact-branches.script-under-test-missing" \
    "test-stale-artifact-branches.sh drives ${SCRIPT_UNDER_TEST} and it does not exist; no smoke test ran." \
    "ls -l '${SCRIPT_UNDER_TEST}'"
  # CENSUS-ANCHOR: test-stale-artifact-branches-script-under-test-missing-01
  exit 1
fi

# The scratch root comes from the shared temp wrapper (scripts/lib/temp.sh,
# one directory up in the repo and the installed layout alike). A missing
# copy refuses here, before any branch or task folder is made.
_SMOKE_TEMP_SH="$(dirname "$SCRIPT_DIR")/lib/temp.sh"
if [[ ! -f "$_SMOKE_TEMP_SH" ]]; then
  # shellcheck source=../lib/error_contract.sh
  source "$(dirname "$SCRIPT_DIR")/lib/error_contract.sh"
  # BLOCK-WORTHY: no temp root means the smoke tests cannot run; nothing was
  # created in the worktree or under any temp directory.
  pgai_emit_error_contract "test-stale-artifact-branches.temp-sh-missing" \
    "test-stale-artifact-branches.sh needs the temp-root wrapper at ${_SMOKE_TEMP_SH} and it does not exist; no smoke test ran." \
    "ls -l '${_SMOKE_TEMP_SH}'"
  # CENSUS-ANCHOR: test-stale-artifact-branches-temp-sh-missing-01
  exit 1
fi
# shellcheck source=../lib/temp.sh
source "$_SMOKE_TEMP_SH"
unset _SMOKE_TEMP_SH

PASS=0
FAIL=0
TEMP_ROOT="$(mktemp -d "$(pgai_temp_dir)/smoke-stale-branches-XXXXXX")"
TASKS_DIR="$TEMP_ROOT/tasks"
mkdir -p "$TASKS_DIR"

pass() { printf '[PASS] %s\n' "$1"; PASS=$((PASS+1)); }
fail() { printf '[FAIL] %s\n' "$1" >&2; FAIL=$((FAIL+1)); }

# ---------------------------------------------------------------------------
# Helper: create a synthetic artifact-only task directory
# ---------------------------------------------------------------------------
make_artifact_only_task() {
  local task_id="$1"
  local branch_name="$2"
  local task_dir="$TASKS_DIR/$task_id"
  mkdir -p "$task_dir/artifacts"

  cat > "$task_dir/status.md" <<EOF
## State
DONE
EOF

  cat > "$task_dir/README.md" <<EOF
## Feature Branch
$branch_name

## Required Output
A single artifact file \`artifacts/output.md\` (in the task folder).

## Constraints
Do NOT edit any source-tree files.
EOF
}

# ---------------------------------------------------------------------------
# Test 1: protected branches are rejected (one test per pattern)
# ---------------------------------------------------------------------------
test_protected_branch() {
  local branch_name="$1"
  local task_id="smoke-protected-$$-$(echo "$branch_name" | tr '/' '-')"
  make_artifact_only_task "$task_id" "$branch_name"

  # Create the synthetic branch at HEAD only if it doesn't already exist.
  local branch_existed=false
  if (cd "$WORKTREE" && git rev-parse --verify "refs/heads/$branch_name" >/dev/null 2>&1); then
    branch_existed=true
  else
    (cd "$WORKTREE" && git branch "$branch_name" HEAD 2>/dev/null) || true
  fi

  local output
  output=$(cd "$WORKTREE" && bash "$SCRIPT_UNDER_TEST" \
    --kanban-root "$KANBAN_ROOT" \
    --project-root "$TEMP_ROOT" \
    --rc "$(cd "$WORKTREE" && git branch --list 'ai_rc/*' --format='%(refname:short)' | sort -V | tail -1)" \
    2>&1 || true)

  # Delete the synthetic branch (only if we created it)
  if [[ "$branch_existed" == false ]]; then
    (cd "$WORKTREE" && git branch -D "$branch_name" 2>/dev/null) || true
  fi
  rm -rf "$TASKS_DIR/$task_id"

  if printf '%s\n' "$output" | grep -q "candidate: $branch_name"; then
    fail "protected branch '$branch_name' appeared as candidate"
  else
    pass "protected branch '$branch_name' correctly skipped"
  fi
}

test_protected_branch "rc/v99.0.0-smoke-test"
test_protected_branch "ai_rc/v99.0.0-smoke-test"
test_protected_branch "main"
test_protected_branch "ai_main"
test_protected_branch "develop"
test_protected_branch "ai_develop"

# ---------------------------------------------------------------------------
# Test 2: non-artifact-only task is not a candidate
# ---------------------------------------------------------------------------
NON_ARTIFACT_TASK_DIR="$TASKS_DIR/smoke-non-artifact-$$"
mkdir -p "$NON_ARTIFACT_TASK_DIR/artifacts"
cat > "$NON_ARTIFACT_TASK_DIR/status.md" <<EOF
## State
DONE
EOF
# Note: Required Output points at a source-tree path, not artifacts/
cat > "$NON_ARTIFACT_TASK_DIR/README.md" <<EOF
## Feature Branch
ai_feature/smoke-non-artifact-test-$$

## Required Output
Edit team/scripts/some-script.sh to add a new feature.

## Constraints
Keep changes backward-compatible.
EOF

(cd "$WORKTREE" && git branch "ai_feature/smoke-non-artifact-test-$$" HEAD 2>/dev/null) || true

output=$(cd "$WORKTREE" && bash "$SCRIPT_UNDER_TEST" \
  --kanban-root "$KANBAN_ROOT" \
  --project-root "$TEMP_ROOT" \
  --rc "$(cd "$WORKTREE" && git branch --list 'ai_rc/*' --format='%(refname:short)' | sort -V | tail -1)" \
  2>&1 || true)

(cd "$WORKTREE" && git branch -D "ai_feature/smoke-non-artifact-test-$$" 2>/dev/null) || true
rm -rf "$NON_ARTIFACT_TASK_DIR"

if printf '%s\n' "$output" | grep -q "candidate: ai_feature/smoke-non-artifact-test-$$"; then
  fail "non-artifact-only task's branch incorrectly appeared as candidate"
else
  pass "non-artifact-only task's branch correctly skipped"
fi

# ---------------------------------------------------------------------------
# Clean up
# ---------------------------------------------------------------------------
rm -rf "$TEMP_ROOT"

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
printf '\nSmoke test summary: %d passed, %d failed.\n' "$PASS" "$FAIL"
if [[ $FAIL -ne 0 ]]; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): a smoke test failed, so the
  # cleanup script's guard against deleting a protected or checked-out branch
  # is not proven; the [FAIL] lines above name each one.
  # CENSUS-ANCHOR: test-stale-artifact-branches-smoke-failed-01
  exit 1
fi
exit 0
