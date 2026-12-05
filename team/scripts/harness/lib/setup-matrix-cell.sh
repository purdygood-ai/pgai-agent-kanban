#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-cell.sh
#
# The cell framework behind harness/setup-matrix-check.sh: the cell
# registry, each cell's scratch layout and environment, the stub tools, and
# the probe runner with its output scan. A cell group (one or more rows of
# the setup table) lives in its own lib/setup-matrix-cells-<group>.sh, which
# registers its cells with setup_matrix_register_cell; the probe list lives
# in lib/setup-matrix-probes.sh.
#
# A cell's scratch folder
# -----------------------
#   <cell>/home/            HOME; the default kanban root is home/pgai_agent_kanban
#   <cell>/tmp/             the cell's temp root: TMPDIR and PGAI_AGENT_KANBAN_TEMP_DIR
#   <cell>/stubs/           first on the cell's PATH: crontab, claude, codex, docker,
#                           podman, and the tmux shim
#   <cell>/stub-logs/       one <tool>.log per stub, one line per call (the tmux
#                           shim keeps none)
#   <cell>/tmux/            the cell's own tmux server socket (tmux/default) and
#                           TMUX_TMPDIR
#   <cell>/crontab.table    the crontab stub's table
#   <cell>/probes/          one <NN>-<probe>.out per probe
#   <cell>/work/            scratch git repositories, intake files and the like
#
# A cell's environment
# --------------------
# Built from nothing (env -i), never inherited and pruned, so no root,
# project or task variable of the invoking shell reaches a cell:
#   PATH            <cell>/stubs, then the invoking PATH with every entry
#                   inside the invoking kanban root (PGAI_AGENT_KANBAN_ROOT_PATH,
#                   KANBAN_ROOT) and every git-guard folder left out, so
#                   nothing resolves from a live install
#   HOME USER LOGNAME SHELL LANG
#   TMPDIR PGAI_AGENT_KANBAN_TEMP_DIR       the cell's temp root
#   PGAI_AGENT_KANBAN_ROOT_PATH KANBAN_ROOT the cell's kanban root, both or
#                   neither (SETUP_MATRIX_CELL_EXPORT_ROOT=0 leaves both out)
#   PGAI_CRONTAB_CMD                        the crontab stub
#   TMUX_TMPDIR SETUP_MATRIX_TMUX_DIR       <cell>/tmux: the tmux shim's socket folder,
#                   and TMUX_TMPDIR as well, so even a tmux reached
#                   past the shim never addresses the invoking user's server
#   SETUP_MATRIX_STUB_LOG_DIR SETUP_MATRIX_CRONTAB_TABLE  read by the stubs
#   PGAI_AGENT_WAKE_ACTIVE PGAI_CONTAINER_TIER  carried as given, never cleared
#   SETUP_MATRIX_CELL_ENV_EXTRA[@]          NAME=VALUE words a cell adds
# A command runs as env -i <that environment> [SETUP_MATRIX_CELL_EXEC_WRAPPER[@]]
# <command>, from SETUP_MATRIX_CELL_CWD.
# PGAI_TASKS_DIR, PGAI_PROJECT_ROOT, PGAI_PROJECT_NAME, PP_TEMP_DIR,
# STOP_FILE, CLAUDE_CONFIG_DIR and TMUX are therefore absent in every cell.
#
# The cell's tmux server
# ----------------------
# stubs/tmux runs the host's tmux with -S on the socket <cell>/tmux/default,
# reached as /proc/self/fd/9/default through a descriptor the shim opens on
# <cell>/tmux: a cell folder is often deeper than the 107 bytes a unix
# socket path may hold. Every tmux call a probe makes, the dashboard's panes
# included, lands on that server and no other; setup_matrix_cell_end and the
# harness's exit stop it (setup_matrix_stop_cell_tmux).
#
# Public functions
# ----------------
#   setup_matrix_register_cell <name> <function> <setup text>
#   setup_matrix_cell_names               the registry, one name per line, in order
#   setup_matrix_cell_function <name>     the function a cell runs, or return 1
#   setup_matrix_cell_begin <name> <cell dir> <log file>
#   setup_matrix_cell_exec <command> [args...]   run in the cell's environment
#   setup_matrix_probe <probe> <expected exit> <command> [args...]
#   setup_matrix_assert <probe> <reason> <command> [args...]
#   setup_matrix_cell_skip <reason>        the cell does not run here; its line reads SKIPPED
#   setup_matrix_cell_end                  stub logs into the cell log; the cell's tmux
#                                          server and stray processes stopped
#   setup_matrix_stop_cell_tmux <cell dir> stop the cell's tmux server; prints one line
#   setup_matrix_stop_cell_processes <cell dir>  that, then SIGTERM to the cell's processes
#
# How a cell changes the way its probes run (each reset by
# setup_matrix_cell_begin; a cell sets them before its first probe):
#   SETUP_MATRIX_CELL_EXEC_WRAPPER[@]  words run in front of every command, inside
#                   the cell's environment (a cell's own launcher, say)
#   SETUP_MATRIX_CELL_ARGV_FILTER      a function name; setup_matrix_probe calls it
#                   with the probe's command, and runs (and logs) the words it
#                   leaves in SETUP_MATRIX_CELL_ARGV instead
#   SETUP_MATRIX_CELL_SCAN_PATTERNS[@] extended regexes a probe's output may not
#                   match either; checked before the exit code, so the reason
#                   names the match even when the command also exited non-zero
#
# State a probe leaves for the caller: SETUP_MATRIX_FAIL_PROBE and
# SETUP_MATRIX_FAIL_EXIT name the first failing probe of the current cell;
# SETUP_MATRIX_SKIP_REASON is set when the cell called setup_matrix_cell_skip.
#
# Test seam: PGAI_SETUP_MATRIX_EXTRA_STUBS names a folder whose executables
# are copied into every cell's stubs/ after the harness's own, replacing a
# stub of the same name (a test seeds a failing probe this way).

