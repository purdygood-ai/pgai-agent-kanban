#!/usr/bin/env bash
# pane_readiness.sh — shared pane-loop signal-safety preamble + the
# all-armed readiness handshake create.sh blocks its return on.
#
# THE BUG THIS CLOSES
# --------------------
# Every pane loop under team/scripts/dashboard/ (cadence-loop.sh panes, the
# hand-rolled "clear; while true; do ...; sleep; done" visibility loops,
# and the interactive shells) is, from tmux's point of view, one long-lived
# foreground process (the pane's own top-level shell, tmux's "pane_pid").
# Before this file existed that process had no disposition for
# PGAI_DASHBOARD_PANE_SIGNAL other than the OS default -- terminate -- so a
# signal delivered to it during the window between pane start and first
# render (or at any later point) killed the pane outright, tearing down
# whatever it was showing and, for window "main"'s pane 0 (the session's
# very first process), the entire tmux server.  A future activation hook
# will signal every armed pane on window/pane focus change to force an
# immediate refresh; without this file that hook would kill the dashboard
# it is meant to speed up.
#
# THE FIX'S SHAPE
# ----------------
# 1. dashboard_pane_wrap_cmd prepends `trap '' <signal>` as the pane
#    command's literal first statement, before ANYTHING else -- including
#    env_bootstrap.sh sourcing, which happens later, inside the scripts the
#    wrapped command goes on to invoke.  `trap '' SIG` (an ignore, not a
#    handler function) is the deliberate choice: POSIX preserves an
#    IGNORED disposition across fork(2) AND exec(2) (only a caught/handled
#    disposition reverts to default on exec), so one trap installed at the
#    top of the pane's shell protects every descendant that shell ever
#    forks or execs into -- `watch`, a `while true` loop running in the
#    SAME shell process, or the operator-shell pane's own
#    `bash -l -c '...; exec env -u HISTFILE bash -l'` re-exec chain.  Verified empirically
#    (not just reasoned about) against tmux 3.2a: a bare `kill -USR1
#    $pane_pid` against an unwrapped `watch` pane takes the whole private
#    tmux server down (the session's only pane's shell dies); the same
#    signal against a `trap '' USR1`-wrapped pane leaves pane_dead=0 and
#    the watch loop still running.
# 2. Once the pane's shell finds the program the pane's command starts (its
#    first word resolves: a builtin, a function, or an executable on PATH
#    or at the path written), the same wrapped statement writes a marker
#    file in a per-session
#    "armed" directory -- so a pane whose command cannot start (a path
#    that splits on a space, a script that is not there) never reports
#    armed, and the handshake fails it -- proof to the outside (create.sh,
#    and later the
#    activation-hook's own signal sender) that THIS pane's trap is
#    installed and it is therefore safe to signal.  The marker is named for
#    the pane's label (what create.sh's handshake waits on) and records the
#    writing pane's own tmux pane id ($TMUX_PANE), which is what the sender
#    checks: a label's window index moves when the operator splits a pane,
#    a pane id never does, so a pane the operator added never inherits a
#    marker it did not write.
# 3. dashboard_wait_all_armed polls that directory in a tight loop (never a
#    fixed sleep -- a fixed sleep is exactly the race this file exists to
#    close) until every expected pane has reported armed, or a bounded
#    timeout elapses.
#
# WHERE MARKERS LIVE
# -------------------
# In the dashboard state folder, <kanban root>/logs/dashboard/armed/<session>
# (lib/state_dir.sh's dashboard_state_dir) -- never under the temp root, so
# a purge of the temp root while the session runs leaves them in place.
# kill.sh removes the session's folder when it kills the session, and the
# whole state folder with the last dashboard session, so a marker never
# outlives the session that created it.
#
# NO EXEMPTIONS
# -------------
# Every pane command create.sh sends via dashboard_send_armed_keys (see
# create.sh) goes through dashboard_pane_wrap_cmd -- interactive shell
# panes (the operator cmdline, the terminal window's shell) included. The
# ignore-disposition is silent and behavior-preserving for an interactive
# shell (no output, no prompt change, no effect on job control or Ctrl-C),
# so uniform coverage costs nothing and there is no pane in the census
# this file's design needs to exclude.

