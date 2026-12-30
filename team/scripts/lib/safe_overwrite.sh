#!/usr/bin/env bash
# team/scripts/lib/safe_overwrite.sh
# Reusable prompt-and-backup primitives for install.sh and any other
# operator-state-touching scripts in the pgai-agent-kanban framework.
#
# Source this file to get the safe_overwrite_* and related functions:
#   source "$(dirname "${BASH_SOURCE[0]}")/safe_overwrite.sh"
#
# Design principles
# -----------------
# 1. NEVER silently destructive — every modification to operator state requires
#    explicit confirmation, except for idempotent identical-content writes which
#    are no-ops: silent for a file (cmp -s guard), one "unchanged" line for
#    the crontab.
# 2. Backup BEFORE modification — the original is preserved before anything
#    is written, so a mid-flight failure leaves the operator's original intact.
# 3. Conservative defaults — overwrite prompts default to N (safe); install
#    prompts default to Y (convenient for fresh installs).
# 4. Recovery instructions on decline — when an operator says "no," they are
#    shown the manual command to perform the action themselves later.
# 5. No top-level side effects when sourced — this file defines functions only.
#
# Backup naming convention
# ------------------------
# All backup paths use $HOME/.<basename>.before-install-YYYYMMDD-HHMMSS.bak
# where <basename> is derived from the target path's basename.
# This keeps backups in a predictable, easily-findable location:
#   ls $HOME/.crontab*          # find crontab backups
#   ls $HOME/.CODER.md*         # find role file backups
# Crontab backups are pruned to the newest [install] crontab_backups_keep
# (default 10); see safe_overwrite_crontab. pseudocron.cfg backups are pruned
# to the newest [install] pseudocron_backups_keep (default 10) by
# install-pseudocron.sh through the same helpers (_safe_overwrite_list_backups,
# _safe_overwrite_backups_keep, _safe_overwrite_prune_backups).
#
# Crontab command seam
# --------------------
# All invocations of the crontab binary go through the single _run_crontab
# function defined below.  Tests and callers can redirect crontab writes by
# exporting PGAI_CRONTAB_CMD before sourcing this file:
#   PGAI_CRONTAB_CMD=/path/to/fake-crontab source safe_overwrite.sh
# When PGAI_CRONTAB_CMD is unset or empty, the real 'crontab' binary is used.
#
# Functions
# ---------
#   safe_overwrite_file <source> <target>
#     Install a file with cmp-skip-identical, prompt on overwrite (default N),
#     backup-then-copy on confirmation, and recovery instructions on decline.
#     On first install (target does not exist): prompts with default Y.
#     Returns 0 on success (installed, updated, or skipped).
#     Returns 1 on backup failure.
#     Returns 2 when operator declines and recovery instructions are printed.
#     Stdout carries status messages; stderr carries errors.
#
#   backup_current_crontab <backup_path>
#     Write the current user crontab to <backup_path>.
#     Returns 0 on success.
#     Returns 1 if crontab -l fails other than with "no crontab for"
#     (error key safe_overwrite.crontab_unreadable) or if the write to
#     backup_path fails.
#     Returns 2 if no crontab is currently set (nothing to back up).
#     Stdout carries the status message; stderr carries errors.
#
#   safe_overwrite_crontab <new_template> [force_overwrite] [managed_root]
#     Handles all three crontab states with prompts and backup:
#       (a) No existing crontab   — install prompt, default Y.
#       (b) PGAI entries present  — upgrade prompt, default N (conservative).
#       (c) Non-PGAI entries only — add-block prompt, default N (conservative).
#     Cases (b) and (c), and force_overwrite="true" (an explicit tier, no
#     prompt), never replace a crontab wholesale: only kanban-managed lines
#     are rewritten (see merge_kanban_crontab) and every other line is kept.
#     Backs up the existing crontab before any modification, unless it is
#     byte-identical to the newest backup, which already holds it; a merge
#     that changes no line writes neither the crontab nor a backup. A backup
#     name already taken moves to the next free second. After the
#     backup step only the newest [install] crontab_backups_keep backups
#     (default 10, read from <managed_root>/kanban.cfg, else
#     $PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg) are kept; older ones are
#     deleted. A count that is not a whole number of 1 or more is refused
#     (error key safe_overwrite.invalid_crontab_backups_keep) before any
#     write, a first install included, and the crontab is left unchanged.
#     A crontab -l that fails other than with "no crontab for" is refused
#     (error key safe_overwrite.crontab_unreadable) and the crontab is left
#     unchanged.
#     On decline the crontab is unchanged; case (a) prints the manual
#     install command.
#
#   merge_kanban_crontab <new_template> [managed_root]
#     Reads the current crontab on stdin and prints it with its kanban-managed
#     lines replaced by <new_template> wrapped in a marked block. Every line
#     that is not kanban-managed is kept, in its original order.
#
#     No-TTY / non-interactive confirm gate:
#       When there is no controlling TTY AND the caller has not set
#       PGAI_CRONTAB_CONFIRM=1, safe_overwrite_crontab declines immediately
#       (returns 2, error key safe_overwrite.crontab_no_terminal) without
#       invoking the crontab binary.  This prevents
#       non-interactive runs (CI, cron, automated agents) from silently
#       overwriting the operator's live crontab via the "default Y" path.
#       Callers that genuinely need non-interactive installs must export
#       PGAI_CRONTAB_CONFIRM=1 before calling this function.
#
#     Returns 0 on success (installed, updated, or declined-cleanly).
#     Returns 1 on backup failure (aborts; does NOT proceed with install).
#     Returns 2 when operator declines (recovery instructions printed).
#     Stdout carries status and prompt output; stderr carries errors.
#
#   warn_if_empty_crontab
#     Post-install sanity check.  If crontab is currently empty (or absent),
#     prints a loud WARNING with recovery instructions and returns 1.
#     Returns 0 if crontab is non-empty.
#     Intended to be called at the end of install.sh after crontab handling.

# This file's directory, as an absolute path resolved once at load: no
# function depends on the caller's current directory or on whether this
# file was named by a relative path.
_SAFE_OVERWRITE_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || _SAFE_OVERWRITE_LIB_DIR=""

# ---------------------------------------------------------------------------
# _safe_overwrite_backup_path <target>
# Internal helper: derive the $HOME/.<basename>.before-install-YYYYMMDD-HHMMSS.bak
# path for a given target file. The timestamp is the current second, or the
# first later second whose name is not taken yet, so a backup written within
# the same second as an earlier one never replaces it; name order stays
# write order.
# Usage: local bak; bak="$(_safe_overwrite_backup_path "$target")"
# ---------------------------------------------------------------------------
_safe_overwrite_backup_path() {
    local target="$1"
    local basename
    basename="$(basename "$target")"
    local epoch path
    epoch="$(date +%s)"
    path="$(printf '%s/.%s.before-install-%s.bak' "$HOME" "$basename" "$(date -d "@${epoch}" +%Y%m%d-%H%M%S)")"
    while [[ -e "$path" ]]; do
        epoch=$((epoch + 1))
        path="$(printf '%s/.%s.before-install-%s.bak' "$HOME" "$basename" "$(date -d "@${epoch}" +%Y%m%d-%H%M%S)")"
    done
    printf '%s' "$path"
}

# ---------------------------------------------------------------------------
# _safe_overwrite_load_error_contract
# Source error_contract.sh (pgai_emit_error_contract) unless it is loaded.
# ---------------------------------------------------------------------------
_safe_overwrite_load_error_contract() {
    declare -F pgai_emit_error_contract >/dev/null 2>&1 && return 0
    # shellcheck source=error_contract.sh
    source "${_SAFE_OVERWRITE_LIB_DIR}/error_contract.sh"
}

