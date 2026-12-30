#!/usr/bin/env bash
# ship-rc.sh
# Human-invoked: manual escape hatch for shipping a release candidate.
#
# Usage:
#   ship-rc.sh --project <name> --key vX.Y.Z [--dry-run] [--help]
#   ship-rc.sh --help
#
# --key is REQUIRED, and so is --project unless PGAI_PROJECT_NAME is set (the
# fallback). Positional invocation is not supported.
#
# --project <name>   project name (required; exact, or an unambiguous prefix of
#                    a registered name; PGAI_PROJECT_NAME is the fallback when
#                    the flag is absent)
# --key vX.Y.Z       release version (required; format: vX.Y.Z, e.g. v0.5.0)
# --dry-run          print the plan (project, version, branch names, the
#                    approval gate's state) and exit 0; no git operations are
#                    performed
# --help             print this message and exit 0
#
# This script parses flags, prints --help and the usage errors, and resolves
# the typed project name (--project, else PGAI_PROJECT_NAME). Everything else
# -- the pre-flight checks, the plan, the git steps, the release hooks, the
# release-state.md reset and the bundle close -- is
# pgai_agent_kanban.cm.ship.ship_rc, reached
# through pp_run_ops. POST /operations/ship-rc calls the same function in
# process.
#
# Behavior (the step labels ship_rc prints):
#   Pre-flight: version format; project name and branch_prefix from
#       project.cfg; release-state.md's Active RC is none or this version
#       (another open version is refused with ship_rc.active_rc_mismatch
#       before anything changes, --dry-run included); the repository is a
#       git repository with a clean
#       working tree; the tag PREFIXED_v<version> does not exist yet, or
#       is this RC's own unfinished ship (Active RC this version or none,
#       the tag on PREFIXED_main -- its head or an ancestor, not only at its
#       head -- with this RC's "Release <version>" squash, the RC merged), which is
#       continued from Step 7 (from Step 6b when its post-tag hook phase had
#       not ended) with Steps 8-9 skipping an RC branch already
#       gone; the approval gate (as cm/release.sh applies it: an RC whose
#       HUMAN-APPROVE task is not DONE is refused with
#       cm-release.approval-gate-not-done before any branch or tag changes)
#   1.  Verify PREFIXED_rc/<version> exists locally and on <remote>
#   2.  git fetch <remote> --no-tags, then git fetch <remote> --tags (a failing
#       tag fetch, such as a tag moved on <remote>, is one WARNING)
#   3.  git checkout PREFIXED_main, then bring <remote>/PREFIXED_main in
#       (pgai_agent_kanban.cm.remote_main): git merge --ff-only, or, when
#       each side holds commits the other lacks, this release's unfinished
#       commits come off main and a "Merge <remote>/PREFIXED_main into
#       PREFIXED_main" commit is made; a conflict (aborted) or a rewritten
#       remote main exits 1 with main unmoved
#   3b. Pre-squash hook: resolve from, and run on, PREFIXED_rc/<version>
#       (if present), then check out PREFIXED_main again; HALT on failure
#   4.  git merge --ff --squash PREFIXED_rc/<version>  (modify/delete-only
#       conflicts are resolved by taking the RC's side)
#   5.  git commit -m "Release <version>"
#   5a. Fidelity gate: git diff --quiet PREFIXED_rc/<version> PREFIXED_main --
#       Exit 1 before tag if trees diverge.
#   5b. Pre-tag hook: resolve and run (if present); HALT on failure
#       Any stop in Steps 4-6 (a refusal, a failed step or hook, SIGINT,
#       SIGTERM or SIGHUP) resets local PREFIXED_main to the commit Step 3
#       left it at, aborting any merge, and says so on stderr; a tag of
#       that name not on the new PREFIXED_main head (one Step 2 fetched from
#       <remote>, say) is not this ship's tag and does not stop the reset.
#   6.  git tag --no-sign PREFIXED_v<version>  (lightweight, whatever tag.gpgSign says)
#   6b. Post-tag hook: resolve and run (if present); failure is logged, not blocking.
#       SIGINT, SIGTERM or SIGHUP here stops the hook and keeps the tag; the
#       next run runs the hook again before Step 7.
#   7.  git push <remote> PREFIXED_main refs/tags/PREFIXED_v<version>
#       (the release tag's own ref only, never every local tag)
#   7b. Each linked worktree checked out on PREFIXED_rc/<version> is detached
#       (git checkout --detach; its files, uncommitted ones included, stay),
#       one line per path; one that cannot be detached (its folder deleted,
#       a merge in progress) is a WARNING and the release closes all the same.
#       No line when no worktree holds the branch.
#   8.  git push --force-with-lease=refs/heads/PREFIXED_rc/<version>:<tip>
#       <remote> --delete PREFIXED_rc/<version>, only when the remote tip
#       (git ls-remote) is the RC commit Step 4 squashed or an ancestor of it;
#       a tip the release does not hold (another clone's commit, a rewritten
#       branch) keeps the remote branch, named with its commit in one line
#       and one operator inbox entry
#   9.  git branch -D PREFIXED_rc/<version>, only while its tip is the
#       squashed commit and no worktree holds it; otherwise it is renamed to
#       unshipped/PREFIXED_rc/<version>-<short sha> (a commit the release does
#       not hold is also named in the operator inbox entry)
#   Post-ship: release-state/<version>.json is closed (outcome shipped,
#       closed_at now, UTC; a write that fails is a WARNING), then
#       release-state.md Active RC / RC Opened At / RC Opened By Task
#       reset to none, and Last Released raised to <version> when lower (a
#       higher value is kept; the tag is canonical); a satisfied HALT-AFTER
#       is spent; then the release's bundle is closed as cm/release.sh closes
#       it (Steps 13c and 16b): requirements/<version>-*.md and each bundled
#       item a DONE task of <version> claims go from running to done, and
#       the bugs closed get ## Fixed In: <version>
#
# <remote> is the project's git remote: project.cfg [project] git_remote_name,
# origin when absent or blank; a name that is not a valid remote name is
# refused (git_remote_name.invalid).
#
# Push decision: <remote> is touched only for a project the shared push-decision
# resolver (team/pgai_agent_kanban/lib/push_decision.py) answers "push" for --
# registered in projects.cfg, with its own project.cfg naming dev_tree_path
# and not setting push_to_remote = false. A registered project with no
# push_to_remote key still pushes. REPO_ROOT and PGAI_DEV_TREE_PATH never make
# a project pushable.
#
# Local-only projects: when project.cfg sets [project] push_to_remote = false,
# or the project is unresolved (not registered, no project.cfg, or no
# dev_tree_path in it), every remote step (the remote branch check, the
# fetch, the fast-forward from <remote>, both pushes) is skipped and narrated as
# "[push_to_remote=false] skipping <remote> <kind> for <project>: <command>";
# the squash, tag and local branch delete still happen. An unresolved project
# first logs one line naming the missing piece:
#   [ship-rc] skipped-unresolved-project: project '<name>': missing <piece>: ...
#
# Hook resolution (all three phases use the same precedence order):
#   (a) project.cfg [hooks] cm_release_<phase>_hook        (cfg)
#   (b) projects/<name>/hooks/cm-release-<phase>.sh        (kanban-side)
#   (c) <dev_tree_path>/.pgai/hooks/cm-release-<phase>.sh  (in-repo)
# Each phase prints its resolution line before running (or "none configured"),
# then one "also found, not used" line per lower-tier copy the hook hides.
# Set cm_release_<phase>_hook_required=true in project.cfg to HALT when absent.
# Resolution is team/scripts/lib/cm_release_hooks.sh, shared with cm/release.sh.
#
# Branch and tag prefixing
# ------------------------
# When the project's project.cfg sets [project] branch_prefix (e.g. "ai_"),
# ALL git refs are prefixed: rc branches become ai_rc/<version>, main becomes
# ai_main, and the tag becomes ai_v<version>.
# When branch_prefix is empty (the common case), behavior is identical to earlier
# versions of this script: bare rc/<version>, main, and v<version> tag.
#
# Exit codes:
#   0   shipped (or --dry-run / --help)
#   1   usage error, refused pre-flight check, HALT, or a failed git step
#   130, 143, 129  SIGINT, SIGTERM or SIGHUP between the squash and the tag
#                  (local main was rolled back first), or during the
#                  post-tag hook (the tag kept; run again to finish)
#
# Configuration:
#   REPO_ROOT — path to the repository root (default: per-project dev_tree_path from
#               project.cfg, then global PGAI_DEV_TREE_PATH, then script's parent-parent dir).
#               Only a project.cfg dev_tree_path project can push; the fallbacks
#               serve the local steps of a project that contacts no remote.