# Source guard: safe to source multiple times.
[[ -n "${_PGAI_PANE_READINESS_SH_LOADED:-}" ]] && return 0
_PGAI_PANE_READINESS_SH_LOADED=1

# dashboard_pane_armed_dir (below) calls dashboard_state_dir; source
# state_dir.sh here so any caller of this file gets it for free, the same
# self-contained-library convention team/scripts/dashboard/lib/halt_scope.sh
# uses for helper_resolver.sh. Its include guard makes re-sourcing from a
# caller that already loaded it a safe no-op.
_pgai_pane_readiness_self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=state_dir.sh
source "${_pgai_pane_readiness_self_dir}/state_dir.sh"
# The wrap functions below end their line through dashboard_typed_line, which
# appends the typed-line source tag; both live in dashboard_constants.sh.
# Re-sourcing it from a caller that already loaded it only reassigns the same
# constants.
# shellcheck source=../../lib/dashboard_constants.sh
source "${_pgai_pane_readiness_self_dir}/../../lib/dashboard_constants.sh"
# The one list of the live names (dashboard_set_session_install_env reads it):
# pgai_agent_kanban/lib/sandbox_env.py, three folders up from this one in the
# repository's team/ folder and in an install alike.
DASHBOARD_LIVE_NAMES_MODULE="${_pgai_pane_readiness_self_dir%/*/*/*}/pgai_agent_kanban/lib/sandbox_env.py"
unset _pgai_pane_readiness_self_dir

# The signal every pane's top-level shell ignores as its first act.
# Overridable for tests; production callers use the default.
PGAI_DASHBOARD_PANE_SIGNAL="${PGAI_DASHBOARD_PANE_SIGNAL:-USR1}"

# ---------------------------------------------------------------------------
# INSTALL SCOPE
# --------------
# A tmux server hands every pane it starts its own global environment -- the
# environment of whichever client started the server, which may be another
# kanban install's. A dashboard therefore never relies on it: every pane's
# first command exports the four values below, and create.sh sets the same
# four in its session's environment (dashboard_set_session_install_env),
# which tmux gives every pane, hook and run-shell of that session. The same
# function settles every live name (PGAI_PROJECT_ROOT, STOP_FILE and the rest
# of the list in pgai_agent_kanban/lib/sandbox_env.py) in the session's
# environment too: the value create.sh itself runs with, or removed when
# create.sh has none, so no pane inherits a live path of another install
# from the server and is refused by the shared prelude for it.
#
# DASHBOARD_PANE_INSTALL_ENV holds the export statement the two wrap
# functions put right after the trap (dashboard_install_env_export builds
# it); create.sh sets it before its first pane command. Empty, the wraps add
# nothing.
# ---------------------------------------------------------------------------
DASHBOARD_INSTALL_ENV_NAMES=(PGAI_AGENT_KANBAN_ROOT_PATH KANBAN_ROOT PGAI_AGENT_KANBAN_TEMP_DIR PGAI_DASHBOARD_SESSION_NAME)
DASHBOARD_PANE_INSTALL_ENV="${DASHBOARD_PANE_INSTALL_ENV:-}"

# dashboard_install_env_values <kanban_root> <temp_dir> <session_name>
# Print the values of DASHBOARD_INSTALL_ENV_NAMES, one per line, in order:
# the kanban root twice (PGAI_AGENT_KANBAN_ROOT_PATH and KANBAN_ROOT), then
# the temp root, then the session name.
dashboard_install_env_values() {
    local kanban_root="${1:?dashboard_install_env_values: kanban_root required}"
    local temp_dir="${2:?dashboard_install_env_values: temp_dir required}"
    local session_name="${3:?dashboard_install_env_values: session_name required}"
    printf '%s\n' "$kanban_root" "$kanban_root" "$temp_dir" "$session_name"
}

