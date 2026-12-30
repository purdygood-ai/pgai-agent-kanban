#!/usr/bin/env bash
# team/scripts/lib/temp.sh
# Centralized temp-file management for the pgai-agent-kanban framework.
#
# Source this file to get the pgai_temp_* functions in your shell:
#   source "$(dirname "${BASH_SOURCE[0]}")/temp.sh"
#
# All framework subsystems should use these helpers rather than calling
# mktemp directly or hardcoding /tmp paths.  Centralising through one
# variable (PGAI_AGENT_KANBAN_TEMP_DIR) makes temp space
# discoverable, configurable, and safely cleanable without risk of
# touching unrelated /tmp content.
#
# Temp root resolution (three-tier + fallback, highest precedence first):
#   1. PGAI_AGENT_KANBAN_TEMP_DIR env var — when set and not blank, used with
#      surrounding whitespace dropped (a whitespace-only value reads as unset).
#   2a. ${tmp_root}/${tmp_subdir} from kanban.cfg [paths] of the kanban root
#       the environment names (PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT;
#       a leading '~' is the home folder), each key taking its own default when absent or blank: tmp_root
#       defaults to /tmp and tmp_subdir to pgai_kanban_tmp (the defaults
#       kanban.cfg_example and the config_loader.sh key registry document),
#       so a cfg setting only tmp_root = /data gives /data/pgai_kanban_tmp.
#   2b. Self-locate: derive install root from _PGAI_TEMP_SH_DIR (two dirs up) and
#       try that kanban.cfg when the environment names no root, or that
#       root's kanban.cfg is unreadable or leaves tmp_root blank.
#   3. Last-resort fallback _PGAI_TEMP_FALLBACK_ROOT (/tmp joined with
#      pgai_kanban_tmp) — when config is unreadable (the same root both
#      per-key defaults give).
# Explicit-config form: pgai_temp_dir, pgai_temp_root_resolve_into (the same
# answer, the folder not created) and pgai_configured_temp_root take an
# optional kanban.cfg path. Given one, tier 2 reads that file's [paths] and
# nothing else (no ROOT_PATH lookup, no self-locate) -- load_config in
# config_loader.sh resolves the cfg it was handed this way.
# Test scratch root: when PGAI_TEST_TEMP_PARENT is set and not blank (the
# unit-test runner names its per-run scratch root there), an answer the
# configured tiers give -- or the fallback substituted for an override naming
# '/' -- that names the default root (_PGAI_TEMP_FALLBACK_ROOT) is replaced by
# $PGAI_TEST_TEMP_PARENT/pgai_kanban_tmp. A fixture kanban root with no
# [paths], or tmp_root = /tmp, therefore resolves under the scratch root and
# never reaches the live one. Any other root (one below the default root
# included) and a tier-1 override are returned unchanged; a
# PGAI_TEST_TEMP_PARENT naming '/' is ignored. Both forms (pgai_temp_dir and
# pgai_configured_temp_root) apply it.
#
# This is the bash twin of the Python resolver
# pgai_agent_kanban.lib.temp_root.resolve_temp_root, kept in bash (not a
# python3 call) because pgai_temp_dir runs on hot paths: every pgai_mktemp*,
# the wake bracket, the git boundary guard. The two answer to one case table,
# team/tests/fixtures/temp_root_cases.json; tests/unit/test_temp_root_parity.py
# runs every row through both and fails on any difference. A rule change made
# here is made there too, and the reverse.
# The resolver NEVER returns empty or a value naming the filesystem root:
# a resolved value that canonicalises to '/' (the bare string, '///', a
# '/x/..' shape, or any other spelling of the top of the filesystem) is
# rejected exactly like the empty string and replaced by the tier-3
# fallback, so no caller can be handed the whole filesystem as its scratch
# root. Consumers may still canonicalise for their own comparisons, but
# they never need to in order to trust that invariant.
#
# Per-project temp directories
# ----------------------------
# When pp_load_config has been called for a project, PP_TEMP_DIR holds the
# absolute per-project temp path (<root>/<temp_dir>).  Use the project-aware
# helper to find it:
#
#   pgai_project_temp_dir [project_name]
#                      — echo the per-project temp dir and create it if needed.
#                        When called with no argument (or with an empty argument),
#                        falls back to PP_TEMP_DIR (exported by pp_load_config)
#                        and then to the install-wide root.  When called with a
#                        project name, gives this install's folder for it,
#                        <root>/projects/<name> (or <name>@<hash>, below).
#                        A subtree it uses under <root>/projects/ gets this
#                        install's owner marker (below).
#   pgai_project_temp_path_into VAR <root> <name>
#                      — set VAR to this install's folder for <name> under
#                        <root>, creating no folder (below).
#   pgai_project_temp_mark_owner <dir>
#                      — write <dir>/.kanban-root naming this install (its
#                        kanban root and install id) when it has no marker,
#                        or this install's marker is out of date.
#   pgai_temp_foreign_owner <path>
#                      — say whether an owner marker at or above <path>
#                        names another install.
#
# Owner marker
# ------------
# Several installs may share one temp root. Each project subtree
# <root>/projects/<name>/ records the install that made it in the file
# .kanban-root (_PGAI_PROJECT_OWNER_MARKER): two lines, the canonical kanban
# root path and the install id. The install id is one short random line in
# <kanban root>/.install-id (_PGAI_INSTALL_ID_FILE), written the first time
# the install marks a folder and kept by upgrade.sh; it stays the same when
# the install is moved, so a folder belongs to the install that made it,
# wherever that install is now. A folder is this install's when its
# marker's id is this install's and the kanban root in it is this one or no
# longer holds that id (a copy of an install has the same id at two paths;
# the path then decides). The owner rewrites its marker when it uses the
# folder after a move. A marker written before markers held an id (one
# line, the kanban root) is read as that root's, and gets the id the next
# time its install uses the folder where it made it. Cleanup removes a
# subtree only when its marker names its own install
# (_pgai_temp_marker_verdict_into). The Python twins of the names are
# pgai_agent_kanban.lib.temp_root.PROJECT_OWNER_MARKER and INSTALL_ID_FILE.
# When two installs have a project of the same name, the marker also decides
# whose folder <root>/projects/<name> is: the install it names keeps it, and
# the other uses <root>/projects/<name>@<hash of its own install id>
# (pgai_project_temp_path_into, which finds an install's '@' folders by
# their markers, never by their names), so no command of one install
# reaches a worktree of the other.
#
# Install-wide (no project context) functions
# -------------------------------------------
#   pgai_temp_dir [kanban_cfg] — echo the resolved root dir, creating it if needed
#                              (mode 0700; see "Private root" below)
#   pgai_temp_root_ensure <dir> — create <dir> mode 0700, or make an existing
#                                 one of this user private; refuse one owned
#                                 by another user (prints nothing on stdout)
#   pgai_temp_dir_writable <dir>
#                              — return 0 when this user can create and remove
#                                 a file in <dir>, 1 otherwise; prints nothing
#   pgai_configured_temp_root [kanban_cfg]
#                              — echo the root kanban.cfg (or its fallback)
#                                 configures, ignoring any per-invocation
#                                 PGAI_AGENT_KANBAN_TEMP_DIR override; read-only,
#                                 does not create the directory
#   pgai_temp_subdir <name>    — echo/create a named subdir under the root
#   pgai_mktemp [prefix]       — mktemp a file inside the root
#   pgai_mktemp_d [prefix]     — mktemp -d a directory inside the root
#   pgai_temp_cleanup <path>        — remove one specific path (only if under the root)
#   pgai_temp_cleanup_all           — remove everything under the root (never /tmp itself)
#   pgai_temp_cleanup_tests         — remove ONLY ${root}/tests (scoped cleanup)
#
# Private root
# ------------
# The temp root belongs to the one OS user the kanban runs as. pgai_temp_dir
# (through pgai_temp_root_ensure) creates it mode 0700; an existing root of
# this user with any group or other permission bit loses those bits on the
# next call; a root owned by another user, or a shared sticky folder such as
# a bare /tmp, is refused with one stderr line and a non-zero return, no
# path printed. pgai_temp_subdir, pgai_project_temp_dir and the default
# worktree base (worktree.sh) create the folders they make mode 0700 too; a
# project's own temp_dir and a configured worktree base keep the mode the
# operator gave them. The Python twin is
# pgai_agent_kanban.lib.temp_root.ensure_temp_root.
#
# Safety invariants:
#   - No top-level side effects when sourced — only function definitions
#     (except _PGAI_TEMP_SH_DIR captured once at source time for ini_parser).
#   - All functions are idempotent (mkdir -p; no errors on second call).
#   - The temp root is private to this user (above); a root this user does
#     not own is never written to.
#   - pgai_temp_cleanup refuses paths that are not under the configured root.
#   - pgai_temp_cleanup_all only removes content INSIDE the root; it never
#     deletes the root directory itself and never touches arbitrary /tmp content.

# Include guard: safe to source multiple times (only loads once).
[[ -n "${_PGAI_TEMP_SH_LOADED:-}" ]] && return 0
_PGAI_TEMP_SH_LOADED=1

# Capture the directory of this file at source time so pgai_temp_dir() can
# locate ini_parser.sh without relying on BASH_SOURCE inside a function call:
# BASH_SOURCE[0] by parameter expansion finds the path helpers
# (path_builtins.sh), which then give that directory as an absolute path.
_PGAI_TEMP_SH_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_PGAI_TEMP_SH_DIR}" == "${BASH_SOURCE[0]}" ]] && _PGAI_TEMP_SH_DIR="."
# shellcheck source=path_builtins.sh
source "${_PGAI_TEMP_SH_DIR}/path_builtins.sh"
path_abs_dir_into _PGAI_TEMP_SH_DIR "${BASH_SOURCE[0]}"

# The per-key defaults of kanban.cfg [paths] tmp_root / tmp_subdir, and the
# tier-3 last-resort root they join to. Stated once here; every resolver
# branch below names the root through these, never as a literal.
_PGAI_TEMP_DEFAULT_PARENT="/tmp"
_PGAI_TEMP_DEFAULT_SUBDIR="pgai_kanban_tmp"
_PGAI_TEMP_FALLBACK_ROOT="${_PGAI_TEMP_DEFAULT_PARENT}/${_PGAI_TEMP_DEFAULT_SUBDIR}"

# The file in a project subtree naming the install that created it, and the
# file in a kanban root holding that install's id (header, "Owner marker").
_PGAI_PROJECT_OWNER_MARKER=".kanban-root"
_PGAI_INSTALL_ID_FILE=".install-id"

