"""
verdict.py — the lane verdict: what is each project's lane doing right now, and why.

One implementation behind ``team/scripts/why.sh`` and
``team/scripts/verdict-report.sh`` (both reach :func:`resolve_verdicts`
through ``pp_run_ops``) and ``GET /verdicts`` (which calls it in process), so
the CLI sentence, the machine-readable blocks and the JSON can never disagree
about a lane's verdict, a lock's provenance, a queue's tail or the posture.

Vocabulary
----------
Exactly five verdict words exist; a project gets exactly one:

  RUNNING     A task is in WORKING state, or a task reached DONE or WONT-DO
              while its agent session is still running: the wake waits on
              that session, holding the lane, until it exits or the wake
              stops it ``[wake] done_linger_seconds`` after the terminal
              state (see "Lingering sessions" below).
  BLOCKED     No task is WORKING, and a task is BLOCKED. The remedy is the
              installed ``task-status.sh`` command that returns that task to
              BACKLOG with ``--needs-human no``, and says OVERWATCH's block
              triage may requeue a recoverable block on its own.
  HALTED      A project-scoped HALT file, or the fleet-wide one at the
              kanban root, is present, or the operator stop file is, or the
              active provider is paused at its usage limit, or the temp
              root cannot be used, or every wake refuses to start on a
              kanban.cfg setting or the secrets file, or the project
              is held for a missing dev tree: nothing can be dequeued
              whatever the task states, so it outranks RUNNING and BLOCKED.
  STUCK-LOCK  No task is WORKING or BLOCKED, work is queued (BACKLOG or
              WAITING), and one of the project's own locks is stale or carries
              no provenance: wake keeps deferring against a lock that will
              never resolve itself.
  IDLE        Nothing is running or blocked and no lock is stuck: the project
              is disabled in projects.cfg (``enabled=false``, or any value
              but ``true``, which the cause quotes as the file holds it), or
              has queued work not yet picked up, or has no non-terminal task
              at all. The rendered line names which. Queued work no wake
              has picked up is left to the next scheduled firing, unless no
              wake fires on its own (:func:`_no_wake_sentence`, read once
              per report): with no scheduler set up for the root (crontab
              or bundled) the remedy names the installed
              ``install-crontab.sh``, ``install-pseudocron.sh`` and
              ``wake-now.sh --all``; with the bundled scheduler configured
              (``pseudocron.cfg``) but no ``pseudocron.py`` holding its
              lock, it says the scheduler is not running and names the
              command that starts it, ``docs/pseudocron.md``,
              ``install-crontab.sh`` and ``wake-now.sh --all``. The same
              sentence replaces ``none needed`` for intake waiting with no
              task and for a WORKING task whose agent has exited. Queued
              work also names the active provider and
              ``provider-status.sh`` when the provider's tool is not on the
              PATH a wake runs with (the scheduler's when it can be read,
              else the caller's) (:func:`_queued_work_remedy`). Queued work held by a rejected
              approval gate -- a queued task whose ``## Prerequisites``
              names a ``HUMAN-APPROVE-vX.Y.Z-NNN`` task in WONT-DO, which
              the wake never counts as met -- names that gate as rejected,
              and its remedy is the installed ``cm/cancel-rc.sh --project
              <project> --key vX.Y.Z`` for the gate's release. Only a gate
              that counts under release.sh's per-cut rule
              (``approval_gate.gate_standing``) is a rejection: one a cancel
              retired, or one of an earlier cut of the open version, is not.
              A counted gate still queued whose own prerequisites are met
              waits on a person: the line names it and its remedy is the
              approve and reject commands the human-review window prints
              (``scan_human_approvals.approve_command`` /
              ``reject_command``), naming the installed scripts. Failing
              both, a queued task waiting on a gate a cancel retired (its
              standing is ``retired``, whatever cut is open now) names that
              gate as what holds it, and its remedy is the installed
              ``wontdo.sh --project <project> --key <task>`` that retires
              the cancelled cut's task. With no
              non-terminal task, a requirements, priority or bug file
              waiting in intake is named (several are counted by folder)
              as what the next PM wake picks up -- unless ``## Active RC``
              names an open RC (:func:`_open_rc`, one read of
              release-state.md). Discovery holds intake while any RC
              stands. For one whose ``## RC Opened By Task`` reads
              ``cm/open-rc.sh (manual)`` nothing closes an RC with no
              tasks, so while a file waits the cause names it and the
              remedy is the installed ``cm/cancel-rc.sh --project
              <project> --key vX.Y.Z --yes``. For one the chain opened,
              whether or not a file waits, its release task was finished
              without a release (or is gone), so nothing closes it: the
              cause names the RC and the release task found in tasks/ by
              name (``CM-*-release-1-2-3`` for v1.2.3, no task file read),
              and the remedy is the installed ``reset.sh --project
              <project> --key <release task>`` that puts that task back,
              then the cancel -- the cancel alone with no such task in
              tasks/ (:func:`_unreleased_rc_idle`); a bug the deferral
              posture defers is named as deferred. A requirements file
              discovery skips before reading its version
              (:func:`_skipped_requirements`) is named for that alone: on a
              semver project a name ``filename_semantics_eligible``
              refuses, its remedy the ``mv`` to the name ``intake.sh``
              would propose; on a label project one discovery lists as
              ``:auto-invalid``, its ``## Target Version`` holding no
              label, its remedy to write one there. A file a version
              ceiling holds -- the version discovery would give it
              exceeds ``max_major``, ``max_minor`` or ``max_patch`` in
              project.cfg, or a ceiling there is unreadable -- is named
              with that ceiling, its value and the refused version
              (:func:`_ceiling_holds`); its remedy is the installed
              ``set-version-ceiling.sh`` command that raises that
              ceiling, or for an unreadable ceiling the command that
              prints the ceiling lines. A requirements file whose
              ``## Target Version`` names a version other than its
              ``vX.Y.Z-<slug>.md`` name's, which discovery refuses
              (:func:`_version_mismatches`), is named with both versions;
              its remedy is the ``mv`` that renames it to the version its
              section names. A requirements file whose version is at or
              below the last release, which discovery skips for good
              (:func:`_stale_requirements`), is named with its version and
              the last release; its remedy files it again under the next
              free version above it -- the ``mv`` that renames it, after
              setting its ``## Target Version`` when that names a version.
              Intake waiting on the operator is named beside it, or alone:
              a ``bugs/`` or ``priority/`` file at ``needs-operator`` with
              the open operator-inbox entry whose ``Source`` names it, its
              remedy the installed ``inbox.sh --project <project> answer
              --id INBOX-NNNN --answer TEXT`` (or, with no entry naming it,
              the ``reset.sh --project <project> --key BUG-NNNN`` that
              reopens it), and the files discovery quarantined in
              ``rejected/`` (or a legacy ``<intake>/.rejected/``), counted,
              their remedy the installed ``list-rejected.sh``
              (:func:`_operator_held`). So is every requirements file or
              generated bundle above the last release that reads
              ``running`` while nothing will ship it -- its PM task ended
              DONE or WONT-DO, or no longer exists, and its version is not
              the Active RC (``lib.bundle_items.stuck_requirements``) --
              its remedy the installed ``reset.sh --project <project> --key
              <file name without .md>`` that has it planned again
              (:func:`_stuck_requirements_held`). Only with nothing pending
              at all does the line say to queue new work.

Precedence (highest wins)
-------------------------
1. ``enabled=false`` (or any value but ``true``) in projects.cfg -> IDLE.
2. ``<project>/HALT``, the fleet-wide ``<root>/HALT``, the operator stop
   file, an active provider pause, an unusable temp root or a refusal
   every wake stops on before it starts present -> HALTED.
   For the project's own HALT: while OVERWATCH's resolution stage is
   running (``<project>/overwatch/resolving.md`` carries lane, attempt and
   version) the cause names that attempt. Otherwise, when release-state.md's
   last ``## OVERWATCH Decision`` event is about this HALT, the cause is that
   decision, its outcome cut at 200 characters. Either kind of event must
   have been written no earlier than the HALT file's mtime; then a
   decision-wake event counts when its subject is ``halt:<project>``, and a
   resolution-stage event (lanes A/B/C) when it names the release still in
   ``## Active RC`` (or the Active RC cannot be read).
   Otherwise, for a HALT that carries the ``# error:`` / ``# message:`` /
   ``# remedy:`` lines a release or the runaway stop writes, the cause is
   its error key and message, each joined to one line, and the remedy starts
   with its own remedy before the unhalt command; for any other HALT the
   cause is its first non-blank line, ``#`` dropped. The fleet-wide HALT is
   named after it the same way, or alone when the project has no HALT; its
   remedy is ``unhalt-global.sh``.
   The two other stops the wake refuses dispatch on are named after the
   HALT files, or alone: the operator stop file (``[wake] stop_file`` in
   kanban.cfg, else ``<root>/STOP``, an exported ``STOP_FILE`` winning, as
   the wake resolves it; the old place ``<temp root>/wakeup/stop`` too
   while the default stands), its remedy the ``rm -f`` that removes it;
   and the active provider's usage-limit pause
   (``<root>/provider-pause/<provider>.pause`` while its ``resumes_at`` is
   ahead), naming the provider and that time; and the temp root the wake
   would use for this kanban root (:func:`resolve_temp_root`) when this
   user cannot use it -- it exists and is not writable and searchable
   (``os.access``, no file created), or is another user's folder, or it
   does not exist and its parent is not writable
   (:func:`pgai_agent_kanban.lib.temp_root.temp_root_problem`) -- naming
   the folder, the remedy the ``[paths] tmp_root`` fix in kanban.cfg (the
   wake's preflight refuses dispatch on the same folder,
   ``wake.temp_root_unwritable``); and a refusal every wake stops on
   before it enters any project -- a ``kanban.cfg`` value ``load_config``
   refuses, or a ``secrets`` file that fails ``bash -n`` -- asked of the
   wake's own code once per report
   (:func:`pgai_agent_kanban.lib.wake_start_refusal.read_wake_start_refusal`),
   the cause its error key and message (the setting, its value and the
   file; or the path of ``secrets`` and a line number, never a line of it),
   the remedy its own. Last, a project the wake
   skips for a missing dev tree is held: its project.cfg does not exist,
   sets no ``dev_tree_path`` under ``[project]``, or sets it blank or
   naming no directory, while its workflow's ``git_mode`` is not ``none``
   (:func:`_dev_tree_stop`); the cause names which, and the remedy creates
   the file, sets the path or restores the checkout.
3. A WORKING task -> RUNNING (the most recently modified one); else a
   DONE or WONT-DO task whose session the wake still waits on -> RUNNING
   (the one that reached its state last).
4. A BLOCKED task -> BLOCKED (the most recently modified one).
5. Queued work and a stuck lock -> STUCK-LOCK.
6. Otherwise -> IDLE.

Provider refusal
----------------
While the project's provider-refusal record stands
(``projects/<project>/provider-refusal.state``, read through
:func:`pgai_agent_kanban.lib.provider_refusal.read_record`) -- the newest
wake of the project that ran an agent ended in an ``auth``, ``forbidden``
or ``model_not_found`` refusal -- whatever verdict the precedence reaches keeps
its word and exit code, and its cause also names the refusal: the provider,
the label and what it means, the task, when, the provider's line and the
label's remedy. The remedy is prefixed with fixing that refusal first. A
later wake whose agent ran removes the record, and the cause stops naming it.

Lock correlation
----------------
A project's locks are the files under ``<root>/locks`` whose name ends in
``-<project>.lock`` and that no other project claims -- a wake-batch record
naming another project, or a longer project name the lock name also ends
with (:func:`pgai_agent_kanban.ops.locks.project_lock_files`).
The first one that carries no provenance (``no-provenance``) or whose file
has not been refreshed for the project's stale-lock threshold
(``aged-out``; :func:`~pgai_agent_kanban.ops.locks.project_stale_age_threshold`)
is the stuck lock. An empty lock file no process holds a flock on is a
released lock -- the file ``release-locks.sh --release`` leaves -- and is
neither. The age is the lock file's mtime age -- a heartbeat a
live holder keeps refreshing -- never the held time, so a long healthy chain
is not called stuck; the cause names both. A dead-pid holder of a young lock
is not stuck when nothing holds its flock any more: the next acquisition
wins the flock and replaces the record. The exception is an orphan holder --
a process the record does not name (a child that inherited the dead
holder's lock descriptor, say) still holding the flock. Acquisitions defer
to it, narrating ``lock.provenance.orphan_holder``, so the lock stays held
until the orphan exits and is reported stuck once it ages out; a release
without ``--force`` refuses ``release_locks.orphan_holder`` (exit 4) naming
the pids. The remedy is a ``release-locks.sh --release`` command naming the
script installed under the kanban root (``<root>/scripts/release-locks.sh``,
shell-quoted), with ``--force`` when the recorded holder is alive or, for a
dead recorded holder, when its flock is still held
(:func:`pgai_agent_kanban.ops.locks.flock_held`), so the printed command is
one the release accepts.

Stall detection
---------------
A RUNNING line always names the task, its state and the whole minutes it
has held that state. From :data:`STALL_THRESHOLD_MINUTES` on, the word stays
RUNNING (a WORKING task is running) but the line names the stall and the exit
code is :data:`EXIT_RUNNING_STALLED` rather than :data:`EXIT_RUNNING`.

A WORKING task whose dispatch-liveness record
(``<kanban root>/locks/task-liveness/<task id>.record``, written by the wake
at dispatch) names a process that no longer runs -- the ``stale`` answer of
:func:`pgai_agent_kanban.ops.locks.pid_liveness_verdict` -- is not being
processed: the wake could not record the state the agent's exit called for.
The word stays RUNNING and the exit code is :data:`EXIT_RUNNING_STALLED` at
any age; the cause says the task reads WORKING but its agent process has
exited and the wake did not record a new state. When the project's latest
refusal (``projects/<project>/refusal-ledger.md``) names the task in its
message, the cause names that refusal's error key and the remedy is its
remedy followed by "the next wake then requeues the task"; otherwise the
remedy is that the next wake's stale-active sweep requeues it. A record
whose process is alive, or one that is absent or unreadable, leaves the
task reported as above.

Time in a state is the age of the task's status.md mtime: status.md carries
no "entered this state at" field, and any edit resets the clock, so the
figure under-counts, never over-counts. ``VERDICT_NOW_EPOCH``, set to digits
in the environment, is used as "now" for the verdict (time in state, lock
age, held time in the STUCK-LOCK cause, whether a provider pause is in
force); the ``--details`` lock readings
always use the wall clock.

Lingering sessions
------------------
While the wake waits on the provider session of a task whose ``## State``
is DONE or WONT-DO, it keeps the task's ``logs/done-linger.txt``
(:data:`DONE_LINGER_RECORD`; written by
``team/scripts/lib/wake_done_linger.sh``): ``state=``, ``reached_at=`` (the
epoch second the wake read that state) and ``stop_at=`` (when the wake stops
the session). A task in DONE or WONT-DO with such a record makes the lane
RUNNING, exit code :data:`EXIT_RUNNING`: the line names the task, its state,
the whole minutes since ``reached_at``, that its session still holds the
lane, and when the wake stops it (``stop_at``, in UTC, and the seconds
left). ``task_state`` is the terminal state and ``minutes_in_state`` those
minutes. A record whose ``stop_at`` is more than
:data:`DONE_LINGER_RECORD_SLACK_SECONDS` past is read as one a stopped wake
left behind and ignored, as is one whose times are not whole numbers.

Exit codes
----------
Ordered by severity so the worst of several is their maximum:
0 RUNNING, 2 IDLE, 3 RUNNING past the stall threshold or with its agent
exited, 4 BLOCKED, 5 HALTED, 6 STUCK-LOCK. 1 is never a verdict: it means no verdict was reached.

Details
-------
With ``details`` (one project, whose directory exists) the report also
carries what ``why.sh --details`` shows and ``GET /verdicts?details=true``
returns: every lock of the project (refresh age, held time from the record's
``acquired_at``, provenance, the stale-lock threshold and its derivation, and
whether a missing provenance record is a violation), the last five entries of
every ``tasks/queues/*_backlog.md`` with their raw markers beside the task's
real ``## State`` (an entry whose item is not live but is in the project's
archive reads its state from the archive, marked ``(archived)``), the posture (HALT / HALT-AFTER state, the deferral posture
from :mod:`pgai_agent_kanban.lib.defer_posture`, the ``## Active RC`` from
:mod:`pgai_agent_kanban.cm.read_state_field`) and every pending requirements
bundle. A deferral posture that refuses to resolve (a malformed campaign file
or an invalid ``[release]`` value) is carried as ``posture_error`` and never
printed over.

Unresolved projects
-------------------
A named project with no directory has no verdict: the report entry is an
:class:`UnresolvedProject` -- never an IDLE read off an empty scan. Its cause
says whether projects.cfg registers the name; for a name it does not, the
remedy lists the registered names, or with none registered names the
installed ``create-project.sh --project <name>``. ``why.sh
--project`` refuses such a project itself before asking; its registry walk
prints one unresolved line for it, naming the expected path, beside the other
projects' verdict lines, and exits 1.

Surfaces
--------
:func:`render_why_lines`, :func:`render_why_details` and
:func:`render_report_blocks` produce the text the scripts print;
:func:`verdicts_json` the JSON body ``GET /verdicts`` returns. Every reader
here is read-only: nothing is created, edited or removed.

CLI (``python3 -m pgai_agent_kanban.ops resolve_verdicts ...``)::

    resolve_verdicts --kanban-root=ROOT --render=why|report [--details] [PROJECT...]

``--render=why`` prints one verdict line per PROJECT and exits with the worst
code, or 1 when a PROJECT has no directory (its line says so); with ``--details`` (one PROJECT) it prints that project's line and the
locks, queue tails, show-queues --details and posture sections, exiting with
the verdict's code. ``--render=report`` prints the key=value blocks
``verdict-report.sh`` documents and exits 0. Any refusal exits 1.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import dataclasses
import datetime
import fnmatch
import io
import os
import pathlib
import re
import shlex
import shutil
import sys
import time
from typing import Union
from collections.abc import Iterator, Sequence

# Run by file path (``python3 .../verdict.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package imports below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# imports resolve from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.archive.lookup import archived_task_ids  # noqa: E402
from pgai_agent_kanban.cm.approval_gate import (  # noqa: E402
    GATE_ID_RE,
    STANDING_COUNTED,
    STANDING_RETIRED,
    gate_standing,
)
from pgai_agent_kanban.cm.read_state_field import load_release_state, read_release_state_field  # noqa: E402
from pgai_agent_kanban.dashboard._rejected import quarantined_files  # noqa: E402
from pgai_agent_kanban.dashboard.scan_human_approvals import approve_command, reject_command  # noqa: E402
from pgai_agent_kanban.lib.bundle_items import stuck_requirements  # noqa: E402
from pgai_agent_kanban.discovery.eligibility import list_eligible_requirements  # noqa: E402
from pgai_agent_kanban.discovery.items import bug_severity, scan_unhandled_items  # noqa: E402
from pgai_agent_kanban.lib import (  # noqa: E402
    active_provider,
    defer_posture,
    ini,
    md_fields,
    provider_pause,
    provider_refusal,
)
from pgai_agent_kanban.lib.error_contract import emit_error_contract  # noqa: E402
from pgai_agent_kanban.lib import refusal_ledger  # noqa: E402
from pgai_agent_kanban.lib import semver  # noqa: E402
from pgai_agent_kanban.lib.filename_contract import (  # noqa: E402
    INTAKE_REQUIREMENTS_RE,
    TARGET_EXPLICIT,
    TARGET_MISMATCH,
    TARGET_NEXT_PATCH,
    filename_semantics_eligible,
    is_three_part_version,
    project_version_semantics,
    renamed_for_target,
    requirements_target,
    suggest_semver_requirements_name,
    target_fix,
    target_section_sed,
)
from pgai_agent_kanban.lib.released_version import last_released_version  # noqa: E402
from pgai_agent_kanban.lib.temp_root import resolve_temp_root, temp_root_problem  # noqa: E402
from pgai_agent_kanban.lib.terminal_states import NEEDS_OPERATOR_STATE, OPEN_STATE, canonical_state  # noqa: E402
from pgai_agent_kanban.lib.timeutil import format_iso, try_parse_iso  # noqa: E402
from pgai_agent_kanban.lib.wake_start_refusal import (  # noqa: E402
    STAGE_SETTINGS,
    WakeStartRefusal,
    read_wake_start_refusal,
)
from pgai_agent_kanban.lib.version_ceiling import (  # noqa: E402
    CeilingValueError,
    exceeded_ceiling,
    project_cfg_file,
    read_ceilings,
)
from pgai_agent_kanban.ops import locks as ops_locks  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.ops.errors import OpsError  # noqa: E402
from pgai_agent_kanban.ops.scheduler_path import (  # noqa: E402
    KIND_NONE,
    SOURCE_BUNDLED,
    SchedulerPath,
    read_scheduler_path,
)
from pgai_agent_kanban.overwatch import inbox as operator_inbox  # noqa: E402
from pgai_agent_kanban.overwatch.halt_provenance import (  # noqa: E402
    halt_error,
    installed_script_command,
    unhalt_command,
    unhalt_global_command,
)
from pgai_agent_kanban.task_status import read_section, section_value  # noqa: E402

__all__ = [
    "CLI_VERBS",
    "DecisionEvent",
    "EXIT_BLOCKED",
    "EXIT_HALTED",
    "EXIT_IDLE",
    "EXIT_REFUSED",
    "EXIT_RUNNING",
    "EXIT_RUNNING_STALLED",
    "EXIT_STUCK_LOCK",
    "PendingBundle",
    "PostureDetail",
    "ProjectDetails",
    "ProjectVerdict",
    "QueueEntry",
    "QueueTail",
    "ReleaseLockDetail",
    "STALL_THRESHOLD_MINUTES",
    "UnresolvedProject",
    "VerdictReport",
    "render_report_blocks",
    "render_why_details",
    "render_why_lines",
    "resolve_project_verdict",
    "resolve_verdicts",
    "task_state",
    "verdicts_json",
]

#: The ops CLI verbs this module serves (``ops/__main__.py`` routes them here).
CLI_VERBS: tuple[str, ...] = ("resolve_verdicts",)

VERDICT_RUNNING = "RUNNING"
VERDICT_BLOCKED = "BLOCKED"
VERDICT_HALTED = "HALTED"
VERDICT_STUCK_LOCK = "STUCK-LOCK"
VERDICT_IDLE = "IDLE"

EXIT_RUNNING = 0
EXIT_REFUSED = 1
EXIT_IDLE = 2
EXIT_RUNNING_STALLED = 3
EXIT_BLOCKED = 4
EXIT_HALTED = 5
EXIT_STUCK_LOCK = 6

#: Whole minutes in WORKING from which a RUNNING lane is reported stalled:
#: about thirty missed two-minute wake windows without a state transition.
STALL_THRESHOLD_MINUTES = 60
#: Environment name of the fixed "now" (epoch seconds) the verdict uses.
NOW_EPOCH_ENV = "VERDICT_NOW_EPOCH"
#: Characters of an OVERWATCH decision's outcome shown before it is cut.
DECISION_OUTCOME_LIMIT = 200
#: Entries shown from the end of each queue file.
QUEUE_TAIL_LENGTH = 5
#: The error field of a project with no directory.
UNRESOLVED_ERROR = "project directory not found"
#: The record the wake keeps, under a task's folder, while the provider session of a
#: DONE or WONT-DO task is still running (team/scripts/lib/wake_done_linger.sh).
DONE_LINGER_RECORD = "logs/done-linger.txt"
#: Seconds past a linger record's ``stop_at`` after which it is read as left behind
#: by a wake that was itself stopped: the stop and the drain after it each wait
#: up to ``kill_grace_seconds`` (default 30) for the provider's group to empty.
DONE_LINGER_RECORD_SLACK_SECONDS = 300

_NO_PROVENANCE = ops_locks.NO_PROVENANCE
_HOUSEKEEPING_DIRS = frozenset({"archive", "queues", "plans"})
_NONTERMINAL_QUEUED = frozenset({"BACKLOG", "WAITING"})
_TERMINAL_STATES = frozenset({"DONE", "WONT-DO"})
_LINGER_FIELD_RE = re.compile(r"\s*([A-Za-z_]+)\s*=\s*(\S*)\s*")
_BACKLOG_SUFFIX = "_backlog.md"
_BUNDLE_RE = re.compile(r".*-(bugfix|priority)-bundle-.*\.md", re.DOTALL)
_VERSION_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
#: The ``## RC Opened By Task`` value cm/open-rc.sh writes when run by hand with no task id.
_HAND_OPENED_RC_TASK = "cm/open-rc.sh (manual)"
_DIGITS_RE = re.compile(r"[0-9]+")
# A ``## Prerequisites`` body: its ``<!-- -->`` comments, and the separators between ids.
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_PREREQ_SPLIT_RE = re.compile(r"[\s,]+")
# POSIX [[:space:]] and the blanks xargs splits on.
_SPACE = " \t\n\r\v\f"
_XARGS_BLANKS = " \t"
_QUEUE_LINE_RE = re.compile(r"[ \t\n\r\v\f]*-[ \t\n\r\v\f]*\[(.)\][ \t\n\r\v\f]+([^ \t\n\r\v\f]+)", re.DOTALL)
_MARKER_LINE_RE = re.compile(r"([A-Za-z_]+):[ \t\n\r\v\f]*(.*)", re.DOTALL)
# The ``decision: kind=... name=... source=<subject> result=...`` evidence
# bullet the decision wake writes on every event it records.
_DECISION_SUBJECT_RE = re.compile(r"\s*-?\s*decision:.*?\bsource=(\S+)")
#: The lane the decision wake stamps on its events (overwatch.decision_executor).
_DECISION_WAKE_LANE = "decision-wake"
#: The value ``## Active RC`` and a decision's ``Version:`` hold when no RC is open.
_NO_RC = "none"
#: The operator stop file's name under the kanban root when ``[wake] stop_file``
#: is not set, and its old place under the temp root (config_loader.sh's
#: ``_config_wake_stop_file_resolve_into`` and wake_common.sh's
#: ``wake_stop_file_present`` hold the same two).
_STOP_FILE_DEFAULT_NAME = "STOP"
_STOP_FILE_OLD_PLACE = "wakeup/stop"
#: The ``set-version-ceiling.sh`` flag that sets each ceiling key.
_CEILING_FLAGS = {"max_major": "--major", "max_minor": "--minor", "max_patch": "--patch"}
#: The ``vX.Y.Z`` component (0 major, 1 minor, 2 patch) each ceiling key caps.
_CEILING_COMPONENTS = {"max_major": 0, "max_minor": 1, "max_patch": 2}

PathLike = Union[str, "os.PathLike[str]"]


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ProjectVerdict:
    """One project's verdict.

    Attributes:
        project:          The project name.
        verdict:          RUNNING, BLOCKED, HALTED, STUCK-LOCK or IDLE.
        exit_code:        The code ``why.sh`` exits with for it.
        cause:            Why the verdict is what it is.
        remedy:           The runnable fix, or a "none needed ..." fragment.
        line:             ``<project>: <VERDICT> — ...``: verdict, cause and
                          remedy in the one sentence ``why.sh`` prints.
        task_id:          The WORKING, BLOCKED or lingering task (RUNNING and BLOCKED only).
        task_state:       ``WORKING`` or ``BLOCKED``, or ``DONE``/``WONT-DO`` for a
                          task whose session still runs (RUNNING and BLOCKED only).
        minutes_in_state: Whole minutes in that state (RUNNING only).
    """

    project: str
    verdict: str
    exit_code: int
    cause: str
    remedy: str
    line: str
    task_id: str = ""
    task_state: str = ""
    minutes_in_state: int | None = None


@dataclasses.dataclass(frozen=True)
class UnresolvedProject:
    """A named project with no directory: no verdict was reached.

    Attributes:
        project:      The name asked about.
        project_root: Where its directory would be.
        error:        :data:`UNRESOLVED_ERROR`.
        registered:   Whether projects.cfg registers the name (None when
                      projects.cfg could not be read).
        registry:     The names projects.cfg registers, in its order.
        kanban_root:  The kanban root, for the installed command a remedy names.
    """

    project: str
    project_root: str
    error: str = UNRESOLVED_ERROR
    registered: bool | None = True
    registry: tuple[str, ...] = ()
    kanban_root: str = ""

    @property
    def cause(self) -> str:
        """Return the cause text: what was checked -- the registration and the missing directory."""
        if self.registered is None:
            return f"{self.project} has no directory at {self.project_root} (projects.cfg could not be read)"
        if self.registered:
            return f"{self.project} is registered but has no directory at {self.project_root}"
        return f"{self.project} is not registered in projects.cfg and has no directory at {self.project_root}"

    @property
    def remedy(self) -> str:
        """Return the remedy text: check the name against projects.cfg or restore the directory.

        For a name projects.cfg does not register, the registered names, or
        with none registered the installed ``create-project.sh`` command.
        """
        if self.registered is False and self.registry:
            return f"check the name against projects.cfg (registered: {', '.join(self.registry)})"
        if self.registered is False:
            create = installed_script_command(self.kanban_root, "create-project.sh", "--project", self.project)
            return f"no project is registered in projects.cfg; to create this one, run: {create}"
        return (
            "check the project name against projects.cfg, or restore the missing project "
            "directory if it was deleted in error"
        )

    @property
    def line(self) -> str:
        """Return the one line ``why.sh`` prints for this project in place of a verdict line."""
        return f"{self.project}: unresolved — {self.error}; cause: {self.cause}; remedy: {self.remedy}"


@dataclasses.dataclass(frozen=True)
class ReleaseLockDetail:
    """One of the project's locks, as the details report it.

    Attributes:
        path:         The lock file.
        record:       Its raw provenance record.
        age_seconds:  Seconds since the file was last refreshed (now - mtime).
        held_seconds: Seconds since the record's ``acquired_at``; None when
                      the record carries none (a pre-upgrade lock).
        provenance:   ``holder=... pid=... op=... task=...`` or ``(no provenance recorded)``.
        violation:    True when the lock carries no provenance record.
    """

    path: str
    record: str
    age_seconds: int
    held_seconds: int | None
    provenance: str
    violation: bool


@dataclasses.dataclass(frozen=True)
class QueueEntry:
    """One queue-file line: its raw marker, task id and the task's real state.

    ``status_state`` is the live task's ``## State``, ``(blank)`` or
    ``(no status.md)``; for an item that is not live but is archived it is
    the archived item's state followed by `` (archived)`` (see
    :func:`_archived_entry_state`).
    """

    marker: str
    task_id: str
    status_state: str


@dataclasses.dataclass(frozen=True)
class QueueTail:
    """The last entries of one ``<agent>_backlog.md``."""

    agent: str
    entries: tuple[QueueEntry, ...]


@dataclasses.dataclass(frozen=True)
class PendingBundle:
    """A requirements bundle whose ``## Status`` is neither ``done`` nor ``wont-do``."""

    name: str
    status: str


