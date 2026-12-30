#!/usr/bin/env bash
# kanban-status.sh
# One-shot terminal status view (no tmux required).
#
# Example output:
#   pgai-kanban v0.15.5    RC: v0.15.5 (15m)    Last: v0.15.4
#   HALT: off    Working: CODER-...-005-model-resolution (3m 47s)
#
#   Queue:
#     pm:     1/1 done
#     coder:  3/5 done, 1 working
#     writer: 0/0
#     tester: 0/1 done, waiting
#     cm:     1/2 done, waiting
#
#   Progress: [▓▓▓▓▓▓░░░░░░░░░] 45%
#
#   (no blocked tasks)
#
#   Quarantined: 0
#   Ship posture: matrix
#
# The last line is the project's resolved [release] ship_posture, matrix or
# always, as set in project.cfg or kanban.cfg. With the key absent or
# unrecognized it shows matrix and the resolver's warning line goes to
# stderr (exit stays 0); the operator inbox question is filed by the
# OVERWATCH sweep and the release, not by this read.
#
# An argument not listed under Flags, a --project with no value or an empty
# one, or a project name no projects.cfg entry matches, is refused on stderr
# with exit 1 and nothing is read.
#
# Usage:
#   kanban-status.sh --project <name> [--kanban-root <path>] [--no-color]
#
# Flags:
#   --project <name>      Project name (required when PGAI_PROJECT_NAME is not set)
#   --no-color            Disable ANSI color codes
#   --kanban-root <path>  Override kanban root path
#   --help, -h            Print this usage and exit 0
#
# Environment:
#   PGAI_PROJECT_NAME    Project name (alternative to --project)
#   TERM=dumb            Disables all ANSI codes
#   NO_COLOR=1           Disables all ANSI codes

# --- Bootstrap: self-locate → source shell-env → fail loud ---
# Must happen before the first use of PGAI_AGENT_KANBAN_ROOT_PATH so the
# script runs from a fresh shell without manual pre-sourcing.  Explicit
# operator exports win via env_bootstrap.sh's idempotency guard.
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh" || exit 1

# A thin wrapper over pgai_agent_kanban.ops.read.get_status (reached through
# pp_run_ops) -- the function GET /status calls too. It reads the version,
# release state, halt flag, task counts, blocked tasks, quarantined count and
# resolved ship posture for one project and prints the summary above.
# Nothing is written.

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/pp_run_ops.sh
source "${SCRIPT_DIR}/lib/pp_run_ops.sh"
# shellcheck source=lib/header_help.sh
source "${SCRIPT_DIR}/lib/header_help.sh"
# shellcheck source=lib/error_contract.sh
source "${SCRIPT_DIR}/lib/error_contract.sh"

# --- Parse args ---
# First pass, over every argument: --no-color and --help/-h are this
# script's own. Second pass, over the rest: --project and --kanban-root take
# the next argument (the last occurrence wins); any other argument is
# refused before anything is read.
NO_COLOR_FLAG=0
DATA_ARGS=()
for arg in "$@"; do
  if [[ "$arg" == "--no-color" ]]; then
    NO_COLOR_FLAG=1
  elif [[ "$arg" == "--help" || "$arg" == "-h" ]]; then
    header_help_print "${BASH_SOURCE[0]}"
    exit 0
  else
    DATA_ARGS+=("$arg")
  fi
done

PROJECT_ARG=""
KANBAN_ROOT_ARG=""
_i=0
while [[ $_i -lt ${#DATA_ARGS[@]} ]]; do
  case "${DATA_ARGS[$_i]}" in
    --project)
      PROJECT_ARG="${DATA_ARGS[$((_i + 1))]:-}"
      if [[ -z "$PROJECT_ARG" || "$PROJECT_ARG" == --* ]]; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): an empty --project would show another project
        PGAI_PROJECT_NAME="" pgai_emit_error_contract "kanban_status.project_needs_value" \
          "kanban-status.sh: --project needs a value (see kanban-status.sh --help)" \
          "$(printf '%q' "$(readlink -f "${BASH_SOURCE[0]}")") --help"
        # CENSUS-ANCHOR: kanban-status-project-needs-value-01
        exit 1
      fi
      _i=$((_i + 2)) ;;
    --kanban-root) KANBAN_ROOT_ARG="${DATA_ARGS[$((_i + 1))]:-}"; _i=$((_i + 2)) ;;
    *)
      # BLOCK-WORTHY (docs/blocking-site-census.md): an argument this script
      # does not define (a mistyped --project, say) would otherwise be dropped
      # and the board rendered as if it had never been given.
      pgai_emit_error_contract \
        "kanban_status.unknown_argument" \
        "kanban-status.sh: unknown argument '${DATA_ARGS[$_i]}'; nothing was read. Usage: kanban-status.sh --project <name> [--kanban-root <path>] [--no-color]" \
        "$(printf '%q' "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/kanban-status.sh") --help"
      # CENSUS-ANCHOR: kanban-status-unknown-argument-01
      exit 1
      ;;
  esac
done

KANBAN_ROOT="${KANBAN_ROOT_ARG:-${PGAI_AGENT_KANBAN_ROOT_PATH}}"
export KANBAN_ROOT

# An empty project (no --project, no PGAI_PROJECT_NAME) is refused by the
# function itself, exit 1, naming both ways to supply one; so is a name no
# projects.cfg entry matches (project_resolve.not_found, listing the
# registered names). An unambiguous prefix resolves to the registered name.
pp_run_ops pgai_agent_kanban.ops get_status \
  "${KANBAN_ROOT}" "${PROJECT_ARG:-${PGAI_PROJECT_NAME:-}}" "${NO_COLOR_FLAG}"
