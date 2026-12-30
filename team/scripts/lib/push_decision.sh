#!/usr/bin/env bash
# team/scripts/lib/push_decision.sh
# Bash surface over the shared push-decision resolver
# (pgai_agent_kanban.lib.push_decision): whether an out-of-band push site
# may push a project's refs to its remote.
#
# Every out-of-band push site (CM push-watchdog.sh, OVERWATCH
# check-orphan-rc-branches.sh and check-push-lag.sh) asks pp_push_decision
# whether the project resolves. The rule lives in the Python module's
# docstring; in short, a project resolves only when it is registered in
# projects.cfg, its own project.cfg (or legacy PROJECT.cfg) exists, and that
# file names a dev_tree_path. An inherited PGAI_DEV_TREE_PATH is never
# consulted. The resolver answers "push" for an absent push_to_remote key;
# push-watchdog.sh and check-orphan-rc-branches.sh act on that answer, while
# check-push-lag.sh pushes only on an explicit push_to_remote = true. A
# push_to_remote that is neither true nor false is refused and answers
# "no-push".
#
# Source this file to get pp_push_decision:
#   source "$(dirname "${BASH_SOURCE[0]}")/push_decision.sh"
#
# pp_push_decision <project>
#   Requires KANBAN_ROOT. Always returns 0 and sets, in the caller's scope:
#     PP_PUSH_DECISION     push | no-push | unresolved
#     PP_PUSH_DEV_TREE     the project.cfg dev_tree_path ("" unless resolved)
#     PP_PUSH_CFG_FILE     the project config file read ("" when none)
#     PP_PUSH_MISSING      "" when resolved, else registration | project-cfg |
#                          dev-tree-path | resolver
#     PP_PUSH_STATUS_LINE  "" when resolved, else the one line to log:
#                          "skipped-unresolved-project: project '<name>': ..."
#     PP_PUSH_REFUSAL      "" unless push_to_remote was refused, then the
#                          refusal's message (naming the key, the value and
#                          the file), for a caller that reports it again
#   A site pushes only when PP_PUSH_DECISION is "push". "no-push" is the
#   push_to_remote = false posture (staged by design), and also the answer
#   for a push_to_remote that is neither true nor false ('True', 'on', 'yes'),
#   whose refusal (push_decision.push_to_remote.not_a_boolean, naming the
#   value and the file, with a runnable remedy that writes
#   push_to_remote = false) is printed on stderr and kept in PP_PUSH_REFUSAL.
#   "unresolved" means push nothing, contact no remote, and log
#   PP_PUSH_STATUS_LINE.
#
#   Fails closed: when KANBAN_ROOT is unset or the resolver cannot run or
#   answers with something unrecognised, the decision is "unresolved" with
#   PP_PUSH_MISSING=resolver -- never "push".
#
# pp_push_lag_setting <cfg_file>
#   Prints the config's [project] push_to_remote as check-push-lag.sh acts on
#   it: as written, with double quotes and whitespace removed (letter case
#   kept), or "unset" when the file or key is absent, the value is blank, or
#   the config reader (_pp_read_cfg_key, project_paths.sh) is not loaded. A
#   value that is present and neither true nor false ('True', 'on', 'yes')
#   is also refused dual-channel on stderr, naming the value and the file;
#   its remedy writes push_to_remote = false, the answer the check acted on,
#   and its message names push_to_remote = true as the value that pushes.
#   Always returns 0. The push-lag check pushes a lagging main or tag only
#   when this prints "true"; the release reads the same answer before it
#   says whether a push the remote refused is retried
#   (cm_release_push_lag_retry, cm/release_resolve.sh).

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_PP_PUSH_DECISION_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_PP_PUSH_DECISION_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _PP_PUSH_DECISION_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_PP_PUSH_DECISION_LIB_DIR}/path_builtins.sh"
path_dirname_into _PP_PUSH_DECISION_LIB_DIR "${BASH_SOURCE[0]}"
# shellcheck source=pp_run_ops.sh
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    source "${_PP_PUSH_DECISION_LIB_DIR}/pp_run_ops.sh"
fi
# shellcheck source=error_contract.sh
if ! declare -F pgai_emit_error_contract >/dev/null 2>&1; then
    source "${_PP_PUSH_DECISION_LIB_DIR}/error_contract.sh"
fi
unset _PP_PUSH_DECISION_LIB_DIR

