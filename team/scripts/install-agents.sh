#!/usr/bin/env bash
# team/scripts/install-agents.sh
# Operator verb: deploy the installed version's provider agent files into the
# provider CLI agent homes, or list what that would do. Nothing else in the
# kanban root or the provider homes is touched.
#
# Usage:
#   install-agents.sh [--provider claude|codex|all]
#                     [--claude-home DIR] [--codex-home DIR]
#                     [--dry-run] [--force]
#   install-agents.sh [--provider P] [...homes] --list [--json]
#   install-agents.sh --help
#
# The source is the staging directory install.sh and upgrade.sh deposit the
# release's agent files into: $KANBAN_ROOT/subagents/, one <name>.md per
# agent and the MANIFEST.txt naming them. The same files go to every
# provider.
#
# Options:
#   --provider P       claude, codex or all (default: all): which agent homes
#                      to deploy into. A deploy skips a provider whose CLI
#                      binary (claude, codex) is not on PATH, with a warning,
#                      as install.sh does.
#   --claude-home DIR  The claude agent home (default: $CLAUDE_CONFIG_DIR/agents,
#                      or ~/.claude/agents when CLAUDE_CONFIG_DIR is unset).
#   --codex-home DIR   The codex agent home (default: $CODEX_HOME/agents,
#                      or ~/.codex/agents when CODEX_HOME is unset).
#   --list             Print, per provider, each staged agent file as new,
#                      same or changed against its home; write nothing.
#                      Lists every requested provider, CLI on PATH or not.
#   --json             With --list: print the list as JSON, the same object
#                      GET /agents returns.
#   --dry-run          Print the deploy plan; write nothing.
#   --force            Overwrite a changed agent file in a provider home.
#   --help, -h         Show this help and exit 0.
#
# A deploy copies each new agent file and leaves a same one untouched. A
# changed one (the home copy differs) is left as is and reported, because an
# operator may have edited it; --force overwrites it. It never prompts. A
# file an earlier deploy recorded in $KANBAN_ROOT/.installed-subagents that
# the manifest no longer names is removed, and the record is rewritten when
# the names it holds change -- the record install.sh and upgrade.sh keep. One
# record serves both homes: a dropped name stays in it while either home
# still holds the file, so a later deploy to that provider removes it too.
#
# The deploy is deploy_provider_wrappers (lib/subagent_deploy.sh), the one
# install.sh and upgrade.sh run for --add-claude-agents / --add-codex-agents;
# this verb supplies its non-interactive overwrite rule (and sets
# DEPLOY_WRAPPERS_PROMPTS=false, so the plan and the count line say what it
# does rather than that it would prompt) and, for a home given by flag, the
# agent directory. Listing and the post-deploy check are
# pgai_agent_kanban.lib.agents_install's list_agents and check_agents,
# reached through pp_run_ops; GET /agents calls list_agents in process, so
# --list --json and the route print one object.
#
# Examples:
#   install-agents.sh --list
#   install-agents.sh --dry-run
#   install-agents.sh --provider codex
#   install-agents.sh --provider claude --force
#
# Exit codes:
#   0   Every agent file deployed or already the same for at least one
#       provider (a provider skipped for its missing CLI binary aside), the
#       list or plan was printed, or --help was shown.
#   1   The staging directory holds no agent files, an agent home could
#       not be created or written, or the python3 on PATH is older than
#       3.12 (python_version_guard.too_old; nothing was written). Each prints
#       error / message / remedy on stderr.
#   2   Usage error: an unknown argument, an option without its value, an
#       unknown provider, --json without --list, or --list with --dry-run
#       or --force. Also a staging layout or path the installer module
#       (pgai_agent_kanban.lib.agents_install) refuses while listing, for
#       --list and for the check after a deploy: a staging path that is not
#       a directory or lies beneath a file (agents_install.source_not_directory,
#       agents_install.source_beneath_file), a staging path or a provider
#       agent home that cannot be checked because a directory above it
#       cannot be searched (agents_install.source_unsearchable,
#       agents_install.home_unsearchable), a MANIFEST.txt that exists but
#       cannot be read (agents_install.manifest_unreadable), or any other
#       staged or home file that cannot be read
#       (agents_install.path_unreadable). Every cause prints error /
#       message / remedy on stderr.
#   3   A changed agent file was left as is because --force was not given
#       (the remedy is this command with --force); --dry-run predicts the
#       same. Also: every requested provider was skipped because its CLI
#       binary is not on PATH, so nothing was deployed
#       (install_agents.nothing_deployed on stderr).

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

_IA_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_IA_LIB_DIR="${_IA_SCRIPT_DIR}/lib"