@dataclasses.dataclass(frozen=True)
class PostureDetail:
    """The posture in force.

    Attributes:
        halt_state: ``normal``, ``halted`` or ``draining``.
        halt_event: The HALT event or HALT-AFTER token (``""`` when none).
        defer:      The resolved deferral posture.
        active_rc:  ``none`` or the ``vX.Y.Z`` in ``## Active RC``.
        halt_after_event: The token of a HALT-AFTER pending beside the
                    project's HALT (``""`` when its token cannot be read),
                    or ``None`` when no HALT-AFTER is pending beside a HALT.
                    That HALT-AFTER promotes once the HALT is cleared.
    """

    halt_state: str
    halt_event: str
    defer: defer_posture.DeferPosture
    active_rc: str
    halt_after_event: str | None = None


@dataclasses.dataclass(frozen=True)
class ProjectDetails:
    """What ``--details`` adds for one project.

    Attributes:
        locks:           The project's locks.
        stale_threshold: Their stale-lock threshold.
        queue_tails:     One per queue file; None when the project has no
                         queues directory or no queue file in it.
        posture:         None when the deferral posture refused.
        posture_error:   The refusal, when it refused.
        pending_bundles: Pending requirements bundles.
        now:             The epoch second the lock ages were read at.
        kanban_root:     The kanban root the details were read from; the
                         commands and files the text renders name what is
                         installed under it.
    """

    locks: tuple[ReleaseLockDetail, ...]
    stale_threshold: ops_locks.StaleThreshold
    queue_tails: tuple[QueueTail, ...] | None
    posture: PostureDetail | None
    posture_error: defer_posture.DeferPostureError | None
    pending_bundles: tuple[PendingBundle, ...]
    now: int
    kanban_root: str


@dataclasses.dataclass(frozen=True)
class VerdictReport:
    """Every verdict asked for, in order, and the details when asked for."""

    entries: tuple[ProjectVerdict | UnresolvedProject, ...]
    details: ProjectDetails | None = None

    @property
    def worst_exit_code(self) -> int:
        """The highest verdict exit code (0 when there is no verdict)."""
        return max((e.exit_code for e in self.entries if isinstance(e, ProjectVerdict)), default=0)


@dataclasses.dataclass(frozen=True)
class DecisionEvent:
    """The last ``## OVERWATCH Decision`` event of release-state.md.

    Attributes:
        lane:      The ``Lane:`` value (``A``/``B``/``C`` or ``decision-wake``).
        version:   The ``Version:`` value (``none`` when no RC was open).
        outcome:   The ``Outcome:`` value.
        timestamp: The ``Timestamp:`` value (``""`` when absent).
        subject:   The ``source=`` of its ``decision:`` evidence line -- what
                   a decision-wake event was about (``halt:<project>``, a
                   task id, a project name); ``""`` when it carries none.
    """

    lane: str
    version: str
    outcome: str
    timestamp: str = ""
    subject: str = ""


# ---------------------------------------------------------------------------
# Reading files as the shell tools read them
# ---------------------------------------------------------------------------


def _read_text(path: PathLike) -> str | None:
    """The file's text, undecodable bytes kept as surrogates; None when unreadable."""
    try:
        data = pathlib.Path(path).read_bytes()
    except OSError:
        return None
    return data.decode("utf-8", errors="surrogateescape")


def _is_text(data: str) -> bool:
    """False for what grep treats as binary: a NUL byte or an encoding error."""
    return "\x00" not in data and not any("\udc80" <= ch <= "\udcff" for ch in data)


def _read_lines(text: str) -> list[str]:
    """Lines a ``while IFS= read -r`` loop sees: a final line without a newline is not read."""
    return text.split("\n")[:-1]


def _lstrip_space(value: str) -> str:
    return value.lstrip(_SPACE)


def _xargs_tokens(line: str) -> list[str] | None:
    """Split *line* the way xargs splits its input; None on an unmatched quote."""
    tokens: list[str] = []
    current: list[str] = []
    in_token = False
    quote = ""
    chars = iter(line)
    for ch in chars:
        if quote:
            if ch == quote:
                quote = ""
            else:
                current.append(ch)
            continue
        if ch in _XARGS_BLANKS:
            if in_token:
                tokens.append("".join(current))
                current, in_token = [], False
            continue
        in_token = True
        if ch in ("'", '"'):
            quote = ch
        elif ch == "\\":
            current.append(next(chars, "\n"))
        else:
            current.append(ch)
    if quote:
        return None
    if in_token:
        tokens.append("".join(current))
    return tokens


_ECHO_ESCAPES = {"\\": "\\", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def _echo_escapes(text: str) -> tuple[str, bool]:
    """Interpret echo -e escapes; True in the second slot when ``\\c`` stopped the output."""
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if ch == "\\" and nxt == "c":
            return "".join(out), True
        if ch == "\\" and nxt in _ECHO_ESCAPES:
            out.append(_ECHO_ESCAPES[nxt])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out), False


def _xargs_echo(line: str) -> str:
    """What ``printf '%s\\n' LINE | xargs`` prints, trailing newlines removed.

    xargs splits on blanks with quote and backslash rules and runs echo on
    the words: leading ``-n``/``-e``/``-E`` words are echo's options. An
    unmatched quote prints nothing.
    """
    tokens = _xargs_tokens(line)
    if tokens is None:
        return ""
    newline, escapes = True, False
    while tokens and re.fullmatch(r"-[neE]+", tokens[0]):
        for flag in tokens.pop(0)[1:]:
            if flag == "n":
                newline = False
            else:
                escapes = flag == "e"
    text = " ".join(tokens)
    if escapes:
        text, _stopped = _echo_escapes(text)
    return text.rstrip("\n") if newline or text.endswith("\n") else text


def task_state(status_file: PathLike) -> str:
    """The first non-blank line under ``## State`` in *status_file*, blank-normalised.

    The section is read by :func:`task_status.read_section` with
    ``heading_prefix``: the heading is any line starting ``## State``, and
    the next level-2 heading ends the section. The value is read the way
    the shell reader did -- words joined by single spaces, quotes removed,
    an unmatched quote reading as no value. ``""`` when the file is
    unreadable or carries no value.
    """
    text = _read_text(status_file)
    if text is None:
        return ""
    body = read_section(text, "State", heading_prefix=True)
    if not body:
        return ""
    return _xargs_echo(body.split("\n", 1)[0])


def _mtime(path: str, fallback: int) -> int:
    """The path's own mtime in whole seconds (a link is not followed), or *fallback*."""
    try:
        return os.lstat(path).st_mtime_ns // 1_000_000_000
    except OSError:
        return fallback


def _read_tab_fields(line: str, count: int) -> list[str]:
    """Split *line* on tabs the way ``IFS=$'\\t' read -r`` fills *count* names.

    Runs of tabs separate fields, and leading and trailing tabs are dropped;
    the last name takes the rest of the line.
    """
    rest = line.strip("\t")
    fields: list[str] = []
    for _ in range(count - 1):
        head, sep, tail = rest.partition("\t")
        fields.append(head)
        rest = tail.lstrip("\t") if sep else ""
    fields.append(rest)
    return fields


# ---------------------------------------------------------------------------
# Verdict inputs
# ---------------------------------------------------------------------------


