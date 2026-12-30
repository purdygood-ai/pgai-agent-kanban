#!/usr/bin/env bash
# team/scripts/lib/env_bootstrap.sh
# Single source-of-truth bootstrap prelude for kanban entry-point scripts.
#
# PURPOSE
# -------
# Source this file, with no arguments, as the first act (after the shebang
# and set-lines) in any entry-point script that depends on the kanban root.
# Sourced with no arguments it sees the calling script's own arguments, and
# it resolves the root in this order -- THE ORDER, stated here once; the
# Python resolver (team/pgai_agent_kanban/env.py) follows it too:
#
#   1. --kanban-root DIR (or --kanban-root=DIR) among the caller's
#      arguments, anywhere before a bare `--`. It wins over every other
#      source.
#   2. PGAI_AGENT_KANBAN_ROOT_PATH, when set and non-empty.
#   3. KANBAN_ROOT, when set and non-empty (the older name for the root).
#   4. The install this script lives in: a candidate root derived from the
#      CALLING script's location (BASH_SOURCE[1]) by walking upward past the
#      scripts/ layer. Entry points live at:
#        <root>/scripts/<name>.sh          (depth 1 below root)
#        <root>/scripts/cm/<name>.sh       (depth 2 below root)
#        <root>/scripts/dashboard/<name>.sh (depth 2 below root)
#        <root>/scripts/cleanup/<name>.sh  (depth 2 below root)
#        <root>/scripts/migrations/<name>.sh (depth 2 below root)
#        <root>/scripts/migrate/<name>.sh  (depth 2 below root)
#
# Whichever source names the root, that root's shell-env and then its
# claude-env are sourced when present, so the PATH or virtualenv shell-env
# sets (a Python 3.12 interpreter, say) is the one the script runs on. For
# sources 1 to 3 the root the caller supplied wins over any root shell-env
# exports: both root variables are put back as the caller had them after the
# files are sourced. For source 4 a root shell-env exports is the root.
# Strict-mode nounset is lifted while the files are sourced, since operator
# files are not written for it. A shell-env with a bash syntax error is
# sourced as it is, bash naming the bad line on stderr.
#
# A difference between PGAI_AGENT_KANBAN_ROOT_PATH and KANBAN_ROOT is never
# refused: the order above decides, one stderr line names both values and
# the one used, and KANBAN_ROOT is re-exported to the winning root. After
# this prelude, code that reads either name sees the same directory.
#
# On success the winning value is absolutized (realpath -m) and exported as
# PGAI_AGENT_KANBAN_ROOT_PATH; zero bytes are written to stdout. The shell
# variable _PGAI_ENV_BOOTSTRAP_ROOT_SOURCE (never exported) names the source
# that won, for a message about the root: --kanban-root,
# PGAI_AGENT_KANBAN_ROOT_PATH, KANBAN_ROOT or "the install's shell-env".
#
# With no root from any source:
#   - when the caller's arguments include --help or -h, it returns 0 and
#     leaves the root unset, so the script can print its help;
#   - when the caller set ENV_BOOTSTRAP_ROOT_OPTIONAL=1 before sourcing (a
#     script that runs without a root, such as a lint that only narrates),
#     it returns 0, prints nothing and leaves the root unset; the variable is
#     read once and unset, and a root named by any source is used as usual;
#   - otherwise it prints the dual-channel error contract
#     (env_bootstrap.kanban_root_unset) on stderr and returns 1, which exits
#     the calling script under set -e or `|| exit 1`. Its remedy re-runs the
#     command with a root: the derived candidate when that is an install (it
#     holds kanban.cfg and VERSION), otherwise --kanban-root naming the
#     default install location, so a checkout's team/ folder is never
#     offered as the root.
#
# LIVE PATHS
# Once the root is settled, every live path the script inherited is checked
# against it, before the script reads or writes anything else. A wake
# exports these as resolved paths of its own install, and each outranks the
# root names for the code that honours it, so a script started with a
# scratch root that still carries one would act on the other install. When
# set and not empty:
#   PGAI_PROJECT_ROOT, PGAI_TASKS_DIR, PGAI_QUEUE_DIR, PGAI_RELEASE_STATE_PATH
#   and PGAI_REQUIREMENTS_DIR are inside the settled root;
#   PP_TEMP_DIR is inside the temp root the settled root resolves, or is the
#   temp_dir a project registered under that root gives;
#   STOP_FILE is the file the root's [wake] stop_file key gives, else
#   <root>/STOP.
# A name that is unset or empty is never a mismatch, and STOP_FILE_SOURCE
# and PGAI_DEV_TREE_PATH are not checked. A name that fails is refused
# dual-channel (env.live_path_mismatch) naming the variable, its value and
# the root, with a remedy that runs the same command through sandbox-run.sh
# (which removes every live name); the prelude returns 1 having written
# nothing, no refusal ledger either. Paths are first compared by their text
# with builtins alone, and STOP_FILE equal to <root>/STOP while
# STOP_FILE_SOURCE says default needs no read of kanban.cfg, so the
# environment a wake builds for its own install costs no process and no
# file read; any other value is answered in full by lib/env_live_paths.sh,
# which says the rule exactly.
#
# THE --kanban-root OPTION IS CONSUMED HERE
# The prelude hands the calling script back its arguments with every
# `--kanban-root DIR` and `--kanban-root=DIR` before a bare `--` removed, so
# the script's own parser never sees the option and needs no rule for it;
# the root it named is exported as PGAI_AGENT_KANBAN_ROOT_PATH instead. A
# `--kanban-root` with no directory after it -- nothing, an empty word, or a
# word starting with `-` (`--kanban-root --details`), in either form -- is
# refused before anything else, dual-channel (kanban_root.needs_directory,
# from lib/kanban_root_option.sh), and the prelude returns 1.
# The removal works because the file is sourced with no arguments at the
# script's top level, where "$@" is the script's own argument list.
#
# A script that parses the option itself (it passes it on, or its own usage
# names it) sets ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1 before sourcing this file;
# its arguments are then left exactly as given. The variable is read once
# and unset.
#
# env_bootstrap_kanban_root_help prints the one shared --help line for the
# option when this prelude consumed it for the calling script, and nothing
# (returning 1) when the script keeps the option for itself.
# operator_args_render_help_for_flags prints it for every script that
# renders its help there; a script with its own usage text calls it.
#
# claude-env carries Claude CLI runtime tuning (see claude-env_example); it
# is optional, and an absent file is a clean no-op. A claude-env with a bash
# syntax error fails this script loud rather than silently half-sourcing
# (see the refusal site below).
#
# USAGE
# -----
# In any entry-point script under team/scripts/:
#
#   #!/usr/bin/env bash
#   set -euo pipefail
#   # shellcheck source=lib/env_bootstrap.sh
#   source "$(dirname "${BASH_SOURCE[0]}")/lib/env_bootstrap.sh"   # from scripts/
#   # … or from scripts/cm/, scripts/dashboard/, scripts/cleanup/,
#   # scripts/migrations/ or scripts/migrate/:
#   source "$(dirname "${BASH_SOURCE[0]}")/../lib/env_bootstrap.sh"
#
# Source it at the script's top level, before any `shift` or `set --`, so
# it sees the arguments the operator typed.
#
# IDEMPOTENCY
# -----------
# Sourcing this file twice in one shell is harmless. A successful source
# records the root it settled on in _PGAI_ENV_BOOTSTRAP_ROOT (a shell
# variable, never exported); a later source whose root is that one only
# re-exports it and sources no file again. A caller that sources the root's
# env files itself (the wake bootstrap) sets the variable to the root first.
# A child process starts without it, so each script sources its root's
# shell-env once.

