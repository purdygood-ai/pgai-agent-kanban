#!/usr/bin/env bash
# team/scripts/lib/env_live_paths.sh
# The full answer of the shared prelude's live-path check, and its refusal.
#
# lib/env_bootstrap.sh checks each inherited live path against the root it
# settled on with builtins alone, comparing paths by their text. It sources
# this file only for a name that comparison could not confirm -- a path
# reached through a symlink, a PP_TEMP_DIR outside PGAI_AGENT_KANBAN_TEMP_DIR,
# a STOP_FILE that is not <root>/STOP from the default -- so the path every
# wake's own scripts take reads no file and starts no process here.
#
# THE RULE (lib/env_bootstrap.sh, LIVE PATHS, states it for its callers):
#   PGAI_PROJECT_ROOT, PGAI_TASKS_DIR, PGAI_QUEUE_DIR, PGAI_RELEASE_STATE_PATH,
#   PGAI_REQUIREMENTS_DIR
#       inside the settled root, compared by text ("." and ".." resolved)
#       or with every symlink resolved.
#   PP_TEMP_DIR
#       inside the temp root the settled root resolves (temp.sh,
#       pgai_temp_root_resolve_into with <root>/kanban.cfg, so
#       PGAI_AGENT_KANBAN_TEMP_DIR still wins when set), or the [project]
#       temp_dir of a project projects.cfg under the root registers, as
#       pp_load_config resolves it (<temp root>/<temp_dir>) or, for an
#       absolute temp_dir, as written.
#   STOP_FILE
#       the file config_wake_stop_file gives for <root>/kanban.cfg with no
#       STOP_FILE in the environment: [wake] stop_file, else <root>/STOP.
# An unset or empty name is never a mismatch, and STOP_FILE_SOURCE and
# PGAI_DEV_TREE_PATH are never checked.
#
# env_live_paths_check ROOT CALLER NAME... -- ARG...
#     ROOT is the settled root (absolute, symlinks resolved), CALLER the
#     script that sourced the prelude ("" when none), each NAME a live name
#     to check, and the ARGs after the bare -- the caller's own arguments,
#     for the remedy. Returns 0 when every NAME passes. Otherwise prints
#     the three-part error on stderr for the first NAME that fails and
#     returns 1:
#       error:   env.live_path_mismatch
#       message: the variable, its value, the settled root and what the
#                value had to be
#       remedy:  the sandbox-run.sh line that runs the same command with
#                every live name removed: --root ROOT when ROOT is a
#                sandbox root (it holds .pgai-sandbox-root), else a new
#                sandbox made with --new
#     It only reads: each library it needs is sourced in a subshell, so
#     none of them stays in the caller's shell, and the refusal is printed
#     with PGAI_PROJECT_NAME cleared, so no refusal ledger is written.

[[ -n "${_ENV_LIVE_PATHS_SH_LOADED:-}" ]] && return 0
_ENV_LIVE_PATHS_SH_LOADED=1

_ENV_LIVE_PATHS_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_ENV_LIVE_PATHS_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _ENV_LIVE_PATHS_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_ENV_LIVE_PATHS_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _ENV_LIVE_PATHS_LIB_DIR "${BASH_SOURCE[0]}"

# The sandbox root marker sandbox-run.sh --new writes.
_ENV_LIVE_PATHS_SANDBOX_MARKER=".pgai-sandbox-root"

# _elp_within PATH DIR: true when PATH is DIR or below it, by text or with
# every symlink of both resolved.
_elp_within() {
    local _elp_path _elp_dir
    path_lexical_into _elp_path "$1"
    path_lexical_into _elp_dir "$2"
    _elp_dir="${_elp_dir%/}"
    [[ "${_elp_path}" == "${_elp_dir}" || "${_elp_path}" == "${_elp_dir}/"* ]] && return 0
    _elp_path="$(realpath -m -- "$1" 2>/dev/null)" || return 1
    _elp_dir="$(realpath -m -- "$2" 2>/dev/null)" || return 1
    _elp_dir="${_elp_dir%/}"
    [[ "${_elp_path}" == "${_elp_dir}" || "${_elp_path}" == "${_elp_dir}/"* ]]
}

# _elp_same A B: true when A and B name one path, by text or with every
# symlink resolved.
_elp_same() {
    local _elp_a _elp_b
    path_lexical_into _elp_a "$1"
    path_lexical_into _elp_b "$2"
    [[ "${_elp_a}" == "${_elp_b}" ]] && return 0
    _elp_a="$(realpath -m -- "$1" 2>/dev/null)" || return 1
    _elp_b="$(realpath -m -- "$2" 2>/dev/null)" || return 1
    [[ "${_elp_a}" == "${_elp_b}" ]]
}

# _elp_temp_root ROOT: print the temp root ROOT resolves, creating nothing.
_elp_temp_root() {
    (
        set +eu
        # shellcheck source=temp.sh
        source "${_ENV_LIVE_PATHS_LIB_DIR}/temp.sh"
        pgai_temp_root_resolve_into _elp_temp "$1/kanban.cfg"
        printf '%s' "${_elp_temp}"
    )
}