# ---------------------------------------------------------------------------
# _run_crontab [args...]
# Single chokepoint for all crontab binary invocations in this file.
#
# Honors PGAI_CRONTAB_CMD: when set and non-empty, that command is used
# instead of the real 'crontab' binary.  Tests redirect crontab writes by
# exporting PGAI_CRONTAB_CMD=/path/to/fake before sourcing this library.
# When PGAI_CRONTAB_CMD is unset or empty, the real 'crontab' binary is used.
#
# Usage: _run_crontab [args...]          # e.g. _run_crontab "$template_file"
#        _run_crontab -l                 # read current crontab
# ---------------------------------------------------------------------------
_run_crontab() {
    "${PGAI_CRONTAB_CMD:-crontab}" "$@"
}

# ---------------------------------------------------------------------------
# _safe_overwrite_read_crontab
# Print the current crontab (crontab -l) on stdout.
#
# A user with no crontab -- crontab -l fails with "no crontab for" in its
# error text -- prints nothing and returns 0, as an empty crontab does. Any
# other failure returns 1 with the dual-channel refusal on stderr, naming
# the exit status and what crontab -l said: a crontab that cannot be read is
# never taken for an empty one, which the caller would replace unbacked.
# ---------------------------------------------------------------------------
_safe_overwrite_read_crontab() {
    local _err _rc=0
    # crontab -l's standard output goes straight to ours (fd 3); only its
    # error text is captured.
    { _err="$(_run_crontab -l 2>&1 >&3 3>&-)" || _rc=$?; } 3>&1
    [[ $_rc -eq 0 ]] && return 0
    [[ "${_err,,}" == *"no crontab for"* ]] && return 0
    _err="${_err//$'\n'/ }"
    _safe_overwrite_load_error_contract
    # BLOCK-WORTHY (docs/blocking-site-census.md): a destructive-path guard.
    # Reading a failed crontab -l as an empty crontab would install a new
    # one over the operator's jobs without backing them up.
    pgai_emit_error_contract \
        "safe_overwrite.crontab_unreadable" \
        "safe_overwrite.sh: crontab -l failed (exit ${_rc}): ${_err:-it printed no error text}. The crontab cannot be read, so it was not changed and no backup was written." \
        "$(printf '%q' "${PGAI_CRONTAB_CMD:-crontab}") -l  # once this lists the crontab, run the same command again"
    # CENSUS-ANCHOR: safe-overwrite-crontab-unreadable-01
    return 1
}

# ---------------------------------------------------------------------------
# _prompt_tty <prompt_text> <varname>
# Display a prompt and read a response, bypassing any stdout/stdin redirection
# of the calling script.
#
# Why: when install.sh is invoked as 'bash install.sh 2>&1 | tee log', stdout
# (where 'printf prompt' writes) is captured by tee, and stdin is the pipe
# (which has no terminal). Operators see no prompt and 'read' gets EOF — the
# prompt's default behavior (often Y for install) silently triggers.
#
# Strategy:
#   - If /dev/tty is readable AND writable: write the prompt there and read
#     from there. This bypasses any redirection of stdout/stdin.
#   - Otherwise (no controlling terminal — CI, cron, automated runs): print
#     the prompt to stderr (which is normally unredirected), then read from
#     stdin with a short timeout. If the read times out (true non-interactive
#     run), the variable is set to the empty string and the caller's
#     case "${response:-DEFAULT}" handling picks up the safe default.
#
# Usage:
#   local response
#   _prompt_tty 'Install foo? [Y/n] ' response
#   case "${response:-Y}" in [yY]*) ... ;; esac
# ---------------------------------------------------------------------------
_prompt_tty() {
    local prompt_text="$1"
    local __varname="$2"
    local __value=""

    # Guard: attempt to open /dev/tty for read+write.  The simple -r/-w tests
    # can return true even when /dev/tty reports "No such device or address" on
    # open (e.g. subshell started by a non-interactive SSH session, background
    # cron job, or pipe-wrapped invocation with no controlling terminal).
    # Using exec 3<>/dev/tty gives a definitive yes/no that respects set -e
    # callers, and we can close fd 3 immediately after the test. The braces
    # confine the 2>/dev/null to the test: on a bare "exec 3<>/dev/tty
    # 2>/dev/null" bash reports a failed open on the caller's stderr before
    # the 2>/dev/null applies, and a successful open leaves stderr pointing
    # at /dev/null for the rest of the shell.
    local _tty_ok=false
    if { exec 3<>/dev/tty; } 2>/dev/null; then
        exec 3>&-
        _tty_ok=true
    fi

    if [[ "$_tty_ok" == "true" ]]; then
        printf '%s' "$prompt_text" > /dev/tty
        IFS= read -r __value < /dev/tty || __value=""
    else
        # No controlling tty — degrade gracefully: prompt via stderr (which
        # the operator usually still sees even under '... | tee LOG'), then
        # read from stdin ONLY if data is already available (readiness gate).
        #
        # `read -r -t 0 <&0` is a non-consuming data-ready test — it returns 0
        # immediately if bytes are waiting, non-zero otherwise, and never
        # consumes any input. Only when data is already present do we issue the
        # real read; otherwise we return empty immediately and let the caller
        # apply its default. A piped affirmative answer (e.g. `printf 'y\n' | ...`)
        # still arrives in time because the pipe is filled before the read test runs.
        printf '%s' "$prompt_text" >&2
        # shellcheck disable=SC2034
        if IFS= read -r -t 0 <&0 2>/dev/null; then
            # Stdin has data ready — consume it with a short timeout as safety net.
            IFS= read -r -t 2 __value || __value=""
        else
            # Stdin is open but idle — return empty immediately (sub-second).
            __value=""
        fi
    fi

    # Assign back to the caller's variable by name.
    printf -v "$__varname" '%s' "$__value"
}

