#!/usr/bin/env bash
# team/scripts/lib/kanban_root_option.sh
#
# The check every --kanban-root parser shares: the option needs a directory
# after it, and a word starting with `-` is never one. Without the check, a
# command line such as `--kanban-root --dry-run` hands `--dry-run` to the
# root resolver as the directory, and `realpath` then reads it as one of its
# own options.
#
# Sourcing this file defines functions and nothing else. It needs only bash;
# error_contract.sh is loaded from beside this file when a refusal is
# printed, so a parser may call it before any kanban root is known.
#
# kanban_root_option_problem ARG...
#     Scans ARG... up to a bare `--` for the first --kanban-root with no
#     usable value: `--kanban-root` with nothing after it, followed by an
#     empty word or a word starting with `-`, or `--kanban-root=` with an
#     empty value or one starting with `-`. Status 0 when it finds one, 1
#     when every --kanban-root names a directory (or there is none).
#
# kanban_root_option_refuse COMMAND ARG...
#     Prints the dual-channel refusal (kanban_root.needs_directory) on
#     stderr for the first problem kanban_root_option_problem finds in
#     ARG...: the message names the word the option got, and the remedy is
#     COMMAND re-run with every bad --kanban-root naming the default install
#     location ($HOME/pgai_agent_kanban); a bad value that starts with `-`
#     is kept after it as the operator's next option, an empty one is
#     dropped, and every other word is kept as given.
#     Nothing is recorded in a project's refusal ledger: no root is known
#     yet. Status 0 once printed, 1 (printing nothing) when ARG... holds no
#     problem. The caller stops itself (exit or return 1) after it.
#
# Example, at a script's top level:
#     if kanban_root_option_problem "$@"; then
#         kanban_root_option_refuse "$0" "$@"
#         exit 1
#     fi

_KANBAN_ROOT_OPTION_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_KANBAN_ROOT_OPTION_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _KANBAN_ROOT_OPTION_LIB_DIR="."
# Absolute when the path helpers are loaded, so a later `cd` cannot lose it.
if declare -F path_abs_dir_into >/dev/null 2>&1; then
    path_abs_dir_into _KANBAN_ROOT_OPTION_LIB_DIR "${BASH_SOURCE[0]}" 2>/dev/null || true
fi

# _kanban_root_option_bad VALUE: status 0 when VALUE cannot name a directory.
_kanban_root_option_bad() {
    [[ -z "${1}" || "${1}" == -* ]]
}

kanban_root_option_problem() {
    local _kro_arg _kro_want=""
    for _kro_arg in "$@"; do
        if [[ -n "${_kro_want}" ]]; then
            _kanban_root_option_bad "${_kro_arg}" && return 0
            _kro_want=""
            continue
        fi
        case "${_kro_arg}" in
            --) return 1 ;;
            --kanban-root) _kro_want=1 ;;
            --kanban-root=*) _kanban_root_option_bad "${_kro_arg#--kanban-root=}" && return 0 ;;
        esac
    done
    # A --kanban-root that is the last word has nothing after it.
    [[ -n "${_kro_want}" ]]
}

# _kanban_root_option_note VALUE: record the first bad value kanban_root_option_refuse
# meets (in its _kro_kind and _kro_got locals, which bash's dynamic scope exposes here).
_kanban_root_option_note() {
    [[ -z "${_kro_kind}" ]] || return 0
    _kro_got="${1}"
    if [[ -z "${1}" ]]; then _kro_kind="empty"; else _kro_kind="option"; fi
}

kanban_root_option_refuse() {
    local _kro_command="${1:-}"
    shift || true
    kanban_root_option_problem "$@" || return 1

    local _kro_default="${HOME:-/home/op}/pgai_agent_kanban"
    local _kro_fixed _kro_got="" _kro_kind="" _kro_want="" _kro_rest="" _kro_arg _kro_value
    printf -v _kro_fixed '%q' "${_kro_command:-$0}"
    printf -v _kro_value '%q' "${_kro_default}"
    for _kro_arg in "$@"; do
        if [[ -n "${_kro_rest}" ]]; then
            _kro_fixed+=" $(printf '%q' "${_kro_arg}")"
            continue
        fi
        if [[ -n "${_kro_want}" ]]; then
            _kro_want=""
            if ! _kanban_root_option_bad "${_kro_arg}"; then
                _kro_fixed+=" --kanban-root $(printf '%q' "${_kro_arg}")"
                continue
            fi
            _kanban_root_option_note "${_kro_arg}"
            _kro_fixed+=" --kanban-root ${_kro_value}"
            # An option-shaped word is the operator's next option: keep it. An empty word is dropped.
            [[ -z "${_kro_arg}" ]] || _kro_fixed+=" $(printf '%q' "${_kro_arg}")"
            [[ "${_kro_arg}" != "--" ]] || _kro_rest=1
            continue
        fi
        case "${_kro_arg}" in
            --)
                _kro_rest=1
                _kro_fixed+=" --"
                ;;
            --kanban-root) _kro_want=1 ;;
            --kanban-root=*)
                _kro_arg="${_kro_arg#--kanban-root=}"
                if _kanban_root_option_bad "${_kro_arg}"; then
                    _kanban_root_option_note "${_kro_arg}"
                    _kro_fixed+=" --kanban-root ${_kro_value}"
                    # As above: an option-shaped value is kept as the operator's next option.
                    [[ -z "${_kro_arg}" ]] || _kro_fixed+=" $(printf '%q' "${_kro_arg}")"
                    [[ "${_kro_arg}" != "--" ]] || _kro_rest=1
                else
                    _kro_fixed+=" $(printf '%q' "--kanban-root=${_kro_arg}")"
                fi
                ;;
            *) _kro_fixed+=" $(printf '%q' "${_kro_arg}")" ;;
        esac
    done
    if [[ -n "${_kro_want}" ]]; then
        [[ -n "${_kro_kind}" ]] || _kro_kind="missing"
        _kro_fixed+=" --kanban-root ${_kro_value}"
    fi

    local _kro_message
    if [[ "${_kro_kind}" == "missing" ]]; then
        _kro_message="--kanban-root needs a directory, but nothing followed it."
    elif [[ "${_kro_kind}" == "empty" ]]; then
        _kro_message="--kanban-root needs a directory, but it got an empty value."
    else
        _kro_message="--kanban-root needs a directory, but it got '${_kro_got}', which starts with '-'"
        _kro_message+=" and is read as an option, never as a directory."
    fi
    _kro_message+=" Nothing was run. The remedy names the default install location, ${_kro_default};"
    _kro_message+=" name your install's directory instead if it lives elsewhere."

    (
        unset PGAI_PROJECT_NAME
        # shellcheck source=error_contract.sh
        source "${_KANBAN_ROOT_OPTION_LIB_DIR}/error_contract.sh"
        pgai_emit_error_contract "kanban_root.needs_directory" "${_kro_message}" "${_kro_fixed}"
    )
    return 0
}
