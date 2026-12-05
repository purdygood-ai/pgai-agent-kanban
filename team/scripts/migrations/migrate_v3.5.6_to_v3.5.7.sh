#!/usr/bin/env bash
# team/scripts/migrations/migrate_v3.5.6_to_v3.5.7.sh
#
# Keeps every registered project's effective ship posture across the move
# from the two-key posture rule to the one-key rule.
#
#   Previous rule: [release] ship_posture (project.cfg over kanban.cfg)
#       defaulted to always; on a lane whose project.cfg does not set
#       [project] push_to_remote = false, always took effect only with
#       [release] ship_posture_confirm_remote = true, and was matrix
#       otherwise.
#   Current rule:  [release] ship_posture alone decides; matrix and always
#       take effect as written, and an absent or unrecognized value is
#       matrix (with an operator inbox entry).
#
# What this migration does:
#   - Reads the cfg files itself and computes each project's posture under
#     the previous rule.
#   - kanban.cfg: when it exists and its [release] ship_posture is absent
#     or blank, writes ship_posture = always, what the absent key meant.
#     A value already set is kept; a missing kanban.cfg is not created.
#   - A project's project.cfg: writes [release] ship_posture = <previous
#     posture> only when the current rule, after the kanban.cfg line,
#     would give that project another posture -- typically matrix for a
#     remote-pushing lane that ran matrix because always was not
#     confirmed. A project whose posture does not change is not written.
#   - Never deletes or edits a ship_posture_confirm_remote line; the
#     resolvers name it as retired.
#   - Prints one line per file written, naming the file, the value written
#     and the edit that reverts it, and one line per unchanged project.
#   - Writes the project files before kanban.cfg, so a failed write never
#     leaves a project on a posture it did not run before.
#   - --project limits the run to that one project's own file; kanban.cfg
#     is then never written, since its line moves every project that
#     inherits it, and a later run over every project writes it. An
#     exported PGAI_PROJECT_NAME is not read, so it never narrows a run.
#   - A run that completes records what it settled in
#     ship_posture_seed.applied at the kanban root (kanban.cfg after a run
#     over every project, and each project checked), written last and only
#     when it gains a line. A later run reads a recorded item as it is set
#     then, never by the previous rule; a project the record does not name
#     is checked as on a first run.
#
# The logic lives in pgai_agent_kanban.lib.ship_posture_seed; this script
# parses arguments and calls it.
#
# Contract (team/scripts/migrations/README.md):
#   - Additive:        adds at most one ship_posture line per file; the only
#                      line it rewrites is a project's own ship_posture, and
#                      only when the previous rule did not honour it.
#   - Non-destructive: every other line keeps its bytes, each change prints
#                      its revert, and files are replaced atomically keeping
#                      their permission bits.
#   - Idempotent:      a second run writes nothing and leaves every
#                      recorded project's posture as the operator last set
#                      it, including after an edit to ship_posture between
#                      the runs; --dry-run then reports nothing to write.
#
# Usage:
#   migrate_v3.5.6_to_v3.5.7.sh                    # every registered project
#   migrate_v3.5.6_to_v3.5.7.sh --project <name>   # that project's file only
#   migrate_v3.5.6_to_v3.5.7.sh --dry-run          # preview only, no writes
#
# Exit codes:
#   0 — success (including nothing to write and an empty registry)
#   1 — usage error
#   3 — KANBAN_ROOT not set or not found
#   4 — a cfg file could not be read or written (it is unchanged)

set -euo pipefail
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh"

_MIG_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_MIG_SCRIPT_PATH="${_MIG_SCRIPT_DIR}/$(basename "${BASH_SOURCE[0]}")"
# shellcheck source=../lib/error_contract.sh
source "${_MIG_SCRIPT_DIR}/../lib/error_contract.sh"

KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
# An empty root here means --help was asked for with no root (env_bootstrap.sh).
if [[ -n "$KANBAN_ROOT" && ! -d "$KANBAN_ROOT" ]]; then
    # BLOCK-WORTHY: with no kanban root there is no cfg to read, and
    # reporting success would let an upgrade claim every posture was kept
    # on an install this script never saw.
    pgai_emit_error_contract "migration.kanban_root_missing" \
        "kanban root not found: ${KANBAN_ROOT} -- set PGAI_AGENT_KANBAN_ROOT_PATH to the install root or run install.sh." \
        "PGAI_AGENT_KANBAN_ROOT_PATH=\"\$HOME/pgai_agent_kanban\" bash $(printf '%q' "$_MIG_SCRIPT_PATH")"
    # CENSUS-ANCHOR: migrate-posture-seed-root-missing-01
    exit 3
fi