# shellcheck source=lib/operator_args.sh
source "${_IA_LIB_DIR}/operator_args.sh"
# shellcheck source=lib/error_contract.sh
source "${_IA_LIB_DIR}/error_contract.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_IA_LIB_DIR}/pp_run_ops.sh"
# shellcheck source=lib/script_common.sh
source "${_IA_LIB_DIR}/script_common.sh"
# shellcheck source=lib/subagent_deploy.sh
source "${_IA_LIB_DIR}/subagent_deploy.sh"

# Declared flag vocabulary: drives --help and the unknown-argument check.
OPERATOR_VALID_FLAGS=(provider claude-home codex-home list json dry-run force help)

declare -A OPERATOR_FLAG_HELP=(
    [provider]="  --provider P       claude, codex or all (default: all)"
    [claude-home]="  --claude-home DIR  The claude agent home (default: \$CLAUDE_CONFIG_DIR/agents or ~/.claude/agents)"
    [codex-home]="  --codex-home DIR   The codex agent home (default: \$CODEX_HOME/agents or ~/.codex/agents)"
    [list]="  --list             Print each agent file as new, same or changed per provider; write nothing"
    [json]="  --json             With --list: print the list as JSON (the GET /agents object)"
    [dry-run]="  --dry-run          Print the deploy plan; write nothing"
    [force]="  --force            Overwrite a changed agent file in a provider home"
)

operator_args_parse --extra-value-flags "provider claude-home codex-home" "$@"

if argparse_has help; then
    operator_args_render_help_for_flags "install-agents.sh" \
        "Deploy the installed version's provider agent files (\$KANBAN_ROOT/subagents) into the provider CLI agent homes." \
        OPERATOR_VALID_FLAGS \
        "" \
        "The files are the ones install.sh and upgrade.sh staged for the installed version; the" \
        "same files go to every provider. A new file is copied; a changed one is left as is and" \
        "reported unless --force is given. It never prompts. A deploy skips a provider whose CLI" \
        "binary is not on PATH, with a warning, and exits 3 when that leaves nothing deployed;" \
        "--list lists every requested provider." \
        "" \
        "Examples:" \
        "  install-agents.sh --list" \
        "  install-agents.sh --dry-run" \
        "  install-agents.sh --provider codex" \
        "" \
        "Exit codes:" \
        "  0  deployed or already the same for at least one provider, list or plan printed, or help shown" \
        "  1  no staged agent files, an agent home could not be written, or python3 is older than 3.12" \
        "     (error / message / remedy on stderr)" \
        "  2  usage error (error / message / remedy on stderr)" \
        "  3  a changed agent file was left as is (re-run with --force to overwrite it), or every" \
        "     requested provider was skipped for its missing CLI binary, so nothing was deployed"
    exit 0
fi

_IA_ACCEPTED="Accepted: --provider claude|codex|all, --claude-home DIR, --codex-home DIR, --list, --json, --dry-run, --force, --help."
_IA_SELF="${_IA_SCRIPT_DIR}/install-agents.sh"

# ---------------------------------------------------------------------------
# _ia_refuse_usage <error_key> <message> <remedy>
# Refuse the command line dual-channel on stderr and exit 2, before anything
# is read or written.
# ---------------------------------------------------------------------------
_ia_refuse_usage() {
    # BLOCK-WORTHY (docs/blocking-site-census.md): a command line this verb
    # cannot read names no provider or mode to act on; guessing one could
    # write agent files into the wrong home.
    pgai_emit_error_contract "$1" "$2" "$3"
    # CENSUS-ANCHOR: install-agents-usage-01
    exit 2
}

# An option typed without its value is refused here, in this script's own
# words, before the shared check would refuse it in its generic ones.
for _ia_flag in provider claude-home codex-home; do
    if argparse_missing "${_ia_flag}" \
        || { argparse_has "${_ia_flag}" && [[ -z "$(operator_args_get "${_ia_flag}")" ]]; }; then
        _ia_refuse_usage "install_agents.option_value_required" \
            "install-agents.sh: --${_ia_flag} needs a value and none was given. Nothing was written." \
            "${_IA_SELF} --list --provider all"
    fi
done

_ia_unknown=""
if ! _ia_unknown="$(operator_args_validate_known "install-agents.sh" OPERATOR_VALID_FLAGS 2>&1)"; then
    _ia_refuse_usage "install_agents.unknown_argument" \
        "${_ia_unknown//$'\n'/; }. ${_IA_ACCEPTED} Nothing was written." \
        "${_IA_SELF} --help"