# dashboard_install_env_export <kanban_root> <temp_dir> <session_name>
# Echo `export NAME=VALUE ...` for the four install values, each value
# quoted with %q, for a pane's shell to run.
dashboard_install_env_export() {
    local values=() i statement="export"
    mapfile -t values < <(dashboard_install_env_values "$@") || return 1
    [[ "${#values[@]}" -eq "${#DASHBOARD_INSTALL_ENV_NAMES[@]}" ]] || return 1
    for i in "${!DASHBOARD_INSTALL_ENV_NAMES[@]}"; do
        statement+=" ${DASHBOARD_INSTALL_ENV_NAMES[$i]}=$(printf '%q' "${values[$i]}")"
    done
    printf '%s' "$statement"
}

# dashboard_set_session_install_env <session_name> <kanban_root> <temp_dir>
# Set the four install values in <session_name>'s own tmux environment
# (`tmux set-environment -t`), so every pane, hook and run-shell the session
# starts from now on carries them instead of the server's global ones. Then
# settle each live name (`sandbox_env.py live-names`, read once per call) the
# same way: set to the value the caller's own environment holds, which the
# shared prelude has already checked against this install's root, or marked
# removed (`set-environment -r`) when the caller holds none, so a value in the
# server's global environment never reaches the session. A list that cannot
# be read leaves the live names to the server and says so on stderr with the
# command that reads it; the four install values are set either way.
dashboard_set_session_install_env() {
    local session_name="${1:?dashboard_set_session_install_env: session_name required}"
    local kanban_root="${2:?dashboard_set_session_install_env: kanban_root required}"
    local temp_dir="${3:?dashboard_set_session_install_env: temp_dir required}"
    local values=() live_names=() listed="" i name
    mapfile -t values < <(dashboard_install_env_values "$kanban_root" "$temp_dir" "$session_name") || return 1
    for i in "${!DASHBOARD_INSTALL_ENV_NAMES[@]}"; do
        tmux set-environment -t "$session_name" "${DASHBOARD_INSTALL_ENV_NAMES[$i]}" "${values[$i]}"
    done
    listed="$(python3 -I "$DASHBOARD_LIVE_NAMES_MODULE" live-names 2>/dev/null)" || listed=""
    [[ -n "$listed" ]] && mapfile -t live_names <<<"$listed"
    if [[ "${#live_names[@]}" -eq 0 ]]; then
        printf 'warning: the dashboard session %s keeps the live names of the tmux server: the list could not be read (run: python3 -I %q live-names)\n' \
            "$session_name" "$DASHBOARD_LIVE_NAMES_MODULE" >&2
        return 0
    fi
    for name in "${live_names[@]}"; do
        [[ -n "$name" ]] || continue
        if [[ -n "${!name:-}" ]]; then
            tmux set-environment -t "$session_name" "$name" "${!name}"
        else
            tmux set-environment -t "$session_name" -r "$name"
        fi
    done
}

# ---------------------------------------------------------------------------
# dashboard_pane_armed_dir <kanban_root> <session_name>
# Echo the per-session directory readiness markers live under, creating it
# (and clearing any stale markers left by an earlier run under the same
# session name) if it does not already exist empty.  Callers that want a
# guaranteed-fresh directory for a new session should rm its contents
# themselves before dispatching pane commands (create.sh does this) --
# this function only guarantees the directory EXISTS, matching the
# idempotent-creator contract of dashboard_state_dir.
# ---------------------------------------------------------------------------
dashboard_pane_armed_dir() {
    local kanban_root="${1:?dashboard_pane_armed_dir: kanban_root required}"
    local session_name="${2:?dashboard_pane_armed_dir: session_name required}"
    PGAI_AGENT_KANBAN_ROOT_PATH="$kanban_root" dashboard_state_dir "armed/${session_name}"
}