# ---------------------------------------------------------------------------
# safe_overwrite_file <source> <target>
#
# Installs <source> to <target> with full operator-safety guards:
#
#   1. If target does not exist:
#        - Prompt "Install <target>? [Y/n]" (default Y for first-time install).
#        - On yes: copy source to target, print confirmation.
#        - On no:  print recovery instruction, return 2.
#
#   2. If target exists and is identical to source (cmp -s):
#        - Silent no-op.  No prompt.  No output.  Return 0.
#
#   3. If target exists and differs from source:
#        - Show sizes and modification date of existing target.
#        - Prompt "Overwrite <target>? [y/N]" (default N — conservative).
#        - On yes:
#            a. Compute backup path ($HOME/.<basename>.before-install-<ts>.bak).
#            b. Copy target → backup.  On copy failure: print error, return 1.
#            c. Copy source → target.  Print "Updated: <target> (backup: <bak>)".
#        - On no:  print recovery instruction ("cp <source> <target>"), return 2.
#
# Arguments:
#   $1  source  — path to the new/replacement file
#   $2  target  — path to the file being managed (may or may not exist)
#
# Return codes:
#   0  success (installed, updated, or skipped — identical or declined cleanly)
#   1  backup write failure (does NOT proceed with install when this happens)
#   2  operator declined (recovery instructions printed to stdout)
# ---------------------------------------------------------------------------
safe_overwrite_file() {
    local source="$1"
    local target="$2"

    if [[ -z "$source" || -z "$target" ]]; then
        printf 'safe_overwrite.sh: safe_overwrite_file requires two arguments: <source> <target>\n' >&2
        return 1
    fi

    if [[ ! -r "$source" ]]; then
        printf 'safe_overwrite.sh: source file not readable: %s\n' "$source" >&2
        return 1
    fi

    # ---- Case 1: target does not exist (first-time install) ----------------
    if [[ ! -e "$target" ]]; then
        local response
        _prompt_tty "$(printf 'Install %s? [Y/n] ' "$target")" response
        case "${response:-Y}" in
            [yY]*)
                # Ensure parent directory exists.
                local target_dir
                target_dir="$(dirname "$target")"
                if [[ ! -d "$target_dir" ]]; then
                    printf 'safe_overwrite.sh: target directory does not exist: %s\n' "$target_dir" >&2
                    return 1
                fi
                cp "$source" "$target" || { printf 'safe_overwrite.sh: copy failed: %s -> %s\n' "$source" "$target" >&2; return 1; }
                printf 'Installed: %s\n' "$target"
                return 0
                ;;
            *)
                printf 'Skipped: %s\n' "$target"
                printf 'To install manually:\n'
                printf '  cp %s %s\n' "$source" "$target"
                return 2
                ;;
        esac
    fi

    # ---- Case 2: target exists and is identical to source ------------------
    if cmp -s "$source" "$target"; then
        # Silent no-op: identical content, nothing to do.
        return 0
    fi

    # ---- Case 3: target exists and differs from source ---------------------
    local existing_info
    existing_info="$(stat -c '%s bytes, modified %y' "$target" 2>/dev/null || printf 'unknown size/mtime')"
    local new_size
    new_size="$(stat -c '%s' "$source" 2>/dev/null || printf 'unknown') bytes"

    printf '\n'
    printf 'File differs: %s\n' "$target"
    printf '  Existing: %s\n' "$existing_info"
    printf '  New:      %s (from %s)\n' "$new_size" "$source"

    local bak
    bak="$(_safe_overwrite_backup_path "$target")"
    printf '  Backup would be saved to: %s\n' "$bak"
    printf '\n'

    local response
    _prompt_tty 'Overwrite? [y/N] ' response
    case "$response" in
        [yY]*)
            # Backup first.
            cp "$target" "$bak" || {
                printf 'safe_overwrite.sh: backup failed: %s -> %s\n' "$target" "$bak" >&2
                return 1
            }
            # Now overwrite.
            cp "$source" "$target" || {
                printf 'safe_overwrite.sh: copy failed after backup: %s -> %s\n' "$source" "$target" >&2
                printf '  Original is preserved at: %s\n' "$bak"
                return 1
            }
            printf 'Updated: %s (backup: %s)\n' "$target" "$bak"
            return 0
            ;;
        *)
            printf 'Skipped: %s\n' "$target"
            printf 'To update manually:\n'
            printf '  cp %s %s\n' "$source" "$target"
            return 2
            ;;
    esac
}

# ---------------------------------------------------------------------------
# backup_current_crontab <backup_path>
#
# Write the current user crontab to <backup_path>.
#
# Arguments:
#   $1  backup_path  — destination file for the crontab backup
#
# Return codes:
#   0  success (crontab written to backup_path)
#   1  failure (crontab -l failed for a reason other than "no crontab for",
#      with the refusal on stderr; or the write to backup_path failed)
#   2  no crontab currently set (nothing to back up; backup_path not written)
#
# Notes:
#   - The caller is responsible for deriving the backup_path (e.g., using
#     _safe_overwrite_backup_path or a hardcoded $HOME/.crontab.before-install-<ts>.bak).
#   - A return code of 2 is NOT an error — it means the system has no crontab
#     yet and there is nothing to preserve.
# ---------------------------------------------------------------------------
backup_current_crontab() {
    local backup_path="$1"

    if [[ -z "$backup_path" ]]; then
        printf 'safe_overwrite.sh: backup_current_crontab requires a <backup_path> argument\n' >&2
        return 1
    fi

    # A user with no crontab reads as an empty one; any other failure of
    # crontab -l is refused (see _safe_overwrite_read_crontab).
    local current_crontab
    current_crontab="$(_safe_overwrite_read_crontab)" || return 1

    if [[ -z "$current_crontab" ]]; then
        # No crontab for this user, or an empty one: nothing to back up.
        return 2
    fi

    # Write the crontab content to the backup file.
    printf '%s\n' "$current_crontab" > "$backup_path" 2>/dev/null || {
        printf 'safe_overwrite.sh: failed to write crontab backup to: %s\n' "$backup_path" >&2
        return 1
    }

    printf 'Crontab backed up to: %s\n' "$backup_path"
    return 0
}

