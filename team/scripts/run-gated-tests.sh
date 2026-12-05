#!/usr/bin/env bash
# run-gated-tests.sh
# Run the docker-gated test suite against the shipped images.
# Exercises docker/entrypoint.sh under the workspace model: fail-loud on a
# missing or unmounted PGAI_AGENT_KANBAN_ROOT_PATH, and a valid root landing
# an interactive login shell in the right cwd.  Tests skip cleanly when no
# docker daemon is available.
#
# Usage:
#   PGAI_CONTAINER_TIER=1 run-gated-tests.sh [--verbose]
#
# Operator-only gate:
#   The image tests build images and start containers, which is the
#   operator-only container tier (lib/container_tier.sh). They run only when
#   PGAI_CONTAINER_TIER=1 is set and the run is not inside an agent wake
#   (PGAI_AGENT_WAKE_ACTIVE is not 1); otherwise the test module skips every
#   image test before any docker command, naming the gate
#   (key=container_tier.operator_only), and only the Dockerfile structural
#   tests run.  The operator runs:
#     PGAI_CONTAINER_TIER=1 bash team/scripts/run-gated-tests.sh
#
# Exit codes:
#   0  = all tests passed (or the image tests skipped — no operator
#        authorization or no docker daemon)
#   1  = test failure
#   2  = pytest not installed
#
# Docker gate:
#   When the docker binary is absent or the docker daemon is unreachable, the
#   test module skips itself with a narrated reason.  This script treats
#   pytest exit code 5 (no tests collected) as success so a docker-absent CI
#   environment produces a clean exit.  Exit code 0 from a full skip run still
#   surfaces in the test log as SKIPPED, not silently absent.
#
# Scope:
#   Runs ONLY tests in team/tests/unit/test_entrypoint_shipped_image.py.
#   To run the full unit suite (all docker and non-docker tests), use
#   run-unit-tests.sh instead.
#
# pytest basetemp:
#   Every invocation of this script claims its own pytest basetemp under
#   ${PGAI_AGENT_KANBAN_TEMP_DIR}/pytest/, a directory named
#   gated-<scope>.XXXXXX where <scope> is PGAI_TASK_ID when the wake layer
#   exported one and pid<pid> otherwise, and the random suffix is mktemp's
#   (gated_runner_pytest_basetemp in team/scripts/lib/gated_runner_lint.sh).
#   pytest removes and recreates whatever --basetemp it is given at session
#   start, so a path shared with any other live pytest session on the host
#   -- a second run of this script, a sibling agent's run, another runner --
#   would delete that session's fixture directories mid-run; a directory
#   per invocation removes the interference entirely. The directory is
#   removed on this script's own exit path, whatever the exit code, so the
#   pytest/ subtree never accumulates one directory per historical run.
#
# Repository root: run from a checkout (<repo>/team/scripts/), the runner
# tests that checkout; run from an install (<kanban-root>/scripts/), it
# tests the resolved dev tree -- PGAI_DEV_TREE_PATH, else kanban.cfg
# [paths] dev_tree_path. resolve_runner_repo_root in
# team/scripts/lib/dev_tree.sh holds the rule. --help/-h needs no dev tree:
# it prints the usage and exits 0 even when the resolved path does not exist.
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)
#   PGAI_DEV_TREE_PATH           — dev tree an install-layout run works in

# --- Bootstrap: self-locate → source shell-env → fail loud ---
# shellcheck source=lib/env_bootstrap.sh
# BLOCK-WORTHY: an unreachable bootstrap prelude leaves every downstream
# tunable/path resolution undefined for this runner.
# CENSUS-ANCHOR: run-gated-tests-env-bootstrap-01
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh" || exit 1