# ---------------------------------------------------------------------------
# dashboard_pane_wrap_cmd <armed_dir> <pane_label> <inner_cmd>
# Echo a command string suitable for `tmux send-keys ... Enter`:
#   1. `trap '' <signal>` -- the pane's first executed statement, always.
#   2. `HISTFILE=` -- the pane's shell saves no history, also when a
#      start-up file of the user set HISTFILE again after the pane's own
#      empty value (PGAI_DASHBOARD_PANE_ENV).
#   3. The install export (DASHBOARD_PANE_INSTALL_ENV), when set.
#   4. Write <armed_dir>/<pane_label> -- the armed report
#      (dashboard_pane_arm_report) -- only when the first word of
#      <inner_cmd> resolves in the pane's shell (`command -v`), so a pane
#      whose command cannot start is never counted ready. A first word
#      that is an assignment or holds an expansion is not checked.
#   5. Run <inner_cmd> -- unchanged, verbatim, last to run.
#   6. The typed-line source tag (dashboard_typed_line), a trailing comment
#      that marks the line as the dashboard's and runs nothing.
#
# Test-only delay hook: when PGAI_DASHBOARD_PANE_ARM_DELAY_LABEL is set and
# equals <pane_label>, a `sleep PGAI_DASHBOARD_PANE_ARM_DELAY_SECONDS`
# (default 1) is inserted between the trap and the armed-report touch, so
# the readiness-handshake test suite can simulate a slow-to-arm pane
# without editing create.sh's real window/pane set. Unset in production;
# the trap installation itself is never delayed by this hook -- only the
# armed report that follows it, which is the only thing a test needs to
# control to exercise the partial-arm / timeout paths.
# ---------------------------------------------------------------------------
dashboard_pane_wrap_cmd() {
    local armed_dir="${1:?dashboard_pane_wrap_cmd: armed_dir required}"
    local pane_label="${2:?dashboard_pane_wrap_cmd: pane_label required}"
    local inner_cmd="${3:?dashboard_pane_wrap_cmd: inner_cmd required}"

    local delay_clause=""
    if [[ -n "${PGAI_DASHBOARD_PANE_ARM_DELAY_LABEL:-}" && \
          "${PGAI_DASHBOARD_PANE_ARM_DELAY_LABEL}" == "${pane_label}" ]]; then
        local delay_seconds="${PGAI_DASHBOARD_PANE_ARM_DELAY_SECONDS:-1}"
        delay_clause="sleep ${delay_seconds}; "
    fi

    local arming_line
    arming_line="$(printf 'trap %s %s; HISTFILE=; %s%s%s%s; %s' \
        "''" \
        "${PGAI_DASHBOARD_PANE_SIGNAL}" \
        "$(_dashboard_pane_install_clause)" \
        "${delay_clause}" \
        "$(_dashboard_pane_start_check "$inner_cmd")" \
        "$(dashboard_pane_arm_report "$armed_dir" "$pane_label")" \
        "${inner_cmd}")"
    dashboard_typed_line "$arming_line"
}