# --- Bootstrap: self-locate → source shell-env → fail loud ---
# Must happen before the first use of PGAI_AGENT_KANBAN_ROOT_PATH so the
# script runs from a fresh shell without manual pre-sourcing.  Explicit
# operator exports win via env_bootstrap.sh's idempotency guard.
# shellcheck source=lib/env_bootstrap.sh
# BLOCK-WORTHY: an unreachable bootstrap prelude leaves every downstream
# tunable/path resolution undefined for this release-shipping script.
# CENSUS-ANCHOR: ship-rc-env-bootstrap-01
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh" || exit 1

_ship_rc_usage() {
  echo "Usage: $(basename "$0") --project <name> --key vX.Y.Z [--dry-run] [--help]" >&2
  echo "" >&2
  echo "  --project <name>  project name (required unless PGAI_PROJECT_NAME is set)" >&2
  echo "  --key vX.Y.Z      release version (required; format: vX.Y.Z)" >&2
  echo "  --dry-run         print plan and exit 0; no git operations performed" >&2
  echo "  --help            print full documentation" >&2
}

_ship_rc_help() {
  cat <<'EOF'
Usage: ship-rc.sh --project <name> --key vX.Y.Z [--dry-run] [--help]

Ship a release candidate by squash-merging it directly into main (single-lane).

--key is REQUIRED, and so is --project unless PGAI_PROJECT_NAME is set (the
fallback). Positional invocation is not supported.

Arguments:
  --project <name>  Required unless PGAI_PROJECT_NAME is set (the fallback).
                    Project name; drives project resolution via the pp layer.
  --key vX.Y.Z      Required. Release version in format vX.Y.Z (e.g. v0.5.0).
  --dry-run         Print the plan (project, version, branch names, the approval
                    gate's state) and exit 0, or report the Active RC refusal
                    below and exit 1. No git operations are performed.
                    Safe to use from the API.
EOF
  env_bootstrap_kanban_root_help || true
  cat <<'EOF'
  --help            Print this help and exit 0.

Active RC guard
---------------
A version that is not the open release candidate is refused with
ship_rc.active_rc_mismatch while release-state.md names another version as
its Active RC: the message names both versions, and nothing changes (no
branch, tag or state file). --dry-run reports the same refusal. Shipping the
Active RC, or shipping while Active RC is none, goes ahead.

Approval gate
-------------
The approval gate is applied as cm/release.sh applies it: an RC whose
HUMAN-APPROVE task is not DONE (pending, or WONT-DO: rejected) is refused
with cm-release.approval-gate-not-done before any branch or tag changes.
The remedy approves the gate with close.sh, then re-runs this command, or
cancels the RC with cm/cancel-rc.sh. An RC with no gate is not held.

Branch and tag prefixing
------------------------
When the project's project.cfg sets [project] branch_prefix (e.g. "ai_"),
ALL git refs operated on by this script are prefixed:

  rc branch:     ai_rc/<version>    (instead of rc/<version>)
  main:          ai_main            (instead of main)
  tag:           ai_v<version>      (instead of v<version>)

When branch_prefix is empty or absent (the common case for pure-AI shops),
this script behaves identically to the earlier un-prefixed version.

The script will error pre-flight if it cannot resolve the project context
or if the prefixed RC branch does not exist locally and on the project's git
remote.

Git remote
----------
Every remote step (the RC branch check, the fetch, taking the remote's main in,
the push of main and the release tag, the RC branch delete) uses the
project's git remote: project.cfg [project] git_remote_name, origin when
absent or blank. A name that is not a valid remote name is refused with
git_remote_name.invalid. A project with push_to_remote = false contacts no
remote; each skipped step is narrated.

Environment variables
---------------------
  REPO_ROOT                    Override the repository root directory (default:
                               per-project dev_tree_path from project.cfg, then
                               global PGAI_DEV_TREE_PATH, then script's parent-parent)
  PGAI_AGENT_KANBAN_ROOT_PATH  Path to kanban root (when unset, read from this install's shell-env)
EOF
}

# --- Argument parsing ---
PROJECT_ARG=""
VERSION=""
DRY_RUN=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h)
      _ship_rc_help
      exit 0
      ;;
    --project)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --project requires a value" >&2
        echo "" >&2
        _ship_rc_usage
        exit 1
      fi
      PROJECT_ARG="$2"
      shift 2
      ;;
    --key)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --key requires a value" >&2
        echo "" >&2
        _ship_rc_usage
        exit 1
      fi
      VERSION="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN="1"
      shift
      ;;
    --*)
      echo "ERROR: unknown flag: $1" >&2
      echo "" >&2
      _ship_rc_usage
      exit 1
      ;;
    *)
      echo "ERROR: positional arguments are not supported; use --project and --key flags" >&2
      echo "" >&2
      _ship_rc_usage
      exit 1
      ;;
  esac