def _disabling_value(kanban_root: str, project: str) -> str | None:
    """The ``enabled`` value that disables *project* in projects.cfg, or None while it is enabled.

    The same answer the wake, discovery and OVERWATCH loops skip on
    (:func:`pgai_agent_kanban.lib.ini.project_enabled`), so ``why`` never
    calls a project idle that the wake is still dispatching for. The value
    is returned as :func:`pgai_agent_kanban.lib.ini.parse_project_enabled`
    reads it: inline comment stripped, surrounding blanks trimmed, case kept.
    """
    try:
        if ini.project_enabled(kanban_root, project):
            return None
        for entry in ini.projects_registry(kanban_root):
            if entry.name == project:
                return ini.strip_inline_comment(entry.options.get("enabled") or "").strip()
    except (ini.IniError, UnicodeDecodeError):
        return None
    return None


@dataclasses.dataclass(frozen=True)
class _Linger:
    """A DONE or WONT-DO task whose provider session the wake still waits on."""

    task_id: str
    state: str
    reached_at: int
    stop_at: int


@dataclasses.dataclass
class _TaskScan:
    working_id: str = ""
    working_mtime: int = 0
    blocked_id: str = ""
    blocked_mtime: int = 0
    nonterminal: int = 0
    linger: _Linger | None = None


def _done_linger(task_dir: str, task_id: str, state: str, now: int) -> _Linger | None:
    """The task's linger record (:data:`DONE_LINGER_RECORD`) while it is in force, else None.

    Lines are ``key=value``, blanks around either tolerated; a record without
    whole-number ``reached_at`` and ``stop_at``, or whose ``stop_at`` is more
    than :data:`DONE_LINGER_RECORD_SLACK_SECONDS` before *now*, is None.
    *state* is the task's own ``## State``.
    """
    text = _read_text(f"{task_dir}/{DONE_LINGER_RECORD}")
    if text is None:
        return None
    fields: dict[str, str] = {}
    for line in text.splitlines():
        match = _LINGER_FIELD_RE.fullmatch(line)
        if match:
            fields[match.group(1)] = match.group(2)
    reached, stop = fields.get("reached_at", ""), fields.get("stop_at", "")
    if not (_DIGITS_RE.fullmatch(reached) and _DIGITS_RE.fullmatch(stop)):
        return None
    if now > int(stop) + DONE_LINGER_RECORD_SLACK_SECONDS:
        return None
    return _Linger(task_id, state, int(reached), int(stop))


def _status_files(tasks_dir: str) -> list[str]:
    """Every ``status.md`` at most two levels under *tasks_dir*, by path.

    Directories are descended without following links; a linked
    *tasks_dir* itself is not descended.
    """
    if os.path.islink(tasks_dir):
        return []
    found: list[str] = []
    try:
        top = list(os.scandir(tasks_dir))
    except OSError:
        return []
    for entry in top:
        path = f"{tasks_dir}/{entry.name}"
        if entry.name == "status.md":
            found.append(path)
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            is_dir = False
        if not is_dir:
            continue
        try:
            if any(child.name == "status.md" for child in os.scandir(path)):
                found.append(f"{path}/status.md")
        except OSError:
            continue
    return sorted(found)


def _scan_tasks(project_root: str, now: int | None = None) -> _TaskScan:
    """The most recently modified WORKING and BLOCKED tasks and the non-terminal count.

    Housekeeping directories (archive, queues, plans) are skipped; a task
    with no state reads as BACKLOG; DONE, WONT-DO and anything unrecognised
    are terminal. Equal mtimes keep the first task in path order. With
    *now*, a DONE or WONT-DO task whose linger record is in force
    (:func:`_done_linger`) is kept as ``linger``: the one with the latest
    ``reached_at``.
    """
    scan = _TaskScan()
    tasks_dir = f"{project_root}/tasks"
    if not os.path.isdir(tasks_dir):
        return scan
    for status_file in _status_files(tasks_dir):
        task_dir = status_file[: -len("/status.md")]
        task_id = task_dir.rsplit("/", 1)[-1]
        if task_id in _HOUSEKEEPING_DIRS:
            continue
        state = task_state(status_file) or "BACKLOG"
        if state == "WORKING":
            scan.nonterminal += 1
            mtime = _mtime(status_file, 0)
            if not scan.working_id or mtime > scan.working_mtime:
                scan.working_id, scan.working_mtime = task_id, mtime
        elif state == "BLOCKED":
            scan.nonterminal += 1
            mtime = _mtime(status_file, 0)
            if not scan.blocked_id or mtime > scan.blocked_mtime:
                scan.blocked_id, scan.blocked_mtime = task_id, mtime
        elif state in _NONTERMINAL_QUEUED:
            scan.nonterminal += 1
        elif now is not None and state in _TERMINAL_STATES:
            linger = _done_linger(task_dir, task_id, state, now)
            if linger is not None and (scan.linger is None or linger.reached_at > scan.linger.reached_at):
                scan.linger = linger
    return scan


@dataclasses.dataclass(frozen=True)
class _GateWait:
    """A queued task (*waiter*) whose prerequisites name approval gate *gate* of release *version*."""

    waiter: str
    gate: str
    version: str


def _prerequisite_tokens(readme: str) -> list[str]:
    """Every token of the ``## Prerequisites`` section of *readme*, as the wake splits it.

    ``<!-- -->`` comments are dropped; tokens are separated by commas and
    whitespace, with list dashes, bullets and backticks stripped. A missing
    or unreadable README has none.
    """
    text = _read_text(readme)
    if text is None:
        return []
    body = _HTML_COMMENT_RE.sub("", read_section(text, "Prerequisites") or "")
    return [token for raw in _PREREQ_SPLIT_RE.split(body) if (token := raw.strip("-*`"))]


def _queued_gate_waits(project_root: str) -> Iterator[_GateWait]:
    """Each approval-gate prerequisite of each queued task, as ``(waiter, gate, version)``.

    Queued tasks (BACKLOG or WAITING; housekeeping directories skipped) are
    read in path order and their prerequisites in the order listed; only
    tokens of the approval-gate shape (``HUMAN-APPROVE-vX.Y.Z-NNN``,
    :data:`GATE_ID_RE`) are yielded.
    """
    tasks_dir = f"{project_root}/tasks"
    if not os.path.isdir(tasks_dir):
        return
    for status_file in _status_files(tasks_dir):
        task_dir = status_file[: -len("/status.md")]
        waiter = task_dir.rsplit("/", 1)[-1]
        if waiter in _HOUSEKEEPING_DIRS or (task_state(status_file) or "BACKLOG") not in _NONTERMINAL_QUEUED:
            continue
        for token in _prerequisite_tokens(f"{task_dir}/README.md"):
            match = GATE_ID_RE.match(token)
            if match:
                yield _GateWait(waiter, token, f"v{match.group('version')}")


def _rejected_approval_gate(project_root: str) -> _GateWait | None:
    """The first queued task waiting on an approval gate that was rejected, else None.

    A queued (BACKLOG or WAITING) task whose ``## Prerequisites`` names an
    approval gate (``HUMAN-APPROVE-vX.Y.Z-NNN``, :data:`GATE_ID_RE`) whose
    ``## State`` is WONT-DO is held for good: the wake meets a gate only at
    DONE, and WONT-DO is what rejecting it sets. Tasks are read in path
    order and their prerequisites in the order listed. A gate that is still
    pending, or has no live folder, is not a rejection; nor is one that does
    not count under release.sh's per-cut rule (:func:`gate_standing` with
    the project's release-state.md: a gate a cancel retired, or one of an
    earlier cut of the open version).
    """
    tasks_dir = f"{project_root}/tasks"
    standing: dict[str, str] = {}
    for wait in _queued_gate_waits(project_root):
        if task_state(f"{tasks_dir}/{wait.gate}/status.md").upper() != "WONT-DO":
            continue
        if wait.gate not in standing:
            standing.update(gate_standing(tasks_dir, [wait.gate], f"{project_root}/release-state.md"))
        if standing[wait.gate] == STANDING_COUNTED:
            return wait
    return None


def _retired_approval_gate(project_root: str) -> _GateWait | None:
    """The first queued task waiting on an approval gate a cancel retired, else None.

    A retired gate (:func:`gate_standing` answers ``retired``, whatever its
    State and whatever cut of its version is open) holds the task waiting on
    it for good: that task belongs to the cancelled cut, and only retiring
    the task itself (``wontdo.sh``) clears it. A gate with no live folder is
    not one. Tasks are read in path order and their prerequisites in the
    order listed.
    """
    tasks_dir = f"{project_root}/tasks"
    standing: dict[str, str] = {}
    for wait in _queued_gate_waits(project_root):
        if wait.gate not in standing:
            standing.update(gate_standing(tasks_dir, [wait.gate], f"{project_root}/release-state.md"))
        if standing[wait.gate] == STANDING_RETIRED:
            return wait
    return None



@dataclasses.dataclass(frozen=True)
class _PendingGate:
    gate: str
    version: str


def _prerequisites_met(tasks_dir: str, tokens: list[str]) -> bool:
    """True when every prerequisite in *tokens* no longer holds its waiter, as the wake decides.

    A task is met at DONE or WONT-DO, an approval gate (:data:`GATE_ID_RE`)
    only at DONE; a token with no live folder is met when it is archived
    (:func:`archived_task_ids`). ``none`` is skipped; anything else unread
    or unnamed is unmet.
    """
    missing: list[str] = []
    for token in tokens:
        if token.lower() == "none":
            continue
        if "/" in token or token in (".", ".."):
            return False
        if not os.path.isdir(f"{tasks_dir}/{token}"):
            missing.append(token)
            continue
        state = task_state(f"{tasks_dir}/{token}/status.md").upper()
        met = ("DONE",) if GATE_ID_RE.match(token) else ("DONE", "WONT-DO")
        if state not in met:
            return False
    return not missing or len(archived_task_ids(tasks_dir, missing)) == len(set(missing))


def _pending_approval_gate(project_root: str) -> _PendingGate | None:
    """The first approval gate that waits on a person, else None.

    A ``HUMAN-APPROVE-vX.Y.Z-NNN`` task (:data:`GATE_ID_RE`) still queued
    (BACKLOG or WAITING) whose own ``## Prerequisites`` are all met
    (:func:`_prerequisites_met`) has nothing left to wait on but its
    approval, and no wake advances a human task. Only a gate that counts
    under release.sh's per-cut rule (:func:`gate_standing`) is one. Tasks
    are read in path order.
    """
    tasks_dir = f"{project_root}/tasks"
    if not os.path.isdir(tasks_dir):
        return None
    for status_file in _status_files(tasks_dir):
        task_dir = status_file[: -len("/status.md")]
        gate = task_dir.rsplit("/", 1)[-1]
        match = GATE_ID_RE.match(gate)
        if not match or (task_state(status_file) or "BACKLOG") not in _NONTERMINAL_QUEUED:
            continue
        if gate_standing(tasks_dir, [gate], f"{project_root}/release-state.md")[gate] != STANDING_COUNTED:
            continue
        if _prerequisites_met(tasks_dir, _prerequisite_tokens(f"{task_dir}/README.md")):
            return _PendingGate(gate, f"v{match.group('version')}")
    return None


@dataclasses.dataclass(frozen=True)
class _PendingIntake:
    """Intake files no task exists for yet, as project-relative paths.

    Attributes:
        waiting:  Files the next PM wake's discovery pass picks up.
        deferred: Bugs held back by the deferral rule.
        level:    The resolved ``deferred_bug_level`` (``""`` when nothing is deferred).
    """

    waiting: tuple[str, ...] = ()
    deferred: tuple[str, ...] = ()
    level: str = ""


def _pending_requirements(project_root: str) -> list[str]:
    """``requirements/<name>`` for every requirements file whose ``## Status`` is ``open`` or absent.

    The files intake routes to requirements/ (``v[0-9]*.md``), README.md
    aside, read in name order.  The status is the first word of the
    section's value read through ``canonical_state``, as discovery reads
    it, so ``open,``, ``**open**`` and ``open (see notes)`` are ``open``;
    an empty section is pending, and ``running`` (PM has it), ``done`` or
    any other state is not.
    """
    requirements = f"{project_root}/requirements"
    if not os.path.isdir(requirements) or os.path.islink(requirements):
        return []
    try:
        names = sorted(entry.name for entry in os.scandir(requirements) if entry.is_file())
    except OSError:
        return []
    pending = []
    for name in names:
        if not INTAKE_REQUIREMENTS_RE.match(name):
            continue
        text = _read_text(f"{requirements}/{name}")
        if text is None:
            continue
        tokens = section_value(_json_text(text), "Status", closed_fences=True).split()
        if not tokens or canonical_state(tokens[0]) == OPEN_STATE:
            pending.append(f"requirements/{name}")
    return pending


def _intake_candidates(project_root: str, folder: str, prefix: str) -> list[str]:
    """The discovery scan's bundling candidates in *folder* (:func:`scan_unhandled_items`), absolute.

    Its narration is discarded and nothing is written; an unreadable
    folder has none.
    """
    directory = pathlib.Path(project_root, folder)
    if not directory.is_dir() or directory.is_symlink():
        return []
    try:
        requirements = pathlib.Path(project_root, "requirements")
        return scan_unhandled_items(directory, prefix, requirements_dir=requirements, err=io.StringIO())
    except (OSError, UnicodeError):
        return []


def _pending_intake(kanban_root: str, project: str, project_root: str) -> _PendingIntake:
    """What waits in the project's intake folders with no task for it yet. Read-only.

    Requirements files as :func:`_pending_requirements` reads them, then
    the bug and priority files discovery would bundle. A bug whose
    ``**Severity:**`` the resolved deferral posture defers
    (:func:`defer_posture.severity_defer_decision`) is listed as deferred;
    a posture that refuses to resolve defers nothing here.
    """
    waiting = _pending_requirements(project_root)
    deferred: list[str] = []
    bugs = _intake_candidates(project_root, "bugs", "BUG-")
    level = ""
    if bugs:
        try:
            posture = defer_posture.resolve_defer_posture(kanban_root, project)
        except defer_posture.DeferPostureError:
            posture = None
        if posture is not None and posture.deferring:
            level = posture.deferred_bug_level.value
    for path in bugs:
        name = f"bugs/{os.path.basename(path)}"
        try:
            severity = bug_severity(path) if level else ""
        except OSError:
            severity = ""
        if level and defer_posture.severity_defer_decision(severity, level) == "deferred":
            deferred.append(name)
        else:
            waiting.append(name)
    priority = _intake_candidates(project_root, "priority", "PRIORITY-")
    waiting.extend(f"priority/{os.path.basename(path)}" for path in priority)
    return _PendingIntake(tuple(waiting), tuple(deferred), level if deferred else "")


def _folder_breakdown(paths: Sequence[str]) -> str:
    """``a in bugs/, b in requirements/``: how many of *paths* each intake folder holds, in name order."""
    folders: dict[str, int] = {}
    for path in paths:
        folder = path.split("/", 1)[0]
        folders[folder] = folders.get(folder, 0) + 1
    return ", ".join(f"{count} in {folder}/" for folder, count in sorted(folders.items()))


def _intake_count(paths: Sequence[str]) -> str:
    """``N files are waiting in intake (a in bugs/, b in requirements/)``: the folders in name order."""
    return f"{len(paths)} files are waiting in intake ({_folder_breakdown(paths)})"


@dataclasses.dataclass(frozen=True)
class _ParkedItem:
    """A bug or priority file at ``needs-operator``: discovery skips it until an inbox answer reopens it.

    Attributes:
        path:    The project-relative file (``bugs/BUG-NNNN-<slug>.md``).
        key:     The key ``reset.sh`` takes for it (``BUG-NNNN``).
        entries: The open operator-inbox entries whose ``Source`` names it, in file order.
    """

    path: str
    key: str
    entries: tuple[str, ...]


_PARKED_FOLDERS = (("bugs", "BUG-"), ("priority", "PRIORITY-"))
_ITEM_KEY_RE = re.compile(r"(?:BUG|PRIORITY)-[0-9]+", re.IGNORECASE)


def _open_entries_by_source(kanban_root: str, project: str) -> dict[str, list[str]]:
    """``Source`` (lowercased, ``.md`` dropped) -> the open inbox entry ids naming it; empty when unreadable."""
    try:
        entries = operator_inbox.list_open(_lock_ctx(kanban_root), project)
    except operator_inbox.InboxError:
        return {}
    by_source: dict[str, list[str]] = {}
    for entry in entries:
        source = entry.source.strip()
        source = source[: -len(".md")] if source.lower().endswith(".md") else source
        by_source.setdefault(source.lower(), []).append(entry.entry_id)
    return by_source


def _needs_operator_items(kanban_root: str, project: str, project_root: str) -> tuple[_ParkedItem, ...]:
    """Every ``bugs/`` and ``priority/`` file whose ``## Status`` is ``needs-operator``, in folder and name order.

    That is the state discovery skips as waiting on an operator-inbox
    answer (``ops.write.set_needs_operator`` writes it, with an entry whose
    ``Source`` is the item's file name without ``.md``). Each item carries
    the open entries naming it by that name or by its bare ``BUG-NNNN`` key.
    """
    by_source: dict[str, list[str]] | None = None
    parked = []
    for folder, prefix in _PARKED_FOLDERS:
        directory = f"{project_root}/{folder}"
        if not os.path.isdir(directory) or os.path.islink(directory):
            continue
        try:
            names = sorted(
                entry.name
                for entry in os.scandir(directory)
                if entry.is_file() and entry.name.startswith(prefix) and entry.name.endswith(".md")
            )
        except OSError:
            continue
        for name in names:
            text = _read_text(f"{directory}/{name}")
            tokens = section_value(_json_text(text), "Status", closed_fences=True).split() if text is not None else []
            if not tokens or canonical_state(tokens[0]) != NEEDS_OPERATOR_STATE:
                continue
            if by_source is None:
                by_source = _open_entries_by_source(kanban_root, project)
            stem = name[: -len(".md")]
            match = _ITEM_KEY_RE.match(stem)
            key = match.group(0) if match else stem
            ids = list(by_source.get(stem.lower(), ()))
            ids.extend(i for i in by_source.get(key.lower(), ()) if i not in ids)
            parked.append(_ParkedItem(f"{folder}/{name}", key, tuple(ids)))
    return tuple(parked)


def _quarantined_count(project_root: str) -> int:
    """How many intake files discovery quarantined for the project, as ``list-rejected.sh`` lists them."""
    try:
        return len(quarantined_files(project_root, f"{project_root}/rejected"))
    except (OSError, UnicodeError):
        return 0


def _operator_held(
    kanban_root: str, project: str, parked: Sequence[_ParkedItem], quarantined: int
) -> tuple[list[str], list[str]]:
    """``(clauses, remedies)`` naming intake that waits on the operator: parked items and quarantined files.

    An item with an open inbox entry naming it is answered with the
    installed ``inbox.sh ... answer`` (answering returns it to ``open``);
    one with none is set back to ``open`` with the installed ``reset.sh``.
    Quarantined files are listed, with their reason and recovery command,
    by the installed ``list-rejected.sh``.
    """
    clauses: list[str] = []
    remedies: list[str] = []
    asked = [item for item in parked if item.entries]
    unasked = [item for item in parked if not item.entries]
    if asked:
        ids = [entry for item in asked for entry in item.entries]
        if len(asked) == 1:
            clauses.append(f"{asked[0].path} waits on an operator-inbox answer ({', '.join(ids)})")
        else:
            clauses.append(f"{len(asked)} items wait on operator-inbox answers ({', '.join(ids)})")
        for entry in ids:
            answer = installed_script_command(
                kanban_root, "inbox.sh", "--project", project, "answer", "--id", entry, "--answer", "TEXT"
            )
            remedies.append(f"answer {entry}: {answer} (answering returns its item to open)")
    if unasked:
        if len(unasked) == 1:
            clauses.append(f"{unasked[0].path} is at needs-operator with no open inbox entry naming it")
        else:
            paths = ", ".join(item.path for item in unasked)
            clauses.append(f"{len(unasked)} items are at needs-operator with no open inbox entry naming them ({paths})")
        for item in unasked:
            reset = installed_script_command(kanban_root, "reset.sh", "--project", project, "--key", item.key)
            remedies.append(f"run {reset} to set {item.key} back to open")
    if quarantined:
        files = "1 file is" if quarantined == 1 else f"{quarantined} files are"
        clauses.append(f"{files} quarantined in rejected/ and will not be picked up")
        listing = installed_script_command(kanban_root, "list-rejected.sh", "--project", project)
        remedies.append(f"run {listing} (it prints each file's reason and the recover-rejected.sh command)")
    return clauses, remedies


