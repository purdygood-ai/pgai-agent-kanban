#!/usr/bin/env bash
# team/scripts/lib/path_builtins.sh
#
# Path, clock and case helpers that answer with shell builtins alone, so a
# script that starts can work out its paths, its timestamps and its keys
# without starting a process for dirname, date or tr.
#
# Sourcing this file defines functions and nothing else: it prints nothing,
# sets no variable, runs no command and may be sourced any number of times.
#
# ===========================================================================
# CALLING CONVENTION
# ===========================================================================
#
# Every helper writes its answer into the variable named by its first
# argument (printf -v), never to stdout. Call it as a plain command:
#
#     path_dirname_into _dir "$file"            # right: no process
#     _dir="$(path_dirname_into ...)"           # wrong: the $( ) forks
#
# VAR may be any assignable name, including an array element ("a[k]"). It
# must not be one of the helpers' own locals: a name starting with _pb_, or
# OLDPWD or CDPATH for path_abs_dir_into. No helper starts a process, uses a
# command substitution or a subshell, or touches any variable but VAR (and,
# for path_abs_dir_into, the working directory it puts back).
#
# ===========================================================================
# HELPERS
# ===========================================================================
#
# path_dirname_into VAR PATH
#     VAR = what `dirname -- PATH` prints, without its newline. Trailing
#     slashes are ignored, a PATH without a slash gives ".", a PATH of only
#     slashes gives "/", and an empty PATH gives ".":
#       a -> .   a/ -> .   a/b -> a   a//b// -> a   / -> /   /a -> /
#       //a -> /   . -> .   "" -> .
#     Status 0 always.
#
# path_abs_dir_into VAR PATH
#     VAR = what `$(cd "$(dirname PATH)" && pwd)` gives: the absolute,
#     logical (symlinks kept, as pwd prints them) directory holding PATH,
#     relative paths read from the current directory. It runs the builtin
#     cd in the current shell and changes back before it returns; PWD,
#     OLDPWD and CDPATH (set, unset or exported) are as they were.
#     Differences from the cd form, each where that form is wrong:
#       - CDPATH is never searched. The cd form, under a CDPATH that holds
#         a matching directory, goes there and prints its name twice.
#       - A directory named "-" is that directory, not $OLDPWD, and one
#         starting with "-" is a directory, not a cd option.
#     When the directory does not exist or cannot be entered, cd's own
#     message goes to stderr (as the cd form's does), VAR is set to "" and
#     the status is 1. If the shell cannot change back to where it was (its
#     directory was removed meanwhile), VAR keeps the answer, a message
#     naming that directory goes to stderr and the status is 1.
#
# path_lexical_into VAR PATH
#     VAR = PATH as an absolute path with every empty, "." and ".."
#     component resolved by its text alone: what `realpath -m -s PATH`
#     prints, except that a leading "//" reads as "/". A relative PATH is
#     read from $PWD; nothing has to exist and no symlink is followed, so
#     a path through a symlink keeps the symlink's name. ".." at the top
#     stays at "/":
#       /a/./b// -> /a/b   /a/b/../c -> /a/c   /.. -> /   a -> $PWD/a
#     Status 0 always.
#
# clock_epoch_into VAR
#     VAR = what `date +%s` prints: seconds since the epoch. Reads
#     $EPOCHSECONDS (bash 5); on an older bash, printf '%(%s)T'. Status 0.
#
# clock_iso_seconds_into VAR [EPOCH]
#     VAR = what `date -Iseconds` prints for EPOCH (default: now), in the
#     zone TZ names: 2026-01-31T09:05:00+05:30. The UTC offset carries its
#     colon (printf's %z alone writes +0530); UTC is +00:00.
#
# clock_compact_stamp_into VAR [EPOCH]
#     VAR = what `date +%Y%m%d-%H%M%S` prints for EPOCH (default: now):
#     20260131-090500.
#
# clock_format_into VAR FORMAT [EPOCH]
#     VAR = EPOCH (default: now) formatted by strftime(3) FORMAT, which is
#     what `date +FORMAT` prints for every conversion strftime shares with
#     date (not date's own %N or %:z). FORMAT must not contain ")".
#
#     To take several stamps of one second, read the clock once and pass
#     the epoch on:
#       clock_epoch_into _now
#       clock_compact_stamp_into _stamp "$_now"
#     A clock helper given an EPOCH that is not a whole number leaves VAR
#     as it was, lets printf report it on stderr and returns 1.
#
# ascii_lower_into VAR VALUE
# ascii_upper_into VAR VALUE
#     VAR = VALUE lower-cased (${VALUE,,}) or upper-cased (${VALUE^^}):
#     what `tr '[:upper:]' '[:lower:]'` and its upper-case twin print.
#     FOR ASCII ONLY: configuration keys, enumeration values, role and
#     state names. Bash changes case by the current locale, so a value
#     holding non-ASCII text, or one read under a locale whose case rules
#     differ for ASCII letters (Turkish dotted and dotless i), may not match
#     tr. Status 0.
#
# ===========================================================================
# SOURCING
# ===========================================================================
#
# A script sources this before its first path or time computation, from a
# directory it has already located:
#
#     source "${_lib_dir}/path_builtins.sh"
#
# Bash 4.2 or later (printf -v, %(...)T, ${v,,}); bash 5 for $EPOCHSECONDS.

