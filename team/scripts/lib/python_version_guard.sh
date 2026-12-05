#!/usr/bin/env bash
# team/scripts/lib/python_version_guard.sh
#
# The kanban's Python 3.12+ check. Source it; sourcing defines the functions
# below and nothing else.
#
# Users: the wake bootstrap (wake_bootstrap.sh, after shell-env, so the
# interpreter shell-env selects is the one checked), and every other cron
# entry point before its first Python call -- the OVERWATCH sweep
# (overwatch-sweep.sh), cleanup/cleanup.sh and cleanup/cleanup_logs.sh. Those
# three run with PGAI_AGENT_KANBAN_ROOT_PATH preset by the crontab and source
# that root's shell-env (lib/env_bootstrap.sh), so their interpreter is the
# first python3 on the PATH shell-env leaves: one shell-env puts first, else
# the crontab PATH line's, whose first folder the crontab installers
# (install-crontab.sh, and install.sh for scripts/cron-suggested.txt) resolve
# with pgai_python_dir, and which upgrade.sh checks and repairs
# (lib/crontab_python_path.sh).
# pp_run_ops (lib/pp_run_ops.sh) runs pgai_python_command_check before every
# module it runs, so an operator verb refuses rather than tracebacks.
#
#   pgai_python_version_found
#       Prints the X.Y.Z of the python3 on PATH and returns 0 when it is
#       3.12 or newer, 1 otherwise. Nothing on stderr. The version is read
#       from `python3 --version` ("Python X.Y.Z", a suffix such as "rc1" or
#       "+" after Z ignored); no python3 on PATH, or output with no X.Y.Z in
#       it, reads as 0.0.0.
#
#   pgai_python_version_check
#       Returns 0 when the python3 on PATH is 3.12 or newer. Otherwise
#       prints on stderr the line
#         FATAL: pgai-agent-kanban requires Python 3.12+. Found: X.Y.Z.
#       then the dual-channel refusal (error key
#       python_version_guard.too_old, a message, and a remedy that reinstalls
#       the crontab from a shell whose python3 is 3.12+), records one
#       operator inbox entry, and returns 1; the caller exits. The inbox
#       entry is written --once (one open entry however often the check
#       fails) by the first python3.N (N >= 12) found on PATH, since the
#       python3 that failed cannot run the inbox module; with none, the
#       refusal says no entry was written. The old python3 is run for
#       nothing but --version. A python3 that passes is remembered by path
#       (_PGAI_PYTHON_VERSION_OK, not exported) for the checks below.
#
#   pgai_python_command_check <what>
#       The check for a command an operator runs from a shell. Returns 0
#       when the python3 on PATH is 3.12 or newer, when python3 is a shell
#       function, or when no python3 or no X.Y.Z version is found (that
#       python3, or the shell, then reports for itself). Otherwise prints
#       the dual-channel refusal on stderr -- error key
#       python_version_guard.too_old, a message naming the python3's path,
#       its version and <what> (the module that did not run), and a remedy
#       that puts a 3.12+ python3 first on PATH -- and returns 1, having
#       run that python3 for nothing but --version. No ledger or inbox entry
#       is written: the operator is at the shell reading the refusal. No
#       python3 is started when the one on PATH is the same file as a
#       python3.N (N >= 12) in its own folder -- how a virtualenv or a
#       distribution install lays it out -- or when its path already passed
#       in this shell; otherwise its --version is read.
#
#   pgai_python_dir
#       Prints the absolute folder holding the python3 on PATH (as PATH names
#       it, not symlink-resolved, so a virtualenv's bin folder stays the
#       venv's) and returns 0 when that python3 is 3.12 or newer. Otherwise
#       prints nothing on stdout, prints the FATAL line above on stderr (no
#       refusal block, no inbox entry: it is a probe) and returns 1.

# This file's directory, resolved once at load (the refusal path sources its
# neighbours lazily). Parameter expansion only: no helper is defined yet.
_PGAI_PYTHON_GUARD_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_PGAI_PYTHON_GUARD_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _PGAI_PYTHON_GUARD_LIB_DIR="."
_PGAI_PYTHON_GUARD_LIB_DIR="$(cd -- "${_PGAI_PYTHON_GUARD_LIB_DIR}" 2>/dev/null && pwd)" || _PGAI_PYTHON_GUARD_LIB_DIR=""

