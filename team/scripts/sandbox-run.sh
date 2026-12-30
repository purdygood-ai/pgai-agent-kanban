#!/usr/bin/env bash
# team/scripts/sandbox-run.sh
#
# The one way to build a sandbox: make a throwaway kanban root, then run a
# command in it with every live name removed and nothing else the caller was
# given removed.
#
# Usage:
#   sandbox-run.sh --new [--slug WORD]
#   sandbox-run.sh --root DIR [--home] -- COMMAND [ARG...]
#   sandbox-run.sh --help
#
#   S="$(scripts/sandbox-run.sh --new)"
#   scripts/sandbox-run.sh --root "$S" -- bash scripts/cleanup/cleanup.sh --temp-only --dry-run
#
# --new [--slug WORD]
#   Makes a new sandbox root under the kanban temp root
#   (<temp root>/harness/WORD/run.XXXXXX; WORD defaults to "sandbox": letters,
#   digits, '.', '_' and '-', starting with a letter or digit), creates tmp/
#   in it, writes the marker file .pgai-sandbox-root and the crontab stand-in,
#   and prints the root's path as the only line on stdout.
#
# --root DIR [--home] -- COMMAND [ARG...]
#   Runs COMMAND with:
#     - every live name removed (the list is pgai_agent_kanban/lib/sandbox_env.py;
#       `python3 pgai_agent_kanban/lib/sandbox_env.py live-names` prints it);
#     - KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH set to DIR;
#     - PGAI_AGENT_KANBAN_TEMP_DIR set to DIR/tmp;
#     - PGAI_CRONTAB_CMD set to DIR/.sandbox/crontab, a stand-in that records
#       each call (its arguments, one line per call) in
#       DIR/.sandbox/crontab-calls.log and keeps the sandbox's own crontab in
#       DIR/.sandbox/crontab.txt (-l lists it, -r removes it, - or a file
#       installs one); it never starts a crontab program;
#     - every other variable inherited unchanged, PATH, PGAI_AGENT_ROLE and
#       PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE among them.
#   With --home, also HOME set to DIR/home (created) and CLAUDE_CONFIG_DIR and
#   PGAI_PROJECT_NAME removed: for a probe of install.sh or upgrade.sh.
#   The exit status is COMMAND's; 127 when it cannot be found, 126 when it
#   cannot be started.
#
# Refusals (the three-part error on stderr; nothing is made and no command
# is started):
#   sandbox_run.not_a_sandbox  DIR has no marker file: it was not made by
#                              --new, and may be a live install. Exit 1.
#   sandbox_run.usage          a command line this script cannot read. Exit 2.
#
# --help prints the options and changes nothing.
#
# The answer never depends on the caller's live names: removing them is what
# the script is for, so it reads none of them and sources no root prelude.
# It uses only files installed with scripts/ and pgai_agent_kanban/, so it
# runs the same from a kanban root (scripts/sandbox-run.sh) as from a
# checkout (team/scripts/sandbox-run.sh). It never uses `env -i`, which
# would also remove the names the git boundary guard needs.

set -euo pipefail

_SR_SELF="${BASH_SOURCE[0]}"
_SR_SCRIPTS_DIR="$(cd "$(dirname "$(readlink -f "${_SR_SELF}")")" && pwd)"
_SR_TREE="$(dirname "${_SR_SCRIPTS_DIR}")"
# This script by absolute path, for a remedy that runs from any folder.
_SR_COMMAND="${_SR_SCRIPTS_DIR}/$(basename "$(readlink -f "${_SR_SELF}")")"
_SR_NAME_MODULE="${_SR_TREE}/pgai_agent_kanban/lib/sandbox_env.py"
_SR_MARKER=".pgai-sandbox-root"
_SR_STAND_IN_DIR=".sandbox"

# shellcheck source=lib/error_contract.sh
source "${_SR_SCRIPTS_DIR}/lib/error_contract.sh"