# --- Resolve kanban root and script directory ---
TEAM_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
_RGT_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# --- Source optional config files ---
[[ -f "$TEAM_ROOT/bashrc" ]] && source "$TEAM_ROOT/bashrc"
[[ -f "$TEAM_ROOT/env" ]] && source "$TEAM_ROOT/env"
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=lib/config_loader.sh
source "${_RGT_SCRIPT_DIR}/lib/config_loader.sh"
config_startup_prelude "$TEAM_ROOT"
# shellcheck source=lib/ini_parser.sh
[[ -f "${_RGT_SCRIPT_DIR}/lib/ini_parser.sh" ]] && source "${_RGT_SCRIPT_DIR}/lib/ini_parser.sh"
# shellcheck source=lib/dev_tree.sh
source "${_RGT_SCRIPT_DIR}/lib/dev_tree.sh"
# shellcheck source=lib/temp.sh
[[ -f "${_RGT_SCRIPT_DIR}/lib/temp.sh" ]] && source "${_RGT_SCRIPT_DIR}/lib/temp.sh"
# shellcheck source=lib/gated_runner_lint.sh
[[ -f "${_RGT_SCRIPT_DIR}/lib/gated_runner_lint.sh" ]] && source "${_RGT_SCRIPT_DIR}/lib/gated_runner_lint.sh"

# Self-locate fallback for dev tree.
_RGT_SELF_ROOT="$(cd "${_RGT_SCRIPT_DIR}/../.." && pwd)"
unset _RGT_SCRIPT_DIR
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"
if [[ -z "${PGAI_DEV_TREE_PATH:-}" && -d "${_RGT_SELF_ROOT}" ]]; then
    export PGAI_DEV_TREE_PATH="${_RGT_SELF_ROOT}"
fi
unset _RGT_SELF_ROOT
# A help invocation (--help/-h) is decided here, ahead of the dev-tree
# check: it only prints usage, so it needs no dev tree. The parse loop's
# --help|-h arm prints the usage and exits 0.
_RGT_HELP_ONLY=false
if gated_runner_argv_requests_help "$@"; then
  _RGT_HELP_ONLY=true
fi
if [[ "$_RGT_HELP_ONLY" != "true" ]]; then
  require_dev_tree "${PGAI_DEV_TREE_PATH:-}" "$TEAM_ROOT/kanban.cfg"
fi

# --- Now enable strict mode ---
set -euo pipefail

# --- Clean exit handling ---
# shellcheck source=lib/script_common.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/script_common.sh"
trap cleanup_on_exit EXIT

# --- Release this invocation's pytest basetemp on every exit path ---
# Registered ahead of the claim below, through script_common.sh's
# CLEANUP_ON_EXIT_PRE_HOOK, so it fires on a normal fall-through, the
# pytest-failure `exit 1`, and a `set -e` abort alike. An abort before the
# claim has happened is a no-op release (the helper ignores an empty path),
# and the helper never affects this runner's own exit code.
_rg_release_basetemp_on_exit() {
  gated_runner_pytest_basetemp_cleanup "${_RGT_PYTEST_BASETEMP:-}"
}
CLEANUP_ON_EXIT_PRE_HOOK=_rg_release_basetemp_on_exit

# --- Resolve script directory and the repository root ---
# Run from a checkout (team/scripts/), the root is that checkout; run from an
# install (scripts/), it is the resolved dev tree, PGAI_DEV_TREE_PATH
# (resolve_runner_repo_root in lib/dev_tree.sh). A help invocation reads
# no tree, so it resolves none.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
REPO_ROOT=""
if [[ "$_RGT_HELP_ONLY" != "true" ]]; then
  REPO_ROOT="$(resolve_runner_repo_root "$SCRIPT_DIR" "$TEAM_ROOT/kanban.cfg")"
fi

# --- Parse arguments ---
VERBOSE=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --verbose|-v)
      VERBOSE=true
      shift
      ;;
    --help|-h)
      cat <<EOF
Usage: PGAI_CONTAINER_TIER=1 $(basename "$0") [--verbose]

Run the docker-gated test suite for the pgai-agent-kanban workspace entrypoint.

Tests verify that the shipped image's baked entrypoint fails loud when
PGAI_AGENT_KANBAN_ROOT_PATH is unset or unmounted, and that a valid mounted
root lands an interactive login shell in that directory.

Both docker/rocky9 and docker/debian flavors are exercised.

Building images is the operator-only container tier: the image tests run only
with PGAI_CONTAINER_TIER=1 set outside an agent wake. Without it they skip
before any docker command, naming the gate (key=container_tier.operator_only),
and only the Dockerfile structural tests run.

