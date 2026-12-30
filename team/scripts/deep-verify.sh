#!/usr/bin/env bash
# team/scripts/deep-verify.sh
# The DEEP-VERIFY tier's operator verb: run a project's own deep-verify hook
# at the commit under test, record the verdict in that project's ledger and
# file one bug per failed check. Nothing is built in: what is checked is the
# hook's business.
#
# Usage: deep-verify.sh --project <name> [--scheduled] [--dry-run] [-- HOOK-ARGUMENTS...]
#        deep-verify.sh --scheduled [--dry-run]
#        deep-verify.sh --help
#
# --image and --operator-approved are options of a hook (the kanban's own
# hook, harness/deep-verify-hook.sh, reads them), never of this script: given
# before the bare -- they are refused dual-channel (CENSUS-ANCHOR
# deep-verify-06) before anything runs, and the remedy is the same command
# with them moved after the --.
#
# The hook is resolved by the release hooks' library
# (lib/cm_release_hooks.sh, phase "deep-verify"): (a) project.cfg [hooks]
# deep_verify_hook, (b) projects/<name>/hooks/deep-verify.sh, (c) <dev
# tree>/.pgai/hooks/deep-verify.sh when [hooks] allow_in_repo_hooks = true.
# Every run prints that resolution line first, followed by one "deep-verify
# hook: also found, not used: <path> (source: kanban-side|in-repo)" line per
# lower-tier copy the resolved hook hides. With no hook it is
# "deep-verify hook: none configured": no run, no record, no bug, exit 0. A
# hook that resolved but is missing or not executable is skipped with a
# warning (exit 0); a non-executable in-repo hook is refused (exit 1).
#
# Running the hook: its working directory is the commit under test, it gets
# every word after a bare -- unchanged, and the variables PGAI_PROJECT_NAME,
# PGAI_PROJECT_ROOT, PGAI_DEV_TREE_PATH, PGAI_KANBAN_ROOT,
# PGAI_DEEP_VERIFY_VERSION, PGAI_DEEP_VERIFY_COMMIT and
# PGAI_DEEP_VERIFY_LOG_DIR (a new folder for this run under
# projects/<name>/logs/deep-verify/). It runs as the leader of its own process
# group under project.cfg [hooks] deep_verify_hook_timeout_seconds (default
# 3600; not a positive whole number warns and takes the default); past it the
# whole group is stopped, as a release hook's is. Its stdout and stderr are
# shown live prefixed "[hook deep-verify] " and saved to output.log in the
# run's log folder, beside result.json. --dry-run prints the resolution line
# and the command it would run, and runs and writes nothing.
#
# Reading the result (pgai_agent_kanban.deep_verify.hook_result): result lines
# in the hook's output -- "DEEP-VERIFY-FAIL <check> :: <reason> :: <log>",
# "DEEP-VERIFY-PARTIAL <reason>", "DEEP-VERIFY-NOTE <text>" -- and its exit
# code give one of four verdicts: passed, failed (fail lines, or a non-zero
# exit with none: one failed check named "hook"), partial or timed-out (one
# failed check named "hook"). One ledger record per run that ran the hook
# (lib/deep_verify_ledger.sh); one bug per failed check, or a citation of the
# live bug already naming that check (lib/deep_verify_bug_filer.sh). Filing
# writes only the project's bugs/ folder -- never release-state.md, a task, a
# queue file or a HALT file -- so a run while an RC is open leaves it alone.
#
# --scheduled: the weekly, off-hours mode a cron/pseudocron entry invokes.
# The hook is resolved first: a project with no hook (or a hook skipped as
# missing or not executable) prints its resolution line and stops, at no
# cost. Then the due-check, which lives here because pseudocron matches
# minute-of-hour alone (docs/pseudocron.md): it reads the project's ledger
# and its [release] deep_verify / deep_verify_offhours_window, each from
# project.cfg, then kanban.cfg, then the default (weekly; 03:00-03:59)
# (pgai_agent_kanban.deep_verify.schedule.evaluate_due). A run that is not
# due starts nothing, writes nothing and exits 0 after its one narration
# line (the resolution line is printed only once the run is due). A ledger
# whose latest record cannot be read prints one line naming the ledger and
# the reason and is read as never deep-verified (window and deep_verify=off
# still apply); an
# unrecognized deep_verify value refuses dual-channel (CENSUS-ANCHOR
# deep-verify-02), and a python3 older than 3.12 gets the guard's one refusal
# before the ledger is read (CENSUS-ANCHOR deep-verify-09). A due run passes the hook the words of project.cfg
# [hooks] deep_verify_scheduled_args (default empty), split as POSIX shell
# words, ahead of any words after a bare --; a value that is not shell words
# refuses dual-channel (CENSUS-ANCHOR deep-verify-07). Without --project it
# re-invokes itself once per active project in projects.cfg (passing
# --dry-run on) and exits 1 when any of those runs did.
#
# Exit codes:
#   0  = verdict passed or partial; or no hook configured, a hook skipped as
#        missing or not executable, --dry-run, or (--scheduled) not due /
#        deep_verify=off -- no record written in those cases
#   1  = verdict failed or timed-out (one bug per failed check filed or
#        cited); or the run's record could not be written; or refused:
#        --image or --operator-approved given before the bare --, the
#        project is not registered, the in-repo hook is not executable, the
#        python3 on PATH is older than 3.12 (the guard's one refusal, before
#        the log folder), the log folder cannot be created, the result cannot
#        be read, or (--scheduled) deep_verify is unrecognized or
#        deep_verify_scheduled_args is not shell words; or (--scheduled
#        fan-out) any project's run exited non-zero
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)
#   PGAI_DEEP_VERIFY_NOW         — ISO-8601 UTC timestamp overriding "now" for
#                                  the --scheduled due-check only (e.g.
#                                  2026-09-03T03:15:00+00:00); a test seam.
#                                  Unset or empty means the real UTC time.
#   PGAI_DEV_TREE_PATH           — the commit under test. When unset, the
#                                  project's dev tree (pp_resolve_dev_tree),
#                                  else this script's own repository root.