_sr_usage() {
    cat <<'USAGE'
Usage:
  sandbox-run.sh --new [--slug WORD]
  sandbox-run.sh --root DIR [--home] -- COMMAND [ARG...]
  sandbox-run.sh --help

Make a throwaway kanban root, then run a command in it with every live name
removed and nothing else the caller was given removed.

Options:
  --new          Make a new sandbox root under the kanban temp root
                 (<temp root>/harness/WORD/run.XXXXXX) holding tmp/, the
                 marker file .pgai-sandbox-root and a crontab stand-in, and
                 print its path as the only line on stdout.
  --slug WORD    With --new: the folder the root is made in (default
                 "sandbox"; letters, digits, '.', '_' and '-').
  --root DIR     Run the command after a bare -- in sandbox root DIR, with:
                   every live name removed (listed below);
                   KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH set to DIR;
                   PGAI_AGENT_KANBAN_TEMP_DIR set to DIR/tmp;
                   PGAI_CRONTAB_CMD set to DIR/.sandbox/crontab, which records
                   each call in DIR/.sandbox/crontab-calls.log and keeps the
                   sandbox's crontab in DIR/.sandbox/crontab.txt;
                   every other variable as the caller had it.
                 The exit status is the command's.
  --home         With --root: also set HOME to DIR/home (created) and remove
                 CLAUDE_CONFIG_DIR and PGAI_PROJECT_NAME, for a probe of
                 install.sh or upgrade.sh.
  -h, --help     Print this help and change nothing.

Refusals (three-part error on stderr; nothing is started):
  sandbox_run.not_a_sandbox  DIR has no marker file (exit 1).
  sandbox_run.usage          an unreadable command line (exit 2).

Example:
  S="$(scripts/sandbox-run.sh --new)"
  scripts/sandbox-run.sh --root "$S" -- bash scripts/why.sh

Live names (pgai_agent_kanban/lib/sandbox_env.py):
USAGE
    python3 -I "${_SR_NAME_MODULE}" live-names | sed 's/^/  /'
}

# _sr_refuse_usage MESSAGE
# Refuses a command line this script cannot read, before anything is made
# or started, and exits 2.
_sr_refuse_usage() {
    local remedy
    remedy="$(printf '%q --help' "${_SR_COMMAND}")"
    # BLOCK-WORTHY: invariant by design -- an unreadable command line is
    # refused rather than guessed at; a guess could run a probe outside the
    # sandbox the caller meant.
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "sandbox_run.usage" \
        "sandbox-run.sh refused: $1. Nothing was made and no command was started." "${remedy}"
    # CENSUS-ANCHOR: sandbox-run-usage-01
    exit 2
}

# _sr_write_stand_in DIR
# Writes the crontab stand-in DIR/.sandbox/crontab (mode 0755). It finds its
# own folder, so the file needs no path written into it.
_sr_write_stand_in() {
    local folder="$1/${_SR_STAND_IN_DIR}"
    mkdir -p -- "${folder}"
    cat >"${folder}/crontab" <<'STAND_IN'
#!/usr/bin/env bash
# Crontab stand-in of one sandbox root, written by sandbox-run.sh. It records
# every call in crontab-calls.log beside it and keeps the sandbox's crontab in
# crontab.txt beside it; it never starts a crontab program.
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
{
    printf '%s' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    [[ $# -eq 0 ]] || printf ' %q' "$@"
    printf '\n'
} >>"${here}/crontab-calls.log"
table="${here}/crontab.txt"
case "${1:-}" in
    -l)
        if [[ -f "${table}" ]]; then cat "${table}"; else echo "no crontab for this sandbox" >&2; exit 1; fi
        ;;
    -r) rm -f "${table}" ;;
    -) cat >"${table}" ;;
    "") echo "crontab stand-in: no arguments given" >&2; exit 1 ;;
    -*) echo "crontab stand-in: option $1 is not supported" >&2; exit 1 ;;
    *) cp -- "$1" "${table}" ;;
esac
STAND_IN
    chmod 0755 "${folder}/crontab"
}