def _stuck_requirements_held(kanban_root: str, project: str, project_root: str) -> tuple[list[str], list[str]]:
    """``(clauses, remedies)`` naming the ``running`` requirements files nothing will ship.

    Every file ``lib.bundle_items.stuck_requirements`` lists -- operator
    requirements and generated bundles above the last release whose PM task
    ended or no longer exists, outside the Active RC -- is named, with the
    installed ``reset.sh`` that sets it back to ``open`` so the next pass
    plans it again. Read-only; both lists are empty when there is none.
    """
    stuck = stuck_requirements(pathlib.Path(project_root) / "requirements")
    clauses: list[str] = []
    remedies: list[str] = []
    for item in stuck:
        path = f"requirements/{item.path.name}"
        clauses.append(
            f"{path} reads running, but its PM task {item.pm_task} is {item.pm_state.upper()} and no release "
            "is open for it, so nothing will ship it"
        )
        reset = installed_script_command(kanban_root, "reset.sh", "--project", project, "--key", item.path.stem)
        remedies.append(f"run {reset} to have {path} planned again")
    return clauses, remedies


@dataclasses.dataclass(frozen=True)
class _CeilingHold:
    """Intake files a version ceiling keeps discovery from bundling or queueing for PM.

    Attributes:
        held:     The held files, project-relative, in intake order.
        key:      The ceiling key that refuses them (``max_patch``); ``""`` when a ceiling is unreadable.
        limit:    That ceiling's value (None when a ceiling is unreadable).
        version:  The version discovery would give them, which the ceiling refuses.
        cfg_file: The project config file the ceiling is read from (``project.cfg`` when there is none).
        error:    An unreadable ceiling's narrated line (:class:`CeilingValueError`); ``""`` otherwise.
    """

    held: tuple[str, ...]
    key: str
    limit: int | None
    version: str
    cfg_file: str
    error: str = ""


def _next_patch_slot(project_root: str, last_released: str, exclude: str = "") -> str:
    """The version discovery gives the next bug or priority bundle, or an ``auto`` requirements file.

    One patch above *last_released*, moved past every slot a requirements
    file already takes (``requirements/vX.Y.Z-*.md`` or ``vX.Y.Z.md``, the
    *exclude* file aside), as ``discovery_compute_next_patch`` does. Its
    release-tag check is left out: a release tag above the last released
    version takes a slot the verdict does not see.
    """
    match = re.fullmatch(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)", last_released)
    major, minor, patch = (int(part) for part in match.groups()) if match else (0, 0, 0)
    requirements = pathlib.Path(project_root, "requirements")
    excluded = pathlib.Path(project_root, exclude) if exclude else None
    while True:
        patch += 1
        candidate = f"v{major}.{minor}.{patch}"
        taken = [*requirements.glob(f"{candidate}-*.md"), requirements / f"{candidate}.md"]
        if not any(path.exists() and path != excluded for path in taken):
            return candidate


def _ceiling_holds(
    kanban_root: str, project: str, project_root: str, waiting: Sequence[str]
) -> tuple[_CeilingHold, ...]:
    """The version ceilings that hold *waiting* intake files back, one per ceiling and refused version. Read-only.

    Discovery checks the version it would give each file against the
    project's ``max_major`` / ``max_minor`` / ``max_patch``
    (:mod:`pgai_agent_kanban.lib.version_ceiling`): a bug or priority file
    gets the next patch slot (:func:`_next_patch_slot`); a requirements file
    on a semver project its explicit ``## Target Version``, or the next slot
    when that is ``auto``, as :func:`list_eligible_requirements` reads it. A
    file whose version exceeds a ceiling is held; an unreadable ceiling holds
    every file. Empty when nothing is held.
    """
    if not waiting:
        return ()
    cfg = project_cfg_file(pathlib.Path(project_root))
    cfg_path = str(cfg) if cfg is not None else f"{project_root}/project.cfg"
    try:
        ceilings = read_ceilings(cfg)
    except CeilingValueError as exc:
        return (_CeilingHold(tuple(waiting), "", None, "", cfg_path, str(exc)),)
    limits = {key: ceiling.limit for key, ceiling in ceilings.items()}
    if all(limit is None for limit in limits.values()):
        return ()
    last_released = last_released_version(kanban_root, project)
    targets: dict[str, str] = {}
    requirements = [path for path in waiting if path.startswith("requirements/")]
    if requirements and project_version_semantics(kanban_root, cfg) == "semver":
        try:
            listed = list_eligible_requirements(
                pathlib.Path(project_root, "requirements"),
                last_released,
                limits["max_minor"],
                limits["max_major"],
                limits["max_patch"],
                err=io.StringIO(),
            )
        except OSError:
            listed = []
        prefix = f"{project_root}/"
        for line in listed:
            path, _sep, suffix = line.partition(":")
            relative = os.path.relpath(path, project_root) if path.startswith(prefix) else path
            if relative not in requirements:
                continue
            if suffix == "auto":
                targets[relative] = _next_patch_slot(project_root, last_released, exclude=relative)
            elif suffix.startswith("ceiling-blocked:"):
                targets[relative] = suffix.split(":")[1]
    slot = ""
    groups: dict[tuple[str, str], list[str]] = {}
    for path in waiting:
        if path.startswith("requirements/"):
            version = targets.get(path, "")
        else:
            slot = slot or _next_patch_slot(project_root, last_released)
            version = slot
        key = exceeded_ceiling(version, limits)
        if key:
            groups.setdefault((key, version), []).append(path)
    return tuple(
        _CeilingHold(tuple(paths), key, limits[key], version, cfg_path) for (key, version), paths in groups.items()
    )


#: :attr:`_SkippedRequirement.reason`: a name the project's semver versions cannot use.
_SKIP_NAME = "name"
#: :attr:`_SkippedRequirement.reason`: a ``## Target Version`` that holds no label on a label project.
_SKIP_NO_LABEL = "no-label"
#: The suffix discovery's label listing gives a file whose ``## Target Version`` holds no label.
_AUTO_INVALID_SUFFIX = ":auto-invalid"


@dataclasses.dataclass(frozen=True)
class _SkippedRequirement:
    """A waiting requirements file discovery passes over on every pass, before reading its version.

    Attributes:
        path:      The file, project-relative.
        reason:    :data:`_SKIP_NAME` or :data:`_SKIP_NO_LABEL`.
        semantics: The project's ``version_semantics``.
        absolute:  The file, absolute.
        renamed:   For a name: the file renamed to the name ``intake.sh`` would propose, absolute; else ``""``.
    """

    path: str
    reason: str
    semantics: str
    absolute: str
    renamed: str = ""


def _skipped_requirements(
    kanban_root: str, project_root: str, waiting: Sequence[str]
) -> tuple[_SkippedRequirement, ...]:
    """The *waiting* requirements files discovery skips on every pass, by discovery's own answers. Read-only.

    On a semver project, a name ``lib.filename_contract.filename_semantics_eligible``
    refuses (no ``vX.Y.Z-<slug>.md`` shape) -- read from the name alone, no
    file opened -- with the name ``intake.sh`` would propose
    (``suggest_semver_requirements_name``). On any other project, a file
    ``discovery.eligibility.list_eligible_requirements`` lists as
    ``:auto-invalid`` (its ``## Target Version`` holds no label), the
    ``requirements/`` folder listed once. Empty when there is none.
    """
    requirements = [path for path in waiting if path.startswith("requirements/")]
    if not requirements:
        return ()
    semantics = project_version_semantics(kanban_root, project_cfg_file(pathlib.Path(project_root)))
    found = []
    if semantics.strip().lower() == "semver":
        for path in requirements:
            name = os.path.basename(path)
            eligible, _reason = filename_semantics_eligible(name, semantics)
            if not eligible:
                absolute = f"{project_root}/{path}"
                renamed = os.path.join(os.path.dirname(absolute), suggest_semver_requirements_name(name))
                found.append(_SkippedRequirement(path, _SKIP_NAME, semantics, absolute, renamed))
        return tuple(found)
    try:
        listed = list_eligible_requirements(
            pathlib.Path(project_root, "requirements"), "", version_semantics=semantics, err=io.StringIO()
        )
    except OSError:
        return ()
    for line in listed:
        if not line.endswith(_AUTO_INVALID_SUFFIX):
            continue
        path = f"requirements/{os.path.basename(line.removesuffix(_AUTO_INVALID_SUFFIX))}"
        if path in requirements:
            found.append(_SkippedRequirement(path, _SKIP_NO_LABEL, semantics, f"{project_root}/{path}"))
    return tuple(found)


def _skipped_clause(skipped: _SkippedRequirement) -> str:
    """The cause clause naming *skipped*'s file and why discovery passes over it."""
    if skipped.reason == _SKIP_NAME:
        return (
            f"{skipped.path} is waiting in intake but this project's {skipped.semantics} versions need a name "
            "vX.Y.Z-<slug>.md, so discovery skips it (semver-shape-required) and no PM wake picks it up"
        )
    return (
        f"{skipped.path} is waiting in intake but its ## Target Version holds no label (auto, next-patch or "
        f"absent), which this project's {skipped.semantics} versions cannot plan, so discovery skips it and no PM "
        "wake picks it up"
    )


def _skipped_remedy(skipped: _SkippedRequirement) -> str:
    """The fix for *skipped*: the rename to the name intake proposes (runnable), or the label to write."""
    if skipped.reason == _SKIP_NAME:
        return f"rename {skipped.path} to a name discovery takes: " + shlex.join(
            ["mv", skipped.absolute, skipped.renamed]
        )
    return f"write the label {skipped.path} is planned as under its ## Target Version"


@dataclasses.dataclass(frozen=True)
class _VersionMismatch:
    """A waiting requirements file whose ``## Target Version`` and file name name different versions.

    Attributes:
        path:      The file, project-relative.
        section:   The version its ``## Target Version`` names, as written when
                   it has not exactly three numbers (``v0.4``).
        name:      The version its file name carries, ``""`` when none.
        renamed:   The file renamed to *section*'s version, absolute; ``""``
                   when *section* has not exactly three numbers.
        absolute:  The file, absolute.
    """

    path: str
    section: str
    name: str
    renamed: str
    absolute: str


def _version_mismatches(kanban_root: str, project_root: str, waiting: Sequence[str]) -> tuple[_VersionMismatch, ...]:
    """The *waiting* requirements files discovery refuses as a version mismatch. Read-only.

    On a semver project a ``vX.Y.Z-<slug>.md`` name carries the target
    version; a dotted ``## Target Version`` naming another version, or one
    written as a version without exactly three numbers, is refused
    (``lib.filename_contract.requirements_target``, the rule discovery and
    intake apply). Empty when there is none.
    """
    requirements = [path for path in waiting if path.startswith("requirements/")]
    if not requirements:
        return ()
    if project_version_semantics(kanban_root, project_cfg_file(pathlib.Path(project_root))) != "semver":
        return ()
    found = []
    for path in requirements:
        absolute = f"{project_root}/{path}"
        text = _read_text(absolute)
        if text is None:
            continue
        name = os.path.basename(path)
        target = requirements_target(name, section_value(_json_text(text), "Target Version", closed_fences=True))
        if target.kind == TARGET_MISMATCH:
            renamed = ""
            if is_three_part_version(target.version):
                renamed = os.path.join(os.path.dirname(absolute), renamed_for_target(name, target))
            found.append(_VersionMismatch(path, target.version, target.name_version, renamed, absolute))
    return tuple(found)


@dataclasses.dataclass(frozen=True)
class _StaleRequirement:
    """A waiting requirements file whose version is at or below the last release.

    Attributes:
        path:          The file, project-relative.
        version:       The version it is planned as (its ``## Target Version``, else its name's).
        last_released: The project's last released version.
        slot:          The next free version above the last release.
        explicit:      True when its ``## Target Version`` names *version* (it must be changed too).
        absolute:      The file, absolute.
        renamed:       The file renamed to *slot*, absolute; ``""`` when its name carries no version.
    """

    path: str
    version: str
    last_released: str
    slot: str
    explicit: bool
    absolute: str
    renamed: str


_LEADING_VERSION_RE = re.compile(r"^v?[0-9]+\.[0-9]+\.[0-9]+", re.IGNORECASE)


def _stale_requirements(
    kanban_root: str, project: str, project_root: str, waiting: Sequence[str]
) -> tuple[_StaleRequirement, ...]:
    """The *waiting* requirements files discovery skips because their version is at or below the last release.

    On a semver project a file planned as a version the project has already
    released (``lib.filename_contract.requirements_target``: its
    ``## Target Version``, else the version its name carries) is never
    queued: discovery skips it on every pass. A file asking for the next
    patch slot (``auto``) or for two versions is not one of these. Versions
    are compared with ``lib.semver``. Read-only; empty when there is none.
    """
    requirements = [path for path in waiting if path.startswith("requirements/")]
    if not requirements:
        return ()
    if project_version_semantics(kanban_root, project_cfg_file(pathlib.Path(project_root))) != "semver":
        return ()
    last_released = last_released_version(kanban_root, project)
    if semver.parse_version(last_released) is None:
        return ()
    found = []
    slot = ""
    for path in requirements:
        absolute = f"{project_root}/{path}"
        text = _read_text(absolute)
        if text is None:
            continue
        name = os.path.basename(path)
        target = requirements_target(name, section_value(_json_text(text), "Target Version", closed_fences=True))
        if target.kind in (TARGET_NEXT_PATCH, TARGET_MISMATCH) or semver.parse_version(target.version) is None:
            continue
        if not semver.le(target.version, last_released):
            continue
        slot = slot or _next_patch_slot(project_root, last_released)
        renamed = ""
        if _LEADING_VERSION_RE.match(name):
            renamed = os.path.join(os.path.dirname(absolute), _LEADING_VERSION_RE.sub(slot, name, count=1))
        found.append(
            _StaleRequirement(
                path, target.version, last_released, slot, target.kind == TARGET_EXPLICIT, absolute, renamed
            )
        )
    return tuple(found)


def _stale_clause(stale: _StaleRequirement) -> str:
    """The cause clause naming *stale*'s file, its version and the last release."""
    return (
        f"{stale.path} is waiting in intake but held: its version {stale.version} is at or below the last "
        f"release {stale.last_released}, so discovery skips it and no PM wake picks it up"
    )


def _stale_remedy(stale: _StaleRequirement) -> str:
    """The fix for *stale*: file it again under the next free version (runnable rename)."""
    steps = []
    if stale.explicit:
        steps.append(f"set ## Target Version in {stale.path} to {stale.slot}")
    if stale.renamed:
        steps.append("rename it: " + shlex.join(["mv", stale.absolute, stale.renamed]))
    return f"file {stale.path} again under a version above {stale.last_released}: " + ", then ".join(steps)


def _mismatch_clause(mismatch: _VersionMismatch) -> str:
    """The cause clause naming *mismatch*'s file and both its versions."""
    if not mismatch.renamed:
        return (
            f"{mismatch.path} is waiting in intake but its ## Target Version {mismatch.section} is not a version "
            "of three numbers (vX.Y.Z), so discovery refuses it (requirements.target_version_mismatch) and no PM "
            "wake picks it up"
        )
    return (
        f"{mismatch.path} is waiting in intake but asks for two versions: its ## Target Version is "
        f"{mismatch.section} and its file name carries {mismatch.name}, so discovery refuses it "
        "(requirements.target_version_mismatch) and no PM wake picks it up"
    )


def _mismatch_remedy(mismatch: _VersionMismatch) -> str:
    """The fix for *mismatch*: set the section to the name's version, or rename the file (runnable)."""
    if not mismatch.renamed:
        fix = target_fix(mismatch.name)
        return f"set ## Target Version in {mismatch.path} to {fix}: " + target_section_sed(
            mismatch.absolute, mismatch.section, fix
        )
    return (
        f"set ## Target Version in {mismatch.path} to {mismatch.name}, or rename it to the version it names: "
        + shlex.join(["mv", mismatch.absolute, mismatch.renamed])
    )


def _ceiling_clause(hold: _CeilingHold) -> str:
    """The cause clause naming what *hold* holds and why."""
    if len(hold.held) == 1:
        subject, verb, them = hold.held[0], "is", "it"
    else:
        subject, verb, them = f"{len(hold.held)} files ({_folder_breakdown(hold.held)})", "are", "them"
    if hold.error:
        return f"{subject} {verb} waiting in intake but held: {hold.error}"
    return (
        f"{subject} {verb} waiting in intake but held by the version ceiling {hold.key}={hold.limit} "
        f"in {hold.cfg_file}: discovery refuses {hold.version}, the version it would give {them}, "
        f"so no PM wake picks {them} up while that ceiling stands"
    )


def _ceiling_remedies(kanban_root: str, project: str, holds: Sequence[_CeilingHold]) -> list[str]:
    """The runnable fixes for *holds*: per ceiling key, the command that admits every version it refuses.

    Each ceiling is raised by ``set-version-ceiling.sh``; an unreadable
    ceiling names the line to correct and the command that prints it.
    """
    cfg_file = holds[0].cfg_file
    inspect = " ".join(
        ["grep -n -E", shlex.quote("^[[:space:]]*max_(patch|minor|major)[[:space:]]*="), shlex.quote(cfg_file)]
    )
    needed: dict[str, tuple[int, str]] = {}
    remedies = []
    for hold in holds:
        if hold.error:
            remedies.append("correct the ceiling line it names")
            continue
        value = int(hold.version.lstrip("vV").split(".")[_CEILING_COMPONENTS[hold.key]])
        if hold.key not in needed or value > needed[hold.key][0]:
            needed[hold.key] = (value, hold.version)
    for key, (value, version) in needed.items():
        command = installed_script_command(
            kanban_root, "set-version-ceiling.sh", "--project", project, _CEILING_FLAGS[key], value
        )
        remedies.append(f"raise {key} to admit {version}: {command}")
    if any(hold.error for hold in holds):
        remedies.append(f"this prints the ceiling lines: {inspect}")
    return remedies


@dataclasses.dataclass(frozen=True)
class _OpenRc:
    """The RC ``## Active RC`` names, and whether it was opened by hand."""

    version: str
    by_hand: bool