set -euo pipefail
# --- Bootstrap: self-locate → source shell-env → fail loud ---
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# --- Locate the lib directory relative to this script ---
_DV_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_DV_LIB_DIR="${_DV_SCRIPT_DIR}/lib"

# --- Source the standard argument layer ---
# shellcheck source=lib/operator_args.sh
source "${_DV_LIB_DIR}/operator_args.sh"

# --- Source the project path helpers ---
# shellcheck source=lib/project_paths.sh
source "${_DV_LIB_DIR}/project_paths.sh"

# --- Source the projects.cfg registry helpers (for --project validation) ---
# shellcheck source=lib/projects.sh
source "${_DV_LIB_DIR}/projects.sh"

# --- Source the dual-channel error-contract emitter ---
# shellcheck source=lib/error_contract.sh
source "${_DV_LIB_DIR}/error_contract.sh"

# --- Source the shared Python invocation helper ---
# shellcheck source=lib/pp_run_ops.sh
source "${_DV_LIB_DIR}/pp_run_ops.sh"

# --- Source the deep-verify ledger read/write adapter ---
# shellcheck source=lib/deep_verify_ledger.sh
source "${_DV_LIB_DIR}/deep_verify_ledger.sh"

# --- Source the deep-verify per-check bug filer ---
# shellcheck source=lib/deep_verify_bug_filer.sh
source "${_DV_LIB_DIR}/deep_verify_bug_filer.sh"

# --- Source the framework temp-file helpers (the --scheduled mode read) ---
# shellcheck source=lib/temp.sh
source "${_DV_LIB_DIR}/temp.sh"

# --- Source the hook resolver shared with the release hooks ---
# shellcheck source=lib/cm_release_hooks.sh
source "${_DV_LIB_DIR}/cm_release_hooks.sh"

# --- Split the command line at the first bare --: the words before it are
# this script's options, every word after it goes to the hook unchanged. ---
_DV_OPTS=()
_DV_HOOK_ARGS=()
_dv_seen_separator=0
for _dv_arg in "$@"; do
    if ((_dv_seen_separator)); then
        _DV_HOOK_ARGS+=("${_dv_arg}")
    elif [[ "${_dv_arg}" == "--" ]]; then
        _dv_seen_separator=1
    else
        _DV_OPTS+=("${_dv_arg}")
    fi
done
unset _dv_arg _dv_seen_separator

# --- Declare accepted flags and parse the options ---
OPERATOR_VALID_FLAGS=(project scheduled dry-run help)
operator_args_parse ${_DV_OPTS[@]+"${_DV_OPTS[@]}"}

# --- Handle --help ---
if argparse_has help; then
    declare -A OPERATOR_FLAG_HELP=(
        [dry-run]="  --dry-run          Print the resolution line and the hook command it would run; run and write nothing"
    )
    operator_args_render_help_for_flags "deep-verify.sh" \
        "Run a project's deep-verify hook, record the verdict and file one bug per failed check." \
        OPERATOR_VALID_FLAGS \
        "  --scheduled        Weekly, off-hours mode for cron/pseudocron: run only when due" \
        "                     (see below); without --project, every active project." \
        "  -- HOOK-ARGUMENTS  Every word after a bare -- is passed to the hook unchanged." \
        "" \
        "Form: deep-verify.sh --project NAME [--scheduled] [--dry-run] [-- HOOK-ARGUMENTS...]" \
        "" \
        "--image and --operator-approved are hook options (the kanban's own hook reads" \
        "them), not options of this command: given before the bare -- they are refused," \
        "nothing runs, and the remedy printed is the same command with them after --." \
        "" \
        "The hook is the first of: project.cfg [hooks] deep_verify_hook (a path," \
        "absolute or relative to the dev tree); projects/<name>/hooks/deep-verify.sh;" \
        "<dev tree>/.pgai/hooks/deep-verify.sh when [hooks] allow_in_repo_hooks = true." \
        "The first line printed names it: 'deep-verify hook: <path> (source:" \
        "cfg|kanban-side|in-repo)' or 'deep-verify hook: none configured' (then" \
        "nothing runs, nothing is recorded, exit 0)." \
        "" \
        "The hook runs with the commit under test as its working directory" \
        "(PGAI_DEV_TREE_PATH, else the project's dev tree), in its own process" \
        "group under [hooks] deep_verify_hook_timeout_seconds (default 3600), with" \
        "PGAI_PROJECT_NAME, PGAI_PROJECT_ROOT, PGAI_DEV_TREE_PATH, PGAI_KANBAN_ROOT," \
        "PGAI_DEEP_VERIFY_VERSION, PGAI_DEEP_VERIFY_COMMIT and PGAI_DEEP_VERIFY_LOG_DIR" \
        "(a new folder for the run under projects/<name>/logs/deep-verify/, where its" \
        "output is saved). Its output is shown prefixed '[hook deep-verify] '." \
        "" \
        "Result lines it prints decide the verdict: 'DEEP-VERIFY-FAIL <check> ::" \
        "<reason> :: <log path>', 'DEEP-VERIFY-PARTIAL <reason>', 'DEEP-VERIFY-NOTE" \
        "<text>'. passed = exit 0 and neither fail nor partial lines; failed = fail" \
        "lines, or a non-zero exit (one check named 'hook'); partial = partial lines" \
        "and no failed check; timed-out = the limit passed (one check named 'hook')." \
        "Each run that ran the hook appends one record to" \
        "\$KANBAN_ROOT/projects/<name>/deep-verify-ledger.md, and each failed check" \
        "files one bug in the project's bugs/ folder, or cites the open, running or" \
        "needs-operator bug already naming that check." \
        "" \
        "--scheduled resolves the hook first: with none it prints the resolution line" \
        "and stops, at no cost. It then reads [release] deep_verify (weekly|off;" \
        "true|false are aliases) and deep_verify_offhours_window from project.cfg," \
        "then kanban.cfg, then the default (weekly; 03:00-03:59); a run that is not" \
        "due starts nothing and exits 0 after one narration line. A due run passes" \
        "the hook project.cfg [hooks] deep_verify_scheduled_args (default empty)," \
        "split as POSIX shell words, ahead of any words after --. Without --project" \
        "it runs once per active project and exits 1 when any of those runs did." \
        "" \
        "Example: scripts/deep-verify.sh --project my-app -- --quick 'two words'" \
        "" \
        "Exit codes: 0 = verdict passed or partial, or no hook configured, the" \
        "hook skipped as missing or not executable, --dry-run, or a scheduled run" \
        "not due (no record written); 1 = verdict failed or timed-out (a bug per" \
        "failed check filed or cited), or the record could not be written, or" \
        "refused: --image or --operator-approved before the bare --, unregistered" \
        "--project, a non-executable in-repo hook, a python3 older than 3.12, an" \
        "unwritable log folder, an unreadable result, an unrecognized [release]" \
        "deep_verify value, or [hooks] deep_verify_scheduled_args that is not shell" \
        "words."
    exit 0