# --- Path helpers (lib/path_builtins.sh), before the first path computation ---
# Sourced above the early return below, so a caller that presets the root
# still has them. This file's own directory is taken from BASH_SOURCE[0] by
# parameter expansion (the helpers are not defined yet); bash has just
# opened this file by that path, so a relative one still resolves.
_eb_self_dir="${BASH_SOURCE[0]%/*}"
[[ "${_eb_self_dir}" == "${BASH_SOURCE[0]}" ]] && _eb_self_dir="."
# shellcheck source=path_builtins.sh
source "${_eb_self_dir}/path_builtins.sh"
# shellcheck source=kanban_root_option.sh
source "${_eb_self_dir}/kanban_root_option.sh"
unset _eb_self_dir

# --- A --kanban-root with no directory after it is refused first ---
# Before anything reads the option's value: `--kanban-root --details`, a
# trailing `--kanban-root`, `--kanban-root=` or `--kanban-root=-x` names no
# directory, and a word starting with `-` handed on as one would be read by
# realpath as its own option.
# BLOCK-WORTHY (docs/blocking-site-census.md): the operator meant to name a
# root and named none; falling through to another source could act on a
# different install than the one intended, and the word taken as the root
# may be an option (--dry-run) the operator meant to apply.
if kanban_root_option_problem "$@"; then
    kanban_root_option_refuse "${BASH_SOURCE[1]:-$0}" "$@"
    unset ENV_BOOTSTRAP_KEEP_KANBAN_ROOT ENV_BOOTSTRAP_ROOT_OPTIONAL
    # CENSUS-ANCHOR: env-bootstrap-root-value-01
    return 1