pgai_python_version_found() {
    local ver="0.0.0" maj=0 min=0
    if [[ "$(python3 --version 2>&1)" =~ ([0-9]+)\.([0-9]+)\.([0-9]+) ]]; then
        maj="${BASH_REMATCH[1]}"
        min="${BASH_REMATCH[2]}"
        ver="${maj}.${min}.${BASH_REMATCH[3]}"
    fi
    printf '%s\n' "$ver"
    (( 10#$maj > 3 || (10#$maj == 3 && 10#$min >= 12) ))
}

pgai_python_version_check() {
    local ver
    if ver="$(pgai_python_version_found)"; then
        _PGAI_PYTHON_VERSION_OK="$(type -P python3 2>/dev/null)"
        return 0
    fi
    echo "FATAL: pgai-agent-kanban requires Python 3.12+. Found: ${ver}." >&2
    # A subshell: the refusal redefines python3 for the inbox write alone.
    ( _pgai_python_version_refusal "$ver" )
    # BLOCK-WORTHY (docs/blocking-site-census.md): every caller runs package
    # Python next, which an older interpreter fails on import part-way
    # through its work; the caller exits on this return instead.
    # CENSUS-ANCHOR: python-version-guard-01
    return 1
}

pgai_python_command_check() {
    local what="${1:-the command}" bin ver
    declare -F python3 >/dev/null 2>&1 && return 0
    bin="$(type -P python3 2>/dev/null)" || return 0
    [[ -n "$bin" && "$bin" == "${_PGAI_PYTHON_VERSION_OK:-}" ]] && return 0
    # A python3 that is its folder's python3.N (N >= 12) passes unstarted:
    # this check runs before every module, often in a fresh subshell.
    local n sibling
    for (( n = 12; n <= 29; n++ )); do
        sibling="${bin%/*}/python3.${n}"
        if [[ -e "$sibling" && "$bin" -ef "$sibling" ]]; then
            _PGAI_PYTHON_VERSION_OK="$bin"
            return 0
        fi
    done
    if ver="$(pgai_python_version_found)"; then
        _PGAI_PYTHON_VERSION_OK="$bin"
        return 0
    fi
    [[ "$ver" == "0.0.0" ]] && return 0
    # A subshell: the refusal sources the emitter and reads PATH alone.
    ( _pgai_python_command_refusal "$bin" "$ver" "$what" )
    # BLOCK-WORTHY (docs/blocking-site-census.md): the module would import
    # package code an older interpreter cannot parse and end in a traceback;
    # the caller returns this status instead of running it.
    # CENSUS-ANCHOR: python-version-guard-02
    return 1
}

pgai_python_dir() {
    local bin ver
    bin="$(type -P python3 2>/dev/null)" || bin=""
    if ! ver="$(pgai_python_version_found)"; then
        echo "FATAL: pgai-agent-kanban requires Python 3.12+. Found: ${ver}." >&2
        return 1
    fi
    [[ -n "$bin" ]] || return 1
    # A relative PATH entry is made absolute; cd -L keeps symlinked names.
    (cd -L -- "$(dirname -- "$bin")" && pwd -L)
}

# _pgai_python_modern_interpreter
#   Prints the first python3.N (N from 12 to 29) on PATH, folders in PATH
#   order, or nothing and returns 1.
_pgai_python_modern_interpreter() {
    local dir n candidate
    local IFS=':'
    for dir in $PATH; do
        [[ -n "$dir" ]] || continue
        for (( n = 29; n >= 12; n-- )); do
            candidate="${dir}/python3.${n}"
            if [[ -f "$candidate" && -x "$candidate" ]]; then
                printf '%s\n' "$candidate"
                return 0
            fi
        done
    done
    return 1
}

# _pgai_python_command_refusal <python3_path> <found_version> <what>
#   The refusal block pgai_python_command_check prints, through the shared
#   formatter (no refusal-ledger record: the ledger itself runs through
#   pp_run_ops on this same python3). Run it in a subshell.
_pgai_python_command_refusal() {
    local bin="$1" ver="$2" what="$3" lib="${_PGAI_PYTHON_GUARD_LIB_DIR}"
    local modern venv="${HOME:-~}/.venvs/pgai-agent-kanban" found
    if modern="$(_pgai_python_modern_interpreter)"; then
        found="${modern} is on this PATH: the remedy makes a virtualenv from it whose python3 leads PATH."
    else
        modern="python3.12"
        found="No python3.12 or newer is on this PATH: install Python 3.12, then run the remedy."
    fi
    local shell_env="the kanban root's shell-env"
    [[ -z "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" ]] || shell_env="${PGAI_AGENT_KANBAN_ROOT_PATH}/shell-env"
    local message="The python3 first on this PATH, ${bin}, is ${ver}; pgai-agent-kanban needs Python 3.12 or newer, so ${what} stopped before importing any kanban module. Put a 3.12+ python3 first on PATH, in this shell or in ${shell_env} (every kanban command sources its root's shell-env, however the root was named), and run the command again. ${found}"
    local remedy
    remedy="$(printf '%q' "$modern") -m venv $(printf '%q' "$venv") && export PATH=$(printf '%q' "${venv}/bin"):\"\$PATH\""
    if [[ -n "$lib" && -f "${lib}/error_contract.sh" ]]; then
        # shellcheck source=error_contract.sh
        declare -F pgai_format_error_contract >/dev/null 2>&1 || source "${lib}/error_contract.sh"
    fi
    local block
    if declare -F pgai_format_error_contract >/dev/null 2>&1 \
        && block="$(pgai_format_error_contract "python_version_guard.too_old" "$message" "$remedy")"; then
        printf '%s\n' "$block" >&2
    else
        # A partial copy of this folder without the emitter: the message alone.
        printf 'python_version_guard: %s\n' "$message" >&2
    fi
}

# _pgai_python_version_refusal <found_version>
#   The refusal block and the inbox entry pgai_python_version_check makes.
#   Run it in a subshell: it defines a python3 function.
_pgai_python_version_refusal() {
    local ver="$1" lib="${_PGAI_PYTHON_GUARD_LIB_DIR}"
    local root="${PGAI_AGENT_KANBAN_ROOT_PATH:-${KANBAN_ROOT:-}}"
    [[ -n "$root" || -z "$lib" ]] || root="${lib%/scripts/lib}"
    [[ -n "$lib" && -f "${lib}/error_contract.sh" && -f "${lib}/crontab_python_path.sh" ]] || return 0
    # shellcheck source=error_contract.sh
    declare -F pgai_emit_error_contract >/dev/null 2>&1 || source "${lib}/error_contract.sh"
    # shellcheck source=crontab_python_path.sh
    declare -F crontab_tier_header >/dev/null 2>&1 || source "${lib}/crontab_python_path.sh"

    local tier remedy
    tier="$("${PGAI_CRONTAB_CMD:-crontab}" -l 2>/dev/null | crontab_tier_header)" || tier=""
    remedy="$(crontab_python_remedy "$root" "${tier:-small}")"

    local modern="" project="" inbox_note=""
    # The refusal ledger and the inbox writer read the root from KANBAN_ROOT.
    [[ -n "$root" ]] && export KANBAN_ROOT="${KANBAN_ROOT:-$root}"
    if modern="$(_pgai_python_modern_interpreter)"; then
        # The inbox module, and the refusal ledger pgai_emit_error_contract
        # records into, run on this interpreter rather than the old python3.
        eval "python3() { $(printf '%q' "$modern") \"\$@\"; }"
        # shellcheck source=operator_inbox_notice.sh
        declare -F operator_inbox_notice >/dev/null 2>&1 || source "${lib}/operator_inbox_notice.sh"
        [[ -n "$root" ]] && project="$(operator_inbox_project "$root")"
    else
        # No interpreter can run the ledger or the inbox module: make the
        # ledger's python3 call fail quietly instead of running the old one.
        python3() { return 1; }
    fi

    pgai_emit_error_contract \
        "python_version_guard.too_old" \
        "The python3 on this PATH is ${ver}; pgai-agent-kanban needs Python 3.12 or newer, so this job stopped before its first Python call. Every kanban job sources its root's shell-env and then runs the first python3 on PATH: put a 3.12+ python3 first on the PATH ${root:+${root}/}shell-env sets, or reinstall the crontab from a shell whose python3 is 3.12+ so its PATH line leads with that folder." \
        "${remedy}" \
        "${project}"

    if [[ -z "$modern" ]]; then
        echo "python_version_guard: no operator inbox entry written: no python3.12 or newer is on this PATH (${PATH}) to run the inbox module." >&2
        return 0
    fi
    if [[ -z "$project" ]]; then
        echo "python_version_guard: no operator inbox entry written: no project directory under ${root:-the kanban root}/projects holds an inbox." >&2
        return 0
    fi
    if inbox_note="$(operator_inbox_notice "$root" "$project" "python-version" \
        "Scheduled kanban jobs on this host find python3 ${ver}, older than the Python 3.12 they need, so each one stops before it runs. Will you reinstall the crontab from a shell whose python3 is 3.12 or newer?" \
        "Every job that finds the old python3 exits at its first step on each firing, until shell-env or the crontab PATH line puts a 3.12+ python3 first." \
        "Run: ${remedy} -- then close this entry: $(printf '%q' "${root}/scripts/inbox.sh") --project ${project} close --id followed by this entry's INBOX ID.")"; then
        echo "python_version_guard: operator inbox entry ${inbox_note} in project ${project} records this refusal." >&2
    else
        echo "python_version_guard: ${inbox_note}" >&2
    fi
    return 0
}