def _open_rc(project_root: str) -> _OpenRc | None:
    """The open RC, its ``## Active RC`` and ``## RC Opened By Task`` taken from one read of release-state.md.

    By hand means ``## RC Opened By Task`` reads ``cm/open-rc.sh (manual)``,
    what cm/open-rc.sh writes when no task id is given; any other value is
    an RC the chain's CM task opened. No open RC, or a release-state.md that
    does not read, is None.
    """
    path = f"{project_root}/release-state.md"
    if not os.path.isfile(path):
        return None
    try:
        fields = load_release_state(path, ("Active RC", "RC Opened By Task"))
    except (OSError, ValueError):
        return None
    active = fields["Active RC"]
    if not _VERSION_RE.fullmatch(active):
        return None
    return _OpenRc(active, fields["RC Opened By Task"].strip(_SPACE) == _HAND_OPENED_RC_TASK)


def _release_task_ids(project_root: str, version: str) -> list[str]:
    """The task folders in tasks/ named for *version*'s CM release task, by name; no task file is read.

    The release task of v1.2.3 is ``CM-*-release-1-2-3``: the leading ``v``
    dropped, dots as dashes.
    """
    pattern = f"CM-*-release-{version.lstrip('vV').replace('.', '-')}"
    try:
        with os.scandir(f"{project_root}/tasks") as entries:
            names = [entry.name for entry in entries if fnmatch.fnmatchcase(entry.name, pattern) and entry.is_dir()]
    except OSError:
        return []
    return sorted(names)


def _waiting_phrase(intake: _PendingIntake) -> str:
    """The files waiting in *intake*, named when one, counted by folder when several."""
    if len(intake.waiting) == 1:
        return f"{intake.waiting[0]} waiting in intake"
    return f"the {len(intake.waiting)} files waiting in intake ({_folder_breakdown(intake.waiting)})"


def _hand_opened_rc_idle(intake: _PendingIntake, kanban_root: str, project: str, version: str) -> tuple[str, str]:
    """``(cause, remedy)`` for intake waiting behind an RC opened by hand with nothing planned.

    Discovery treats any open RC as a busy chain, so the waiting files are
    held until the RC closes, and nothing in the chain closes an RC with no
    tasks. The remedy is the cancel that clears it.
    """
    waiting = _waiting_phrase(intake)
    cancel = installed_script_command(kanban_root, "cm/cancel-rc.sh", "--project", project, "--key", version, "--yes")
    cause = (
        f"no unfinished task exists, but RC {version} was opened by hand with nothing planned for it (RC Opened By "
        f"Task: {_HAND_OPENED_RC_TASK}), so discovery holds {waiting} until it closes"
    )
    remedy = (
        f"cancel the hand-opened RC: {cancel} — the next PM wake then queues the requirement and the chain "
        "opens the RC."
    )
    return cause, remedy


def _unreleased_rc_idle(
    intake: _PendingIntake, kanban_root: str, project: str, version: str, release_tasks: Sequence[str]
) -> tuple[str, str]:
    """``(cause, remedy)`` for an RC the chain opened while no unfinished task is left to close it.

    The chain closes its own RC with its release task; once that task is
    finished without a release (retired, closed or deleted), nothing will,
    and discovery holds every new item while the RC stands. The remedy puts
    the release task back (*release_tasks*, the names in tasks/, the last
    one taken) and cancels the RC; with no release task in tasks/ only the
    cancel is given.
    """
    cancel = installed_script_command(kanban_root, "cm/cancel-rc.sh", "--project", project, "--key", version, "--yes")
    if intake.waiting:
        held = f"discovery holds {_waiting_phrase(intake)} until it closes"
    else:
        held = "discovery holds every new requirement, priority and bug until it closes"
    if release_tasks:
        task = release_tasks[-1]
        reset = installed_script_command(kanban_root, "reset.sh", "--project", project, "--key", task)
        cause = (
            f"RC {version} is open with no unfinished task: its release task {task} was finished without a "
            f"release, so nothing in the chain closes the RC, and {held}"
        )
        remedy = f"put the release task back: {reset} — the next CM wake runs the release; or cancel the RC: {cancel}"
    else:
        cause = (
            f"RC {version} is open with no unfinished task: no release task for it is in tasks/, so nothing in "
            f"the chain closes the RC, and {held}"
        )
        then = " — the next PM wake then plans the waiting work." if intake.waiting else "."
        remedy = f"cancel the RC: {cancel}{then}"
    return cause, remedy


def _intake_idle(
    intake: _PendingIntake,
    holds: Sequence[_CeilingHold] = (),
    kanban_root: str = "",
    project: str = "",
    mismatches: Sequence[_VersionMismatch] = (),
    stale: Sequence[_StaleRequirement] = (),
    held_clauses: Sequence[str] = (),
    held_remedies: Sequence[str] = (),
    skipped: Sequence[_SkippedRequirement] = (),
) -> tuple[str, str]:
    """``(cause, remedy)`` for an idle project with *intake* pending and no unfinished task.

    A requirements file discovery skips on every pass (*skipped*) is named
    with the reason, and its remedy is the rename or the label to write; a
    file a version ceiling holds (*holds*) is named with that ceiling, and
    its remedy is the fix for the ceiling; a file discovery refuses as a
    version mismatch (*mismatches*) is named with both versions, and its
    remedy is the rename; a file whose version is at or below the last
    release (*stale*) is named with both versions, and its remedy files it
    again under a higher one; intake waiting on the operator
    (*held_clauses*, *held_remedies*: :func:`_operator_held`) joins them;
    the rest are left to the next PM wake -- after the sentence that says
    no wake fires on its own, when none will (:func:`_no_wake_sentence`).
    """
    held = (
        "a deferred bug never opens a release of its own: it is bundled when a bug above the level opens one, "
        "a deferral bound is passed, or the hygiene sweep runs with nothing else queued."
    )
    deferred = ""
    if intake.deferred:
        if len(intake.deferred) == 1:
            deferred = f"{intake.deferred[0]} is a deferred bug"
        else:
            deferred = f"{len(intake.deferred)} deferred bugs wait in bugs/"
        deferred += f" (severity at or below deferred_bug_level={intake.level})"
    if holds or mismatches or stale or held_clauses or skipped:
        held_paths = (
            {item.path for item in skipped}
            | {path for hold in holds for path in hold.held}
            | {item.path for item in mismatches}
            | {item.path for item in stale}
        )
        free = [path for path in intake.waiting if path not in held_paths]
        parts = []
        if free:
            parts.append(f"{free[0]} is waiting in intake" if len(free) == 1 else _intake_count(free))
        parts.extend(_skipped_clause(item) for item in skipped)
        parts.extend(_ceiling_clause(hold) for hold in holds)
        parts.extend(_mismatch_clause(item) for item in mismatches)
        parts.extend(_stale_clause(item) for item in stale)
        parts.extend(held_clauses)
        cause = "no unfinished task exists, but " + "; and ".join(parts)
        remedies = [_skipped_remedy(item) for item in skipped]
        remedies.extend(_ceiling_remedies(kanban_root, project, holds) if holds else [])
        remedies.extend(_mismatch_remedy(item) for item in mismatches)
        remedies.extend(_stale_remedy(item) for item in stale)
        remedies.extend(held_remedies)
        if free:
            them = "it" if len(free) == 1 else "the rest"
            no_wake = _no_wake_sentence(kanban_root)
            if no_wake:
                remedies.append(f"{no_wake} — the next PM wake then picks {them} up")
            else:
                remedies.append(f"the next PM wake picks {them} up")
        remedy = "; and ".join(remedies) + "."
        if deferred:
            cause += f"; {deferred}"
            remedy += f" Meanwhile {held}"
        return cause, remedy
    if not intake.waiting:
        return f"no unfinished task exists; {deferred}", f"none needed — {held}"
    them = "it" if len(intake.waiting) == 1 else "them"
    if len(intake.waiting) == 1:
        cause = f"no unfinished task exists, but {intake.waiting[0]} is waiting in intake"
    else:
        cause = f"no unfinished task exists, but {_intake_count(intake.waiting)}"
    no_wake = _no_wake_sentence(kanban_root)
    if no_wake:
        remedy = f"{no_wake} — the next PM wake then picks {them} up."
    else:
        remedy = f"none needed — the next PM wake picks {them} up."
    if deferred:
        cause += f"; {deferred}"
        remedy += f" Meanwhile {held}"
    return cause, remedy


def _halt_reason(halt_file: str) -> tuple[str, str]:
    """``(reason, remedy)`` the HALT file states, read once.

    A HALT that carries the error lines a release or the runaway stop writes
    (:func:`~pgai_agent_kanban.overwatch.halt_provenance.halt_error`) gives
    its error key and message, ``<key>: <message>`` or whichever of the two
    it has, and its own remedy (``""`` when it has none). Any other HALT
    gives its first non-blank line, leading blanks and one ``#`` dropped, and
    no remedy.
    """
    text = _read_text(halt_file)
    line = ""
    if text is not None and _is_text(text):
        found = halt_error(text)
        stated = ": ".join(part for part in (found.error, found.message) if part)
        if stated:
            return stated, found.remedy or ""
        for candidate in ini.split_lines(text):
            if candidate.strip(_SPACE):
                line = candidate
                break
    line = _lstrip_space(line)
    if line.startswith("#"):
        line = line[1:]
    line = _lstrip_space(line)
    return line or "no reason recorded in the HALT file (likely an operator-initiated manual pause)", ""


def _with_halt_remedy(halt_remedy: str, remedy: str) -> str:
    """*remedy* after the remedy the HALT file states, when it states one."""
    return f"{halt_remedy} — after that, {remedy}" if halt_remedy else remedy


def _resolving_marker(project_root: str) -> tuple[str, str, str] | None:
    """``(lane, attempt, version)`` from ``overwatch/resolving.md``; None when absent or partial."""
    marker = f"{project_root}/overwatch/resolving.md"
    if not os.path.isfile(marker):
        return None
    text = _read_text(marker)
    if text is None:
        return None
    fields = {"lane": "", "attempt": "", "version": ""}
    for line in _read_lines(text):
        match = _MARKER_LINE_RE.fullmatch(line)
        if match and match.group(1) in fields:
            fields[match.group(1)] = match.group(2)
    if not all(fields.values()):
        return None
    lane, attempt, version = _read_tab_fields("\t".join(fields.values()), 3)
    return lane, attempt, version


def _last_decision(release_state_path: str) -> DecisionEvent | None:
    """The last ``## OVERWATCH Decision`` block of release-state.md (it is append-only).

    The block is read by :func:`task_status.read_section` with ``last=True``:
    it is the body of the last ``## OVERWATCH Decision`` heading and ends at
    the next level-2 heading. Within the block the last ``Lane:``,
    ``Version:``, ``Outcome:`` and ``Timestamp:`` lines win, and the subject
    is the ``source=`` of the first ``decision:`` evidence line. ``None``
    when the file is absent or unreadable or carries no decision block.
    """
    if not os.path.isfile(release_state_path):
        return None
    text = _read_text(release_state_path)
    if text is None:
        return None
    block = read_section(text, "OVERWATCH Decision", last=True)
    if block is None:
        return None
    last = {"Lane": "", "Version": "", "Outcome": "", "Timestamp": ""}
    subject = ""
    for line in block.split("\n"):
        for key in last:
            if line.startswith(f"{key}:"):
                last[key] = line[len(key) + 1 :].lstrip(" \t")
        match = _DECISION_SUBJECT_RE.match(line)
        if match and not subject:
            subject = match.group(1)
    lane, version, outcome = _read_tab_fields(f"{last['Lane']}\t{last['Version']}\t{last['Outcome']}", 3)
    return DecisionEvent(lane, version, outcome, last["Timestamp"].strip(_SPACE), subject)


def _guard_active_rc(release_state_path: str) -> str:
    """``## Active RC`` for the decision staleness guard; ``""`` when it does not read."""
    try:
        return read_release_state_field(release_state_path, "Active RC")
    except (OSError, ValueError):
        return ""


def _posture_active_rc(release_state_path: str) -> str:
    """``## Active RC`` when it is a ``vX.Y.Z``, else ``none``."""
    if not os.path.isfile(release_state_path):
        return "none"
    try:
        value = read_release_state_field(release_state_path, "Active RC")
    except (OSError, ValueError):
        return "none"
    return value if _VERSION_RE.fullmatch(value) else "none"


def _now(now: int | None) -> int:
    if now is not None:
        return now
    pinned = os.environ.get(NOW_EPOCH_ENV, "")
    return int(pinned) if _DIGITS_RE.fullmatch(pinned) else int(time.time())


def _lock_ctx(kanban_root: str) -> OpsContext:
    return OpsContext(kanban_root=pathlib.Path(kanban_root))


@dataclasses.dataclass(frozen=True)
class _StuckLock:
    path: str
    reason: str
    name: str
    age: str
    liveness: str
    held: str
    orphan_held: bool = False
    leftover: bool = False


def _released_lock_file(path: str) -> bool:
    """True for an empty lock file no process holds a flock on: a released lock.

    ``release-locks.sh --release`` leaves exactly that file behind
    (:func:`pgai_agent_kanban.ops.locks.release_lock` swaps an empty file in
    for a dead holder's record) and reads it as already gone, and the next
    acquisition replaces it. An empty file whose flock is held is a writer
    that has not yet written its record, and is not released.
    """
    try:
        empty = os.path.getsize(path) == 0
    except OSError:
        return False
    return empty and not ops_locks.flock_held(path)


def _find_stuck_lock(kanban_root: str, project: str, now: int) -> _StuckLock | None:
    """The project's first lock with no provenance or aged past the threshold.

    A released lock (:func:`_released_lock_file`) is neither: it is skipped.
    """
    threshold = ops_locks.project_stale_age_threshold(_lock_ctx(kanban_root), project).seconds
    for path in ops_locks.project_lock_files(f"{kanban_root}/locks", project):
        if _released_lock_file(path):
            continue
        record = ops_locks.read_provenance(path)
        # Counts the lock's flock: a record whose pid answers while nothing
        # holds the lock is a dead holder's leftover, never a live holder.
        liveness = ops_locks.lock_file_verdict(path, record)
        age = max(now - _mtime(path, now), 0)
        if liveness == "unparseable":
            reason = "no-provenance"
        elif age >= threshold:
            reason = "aged-out"
        else:
            continue
        held = ops_locks.held_seconds(record, now)
        held_text = ops_locks.NO_ACQUIRED_AT if held is None else f"held {ops_locks.format_held_seconds(held)}"
        name = path.rsplit("/", 1)[-1][: -len(".lock")]
        # A recorded holder that is not running here while the lock's flock is
        # still held: a holder in another pid namespace or an orphan the record
        # does not name, which release-locks.sh lets go only with --force.
        orphan_held = liveness == ops_locks.HELD_ELSEWHERE
        leftover = liveness == "stale" and ops_locks.pid_liveness_verdict(record) == "held"
        return _StuckLock(
            path, reason, name, ops_locks.format_age_seconds(age), liveness, held_text, orphan_held, leftover
        )
    return None


def _wake_stop_file(kanban_root: str) -> tuple[str, str]:
    """``(path, source)`` of the operator stop file the wake honours.

    The rule of ``_config_wake_stop_file_resolve_into`` (config_loader.sh):
    ``[wake] stop_file`` in ``<kanban root>/kanban.cfg`` when the key is
    present (source ``key``; a blank value is an empty path, no stop file),
    else ``<kanban root>/STOP`` (source ``default``). A ``STOP_FILE`` in
    the environment wins (source ``environment``) unless
    ``STOP_FILE_SOURCE`` says ``key`` or ``default`` and it equals what the
    cfg gives -- a value an earlier config load exported, not an override.
    """
    value = ini.read_line_value(f"{kanban_root}/kanban.cfg", "wake", "stop_file")
    if value is None:
        path, source = f"{kanban_root.rstrip('/')}/{_STOP_FILE_DEFAULT_NAME}", "default"
    else:
        path, source = value, "key"
    env_path = os.environ.get("STOP_FILE", "")
    if env_path and not (os.environ.get("STOP_FILE_SOURCE", "") in ("key", "default") and env_path == path):
        path, source = env_path, "environment"
    return path, source


def _stop_file_seen(kanban_root: str) -> tuple[str, str] | None:
    """``(found, configured)`` while the operator stop file exists, else None.

    *found* is the file present; *configured* is ``""`` when it is the
    configured stop file itself, or that file's path when *found* is the old
    place ``<temp root>/wakeup/stop`` -- honoured, as wake_common.sh's
    ``wake_stop_file_present`` honours it, only while the stop file's source
    is the default.
    """
    path, source = _wake_stop_file(kanban_root)
    if path and os.path.isfile(path):
        return path, ""
    if source != "default" or not path:
        return None
    old = f"{resolve_temp_root(kanban_root).rstrip('/')}/{_STOP_FILE_OLD_PLACE}"
    return (old, path) if os.path.isfile(old) else None


def _provider_paused(kanban_root: str, now: int) -> tuple[str, provider_pause.PauseState] | None:
    """``(provider, state)`` while the active provider's usage-limit pause is in force, else None.

    The active provider is ``[providers] active`` in kanban.cfg, as the wake
    reads it; the pause is the marker the wake's dispatch gate checks
    (:mod:`pgai_agent_kanban.lib.provider_pause`), read without the removal
    the gate makes once a pause has ended.
    """
    provider, _warning = active_provider.read_active_provider(kanban_root)
    state = provider_pause.peek(kanban_root, provider, datetime.datetime.fromtimestamp(now, datetime.UTC))
    return (provider, state) if state.state == "paused" else None


def _dispatch_stops(kanban_root: str, now: int) -> list[tuple[str, str, str]]:
    """``(scope, cause, remedy)`` for each fleet-wide stop the wake refuses dispatch on, besides HALT files.

    The operator stop file, then the active provider's usage-limit pause:
    the two stops wake_project.sh's ``wake_dispatch_stopped`` checks beside
    the HALT files; then a temp root this user cannot use
    (:func:`_temp_root_stop`), which the wake's preflight refuses before any
    project is entered; then a ``kanban.cfg`` setting or a ``secrets`` file
    the wake bootstrap refuses to start on (:func:`_wake_start_stop`). *scope*
    names the stop where a joint remedy cites it.
    """
    stops: list[tuple[str, str, str]] = []
    seen = _stop_file_seen(kanban_root)
    if seen is not None:
        found, configured = seen
        where = f" (old location; move it to {configured})" if configured else ""
        cause = f"the operator stop file {found} is present{where}, so no wake dispatches a task for any project"
        remedy = f"the operator removes it to let dispatch resume: rm -f {shlex.quote(found)}"
        stops.append(("the stop file", cause, remedy))
    paused = _provider_paused(kanban_root, now)
    if paused is not None:
        provider, state = paused
        until = state.fields.get("resumes_at", "")
        signature = state.fields.get("signature", "") or "usage limit"
        cause = (
            f"provider {provider} is paused at its usage limit until {until} ({signature}), so no task is "
            "dispatched to it for any role or project"
        )
        remedy = (
            f"none needed -- dispatch resumes by itself at {until}; to resume sooner, once the provider's "
            f"limit has reset, run: rm -f {shlex.quote(str(state.marker))}"
        )
        stops.append(("the provider pause", cause, remedy))
    temp_stop = _temp_root_stop(kanban_root)
    if temp_stop is not None:
        stops.append(temp_stop)
    start_stop = _wake_start_stop(kanban_root)
    if start_stop is not None:
        stops.append(start_stop)
    return stops