# _dashboard_pane_start_check <inner_cmd>: echo "command -v -- WORD
# >/dev/null 2>&1 && ", WORD being <inner_cmd>'s first word exactly as typed
# (quotes and escapes kept, so the pane's shell reads it as it reads the
# command), or nothing when that word is empty, unbalanced, an assignment,
# or holds an expansion.
_dashboard_pane_start_check() {
    local word
    word="$(_dashboard_first_word "$1")" || return 0
    [[ -n "$word" && "$word" != *[=\$\`]* ]] || return 0
    printf 'command -v -- %s >/dev/null 2>&1 && ' "$word"
}

# _dashboard_first_word <command>: echo the first shell word of <command> as
# written -- up to the first unquoted blank or one of ; & | ( ) < > --
# keeping its quotes and backslash escapes. Returns 1 for an unbalanced quote.
_dashboard_first_word() {
    local text="$1" word="" quote="" ch i
    text="${text#"${text%%[![:space:]]*}"}"
    for (( i = 0; i < ${#text}; i++ )); do
        ch="${text:i:1}"
        if [[ -n "$quote" ]]; then
            word+="$ch"
            if [[ "$quote" == '"' && "$ch" == "\\" ]]; then
                word+="${text:i+1:1}"
                (( i++ )) || true
            elif [[ "$ch" == "$quote" ]]; then
                quote=""
            fi
            continue
        fi
        case "$ch" in
            "\\") word+="$ch${text:i+1:1}"; (( i++ )) || true ;;
            "'"|'"') quote="$ch"; word+="$ch" ;;
            [[:space:]]|';'|'&'|'|'|'('|')'|'<'|'>') break ;;
            *) word+="$ch" ;;
        esac
    done
    [[ -z "$quote" ]] || return 1
    printf '%s' "$word"
}

# _dashboard_pane_install_clause: echo "<DASHBOARD_PANE_INSTALL_ENV>; ", or
# nothing when it is empty.
_dashboard_pane_install_clause() {
    [[ -n "${DASHBOARD_PANE_INSTALL_ENV:-}" ]] && printf '%s; ' "$DASHBOARD_PANE_INSTALL_ENV"
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_pane_arm_report <armed_dir> <pane_label>
# Echo the shell statement a pane runs to report itself armed: it writes the
# pane's own tmux pane id ($TMUX_PANE, expanded by the pane's shell when the
# statement runs, never by the caller) to <armed_dir>/<pane_label>.  The
# file's existence is what dashboard_wait_all_armed waits on; the pane id
# inside it is what activation-hook-sender.sh signals by.  A pane started
# outside tmux records an empty file, which the sender reads as a marker
# that names no pane (see its armed check).
# ---------------------------------------------------------------------------
dashboard_pane_arm_report() {
    local armed_dir="${1:?dashboard_pane_arm_report: armed_dir required}"
    local pane_label="${2:?dashboard_pane_arm_report: pane_label required}"
    # shellcheck disable=SC2016  # $TMUX_PANE is for the pane's shell to expand
    printf 'printf %%s "${TMUX_PANE:-}" > %q' "${armed_dir}/${pane_label}"
}

# ---------------------------------------------------------------------------
# dashboard_pane_marker_pane_id <marker_path> <var_name>
# Set <var_name> to the tmux pane id <marker_path> records ("%<N>"), or to
# "" when the marker is missing, empty, or holds anything that is not a pane
# id.  Assigns through a nameref rather than echoing, so a caller reading
# every marker on each window switch forks nothing per marker.
# ---------------------------------------------------------------------------
dashboard_pane_marker_pane_id() {
    # Every local carries this function's prefix: a nameref resolves to the
    # innermost variable of its name, so a plain local such as "recorded"
    # would shadow a caller's own variable of that name.
    local _dashboard_marker_path="$1"
    local -n _dashboard_marker_pane_id_out="$2"
    local _dashboard_marker_first_line=""
    _dashboard_marker_pane_id_out=""
    [[ -f "$_dashboard_marker_path" ]] || return 0
    IFS= read -r _dashboard_marker_first_line < "$_dashboard_marker_path" 2>/dev/null || true
    [[ "$_dashboard_marker_first_line" =~ ^%[0-9]+$ ]] && _dashboard_marker_pane_id_out="$_dashboard_marker_first_line"
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_pane_wrap_cmd_no_marker <inner_cmd>
# Same trap-install half, empty HISTFILE and install export as
# dashboard_pane_wrap_cmd (and the same trailing typed-line source tag),
# WITHOUT touching the armed marker -- for the small set of panes whose first command's LAST
# statement is a bare `exec env -u HISTFILE bash` / `... bash -l` (no further exec, no
# script argument): verified empirically against tmux 3.2a / bash 5.x
# (via /proc/<pid>/status SigIgn straddling the exec) that a freshly
# started interactive bash resets an inherited SIG_IGN disposition for a
# non-job-control signal rather than trusting what it inherited --
# contrary to the plain POSIX fork/exec rule dashboard_pane_wrap_cmd's own
# ignore-trap otherwise relies on for every other pane. The process that
# actually stays resident in the pane is therefore UNPROTECTED again for
# a real (if usually brief) window starting the instant that exec lands.
#
# Touching the marker here, before that exec even runs, would let both
# create.sh's own all-armed handshake and every later activation-hook
# firing treat the pane as protected during exactly that window -- a
# signal landing there hits the OS default disposition (terminate) and
# kills the pane outright, intermittently, under a rapid-switch storm.
# The caller is responsible for re-installing the trap AND touching the
# marker together, as one `tmux send-keys` call typed into the shell that
# actually stays resident (see the re-arm in lib/operator_shell.sh's
# dashboard_init_operator_shell and create.sh's terminal.1 re-arm) --
# never as two separate calls, so the marker's existence is always proof
# of the CURRENTLY-running shell's own trap, never a since-superseded one.
# ---------------------------------------------------------------------------
dashboard_pane_wrap_cmd_no_marker() {
    local inner_cmd="${1:?dashboard_pane_wrap_cmd_no_marker: inner_cmd required}"

    local arming_line
    arming_line="$(printf 'trap %s %s; HISTFILE=; %s%s' \
        "''" \
        "${PGAI_DASHBOARD_PANE_SIGNAL}" \
        "$(_dashboard_pane_install_clause)" \
        "${inner_cmd}")"
    dashboard_typed_line "$arming_line"
}

# ---------------------------------------------------------------------------
# dashboard_wait_all_armed <armed_dir> <timeout_seconds> <label> [<label> ...]
# Blocks until every named pane label has a marker file under <armed_dir>,
# polling in a tight loop -- NOT a fixed sleep, the race this file exists
# to remove.  Poll granularity is 0.1s.
#
# Returns 0 once every label is armed.  Returns 1 once <timeout_seconds>
# has elapsed with NO further label reporting armed while at least one is
# still unarmed; on timeout, prints the still-pending labels to stdout,
# one per line, sorted, so the caller can name them in a refusal without
# re-deriving the diff.
#
# The bound is a stall bound, not a total-elapsed bound: every poll that
# finds the pending set smaller than the last poll did restarts the clock.
# What the refusal exists to catch is a pane whose script never reaches
# its first line -- a pane that will never arm, however long the wait.
# A loaded host arms the same panes slowly but steadily, and a total-time
# bound refused exactly that healthy-but-slow dashboard while every pane
# was still on its way to arming; a stall bound refuses only when arming
# has stopped making progress, so the verdict tracks the stuck pane rather
# than whatever else the host happened to be running.
# ---------------------------------------------------------------------------
dashboard_wait_all_armed() {
    local armed_dir="${1:?dashboard_wait_all_armed: armed_dir required}"
    local timeout_seconds="${2:?dashboard_wait_all_armed: timeout_seconds required}"
    shift 2
    local labels=("$@")

    if [[ "${#labels[@]}" -eq 0 ]]; then
        return 0
    fi

    # Nanosecond-resolution deadline -- NOT second-granularity `date +%s`,
    # which can undercut the requested timeout by up to ~1s depending on
    # where within the current second the wait started (measured: a
    # requested 2s timeout returning in 1.5s under `date +%s` arithmetic).
    local start_ns
    start_ns="$(date +%s%N)"
    local timeout_ns=$(( timeout_seconds * 1000000000 ))
    local pending=()
    local label
    # Smallest pending count seen so far; a poll that beats it is progress.
    local fewest_pending="${#labels[@]}"

    while true; do
        pending=()
        for label in "${labels[@]}"; do
            [[ -e "${armed_dir}/${label}" ]] || pending+=("$label")
        done

        if [[ "${#pending[@]}" -eq 0 ]]; then
            return 0
        fi

        local now_ns
        now_ns="$(date +%s%N)"
        if (( ${#pending[@]} < fewest_pending )); then
            # At least one more pane armed since the last poll: arming is
            # still progressing, so the stall clock starts over from now.
            fewest_pending="${#pending[@]}"
            start_ns="$now_ns"
        fi
        if (( now_ns - start_ns >= timeout_ns )); then
            printf '%s\n' "${pending[@]}" | sort
            return 1
        fi

        sleep 0.1
    done
}
