#!/usr/bin/env bash
# team/scripts/set-integration-tests.sh
#
# Operator helper to read or set the integration test level in the [testing]
# section of a project's project.cfg: integration_tests = off | standard | full.
#
#   off       unit tests only; the integration suite is not run
#   standard  the integration suite without its slow tier (the default)
#   full      everything, the slow tier included -- the level for the
#             verification before a public release
#
# The level is reported, never enforced: the gated run reports the level it
# ran at and the tests it left out, and nothing reads the level as a gate.
# --show prints the level in effect, read by the same rule
# pp_integration_tests (lib/project_paths.sh) reads it with: off, standard or
# full, "standard (default)" when the key is absent, or
# "standard (invalid value '<v>')" for any other value.
#
# Thin adapter: parses the flags via operator_args.sh, resolves the project
# by exact match then unambiguous prefix, refuses a call with no action, and
# hands the rest to the Python set_integration_tests function in
# pgai_agent_kanban.ops.write (the same function
# POST /operations/set-integration-tests calls). That function validates the
# level, then shows, previews (--dry-run) or applies the change: an existing
# line becomes integration_tests = <level> in place, a missing one is added
# to [testing], and a missing [testing] section is appended with it.
# Comments and every other key keep their bytes, and project.cfg is replaced
# atomically with its permission mode unchanged.
#
# Usage:
#   set-integration-tests.sh --project <name> --show
#   set-integration-tests.sh --project <name> --level off|standard|full
#   set-integration-tests.sh --project <name> --level full --dry-run
#
# Options:
#   --project NAME    Project name (required; or set $PGAI_PROJECT_NAME).
#   --show            Print the level in effect (after any change).
#   --level LEVEL     Set the level: off, standard or full.
#   --dry-run         Preview the change without writing it.
#   --help | -h       Show this help.
#
# Exit codes (the set-version-ceiling.sh codes for the same faults):
#   0 — success (or --show with no error)
#   1 — usage error, unknown project, ambiguous project prefix, a level that
#       is not off, standard or full (the dual-channel error/message/remedy
#       block), or write failure
#   2 — project not found (project.cfg missing under KANBAN_ROOT/projects/<name>/)
#   3 — KANBAN_ROOT not set or not found

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Source shared libraries
# ---------------------------------------------------------------------------
_SIT_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/error_contract.sh
source "${_SIT_SCRIPT_DIR}/lib/error_contract.sh"
# shellcheck source=lib/operator_args.sh
source "${_SIT_SCRIPT_DIR}/lib/operator_args.sh"
# shellcheck source=lib/project_paths.sh
source "${_SIT_SCRIPT_DIR}/lib/project_paths.sh"
# shellcheck source=lib/script_common.sh
source "${_SIT_SCRIPT_DIR}/lib/script_common.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_SIT_SCRIPT_DIR}/lib/pp_run_ops.sh"
unset _SIT_SCRIPT_DIR

# ---------------------------------------------------------------------------
# Resolve KANBAN_ROOT
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"

# An empty root here means --help was asked for with no root (env_bootstrap.sh).
if [[ -n "$KANBAN_ROOT" && ! -d "$KANBAN_ROOT" ]]; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): project.cfg lives under
    # KANBAN_ROOT/projects/<name>/ -- with no kanban root there is no file to
    # read or write, so this refuses before any argument is parsed.
    pgai_emit_error_contract \
        "set_integration_tests.kanban_root_missing" \
        "set-integration-tests.sh: kanban root not found: '${KANBAN_ROOT}' (PGAI_AGENT_KANBAN_ROOT_PATH)." \
        "Point PGAI_AGENT_KANBAN_ROOT_PATH at the installed kanban root, e.g. PGAI_AGENT_KANBAN_ROOT_PATH=\"\$HOME/pgai_agent_kanban\" $(basename "$0") --project pgai-agent-kanban --show"
    # CENSUS-ANCHOR: set-integration-tests-root-missing-01
    exit 3
fi

# Declared flag vocabulary: ALL flags this command accepts or consumes, so
# operator_args_validate_known rejects any flag not in this list.
OPERATOR_VALID_FLAGS=(project show level dry-run help)