def _temp_root_stop(kanban_root: str) -> tuple[str, str, str] | None:
    """``(scope, cause, remedy)`` while the temp root a wake on *kanban_root* would use is unusable, else None.

    The folder is :func:`resolve_temp_root` for this kanban root (an
    exported ``PGAI_AGENT_KANBAN_TEMP_DIR`` winning, as for the wake); the
    test is :func:`temp_root_problem`, which creates nothing. The remedy is
    the ``[paths] tmp_root`` fix wake_common.sh's preflight names.
    """
    folder = resolve_temp_root(kanban_root)
    problem = temp_root_problem(folder)
    if problem is None:
        return None
    cfg = f"{kanban_root.rstrip('/')}/kanban.cfg"
    home = os.path.expanduser("~")
    cause = f"the framework {problem}, so no wake dispatches a task for any project"
    sed_expr = shlex.quote(f"s|^tmp_root[[:space:]]*=.*|tmp_root = {home}|")
    remedy = (
        f"set [paths] tmp_root in {cfg} to a folder this user owns (an exported PGAI_AGENT_KANBAN_TEMP_DIR wins "
        f"over it and needs the same fix), for example: sed -i {sed_expr} {shlex.quote(cfg)}"
    )
    return ("the temp root", cause, remedy)


def _wake_start_stop(kanban_root: str) -> tuple[str, str, str] | None:
    """``(scope, cause, remedy)`` while every wake on *kanban_root* refuses to start, else None.

    The wake bootstrap's own first checks -- its ``secrets`` syntax check and
    ``load_config`` on ``kanban.cfg`` -- asked in a child process once per
    report (:func:`_root_wake_start_refusal`). The cause is the refusal's
    error key and message, which name the refused setting, its value and the
    file, or the path of a file that does not parse; the remedy is the
    refusal's own.
    """
    refusal = _root_wake_start_refusal(kanban_root)
    if refusal is None:
        return None
    scope = "kanban.cfg" if refusal.stage == STAGE_SETTINGS else "the wake environment"
    cause = f"{refusal.cause}, so no wake runs for any role or project"
    wake_now = installed_script_command(kanban_root, "wake-now.sh", "--all")
    remedy = refusal.remedy or f"run {wake_now} and correct what the refusal it prints names"
    return (scope, cause, remedy)


def _workflow_git_mode(kanban_root: str, workflow: str) -> str:
    """The ``[capabilities] git_mode`` of *workflow*'s installed plugin, ``rw`` when unreadable.

    ``rw`` is the wake's conservative default (``_check_project_dev_tree``,
    wake_project.sh): a plugin it cannot load still needs a dev tree.
    """
    manifest = os.path.join(kanban_root, "workflows", workflow, "workflow.cfg")
    mode = (ini.read_line_value(manifest, "capabilities", "git_mode") or "").strip().lower()
    return mode or "rw"


def _dev_tree_stop(kanban_root: str, project_root: str) -> tuple[str, str, str] | None:
    """``(scope, cause, remedy)`` when the wake skips the project at *project_root* for a missing dev tree, else None.

    The wake's gate (``_check_project_dev_tree``, wake_project.sh) skips a
    project whose workflow needs a repository (``git_mode`` not ``none``)
    while ``[project] dev_tree_path`` in its project.cfg is blank or is not
    a directory -- and, as the gate reads an unset path as blank, while
    project.cfg does not exist or sets no ``dev_tree_path`` under
    ``[project]`` (an empty file, or one with no ``[project]`` section).
    The workflow is ``[project] workflow_type``, ``release`` when unset.
    The remedy is the one the wake's ``wake.dev_tree_missing`` refusal
    prints; for a missing file it is the edit that creates it.
    """
    cfg = os.path.join(project_root, "project.cfg")
    recorded = ini.read_line_value(cfg, "project", "dev_tree_path")
    workflow = (ini.read_line_value(cfg, "project", "workflow_type") or "").strip() or "release"
    if _workflow_git_mode(kanban_root, workflow) == "none":
        return None
    tree = (recorded or "").strip().strip("\"'").strip()
    if tree and os.path.isdir(tree):
        return None
    repo_url = (ini.read_line_value(cfg, "project", "git_repo_url") or "").strip().strip("\"'").strip()
    if recorded is None and not os.path.isfile(cfg):
        what = f"{cfg} does not exist"
        remedy = (
            f"create it with [project] dev_tree_path set to the project's checkout: ${{EDITOR:-vi}} {shlex.quote(cfg)}"
        )
    elif recorded is None:
        what = f"{cfg} sets no dev_tree_path under [project]"
        remedy = f"set dev_tree_path in {cfg} to the project's checkout: ${{EDITOR:-vi}} {shlex.quote(cfg)}"
    elif not tree:
        what = f"{cfg} sets no dev_tree_path"
        remedy = f"set dev_tree_path in {cfg} to the project's checkout: ${{EDITOR:-vi}} {shlex.quote(cfg)}"
    elif repo_url:
        what = f"the dev tree {tree} is not a directory"
        remedy = f"restore the checkout: git clone {shlex.quote(repo_url)} {shlex.quote(tree)}"
    else:
        what = f"the dev tree {tree} is not a directory"
        remedy = f"restore the checkout, or point dev_tree_path at it: ${{EDITOR:-vi}} {shlex.quote(cfg)}"
    cause = f"the project is held for a missing dev tree: {what}, so no wake runs its tasks"
    return ("the missing dev tree", cause, f"{remedy} -- the next firing runs the project")


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------


def _sop_core(kanban_root: str) -> str:
    """The installed SOP-core.md a remedy cites: ``<kanban root>/SOP-core.md``.

    ``install.sh`` flattens the repository's ``team/`` directory onto the
    kanban root, so no ``team/`` prefix exists on an installed root.
    """
    return f"{kanban_root}/SOP-core.md"


def _lock_provenance_sh(kanban_root: str) -> str:
    """The installed lock library a lock violation cites: ``<kanban root>/scripts/lib/lock_provenance.sh``."""
    return f"{kanban_root}/scripts/lib/lock_provenance.sh"


def _decision_explains_halt(decision: DecisionEvent, project: str, halt_file: str, active_rc: str) -> bool:
    """True when *decision* is about the HALT now present at *halt_file*.

    Every event must have been written no earlier than the HALT file's last
    modification (its ``Timestamp:``; an event with no readable timestamp
    explains nothing), so a decision about a HALT since cleared and written
    again is never given as the cause of the later one. Beyond that, a
    decision-wake event names its subject: it explains the HALT only when
    that subject is ``halt:<project>``, so a decision about a task is never
    the cause. A resolution-stage event (lanes A, B and C) is about the
    project's ship-policy HALT for its release: it explains the HALT while
    its version is the release still in ``## Active RC`` (*active_rc*), or
    when that field cannot be read. ``none`` names no release, so it never
    matches.
    """
    written = try_parse_iso(decision.timestamp)
    if written is None or int(written.timestamp()) < _mtime(halt_file, 0):
        return False
    if decision.subject or decision.lane == _DECISION_WAKE_LANE:
        return decision.subject == f"halt:{project}"
    if decision.version == _NO_RC:
        return False
    return not active_rc or active_rc == decision.version


def _project_halt(kanban_root: str, project: str, project_root: str) -> tuple[str, str]:
    """``(cause, remedy)`` for *project*'s own HALT; the remedy names the installed unhalt.sh."""
    resolving = _resolving_marker(project_root)
    if resolving is not None:
        lane, attempt, version = resolving
        cause = f"OVERWATCH resolving (lane {lane}, attempt {attempt}) for {version}"
        remedy = (
            "none needed -- OVERWATCH is attempting an autonomous recovery; re-run why.sh once it "
            "completes, or see the OVERWATCH Decision event in release-state.md."
        )
        return cause, remedy

    halt_file = f"{project_root}/HALT"
    release_state = f"{project_root}/release-state.md"
    decision = _last_decision(release_state)
    if decision is not None and _decision_explains_halt(decision, project, halt_file, _guard_active_rc(release_state)):
        outcome = decision.outcome
        if len(outcome) > DECISION_OUTCOME_LIMIT:
            outcome = outcome[:DECISION_OUTCOME_LIMIT] + "…"
        cause = f"OVERWATCH Decision recorded (lane {decision.lane}, {decision.version}): {outcome}"
        remedy = (
            "review the full ## OVERWATCH Decision event in release-state.md; if it does not "
            f"resolve the block, a human resolves it as usual ({_sop_core(kanban_root)}, 'HALT Flags') — "
            f"once the underlying issue is resolved, run: {unhalt_command(kanban_root, project)}"
        )
        return cause, remedy

    reason, halt_remedy = _halt_reason(halt_file)
    cause = f"{halt_file} is present ({reason})"
    remedy = _with_halt_remedy(
        halt_remedy,
        f"only the operator may remove a HALT file ({_sop_core(kanban_root)}, 'HALT Flags') — once the "
        f"underlying issue is resolved, run: {unhalt_command(kanban_root, project)}",
    )
    return cause, remedy


def _halted(
    kanban_root: str, project: str, project_root: str, stops: Sequence[tuple[str, str, str]] = ()
) -> ProjectVerdict:
    """The HALTED verdict for *project*, naming every stop that holds it.

    The project's own HALT is explained as :func:`_project_halt` says; the
    fleet-wide ``<kanban root>/HALT`` is named after it, then each of
    *stops* (:func:`_dispatch_stops`: the operator stop file, the provider
    pause, the temp root, the wake's refused settings; then :func:`_dev_tree_stop`), the first one present
    standing alone. Each HALT remedy names
    the installed unhalt script for its scope and SOP-core.md under
    *kanban_root*.
    """
    fleet_halt = f"{kanban_root}/HALT"
    unhalt_global = unhalt_global_command(kanban_root)
    causes: list[str] = []
    remedies: list[str] = []
    if os.path.isfile(f"{project_root}/HALT"):
        cause, remedy = _project_halt(kanban_root, project, project_root)
        causes.append(cause)
        remedies.append(remedy)
    if os.path.isfile(fleet_halt):
        fleet_reason, fleet_remedy = _halt_reason(fleet_halt)
        causes.append(f"the fleet-wide {fleet_halt} is present ({fleet_reason}), stopping every project")
        if remedies:
            remedies.append(
                "for the fleet-wide HALT, "
                + _with_halt_remedy(fleet_remedy, f"once its cause is resolved, run: {unhalt_global}")
            )
        else:
            remedies.append(
                _with_halt_remedy(
                    fleet_remedy,
                    f"only the operator may remove a HALT file ({_sop_core(kanban_root)}, 'HALT Flags') — once the "
                    f"underlying issue is resolved, run: {unhalt_global}",
                )
            )
    for scope, cause, remedy in stops:
        remedies.append(f"for {scope}, {remedy}" if remedies else remedy)
        causes.append(cause)
    cause = "; and ".join(causes)
    remedy = "; and ".join(remedies)
    return ProjectVerdict(
        project, VERDICT_HALTED, EXIT_HALTED, cause, remedy, f"{project}: HALTED — {cause}; remedy: {remedy}"
    )