[[ -n "${_SETUP_MATRIX_CELL_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_CELL_SH_LOADED=1

# Seconds one probe may run before it is stopped (exit 124).
SETUP_MATRIX_PROBE_TIMEOUT=900

# Output a passing probe may not hold, one extended regex per entry.
SETUP_MATRIX_SCAN_PATTERNS=(
    'Traceback'
    'unbound variable'
    'command not found'
    'No such file or directory'
    '/dev/tty'
)

SETUP_MATRIX_CELL_NAMES=()
declare -A SETUP_MATRIX_CELL_FUNCTIONS=()
declare -A SETUP_MATRIX_CELL_SETUPS=()

setup_matrix_register_cell() {
    local name="$1" fn="$2" setup="$3"
    SETUP_MATRIX_CELL_NAMES+=("$name")
    SETUP_MATRIX_CELL_FUNCTIONS["$name"]="$fn"
    SETUP_MATRIX_CELL_SETUPS["$name"]="$setup"
}

setup_matrix_cell_names() {
    printf '%s\n' "${SETUP_MATRIX_CELL_NAMES[@]}"
}

setup_matrix_cell_function() {
    [[ -n "${SETUP_MATRIX_CELL_FUNCTIONS[$1]:-}" ]] || return 1
    printf '%s\n' "${SETUP_MATRIX_CELL_FUNCTIONS[$1]}"
}

# The invoking PATH without the invoking kanban root's folders or any
# git-guard folder: a cell resolves its tools from the host and its stubs,
# never from a live install.
_setup_matrix_host_path() {
    local entry out="" live_root
    local -a live_roots=()
    for live_root in "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" "${KANBAN_ROOT:-}"; do
        [[ -n "$live_root" ]] && live_roots+=("${live_root%/}")
    done
    local IFS=':'
    for entry in $PATH; do
        [[ -z "$entry" ]] && continue
        [[ "$entry" == */git-guard || "$entry" == */git-guard/ ]] && continue
        for live_root in "${live_roots[@]}"; do
            [[ "$entry" == "$live_root" || "$entry" == "$live_root"/* ]] && continue 2
        done
        [[ ":${out}:" == *":${entry}:"* ]] && continue
        out="${out:+${out}:}${entry}"
    done
    printf '%s\n' "$out"
}

# Writes the stub tools into $SETUP_MATRIX_CELL_STUBS. Each records one line
# per call in $SETUP_MATRIX_STUB_LOG_DIR/<tool>.log: "dispatch" for a call
# that would run a model, "query" for any other call, then its arguments.
_setup_matrix_write_stubs() {
    local stubs="$SETUP_MATRIX_CELL_STUBS"
    mkdir -p "$stubs"

    cat >"${stubs}/crontab" <<'STUB'
#!/usr/bin/env bash
# setup-matrix stub crontab: the table is a file inside the cell.
printf 'call %s\n' "$(printf '%q ' "$@")" >>"${SETUP_MATRIX_STUB_LOG_DIR}/crontab.log"
table="${SETUP_MATRIX_CRONTAB_TABLE:?}"
[[ "${1:-}" == "-u" ]] && shift 2
case "${1:-}" in
    -l) [[ -f "$table" ]] || { echo "no crontab for ${USER:-user}" >&2; exit 1; }; cat "$table" ;;
    -r) rm -f "$table" ;;
    -e) echo "crontab stub: -e is not supported in a setup-matrix cell" >&2; exit 1 ;;
    "" | -) cat >"$table" ;;
    *) cat -- "$1" >"$table" ;;
esac
STUB

    local tool
    for tool in claude codex; do
        cat >"${stubs}/${tool}" <<STUB
#!/usr/bin/env bash
# setup-matrix stub ${tool}: answers from canned text and never calls a model.
log="\${SETUP_MATRIX_STUB_LOG_DIR}/${tool}.log"
kind=query
for arg in "\$@"; do
    case "\$arg" in -p | --print | exec) kind=dispatch ;; esac
done
printf '%s %s\n' "\$kind" "\$(printf '%q ' "\$@")" >>"\$log"
case "\${1:-}" in
    --version | -v | -V) echo "0.0.0 (setup-matrix stub ${tool})"; exit 0 ;;
esac
# The login-status queries provider-status.sh asks: a cell's provider is
# logged in, as on a machine a wake can dispatch from.
case "\${1:-} \${2:-}" in
    "auth status") echo '{"loggedIn": true, "authMethod": "claude.ai"}'; exit 0 ;;
    "login status") echo "Logged in using ChatGPT"; exit 0 ;;
esac
if [[ "\$kind" == dispatch ]]; then
    echo '{"type":"result","subtype":"success","is_error":false,"result":"setup-matrix stub: no model was called","usage":{"input_tokens":0,"output_tokens":0,"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}'
fi
exit 0
STUB
    done

    for tool in docker podman; do
        cat >"${stubs}/${tool}" <<STUB
#!/usr/bin/env bash
# setup-matrix stub ${tool}: there is no container engine in a cell.
printf 'call %s\n' "\$(printf '%q ' "\$@")" >>"\${SETUP_MATRIX_STUB_LOG_DIR}/${tool}.log"
case "\${1:-}" in
    --version | version) echo "${tool} version 0.0.0 (setup-matrix stub)"; exit 0 ;;
esac
echo "${tool} stub: no container engine runs in a setup-matrix cell" >&2
exit 1
STUB
    done

    _setup_matrix_write_tmux_shim || return 1

    if [[ -n "${PGAI_SETUP_MATRIX_EXTRA_STUBS:-}" && -d "${PGAI_SETUP_MATRIX_EXTRA_STUBS}" ]]; then
        local extra
        for extra in "${PGAI_SETUP_MATRIX_EXTRA_STUBS%/}"/*; do
            [[ -f "$extra" && -x "$extra" ]] && cp -- "$extra" "${stubs}/"
        done
    fi
    chmod 0755 "${stubs}"/*
}

# The host's tmux, looked up on the PATH a cell inherits; empty when there is none.
_setup_matrix_host_tmux() {
    PATH="${SETUP_MATRIX_HOST_PATH:-$(_setup_matrix_host_path)}" command -v tmux 2>/dev/null || true
}

# Writes stubs/tmux: the host's tmux on the cell's own socket (see "The
# cell's tmux server" above), or, with no tmux on the host, a stub that says
# so and exits 127.
_setup_matrix_write_tmux_shim() {
    local real
    real="$(_setup_matrix_host_tmux)"
    if [[ -z "$real" ]]; then
        cat >"${SETUP_MATRIX_CELL_STUBS}/tmux" <<'STUB'
#!/usr/bin/env bash
echo "setup-matrix tmux shim: there is no tmux on the host PATH, so a cell cannot run the dashboard" >&2
exit 127
STUB
        return 0
    fi
    cat >"${SETUP_MATRIX_CELL_STUBS}/tmux" <<STUB
#!/usr/bin/env bash
# setup-matrix tmux shim: the host's tmux on the cell's own server socket,
# \${SETUP_MATRIX_TMUX_DIR}/default, reached through descriptor 9 so the
# path stays short whatever the cell folder's length.
dir="\${SETUP_MATRIX_TMUX_DIR:?setup-matrix tmux shim: SETUP_MATRIX_TMUX_DIR is not set}"
mkdir -p -m 0700 "\$dir" || exit 1
exec 9<"\$dir" || exit 1
exec $(printf '%q' "$real") -S /proc/self/fd/9/default "\$@"
STUB
}

# setup_matrix_cell_begin <name> <cell dir> <log file>
# Builds the cell's scratch layout, stubs and defaults, and records the
# environment a process inside the cell sees at the head of the cell log.
setup_matrix_cell_begin() {
    SETUP_MATRIX_CELL_NAME="$1"
    SETUP_MATRIX_CELL_DIR="$2"
    SETUP_MATRIX_CELL_LOG="$3"
    SETUP_MATRIX_FAIL_PROBE=""
    SETUP_MATRIX_FAIL_EXIT=""
    SETUP_MATRIX_SKIP_REASON=""
    _SETUP_MATRIX_PROBE_SEQ=0

    SETUP_MATRIX_CELL_HOME="${SETUP_MATRIX_CELL_DIR}/home"
    SETUP_MATRIX_CELL_TEMP="${SETUP_MATRIX_CELL_DIR}/tmp"
    SETUP_MATRIX_CELL_STUBS="${SETUP_MATRIX_CELL_DIR}/stubs"
    SETUP_MATRIX_STUB_LOG_DIR="${SETUP_MATRIX_CELL_DIR}/stub-logs"
    SETUP_MATRIX_CRONTAB_TABLE="${SETUP_MATRIX_CELL_DIR}/crontab.table"
    SETUP_MATRIX_CELL_PROBES="${SETUP_MATRIX_CELL_DIR}/probes"
    SETUP_MATRIX_CELL_WORK="${SETUP_MATRIX_CELL_DIR}/work"
    SETUP_MATRIX_TMUX_DIR="${SETUP_MATRIX_CELL_DIR}/tmux"
    # A cell may change these before its first probe.
    SETUP_MATRIX_CELL_ROOT="${SETUP_MATRIX_CELL_HOME}/pgai_agent_kanban"
    SETUP_MATRIX_CELL_EXPORT_ROOT=1
    SETUP_MATRIX_CELL_CWD="${SETUP_MATRIX_CELL_HOME}"
    SETUP_MATRIX_CELL_ENV_EXTRA=()
    SETUP_MATRIX_CELL_EXEC_WRAPPER=()
    SETUP_MATRIX_CELL_ARGV_FILTER=""
    SETUP_MATRIX_CELL_SCAN_PATTERNS=()

    mkdir -p "$SETUP_MATRIX_CELL_HOME" "$SETUP_MATRIX_CELL_TEMP" "$SETUP_MATRIX_STUB_LOG_DIR" \
        "$SETUP_MATRIX_CELL_PROBES" "$SETUP_MATRIX_CELL_WORK" "$(dirname "$SETUP_MATRIX_CELL_LOG")" || return 1
    : >"$SETUP_MATRIX_CELL_LOG" || return 1
    _setup_matrix_write_stubs || return 1
    # A user's machine has a git identity; the cell's lives in its own home.
    printf '[user]\n\tname = Setup Matrix\n\temail = setup-matrix@pgai.local\n[init]\n\tdefaultBranch = main\n' \
        >"${SETUP_MATRIX_CELL_HOME}/.gitconfig" || return 1

    {
        printf 'setup-matrix cell: %s (%s)\n' "$SETUP_MATRIX_CELL_NAME" "${SETUP_MATRIX_CELL_SETUPS[$SETUP_MATRIX_CELL_NAME]:-}"
        printf 'cell-scratch %s\n' "$SETUP_MATRIX_CELL_DIR"
    } >>"$SETUP_MATRIX_CELL_LOG"
}

# Records the environment a process inside the cell sees, as
# "cell-env NAME=value" lines in the cell log.
setup_matrix_cell_record_env() {
    local line
    while IFS= read -r line; do
        case "$line" in
            HOME=* | PATH=* | TMPDIR=* | PGAI_* | KANBAN_ROOT=* | SETUP_MATRIX_* | CLAUDE_* | PP_TEMP_DIR=* | \
                STOP_FILE=* | TMUX=* | TMUX_TMPDIR=*)
                printf 'cell-env %s\n' "$line" ;;
        esac
    done < <(setup_matrix_cell_exec env) >>"$SETUP_MATRIX_CELL_LOG"
}

# setup_matrix_cell_exec <command> [args...]
# Runs a command in the cell's environment from SETUP_MATRIX_CELL_CWD, behind
# SETUP_MATRIX_CELL_EXEC_WRAPPER, stopped after SETUP_MATRIX_PROBE_TIMEOUT seconds.
setup_matrix_cell_exec() {
    local -a cell_env=(
        "PATH=${SETUP_MATRIX_CELL_STUBS}:${SETUP_MATRIX_HOST_PATH:-$(_setup_matrix_host_path)}"
        "HOME=${SETUP_MATRIX_CELL_HOME}"
        "USER=${USER:-$(id -un)}"
        "LOGNAME=${LOGNAME:-${USER:-$(id -un)}}"
        "SHELL=/bin/bash"
        "LANG=${LANG:-C.UTF-8}"
        "TMPDIR=${SETUP_MATRIX_CELL_TEMP}"
        "PGAI_AGENT_KANBAN_TEMP_DIR=${SETUP_MATRIX_CELL_TEMP}"
        "PGAI_CRONTAB_CMD=${SETUP_MATRIX_CELL_STUBS}/crontab"
        "TMUX_TMPDIR=${SETUP_MATRIX_TMUX_DIR}"
        "SETUP_MATRIX_TMUX_DIR=${SETUP_MATRIX_TMUX_DIR}"
        "SETUP_MATRIX_STUB_LOG_DIR=${SETUP_MATRIX_STUB_LOG_DIR}"
        "SETUP_MATRIX_CRONTAB_TABLE=${SETUP_MATRIX_CRONTAB_TABLE}"
    )
    if [[ "$SETUP_MATRIX_CELL_EXPORT_ROOT" == 1 ]]; then
        cell_env+=("PGAI_AGENT_KANBAN_ROOT_PATH=${SETUP_MATRIX_CELL_ROOT}" "KANBAN_ROOT=${SETUP_MATRIX_CELL_ROOT}")
    fi
    [[ -n "${PGAI_AGENT_WAKE_ACTIVE+x}" ]] && cell_env+=("PGAI_AGENT_WAKE_ACTIVE=${PGAI_AGENT_WAKE_ACTIVE}")
    [[ -n "${PGAI_CONTAINER_TIER+x}" ]] && cell_env+=("PGAI_CONTAINER_TIER=${PGAI_CONTAINER_TIER}")
    cell_env+=(${SETUP_MATRIX_CELL_ENV_EXTRA[@]+"${SETUP_MATRIX_CELL_ENV_EXTRA[@]}"})
    (
        cd "$SETUP_MATRIX_CELL_CWD" || exit 1
        exec timeout --kill-after=10 "$SETUP_MATRIX_PROBE_TIMEOUT" env -i "${cell_env[@]}" \
            ${SETUP_MATRIX_CELL_EXEC_WRAPPER[@]+"${SETUP_MATRIX_CELL_EXEC_WRAPPER[@]}"} "$@"
    )
}

_setup_matrix_fail() {
    local probe="$1" code="$2" reason="$3"
    SETUP_MATRIX_FAIL_PROBE="$probe"
    SETUP_MATRIX_FAIL_EXIT="$code"
    printf -- '--- FAIL %s: %s\n' "$probe" "$reason" >>"$SETUP_MATRIX_CELL_LOG"
    return 1
}

# setup_matrix_probe <probe> <expected exit> <command> [args...]
# Runs one probe in the cell with standard input from /dev/null. It passes
# when no output line matches a SETUP_MATRIX_CELL_SCAN_PATTERNS entry, the
# exit code is the expected one and no output line matches a
# SETUP_MATRIX_SCAN_PATTERNS entry. Its output goes to the cell log and to
# <cell>/probes/<NN>-<probe>.out. With SETUP_MATRIX_CELL_ARGV_FILTER set the
# command run is the one that filter leaves in SETUP_MATRIX_CELL_ARGV.
setup_matrix_probe() {
    local probe="$1" want="$2"
    shift 2
    if [[ -n "${SETUP_MATRIX_CELL_ARGV_FILTER:-}" ]]; then
        SETUP_MATRIX_CELL_ARGV=()
        "$SETUP_MATRIX_CELL_ARGV_FILTER" "$@" || return 1
        set -- "${SETUP_MATRIX_CELL_ARGV[@]}"
    fi
    _SETUP_MATRIX_PROBE_SEQ=$((_SETUP_MATRIX_PROBE_SEQ + 1))
    local out
    out="${SETUP_MATRIX_CELL_PROBES}/$(printf '%02d' "$_SETUP_MATRIX_PROBE_SEQ")-${probe//[^A-Za-z0-9_.-]/_}.out"
    {
        printf '\n=== probe %s (expects exit %s)\n' "$probe" "$want"
        printf '$ %s\n' "$(printf '%q ' "$@")"
    } >>"$SETUP_MATRIX_CELL_LOG"

    local rc=0
    setup_matrix_cell_exec "$@" </dev/null >"$out" 2>&1 || rc=$?
    cat "$out" >>"$SETUP_MATRIX_CELL_LOG"
    printf -- '--- exit %s\n' "$rc" >>"$SETUP_MATRIX_CELL_LOG"

    local pattern hit
    for pattern in ${SETUP_MATRIX_CELL_SCAN_PATTERNS[@]+"${SETUP_MATRIX_CELL_SCAN_PATTERNS[@]}"}; do
        hit="$(grep -n -m1 -E -e "$pattern" "$out" 2>/dev/null || true)"
        if [[ -n "$hit" ]]; then
            _setup_matrix_fail "$probe" "$rc" "output line ${hit%%:*} matches '${pattern}': ${hit#*:}"
            return 1
        fi
    done
    if [[ "$rc" != "$want" ]]; then
        _setup_matrix_fail "$probe" "$rc" "exit ${rc}, expected ${want}"
        return 1
    fi
    for pattern in "${SETUP_MATRIX_SCAN_PATTERNS[@]}"; do
        hit="$(grep -n -m1 -E -e "$pattern" "$out" 2>/dev/null || true)"
        if [[ -n "$hit" ]]; then
            _setup_matrix_fail "$probe" "$rc" "output line ${hit%%:*} matches '${pattern}': ${hit#*:}"
            return 1
        fi
    done
    return 0
}

# setup_matrix_assert <probe> <reason> <command> [args...]
# An extra assertion run in the harness (not in the cell): it passes when
# the command exits 0, else fails as <probe> with <reason> and exit 1.
setup_matrix_assert() {
    local probe="$1" reason="$2"
    shift 2
    printf '\n=== assert %s\n' "$probe" >>"$SETUP_MATRIX_CELL_LOG"
    if "$@" >>"$SETUP_MATRIX_CELL_LOG" 2>&1; then
        printf -- '--- ok\n' >>"$SETUP_MATRIX_CELL_LOG"
        return 0
    fi
    _setup_matrix_fail "$probe" 1 "$reason"
}

# setup_matrix_cell_skip <reason>
# Records that the current cell does not run in this environment (the
# harness prints "SKIPPED <cell> :: <reason> :: <log>", counted neither
# passed nor failed). The cell function returns 0 straight after it.
setup_matrix_cell_skip() {
    SETUP_MATRIX_SKIP_REASON="$1"
    printf -- '--- SKIPPED: %s\n' "$1" >>"$SETUP_MATRIX_CELL_LOG"
    return 0
}

# setup_matrix_cell_end
# Appends each stub log to the cell log, stops the cell's tmux server (its
# "cell-tmux:" line goes to the cell log) and any process still running from
# the cell's scratch folder.
setup_matrix_cell_end() {
    local log
    for log in "${SETUP_MATRIX_STUB_LOG_DIR}"/*.log; do
        [[ -f "$log" ]] || continue
        printf '\n=== stub log %s\n' "$(basename "$log" .log)" >>"$SETUP_MATRIX_CELL_LOG"
        cat "$log" >>"$SETUP_MATRIX_CELL_LOG"
    done
    printf '\n=== cell teardown\n' >>"$SETUP_MATRIX_CELL_LOG"
    setup_matrix_stop_cell_tmux "$SETUP_MATRIX_CELL_DIR" >>"$SETUP_MATRIX_CELL_LOG" 2>&1
    setup_matrix_stop_cell_processes "$SETUP_MATRIX_CELL_DIR"
}

# _setup_matrix_cell_tmux <tmux> <cell dir> <tmux args...>
# One tmux command on the cell's own socket, from the harness side.
_setup_matrix_cell_tmux() {
    local real="$1" dir="$2"
    shift 2
    (exec 9<"${dir}/tmux" && exec "$real" -S /proc/self/fd/9/default "$@") </dev/null
}

# setup_matrix_stop_cell_tmux <cell dir>
# Stops the tmux server on the cell's own socket, addressed by -S alone, so
# the invoking user's TMUX and TMUX_TMPDIR are never consulted. Prints one
# line: "cell-tmux: no server" (no socket, or nothing listening on it),
# "cell-tmux: server stopped" or "cell-tmux: server still running".
setup_matrix_stop_cell_tmux() {
    local dir="${1:-}" real
    [[ -n "$dir" && -S "${dir}/tmux/default" ]] || { echo "cell-tmux: no server"; return 0; }
    real="$(_setup_matrix_host_tmux)"
    [[ -n "$real" ]] || { echo "cell-tmux: no server"; return 0; }
    if ! _setup_matrix_cell_tmux "$real" "$dir" list-sessions >/dev/null 2>&1; then
        echo "cell-tmux: no server"
        return 0
    fi
    _setup_matrix_cell_tmux "$real" "$dir" kill-server >/dev/null 2>&1 || true
    if _setup_matrix_cell_tmux "$real" "$dir" list-sessions >/dev/null 2>&1; then
        echo "cell-tmux: server still running"
    else
        echo "cell-tmux: server stopped"
    fi
    return 0
}

# setup_matrix_stop_cell_processes <cell dir>
# Stops the cell's tmux server, then sends SIGTERM to every process whose
# command line names the cell's folder, the calling shell excepted. Best
# effort, and always returns 0: a listed process may exit between ps and
# kill (the tmux server's panes do, once it stops), and that failed kill
# must not trip errexit in a caller such as an EXIT trap.
setup_matrix_stop_cell_processes() {
    local dir="$1" pid args
    [[ -n "$dir" ]] || return 0
    setup_matrix_stop_cell_tmux "$dir" >/dev/null 2>&1 || true
    while read -r pid args; do
        [[ "$pid" == "$$" || "$pid" == "${BASHPID:-}" ]] && continue
        if [[ "$args" == *"$dir"* ]]; then
            kill "$pid" 2>/dev/null || true
        fi
    done < <(ps -eo pid=,args= 2>/dev/null || true)
    return 0
}