# ---------------------------------------------------------------------------
# Usage / help
# ---------------------------------------------------------------------------
# Usage text as data (per lib/script_common.sh's documented convention):
# --help prints it to stdout and exits 0; a usage error prints it to stderr.
# Script-specific flags have no built-in descriptions, so their lines are
# given in OPERATOR_FLAG_HELP; canonical flags use their built-in descriptions.
declare -A OPERATOR_FLAG_HELP=(
    [show]="  --show             Print the level in effect (after any change): off, standard or full, standard (default) when the key is absent, or standard (invalid value '<v>')"
    [level]="  --level LEVEL      Set [testing] integration_tests to off (unit tests only), standard (without the slow tier) or full (everything; before a public release)"
)
_USAGE_TEXT="$(operator_args_render_help_for_flags "set-integration-tests.sh" \
    "Read or set the integration test level (off, standard or full) in a project's project.cfg." \
    OPERATOR_VALID_FLAGS)"

# ---------------------------------------------------------------------------
# Parse arguments
# Value-taking flags: project, level.
# Boolean flags: show, dry-run, help.
# ---------------------------------------------------------------------------
PROJECT=""
OPT_SHOW="false"
OPT_LEVEL=""        # empty = no change; otherwise the level to set
DRY_RUN="false"

operator_args_argparse --value-flags "project level" -- "$@"

# Refuse a value-taking flag given with no value.
if argparse_missing "level"; then
    # AGENT-RESOLVABLE (docs/blocking-site-census.md): a malformed call is
    # refused before project.cfg is read; the caller re-runs with a level.
    # The remedy names the project given, else the only registered one;
    # setting a level writes, so with several registered it is --help.
    pgai_emit_error_contract \
        "set_integration_tests.level_required" \
        "set-integration-tests.sh: --level requires a value: off, standard or full.$(pp_registered_projects_note "${ARGPARSE_FLAGS[project]:-}")" \
        "$(pp_remedy_project writes "${ARGPARSE_FLAGS[project]:-}" "$(_pp_shell_quote "$(readlink -f "${BASH_SOURCE[0]}")")" --project '{project}' --level standard)"
    # CENSUS-ANCHOR: set-integration-tests-level-required-01
    exit 1
fi

# Handle --help / -h.
if argparse_has "help" || argparse_has "h"; then
    print_usage_and_exit 0 "$_USAGE_TEXT"
fi

# Reject unexpected positional arguments (hard-cut: no positional project name).
if [[ "${#ARGPARSE_POSITIONAL[@]}" -gt 0 ]]; then
    echo "ERROR: unexpected positional argument: ${ARGPARSE_POSITIONAL[0]}" >&2
    echo "Usage: set-integration-tests.sh --project <name> --show|--level off|standard|full" >&2
    exit 1
fi

# Reject any flag not in the declared vocabulary.
operator_args_validate_known "$(basename "$0")" OPERATOR_VALID_FLAGS || exit 1

# Extract boolean flags.
if argparse_has "show";    then OPT_SHOW="true"; fi
if argparse_has "dry-run"; then DRY_RUN="true"; fi

# Extract value flags.
PROJECT="$(operator_args_project)"
if argparse_has "level"; then OPT_LEVEL="${ARGPARSE_FLAGS[level]}"; fi

# ---------------------------------------------------------------------------
# Validate required arguments
# ---------------------------------------------------------------------------
if [[ -z "$PROJECT" ]]; then
    echo "ERROR: project name is required (--project <name>)" >&2
    print_usage_and_exit 1 "$_USAGE_TEXT"
fi

# Resolve by exact match then unambiguous prefix against projects.cfg.
PROJECT="$(pp_resolve_project_name "$PROJECT")" || exit 1

if [[ "$OPT_SHOW" == "false" && -z "$OPT_LEVEL" ]]; then
    echo "ERROR: at least one action is required (--show, --level)" >&2
    print_usage_and_exit 1 "$_USAGE_TEXT"
fi

# ---------------------------------------------------------------------------
# Validate, show, preview or apply via the Python library
# ---------------------------------------------------------------------------
# Exit codes pass through: 1 for an invalid level or a write failure, 2 when
# the project has no project.cfg.
_rc=0
pp_run_ops pgai_agent_kanban.ops set_integration_tests "$KANBAN_ROOT" "$PROJECT" \
    "$OPT_SHOW" "$OPT_LEVEL" "$DRY_RUN" || _rc=$?
exit "$_rc"
