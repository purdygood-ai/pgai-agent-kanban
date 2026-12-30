#!/usr/bin/env bash
# team/scripts/lib/md_field.sh
#
# The one bash reader of a "## Heading" section in a markdown file
# (status.md, release-state.md, task READMEs, requirement and bug files).
# read_md_field and read_md_fields parse nothing themselves: they run the
# light section reader's own CLI, the "read" subcommand of the
# pgai_agent_kanban.lib.md_sections module (the readers task_status
# re-exports), so bash and Python read every section by the same rules
# (read_section's docstring states them: heading match, blank lines, end
# of section, missing heading versus empty value, CRLF).
#
# SOURCE THIS FILE; do not execute it directly. Sourcing defines the
# functions and resolves this tree's package root (scripts/lib/../..) once,
# with shell builtins alone: it starts no process, sets no shell options,
# installs no trap, parses no arguments and exports nothing. It loads
# pp_run_ops.sh from beside it only when no pp_run_ops is defined yet, for
# the callers that use pp_run_ops after sourcing this file, so a pp_run_ops
# the caller already defined (a wrapper, a test stub) stays the active one.
# The readers never use pp_run_ops: each call starts python3 directly, with
# PYTHONPATH composed as pp_run_ops composes it (the caller's PYTHONPATH,
# then this file's own tree, then KANBAN_ROOT when set and different), so
# the reader runs from this file's own tree whatever pp_run_ops is defined
# around it. One call starts exactly one process, python3: no subshell, no
# command substitution, no dirname or realpath.
#
#   # From team/scripts/<dir>/*.sh:
#   # shellcheck source=../lib/md_field.sh
#   source "$(dirname "${BASH_SOURCE[0]}")/../lib/md_field.sh"
#
# FUNCTIONS
# ---------
# read_md_field [--value | --drop-comments] [READING...] [--] <file> <heading> [<heading>...]
#
#   <file>     the markdown file to read.
#   <heading>  a heading name without the leading "## " (e.g. "Active RC").
#
#   Output, default (body) mode -- exactly one <heading>:
#     the section body with surrounding whitespace removed, every line
#     kept; an empty line when the heading is present with no body. With
#     --drop-comments every complete HTML comment is removed from the body
#     first (the template's "<!-- One of: ... -->" line above a ## State
#     value), so that body reads as the value alone.
#   Output, --value mode -- one or more <heading>s:
#     one line per heading, in the order named: the first value line of
#     its body (blank, "#" comment and HTML comment lines skipped, a "---"
#     rule ends the walk), or an empty line when the heading has no value
#     or is absent.
#
#   READING (any of these; each defaults to the status.md reading, in
#   which the heading needs one or more blanks after "##", any letter case
#   and an inline "## Heading: value" are accepted, and the next "##"
#   heading that is not "###" ends the section):
#     --exact-heading       the line must read exactly "## <heading>" once
#                           stripped (letter case counts, no inline value);
#                           any line starting "##" after its indentation
#                           ends the section
#     --free-spacing        "##" and each word of <heading> may be
#                           separated by any run of blanks, none included;
#                           any letter case; no inline value
#     --comments            a "##" line inside an HTML comment block
#                           neither starts nor ends a section
#     --end-at-subheading   a "###" heading ends the section too
#     --end-at-rule         a "---" rule starting a line ends it too
#     --closed-fences       a "##" line inside a closed fenced code block
#                           neither starts nor ends a section; a fence
#                           never closed hides nothing (the reading for
#                           requirement, bug, priority and bundle files)
#
#   Exit status:
#     0  every heading is present -- including a heading whose body or
#        value is empty, which prints an empty line
#     3  a heading is absent: body mode prints nothing; --value mode
#        prints every line (an empty one for the absent heading) first
#     1  <file> is missing or unreadable (one line on stderr, nothing on
#        stdout), or a usage error (one line on stderr naming it)
#
#   A byte in <file> that is not valid UTF-8 does not make it unreadable:
#   it reads as U+FFFD and every section is read as usual.
#
#   Examples:
#     state="$(read_md_field --value "$status_file" State)"
#     body="$(read_md_field "$readme" Goal)" || [[ $? -eq 3 ]]
#     read_md_field --value --exact-heading --comments --closed-fences "$release_state" \
#         "Active RC" "RC Opened At"
#
# read_md_fields <array> [--] [--section=<heading> [OPTION...]]... -- <file>...
#
#   Reads every named section of every <file> in one python3 start
#   (md_sections read --records) and sets <array> to two elements per
#   (file, section) pair, files in the order named and each file's sections
#   in the order named:
#
#     <array>[2k]    the STATUS read_md_field returns for that pair:
#                    0 present, 3 absent, 1 <file> missing or unreadable
#     <array>[2k+1]  what "$(read_md_field ...)" captures for that pair:
#                    the output without its trailing newline, so a body
#                    holding tabs or newlines is kept whole
#
#   OPTION is any of --value, --raw (body mode, the default),
#   --drop-comments and the READING options above, and applies to the
#   --section before it ("--section <heading>" is accepted too). An
#   unreadable <file> prints its one stderr line once per section, as that
#   many read_md_field calls do; a NUL byte in a body is dropped, as a
#   command substitution drops it.
#
#   <array> is a plain variable name not starting with _rmf_; it is
#   assigned as a global indexed array unless the caller declared it local
#   first, and it is never exported. Like any process substitution, the
#   call sets $! (to the reader's process id).
#
#   Exit status: 0 when <array> was filled (look at each STATUS); 1 on a
#   usage error or when the reader could not run (one stderr line;
#   <array> is set empty).
#
#   Example:
#     local -a fields=()
#     read_md_fields fields --section=State --value --section=Summary \
#         -- "$status_file" || return 1
#     [[ "${fields[0]}" == 0 ]] && state="${fields[1]}"
#     summary="${fields[3]}"