# shellcheck source=../lib/operator_args.sh
source "${_MIG_SCRIPT_DIR}/../lib/operator_args.sh"
# shellcheck source=../lib/projects.sh
source "${_MIG_SCRIPT_DIR}/../lib/projects.sh"
# shellcheck source=../lib/project_paths.sh
source "${_MIG_SCRIPT_DIR}/../lib/project_paths.sh"
# shellcheck source=../lib/pp_run_ops.sh
declare -F pp_run_ops >/dev/null || source "${_MIG_SCRIPT_DIR}/../lib/pp_run_ops.sh"
unset _MIG_SCRIPT_DIR

OPERATOR_VALID_FLAGS=(project dry-run help)
# The built-in --project line names a PGAI_PROJECT_NAME default; this script
# never reads that variable, so it states its own default instead.
declare -A OPERATOR_FLAG_HELP=(
    [project]="  --project NAME     Limit the run to this project's own file (default: every registered project)"
)

_USAGE_TEXT="$(operator_args_render_help_for_flags "migrate_v3.5.6_to_v3.5.7.sh" \
    "Keep every registered project's ship posture now that [release] ship_posture alone decides it: write ship_posture = always into kanban.cfg when it is absent there (what the absent key meant), and ship_posture = <previous posture> into the project.cfg of each project the one-key rule would otherwise move -- typically matrix for a remote-pushing lane whose always was never confirmed. Each written file is printed with the edit that reverts it; ship_posture_confirm_remote lines are left in place. --project limits the run to that project's own file and never writes kanban.cfg." \
    OPERATOR_VALID_FLAGS)"

operator_args_argparse --value-flags "project" -- "$@"

if argparse_missing "project"; then
    # BLOCK-WORTHY: a usage error; nothing has been read or written yet.
    pgai_emit_error_contract "migration.project_value_missing" \
        "--project requires a project name." \
        "bash $(printf '%q' "$_MIG_SCRIPT_PATH") --dry-run"
    # CENSUS-ANCHOR: migrate-posture-seed-project-value-01
    exit 1
fi

if argparse_has "help" || argparse_has "h"; then
    printf '%s\n' "$_USAGE_TEXT" >&2
    exit 0
fi

if [[ "${#ARGPARSE_POSITIONAL[@]}" -gt 0 ]]; then
    # BLOCK-WORTHY: a usage error; nothing has been read or written yet.
    pgai_emit_error_contract "migration.unexpected_positional" \
        "unexpected positional argument: ${ARGPARSE_POSITIONAL[0]} -- this script takes only --project, --dry-run and --help." \
        "bash $(printf '%q' "$_MIG_SCRIPT_PATH") --help"
    # CENSUS-ANCHOR: migrate-posture-seed-positional-01
    exit 1
fi

operator_args_validate_known "$(basename "$0")" OPERATOR_VALID_FLAGS || exit 1

DRY_RUN="false"
argparse_has "dry-run" && DRY_RUN="true"
# The flag alone narrows the run: an exported PGAI_PROJECT_NAME must not stop
# an upgrade from writing kanban.cfg and checking every project.
SINGLE_PROJECT="$(operator_args_get project)"

_MIG_ARGS=(
    --kanban-root "$KANBAN_ROOT"
    --rerun-command "bash $(printf '%q' "$_MIG_SCRIPT_PATH")"
)

if [[ -n "$SINGLE_PROJECT" ]]; then
    if ! SINGLE_PROJECT="$(pp_resolve_project_name "$SINGLE_PROJECT")"; then
        # BLOCK-WORTHY: --project names no registered project, so there is
        # no posture to keep; nothing has been written yet.
        # pp_resolve_project_name has already printed the dual-channel
        # refusal (project_resolve.not_found) naming the registered projects.
        # CENSUS-ANCHOR: migrate-posture-seed-project-unknown-01
        exit 1
    fi
    _MIG_ARGS+=(--only "$SINGLE_PROJECT")
    echo "migrate_v3.5.6_to_v3.5.7.sh: keeping the ship posture of project '${SINGLE_PROJECT}' under the one-key rule"
else
    _MIG_COUNT=0
    while IFS= read -r _mig_project; do
        [[ -z "$_mig_project" ]] && continue
        _MIG_ARGS+=(--project "$_mig_project")
        _MIG_COUNT=$((_MIG_COUNT + 1))
    done < <(projects_cfg_list --registration-order 2>/dev/null || true)
    unset _mig_project
    echo "migrate_v3.5.6_to_v3.5.7.sh: keeping every registered project's ship posture under the one-key rule"
    if [[ "$_MIG_COUNT" -eq 0 ]]; then
        echo "  [none]  no registered projects found (see $(projects_cfg_path)) -- only kanban.cfg is checked"
    fi
fi
[[ "$DRY_RUN" == "true" ]] && _MIG_ARGS+=(--dry-run)

_MIG_EXIT=0
pp_run_ops pgai_agent_kanban.lib.ship_posture_seed "${_MIG_ARGS[@]}" || _MIG_EXIT=$?
exit "$_MIG_EXIT"
