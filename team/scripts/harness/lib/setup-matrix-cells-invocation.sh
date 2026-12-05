#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-cells-invocation.sh
#
# The invocation cells of harness/setup-matrix-check.sh: how a command is
# started, rather than where the install lives.
#
#   root-option   No root variable is exported and the install's shell-env is
#                 removed after install.sh; every probe of the probe list whose
#                 command is a script of the install is given
#                 --kanban-root <root> right after the script's path. A probe
#                 whose output holds an unknown-argument or stray-positional
#                 refusal fails, whatever its exit code.
#   foreign-cwd   Every probe runs from a working directory holding a decoy
#                 pgai_agent_kanban/__init__.py that raises on import; a probe
#                 whose output holds the decoy's message (or a Traceback, as in
#                 every cell) fails. Then the probe list must pass.
#   no-terminal   install.sh and every probe run with no controlling terminal
#                 (setsid, a new session) and standard input closed; no
#                 pseudo-terminal is allocated for them. A first probe checks
#                 that /dev/tty cannot be opened and standard input is closed;
#                 the install log must hold no line containing /dev/tty. The
#                 probe list's dashboard probe still runs dashboard/create.sh
#                 through lib/setup-matrix-terminal.sh, which gives that one
#                 command a terminal of its own as in every cell.
#
# The refusal and decoy checks go through SETUP_MATRIX_CELL_SCAN_PATTERNS, so
# such a probe fails as itself (FAIL <cell> :: <probe> exit <code>) with the
# matching output line in the cell log.