# Guard against double-sourcing.
[[ -n "${_PGAI_MD_FIELD_SH_LOADED:-}" ]] && return 0
_PGAI_MD_FIELD_SH_LOADED=1

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as an absolute path, resolved once at load
# without searching CDPATH.
_PGAI_MD_FIELD_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_PGAI_MD_FIELD_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _PGAI_MD_FIELD_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_PGAI_MD_FIELD_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _PGAI_MD_FIELD_LIB_DIR "${BASH_SOURCE[0]}"

# This tree's package root, the directory holding pgai_agent_kanban/:
# scripts/lib/../.. (team/ in a dev tree, the install root in a live
# install), the root pp_run_ops.sh derives. Empty when this file's
# directory could not be resolved; the readers then refuse each call.
_PGAI_MD_FIELD_OWN_ROOT=""
if [[ -n "${_PGAI_MD_FIELD_LIB_DIR}" ]]; then
  path_dirname_into _PGAI_MD_FIELD_OWN_ROOT "${_PGAI_MD_FIELD_LIB_DIR}"
  path_dirname_into _PGAI_MD_FIELD_OWN_ROOT "${_PGAI_MD_FIELD_OWN_ROOT}"
fi

# A pp_run_ops the caller already defined wins; the readers do not use it.
if ! declare -F pp_run_ops >/dev/null 2>&1; then
  # shellcheck source=pp_run_ops.sh
  source "${_PGAI_MD_FIELD_LIB_DIR}/pp_run_ops.sh"
fi

# _md_field_pythonpath_into VAR
# Set VAR to the PYTHONPATH the readers run python3 with, composed by
# pp_run_ops' precedence contract: the caller's PYTHONPATH entries, this
# file's own tree's root, then KANBAN_ROOT when set and different. Returns
# 1 with one stderr line when the root could not be resolved at load.
_md_field_pythonpath_into() {
  if [[ -z "${_PGAI_MD_FIELD_OWN_ROOT}" ]]; then
    echo "md_field.sh: could not derive this tree's package root from the path md_field.sh was sourced by" >&2
    return 1
  fi
  printf -v "$1" '%s' "${PYTHONPATH:+${PYTHONPATH}:}${_PGAI_MD_FIELD_OWN_ROOT}"
  if [[ -n "${KANBAN_ROOT:-}" && "${KANBAN_ROOT}" != "${_PGAI_MD_FIELD_OWN_ROOT}" ]]; then
    printf -v "$1" '%s:%s' "${!1}" "${KANBAN_ROOT}"
  fi
}

read_md_field() {
  local mode="--raw"
  local -a reading=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --value) mode="--value"; shift ;;
      --drop-comments) reading+=("$1"); shift ;;
      --exact-heading|--free-spacing|--comments|--end-at-subheading|--end-at-rule|--closed-fences)
        reading+=("$1"); shift ;;
      --) shift; break ;;
      --*)
        echo "read_md_field: unknown option '$1'; accepted: --value --drop-comments --exact-heading --free-spacing --comments --end-at-subheading --end-at-rule --closed-fences" >&2
        return 1 ;;
      *) break ;;
    esac
  done
  if [[ $# -lt 2 ]]; then
    echo "read_md_field: needs <file> and at least one <heading>, e.g. read_md_field --value status.md State" >&2
    return 1
  fi
  if [[ "$mode" == "--raw" && $# -gt 2 ]]; then
    echo "read_md_field: body mode reads one <heading>; pass --value to read several" >&2
    return 1
  fi
  local file="$1" heading
  shift
  local -a sections=()
  for heading in "$@"; do
    sections+=("--section=${heading}")
  done
  local pythonpath
  _md_field_pythonpath_into pythonpath || return 1
  PYTHONPATH="${pythonpath}" python3 -P -m pgai_agent_kanban.lib.md_sections \
    read "$mode" "${reading[@]}" "${sections[@]}" -- "$file"
}

read_md_fields() {
  if [[ $# -lt 1 || ! "$1" =~ ^[A-Za-z_][A-Za-z0-9_]*$ || "$1" == _rmf_* ]]; then
    echo "read_md_fields: the first argument must name the array to fill (a variable name not starting with _rmf_), e.g. read_md_fields fields --section=State --value -- status.md" >&2
    return 1
  fi
  local -n _rmf_target="$1"
  shift
  [[ "${1:-}" == "--" ]] && shift
  _rmf_target=()
  local -a _rmf_records=()
  local _rmf_record _rmf_body _rmf_pythonpath
  _md_field_pythonpath_into _rmf_pythonpath || return 1
  # The process substitution execs python3, so it is the one process
  # started. The reader prints nothing on stdout unless every record was
  # built, so no records means it refused the request or could not run.
  mapfile -d '' -t _rmf_records < <(
    PYTHONPATH="${_rmf_pythonpath}" exec python3 -P -m pgai_agent_kanban.lib.md_sections read --records -- "$@"
  )
  if [[ ${#_rmf_records[@]} -eq 0 ]]; then
    return 1
  fi
  for _rmf_record in "${_rmf_records[@]}"; do
    _rmf_body="${_rmf_record#*$'\t'}"
    _rmf_target+=("${_rmf_record%%$'\t'*}" "${_rmf_body%$'\n'}")
  done
}