done

if [[ -z "$VERSION" ]]; then
  echo "ERROR: missing required flag --key vX.Y.Z" >&2
  echo "" >&2
  _ship_rc_usage
  exit 1
fi

if [[ -z "$PROJECT_ARG" && -z "${PGAI_PROJECT_NAME:-}" ]]; then
  echo "ERROR: missing required flag --project <name>" >&2
  echo "" >&2
  _ship_rc_usage
  exit 1
fi

# --- Source optional config files (BEFORE strict mode) ---
# The kanban bashrc/env may have unset vars, non-zero returns, or interactive
# aliases that would trip strict mode. Source them first; a release hook
# inherits whatever they export.
# PGAI_AGENT_KANBAN_ROOT_PATH is set by env_bootstrap.sh (sourced above) or the operator.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
[[ -f "$KANBAN_ROOT/bashrc" ]] && source "$KANBAN_ROOT/bashrc"
[[ -f "$KANBAN_ROOT/env" ]] && source "$KANBAN_ROOT/env"
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=lib/config_loader.sh
source "${SCRIPT_DIR}/lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"
# shellcheck source=lib/ini_parser.sh
[[ -f "${SCRIPT_DIR}/lib/ini_parser.sh" ]] && source "${SCRIPT_DIR}/lib/ini_parser.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${SCRIPT_DIR}/lib/pp_run_ops.sh"