fi
if [[ "${#ARGPARSE_POSITIONAL[@]}" -gt 0 ]]; then
    _ia_refuse_usage "install_agents.unknown_argument" \
        "install-agents.sh: unknown argument: ${ARGPARSE_POSITIONAL[0]}. ${_IA_ACCEPTED} Nothing was written." \
        "${_IA_SELF} --help"
fi

_ia_provider="all"
argparse_has provider && _ia_provider="$(operator_args_get provider)"
case "${_ia_provider}" in
    claude|codex|all) ;;
    *)
        _ia_refuse_usage "install_agents.unknown_provider" \
            "install-agents.sh: --provider ${_ia_provider} is not one of claude, codex, all. Nothing was written." \
            "${_IA_SELF} --list --provider all"
        ;;
esac

if argparse_has json && ! argparse_has list; then
    _ia_refuse_usage "install_agents.json_needs_list" \
        "install-agents.sh: --json formats the --list output and was given without --list. Nothing was written." \
        "${_IA_SELF} --list --json"
fi
if argparse_has list && { argparse_has dry-run || argparse_has force; }; then
    _ia_refuse_usage "install_agents.list_is_read_only" \
        "install-agents.sh: --list only reads, so it does not combine with --dry-run or --force. Nothing was written." \
        "${_IA_SELF} --list"
fi

# The python3 check, once, ahead of the first Python step: a python3 older
# than 3.12 gets the guard's python_version_guard.too_old refusal as the
# only error, not a failed agent-home lookup reported as
# install_agents.home_unwritable. A python3 that passes is remembered for
# the steps after it.
if ! pp_python_check pgai_agent_kanban.lib.agents_install; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): listing, the agent-home
    # lookup and the post-deploy check all run package Python this python3
    # cannot run; the guard printed its dual-channel refusal and nothing was
    # written.
    # CENSUS-ANCHOR: install-agents-python-too-old-01
    exit 1
fi

_IA_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
_IA_SOURCE="${_IA_ROOT}/subagents"
_IA_MANIFEST="${_IA_SOURCE}/MANIFEST.txt"
_IA_STATE="${_IA_ROOT}/.installed-subagents"

_ia_claude_home=""
_ia_codex_home=""
argparse_has claude-home && _ia_claude_home="$(operator_args_get claude-home)"
argparse_has codex-home && _ia_codex_home="$(operator_args_get codex-home)"

_ia_module_args=(--dir "${_IA_SOURCE}" --provider "${_ia_provider}")
[[ -n "${_ia_claude_home}" ]] && _ia_module_args+=(--claude-home "${_ia_claude_home}")
[[ -n "${_ia_codex_home}" ]] && _ia_module_args+=(--codex-home "${_ia_codex_home}")

if argparse_has list; then
    _ia_list_args=("${_ia_module_args[@]}")
    argparse_has json && _ia_list_args+=(--json)
    _ia_rc=0
    pp_run_ops pgai_agent_kanban.lib.agents_install list_agents "${_ia_list_args[@]}" || _ia_rc=$?
    exit "${_ia_rc}"
fi

# ---------------------------------------------------------------------------
# Deploy
# ---------------------------------------------------------------------------
_IA_NAMES=()
while IFS= read -r _ia_name; do
    _IA_NAMES+=("${_ia_name}")
done < <(deploy_read_names "${_IA_MANIFEST}")

if [[ "${#_IA_NAMES[@]}" -eq 0 ]]; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): with no staged agent files
    # there is nothing of the installed version to deploy, and deploying any
    # other copy would put another release's agents in the provider homes.
    pgai_emit_error_contract "install_agents.staging_missing" \
        "No agent files are staged at ${_IA_SOURCE} (no MANIFEST.txt naming any agent). install.sh and upgrade.sh stage them there; an install laid down before they did has none. Nothing was written." \
        "PGAI_AGENT_KANBAN_ROOT_PATH=$(printf '%q' "${_IA_ROOT}") $(printf '%q' "${_IA_ROOT}/scripts/upgrade.sh")"
    # CENSUS-ANCHOR: install-agents-staging-missing-01
    exit 1
fi

# An agent home given by flag replaces the provider-home rule for that
# provider; every other provider keeps it. deploy_provider_wrappers asks
# provider_agents_dir for the directory, so this is the one place it is set.
provider_agents_dir() {
    case "$1" in
        claude) [[ -n "${_ia_claude_home}" ]] && { printf '%s' "${_ia_claude_home}"; return 0; } ;;
        codex) [[ -n "${_ia_codex_home}" ]] && { printf '%s' "${_ia_codex_home}"; return 0; } ;;
    esac
    provider_home_dir "$1" agents
}

