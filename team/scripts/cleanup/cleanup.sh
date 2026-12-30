#!/usr/bin/env bash
# cleanup.sh
# Standalone cleanup script for the pgai-agent-kanban system.
# Designed for cron invocation. Bash, no LLM involvement; ## section reads
# run the python3 section reader through lib/md_field.sh.
#
# Actions (full run, default):
#   0. Purge trivial logs (small AND old) from $KANBAN_ROOT/logs/agents/
#   1. Delete log files older than PGAI_CLEANUP_RETENTION_DAYS from PGAI_LOGS_DIR
#   2. Report DONE/WONT-DO task folders older than N days in PGAI_TASKS_DIR.
#      Task folders are never deleted: finished tasks, bugs, priorities and
#      shipped requirements leave the live project only through the archive
#      run (scripts/archive.sh, also run after each release), which moves
#      them to $KANBAN_ROOT/archive/<project>/ with a ledger row and can
#      restore them. Nothing in that archive is deleted by cleanup.
#   2b. Delete task-liveness records ($KANBAN_ROOT/locks/task-liveness/)
#      whose task folder exists in no registered project (the task was
#      archived or deleted). A record whose task folder exists anywhere, or
#      whose agent is still alive, is kept; the record of a finished task
#      that still has its folder is removed by the wake's reconcile pass,
#      not here. When the project list or any project's tasks directory
#      cannot be resolved, no record is deleted. The directory is
#      kanban-wide, so in a run over every project the first run does the
#      work.
#   2c. Remove the bookkeeping of projects projects.cfg does not register
#      (pgai_agent_kanban.cleanup.unregistered): wake-batch records and
#      locks (project read from their op), lock-starvation counts,
#      overwatch, overwatch-runaway and operator-inbox locks (the last in
#      locks/ and in projects/<p>/locks/), task-liveness records of tasks
#      only an unregistered project holds, wake-idle and wake-halt stamps,
#      repo-wake locks no registered project resolves to, and the
#      project's temp subtree once nothing in it changed for a day. A temp
#      subtree goes only when its owner marker (.kanban-root) names this
#      kanban root: one whose marker names another root -- another install
#      sharing the temp root -- or that has no marker is kept, one line
#      saying so (for an unmarked one, with the command that removes it by
#      hand). A lock goes only when a non-blocking flock on it is granted;
#      a held one is kept and logged with its holder. One line per item
#      removed or kept; the items removed count toward the result line.
#      Nothing of a registered project, no install-wide record and nothing
#      else in a project folder is touched, and with projects.cfg
#      unreadable or empty nothing is removed. Kanban-wide: a run without
#      --project sweeps once, in its first per-project run.
#   3. (none: requirements are archived by scripts/archive.sh, which also
#      folds any projects/<p>/tasks/archive/requirements/ left by older
#      installs into $KANBAN_ROOT/archive/<project>/)
#   4. Rotate per-project debug logs whose mtime is from a previous UTC date,
#      then delete archived debug logs (logs/*/archive/, kanban-wide and per
#      project) older than PGAI_CLEANUP_RETENTION_DAYS, with the kanban-wide
#      logs/cleanup-*.log and logs/purge-*.log past the same age
#      (purge_log_archives, lib/purge-helpers.sh)
#   5. Archive briefs older than N days from PGAI_BRIEFS_DIR
#   6. Temp purge of PGAI_AGENT_KANBAN_TEMP_DIR (framework temp space), per
#      project and by age (lib/temp_purge.sh, temp_purge_sweep). First it
#      ends the private tmux servers killed test runs left running: a
#      server on a pgai-test-<pid>-<hex> socket whose <pid> is no live
#      process, in the user's tmux directory ($TMUX_TMPDIR/tmux-<uid>, /tmp
#      when unset) or a per-test tmux directory (tmx-*/tmux-<uid> under
#      /tmp/pgai_kanban_tmp, or PGAI_TEST_TMUX_ROOT), is ended and its
#      socket removed once older than the age rule (default 1 day). A
#      server's age is the age of its socket file's modification time,
#      which tmux sets when the server starts. A younger one, one whose
#      <pid> is live and any server under another name are kept; each
#      server ended (or, with --dry-run, that would be) is named in the
#      log; this runs whatever lock is held, and its failure never changes
#      the exit status. Then each registered project's subtree (PP_TEMP_DIR, default
#      <temp root>/projects/<name>) is swept unless that project's chain
#      lock (locks/repo-wake-<id>.lock) is held, which skips that subtree
#      alone; the install-wide entries are swept only when no lock under
#      locks/ is held. What goes is planned by
#      pgai_agent_kanban.cleanup.temp_plan from the temp name list
#      (pgai_agent_kanban/lib/temp_names.py): a listed name once older than
#      its age rule (default 1 day), a container's entries (worktrees/,
#      wakeup/, token_capture/, detached/, test-runs/) by that container's rule, agent
#      scratch (an unlisted name in a project subtree) once older than
#      [cleanup] scratch_max_days. Unlisted install-wide names, provider
#      session folders, keep names (api, doc, projects), a WORKING, BLOCKED or
#      TESTING task's worktree, a live detached job and the operator stop
#      file are kept. A directory is removed only after the processes
#      running in it are stopped. One summary line names what was removed,
#      each skipped subtree with the op its lock holder recorded, and
#      whether the install-wide entries were swept. Seven skipped
#      install-wide sweeps in a row, counted across cleanup.sh and
#      cleanup_logs.sh runs (cleanup_logs.sh runs --temp-only daily), write
#      one operator inbox entry to the project whose lock was held last
#      (pgai_agent_kanban.cleanup.skip_streak); a completed sweep resets
#      the count. Nothing waits on the entry, and it never changes the
#      run's exit status
#   6b. Remove the project's code-graph root caches
#      (projects/<p>/codegraph/roots/<hash>/ and their index.tsv lines)
#      whose recorded root path no longer exists; a cache whose root
#      exists, the dev tree's own included, is kept
#   7. Write a summary log to PGAI_LOGS_DIR/cleanup-YYYYMMDD-HHMMSS.log
#
# Cadence: Safe to run from cron or pseudocron at any interval (hourly,
# weekly). Every step acts by age or after a lock probe, so a run with
# nothing due removes nothing; each full run writes one summary log, and
# Step 1 deletes those past PGAI_CLEANUP_RETENTION_DAYS.
#
# With --trivial-only:
#   Runs ONLY Step 0 (trivial-log purge) and exits. Intended for daily cron
#   invocation to keep batch-log directories from accumulating thousands of
#   near-empty wake-script logs.
#
# With --temp-only:
#   Runs ONLY the temp purge (Step 6) and exits: the same sweep, with the
#   same decisions, as a full run's Step 6. Safe to run at any time; does
#   NOT touch logs, task folders, archives, or any non-temp path. The temp
#   root and the project subtrees themselves are never removed, only
#   entries inside them. Each project's chain lock is probed (non-blocking,
#   released at once) right before its subtree is swept; the purge never
#   holds a chain lock while it sweeps and never releases or takes over a
#   lock another process holds. The operator stop file -- the one the wake
#   checks, wherever it sits, and <temp root>/wakeup/stop -- is kept while
#   the rest of its entry is purged.
#   A directory is removed only after every process whose working directory
#   is inside it has been stopped (SIGTERM, then SIGKILL after
#   KILL_GRACE_SECONDS, default 30); each is logged with its pid and command.
#   One attached to a terminal (an operator's shell) is never signalled: its
#   directory is kept, with a log line saying so. The same holds for Step 6.
#
# Without a project (no --project and PGAI_PROJECT_NAME unset or empty):
#   Runs once per project registered in projects.cfg, in projects.cfg
#   priority order, by re-invoking this script as `cleanup.sh --project <p>`
#   with the same --dry-run / --trivial-only / --temp-only flags. Each
#   per-project run is exactly the single-project run described above, with
#   its own summary log. One result line per project is printed; a failing
#   project does not stop the remaining ones. The exit status is 0 when every
#   per-project run succeeded (or no project is registered) and otherwise the
#   exit status of the first per-project run that failed. This is the mode
#   the bare weekly cron line uses.
#   --trivial-only and --temp-only iterate the same way. The trivial-log
#   purge is framework-wide (batch logs under $KANBAN_ROOT/logs/agents/), so
#   the first project's run does the work and later runs find nothing left
#   to remove. The temp purge covers every registered project's subtree and
#   the install-wide entries in one sweep, run once per project-less
#   invocation: the first per-project run that reaches it sweeps, and the
#   later ones log that this run's sweep already ran.
#
# Result line:
#   A completed run ends with one "[<time>] cleanup: result: <text>" line
#   (lib/cleanup_result.sh): "nothing to do", "cleaned <N>" items deleted,
#   rotated, archived or purged, "would clean <N>" under --dry-run, or, without
#   a project, "<F> of <P> failed" when a per-project run failed. Without a
#   project the per-project runs' counts are summed into the last line. The
#   schedule window's cleanup row (scripts/dashboard/status-band.sh) shows it.
#
# Usage:
#   cleanup.sh [--project <name>] [--dry-run] [--trivial-only] [--temp-only] [--kanban-root DIR]
#   cleanup.sh --help
#
# Options:
#   --project <name>  Clean only this project. When omitted (and
#                     PGAI_PROJECT_NAME is unset or empty), run once per
#                     project registered in projects.cfg
#   --dry-run         Preview actions without making any changes
#   --trivial-only    Run only the trivial-log purge (Step 0) and exit
#   --temp-only       Run only the framework temp-dir purge (Step 6, leftover
#                     test tmux servers included) and exit
#   --kanban-root DIR Kanban root to act on (--kanban-root=DIR too), anywhere
#                     on the command line; it wins over the root variables.
#                     lib/env_bootstrap.sh resolves it; the parser below only
#                     steps over it.
#   --help            Print this usage message and exit 0. Short-circuits
#                     before the kanban root is resolved and before any
#                     filesystem action — no logs, archives, or temp purge
#                     run — so it answers with no root resolvable.
#
# Configuration (kanban.cfg [cleanup], or the environment, which wins):
#   PGAI_CLEANUP_RETENTION_DAYS        Days to retain logs (default: 30).
#                                      kanban.cfg [cleanup] retention_days; the
#                                      deprecated [paths] cleanup_retention_days
#                                      is used when that key is absent, with one
#                                      warning per run.
#   PGAI_CLEANUP_TASK_RETENTION_DAYS   Age in days past which Step 2 counts a terminal task
#                                      folder in its report (default: 7). No folder is
#                                      deleted at any age. Independent of log retention.
#                                      kanban.cfg [cleanup] task_retention_days.
#   PGAI_CLEANUP_TRIVIAL_LOG_BYTES     Byte threshold for "trivial" logs (default: 1700).
#                                      kanban.cfg [cleanup] trivial_log_bytes.
#                                      Logs SMALLER than this value are eligible for
#                                      aggressive purge when also older than the hours
#                                      threshold below.
#   PGAI_CLEANUP_TRIVIAL_LOG_HOURS     Age threshold in hours for trivial purge (default: 6).
#                                      kanban.cfg [cleanup] trivial_log_hours.
#                                      Only logs OLDER than this many hours are purged.
#                                      Two-tier model: trivial (small+old) purged daily;
#                                      substantive logs kept for PGAI_CLEANUP_RETENTION_DAYS.
#   PGAI_CLEANUP_SCRATCH_MAX_DAYS      Days after which the temp purge removes agent
#                                      scratch -- an entry of a project subtree the temp
#                                      name list does not hold (default: 7; 0 keeps it).
#                                      kanban.cfg [cleanup] scratch_max_days.
#   PGAI_LOGS_DIR                      Directory for log files
#   PGAI_TASKS_DIR                Directory for task folders
#   PGAI_BRIEFS_DIR               Directory for PM briefs
#   PGAI_ARCHIVE_DIR              Destination root for archived briefs (Step 5)
#   PGAI_AGENT_KANBAN_ROOT_PATH  Kanban root. When neither it nor KANBAN_ROOT is set,
#                                 lib/env_bootstrap.sh finds the root this script is
#                                 installed in and sources its shell-env; with no
#                                 root resolvable the run stops with that file's
#                                 error before any step, deleting nothing (--help
#                                 still prints its usage and exits 0).
#   KANBAN_ROOT                  Kanban root read directly by lib/project_paths.sh.
#                                 Used when PGAI_AGENT_KANBAN_ROOT_PATH is unset; when
#                                 both are set and differ, PGAI_AGENT_KANBAN_ROOT_PATH
#                                 wins (one stderr line names both) and KANBAN_ROOT is
#                                 set to it before any step, so a single override
#                                 always sandboxes the whole run.
#   PGAI_AGENT_KANBAN_TEMP_DIR          Framework temp directory to purge (canonical override)
#                                       (resolved via temp.sh resolver; see temp.sh for fallback)
#
# Config file sourcing order (lowest to highest precedence):
#   1. $HOME/.pgairc (user-wide, if present)
#   2. $PGAI_AGENT_KANBAN_ROOT_PATH/config.cfg (per-install, if present)
#   3. Environment variables already set in the calling shell
#
# Exit codes:
#   0 = success
#   1 = error (archive dir not writable, no kanban root resolvable,
#       python3 on PATH older than 3.12, etc.)
#   Without a project, the exit status of the first failing per-project run.