path_dirname_into() {
    local _pb_path="$2"
    # Empty, or slashes only.
    if [[ "$_pb_path" != *[!/]* ]]; then
        if [[ -z "$_pb_path" ]]; then
            printf -v "$1" '%s' "."
        else
            printf -v "$1" '%s' "/"
        fi
        return 0
    fi
    # Drop trailing slashes, then the last component.
    _pb_path="${_pb_path%"${_pb_path##*[!/]}"}"
    if [[ "$_pb_path" != */* ]]; then
        printf -v "$1" '%s' "."
        return 0
    fi
    _pb_path="${_pb_path%/*}"
    # What is left was the root ("/a", "//a") or ends in separating slashes.
    if [[ "$_pb_path" != *[!/]* ]]; then
        printf -v "$1" '%s' "/"
        return 0
    fi
    printf -v "$1" '%s' "${_pb_path%"${_pb_path##*[!/]}"}"
}

path_abs_dir_into() {
    # OLDPWD and CDPATH are local, so cd's write to OLDPWD and the blank
    # CDPATH are undone on return, whatever state the caller had them in.
    local _pb_dir _pb_here="$PWD" OLDPWD CDPATH=""
    path_dirname_into _pb_dir "$2"
    [[ "$_pb_dir" == "-" ]] && _pb_dir="./-"
    printf -v "$1" '%s' ""
    cd -- "$_pb_dir" || return 1
    printf -v "$1" '%s' "$PWD"
    if ! cd -- "$_pb_here"; then
        printf '%s\n' "path_abs_dir_into: could not change back to ${_pb_here} after resolving ${2}; the shell is now in ${PWD}" >&2
        return 1
    fi
    # Under set -o physical the cd back writes the physical form; keep the caller's.
    PWD="$_pb_here"
}

path_lexical_into() {
    local _pb_rest="$2" _pb_part _pb_out=""
    [[ "$_pb_rest" == /* ]] || _pb_rest="${PWD%/}/${_pb_rest}"
    _pb_rest+="/"
    while [[ -n "$_pb_rest" ]]; do
        _pb_part="${_pb_rest%%/*}"
        _pb_rest="${_pb_rest#*/}"
        case "$_pb_part" in
            "" | .) ;;
            ..) _pb_out="${_pb_out%/*}" ;;
            *) _pb_out+="/${_pb_part}" ;;
        esac
    done
    printf -v "$1" '%s' "${_pb_out:-/}"
}

clock_epoch_into() {
    if [[ -n "${EPOCHSECONDS:-}" ]]; then
        printf -v "$1" '%s' "$EPOCHSECONDS"
    else
        printf -v "$1" '%(%s)T' -1
    fi
}

clock_iso_seconds_into() {
    local _pb_stamp
    printf -v _pb_stamp '%(%Y-%m-%dT%H:%M:%S%z)T' "${2:--1}" || return 1
    printf -v "$1" '%s:%s' "${_pb_stamp%??}" "${_pb_stamp: -2}"
}

clock_compact_stamp_into() {
    clock_format_into "$1" '%Y%m%d-%H%M%S' "${2:--1}"
}

clock_format_into() {
    local _pb_stamp
    printf -v _pb_stamp "%(${2})T" "${3:--1}" || return 1
    printf -v "$1" '%s' "$_pb_stamp"
}

ascii_lower_into() {
    printf -v "$1" '%s' "${2,,}"
}

ascii_upper_into() {
    printf -v "$1" '%s' "${2^^}"
}