fi

# --- Read the caller's arguments: --kanban-root and --help ---
# Sourced with no arguments, "$@" here is the calling script's own argument
# list. The scan stops at a bare `--`.
_eb_flag_root=""
_eb_flag_given=""
_eb_help=""
_eb_want_value=""
for _eb_arg in "$@"; do
    if [[ -n "${_eb_want_value}" ]]; then
        _eb_flag_root="${_eb_arg}"
        _eb_want_value=""
        continue
    fi
    case "${_eb_arg}" in
        --) break ;;
        --kanban-root) _eb_flag_given=1; _eb_want_value=1 ;;
        --kanban-root=*) _eb_flag_given=1; _eb_flag_root="${_eb_arg#--kanban-root=}" ;;
        -h | --help) _eb_help=1 ;;
    esac
done
unset _eb_arg _eb_want_value

# --- Hand the caller its arguments with --kanban-root removed ---
# `set --` here, at this file's top level, replaces the calling script's own
# positional parameters (see THE --kanban-root OPTION above).
if [[ -z "${ENV_BOOTSTRAP_KEEP_KANBAN_ROOT:-}" ]]; then
    _PGAI_ENV_BOOTSTRAP_CONSUMES_ROOT_FLAG=1
    _eb_args=()
    _eb_skip=""
    _eb_rest=""
    _eb_count=$#
    for ((_eb_i = 1; _eb_i <= _eb_count; _eb_i++)); do
        _eb_arg="${!_eb_i}"
        if [[ -n "${_eb_rest}" ]]; then
            _eb_args+=("${_eb_arg}")
        elif [[ -n "${_eb_skip}" ]]; then
            _eb_skip=""
        elif [[ "${_eb_arg}" == "--" ]]; then
            _eb_rest=1
            _eb_args+=("${_eb_arg}")
        elif [[ "${_eb_arg}" == "--kanban-root" ]] && ((_eb_i < _eb_count)); then
            _eb_skip=1
        elif [[ "${_eb_arg}" == --kanban-root=?* ]]; then
            :
        else
            _eb_args+=("${_eb_arg}")
        fi
    done
    set -- "${_eb_args[@]}"
    unset _eb_args _eb_skip _eb_rest _eb_count _eb_i _eb_arg
