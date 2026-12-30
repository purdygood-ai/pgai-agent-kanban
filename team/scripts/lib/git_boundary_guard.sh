#!/usr/bin/env bash
# team/scripts/lib/git_boundary_guard.sh
#
# Guard decision and evidence-recording functions behind the "CM is the
# ONLY toucher of any remote" boundary (team/SOP-core.md, "Git
# Repositories: Roles and Boundaries"). This file holds no entry point of
# its own -- team/scripts/wake/git-guard/git is the executable shim that
# sources this file, resolves the real git binary, and calls
# git_boundary_guard_enforce before handing the command off.
#
# What it is: a guard against MISTAKES -- an agent reaching for a remote
# verb out of habit, by alias, or through a command that contacts a
# remote internally -- not a security boundary. A process that calls the
# real git binary by path, or edits PATH, is not seen at all; a CM dispatch
# and an operator's own shell never have the shim on PATH.
#
# Remote verbs (the commands refused through the shim):
#   fetch, pull, push, ls-remote, send-pack, fetch-pack,
#   remote update, remote prune, submodule update,
#   remote show (without -n), remote add -f / --fetch,
#   remote set-head --auto / -a, archive --remote,
#   submodule foreach carrying a remote verb ("git pull", "git push", ...).
# "remote" and "submodule" are checked by their action word, so a local
# "git remote -v", "git remote show" (naming no remote), "git remote show
# -n <name>", "git remote add <name> <url>" (without -f), "git submodule status" or "git submodule foreach"
# carrying a local command passes; "archive" only with --remote. The
# multi-word verbs matter because the git they hand off to contacts the
# remote internally, and an inner git call -- a fetch, or each command
# "submodule foreach" runs -- reaches this shim with PGAI_GIT_GUARD_DEPTH
# already set, so it is never checked on its own. The command
# "submodule foreach" carries is read like a shell alias's (below): each
# "git" word in it is checked for a remote verb.
#
# Aliases are resolved before the verb is read: "-c alias.<name>=<value>"
# from the command line (the last one wins, as in git), else -- for a
# name that is not one of the git commands listed in
# _git_boundary_guard_is_git_command, which git never lets an alias
# shadow -- the alias the repository's own configuration defines, read
# with the real git binary. An alias may expand to another alias (followed
# up to ten times). A shell alias ("!...") is not run here: each "git"
# word in its command line is checked for a remote verb instead, since its
# inner git calls also arrive with PGAI_GIT_GUARD_DEPTH set.
#
# Public API
# ----------
#   git_boundary_guard_enforce [args...]
#       The one function a caller needs. [args...] is the full argument
#       vector the invoking process received after "git", exactly as
#       passed -- global options and all. git accepts a run of global
#       options before the subcommand (-C <path>, -c <name>=<value>,
#       --git-dir=<path>, --work-tree=<path>, --namespace=<ns>,
#       --super-prefix=<path>, --config-env <name>=<envvar>,
#       --attr-source <tree-ish>, --no-pager, --exec-path[=<path>], ...), so
#       this function walks leading option-shaped tokens to find the
#       actual subcommand (fetch, pull, push, status, ...) rather than
#       assuming it is always [args...]'s first token. Options that take
#       a separate value token (-C, -c, --exec-path when given as two
#       words, --git-dir, --work-tree, --namespace, --super-prefix,
#       --config-env, --attr-source)
#       consume two tokens each unless their value is attached with "="
#       (--git-dir=<path> consumes one); every other leading option-shaped
#       token, recognized boolean or not, consumes exactly one -- an
#       unrecognized leading option is never assumed to swallow a value,
#       which biases the scan toward finding and checking the real verb
#       rather than skipping past it unseen. The first non-option-shaped
#       token found is the subcommand; after alias expansion (above) it
#       and, for "remote" and "submodule", its action word name the verb
#       this function enforces on. "fetch/pull/push" below stands for
#       every remote verb listed above.
#
#       - Any other verb (including "no subcommand found" when the scan
#         runs out of tokens) returns 0 immediately (nothing to enforce)
#         and records nothing.
#       - fetch/pull/push whose destination resolves to a filesystem path
#         under a fixture-local root -- $PGAI_AGENT_KANBAN_TEMP_DIR
#         (defaulted by team/scripts/lib/temp.sh's pgai_temp_dir --
#         SOP-core.md's "Temporary File Convention" -- the single home for
#         that default), the framework's own configured temp root whatever
#         that override says, or $PGAI_GIT_BOUNDARY_GUARD_FIXTURE_ROOT
#         (see _git_boundary_guard_path_under_temp_root; "that root" below
#         means any of the three) -- returns 0 and records nothing, for
#         every role and for no role at all. This is the DESTINATION half
#         of the decision, read before the role: a test that creates its own bare
#         repository under its own tmp_path and pushes into it is not the
#         hazard this boundary exists to stop -- see
#         _git_boundary_guard_is_fixture_local's own header for exactly
#         how the destination is resolved and what disqualifies it (a URL
#         scheme, scp-like host syntax, or a path outside that root all
#         disqualify, falling through to the refusal below). A destination
#         this check cannot resolve is conservatively NOT exempted -- the
#         refusal below is always the safe default -- EXCEPT the two
#         shapes that prove nothing can be reached at all (the named
#         remote was never configured, or the -C directory has already
#         been torn down) WHEN the repository path itself also
#         canonicalises under that root: the real git
#         invocation this shim hands off to would fail identically before
#         touching any network, so those are a non-crossing rather than
#         an unresolved destination -- see
#         _git_boundary_guard_is_unreachable_destination's and
#         _git_boundary_guard_path_under_temp_root's own headers for the
#         reasoning and why the repository path, never the destination
#         token itself, is what this exemption is bound to. The same
#         shapes against a repository OUTSIDE that root are NOT exempted
#         -- a value-taking fetch/pull/push option this file's
#         destination scan does not yet recognize can put an arbitrary
#         non-remote token in the destination position, and a failed
#         probe against that token alone never proves the invocation
#         itself is fixture-local. A probe that fails for any OTHER
#         reason (no real git binary available to probe with, permission
#         denied, not a git repository, ...) stays the original
#         conservative default regardless of where the repository lives.
#       - fetch/pull/push past the destination check above is refused
#         whatever PGAI_AGENT_ROLE says: a non-CM role, the role "cm" in
#         any letter case, and an unset or empty role alike. The wake
#         (team/scripts/lib/wake_guard_wiring.sh) puts the shim on PATH
#         only for a dispatch whose role is not cm, so a "cm" that reaches
#         it was set inside another role's session, and a missing role is a
#         command line that dropped it (env -i, for one). The refusal
#         appends one evidence record -- role lowercased, or "unknown" when
#         unset or empty -- to PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE; with
#         that variable unset or empty nothing is written anywhere and one
#         stderr line says no record was written. It then emits the
#         dual-channel refusal on stderr and terminates the calling process
#         with exit 1. It never returns in this case, by design: the caller
#         is a one-shot shim process invoked once per git command, not the
#         agent's own session, so exiting here refuses the one command
#         without touching anything else the agent is doing.
#
# Configuration (read from the environment; none has a config-file
# form because each is set per-invocation by the wake layer or the test
# conftest, not tuned by an operator):
#   PGAI_AGENT_ROLE                        The invoking role (e.g.
#                                           "coder"), lowercased into the
#                                           record and the message; "unknown"
#                                           when unset or empty. It never
#                                           lets a remote verb through.
#   PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE  Absolute path to the evidence
#                                           file this guard may append to.
#                                           When unset, a refusal writes no
#                                           record and says so on stderr;
#                                           it is refused all the same.
#   PGAI_TASK_ID                           Already exported by the wake
#                                           driver (team/scripts/lib/
#                                           wake_driver_invoke.sh) for the
#                                           task in progress; recorded
#                                           verbatim, or "unknown" when
#                                           absent.
#   PGAI_AGENT_KANBAN_TEMP_DIR              The framework's own throwaway
#                                           root (SOP-core.md's "Temporary
#                                           File Convention"; default owned
#                                           by team/scripts/lib/temp.sh's
#                                           pgai_temp_dir, the single home
#                                           for that value -- this file
#                                           never restates it). A
#                                           fetch/pull/push destination
#                                           that resolves inside this root,
#                                           or inside the framework's own
#                                           configured temp root whatever
#                                           this override says, is exempt
#                                           from the refusal below -- see
#                                           _git_boundary_guard_path_under_temp_root.
#   PGAI_GIT_BOUNDARY_GUARD_FIXTURE_ROOT   One more fixture-local root,
#                                           compared the same way. The
#                                           test conftest (team/tests/
#                                           conftest.py) sets it per test
#                                           to its session scratch root,
#                                           which the per-test temp root
#                                           does not contain. The wake
#                                           never sets it; unset or blank
#                                           adds no root.
#
# Resolving a bare remote NAME (e.g. "origin") to its configured URL, to
# decide whether that URL is fixture-local, needs a real git binary this
# guard can call without recursing back through the shim that put it on
# PATH. It uses, in order: $_gbg_real_git (a global the calling shim
# already resolved for its own final hand-off -- see team/scripts/wake/
# git-guard/git's own header for how and why), then $GIT_GUARD_REAL_GIT
# (an operator override, or the wake layer's own per-dispatch pin -- see
# team/scripts/lib/wake_guard_wiring.sh). Neither set means the probe is
# skipped and the destination is conservatively NOT exempted.
#
# Evidence format
# ---------------
# One self-contained JSON object per line (JSON Lines, matching the
# on-disk convention team/pgai_agent_kanban/metrics/blocked_ledger.py
# documents) so a crash mid-write can only ever corrupt the file's last
# line:
#   {"timestamp":"2026-09-20T00:12:03Z","role":"coder","task":"CODER-...","argv":["git","fetch","--all"]}
# Recording is best-effort: a missing parent directory is created, and any
# other failure (unwritable path, out of space, ...) is swallowed silently
# -- the refusal this file exists to enforce must never depend on the
# evidence sink being writable.
#
# Sourcing
# --------
#   SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
#   # shellcheck source=lib/git_boundary_guard.sh
#   source "${SCRIPT_DIR}/../lib/git_boundary_guard.sh"