# ---------------------------------------------------------------------------
# Argument parsing: before the root bootstrap, so --help and a bad argument
# answer without a kanban root. Parsing needs nothing but bash, basename and
# lib/kanban_root_option.sh.
# ---------------------------------------------------------------------------
# shellcheck source=../lib/kanban_root_option.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/kanban_root_option.sh"
# A --kanban-root with no directory after it (nothing, an empty word, or a
# word starting with `-`, in either form) is refused before any other
# argument is read, so `--kanban-root --dry-run` never takes --dry-run as the
# root and never loses the operator's dry-run intent.
# BLOCK-WORTHY (docs/blocking-site-census.md): the operator meant to name a
# root and named none; running on another root, or without --dry-run, could
# delete from an install the operator did not mean.
if kanban_root_option_problem "$@"; then
  echo "ERROR: --kanban-root requires a directory" >&2
  echo "Usage: $(basename "$0") [--project <name>] [--dry-run] [--trivial-only] [--temp-only] [--kanban-root DIR]" >&2
  kanban_root_option_refuse "$0" "$@"
  # CENSUS-ANCHOR: cleanup-kanban-root-value-01
  exit 1
fi
DRY_RUN=false
TRIVIAL_ONLY=false
TEMP_ONLY=false
HELP=false
_CLEANUP_PROJECT_ARG=""
_args=("$@")
_ai=0
while [[ $_ai -lt ${#_args[@]} ]]; do
  arg="${_args[$_ai]}"
  case "$arg" in
    --help|-h)
      HELP=true
      ;;
    --dry-run)
      DRY_RUN=true
      ;;
    --trivial-only)
      TRIVIAL_ONLY=true
      ;;
    --temp-only)
      TEMP_ONLY=true
      ;;
    --kanban-root)
      # The root option: lib/env_bootstrap.sh, sourced below at the top
      # level where "$@" is still the operator's own list, resolves the root
      # from it. The check above has already refused one with no directory
      # after it, so the parser only steps over it and its value.
      _ai=$(( _ai + 1 ))
      ;;
    --kanban-root=?*)
      ;;
    --project)
      _next=$(( _ai + 1 ))
      if [[ $_next -ge ${#_args[@]} ]] || [[ -z "${_args[$_next]:-}" ]]; then
        echo "ERROR: --project requires a project name" >&2
        echo "Usage: $(basename "$0") [--project <name>] [--dry-run] [--trivial-only] [--temp-only]" >&2
        exit 1
      fi
      _CLEANUP_PROJECT_ARG="${_args[$_next]}"
      _ai=$(( _ai + 1 ))
      ;;
    *)
      echo "ERROR: unknown argument: $arg" >&2
      echo "Usage: $(basename "$0") [--project <name>] [--dry-run] [--trivial-only] [--temp-only]" >&2
      exit 1
      ;;
  esac
  _ai=$(( _ai + 1 ))
done
unset _args _ai _next arg
# The config files sourced below (~/.pgairc, the operator user config) run in
# this shell; read-only flags keep a file that happens to assign one of these
# names from overriding what the command line asked for.
readonly DRY_RUN TRIVIAL_ONLY TEMP_ONLY HELP _CLEANUP_PROJECT_ARG

# ---------------------------------------------------------------------------
# --help short-circuit: print usage and exit BEFORE any filesystem action.
# Deliberately placed ahead of the root bootstrap, config sourcing, project
# resolution, path/tunable defaults and log-directory creation, so --help
# prints in full and exits 0 whether or not a kanban root resolves, and never
# deletes, archives, purges, or writes a summary log — it only needs to know
# which flags this script accepts, not which root or project it would
# otherwise run against.
# ---------------------------------------------------------------------------
if [[ "$HELP" == "true" ]]; then
  cat <<EOF
Usage: $(basename "$0") [--project <name>] [--dry-run] [--trivial-only] [--temp-only] [--kanban-root DIR]
       $(basename "$0") --help

Options:
  --project <name>  Clean only this project. When omitted (and
                    PGAI_PROJECT_NAME is unset or empty), run once per
                    project registered in projects.cfg -- see below
  --dry-run         Preview actions without making any changes
  --trivial-only    Run only the trivial-log purge (Step 0) and exit
  --temp-only       Run only the framework temp-dir purge (Step 6, leftover
                    test tmux servers included) and exit
  --kanban-root DIR Kanban root to act on, anywhere on the command line
                    (default: \$PGAI_AGENT_KANBAN_ROOT_PATH, else this
                    install's shell-env)
  --help            Print this usage message and exit 0 (no filesystem action)

What a full run does (per project):
  Step 0  delete trivial batch logs (small and old) from logs/agents/
  Step 1  delete log files older than the log retention (default 30 days)
  Step 2  report DONE/WONT-DO task folders older than the task retention
          (default 7 days); task folders are never deleted, at any age
  Step 2b delete task-liveness records (locks/task-liveness/) whose task
          folder exists in no registered project (archived or deleted);
          a record whose task exists or whose agent is alive is kept, and
          none is deleted when a project's tasks directory cannot be read
  Step 2c remove bookkeeping naming a project projects.cfg does not
          register: wake-batch records and locks (project read from their
          op), lock-starvation counts, overwatch, overwatch-runaway and
          operator-inbox locks, task-liveness records, wake-idle and
          wake-halt stamps, repo-wake locks no registered project resolves
          to, and its temp subtree once unchanged for a day when the
          subtree's owner marker (.kanban-root) names this kanban root --
          one another install's marker names, or with no marker, is kept;
          a lock goes only when a non-blocking flock on it is granted, a
          held one is kept; one line per item removed or kept, and the
          items removed count toward the result line
  Step 4  rotate debug logs from a previous UTC day into logs/debug/archive/,
          then delete archived debug logs (kanban-wide and per project) and
          the kanban-wide logs/cleanup-*.log and logs/purge-*.log older than
          the log retention (default 30 days)
  Step 5  move briefs older than the log retention into the briefs archive
  Step 6  temp purge, per project and by age. First it ends each private
          tmux server a killed test run left running -- one on a
          pgai-test-<pid>-<hex> socket whose <pid> is no live process --
          once older than the age rule (default 1 day), and removes its
          socket; a server's age is the age of its socket file's
          modification time, which tmux sets when the server starts. A
          younger one, one whose <pid> is live and any server under another
          name are kept; each server ended (with --dry-run: that would be)
          is named in the output. Then each registered project's
          temp subtree is swept unless that project's chain lock is held
          (that subtree alone is skipped); the install-wide entries are
          swept only when no lock under locks/ is held. A listed temp name
          goes once older than its age rule (default 1 day), agent scratch
          in a project subtree once older than [cleanup] scratch_max_days
          (default 7; 0 keeps it); unlisted install-wide names, provider
          session folders, a WORKING, BLOCKED or TESTING task's worktree,
          a live detached job and the operator stop file are kept. A
          directory is removed only after every process running in it is
          stopped (each one logged with its pid and command); one held by
          a terminal is kept. One summary line names what was removed and
          what was skipped, with the op of each held lock. Seven skipped
          install-wide sweeps in a row (cleanup_logs.sh retries the sweep
          daily) write one operator inbox entry to the project whose lock
          was held last; a completed sweep resets the count
  Step 6b remove code-graph root caches (codegraph/roots/) whose recorded
          root path no longer exists; a cache whose root exists is kept
  Finished tasks, bugs, priorities and shipped requirements leave the live
  project only through scripts/archive.sh (also run after each release),
  which moves them to archive/<project>/ and can restore them; cleanup never
  deletes anything there. (There is no Step 3: archive.sh archives shipped
  requirements and folds any older projects/<p>/tasks/archive/requirements/
  into archive/<project>/.)

Without a project:
  The run repeats once per project registered in projects.cfg, in priority
  order, as '$(basename "$0") --project <p>' with the same flags. One result
  line is printed per project, and a failing project does not stop the rest.
  Exit status is 0 when every project succeeded (or none is registered),
  otherwise the exit status of the first project run that failed.
  --trivial-only and --temp-only repeat per project too. The trivial-log
  purge and Step 2b are framework-wide, so the first project's run does the
  work and later runs find nothing left to remove. Step 2c and the temp purge
  sweep once per run: the first project's run sweeps (the temp purge every
  project's subtree and the install-wide entries), and the later ones say
  it already ran.
EOF
  exit 0
fi

# ---------------------------------------------------------------------------
# Bootstrap: resolve kanban root and source config files BEFORE strict mode.
# User config files may contain unset variable refs or interactive checks that
# would trip set -euo pipefail.
# ---------------------------------------------------------------------------

# The shared prelude resolves the root in its one stated order
# (--kanban-root DIR from the operator's arguments, else
# PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT, else the shell-env of the
# install this script lives in, <root>/scripts/cleanup/) and re-exports a
# KANBAN_ROOT that differs, so every step below acts on one root. It prints
# its own error and the run stops when no root resolves.
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=../lib/env_bootstrap.sh
# BLOCK-WORTHY (docs/blocking-site-census.md): no kanban root resolves, so
# there is nothing to clean; env_bootstrap.sh printed its own refusal.
# CENSUS-ANCHOR: cleanup-root-unresolved-01
source "${_SCRIPT_DIR}/../lib/env_bootstrap.sh" || exit 1
TEAM_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"

# Source project_paths lib for pp_* helpers and temp lib for pgai_temp_* helpers
# shellcheck source=lib/project_paths.sh
source "${_SCRIPT_DIR}/../lib/project_paths.sh"
# shellcheck source=lib/temp.sh
source "${_SCRIPT_DIR}/../lib/temp.sh"
# shellcheck source=lib/projects.sh
source "${_SCRIPT_DIR}/../lib/projects.sh"
# shellcheck source=lib/dev_tree.sh
source "${_SCRIPT_DIR}/../lib/dev_tree.sh"
# shellcheck source=lib/temp_purge.sh
source "${_SCRIPT_DIR}/../lib/temp_purge.sh"
# The run's closing "cleanup: result: ..." line and its item tally.
# shellcheck source=lib/cleanup_result.sh
source "${_SCRIPT_DIR}/../lib/cleanup_result.sh"
# shellcheck source=lib/md_field.sh
source "${_SCRIPT_DIR}/../lib/md_field.sh"
# shellcheck source=lib/config_loader.sh
source "${_SCRIPT_DIR}/../lib/config_loader.sh"
# Step 6b runs the code-graph cache sweep through pp_run_ops.
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/../lib/pp_run_ops.sh"
# Step 2b reads task-liveness records through the wake's own primitives
# (task_liveness_record_path, task_liveness_is_alive).
# shellcheck source=lib/lock_provenance.sh
source "${_SCRIPT_DIR}/../lib/lock_provenance.sh"
# shellcheck source=lib/wake_task_state.sh
source "${_SCRIPT_DIR}/../lib/wake_task_state.sh"
# shellcheck source=lib/python_version_guard.sh
source "${_SCRIPT_DIR}/../lib/python_version_guard.sh"
# Step 4 deletes aged debug-log archives through purge_log_archives.
# shellcheck source=lib/purge-helpers.sh
source "${_SCRIPT_DIR}/../lib/purge-helpers.sh"
unset _SCRIPT_DIR

# Source user-wide config first (lowest precedence among files)
[[ -f "$HOME/.pgairc" ]] && source "$HOME/.pgairc"

# Operator user config, then kanban.cfg [chain] pm_mode (config_loader.sh,
# sourced above).
config_startup_prelude "$TEAM_ROOT"

# Python 3.12+ check, after the operator's config files (they may set PATH)
# and before the first Python call (the dev-tree lookup just below). The
# python3 it runs is the first on the PATH those files and the root's
# shell-env (sourced by env_bootstrap.sh above) leave: one they put first,
# else, under cron, the one the crontab PATH line reaches first.
if ! pgai_python_version_check; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): every step reads state
  # through package Python; an older interpreter fails each one on 3.12
  # syntax part-way through a deleting run, so the guard's FATAL line,
  # dual-channel refusal and operator-inbox entry, and a non-zero exit
  # before any step instead.
  # CENSUS-ANCHOR: cleanup-python-version-01
  exit 1
fi
# The [cleanup] tunables are resolved after root reconciliation below, so
# they are read from the same root every other step uses.
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"
# Classification (a): cleanup purges logs, task folders, archives, briefs, and
# temp dirs under $KANBAN_ROOT; it does not access any project dev tree.
# Global require_dev_tree removed (D5).

# ---------------------------------------------------------------------------
# Strict mode — enable AFTER sourcing config files
# ---------------------------------------------------------------------------
set -euo pipefail

# ---------------------------------------------------------------------------
# Root: KANBAN_ROOT (required by lib/project_paths.sh's pp_* helpers, sourced
# above) governs every destructive step below (1-6) and the summary log's
# own write path; TEAM_ROOT governs the Step 0 existence guard and the
# optional kanban.cfg lookup. env_bootstrap.sh (top of this script) settled
# one root and brought a set KANBAN_ROOT into line with it; an unset one is
# derived here, so a single override sandboxes every step.
# ---------------------------------------------------------------------------
export KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH"

# ---------------------------------------------------------------------------
# [cleanup] tunables: retention_days, trivial_log_bytes, trivial_log_hours,
# task_retention_days and scratch_max_days
# from the reconciled root's kanban.cfg, an environment value winning over
# the cfg (config_cleanup_tunables in lib/config_loader.sh). Resolved and
# exported here, ahead of the project-less fan-out below, so each
# per-project child inherits the values and a deprecated
# [paths] cleanup_retention_days is narrated once per run, not once per
# project.
# ---------------------------------------------------------------------------
config_cleanup_tunables "$TEAM_ROOT/kanban.cfg"

# ---------------------------------------------------------------------------
# Project-less invocation: run once per registered project.
# Resolution order for the target project: --project flag, then
# $PGAI_PROJECT_NAME. When neither names a project -- the bare cron line --
# this script re-invokes itself as `cleanup.sh --project <p>` for every
# project projects_cfg_list returns (projects.cfg priority order), passing
# the same --dry-run / --trivial-only / --temp-only flags, so each
# per-project run is exactly the single-project run below. There is still
# no fallback to just the first registered project.
#
# Each child runs in its own process so one project's failure (set -e,
# a preflight refusal, an export-mismatch refusal) cannot abort the
# remaining projects. The child prints its own error; this loop only
# records which project failed and propagates the first failing child's
# exit status, so it adds no refusal site of its own.
# ---------------------------------------------------------------------------
_CLEANUP_PROJECT="${_CLEANUP_PROJECT_ARG:-${PGAI_PROJECT_NAME:-}}"
if [[ -z "$_CLEANUP_PROJECT" ]]; then
  # Fail closed the same way the --project path does when neither root
  # variable is set: _pp_kanban_root prints the error and returns non-zero,
  # which ends the script under set -e. Without this, projects_cfg_path
  # could read the projects.cfg of a root no caller named.
  _pp_kanban_root >/dev/null

  _each_flags=()
  [[ "$DRY_RUN" == "true" ]] && _each_flags+=(--dry-run)
  [[ "$TRIVIAL_ONLY" == "true" ]] && _each_flags+=(--trivial-only)
  [[ "$TEMP_ONLY" == "true" ]] && _each_flags+=(--temp-only)
  _each_self="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)/$(basename "${BASH_SOURCE[0]}")"

  # projects_cfg_list fails when projects.cfg is missing or registers no
  # project. With nothing registered there is nothing to clean, so that is
  # a logged no-op, not a failure; its own stderr error is replaced by the
  # single line below so the cron log does not read as a failed run.
  _each_list="$(projects_cfg_list 2>/dev/null)" || _each_list=""
  if [[ -z "$_each_list" ]]; then
    echo "[$(date -Iseconds)] cleanup: no --project given and no project registered in $(projects_cfg_path); nothing to clean (register one with scripts/create-project.sh or scripts/add-project.sh)"
    exit 0
  fi

  _each_count="$(grep -c . <<< "$_each_list")"
  echo "[$(date -Iseconds)] cleanup: no --project given; running once per registered project (${_each_count}): $(tr '\n' ' ' <<< "$_each_list" | sed 's/ *$//')"

  # One temp purge per project-less run: the record file names the project
  # whose run swept (run_temp_sweep, below); a child finding it written
  # leaves the temp tree alone. Without the record (the temp root is
  # missing, so there is nothing to sweep) each child decides on its own.
  _PGAI_CLEANUP_TEMP_SWEEP_RECORD=""
  if [[ "$TRIVIAL_ONLY" == "false" ]]; then
    _PGAI_CLEANUP_TEMP_SWEEP_RECORD="$(pgai_mktemp cleanup-temp-sweep 2>/dev/null)" || _PGAI_CLEANUP_TEMP_SWEEP_RECORD=""
  fi
  export _PGAI_CLEANUP_TEMP_SWEEP_RECORD
  # The same for Step 2c, the unregistered-project sweep, so each item it
  # keeps is reported once per run (sweep_unregistered_projects, below).
  _PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD=""
  if [[ "$TRIVIAL_ONLY" == "false" && "$TEMP_ONLY" == "false" ]]; then
    _PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD="$(pgai_mktemp cleanup-unregistered-sweep 2>/dev/null)" \
      || _PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD=""
  fi
  export _PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD

  # The per-project runs add their item counts to this run's own tally
  # (lib/cleanup_result.sh); the sum is this run's result line, and is
  # added in turn to the tally of a run this one is inside (cleanup_logs.sh).
  _each_outer_tally="${_PGAI_CLEANUP_RESULT_TALLY:-}"
  _PGAI_CLEANUP_RESULT_TALLY="$(pgai_mktemp cleanup-result-tally 2>/dev/null)" || _PGAI_CLEANUP_RESULT_TALLY=""
  export _PGAI_CLEANUP_RESULT_TALLY
  trap 'rm -f -- ${_PGAI_CLEANUP_TEMP_SWEEP_RECORD:+"$_PGAI_CLEANUP_TEMP_SWEEP_RECORD"} ${_PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD:+"$_PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD"} ${_PGAI_CLEANUP_RESULT_TALLY:+"$_PGAI_CLEANUP_RESULT_TALLY"}' EXIT

  _each_rc_overall=0
  _each_ok=0
  _each_failed=0
  while IFS= read -r _each_proj; do
    [[ -n "$_each_proj" ]] || continue
    _each_rc=0
    # Child stdin is detached so a child can never consume the project
    # list this loop is reading.
    "${BASH:-bash}" "$_each_self" --project "$_each_proj" \
        ${_each_flags[@]+"${_each_flags[@]}"} < /dev/null || _each_rc=$?
    if [[ "$_each_rc" -eq 0 ]]; then
      _each_ok=$(( _each_ok + 1 ))
      echo "[$(date -Iseconds)] cleanup: project '${_each_proj}': ok"
    else
      _each_failed=$(( _each_failed + 1 ))
      [[ "$_each_rc_overall" -eq 0 ]] && _each_rc_overall="$_each_rc"
      echo "[$(date -Iseconds)] cleanup: project '${_each_proj}': FAILED (exit ${_each_rc}); see the error above"
    fi
  done <<< "$_each_list"

  echo "[$(date -Iseconds)] cleanup: per-project runs complete: ${_each_ok} ok, ${_each_failed} failed"
  _each_total="$(cleanup_result_tally_sum "$_PGAI_CLEANUP_RESULT_TALLY")"
  if (( _each_failed > 0 )); then
    _each_result="${_each_failed} of $(( _each_ok + _each_failed )) failed"
  else
    _each_result="$(cleanup_result_text "$_each_total" "$DRY_RUN")"
  fi
  _PGAI_CLEANUP_RESULT_TALLY="$_each_outer_tally" cleanup_result_tally_add "$_each_total"
  echo "[$(date -Iseconds)] cleanup: result: ${_each_result}"
  exit "$_each_rc_overall"
fi

# ---------------------------------------------------------------------------
# Paths and tunables. PGAI_CLEANUP_RETENTION_DAYS, _TRIVIAL_LOG_BYTES,
# _TRIVIAL_LOG_HOURS and _TASK_RETENTION_DAYS were resolved from kanban.cfg
# [cleanup] above. PGAI_CLEANUP_TASK_RETENTION_DAYS is the age past which
# Step 2 counts a terminal task folder in its report; task folders are
# never deleted at any age.
# ---------------------------------------------------------------------------
# Trivial-log purge thresholds (two-tier retention model).
# A log is "trivial" if it is SMALLER than PGAI_CLEANUP_TRIVIAL_LOG_BYTES bytes
# AND OLDER than PGAI_CLEANUP_TRIVIAL_LOG_HOURS hours. These logs are purged
# aggressively (Step 0 / --trivial-only) to prevent cron-driven accumulation.
# Substantive logs (>= threshold size) are kept for PGAI_CLEANUP_RETENTION_DAYS.

# --- Resolve paths for the target project ---
# _CLEANUP_PROJECT is non-empty here: the project-less case above re-invoked
# this script once per registered project and exited.
_pp_project_root="$(pp_project_root "$_CLEANUP_PROJECT")"
_pp_tasks="$(pp_tasks_dir "$_CLEANUP_PROJECT")"

# ---------------------------------------------------------------------------
# Pre-resolved export reconciliation: PGAI_PROJECT_ROOT and PGAI_TASKS_DIR
# are fully-resolved live-install paths the wake bootstrap exports ahead of
# invoking any agent, and they outrank anything KANBAN_ROOT /
# PGAI_AGENT_KANBAN_ROOT_PATH derive. The root reconciliation above only
# compares the two root variables, so it leaves a residual seam: an
# invocation that repoints both roots at a throwaway directory but still
# carries one of these two exports from an earlier, live-install
# invocation would still resolve Step 6's WORKING-worktree check (which
# decides what the temp purge may remove) or the release-state lookup
# from the exported path instead of the sandboxed one. Refuse rather than
# silently preferring the export, for the same reason the root mismatch
# above refuses rather than guesses: an operator who set PGAI_TASKS_DIR
# deliberately would be surprised by a silent rewrite.
# ---------------------------------------------------------------------------
# The comparison strips a single trailing slash before comparing so a
# value that names the reconciled directory is accepted however it is
# spelled ('<root>' and '<root>/' are the same directory); it still does
# not implement containment — a genuine sub-path ('<root>/subdir') is
# refused exactly as before. The message says "does not match", not
# "does not sit underneath", because equality (mod trailing slash) is the
# only test performed here.
if [[ -n "${PGAI_PROJECT_ROOT:-}" && "${PGAI_PROJECT_ROOT%/}" != "$_pp_project_root" ]]; then
  pgai_emit_error_contract \
      "cleanup.project_root_export_mismatch" \
      "PGAI_PROJECT_ROOT ('${PGAI_PROJECT_ROOT}') does not match the reconciled root ('${_pp_project_root}'); cleanup.sh will not guess which one the caller meant." \
      "Unset PGAI_PROJECT_ROOT, or point it at '${_pp_project_root}' before invoking cleanup.sh." \
      "$_CLEANUP_PROJECT"
  # CENSUS-ANCHOR: cleanup-project-root-export-mismatch-01
  # BLOCK-WORTHY (docs/blocking-site-census.md): a disagreement here means
  # the release-state lookup and every other pp_project_root()-derived
  # path below could be read from outside the root the caller reconciled
  # above.
  exit 1
fi
[[ -n "${PGAI_PROJECT_ROOT:-}" ]] && PGAI_PROJECT_ROOT="${PGAI_PROJECT_ROOT%/}"

if [[ -n "${PGAI_TASKS_DIR:-}" && "${PGAI_TASKS_DIR%/}" != "$_pp_tasks" ]]; then
  pgai_emit_error_contract \
      "cleanup.tasks_dir_export_mismatch" \
      "PGAI_TASKS_DIR ('${PGAI_TASKS_DIR}') does not match the reconciled root ('${_pp_tasks}'); cleanup.sh will not guess which one the caller meant." \
      "Unset PGAI_TASKS_DIR, or point it at '${_pp_tasks}' before invoking cleanup.sh." \
      "$_CLEANUP_PROJECT"
  # BLOCK-WORTHY (docs/blocking-site-census.md): Step 6's temp purge reads
  # task state from this directory to decide which task worktrees are
  # WORKING and must survive the purge (Step 2 only reads it for its
  # report); a disagreement here means a live agent's worktree could be
  # purged on the strength of a tasks directory the caller did not sandbox.
  # CENSUS-ANCHOR: cleanup-tasks-dir-export-mismatch-01
  exit 1
fi
[[ -n "${PGAI_TASKS_DIR:-}" ]] && PGAI_TASKS_DIR="${PGAI_TASKS_DIR%/}"

# Wake batch logs live at $KANBAN_ROOT/logs/agents/.
PGAI_LOGS_DIR="${PGAI_LOGS_DIR:-${KANBAN_ROOT}/logs/agents}"
PGAI_TASKS_DIR="${PGAI_TASKS_DIR:-${_pp_tasks}}"
PGAI_BRIEFS_DIR="${PGAI_BRIEFS_DIR:-$TEAM_ROOT/briefs}"
PGAI_ARCHIVE_DIR="${PGAI_ARCHIVE_DIR:-${_pp_tasks}/archive}"
# The project's own release-state.md; the run only logs the last released
# version it records, so the file may be absent.
RELEASE_STATE_FILE="${_pp_project_root}/release-state.md"
unset _pp_project_root _pp_tasks

# Log file for this run
RUN_TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
CLEANUP_LOG="$PGAI_LOGS_DIR/cleanup-${RUN_TIMESTAMP}.log"

# ---------------------------------------------------------------------------
# Cleanup trap
# ---------------------------------------------------------------------------
# shellcheck source=../lib/script_common.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/script_common.sh"
trap cleanup_on_exit EXIT

# ---------------------------------------------------------------------------
# Logging helpers
# ---------------------------------------------------------------------------
# Ensure logs dir exists before we try to open the log file.
# (Logs dir should always exist; we just make sure before writing.)
mkdir -p "$PGAI_LOGS_DIR"

log() {
  local msg="[$(date -Iseconds)] cleanup: $*"
  echo "$msg"
  echo "$msg" >> "$CLEANUP_LOG"
}

log_action() {
  # Log an action. In dry-run mode prefix with [DRY-RUN].
  if [[ "$DRY_RUN" == "true" ]]; then
    log "[DRY-RUN] $*"
  else
    log "$*"
  fi
}

# ---------------------------------------------------------------------------
# Counters
# ---------------------------------------------------------------------------
TRIVIAL_LOGS_DELETED=0
LOGS_DELETED=0
TASKS_KEPT=0
LIVENESS_RECORDS_DELETED=0
UNREGISTERED_SWEEP_SUMMARY=""
UNREGISTERED_ITEMS_REMOVED=0
LOGS_ROTATED=0
DEBUG_ARCHIVES_DELETED=0
BRIEFS_ARCHIVED=0
TEMP_ITEMS_PURGED=0
ROOT_CACHES_REMOVED=0
TEMP_PURGE_SUMMARY=""

# ---------------------------------------------------------------------------
# run_temp_sweep: the temp purge Step 6 and --temp-only share
# (temp_purge_sweep, lib/temp_purge.sh): every registered project's subtree
# whose chain lock is free, then the install-wide entries when no lock under
# locks/ is held. Sets TEMP_PURGE_SUMMARY, the one summary line the run ends
# with, and counts removals in TEMP_ITEMS_PURGED.
#
# A project-less run sweeps once: its parent names a record file in
# _PGAI_CLEANUP_TEMP_SWEEP_RECORD; the first per-project run to get here
# writes its project there and sweeps, and every later one finds the record
# written and sweeps nothing.
# ---------------------------------------------------------------------------
run_temp_sweep() {
  local record="${_PGAI_CLEANUP_TEMP_SWEEP_RECORD:-}" swept_by=""
  log "temp_dir: $(pgai_temp_dir)"
  if [[ -n "$record" && -s "$record" ]]; then
    swept_by="$(head -n 1 "$record" 2>/dev/null)" || swept_by=""
    TEMP_PURGE_SUMMARY="not swept in this project's run: this cleanup run sweeps the temp tree once, in the run for project '${swept_by}'"
    log "temp purge: ${TEMP_PURGE_SUMMARY}"
    return 0
  fi
  if [[ -n "$record" && -f "$record" ]]; then
    printf '%s\n' "$_CLEANUP_PROJECT" 2>/dev/null > "$record" || true
  fi
  temp_purge_sweep
  return 0
}

# ---------------------------------------------------------------------------
# Semver helpers (sourced from shared lib)
# ---------------------------------------------------------------------------
# shellcheck source=lib/semver.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/semver.sh"

# ---------------------------------------------------------------------------
# Preflight checks
# ---------------------------------------------------------------------------
# A full run logs the last released version; no step's behaviour depends on
# it. A project with no release-state.md (one add-project.sh registered that
# has not opened a release yet) logs the absence, naming its own path, and
# records the version as n/a. --trivial-only and --temp-only skip this.
LAST_RELEASED=""
if [[ "$TRIVIAL_ONLY" == "false" && "$TEMP_ONLY" == "false" ]]; then
  if [[ ! -f "$RELEASE_STATE_FILE" ]]; then
    log "release-state.md not found at $RELEASE_STATE_FILE; last released version not available"
  else
    # Resolve last released version via canonical helper (pp_last_released_version).
    # The helper answers from a matching branch-prefixed release tag in the
    # project's dev tree first, then release-state.md's ## Last Released when no
    # tag matches or there is no git dev tree (full order: its header comment in
    # team/scripts/lib/project_paths.sh). It returns the v0.0.0 sentinel when
    # neither exists; treat that the same as "none".
    LAST_RELEASED="$(pp_last_released_version "$_CLEANUP_PROJECT")"

    if [[ -z "$LAST_RELEASED" ]] || [[ "$LAST_RELEASED" == "none" ]] || [[ "$LAST_RELEASED" == "v0.0.0" ]]; then
      LAST_RELEASED=""
      log "release-state.md has no Last Released version"
    fi
  fi
fi

# ---------------------------------------------------------------------------
# Startup log
# ---------------------------------------------------------------------------
log "starting cleanup run (dry_run=$DRY_RUN trivial_only=$TRIVIAL_ONLY temp_only=$TEMP_ONLY retention_days=$PGAI_CLEANUP_RETENTION_DAYS task_retention_days=$PGAI_CLEANUP_TASK_RETENTION_DAYS trivial_bytes=$PGAI_CLEANUP_TRIVIAL_LOG_BYTES trivial_hours=$PGAI_CLEANUP_TRIVIAL_LOG_HOURS scratch_max_days=$PGAI_CLEANUP_SCRATCH_MAX_DAYS)"
log "last_released=${LAST_RELEASED:-n/a}"

# ---------------------------------------------------------------------------
# Lazy create archive directories
# ---------------------------------------------------------------------------
# Only the briefs archive (Step 5) lives here. Requirements and task folders
# are archived by scripts/archive.sh under $KANBAN_ROOT/archive/<project>/,
# so no requirements directory is created under PGAI_ARCHIVE_DIR.
ensure_archive_dirs() {
  local dirs=(
    "$PGAI_ARCHIVE_DIR"
    "$PGAI_ARCHIVE_DIR/briefs"
  )
  for d in "${dirs[@]}"; do
    if [[ ! -d "$d" ]]; then
      if [[ "$DRY_RUN" == "true" ]]; then
        log "[DRY-RUN] would create directory: $d"
      else
        mkdir -p "$d"
        log "created archive directory: $d"
      fi
    fi
  done

  # Validate writability (only when not in dry-run)
  if [[ "$DRY_RUN" == "false" ]]; then
    for d in "${dirs[@]}"; do
      if [[ -d "$d" ]] && [[ ! -w "$d" ]]; then
        log "ERROR: archive directory not writable: $d"
        # BLOCK-WORTHY (docs/blocking-site-census.md): Step 5 moves briefs
        # into this directory; a run that cannot write it would fail part-way
        # through an archive, so it stops before any step deletes or moves.
        pgai_emit_error_contract \
            "cleanup.archive_dir_not_writable" \
            "archive directory is not writable by $(id -un): ${d}; cleanup.sh stopped before any step ran." \
            "ls -ld $(printf '%q' "$d") && chmod u+w $(printf '%q' "$d")" \
            "$_CLEANUP_PROJECT"
        # CENSUS-ANCHOR: cleanup-archive-dir-not-writable-01
        exit 1
      fi
    done
  fi
}

if [[ "$TRIVIAL_ONLY" == "false" && "$TEMP_ONLY" == "false" ]]; then
  ensure_archive_dirs
fi

# ---------------------------------------------------------------------------
# Step 0: Trivial-log purge (small AND old batch logs)
# ---------------------------------------------------------------------------
# Purge target: ONLY $KANBAN_ROOT/logs/agents/ — the wake-script per-firing
# batch log directory. Per-task logs at projects/*/tasks/<task_id>/
# logs/ are unaffected (different path; not high-volume cron-driven).
# cron-<agent>.log files at $KANBAN_ROOT/logs/ are also unaffected — they
# grow by append, not by file count, and are managed by the normal log
# retention sweep.
#
# A log is "trivial" if:
#   - File size < PGAI_CLEANUP_TRIVIAL_LOG_BYTES (default 1700 bytes)
#   - File age  > PGAI_CLEANUP_TRIVIAL_LOG_HOURS (default 6 hours)
#
# Substantive logs (>= size threshold) are left for the normal retention sweep.
# ---------------------------------------------------------------------------

# Deletes (or, in dry-run, narrates) trivial batch logs and reports how many
# it found through the TRIVIAL_LOGS_DELETED global rather than stdout, so the
# per-file narration this function logs in the dry-run branch never shares a
# channel with the count -- the same nameref/global shape TEMP_ITEMS_PURGED
# already uses below for the analogous temp-purge count. Sets
# TRIVIAL_LOGS_DELETED as a side effect; callers read it after the call
# returns instead of capturing this function's output.
purge_trivial_logs() {
  local trivial_bytes="$1"
  local trivial_hours="$2"
  local dry_run="$3"
  local trivial_minutes=$(( trivial_hours * 60 ))
  local count=0
  local batch_log_dir="${KANBAN_ROOT}/logs/agents"

  TRIVIAL_LOGS_DELETED=0

  if [[ ! -d "$batch_log_dir" ]]; then
    return 0
  fi

  # Use process substitution + null-delimited read for safety with unusual filenames.
  while IFS= read -r -d '' logfile; do
    count=$(( count + 1 ))
    if [[ "$dry_run" == "true" ]]; then
      log "[DRY-RUN] trivial-purge would delete: $logfile"
    else
      rm -f "$logfile"
    fi
  done < <(find "$batch_log_dir" \
      -type f \
      -name "*-batch-*.log" \
      -mmin "+${trivial_minutes}" \
      -size "-${trivial_bytes}c" \
      -print0 \
      2>/dev/null)

  TRIVIAL_LOGS_DELETED="$count"
}

# ---------------------------------------------------------------------------
# --temp-only fast path: the temp purge (Step 6's sweep, run_temp_sweep
# above) and nothing else. Steps 0-5 and 6b do not run: no log is touched
# and no task folder inspected beyond the task states the planner reads to
# keep live worktrees.
# ---------------------------------------------------------------------------

if [[ "$TEMP_ONLY" == "true" ]]; then
  log "--- temp-only: temp purge (per project, by age) ---"
  run_temp_sweep

  log "--- Summary (temp-only mode) ---"
  log "dry_run:              $DRY_RUN"
  log "temp_dir:             $(pgai_temp_dir)"
  log "scratch_max_days:     $PGAI_CLEANUP_SCRATCH_MAX_DAYS"
  log "temp_items_purged:    $TEMP_ITEMS_PURGED"
  log "temp_purge:           $TEMP_PURGE_SUMMARY"
  log "log written to:       $CLEANUP_LOG"
  log "cleanup complete (temp-only)"
  cleanup_result_tally_add "$TEMP_ITEMS_PURGED"
  log "result: $(cleanup_result_text "$TEMP_ITEMS_PURGED" "$DRY_RUN")"
  exit 0
fi

log "--- Step 0: purge trivial logs (size<${PGAI_CLEANUP_TRIVIAL_LOG_BYTES}B, age>${PGAI_CLEANUP_TRIVIAL_LOG_HOURS}h) ---"

TRIVIAL_LOGS_DELETED=0
if [[ -d "${TEAM_ROOT}/projects" ]]; then
  purge_trivial_logs \
      "$PGAI_CLEANUP_TRIVIAL_LOG_BYTES" \
      "$PGAI_CLEANUP_TRIVIAL_LOG_HOURS" \
      "$DRY_RUN"
else
  log "projects/ directory not found under $TEAM_ROOT, skipping trivial-log purge"
fi

if [[ "$DRY_RUN" == "true" ]]; then
  log "[DRY-RUN] trivial-purge: would delete $TRIVIAL_LOGS_DELETED trivial logs (size<${PGAI_CLEANUP_TRIVIAL_LOG_BYTES}B, age>${PGAI_CLEANUP_TRIVIAL_LOG_HOURS}h)"
else
  log "trivial-purge: deleted $TRIVIAL_LOGS_DELETED trivial logs (size<${PGAI_CLEANUP_TRIVIAL_LOG_BYTES}B, age>${PGAI_CLEANUP_TRIVIAL_LOG_HOURS}h)"
fi

# If --trivial-only, emit summary and exit now — skip all remaining steps.
if [[ "$TRIVIAL_ONLY" == "true" ]]; then
  log "--- Summary (trivial-only mode) ---"
  log "dry_run:                    $DRY_RUN"
  log "trivial_log_bytes:          $PGAI_CLEANUP_TRIVIAL_LOG_BYTES"
  log "trivial_log_hours:          $PGAI_CLEANUP_TRIVIAL_LOG_HOURS"
  log "trivial_logs_deleted:  $TRIVIAL_LOGS_DELETED"
  log "log written to:        $CLEANUP_LOG"
  log "cleanup complete (trivial-only)"
  cleanup_result_tally_add "$TRIVIAL_LOGS_DELETED"
  log "result: $(cleanup_result_text "$TRIVIAL_LOGS_DELETED" "$DRY_RUN")"
  exit 0
fi

# ---------------------------------------------------------------------------
# Step 1: Delete old log files
# ---------------------------------------------------------------------------
log "--- Step 1: prune old log files from $PGAI_LOGS_DIR ---"

if [[ -d "$PGAI_LOGS_DIR" ]]; then
  while IFS= read -r -d '' logfile; do
    # Skip the current cleanup log itself
    [[ "$logfile" == "$CLEANUP_LOG" ]] && continue
    log_action "delete log: $logfile"
    if [[ "$DRY_RUN" == "false" ]]; then
      rm -f "$logfile"
    fi
    LOGS_DELETED=$(( LOGS_DELETED + 1 ))
  done < <(find "$PGAI_LOGS_DIR" -maxdepth 1 -type f -mtime +"$PGAI_CLEANUP_RETENTION_DAYS" -print0 2>/dev/null)
else
  log "logs directory not found, skipping: $PGAI_LOGS_DIR"
fi

log "logs pruned: $LOGS_DELETED"

# ---------------------------------------------------------------------------
# Step 2: Report terminal task folders (DONE or WONT-DO) older than N days
# ---------------------------------------------------------------------------
# Task folders are kanban state nothing reconstructs, so cleanup never
# deletes one, at any age, in a dry run or a real one. Finished tasks leave
# the live project only through the archive run (scripts/archive.sh, also
# run after each release), which moves each to
# $KANBAN_ROOT/archive/<project>/tasks/ with a ledger row and can restore it;
# cleanup deletes nothing under that archive either. This step only counts
# the terminal folders whose status.md is older than
# PGAI_CLEANUP_TASK_RETENTION_DAYS and names the command that previews what
# the archive run would move.
# ---------------------------------------------------------------------------
log "--- Step 2: report terminal task folders in $PGAI_TASKS_DIR (none are deleted) ---"

# _task_state <status_file>
# Print the first non-blank line under the '## State' heading, trimmed, or
# nothing when the heading is absent or has no value. The section is read by
# read_md_field with --free-spacing --end-at-subheading: "##State" and
# "## State" both match, and the next "##" line ends the section.
_task_state() {
  local body
  body="$(read_md_field --free-spacing --end-at-subheading "$1" State 2>/dev/null)" || return 0
  body="${body%%$'\n'*}"
  body="${body%"${body##*[![:space:]]}"}"
  [[ -n "$body" ]] && printf '%s\n' "$body"
  return 0
}

if [[ -d "$PGAI_TASKS_DIR" ]]; then
  for task_dir in "$PGAI_TASKS_DIR"/*/; do
    [[ -d "$task_dir" ]] || continue
    # queues/ holds the agent backlogs and archive/ the briefs archive;
    # neither is a task folder.
    case "$(basename "$task_dir")" in
      queues|archive) continue ;;
    esac
    status_file="${task_dir}status.md"
    [[ -f "$status_file" ]] || continue
    task_state="$(_task_state "$status_file")"
    [[ "$task_state" == "DONE" || "$task_state" == "WONT-DO" ]] || continue
    find "$status_file" -mtime +"$PGAI_CLEANUP_TASK_RETENTION_DAYS" -print 2>/dev/null | grep -q . || continue
    TASKS_KEPT=$(( TASKS_KEPT + 1 ))
  done
  log "terminal task folders older than ${PGAI_CLEANUP_TASK_RETENTION_DAYS}d: ${TASKS_KEPT}; left in place (cleanup never deletes task folders)"
  log "finished tasks move to ${KANBAN_ROOT}/archive/${_CLEANUP_PROJECT}/tasks/ through the archive run; preview it with: scripts/archive.sh --project ${_CLEANUP_PROJECT} --dry-run"
else
  log "tasks directory not found, skipping: $PGAI_TASKS_DIR"
fi

# ---------------------------------------------------------------------------
# Step 2b: Delete task-liveness records of tasks that exist in no project
# ---------------------------------------------------------------------------
# A record under $KANBAN_ROOT/locks/task-liveness/ is written at each
# dispatch. The wake's reconcile pass (reconcile_terminal_liveness_records,
# wake_reconcile_sweeps.sh) removes the record of a DONE or WONT-DO task
# whose folder is still in its project; once a task folder is archived or
# deleted no wake pass can see that task again, so this step removes its
# record. The directory is kanban-wide: every registered project's tasks
# directory is searched, plus this run's own tasks directory and the
# single-project tasks/ directory at the root.
#
# A record is kept when its task folder exists in any of those directories,
# or when task_liveness_is_alive reports its agent alive. When the project
# list is empty or unreadable, or any registered project's tasks directory
# cannot be resolved, the step deletes nothing: a folder that could not be
# looked for is never called missing.
# ---------------------------------------------------------------------------
log "--- Step 2b: delete task-liveness records of tasks that exist in no project ---"

# _liveness_task_search_dirs
# Print every tasks directory a task folder may live in, one per line.
# Returns 1, printing nothing, when the registered project list is empty or
# unreadable or any registered project's tasks directory cannot be resolved.
_liveness_task_search_dirs() {
  local projects proj dir dirs=""
  projects="$(projects_cfg_list 2>/dev/null)" || return 1
  [[ -n "$projects" ]] || return 1
  while IFS= read -r proj; do
    [[ -n "$proj" ]] || continue
    dir="$(pp_tasks_dir "$proj" 2>/dev/null)" || return 1
    [[ -n "$dir" ]] || return 1
    dirs+="${dir}"$'\n'
  done <<< "$projects"
  dirs+="${PGAI_TASKS_DIR}"$'\n'"${KANBAN_ROOT}/tasks"
  printf '%s\n' "$dirs"
}

_liveness_probe="$(task_liveness_record_path "path-probe" 2>/dev/null)" || _liveness_probe=""
_liveness_dir="${_liveness_probe:+$(dirname "$_liveness_probe")}"
if [[ -z "$_liveness_dir" || ! -d "$_liveness_dir" ]]; then
  log "task-liveness record directory not found, skipping: ${_liveness_dir:-${KANBAN_ROOT}/locks/task-liveness}"
elif ! _liveness_search="$(_liveness_task_search_dirs)"; then
  log "WARNING: Step 2b skipped: the registered project list or a project's tasks directory could not be resolved; no task-liveness record deleted"
else
  for record_file in "$_liveness_dir"/*.record; do
    [[ -f "$record_file" ]] || continue
    record_task="$(basename "$record_file" .record)"
    [[ -n "$record_task" && "$record_task" != .* ]] || continue
    # Only a record at exactly the path the wake's helper gives this id.
    [[ "$(task_liveness_record_path "$record_task" 2>/dev/null)" == "$record_file" ]] || continue
    record_task_found=false
    while IFS= read -r search_dir; do
      [[ -n "$search_dir" ]] || continue
      if [[ -d "${search_dir}/${record_task}" ]]; then
        record_task_found=true
        break
      fi
    done <<< "$_liveness_search"
    [[ "$record_task_found" == "false" ]] || continue
    if task_liveness_is_alive "$record_task"; then
      log "keep task-liveness record of ${record_task}: its task folder exists in no project, but its agent is alive or its record is unreadable"
      continue
    fi
    log_action "delete task-liveness record (task folder exists in no project): $record_file"
    if [[ "$DRY_RUN" == "false" ]]; then
      rm -f -- "$record_file"
    fi
    LIVENESS_RECORDS_DELETED=$(( LIVENESS_RECORDS_DELETED + 1 ))
  done
fi
unset _liveness_probe _liveness_dir _liveness_search record_file record_task record_task_found search_dir

log "task-liveness records deleted: $LIVENESS_RECORDS_DELETED"

# ---------------------------------------------------------------------------
# Step 2c: Remove the bookkeeping of projects projects.cfg does not register
# ---------------------------------------------------------------------------
# A project taken out of projects.cfg without remove-project.sh --force
# leaves locks, records and stamps under locks/ and a subtree in the temp
# tree that no other step reads. pgai_agent_kanban.cleanup.unregistered
# (run through pp_run_ops) decides and removes them, printing one line per
# item removed (under --dry-run, per item it would remove) or kept, then a
# summary line; this step logs each line and counts the items removed in
# UNREGISTERED_ITEMS_REMOVED for the result line. A temp subtree goes only
# when its owner marker names this kanban root. Kanban-wide: a run without
# --project names a record file in _PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD,
# and the first per-project run writes its project there and sweeps; every
# later one finds it written and logs who swept. A removal that failed is a
# WARNING; the run goes on and the next run tries again.
# ---------------------------------------------------------------------------
log "--- Step 2c: remove bookkeeping of projects not registered in projects.cfg ---"

sweep_unregistered_projects() {
  local record="${_PGAI_CLEANUP_UNREGISTERED_SWEEP_RECORD:-}" swept_by=""
  if [[ -n "$record" && -s "$record" ]]; then
    swept_by="$(head -n 1 "$record" 2>/dev/null)" || swept_by=""
    UNREGISTERED_SWEEP_SUMMARY="not swept in this project's run: this cleanup run sweeps once, in the run for project '${swept_by}'"
    log "unregistered: ${UNREGISTERED_SWEEP_SUMMARY}"
    return 0
  fi
  if [[ -n "$record" && -f "$record" ]]; then
    printf '%s\n' "$_CLEANUP_PROJECT" 2>/dev/null > "$record" || true
  fi
  local -a args=(--kanban-root "$KANBAN_ROOT")
  [[ "$DRY_RUN" == "true" ]] && args+=(--dry-run)
  local out="" rc=0 line
  out="$(pp_run_ops pgai_agent_kanban.cleanup.unregistered "${args[@]}" </dev/null)" || rc=$?
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    log "$line"
    case "$line" in
      "unregistered: removed "*|"unregistered: [DRY-RUN] would remove "*)
        UNREGISTERED_ITEMS_REMOVED=$(( UNREGISTERED_ITEMS_REMOVED + 1 )) ;;
    esac
    UNREGISTERED_SWEEP_SUMMARY="${line#unregistered: }"
  done <<< "$out"
  if [[ $rc -ne 0 ]]; then
    log "WARNING: the unregistered-project sweep exited ${rc}; see its lines above (what it could not remove is kept for the next run)"
  fi
}

sweep_unregistered_projects

# ---------------------------------------------------------------------------
# Step 4: Rotate debug logs
# ---------------------------------------------------------------------------
# Rotates debug log files whose mtime date (UTC) differs from today's UTC date.
# Two scopes are covered:
#
#   A) Kanban-wide:  $KANBAN_ROOT/logs/debug/<agent>.log
#   B) Per-project:  $KANBAN_ROOT/projects/<name>/logs/debug/<agent>.log
#                    rotated into projects/<name>/logs/debug/archive/
#
# Rotation action (same for both scopes):
#   mv <debug_dir>/<agent>.log -> <debug_dir>/archive/<YYYYMMDD>-<agent>.log
#   then touch a fresh empty <agent>.log for today.
#
# Idempotent: a file already rotated today has today's mtime, so the date
# comparison yields equal and no further rotation occurs.
#
# After rotating, archived logs older than PGAI_CLEANUP_RETENTION_DAYS are
# deleted from both scopes' logs/*/archive/ (prune_debug_archives below).
#
# The task-notes folder ($KANBAN_ROOT/logs/training/) is NOT touched — each task
# produces a unique file and no rotation is needed there.
# ---------------------------------------------------------------------------
log "--- Step 4: rotate debug logs and prune their archives (kanban-wide and per-project) ---"

LOGS_ROTATED=0

# _rotate_debug_dir <debug_dir> <label>
# Rotate all *.log files in <debug_dir> whose mtime date (UTC) is not today.
# <label> is a human-readable prefix used in log messages (e.g. "kanban-wide"
# or "project foo").
_rotate_debug_dir() {
  local debug_dir="$1"
  local label="$2"
  local archive_dir="${debug_dir}/archive"
  local today
  today="$(date -u +%Y%m%d)"

  # Skip when debug dir absent.
  if [[ ! -d "$debug_dir" ]]; then
    return 0
  fi

  # Ensure archive directory exists.
  if [[ ! -d "$archive_dir" ]]; then
    if [[ "$DRY_RUN" == "true" ]]; then
      log "[DRY-RUN] would create archive directory: $archive_dir"
    else
      mkdir -p "$archive_dir"
      log "created archive directory: $archive_dir"
    fi
  fi

  for log_file in "${debug_dir}"/*.log; do
    # Glob expansion produces a literal pattern string when no files match;
    # skip it.
    [[ -f "$log_file" ]] || continue

    # Determine the file's mtime date in UTC.
    local file_date
    file_date="$(date -u -r "$log_file" +%Y%m%d 2>/dev/null)" || continue

    # If the mtime date matches today, no rotation needed (idempotent guard).
    if [[ "$file_date" == "$today" ]]; then
      continue
    fi

    # Extract the agent name from the filename (strip .log suffix).
    local agent
    agent="$(basename "$log_file" .log)"

    local archived="${archive_dir}/${file_date}-${agent}.log"

    log_action "rotate debug log [${label}]: ${agent}.log (mtime_date=${file_date}) -> archive/${file_date}-${agent}.log"

    if [[ "$DRY_RUN" == "false" ]]; then
      mv "$log_file" "$archived"
      # Create a fresh empty file for today's writes.
      touch "$log_file"
    fi

    LOGS_ROTATED=$(( LOGS_ROTATED + 1 ))
  done
}

rotate_debug_logs() {
  # A) Kanban-wide debug log tree (legacy; kept for backward compatibility).
  _rotate_debug_dir "${KANBAN_ROOT}/logs/debug" "kanban-wide"

  # B) Per-project debug log trees — iterate all registered projects.
  local _proj_list
  _proj_list="$(projects_cfg_list 2>/dev/null)" || _proj_list=""
  if [[ -n "$_proj_list" ]]; then
    while IFS= read -r _proj; do
      [[ -n "$_proj" ]] || continue
      local _proj_root
      _proj_root="$(pp_project_root "$_proj" 2>/dev/null)" || {
        log "rotate debug logs: could not resolve root for project '$_proj', skipping"
        continue
      }
      _rotate_debug_dir "${_proj_root}/logs/debug" "project ${_proj}"
    done <<< "$_proj_list"
  else
    log "rotate debug logs: no projects registered in projects.cfg; skipping per-project rotation"
  fi
  unset _proj_list _proj _proj_root
}

rotate_debug_logs

log "debug logs rotated: $LOGS_ROTATED"

# _prune_debug_archives <root> <label>
# Delete the archived debug logs under <root>/logs/*/archive/ older than the
# log retention, through purge_log_archives (lib/purge-helpers.sh), logging
# one line per file (under --dry-run, per file it would delete, deleting
# nothing). The kanban-wide call (<root> = $KANBAN_ROOT) also takes the
# helper's kanban-wide logs/cleanup-*.log and logs/purge-*.log; a project
# call runs with KANBAN_ROOT empty so those are scanned once, not per
# project. Adds to DEBUG_ARCHIVES_DELETED.
_prune_debug_archives() {
  local root="$1" label="$2" scan_root="${3:-}"
  local apply="true" out line count=0
  [[ "$DRY_RUN" == "true" ]] && apply="false"
  out="$(KANBAN_ROOT="$scan_root" purge_log_archives "$root" "$PGAI_CLEANUP_RETENTION_DAYS" "$apply")" || true
  while IFS= read -r line; do
    case "$line" in
      "[PURGED] "*|"[WOULD PURGE] "*)
        log_action "delete archived log [${label}] (older than ${PGAI_CLEANUP_RETENTION_DAYS}d): ${line#*] }"
        count=$(( count + 1 ))
        ;;
    esac
  done <<< "$out"
  DEBUG_ARCHIVES_DELETED=$(( DEBUG_ARCHIVES_DELETED + count ))
}

prune_debug_archives() {
  _prune_debug_archives "$KANBAN_ROOT" "kanban-wide" "$KANBAN_ROOT"
  local _proj_list _proj _proj_root
  _proj_list="$(projects_cfg_list 2>/dev/null)" || _proj_list=""
  while IFS= read -r _proj; do
    [[ -n "$_proj" ]] || continue
    _proj_root="$(pp_project_root "$_proj" 2>/dev/null)" || continue
    _prune_debug_archives "$_proj_root" "project ${_proj}" ""
  done <<< "$_proj_list"
}

prune_debug_archives

if [[ "$DRY_RUN" == "true" ]]; then
  log "[DRY-RUN] archived logs: would delete $DEBUG_ARCHIVES_DELETED (older than ${PGAI_CLEANUP_RETENTION_DAYS}d)"
else
  log "archived logs deleted: $DEBUG_ARCHIVES_DELETED (older than ${PGAI_CLEANUP_RETENTION_DAYS}d)"
fi

# ---------------------------------------------------------------------------
# Step 5: Archive old briefs
# ---------------------------------------------------------------------------
log "--- Step 5: archive old briefs from $PGAI_BRIEFS_DIR ---"

if [[ -d "$PGAI_BRIEFS_DIR" ]]; then
  while IFS= read -r -d '' brief_file; do
    local_dest="$PGAI_ARCHIVE_DIR/briefs/$(basename "$brief_file")"
    # Idempotent: skip if already archived
    if [[ -f "$local_dest" ]]; then
      log "already archived brief: $(basename "$brief_file")"
      continue
    fi
    log_action "archive brief: $brief_file"
    if [[ "$DRY_RUN" == "false" ]]; then
      cp "$brief_file" "$local_dest"
      rm -f "$brief_file"
    fi
    BRIEFS_ARCHIVED=$(( BRIEFS_ARCHIVED + 1 ))
  done < <(find "$PGAI_BRIEFS_DIR" -maxdepth 1 -type f -mtime +"$PGAI_CLEANUP_RETENTION_DAYS" -print0 2>/dev/null)
else
  log "briefs directory not found, skipping: $PGAI_BRIEFS_DIR"
fi

log "briefs archived: $BRIEFS_ARCHIVED"

# ---------------------------------------------------------------------------
# Step 6: temp purge, per project and by age
# ---------------------------------------------------------------------------
# The sweep --temp-only runs (run_temp_sweep above): the leftover test tmux
# servers older than the age rule, then each registered
# project's subtree unless its chain lock is held, then the install-wide
# entries unless a lock under locks/ is held, each planned by
# pgai_agent_kanban.cleanup.temp_plan and carried out by temp_purge_remove.
# ---------------------------------------------------------------------------
log "--- Step 6: temp purge (per project, by age) ---"

run_temp_sweep

log "temp items purged: $TEMP_ITEMS_PURGED"

# ---------------------------------------------------------------------------
# Step 6b: Remove code-graph root caches whose root no longer exists
# ---------------------------------------------------------------------------
# A task worktree's teardown removes its own cache; this sweeps what a
# teardown that never ran (or a root deleted by hand, or by Step 6) left.
# The builder module's `sweep` (pgai_agent_kanban.codegraph.builder, run
# through pp_run_ops) removes each cache of this project whose root, as
# codegraph/roots/index.tsv records it, is an absolute path that no longer
# exists, prints one line per cache (under --dry-run: per cache it would
# remove, deleting nothing), and keeps every cache whose root exists. A failed removal is a WARNING; the run goes on.
# ---------------------------------------------------------------------------
log "--- Step 6b: remove code-graph root caches whose root no longer exists ---"

# Narrates each cache the sweep removed (or, under dry-run, would remove) and
# reports how many through the ROOT_CACHES_REMOVED global, the same
# narration-apart-from-count shape purge_trivial_logs uses.
sweep_root_caches() {
  local dry_run="$1"
  local -a sweep_args=(sweep --project "$_CLEANUP_PROJECT" --kanban-root "$KANBAN_ROOT")
  [[ "$dry_run" == "true" ]] && sweep_args+=(--dry-run)
  local out="" rc=0 line count=0

  ROOT_CACHES_REMOVED=0
  if [[ ! -d "$(pp_project_root "$_CLEANUP_PROJECT")/codegraph/roots" ]]; then
    log "no code-graph root caches for project '${_CLEANUP_PROJECT}', skipping"
    return 0
  fi
  out="$(pp_run_ops pgai_agent_kanban.codegraph.builder "${sweep_args[@]}" </dev/null)" || rc=$?
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    count=$(( count + 1 ))
    log_action "remove code-graph root cache (root no longer exists): $line"
  done <<< "$out"
  if [[ $rc -ne 0 ]]; then
    log "WARNING: code-graph root cache sweep exited ${rc}; see its message above (a cache it could not remove is kept for the next run)"
  fi
  ROOT_CACHES_REMOVED="$count"
}

sweep_root_caches "$DRY_RUN"

if [[ "$DRY_RUN" == "true" ]]; then
  log "[DRY-RUN] code-graph root caches: would remove $ROOT_CACHES_REMOVED (root no longer exists)"
else
  log "code-graph root caches removed: $ROOT_CACHES_REMOVED (root no longer exists)"
fi

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
log "--- Summary ---"
log "dry_run:                    $DRY_RUN"
log "retention_days:             $PGAI_CLEANUP_RETENTION_DAYS"
log "task_retention_days:        $PGAI_CLEANUP_TASK_RETENTION_DAYS"
log "trivial_log_bytes:          $PGAI_CLEANUP_TRIVIAL_LOG_BYTES"
log "trivial_log_hours:          $PGAI_CLEANUP_TRIVIAL_LOG_HOURS"
log "trivial_logs_deleted:  $TRIVIAL_LOGS_DELETED"
log "logs_deleted:          $LOGS_DELETED"
log "task_folders_kept:     $TASKS_KEPT (terminal, older than ${PGAI_CLEANUP_TASK_RETENTION_DAYS}d; never deleted)"
log "liveness_records_deleted: $LIVENESS_RECORDS_DELETED (task folder in no project)"
log "unregistered_projects: ${UNREGISTERED_SWEEP_SUMMARY:-not run}"
log "debug_logs_rotated:    $LOGS_ROTATED"
log "archived_logs_deleted: $DEBUG_ARCHIVES_DELETED (older than ${PGAI_CLEANUP_RETENTION_DAYS}d)"
log "briefs_archived:       $BRIEFS_ARCHIVED"
log "temp_items_purged:     $TEMP_ITEMS_PURGED"
log "root_caches_removed:   $ROOT_CACHES_REMOVED (code-graph root no longer exists)"
log "scratch_max_days:      $PGAI_CLEANUP_SCRATCH_MAX_DAYS"
log "temp_purge:            $TEMP_PURGE_SUMMARY"
log "log written to:        $CLEANUP_LOG"
log "cleanup complete"

# The items this run changed, for its closing result line
# (lib/cleanup_result.sh); task folders kept are not counted.
CLEANUP_ITEMS_CHANGED=$(( TRIVIAL_LOGS_DELETED + LOGS_DELETED + LIVENESS_RECORDS_DELETED + UNREGISTERED_ITEMS_REMOVED \
  + LOGS_ROTATED + DEBUG_ARCHIVES_DELETED + BRIEFS_ARCHIVED + TEMP_ITEMS_PURGED + ROOT_CACHES_REMOVED ))
cleanup_result_tally_add "$CLEANUP_ITEMS_CHANGED"
log "result: $(cleanup_result_text "$CLEANUP_ITEMS_CHANGED" "$DRY_RUN")"

exit 0