# The overwrite rule deploy_provider_wrappers applies without --force: a new
# file is copied, an identical one left, and a differing one kept as it is
# and reported -- never a prompt. Returns 0 when the target is current, 1
# when the copy failed, 2 when a differing file was kept.
# DEPLOY_WRAPPERS_PROMPTS=false tells deploy_provider_wrappers so: its
# dry-run plan reads install / overwrite / leave as is, and its count line
# leaves out each file kept as it is.
DEPLOY_WRAPPERS_PROMPTS=false
safe_overwrite_file() {
    local src="$1" dst="$2"
    if [[ ! -e "$dst" ]]; then
        cp -- "$src" "$dst" || return 1
        ok "Installed: $dst"
        return 0
    fi
    cmp -s -- "$src" "$dst" && return 0
    warn "Left as is (differs from the installed version's copy): $dst"
    return 2
}

_ia_force=false
_ia_dry_run=false
argparse_has force && _ia_force=true
argparse_has dry-run && _ia_dry_run=true

_ia_providers=(claude codex)
[[ "${_ia_provider}" != "all" ]] && _ia_providers=("${_ia_provider}")

_ia_deployed=0
_ia_skipped=()
for _ia_p in "${_ia_providers[@]}"; do
    _ia_rc=0
    deploy_provider_wrappers "${_ia_p}" "${_IA_SOURCE}" "${_IA_STATE}" \
        "${_ia_force}" "${_ia_dry_run}" "${_IA_NAMES[@]}" || _ia_rc=$?
    case "${_ia_rc}" in
        0) _ia_deployed=$((_ia_deployed + 1)) ;;
        3) _ia_skipped+=("${_ia_p}") ;; # the provider's CLI binary is not on PATH (warned above)
        *)
            _ia_home="$(provider_agents_dir "${_ia_p}" 2>/dev/null || true)"
            # BLOCK-WORTHY (docs/blocking-site-census.md): the agent home
            # could not be resolved or created, so none of this provider's
            # agent files can be deployed.
            pgai_emit_error_contract "install_agents.home_unwritable" \
                "The ${_ia_p} agent home ${_ia_home:-(unresolved)} could not be created (see the lines above). Agent files of providers before it stay deployed." \
                "ls -ld $(printf '%q' "$(dirname -- "${_ia_home:-$HOME/.${_ia_p}/agents}")")"
            # CENSUS-ANCHOR: install-agents-home-unwritable-01
            exit 1
            ;;
    esac
done

# The command a refusal below tells the operator to re-run: this verb with
# the provider and home flags that were given, without --dry-run, so the
# remedy really deploys (a changed-file refusal's module appends --force).
_ia_rerun="$(printf '%q' "${_IA_SELF}")"
for _ia_flag in provider claude-home codex-home; do
    if argparse_has "${_ia_flag}"; then
        _ia_rerun+=" --${_ia_flag} $(printf '%q' "$(operator_args_get "${_ia_flag}")")"
    fi
done

if [[ "${_ia_deployed}" -eq 0 ]]; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): every requested provider
    # was skipped, so no agent home holds the installed version's files; a
    # success exit would tell a caller they were deployed.
    pgai_emit_error_contract "install_agents.nothing_deployed" \
        "Nothing was deployed: the CLI binary of every requested provider (${_ia_skipped[*]}) is not on PATH. Put the provider CLI on PATH, then re-run." \
        "${_ia_rerun}"
    # CENSUS-ANCHOR: install-agents-nothing-deployed-01
    exit 3
fi

# The record install.sh and upgrade.sh keep of the names deployed, so the
# next deploy removes a file the manifest drops. Rewritten only when the
# names it holds change: a repeat deploy writes nothing. A dropped name stays
# while a provider home still holds its file (deploy_wrapper_record_names).
if [[ "${_ia_dry_run}" != "true" ]] \
    && [[ "$(deploy_read_names "${_IA_STATE}")" != "$(deploy_wrapper_record_names "${_IA_STATE}" "${_IA_NAMES[@]}")" ]]; then
    if deploy_wrapper_record_write "${_IA_STATE}" install-agents.sh "${_IA_NAMES[@]}"; then
        info "Updated installed-subagents state file: ${_IA_STATE}"
    fi
fi

_ia_check_args=("${_ia_module_args[@]}" --skip-missing-cli --rerun-command "${_ia_rerun}")
[[ "${_ia_force}" == "true" ]] && _ia_check_args+=(--force)
[[ "${_ia_dry_run}" == "true" ]] && _ia_check_args+=(--dry-run)

info ""
_ia_rc=0
pp_run_ops pgai_agent_kanban.lib.agents_install check_agents "${_ia_check_args[@]}" || _ia_rc=$?
exit "${_ia_rc}"