pp_push_decision() {
    local _ppd_project="${1:-}"

    PP_PUSH_DECISION="unresolved"
    PP_PUSH_DEV_TREE=""
    PP_PUSH_CFG_FILE=""
    PP_PUSH_MISSING="resolver"
    PP_PUSH_REFUSAL=""
    PP_PUSH_STATUS_LINE="skipped-unresolved-project: project '${_ppd_project}': missing resolver: the push-decision resolver did not answer; nothing pushed and no remote contacted"

    if [[ -z "${KANBAN_ROOT:-}" ]]; then
        PP_PUSH_STATUS_LINE="skipped-unresolved-project: project '${_ppd_project}': missing resolver: KANBAN_ROOT is not set; nothing pushed and no remote contacted"
        return 0
    fi

    local _ppd_out="" _ppd_rc=0
    _ppd_out="$(pp_run_ops pgai_agent_kanban.lib.push_decision \
        --kanban-root "${KANBAN_ROOT}" --project "${_ppd_project}" 2>/dev/null)" || _ppd_rc=$?
    if (( _ppd_rc != 0 )); then
        PP_PUSH_STATUS_LINE="skipped-unresolved-project: project '${_ppd_project}': missing resolver: the push-decision resolver (pgai_agent_kanban.lib.push_decision) exited ${_ppd_rc}; nothing pushed and no remote contacted"
        return 0
    fi

    local _ppd_decision="" _ppd_dev_tree="" _ppd_cfg="" _ppd_missing="" _ppd_line=""
    local _ppd_error="" _ppd_message="" _ppd_remedy=""
    local _ppd_row _ppd_key _ppd_val
    while IFS= read -r _ppd_row; do
        # Split on the first '=' only; a value may itself contain '='.
        _ppd_key="${_ppd_row%%=*}"
        _ppd_val="${_ppd_row#*=}"
        case "${_ppd_key}" in
            decision)    _ppd_decision="${_ppd_val}" ;;
            dev_tree)    _ppd_dev_tree="${_ppd_val}" ;;
            cfg_file)    _ppd_cfg="${_ppd_val}" ;;
            missing)     _ppd_missing="${_ppd_val}" ;;
            status_line) _ppd_line="${_ppd_val}" ;;
            error)       _ppd_error="${_ppd_val}" ;;
            message)     _ppd_message="${_ppd_val}" ;;
            remedy)      _ppd_remedy="${_ppd_val}" ;;
        esac
    done <<< "${_ppd_out}"

    case "${_ppd_decision}" in
        push|no-push)
            # The resolver's own stderr is not shown, so a push_to_remote
            # it refused is printed again here, from its answer.
            if [[ -n "${_ppd_error}" ]]; then
                pgai_emit_error_contract "${_ppd_error}" "${_ppd_message}" "${_ppd_remedy}" || true
                _ppd_decision="no-push"
                PP_PUSH_REFUSAL="${_ppd_message}"
            fi
            PP_PUSH_DECISION="${_ppd_decision}"
            PP_PUSH_DEV_TREE="${_ppd_dev_tree}"
            PP_PUSH_CFG_FILE="${_ppd_cfg}"
            PP_PUSH_MISSING=""
            PP_PUSH_STATUS_LINE=""
            ;;
        unresolved)
            PP_PUSH_CFG_FILE="${_ppd_cfg}"
            PP_PUSH_MISSING="${_ppd_missing}"
            PP_PUSH_STATUS_LINE="${_ppd_line}"
            ;;
        *)
            # Unrecognised answer: keep the fail-closed defaults set above.
            ;;
    esac
    return 0
}

pp_push_lag_setting() {
    local _ppls_cfg="${1:-}" _ppls_raw=""
    if [[ -n "${_ppls_cfg}" && -f "${_ppls_cfg}" ]] && declare -F _pp_read_cfg_key >/dev/null 2>&1; then
        _ppls_raw="$(_pp_read_cfg_key "${_ppls_cfg}" project push_to_remote "")"
    fi
    _ppls_raw="${_ppls_raw//\"/}"
    _ppls_raw="${_ppls_raw//[[:space:]]/}"
    case "${_ppls_raw}" in
        ''|true|false) ;;
        *)
            # CONVERT (docs/blocking-site-census.md): a value that is neither
            # true nor false makes the push-lag check push nothing; the pass
            # goes on and the refusal names the value so the operator can
            # set the key to the spelling it means. The remedy writes the
            # answer the check acted on, never the wider one that pushes.
            # CENSUS-ANCHOR: push-decision-lag-setting-01
            pgai_emit_error_contract \
                "push_decision.push_to_remote.not_a_boolean" \
                "pp_push_lag_setting: [project] push_to_remote in ${_ppls_cfg} is '${_ppls_raw}', which is not an accepted value; it must be true or false ('True', 'on' and 'yes' are not accepted spellings), so the push-lag check pushes nothing for this project. To push, write push_to_remote = true instead." \
                "sed -i 's/^[[:space:]]*push_to_remote[[:space:]]*=.*/push_to_remote = false/' \"${_ppls_cfg}\"" \
                || true
            ;;
    esac
    printf '%s\n' "${_ppls_raw:-unset}"
}
