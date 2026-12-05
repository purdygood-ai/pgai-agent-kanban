#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-terminal.sh
#
# Runs one command inside a setup-matrix cell the way a user's terminal
# would: on a pseudo-terminal (util-linux script), with TERM=xterm-256color
# when the cell has no usable TERM. While it runs, every client that
# attaches to the cell's tmux server is detached again, so a command that
# ends by attaching -- dashboard/create.sh -- returns once it has attached.
# The tmux it talks to is the cell's own (the tmux shim first on the cell's
# PATH).
#
# Usage: setup-matrix-terminal.sh <command> [args...]
#
# Exit codes: the command's own; 127 when script(1) is not on PATH.
# Output: the terminal's transcript -- the command's output, then whatever
# the attached client drew before it was detached.

set -uo pipefail

if ! command -v script >/dev/null 2>&1; then
    echo "setup-matrix-terminal.sh: script (util-linux) is not on PATH; it gives the command a terminal" >&2
    exit 127
fi
# Run with standard input closed (the no-terminal cell), script(1) would be
# handed the pseudo-terminal's master as descriptor 0 and wait on it after
# the command ends; it reads /dev/null instead, as in every other cell.
[[ -e /proc/self/fd/0 ]] || exec </dev/null
# A cell's environment carries no TERM, and bash then reads it as "dumb",
# which tmux cannot attach on.
if [[ -z "${TERM:-}" || "$TERM" == dumb ]]; then
    export TERM=xterm-256color
fi

_smt_detach_clients() {
    local client
    while :; do
        while IFS= read -r client; do
            [[ -n "$client" ]] && tmux detach-client -t "$client" >/dev/null 2>&1
        done < <(tmux list-clients -F '#{client_name}' 2>/dev/null)
        sleep 0.5
    done
}

_smt_detach_clients </dev/null >/dev/null 2>&1 &
_smt_detacher=$!

_smt_rc=0
script -q -e -c "$(printf '%q ' "$@")" /dev/null || _smt_rc=$?

kill "$_smt_detacher" 2>/dev/null
wait "$_smt_detacher" 2>/dev/null
exit "$_smt_rc"