def _lingering(project: str, linger: _Linger, now: int) -> ProjectVerdict:
    """The RUNNING verdict of a DONE or WONT-DO task whose session the wake still waits on."""
    minutes = max(now - linger.reached_at, 0) // 60
    stop_text = datetime.datetime.fromtimestamp(linger.stop_at, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    left = linger.stop_at - now
    cause = (
        f"the task reached {linger.state} {minutes}m ago, but its agent session is still running and holds "
        "the lane, so no other task of this project is dispatched until it ends"
    )
    if left > 0:
        remedy = (
            f"none needed — the wake stops that session at {stop_text} (in {left}s), [wake] done_linger_seconds "
            f"after the terminal state, and keeps the task {linger.state}."
        )
    else:
        remedy = (
            f"none needed — the wake is stopping that session now (due at {stop_text}, {-left}s ago) and keeps "
            f"the task {linger.state}."
        )
    line = (
        f"{project}: RUNNING — task {linger.task_id} is {linger.state} but its agent session is still running; "
        f"cause: {cause}; remedy: {remedy}"
    )
    return ProjectVerdict(
        project, VERDICT_RUNNING, EXIT_RUNNING, cause, remedy, line, linger.task_id, linger.state, minutes
    )


def _with_provider_refusal(kanban_root: str, verdict: ProjectVerdict) -> ProjectVerdict:
    """*verdict* with the project's standing provider refusal named in its cause, if it has one.

    The record is the one the wake keeps (:func:`provider_refusal.read_record`):
    it stands while the newest wake of the project that ran an agent ended in
    an ``auth``, ``forbidden`` or ``model_not_found`` refusal, and is gone once a later wake's
    agent ran. The verdict word and exit code are kept; the cause gains the
    refusal and its remedy, and the remedy is prefixed with fixing it first.
    """
    record = provider_refusal.read_record(kanban_root, verdict.project)
    if record is None:
        return verdict
    notice = provider_refusal.REMEDIES.get(record.label)
    meaning = f": {notice.meaning}" if notice is not None else ""
    where = f" on task {record.task}" if record.task else ""
    when = f" at {format_iso(record.recorded_at)}" if record.recorded_at is not None else ""
    quoted = f", provider line: {record.line}" if record.line else ""
    refusal = (
        f"the newest wake of this project ended in a provider refusal — {record.provider} refused the run "
        f"({record.label}{meaning}){where}{when}{quoted}; every dispatch to {record.provider} fails the same "
        f"way until it is fixed — refusal remedy: {record.remedy}"
    )
    cause = f"{verdict.cause}; and {refusal}"
    remedy = f"first fix the provider refusal the cause names; then {verdict.remedy}"
    suffix = f"{verdict.cause}; remedy: {verdict.remedy}"
    if verdict.line.endswith(suffix):
        line = f"{verdict.line[: -len(suffix)]}{cause}; remedy: {remedy}"
    else:
        line = f"{verdict.line}; and {refusal}"
    return dataclasses.replace(verdict, cause=cause, remedy=remedy, line=line)


def resolve_project_verdict(kanban_root: PathLike, project: str, *, now: int | None = None) -> ProjectVerdict:
    """Resolve *project*'s verdict by the precedence in the module docstring. Read-only.

    Args:
        kanban_root: The kanban root; every path in the result is built on it as given.
        project:     The project name.
        now:         Epoch second to measure ages to (default: ``VERDICT_NOW_EPOCH``,
                     else the wall clock).

    Returns:
        The :class:`ProjectVerdict`, its cause naming a standing provider
        refusal (see "Provider refusal" in the module docstring). A project
        with no directory reads as an empty one; callers that must tell the
        two apart check the directory first (:func:`resolve_verdicts` does).
    """
    root = os.fspath(kanban_root)
    with _one_root_read():
        return _with_provider_refusal(root, _lane_verdict(root, project, now))


def _agent_exited(root: str, task_id: str) -> bool:
    """True when *task_id*'s dispatch-liveness record names a process that no longer runs."""
    record = ops_locks.read_provenance(f"{root}/locks/task-liveness/{task_id}.record")
    return bool(record) and ops_locks.pid_liveness_verdict(record) == "stale"


def _task_refusal(root: str, project: str, task_id: str) -> dict | None:
    """The project's latest refusal when its message names *task_id*; None otherwise or when unreadable."""
    try:
        record = refusal_ledger.read_latest(refusal_ledger.ledger_path_for_project(root, project))
    except (OSError, UnicodeDecodeError, refusal_ledger.RefusalLedgerError):
        return None
    if record is None or task_id not in str(record.get("message") or "") or not record.get("remedy"):
        return None
    return record


#: The scheduler readings of the report being resolved, by kanban root; None outside one
#: (:func:`_one_root_read`).
_SCHEDULER_READS: contextvars.ContextVar[dict[str, SchedulerPath] | None] = contextvars.ContextVar(
    "verdict_scheduler_reads", default=None
)

#: The wake-start checks of the report being resolved, by kanban root; None outside one
#: (:func:`_one_root_read`).
_WAKE_START_CHECKS: contextvars.ContextVar[dict[str, WakeStartRefusal | None] | None] = contextvars.ContextVar(
    "verdict_wake_start_checks", default=None
)


@contextlib.contextmanager
def _one_root_read() -> Iterator[None]:
    """Read the root's scheduler, and check whether a wake on it starts, at most once while this block runs.

    Both belong to the root, not to a project, however many projects ask;
    a block opened inside another shares the outer one's readings.
    """
    if _SCHEDULER_READS.get() is not None:
        yield
        return
    scheduler_token = _SCHEDULER_READS.set({})
    checks_token = _WAKE_START_CHECKS.set({})
    try:
        yield
    finally:
        _WAKE_START_CHECKS.reset(checks_token)
        _SCHEDULER_READS.reset(scheduler_token)


def _root_scheduler(kanban_root: str) -> SchedulerPath:
    """The scheduler that drives *kanban_root* (:func:`read_scheduler_path`), read once per report."""
    reads = _SCHEDULER_READS.get()
    if reads is None:
        return read_scheduler_path(kanban_root)
    if kanban_root not in reads:
        reads[kanban_root] = read_scheduler_path(kanban_root)
    return reads[kanban_root]


def _root_wake_start_refusal(kanban_root: str) -> WakeStartRefusal | None:
    """The refusal every wake on *kanban_root* stops on (:func:`read_wake_start_refusal`), checked once per report."""
    checks = _WAKE_START_CHECKS.get()
    if checks is None:
        return read_wake_start_refusal(kanban_root)
    if kanban_root not in checks:
        checks[kanban_root] = read_wake_start_refusal(kanban_root)
    return checks[kanban_root]


def _no_wake_sentence(kanban_root: str) -> str:
    """Why no wake fires on its own for *kanban_root*, with what makes one fire; ``""`` when one will.

    A wake fires when a crontab job runs a script of the root, or when the
    bundled scheduler is configured (``pseudocron.cfg``) and its
    ``pseudocron.py`` runs. With neither configured, the sentence names the
    installed ``install-crontab.sh`` and ``install-pseudocron.sh``; with the
    bundled scheduler configured but not running, the command that starts
    it, then ``docs/pseudocron.md`` and ``install-crontab.sh``. Both end on
    ``wake-now.sh --all``. Nothing is started.
    """
    scheduler = _root_scheduler(kanban_root)
    crontab = installed_script_command(kanban_root, "install-crontab.sh")
    wake_now = installed_script_command(kanban_root, "wake-now.sh", "--all")
    unseen = "(a scheduler inside a container running this root is not visible from here)"
    if scheduler.kind == KIND_NONE:
        pseudocron = installed_script_command(kanban_root, "install-pseudocron.sh")
        return (
            f"no scheduler is set up for this root, so no wake fires on its own: install one ({crontab} or "
            f"{pseudocron}), or fire the agents once now with {wake_now} {unseen}"
        )
    if scheduler.kind == SOURCE_BUNDLED and not scheduler.running:
        start = (
            f"PGAI_AGENT_KANBAN_ROOT_PATH={shlex.quote(kanban_root)} python3 "
            + installed_script_command(kanban_root, "pseudocron.py")
        )
        return (
            f"the bundled scheduler is configured for this root ({kanban_root}/pseudocron.cfg) but not running, "
            f"so no wake fires on its own: start it with {start} (docs/pseudocron.md in the repository checkout "
            f"shows how to keep it running), or install the crontab instead with {crontab}, or fire the agents "
            f"once now with {wake_now} {unseen}"
        )
    return ""


def _queued_work_remedy(kanban_root: str) -> str:
    """The remedy for queued work no wake has picked up yet: what makes the next wake run it.

    Two readings, neither of which starts a provider tool: whether a wake
    fires on its own (:func:`_no_wake_sentence`), and whether the active
    provider's tool is on the PATH a wake runs with -- the scheduler's when
    it was read, else this process's, as ``provider-status.sh`` judges
    ``installed``. With a wake to come and the tool found, the next
    scheduled firing picks the work up.
    """
    scheduler = _root_scheduler(kanban_root)
    provider, _warning = active_provider.read_active_provider(kanban_root)
    if scheduler.readable:
        found = scheduler.which(provider)
    else:
        found = shutil.which(provider, path=os.environ.get("PATH") or os.defpath)
    parts = []
    no_wake = _no_wake_sentence(kanban_root)
    if no_wake:
        parts.append(no_wake)
    if found is None:
        provider_status = installed_script_command(kanban_root, "provider-status.sh")
        parts.append(f"the active provider {provider} is not installed where the wake runs; see {provider_status}")
    if not parts:
        return "none needed — the next scheduled wake firing for this project's agents will pick up queued work."
    return "; and ".join(parts)


def _lane_verdict(root: str, project: str, now: int | None) -> ProjectVerdict:
    """The verdict by the precedence in the module docstring, before the provider refusal is named."""
    project_root = f"{root}/projects/{project}"

    disabling = _disabling_value(root, project)
    if disabling is not None:
        if disabling == ini.PROJECT_DISABLED_VALUE:
            setting = f"enabled={ini.PROJECT_DISABLED_VALUE}"
        else:
            setting = f"enabled={disabling}, which is not true"
        cause = f"project is disabled in projects.cfg ({setting}), so it produces no work"
        remedy = "set enabled=true in projects.cfg to re-enable it."
        return ProjectVerdict(
            project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, f"{project}: IDLE — cause: {cause}; remedy: {remedy}"
        )

    current = _now(now)
    stops = _dispatch_stops(root, current)
    dev_tree_stop = _dev_tree_stop(root, project_root)
    if dev_tree_stop is not None:
        stops.append(dev_tree_stop)
    if os.path.isfile(f"{project_root}/HALT") or os.path.isfile(f"{root}/HALT") or stops:
        return _halted(root, project, project_root, stops)

    scan = _scan_tasks(project_root, current)

    if scan.working_id:
        task_id = scan.working_id
        minutes = max(current - scan.working_mtime, 0) // 60
        if _agent_exited(root, task_id):
            cause = "the task reads WORKING but its agent process has exited and the wake did not record a new state"
            refusal = _task_refusal(root, project, task_id)
            if refusal is not None:
                cause += f"; the project's latest refusal names this task: {refusal['error']}"
                remedy = f"{refusal['remedy'].rstrip().rstrip('.')}; the next wake then requeues the task."
            else:
                no_wake = _no_wake_sentence(root)
                if no_wake:
                    remedy = f"{no_wake} — the next wake's stale-active sweep then requeues it."
                else:
                    remedy = "none needed — the next wake's stale-active sweep requeues it."
            line = f"{project}: RUNNING — task {task_id} is WORKING, {minutes}m in that state; cause: {cause}; remedy: {remedy}"
            return ProjectVerdict(
                project, VERDICT_RUNNING, EXIT_RUNNING_STALLED, cause, remedy, line, task_id, "WORKING", minutes
            )
        if minutes >= STALL_THRESHOLD_MINUTES:
            cause = "no state transition in that window suggests churn or a hang"
            remedy = (
                f"inspect {task_id}/status.md and its agent log, and if it is genuinely stuck, set it to "
                f"BLOCKED with the obstacle named ({_sop_core(root)}, 'Standard Task States') so a human "
                "can reset it, or file a bug for the hang."
            )
            line = (
                f"{project}: RUNNING — task {task_id} has been WORKING for {minutes}m, past the "
                f"{STALL_THRESHOLD_MINUTES}m stall threshold; cause: {cause}; remedy: {remedy}"
            )
            code = EXIT_RUNNING_STALLED
        else:
            cause = "an agent is actively processing it"
            remedy = f"none needed while it stays within the {STALL_THRESHOLD_MINUTES}m stall threshold."
            line = f"{project}: RUNNING — task {task_id} is WORKING, {minutes}m in that state; cause: {cause}; remedy: {remedy}"
            code = EXIT_RUNNING
        return ProjectVerdict(project, VERDICT_RUNNING, code, cause, remedy, line, task_id, "WORKING", minutes)

    if scan.linger is not None:
        return _lingering(project, scan.linger, current)

    if scan.blocked_id:
        task_id = scan.blocked_id
        cause = f"see {task_id}/status.md's ## Blockers field for the named obstacle"
        requeue = installed_script_command(
            root,
            "task-status.sh",
            "--project",
            project,
            "--key",
            task_id,
            "--state",
            "BACKLOG",
            "--needs-human",
            "no",
        )
        remedy = (
            f"resolve that obstacle, then return the task to BACKLOG: {requeue} — OVERWATCH's block triage "
            "may also requeue a block it classifies as recoverable, and the wake returns a Needs Human: no "
            f"block once its blocker clears ({_sop_core(root)}, 'Standard Task States')."
        )
        line = f"{project}: BLOCKED — task {task_id} is in BLOCKED state and no task is WORKING; cause: {cause}; remedy: {remedy}"
        return ProjectVerdict(project, VERDICT_BLOCKED, EXIT_BLOCKED, cause, remedy, line, task_id, "BLOCKED")

    queued = scan.nonterminal
    if queued > 0:
        stuck = _find_stuck_lock(root, project, current)
        if stuck is not None:
            release_args = ["--release", stuck.name]
            if stuck.liveness == "held" or stuck.orphan_held:
                release_args.append("--force")
            release = installed_script_command(root, "release-locks.sh", *release_args)
            why_details = installed_script_command(root, "why.sh", "--project", project, "--details")
            if stuck.reason == "no-provenance":
                cause = (
                    f"{queued} task(s) are queued but ⚠️ VIOLATION: lock {stuck.path} (last refreshed "
                    f"{stuck.age} ago) carries no provenance record at all -- a lock this framework holds "
                    f"must never exist without one ({_lock_provenance_sh(root)}, 'Truncate-free release'), "
                    "so wake cannot be trusted to have deferred against it safely"
                )
            else:
                cause = (
                    f"{queued} task(s) are queued but lock {stuck.path} has not been refreshed for "
                    f"{stuck.age} ({stuck.held}), past this project's stale-lock threshold -- a holder "
                    "that has stopped refreshing its lock this long is stuck, not working"
                )
                if stuck.orphan_held:
                    container_shell = installed_script_command(root, "container-shell.sh")
                    cause += (
                        f"; it is {ops_locks.HELD_ELSEWHERE_WORDING}: its recorded holder is not running here, "
                        "yet a process the record does not name still holds its flock (another pid namespace, "
                        "such as the kanban container -- run the remedy where the kanban runs, in the shell "
                        f"{container_shell} opens)"
                    )
                elif stuck.leftover:
                    cause += (
                        "; nothing holds its flock, so the record is a leftover of a dead holder (the pid "
                        "it names is running but is not its holder)"
                    )
            remedy = (
                f"release it: {release} ({why_details} lists every "
                "lock's full provenance); if it recurs, inspect the holder's exit behavior."
            )
            line = f"{project}: STUCK-LOCK — cause: {cause}; remedy: {remedy}"
            return ProjectVerdict(project, VERDICT_STUCK_LOCK, EXIT_STUCK_LOCK, cause, remedy, line)
        rejected = _rejected_approval_gate(project_root)
        if rejected is not None:
            cancel = installed_script_command(root, "cm/cancel-rc.sh", "--project", project, "--key", rejected.version)
            cause = (
                f"{queued} task(s) are queued (BACKLOG/WAITING), but {rejected.waiter} waits on approval gate "
                f"{rejected.gate}, which was rejected (WONT-DO), so the {rejected.version} release will not proceed"
            )
            remedy = f"the release was rejected at its approval gate; cancel the RC: {cancel}"
            line = f"{project}: IDLE — no task is WORKING or BLOCKED; cause: {cause}; remedy: {remedy}"
            return ProjectVerdict(project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, line)
        pending = _pending_approval_gate(project_root)
        if pending is not None:
            approve = approve_command(project, pending.gate, kanban_root=root)
            reject = reject_command(project, pending.gate, kanban_root=root)
            cause = (
                f"{queued} task(s) are queued (BACKLOG/WAITING), and the {pending.version} release waits on a "
                f"person: approval gate {pending.gate} has its prerequisites met, and no wake advances a human task"
            )
            remedy = f"approve the release: {approve} — or reject it: {reject}"
            line = f"{project}: IDLE — no task is WORKING or BLOCKED; cause: {cause}; remedy: {remedy}"
            return ProjectVerdict(project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, line)
        retired = _retired_approval_gate(project_root)
        if retired is not None:
            wontdo = installed_script_command(root, "wontdo.sh", "--project", project, "--key", retired.waiter)
            cause = (
                f"{queued} task(s) are queued (BACKLOG/WAITING), but {retired.waiter} waits on approval gate "
                f"{retired.gate}, which was retired when a cut of {retired.version} was cancelled; the task "
                "belongs to the cancelled cut and stays held whatever cut is open now"
            )
            remedy = f"retire the cancelled cut's task: {wontdo}"
            line = f"{project}: IDLE — no task is WORKING or BLOCKED; cause: {cause}; remedy: {remedy}"
            return ProjectVerdict(project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, line)
        cause = f"{queued} task(s) are queued (BACKLOG/WAITING) but not yet picked up"
        remedy = _queued_work_remedy(root)
        line = f"{project}: IDLE — no task is WORKING or BLOCKED; cause: {cause}; remedy: {remedy}"
        return ProjectVerdict(project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, line)

    intake = _pending_intake(root, project, project_root)
    open_rc = _open_rc(project_root)
    if open_rc is not None and (intake.waiting or not open_rc.by_hand):
        if open_rc.by_hand:
            cause, remedy = _hand_opened_rc_idle(intake, root, project, open_rc.version)
        else:
            release_tasks = _release_task_ids(project_root, open_rc.version)
            cause, remedy = _unreleased_rc_idle(intake, root, project, open_rc.version, release_tasks)
        line = f"{project}: IDLE — no non-terminal tasks remain for this project; cause: {cause}; remedy: {remedy}"
        return ProjectVerdict(project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, line)
    held_clauses, held_remedies = _operator_held(
        root, project, _needs_operator_items(root, project, project_root), _quarantined_count(project_root)
    )
    stuck_clauses, stuck_remedies = _stuck_requirements_held(root, project, project_root)
    held_clauses += stuck_clauses
    held_remedies += stuck_remedies
    if intake.waiting or intake.deferred or held_clauses:
        # Discovery checks the name (or, on a label project, the label) first:
        # a file it skips there is named for that alone.
        skipped = _skipped_requirements(root, project_root, intake.waiting)
        passed = tuple(path for path in intake.waiting if path not in {item.path for item in skipped})
        mismatches = _version_mismatches(root, project_root, passed)
        stale = _stale_requirements(root, project, project_root, passed)
        refused = {item.path for item in mismatches} | {item.path for item in stale}
        unrefused = tuple(path for path in passed if path not in refused)
        holds = _ceiling_holds(root, project, project_root, unrefused)
        cause, remedy = _intake_idle(
            intake, holds, root, project, mismatches, stale, held_clauses, held_remedies, skipped
        )
        line = f"{project}: IDLE — no non-terminal tasks remain for this project; cause: {cause}; remedy: {remedy}"
        return ProjectVerdict(project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, line)
    cause = "every task is DONE or WONT-DO, or none exist yet"
    remedy = (
        "none needed — queue new work (a requirements document, a priority file, or a bug report) "
        "when there is something for this lane to do."
    )
    line = f"{project}: IDLE — no non-terminal tasks remain for this project; cause: {cause}; remedy: {remedy}"
    return ProjectVerdict(project, VERDICT_IDLE, EXIT_IDLE, cause, remedy, line)


# ---------------------------------------------------------------------------
# Details
# ---------------------------------------------------------------------------


def _release_locks(kanban_root: str, project: str, now: int) -> tuple[ReleaseLockDetail, ...]:
    details = []
    for path in ops_locks.project_lock_files(f"{kanban_root}/locks", project):
        record = ops_locks.read_provenance(path)
        provenance = ops_locks.describe_provenance(record)
        details.append(
            ReleaseLockDetail(
                path=path,
                record=record,
                age_seconds=now - _mtime(path, now),
                held_seconds=ops_locks.held_seconds(record, now),
                provenance=provenance,
                violation=provenance == _NO_PROVENANCE,
            )
        )
    return tuple(details)


def _queue_entries(queue_file: str) -> list[str]:
    """Queue-entry lines (``- [m] TASK ...``) of *queue_file*; none for a binary or unreadable file."""
    text = _read_text(queue_file)
    if text is None or not _is_text(text):
        return []
    return [line for line in ini.split_lines(text) if _QUEUE_LINE_RE.match(line)]


def _queue_tails(project_root: str) -> tuple[QueueTail, ...] | None:
    queues_dir = f"{project_root}/tasks/queues"
    if not os.path.isdir(queues_dir) or os.path.islink(queues_dir):
        return None
    try:
        names = sorted(entry.name for entry in os.scandir(queues_dir) if entry.name.endswith(_BACKLOG_SUFFIX))
    except OSError:
        return None
    if not names:
        return None
    tails = []
    for name in names:
        agent = name[: -len(_BACKLOG_SUFFIX)] if name != _BACKLOG_SUFFIX else name
        entries = []
        for line in _queue_entries(f"{queues_dir}/{name}")[-QUEUE_TAIL_LENGTH:]:
            match = _QUEUE_LINE_RE.match(line)
            marker, task_id = match.group(1), match.group(2)
            status_file = f"{project_root}/tasks/{task_id}/status.md"
            if os.path.isfile(status_file):
                state = task_state(status_file) or "(blank)"
            else:
                state = _archived_entry_state(project_root, task_id) or "(no status.md)"
            entries.append(QueueEntry(marker, task_id, state))
        tails.append(QueueTail(agent, tuple(entries)))
    return tuple(tails)


#: Appended to a queue entry's state when the item was read from the archive.
ARCHIVED_SUFFIX = " (archived)"


def _archived_entry_state(project_root: str, item_id: str) -> str | None:
    """The state of a queue entry's item read from the project's archive, or ``None``.

    The lookup by ID behind a queue-tail entry whose ``tasks/<ID>/status.md``
    is not live. *item_id* is the entry's ID as the queue line carries it --
    a task ID, or a ``BUG-NNNN-slug`` / ``PRIORITY-NNNN-slug`` file stem
    (``archive.lookup.classify_item_id`` reads the shapes). Returns
    ``"<state> (archived)"`` when the item is in
    ``<kanban_root>/archive/<project>/`` -- a task's ``## State`` (or
    ``(blank)`` / ``(no status.md)``), an intake item's ``## Status`` (or
    ``## State``, or ``(no Status field)``).

    ``None`` -- the caller keeps its live answer -- when the ID has no item
    shape, the item is live (a live ``tasks/<ID>`` entry of any kind, or a
    live bug/priority/requirement file: the live project always wins), the
    project has no archive, or the archive does not hold it. Read-only.
    """
    # Imported here: the archive package imports ops.resolve, and ops/__init__
    # imports this module before ops.resolve, so a module-level import would
    # be circular.
    from pgai_agent_kanban.archive.layout import CATEGORY_TASKS, ProjectLayout, archive_layout_for_tasks_dir
    from pgai_agent_kanban.archive.lookup import classify_item_id, find_item

    parsed = classify_item_id(item_id)
    if parsed is None:
        return None
    tasks_dir = f"{project_root}/tasks"
    if parsed.category == CATEGORY_TASKS and os.path.lexists(f"{tasks_dir}/{parsed.canonical}"):
        return None
    if find_item(ProjectLayout(pathlib.Path(project_root)), item_id) is not None:
        return None
    archive = archive_layout_for_tasks_dir(tasks_dir)
    if archive is None:
        return None
    path = find_item(archive, item_id)
    if path is None:
        return None
    if parsed.category == CATEGORY_TASKS:
        status_file = path / "status.md"
        state = (task_state(status_file) or "(blank)") if status_file.is_file() else "(no status.md)"
    else:
        text = _read_text(path)
        fields = _universal_newlines(_json_text(text)) if text is not None else ""
        state = md_fields.field_value(fields, "Status") or md_fields.field_value(fields, "State") or "(no Status field)"
    return f"{state}{ARCHIVED_SUFFIX}"


def _universal_newlines(text: str) -> str:
    """*text* with CRLF and lone CR line endings read as LF, as a text-mode read does."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _halt_state(project_root: str) -> tuple[str, str, str | None]:
    """``(state, event, halt_after_event)`` from the shared HALT / HALT-AFTER reader; normal when it fails.

    *state* and *event* are the first stop in force (the HALT before a
    HALT-AFTER); *halt_after_event* is the token of a HALT-AFTER pending
    beside a HALT (``""`` when unread), ``None`` when there is none.
    """
    try:
        from pgai_agent_kanban.dashboard.halt_state import halt_stops

        stops = halt_stops(pathlib.Path(project_root))
    except Exception:  # noqa: BLE001 -- a display never refuses over the optional reader
        return "normal", "", None
    if not stops:
        return "normal", "", None
    (state, event), *beside = stops
    return state, event or "", (beside[0][1] or "") if beside else None


def _pending_bundles(project_root: str) -> tuple[PendingBundle, ...]:
    requirements = f"{project_root}/requirements"
    if not os.path.isdir(requirements) or os.path.islink(requirements):
        return ()
    try:
        names = sorted(entry.name for entry in os.scandir(requirements) if entry.name.endswith(".md"))
    except OSError:
        return ()
    pending = []
    for name in names:
        if not _BUNDLE_RE.fullmatch(name):
            continue
        path = f"{requirements}/{name}"
        status = ""
        if os.path.isfile(path):
            text = _read_text(path)
            if text is not None:
                status = md_fields.field_value(_universal_newlines(_json_text(text)), "Status")
        status = status or "(no Status field)"
        if status.lower() not in ("done", "wont-do"):
            pending.append(PendingBundle(name, status))
    return tuple(pending)


def _project_details(kanban_root: str, project: str, now: int) -> ProjectDetails:
    project_root = f"{kanban_root}/projects/{project}"
    halt_state, halt_event, halt_after_event = _halt_state(project_root)
    posture: PostureDetail | None = None
    error: defer_posture.DeferPostureError | None = None
    try:
        defer = defer_posture.resolve_defer_posture(kanban_root, project)
    except defer_posture.DeferPostureError as exc:
        error = exc
    else:
        posture = PostureDetail(
            halt_state, halt_event, defer, _posture_active_rc(f"{project_root}/release-state.md"), halt_after_event
        )
    return ProjectDetails(
        locks=_release_locks(kanban_root, project, now),
        stale_threshold=ops_locks.project_stale_age_threshold(_lock_ctx(kanban_root), project),
        queue_tails=_queue_tails(project_root),
        posture=posture,
        posture_error=error,
        pending_bundles=_pending_bundles(project_root),
        now=now,
        kanban_root=kanban_root,
    )


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


def resolve_verdicts(
    kanban_root: PathLike,
    projects: Sequence[str] | None = None,
    *,
    details: bool = False,
    unresolved_missing: bool = True,
    now: int | None = None,
    details_now: int | None = None,
) -> VerdictReport:
    """Resolve the verdict of every project in *projects*, in order. Read-only.

    The one function behind ``why.sh``, ``verdict-report.sh`` and
    ``GET /verdicts``.

    Args:
        kanban_root:        The kanban root; paths in the result are built on it as given.
        projects:           Project names; None walks projects.cfg in priority order.
        details:            Add :class:`ProjectDetails` for the one project named,
                            when its directory exists.
        unresolved_missing: Report a project with no directory as an
                            :class:`UnresolvedProject` (the default) rather than
                            resolving it like an empty one.
        now:                The verdict's "now" (see :func:`resolve_project_verdict`).
        details_now:        The details' "now" (default: the wall clock).

    Returns:
        The :class:`VerdictReport`. A deferral posture that refuses is carried
        in ``details.posture_error``, not raised.

    Raises:
        ValueError: *details* with other than exactly one project.
        ini.IniError: *projects* is None and projects.cfg is malformed.
    """
    root = os.fspath(kanban_root)
    registry: list[str] | None = None
    if projects is None:
        registry = [e.name for e in ini.projects_registry(root)]
    names = list(projects) if projects is not None else list(registry or ())
    if details and len(names) != 1:
        raise ValueError(f"details are per-project: name exactly one project (got {len(names)})")
    entries: list[ProjectVerdict | UnresolvedProject] = []
    # One scheduler reading and one wake-start check serve every project of the report (:func:`_one_root_read`).
    with _one_root_read():
        for name in names:
            project_root = f"{root}/projects/{name}"
            if unresolved_missing and not os.path.isdir(project_root):
                if registry is None:
                    try:
                        registry = [e.name for e in ini.projects_registry(root)]
                    except (ini.IniError, UnicodeDecodeError):
                        registry = None
                registered = None if registry is None else name in registry
                entries.append(
                    UnresolvedProject(name, project_root, UNRESOLVED_ERROR, registered, tuple(registry or ()), root)
                )
            else:
                entries.append(resolve_project_verdict(root, name, now=now))
    report_details = None
    if details and isinstance(entries[0], ProjectVerdict):
        current = int(time.time()) if details_now is None else details_now
        report_details = _project_details(root, names[0], current)
    return VerdictReport(tuple(entries), report_details)


# ---------------------------------------------------------------------------
# Text renderers
# ---------------------------------------------------------------------------


def render_why_lines(report: VerdictReport) -> str:
    """One line per project, newline-terminated: its verdict line, or its unresolved line."""
    return "".join(f"{e.line}\n" for e in report.entries)


def _render_locks_text(details: ProjectDetails) -> str:
    if not details.locks:
        return "no locks held for this project"
    threshold = details.stale_threshold
    lines = []
    for lock in details.locks:
        lines.append(f"lock: {lock.path}")
        lines.append(f"  {ops_locks.describe_held(lock.record, details.now)}")
        liveness = ops_locks.lock_file_verdict(lock.path, lock.record)
        verdict = ops_locks.held_verdict(lock.record, threshold.seconds, details.now, liveness=liveness)
        if verdict is not None:
            lines.append(f"  held verdict: {verdict}")
        if liveness == ops_locks.HELD_ELSEWHERE:
            lines.append(f"  note: {ops_locks.held_elsewhere_note(lock.record, details.kanban_root)}")
        elif liveness == "stale" and ops_locks.pid_liveness_verdict(lock.record) == "held":
            lines.append(
                "  note: no process holds this lock; the record is a leftover of a dead holder "
                f"(pid {ops_locks.lock_field(lock.record, 'pid')} is running but is not its holder)"
            )
        lines.append(f"  provenance: {lock.provenance}")
        lines.append(
            f"  stale-age threshold: {ops_locks.format_age_seconds(threshold.seconds)} ({threshold.derivation})"
        )
        if lock.violation:
            lines.append(
                "  ⚠️ VIOLATION: a lock this framework holds must never exist without a provenance record "
                f'({_lock_provenance_sh(details.kanban_root)}, "Truncate-free release") -- run '
                f"{installed_script_command(details.kanban_root, 'release-locks.sh')} to inspect or clear it."
            )
    return "\n".join(lines)


def _render_queue_tails_text(details: ProjectDetails) -> str:
    if details.queue_tails is None:
        return "no queues found for this project"
    lines = []
    for tail in details.queue_tails:
        lines.append(f"queue: {tail.agent}")
        if not tail.entries:
            lines.append("  (no entries)")
        for entry in tail.entries:
            lines.append(f"  [{entry.marker}] {entry.task_id}  status.md: {entry.status_state}")
    return "\n".join(lines)


def _describe_token(token: str) -> str:
    try:
        from pgai_agent_kanban.halt_after.token import describe_token

        return describe_token(token)
    except Exception:  # noqa: BLE001 -- the raw token is the fallback wording
        return token


def _draining_line(token: str) -> str:
    """The posture line of a pending HALT-AFTER whose token is *token* (``""`` when unread)."""
    if not token:
        return "HALT-AFTER: draining (token not readable)"
    described = _describe_token(token)
    if described != token:
        return f"HALT-AFTER: draining (token={token}, {described})"
    return f"HALT-AFTER: draining (token={token})"


def _render_posture_text(details: ProjectDetails) -> str:
    posture = details.posture
    assert posture is not None
    if posture.halt_state == "halted":
        event = posture.halt_event
        lines = [f"HALT: present (event: {event})" if event else "HALT: present (no event recorded)"]
        if posture.halt_after_event is not None:
            lines.append(_draining_line(posture.halt_after_event))
    elif posture.halt_state == "draining":
        lines = [_draining_line(posture.halt_event)]
    else:
        lines = ["HALT/HALT-AFTER: none in force"]
    defer = posture.defer
    lines.append(f"deferred_bugs={defer.deferred_bugs.value} ({defer.deferred_bugs.tier})")
    lines.append(f"deferred_bug_level={defer.deferred_bug_level.value} ({defer.deferred_bug_level.tier})")
    lines.append(f"defer_piggyback={defer.defer_piggyback.value} ({defer.defer_piggyback.tier})")
    until = defer.until.value or "(none)"
    if defer.until.tier == defer_posture.TIER_CAMPAIGN_FILE:
        lines.append(f"until={until} (campaign file: {defer.campaign_file.value})")
    else:
        lines.append(f"until={until} (default)")
    lines.append(f"Active RC: {posture.active_rc}")
    if details.pending_bundles:
        lines.extend(f"pending bundle: {b.name}: {b.status}" for b in details.pending_bundles)
    else:
        lines.append("no pending bundles")
    return "\n".join(lines)


def render_why_details(report: VerdictReport, show_queues_pane: str) -> str:
    """The ``why.sh --details`` pane up to and including the posture section.

    Args:
        report:           A report with details for one resolved project whose
                          posture resolved.
        show_queues_pane: The ``show-queues.sh --project NAME --details`` pane,
                          embedded as it renders.

    Returns:
        The verdict line, then the locks, queue tails, show-queues and
        posture sections, newline-terminated.
    """
    entry, details = report.entries[0], report.details
    assert isinstance(entry, ProjectVerdict) and details is not None and details.posture is not None
    sections = (
        ("locks", _render_locks_text(details)),
        ("queue tails (last 5, raw markers)", _render_queue_tails_text(details)),
        ("show-queues --details", show_queues_pane.rstrip("\n")),
        ("posture", _render_posture_text(details)),
    )
    return f"{entry.line}\n" + "".join(f"\n== {title} ==\n{body}\n" for title, body in sections)


def _block(fields: Sequence[tuple[str, object]]) -> str:
    return "".join(f"{key}={value}\n" for key, value in fields)


def _verdict_block(entry: ProjectVerdict | UnresolvedProject) -> str:
    if isinstance(entry, UnresolvedProject):
        return _block(
            (("project", entry.project), ("error", entry.error), ("cause", entry.cause), ("remedy", entry.remedy))
        )
    fields: list[tuple[str, object]] = [
        ("project", entry.project),
        ("verdict", entry.verdict),
        ("exit_code", entry.exit_code),
        ("cause", entry.cause),
        ("remedy", entry.remedy),
        ("line", entry.line),
    ]
    if entry.task_id:
        fields.append(("task_id", entry.task_id))
    if entry.task_state:
        fields.append(("task_state", entry.task_state))
    if entry.minutes_in_state is not None:
        fields.append(("minutes_in_state", entry.minutes_in_state))
    return _block(fields)


def _detail_blocks_before_posture(project: str, details: ProjectDetails) -> list[str]:
    """The release_lock and queue blocks, in the order the report prints them."""
    groups: list[list[str]] = []
    threshold = details.stale_threshold
    if details.locks:
        groups.append(
            [
                _block(
                    (
                        ("kind", "release_lock"),
                        ("project", project),
                        ("path", lock.path),
                        ("age_seconds", lock.age_seconds),
                        ("held_seconds", "none" if lock.held_seconds is None else lock.held_seconds),
                        ("provenance", lock.provenance),
                        ("stale_threshold_seconds", threshold.seconds),
                        ("stale_threshold_derivation", threshold.derivation),
                        ("violation", "true" if lock.violation else "false"),
                    )
                )
                for lock in details.locks
            ]
        )
    else:
        groups.append([_block((("kind", "release_lock"), ("project", project), ("none", "true")))])
    if details.queue_tails is None:
        groups.append([_block((("kind", "queue_tail"), ("project", project), ("none", "true")))])
    else:
        queue_blocks = []
        for tail in details.queue_tails:
            if not tail.entries:
                queue_blocks.append(
                    _block((("kind", "queue_tail"), ("project", project), ("agent", tail.agent), ("none", "true")))
                )
            for entry in tail.entries:
                queue_blocks.append(
                    _block(
                        (
                            ("kind", "queue_entry"),
                            ("project", project),
                            ("agent", tail.agent),
                            ("marker", entry.marker),
                            ("task_id", entry.task_id),
                            ("status_state", entry.status_state),
                        )
                    )
                )
        groups.append(queue_blocks)
    return ["\n" + "\n".join(group) for group in groups]


def _posture_block(project: str, details: ProjectDetails) -> str:
    posture = details.posture
    assert posture is not None
    defer = posture.defer
    fields: list[tuple[str, object]] = [("kind", "posture"), ("project", project), ("halt_state", posture.halt_state)]
    if posture.halt_state != "normal" and posture.halt_event:
        fields.append(("halt_event", posture.halt_event))
    if posture.halt_after_event is not None:
        fields.append(("halt_after_event", posture.halt_after_event))
    fields += [
        ("deferred_bugs", defer.deferred_bugs.value),
        ("deferred_bugs_tier", defer.deferred_bugs.tier),
        ("deferred_bug_level", defer.deferred_bug_level.value),
        ("deferred_bug_level_tier", defer.deferred_bug_level.tier),
        ("defer_piggyback", defer.defer_piggyback.value),
        ("defer_piggyback_tier", defer.defer_piggyback.tier),
        ("until", defer.until.value or "(none)"),
        ("until_tier", defer.until.tier),
    ]
    if defer.until.tier == defer_posture.TIER_CAMPAIGN_FILE:
        fields.append(("campaign_file", defer.campaign_file.value))
    fields.append(("active_rc", posture.active_rc))
    return _block(fields)


def _pending_blocks(project: str, details: ProjectDetails) -> str:
    if not details.pending_bundles:
        return _block((("kind", "pending_bundle"), ("project", project), ("none", "true")))
    return "\n".join(
        _block((("kind", "pending_bundle"), ("project", project), ("name", b.name), ("status", b.status)))
        for b in details.pending_bundles
    )


def render_report_blocks(report: VerdictReport) -> str:
    """The key=value blocks ``verdict-report.sh`` prints for *report*.

    One block per project, blank-line separated; with details, the
    release_lock, queue_entry / queue_tail, posture and pending_bundle
    blocks follow. When the deferral posture refused, the text stops where
    the posture block would start -- the caller prints the refusal.
    """
    text = "\n".join(_verdict_block(e) for e in report.entries)
    details = report.details
    if details is None:
        return text
    project = report.entries[0].project
    text += "".join(_detail_blocks_before_posture(project, details)) + "\n"
    if details.posture is None:
        return text
    return text + _posture_block(project, details) + "\n" + _pending_blocks(project, details)


# ---------------------------------------------------------------------------
# JSON (GET /verdicts)
# ---------------------------------------------------------------------------


def _json_text(value: str) -> str:
    """*value* with any undecodable byte read as U+FFFD, so it serialises as JSON."""
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _verdict_json(entry: ProjectVerdict | UnresolvedProject) -> dict:
    if isinstance(entry, UnresolvedProject):
        return {
            "project": _json_text(entry.project),
            "error": entry.error,
            "cause": _json_text(entry.cause),
            "remedy": _json_text(entry.remedy),
        }
    body: dict = {
        "project": _json_text(entry.project),
        "verdict": entry.verdict,
        "exit_code": entry.exit_code,
        "cause": _json_text(entry.cause),
        "remedy": _json_text(entry.remedy),
        "line": _json_text(entry.line),
    }
    if entry.task_id:
        body["task_id"] = _json_text(entry.task_id)
    if entry.task_state:
        body["task_state"] = entry.task_state
    if entry.minutes_in_state is not None:
        body["minutes_in_state"] = entry.minutes_in_state
    return body


def _posture_json(details: ProjectDetails) -> dict:
    posture = details.posture
    assert posture is not None
    defer = posture.defer

    def field(value: defer_posture.PostureValue) -> dict:
        return {"value": _json_text(value.value), "tier": value.tier}

    until = {"value": _json_text(defer.until.value) or "(none)", "tier": defer.until.tier}
    body: dict = {
        "halt_state": posture.halt_state,
        "deferred_bugs": field(defer.deferred_bugs),
        "deferred_bug_level": field(defer.deferred_bug_level),
        "defer_piggyback": field(defer.defer_piggyback),
        "until": until,
        "active_rc": posture.active_rc,
    }
    if posture.halt_state != "normal" and posture.halt_event:
        body["halt_event"] = _json_text(posture.halt_event)
    if posture.halt_after_event is not None:
        body["halt_after_event"] = _json_text(posture.halt_after_event)
    if defer.until.tier == defer_posture.TIER_CAMPAIGN_FILE:
        until["campaign_file"] = _json_text(defer.campaign_file.value)
    body["pending_bundles"] = [
        {"name": _json_text(b.name), "status": _json_text(b.status)} for b in details.pending_bundles
    ]
    return body


def _locks_json(details: ProjectDetails) -> list[dict]:
    threshold = details.stale_threshold
    return [
        {
            "path": _json_text(lock.path),
            "provenance": _json_text(lock.provenance),
            "stale_threshold_derivation": threshold.derivation,
            "violation": lock.violation,
            "age_seconds": lock.age_seconds,
            "held_seconds": lock.held_seconds,
            "stale_threshold_seconds": threshold.seconds,
        }
        for lock in details.locks
    ]


def _queue_tails_json(details: ProjectDetails) -> list[dict]:
    return [
        {
            "agent": _json_text(tail.agent),
            "entries": [
                {
                    "marker": _json_text(e.marker),
                    "task_id": _json_text(e.task_id),
                    "status_state": _json_text(e.status_state),
                }
                for e in tail.entries
            ],
        }
        for tail in details.queue_tails or ()
    ]


def verdicts_json(report: VerdictReport) -> dict:
    """The ``GET /verdicts`` body for *report* (without ``warnings``).

    ``{"verdicts": [...]}``, plus ``posture``, ``release_locks`` and
    ``queue_tails`` when the report carries details whose posture resolved.
    A field with no content is omitted, never null -- except
    ``held_seconds``, which is null for a lock with no recorded
    ``acquired_at``.
    """
    body: dict = {"verdicts": [_verdict_json(e) for e in report.entries]}
    details = report.details
    if details is not None and details.posture is not None:
        body["posture"] = _posture_json(details)
        body["release_locks"] = _locks_json(details)
        body["queue_tails"] = _queue_tails_json(details)
    return body


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _write_stdout(text: str) -> None:
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode("utf-8", "surrogateescape"))
    sys.stdout.buffer.flush()


def _emit_posture_error(exc: defer_posture.DeferPostureError) -> None:
    sys.stdout.flush()
    emit_error_contract(exc.error, exc.message, exc.remedy)


def _cli_why_details(root: str, report: VerdictReport) -> int:
    """Print the ``why.sh --details`` pane through the posture section."""
    from pgai_agent_kanban.ops.read import render_queues

    entry = report.entries[0]
    if isinstance(entry, UnresolvedProject):
        print(entry.line, file=sys.stderr)
        return EXIT_REFUSED
    project = entry.project
    try:
        pane = render_queues(OpsContext(kanban_root=pathlib.Path(root)), project, project, True)
    except OpsError as exc:
        print(exc, file=sys.stderr)
        return EXIT_REFUSED
    sys.stderr.write(pane.stderr)
    sys.stderr.flush()
    details = report.details
    if details is None or details.posture_error is not None:
        if details is not None and details.posture_error is not None:
            _emit_posture_error(details.posture_error)
        return EXIT_REFUSED
    _write_stdout(render_why_details(report, pane.stdout))
    return report.entries[0].exit_code


def _cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m pgai_agent_kanban.ops resolve_verdicts", add_help=False)
    parser.add_argument(
        "--kanban-root",
        required=True,
        help="kanban root holding projects.cfg and projects/ (required)",
    )
    parser.add_argument(
        "--render",
        required=True,
        choices=("why", "report"),
        help=("why: one verdict line per project, exit with the worst code; report: key=value " "blocks, exit 0"),
    )
    parser.add_argument(
        "--details",
        action="store_true",
        help=("with --render why and exactly one project, also print the locks, queue and posture " "sections"),
    )
    parser.add_argument(
        "projects",
        nargs="*",
        help="the project names to resolve, in the order given",
    )
    return parser


def _cli_main(argv: list[str] | None = None) -> int:
    """Run ``resolve_verdicts`` from the command line (see the module docstring)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in CLI_VERBS:
        print(f"verdict: VERB must be one of: {', '.join(CLI_VERBS)}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        opts = _cli_parser().parse_args(args[1:])
    except SystemExit:
        return EXIT_REFUSED
    if opts.details and len(opts.projects) != 1:
        print("verdict: --details takes exactly one project", file=sys.stderr)
        return EXIT_REFUSED
    why = opts.render == "why"
    report = resolve_verdicts(opts.kanban_root, opts.projects, details=opts.details)
    if why and opts.details:
        return _cli_why_details(opts.kanban_root, report)
    if why:
        _write_stdout(render_why_lines(report))
        # A project with no directory reached no verdict: the walk refuses
        # rather than folding it into the worst verdict code.
        if any(isinstance(e, UnresolvedProject) for e in report.entries):
            return EXIT_REFUSED
        return report.worst_exit_code
    _write_stdout(render_report_blocks(report))
    if report.details is not None and report.details.posture_error is not None:
        _emit_posture_error(report.details.posture_error)
        return EXIT_REFUSED
    return 0