# ---------------------------------------------------------------------------
# _pgai_temp_under_test_parent <dir>
# Internal: echo $PGAI_TEST_TEMP_PARENT/pgai_kanban_tmp when that variable is
# set (whitespace-trimmed, trailing slashes dropped; blank reads as unset, a
# value naming '/' is ignored) and <dir> names the default root
# _PGAI_TEMP_FALLBACK_ROOT; otherwise echo <dir> exactly as given. The
# comparison is lexical (realpath -m -s: no symlink is followed, nothing has
# to exist), so '/tmp//pgai_kanban_tmp/' names the default root too. Only the
# root itself matches, never a path below it, so the answer under a scratch
# root inside the default root is not rebased twice. The Python twin is
# temp_root._under_test_temp_parent.
# ---------------------------------------------------------------------------
_pgai_temp_under_test_parent() {
    local _dir="${1:-}" _parent _canon
    _parent="$(_pgai_temp_trim "${PGAI_TEST_TEMP_PARENT:-}")"
    if [[ -z "$_parent" ]] || _pgai_temp_root_names_filesystem_root "$_parent"; then
        printf '%s' "$_dir"
        return 0
    fi
    while [[ "$_parent" == */ ]]; do _parent="${_parent%/}"; done
    if ! _canon="$(realpath -m -s -- "$_dir" 2>/dev/null)" || [[ -z "$_canon" ]]; then
        _canon="$_dir"
        while [[ "$_canon" == *//* ]]; do _canon="${_canon//\/\//\/}"; done
        [[ "$_canon" != "/" ]] && _canon="${_canon%/}"
    fi
    if [[ "$_canon" == "$_PGAI_TEMP_FALLBACK_ROOT" ]]; then
        printf '%s/%s' "$_parent" "$_PGAI_TEMP_DEFAULT_SUBDIR"
    else
        printf '%s' "$_dir"
    fi
}

# ---------------------------------------------------------------------------
# _pgai_temp_root_names_filesystem_root <path>
# Internal: true (exit 0) when <path> is empty or canonicalises to the
# filesystem root -- the bare '/', a run of slashes ('///'), a trailing-dot or
# parent-reference spelling ('/.', '/tmp/..'), or anything else realpath -m
# collapses to '/'. This is the one test behind the resolvers' "never empty
# or '/'" safety invariant: comparing the raw string against the literal '/'
# alone lets '///' through, which names the same directory and would hand a
# cleanup helper the whole filesystem as its root.
#
# realpath -m never touches the filesystem (no component has to exist) and
# only the canonical form is compared -- the resolver still echoes the
# configured spelling unchanged when it passes, so a symlinked /tmp is not
# rewritten to its target. Where realpath is unavailable the check falls back
# to collapsing slash runs and stripping a trailing slash, which still
# catches the '///' and '/.' spellings.
# ---------------------------------------------------------------------------
_pgai_temp_root_names_filesystem_root() {
    local _p="${1:-}"
    [[ -z "$_p" ]] && return 0
    local _canon
    if _canon="$(realpath -m -- "$_p" 2>/dev/null)" && [[ -n "$_canon" ]]; then
        [[ "$_canon" == "/" ]] && return 0
        return 1
    fi
    # Fallback canonicalisation: collapse '//' runs, drop a trailing '/.' or '/'.
    while [[ "$_p" == *//* ]]; do _p="${_p//\/\//\/}"; done
    _p="${_p%/.}"
    [[ "$_p" != "/" ]] && _p="${_p%/}"
    [[ -z "$_p" || "$_p" == "/" ]]
}

# ---------------------------------------------------------------------------
# _pgai_temp_dir_from_config
# Internal: resolves the framework temp root purely from kanban.cfg's
# [paths] tmp_root/tmp_subdir (tier 2a), its self-locate fallback (tier 2b),
# or the hard-coded last resort (tier 3) — the exact three tiers
# pgai_temp_dir falls through to once its own tier-1 env-var check finds
# nothing set. Factored out so a caller that needs "the root the framework
# itself would produce, independent of what THIS invocation's
# PGAI_AGENT_KANBAN_TEMP_DIR happens to be set to" (pgai_configured_temp_root,
# below) shares this exact resolution rather than re-deriving it — the two
# functions would otherwise drift the moment one tier changed and the other
# did not. Never returns empty or a value that canonicalises to '/' (see
# _pgai_temp_root_names_filesystem_root), matching pgai_temp_dir's own
# safety invariant on the value it ultimately echoes.
#
# PRINCIPLE: every kanban entry point must establish its own environment by
# sourcing shell-env before calling pgai_temp_dir (wake scripts do this;
# create.sh mirrors that). This self-locate sub-tier is the defensive
# backstop for any caller whose PGAI_AGENT_KANBAN_ROOT_PATH is unset.
#
# Sub-tier 2a: locate kanban.cfg under the kanban root the environment names
# (_pgai_temp_env_root_into: PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT)
# when available.
# Sub-tier 2b (self-locate): when the environment names no root,
# derive the install root from _PGAI_TEMP_SH_DIR (captured at source time as
# <install>/scripts/lib). The install root is two directories up. Try
# that path's kanban.cfg before falling to Tier 3. This protects callers such
# as dashboard pane scripts that may not inherit the full framework env.
# Must NOT use BASH_SOURCE inside the function — _PGAI_TEMP_SH_DIR is the
# correct reference (captured at source time with BASH_SOURCE, safe there).
#
# Explicit-config form: given a kanban.cfg path as $1, tier 2 reads that
# file's [paths] pair and nothing else -- sub-tiers 2a and 2b are skipped, so
# a missing file goes straight to tier 3. This is
# resolve_temp_root(kanban_root)'s rule in the Python resolver.
#
# Per-key defaults: whichever pair is read, a key left absent or blank takes
# its own default -- tmp_root /tmp, tmp_subdir pgai_kanban_tmp -- so a lone
# tmp_root = /data resolves to /data/pgai_kanban_tmp. With both keys unset
# the defaults join to the tier-3 root itself.
# ---------------------------------------------------------------------------
_pgai_temp_dir_from_config() {
    local _tmp_root="" _tmp_subdir=""

    # Source ini_parser.sh only if read_ini is not already available.
    if ! command -v read_ini >/dev/null 2>&1; then
        # shellcheck source=ini_parser.sh
        source "${_PGAI_TEMP_SH_DIR}/ini_parser.sh"
    fi

    if [[ $# -ge 1 ]]; then
        # Explicit-config form: this file alone.
        if [[ -n "$1" && -r "$1" ]]; then
            _pgai_temp_read_pair "$1"
        fi
    else
        local _cfg_dir
        _pgai_temp_env_root_into _cfg_dir

        # Sub-tier 2a: env-var points to a readable kanban.cfg.
        if [[ -n "$_cfg_dir" && -r "${_cfg_dir}/kanban.cfg" ]]; then
            _pgai_temp_read_pair "${_cfg_dir}/kanban.cfg"
        fi

        # Sub-tier 2b: self-locate fallback when env var was unset/empty or its
        # kanban.cfg was unreadable or left tmp_root blank.
        if [[ -z "$_tmp_root" ]]; then
            _pgai_temp_self_located_pair
        fi
    fi

    # Per-key defaults (the kanban.cfg_example / key-registry defaults); with
    # neither key set -- config absent or unreadable -- they join to the
    # tier-3 last resort, _PGAI_TEMP_FALLBACK_ROOT.
    local dir
    dir="${_tmp_root:-$_PGAI_TEMP_DEFAULT_PARENT}/${_tmp_subdir:-$_PGAI_TEMP_DEFAULT_SUBDIR}"

    # Safety invariant: this resolver must never return empty or a value that
    # canonicalises to the filesystem root (a configured tmp_root of '/' with
    # a tmp_subdir of '/' would otherwise pass a raw-string test as '///').
    if _pgai_temp_root_names_filesystem_root "$dir"; then
        dir="$_PGAI_TEMP_FALLBACK_ROOT"
    fi

    # Test scratch root (header): only when the variable is present, so a
    # production call pays no extra subshell.
    if [[ -n "${PGAI_TEST_TEMP_PARENT:-}" ]]; then
        dir="$(_pgai_temp_under_test_parent "$dir")"
    fi

    printf '%s' "$dir"
}

# ---------------------------------------------------------------------------
# _pgai_temp_trim <value>
# Internal: echo <value> with leading and trailing whitespace removed, using
# parameter expansion only (no subprocess -- this runs on every pgai_temp_dir
# call). Matches the Python resolver's str.strip() for ASCII whitespace.
# ---------------------------------------------------------------------------
_pgai_temp_trim() {
    local _v="${1:-}"
    _v="${_v#"${_v%%[![:space:]]*}"}"
    _v="${_v%"${_v##*[![:space:]]}"}"
    printf '%s' "$_v"
}

# ---------------------------------------------------------------------------
# _pgai_temp_home_into VAR <value>
# Internal: VAR = <value> with a leading '~' or '~/' made the home folder
# ($HOME, else the home of the user the shell runs as) with its trailing
# slashes dropped; '~name' and '$HOME' are not expanded and any other value
# is copied as it is. A bare '~' naming the home '/' gives '/'. No process.
# ---------------------------------------------------------------------------
_pgai_temp_home_into() {
    local _ph_value="${2:-}" _ph_home
    case "$_ph_value" in
        "~" | "~/"*)
            _ph_home=~
            while [[ "$_ph_home" == */ ]]; do _ph_home="${_ph_home%/}"; done
            _ph_value="${_ph_home}${_ph_value:1}"
            [[ -n "$_ph_value" ]] || _ph_value="/"
            ;;
    esac
    printf -v "$1" '%s' "$_ph_value"
}

# ---------------------------------------------------------------------------
# _pgai_temp_env_root_into VAR
# Internal: VAR = the kanban root the environment names, by the order
# env_bootstrap.sh states and pgai_agent_kanban.env.root_from_environment
# reads -- PGAI_AGENT_KANBAN_ROOT_PATH when not blank, else KANBAN_ROOT --
# whitespace-trimmed, with a leading '~' expanded (_pgai_temp_home_into);
# "" when neither is set. No process: this runs on every pgai_temp_dir call.
# ---------------------------------------------------------------------------
_pgai_temp_env_root_into() {
    local _pe_root="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
    _pe_root="${_pe_root#"${_pe_root%%[![:space:]]*}"}"
    _pe_root="${_pe_root%"${_pe_root##*[![:space:]]}"}"
    if [[ -z "$_pe_root" ]]; then
        _pe_root="${KANBAN_ROOT:-}"
        _pe_root="${_pe_root#"${_pe_root%%[![:space:]]*}"}"
        _pe_root="${_pe_root%"${_pe_root##*[![:space:]]}"}"
    fi
    _pgai_temp_home_into "$1" "$_pe_root"
}

# ---------------------------------------------------------------------------
# _pgai_temp_self_located_pair
# Internal, sub-tier 2b of _pgai_temp_dir_from_config: set the caller's
# _tmp_root / _tmp_subdir locals (bash dynamic scope) from the kanban.cfg of
# the install this temp.sh sits in, when that file is readable; leaves them
# untouched otherwise.
# ---------------------------------------------------------------------------
_pgai_temp_self_located_pair() {
    local _self_root
    # _PGAI_TEMP_SH_DIR is <install>/scripts/lib; install root is two up.
    _self_root="$(cd "${_PGAI_TEMP_SH_DIR}/../.." && pwd)"
    if [[ -r "${_self_root}/kanban.cfg" ]]; then
        _pgai_temp_read_pair "${_self_root}/kanban.cfg"
    fi
}

# ---------------------------------------------------------------------------
# _pgai_temp_read_pair <kanban_cfg>
# Internal, the one read of a kanban.cfg [paths] pair (the explicit config,
# the one under the environment's kanban root and the self-located one all
# come here): set the caller's _tmp_root / _tmp_subdir locals (bash dynamic
# scope) from <kanban_cfg>, with tmp_root made absolute so every working
# directory gets the same root:
#   - absent, blank or already absolute: as read;
#   - '~' or '~/...': the home folder ($HOME, else the home of the user the
#     shell runs as) with its trailing slashes dropped, then the rest of the
#     value; '~name' and '$HOME' are not expanded;
#   - any other relative value: joined to the folder <kanban_cfg> is in.
# Starts no process: the folder comes from path_abs_dir_into. The Python
# twin is temp_root._paths_pair.
# ---------------------------------------------------------------------------
_pgai_temp_read_pair() {
    local _cfg="$1" _cfg_dir
    _tmp_root="$(read_ini "$_cfg" paths tmp_root "")"
    _tmp_subdir="$(read_ini "$_cfg" paths tmp_subdir "")"
    case "$_tmp_root" in
        "" | /*) ;;
        "~" | "~/"*)
            _pgai_temp_home_into _tmp_root "$_tmp_root"
            ;;
        *)
            if path_abs_dir_into _cfg_dir "$_cfg" 2>/dev/null; then
                _tmp_root="${_cfg_dir%/}/${_tmp_root}"
            fi
            ;;
    esac
}

# ---------------------------------------------------------------------------
# pgai_temp_dir [kanban_cfg]
# Echo the resolved framework temp root directory and ensure it exists.
# The path is spelled as the winning tier gives it (a configured trailing
# slash is kept).
#
# Resolution order:
#   1. PGAI_AGENT_KANBAN_TEMP_DIR — env-var override, whitespace-trimmed;
#      blank reads as unset.
#   2a. ${tmp_root}/${tmp_subdir} from kanban.cfg under the environment's
#       kanban root (PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT), a key absent or blank taking its default (/tmp, pgai_kanban_tmp).
#   2b. Self-locate: install root derived from _PGAI_TEMP_SH_DIR/../..
#   3. Hard fallback _PGAI_TEMP_FALLBACK_ROOT (config unreadable / absent).
# With a kanban_cfg argument, tier 2 reads that file alone (see
# _pgai_temp_dir_from_config's explicit-config form); tier 1 still wins.
# With PGAI_TEST_TEMP_PARENT set, an answer from tiers 2-3 naming the
# default root is rebased under it (file header); a tier-1 override never is.
# Never returns empty or a value that canonicalises to '/' -- the tier-1
# override is held to the same invariant as the configured tiers.
# The root is created or made private by pgai_temp_root_ensure; when that
# refuses it (another user's folder, a shared sticky folder) the one stderr
# line is its own, nothing is printed on stdout and the return is 1.
# ---------------------------------------------------------------------------
pgai_temp_dir() {
    local dir
    pgai_temp_root_resolve_into dir "$@"
    pgai_temp_root_ensure "$dir" || return 1
    echo "$dir"
}

# ---------------------------------------------------------------------------
# pgai_temp_root_resolve_into VAR [kanban_cfg]
# Set VAR to the root pgai_temp_dir prints, by the same tiers and with the
# same safety invariant, without creating the folder or changing its mode:
# for a caller that only compares a path against the root. Starts no more
# processes than pgai_temp_dir's own resolution.
# ---------------------------------------------------------------------------
pgai_temp_root_resolve_into() {
    local _ptr_var="$1" _ptr_dir
    shift

    # Tier 1: env-var override (set by wake_common.sh or the operator).
    _ptr_dir="$(_pgai_temp_trim "${PGAI_AGENT_KANBAN_TEMP_DIR:-}")"
    if [[ -z "$_ptr_dir" ]]; then
        _ptr_dir="$(_pgai_temp_dir_from_config "$@")"
    fi

    # Safety invariant: resolver must never return empty or a value that
    # canonicalises to the filesystem root. The fallback substituted here is
    # not the override itself, so it is rebased under a test scratch root
    # like any configured answer (the configured tiers already were).
    if _pgai_temp_root_names_filesystem_root "$_ptr_dir"; then
        _ptr_dir="$_PGAI_TEMP_FALLBACK_ROOT"
        if [[ -n "${PGAI_TEST_TEMP_PARENT:-}" ]]; then
            _ptr_dir="$(_pgai_temp_under_test_parent "$_ptr_dir")"
        fi
    fi
    printf -v "$_ptr_var" '%s' "$_ptr_dir"
}

# ---------------------------------------------------------------------------
# pgai_temp_root_ensure <dir>
# Make <dir> a private temp root of this user (header, "Private root"):
#   - absent: created with mkdir -p, the folder itself mode 0700 (a missing
#     parent gets the umask's mode); a failed mkdir prints its own error and
#     returns 0, so the caller's next write reports the folder;
#   - a directory owned by this user (effective uid): returned as it is when
#     no group or other bit is set, else those bits are removed (755 -> 700;
#     owner bits are never added);
#   - a directory owned by another user, or one with the sticky bit set (a
#     shared folder such as /tmp, refused even when this user owns it): one
#     line on stderr naming the folder and the fix, return 1.
# Prints nothing on stdout. One stat call on an existing folder; no python.
# ---------------------------------------------------------------------------
pgai_temp_root_ensure() {
    local dir="${1:-}" _st _uid _mode
    [[ -n "$dir" ]] || return 1
    if [[ ! -e "$dir" ]]; then
        mkdir -p -m700 -- "$dir"
        return 0
    fi
    [[ -d "$dir" ]] || return 0
    _st="$(stat -L -c '%u %a' -- "$dir" 2>/dev/null || stat -L -f '%u %Lp' -- "$dir" 2>/dev/null)" || return 0
    _uid="${_st%% *}"
    _mode="${_st##* }"
    [[ "$_uid" =~ ^[0-9]+$ && "$_mode" =~ ^[0-7]+$ ]] || return 0
    if [[ "$_uid" != "$EUID" ]]; then
        echo "temp root ${dir} is owned by uid ${_uid}, not by this user (uid ${EUID}); point PGAI_AGENT_KANBAN_TEMP_DIR or kanban.cfg [paths] tmp_root at a folder of your own" >&2
        return 1
    fi
    if (( 8#$_mode & 8#1000 )); then
        echo "temp root ${dir} is a shared folder (sticky bit set); point PGAI_AGENT_KANBAN_TEMP_DIR or kanban.cfg [paths] tmp_root at a folder of your own" >&2
        return 1
    fi
    if (( 8#$_mode & 8#077 )); then
        chmod go-rwx -- "$dir" 2>/dev/null || true
    fi
    return 0
}

# ---------------------------------------------------------------------------
# pgai_temp_dir_writable <dir>
# Return 0 when <dir> is a directory in which this user can create and
# remove a file -- one probe file is made there with mktemp and removed --
# and 1 otherwise (missing, not a directory, no write or search permission).
# Prints nothing. The wake's preflight and install ask it of the temp root.
# ---------------------------------------------------------------------------
pgai_temp_dir_writable() {
    local dir="${1:-}" _probe
    [[ -n "$dir" && -d "$dir" ]] || return 1
    _probe="$(mktemp "${dir%/}/.pgai_writable_probe.XXXXXX" 2>/dev/null)" || return 1
    rm -f -- "$_probe" 2>/dev/null || return 1
    return 0
}

# ---------------------------------------------------------------------------
# pgai_configured_temp_root [kanban_cfg]
# Echo the framework temp root exactly as kanban.cfg (or its self-locate /
# hard-coded fallback) configures it — deliberately IGNORING any
# PGAI_AGENT_KANBAN_TEMP_DIR override present in the current environment.
# With a kanban_cfg argument, only that file's [paths] is read. Rebased
# under PGAI_TEST_TEMP_PARENT exactly as pgai_temp_dir's configured answer
# is (file header), so with no override the two forms always agree.
#
# Use this, never pgai_temp_dir, when the question is "did the framework
# itself produce this root" rather than "what root should THIS invocation
# use". team/scripts/lib/git_boundary_guard.sh's fixture-local exemption is
# a caller: the framework's own temp root stays fixture-local whatever
# narrower PGAI_AGENT_KANBAN_TEMP_DIR the caller sets, so it needs the root
# the override cannot move.
#
# Never returns empty or a value that canonicalises to '/' -- the same
# safety invariant pgai_temp_dir enforces on its own final answer, tested
# by _pgai_temp_root_names_filesystem_root so that '///' and '/x/..' are
# rejected along with the bare '/'. Read-only: unlike pgai_temp_dir, this
# does not create the directory — a caller comparing paths has no need to
# bring a root into existence just to ask whether it is the framework's own.
# ---------------------------------------------------------------------------
pgai_configured_temp_root() {
    _pgai_temp_dir_from_config "$@"
}

# ---------------------------------------------------------------------------
# pgai_temp_subdir <name>
# Create (mode 0700) and echo a named subdirectory under the framework temp
# root. Idempotent: safe to call multiple times; an existing subdirectory
# keeps its mode. Returns 1, printing nothing, when pgai_temp_dir refuses
# the root.
# Usage: local subdir; subdir="$(pgai_temp_subdir tests)"
# ---------------------------------------------------------------------------
pgai_temp_subdir() {
    local name="$1"
    if [[ -z "$name" ]]; then
        echo "temp.sh: pgai_temp_subdir requires a name argument" >&2
        return 1
    fi
    local root
    root="$(pgai_temp_dir)" || return 1
    local subdir="${root}/${name}"
    [[ -d "$subdir" ]] || mkdir -p -m700 -- "$subdir"
    echo "$subdir"
}

# ---------------------------------------------------------------------------
# pgai_mktemp [prefix]
# Create a uniquely named temp FILE inside the framework temp root.
# The optional prefix is prepended to the generated name; defaults to "pgai_tmp".
# Usage: local f; f="$(pgai_mktemp my_script)"
# ---------------------------------------------------------------------------
pgai_mktemp() {
    local prefix="${1:-pgai_tmp}"
    local root
    root="$(pgai_temp_dir)" || return 1
    mktemp "${root}/${prefix}.XXXXXX"
}

# ---------------------------------------------------------------------------
# pgai_mktemp_d [prefix]
# Create a uniquely named temp DIRECTORY inside the framework temp root.
# The optional prefix is prepended to the generated name; defaults to "pgai_tmp".
# Usage: local d; d="$(pgai_mktemp_d scratch)"
# ---------------------------------------------------------------------------
pgai_mktemp_d() {
    local prefix="${1:-pgai_tmp}"
    local root
    root="$(pgai_temp_dir)" || return 1
    mktemp -d "${root}/${prefix}.XXXXXX"
}

# ---------------------------------------------------------------------------
# pgai_temp_cleanup <path>
# Remove a specific file or directory, but ONLY if it lives under the
# configured temp root.  Refuses (with a stderr message and non-zero exit)
# to remove paths outside the root — this guards against accidents when
# callers pass a wrong variable.
# Usage: pgai_temp_cleanup "$my_temp_file"
# ---------------------------------------------------------------------------
pgai_temp_cleanup() {
    local target="$1"
    if [[ -z "$target" ]]; then
        echo "temp.sh: pgai_temp_cleanup requires a path argument" >&2
        return 1
    fi

    local root
    root="$(pgai_temp_dir)" || return 1

    # Resolve both paths to their canonical form so symlinks and relative
    # components don't allow escaping the root.  Use readlink -m (no
    # requirement that the path exists) so we can check paths to files
    # that have already been partially cleaned up.
    local real_root real_target
    real_root="$(readlink -m "$root")"
    real_target="$(readlink -m "$target")"

    # Require that real_target starts with real_root/ (note the trailing
    # slash guard prevents a sibling such as <root>_extra from matching).
    if [[ "$real_target" != "${real_root}/"* && "$real_target" != "$real_root" ]]; then
        echo "temp.sh: pgai_temp_cleanup: refusing to remove '${target}' — path is not under the configured temp root '${real_root}'" >&2
        return 1
    fi

    # Safety: never let callers delete the root itself via this function.
    if [[ "$real_target" == "$real_root" ]]; then
        echo "temp.sh: pgai_temp_cleanup: refusing to remove the temp root itself; use pgai_temp_cleanup_all to clear its contents" >&2
        return 1
    fi

    rm -rf "$target"
}

# ---------------------------------------------------------------------------
# pgai_temp_cleanup_tests
# Remove ONLY the ${PGAI_AGENT_KANBAN_TEMP_DIR}/tests subtree.
# Scoped replacement for pgai_temp_cleanup_all in test-runner post-suite
# cleanup. Using the scoped helper prevents the runner from accidentally
# wiping live agent session files that reside elsewhere in the temp root
# (e.g. claude-<session>/ directories).
#
# Refuses (non-zero exit, no deletion) when:
#   - The resolved temp root is empty, '/', or '/tmp' bare.
#   - The resolved tests path equals the temp root itself.
#
# Permission-tolerant: an aborted or crashed earlier run can leave
# a directory mode 0555 (no write bit) under the tests/ subtree — a bare
# `rm -rf` cannot unlink files out of a directory it cannot write to, and
# under a caller's `set -euo pipefail` that turns a purely cosmetic
# housekeeping failure into the caller's own fatal exit.  Before removing,
# this function restores owner-write on every directory in the subtree
# (`chmod -R u+w`), which only ever touches paths strictly inside the
# already-validated tests_path — never anything the guards above refused.
# If removal still fails after that recovery attempt (a permission problem
# chmod itself cannot fix, e.g. a directory this process does not own), the
# function narrates the exact path to stderr and returns non-zero rather
# than deleting nothing silently; it is the caller's job to treat that as a
# non-fatal warning rather than a runner-wide failure. It then also sets the
# global array PGAI_TEMP_CLEANUP_LEFTOVERS to each entry still left
# directly under the tests/ subtree (the subtree itself when it is empty),
# so a caller running it in its own shell can report each leftover as its
# own finding (gated_runner_run_instance_check); the array is empty after a
# clean sweep and after a refusal.
#
# The tests/ directory itself is removed entirely (rm -rf), mirroring the
# behaviour of pgai_temp_cleanup on a subdirectory.
#
# Usage: pgai_temp_cleanup_tests
# ---------------------------------------------------------------------------
pgai_temp_cleanup_tests() {
    PGAI_TEMP_CLEANUP_LEFTOVERS=()
    local root
    root="$(pgai_temp_dir)"

    # Belt-and-suspenders: refuse to operate on dangerous/bare paths.
    # Mirrors the same refuse-if-dangerous-root guards used by pgai_temp_cleanup_all.
    if [[ -z "$root" ]]; then
        echo "temp.sh: pgai_temp_cleanup_tests: refusing to clean empty path — pgai_temp_dir returned empty string" >&2
        return 1
    fi
    if [[ "$root" == "/" ]]; then
        echo "temp.sh: pgai_temp_cleanup_tests: refusing to clean filesystem root '/' — set PGAI_AGENT_KANBAN_TEMP_DIR to a subdirectory" >&2
        return 1
    fi
    if [[ "$root" == "/tmp" ]]; then
        echo "temp.sh: pgai_temp_cleanup_tests: refusing to clean /tmp directly — set PGAI_AGENT_KANBAN_TEMP_DIR to a subdirectory" >&2
        return 1
    fi

    local tests_path="${root}/tests"

    # Guard: resolved tests path must not equal the root itself.
    if [[ "$tests_path" == "$root" ]]; then
        echo "temp.sh: pgai_temp_cleanup_tests: refusing to remove the temp root itself — tests path resolved to root" >&2
        return 1
    fi

    # Remove the tests/ subtree only if it exists.  No error when absent.
    if [[ -e "$tests_path" ]]; then
        # Restore owner-write on every directory in the subtree before
        # removing, so a read-only leftover from an earlier aborted run
        # doesn't block the sweep.  Safe: $tests_path was
        # validated above to sit strictly inside the configured temp root,
        # so this only ever restores permissions on the framework's own
        # scratch, never anything outside it.
        chmod -R u+w "$tests_path" 2>/dev/null || true
        # rm's own stderr is left unsuppressed here (unlike the chmod
        # above) so a leftover the permission recovery genuinely could not
        # fix still names its own specific path via rm's native
        # "cannot remove '<path>': <reason>" line, in addition to the
        # summary below.
        if ! rm -rf "$tests_path"; then
            echo "temp.sh: pgai_temp_cleanup_tests: could not fully remove '${tests_path}' even after restoring write permission — leaving it in place for manual inspection" >&2
            local leftover
            while IFS= read -r -d '' leftover; do
                PGAI_TEMP_CLEANUP_LEFTOVERS+=("$leftover")
            done < <(find "$tests_path" -mindepth 1 -maxdepth 1 -print0 2>/dev/null | sort -z)
            [[ ${#PGAI_TEMP_CLEANUP_LEFTOVERS[@]} -gt 0 ]] || PGAI_TEMP_CLEANUP_LEFTOVERS=("$tests_path")
            return 1
        fi
    fi
}

# ---------------------------------------------------------------------------
# _pgai_temp_is_provider_session_dir <basename>
# Return 0 (true) if <basename> matches a known provider session directory
# pattern that must NEVER be deleted by kanban cleanup routines.
#
# Provider session directories are written by AI provider CLIs (e.g. the
# claude CLI) into PGAI_AGENT_KANBAN_TEMP_DIR via the provider TMPDIR bridge.
# They are foreign to the kanban framework and must be treated as read-only
# transients owned by the provider process, not by the kanban.
#
# Pattern rules (glob syntax):
#   claude-*    — Claude CLI session dirs (e.g. claude-1000, claude-XXXX)
#   codex-*     — OpenAI Codex session dirs
#   gemini-*    — Google Gemini session dirs
#
# This list is intentionally conservative: prefer false-positive (too many
# excluded) over false-negative (a provider dir gets deleted).
# ---------------------------------------------------------------------------
_pgai_temp_is_provider_session_dir() {
    local name="$1"
    case "$name" in
        claude-*|codex-*|gemini-*)
            return 0  # provider session dir — do not delete
            ;;
    esac
    return 1
}

# ---------------------------------------------------------------------------
# pgai_temp_cleanup_all
# Remove all contents INSIDE the framework temp root (subdirs and files).
# The root directory itself is preserved.
# Never removes arbitrary /tmp content — only operates within the configured root.
# Refuses to act (with a stderr message and non-zero exit) when the resolved
# root is empty, '/', or '/tmp' bare.
#
# Provider session directories (claude-*, codex-*, gemini-*) are EXCLUDED
# from deletion. These are foreign to the kanban framework and are owned by
# the AI provider CLI process. Skipping them prevents the provider TMPDIR
# bridge from inadvertently wiping live session state while an agent is running.
#
# Usage: pgai_temp_cleanup_all
# ---------------------------------------------------------------------------
pgai_temp_cleanup_all() {
    local root
    root="$(pgai_temp_dir)"

    # Belt-and-suspenders: refuse to operate on dangerous/bare paths — the
    # computed root must not be empty, '/', or '/tmp' bare before a
    # recursive wipe proceeds.
    if [[ -z "$root" ]]; then
        echo "temp.sh: pgai_temp_cleanup_all: refusing to clean empty path — pgai_temp_dir returned empty string" >&2
        return 1
    fi
    if [[ "$root" == "/" ]]; then
        echo "temp.sh: pgai_temp_cleanup_all: refusing to clean filesystem root '/' — set PGAI_AGENT_KANBAN_TEMP_DIR to a subdirectory" >&2
        return 1
    fi
    if [[ "$root" == "/tmp" ]]; then
        echo "temp.sh: pgai_temp_cleanup_all: refusing to clean /tmp directly — set PGAI_AGENT_KANBAN_TEMP_DIR to a subdirectory" >&2
        return 1
    fi

    # Remove contents but not the root directory itself.
    # The glob expansion is done by bash; if the dir is empty the loop body
    # never runs (no error from rm on a non-existent target).
    local item _basename
    for item in "${root}"/*; do
        # Guard against the empty-glob case: "${root}/*" expands to the
        # literal string when the directory is empty.
        [[ -e "$item" ]] || continue

        # Provider session dir fence: skip claude-*, codex-*, gemini-* dirs —
        # they are owned by the provider CLI process, not by the kanban.
        # Deleting them while an agent runs destroys live session state.
        _basename="$(basename "$item")"
        if _pgai_temp_is_provider_session_dir "$_basename"; then
            echo "temp.sh: pgai_temp_cleanup_all: skipping provider session dir: $item" >&2
            continue
        fi

        rm -rf "$item"
    done
    unset _basename
}

# ---------------------------------------------------------------------------
# pgai_project_temp_dir [project_name]
# Echo the per-project temp directory and ensure it exists.
#
# Resolution order:
#   1. If project_name is provided: this install's folder for it,
#      <framework_root>/projects/<project_name> or <project_name>@<hash>
#      (pgai_project_temp_path_into)
#   2. If PP_TEMP_DIR is set (exported by pp_load_config): use PP_TEMP_DIR
#   3. Fallback: the install-wide framework root (pgai_temp_dir)
#
# The per-project layout is:
#   $(pgai_temp_dir)/projects/<project_name>/   (or <project_name>@<hash>/)
# Sub-paths under that root carry project-scoped temp (worktrees, doc, etc.).
# Shared non-project scratch (tests/, dashboard/) stays at the framework root.
#
# The directory is created with mkdir -p before being echoed: mode 0700 (and
# the projects/ folder too) for a subtree under <root>/projects/, the umask's
# mode for a project.cfg temp_dir elsewhere. Returns 1, printing nothing,
# when pgai_temp_dir refuses the root.
# Idempotent: safe to call multiple times with the same arguments.
#
# Usage:
#   # With explicit project name:
#   local ptd; ptd="$(pgai_project_temp_dir my-project)"
#   # After pp_load_config has been called (PP_TEMP_DIR is set):
#   local ptd; ptd="$(pgai_project_temp_dir)"
# ---------------------------------------------------------------------------
pgai_project_temp_dir() {
    local project_name="${1:-}"
    local dir

    local temp_root projects_dir
    temp_root="$(pgai_temp_dir)" || return 1
    projects_dir="${temp_root}/projects"
    if [[ -n "$project_name" ]]; then
        # Explicit project name: this install's folder for it under
        # <framework_root>/projects/ (pgai_project_temp_path_into). Each
        # project of each install owns its own namespace, so cleanup of one
        # cannot reach another.
        pgai_project_temp_path_into dir "$temp_root" "$project_name"
    elif [[ -n "${PP_TEMP_DIR:-}" ]]; then
        # pp_load_config has been called; use the pre-resolved absolute path.
        dir="${PP_TEMP_DIR}"
    else
        # No project context — fall back to the install-wide temp root.
        echo "$temp_root"
        return 0
    fi

    # A subtree directly under <root>/projects/ records its owner, and it and
    # the projects/ folder are created mode 0700; a project.cfg temp_dir
    # pointing anywhere else is left unmarked and gets the umask's mode.
    if [[ "$dir" == "${projects_dir}/"* && "${dir#"${projects_dir}/"}" != */* ]]; then
        [[ -d "$dir" ]] || mkdir -p -m700 -- "$projects_dir" "$dir"
        pgai_project_temp_mark_owner "$dir"
    else
        mkdir -p "$dir"
    fi
    echo "$dir"
}

# ---------------------------------------------------------------------------
# _pgai_temp_physical_dir_into VAR <dir>
# Internal: VAR = the canonical path of the existing directory <dir> --
# symlinks resolved, '.' and '..' collapsed, what `realpath -e` prints --
# or "" (status 1) when <dir> is not a directory that can be entered. Uses
# the builtin `cd -P` and changes back before it returns, so it starts no
# process; PWD, OLDPWD and CDPATH are as they were.
# ---------------------------------------------------------------------------
_pgai_temp_physical_dir_into() {
    local _pt_here="$PWD" OLDPWD CDPATH="" _pt_dir="${2:-}"
    printf -v "$1" '%s' ""
    [[ -n "$_pt_dir" && -d "$_pt_dir" ]] || return 1
    [[ "$_pt_dir" == -* ]] && _pt_dir="./${_pt_dir}"
    cd -P -- "$_pt_dir" 2>/dev/null || return 1
    printf -v "$1" '%s' "$PWD"
    cd -- "$_pt_here" 2>/dev/null || return 1
    PWD="$_pt_here"
}

# ---------------------------------------------------------------------------
# _pgai_temp_owner_root_into VAR
# Internal: VAR = the canonical path of the kanban root this shell works for
# -- the environment's kanban root (_pgai_temp_env_root_into), else the
# install this temp.sh sits in when it holds a kanban.cfg -- or "" when
# neither names an existing directory. Set without starting a process.
# ---------------------------------------------------------------------------
_pgai_temp_owner_root_into() {
    local _po_root
    _pgai_temp_env_root_into _po_root
    if [[ -z "$_po_root" ]]; then
        _po_root="${_PGAI_TEMP_SH_DIR}/../.."
        if [[ ! -r "${_po_root}/kanban.cfg" ]]; then
            printf -v "$1" '%s' ""
            return 0
        fi
    fi
    _pgai_temp_physical_dir_into "$1" "$_po_root" || true
}

# ---------------------------------------------------------------------------
# _pgai_temp_root_hash_into VAR <text>
# Internal: VAR = the 32-bit FNV-1a hash of the bytes of <text>, as eight
# lower-case hex digits. Arithmetic only, no process. The Python twin is
# temp_root._root_hash.
# ---------------------------------------------------------------------------
_pgai_temp_root_hash_into() {
    local LC_ALL=C _ph_text="${2:-}" _ph_i _ph_byte _ph_hash=2166136261
    for (( _ph_i = 0; _ph_i < ${#_ph_text}; _ph_i++ )); do
        printf -v _ph_byte '%d' "'${_ph_text:_ph_i:1}"
        _ph_hash=$(( ((_ph_hash ^ (_ph_byte & 255)) * 16777619) & 4294967295 ))
    done
    printf -v "$1" '%08x' "$_ph_hash"
}

# ---------------------------------------------------------------------------
# _pgai_temp_install_id_into VAR <kanban_root>
# Internal: VAR = the install id of <kanban_root>, the first line of its
# .install-id (_PGAI_INSTALL_ID_FILE) with surrounding blanks dropped, or ""
# when <kanban_root> is empty, the file is missing or unreadable, or the line
# is not 1 to 64 letters, digits, '_' or '-'. Builtins only. The Python twin
# is temp_root.install_id.
# ---------------------------------------------------------------------------
_pgai_temp_install_id_into() {
    local _pi_file="${2:-}/${_PGAI_INSTALL_ID_FILE}" _pi_id=""
    printf -v "$1" '%s' ""
    [[ -n "${2:-}" && -f "$_pi_file" && -r "$_pi_file" ]] || return 0
    { IFS= read -r _pi_id || true; } < "$_pi_file" 2>/dev/null
    _pi_id="${_pi_id#"${_pi_id%%[![:space:]]*}"}"
    _pi_id="${_pi_id%"${_pi_id##*[![:space:]]}"}"
    [[ "$_pi_id" =~ ^[A-Za-z0-9_-]{1,64}$ ]] || return 0
    printf -v "$1" '%s' "$_pi_id"
}

# ---------------------------------------------------------------------------
# _pgai_temp_install_id_ensure_into VAR <kanban_root>
# Internal: as _pgai_temp_install_id_into, first writing a new id when
# <kanban_root> is a directory without a .install-id: sixteen random hex
# digits ($SRANDOM, or $RANDOM on a bash without it), the file created with
# noclobber so that of two writers racing the first wins, then read back.
# VAR is "" when the file cannot be written or holds no valid id. Builtins
# only. The Python twin is temp_root._ensure_install_id.
# ---------------------------------------------------------------------------
_pgai_temp_install_id_ensure_into() {
    local _pn_file="${2:-}/${_PGAI_INSTALL_ID_FILE}" _pn_new _pn_had_noclobber=""
    _pgai_temp_install_id_into "$1" "${2:-}"
    [[ -z "${!1}" && -n "${2:-}" && -d "${2:-}" ]] || return 0
    [[ -e "$_pn_file" || -L "$_pn_file" ]] && return 0
    if [[ -n "${SRANDOM:-}" ]]; then
        printf -v _pn_new '%08x%08x' "$SRANDOM" "$SRANDOM"
    else
        printf -v _pn_new '%04x%04x%04x%04x' $(( RANDOM * 2 + RANDOM % 2 )) $(( RANDOM * 2 + RANDOM % 2 )) \
            $(( RANDOM * 2 + RANDOM % 2 )) $(( RANDOM * 2 + RANDOM % 2 ))
    fi
    [[ "$-" == *C* ]] && _pn_had_noclobber=1
    set -C
    { printf '%s\n' "$_pn_new" > "$_pn_file"; } 2>/dev/null || true
    [[ -n "$_pn_had_noclobber" ]] || set +C
    _pgai_temp_install_id_into "$1" "${2:-}"
}

# ---------------------------------------------------------------------------
# _pgai_temp_marker_verdict_into VAR <dir> <own_root> <own_id> [ROOT_VAR [ID_VAR]]
# Internal: VAR = whose folder <dir> is by its owner marker (header, "Owner
# marker"), for the install at the canonical kanban root <own_root> whose
# install id is <own_id> ("" when it has none):
#   absent   <dir> holds no marker file
#   none     the marker cannot be read, or it has no id and names no kanban
#            root or one that no longer exists
#   own      the marker names this install where it is: <own_id> with
#            <own_root>, or, without an id, <own_root>
#   moved    the marker has <own_id> and a kanban root that no longer holds
#            that id: this install, moved since the marker was written
#   foreign  another install: another id; <own_id> at a kanban root that
#            still holds it (one of two copies of an install); or, without
#            an id, another kanban root that exists
# ROOT_VAR and ID_VAR, when named, get the marker's two lines (blanks
# dropped). Builtins only. The Python twin is temp_root.marker_verdict.
# ---------------------------------------------------------------------------
_pgai_temp_marker_verdict_into() {
    local _mv_marker="${2:-}/${_PGAI_PROJECT_OWNER_MARKER}" _mv_own="${3:-}" _mv_own_id="${4:-}"
    local _mv_root="" _mv_id="" _mv_canon="" _mv_there="" _mv_verdict="absent"
    if [[ -f "$_mv_marker" ]]; then
        _mv_verdict="none"
        if [[ -r "$_mv_marker" ]]; then
            { IFS= read -r _mv_root || true; IFS= read -r _mv_id || true; } < "$_mv_marker" 2>/dev/null
            _mv_root="${_mv_root#"${_mv_root%%[![:space:]]*}"}"
            _mv_root="${_mv_root%"${_mv_root##*[![:space:]]}"}"
            _mv_id="${_mv_id#"${_mv_id%%[![:space:]]*}"}"
            _mv_id="${_mv_id%"${_mv_id##*[![:space:]]}"}"
            if [[ -n "$_mv_id" ]]; then
                if [[ -z "$_mv_own_id" || "$_mv_id" != "$_mv_own_id" ]]; then
                    _mv_verdict="foreign"
                elif [[ -n "$_mv_root" && -n "$_mv_own" && "$_mv_root" == "$_mv_own" ]]; then
                    _mv_verdict="own"
                elif _pgai_temp_physical_dir_into _mv_canon "$_mv_root" && [[ "$_mv_canon" == "$_mv_own" ]]; then
                    _mv_verdict="own"
                else
                    _pgai_temp_install_id_into _mv_there "$_mv_root"
                    if [[ "$_mv_there" == "$_mv_own_id" ]]; then
                        _mv_verdict="foreign"
                    else
                        _mv_verdict="moved"
                    fi
                fi
            elif [[ -n "$_mv_root" && -n "$_mv_own" && "$_mv_root" == "$_mv_own" ]]; then
                _mv_verdict="own"
            elif _pgai_temp_physical_dir_into _mv_canon "$_mv_root"; then
                if [[ "$_mv_canon" == "$_mv_own" ]]; then
                    _mv_verdict="own"
                else
                    _mv_verdict="foreign"
                fi
            fi
        fi
    fi
    printf -v "$1" '%s' "$_mv_verdict"
    [[ -z "${5:-}" ]] || printf -v "$5" '%s' "$_mv_root"
    [[ -z "${6:-}" ]] || printf -v "$6" '%s' "$_mv_id"
    return 0
}

# ---------------------------------------------------------------------------
# pgai_project_temp_path_into VAR <temp_root> <project_name>
# VAR = this install's temp folder for <project_name> under <temp_root>,
# the one place that names it (header, "Owner marker"). With <plain> =
# <temp_root>/projects/<project_name>, each folder's owner marker read by
# _pgai_temp_marker_verdict_into for this shell's canonical kanban root and
# install id, first match wins:
#   1. <plain> is this install's where it is ("own")              -> <plain>
#   2. a <plain>@* folder is ("own"; the first in byte order)     -> that one
#   3. <plain>@<hash of the kanban root> or <plain>@<hash of the id> has no
#      marker, or one that is "none"                              -> that one
#   4. <plain> was made by this install before it moved ("moved") -> <plain>
#   5. a <plain>@* folder was ("moved"; the first in byte order)  -> that one
#   6. <plain> has no marker or a "none" one, no kanban root is
#      known, or the project name is blank                         -> <plain>
#   7. <plain> is another install's: a new folder of this install,
#      <plain>@<hash of the install id> -- <plain>@<hash of the kanban root>
#      when no id can be had -- or, when another folder has that name,
#      the same with -2, -3, ... appended                          -> that one
# So a host with one install keeps <plain>, a second install with a project
# of the same name gets a folder of its own and keeps it when the first
# removes its project, and an install that is moved keeps its folders while
# a new install at its old path gets folders of its own. Creates nothing but
# the install's .install-id, and that only in case 7 when there is none, so
# that the name given there is the one later calls find. Starts no process
# (markers and the id are read with the builtin read, folders found by
# glob). '@' is not allowed in a project name, so no project has an '@'
# folder as its <plain>. The Python twin is temp_root.project_temp_dir.
# ---------------------------------------------------------------------------
pgai_project_temp_path_into() {
    local _pp_var="$1" _pp_plain="${2:-}/projects/${3:-}" _pp_own _pp_id _pp_v _pp_plain_v _pp_alt
    local _pp_by_root _pp_by_id="" _pp_unmarked="" _pp_moved="" _pp_hash _pp_name _pp_n
    local LC_ALL=C
    printf -v "$_pp_var" '%s' "$_pp_plain"
    [[ -n "${3:-}" ]] || return 0
    _pgai_temp_owner_root_into _pp_own
    [[ -n "$_pp_own" ]] || return 0
    _pgai_temp_install_id_into _pp_id "$_pp_own"
    _pgai_temp_marker_verdict_into _pp_plain_v "$_pp_plain" "$_pp_own" "$_pp_id"
    [[ "$_pp_plain_v" == "own" ]] && return 0
    _pgai_temp_root_hash_into _pp_hash "$_pp_own"
    _pp_by_root="${_pp_plain}@${_pp_hash}"
    if [[ -n "$_pp_id" ]]; then
        _pgai_temp_root_hash_into _pp_hash "$_pp_id"
        _pp_by_id="${_pp_plain}@${_pp_hash}"
    fi
    for _pp_alt in "$_pp_plain"@*; do
        [[ -d "$_pp_alt" ]] || continue
        _pgai_temp_marker_verdict_into _pp_v "$_pp_alt" "$_pp_own" "$_pp_id"
        case "$_pp_v" in
            own)
                printf -v "$_pp_var" '%s' "$_pp_alt"
                return 0
                ;;
            moved)
                [[ -n "$_pp_moved" ]] || _pp_moved="$_pp_alt"
                ;;
            absent | none)
                if [[ -z "$_pp_unmarked" ]] && [[ "$_pp_alt" == "$_pp_by_root" || "$_pp_alt" == "$_pp_by_id" ]]; then
                    _pp_unmarked="$_pp_alt"
                fi
                ;;
        esac
    done
    if [[ -n "$_pp_unmarked" ]]; then
        printf -v "$_pp_var" '%s' "$_pp_unmarked"
    elif [[ "$_pp_plain_v" == "moved" ]]; then
        return 0
    elif [[ -n "$_pp_moved" ]]; then
        printf -v "$_pp_var" '%s' "$_pp_moved"
    elif [[ "$_pp_plain_v" != "foreign" ]]; then
        return 0
    else
        [[ -n "$_pp_id" ]] || _pgai_temp_install_id_ensure_into _pp_id "$_pp_own"
        _pgai_temp_root_hash_into _pp_hash "${_pp_id:-$_pp_own}"
        _pp_name="${_pp_plain}@${_pp_hash}"
        _pp_n=2
        while [[ -e "$_pp_name" || -L "$_pp_name" ]]; do
            _pp_name="${_pp_plain}@${_pp_hash}-${_pp_n}"
            _pp_n=$(( _pp_n + 1 ))
        done
        printf -v "$_pp_var" '%s' "$_pp_name"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# pgai_project_temp_mark_owner <dir>
# Record this install as the owner of the project folder <dir>, so a
# cleanup run of another install sharing the temp root leaves it alone:
# <dir>/.kanban-root gets two lines, this shell's canonical kanban root and
# its install id. The id is read from <kanban root>/.install-id, which is
# written first when it is missing (_pgai_temp_install_id_ensure_into).
#   - No marker: one is created with noclobber, so of two installs racing
#     to create one folder the first wins.
#   - A marker of this install ("own" or "moved",
#     _pgai_temp_marker_verdict_into) that names another kanban root or no
#     id -- the install was moved, or the marker was written before markers
#     held an id -- is rewritten in place (a new file renamed over it).
#   - Any other marker (another install's, or one naming a kanban root that
#     is gone) is never touched.
# Writes nothing when no kanban root is known or <dir> is not a directory;
# with no id to be had, a new marker holds the kanban root alone. Never
# fails: the folder is usable without its marker, which cleanup then keeps
# and reports. Starts no process unless it rewrites a marker.
# ---------------------------------------------------------------------------
pgai_project_temp_mark_owner() {
    local _mo_dir="${1:-}" _mo_marker _mo_own _mo_id _mo_v _mo_root="" _mo_mid="" _mo_had_noclobber=""
    [[ -n "$_mo_dir" && -d "$_mo_dir" ]] || return 0
    _mo_dir="${_mo_dir%/}"
    _mo_marker="${_mo_dir}/${_PGAI_PROJECT_OWNER_MARKER}"
    _pgai_temp_owner_root_into _mo_own
    [[ -n "$_mo_own" ]] || return 0
    _pgai_temp_install_id_ensure_into _mo_id "$_mo_own"
    _pgai_temp_marker_verdict_into _mo_v "$_mo_dir" "$_mo_own" "$_mo_id" _mo_root _mo_mid
    case "$_mo_v" in
        absent)
            [[ -e "$_mo_marker" || -L "$_mo_marker" ]] && return 0
            [[ "$-" == *C* ]] && _mo_had_noclobber=1
            set -C
            { printf '%s\n' "$_mo_own" ${_mo_id:+"$_mo_id"} > "$_mo_marker"; } 2>/dev/null || true
            [[ -n "$_mo_had_noclobber" ]] || set +C
            ;;
        own | moved)
            [[ -n "$_mo_id" ]] || return 0
            [[ "$_mo_root" == "$_mo_own" && "$_mo_mid" == "$_mo_id" ]] && return 0
            if { printf '%s\n%s\n' "$_mo_own" "$_mo_id" > "${_mo_marker}.$$"; } 2>/dev/null; then
                mv -f -- "${_mo_marker}.$$" "$_mo_marker" 2>/dev/null || rm -f -- "${_mo_marker}.$$" 2>/dev/null
            fi
            ;;
    esac
    return 0
}

# ---------------------------------------------------------------------------
# pgai_temp_foreign_owner <path>
# Look for an owner marker in <path> and each directory above it; the
# nearest one decides. When it is not this shell's install's -- its verdict
# (_pgai_temp_marker_verdict_into) is neither "own" nor "moved": another
# install's, one naming a kanban root that is gone or no root, or this shell
# has no kanban root -- print "<directory holding the marker><TAB><root it
# names>", followed by " (install id <id>)" when it holds one, and return
# 0. Return 1, printing nothing, when no marker is found or the nearest is
# this install's. Reads only.
# ---------------------------------------------------------------------------
pgai_temp_foreign_owner() {
    local dir own="" own_id="" verdict named named_id
    dir="$(realpath -m -- "${1:-}" 2>/dev/null)" || return 1
    [[ -n "$dir" ]] || return 1
    _pgai_temp_owner_root_into own
    _pgai_temp_install_id_into own_id "$own"
    while :; do
        if [[ -f "${dir}/${_PGAI_PROJECT_OWNER_MARKER}" ]]; then
            _pgai_temp_marker_verdict_into verdict "$dir" "$own" "$own_id" named named_id
            [[ "$verdict" == "own" || "$verdict" == "moved" ]] && return 1
            printf '%s\t%s%s\n' "$dir" "${named:-(no kanban root named)}" "${named_id:+ (install id ${named_id})}"
            return 0
        fi
        [[ "$dir" == "/" ]] && return 1
        dir="${dir%/*}"
        [[ -n "$dir" ]] || dir="/"
    done
}

# ---------------------------------------------------------------------------
# _pgai_tmp_is_managed_project_temp_root <basename>
# Return 0 (true) if <basename> has the shape of a managed project's own
# fixed-name temp root -- pgai_<name>_tmp, such as pgai_my-app_tmp -- rather than
# the shape of a file or directory the kanban created in bare /tmp.
#
# Several managed projects can run on one host, and a sibling project may keep
# its scratch root directly in /tmp under the same pgai_ prefix the kanban
# uses. When that project's agent creates its root while a kanban suite runs,
# the root appears in the suite's before/after diff although nothing in the
# kanban wrote it. The name alone cannot prove which project made it, so the
# cleanliness check reports such an entry as of unproven origin instead of as
# kanban residue.
#
# The kanban's own default temp-root name (pgai_kanban_tmp) is never a
# sibling's: it is the kanban's by name, so it stays kanban residue whenever
# it appears in /tmp without being the configured root. mktemp-shaped names
# (pgai_tmp.XXXXXX) do not end in "_tmp" and so are never matched here.
# ---------------------------------------------------------------------------
_pgai_tmp_is_managed_project_temp_root() {
    local name="$1"
    case "$name" in
        pgai_kanban_tmp)
            return 1  # the kanban's own default root name
            ;;
        pgai_?*_tmp)
            return 0  # pgai_<name>_tmp: a managed project's fixed-name root
            ;;
    esac
    return 1
}

# ---------------------------------------------------------------------------
# _pgai_tmp_is_kanban_residue <basename>
# Return 0 (true) if <basename> looks like a kanban-authored artifact that
# incorrectly landed in bare /tmp rather than under the configured temp root.
#
# The cleanliness check uses this helper to police only the kanban's own
# footprint. Only names that the kanban framework itself would produce (via
# pgai_mktemp / pgai_mktemp_d or direct bare-/tmp writes) are flagged;
# foreign runtime artifacts (e.g. runc-process*, systemd-private-*, snap.*)
# are not kanban residue and must not be flagged.
#
# The kanban's naming convention (from pgai_mktemp and pgai_mktemp_d):
#   pgai_mktemp [prefix]   → mktemp "${root}/${prefix}.XXXXXX"
#   pgai_mktemp_d [prefix] → mktemp -d "${root}/${prefix}.XXXXXX"
# The default prefix is "pgai_tmp"; callers may supply their own prefix.
# Correctly routed calls land under pgai_temp_dir, not bare /tmp.
#
# A bare-/tmp kanban write occurs when kanban code bypasses pgai_mktemp and
# calls mktemp (or a hardcoded path) directly in /tmp.  Such names will have
# one of the following shapes:
#   pgai_*       — kanban-prefixed mktemp calls (e.g. pgai_tmp.XXXXXX,
#                  pgai_kanban_tmp.XXXXXX, pgai_test.XXXXXX)
#   tmp.*        — default bash mktemp output (no template: mktemp → tmp.XXXXXX)
#
# Exception: a pgai_<name>_tmp name shaped like another managed project's
# temp root (_pgai_tmp_is_managed_project_temp_root) is NOT kanban residue --
# a sibling project on the same host may create it, so its origin is unproven.
# pgai_tmp_cleanliness_check reports those entries separately.
#
# Names produced by foreign runtime tools (runc-process*, systemd-*, snap.*,
# etc.) do not start with "pgai_" or "tmp." and are therefore not kanban
# residue. This is a positive-match design: entries are flagged ONLY when
# they look like kanban output, not when they fail to match a foreign-tool
# allow-list.
#
# Note: the kanban temp root basename (e.g. "pgai_kanban_tmp") is handled by
# the caller before invoking this helper — it is excluded unconditionally.
# ---------------------------------------------------------------------------
_pgai_tmp_is_kanban_residue() {
    local name="$1"
    case "$name" in
        pgai_*)
            # A sibling project's fixed-name temp root shares the prefix but
            # is not provably the kanban's -- see the exception above.
            _pgai_tmp_is_managed_project_temp_root "$name" && return 1
            # pgai_-prefixed names: written by kanban code using pgai_mktemp or
            # similar, accidentally routed to bare /tmp instead of pgai_temp_dir.
            return 0
            ;;
        tmp.*)
            # tmp.<XXXXXX>: default mktemp output when no template is supplied.
            # Bare "mktemp" calls (no arguments) produce this pattern; they are
            # the canonical bare-/tmp anti-pattern in kanban bash scripts.
            return 0
            ;;
    esac
    return 1  # foreign artifact — not kanban residue
}

# ---------------------------------------------------------------------------
# pgai_tmp_snapshot
# Capture the current set of top-level names inside /tmp as a sorted list,
# one entry per line.  Used by the test-runner harness to take a before/after
# snapshot so the post-suite cleanliness check can report new bare-/tmp
# entries created during the suite run.
#
# Output is written to stdout (redirect to a variable or file as needed).
#
# Usage:
#   _pre_tmp_snapshot="$(pgai_tmp_snapshot)"
# ---------------------------------------------------------------------------
pgai_tmp_snapshot() {
    # List only the top-level names (basenames) inside /tmp, one per line,
    # sorted.  We use 'ls -1A' which lists all entries (including hidden but
    # not . or ..) in a single-column format.  This avoids find/glob
    # pitfalls with filenames containing spaces.
    # The || true prevents non-zero exit if /tmp is empty (extremely unlikely).
    ls -1A /tmp 2>/dev/null | sort || true
}

# ---------------------------------------------------------------------------
# pgai_tmp_cleanliness_check <pre_snapshot_file>
# Compare the current /tmp top-level contents against a pre-run snapshot file
# and report any NEW entries that are NOT under the configured pgai temp root.
#
# The check enforces the kanban's own footprint contract: everything the
# kanban writes must land under pgai_temp_dir (default
# _PGAI_TEMP_FALLBACK_ROOT).
# Anything else that appears in bare /tmp during a suite run is unexpected
# kanban residue.
#
# This check is intentionally scoped to the KANBAN's footprint only.  It does
# NOT attempt to police other tools' temp dirs (pytest, node, tmux, claude
# CLI, etc.).  The mechanism — comparing before/after snapshots — naturally
# limits scope: only entries that were absent before the suite started are
# candidates for reporting, and of those only kanban-shaped names
# (_pgai_tmp_is_kanban_residue) count as residue.
#
# Attribution rule: a new entry is blamed on the kanban suite only when its
# name is one the kanban produces.  A pgai_<name>_tmp entry shaped like
# another managed project's own temp root (_pgai_tmp_is_managed_project_temp_root,
# e.g. pgai_my-app_tmp) may have been created by a sibling project's agent running
# on the same host during the suite, so it is listed on separate NOTE lines
# marked "origin not proven kanban-authored" and does not count toward the
# non-zero return.  The configured kanban temp-root basename is never listed.
#
# Arguments:
#   $1  Path to a file containing the pre-run snapshot (one basename per line,
#       as produced by pgai_tmp_snapshot).
#
# Returns:
#   0  — clean (no new kanban residue in bare /tmp; entries of unproven
#        origin, if any, are printed to stderr as NOTE lines)
#   1  — residue found (names printed to stderr), or no snapshot file
#
# Sets the global array PGAI_TMP_RESIDUE_FOUND to the full path of each
# residue entry (empty when clean or when the snapshot file is missing), so
# a caller running the check in its own shell can report each entry as its
# own finding (gated_runner_run_instance_check).
#
# Usage:
#   pgai_tmp_cleanliness_check "$_PRE_TMP_SNAPSHOT_FILE"
# ---------------------------------------------------------------------------
pgai_tmp_cleanliness_check() {
    PGAI_TMP_RESIDUE_FOUND=()
    local snapshot_file="${1:-}"
    if [[ -z "$snapshot_file" || ! -f "$snapshot_file" ]]; then
        echo "temp.sh: pgai_tmp_cleanliness_check: snapshot file argument is required and must exist; got: ${snapshot_file:-<empty>}" >&2
        return 1
    fi

    local root
    root="$(pgai_temp_dir)"

    # Resolve the root to a canonical path so basename comparisons are reliable.
    local root_resolved
    root_resolved="$(readlink -m "$root")"

    # The basename of the kanban temp root (e.g. "pgai_kanban_tmp") is expected
    # to appear in /tmp — that is where the framework writes its own temp files.
    # We must not report it as residue.
    local root_basename
    root_basename="$(basename "$root_resolved")"

    # Capture the current /tmp snapshot and compute the diff: entries present
    # now that were absent in the pre-run snapshot.
    local current_snapshot
    current_snapshot="$(pgai_tmp_snapshot)"

    # Find new entries: lines in current_snapshot that are NOT in snapshot_file.
    # comm -23 requires sorted inputs (both are sorted: pgai_tmp_snapshot sorts
    # its output; snapshot_file was written from pgai_tmp_snapshot).
    local new_entries
    new_entries="$(comm -23 <(echo "$current_snapshot") "$snapshot_file" 2>/dev/null || true)"

    # Classify each new entry:
    #   1. Skip the configured kanban temp root basename (expected framework home).
    #   2. Kanban residue — a name the kanban produces (_pgai_tmp_is_kanban_residue:
    #      pgai_* or tmp.*, minus sibling temp-root shapes).  Counts as a failure.
    #   3. Unproven origin — a pgai_<name>_tmp sibling temp-root shape.  Listed
    #      as a NOTE, never counted as kanban residue.
    #   4. Everything else (runc, systemd, snap, ...) is silently ignored.
    local residue=()
    local unproven=()
    local entry
    while IFS= read -r entry; do
        [[ -z "$entry" ]] && continue
        # Skip the configured kanban temp root (e.g. pgai_kanban_tmp).
        [[ "$entry" == "$root_basename" ]] && continue
        if _pgai_tmp_is_kanban_residue "$entry"; then
            residue+=("$entry")
        elif _pgai_tmp_is_managed_project_temp_root "$entry"; then
            unproven+=("$entry")
        fi
    done <<< "$new_entries"

    if [[ "${#unproven[@]}" -gt 0 ]]; then
        echo "[pgai-cleanliness] NOTE: entries named like another managed project's temp root" >&2
        echo "[pgai-cleanliness] (pgai_<name>_tmp) appeared in /tmp during the suite run; a sibling" >&2
        echo "[pgai-cleanliness] project on this host may have created them, so they are not counted as kanban residue:" >&2
        for entry in "${unproven[@]}"; do
            echo "[pgai-cleanliness]   /tmp/${entry} (origin not proven kanban-authored)" >&2
        done
    fi

    if [[ "${#residue[@]}" -eq 0 ]]; then
        return 0
    fi

    # Residue found: report and return non-zero.
    echo "[pgai-cleanliness] FAIL: kanban suite left residue in bare /tmp." >&2
    echo "[pgai-cleanliness] The following entries appeared in /tmp during the suite run" >&2
    echo "[pgai-cleanliness] and are NOT under the configured kanban temp dir (${root}):" >&2
    for entry in "${residue[@]}"; do
        echo "[pgai-cleanliness]   /tmp/${entry}" >&2
        PGAI_TMP_RESIDUE_FOUND+=("/tmp/${entry}")
    done
    echo "[pgai-cleanliness] Kanban code must write temp files under pgai_temp_dir (${root})." >&2
    echo "[pgai-cleanliness] Use pgai_mktemp_d / pgai_mktemp from temp.sh instead of bare /tmp paths." >&2
    return 1
}

# ---------------------------------------------------------------------------
# _pgai_listener_scan_matches <project_subtree>
# Internal helper shared by pgai_listener_snapshot and
# pgai_listener_cleanliness_check.  Enumerates current TCP listener pids
# (ss first, lsof fallback) and prints one "<pid>\t<cmdline>" line per pid
# whose /proc cwd or cmdline matches the given scope.
#
# Scope: when project_subtree is non-empty, matches a pid whose cwd equals or
# is nested under that subtree, or whose cmdline contains the subtree as a
# path component (see the boundary rules inlined below).  When
# project_subtree is empty, falls back to a substring match against the
# framework temp root's basename (wide-scope; catches all projects sharing
# the same temp root — same behavior this file has always had for callers
# that pass no scope).
#
# This is a private helper (leading underscore; not part of temp.sh's public
# surface) factored out so pgai_listener_snapshot (pre-suite) and
# pgai_listener_cleanliness_check (post-suite) enumerate and match listeners
# identically — the two must agree on what counts as "framework-rooted" or a
# pre-existing listener could be captured under one scope definition and
# checked against another.
#
# Returns 0 when the scan ran (regardless of match count, including zero).
# Returns 2 when neither ss nor lsof is available; prints nothing in that
# case so the caller decides whether/how to warn (pgai_listener_snapshot
# stays silent — an empty snapshot is harmless; pgai_listener_cleanliness_check
# emits the operator-facing warning).
# ---------------------------------------------------------------------------
_pgai_listener_scan_matches() {
    local project_subtree="${1:-}"
    local root root_basename
    root="$(pgai_temp_dir)"
    root_basename="$(basename "$root")"

    # Enumerate listening TCP pids.  We try ss first (iproute2, always present
    # on RHEL9); fall back to lsof for environments where ss is absent.
    local raw_pids=()
    if command -v ss >/dev/null 2>&1; then
        # ss -tlnp output includes pid fields like: users:(("python3",pid=12345,fd=9))
        # Extract all numeric pid values from the users:() columns.
        while IFS= read -r pid_val; do
            [[ -n "$pid_val" ]] && raw_pids+=("$pid_val")
        done < <(ss -tlnp 2>/dev/null \
            | grep -oP 'pid=\K[0-9]+' \
            | sort -u)
    elif command -v lsof >/dev/null 2>&1; then
        # lsof -iTCP -sTCP:LISTEN outputs one line per fd; column 2 is the pid.
        while IFS= read -r pid_val; do
            [[ -n "$pid_val" ]] && raw_pids+=("$pid_val")
        done < <(lsof -iTCP -sTCP:LISTEN -n -P 2>/dev/null \
            | awk 'NR>1 {print $2}' \
            | sort -u)
    else
        return 2
    fi

    # For each listener pid, inspect /proc/<pid>/cwd and /proc/<pid>/cmdline.
    local pid cwd_target cmdline matched
    for pid in "${raw_pids[@]}"; do
        # Skip if we cannot read this pid's proc entry (foreign user / race).
        [[ -d "/proc/${pid}" ]] || continue

        # Read cwd symlink target; empty when unreadable.
        cwd_target="$(readlink "/proc/${pid}/cwd" 2>/dev/null || true)"

        # Read cmdline: NUL-delimited arguments; tr converts NULs to spaces so
        # the result is a printable single line.  We pipe through tr rather than
        # using $() on the raw binary file to avoid bash's "ignored null byte"
        # warnings (bash command substitution silently drops NULs but emits the
        # warning; tr handles the conversion cleanly before bash ever sees it).
        cmdline="$(tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null || true)"
        # Trim trailing space produced by the final NUL-to-space conversion.
        cmdline="${cmdline% }"
        # Flatten any embedded literal newlines (an argv element can legally
        # contain one, e.g. a multi-line `python3 -c "..."` payload) to a
        # single space.  This function's output is transported as one
        # "<pid>\t<cmdline>" line per match through a pipe/here-string to its
        # callers; an unflattened newline inside cmdline would otherwise be
        # mistaken for a record separator downstream and corrupt parsing.
        cmdline="${cmdline//$'\n'/ }"

        # Flag based on the resolved scope:
        #   - Project subtree set: match cwd against the subtree prefix; match
        #     cmdline requiring a directory boundary after the subtree path so that
        #     a sibling project whose name is a prefix extension of this project
        #     (e.g. pgai-agent-kanban-ui vs pgai-agent-kanban) is not falsely
        #     matched.  The cmdline check accepts the subtree followed by '/'
        #     (another path component), ' ' (next whitespace-delimited token), or
        #     at the end of the string (subtree is the final argument).
        #   - No subtree: fall back to the basename substring check (wide scope).
        matched=0
        if [[ -n "${project_subtree}" ]]; then
            if [[ "$cwd_target" == "${project_subtree}" || \
                  "$cwd_target" == "${project_subtree}/"* || \
                  "$cmdline" == *"${project_subtree}/"* || \
                  "$cmdline" == *"${project_subtree} "* || \
                  "$cmdline" == *"${project_subtree}" ]]; then
                matched=1
            fi
        else
            if [[ "$cwd_target" == *"${root_basename}"* || \
                  "$cmdline" == *"${root_basename}"* ]]; then
                matched=1
            fi
        fi

        [[ "${matched}" -eq 1 ]] && printf '%s\t%s\n' "$pid" "$cmdline"
    done
    return 0
}

# ---------------------------------------------------------------------------
# pgai_listener_snapshot [project_subtree]
# Capture the pids of framework-rooted TCP listeners that exist RIGHT NOW,
# using the identical scope resolution and matching rules that
# pgai_listener_cleanliness_check applies.  Intended to be
# called BEFORE pytest launches so the post-suite cleanliness check can tell
# a pre-existing orphan (present in this snapshot) apart from a listener
# spawned during the run (first observed only after this snapshot was taken).
#
# Output is a sorted, newline-delimited list of pids on stdout — redirect to
# a file under the framework temp root (via pgai_mktemp; never bare /tmp).
# An empty snapshot (no matching listeners, or neither ss nor lsof present)
# is valid output: it means every listener the post-suite check later finds
# is attributed to this run.
#
# Arguments:
#   $1 (optional) — project subtree, same semantics as
#                   pgai_listener_cleanliness_check's $1.  Falls back to
#                   PGAI_PROJECT_TEMP_SUBTREE when omitted, then to no scope
#                   (wide-scope match) when neither is set.
#
# Usage:
#   _snap="$(pgai_mktemp listener_presuite_snapshot)"
#   pgai_listener_snapshot "$PGAI_PROJECT_TEMP_SUBTREE" > "$_snap"
#   ... launch pytest ...
#   pgai_listener_cleanliness_check "$PGAI_PROJECT_TEMP_SUBTREE" "$_snap"
# ---------------------------------------------------------------------------
pgai_listener_snapshot() {
    local project_subtree="${1:-${PGAI_PROJECT_TEMP_SUBTREE:-}}"
    project_subtree="${project_subtree%/}"
    # Capture into a variable rather than piping _pgai_listener_scan_matches
    # directly into awk/sort: under a caller's `set -e -o pipefail` (every
    # gated runner sources this file under strict mode), a bare pipeline
    # propagates ANY non-zero exit code from its first stage -- including
    # the scanner's documented "neither ss nor lsof available" return of 2
    # -- and aborts the whole calling script right here, silently, before
    # pytest ever launches. The `&& ... || ...` form below neutralizes that:
    # the compound list always exits 0 for `set -e` purposes, regardless of
    # what the scanner returned, matching this function's own "always
    # returns 0, empty snapshot is valid output" contract.
    local scan_output=""
    scan_output="$(_pgai_listener_scan_matches "${project_subtree}" 2>/dev/null)" && true || true
    if [[ -n "${scan_output}" ]]; then
        printf '%s\n' "${scan_output}" | awk -F'\t' '{print $1}' | sort -un
    fi
    return 0
}

# ---------------------------------------------------------------------------
# pgai_listener_cleanliness_check [project_subtree] [presuite_snapshot_file]
# Scan for TCP listeners whose owning process cwd or cmdline is under the
# project's temp subtree (or the full framework temp root when no subtree is
# given) and fail non-zero if any are found THAT WERE NOT ALREADY PRESENT in
# the optional pre-suite snapshot.
#
# This gates the class of listener-leak residue — the same philosophy as
# pgai_tmp_cleanliness_check does for files.  A test that spawns a network
# server and fails (or skips teardown on an exception path) will leave a
# listener bound to a port.  This check surfaces such leaks after pytest
# exits so the runner can fail non-zero with enough context for the operator
# to correlate the leaked listener to its fixture.
#
# Pre-suite snapshot scoping (cross-run orphan tolerance):
#   A framework-rooted listener can outlive the task that spawned it — an
#   orphaned server reparented to init after its worktree was deleted, still
#   bound to a port, with a cwd string that happens to resolve under the
#   project's temp subtree.  Without a baseline, every later run's post-suite
#   check attributes that orphan to itself and fails even though its own
#   pytest suite left nothing behind.  When $2 (or a prior pgai_listener_snapshot
#   capture) is supplied, any pid appearing in that snapshot is treated as
#   pre-existing and is excluded from the flagged set — only pids first
#   observed AFTER the snapshot was taken (i.e. spawned during this run) are
#   flagged.  Omitting the snapshot preserves the pre-existing behavior of
#   flagging every matching listener currently alive.
#
# Scope narrowing:
#   When multiple projects share the same framework temp root (the
#   pgai_temp_dir answer), a sibling project's leaked listener would be
#   falsely attributed to whichever project's runner happens to check next if
#   only the temp root basename is used.  To prevent cross-project false
#   positives, callers should supply the per-project subtree path so the check
#   matches only listeners rooted in that project's own portion of the temp
#   tree.  When no subtree is supplied the check falls back to the wide-scope
#   basename match (backward-compatible behavior).
#
# Detection mechanism:
#   1. Enumerate TCP listeners via "ss -tlnp" (preferred; RHEL9 standard).
#      Falls back to "lsof -iTCP -sTCP:LISTEN" when ss is absent.
#   2. For each unique listener pid, read /proc/<pid>/cwd (symlink target)
#      and /proc/<pid>/cmdline (NUL-delimited, converted to spaces).
#   3a. When a project subtree is set (see "Arguments" below): flag the pid
#       only when cwd starts with that subtree prefix OR cmdline contains it.
#       This prevents listeners from sibling projects' subtrees from being
#       attributed to this project.
#   3b. When no project subtree is set: flag the pid if cwd or cmdline
#       contains the framework temp root basename (wide-scope fallback, same
#       as pre-narrowing behavior).
#   4. Drop any pid present in the pre-suite snapshot file, when one was given.
#   5. For every remaining flagged pid, print its pid and full cmdline to stderr.
#   6. Return non-zero when at least one flagged listener remains; return 0
#      otherwise.
#
# Scope constraint:
#   The check examines ONLY pids whose /proc entry is readable by the current
#   user.  Listeners owned by root, systemd, sshd, or other users are either
#   unreadable (skipped silently) or lack the temp-root footprint (not flagged).
#   This prevents false positives on foreign system services.
#
# Arguments:
#   $1 (optional) — absolute path to the project's temp subtree
#                   (e.g. "$(pgai_temp_dir)/projects/pgai-agent-kanban").
#                   When provided, only listeners under this prefix are flagged.
#                   Overrides PGAI_PROJECT_TEMP_SUBTREE when both are set.
#   $2 (optional) — path to a pre-suite snapshot file produced by
#                   pgai_listener_snapshot (one pid per line).  Pids listed in
#                   this file are excluded from the flagged set.  A missing or
#                   unreadable file is treated as an empty snapshot (a warning
#                   is printed; nothing is excluded) rather than a hard error,
#                   since a failed pre-suite capture should not itself hide a
#                   real leak.
#
# Environment variables:
#   PGAI_PROJECT_TEMP_SUBTREE (optional) — same as $1; used when the positional
#                   argument is not supplied.  Set by gated runners to scope the
#                   check to the project being tested.
#
# Returns:
#   0  — no project-scoped listeners found beyond the pre-suite snapshot (or
#        no listeners found under the framework temp root when running in
#        wide-scope fallback mode)
#   1  — at least one scoped listener not present in the pre-suite snapshot
#        found (details printed to stderr)
#
# Sets the global array PGAI_LISTENER_LEAKS_FOUND to one "<pid><TAB><cmdline>"
# element per flagged listener (empty when none), so a caller running the
# check in its own shell can report each listener as its own finding
# (gated_runner_run_instance_check).
#
# Usage:
#   pgai_listener_cleanliness_check
#   pgai_listener_cleanliness_check "$(pgai_temp_dir)/projects/my-project"
#   pgai_listener_cleanliness_check "$(pgai_temp_dir)/projects/my-project" "$_snap"
#   PGAI_PROJECT_TEMP_SUBTREE="$(pgai_temp_dir)/projects/my-project" \
#       pgai_listener_cleanliness_check
# ---------------------------------------------------------------------------
pgai_listener_cleanliness_check() {
    PGAI_LISTENER_LEAKS_FOUND=()
    local root
    root="$(pgai_temp_dir)"

    # Resolve the project subtree scope.  Precedence: positional arg > env var > none.
    local project_subtree=""
    if [[ -n "${1:-}" ]]; then
        project_subtree="${1%/}"   # strip trailing slash for consistent prefix matching
    elif [[ -n "${PGAI_PROJECT_TEMP_SUBTREE:-}" ]]; then
        project_subtree="${PGAI_PROJECT_TEMP_SUBTREE%/}"
    fi

    # Load the pre-suite snapshot's pids (if a snapshot file was supplied) so
    # they can be excluded below — see "Pre-suite snapshot scoping" above.
    local presuite_snapshot_file="${2:-}"
    local -A presuite_pids=()
    if [[ -n "${presuite_snapshot_file}" ]]; then
        if [[ -f "${presuite_snapshot_file}" ]]; then
            local _pp
            while IFS= read -r _pp; do
                [[ -n "$_pp" ]] && presuite_pids["$_pp"]=1
            done < "${presuite_snapshot_file}"
        else
            echo "[pgai-listener] WARNING: pre-suite snapshot file not found (${presuite_snapshot_file}); treating as empty (no pids excluded)." >&2
        fi
    fi

    # `cmd && status=0 || status=$?` rather than a bare `var=$(cmd); status=$?`:
    # under a caller's `set -e` (every gated runner sources this file under
    # strict mode), a plain failing assignment aborts the calling script on
    # THIS line, before the status==2 handling below -- built to catch this
    # exact case -- ever runs. See the matching fix and comment in
    # pgai_listener_snapshot() above for the sibling defect this mirrors.
    local scan_output scan_status
    scan_output="$(_pgai_listener_scan_matches "${project_subtree}")" && scan_status=0 || scan_status=$?
    if [[ ${scan_status} -eq 2 ]]; then
        # Neither ss nor lsof is available — skip the check rather than block the run.
        echo "[pgai-listener] WARNING: neither ss nor lsof found; skipping listener cleanliness check." >&2
        return 0
    fi

    local flagged_pids=() flagged_cmdlines=()
    local pid cmdline
    while IFS=$'\t' read -r pid cmdline; do
        [[ -z "${pid}" ]] && continue
        # Skip pids already present in the pre-suite snapshot: pre-existing
        # orphans from earlier tasks/runs are not this run's responsibility.
        [[ -n "${presuite_pids[${pid}]:-}" ]] && continue
        flagged_pids+=("$pid")
        flagged_cmdlines+=("$cmdline")
    done <<< "${scan_output}"

    if [[ "${#flagged_pids[@]}" -eq 0 ]]; then
        return 0
    fi

    # Flagged listeners found: report and return non-zero.
    local scope_label
    if [[ -n "${project_subtree}" ]]; then
        scope_label="${project_subtree}"
    else
        scope_label="${root}"
    fi
    echo "[pgai-listener] FAIL: framework-rooted TCP listeners survived the test suite." >&2
    echo "[pgai-listener] The following listeners have cwd or cmdline under the scoped temp root (${scope_label}):" >&2
    local i
    for i in "${!flagged_pids[@]}"; do
        echo "[pgai-listener]   pid=${flagged_pids[$i]}  cmdline=${flagged_cmdlines[$i]}" >&2
        PGAI_LISTENER_LEAKS_FOUND+=("${flagged_pids[$i]}"$'\t'"${flagged_cmdlines[$i]}")
    done
    echo "[pgai-listener] Tests must stop any server they start; use a teardown-guaranteed fixture." >&2
    return 1
}

# ---------------------------------------------------------------------------
# _wake_tmp_litter_record_key <out_var> <basename>
# The key the litter snapshot records <basename> under, assigned to
# <out_var> through printf -v: `r:<basename>` for a name without a line
# feed, `e:<escaped>` for one holding a line feed, where <escaped> is the
# name with each backslash written `\\` and each line feed `\n`. The two
# prefixes keep the forms apart, so a raw name spelled like an escaped one
# never collides with it. Snapshot writer and reader both key through here,
# as does the OVERWATCH bare-/tmp litter check
# (overwatch-checks/check-bare-tmp-litter.sh), which sources this file.
# ---------------------------------------------------------------------------
_wake_tmp_litter_record_key() {
    local _name="$2"
    if [[ "$_name" == *$'\n'* ]]; then
        _name="${_name//\\/\\\\}"
        printf -v "$1" 'e:%s' "${_name//$'\n'/\\n}"
    else
        printf -v "$1" 'r:%s' "$_name"
    fi
}

# ---------------------------------------------------------------------------
# _wake_tmp_litter_snapshot_record_key <out_var> <record_line>
# The record key (_wake_tmp_litter_record_key) of the entry one snapshot
# record line names, assigned to <out_var> through printf -v. A line
# `<mtime>\t<basename>` gives `r:<basename>`, a line
# `esc=<mtime>\t<escaped>` gives `e:<escaped>`. The name is everything after
# the first tab, split by parameter expansion rather than read's field
# splitting, which would trim tabs at the name's ends. Returns 1, leaving
# <out_var> untouched, for a line that names no entry: one without a tab
# (the epoch= header) or with nothing after its first tab. Every reader of
# the wake_tmp_litter_take_snapshot format keys its records through here.
# ---------------------------------------------------------------------------
_wake_tmp_litter_snapshot_record_key() {
    local _wtlsrk_line="$2" _wtlsrk_mt
    [[ "$_wtlsrk_line" == *$'\t'* ]] || return 1
    _wtlsrk_mt="${_wtlsrk_line%%$'\t'*}"
    _wtlsrk_line="${_wtlsrk_line#*$'\t'}"
    [[ -n "$_wtlsrk_line" ]] || return 1
    if [[ "$_wtlsrk_mt" == esc=* ]]; then
        printf -v "$1" 'e:%s' "$_wtlsrk_line"
    else
        printf -v "$1" 'r:%s' "$_wtlsrk_line"
    fi
}

# ---------------------------------------------------------------------------
# wake_tmp_litter_take_snapshot <snapshot_file> [session_epoch]
# Capture every current top-level entry under /tmp, dot-named entries
# included (names + mtimes), to a state file so the post-session check can
# diff against them.
#
# Called pre-dispatch, before the provider CLI runs. The state file lives
# under the task's own temp subtree — never under bare /tmp.
#
# Arguments:
#   $1  Absolute path for the snapshot file (write, create parent dirs).
#   $2  Optional: session start epoch (seconds since Unix epoch).  Defaults
#       to "$(date +%s)".  Stored as a header line so the post-check can
#       apply the age filter.
#
# Output format (written to the snapshot file), one LF-terminated line each:
#   Line 1: epoch=<N>          — session start epoch
#   Lines 2+: one record per /tmp top-level entry, sorted with sort -k2:
#     <mtime_epoch>\t<basename>      — a basename without a line feed,
#                                       written byte for byte
#     esc=<mtime_epoch>\t<escaped>   — a basename holding a line feed, with
#                                       each backslash written `\\` and each
#                                       line feed `\n`
#   Everything after the first tab of a record is the name, so a name may
#   hold tabs, CRs or leading and trailing whitespace; no record spans two
#   lines, whatever the name holds.
#
# Returns 0 on success; non-zero (and writes an error to stderr) on failure.
# The wake bracket calls this inside a fire-and-forget guard: failure here
# must not block the task.
# ---------------------------------------------------------------------------
wake_tmp_litter_take_snapshot() {
    local snapshot_file="${1:-}"
    local session_epoch="${2:-$(date +%s)}"

    if [[ -z "$snapshot_file" ]]; then
        echo "temp.sh: wake_tmp_litter_take_snapshot: snapshot_file argument required" >&2
        return 1
    fi

    # Create parent directory; refuse to write to bare /tmp.
    local snap_dir
    snap_dir="$(dirname "$snapshot_file")"
    if [[ -z "$snap_dir" || "$snap_dir" == "/tmp" ]]; then
        echo "temp.sh: wake_tmp_litter_take_snapshot: refusing to write snapshot to /tmp directly — use a subdirectory" >&2
        return 1
    fi
    mkdir -p "$snap_dir" || {
        echo "temp.sh: wake_tmp_litter_take_snapshot: cannot create snapshot directory ${snap_dir}" >&2
        return 1
    }

    # Write header and mtime+name pairs for all current /tmp top-level entries.
    {
        echo "epoch=${session_epoch}"
        # The glob runs in its own subshell with dotglob set, so dot-named
        # entries are enumerated without changing the caller's shell options
        # (`.` and `..` never match). The basename is cut from the path by
        # parameter expansion, which keeps a trailing line feed that
        # $(basename ...) would strip. An unreadable /tmp yields no records.
        (
            shopt -s dotglob
            for _f in /tmp/*; do
                [[ -e "$_f" || -L "$_f" ]] || continue
                local _bn _mt _key
                _bn="${_f#/tmp/}"
                _mt="$(stat -c '%Y' "$_f" 2>/dev/null || echo 0)"
                _wake_tmp_litter_record_key _key "$_bn"
                if [[ "$_key" == e:* ]]; then
                    printf 'esc=%s\t%s\n' "$_mt" "${_key#e:}"
                else
                    printf '%s\t%s\n' "$_mt" "$_bn"
                fi
            done
        ) | sort -k2
    } > "$snapshot_file" || {
        echo "temp.sh: wake_tmp_litter_take_snapshot: failed to write ${snapshot_file}" >&2
        return 1
    }
    return 0
}

# ---------------------------------------------------------------------------
# wake_tmp_litter_check_and_report \
#     <snapshot_file> <task_status_path> <task_id> \
#     <log_func_name> <project_name> <kanban_root>
#
# Post-session litter check: diff every /tmp top-level entry, dot-named
# entries included, against the pre-dispatch snapshot and report new entries
# that are not on the allowlist or under the framework temp root. The
# snapshot is read in the record format wake_tmp_litter_take_snapshot
# documents: `<mtime>\t<basename>` lines name an entry byte for byte,
# `esc=<mtime>\t<escaped>` lines an entry whose basename holds a line feed,
# so a pre-existing entry is recognised whatever its name holds.
#
# Never deletes anything itself — an arbitrary bare-/tmp entry could be
# something another concurrent process still needs, so unilateral removal
# from a fire-and-forget teardown step is its own hazard. Instead, the
# status.md section and the log line both carry a runnable `rm -f` remedy
# naming the exact entries found, so the violation does not simply persist
# narrated-and-ignored: the operator or the next session has a
# copy-pasteable command rather than having to reconstruct one from the
# file list. The remedy shell-quotes each entry with printf %q, so it is
# one physical line that removes exactly the reported entries whatever
# their names hold (a space, a tab, a newline). Fire-and-forget: any
# internal error is logged and the function returns 0 so the wake tail is
# unaffected.
#
# Arguments:
#   $1  snapshot_file        — path written by wake_tmp_litter_take_snapshot
#   $2  task_status_path     — absolute path to the task's status.md
#   $3  task_id              — task identifier string
#   $4  log_func_name        — name of the log() function in the calling scope
#                              (called as: "$log_func_name" "message")
#   $5  project_name         — project name (for overwatch actions.log path)
#   $6  kanban_root          — kanban root directory (for overwatch actions.log)
#
# Side effects when litter is found:
#   - Appends a `## Temp Litter` section to status.md: one `created ...`
#     line per entry and a `remedy:` line carrying the runnable `rm -f`
#     command. Each name shown on a `created ...` line is flattened by
#     overwatch_flatten_field (overwatch_protocol.sh) -- every whitespace
#     run in it collapses to one space and the ends are trimmed -- so no
#     name can split its line or start one with `## `; the remedy names
#     each entry's real path
#   - Calls log_func_name with a one-line summary, the task ID and names
#     flattened the same way, that also carries the remedy command
#   - Appends one info entry to <kanban_root>/projects/<project_name>/overwatch/actions.log,
#     built by overwatch_action_record (overwatch_protocol.sh): one line of
#     six tab-separated fields, the entry names (in the reason) flattened
#     the same way and the task ID stored by that builder's target rule
#     (kept as given unless it holds a tab, CR or LF)
#
# Allowlist (entries created during the session are NOT flagged):
#   systemd-*   — systemd runtime artifacts
#   tmux-*      — tmux socket/session directories
#   pytest-of-* — pytest temporary directories
#   <framework_temp_root> and descendants — kanban's own temp space
#   Entries whose mtime <= session_start_epoch (pre-existed; not flagged)
#
# Returns 0 always (fire-and-forget).
# ---------------------------------------------------------------------------
wake_tmp_litter_check_and_report() {
    # Wrap everything in a subshell so any unhandled error returns 0 to caller.
    (
    set +e

    local snapshot_file="${1:-}"
    local task_status_path="${2:-}"
    local task_id="${3:-}"
    local log_func="${4:-}"
    local project_name="${5:-}"
    local kanban_root="${6:-}"

    # Validate required arguments; bail silently when missing.
    if [[ -z "$snapshot_file" || -z "$task_status_path" || -z "$task_id" ]]; then
        echo "temp.sh: wake_tmp_litter_check_and_report: missing required arguments" >&2
        exit 0
    fi

    # Snapshot must be readable; if not (e.g. pre-snapshot failed), log and exit.
    if [[ ! -f "$snapshot_file" ]]; then
        if [[ -n "$log_func" ]] && command -v "$log_func" >/dev/null 2>&1; then
            "$log_func" "litter check: snapshot file not found (${snapshot_file}); skipping check for ${task_id}"
        else
            echo "temp.sh: wake_tmp_litter_check_and_report: snapshot file not found: ${snapshot_file}" >&2
        fi
        exit 0
    fi

    # Read session epoch from snapshot header.
    local session_epoch=0
    local header_line
    header_line="$(head -1 "$snapshot_file" 2>/dev/null || echo "")"
    if [[ "$header_line" == epoch=* ]]; then
        session_epoch="${header_line#epoch=}"
    fi

    # Resolve the framework temp root so we can exclude it and its descendants.
    local fw_root
    fw_root="$(pgai_temp_dir)"
    local fw_root_basename
    fw_root_basename="$(basename "$fw_root")"

    # Build the set of record keys (_wake_tmp_litter_record_key) for the
    # entries that existed before the session. Each snapshot line after the
    # header is `<mtime>\t<basename>` or `esc=<mtime>\t<escaped>`, keyed by
    # _wake_tmp_litter_snapshot_record_key.
    declare -A _pre_keys
    local _rec _rec_key
    while IFS= read -r _rec; do
        _wake_tmp_litter_snapshot_record_key _rec_key "$_rec" || continue
        _pre_keys["$_rec_key"]=1
    done < <(tail -n +2 "$snapshot_file" 2>/dev/null)

    # Scan current /tmp top-level, dot-named entries included (this function
    # body is a subshell, so dotglob does not reach the caller), and identify
    # litter. The basename is cut by parameter expansion, as the snapshot
    # cuts it, so a trailing line feed survives into the report and remedy.
    shopt -s dotglob
    local litter=()
    for _f in /tmp/*; do
        [[ -e "$_f" || -L "$_f" ]] || continue
        local _bn _mt _key
        _bn="${_f#/tmp/}"
        _mt="$(stat -c '%Y' "$_f" 2>/dev/null || echo 0)"

        # Skip if it was present before the session.
        _wake_tmp_litter_record_key _key "$_bn"
        [[ -n "${_pre_keys[$_key]+_}" ]] && continue

        # Skip the framework temp root.
        [[ "$_bn" == "$fw_root_basename" ]] && continue

        # Skip entries whose mtime predates the session (clock skew guard).
        if [[ "$session_epoch" -gt 0 && "$_mt" -le "$session_epoch" ]]; then
            continue
        fi

        # Allowlist patterns: systemd-*, tmux-*, pytest-of-*
        case "$_bn" in
            systemd-*|tmux-*|pytest-of-*)
                continue
                ;;
        esac

        litter+=("/tmp/${_bn}")
    done

    # Nothing to report — clean session.
    if [[ "${#litter[@]}" -eq 0 ]]; then
        exit 0
    fi

    # Load overwatch_protocol.sh for its one-line flattening rule
    # (overwatch_flatten_field) and its actions.log record builder
    # (overwatch_action_record). It is sourced here, inside this function's
    # subshell, only when either is not already loaded -- so sourcing temp.sh
    # stays side-effect free and adds no sourcing cycle (project_paths.sh
    # sources temp.sh).
    if ! declare -F overwatch_flatten_field >/dev/null 2>&1 \
        || ! declare -F overwatch_action_record >/dev/null 2>&1; then
        # shellcheck source=overwatch_protocol.sh
        source "${_PGAI_TEMP_SH_DIR}/overwatch_protocol.sh" 2>/dev/null || true
    fi

    # Build the runnable removal remedy up front so both the status.md
    # section and the log summary carry the identical command. The check
    # stays report-only -- it never deletes anything itself (a fire-and-forget
    # teardown step touching arbitrary bare-/tmp entries by itself would be
    # its own hazard) -- but a violation that is only narrated and never
    # acted on just persists, which is the gap this remedy closes: the
    # operator (or the next session) has a copy-pasteable command instead of
    # having to reconstruct one from the file list. Each entry is one
    # printf %q word: a plain name prints as itself, a space is
    # backslash-escaped, and a tab, CR or LF is written in $'...' form, so
    # the command stays one physical line and bash runs it as rm -f with
    # exactly the reported paths. Every entry starts with /tmp/, so none
    # can be read as an option and no `--` is needed.
    local _remedy
    printf -v _remedy ' %q' "${litter[@]}"
    _remedy="rm -f${_remedy}"

    # Names and the task ID as shown on status.md and in the log line: one
    # line each, through the shared flattening rule. Should
    # overwatch_protocol.sh not load, each is shown in its printf %q form
    # instead, which is one line as well, so a name can never split a line
    # or plant a `## ` heading in status.md.
    local _shown _shown_id _lf
    local -a _shown_names=()
    if declare -F overwatch_flatten_field >/dev/null 2>&1; then
        overwatch_flatten_field _shown_id "$task_id"
        for _lf in "${litter[@]}"; do
            overwatch_flatten_field _shown "$_lf"
            _shown_names+=("$_shown")
        done
    else
        printf -v _shown_id '%q' "$task_id"
        for _lf in "${litter[@]}"; do
            printf -v _shown '%q' "$_lf"
            _shown_names+=("$_shown")
        done
    fi

    # --- Report to status.md ---
    if [[ -f "$task_status_path" ]]; then
        {
            printf '\n## Temp Litter\n'
            for _lf in "${_shown_names[@]}"; do
                printf 'created %s — SOP Temporary File Convention\n' "$_lf"
            done
            printf 'remedy: %s\n' "$_remedy"
        } >> "$task_status_path" 2>/dev/null || true
    fi

    # --- Log one summary line ---
    local _count="${#litter[@]}"
    local _summary="litter check: ${_shown_id} left ${_count} bare /tmp entry(ies): ${_shown_names[*]}"
    _summary+=" — remedy: ${_remedy}"
    if [[ -n "$log_func" ]] && command -v "$log_func" >/dev/null 2>&1; then
        "$log_func" "$_summary"
    else
        echo "temp.sh: ${_summary}" >&2
    fi

    # --- Surface to OVERWATCH actions.log ---
    # The record is built by overwatch_action_record (overwatch_protocol.sh),
    # the one builder every bash actions.log writer uses: one LF-terminated
    # line of six tab-separated fields, whatever the task ID or the /tmp entry
    # names hold. Without the builder the record is skipped with a stderr
    # note; the check stays fire-and-forget.
    if [[ -n "$project_name" && -n "$kanban_root" ]]; then
        if declare -F overwatch_action_record >/dev/null 2>&1; then
            local _ow_log_dir="${kanban_root}/projects/${project_name}/overwatch"
            local _ow_log="${_ow_log_dir}/actions.log"
            mkdir -p "$_ow_log_dir" 2>/dev/null || true
            local _ts
            _ts="$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo "unknown")"
            overwatch_action_record "$_ts" "check-bare-tmp-litter" "$task_id" "litter-reported" "none" \
                "${_count} bare /tmp entry(ies) created during session: ${litter[*]}" \
                >> "$_ow_log" 2>/dev/null || true
        else
            echo "temp.sh: wake_tmp_litter_check_and_report: overwatch_action_record unavailable" \
                "(${_PGAI_TEMP_SH_DIR}/overwatch_protocol.sh not loadable); actions.log record skipped" >&2
        fi
    fi

    exit 0
    )
    return 0
}