# The python3 check, once, ahead of the first Python step: a python3 older
# than 3.12 gets the guard's python_version_guard.too_old refusal as the
# only error, not one from the dev-tree lookup below and another from
# ship_rc.
if ! pp_python_check pgai_agent_kanban.cm; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): the ship runs in package
  # Python this python3 cannot run; the guard printed its dual-channel
  # refusal and no branch, tag or state was touched.
  # CENSUS-ANCHOR: ship-rc-python-too-old-01
  exit 1
fi

# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/lib/dev_tree.sh"
# kanban.cfg [paths] dev_tree_path backs PGAI_DEV_TREE_PATH when it is unset;
# ship_rc uses it for a project whose config names no dev tree.
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

set -euo pipefail

# --- Ship ---
# Resolution order for the project: --project flag > PGAI_PROJECT_NAME.
# ship_rc resolves the typed name (exact, then unambiguous prefix), prints the
# plan or the narration, and exits with the code documented in the header.
# REPO_ROOT, when set, names the repository directly instead of the
# project's configured dev tree.
if [[ -n "$PROJECT_ARG" ]]; then
    export PGAI_PROJECT_NAME="$PROJECT_ARG"
fi
SHIP_ARGS=(--kanban-root "$KANBAN_ROOT" --project "${PGAI_PROJECT_NAME}" --key "$VERSION")
[[ -n "$DRY_RUN" ]] && SHIP_ARGS+=(--dry-run)
if [[ -n "${REPO_ROOT:-}" ]]; then
    SHIP_ARGS+=(--repo-root "$REPO_ROOT")
fi
# exec, so a SIGINT, SIGTERM or SIGHUP sent to this script reaches ship_rc
# itself, which rolls local main back when it stops before the tag.
KANBAN_ROOT="$KANBAN_ROOT" exec "${SCRIPT_DIR}/lib/pp_run_ops.sh" pgai_agent_kanban.cm ship_rc "${SHIP_ARGS[@]}"