[[ -n "${_SETUP_MATRIX_CELLS_INVOCATION_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_CELLS_INVOCATION_SH_LOADED=1

# Output that refuses an argument: "unknown argument", "Unknown option",
# "unexpected positional argument", "unrecognized arguments" (Python's
# argparse), an error key such as install_agents.unknown_argument, and the like.
SETUP_MATRIX_ARGUMENT_REFUSAL_PATTERN='([Uu]nknown|[Uu]nrecogni[sz]ed|[Uu]nexpected|[Ss]tray)[ _-]+([Pp]ositional[ _-]+)?([Aa]rgument|[Oo]ption|[Ff]lag|[Pp]arameter)'

# The text the foreign-cwd decoy raises with; the cell's scan pattern.
SETUP_MATRIX_DECOY_MARKER="setup-matrix decoy"

# ---------------------------------------------------------------------------
# root-option
# ---------------------------------------------------------------------------

# _setup_matrix_invocation_add_root_option <command> [args...]
# The probe's command with --kanban-root <root> placed right after its first
# word that names a file inside the cell's kanban root (the script a probe
# runs, also when it runs behind the terminal wrapper). A command naming no
# such file (the install, a scratch repository) is left as it is.
_setup_matrix_invocation_add_root_option() {
    local root="$SETUP_MATRIX_CELL_ROOT" word placed=0
    SETUP_MATRIX_CELL_ARGV=()
    for word in "$@"; do
        SETUP_MATRIX_CELL_ARGV+=("$word")
        if [[ "$placed" == 0 && "$word" == "${root}/"* && -f "$word" ]]; then
            SETUP_MATRIX_CELL_ARGV+=(--kanban-root "$root")
            placed=1
        fi
    done
}

# Whether the install holds no shell-env.
_setup_matrix_invocation_no_shell_env() {
    local file="${SETUP_MATRIX_CELL_ROOT}/shell-env"
    if [[ -e "$file" ]]; then
        echo "${file} exists"
        return 1
    fi
    echo "no shell-env in ${SETUP_MATRIX_CELL_ROOT}"
}

setup_matrix_cell_root_option() {
    SETUP_MATRIX_CELL_EXPORT_ROOT=0
    setup_matrix_cell_record_env

    setup_matrix_probe_install || return 1
    rm -f -- "${SETUP_MATRIX_CELL_ROOT}/shell-env"
    setup_matrix_assert no-shell-env "the install's shell-env could not be removed" \
        _setup_matrix_invocation_no_shell_env || return 1

    SETUP_MATRIX_CELL_ARGV_FILTER=_setup_matrix_invocation_add_root_option
    SETUP_MATRIX_CELL_SCAN_PATTERNS=("$SETUP_MATRIX_ARGUMENT_REFUSAL_PATTERN")
    setup_matrix_probe_list || return 1
}

# ---------------------------------------------------------------------------
# foreign-cwd
# ---------------------------------------------------------------------------

# _setup_matrix_invocation_write_decoy <folder>
# <folder>/pgai_agent_kanban/__init__.py, which raises on import naming itself.
_setup_matrix_invocation_write_decoy() {
    local folder="$1"
    mkdir -p "${folder}/pgai_agent_kanban" || return 1
    cat >"${folder}/pgai_agent_kanban/__init__.py" <<EOF
# A decoy package in a setup-matrix cell's working directory. A command that
# imports pgai_agent_kanban from its working directory, not from its install,
# reaches this file and fails.
raise ImportError(
    "${SETUP_MATRIX_DECOY_MARKER}: pgai_agent_kanban was imported from the working directory "
    "${folder}, not from the kanban install"
)
EOF
}

# _setup_matrix_invocation_decoy_raises <folder>
# The decoy <folder>/pgai_agent_kanban/__init__.py raises with its message when
# run -- what an import of it runs. (That a command importing pgai_agent_kanban
# from its working directory reaches the decoy is the harness's tests' to show;
# every kanban start of the package carries -P, which this check would not.)
_setup_matrix_invocation_decoy_raises() {
    local decoy="${1}/pgai_agent_kanban/__init__.py" out
    if out="$(python3 "$decoy" 2>&1)"; then
        echo "running ${decoy} did not raise"
        return 1
    fi
    printf '%s\n' "$out" | tail -n 1
    [[ "$out" == *"${SETUP_MATRIX_DECOY_MARKER}"* ]]
}

setup_matrix_cell_foreign_cwd() {
    local cwd="${SETUP_MATRIX_CELL_DIR}/foreign-cwd"
    _setup_matrix_invocation_write_decoy "$cwd" || return 1
    setup_matrix_assert decoy-raises "the decoy pgai_agent_kanban/__init__.py does not raise" \
        _setup_matrix_invocation_decoy_raises "$cwd" || return 1
    SETUP_MATRIX_CELL_CWD="$cwd"
    SETUP_MATRIX_CELL_SCAN_PATTERNS=("$SETUP_MATRIX_DECOY_MARKER")
    setup_matrix_cell_record_env

    setup_matrix_probe_install || return 1
    setup_matrix_probe_list || return 1
}

# ---------------------------------------------------------------------------
# no-terminal
# ---------------------------------------------------------------------------

# Run in the cell behind the no-terminal wrapper: exits 0 when /dev/tty
# cannot be opened and standard input is closed.
SETUP_MATRIX_NO_TERMINAL_CHECK='
if { exec 3<>/dev/tty; } 2>/dev/null; then
    echo "a controlling terminal is open"
    exit 1
fi
if [[ -e /proc/$$/fd/0 ]]; then
    echo "standard input is open"
    exit 1
fi
echo "no controlling terminal; standard input closed"'

# Whether a probe's output (the install log) holds no line naming /dev/tty.
_setup_matrix_invocation_no_tty_line() {
    if grep -n -F '/dev/tty' "$1"; then
        return 1
    fi
    echo "no line of ${1##*/} names the terminal device"
}

setup_matrix_cell_no_terminal() {
    if ! command -v setsid >/dev/null 2>&1; then
        _setup_matrix_fail no-terminal-setup 127 \
            "setsid (util-linux) is not on PATH; the cell detaches its commands from the terminal with it"
        return 1
    fi
    # A new session has no controlling terminal; standard input is closed
    # before the command starts.
    SETUP_MATRIX_CELL_EXEC_WRAPPER=(setsid --wait bash -c 'exec 0<&- && exec "$@"' setup-matrix-no-terminal)
    printf 'cell-exec-wrapper %s\n' "$(printf '%q ' "${SETUP_MATRIX_CELL_EXEC_WRAPPER[@]}")" >>"$SETUP_MATRIX_CELL_LOG"

    setup_matrix_probe no-controlling-terminal 0 bash -c "$SETUP_MATRIX_NO_TERMINAL_CHECK" || return 1
    setup_matrix_probe_install || return 1
    setup_matrix_assert install-log-names-no-tty "the install log holds a line containing /dev/tty" \
        _setup_matrix_invocation_no_tty_line "$(_setup_matrix_last_probe_out install)" || return 1
    setup_matrix_probe_list || return 1
}

setup_matrix_register_cell root-option setup_matrix_cell_root_option \
    "no root variable exported and no shell-env; every command is given --kanban-root <root>"
setup_matrix_register_cell foreign-cwd setup_matrix_cell_foreign_cwd \
    "each probe runs from a folder holding a decoy pgai_agent_kanban package that raises on import"
setup_matrix_register_cell no-terminal setup_matrix_cell_no_terminal \
    "install and probes run with no controlling terminal and standard input closed"