When no docker daemon is available, all docker-gated tests skip cleanly.
This script treats pytest exit code 5 (no tests collected or all skipped)
as success.

Options:
  --verbose, -v   Pass --verbose flag through to pytest
  --help, -h      Show this help

Exit codes:
  0  = all tests passed (or the image tests skipped — no operator
       authorization or no docker daemon)
  1  = test failure
  2  = pytest not installed

Related runners:
  run-unit-tests.sh         Full unit test suite (includes docker tests)
  run-integration-tests.sh  Integration test suite
EOF
      exit 0
      ;;
    *)
      gated_runner_reject_unknown_arg "${BASH_SOURCE[0]}" "$1" "bash \"${BASH_SOURCE[0]}\" --verbose"
      exit 1
      ;;
  esac
done

# --- Check pytest is available ---
if ! gated_runner_pytest_available; then
  gated_runner_report_pytest_missing "bash \"${BASH_SOURCE[0]}\"" "the test suite"
  # BLOCK-WORTHY: verification unable to run at all -- pytest missing means
  # this gated suite cannot execute, not that it ran clean.
  # CENSUS-ANCHOR: run-gated-tests-pytest-missing-01
  exit 2
fi

# --- Claim this invocation's own pytest basetemp under the framework temp root ---
# gated_runner_pytest_basetemp (team/scripts/lib/gated_runner_lint.sh)
# resolves a directory that belongs to this invocation alone (its shape is
# in this script's header), keeping this run's fixture directories out of
# reach of every other live pytest session on the host; the exit hook
# registered above removes it on every exit path, so the pytest/ subtree
# never holds one directory per historical run. The variable stays set,
# unexported, so that hook can find it. PYTEST_ADDOPTS is appended to (not
# overwritten) in case the caller already has flags set. The temp root is
# exported first so conftest.py's PYTEST_DEBUG_TEMPROOT guard sees it.
export PGAI_AGENT_KANBAN_TEMP_DIR="$(pgai_temp_dir)"
_RGT_PYTEST_BASETEMP="$(gated_runner_pytest_basetemp gated)"
export PYTEST_ADDOPTS="${PYTEST_ADDOPTS:+${PYTEST_ADDOPTS} }--basetemp=${_RGT_PYTEST_BASETEMP}"

# --- Build pytest arguments ---
# Run only the shipped-image entrypoint test module (the docker-gated suite).
PYTEST_ARGS=(
  "tests/unit/test_entrypoint_shipped_image.py"
)
if [[ "$VERBOSE" == "true" ]]; then
  PYTEST_ARGS+=("--verbose")
fi

# --- Run tests ---
cd "$REPO_ROOT/team"
echo "Running docker-gated tests in $(pwd)/tests/unit/test_entrypoint_shipped_image.py"
set +e
python3 -m pytest "${PYTEST_ARGS[@]}"
PYTEST_EXIT=$?
set -e

# Treat exit code 5 (no tests collected / all skipped) as success.
# This ensures a docker-absent environment exits cleanly.
if [[ $PYTEST_EXIT -eq 5 ]]; then
  echo "Docker-gated tests: all skipped (no docker daemon available) — exit 0"
  exit 0
fi

if [[ $PYTEST_EXIT -ne 0 ]]; then
  # Non-deterministic (exempt) per docs/coding-standards.md "The
  # non-deterministic exemption" — a real test/assertion failure has no
  # verbatim fix; point at the evidence pytest already printed above.
  echo "Docker-gated tests FAILED (exit code: $PYTEST_EXIT)" >&2
  echo "Next diagnostic step: scroll up to the pytest output directly above —" >&2
  echo "its short-test-summary 'FAILED <file>::<test>' lines name the specific" >&2
  echo "test and assertion that failed. Read that test's traceback for the" >&2
  echo "actual defect; there is no command that fixes a real test failure." >&2
  # BLOCK-WORTHY: breakage-class -- a failing docker-gated test suite is
  # an unusable build; this runner is the gate that would have caught it
  # before it shipped.
  # CENSUS-ANCHOR: run-gated-tests-pytest-failure-01
  exit 1
fi

echo "Docker-gated tests PASSED"
exit 0