# _elp_registered_temp_dirs ROOT TEMP_ROOT: print, one per line, the
# PP_TEMP_DIR each project registered under ROOT with a [project] temp_dir
# gives: TEMP_ROOT/<temp_dir>, and the temp_dir itself when absolute.
_elp_registered_temp_dirs() {
    (
        set +eu
        export KANBAN_ROOT="$1" PGAI_AGENT_KANBAN_ROOT_PATH="$1"
        # shellcheck source=project_paths.sh
        source "${_ENV_LIVE_PATHS_LIB_DIR}/project_paths.sh"
        # shellcheck source=projects.sh
        source "${_ENV_LIVE_PATHS_LIB_DIR}/projects.sh"
        _elp_names="$(projects_cfg_list 2>/dev/null)" || exit 0
        while IFS= read -r _elp_name; do
            [[ -n "${_elp_name}" ]] || continue
            _elp_cfg="$(_pp_project_cfg_file "$1/projects/${_elp_name}")"
            [[ -n "${_elp_cfg}" ]] || continue
            _elp_td="$(_pp_read_cfg_key "${_elp_cfg}" project temp_dir "" 2>/dev/null)"
            [[ -n "${_elp_td}" ]] || continue
            printf '%s/%s\n' "$2" "${_elp_td}"
            [[ "${_elp_td}" != /* ]] || printf '%s\n' "${_elp_td}"
        done <<<"${_elp_names}"
    )
}

# _elp_stop_file ROOT: print the stop file ROOT's kanban.cfg gives with no
# STOP_FILE in the environment (empty: the key is present and blank).
_elp_stop_file() {
    (
        set +eu
        unset STOP_FILE STOP_FILE_SOURCE
        # shellcheck source=config_loader.sh
        source "${_ENV_LIVE_PATHS_LIB_DIR}/config_loader.sh"
        config_wake_stop_file "$1/kanban.cfg"
    )
}

# _elp_refuse NAME VALUE ROOT WANTED CALLER ARG...: print the
# env.live_path_mismatch refusal; WANTED says how VALUE fails the rule
# ("not inside that root").
_elp_refuse() {
    local _elp_name="$1" _elp_value="$2" _elp_root="$3" _elp_wanted="$4" _elp_caller="$5"
    shift 5
    local _elp_sandbox_run="${_ENV_LIVE_PATHS_LIB_DIR%/*}/sandbox-run.sh" _elp_command="bash" _elp_dir _elp_arg
    local _elp_remedy _elp_label="this script"
    if [[ -n "${_elp_caller}" && -f "${_elp_caller}" ]] && path_abs_dir_into _elp_dir "${_elp_caller}" 2>/dev/null; then
        _elp_command+=" $(printf '%q' "${_elp_dir%/}/${_elp_caller##*/}")"
        _elp_label="${_elp_caller##*/}"
        for _elp_arg in "$@"; do
            _elp_command+=" $(printf '%q' "${_elp_arg}")"
        done
    fi
    printf -v _elp_sandbox_run '%q' "${_elp_sandbox_run}"
    if [[ -f "${_elp_root}/${_ENV_LIVE_PATHS_SANDBOX_MARKER}" ]]; then
        _elp_remedy="${_elp_sandbox_run} --root $(printf '%q' "${_elp_root}") -- ${_elp_command}"
    else
        _elp_remedy="S=\"\$(${_elp_sandbox_run} --new)\" && ${_elp_sandbox_run} --root \"\$S\" -- ${_elp_command}"
    fi
    # shellcheck source=error_contract.sh
    declare -F pgai_emit_error_contract >/dev/null 2>&1 || source "${_ENV_LIVE_PATHS_LIB_DIR}/error_contract.sh"
    (
        unset PGAI_PROJECT_NAME
        pgai_emit_error_contract "env.live_path_mismatch" \
            "${_elp_label} refused: its kanban root is ${_elp_root}, but ${_elp_name} is ${_elp_value}, which is ${_elp_wanted}. A root and a live path that disagree are a half-built sandbox: the script would act on another install than the one named. Nothing was read or written." \
            "${_elp_remedy}"
    )
}

env_live_paths_check() {
    local _elp_root="$1" _elp_caller="$2" _elp_name _elp_value _elp_wanted _elp_temp _elp_expected _elp_line
    shift 2
    local -a _elp_names=()
    while [[ $# -gt 0 && "$1" != "--" ]]; do
        _elp_names+=("$1")
        shift
    done
    [[ $# -gt 0 ]] && shift
    for _elp_name in "${_elp_names[@]}"; do
        _elp_value="${!_elp_name:-}"
        [[ -n "${_elp_value}" ]] || continue
        case "${_elp_name}" in
            PP_TEMP_DIR)
                _elp_temp="$(_elp_temp_root "${_elp_root}")"
                _elp_within "${_elp_value}" "${_elp_temp}" && continue
                while IFS= read -r _elp_line; do
                    [[ -n "${_elp_line}" ]] && _elp_same "${_elp_value}" "${_elp_line}" && continue 2
                done < <(_elp_registered_temp_dirs "${_elp_root}" "${_elp_temp}")
                _elp_wanted="neither inside the temp root that root resolves (${_elp_temp}) nor the temp_dir of a project registered there"
                ;;
            STOP_FILE)
                _elp_expected="$(_elp_stop_file "${_elp_root}")"
                [[ -n "${_elp_expected}" ]] && _elp_same "${_elp_value}" "${_elp_expected}" && continue
                _elp_wanted="not the stop file that root's kanban.cfg gives (${_elp_expected:-none: its [wake] stop_file is blank})"
                ;;
            *)
                _elp_within "${_elp_value}" "${_elp_root}" && continue
                _elp_wanted="not inside that root"
                ;;
        esac
        _elp_refuse "${_elp_name}" "${_elp_value}" "${_elp_root}" "${_elp_wanted}" "${_elp_caller}" "$@"
        # BLOCK-WORTHY (docs/blocking-site-census.md): a script whose root and
        # inherited live path disagree is about to act on another install than
        # the one it was started with.
        # CENSUS-ANCHOR: env-live-paths-01
        return 1
    done
    return 0
}