_GIT_BOUNDARY_GUARD_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)"
# shellcheck source=error_contract.sh
source "${_GIT_BOUNDARY_GUARD_LIB_DIR}/error_contract.sh"

# ---------------------------------------------------------------------------
# _git_boundary_guard_json_escape <string>
# Internal: escapes backslash, double-quote, newline and tab for embedding
# <string> inside a JSON string literal. Not a general JSON encoder -- the
# evidence line's only string payloads are a role name, a task id, and
# argv entries, none of which need more than this.
# ---------------------------------------------------------------------------
_git_boundary_guard_json_escape() {
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//$'\n'/\\n}"
    s="${s//$'\t'/\\t}"
    printf '%s' "$s"
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_record <evidence_file> <role> <argv...>
# Internal: appends one JSON-Lines evidence record to <evidence_file>.
# Best-effort -- creates the parent directory if missing, and swallows any
# failure (unwritable path, missing evidence_file value, ...) rather than
# letting a recording problem affect the caller's own refusal
# decision. Never called with an empty <evidence_file>; callers check that
# before recording.
# ---------------------------------------------------------------------------
_git_boundary_guard_record() {
    local evidence_file="$1"
    local role="$2"
    shift 2

    local ts
    ts="$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)"
    local task_id="${PGAI_TASK_ID:-unknown}"

    local argv_json="[" arg first=1
    for arg in "$@"; do
        if [[ $first -eq 1 ]]; then
            first=0
        else
            argv_json+=","
        fi
        argv_json+="\"$(_git_boundary_guard_json_escape "$arg")\""
    done
    argv_json+="]"

    local line
    line="{\"timestamp\":\"${ts}\",\"role\":\"$(_git_boundary_guard_json_escape "$role")\",\"task\":\"$(_git_boundary_guard_json_escape "$task_id")\",\"argv\":${argv_json}}"

    {
        mkdir -p "$(dirname "$evidence_file")"
        printf '%s\n' "$line" >> "$evidence_file"
    } 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_find_repo_path <args...>
# Internal: walks the SAME leading option-shaped tokens
# _git_boundary_guard_subcommand_index does, remembering the value of the
# LAST "-C <path>" seen before the subcommand (git's own -C is cumulative
# and repeatable; taking the last one is the closest single value to "the
# directory git will actually operate in" without re-implementing git's
# full chaining). Prints the empty string when no -C was given -- the
# caller then resolves relative to its own cwd, matching plain git.
# --git-dir/--work-tree are deliberately NOT tracked here: a caller using
# either without -C is rare enough in this tree (grep confirms every
# fetch/pull/push call site the destination check exists for uses -C) that
# treating it as "no -C given" and falling through to the conservative
# not-fixture-local default is an acceptable, documented simplification
# rather than added parsing risk for paths this guard has no test in view
# to exercise.
# ---------------------------------------------------------------------------
_git_boundary_guard_find_repo_path() {
    local tok repo_path=""
    while [[ $# -gt 0 ]]; do
        tok="$1"
        case "$tok" in
            -C)
                shift
                repo_path="${1:-}"
                shift
                ;;
            -*)
                if _git_boundary_guard_global_takes_value "$tok"; then
                    shift 2 2>/dev/null || shift
                else
                    shift
                fi
                ;;
            *)
                break
                ;;
        esac
    done
    printf '%s' "$repo_path"
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_find_destination <args...>
# Internal: given the alias-expanded [args...] git_boundary_guard_enforce
# reads, returns the token git will resolve the fetch/pull/push remote
# from -- the first non-option-shaped argument found AFTER the subcommand
# itself (after "remote"'s action word, for "remote update"/"remote
# prune"). The caller never asks this for "submodule update", whose
# remotes are the submodules' own URLs and are never exempted.
# Prints nothing when no such token is present (a bare "git push" relying
# on the current branch's configured upstream) -- the caller treats an
# empty destination as conservatively NOT fixture-local, since resolving
# "the configured upstream" needs a further probe this guard does not
# make.
#
# A fetch/pull/push option that consumes a SEPARATE value token of its own
# -- --depth, --deepen, -o/--server-option/--push-option, -j/--jobs,
# --upload-pack, --receive-pack, --shallow-since, --shallow-exclude,
# --negotiation-tip, --filter, --refmap, --repo, --exec, and the merge
# options pull inherits (-s/--strategy, -X/--strategy-option,
# -m/--message) -- is recognized here (in both its attached
# "--name=value" form, already self-contained, and its two-word form)
# and skipped along with its value, so neither token is ever read as the
# destination. Before this list existed, "git fetch --depth 5 origin"
# read "5" as the destination: a value-consuming option's own value is
# essentially never itself a configured remote name, so the
# fixture-local probe below reliably failed with "No such remote" -- a
# shape _git_boundary_guard_is_unreachable_destination treats as proof
# nothing can be reached at all -- and used to exempt the WHOLE
# invocation on that basis, including the real "origin" sitting later in
# the same argv this scan never looked at. That was a false destination
# widening the EXEMPTION, not merely inspection, exactly the failure this
# guard's own widen-inspection-never-widen-refusal design forbids.
# Skipping the known value-consuming options keeps the scan on the actual
# remote token, AND (see _git_boundary_guard_is_fixture_local's own
# header, point 4) the failed-probe exemption itself is now bound to
# repo_path resolving under the throwaway root, so even an option this
# list does not yet name can no longer widen the exemption on its own --
# it can only make this scan report the wrong (non-remote) token as the
# destination, which the destination-vs-throwaway-root check below still
# catches whenever the repository itself is a real one.
#
# The list above is defence in depth, not the fix -- extending it can
# never be complete on its own, since the set of value-taking options is
# git's, it grows, and pull inherits every merge option too. Any OTHER
# fetch/pull/push option that consumes a separate value and is not on it
# is still a residual instance of the same class, closed at its root by
# the repo_path bound described above rather than by enumeration.
# ---------------------------------------------------------------------------
_git_boundary_guard_find_destination() {
    local tok seen_subcommand=0
    while [[ $# -gt 0 ]]; do
        tok="$1"
        if [[ $seen_subcommand -eq 0 ]]; then
            case "$tok" in
                -*)
                    if _git_boundary_guard_global_takes_value "$tok"; then
                        shift 2 2>/dev/null || shift
                    else
                        shift
                    fi
                    ;;
                remote)
                    # The action word ("update", "prune") comes first; the
                    # remote or group name follows it.
                    seen_subcommand=2
                    shift
                    ;;
                *)
                    seen_subcommand=1
                    shift
                    ;;
            esac
            continue
        fi
        if [[ $seen_subcommand -eq 2 ]]; then
            [[ "$tok" != -* ]] && seen_subcommand=1
            shift
            continue
        fi
        case "$tok" in
            --depth=*|--deepen=*|--server-option=*|--push-option=*|--jobs=*|--upload-pack=*|--receive-pack=*|--shallow-since=*|--shallow-exclude=*|--negotiation-tip=*|--filter=*|--refmap=*|--repo=*|--exec=*|--strategy=*|--strategy-option=*|--message=*|--sort=*)
                shift
                ;;
            --depth|--deepen|--server-option|--push-option|-o|--jobs|-j|--upload-pack|--receive-pack|--shallow-since|--shallow-exclude|--negotiation-tip|--filter|--refmap|--repo|--exec|--strategy|-s|--strategy-option|-X|--message|-m)
                shift 2 2>/dev/null || shift
                ;;
            -*)
                shift
                ;;
            *)
                printf '%s' "$tok"
                return 0
                ;;
        esac
    done
    return 0
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_looks_like_real_remote <value>
# Internal: true when <value> names a network-reachable remote by
# construction -- an explicit URL scheme ("scheme://...") or scp-like
# syntax ("user@host:path", checked only in the segment before the first
# "/" so an "@" inside a throwaway directory name is never mistaken for
# host syntax). Used on both the raw destination token and, after
# resolution, on a remote name's configured URL -- either shape means
# "never fixture-local" regardless of what the destination check below
# would otherwise conclude.
# ---------------------------------------------------------------------------
_git_boundary_guard_looks_like_real_remote() {
    local value="$1"
    case "$value" in
        *://*)
            return 0
            ;;
    esac
    local before_first_slash="${value%%/*}"
    case "$before_first_slash" in
        *@*:*)
            return 0
            ;;
    esac
    return 1
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_resolve_real_git
# Internal: prints the real git binary this guard may call to probe a
# configured remote's URL (never the guard's own shim), or nothing when
# none is available. Precedence: $_gbg_real_git (the global the calling
# shim already resolved for its own hand-off; see this file's
# "Configuration" header) -- $GIT_GUARD_REAL_GIT (an operator override or
# the wake layer's per-dispatch pin; team/scripts/lib/wake_guard_wiring.sh)
# -- neither set prints nothing, and the caller treats that as "cannot
# resolve", never as "assume real git is just `git`" (which would risk
# resolving back through this same shim).
# ---------------------------------------------------------------------------
_git_boundary_guard_resolve_real_git() {
    local candidate="${_gbg_real_git:-${GIT_GUARD_REAL_GIT:-}}"
    [[ -n "$candidate" && -x "$candidate" ]] && printf '%s' "$candidate"
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_is_fixture_local <repo_path> <destination> [verb]
# Internal: true when <destination> -- the token
# _git_boundary_guard_find_destination found, or the empty string -- names
# a location this guard treats as a throwaway fixture rather than a real
# remote:
#
#   1. Empty <destination>: never exempted (see that function's header).
#   2. <destination> itself looks like a real remote
#      (_git_boundary_guard_looks_like_real_remote): never exempted.
#   3. <destination> contains a "/" or starts with "." -- git's own
#      remote-vs-path heuristic, a token with a path separator is always a
#      filesystem path, never a configured remote's short name: resolved
#      as that path directly, relative to <repo_path> (or the caller's own
#      cwd when <repo_path> is empty) if it is not already absolute.
#   4. Otherwise <destination> is a configured remote's short name (e.g.
#      "origin"): resolved to its URL via
#      "<real-git> -C <repo_path> remote get-url <destination>" -- for
#      the verb "push", "remote get-url --push --all <destination>", the
#      addresses a push goes to -- using
#      _git_boundary_guard_resolve_real_git so this probe can never
#      recurse back through the shim that is calling this guard.
#      Resolution failure is conservatively NOT exempted -- UNLESS BOTH
#      of the following hold, in which case it IS exempted:
#        a. the probe's own output proves nothing can be reached at all
#           (see _git_boundary_guard_is_unreachable_destination) -- the
#           remote name was never configured, or the -C directory no
#           longer exists; and
#        b. <repo_path> itself (never a value derived from the
#           destination scan) canonicalises under a fixture-local root
#           (see _git_boundary_guard_path_under_temp_root).
#      Condition (b) is what keeps this exemption bounded: <destination>
#      can be an arbitrary token when a value-taking option
#      _git_boundary_guard_find_destination does not yet recognize sits
#      ahead of the real remote, so a failed probe against that token
#      alone never proves the INVOCATION itself is fixture-local -- only
#      <repo_path>, which is never subject to that same misreading, can.
#      No real git binary to probe with, permission denied, and every
#      other resolution failure still fall through to the conservative
#      default regardless of (b). A resolved URL that itself looks like a
#      real remote is never exempted either, even though the raw
#      <destination> token (the short name) did not.
#
# Whatever path results from (3) or a successful (4) is realpath-resolved
# (falling back to the raw string when realpath cannot run -- e.g. the
# path does not exist yet, which is normal for a push destination) and
# compared against each fixture-local root
# (_git_boundary_guard_path_under_temp_root). A resolved path AT or BELOW
# any of them is fixture-local; when the probe printed several addresses,
# every one of them must be.
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# _git_boundary_guard_is_unreachable_destination <probe_output>
# Internal: true when <probe_output> -- the combined stdout+stderr of a
# FAILED "<real-git> remote get-url <name>" probe -- proves the operation
# can never reach anything, as opposed to merely being a destination this
# guard failed to resolve. Two shapes, both git's own diagnostic text for
# fixture repositories a test builds and tears down without ever wiring a
# real remote:
#
#   - "No such remote" -- <name> was never configured as a remote at all.
#     The real git binary this shim eventually hands the command to would
#     fail with this exact same message before contacting anything, so
#     refusing here and recording it as a boundary attempt is treating a
#     no-op as a crossing.
#   - "cannot change to" -- the "-C <repo_path>" directory named on the
#     command line no longer exists (a fixture already cleaned up after
#     itself). Git never gets far enough to look at a remote at all, real
#     binary or this guard's probe alike.
#
# Every OTHER probe failure (no real git binary was available to probe
# with, permission denied, "<repo_path>" exists but is not a git
# repository, ...) returns false here and falls through to this guard's
# ordinary conservative default -- NOT exempted -- because those leave
# open the possibility a real, reachable remote IS configured and this
# guard simply could not read it.
#
# Matched case-insensitively and loosely -- these are git's own
# human-readable diagnostics, not a machine contract, so Postel's law
# applies: a substring match survives a punctuation or wording tweak
# across git versions that an exact-string match would not. The call site
# forces LC_ALL=C on the probe so the wording being matched here does not
# depend on the invoking shell's locale.
# ---------------------------------------------------------------------------
_git_boundary_guard_is_unreachable_destination() {
    local probe_output_lc
    probe_output_lc="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
    case "$probe_output_lc" in
        *"no such remote"*|*"cannot change to"*)
            return 0
            ;;
    esac
    return 1
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_path_at_or_below <path> <root>
# Internal: true when <path> canonically equals <root> or sits below it.
# Refuses to treat an empty string or the bare filesystem root "/" as a
# usable <root> -- a prefix comparison built from either degenerates into
# a glob that matches every absolute path on the host, which is never a
# legitimate throwaway-root boundary. The single home for that refusal so
# every fixture-local root this file compares against goes through the
# same guard rather than each repeating (or missing) it.
# ---------------------------------------------------------------------------
_git_boundary_guard_path_at_or_below() {
    local path="$1" root="$2"
    [[ -z "$root" || "$root" == "/" ]] && return 1
    [[ "$path" == "$root" || "$path" == "$root"/* ]]
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_canonical <path>
# Internal: echoes <path> realpath-resolved, or <path> unchanged when
# realpath cannot run -- a nonexistent path, normal for a push destination
# that has not been created yet, is compared by its literal string rather
# than failing the check. The one canonicalisation rule every comparison
# in this file uses, for the candidate path and each root alike.
# ---------------------------------------------------------------------------
_git_boundary_guard_canonical() {
    local canon
    canon="$(realpath -m -- "$1" 2>/dev/null)" || canon="$1"
    printf '%s' "$canon"
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_path_under_temp_root <path>
# Internal: true when <path> canonicalises AT or BELOW any one of the
# fixture-local roots:
#
#   1. $PGAI_AGENT_KANBAN_TEMP_DIR as team/scripts/lib/temp.sh's
#      pgai_temp_dir resolves it (the override, whitespace-trimmed, blank
#      reading as unset, before the configured root) -- the root this
#      invocation itself writes scratch under.
#   2. The framework's own temp root as temp.sh's
#      pgai_configured_temp_root resolves it -- kanban.cfg's [paths]
#      tmp_root/tmp_subdir, or its self-locate/hard-coded fallback --
#      DELIBERATELY ignoring this invocation's PGAI_AGENT_KANBAN_TEMP_DIR.
#      The whole framework temp root is throwaway space by construction
#      (SOP-core.md's "Temporary File Convention"), so a fixture anywhere
#      under it -- another project's subtree, a test's tmp_path, a
#      sandbox built beside a repointed $S/tmp -- is fixture-local
#      whatever narrower root the caller's override names. The override
#      can narrow what this invocation writes under; it never turns the
#      framework's own scratch into a real remote.
#   3. $PGAI_GIT_BOUNDARY_GUARD_FIXTURE_ROOT, when set and non-blank --
#      the test conftest's session scratch root (see this file's
#      "Configuration" header), which a per-test repointed
#      PGAI_AGENT_KANBAN_TEMP_DIR no longer contains.
#
# An empty <path> is never under any root, and no root is ever allowed to
# serve as an empty or bare "/" prefix (_git_boundary_guard_path_at_or_below).
# temp.sh is sourced lazily so a call that never reaches this check never
# pays that cost.
#
# The single home for "is this location fixture-local" so every caller
# that needs the answer -- the resolved destination in
# _git_boundary_guard_is_fixture_local's normal path, and repo_path
# itself in its failed-probe path -- asks the same question the same way.
# ---------------------------------------------------------------------------
_git_boundary_guard_path_under_temp_root() {
    local path="$1"
    [[ -z "$path" ]] && return 1

    local canon
    canon="$(_git_boundary_guard_canonical "$path")"

    if ! command -v pgai_temp_dir >/dev/null 2>&1 || ! command -v pgai_configured_temp_root >/dev/null 2>&1; then
        # shellcheck source=temp.sh
        source "${_GIT_BOUNDARY_GUARD_LIB_DIR}/temp.sh"
    fi

    local root
    for root in "$(pgai_temp_dir)" "$(pgai_configured_temp_root)" "${PGAI_GIT_BOUNDARY_GUARD_FIXTURE_ROOT:-}"; do
        root="${root#"${root%%[![:space:]]*}"}"
        root="${root%"${root##*[![:space:]]}"}"
        [[ -z "$root" ]] && continue
        if _git_boundary_guard_path_at_or_below "$canon" "$(_git_boundary_guard_canonical "$root")"; then
            return 0
        fi
    done
    return 1
}

_git_boundary_guard_is_fixture_local() {
    local repo_path="$1" destination="$2" verb="${3:-}"

    [[ -z "$destination" ]] && return 1
    _git_boundary_guard_looks_like_real_remote "$destination" && return 1

    local resolved
    case "$destination" in
        */*|.*)
            resolved="$destination"
            ;;
        *)
            local real_git
            real_git="$(_git_boundary_guard_resolve_real_git)"
            [[ -z "$real_git" ]] && return 1
            # A push goes to the push addresses (git prints the fetch address
            # when the remote has none); every other verb uses the fetch one.
            local probe_output
            local -a get_url=(remote get-url)
            [[ "$verb" == push ]] && get_url+=(--push --all)
            if ! probe_output="$(LC_ALL=C "$real_git" -C "${repo_path:-.}" "${get_url[@]}" "$destination" 2>&1)"; then
                # A failed probe is not by itself "unresolved, refuse
                # conservatively" -- when the failure proves nothing could
                # ever be reached, the real git invocation this shim hands
                # off to would fail exactly the same way without ever
                # touching a network, so this is a non-crossing rather
                # than an unresolved one, see the helper's own header --
                # BUT that alone is not sufficient to grant the
                # exemption: this branch never established that
                # "$destination" is what git will actually treat as the
                # destination position (a value-taking option this file's
                # skip list does not yet name can put an arbitrary token
                # here, per _git_boundary_guard_find_destination's own
                # header), and the guard's design rule says a false
                # destination may widen INSPECTION but must never widen
                # the EXEMPTION on its own. So the exemption additionally
                # requires repo_path itself -- the one part of this
                # invocation that is never derived from destination
                # position -- to canonicalise under the throwaway root.
                # Every fixture this exemption exists for already lives
                # there by construction; a real dev tree never does.
                if _git_boundary_guard_is_unreachable_destination "$probe_output" \
                    && _git_boundary_guard_path_under_temp_root "${repo_path:-.}"; then
                    return 0
                fi
                return 1
            fi
            resolved="$probe_output"
            [[ -z "$resolved" ]] && return 1
            ;;
    esac

    # One address per line (several for a push to a remote with more than
    # one push address): fixture-local only when every one of them is.
    local url
    while IFS= read -r url; do
        [[ -z "$url" ]] && continue
        _git_boundary_guard_looks_like_real_remote "$url" && return 1
        if [[ "$url" != /* && -n "$repo_path" ]]; then
            url="${repo_path%/}/${url}"
        fi
        _git_boundary_guard_path_under_temp_root "$url" || return 1
    done <<<"$resolved"
    return 0
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_global_takes_value <option>
# Internal: true when <option>, a global option written before the
# subcommand with no attached "=value", takes the next word as its value.
# The one list the three scans (_git_boundary_guard_subcommand_index,
# _git_boundary_guard_find_repo_path, _git_boundary_guard_find_destination)
# share, so they always agree on where the subcommand is. An option not
# named here takes one word, so an unknown option never hides a verb.
# ---------------------------------------------------------------------------
_git_boundary_guard_global_takes_value() {
    case "$1" in
        -C|-c|--git-dir|--work-tree|--namespace|--super-prefix|--exec-path|--config-env|--attr-source)
            return 0
            ;;
    esac
    return 1
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_subcommand_index <args...>
# Internal: walks leading option-shaped tokens in <args...> (the argument
# vector after "git") and sets _GBG_SUBCOMMAND_INDEX to the zero-based
# index of the first non-option-shaped token -- the git subcommand this
# invocation will run -- or to the empty string when every token is
# option-shaped (no subcommand present). A global rather than printed
# output, so the call costs no subshell.
#
# The options _git_boundary_guard_global_takes_value names (-C, -c,
# --git-dir, --work-tree, --namespace, --super-prefix, --config-env,
# --attr-source and --exec-path), when given as two separate words (no
# attached "=value"), consume the token that follows them as their value,
# so both are skipped. A long option written attached ("--git-dir=<path>") is
# already self-contained and consumes only itself. Every other
# option-shaped token -- a recognized boolean (--no-pager, --paginate,
# -p, --bare, --literal-pathspecs, --no-replace-objects, -P,
# --html-path, ...) or one this scan does not recognize at all --
# consumes only itself. Treating an unrecognized option as if it might
# swallow a value would risk skipping straight over the real
# subcommand unseen; treating it as self-contained instead biases the
# scan toward finding and checking that subcommand, per this guard's
# widen-inspection-never-widen-refusal design.
# ---------------------------------------------------------------------------
_git_boundary_guard_subcommand_index() {
    local idx=0
    _GBG_SUBCOMMAND_INDEX=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -*)
                if [[ $# -ge 2 ]] && _git_boundary_guard_global_takes_value "$1"; then
                    shift 2; idx=$((idx + 2))
                else
                    shift; idx=$((idx + 1))
                fi
                ;;
            *)
                _GBG_SUBCOMMAND_INDEX="$idx"
                return 0
                ;;
        esac
    done
    return 0
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_is_git_command <name>
# Internal: true when <name> is one of the git commands an alias can never
# shadow (git runs the command, not the alias). Not every git command --
# the ones agents and the framework run -- so the alias lookup below is
# skipped, with no extra process, for every ordinary call.
# ---------------------------------------------------------------------------
_git_boundary_guard_is_git_command() {
    case "$1" in
        add|am|annotate|apply|archive|bisect|blame|branch|bundle|cat-file|check-attr|check-ignore|\
check-ref-format|checkout|cherry|cherry-pick|clean|clone|column|commit|commit-tree|config|\
count-objects|credential|describe|diff|diff-files|diff-index|diff-tree|fetch|fetch-pack|\
for-each-ref|format-patch|fsck|gc|grep|hash-object|help|index-pack|init|interpret-trailers|log|\
ls-files|ls-remote|ls-tree|maintenance|merge|merge-base|merge-file|mktree|mv|name-rev|notes|\
pack-objects|patch-id|prune|pull|push|range-diff|read-tree|rebase|receive-pack|reflog|remote|\
repack|replace|reset|restore|rev-list|rev-parse|revert|rm|send-pack|shortlog|show|show-ref|\
sparse-checkout|stash|status|stripspace|submodule|switch|symbolic-ref|tag|unpack-objects|\
update-index|update-ref|upload-pack|var|verify-commit|version|whatchanged|worktree|write-tree)
            return 0
            ;;
    esac
    return 1
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_alias_value <name> <args...>
# Internal: prints the value alias <name> expands to for this invocation,
# or nothing when it is not an alias. <args...> are the leading global
# options (everything before the subcommand). The last
# "-c alias.<name>=<value>" among them wins, as it does in git, and needs
# no process; failing that, the repository's configuration is asked with
# the real git binary (_git_boundary_guard_resolve_real_git), given the
# same global options so -C/--git-dir point it at the same repository.
# Alias names compare case-insensitively, as git config keys do.
# ---------------------------------------------------------------------------
_git_boundary_guard_alias_value() {
    local name="$1"
    shift
    local name_lc found="" have=0 tok key
    name_lc="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')"
    local -a globals=("$@")
    local i
    for ((i = 0; i < ${#globals[@]}; i++)); do
        tok="${globals[$i]}"
        if [[ "$tok" == "-c" && $((i + 1)) -lt ${#globals[@]} ]]; then
            i=$((i + 1))
            tok="${globals[$i]}"
            key="${tok%%=*}"
            key="$(printf '%s' "$key" | tr '[:upper:]' '[:lower:]')"
            if [[ "$key" == "alias.${name_lc}" ]]; then
                if [[ "$tok" == *=* ]]; then found="${tok#*=}"; else found=""; fi
                have=1
            fi
        fi
    done
    if [[ $have -eq 1 ]]; then
        printf '%s' "$found"
        return 0
    fi
    local real_git
    real_git="$(_git_boundary_guard_resolve_real_git)"
    [[ -z "$real_git" ]] && return 0
    "$real_git" "${globals[@]}" --no-pager config --get "alias.${name}" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_expand_aliases <args...>
# Internal: sets the global array _GBG_EXPANDED to <args...> with the
# subcommand replaced by what its alias expands to (repeatedly, up to ten
# times, stopping at a name already seen), and _GBG_ALIAS to the first
# alias name expanded (empty when none was). A shell alias ("!...") is not
# expanded: its command line is left in _GBG_SHELL_ALIAS for
# _git_boundary_guard_shell_alias_verb.
# ---------------------------------------------------------------------------
_git_boundary_guard_expand_aliases() {
    _GBG_EXPANDED=("$@")
    _GBG_ALIAS=""
    _GBG_SHELL_ALIAS=""
    local depth idx sub value seen=" "
    local -a words
    for ((depth = 0; depth < 10; depth++)); do
        _git_boundary_guard_subcommand_index "${_GBG_EXPANDED[@]}"
        idx="$_GBG_SUBCOMMAND_INDEX"
        [[ -z "$idx" ]] && return 0
        sub="${_GBG_EXPANDED[$idx]}"
        _git_boundary_guard_is_git_command "$sub" && return 0
        [[ "$seen" == *" ${sub} "* ]] && return 0
        seen+="${sub} "
        value="$(_git_boundary_guard_alias_value "$sub" "${_GBG_EXPANDED[@]:0:idx}")"
        [[ -z "$value" ]] && return 0
        [[ -z "$_GBG_ALIAS" ]] && _GBG_ALIAS="$sub"
        if [[ "$value" == '!'* ]]; then
            _GBG_SHELL_ALIAS="${value#!}"
            return 0
        fi
        read -ra words <<< "$value"
        _GBG_EXPANDED=("${_GBG_EXPANDED[@]:0:idx}" "${words[@]}" "${_GBG_EXPANDED[@]:idx+1}")
    done
    return 0
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_has_option <option...> -- <args...>
# Internal: true when any of <args...> before a "--" terminator is exactly
# one of the <option...> words. git's option parser accepts an option
# before or after the positional words, so every position is read.
# ---------------------------------------------------------------------------
_git_boundary_guard_has_option() {
    local -a wanted=()
    while [[ $# -gt 0 && "$1" != "--" ]]; do
        wanted+=("$1")
        shift
    done
    [[ $# -gt 0 ]] && shift
    local tok want
    for tok in "$@"; do
        [[ "$tok" == "--" ]] && return 1
        for want in "${wanted[@]}"; do
            [[ "$tok" == "$want" ]] && return 0
        done
    done
    return 1
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_archive_remote <args after "archive"...>
# Internal: prints the repository "git archive --remote=<repo>" (or
# "--remote <repo>") names, or nothing when the archive is local. A
# "--remote" with no value following prints nothing: git refuses it.
# ---------------------------------------------------------------------------
_git_boundary_guard_archive_remote() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --)
                return 0
                ;;
            --remote=*)
                printf '%s' "${1#--remote=}"
                return 0
                ;;
            --remote)
                [[ $# -ge 2 ]] && printf '%s' "$2"
                return 0
                ;;
        esac
        shift
    done
    return 0
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_remote_add_url <args after "remote add"...>
# Internal: prints the URL "git remote add [options] <name> <url>" names
# -- its second positional word, past the value of -t / -m -- or nothing.
# ---------------------------------------------------------------------------
_git_boundary_guard_remote_add_url() {
    local positional=0
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -t|--track|-m|--master)
                shift 2 2>/dev/null || shift
                continue
                ;;
            -*)
                shift
                continue
                ;;
        esac
        positional=$((positional + 1))
        if [[ $positional -eq 2 ]]; then
            printf '%s' "$1"
            return 0
        fi
        shift
    done
    return 0
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_remote_verb <args...>
# Internal: sets _GBG_VERB to the remote verb <args...> (alias-expanded)
# runs -- "push", "ls-remote", "remote update", "submodule update",
# "remote show", "archive --remote", "submodule foreach git pull", ...
# (see this file's header for the list) -- or to the empty string when it
# runs none. Sets _GBG_DESTINATION to the repository the verb contacts
# when that is not the word _git_boundary_guard_find_destination reads
# (the URL of "remote add -f", the repository of "archive --remote"),
# else to the empty string.
# ---------------------------------------------------------------------------
_git_boundary_guard_remote_verb() {
    local idx sub tok action="" i
    _GBG_VERB=""
    _GBG_DESTINATION=""
    _git_boundary_guard_subcommand_index "$@"
    idx="$_GBG_SUBCOMMAND_INDEX"
    [[ -z "$idx" ]] && return 0
    local -a argv=("$@")
    sub="${argv[$idx]}"
    case "$sub" in
        fetch|pull|push|ls-remote|send-pack|fetch-pack)
            _GBG_VERB="$sub"
            return 0
            ;;
        archive)
            local archive_repo
            archive_repo="$(_git_boundary_guard_archive_remote "${argv[@]:idx+1}")"
            if [[ -n "$archive_repo" ]]; then
                _GBG_VERB="archive --remote"
                _GBG_DESTINATION="$archive_repo"
            fi
            return 0
            ;;
        remote|submodule) ;;
        *) return 0 ;;
    esac
    local -a rest=("${argv[@]:idx+1}")
    for ((i = 0; i < ${#rest[@]}; i++)); do
        tok="${rest[$i]}"
        [[ "$tok" == -* ]] && continue
        action="$tok"
        break
    done
    [[ -z "$action" ]] && return 0
    local -a after=("${rest[@]:i+1}")
    case "${sub} ${action}" in
        "remote update"|"remote prune"|"submodule update")
            _GBG_VERB="${sub} ${action}"
            ;;
        "remote show")
            # With no remote named it only lists the remotes; -n reads the
            # cached configuration instead of asking the remote.
            for tok in "${after[@]}"; do
                [[ "$tok" == -* ]] && continue
                _git_boundary_guard_has_option -n -- "${after[@]}" || _GBG_VERB="remote show"
                break
            done
            ;;
        "remote add")
            if _git_boundary_guard_has_option -f --fetch -- "${after[@]}"; then
                _GBG_VERB="remote add -f"
                _GBG_DESTINATION="$(_git_boundary_guard_remote_add_url "${after[@]}")"
            fi
            ;;
        "remote set-head")
            if _git_boundary_guard_has_option -a --auto -- "${after[@]}"; then
                _GBG_VERB="remote set-head --auto"
            fi
            ;;
        "submodule foreach")
            # git runs the words after foreach's own options as one shell
            # command line in each submodule; read its git words the way a
            # shell alias's are read.
            local -a inner=("${after[@]}")
            while [[ ${#inner[@]} -gt 0 && "${inner[0]}" == -* ]]; do
                inner=("${inner[@]:1}")
            done
            [[ ${#inner[@]} -eq 0 ]] && return 0
            _git_boundary_guard_shell_alias_verb "${inner[*]}"
            if [[ -n "$_GBG_VERB" ]]; then
                _GBG_VERB="submodule foreach git ${_GBG_VERB}"
            fi
            _GBG_DESTINATION=""
            ;;
    esac
    return 0
}

# ---------------------------------------------------------------------------
# _git_boundary_guard_shell_alias_verb <command-line>
# Internal: sets _GBG_VERB to the first remote verb any "git" word in a
# shell alias's <command-line> runs, or to the empty string. The line is
# split on whitespace and the shell's command separators; this reads the
# words, it does not parse the shell.
# ---------------------------------------------------------------------------
_git_boundary_guard_shell_alias_verb() {
    local line="$1" i
    _GBG_VERB=""
    line="${line//[;&|()]/ }"
    local -a words
    read -ra words <<< "$line"
    for ((i = 0; i < ${#words[@]}; i++)); do
        case "${words[$i]}" in
            git|*/git)
                _git_boundary_guard_remote_verb "${words[@]:i+1}"
                [[ -n "$_GBG_VERB" ]] && return 0
                ;;
        esac
    done
    return 0
}

# ---------------------------------------------------------------------------
# git_boundary_guard_enforce [args...]
# See "Public API" above for the full decision table.
# ---------------------------------------------------------------------------
git_boundary_guard_enforce() {
    _git_boundary_guard_expand_aliases "$@"

    if [[ -n "$_GBG_SHELL_ALIAS" ]]; then
        _git_boundary_guard_shell_alias_verb "$_GBG_SHELL_ALIAS"
    else
        _git_boundary_guard_remote_verb "${_GBG_EXPANDED[@]}"
    fi
    local verb="$_GBG_VERB"
    [[ -z "$verb" ]] && return 0

    # A shell alias's, "submodule update"'s and "submodule foreach"'s
    # remotes are never resolved, so none is ever fixture-local.
    local destination="$_GBG_DESTINATION"
    if [[ -z "$_GBG_SHELL_ALIAS" && "$verb" != submodule\ * ]]; then
        [[ -z "$destination" ]] && destination="$(_git_boundary_guard_find_destination "${_GBG_EXPANDED[@]}")"
        if _git_boundary_guard_is_fixture_local \
            "$(_git_boundary_guard_find_repo_path "${_GBG_EXPANDED[@]}")" "$destination" "$verb"; then
            return 0
        fi
    fi

    # Past the destination check every call is refused, whatever the role: the
    # wake puts the shim on PATH only for a dispatch whose role is not cm, so a
    # missing role (a command line that dropped it) and the role cm (set inside
    # another role's session) are refused like any other. The role only labels
    # the record and the message.
    local role="${PGAI_AGENT_ROLE:-}" role_lc who why=""
    if [[ -z "$role" ]]; then
        role_lc="unknown"
        who="a call with no PGAI_AGENT_ROLE"
        why="; a call that names no role is refused like every role but CM"
    else
        role_lc="$(printf '%s' "$role" | tr '[:upper:]' '[:lower:]')"
        who="role '${role_lc}'"
        if [[ "$role_lc" == "cm" ]]; then
            why="; a CM dispatch never has this guard on PATH, so the role 'cm' was set inside another role's session"
        fi
    fi

    local evidence_file="${PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE:-}"
    if [[ -n "$evidence_file" ]]; then
        _git_boundary_guard_record "$evidence_file" "$role_lc" "git" "$@"
    else
        printf '%s\n' "git-boundary-guard: no record written for 'git ${verb}': PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE is not set" >&2
    fi

    local via=""
    [[ -n "$_GBG_ALIAS" ]] && via=" (through the alias '${_GBG_ALIAS}')"
    # BLOCK-WORTHY: SOP-core.md ("Git Repositories: Roles and Boundaries")
    # reserves every remote verb for CM -- an approval/invariant-by-design boundary.
    pgai_emit_error_contract "git-boundary-guard.non-cm-remote-verb" "${who} invoked 'git ${verb}'${via}, a remote operation only a CM dispatch may run${why}" "ask CM to run 'git ${verb}' -- only a CM dispatch, which runs without this guard on PATH, may fetch, pull, push or otherwise contact a remote"
    # CENSUS-ANCHOR: git-boundary-guard-01
    exit 1
}