fi

# --- --image and --operator-approved are hook options (the kanban's own
# hook reads them), not this script's: given before the bare -- they are
# refused, and the remedy is the same command with them moved after it,
# ahead of any hook words already there. ---
_dv_kept_opts=()
_dv_hook_opts=()
_dv_i=0
while ((_dv_i < ${#_DV_OPTS[@]})); do
    _dv_word="${_DV_OPTS[_dv_i]}"
    case "${_dv_word}" in
        --operator-approved | --image=*)
            _dv_hook_opts+=("${_dv_word}")
            ;;
        --image)
            _dv_hook_opts+=("${_dv_word}")
            if ((_dv_i + 1 < ${#_DV_OPTS[@]})); then
                _dv_i=$((_dv_i + 1))
                _dv_hook_opts+=("${_DV_OPTS[_dv_i]}")
            fi
            ;;
        *)
            _dv_kept_opts+=("${_dv_word}")
            ;;
    esac
    _dv_i=$((_dv_i + 1))
done
if ((${#_dv_hook_opts[@]} > 0)); then
    _dv_remedy_words=(bash "${_DV_SCRIPT_DIR}/deep-verify.sh" ${_dv_kept_opts[@]+"${_dv_kept_opts[@]}"} --
        "${_dv_hook_opts[@]}" ${_DV_HOOK_ARGS[@]+"${_DV_HOOK_ARGS[@]}"})
    # BLOCK-WORTHY: an invariant by design -- deep-verify.sh knows no images
    # or container tier, and a hook option is never guessed into place;
    # nothing ran, nothing was recorded.
    pgai_emit_error_contract \
        "deep_verify.hook_option_before_separator" \
        "deep-verify.sh does not take $(printf '%s ' "${_dv_hook_opts[@]}")itself: --image and --operator-approved are options of the project's deep-verify hook and go after a bare --. No hook ran and nothing was recorded." \
        "$(printf '%q ' "${_dv_remedy_words[@]}" | sed 's/ $//')"
    # CENSUS-ANCHOR: deep-verify-06
    exit 1
fi
unset _dv_kept_opts _dv_hook_opts _dv_i _dv_word

# --- Reject any flag not in the declared vocabulary ---
operator_args_validate_known "deep-verify.sh" OPERATOR_VALID_FLAGS || exit 1

# --- Resolve kanban root ---
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# --- Resolve --project. Required in every mode EXCEPT the --scheduled
# fan-out case (--scheduled given, --project absent), which iterates every
# active project instead of naming one. ---
_dv_project="$(operator_args_project)"
if [[ -z "${_dv_project}" ]] && ! argparse_has scheduled; then
    printf 'deep-verify.sh: --project is required (or set $PGAI_PROJECT_NAME)\n' >&2
    exit 1
fi

# --- --scheduled fan-out: no --project means "every active project" ---
# Re-invokes this same script once per project, each with an explicit
# --project, so the single-project path below (due-check, hook run,
# ledger write) is never duplicated. Never stops on one project's
# failure -- a fleet-wide run must not let one project's bad
# config or red build hide another project's result.
if argparse_has scheduled && [[ -z "${_dv_project}" ]]; then
    _dv_fanout_exit=0
    _dv_fanout_saw_project=0
    _dv_fanout_opts=(--scheduled)
    argparse_has dry-run && _dv_fanout_opts+=(--dry-run)
    while IFS= read -r _dv_fanout_project; do
        [[ -z "${_dv_fanout_project}" ]] && continue
        _dv_fanout_saw_project=1
        if ! bash "${_DV_SCRIPT_DIR}/deep-verify.sh" --project "${_dv_fanout_project}" "${_dv_fanout_opts[@]}" \
            -- ${_DV_HOOK_ARGS[@]+"${_DV_HOOK_ARGS[@]}"}; then
            _dv_fanout_exit=1
        fi
    done < <(projects_cfg_active 2>/dev/null || true)
    if [[ "${_dv_fanout_saw_project}" -eq 0 ]]; then
        echo "deep-verify: scheduled fan-out found no active registered projects (see $(projects_cfg_path))"
    fi
    exit "${_dv_fanout_exit}"
fi

# --- Resolve --project by exact match then unambiguous prefix. ---
# pp_resolve_project_name already refuses (BLOCK-WORTHY, its own
# project_resolve.not_found dual-channel refusal) when the resolved name
# does not match a projects.cfg entry, so no separate registration check
# is needed here.
_dv_project="$(pp_resolve_project_name "${_dv_project}")" || exit 1

# --- Resolve the commit under test: PGAI_DEV_TREE_PATH when set, else the
# project's dev tree (pp_resolve_dev_tree: project.cfg [project]
# dev_tree_path, then kanban.cfg [paths] dev_tree_path), falling back to this
# script's own repository root (../.. from team/scripts/) only when none of
# those names a real directory. From an installed kanban root ../.. is not a
# checkout, so the configured dev tree is what makes the record correct
# there. Exported, so the hook sees the same tree the record names. ---
_DV_SELF_ROOT="$(cd "${_DV_SCRIPT_DIR}/../.." && pwd)"
_DV_REPO_ROOT="${PGAI_DEV_TREE_PATH:-}"
if [[ -z "${_DV_REPO_ROOT}" ]]; then
    _DV_REPO_ROOT="$(pp_resolve_dev_tree "${_dv_project}")" || _DV_REPO_ROOT=""
fi
if [[ -z "${_DV_REPO_ROOT}" || ! -d "${_DV_REPO_ROOT}" ]]; then
    _DV_REPO_ROOT="${_DV_SELF_ROOT}"
fi
_DV_REPO_ROOT="$(cd "${_DV_REPO_ROOT}" && pwd)"
export PGAI_DEV_TREE_PATH="${_DV_REPO_ROOT}"
unset _DV_SELF_ROOT

# --- Resolve the project's deep-verify hook through the release hooks'
# library: (a) project.cfg [hooks] deep_verify_hook, (b) projects/<name>/
# hooks/deep-verify.sh, (c) <dev tree>/.pgai/hooks/deep-verify.sh when
# allow_in_repo_hooks = true. It prints the resolution line and any "also
# found, not used" lines for copies the resolved hook hides.
#
# A scheduled run resolves the hook before its due-check, so a project with
# no hook is skipped at no cost with that resolution line. Its resolution
# output (the line and any "also found, not used" lines) is held back
# together until the due-check passes: a run that is not due prints only its
# narration line. ---
_dv_project_root="$(pp_project_root "${_dv_project}")"
_dv_resolve_ok=1
_dv_held_resolution=""
if argparse_has scheduled; then
    _dv_resolution_file="$(pgai_mktemp deep_verify_resolution)"
    cm_resolve_and_enforce_hook "${_dv_project}" "deep-verify" "${_dv_project_root}/hooks" "${_DV_REPO_ROOT}" \
        >"${_dv_resolution_file}" || _dv_resolve_ok=0
    _dv_held_resolution="$(cat "${_dv_resolution_file}")"
    rm -f "${_dv_resolution_file}"
    # Anything but a usable hook prints the resolution output now and stops
    # below; only a hook that will be due-checked keeps it held.
    _dv_resolved="${CM_RESOLVED_HOOK_PATH:-}"
    if ((_dv_resolve_ok == 0)) || [[ -z "${_dv_resolved}" || ! -f "${_dv_resolved}" || ! -x "${_dv_resolved}" ]]; then
        printf '%s\n' "${_dv_held_resolution}"
        _dv_held_resolution=""
    fi
else
    cm_resolve_and_enforce_hook "${_dv_project}" "deep-verify" "${_dv_project_root}/hooks" "${_DV_REPO_ROOT}" \
        || _dv_resolve_ok=0
fi
if ((_dv_resolve_ok == 0)); then
    # BLOCK-WORTHY: the hook that resolved cannot be run (an in-repo hook
    # that is not executable), so verification cannot run at all. The
    # resolver printed its Cause/To-fix block above; nothing ran or was written.
    pgai_emit_error_contract \
        "deep_verify.hook_unusable" \
        "project '${_dv_project}': the deep-verify hook ${CM_HOOK_NONEXEC_PATH:-that resolved} cannot be run; no hook ran and nothing was recorded." \
        "${CM_HOOK_NONEXEC_FIX_CMD:-chmod +x $(printf '%q' "${_DV_REPO_ROOT}/.pgai/hooks/deep-verify.sh")} && bash $(printf '%q' "${_DV_SCRIPT_DIR}/deep-verify.sh") --project $(printf '%q' "${_dv_project}")"
    # CENSUS-ANCHOR: deep-verify-03
    exit 1
fi
_dv_hook="${CM_RESOLVED_HOOK_PATH:-}"
_dv_hook_source="${CM_RESOLVED_HOOK_SOURCE:-}"

# No hook is a stated fact, not a failure: no record, no bug, nothing run.
[[ -z "${_dv_hook}" ]] && exit 0

# A hook that resolved but is missing or not executable is skipped with a
# warning, as a release hook is.
if [[ ! -f "${_dv_hook}" ]]; then
    echo "[deep-verify] hook deep-verify: ${_dv_hook} not present, skipping (no run, no record)"
    exit 0
fi
if [[ ! -x "${_dv_hook}" ]]; then
    echo "[deep-verify] WARNING: hook deep-verify ${_dv_hook} exists but is not executable, skipping (no run, no record); fix: chmod +x $(printf '%q' "${_dv_hook}")" >&2
    exit 0
fi

# --- --scheduled single-project due-check: self-gates on the ledger's
# last-run date and the off-hours window before anything costly happens.
# Runs only for the single-project path (the fan-out branch above already
# returned for the no-project case). ---
if argparse_has scheduled; then
    # NOTE: the mode read is the condition of this if-statement (not a bare
    # assignment) so that `set -e` does not abort the script on a non-zero
    # return before the dual-channel refusal below gets to run.
    #
    # stdout and stderr are captured separately (not merged with 2>&1):
    # pp_deep_verify_mode can also write an advisory misplaced-key warning
    # to stderr on the SUCCESS path, as well as its refusal diagnostic on
    # the failure path. Merging both streams into one variable would
    # corrupt _dv_mode with warning text on a success that also warns; a
    # temp file keeps the two apart so the success path relays the warning
    # untouched and the failure path still gets the full diagnostic text
    # for the error contract below.
    _dv_mode_stderr_file="$(pgai_mktemp deep_verify_mode_stderr)"
    if _dv_mode="$(pp_deep_verify_mode "${_dv_project}" 2>"${_dv_mode_stderr_file}")"; then
        if [[ -s "${_dv_mode_stderr_file}" ]]; then
            cat "${_dv_mode_stderr_file}" >&2
        fi
        rm -f "${_dv_mode_stderr_file}"
    else
        _dv_mode_output="$(cat "${_dv_mode_stderr_file}")"
        rm -f "${_dv_mode_stderr_file}"
        # The resolver's diagnostic names the file that supplied the value
        # ("... for project 'P' in FILE [release] deep_verify ..."): the
        # project's project.cfg, or kanban.cfg when the project sets none.
        # The refusal names that same file, so the remedy edits the right one.
        _dv_mode_source=""
        if [[ "${_dv_mode_output}" =~ for[[:space:]]+project[[:space:]]+\'[^\']*\'[[:space:]]+in[[:space:]]+(.+)[[:space:]]+\[release\][[:space:]]+deep_verify ]]; then
            _dv_mode_source="${BASH_REMATCH[1]}"
        fi
        _dv_mode_source="${_dv_mode_source:-project.cfg or kanban.cfg}"
        # BLOCK-WORTHY (roles/CODER.md, "Authoring a new gate"): an
        # unrecognized deep_verify value cannot be silently resolved to a guessed
        # schedule mode -- deferral by typo must not be possible in the
        # silent direction. Refusing
        # is an invariant-by-design stop, the same reasoning the resolver's
        # own project_resolve.not_found refusal applies to an unregistered
        # --project; it runs nothing and writes no ledger record.
        pgai_emit_error_contract \
            "deep_verify.invalid_schedule_mode" \
            "project '${_dv_project}' has an unrecognized [release] deep_verify value in ${_dv_mode_source}: ${_dv_mode_output}" \
            "Set [release] deep_verify in ${_dv_mode_source} to 'weekly' or 'off' (aliases 'true'/'false' also accepted) for project '${_dv_project}', or remove it there: the value resolves from project.cfg, then kanban.cfg, then the default 'weekly'."
        # CENSUS-ANCHOR: deep-verify-02
        exit 1
    fi

    if [[ "${_dv_mode}" == "off" ]]; then
        echo "deep-verify: project=${_dv_project} scheduled run skipped (deep_verify=off)"
        exit 0
    fi

    # The python3 check, ahead of the due-check's Python steps (the ledger
    # read, then the due decision): an older python3 would fail both, and the
    # failures read as an unreadable ledger or a not-due run with exit
    # 0. The guard's python_version_guard.too_old refusal is the one error
    # instead, before any hook runs or anything is written.
    if ! pp_python_check pgai_agent_kanban.deep_verify.schedule; then
        # BLOCK-WORTHY: the due-check runs package Python this python3 cannot
        # run, so the scheduled run cannot decide whether it is due and
        # verification cannot run at all; the guard printed its dual-channel
        # refusal, no hook ran and nothing was recorded.
        # CENSUS-ANCHOR: deep-verify-09
        exit 1
    fi

    _dv_offhours_window="$(pp_deep_verify_offhours_window "${_dv_project}")"
    _dv_now_iso="${PGAI_DEEP_VERIFY_NOW:-$(date -u +%Y-%m-%dT%H:%M:%S+00:00)}"

    _dv_last_run_iso=""
    _dv_ledger_err_file="$(pgai_mktemp deep_verify_ledger_read_err)"
    if _dv_ledger_latest="$(deep_verify_ledger_read_latest "${_dv_project}" 2>"${_dv_ledger_err_file}")"; then
        _dv_last_run_iso="$(printf '%s\n' "${_dv_ledger_latest}" | sed -n 's/^timestamp=//p')"
    else
        # A ledger whose latest record cannot be read leaves the project
        # treated as never deep-verified: the due-check below gets an empty
        # last-run time, so the off-hours window still applies and a run
        # inside it is due. The run's record is appended after the
        # unreadable one, untouched, and becomes the latest the next
        # scheduled run reads. Skipping instead would turn the schedule off
        # for the project until the ledger is repaired by hand.
        _dv_ledger_file="$(deep_verify_ledger_path "${_dv_project}" 2>/dev/null || echo "deep-verify-ledger.md")"
        _dv_ledger_reason="$(tr '\n' ' ' <"${_dv_ledger_err_file}")"
        _dv_ledger_reason="${_dv_ledger_reason#deep_verify_ledger: }"
        _dv_ledger_reason="${_dv_ledger_reason#deep_verify.ledger: }"
        _dv_ledger_reason="${_dv_ledger_reason// in ${_dv_ledger_file}/}"
        _dv_ledger_reason="${_dv_ledger_reason%"${_dv_ledger_reason##*[![:space:]]}"}"
        echo "deep-verify: project=${_dv_project} ledger ${_dv_ledger_file} unreadable (${_dv_ledger_reason:-no reason given}); treating the project as never deep-verified"
    fi
    rm -f "${_dv_ledger_err_file}"

    # --- Evaluate due-ness (pure decision, routed through pp_run_ops per
    # this file's own convention -- never a bare python module invocation). ---
    {
        IFS= read -r _dv_due_line
        IFS= read -r _dv_narration_line
    } < <(pp_run_ops pgai_agent_kanban.deep_verify.schedule \
        "${_dv_project}" "${_dv_mode}" "${_dv_last_run_iso}" "${_dv_now_iso}" "${_dv_offhours_window}")

    _dv_due="${_dv_due_line#due=}"
    _dv_narration="${_dv_narration_line#narration=}"

    if [[ "${_dv_due}" != "true" ]]; then
        echo "${_dv_narration}"
        exit 0
    fi
    # --- The scheduled arguments: project.cfg [hooks]
    # deep_verify_scheduled_args, split as POSIX shell words, go to the hook
    # ahead of any words given after a bare --. ---
    _dv_sched_cfg="${_dv_project_root}/project.cfg"
    _dv_sched_raw=""
    [[ -f "${_dv_sched_cfg}" ]] && _dv_sched_raw="$(read_ini "${_dv_sched_cfg}" hooks deep_verify_scheduled_args "")"
    if [[ -n "${_dv_sched_raw//[[:space:]]/}" ]]; then
        _dv_sched_words_file="$(pgai_mktemp deep_verify_scheduled_args)"
        _dv_sched_err_file="$(pgai_mktemp deep_verify_scheduled_args_err)"
        if ! pp_run_ops pgai_agent_kanban.deep_verify.schedule --split-args "${_dv_sched_raw}" \
            >"${_dv_sched_words_file}" 2>"${_dv_sched_err_file}"; then
            _dv_sched_err="$(cat "${_dv_sched_err_file}")"
            rm -f "${_dv_sched_words_file}" "${_dv_sched_err_file}"
            # BLOCK-WORTHY: the configured scheduled arguments are not shell
            # words, so the hook cannot be given the arguments the project
            # asked for and is never run with guessed ones; nothing ran or
            # was recorded.
            pgai_emit_error_contract \
                "deep_verify.scheduled_args_unreadable" \
                "project '${_dv_project}': [hooks] deep_verify_scheduled_args in ${_dv_sched_cfg} cannot be split as shell words (${_dv_sched_err#schedule.py: }); the scheduled run did not start and nothing was recorded. Close the unbalanced quote (or escape the trailing backslash) on that line." \
                "grep -n deep_verify_scheduled_args $(printf '%q' "${_dv_sched_cfg}") && bash $(printf '%q' "${_DV_SCRIPT_DIR}/deep-verify.sh") --project $(printf '%q' "${_dv_project}") --scheduled --dry-run"
            # CENSUS-ANCHOR: deep-verify-07
            exit 1
        fi
        mapfile -d '' -t _dv_sched_words <"${_dv_sched_words_file}"
        rm -f "${_dv_sched_words_file}" "${_dv_sched_err_file}"
        _DV_HOOK_ARGS=(${_dv_sched_words[@]+"${_dv_sched_words[@]}"} ${_DV_HOOK_ARGS[@]+"${_DV_HOOK_ARGS[@]}"})
    fi

    # Due: the held resolution output comes first, as on any run.
    printf '%s\n' "${_dv_held_resolution}"
    echo "${_dv_narration}"
fi

_dv_version="unknown"
if [[ -f "${_DV_REPO_ROOT}/VERSION" ]]; then
    _dv_version="$(tr -d '[:space:]' < "${_DV_REPO_ROOT}/VERSION")"
elif git -C "${_DV_REPO_ROOT}" rev-parse --git-dir >/dev/null 2>&1; then
    # shellcheck source=lib/version_stamp.sh
    source "${_DV_LIB_DIR}/version_stamp.sh"
    _dv_version="$(git -C "${_DV_REPO_ROOT}" describe --tags --match "$(git_describe_tag_pattern "")" 2>/dev/null || echo unknown)"
fi
[[ -z "${_dv_version}" ]] && _dv_version="unknown"

_dv_commit="unknown"
if git -C "${_DV_REPO_ROOT}" rev-parse --git-dir >/dev/null 2>&1; then
    _dv_commit="$(git -C "${_DV_REPO_ROOT}" rev-parse --short HEAD 2>/dev/null || echo unknown)"
fi
[[ -z "${_dv_commit}" ]] && _dv_commit="unknown"

# --- The time limit: project.cfg [hooks] deep_verify_hook_timeout_seconds,
# a positive whole number; absent or blank takes the default, anything else
# warns and takes the default, so a hook is never unbounded. ---
_dv_timeout_default=3600
_dv_project_cfg="${_dv_project_root}/project.cfg"
_dv_timeout=""
[[ -f "${_dv_project_cfg}" ]] && _dv_timeout="$(read_ini "${_dv_project_cfg}" hooks deep_verify_hook_timeout_seconds "")"
if [[ ! "${_dv_timeout}" =~ ^0*[1-9][0-9]*$ ]]; then
    [[ -z "${_dv_timeout}" ]] \
        || echo "[deep-verify] WARNING: [hooks] deep_verify_hook_timeout_seconds = '${_dv_timeout}' in ${_dv_project_cfg} is not a positive whole number of seconds; using the default, ${_dv_timeout_default}s." >&2
    _dv_timeout="${_dv_timeout_default}"
fi
_dv_timeout="$((10#${_dv_timeout}))"

_dv_hook_command="$(printf '%q ' "${_dv_hook}" ${_DV_HOOK_ARGS[@]+"${_DV_HOOK_ARGS[@]}"})"
_dv_hook_command="${_dv_hook_command% }"

if argparse_has dry-run; then
    echo "deep-verify: dry-run: would run ${_dv_hook_command} in ${_DV_REPO_ROOT} (commit ${_dv_commit}) with a ${_dv_timeout}s time limit; nothing run, nothing recorded"
    exit 0
fi

# --- The python3 check, on its own ahead of the run's Python steps (the
# hook's runner, then its classifier): a python3 older than 3.12 gets the
# guard's python_version_guard.too_old refusal once, as the only error,
# before any log folder is made -- never a second refusal or the
# deep_verify.result_unreadable error below. ---
if ! pp_python_check pgai_agent_kanban.lib.bounded_run; then
    # BLOCK-WORTHY: the hook runs under, and is classified by, package Python
    # this python3 cannot run, so verification cannot run at all; the guard
    # printed its dual-channel refusal, no hook ran and nothing was recorded.
    # CENSUS-ANCHOR: deep-verify-08
    exit 1
fi

# --- A new log folder for this run under the project's logs/. ---
_dv_logs_root="${_dv_project_root}/logs/deep-verify"
_dv_log_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
_dv_log_dir="${_dv_logs_root}/${_dv_log_stamp}"
_dv_log_n=1
if mkdir -p -- "${_dv_logs_root}" 2>/dev/null; then
    until mkdir -- "${_dv_log_dir}" 2>/dev/null; do
        [[ -d "${_dv_log_dir}" ]] || break
        _dv_log_n=$((_dv_log_n + 1))
        _dv_log_dir="${_dv_logs_root}/${_dv_log_stamp}-${_dv_log_n}"
    done
fi
if [[ ! -d "${_dv_log_dir}" ]]; then
    # BLOCK-WORTHY: without its log folder the run has nowhere to keep the
    # hook's output a filed bug points at; nothing ran or was recorded.
    pgai_emit_error_contract \
        "deep_verify.log_dir_unwritable" \
        "project '${_dv_project}': could not create the deep-verify log folder ${_dv_log_dir}; the hook did not run and nothing was recorded." \
        "mkdir -p $(printf '%q' "${_dv_logs_root}") && bash $(printf '%q' "${_DV_SCRIPT_DIR}/deep-verify.sh") --project $(printf '%q' "${_dv_project}")"
    # CENSUS-ANCHOR: deep-verify-04
    exit 1
fi
_dv_output_file="${_dv_log_dir}/output.log"
_dv_result_json="${_dv_log_dir}/result.json"

# --- Run the hook at the commit under test, as the leader of its own process
# group under the time limit (pgai_agent_kanban.lib.bounded_run): past it the
# whole group gets SIGTERM, then SIGKILL, and the runner exits 124. The hook
# is over when its own process exits: the runner then exits, so a process the
# hook left behind holding its output holds neither tee nor sed. Its combined
# stdout and stderr are saved to the log folder and shown live with the
# release hooks' "[hook <name>]" prefix. The hook gets the caller's
# PYTHONPATH, not pp_run_ops'. ---
echo "deep-verify: running ${_dv_hook_command} for project '${_dv_project}' in ${_DV_REPO_ROOT} (commit ${_dv_commit}; time limit ${_dv_timeout}s; log ${_dv_log_dir})"
_dv_hook_env=(env -u PYTHONPATH ${PYTHONPATH+"PYTHONPATH=$PYTHONPATH"})
_dv_hook_started="${SECONDS}"
_dv_hook_rc=0
(
    cd "${_DV_REPO_ROOT}"
    PGAI_PROJECT_NAME="${_dv_project}" \
    PGAI_PROJECT_ROOT="${_dv_project_root}" \
    PGAI_DEV_TREE_PATH="${_DV_REPO_ROOT}" \
    PGAI_KANBAN_ROOT="${KANBAN_ROOT}" \
    PGAI_DEEP_VERIFY_VERSION="${_dv_version}" \
    PGAI_DEEP_VERIFY_COMMIT="${_dv_commit}" \
    PGAI_DEEP_VERIFY_LOG_DIR="${_dv_log_dir}" \
    pp_run_ops pgai_agent_kanban.lib.bounded_run --timeout-seconds "${_dv_timeout}" -- \
        "${_dv_hook_env[@]}" bash -c '"$0" "$@"' "${_dv_hook}" ${_DV_HOOK_ARGS[@]+"${_DV_HOOK_ARGS[@]}"} 2>&1 \
        | tee "${_dv_output_file}" | sed -u "s/^/[hook deep-verify] /"
    exit "${PIPESTATUS[0]}"
) || _dv_hook_rc=$?
_dv_hook_elapsed=$((SECONDS - _dv_hook_started))

# Exit 124 is the runner's timeout status; a hook that exits 124 on its own
# before the limit is an ordinary non-zero exit.
_dv_timed_out_args=()
if ((_dv_hook_rc == 124 && _dv_hook_elapsed >= _dv_timeout)); then
    _dv_timed_out_args=(--timed-out)
    echo "[deep-verify] WARNING: hook deep-verify did not finish within ${_dv_timeout}s ([hooks] deep_verify_hook_timeout_seconds); its process group was stopped" >&2
fi

# --- Read the result lines into one of four verdicts. ---
_dv_verdict=""
_dv_failed_checks=()
while IFS= read -r _dv_result_line; do
    case "${_dv_result_line}" in
        verdict=*) _dv_verdict="${_dv_result_line#verdict=}" ;;
        failed_check=*) _dv_failed_checks+=("${_dv_result_line#failed_check=}") ;;
    esac
done < <(pp_run_ops pgai_agent_kanban.deep_verify.hook_result --exit-code "${_dv_hook_rc}" \
    ${_dv_timed_out_args[@]+"${_dv_timed_out_args[@]}"} --timeout-seconds "${_dv_timeout}" \
    --json "${_dv_result_json}" "${_dv_output_file}")

_dv_exit=0
if [[ -z "${_dv_verdict}" ]]; then
    # BLOCK-WORTHY: the run's result could not be read, so verification did
    # not complete; the hook's output is kept and nothing was recorded.
    pgai_emit_error_contract \
        "deep_verify.result_unreadable" \
        "project '${_dv_project}': the deep-verify hook run (exit ${_dv_hook_rc}) could not be classified from ${_dv_output_file}; no record written and no bug filed." \
        "tail -n 20 $(printf '%q' "${_dv_output_file}") && bash $(printf '%q' "${_DV_SCRIPT_DIR}/deep-verify.sh") --project $(printf '%q' "${_dv_project}")"
    # CENSUS-ANCHOR: deep-verify-05
    exit 1
fi

# --- Record the run in the project's ledger. ---
if ! deep_verify_ledger_write_hook_run "${_dv_project}" "${_dv_version}" "${_dv_commit}" \
    "${_dv_hook}" "${_dv_hook_source}" "${_dv_result_json}" ${_DV_HOOK_ARGS[@]+"${_DV_HOOK_ARGS[@]}"}; then
    echo "deep-verify: WARNING: the ${_dv_verdict} run for project '${_dv_project}' was not recorded in $(deep_verify_ledger_path "${_dv_project}"); its result is in ${_dv_result_json}" >&2
    _dv_exit=1
fi

echo "deep-verify: project=${_dv_project} version=${_dv_version} commit=${_dv_commit} verdict=${_dv_verdict} hook=${_dv_hook} (source: ${_dv_hook_source}) log=${_dv_log_dir}"

# --- One bug per failed check, or a citation of the live bug that already
# names it. Filing touches the project's bugs/ folder only -- never
# release-state.md, a task, a queue or a HALT file -- so a run while an RC is
# open leaves that RC alone. A passing check files and closes nothing. ---
for _dv_check_line in ${_dv_failed_checks[@]+"${_dv_failed_checks[@]}"}; do
    # Tab-separated name, reason and log path; the reason or log may be empty.
    _dv_check="${_dv_check_line%%$'\t'*}"
    _dv_check_rest="${_dv_check_line#*$'\t'}"
    _dv_reason="${_dv_check_rest%%$'\t'*}"
    _dv_check_log="${_dv_check_rest#*$'\t'}"
    _dv_bug_outcome="" _dv_bug_id="" _dv_bug_path=""
    while IFS= read -r _dv_bug_line; do
        case "${_dv_bug_line}" in
            outcome=*) _dv_bug_outcome="${_dv_bug_line#outcome=}" ;;
            bug_id=*) _dv_bug_id="${_dv_bug_line#bug_id=}" ;;
            bug_path=*) _dv_bug_path="${_dv_bug_line#bug_path=}" ;;
        esac
    done < <(deep_verify_bug_filer_file_check "${_dv_project}" "${_dv_version}" "${_dv_commit}" \
        "${_dv_hook}" "${_dv_hook_source}" "${_dv_log_dir}" "${_dv_check}" "${_dv_reason}" "${_dv_check_log}" \
        ${_DV_HOOK_ARGS[@]+"${_DV_HOOK_ARGS[@]}"})
    case "${_dv_bug_outcome}" in
        duplicate) echo "deep-verify: citing existing ${_dv_bug_id} for check '${_dv_check}' (no duplicate filed)" ;;
        filed) echo "deep-verify: filed ${_dv_bug_id} (${_dv_bug_path}) for check '${_dv_check}'" ;;
        *) echo "deep-verify: WARNING: the bug filer produced no outcome for check '${_dv_check}' (project=${_dv_project}, commit=${_dv_commit}); the hook output is in ${_dv_output_file}" >&2 ;;
    esac
done

case "${_dv_verdict}" in
    failed | timed-out) _dv_exit=1 ;;
esac
exit "${_dv_exit}"