else
    _PGAI_ENV_BOOTSTRAP_CONSUMES_ROOT_FLAG=""
fi
unset ENV_BOOTSTRAP_KEEP_KANBAN_ROOT
# The caller's arguments as it gets them back, for the live-path refusal's remedy.
_eb_cmd_args=("$@")

# --- ENV_BOOTSTRAP_ROOT_OPTIONAL: the caller runs without a root ---
# Read once and unset, like ENV_BOOTSTRAP_KEEP_KANBAN_ROOT.
_eb_root_optional="${ENV_BOOTSTRAP_ROOT_OPTIONAL:-}"
unset ENV_BOOTSTRAP_ROOT_OPTIONAL

# env_bootstrap_kanban_root_help: print the shared --help line for
# --kanban-root when this prelude consumed the option for the calling
# script; print nothing and return 1 when the script keeps it for itself.
env_bootstrap_kanban_root_help() {
    [[ -n "${_PGAI_ENV_BOOTSTRAP_CONSUMES_ROOT_FLAG:-}" ]] || return 1
    printf '%s\n' "  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: \$PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)"
}

# _eb_live_paths_check: the LIVE PATHS rule (header) for the root just
# settled. Each set live name is compared by its text alone; a name that
# comparison cannot confirm goes to lib/env_live_paths.sh, which answers it
# in full and prints the refusal. Returns 1 after a refusal.
_eb_live_paths_check() {
    local _eb_root="${PGAI_AGENT_KANBAN_ROOT_PATH%/}" _eb_name _eb_value _eb_path _eb_temp
    local -a _eb_unconfirmed=()
    for _eb_name in PGAI_PROJECT_ROOT PGAI_TASKS_DIR PGAI_QUEUE_DIR PGAI_RELEASE_STATE_PATH PGAI_REQUIREMENTS_DIR; do
        _eb_value="${!_eb_name:-}"
        [[ -n "${_eb_value}" ]] || continue
        path_lexical_into _eb_path "${_eb_value}"
        [[ "${_eb_path}" == "${_eb_root}" || "${_eb_path}" == "${_eb_root}/"* ]] || _eb_unconfirmed+=("${_eb_name}")
    done
    if [[ -n "${PP_TEMP_DIR:-}" ]]; then
        # The temp root an override names, blanks trimmed as temp.sh trims them.
        _eb_temp="${PGAI_AGENT_KANBAN_TEMP_DIR:-}"
        _eb_temp="${_eb_temp#"${_eb_temp%%[![:space:]]*}"}"
        _eb_temp="${_eb_temp%"${_eb_temp##*[![:space:]]}"}"
        _eb_path=""
        [[ -z "${_eb_temp}" ]] || path_lexical_into _eb_temp "${_eb_temp}"
        [[ -z "${_eb_temp}" || "${_eb_temp}" == "/" ]] || path_lexical_into _eb_path "${PP_TEMP_DIR}"
        [[ -n "${_eb_path}" && ("${_eb_path}" == "${_eb_temp}" || "${_eb_path}" == "${_eb_temp}/"*) ]] \
            || _eb_unconfirmed+=(PP_TEMP_DIR)
    fi
    if [[ -n "${STOP_FILE:-}" ]]; then
        path_lexical_into _eb_path "${STOP_FILE}"
        [[ "${_eb_path}" == "${_eb_root}/STOP" && "${STOP_FILE_SOURCE:-}" == "default" ]] \
            || _eb_unconfirmed+=(STOP_FILE)
    fi
    ((${#_eb_unconfirmed[@]} > 0)) || return 0
    path_abs_dir_into _eb_lib_dir "${BASH_SOURCE[0]}"
    # shellcheck source=env_live_paths.sh
    source "${_eb_lib_dir}/env_live_paths.sh"
    env_live_paths_check "${PGAI_AGENT_KANBAN_ROOT_PATH}" "${_eb_caller:-}" "${_eb_unconfirmed[@]}" \
        -- ${_eb_cmd_args[@]+"${_eb_cmd_args[@]}"}
}

# _eb_finish [quiet|none]: absolutize and export the root, bring KANBAN_ROOT
# into line (naming a real difference on stderr unless quiet), check the
# live paths against it (LIVE PATHS, header), record the root in
# _PGAI_ENV_BOOTSTRAP_ROOT when they pass, and drop this file's
# temporaries. `none` only drops the temporaries. Returns 1 when a live
# path was refused.
_eb_finish() {
    local _eb_mode="${1:-}" _eb_live_status=0
    if [[ "${_eb_mode}" != "none" ]]; then
        PGAI_AGENT_KANBAN_ROOT_PATH="$(realpath -m "${PGAI_AGENT_KANBAN_ROOT_PATH}")"
        export PGAI_AGENT_KANBAN_ROOT_PATH
        if [[ -n "${KANBAN_ROOT:-}" && "${KANBAN_ROOT}" != "${PGAI_AGENT_KANBAN_ROOT_PATH}" ]]; then
            if [[ "${_eb_mode}" != "quiet" && "$(realpath -m "${KANBAN_ROOT}")" != "${PGAI_AGENT_KANBAN_ROOT_PATH}" ]]; then
                echo "env_bootstrap: KANBAN_ROOT (${KANBAN_ROOT}) differs from PGAI_AGENT_KANBAN_ROOT_PATH (${PGAI_AGENT_KANBAN_ROOT_PATH}); using ${PGAI_AGENT_KANBAN_ROOT_PATH} for both" >&2
            fi
            KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
            export KANBAN_ROOT
        fi
        if _eb_live_paths_check; then
            _PGAI_ENV_BOOTSTRAP_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
        else
            _eb_live_status=1
        fi
    fi
    unset _eb_caller _eb_candidate _eb_dir _eb_walk _eb_base _eb_parent _eb_lib_dir _eb_rerun \
        _eb_flag_root _eb_flag_given _eb_help _eb_kr_set _eb_kr _eb_status _eb_default_root _eb_message \
        _eb_root_placed _eb_arg _eb_root_optional _eb_cmd_args
    unset -f _eb_finish _eb_source_env_files _eb_live_paths_check
    return "${_eb_live_status}"
}

# _eb_source_env_files: source <candidate>/shell-env, then <candidate>/claude-env,
# with nounset lifted for the two files and put back as the caller had it.
# Returns 1 (having printed the refusal) when claude-env fails its syntax check.
_eb_source_env_files() {
    local _eb_nounset=""
    if [[ $- == *u* ]]; then
        _eb_nounset=1
        set +u
    fi

    # --- Source shell-env when present ---
    if [[ -n "${_eb_candidate}" && -f "${_eb_candidate}/shell-env" ]]; then
        # shellcheck source=/dev/null
        source "${_eb_candidate}/shell-env"
    fi

    # --- Source claude-env when present (AFTER shell-env; see claude-env_example) ---
    # claude-env carries Claude CLI runtime tuning -- a concern shell-env,
    # secrets, and kanban.cfg do not own (claude-env_example's header states the
    # four-file separation in full). It is optional -- most installs will never
    # create one -- and an absent file is a clean no-op: no error, no warning,
    # no output, no exit-status change, mirroring shell-env's own optional-file
    # idiom immediately above. It must be sourced strictly AFTER shell-env
    # because shell-env is what establishes PGAI_AGENT_KANBAN_ROOT_PATH and the
    # virtualenv -- a claude-env sourced first would have no root to resolve
    # against.
    #
    # A syntax error in claude-env is checked with `bash -n` BEFORE sourcing,
    # never discovered mid-source: `source` executes a script's earlier
    # top-level statements as it parses along, so sourcing a syntactically
    # broken file directly can silently half-configure the caller's
    # environment before the parser ever reaches the bad line. Refusing here is
    # BLOCK-WORTHY (docs/blocking-site-census.md): a half-sourced claude-env is
    # a state-corrupting failure a cron or pseudocron firing has no human
    # present to notice, so the wake firing must stop rather than continue on a
    # partial, unverifiable environment. Note: naming the file's PATH below is
    # fine; this refusal never prints the VALUE of anything claude-env sets.
    #
    # Some faults (an unclosed `(`) are reported with a line number while
    # `bash -n` still exits 0, so an error naming a line counts as a failure
    # too; a warning (the locale, an unclosed here-document) does not. Only
    # the line number of that output is kept: bash -n also echoes the bad
    # line itself, which may hold a value.
    if [[ -n "${_eb_candidate}" && -f "${_eb_candidate}/claude-env" ]]; then
        path_abs_dir_into _eb_lib_dir "${BASH_SOURCE[0]}"
        # shellcheck source=error_contract.sh
        source "${_eb_lib_dir}/error_contract.sh"
        local _eb_check _eb_rc=0 _eb_line="" _eb_at="" _eb_out _eb_file _eb_edit="\${EDITOR:-vi}"
        _eb_check="$(bash -n "${_eb_candidate}/claude-env" 2>&1 >/dev/null)" || _eb_rc=$?
        while IFS= read -r _eb_out; do
            [[ "${_eb_out}" =~ :[[:space:]]*line[[:space:]]+([0-9]+):[[:space:]]*(.*)$ ]] || continue
            [[ "${BASH_REMATCH[2]}" == warning:* ]] && continue
            _eb_line="${BASH_REMATCH[1]}"
            break
        done <<<"${_eb_check}"
        if (( _eb_rc != 0 )) || [[ -n "${_eb_line}" ]]; then
            [[ -z "${_eb_line}" ]] || { _eb_at=" at line ${_eb_line}"; _eb_edit+=" +${_eb_line}"; }
            # The remedy opens the file at the line and re-checks it printing
            # line numbers only, so following it shows no text of the file.
            printf -v _eb_file '%q' "${_eb_candidate}/claude-env"
            # BLOCK-WORTHY: a half-sourced claude-env is a state-corrupting failure.
            pgai_emit_error_contract \
                "env_bootstrap.claude_env_syntax_error" \
                "claude-env at ${_eb_candidate}/claude-env has a bash syntax error${_eb_at} and was not sourced." \
                "${_eb_edit} ${_eb_file} && bash -n ${_eb_file} 2>&1 | grep -o 'line [0-9][0-9]*' | uniq  # fix the line, then re-run this script; the check prints line numbers only, never the text of a line"
            [[ -z "${_eb_nounset}" ]] || set -u
            # CENSUS-ANCHOR: env-bootstrap-claude-env-01
            return 1
        fi
        # shellcheck source=/dev/null
        source "${_eb_candidate}/claude-env"
    fi
    [[ -z "${_eb_nounset}" ]] || set -u
    return 0
}

_eb_caller="${BASH_SOURCE[1]:-}"
_eb_candidate=""

# --- 1. --kanban-root DIR wins over every other source ---
if [[ -n "${_eb_flag_given}" && -n "${_eb_flag_root}" ]]; then
    _PGAI_ENV_BOOTSTRAP_ROOT_SOURCE="--kanban-root"
    _eb_candidate="$(realpath -m "${_eb_flag_root}")"
    if [[ "${_eb_candidate}" == "${_PGAI_ENV_BOOTSTRAP_ROOT:-}" ]] || _eb_source_env_files; then
        PGAI_AGENT_KANBAN_ROOT_PATH="${_eb_candidate}"
        _eb_finish quiet || return 1
        return 0
    fi
    _eb_finish none
    return 1
fi

# --- 2 and 3. A root already in the environment: PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT ---
# Honored as given (realpath -m, so a root that does not exist yet still
# resolves). Its shell-env and claude-env are sourced unless this shell
# already settled on that root, and both root variables are then put back as
# the caller had them: the caller's root wins over one shell-env exports.
if [[ -n "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" || -n "${KANBAN_ROOT:-}" ]]; then
    _PGAI_ENV_BOOTSTRAP_ROOT_SOURCE="PGAI_AGENT_KANBAN_ROOT_PATH"
    if [[ -z "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" ]]; then
        _PGAI_ENV_BOOTSTRAP_ROOT_SOURCE="KANBAN_ROOT"
        PGAI_AGENT_KANBAN_ROOT_PATH="${KANBAN_ROOT}"
    fi
    _eb_candidate="${PGAI_AGENT_KANBAN_ROOT_PATH}"
    if [[ "${_eb_candidate}" != "${_PGAI_ENV_BOOTSTRAP_ROOT:-}" ]]; then
        _eb_kr_set="${KANBAN_ROOT+set}"
        _eb_kr="${KANBAN_ROOT:-}"
        _eb_status=0
        _eb_source_env_files || _eb_status=$?
        PGAI_AGENT_KANBAN_ROOT_PATH="${_eb_candidate}"
        if [[ -n "${_eb_kr_set}" ]]; then
            KANBAN_ROOT="${_eb_kr}"
        else
            unset KANBAN_ROOT
        fi
        if ((_eb_status != 0)); then
            _eb_finish none
            return 1
        fi
    fi
    _eb_finish || return 1
    return 0
fi

# --- 4. Derive the candidate kanban root from the calling script's location ---
#
# BASH_SOURCE[1] is the path of the script that sourced this file.
# Entry-point locations and the corresponding walk:
#
#   <root>/scripts/foo.sh           → dirname → <root>/scripts/
#                                     basename = "scripts" → up one → <root>
#
#   <root>/scripts/cm/foo.sh        → dirname → <root>/scripts/cm/
#                                     basename = "cm"      → up one → <root>/scripts/
#                                     basename = "scripts" → up one → <root>
#
#   <root>/scripts/dashboard/foo.sh → dirname → <root>/scripts/dashboard/
#                                     basename = "dashboard" → up one → <root>/scripts/
#                                     basename = "scripts"   → up one → <root>
#
#   <root>/scripts/cleanup/foo.sh    → the same walk as dashboard/ above
#   <root>/scripts/migrations/foo.sh → the same walk as dashboard/ above
#   <root>/scripts/migrate/foo.sh    → the same walk as dashboard/ above
#
# The walk steps past at most one sub-directory layer (cm, dashboard,
# cleanup, migrations or migrate), and only when its parent is scripts/,
# then past scripts/ itself.
# What remains is the candidate root, so a root whose own name is one of
# those words (an install at /opt/cleanup, say) is never walked past.

if [[ -n "${_eb_caller}" ]]; then
    path_abs_dir_into _eb_dir "${_eb_caller}" 2>/dev/null || _eb_dir=""

    if [[ -n "${_eb_dir}" ]]; then
        # Walk upward past the scripts-layer directories.
        _eb_walk="${_eb_dir}"
        _eb_base="${_eb_walk##*/}"
        if [[ "${_eb_base}" == "cm" || "${_eb_base}" == "dashboard" || "${_eb_base}" == "cleanup" \
            || "${_eb_base}" == "migrations" || "${_eb_base}" == "migrate" ]]; then
            path_dirname_into _eb_parent "${_eb_walk}"
            if [[ "${_eb_parent##*/}" == "scripts" ]]; then
                _eb_walk="${_eb_parent}"
            fi
        fi
        if [[ "${_eb_walk##*/}" == "scripts" ]]; then
            path_dirname_into _eb_walk "${_eb_walk}"
        fi
        _eb_candidate="${_eb_walk}"
    fi
fi

if ! _eb_source_env_files; then
    _eb_finish none
    return 1
fi

# --- No root from any source ---
if [[ -z "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" && -z "${KANBAN_ROOT:-}" ]]; then
    if [[ -n "${_eb_help}" || -n "${_eb_root_optional}" ]]; then
        # --help needs no root, and a caller that set ENV_BOOTSTRAP_ROOT_OPTIONAL
        # runs without one: leave it unset and let the script carry on.
        _eb_finish none
        return 0
    fi
    # BLOCK-WORTHY (docs/blocking-site-census.md): with no root there is no
    # kanban state to read or write; guessing one could act on the wrong
    # install. The remedy re-runs the same command with a root named. When
    # the derived candidate is an install (it holds kanban.cfg and VERSION)
    # that root is the candidate; otherwise -- a repository checkout's team/
    # folder, say -- the candidate is never offered as a root, and the
    # remedy names the default install location with --kanban-root, a
    # filled-in example the operator adapts when the install lives
    # elsewhere. Run in a subshell with PGAI_PROJECT_NAME cleared: with no
    # root there is no refusal ledger to record into.
    path_abs_dir_into _eb_lib_dir "${BASH_SOURCE[0]}"
    # shellcheck source=error_contract.sh
    source "${_eb_lib_dir}/error_contract.sh"
    _eb_default_root="${HOME:-/home/op}/pgai_agent_kanban"
    _eb_message="PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken at ${_eb_candidate}/shell-env; no --kanban-root was given and neither PGAI_AGENT_KANBAN_ROOT_PATH nor KANBAN_ROOT is set, so there is no kanban root to work on."
    if [[ -z "${_eb_candidate}" || (-f "${_eb_candidate}/kanban.cfg" && -f "${_eb_candidate}/VERSION") ]]; then
        _eb_rerun="$(printf '%q' "${_eb_caller:-$0}")"
        if (($# > 0)); then
            _eb_rerun+=" $(printf '%q ' "$@")"
            _eb_rerun="${_eb_rerun% }"
        fi
        _eb_rerun="env PGAI_AGENT_KANBAN_ROOT_PATH=$(printf '%q' "${_eb_candidate:-${_eb_default_root}}") ${_eb_rerun}"
    else
        _eb_message+=" ${_eb_candidate} is not a kanban install (it does not hold both kanban.cfg and VERSION), so it is not offered as the root: name the installed root with --kanban-root (the remedy names the default install location, ${_eb_default_root})."
        # --kanban-root goes before a bare `--`, where the scan above reads it.
        _eb_rerun="$(printf '%q' "${_eb_caller:-$0}")"
        _eb_root_placed=""
        for _eb_arg in "$@"; do
            if [[ -z "${_eb_root_placed}" && "${_eb_arg}" == "--" ]]; then
                _eb_rerun+=" --kanban-root $(printf '%q' "${_eb_default_root}")"
                _eb_root_placed=1
            fi
            _eb_rerun+=" $(printf '%q' "${_eb_arg}")"
        done
        [[ -n "${_eb_root_placed}" ]] || _eb_rerun+=" --kanban-root $(printf '%q' "${_eb_default_root}")"
    fi
    (
        unset PGAI_PROJECT_NAME
        pgai_emit_error_contract "env_bootstrap.kanban_root_unset" "${_eb_message}" "${_eb_rerun}"
    )
    _eb_finish none
    # CENSUS-ANCHOR: env-bootstrap-root-unset-01
    return 1
fi

# --- shell-env exported a root (or KANBAN_ROOT): the same order decides ---
[[ -n "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" ]] || PGAI_AGENT_KANBAN_ROOT_PATH="${KANBAN_ROOT}"
_PGAI_ENV_BOOTSTRAP_ROOT_SOURCE="the install's shell-env"
_eb_finish || return 1
return 0
