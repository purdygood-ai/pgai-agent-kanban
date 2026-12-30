#!/usr/bin/env bash
# team/scripts/lib/container_common.sh
#
# Helpers the container lifecycle scripts (container-up.sh, container-down.sh,
# container-status.sh) share. Source it after the script has sourced its
# engine and ops libraries:
#
#   source "${_SCRIPT_DIR}/lib/container_common.sh"
#
#   container_first_line FILE  -- the first non-blank line of FILE (empty
#                                 when none).
#   container_kv_get KEY TEXT  -- the value of the first "KEY=value" line in
#                                 TEXT.
#   container_query_state      -- inspects container ${NAME} into
#                                 ${_WORK}/inspect.{out,err,rc} and sets
#                                 _STATE (running|stopped|absent),
#                                 _STATE_IMAGE and _STATE_ROOT (the kanban
#                                 root the container was started for, empty
#                                 when it names none). A failed query that is
#                                 not "no such container" is refused through
#                                 the caller's _refuse_engine; a container
#                                 started for another kanban root that exists
#                                 on the host (not the same directory as
#                                 ${_KANBAN_ROOT}, a symlink to it counting
#                                 as the same) through its _refuse_other_root.
#   container_other_root_message OTHER_ROOT
#                              -- the message of that refusal.
#   container_other_root_remedy
#                              -- its remedy: this command again with a
#                                 container name of this install's own.
#
# container_query_state reads the caller's ENGINE, NAME, _WORK, _MODULE and
# _KANBAN_ROOT, and calls its pgai_docker (lib/docker_use.sh), pp_run_ops
# (lib/pp_run_ops.sh), _refuse_engine WHAT DETAIL REMEDY and
# _refuse_other_root OTHER_ROOT, which each script defines with its own
# error key and census anchor.

container_first_line() {
    [[ -r "$1" ]] || return 0
    local line
    while IFS= read -r line || [[ -n "${line}" ]]; do
        [[ -n "${line//[[:space:]]/}" ]] && { printf '%s\n' "${line}"; return 0; }
    done < "$1"
    return 0
}

container_kv_get() {
    local key="$1" line
    while IFS= read -r line; do
        if [[ "${line}" == "${key}="* ]]; then
            printf '%s\n' "${line#"${key}="}"
            return 0
        fi
    done <<< "$2"
    return 0
}

container_query_state() {
    local rc=0 prc=0 parsed
    pgai_docker "${ENGINE}" container inspect "${NAME}" \
        >"${_WORK}/inspect.out" 2>"${_WORK}/inspect.err" || rc=$?
    printf '%s\n' "${rc}" > "${_WORK}/inspect.rc"
    parsed="$(pp_run_ops "${_MODULE}" container-state --name "${NAME}" --input "${_WORK}/inspect.out" \
        --exit-code "${rc}" --stderr-file "${_WORK}/inspect.err" 2>"${_WORK}/state.err")" || prc=$?
    if [[ "${prc}" -ne 0 && "${prc}" -ne 3 ]]; then
        _refuse_engine "the state query for container '${NAME}'" \
            "$(container_first_line "${_WORK}/state.err")" "$(printf '%q info' "${ENGINE}")"
    fi
    _STATE="$(container_kv_get state "${parsed}")"
    _STATE_IMAGE="$(container_kv_get image "${parsed}")"
    _STATE_ROOT="$(container_kv_get kanban_root "${parsed}")"
    # A container started for another install's root is that install's,
    # whatever its name: nothing here may start, stop or attach to it. A
    # root it names that is not on the host cannot be told apart, so it is
    # handled as before.
    if [[ "${_STATE}" != "absent" && -n "${_STATE_ROOT}" && -d "${_STATE_ROOT}" ]] \
        && ! [[ "${_STATE_ROOT}" -ef "${_KANBAN_ROOT}" ]]; then
        _refuse_other_root "${_STATE_ROOT}"
    fi
}

container_other_root_message() {
    printf '%s refused: container %s was started for another kanban root, %s, not for this one, %s, so it is that install'"'"'s container: nothing was started, stopped or attached to in it. Give this install a container name of its own: set [docker] container_name in %s, or pass --name.\n' \
        "${_SCRIPT_NAME}" "'${NAME}'" "${1}" "${_KANBAN_ROOT}" "${_KANBAN_ROOT}/kanban.cfg"
}

container_other_root_remedy() {
    local own_name base
    base="$(basename "${_KANBAN_ROOT}")"
    own_name="${NAME}-${base//[^A-Za-z0-9_.-]/-}"
    printf '%q' "${_SCRIPT_PATH}"
    printf ' %q' ${_ORIGINAL_ARGS[@]+"${_ORIGINAL_ARGS[@]}"} --name "${own_name}"
    printf '\n'
}