# ---------------------------------------------------------------------------
# _safe_overwrite_list_backups <dir> <glob> <name_regex>
#
# Print the files in <dir> matching <glob> whose name (the basename) also
# matches the bash regex <name_regex>, one path per line, sorted by name.
# A backup family whose names carry a fixed-width timestamp
# (YYYYMMDD-HHMMSS) is thereby listed oldest first. The regex is what keeps
# a copy the operator renamed by hand out of the list: it is never compared
# against or pruned.
# ---------------------------------------------------------------------------
_safe_overwrite_list_backups() {
    local _dir="$1" _glob="$2" _regex="$3"
    local _f _name
    local -a _found=()
    for _f in "${_dir%/}"/$_glob; do
        [[ -f "$_f" ]] || continue
        _name="${_f##*/}"
        [[ "$_name" =~ $_regex ]] || continue
        _found+=("$_f")
    done
    [[ ${#_found[@]} -gt 0 ]] || return 0
    printf '%s\n' "${_found[@]}" | LC_ALL=C sort
}

# ---------------------------------------------------------------------------
# _safe_overwrite_crontab_backups
#
# Print the crontab backups in $HOME that this library wrote, one path per
# line, oldest first. Only names of the exact form
# .crontab.before-install-YYYYMMDD-HHMMSS.bak count, so a backup the
# operator copied or renamed by hand is never compared against or pruned.
# The timestamp is fixed-width, so name order is write order.
# ---------------------------------------------------------------------------
_safe_overwrite_crontab_backups() {
    _safe_overwrite_list_backups "$HOME" '.crontab.before-install-*.bak' \
        '^\.crontab\.before-install-[0-9]{8}-[0-9]{6}\.bak$'
}

# ---------------------------------------------------------------------------
# _safe_overwrite_pseudocron_backups
#
# Print the pseudocron.cfg backups in $HOME that install-pseudocron.sh
# wrote, oldest first: names of the exact form
# .pseudocron.cfg.before-install-YYYYMMDD-HHMMSS.bak only, the same rule as
# the crontab backups above.
# ---------------------------------------------------------------------------
_safe_overwrite_pseudocron_backups() {
    _safe_overwrite_list_backups "$HOME" '.pseudocron.cfg.before-install-*.bak' \
        '^\.pseudocron\.cfg\.before-install-[0-9]{8}-[0-9]{6}\.bak$'
}

# ---------------------------------------------------------------------------
# _safe_overwrite_backups_keep <kanban_root> <key> <default> <error_key> <who> <consequence>
#
# Resolve the backup count [install] <key> from <kanban_root>/kanban.cfg
# (<kanban_root> empty means $PGAI_AGENT_KANBAN_ROOT_PATH) and print it as
# plain decimal digits. Absent key, blank value or no kanban.cfg: prints
# <default>.
#
# Returns 0 with the count on stdout, or 1 with nothing on stdout and the
# dual-channel refusal on stderr when the value is not a whole number of 1
# or more. The refusal's error key is <error_key>; its message starts with
# "<who>: " and ends with <consequence>, the sentence saying what the
# caller leaves unchanged; its remedy is the sed edit that sets <key> to
# <default> inside [install].
# ---------------------------------------------------------------------------
_safe_overwrite_backups_keep() {
    local _root="${1:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
    local _key="$2" _default="$3" _error_key="$4" _who="$5" _consequence="$6"
    local _cfg="${_root%/}/kanban.cfg"
    local _value=""

    if [[ -n "$_root" && -f "$_cfg" ]]; then
        if ! declare -F read_ini >/dev/null 2>&1; then
            # shellcheck source=ini_parser.sh
            source "${_SAFE_OVERWRITE_LIB_DIR}/ini_parser.sh"
        fi
        _value="$(read_ini "$_cfg" install "$_key" "")" || _value=""
    fi

    if [[ -z "$_value" ]]; then
        printf '%s\n' "$_default"
        return 0
    fi

    # Drop leading zeros without arithmetic, which would read them as octal.
    local _digits="${_value#"${_value%%[!0]*}"}"
    if [[ ! "$_value" =~ ^[0-9]+$ || -z "$_digits" ]]; then
        _safe_overwrite_load_error_contract
        # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by
        # design, gating a destructive step. The count decides how many
        # backups survive pruning; 0 would delete every one and a guessed
        # number from 'abc' would delete backups nobody chose to lose, so
        # the caller stops before it writes or deletes anything. The remedy
        # edits the key inside [install] alone, under any header the
        # configuration reader accepts ("[install]", "[ install ]").
        pgai_emit_error_contract \
            "$_error_key" \
            "${_who}: [install] ${_key}='${_value}' in ${_cfg} is not an accepted value; it must be a whole number of 1 or more (default ${_default}). ${_consequence}" \
            "sed -i '/^[[:space:]]*\\[[[:space:]]*install[[:space:]]*\\]/,/^[[:space:]]*\\[/ s/^[[:space:]]*${_key}[[:space:]]*=.*/${_key} = ${_default}/' \"${_cfg}\""
        # CENSUS-ANCHOR: safe-overwrite-crontab-backups-keep-01
        return 1
    fi

    printf '%s\n' "$_digits"
    return 0
}

# ---------------------------------------------------------------------------
# _safe_overwrite_crontab_backups_keep [kanban_root]
#
# [install] crontab_backups_keep through _safe_overwrite_backups_keep:
# default 10, error key safe_overwrite.invalid_crontab_backups_keep.
# ---------------------------------------------------------------------------
_safe_overwrite_crontab_backups_keep() {
    _safe_overwrite_backups_keep "${1:-}" crontab_backups_keep 10 \
        "safe_overwrite.invalid_crontab_backups_keep" "safe_overwrite.sh" \
        "The crontab was not changed and no backup was written or removed."
}

# ---------------------------------------------------------------------------
# _safe_overwrite_pseudocron_backups_keep [kanban_root]
#
# [install] pseudocron_backups_keep through _safe_overwrite_backups_keep:
# default 10 (the crontab default, counted separately), error key
# install_pseudocron.invalid_pseudocron_backups_keep.
# ---------------------------------------------------------------------------
_safe_overwrite_pseudocron_backups_keep() {
    _safe_overwrite_backups_keep "${1:-}" pseudocron_backups_keep 10 \
        "install_pseudocron.invalid_pseudocron_backups_keep" "install-pseudocron.sh" \
        "pseudocron.cfg was not changed and no backup was written or removed."
}

# ---------------------------------------------------------------------------
# _safe_overwrite_prune_backups <keep> <what> <key> [path...]
#
# Delete all but the newest <keep> of <path>... (given oldest first, as the
# _safe_overwrite_*_backups listers print them) and, when any was deleted,
# print one line naming the counts and [install] <key>:
#   Removed N old <what> backup(s); kept the newest <keep> ([install] <key>).
# A kept file is never copied or rewritten, so it keeps its mode.
# ---------------------------------------------------------------------------
_safe_overwrite_prune_backups() {
    local _keep="$1" _what="$2" _key="$3"
    shift 3
    local -a _all=("$@")
    local _excess=$(( ${#_all[@]} - _keep ))
    [[ $_excess -gt 0 ]] || return 0
    local _i _removed=0
    for (( _i = 0; _i < _excess; _i++ )); do
        rm -f -- "${_all[$_i]}" && _removed=$((_removed + 1))
    done
    printf 'Removed %s old %s backup(s); kept the newest %s ([install] %s).\n' "$_removed" "$_what" "$_keep" "$_key"
    return 0
}

# ---------------------------------------------------------------------------
# _safe_overwrite_crontab_backup <backup_path> <reuse> <keep>
#
# The backup step safe_overwrite_crontab runs before it modifies a crontab:
#   1. Write the current crontab to <backup_path>, unless <reuse> is "true":
#      the crontab is byte-identical to the newest backup, which is
#      <backup_path> itself, so no new file is written. A failed write
#      prints the abort line and changes nothing else.
#   2. Delete all but the newest <keep> backups (see
#      _safe_overwrite_crontab_backups for which files count). <keep> is
#      [install] crontab_backups_keep, which safe_overwrite_crontab resolves
#      (and refuses when invalid) before anything is written.
#
# Returns 0 on success, 1 on a failed backup write.
# ---------------------------------------------------------------------------
_safe_overwrite_crontab_backup() {
    local _backup_path="$1"
    local _reuse="${2:-false}"
    local _keep="$3"

    if [[ "$_reuse" == "true" ]]; then
        printf 'Crontab unchanged since the newest backup; no new backup written: %s\n' "$_backup_path"
    elif ! backup_current_crontab "$_backup_path"; then
        printf 'safe_overwrite.sh: aborting — backup failed before crontab modification\n' >&2
        return 1
    fi

    local -a _all=()
    mapfile -t _all < <(_safe_overwrite_crontab_backups)
    _safe_overwrite_prune_backups "$_keep" crontab crontab_backups_keep "${_all[@]+"${_all[@]}"}"
    return 0
}

# ---------------------------------------------------------------------------
# merge_kanban_crontab <new_template> [managed_root] [commentary_file...]
#
# Reads the current crontab on stdin and prints the crontab to install on
# stdout: every line that is not kanban-managed, in its original order,
# with <new_template> wrapped in a marked block where the managed lines
# were -- in place of the first marked block for <managed_root>, or of the
# first unmarked managed line or "# Tier:" header when there is no block --
# so an operator job below the block keeps the PATH= the block sets. With
# no managed line at all the block is appended at the end. The block is
# separated from the kept lines around it by one blank line.
#
# A line is kanban-managed when it is
#   - inside a marked block written for the same <managed_root>:
#       # BEGIN pgai-agent-kanban managed block: <managed_root>
#       ...
#       # END pgai-agent-kanban managed block: <managed_root>
#     (markers are matched ignoring case and runs of whitespace; with no
#     <managed_root> the markers carry no ": <root>" suffix),
#   - outside any block, a job line of <managed_root> by the shared rule
#     (crontab_kanban_job_lines in crontab_python_path.sh, the lifecycle
#     module's crontab-job-lines verb): a wake, sweep or cleanup script under
#     <managed_root>/scripts/, the root written out, quoted, through $HOME,
#     ~ or a variable the crontab assigns above the line, or changed into
#     first (cd <root> && bash scripts/...). When no python3 can run that
#     rule, only the text match below applies,
#   - outside any block, a line naming <managed_root> as a path (followed by
#     "/", whitespace, a quote, ";" or end of line) that is one of the lines
#     the shipped templates carry: a job whose command is a script under
#     <managed_root>/scripts/ with the name of a script a template schedules
#     (or a wake*.sh dispatcher), a commented-out such job, or an assignment
#     of a variable a template assigns -- what an unmarked crontab from an
#     earlier install carries. Any other job, even one naming the root (one
#     that only logs under <managed_root>/logs/, say), is the operator's,
#   - a comment line identical to a comment line of <new_template> or of
#     any <commentary_file> (the other shipped tier templates), or a
#     "# Tier: small|medium|large" header -- the commentary an unmarked
#     earlier install wrote around those lines.
#
# Opt-in lines: a template line that is a commented-out job ("# 15 4 * * *
# ...") is an opt-in. A managed job that is that opt-in uncommented -- the
# same text, or a job writing to the same ">> <log>" target, so an edited
# copy counts; for a job of the shared rule, one whose ">>" target ends in
# /logs/<name> when <managed_root>/logs/<name> is the opt-in's log -- is
# printed in the opt-in's place, uncommented, so an opt-in the operator
# enabled stays enabled. The same text means the same text
# apart from double quotes, and is printed as the new template writes it.
# Job commands and log targets are read as shell words, so a quoted root
# (one holding a space included) and an unquoted one are both recognised. Every other managed job the new
# template does not carry is dropped; the caller lists what was dropped
# (see _crontab_removed_lines).
#
# Everything else -- the operator's own jobs, MAILTO/PATH assignments, a
# block written for a different install root -- is kept. Runs of blank
# lines in the kept part collapse to one. The output is the same on a
# second run over its own result.
#
# Returns 0 on success; 3 when a BEGIN marker for <managed_root> has no
# matching END marker (nothing is printed: guessing where the block ends
# could drop the operator's lines, so the caller must refuse).
# ---------------------------------------------------------------------------
merge_kanban_crontab() {
    local new_template="$1"
    local managed_root="${2:-}"
    shift 2 2>/dev/null || shift $#
    local commentary_files
    commentary_files="$(printf '%s\n' "$@")"
    local begin_marker="# BEGIN pgai-agent-kanban managed block"
    local end_marker="# END pgai-agent-kanban managed block"
    local text job_numbers=""
    text="$(cat; printf x)"
    text="${text%x}"
    if [[ -n "$managed_root" ]]; then
        begin_marker+=": ${managed_root}"
        end_marker+=": ${managed_root}"
        # The shared rule's job lines of the root; none when it cannot run.
        declare -F crontab_kanban_job_lines >/dev/null 2>&1 \
            || source "${_SAFE_OVERWRITE_LIB_DIR}/crontab_python_path.sh" 2>/dev/null
        job_numbers="$(crontab_kanban_job_lines "$managed_root" <<<"$text" 2>/dev/null)" || job_numbers=""
    fi

    printf '%s' "$text" | awk -v root="$managed_root" -v begin_marker="$begin_marker" \
        -v end_marker="$end_marker" -v template="$new_template" \
        -v commentary_files="$commentary_files" -v job_numbers="${job_numbers//$'\n'/ }" '
        function norm(s) {
            gsub(/[ \t]+/, " ", s); sub(/^ /, "", s); sub(/ $/, "", s)
            return tolower(s)
        }
        function unquoted(s) {
            gsub(/"/, "", s)
            return s
        }
        function uncomment(s) {
            sub(/^[ \t]*#/, "", s); sub(/^[ \t]+/, "", s)
            return s
        }
        function names_root(line,    i, rest, next_char) {
            if (root == "") return 0
            rest = line
            while ((i = index(rest, root)) > 0) {
                next_char = substr(rest, i + length(root), 1)
                if (next_char == "" || next_char ~ /[\/ \t"\047;]/) return 1
                rest = substr(rest, i + 1)
            }
            return 0
        }
        # Splits <s> into shell words, quotes removed: "a b"/c and a\ b/c
        # are one word each, so a root path holding a space stays whole.
        # Sets words[1..n] and returns n.
        function shell_words(s,    n, i, c, word, in_word, quote) {
            n = 0; word = ""; in_word = 0; quote = ""
            delete words
            for (i = 1; i <= length(s); i++) {
                c = substr(s, i, 1)
                if (quote != "") {
                    if (c == quote) quote = ""
                    else if (c == "\\" && quote == "\"" && i < length(s)) word = word substr(s, ++i, 1)
                    else word = word c
                } else if (c == " " || c == "\t") {
                    if (in_word) { words[++n] = word; word = ""; in_word = 0 }
                } else {
                    in_word = 1
                    if (c == "\"" || c == "\047") quote = c
                    else if (c == "\\" && i < length(s)) word = word substr(s, ++i, 1)
                    else word = word c
                }
            }
            if (in_word) words[++n] = word
            return n
        }
        # The command word of a cron job line (after the schedule and any
        # leading VAR=value assignments), unquoted, or "" when <line> is not
        # a job.
        function job_command(line,    n, start) {
            n = shell_words(line)
            if (n < 1) return ""
            if (words[1] ~ /^@[A-Za-z]+$/) start = 2
            else {
                if (n < 6) return ""
                for (start = 1; start <= 5; start++)
                    if (words[start] !~ /^[0-9*][0-9*,\/-]*$/) return ""
            }
            for (; start <= n; start++)
                if (words[start] !~ /^[A-Za-z_][A-Za-z0-9_]*=/) return words[start]
            return ""
        }
        function basename(path) {
            sub(/.*\//, "", path)
            return path
        }
        # The file a ">>" redirect appends to, unquoted, so a quoted and an
        # unquoted copy of one line name the same log.
        function log_target(line) {
            if (!match(line, />>/)) return ""
            if (shell_words(substr(line, RSTART + 2)) < 1) return ""
            return words[1]
        }
        function assigned_var(line) {
            if (!match(line, /^[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*=/)) return ""
            line = substr(line, RSTART, RLENGTH - 1)
            gsub(/[ \t]/, "", line)
            return line
        }
        # Records the scripts a template line schedules and the variables it
        # assigns, under <scripts_prefix> (the root, or the placeholder in a
        # raw template).
        function learn_template_line(tline, scripts_prefix,    cmd, var) {
            cmd = job_command(uncomment(tline))
            if (cmd != "" && index(cmd, scripts_prefix) == 1) template_scripts[basename(cmd)] = 1
            var = assigned_var(tline)
            if (var != "") template_vars[var] = 1
        }
        # A job line naming the root that runs a kanban script.
        function is_kanban_job(line,    cmd, name) {
            cmd = job_command(line)
            if (cmd == "" || index(cmd, root "/scripts/") != 1) return 0
            name = basename(cmd)
            return (name in template_scripts) || name ~ /^wake[A-Za-z0-9_.-]*\.sh$/
        }
        # A job line the shared rule names, still a job that runs a script
        # here, so a line numbered differently by the rule is never taken.
        function is_rule_job(line) {
            return (NR in rule_job) && index(line, "scripts/") > 0 && job_command(line) != ""
        }
        function is_managed_outside_block(line,    var) {
            if (is_rule_job(line)) return 1
            if (!names_root(line)) return 0
            if (line ~ /^[ \t]*#/) return is_kanban_job(uncomment(line))
            if (is_kanban_job(line)) return 1
            var = assigned_var(line)
            return var != "" && (var in template_vars)
        }
        # A managed job: keep it when it is an enabled opt-in of the new
        # template; otherwise it is dropped (the template line, if any,
        # takes its place).
        function take_managed(line,    n, lg, slot) {
            if (line ~ /^[ \t]*(#|$)/) return
            n = norm(line)
            if (n in template_active) return
            slot = 0
            if (unquoted(n) in optin_by_text) {
                # The opt-in as shipped (quoting aside): print the new
                # template text, so it carries the template quoting.
                slot = optin_by_text[unquoted(n)]
                line = optin_body[slot]
            }
            else if ((lg = log_target(line)) != "" && (lg in optin_by_log)) slot = optin_by_log[lg]
            else if (lg != "" && is_rule_job(line) && match(lg, /\/logs\/[^\/]+$/) \
                && ((root substr(lg, RSTART)) in optin_by_log)) slot = optin_by_log[root substr(lg, RSTART)]
            if (slot) enabled[slot] = (slot in enabled) ? enabled[slot] "\n" line : line
        }
        BEGIN {
            norm_begin = norm(begin_marker); norm_end = norm(end_marker)
            rule_count = split(job_numbers, rule_numbers, " ")
            for (i = 1; i <= rule_count; i++) rule_job[rule_numbers[i]] = 1
            while ((getline tline < template) > 0) {
                template_lines[++template_count] = tline
                if (tline ~ /^[ \t]*#/) {
                    template_comments[norm(tline)] = 1
                    body = uncomment(tline)
                    if (job_command(body) != "") {
                        optin_by_text[unquoted(norm(body))] = template_count
                        optin_body[template_count] = body
                        if ((lg = log_target(body)) != "") optin_by_log[lg] = template_count
                    }
                } else if (tline ~ /[^ \t]/) {
                    template_active[norm(tline)] = 1
                }
                if (root != "") learn_template_line(tline, root "/scripts/")
            }
            close(template)
            file_count = split(commentary_files, extra_files, "\n")
            for (f = 1; f <= file_count; f++) {
                if (extra_files[f] == "") continue
                while ((getline tline < extra_files[f]) > 0) {
                    if (tline ~ /^[ \t]*#/) template_comments[norm(tline)] = 1
                    learn_template_line(tline, "__KANBAN_ROOT__/scripts/")
                }
                close(extra_files[f])
            }
        }
        # Where the block goes: after kept[anchor], so the first managed
        # line found sets it and a later one never moves it.
        function mark_anchor() {
            if (!anchored) { anchored = 1; anchor = kept_count }
        }
        function print_block(    i) {
            if (printed) print ""
            print begin_marker
            for (i = 1; i <= template_count; i++)
                print ((i in enabled) ? enabled[i] : template_lines[i])
            print end_marker
            printed = 1; pending_blank = 1
        }
        {
            n = norm($0)
            if (in_block) {
                if (n == norm_end) in_block = 0
                else take_managed($0)
                next
            }
            if (n == norm_begin) { mark_anchor(); in_block = 1; next }
            if (is_managed_outside_block($0)) { mark_anchor(); take_managed($0); next }
            if (n ~ /^#/ && (n in template_comments)) next
            if (n ~ /^# ?tier: ?(small|medium|large)$/) { mark_anchor(); next }
            kept[++kept_count] = $0
        }
        END {
            if (in_block) exit 3
            printed = 0; pending_blank = 0
            if (anchored && anchor == 0) print_block()
            for (i = 1; i <= kept_count; i++) {
                if (kept[i] !~ /^[ \t]*$/) {
                    if (pending_blank) { print ""; pending_blank = 0 }
                    print kept[i]; printed = 1
                } else if (printed) pending_blank = 1
                if (anchored && anchor == i) print_block()
            }
            if (!anchored) print_block()
        }'
}

# ---------------------------------------------------------------------------
# _crontab_removed_lines <before> <after>
#
# Prints each job or assignment line of the crontab text <before> that the
# crontab text <after> does not carry (compared ignoring runs of whitespace
# and double quotes, so a line the new template only quotes is not listed),
# in <before>'s order. Comments and blank lines are not listed.
# ---------------------------------------------------------------------------
_crontab_removed_lines() {
    awk '
        function norm(s) {
            gsub(/"/, "", s)
            gsub(/[ \t]+/, " ", s); sub(/^ /, "", s); sub(/ $/, "", s)
            return s
        }
        FNR == NR { after[norm($0)] = 1; next }
        {
            n = norm($0)
            if (n == "" || n ~ /^#/ || (n in after)) next
            print $0
        }' <(printf '%s\n' "$2") <(printf '%s\n' "$1")
}

# ---------------------------------------------------------------------------
# _crontab_kept_line_count <merged> [managed_root]
#
# Prints how many non-blank lines of the crontab text <merged> (the output
# of merge_kanban_crontab) sit outside the kanban block for <managed_root>:
# the lines the merge kept.
# ---------------------------------------------------------------------------
_crontab_kept_line_count() {
    local begin="# BEGIN pgai-agent-kanban managed block" end="# END pgai-agent-kanban managed block"
    if [[ -n "${2:-}" ]]; then
        begin+=": $2"
        end+=": $2"
    fi
    printf '%s\n' "$1" | awk -v begin="$begin" -v end="$end" '
        $0 == begin { in_block = 1; next }
        in_block { if ($0 == end) in_block = 0; next }
        /[^ \t]/ { n++ }
        END { print n + 0 }'
}

# ---------------------------------------------------------------------------
# _crontab_print_dropped_lines <before> <after>
#
# Before a prompt: prints how many kanban-managed lines the crontab text
# <after> (the merge) drops from <before> and lists each one; prints
# nothing when the merge drops none (see _crontab_removed_lines).
# ---------------------------------------------------------------------------
_crontab_print_dropped_lines() {
    local -a dropped_lines=()
    mapfile -t dropped_lines < <(_crontab_removed_lines "$1" "$2")
    if [[ ${#dropped_lines[@]} -gt 0 ]]; then
        printf 'It removes %s kanban-managed line(s) the new template does not carry:\n' "${#dropped_lines[@]}"
        printf '  - %s\n' "${dropped_lines[@]}"
    fi
}

# ---------------------------------------------------------------------------
# _safe_overwrite_crontab_merged <current_crontab> <new_template> <managed_root> [commentary_file...]
#
# Prints the crontab merge_kanban_crontab makes of <current_crontab>.
# Returns 1, printing nothing on stdout and the dual-channel refusal
# (safe_overwrite.crontab_block_without_end) on stderr, when the current
# crontab has a BEGIN marker for <managed_root> with no END marker; the
# remedy names the exact END line to add.
# ---------------------------------------------------------------------------
_safe_overwrite_crontab_merged() {
    local current_crontab="$1" new_template="$2" managed_root="$3"
    shift 3
    local merged merge_rc=0
    merged="$(printf '%s\n' "$current_crontab" \
        | merge_kanban_crontab "$new_template" "$managed_root" "$@")" || merge_rc=$?
    if [[ "$merge_rc" -ne 0 ]]; then
        local suffix="${managed_root:+: ${managed_root}}"
        _safe_overwrite_load_error_contract
        # BLOCK-WORTHY (docs/blocking-site-census.md): a destructive-path
        # guard. Guessing where an open block ends could drop the operator's
        # lines below it, so nothing is written until the block is closed.
        pgai_emit_error_contract \
            "safe_overwrite.crontab_block_without_end" \
            "safe_overwrite.sh: the current crontab has a \"# BEGIN pgai-agent-kanban managed block${suffix}\" line with no matching END line; refusing to guess where the block ends. The crontab was not changed and no backup was written." \
            "crontab -e  # end the block with this line: # END pgai-agent-kanban managed block${suffix}"
        # CENSUS-ANCHOR: safe-overwrite-crontab-block-without-end-01
        return 1
    fi
    printf '%s\n' "$merged"
}

# ---------------------------------------------------------------------------
# _safe_overwrite_crontab_apply <current_crontab> <merged> <backup_file> <reuse> <managed_root> <keep>
#
# When <merged> is the same text as <current_crontab>, says the crontab is
# unchanged and returns 0, writing neither the crontab nor a backup.
# Otherwise backs up <current_crontab> (when non-empty; see
# _safe_overwrite_crontab_backup, which keeps the newest <keep> backups),
# installs <merged>, then reports how many other lines were kept and lists
# each line the merge dropped with the backup path. Returns 1, installing
# nothing, when the backup fails; 1 when the install fails.
# ---------------------------------------------------------------------------
_safe_overwrite_crontab_apply() {
    local current_crontab="$1" merged="$2" backup_file="$3" backup_reuse="$4" managed_root="$5" keep="$6"
    if [[ "$merged" == "$current_crontab" ]]; then
        printf 'Crontab unchanged: it already holds these lines; nothing written and no backup made.\n'
        return 0
    fi
    if [[ -n "$current_crontab" ]]; then
        _safe_overwrite_crontab_backup "$backup_file" "$backup_reuse" "$keep" || return 1
    fi
    printf '%s\n' "$merged" | _run_crontab - || {
        printf 'safe_overwrite.sh: crontab install failed; original preserved at: %s\n' "$backup_file" >&2
        return 1
    }
    if [[ -z "$current_crontab" ]]; then
        printf 'Crontab installed.\n'
        return 0
    fi
    printf 'Crontab updated (%s other line(s) kept). Backup: %s\n' \
        "$(_crontab_kept_line_count "$merged" "$managed_root")" "$backup_file"
    local -a removed_lines=()
    mapfile -t removed_lines < <(_crontab_removed_lines "$current_crontab" "$merged")
    if [[ ${#removed_lines[@]} -gt 0 ]]; then
        printf 'Removed %s kanban-managed line(s) the new template does not carry (each is in the backup %s):\n' \
            "${#removed_lines[@]}" "$backup_file"
        printf '  - %s\n' "${removed_lines[@]}"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# safe_overwrite_crontab <new_template> [force_overwrite] [managed_root]
#
# Handle all three crontab states with prompts, backup, and recovery instructions.
#
# Before any of them, and before anything is written: a crontab -l that
# fails other than with "no crontab for" is refused
# (safe_overwrite.crontab_unreadable, return 1), and so is an invalid
# [install] crontab_backups_keep (return 1), a first install included. A
# merge that leaves the crontab as it is says so and writes neither the
# crontab nor a backup. A backup never takes the name of an existing one.
#
#   Forced (force_overwrite=true -- an explicit tier), any state:
#         - No prompt.  The current crontab is backed up (when non-empty),
#           then merge_kanban_crontab rewrites only the kanban-managed lines
#           for <managed_root>; every other line is kept, and an opt-in line
#           the operator enabled stays enabled.  Every line the merge drops
#           is listed after the update, with the backup path.
#
#   (a) No existing crontab (or empty):
#         - "No existing crontab found."
#         - "Install PGAI Kanban crontab now? [Y/n]"  (default Y)
#         - On yes: crontab "$new_template"
#         - On no:  print "  crontab $new_template", return 2.
#
#   (b) Existing crontab with PGAI entries (wake-batch.sh lines):
#         - Show matching PGAI lines (up to 10).
#         - Say what the update changes: only the kanban-managed lines for
#           <managed_root> are rewritten (merge_kanban_crontab, as in Forced),
#           how many other lines are kept, and each line it would drop.
#         - Derive backup path; announce it.
#         - "Update the kanban-managed lines? [y/N]"  (default N — conservative)
#         - On yes: backup, then install the merged crontab and list each
#           dropped line with the backup path.
#         - On no:  "Crontab unchanged.", return 2.
#
#   (c) Existing crontab with no PGAI entries:
#         - Show first 5 lines of existing crontab.
#         - Say what installing changes: only the kanban-managed lines for
#           <managed_root>, added as a marked block (merge_kanban_crontab, as
#           in Forced); how many other lines are kept, and each line it
#           would drop.
#         - Derive backup path; announce it.
#         - "Add the kanban-managed lines (your other lines are kept)? [y/N]"
#           (default N)
#         - On yes: backup, then install the merged crontab and list each
#           dropped line with the backup path.
#         - On no:  "Crontab unchanged.", return 2.
#
# Arguments:
#   $1  new_template    — path to the new crontab template file to install
#   $2  force_overwrite — optional; "true" skips the prompts and applies the
#                         template by merge (see Forced above).  Intended for an
#                         explicit --wake-tier, where the operator has chosen a
#                         tier and expects it applied without losing their own
#                         cron jobs.
#   $3  managed_root    — optional; the install root whose lines are
#                         kanban-managed (see merge_kanban_crontab).  Without
#                         it only a marked block with no root suffix is
#                         treated as managed.  Its kanban.cfg supplies
#                         [install] crontab_backups_keep.
#   $4… commentary_file — optional; passed through to merge_kanban_crontab
#                         (the shipped tier templates, so commentary an
#                         unmarked earlier install of another tier wrote is
#                         recognised as kanban-managed).
#
# Return codes:
#   0  success (crontab installed, updated, or operator chose to skip cleanly)
#   1  backup failure, a crontab that cannot be read, a refused [install]
#      crontab_backups_keep, or an unterminated managed block
#      (safe_overwrite.crontab_block_without_end) (aborts — does NOT install
#      the new crontab)
#   2  operator declined (recovery instructions printed), or no terminal and
#      no PGAI_CRONTAB_CONFIRM=1 (safe_overwrite.crontab_no_terminal)
# ---------------------------------------------------------------------------
safe_overwrite_crontab() {
    # Confirm-gate mechanism:
    #   When no TTY is available AND PGAI_CRONTAB_CONFIRM is not set to "1",
    #   this function declines immediately (returns 2) rather than silently
    #   defaulting to Y on the no-TTY timeout path.  Callers that need
    #   non-interactive installs must export PGAI_CRONTAB_CONFIRM=1 first.
    #   Interactive (TTY-attached) runs are not affected by this gate.
    local new_template="$1"
    local force_overwrite="${2:-false}"
    local managed_root="${3:-}"
    local -a commentary_files=("${@:4}")

    if [[ -z "$new_template" ]]; then
        printf 'safe_overwrite.sh: safe_overwrite_crontab requires a <new_template> argument\n' >&2
        return 1
    fi

    if [[ ! -r "$new_template" ]]; then
        printf 'safe_overwrite.sh: crontab template not readable: %s\n' "$new_template" >&2
        return 1
    fi

    # No-TTY explicit-confirm gate.
    # Check whether we have a controlling terminal using the same silent
    # exec 3<>/dev/tty test that _prompt_tty uses.  If there is no TTY AND the caller did not
    # export PGAI_CRONTAB_CONFIRM=1, decline immediately to avoid silent overwrite.
    local _soc_tty_ok=false
    if { exec 3<>/dev/tty; } 2>/dev/null; then
        exec 3>&-
        _soc_tty_ok=true
    fi
    if [[ "$_soc_tty_ok" == "false" && "${PGAI_CRONTAB_CONFIRM:-}" != "1" ]]; then
        _safe_overwrite_load_error_contract
        # BLOCK-WORTHY (docs/blocking-site-census.md): an approval by design.
        # With no terminal nobody can answer the prompt, and its default
        # would change the operator's crontab without consent.
        pgai_emit_error_contract \
            "safe_overwrite.crontab_no_terminal" \
            "safe_overwrite.sh: no terminal is attached and PGAI_CRONTAB_CONFIRM is not set to 1, so nobody can confirm the crontab change; the crontab was not changed and no backup was written." \
            "export PGAI_CRONTAB_CONFIRM=1  # then run the same command again"
        # CENSUS-ANCHOR: safe-overwrite-crontab-no-terminal-01
        return 2
    fi

    # A crontab that cannot be read is refused, never taken for an empty one.
    local current_crontab
    current_crontab="$(_safe_overwrite_read_crontab)" || return 1

    # The backup count is resolved, and refused when invalid, before any
    # path below writes the crontab -- a first install included.
    local backup_keep
    backup_keep="$(_safe_overwrite_crontab_backups_keep "$managed_root")" || return 1

    # Derive backup path for the forced path and cases (b) and (c): never
    # the name of a backup that already exists.
    local backup_file
    backup_file="$(_safe_overwrite_backup_path crontab)"

    # A crontab byte-identical to the newest backup is already preserved:
    # name that backup instead of writing another copy of it.
    local backup_reuse=false newest_backup=""
    newest_backup="$(_safe_overwrite_crontab_backups | tail -n 1)"
    if [[ -n "$current_crontab" && -n "$newest_backup" ]] \
        && printf '%s\n' "$current_crontab" | cmp -s - "$newest_backup"; then
        backup_file="$newest_backup"
        backup_reuse=true
    fi

    # ---- Forced: rewrite only the kanban-managed lines -------------------
    if [[ "$force_overwrite" == "true" ]]; then
        local merged
        merged="$(_safe_overwrite_crontab_merged "$current_crontab" "$new_template" "$managed_root" \
            "${commentary_files[@]+"${commentary_files[@]}"}")" || return 1
        printf 'Tier override requested — rewriting kanban-managed lines only; every other crontab line is kept.\n'
        _safe_overwrite_crontab_apply "$current_crontab" "$merged" "$backup_file" \
            "$backup_reuse" "$managed_root" "$backup_keep"
        return
    fi

    # ---- Case (a): No existing crontab ------------------------------------
    if [[ -z "$current_crontab" ]]; then
        printf 'No existing crontab found.\n'
        local response
        _prompt_tty 'Install PGAI Kanban crontab now? [Y/n] ' response
        case "${response:-Y}" in
            [yY]*)
                _run_crontab "$new_template" || {
                    printf 'safe_overwrite.sh: crontab install failed\n' >&2
                    return 1
                }
                printf 'Crontab installed.\n'
                return 0
                ;;
            *)
                printf 'Crontab not installed.\n'
                printf 'To install manually:\n'
                printf '  crontab %s\n' "$new_template"
                return 2
                ;;
        esac
    fi

    # ---- Case (b): Existing crontab has PGAI entries ----------------------
    # Detection: wake-batch.sh (provider-agnostic dispatcher, current layout).
    # The update is the same merge as the forced path: only the
    # kanban-managed lines change, so the operator's own jobs survive a yes.
    if grep -qE 'wake-batch\.sh' <<< "$current_crontab"; then
        local merged
        merged="$(_safe_overwrite_crontab_merged "$current_crontab" "$new_template" "$managed_root" \
            "${commentary_files[@]+"${commentary_files[@]}"}")" || return 1
        printf 'Existing crontab has PGAI Kanban entries:\n'
        printf '%s\n' "$current_crontab" | grep -E 'wake-batch\.sh' | head -10
        printf '...\n'
        printf '\n'
        printf 'Updating rewrites only the kanban-managed lines%s; the other %s line(s) are kept, in place.\n' \
            "${managed_root:+ for $managed_root}" "$(_crontab_kept_line_count "$merged" "$managed_root")"
        _crontab_print_dropped_lines "$current_crontab" "$merged"
        printf 'Updating will back up current crontab to: %s\n' "$backup_file"

        local response
        _prompt_tty 'Update the kanban-managed lines? [y/N] ' response

        case "${response:-no}" in
            [yY]*)
                _safe_overwrite_crontab_apply "$current_crontab" "$merged" "$backup_file" \
                    "$backup_reuse" "$managed_root" "$backup_keep"
                return
                ;;
            *)
                printf 'Crontab unchanged.\n'
                return 2
                ;;
        esac
    fi

    # ---- Case (c): Existing crontab with no PGAI entries ------------------
    # The same merge as case (b): the operator's own lines are kept and the
    # kanban-managed lines are added as a marked block, so a yes never
    # discards a job that is not the kanban's.
    local merged
    merged="$(_safe_overwrite_crontab_merged "$current_crontab" "$new_template" "$managed_root" \
        "${commentary_files[@]+"${commentary_files[@]}"}")" || return 1

    printf 'Existing crontab found (no PGAI entries detected):\n'
    printf '%s\n' "$current_crontab" | head -5
    printf '...\n'
    printf '\n'
    printf 'Installing changes only the kanban-managed lines%s, written as a marked block; the other %s line(s) are kept, in place.\n' \
        "${managed_root:+ for $managed_root}" "$(_crontab_kept_line_count "$merged" "$managed_root")"
    _crontab_print_dropped_lines "$current_crontab" "$merged"
    printf 'Installing will back up current crontab to: %s\n' "$backup_file"

    local response
    _prompt_tty 'Add the kanban-managed lines (your other lines are kept)? [y/N] ' response

    case "${response:-no}" in
        [yY]*)
            _safe_overwrite_crontab_apply "$current_crontab" "$merged" "$backup_file" \
                "$backup_reuse" "$managed_root" "$backup_keep"
            return
            ;;
        *)
            printf 'Crontab unchanged.\n'
            return 2
            ;;
    esac
}

# ---------------------------------------------------------------------------
# warn_if_empty_crontab
#
# Post-install sanity check.  If crontab is currently empty (or absent),
# print a loud WARNING with recovery instructions.
#
# Intended to be called at the END of install.sh after all crontab handling
# has completed.  An empty crontab after a successful install is a red flag
# indicating that wake scripts will not fire.
#
# The recovery command it prints is install-crontab.sh, which renders the
# tier template's placeholders (__KANBAN_ROOT__, __PYTHON_PATH__, __CLAUDE_PATH__) before
# installing it -- never the raw template, whose placeholder paths would
# make every installed line fail.
#
# Arguments:
#   $1  tier         — optional; the wake tier to name in the recovery
#                      command (small|medium|large). Default: small, the
#                      tier install-crontab.sh itself defaults to.
#   $2  kanban_root  — optional; the install root whose install-crontab.sh
#                      the recovery command runs (install-crontab.sh passes
#                      its resolved root). Default: $PGAI_AGENT_KANBAN_ROOT_PATH,
#                      then the install this library sits in (<root>/scripts/lib);
#                      no fixed path under $HOME is assumed.
#
# Return codes:
#   0  crontab is non-empty — no warning printed
#   1  crontab is empty or absent — warning printed with recovery instructions
# ---------------------------------------------------------------------------
warn_if_empty_crontab() {
    local _tier="${1:-small}"
    local _root="${2:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
    [[ -n "$_root" ]] || _root="${_SAFE_OVERWRITE_LIB_DIR%/scripts/lib}"
    local current_crontab
    current_crontab="$(_run_crontab -l 2>/dev/null)"

    if [[ -z "$current_crontab" ]]; then
        printf '\n'
        printf '!!! WARNING: crontab is empty after install !!!\n'
        printf 'Wake scripts will NOT fire. The autonomous chain is halted.\n'
        printf '\n'
        printf 'This may indicate the crontab install step was declined or failed.\n'
        printf 'To recover, re-run the crontab installer (it renders the template first):\n'
        printf '\n'
        printf '  %q --wake-tier=%s --yes\n' "${_root%/}/scripts/install-crontab.sh" "$_tier"
        printf '\n'
        printf 'Or restore from a backup (look in %s for .crontab.before-install-*.bak files):\n' "$HOME"
        printf '\n'
        printf '  ls %s/.crontab.before-install-*.bak\n' "$HOME"
        printf '  crontab %s/.crontab.before-install-<timestamp>.bak\n' "$HOME"
        printf '\n'
        return 1
    fi

    return 0
}