# --- Parse arguments ---
_sr_mode=""
_sr_slug="sandbox"
_sr_slug_given=""
_sr_root=""
_sr_home=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h | --help)
            _sr_usage
            exit 0
            ;;
        --new)
            [[ -z "${_sr_mode}" ]] || _sr_refuse_usage "--new and --root cannot be given together"
            _sr_mode="new"
            shift
            ;;
        --slug)
            [[ $# -ge 2 && -n "$2" ]] || _sr_refuse_usage "--slug needs a word after it"
            _sr_slug="$2"
            _sr_slug_given=1
            shift 2
            ;;
        --slug=*)
            _sr_slug="${1#--slug=}"
            _sr_slug_given=1
            shift
            ;;
        --root)
            [[ -z "${_sr_mode}" ]] || _sr_refuse_usage "--new and --root cannot be given together"
            [[ $# -ge 2 && -n "$2" ]] || _sr_refuse_usage "--root needs a directory after it"
            _sr_mode="root"
            _sr_root="$2"
            shift 2
            ;;
        --root=*)
            [[ -z "${_sr_mode}" ]] || _sr_refuse_usage "--new and --root cannot be given together"
            _sr_mode="root"
            _sr_root="${1#--root=}"
            shift
            ;;
        --home)
            _sr_home=1
            shift
            ;;
        --)
            shift
            break
            ;;
        *)
            _sr_refuse_usage "unknown argument '$1'"
            ;;
    esac
done

case "${_sr_mode}" in
    new)
        [[ $# -eq 0 ]] || _sr_refuse_usage "--new takes no command"
        [[ -z "${_sr_home}" ]] || _sr_refuse_usage "--home goes with --root, not --new"
        [[ "${_sr_slug}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] \
            || _sr_refuse_usage "--slug '${_sr_slug}' is not a word of letters, digits, '.', '_' and '-'"
        # shellcheck source=harness/lib/throwaway-root.sh
        source "${_SR_SCRIPTS_DIR}/harness/lib/throwaway-root.sh"
        _sr_new_root="$(harness_new_throwaway_root "${_sr_slug}")"
        mkdir -p -m 700 -- "${_sr_new_root}/tmp"
        printf 'sandbox root made by sandbox-run.sh --new at %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
            >"${_sr_new_root}/${_SR_MARKER}"
        _sr_write_stand_in "${_sr_new_root}"
        printf '%s\n' "${_sr_new_root}"
        exit 0
        ;;
    root) ;;
    *) _sr_refuse_usage "give --new, or --root DIR followed by -- and a command" ;;
esac

[[ -z "${_sr_slug_given}" ]] || _sr_refuse_usage "--slug goes with --new, not --root"
[[ $# -gt 0 ]] || _sr_refuse_usage "no command after a bare --"

if [[ ! -d "${_sr_root}" || ! -f "${_sr_root}/${_SR_MARKER}" ]]; then
    _sr_remedy="$(printf 'S="$(%q --new)" && %q --root "$S"' "${_SR_COMMAND}" "${_SR_COMMAND}")"
    [[ -z "${_sr_home}" ]] || _sr_remedy+=" --home"
    _sr_remedy+=" --$(printf ' %q' "$@")"
    # BLOCK-WORTHY: a folder with no marker file was not made by --new and
    # may be a live install; running the command there with the root names
    # pointed at it would act on that install.
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "sandbox_run.not_a_sandbox" \
        "sandbox-run.sh refused: '${_sr_root}' is not a sandbox root (no ${_SR_MARKER} in it), so it may be a live install. The command was not started." \
        "${_sr_remedy}"
    # CENSUS-ANCHOR: sandbox-run-not-a-sandbox-01
    exit 1
fi

_sr_root="$(cd "${_sr_root}" && pwd)"
mkdir -p -m 700 -- "${_sr_root}/tmp"
[[ -x "${_sr_root}/${_SR_STAND_IN_DIR}/crontab" ]] || _sr_write_stand_in "${_sr_root}"
_sr_run=(--root "${_sr_root}" --temp-dir "${_sr_root}/tmp" --crontab-cmd "${_sr_root}/${_SR_STAND_IN_DIR}/crontab")
if [[ -n "${_sr_home}" ]]; then
    mkdir -p -- "${_sr_root}/home"
    _sr_run+=(--home "${_sr_root}/home")
fi

# -I: the module needs only the standard library, so none of the caller's
# PYTHON* variables and not the module's own folder join its search path;
# the command it starts still inherits every variable unchanged.
exec python3 -I "${_SR_NAME_MODULE}" run "${_sr_run[@]}" -- "$@"
