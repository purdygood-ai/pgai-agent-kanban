"""
write.py — Python implementations of the write operations for the ops library.

This module provides the halt family, deposit_intake, close_item, wontdo_item,
delete_item, and reset_item as pure Python functions that operate on the filesystem.

Halt signal layout (mirrors operator_ops.sh):

    Per-project HALT signals:
        <project_root>/HALT         — hard-halt: wake loop exits cleanly
        <project_root>/HALT-AFTER   — soft-drain: evaluated by halt_after module;
                                       promoted to HALT when drain condition is met

    Global HALT signal:
        <kanban_root>/HALT          — blocks ALL projects at next wake iteration

Sentinel provenance:

    halt, halt_global, halt_after and defer each append one record to
    <kanban_root>/logs/sentinel-writes.log after a write that changed their
    sentinel (none for an idempotent no-op).  The record is one line of
    tab-separated key=value fields -- time, epoch, op, path, sha256, entry
    (the writing process's command line), pid, ppid, parent (the parent's
    command line, e.g. the halt-after.sh that called the CLI shim), user,
    test (the pytest node id when written under pytest, else "-").  The
    format is defined once in pgai_agent_kanban.lib.sentinel_provenance; the
    sentinel's own bytes are unchanged.  scripts/lib/sentinel_leak_check.sh
    reads the log to tell an operator or agent write made during a gated
    suite from a sentinel the suite left behind.  A
    record that cannot be appended is narrated as one stderr warning and
    never fails the write or changes its exit code.

Blocked ledger:

    unhalt, reset_item, delete_item, close_item and wontdo_item close the
    matching block on the project's blocked-interval ledger
    (pgai_agent_kanban.metrics.blocked_ledger) through the shared stamps in
    pgai_agent_kanban.task_status.  unhalt closes ``halt:project``: class
    human, cause chain when the HALT it removed was raised by the chain (no
    operator record for it in the sentinel-writes log), cause operator
    otherwise.  reset_item and delete_item close ``task:<TASK-ID>`` with
    class human (reason_code ``reset`` / ``delete``); close_item and
    wontdo_item close it with class any.  Each closes only an open block, under the
    version it was opened with, and is best-effort (CENSUS CLASS CONVERT):
    a ledger failure prints at most one stderr warning and never changes
    the operation, its exit code, or its REST twin's response.

Functions:

    halt(ctx, project) -> str
        Create PROJECT_ROOT/HALT, or mark a HALT the chain wrote as the
        operator's.  Idempotent.  Records provenance when it changes the
        file; returns HALT_CREATED, HALT_RECORDED or HALT_UNCHANGED.

    halt_narration(project, halt_path, outcome) -> str
        The one line halt.sh and POST /operations/halt print for an outcome.

    unhalt(ctx, project)
        Remove PROJECT_ROOT/HALT.  Idempotent.  A removal closes the
        ``halt:project`` block on the blocked ledger (see above) and removes
        OVERWATCH's recovery marker ``overwatch/resolving.md`` with it.

    halt_after(ctx, project, token="rc")
        Write TOKEN to PROJECT_ROOT/HALT-AFTER.  Overwrites any existing sentinel.
        Records provenance when the file's content changed.

    halt_global(ctx)
        Create KANBAN_ROOT/HALT.  Idempotent.  Records provenance when it
        creates the file.

    unhalt_global(ctx)
        Remove KANBAN_ROOT/HALT.  Idempotent.

    defer(ctx, project, until)
        Arm the DEFER-LOW-BUGS campaign file for a project, until the named
        release.  Validates UNTIL first, then resolves PROJECT exactly as
        resolve_project_name does.  Idempotent for the same target; a
        different target replaces the file and records provenance.
        Returns a CampaignChange.

    undefer(ctx, project)
        Remove a project's DEFER-LOW-BUGS campaign file.  Idempotent.
        Returns a CampaignChange.

    set_version_ceiling(ctx, project, show=False, patch=None, minor=None, major=None,
                        no_patch=False, no_minor=False, no_major=False, dry_run=False)
        Show or set max_patch / max_minor / max_major in the project's
        project.cfg [versioning] section; --no-patch / --no-minor /
        --no-major write the explicit no-ceiling spelling ``none``.  Every other line keeps its bytes;
        the write is atomic and keeps the file's mode.  Returns a
        CeilingReport carrying the lines set-version-ceiling.sh prints.

    set_integration_tests(ctx, project, show=False, level=None, dry_run=False)
        Show or set the integration test level (off, standard or full) in
        the project's project.cfg [testing] integration_tests line, adding
        the line (and the section) when absent.  --show reads the value by
        the rule pp_integration_tests shares (lib.integration_level).  Every
        other line keeps its bytes; the write is atomic and keeps the file's
        mode.  Returns an IntegrationTestsReport carrying the lines
        set-integration-tests.sh prints.

    switch_provider(ctx, provider)
        Set kanban.cfg [providers] active to a recognized provider whose CLI
        is on PATH.  Every other line keeps its bytes; the write is atomic
        and keeps the file's mode.  Returns a ProviderSwitch.

    deposit_intake(ctx, project, file_path)
        Copy a staged intake file into the correct project intake directory,
        routing by filename prefix.  Atomic: temp+chmod, then hard-link the
        temp file to the target and unlink the temp.  A BUG-* draft claims
        its number atomically (claim_next_bug_id): deposited as named when
        the number is free, renumbered to the next free number -- title and
        **Bug ID:** lines rewritten -- when it is taken; a BUG-* name that
        fails the ledger filename contract, a draft that reports the
        same defect as a live bug (lib.bug_filing.find_same_defect), or a
        copy of a closed bug's file (lib.bug_filing.find_closed_redraft), is
        refused before anything is written.  PRIORITY-* and requirements deposits are no-clobber (fail
        if the target exists).  Returns the deposited Path on success.

    close_item(ctx, project, key, state="done", note="", dry_run=False)
        Set the terminal state on a task or intake item identified by key.
        For agent tasks: always writes DONE to ## State, clears ## Blockers and
        ## Needs Human, flips the agent queue marker to [x], and closes the
        task's open blocked-ledger block with class any.
        For intake items: sets ## Status to state (one of
        lib.terminal_states.CLOSED_STATES: done|wont-do|duplicate), optionally
        records note in ## Close Note, flips the backlog marker to [x].
        duplicate requires a note naming the surviving item (the pointer).
        Closing a needs-operator item also closes its open operator-inbox
        entries.

    set_needs_operator(ctx, project, key, question, now=None)
        Set a bug or priority item's ## Status to needs-operator and write
        one operator-inbox entry (Source: the item, Question: QUESTION)
        through overwatch.inbox.write_entry.  Returns the InboxEntry.

    reopen_needs_operator_item(ctx, project, source)
        Set the needs-operator bug or priority item an inbox entry's Source
        names back to open; overwatch.inbox.answer_entry calls it.  Returns
        the reopened item's path, or None when the source names no such item.

    check_needs_operator(ctx, project, key, question)
        Run every set_needs_operator check and write nothing: a caller that
        must know all its needs-operator writes will be accepted before its
        first write (the PM materializer) calls this first.  Returns the
        item's path.

    ride_along_item(ctx, project, key, requirement)
        List an open bug in a requirement's ## Bundled Items as a ride-along
        (``- NAME (`PATH`) — ride-along``; the section is created at the end
        of the file when absent), then set the bug's ## Status to running
        and its bug_backlog line, when present, to [x].  The release step
        then promotes or carries it exactly as a bundled item.  Returns the
        bug's path.

    wontdo_item(ctx, project, key, note="")
        Mark an agent task as WONT-DO.  Clears ## Blockers and ## Needs Human.
        A non-empty note (the reason) is recorded in ## Close Note, directly
        after ## State.  Flips the agent queue marker to [x].  Closes the
        task's open blocked-ledger block with class any.

    delete_item(ctx, project, key, force=False, dry_run=False)
        Delete a task (its folder moves to the project's archive) or intake item
        (file, removed) identified by key.
        Terminal-state guard: refuses non-terminal items unless force=True.
        Terminal states: "done", "wont-do" and "duplicate", plus the retired
        "superseded", read as "wont-do" (case-insensitive; defined in
        lib.terminal_states).  dry_run applies the same resolution and
        guard, raising the same refusals, and removes nothing.

    reset_item(ctx, project, key, keep_artifacts=False, force=False, discard_branch=False)
        Reset a task or intake item to a re-pickable state.
        For agent tasks: refuses if state is WORKING (Refused exception, exit 2).
          Without --force, a stale worktree (registration or on-disk path) raises
          Refused (exit 2) after printing the removal recipe to stderr.  With
          --force, performs cleanup (worktree remove, prune, rm -rf, branch delete)
          narrating each step; raises MountPinned (exit 4) if mount-pinned.
          Regenerates status.md from the BACKLOG template (amnesia guarantee),
          closes the task's open blocked-ledger block with class human,
          clears artifacts/ and task logs/, flips queue marker to [ ], deletes
          the feature branch from the project dev tree, runs git worktree prune,
          and appends one line to the operator reset log.  A feature branch
          holding unmerged commits is kept instead (tip and commit count
          printed), with logs/progress.log and a ## Resume Mode branch section
          so the next dispatch resumes from it -- unless discard_branch
          force-deletes it ("discarding N commits at <hash>").
        For bug/priority intake: resets ## Status to "open", flips backlog
          marker to [ ].
        For requirements intake: resets ## Status to "open", flips pm_backlog
          marker to [ ], clears the PM materializer's .materialized.* hash-marker.

    set_marker(queue_file, item_key, marker, ignore_case=False)
        Rewrite the bracket marker of every queue line for item_key to one of
        " ", "W", "A", "B", "x" ("" reads as " "), leaving the "- " prefix and
        description untouched.  Returns False when the file or line is absent.

    remove_marker(queue_file, item_key, ignore_case=False)
        Delete every queue line for item_key.  Returns False when the file or
        line is absent.

    queue_entries(queue_file, item_key, ignore_case=False)
        Return every queue line for item_key, whole, in file order — the
        lines remove_marker would delete.  [] when the file or line is absent.

    append_queue_lines(queue_file, lines)
        Append whole queue lines, markers as given, skipping any line the
        file already holds byte for byte; creates a missing file.  Atomic.
        Returns the number of lines appended.  This and remove_marker are
        how a line moves between a live queue file and the archive's copy.

All functions raise OpsError on argument or filesystem failure, NotFound when
the key is not found, Ambiguous when the key prefix matches multiple items,
and Refused when a guard rejects the operation.  They do not exit the process
and do not print to stdout — that is the caller's responsibility (CLI wrappers,
REST adapters).

CLI usage (bash delegation shim):
    python3 -m pgai_agent_kanban.ops halt        PROJECT_ROOT
    python3 -m pgai_agent_kanban.ops unhalt       PROJECT_ROOT
    python3 -m pgai_agent_kanban.ops halt_after   PROJECT_ROOT [TOKEN]
    python3 -m pgai_agent_kanban.ops halt_global  KANBAN_ROOT
    python3 -m pgai_agent_kanban.ops unhalt_global KANBAN_ROOT
    python3 -m pgai_agent_kanban.ops defer        KANBAN_ROOT PROJECT UNTIL
    python3 -m pgai_agent_kanban.ops undefer      KANBAN_ROOT PROJECT
    python3 -m pgai_agent_kanban.ops set_version_ceiling KANBAN_ROOT PROJECT SHOW PATCH MINOR MAJOR
                                                         NO_PATCH NO_MINOR NO_MAJOR DRY_RUN
    python3 -m pgai_agent_kanban.ops set_integration_tests KANBAN_ROOT PROJECT SHOW LEVEL DRY_RUN
    python3 -m pgai_agent_kanban.ops switch_provider KANBAN_ROOT PROVIDER
    python3 -m pgai_agent_kanban.ops deposit_intake PROJECT_ROOT FILE_PATH
    python3 -m pgai_agent_kanban.ops close_item  PROJECT_ROOT KEY [STATE] [NOTE] [DRY_RUN]
    python3 -m pgai_agent_kanban.ops set_needs_operator PROJECT_ROOT KEY QUESTION
    python3 -m pgai_agent_kanban.ops wontdo_item PROJECT_ROOT KEY [NOTE]
    python3 -m pgai_agent_kanban.ops delete_item PROJECT_ROOT KEY [FORCE] [DRY_RUN]
    python3 -m pgai_agent_kanban.ops reset_item  PROJECT_ROOT KEY [KEEP_ARTIFACTS] [FORCE] [DISCARD_BRANCH]
    python3 -m pgai_agent_kanban.ops set_marker    QUEUE_FILE KEY MARKER [IGNORE_CASE]
    python3 -m pgai_agent_kanban.ops remove_marker QUEUE_FILE KEY [IGNORE_CASE]
    python3 -m pgai_agent_kanban.ops render_marker QUEUE_FILE KEY MARKER [IGNORE_CASE]
    python3 -m pgai_agent_kanban.ops render_ensure_marker QUEUE_FILE KEY MARKER
    python3 -m pgai_agent_kanban.ops commit_marker QUEUE_FILE KEY MARKER [IGNORE_CASE]
    python3 -m pgai_agent_kanban.ops commit_ensure_marker QUEUE_FILE KEY MARKER
    python3 -m pgai_agent_kanban.ops append_queue_lines QUEUE_FILE LINE...
    python3 -m pgai_agent_kanban.ops get_markers   QUEUE_FILE KEY [IGNORE_CASE]
    python3 -m pgai_agent_kanban.ops scan_queue    QUEUE_FILE TASKS_ROOT ID_PATTERN LIMIT RULE...
    python3 -m pgai_agent_kanban.ops unmerged_branch_commits DEV_TREE BRANCH
    python3 -m pgai_agent_kanban.ops keep_detached_commits WORKTREE BRANCH

Note: the package-level entry point (python3 -m pgai_agent_kanban.ops) is the canonical
CLI path.  Running this submodule directly via -m pgai_agent_kanban.ops.write runs it as
__main__ beside a second copy that the modules it calls import (overwatch.inbox imports
ops.write), which runpy warns about when the copy already exists.
The _cli_main() function below is the implementation; __main__.py is the entry point.

Exit codes: 0 success, 1 error (message on stderr).
For defer/undefer: 1 for every refusal (the dual-channel block on stderr) and
    for a filesystem error; the success narration is printed to stdout.
For set_version_ceiling: 2 the project has no project.cfg, 1 every other refusal
    (no action, a ceiling that is not a non-negative integer -- the dual-channel
    block on stderr -- or a write failure); the report lines go to stdout.
    PROJECT is the resolved name; SHOW, NO_PATCH, NO_MINOR, NO_MAJOR and
    DRY_RUN are "true"/"false"; an empty PATCH, MINOR or MAJOR leaves that
    ceiling alone.
For set_integration_tests: the set_version_ceiling codes -- 2 the project has no
    project.cfg, 1 every other refusal (no action, a level that is not off,
    standard or full -- the dual-channel block on stderr -- or a write failure);
    the report lines go to stdout. PROJECT is the resolved name; SHOW and
    DRY_RUN are "true"/"false"; an empty LEVEL leaves the level alone.
For switch_provider: 1 for every refusal (an unrecognized provider -- the
    dual-channel block on stderr -- a CLI missing from PATH, no kanban.cfg, no
    [providers] active key, a write failure); the confirmation goes to stdout.
For deposit_intake: 2 routing refused (including a BUG-* name that fails the ledger
    filename contract), 3 target exists (PRIORITY-* and requirements only),
    4 filesystem error, 5 a BUG-* draft reporting the same defect as a live bug
    or copying a closed bug's file (the dual-channel block on stderr names that bug's ID).
For close_item/wontdo_item/delete_item: 2 ambiguous key, 3 not found, 4 state mutation failed,
    2 (delete) guard refused.  close_item: 1 a --state that is not a closed state, or
    duplicate with no note naming the surviving item (close.duplicate_pointer_missing).
For set_needs_operator: the inbox entry is printed to stdout; every refusal prints the
    dual-channel block on stderr: 2 an empty QUESTION, a closed item, an item that is not a
    bug or priority, or an ambiguous KEY; 3 KEY not found; 4 a write failed.
For reset_item: 2 WORKING state refusal, ambiguous key, or stale-worktree refusal (no --force);
    3 not found; 4 mount-pinned path blocks --force cleanup.
For set_marker/remove_marker: 1 MARKER is not a queue marker, 3 no line for KEY (or no
    QUEUE_FILE), 4 the queue file cannot be read or rewritten.
render_marker prints the queue file with KEY's lines set to MARKER and writes nothing:
    1 bad MARKER, 3 no line for KEY.
render_ensure_marker prints the queue file with KEY's line set to MARKER (the line added
    under ## Queue when absent; a missing file renders a new cache) and writes nothing.
set_marker, remove_marker and the three verbs below hold <QUEUE_FILE>.lock from their
    read to their write, so writers changing different entries of one file at the same
    moment each keep their change.
commit_marker makes render_marker's change in place, keeping the file's mode (the wake's
    mark_backlog): 1 bad MARKER, 3 no line for KEY ("Could not update backlog entry for
    KEY", nothing written), 4 the file cannot be locked, read or written.
commit_ensure_marker makes render_ensure_marker's change in place (discovery's cache flip):
    1 bad MARKER, 4 the file cannot be locked, read or written.
append_queue_lines appends each LINE not already in QUEUE_FILE, byte for byte (pm-agent.sh's
    PM backlog entry): 1 a missing argument or a LINE holding a line break, 4 I/O error.
get_markers prints "[M]" for each line for KEY: 3 no line (nothing printed), 4 unreadable.
scan_queue prints the keys of lines a MARKERS=STATES rule selects (see parse_scan_rule),
    at most LIMIT (0 = all): 1 a bad argument or rule, 4 an unreadable queue file. A
    task whose status.md cannot be read (not valid UTF-8, or an OS error) is left out
    of the keys and named in one stderr line; the scan goes on and still exits 0.
unmerged_branch_commits prints "COUNT SHORT_TIP" when BRANCH holds commits no other
    branch, tag or remote-tracking ref reaches (COUNT -1: the
    branch exists but the count could not be computed -- treat it as work to keep),
    and prints nothing when the branch is absent or holds nothing unique; exit 0
    either way, 1 for a missing argument.
keep_detached_commits puts the commits only WORKTREE's detached HEAD reaches on BRANCH
    (or on BRANCH-detached-<short hash> when the two diverged) and prints
    "BRANCH COUNT SHORT_TIP"; it prints nothing when WORKTREE is on a branch, is
    not a folder, or its HEAD reaches nothing a ref does not hold. Exit 0 either
    way; 3 when such commits exist, or git cannot tell, and they were not put on
    a branch (the reason on stdout); 1 for a missing argument.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import re
import shlex
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NoReturn

from pgai_agent_kanban import task_status as _task_status
from pgai_agent_kanban.env import resolve_kanban_root as _resolve_kanban_root
from pgai_agent_kanban.lib import dev_tree as _dev_tree
from pgai_agent_kanban.lib.atomic_write import atomic_write, serialized_update
from pgai_agent_kanban.lib import branch_prefix as _branch_prefix
from pgai_agent_kanban.lib import defer_posture as _defer_posture
from pgai_agent_kanban.lib import ini
from pgai_agent_kanban.lib.active_provider import VALID_PROVIDERS
from pgai_agent_kanban.lib.error_contract import (
    emit_error_contract,
    format_error_contract,
    parse_error_contract,
)
from pgai_agent_kanban.lib.filename_contract import (
    INTAKE_FILENAME_NOT_BARE,
    INTAKE_ROUTES,
    TARGET_MISMATCH,
    TARGET_NEXT_PATCH,
    TARGET_VERSION_MISMATCH,
    IntakeFilenameRefused,
    filename_semantics_eligible,
    intake_destination,
    is_three_part_version,
    name_version,
    project_version_semantics,
    renamed_for_target,
    requirements_target,
    suggest_semver_requirements_name,
    target_fix,
    target_mismatch_message,
    target_section_sed,
)
from pgai_agent_kanban.lib.ledger_filename_contract import (
    NUMBER_FIELD as _LEDGER_NUMBER_FIELD,
    build_remedy as _ledger_build_remedy,
    ledger_filename_re as _ledger_filename_re,
    ledger_taken_re as _ledger_taken_re,
    next_free_number as _ledger_next_free_number,
    suggest_valid_name as _ledger_suggest_valid_name,
)
from pgai_agent_kanban.lib.md_fields import read_field as _read_md_field
from pgai_agent_kanban.lib.project_cfg import project_cfg_file
from pgai_agent_kanban.lib import semver as _semver
from pgai_agent_kanban.lib.md_fields import set_status_text as _md_set_status_text
from pgai_agent_kanban.lib.queue_scan import (  # noqa: F401 -- re-exported through pgai_agent_kanban.ops
    CANONICAL_MARKERS,
    bracket_marker,
    parse_scan_rule,
    scan_queue,
    scan_verb,
)
from pgai_agent_kanban.lib.sentinel_provenance import (
    CAUSE_OPERATOR,
    record_sentinel_write,
    sentinel_cause,
)
from pgai_agent_kanban.lib import integration_level as _integration_level
from pgai_agent_kanban.lib import temp_root as _temp_root
from pgai_agent_kanban.lib.version_ceiling import (
    CEILING_SECTION,
    NO_CEILING,
    CeilingValueError,
    read_ceiling,
)
from pgai_agent_kanban.lib.terminal_states import (
    ACTIVE_INTAKE_STATES,
    CLOSED_STATES,
    DUPLICATE_STATE,
    LEGACY_STATE_ALIASES,
    NEEDS_OPERATOR_STATE,
    OPEN_STATE,
    RUNNING_STATE,
    canonical_state as _canonical_state,
    is_terminal as _is_terminal_state,
)
from pgai_agent_kanban.ops.context import OpsContext, context_for_project
from pgai_agent_kanban.ops.errors import (
    NO_CLOBBER_MARKER,
    Ambiguous,
    ContractError,
    IoError,
    MountPinned,
    NotFound,
    OpsError,
    Refused,
    SameDefectRefused,
    cli_exit_code,
)
from pgai_agent_kanban.ops.resolve import ResolveResult, resolve_item, resolve_project_name
from pgai_agent_kanban.ops.scheduler_path import read_scheduler_path, shell_env_remedy
from pgai_agent_kanban.overwatch.block_record import strip_block_record as _strip_block_record
from pgai_agent_kanban.overwatch.halt_provenance import (
    ORIGIN_CHAIN,
    append_operator_mark,
    classify_halt,
    installed_script_command,
)

# Blocked-ledger vocabulary (pgai_agent_kanban.metrics.blocked_ledger) the
# unhalt / reset / close / wontdo stamps write; see "Blocked ledger" above.
_HALT_PROJECT_SOURCE = "halt:project"
_BLOCK_CLASS_HUMAN = "human"
_BLOCK_CLASS_ANY = "any"
_BLOCK_CAUSE_CHAIN = "chain"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


#: :func:`halt` created the project's HALT.
HALT_CREATED = "created"
#: :func:`halt` found a HALT the chain wrote and marked it as the operator's.
HALT_RECORDED = "recorded"
#: :func:`halt` found the operator's own HALT and changed nothing.
HALT_UNCHANGED = "unchanged"


def halt(ctx: OpsContext, project: str) -> str:
    """Create the HALT sentinel for the named project, or make an existing one the operator's.

    With no HALT, creates an empty one.  Over a HALT the chain wrote (a CM
    trigger, a HALT-AFTER promotion, an OVERWATCH repair or runaway stop) it
    appends the operator mark (``halt_provenance.operator_mark_line``), so
    the HALT reads as the operator's from then on: OVERWATCH neither clears
    it nor removes it when a repair ends.  Over a HALT that already reads
    as the operator's it changes nothing, so halting twice is idempotent.

    A create or a mark gets a provenance record (op ``halt``) in
    ``<kanban_root>/logs/sentinel-writes.log`` -- see "Sentinel provenance"
    in the module docstring; an unchanged HALT is recorded nowhere.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name as registered in projects.cfg.

    Returns:
        HALT_CREATED, HALT_RECORDED or HALT_UNCHANGED.

    Raises:
        OpsError: If the project root does not exist or the sentinel cannot
                  be created or marked.
    """
    project_root = ctx.project_root(project)
    _require_dir(project_root, "halt")

    halt_path = project_root / "HALT"
    if halt_path.exists():
        if classify_halt(halt_path, kanban_root=ctx.kanban_root).origin != ORIGIN_CHAIN:
            return HALT_UNCHANGED
        if _append_operator_mark(halt_path):
            record_sentinel_write(ctx.kanban_root, halt_path, "halt")
            return HALT_RECORDED
        # The chain HALT was removed between the check and the append: the
        # project is no longer halted, so halt it the ordinary way.

    try:
        halt_path.touch()
    except OSError as exc:
        raise OpsError(f"halt: failed to create HALT sentinel at {halt_path}: {exc}") from exc
    record_sentinel_write(ctx.kanban_root, halt_path, "halt")
    return HALT_CREATED


def _append_operator_mark(halt_path: Path) -> bool:
    """Append the operator mark to the existing *halt_path*; False when the file is gone.

    ``halt_provenance.append_operator_mark`` does the write; this wraps its
    ``OSError`` in the ops error the verb reports.
    """
    try:
        return append_operator_mark(halt_path)
    except OSError as exc:
        raise OpsError(f"halt: failed to mark the HALT at {halt_path} as the operator's: {exc}") from exc


def halt_narration(project: str, halt_path: Path | str, outcome: str) -> str:
    """The line ``halt.sh`` and ``POST /operations/halt`` print for a :func:`halt` *outcome*."""
    if outcome == HALT_RECORDED:
        return (
            f"halt: project {project} was already halted by the chain ({halt_path}); "
            "the operator's stop is recorded on it, so OVERWATCH leaves it in place until you unhalt"
        )
    if outcome == HALT_UNCHANGED:
        return f"halt: project {project} already halted ({halt_path} exists; no change made)"
    return f"halt: HALT signal set for project {project} ({halt_path})"


def unhalt(ctx: OpsContext, project: str) -> None:
    """Remove the HALT sentinel for the named project.

    Idempotent: if PROJECT_ROOT/HALT is already absent, returns without error.

    A HALT this call removes closes the project's open ``halt:project``
    block on the blocked ledger, reason_code ``unhalt``: class human, cause
    chain, when the sentinel-writes log has no operator record that still
    describes the HALT (the chain raised it and a human cleared it); cause
    operator when it has one.  Best-effort -- see "Blocked ledger" in the
    module docstring.  The removal is recorded in the sentinel-writes log
    (op ``unhalt``), so a later chain HALT on the project is never read as
    this operator's.  The removal also removes OVERWATCH's in-progress
    recovery marker, ``overwatch/resolving.md``, when it is there: the
    marker describes a recovery of this HALT and must not outlive it (a
    marker that cannot be removed leaves the command's outcome unchanged).
    With no HALT, nothing is removed, the marker included.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name as registered in projects.cfg.

    Raises:
        OpsError: If the project root does not exist or the sentinel cannot
                  be removed.
    """
    project_root = ctx.project_root(project)
    _require_dir(project_root, "unhalt")

    halt_path = project_root / "HALT"
    if not halt_path.exists():
        return

    try:
        cause = sentinel_cause(halt_path, kanban_root=ctx.kanban_root)
    except Exception:  # noqa: BLE001 - provenance is advisory; no record reads as chain
        cause = _BLOCK_CAUSE_CHAIN

    try:
        halt_path.unlink()
    except OSError as exc:
        raise OpsError(f"unhalt: failed to remove HALT sentinel at {halt_path}: {exc}") from exc
    record_sentinel_write(ctx.kanban_root, halt_path, "unhalt")
    with contextlib.suppress(OSError):  # best-effort: absent, or a folder that is not writable
        (project_root / "overwatch" / "resolving.md").unlink()

    if cause == CAUSE_OPERATOR:
        _task_status.stamp_ledger_block_end(
            ctx.kanban_root,
            project,
            _HALT_PROJECT_SOURCE,
            block_class=_BLOCK_CLASS_ANY,
            cause=CAUSE_OPERATOR,
            reason_code="unhalt",
        )
    else:
        _task_status.stamp_ledger_block_end(
            ctx.kanban_root,
            project,
            _HALT_PROJECT_SOURCE,
            block_class=_BLOCK_CLASS_HUMAN,
            cause=_BLOCK_CAUSE_CHAIN,
            reason_code="unhalt",
        )


def halt_after(ctx: OpsContext, project: str, token: str = "rc") -> None:
    """Write TOKEN to the HALT-AFTER sentinel for the named project.

    The sentinel is evaluated by the Python halt_after module each wake cycle.
    When the drain condition for TOKEN is satisfied, the module promotes the
    sentinel to a hard HALT.  The wake loop does NOT check HALT-AFTER directly.

    Atomically replaces any existing HALT-AFTER file (the token may need
    updating when re-arming with a different drain event), through the one
    sentinel writer, ``pgai_agent_kanban.halt_after.sentinel.write_halt_after``.

    When the write changes the file (it was absent or held other bytes) a
    provenance record (op ``halt_after``) is appended to
    ``<kanban_root>/logs/sentinel-writes.log`` -- see "Sentinel provenance"
    in the module docstring -- and any rc-gate latch (``HALT-AFTER.rc-gate``,
    a drain satisfied while an RC was open) is removed, since it was latched
    against the previous arm.  Re-arming the same token over a sentinel still
    in place rewrites the file but adds no record and keeps the latch; a latch
    found with no sentinel beside it is removed before the arm.  The file
    holds only TOKEN either way.

    Supported tokens (any case), exactly the set
    ``halt_after.token.canonical_token`` accepts -- the wake's reader
    accepts the same set:
        rc         — drain after current release candidate completes
        rc:vX.Y.Z  — drain at that release boundary
        pm         — drain after current PM task completes
        coder      — drain after current CODER task completes
        writer     — drain after current WRITER task completes
        tester     — drain after current TESTER task completes
        cm         — drain after current CM task completes

    Any other token is refused before anything is written: an existing
    sentinel keeps its bytes and none is created.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name as registered in projects.cfg.
        token:   Drain event token, written as given.  Defaults to ``"rc"``.

    Raises:
        Refused:  ``halt-after.token_invalid`` -- the token is not one the
                  reader accepts (ops exit code 2).
        OpsError: If the project root does not exist or the sentinel cannot
                  be written.
    """
    project_root = ctx.project_root(project)
    _require_dir(project_root, "halt_after")

    # Imported here: the halt_after package imports task_status, which
    # imports this module, so a module-level import would be circular.
    from pgai_agent_kanban.halt_after.rc_gate import clear_latch
    from pgai_agent_kanban.halt_after.sentinel import write_halt_after
    from pgai_agent_kanban.halt_after.token import SUPPORTED_TOKENS, canonical_token

    if canonical_token(token) is None:
        # BLOCK-WORTHY (docs/blocking-site-census.md): a token the wake's
        # reader does not accept is read as no sentinel at all, so the lane
        # would never drain while the operator believes it will. Refused
        # before the sentinel is touched.
        # CENSUS-ANCHOR: write-halt-after-token-invalid-01
        raise Refused(
            format_error_contract(
                "halt-after.token_invalid",
                f"halt-after.sh: unsupported drain token '{token}' (supported, any case: "
                f"{', '.join(sorted(SUPPORTED_TOKENS))}, or rc:vX.Y.Z); nothing was written.",
                "Re-run with a supported token, e.g. "
                + installed_script_command(ctx.kanban_root, "halt-after.sh", "--project", project, "--key", "rc"),
            )
        )

    halt_after_path = project_root / "HALT-AFTER"
    if not halt_after_path.exists():
        # A latch with no sentinel beside it was latched against an arm the
        # operator has since removed: it never carries over to this arm, even
        # when the token is the same.
        clear_latch(project_root)
    try:
        # The one HALT-AFTER writer, shared with the drain step: atomic, so
        # a reader never sees a partial token.
        changed = write_halt_after(project_root, token)
    except OSError as exc:
        raise OpsError(f"halt_after: failed to write HALT-AFTER sentinel at {halt_after_path}: {exc}") from exc
    if changed:
        record_sentinel_write(ctx.kanban_root, halt_after_path, "halt_after")
        # A drain latched against the previous token belongs to that arm,
        # not this one: clear it so it can never promote on the new token.
        clear_latch(project_root)


def halt_global(ctx: OpsContext) -> None:
    """Create the global HALT sentinel at KANBAN_ROOT/HALT.

    The global HALT blocks ALL projects at the next wake-loop iteration.
    Idempotent: if the sentinel already exists, returns without error.

    A HALT this call creates gets a provenance record (op ``halt_global``)
    in ``<kanban_root>/logs/sentinel-writes.log`` -- see "Sentinel
    provenance" in the module docstring.

    Args:
        ctx: OpsContext carrying the kanban root path.

    Raises:
        OpsError: If the kanban root does not exist or the sentinel cannot
                  be created.
    """
    kanban_root = ctx.kanban_root
    _require_dir(kanban_root, "halt_global")

    halt_path = kanban_root / "HALT"
    if halt_path.exists():
        return

    try:
        halt_path.touch()
    except OSError as exc:
        raise OpsError(f"halt_global: failed to create global HALT sentinel at {halt_path}: {exc}") from exc
    record_sentinel_write(kanban_root, halt_path, "halt_global")


def unhalt_global(ctx: OpsContext) -> None:
    """Remove the global HALT sentinel at KANBAN_ROOT/HALT.

    Idempotent: if the sentinel is already absent, returns without error.

    Args:
        ctx: OpsContext carrying the kanban root path.

    Raises:
        OpsError: If the kanban root does not exist or the sentinel cannot
                  be removed.
    """
    kanban_root = ctx.kanban_root
    _require_dir(kanban_root, "unhalt_global")

    halt_path = kanban_root / "HALT"
    if not halt_path.exists():
        return

    try:
        halt_path.unlink()
    except OSError as exc:
        raise OpsError(f"unhalt_global: failed to remove global HALT sentinel at {halt_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# defer / undefer -- the DEFER-LOW-BUGS campaign file
# ---------------------------------------------------------------------------

# Body of an armed campaign file; the target line is appended. The comment
# names the three operator-facing places the file is armed, cleared and read,
# as paths under the installed kanban root. They stay relative so every
# board's campaign file carries the same bytes.
_CAMPAIGN_FILE_HEADER = (
    "# DEFER-LOW-BUGS campaign file -- armed by scripts/defer.sh,\n"
    "# cleared by scripts/undefer.sh, read by\n"
    "# scripts/lib/defer_posture.sh (paths under the kanban root).\n"
)


@dataclasses.dataclass(frozen=True)
class CampaignChange:
    """What one defer or undefer call did to a project's campaign file.

    Attributes:
        verb:          ``"defer"`` or ``"undefer"``.
        project:       The resolved, registered project name.
        campaign_file: Path of the project's DEFER-LOW-BUGS file.
        until:         The normalised ``vX.Y.Z`` target (``defer`` only;
                       ``""`` for ``undefer``).
        changed:       False when the call found the posture already in
                       place (same target armed, or nothing to clear) and
                       wrote nothing.
    """

    verb: str
    project: str
    campaign_file: Path
    until: str
    changed: bool

    @property
    def narration(self) -> str:
        """The one line defer.sh / undefer.sh print on success (no newline)."""
        if self.verb == "defer":
            if self.changed:
                return (
                    f"defer: DEFER-LOW-BUGS armed for project {self.project} "
                    f"(until: {self.until}, path: {self.campaign_file})"
                )
            return (
                f"defer: DEFER-LOW-BUGS already armed for project {self.project} "
                f"with until={self.until} ({self.campaign_file} unchanged; no change made)"
            )
        if self.changed:
            return f"undefer: DEFER-LOW-BUGS cleared for project {self.project} " f"({self.campaign_file} removed)"
        return f"undefer: nothing to clear for project {self.project} " f"(no campaign file at {self.campaign_file})"


def written_until(until: str) -> tuple[str, str]:
    """Read a written ``until`` as ``defer.sh`` and ``halt-after.sh`` read it.

    Returns ``(value, version)``. *value* is *until* with the line breaks at
    its end dropped, as the shell drops them from the value a script reads
    (``""`` means it names no release). *version* is *value* as ``vX.Y.Z``:
    one leading ``v`` and then one leading ``V`` are dropped and a single
    ``v`` is put back, so ``1.2.3``, ``v1.2.3`` and ``V1.2.3`` all give
    ``v1.2.3``; it is ``""`` when *value* is empty or is not ``vX.Y.Z`` once
    normalised (ASCII digits, nothing before or after). The caller refuses a
    non-empty *value* with an empty *version*, naming *value*.
    """
    value = until.rstrip("\n")
    if not value:
        return "", ""
    bare = value[1:] if value.startswith("v") else value
    bare = bare[1:] if bare.startswith("V") else bare
    version = f"v{bare}"
    return value, version if _defer_posture.is_well_formed_until(version) else ""


def _normalise_defer_until(kanban_root: Path, project: str, until: str) -> str:
    """Return *until* as ``vX.Y.Z``, or refuse it before anything is resolved.

    *until* is read by :func:`written_until`, as ``defer.sh`` reads it.
    *project* is the name as typed; it fills the remedy, which names the
    installed ``defer.sh`` under *kanban_root*.

    Raises:
        Refused: *until* is empty or only line breaks
            (``defer.until_required``), or not ``vX.Y.Z`` once normalised
            (``defer.until_malformed``).
    """
    until, normalised = written_until(until)
    if not until:
        # BLOCK-WORTHY (docs/blocking-site-census.md): a campaign with no
        # target is the malformed-by-omission state the resolver refuses to
        # read; refused rather than defaulted.
        # CENSUS-ANCHOR: defer-arm-until-required-01
        raise Refused(
            format_error_contract(
                "defer.until_required",
                "defer.sh: --until is required -- a deferral campaign always names the release it runs until.",
                "Re-run with --until set to a well-formed version, e.g. "
                f"{installed_script_command(kanban_root, 'defer.sh', '--project', project, '--until', 'v1.2.3')}.",
            )
        )
    if not normalised:
        # BLOCK-WORTHY (docs/blocking-site-census.md): the invariant the
        # resolver's own read-side refusal enforces, checked at write time
        # so a malformed target never reaches disk.
        # CENSUS-ANCHOR: defer-arm-until-malformed-01
        raise Refused(
            format_error_contract(
                "defer.until_malformed",
                f"defer.sh: --until value '{until}' is not well-formed semver (expected vX.Y.Z).",
                "Re-run with a well-formed version, e.g. --until v1.2.3.",
            )
        )
    return normalised


def _require_project_dir(ctx: OpsContext, project: str, verb: str, remedy: str) -> Path:
    """Return *project*'s root, or refuse when it has no directory.

    The resolver passes a name through unchecked when the kanban root has
    no projects.cfg, so this is the check that catches a typo there.

    Raises:
        NotFound: ``<verb>.project_not_found``.
    """
    project_root = ctx.project_root(project)
    if not project_root.is_dir():
        # BLOCK-WORTHY (docs/blocking-site-census.md): a campaign file under a
        # directory that does not exist is a file nothing would ever read,
        # and there is nothing to clear in one.
        # CENSUS-ANCHOR: defer-project-not-found-01
        raise NotFound(
            format_error_contract(
                f"{verb}.project_not_found",
                f"{verb}.sh: project '{project}' has no directory at {project_root}.",
                remedy,
            )
        )
    return project_root


def defer(ctx: OpsContext, project: str, until: str) -> CampaignChange:
    """Arm the DEFER-LOW-BUGS deferral campaign for a project.

    Steps, in order, each refusing before anything is written:

    1. Normalise and validate *until* (``defer.until_required``,
       ``defer.until_malformed``).
    2. Resolve *project* through :func:`resolve_project_name`
       (``project_resolve.not_found`` / ``.ambiguous``); a registered name
       resolves to itself.
    3. Require the project directory (``defer.project_not_found``).

    Then, when the project's campaign file already carries the same
    ``until=`` target, nothing is written (its mtime and any operator
    comments are kept). Otherwise the file is replaced atomically -- same
    directory scratch file, then rename -- with the canonical header and
    ``until=vX.Y.Z``, so exactly one campaign file exists afterwards -- and a
    provenance record (op ``defer``) is appended to
    ``<kanban_root>/logs/sentinel-writes.log`` (see "Sentinel provenance" in
    the module docstring).  The no-op writes and records nothing.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name or unambiguous prefix.
        until:   Release the campaign runs until; a leading ``v`` is optional.

    Returns:
        The :class:`CampaignChange`; ``changed`` is False for the no-op.

    Raises:
        Refused:   A missing or malformed *until*.
        NotFound:  No registered project matches, or it has no directory.
        Ambiguous: The prefix matches several projects.
        IoError:   The campaign file could not be written.
    """
    until_normalised = _normalise_defer_until(ctx.kanban_root, project, until)
    project = resolve_project_name(ctx, project)
    project_root = _require_project_dir(
        ctx,
        project,
        "defer",
        "Check the project name against projects.cfg, or register the project first.",
    )

    campaign_file = _defer_posture.campaign_file_path(project_root)
    if campaign_file.is_file() and _defer_posture.read_campaign_until(campaign_file) == until_normalised:
        return CampaignChange("defer", project, campaign_file, until_normalised, changed=False)

    try:
        atomic_write(
            campaign_file,
            f"{_CAMPAIGN_FILE_HEADER}until={until_normalised}\n",
            prefix=f".{_defer_posture.CAMPAIGN_FILE_NAME}.",
        )
    except OSError as exc:
        raise IoError(f"defer: failed to write the campaign file {campaign_file}: {exc}") from exc
    record_sentinel_write(ctx.kanban_root, campaign_file, "defer")
    return CampaignChange("defer", project, campaign_file, until_normalised, changed=True)


def undefer(ctx: OpsContext, project: str) -> CampaignChange:
    """Clear the DEFER-LOW-BUGS deferral campaign for a project.

    Resolves *project* through :func:`resolve_project_name`, requires its
    directory (``undefer.project_not_found``), then removes the campaign
    file. A project with no campaign file is not an error: the call reports
    ``changed=False``. The posture then falls back to the project.cfg /
    kanban.cfg / default tiers; this function decides no posture itself.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name or unambiguous prefix.

    Returns:
        The :class:`CampaignChange`; ``changed`` is False when there was
        nothing to clear.

    Raises:
        NotFound:  No registered project matches, or it has no directory.
        Ambiguous: The prefix matches several projects.
        IoError:   The campaign file could not be removed.
    """
    project = resolve_project_name(ctx, project)
    project_root = _require_project_dir(ctx, project, "undefer", "Check the project name against projects.cfg.")

    campaign_file = _defer_posture.campaign_file_path(project_root)
    if not campaign_file.is_file():
        return CampaignChange("undefer", project, campaign_file, "", changed=False)
    try:
        campaign_file.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise IoError(f"undefer: failed to remove the campaign file {campaign_file}: {exc}") from exc
    return CampaignChange("undefer", project, campaign_file, "", changed=True)


# ---------------------------------------------------------------------------
# set_version_ceiling -- project.cfg [versioning] max_patch / max_minor / max_major
# ---------------------------------------------------------------------------

_CEILING_SECTION = CEILING_SECTION
_CEILING_ACTIONS = "(--show, --patch, --minor, --major, --no-patch, --no-minor, --no-major)"
_CEILING_KEYS = (("--patch", "max_patch"), ("--minor", "max_minor"), ("--major", "max_major"))


@dataclasses.dataclass(frozen=True)
class CeilingReport:
    """What one set_version_ceiling call did, and the lines it reports.

    Attributes:
        project:  The project whose project.cfg was read or edited.
        cfg_file: Path of that project.cfg.
        lines:    The lines set-version-ceiling.sh prints on success, in
                  order (empty when ceilings were changed without --show).
        changed:  True when project.cfg was rewritten.
    """

    project: str
    cfg_file: Path
    lines: tuple[str, ...]
    changed: bool

    @property
    def narration(self) -> str:
        """The report lines joined by newlines (no trailing newline)."""
        return "\n".join(self.lines)


def set_version_ceiling_exit_code(exc: OpsError) -> int:
    """Return the exit code set-version-ceiling.sh uses for *exc*.

    2 when the project has no project.cfg (``NotFound``), 1 for every other
    refusal -- the codes the script documents, shared by the ops CLI and
    POST /operations/set-version-ceiling.
    """
    return 2 if isinstance(exc, NotFound) else 1


def _ceiling_value(value: int | str | None) -> str | None:
    """Return the value asked for one ceiling as text, or None to leave it alone."""
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _ceiling_show_lines(cfg_file: Path) -> tuple[str, ...]:
    """Return the ``max_patch=`` / ``max_minor=`` / ``max_major=`` lines --show prints.

    Each line shows the ceiling in effect, by the rule every reader shares
    (lib.version_ceiling): the configured number, the default marked
    ``(default)`` when the key is absent, ``none`` for no ceiling, or the
    bad value marked invalid -- a value discovery treats as ceiling-blocked.
    """
    lines = []
    for _flag, key in _CEILING_KEYS:
        try:
            lines.append(f"{key}={read_ceiling(cfg_file, key).display}")
        except CeilingValueError as exc:
            lines.append(
                f"{key}={exc.raw} (invalid: not a non-negative whole number or {NO_CEILING}; "
                "the project is ceiling-blocked)"
            )
    return tuple(lines)


def set_version_ceiling(
    ctx: OpsContext,
    project: str,
    *,
    show: bool = False,
    patch: int | str | None = None,
    minor: int | str | None = None,
    major: int | str | None = None,
    no_patch: bool = False,
    no_minor: bool = False,
    no_major: bool = False,
    dry_run: bool = False,
) -> CeilingReport:
    """Show, set or lift the max_patch / max_minor / max_major ceilings in a project's project.cfg.

    Steps, in order, each refusing before anything is written:

    1. At least one of *show*, *patch*, *minor*, *major*, *no_patch*,
       *no_minor*, *no_major* is asked for (``Refused``, a plain ``ERROR:``
       line).
    2. Each ceiling being set is a non-negative integer
       (``set_version_ceiling.invalid_ceiling``, dual-channel).
    3. ``<project root>/project.cfg`` exists (``NotFound``).

    Then: *show* with no change asked for reports the values in effect;
    *dry_run* reports the planned changes; otherwise each change is applied
    to the ``[versioning]`` section -- an existing ``max_patch`` /
    ``max_minor`` / ``max_major`` line becomes ``max_minor=N`` in place, a
    missing one is added after the section's last key, and *no_patch* /
    *no_minor* / *no_major* write ``max_minor = none`` the same way (the
    explicit no-ceiling spelling: an absent key is not "no ceiling", it is
    the documented default) -- and
    *show* then reports the new values (``13 (default)`` for an absent key,
    ``none`` for no ceiling). Every other byte of the file is kept, and the
    file is replaced atomically with its permission mode unchanged.

    *no_patch* / *no_minor* / *no_major* win over *patch* / *minor* /
    *major*. A value is written as a plain decimal number, leading zeros
    dropped (``08`` is written ``8``), so every reader compares it as
    decimal.

    Args:
        ctx:      OpsContext carrying the kanban root path.
        project:  Registered project name (already resolved by the caller).
        show:     Report the ceilings (after any change).
        patch:    New max_patch; None or ``""`` leaves it alone.
        minor:    New max_minor; None or ``""`` leaves it alone.
        major:    New max_major; None or ``""`` leaves it alone.
        no_patch: Lift max_patch (write ``none``).
        no_minor: Lift max_minor (write ``none``).
        no_major: Lift max_major (write ``none``).
        dry_run:  Report the planned changes and write nothing.

    Returns:
        The :class:`CeilingReport`.

    Raises:
        Refused:  No action, or a ceiling that is not a non-negative integer.
        NotFound: The project has no project.cfg.
        IoError:  project.cfg could not be read or rewritten.
    """
    requested = [
        (flag, key, _ceiling_value(value), remove)
        for (flag, key), value, remove in zip(
            _CEILING_KEYS, (patch, minor, major), (no_patch, no_minor, no_major), strict=True
        )
    ]
    if not show and all(value is None and not remove for _f, _k, value, remove in requested):
        raise Refused(f"ERROR: at least one action is required {_CEILING_ACTIONS}")

    for flag, _key, change, remove in requested:
        if change and not remove and not re.fullmatch(r"[0-9]+", change):
            # BLOCK-WORTHY (docs/blocking-site-census.md): a ceiling that is
            # not a non-negative integer is a value discovery's version
            # gate cannot compare against, so it never reaches project.cfg.
            # CENSUS-ANCHOR: ceiling-invalid-value-01
            raise Refused(
                format_error_contract(
                    "set_version_ceiling.invalid_ceiling",
                    f"set-version-ceiling.sh: {flag} requires a non-negative integer; got: '{change}'.",
                    "Re-run with a non-negative integer, e.g. "
                    + installed_script_command(
                        ctx.kanban_root, "set-version-ceiling.sh", "--project", project, flag, "5"
                    ),
                )
            )

    cfg_file = ctx.project_root(project) / "project.cfg"
    if not cfg_file.is_file():
        raise NotFound(f"ERROR: project '{project}' not found — no project.cfg at: {cfg_file}")

    pending = [
        (flag, key, NO_CEILING if remove else str(int(change)))
        for flag, key, change, remove in requested
        if remove or change is not None
    ]
    if show and not pending:
        return CeilingReport(project, cfg_file, _ceiling_show_lines(cfg_file), changed=False)

    if dry_run:
        lines = [f"[DRY-RUN] Would apply to: {cfg_file}"]
        lines += [f"  set {key}={change}" for _f, key, change in pending]
        if show:
            lines.append("  [--show would print after changes are applied]")
        return CeilingReport(project, cfg_file, tuple(lines), changed=False)

    try:
        before = ini.read_text_as_written(cfg_file)
    except (OSError, UnicodeDecodeError) as exc:
        raise IoError(f"ERROR: cannot read {cfg_file}: {exc}") from exc
    after = before
    for _flag, key, change in pending:
        # A number keeps the compact ``key=N`` form this verb has always
        # written; the no-ceiling spelling is written ``key = none``, the
        # project.cfg template's own form.
        delimiter = " = " if change == NO_CEILING else "="
        after = ini.set_line_value(after, _CEILING_SECTION, key, change, delimiter=delimiter)
    changed = after != before
    if changed:
        try:
            atomic_write(cfg_file, after, prefix=".project.cfg.", preserve_mode=True)
        except OSError as exc:
            raise IoError(f"ERROR: failed to write {cfg_file}: {exc}") from exc

    lines = _ceiling_show_lines(cfg_file) if show else ()
    return CeilingReport(project, cfg_file, lines, changed=changed)


# ---------------------------------------------------------------------------
# set_integration_tests -- project.cfg [testing] integration_tests
# ---------------------------------------------------------------------------

_LEVEL_ACTIONS = "(--show, --level)"


@dataclasses.dataclass(frozen=True)
class IntegrationTestsReport:
    """What one set_integration_tests call did, and the lines it reports.

    Attributes:
        project:  The project whose project.cfg was read or edited.
        cfg_file: Path of that project.cfg.
        lines:    The lines set-integration-tests.sh prints on success, in
                  order (empty when the level was changed without --show).
        changed:  True when project.cfg was rewritten.
    """

    project: str
    cfg_file: Path
    lines: tuple[str, ...]
    changed: bool

    @property
    def narration(self) -> str:
        """The report lines joined by newlines (no trailing newline)."""
        return "\n".join(self.lines)


def set_integration_tests_exit_code(exc: OpsError) -> int:
    """Return the exit code set-integration-tests.sh uses for *exc*.

    The set-version-ceiling.sh codes for the same faults: 2 when the project
    has no project.cfg (``NotFound``), 1 for every other refusal -- shared by
    the ops CLI and POST /operations/set-integration-tests.
    """
    return set_version_ceiling_exit_code(exc)


def _integration_tests_show_lines(cfg_file: Path) -> tuple[str, ...]:
    """Return the one line --show prints: the level in effect, read as pp_integration_tests reads it.

    ``off``, ``standard`` or ``full`` for an accepted value, ``standard
    (default)`` for an absent or blank one, ``standard (invalid value
    '<v>')`` for any other value (lib.integration_level).
    """
    return (_integration_level.read_level(cfg_file).display,)


def set_integration_tests(
    ctx: OpsContext,
    project: str,
    *,
    show: bool = False,
    level: str | None = None,
    dry_run: bool = False,
) -> IntegrationTestsReport:
    """Show or set the integration test level in a project's project.cfg.

    The level is ``[testing] integration_tests``: ``off``, ``standard`` or
    ``full`` (lib.integration_level). Reporting only -- the gated runner
    reports the level it ran at; nothing reads it as a gate.

    Steps, in order, each refusing before anything is written:

    1. At least one of *show*, *level* is asked for (``Refused``, a plain
       ``ERROR:`` line).
    2. *level* is one of ``off``, ``standard``, ``full``, matched after
       trimming blanks, in any case
       (``set_integration_tests.invalid_level``, dual-channel).
    3. ``<project root>/project.cfg`` exists (``NotFound``).

    Then: *show* with no change asked for reports the level in effect;
    *dry_run* reports the planned change; otherwise the level is written in
    lower case -- an existing ``integration_tests`` line in ``[testing]``
    becomes ``integration_tests = <level>`` in place, a missing one is added
    after the section's last key, and a missing ``[testing]`` section is
    appended with the line -- and *show* then reports the new level. Every
    other byte of the file is kept, except that a file with no line break at
    its end gets one, and the file is replaced atomically with its permission
    mode unchanged.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Registered project name (already resolved by the caller).
        show:    Report the level in effect (after any change).
        level:   New level; None or ``""`` leaves it alone.
        dry_run: Report the planned change and write nothing.

    Returns:
        The :class:`IntegrationTestsReport`.

    Raises:
        Refused:  No action, or a level that is not off, standard or full.
        NotFound: The project has no project.cfg.
        IoError:  project.cfg could not be read or rewritten.
    """
    change = (level or "").strip().lower() or None
    if not show and change is None:
        raise Refused(f"ERROR: at least one action is required {_LEVEL_ACTIONS}")

    if change is not None and change not in _integration_level.LEVELS:
        # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design
        # -- the verb writes only a level the gated runner applies; any other
        # value would be read as standard, with a warning, on every run, so
        # it never reaches project.cfg.
        # CENSUS-ANCHOR: integration-level-invalid-value-01
        raise Refused(
            format_error_contract(
                "set_integration_tests.invalid_level",
                f"set-integration-tests.sh: --level must be one of {', '.join(_integration_level.LEVELS)}; "
                f"got: '{level}'.",
                "Re-run with one of those levels, e.g. "
                + installed_script_command(
                    ctx.kanban_root, "set-integration-tests.sh", "--project", project, "--level", "standard"
                ),
            )
        )

    cfg_file = ctx.project_root(project) / "project.cfg"
    if not cfg_file.is_file():
        raise NotFound(f"ERROR: project '{project}' not found — no project.cfg at: {cfg_file}")

    if change is None:
        return IntegrationTestsReport(project, cfg_file, _integration_tests_show_lines(cfg_file), changed=False)

    key = _integration_level.KEY
    if dry_run:
        lines = [f"[DRY-RUN] Would apply to: {cfg_file}", f"  set {key} = {change}"]
        if show:
            lines.append("  [--show would print after changes are applied]")
        return IntegrationTestsReport(project, cfg_file, tuple(lines), changed=False)

    try:
        before = ini.read_text_as_written(cfg_file)
    except (OSError, UnicodeDecodeError) as exc:
        raise IoError(f"ERROR: cannot read {cfg_file}: {exc}") from exc
    # ``key = value``, the project.cfg template's own form.
    after = ini.set_line_value(before, _integration_level.SECTION, key, change)
    changed = after != before
    if changed:
        try:
            atomic_write(cfg_file, after, prefix=".project.cfg.", preserve_mode=True)
        except OSError as exc:
            raise IoError(f"ERROR: failed to write {cfg_file}: {exc}") from exc

    lines = _integration_tests_show_lines(cfg_file) if show else ()
    return IntegrationTestsReport(project, cfg_file, lines, changed=changed)


# ---------------------------------------------------------------------------
# switch_provider -- kanban.cfg [providers] active
# ---------------------------------------------------------------------------

#: Recognized provider -> the CLI binary that must be on PATH to switch to it.
#: The providers are the ones the wake path accepts (lib/active_provider.py),
#: each with its own wake script, scripts/wake/<provider>.sh; each one's CLI
#: shares its name.
PROVIDER_CLIS = {name: name for name in VALID_PROVIDERS}

_PROVIDERS_SECTION = "providers"
_ACTIVE_KEY = "active"


@dataclasses.dataclass(frozen=True)
class ProviderSwitch:
    """What one switch_provider call did.

    Attributes:
        previous: The ``active`` value before the call (``""`` when empty).
        provider: The provider now active (lowercase).
        cli:      The provider's CLI binary, found on PATH.
        cfg_file: Path of the kanban.cfg that was edited.
        changed:  True when kanban.cfg was rewritten (False when the
                  provider was already active).
        scheduler_warning: The warning printed when the CLI is on this
                  process's PATH but not on the PATH the scheduled wakes
                  run with, naming the shell-env line that fixes it; ``""``
                  when it is on both, the scheduler's PATH could not be
                  read, or the call did not ask for the check.
    """

    previous: str
    provider: str
    cli: str
    cfg_file: Path
    changed: bool
    scheduler_warning: str = ""

    @property
    def narration(self) -> str:
        """The confirmation switch-provider.sh prints (no trailing newline)."""
        return (
            f"Active provider switched: {self.previous or '(none)'} → {self.provider}\n"
            f"  Updated: {self.cfg_file} [providers] active\n"
            f"  CLI confirmed in PATH: {self.cli}\n"
            + (f"  {self.scheduler_warning}\n" if self.scheduler_warning else "")
            + "\n"
            "The change takes effect on each agent's next wake: within 5 minutes on the default small tier."
        )


def _no_active_key(cfg_file: Path, provider: str) -> NotFound:
    return NotFound(
        "switch-provider.sh: error: [providers] section in kanban.cfg has no 'active' key\n"
        f"  Edit {cfg_file} manually and add: active = {provider}"
    )


def switch_provider(ctx: OpsContext, provider: str, *, check_scheduler: bool = False) -> ProviderSwitch:
    """Make *provider* the active LLM provider in kanban.cfg [providers].

    Steps, in order, each refusing before anything is written:

    1. *provider*, lowercased, is one of :data:`PROVIDER_CLIS`
       (``switch_provider.unknown_provider``, dual-channel).
    2. That provider's CLI binary is on PATH (``Refused``). With
       *check_scheduler* (switch-provider.sh), when it is on this PATH but
       not on the PATH the scheduled wakes run with
       (:func:`~pgai_agent_kanban.ops.scheduler_path.read_scheduler_path`,
       which starts a shell to read the crontab), the switch goes ahead and
       :attr:`ProviderSwitch.scheduler_warning` names the ``shell-env``
       line that fixes it. The REST route leaves it off and starts no
       process; ``GET /providers`` reports the same fact.
    3. ``<kanban root>/kanban.cfg`` exists (``NotFound``).
    4. Its ``[providers]`` section has an ``active`` key (``NotFound``).

    Then the first ``active = ...`` line of ``[providers]`` becomes
    ``active = <provider>``. Comment lines that mention ``active`` and
    every other key and section keep their bytes, and the file is replaced
    atomically with its permission mode unchanged.

    Args:
        ctx:      OpsContext carrying the kanban root path.
        provider: Provider name, any case.
        check_scheduler: Also check the CLI against the scheduled wakes' PATH.

    Returns:
        The :class:`ProviderSwitch`.

    Raises:
        Refused:  An unrecognized provider, or its CLI is not on PATH.
        NotFound: No kanban.cfg, or no ``[providers] active`` key.
        IoError:  kanban.cfg could not be read or rewritten.
    """
    name = provider.lower()
    cli = PROVIDER_CLIS.get(name)
    if cli is None:
        # BLOCK-WORTHY (docs/blocking-site-census.md): only a provider with
        # a wake script (scripts/wake/<provider>.sh) is recognized, so
        # writing any other name would leave every wake firing with nothing
        # to dispatch to.
        # CENSUS-ANCHOR: switch-provider-unknown-01
        raise Refused(
            format_error_contract(
                "switch_provider.unknown_provider",
                f"switch-provider.sh: unrecognized provider '{provider}'; "
                f"valid providers: {', '.join(PROVIDER_CLIS)}.",
                "Re-run with a valid provider, e.g. "
                + installed_script_command(ctx.kanban_root, "switch-provider.sh", "--provider", "claude"),
            )
        )

    cli_path = shutil.which(cli)
    if cli_path is None:
        raise Refused(
            f"switch-provider.sh: error: cannot switch to provider '{name}'\n"
            f"  CLI binary '{cli}' not found in PATH\n"
            f"  Install {cli} before switching to this provider."
        )

    cfg_file = ctx.kanban_root / "kanban.cfg"
    if not cfg_file.is_file():
        raise NotFound(
            f"switch-provider.sh: error: kanban.cfg not found at {cfg_file}\n"
            "  Run install.sh first to seed the configuration file."
        )

    previous = ini.read_line_value(cfg_file, _PROVIDERS_SECTION, _ACTIVE_KEY)
    if previous is None:
        raise _no_active_key(cfg_file, name)

    try:
        before = ini.read_text_as_written(cfg_file)
    except (OSError, UnicodeDecodeError) as exc:
        raise IoError(f"switch-provider.sh: error: cannot read '{cfg_file}': {exc}") from exc
    try:
        after = ini.set_line_value(before, _PROVIDERS_SECTION, _ACTIVE_KEY, name, add=False)
    except ini.NoOptionError as exc:
        raise _no_active_key(cfg_file, name) from exc
    changed = after != before
    if changed:
        try:
            atomic_write(cfg_file, after, prefix=".kanban.cfg.", preserve_mode=True)
        except OSError as exc:
            raise IoError(f"switch-provider.sh: error: failed to update '{cfg_file}': {exc}") from exc
    warning = _scheduler_warning(ctx.kanban_root, cli, cli_path) if check_scheduler else ""
    return ProviderSwitch(previous, name, cli, cfg_file, changed, warning)


def _scheduler_warning(kanban_root: Path, cli: str, cli_path: str) -> str:
    """The warning for a CLI the scheduled wakes cannot find, or ``""``."""
    scheduler = read_scheduler_path(kanban_root)
    if not scheduler.readable or scheduler.which(cli) is not None:
        return ""
    return (
        f"WARNING: {cli_path} is not on the scheduler's PATH (read from the {scheduler.source}); "
        f"scheduled wakes will not find {cli}. Add this line to {kanban_root / 'shell-env'}: "
        f"{shell_env_remedy(cli_path)}"
    )


# ---------------------------------------------------------------------------
# Intake routing
# ---------------------------------------------------------------------------

# The routing table (INTAKE_ROUTES) and the one filename check that routes
# on it (intake_destination) live in lib/filename_contract.py, so intake,
# the operator API's intake route and discovery share one contract.


# The bare name a not-bare intake refusal suggests, by the directory the
# staged name's routing prefix sends it to: the staged name's own leading
# identifier followed by "-example.md" when it carries one whole, else the
# fixed example name.  Every suggestion routes back to the same directory.
_BARE_EXAMPLE_NAMES: dict[str, tuple[re.Pattern[str], str]] = {
    "bugs": (re.compile(rf"BUG-{_LEDGER_NUMBER_FIELD}(?![0-9])"), "BUG-0001-example.md"),
    "priority": (re.compile(rf"PRIORITY-{_LEDGER_NUMBER_FIELD}(?![0-9])"), "PRIORITY-0001-example.md"),
    "requirements": (re.compile(r"v[0-9]+(?:\.[0-9]+)*"), "v1.0.0-example.md"),
}

# The suggestion for a not-bare name that carries no routing prefix at all.
_BARE_EXAMPLE_DEFAULT = "BUG-0001-example.md"


def _bare_intake_example(name: str) -> str:
    """Return a bare intake name that routes where *name*'s prefix routes.

    *name* is a staged basename ``intake_destination`` refused as not bare.
    Its routing prefix is read with the same ``INTAKE_ROUTES`` table intake
    routes on, so the suggestion keeps it.  For example, staged
    ``PRIORITY-0042-a%2Fb.md`` gives ``PRIORITY-0042-example.md``,
    ``v1.2.3..x.md`` gives ``v1.2.3-example.md``, and ``BUG-0001\\x.md``
    gives ``BUG-0001-example.md``.  A name with no routing prefix gets
    ``BUG-0001-example.md``.  Used only to make the refusal's remedy
    runnable; it never touches the filesystem.
    """
    for pattern, subdir in INTAKE_ROUTES:
        if pattern.match(name):
            id_re, fallback = _BARE_EXAMPLE_NAMES[subdir]
            m = id_re.match(name)
            return f"{m.group(0)}-example.md" if m else fallback
    return _BARE_EXAMPLE_DEFAULT


def route_intake_name(project: str, file_path: Path | str, kanban_root: Path | str) -> str:
    """Return the project sub-directory the basename of *file_path* routes to.

    The intake name check deposit_intake runs before it copies anything, and
    that the operator API's intake route runs before it writes its temp
    file, so an HTTP caller reads the very refusal intake.sh prints.  It
    reads the name only and never touches the filesystem.

    The check itself is ``lib.filename_contract.intake_destination`` -- the
    one intake filename check, shared with the API route's own pre-write
    guard.  A basename that is not a bare file name (it can still carry
    ``..``, a backslash, a URL-encoded separator or a NUL) is refused
    dual-channel, its remedy renaming the file to a bare name that keeps its
    routing prefix (``_bare_intake_example``) and re-running the intake.sh
    installed under *kanban_root*, so it runs as printed from any directory;
    one that matches no routing prefix is refused with the plain
    ``deposit_intake: cannot route ...`` line.

    Args:
        project:     Project name, used only to make the remedy runnable.
        file_path:   The staged file whose basename is routed.
        kanban_root: The resolved kanban root, used only to name the
                     installed intake.sh in the remedy.

    Returns:
        ``"bugs"``, ``"priority"`` or ``"requirements"``.

    Raises:
        Refused: The basename is not a bare file name, or matches no
                 routing prefix.
    """
    src = Path(file_path)
    try:
        return intake_destination(src.name)
    except IntakeFilenameRefused as exc:
        if exc.error == INTAKE_FILENAME_NOT_BARE:
            renamed = src.with_name(_bare_intake_example(src.name))
            remedy = (
                "Rename the staged file to a bare intake name, then re-run intake: "
                + shlex.join(["mv", str(src), str(renamed)])
                + " && "
                + installed_script_command(kanban_root, "intake.sh", "--project", project, str(renamed))
            )
            # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by
            # design -- the deposited name is joined under the project
            # directory, so a name that is a path could land outside it.
            # Refused before anything is copied.
            # CENSUS-ANCHOR: write-intake-filename-not-bare-01
            raise Refused(format_error_contract(exc.error, f"intake.sh: {exc.message}", remedy)) from exc
        raise Refused(f"deposit_intake: {exc.message}") from exc


# ---------------------------------------------------------------------------
# deposit_intake
# ---------------------------------------------------------------------------

# Machine key: a BUG-* intake name that fails the ledger filename contract.
INTAKE_BUG_NAME_MALFORMED = "intake.bug_filename_malformed"

# Machine key: a PRIORITY-* intake name that fails the ledger filename contract.
INTAKE_PRIORITY_NAME_MALFORMED = "intake.priority_filename_malformed"

# Machine key: a requirements intake name discovery's requirements scan skips
# for the project's version semantics.
INTAKE_REQUIREMENTS_NAME_MALFORMED = "intake.requirements_filename_malformed"

# Machine keys: a requirements file planned at a version another requirements
# file (live or archived) already holds, or at or below the last release.
INTAKE_REQUIREMENTS_VERSION_TAKEN = "intake.requirements_version_taken"
INTAKE_REQUIREMENTS_VERSION_RELEASED = "intake.requirements_version_released"

# Machine key: a BUG-* draft reporting the same defect as a live bug, or
# a copy of a closed bug's file.
INTAKE_BUG_SAME_DEFECT = "intake.same_defect"

# Identity deposit_intake records in bugs/.bug-claims.log for each number it
# claims (claim_next_bug_id's claimed_by).
_INTAKE_CLAIMANT = "intake"

# How many times a BUG-* deposit re-claims after its placement found the
# claimed name already taken by a writer that bypassed the claim.
_BUG_PLACEMENT_ATTEMPTS = 16

_INTAKE_TEMP_PREFIX = ".deposit_intake_tmp_"

# The bug identifier on a draft's title line and **Bug ID:** line:
# BUG-NNNN, optionally followed by a date and a kebab slug.  Read liberally
# (any letter case, any spacing, a number of any width, so e.g. BUG-10000 is
# read whole); rewritten to the deposited name's stem.
_BUG_ID_TOKEN = r"BUG-[0-9]+(?:-[A-Za-z0-9][A-Za-z0-9-]*)?"
_BUG_TITLE_LINE_RE = re.compile(rf"^([ \t]*#[ \t]+){_BUG_ID_TOKEN}", re.MULTILINE | re.IGNORECASE)
_BUG_ID_LINE_RE = re.compile(
    rf"^([ \t]*\*\*[ \t]*Bug[ \t]+ID[ \t]*:[ \t]*\*\*[ \t]*){_BUG_ID_TOKEN}",
    re.MULTILINE | re.IGNORECASE,
)


def _refuse_malformed_ledger_name(
    project: str, src: Path, intake_dir: Path, prefix: str, kanban_root: Path | str
) -> None:
    """Refuse a BUG-* or PRIORITY-* staged name that fails the ledger filename contract.

    The contract is ``ledger_filename_re(prefix)`` read case-sensitively
    (``<PREFIX>-NNNN[-YYYYMMDD]-<slug>.md``, lower-case kebab slug), so an
    uppercase slug is refused here even though discovery's case-insensitive
    read of files already filed accepts one; every name discovery's ledger
    check rejects is refused too.  The message carries the shared contract's
    own text (``build_remedy``, what discovery prints when it rejects a
    name); the remedy renames the staged file to a valid name
    (``suggest_valid_name``: the name's own number kept, or the next free one
    in *intake_dir*, and a lower-case kebab slug) and re-runs the intake.sh
    installed under *kanban_root* on it, so it runs as printed from any
    directory.  Nothing has been claimed or written when this raises.

    Args:
        project:     Project name, used to make the remedy runnable.
        src:         The staged file.
        intake_dir:  The project's ``bugs/`` or ``priority/`` directory.
        prefix:      ``"BUG"`` or ``"PRIORITY"``.
        kanban_root: The resolved kanban root.

    Raises:
        Refused: dual-channel, ``intake.bug_filename_malformed`` for a BUG-*
                 name, ``intake.priority_filename_malformed`` for a
                 PRIORITY-* name.
    """
    name = src.name
    if _ledger_filename_re(prefix, ignore_case=False).match(name):
        return
    reason = _ledger_build_remedy(name, prefix, intake_dir)
    renamed = src.with_name(_ledger_suggest_valid_name(name, prefix, intake_dir))
    remedy = (
        "Rename the staged file to the ledger filename contract, then re-run intake: "
        + shlex.join(["mv", str(src), str(renamed)])
        + " && "
        + installed_script_command(kanban_root, "intake.sh", "--project", project, str(renamed))
    )
    message = f"intake.sh: refusing {name}: {reason}"
    if prefix == "PRIORITY":
        # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design --
        # a PRIORITY-* name off the contract is one discovery would reject and
        # quarantine, so depositing it only defers the refusal. Refused
        # before any write.
        # CENSUS-ANCHOR: write-intake-priority-name-malformed-01
        raise Refused(format_error_contract(INTAKE_PRIORITY_NAME_MALFORMED, message, remedy))
    # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design --
    # a BUG-* name off the contract carries no number the claim can take and
    # is one discovery would reject. Refused before any claim or write.
    # CENSUS-ANCHOR: write-intake-bug-name-malformed-01
    raise Refused(format_error_contract(INTAKE_BUG_NAME_MALFORMED, message, remedy))


def _project_version_semantics(ctx: OpsContext, project: str) -> str:
    """*project*'s ``version_semantics``, resolved as discovery resolves it."""
    return project_version_semantics(ctx.kanban_root, project_cfg_file(ctx.project_root(project)))


def _refuse_malformed_requirements_name(
    project: str, src: Path, version_semantics: str, kanban_root: Path | str
) -> None:
    """Refuse a requirements file whose name discovery's requirements scan would skip.

    The rule is ``lib.filename_contract.filename_semantics_eligible``, the one
    check discovery's requirements scan (``discovery.eligibility``) runs, for
    the project's *version_semantics*: on a ``semver`` project the name must
    be ``vX.Y.Z-<slug>.md``; on a ``label`` (or ``none``) project every
    ``v<digit>...md`` name passes.  The remedy renames the staged file to the
    ``vX.Y.Z-<slug>.md`` name nearest it and re-runs the intake.sh installed
    under *kanban_root*.  Nothing has been written when this raises.

    Raises:
        Refused: dual-channel, ``intake.requirements_filename_malformed``.
    """
    eligible, _reason = filename_semantics_eligible(src.name, version_semantics)
    if eligible:
        return
    renamed = src.with_name(suggest_semver_requirements_name(src.name))
    remedy = (
        "Rename the staged file to a dotted-version requirements name, then re-run intake: "
        + shlex.join(["mv", str(src), str(renamed)])
        + " && "
        + installed_script_command(kanban_root, "intake.sh", "--project", project, str(renamed))
    )
    # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design --
    # discovery's requirements scan skips this name on every pass, so the
    # file would never be planned. Refused before any write.
    # CENSUS-ANCHOR: write-intake-requirements-name-malformed-01
    raise Refused(
        format_error_contract(
            INTAKE_REQUIREMENTS_NAME_MALFORMED,
            f"intake.sh: refusing {src.name}: project {project} uses {version_semantics} version semantics, "
            "so a requirements file is named vX.Y.Z-<slug>.md (a dotted version, a hyphen, then a slug); "
            "discovery would skip this name on every pass. Nothing was written.",
            remedy,
        )
    )


def _refuse_same_defect(src: Path, bugs_dir: Path) -> None:
    """Refuse a BUG-* draft that reports the same defect as a live bug, or
    that is a copy of a closed bug's file.

    The live rule is ``lib.bug_filing.find_same_defect``, the one
    same-defect predicate: the draft's body cites a bug at open, running or
    needs-operator as the defect it reports, or its slug differs from such a
    bug's slug only by re-file markers (a re-file word, an ordinal or a
    trailing counter at its start or end).  Failing that,
    ``lib.bug_filing.find_closed_redraft``: the draft has a closed bug's
    slug and that bug's body, apart from its ID lines and the sections the
    pipeline writes -- a stale draft of a report already filed.  The message
    names the bug's ID, file and status and why the draft matched; the
    remedy prints that bug.  Nothing has been claimed or written when this
    raises.

    Raises:
        SameDefectRefused: dual-channel, ``intake.same_defect``.
        IoError:           The draft cannot be read.
    """
    # Imported here, not at module level: lib.bug_filing imports
    # task_status, which imports this package while it initialises.
    from pgai_agent_kanban.lib.bug_filing import find_closed_redraft, find_same_defect

    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise IoError(f"deposit_intake: cannot read {src}: {exc}") from exc
    match = find_same_defect(str(bugs_dir), src.name, text) or find_closed_redraft(str(bugs_dir), src.name, text)
    if match is None:
        return
    bug = match.bug
    if match.rule == "redraft":
        message = (
            f"intake.sh: refusing {src.name}: it is a copy of {bug.bug_id} "
            f"({bug.name}, status {bug.status}): {match.why}. Nothing was written. "
            "The draft is a stale copy of a report already filed and closed; if the defect "
            "has come back, write what happens now into the draft (a changed Symptom is "
            "deposited as a new bug) and re-run intake."
        )
        remedy = f"Read {bug.bug_id}, the closed record this draft repeats: " + shlex.join(["cat", bug.path])
    else:
        message = (
            f"intake.sh: refusing {src.name}: it reports the same defect as {bug.bug_id} "
            f"({bug.name}, status {bug.status}): {match.why}. Nothing was written. "
            f"Cite {bug.bug_id} instead of filing the defect again; if the draft reports a "
            f"different defect, reword it so it does not cite {bug.bug_id} as its defect, "
            "or rename it so its slug names that defect, and re-run intake."
        )
        remedy = f"Read {bug.bug_id}, the live record of this defect, and add new evidence there: " + shlex.join(
            ["cat", bug.path]
        )
    # AGENT-RESOLVABLE (docs/blocking-site-census.md): the defect already has
    # a live record, so the filer cites it -- or rewords a draft that reports
    # a different defect -- in the same session; nothing is claimed or
    # written and nothing needs a human.
    # CENSUS-ANCHOR: write-intake-bug-same-defect-01
    raise SameDefectRefused(INTAKE_BUG_SAME_DEFECT, message, remedy, bug.bug_id)


def _refuse_target_version_mismatch(project: str, src: Path, kanban_root: Path | str, version_semantics: str) -> None:
    """Refuse a requirements file whose ``## Target Version`` names another version than its file name.

    The rule is ``lib.filename_contract.requirements_target``, the one
    discovery applies: a ``vX.Y.Z-<slug>.md`` name carries the target
    version, so a dotted ``## Target Version`` other than that version asks
    for two.  An absent, empty, placeholder, ``auto`` or ``next-patch``
    section, or the same version, is accepted.  The message names both
    versions; the remedy renames the staged file to the version its section
    names and re-runs the intake.sh installed under *kanban_root*.  A
    section written as a version without exactly three numbers (``v0.4``)
    is refused too on a ``semver`` project -- on any other *version_semantics*
    it is a label and accepted -- and its remedy sets the section to the
    name's version (``auto`` when the name carries none) instead of a
    rename.  Nothing has been written when this raises.

    Raises:
        Refused: dual-channel, ``requirements.target_version_mismatch``.
        IoError: The staged file cannot be read.
    """
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise IoError(f"deposit_intake: cannot read {src}: {exc}") from exc
    target = requirements_target(src.name, _task_status.section_value(text, "Target Version", closed_fences=True))
    if target.kind != TARGET_MISMATCH:
        return
    if not is_three_part_version(target.version):
        if version_semantics.strip().lower() != "semver":
            return
        fix = target_fix(target.name_version)
        remedy = (
            f"Set the staged file's ## Target Version to {fix}, then re-run intake: "
            + target_section_sed(str(src), target.version, fix)
            + " && "
            + installed_script_command(kanban_root, "intake.sh", "--project", project, str(src))
        )
    else:
        renamed = src.with_name(renamed_for_target(src.name, target))
        remedy = (
            "Rename the staged file to the version its ## Target Version names, then re-run intake: "
            + shlex.join(["mv", str(src), str(renamed)])
            + " && "
            + installed_script_command(kanban_root, "intake.sh", "--project", project, str(renamed))
        )
    # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design --
    # the file asks for two versions, and planning either one releases the
    # work under a version the operator did not name. Refused before any write.
    # CENSUS-ANCHOR: write-intake-target-version-mismatch-01
    raise Refused(
        format_error_contract(
            TARGET_VERSION_MISMATCH,
            f"intake.sh: refusing {src.name}: {target_mismatch_message(src.name, target)}. Nothing was written.",
            remedy,
        )
    )


#: Machine key of the refusal for a PRIORITY-* or requirements name an archived item holds.
INTAKE_ARCHIVED_NAME_TAKEN = "intake.archived_name_taken"


def _free_intake_name(name: str, category: str, dirs: list[Path]) -> str:
    """Return a name for *name* that no entry of *dirs* holds.

    A ``PRIORITY-NNNN<rest>`` name keeps its ``<rest>`` (optional date and
    slug) and takes the lowest number from the next free one up whose name
    is free; any other name (a requirements file, or a priority name with no
    ledger number field) keeps its stem and takes the first free ``-2``,
    ``-3``, ... suffix before ``.md``.
    """

    def taken(candidate: str) -> bool:
        return any((d / candidate).exists() for d in dirs)

    m = _ledger_taken_re("PRIORITY").match(name) if category == "priority" else None
    if m:
        rest = name[m.end(1) :]
        number = max(_ledger_next_free_number(d, "PRIORITY") for d in dirs)
        while taken(f"PRIORITY-{number:04d}{rest}"):
            number += 1
        return f"PRIORITY-{number:04d}{rest}"
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    counter = 2
    while taken(f"{stem}-{counter}{dot}{suffix}"):
        counter += 1
    return f"{stem}-{counter}{dot}{suffix}"


def _refuse_archived_name(
    project: str,
    src: Path,
    dest_dir: Path,
    category: str,
    kanban_root: Path | str,
    rename_steps: tuple[Path, tuple[str, ...]] | None = None,
) -> None:
    """Refuse a PRIORITY-* or requirements file whose name an archived item already holds.

    The archive mirrors the live project (``archive/<project>/<category>/``),
    so a live file carrying an archived item's name can never be archived:
    the archive move refuses to replace the archived copy, and every later
    archive run stops at it.  The message names the archived path and carries
    the no-clobber marker, so the CLI exits 3 and the operator API answers
    409, as for a live target that exists.  The remedy renames the staged file
    to a name neither the live directory nor the archive holds
    (:func:`_free_intake_name`) and re-runs the intake.sh installed under
    *kanban_root*; *rename_steps*, when given, is the renamed file and the
    commands that make it instead (a requirements file on a semver project
    moves to a free version, since the archived item holds its version).  A
    *dest_dir* not shaped ``<kanban_root>/projects/<project>/<category>``
    has no archive and is never refused here.  Nothing has been written when
    this raises.

    Raises:
        OpsError: dual-channel, ``intake.archived_name_taken``.
    """
    # Imported here, not at module level: the archive package imports this
    # module (queue-line moves), so a module-level import is circular.
    from pgai_agent_kanban.archive.layout import archive_layout_for_category_dir

    layout = archive_layout_for_category_dir(dest_dir, category)
    if layout is None:
        return
    archive_dir = layout.category_dir(category)
    archived = archive_dir / src.name
    if not archived.exists():
        return
    if rename_steps is not None:
        renamed, steps = rename_steps
    else:
        renamed = src.with_name(_free_intake_name(src.name, category, [dest_dir, archive_dir]))
        steps = (shlex.join(["mv", str(src), str(renamed)]),)
    remedy = (
        "Rename the staged file to a name the project and its archive do not hold, then re-run intake: "
        + " && ".join(steps)
        + " && "
        + installed_script_command(kanban_root, "intake.sh", "--project", project, str(renamed))
    )
    # BLOCK-WORTHY (docs/blocking-site-census.md): placing the file would put
    # a live item under an archived item's name; the archive move never
    # replaces an archived copy, so every later archive run would stop at it
    # and archive nothing after it. Refused before any write.
    # CENSUS-ANCHOR: write-intake-archived-name-taken-01
    raise OpsError(
        format_error_contract(
            INTAKE_ARCHIVED_NAME_TAKEN,
            f"deposit_intake: target {NO_CLOBBER_MARKER}: {archived} -- an archived item holds the name "
            f"{src.name}, so a live copy could never be archived. Nothing was written.",
            remedy,
        )
    )


# A requirements file name's version slot, as discovery_compute_next_patch
# counts one taken: vX.Y.Z-<anything>.md or the bare vX.Y.Z.md.
_REQUIREMENTS_SLOT_RE = re.compile(r"^v([0-9]+)\.([0-9]+)\.([0-9]+)(?:-.*)?\.md$", re.IGNORECASE)


def _requirements_version_holders(dirs: list[Path], own_name: str) -> dict[tuple[int, int, int], Path]:
    """Map each version a requirements file in *dirs* holds to the first file holding it.

    Every ``*.md`` file directly in each directory counts, whatever its
    ``## Status``; a file named *own_name* is left out (the no-clobber and
    archived-name checks own that case).  Directories are read in the order
    given and names in sorted order, so the live directory's holder is named
    before the archive's.  A missing or unreadable directory holds nothing.
    """
    holders: dict[tuple[int, int, int], Path] = {}
    for directory in dirs:
        try:
            names = sorted(entry.name for entry in directory.iterdir() if entry.is_file())
        except OSError:
            continue
        for name in names:
            m = _REQUIREMENTS_SLOT_RE.match(name)
            if m is None or name == own_name:
                continue
            holders.setdefault((int(m.group(1)), int(m.group(2)), int(m.group(3))), directory / name)
    return holders


def _target_version_sed(path: Path, old: str, new: str) -> str:
    """A ``sed -i`` command that rewrites *path*'s ``## Target Version`` value *old* to *new*.

    Only a line inside the section (after its heading, before the next
    ``##`` heading) that is the version alone -- ``v`` optional, any case,
    surrounding blanks allowed -- is rewritten, so a remedy that renames a
    file to a new version keeps the section and the name naming one version.
    """
    digits = old.lstrip("vV").replace(".", "\\.")
    script = (
        "/^##[[:space:]]+Target[[:space:]]+Version/,/^##[[:space:]]/"
        f" s/^([[:space:]]*)[vV]?{digits}[[:space:]]*$/\\1{new}/"
    )
    return shlex.join(["sed", "-i", "-E", script, str(path)])


@dataclasses.dataclass(frozen=True)
class _RequirementsSlot:
    """Where a staged requirements file's planned version stands, and where it could go instead.

    Attributes:
        version:       The planned ``vX.Y.Z``.
        holder:        Another requirements file (live or archived) whose name
                       carries that version, or ``None``.
        last_released: The project's last released version, as resolved.
        released:      ``True`` when the version is at or below it.
        active_rc:     The project's Active RC ``vX.Y.Z``, or ``""`` when no
                       RC is open (``none``, absent, not a version, or a
                       ``release-state.md`` that cannot be read).
        below_rc:      ``True`` when an RC is open and the version is at or
                       below it: once that release ships, discovery never
                       plans the file.
        free:          The next free patch version above the planned
                       version, the last release and the Active RC.
        renamed:       The staged file renamed to ``free``.
        steps:         The shell commands that make *renamed* from the staged
                       file: ``mv``, plus a ``sed -i`` rewriting a dotted
                       ``## Target Version``.
    """

    version: str
    holder: Path | None
    last_released: str
    released: bool
    active_rc: str
    below_rc: bool
    free: str
    renamed: Path
    steps: tuple[str, ...]


def _requirements_slot(ctx: OpsContext, project: str, src: Path, dest_dir: Path) -> _RequirementsSlot | None:
    """The :class:`_RequirementsSlot` of staged requirements file *src*, or ``None`` when it plans no version.

    The planned version is ``lib.filename_contract.requirements_target`` of
    the name and ``## Target Version``; an ``auto`` / ``next-patch`` file
    (discovery assigns its slot) plans none.  Holders are the files in
    *dest_dir* and the project's archive requirements folder
    (:func:`_requirements_version_holders`); the last release is
    ``lib.released_version.last_released_version``, the resolver discovery
    reads (nothing released reads as ``v0.0.0``); the Active RC is the
    ``## Active RC`` of the project's ``release-state.md``, read with
    undecodable bytes replaced, and counts only when it is a version.  The
    free version follows the slot rule ``discovery_compute_next_patch``
    uses: one patch above the highest of the planned version, the last
    release and the Active RC, past every held slot.  Versions are compared
    with ``lib.semver``.

    Raises:
        IoError: The staged file cannot be read.
    """
    # Imported here, not at module level: the archive package imports this
    # module (queue-line moves), so a module-level import is circular; the
    # released-version resolver is only needed for a requirements deposit.
    from pgai_agent_kanban.archive.layout import archive_layout_for_category_dir
    from pgai_agent_kanban.cm.read_state_field import read_state_field
    from pgai_agent_kanban.lib.released_version import last_released_version

    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise IoError(f"deposit_intake: cannot read {src}: {exc}") from exc
    section = _task_status.section_value(text, "Target Version", closed_fences=True)
    target = requirements_target(src.name, section)
    if target.kind == TARGET_NEXT_PATCH or not target.version:
        return None
    dirs = [dest_dir]
    layout = archive_layout_for_category_dir(dest_dir, "requirements")
    if layout is not None:
        dirs.append(layout.category_dir("requirements"))
    holders = _requirements_version_holders(dirs, src.name)
    wanted = _semver.parse(target.version)
    last_released = last_released_version(ctx.kanban_root, project)
    released = _semver.parse_version(last_released) or (0, 0, 0)
    try:
        rc_value = read_state_field(str(ctx.project_root(project) / "release-state.md"), "Active RC", errors="replace")
    except OSError:
        rc_value = "none"
    active_rc = _semver.parse_version(rc_value)
    floor = active_rc if active_rc is not None and _semver.gt(active_rc, released) else released
    major, minor, patch = wanted if _semver.gt(wanted, floor) else floor
    patch += 1
    while (major, minor, patch) in holders:
        patch += 1
    free = f"v{major}.{minor}.{patch}"
    rest = src.name.split("-", 1)[1] if name_version(src.name) else src.name
    renamed = src.with_name(f"{free}-{rest}")
    steps = [shlex.join(["mv", str(src), str(renamed)])]
    tokens = section.split()
    if tokens and _semver.parse_version(tokens[0]) is not None:
        steps.append(_target_version_sed(renamed, target.version, free))
    return _RequirementsSlot(
        version=target.version,
        holder=holders.get(wanted),
        last_released=last_released,
        released=not _semver.gt(wanted, released),
        active_rc="v" + ".".join(map(str, active_rc)) if active_rc is not None else "",
        below_rc=active_rc is not None and not _semver.gt(wanted, active_rc),
        free=free,
        renamed=renamed,
        steps=tuple(steps),
    )


def _refuse_requirements_version_taken(
    ctx: OpsContext, project: str, src: Path, slot: _RequirementsSlot | None
) -> None:
    """Refuse a requirements file planned at a version that is taken, already released or being built.

    *slot* is :func:`_requirements_slot`'s answer for *src* (kinds explicit
    and from-name; an ``auto`` / ``next-patch`` file has none and is not
    checked).  It is refused when it is at or below the project's last
    released version, when another file in the project's
    ``requirements/`` or its archive requirements folder carries the same
    version in its name, whatever that file's status, or when an RC is open
    and the version is at or below the Active RC.

    The message names the last release, the holder or the Active RC, in
    that order; the remedy renames the staged file to the next free patch
    version above all of them, rewrites a
    ``## Target Version`` that names the old version, and re-runs the
    intake.sh installed under the kanban root.  Nothing has been written
    when this raises.

    Raises:
        Refused: dual-channel, ``intake.requirements_version_released`` or
                 ``intake.requirements_version_taken``.
    """
    if slot is None or (slot.holder is None and not slot.released and not slot.below_rc):
        return
    remedy = (
        f"Rename the staged file to the next free version {slot.free}, then re-run intake: "
        + " && ".join(slot.steps)
        + " && "
        + installed_script_command(ctx.kanban_root, "intake.sh", "--project", project, str(slot.renamed))
    )
    if slot.released:
        error = INTAKE_REQUIREMENTS_VERSION_RELEASED
        why = (
            f"its version {slot.version} is at or below the last release {slot.last_released}, "
            "so discovery would never plan it"
        )
    elif slot.holder is not None:
        error = INTAKE_REQUIREMENTS_VERSION_TAKEN
        why = (
            f"its version {slot.version} is already held by {slot.holder.name} ({slot.holder}), "
            "and two requirements files at one version means only one of them is ever planned"
        )
    else:
        error = INTAKE_REQUIREMENTS_VERSION_RELEASED
        why = (
            f"its version {slot.version} is at or below the Active RC {slot.active_rc}, "
            "so discovery would never plan it once that release ships"
        )
    # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design --
    # a second file at a taken version, or one at or below the last release
    # or the Active RC, is never planned and can be promoted at release close in place of the
    # file the release was planned from. Refused before any write.
    # CENSUS-ANCHOR: write-intake-requirements-version-taken-01
    raise Refused(
        format_error_contract(error, f"intake.sh: refusing {src.name}: {why}. Nothing was written.", remedy)
    )


def _renumber_bug_text(data: bytes, stem: str) -> bytes:
    """Return *data* with its bug title line and **Bug ID:** line naming *stem*.

    Rewrites the identifier on the first ``# BUG-NNNN...`` heading line and
    on the first ``**Bug ID:** BUG-NNNN...`` line to *stem* (the deposited
    file name without ``.md``).  Every other byte is unchanged; bytes that
    are not valid UTF-8 pass through as they were.
    """
    text = data.decode("utf-8", "surrogateescape")
    text = _BUG_TITLE_LINE_RE.sub(lambda m: m.group(1) + stem, text, count=1)
    text = _BUG_ID_LINE_RE.sub(lambda m: m.group(1) + stem, text, count=1)
    return text.encode("utf-8", "surrogateescape")


def _unlink_quietly(path: Path | None) -> None:
    """Remove *path* when it exists; a failure to remove is ignored."""
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _deposit_bug(src: Path, bugs_dir: Path) -> Path:
    """Deposit a contract-valid BUG-* draft under a number claimed atomically.

    Claims the draft's own number with ``claim_next_bug_id`` (the one
    O_EXCL claim, loaded from this tree's pm-agent/lib/bug_scanner.py by
    ``lib.bug_filing``): when it is free the draft is placed byte-identical
    under its own name; when it is taken -- by a live bug, by a bug in the
    project's archive, or by another claim -- the claim hands out the next
    free number, the file is named for it and its title and **Bug ID:**
    lines are rewritten to match.  The claim lock is held until the file is in place
    and released on every path, so a concurrent depositor never takes the
    same number.  Placement is a hard link, so a name that a writer
    bypassing the claim created meanwhile is never replaced: the deposit
    claims again instead.

    Returns:
        The deposited path.

    Raises:
        OpsError: The claim helper cannot be loaded.
        IoError:  A filesystem error, or no number could be claimed.
    """
    name = src.name
    original_stem = name[: -len(".md")]
    # The name passed the ledger filename contract, so it starts with a
    # number field: four digits, or five or six from BUG-NNNN 10000 up.
    number_match = _ledger_taken_re("BUG").match(name)
    if number_match is None:
        raise OpsError(f"deposit_intake: {name} carries no BUG number")
    number = int(number_match.group(1))
    slug = name[number_match.end(1) + 1 : -len(".md")]
    # Imported here, not at module level: lib.bug_filing imports
    # task_status, which imports this package while it initialises.
    from pgai_agent_kanban.lib.bug_filing import import_bug_scanner

    try:
        claim_next_bug_id, release_bug_id_claim = import_bug_scanner()
    except ImportError as exc:
        raise OpsError(f"deposit_intake: cannot load the BUG number claim: {exc}") from exc

    preferred: int | None = number or None
    tmp_path: Path | None = None
    original: bytes = b""
    try:
        for _attempt in range(_BUG_PLACEMENT_ATTEMPTS):
            try:
                _bug_id, bug_path, lock_path = claim_next_bug_id(
                    str(bugs_dir), slug, claimed_by=_INTAKE_CLAIMANT, preferred_num=preferred
                )
            except (RuntimeError, OSError) as exc:
                raise IoError(f"deposit_intake: cannot claim a BUG number in {bugs_dir}: {exc}") from exc
            try:
                if tmp_path is None:
                    fd, tmp_str = tempfile.mkstemp(prefix=_INTAKE_TEMP_PREFIX, dir=bugs_dir)
                    tmp_path = Path(tmp_str)
                    os.close(fd)
                    try:
                        shutil.copy2(src, tmp_path)
                        tmp_path.chmod(0o644)
                        original = tmp_path.read_bytes()
                    except OSError as exc:
                        raise IoError(f"deposit_intake: failed to copy {src} to {bugs_dir}: {exc}") from exc
                deposited_stem = bug_path.name[: -len(".md")]
                if deposited_stem != original_stem:
                    try:
                        tmp_path.write_bytes(_renumber_bug_text(original, deposited_stem))
                    except OSError as exc:
                        raise IoError(f"deposit_intake: failed to renumber {tmp_path}: {exc}") from exc
                try:
                    os.link(tmp_path, bug_path)
                except FileExistsError:
                    # Written meanwhile by something that did not claim the
                    # number: leave it intact and claim the next free one.
                    preferred = None
                    continue
                except OSError as exc:
                    raise IoError(f"deposit_intake: failed to link temp file to target {bug_path}: {exc}") from exc
                return bug_path
            finally:
                release_bug_id_claim(lock_path)
        raise IoError(
            f"deposit_intake: every BUG number claimed for {name} was taken at placement "
            f"after {_BUG_PLACEMENT_ATTEMPTS} attempts; inspect {bugs_dir} for a writer "
            "that files bugs without claiming a number"
        )
    finally:
        _unlink_quietly(tmp_path)


def deposit_intake(ctx: OpsContext, project: str, file_path: Path | str) -> Path:
    """Copy a staged intake file into the correct project intake directory.

    Routes purely by the basename of ``file_path`` (case-sensitive prefix
    match), refusing every name discovery's filename checks would reject.
    It does not validate file contents or check headings; content
    validation is the discovery pipeline's responsibility.  A BUG-* draft's
    body is read only for the same-defect check below, and a requirements
    file's only for its ``## Target Version``.  A BUG-* draft
    is the one deposit that may be renamed: its number is claimed so no two
    bugs ever share one.

    Routing rules (case-sensitive, matched against the basename by
    ``lib.filename_contract.intake_destination``, the check the operator
    API's intake route shares):
        ``BUG-*``       → ``<project_root>/bugs/``
        ``PRIORITY-*``  → ``<project_root>/priority/``
        ``v[0-9]*.md``  → ``<project_root>/requirements/``
        anything else   → Refused (``Refused`` exception raised)
    A basename that is not a bare file name (``..``, a backslash, a
    URL-encoded separator or a NUL) is refused first, dual-channel
    (``intake.filename_not_bare``), whatever its prefix.

    BUG-* drafts:
        - The name must pass the ledger filename contract
          (``BUG-NNNN[-YYYYMMDD]-<slug>.md``, lower-case kebab slug);
          otherwise it is refused dual-channel
          (``intake.bug_filename_malformed``) with the contract's own
          malformed-name text, before any claim or write.
        - A draft that reports the same defect as a live bug (status open,
          running or needs-operator) is refused dual-channel
          (``intake.same_defect``, ``SameDefectRefused``, exit 5), naming
          that bug's ID, before any claim or write.  The rule is
          ``lib.bug_filing.find_same_defect``: the body cites the bug as
          the defect it reports, or the slug differs from its slug only by
          re-file markers (a re-file word, an ordinal or a trailing
          counter at its start or end).  An ID mentioned in passing is not
          a citation.
        - A draft that is a copy of a closed bug's file -- the same slug,
          and the same body apart from the ID lines and the sections the
          pipeline writes (``lib.bug_filing.find_closed_redraft``) -- is
          refused the same way, naming the closed bug.  The same slug with
          a changed body is a new report and is deposited.
        - The number is claimed atomically (``claim_next_bug_id`` with the
          draft's own number preferred).  Free: the draft is deposited
          byte-identical under its own name.  Taken (a live bug or one in
          the project's archive holds it): it is deposited as the
          next free number, ``BUG-MMMM-<slug>.md``, with its ``# BUG-...``
          title line and ``**Bug ID:**`` line rewritten to name it; every
          other byte is unchanged.  The returned path names the file.
        - The claim's lock (``.claim-NNNN.lock``) is removed on every path
          and the claim is recorded in ``bugs/.bug-claims.log``.

    PRIORITY-* files:
        - The name must pass the ledger filename contract
          (``PRIORITY-NNNN[-YYYYMMDD]-<slug>.md``, lower-case kebab slug),
          the check discovery applies; otherwise it is refused dual-channel
          (``intake.priority_filename_malformed``) before anything is
          written.

    Requirements files:
        - The name must pass ``lib.filename_contract.filename_semantics_eligible``
          for the project's ``version_semantics`` (its workflow type's,
          ``semver`` when unreadable) -- the one rule discovery's
          requirements scan applies: ``vX.Y.Z-<slug>.md`` on a ``semver``
          project, any ``v<digit>...md`` name on a ``label`` one.
          Otherwise it is refused dual-channel
          (``intake.requirements_filename_malformed``) before anything is
          written.
        - A ``vX.Y.Z-<slug>.md`` name carries the target version.  A
          ``## Target Version`` naming a different dotted version is
          refused dual-channel (``requirements.target_version_mismatch``),
          naming both versions, before anything is written
          (``lib.filename_contract.requirements_target``, the rule
          discovery applies).  On a ``semver`` project a section written as
          a version without exactly three numbers (``v0.4``) is refused the
          same way, naming the value.  An absent, empty or placeholder
          section, ``auto`` or ``next-patch`` is deposited as written.
        - On a ``semver`` project, a planned version (explicit or from the
          name; ``auto`` / ``next-patch`` is not checked) at or below the
          last release, or at or below the Active RC while an RC is open,
          is refused (``intake.requirements_version_released``), and one
          another file in ``requirements/`` or the archive requirements
          folder already carries in its name, whatever its status, is
          refused (``intake.requirements_version_taken``), all dual-channel
          and before anything is written; the remedy renames the file to
          the next free patch version above the last release, the Active
          RC and every held slot.  Files
          already in ``requirements/`` are never re-checked.

    PRIORITY-* and requirements deposits are no-clobber: a target that
    exists at the pre-check, or appears before placement, is left intact
    and the deposit raises the no-clobber ``OpsError``.  A name an archived
    item holds (``archive/<project>/<category>/<name>``) is refused the same
    way, dual-channel (``intake.archived_name_taken``), naming the archived
    path: a live copy under that name could never be archived.

    Copy semantics:
        - Source is never moved or deleted.  Copy semantics only.
        - Atomic: write to a temp file in the destination directory (same
          filesystem, so the placement is a single directory-entry
          operation), chmod 644, then hard-link the temp file to the target
          and unlink the temp.  Discovery never sees a partial file.
        - ``link(2)`` fails with ``EEXIST`` when the target already exists,
          so placement never replaces a file; ``rename(2)`` would silently
          replace it.
        - The temp file is removed on every path: unlinked after a
          successful link, and cleaned up before the error propagates on a
          refused or failed one.
        - Deposited copy always has mode 0o644, regardless of source mode.

    Args:
        ctx:       OpsContext carrying the kanban root path.
        project:   Project name as registered in projects.cfg.
        file_path: Path to the staged file to deposit.  Must exist and be a
                   regular file.

    Returns:
        The absolute ``Path`` of the deposited file on success.

    Raises:
        OpsError:  If the project root does not exist, the source file is
                   missing or not a regular file, or the destination
                   directory does not exist.
        Refused:   If the basename is not a bare file name, does not
                   match any known intake prefix, is a BUG-* or PRIORITY-*
                   name that fails the ledger filename contract, or is a
                   requirements file whose name discovery would skip, whose
                   ``## Target Version`` names a different version than its
                   file name, or whose version is taken or already
                   released.  Nothing is copied.
        SameDefectRefused:
                   If a BUG-* draft reports the same defect as a live bug,
                   or is a copy of a closed bug's file (a Refused; exit
                   code 5).  Nothing is copied.
        OpsError:  If a PRIORITY-* or requirements target already exists
                   (no clobber), whether it was present at the pre-check or
                   appeared before placement, or an archived item holds
                   its name.
        IoError:   If a filesystem error occurs during copy or placement.
    """
    src = Path(file_path)
    project_root = ctx.project_root(project)

    # --- Argument / precondition validation ---
    if not project_root.is_dir():
        raise OpsError(f"deposit_intake: project root does not exist or is not a directory: {project_root}")

    if not src.exists():
        raise OpsError(f"deposit_intake: source file does not exist: {src}")

    if not src.is_file():
        raise OpsError(f"deposit_intake: source is not a regular file: {src}")

    # --- Route by filename prefix ---
    basename = src.name
    dest_subdir = route_intake_name(project, src, ctx.kanban_root)

    dest_dir = project_root / dest_subdir

    # --- Guard: destination directory must exist ---
    if not dest_dir.is_dir():
        raise OpsError(f"deposit_intake: destination directory does not exist: {dest_dir}")

    # --- BUG-*: contract-checked name, atomically claimed number ---
    if dest_subdir == "bugs":
        _refuse_malformed_ledger_name(project, src, dest_dir, "BUG", ctx.kanban_root)
        _refuse_same_defect(src, dest_dir)
        return _deposit_bug(src, dest_dir)

    # --- PRIORITY-*: the ledger filename contract discovery applies ---
    if dest_subdir == "priority":
        _refuse_malformed_ledger_name(project, src, dest_dir, "PRIORITY", ctx.kanban_root)

    # --- requirements: a name discovery plans, naming one version ---
    version_semantics = ""
    if dest_subdir == "requirements":
        version_semantics = _project_version_semantics(ctx, project)
        _refuse_malformed_requirements_name(project, src, version_semantics, ctx.kanban_root)
        _refuse_target_version_mismatch(project, src, ctx.kanban_root, version_semantics)

    target = dest_dir / basename

    # --- Guard: no clobber, in the live directory and in the archive ---
    if target.exists():
        raise OpsError(f"deposit_intake: target already exists (no clobber): {target}")
    semver_requirements = version_semantics.strip().lower() == "semver"
    slot = _requirements_slot(ctx, project, src, dest_dir) if semver_requirements else None
    _refuse_archived_name(
        project, src, dest_dir, dest_subdir, ctx.kanban_root, (slot.renamed, slot.steps) if slot else None
    )

    # --- requirements: a version no other file holds, above the last release ---
    if semver_requirements:
        _refuse_requirements_version_taken(ctx, project, src, slot)

    # --- Atomic copy: mktemp in dest dir → copy → chmod 644 → link → unlink ---
    # Using mktemp in the destination directory guarantees same-filesystem
    # placement, which makes the final link(2) a single directory-entry
    # operation.  link(2) is used instead of rename(2) because rename
    # silently replaces an existing target on POSIX, which would let a
    # deposit that landed after the pre-check above be overwritten; link
    # fails with EEXIST instead, so the no-clobber contract holds at the
    # moment of placement and not only at the pre-check.
    tmp_path: Path | None = None
    try:
        fd, tmp_str = tempfile.mkstemp(prefix=_INTAKE_TEMP_PREFIX, dir=dest_dir)
        tmp_path = Path(tmp_str)
        os.close(fd)

        # Copy source content to temp file.
        try:
            shutil.copy2(src, tmp_path)
        except OSError as exc:
            raise IoError(f"deposit_intake: failed to copy {src} to {dest_dir}: {exc}") from exc

        # Set mode 644 on the temp file before it becomes visible as the target.
        try:
            tmp_path.chmod(0o644)
        except OSError as exc:
            raise IoError(f"deposit_intake: failed to set mode 0o644 on temp file {tmp_path}: {exc}") from exc

        # No-clobber placement: the target becomes a second name for the
        # temp file's inode, or the call fails because that name is taken.
        try:
            os.link(tmp_path, target)
        except FileExistsError:
            # Same message shape as the pre-check refusal so the CLI maps
            # this path to the same no-clobber exit code.
            raise OpsError(f"deposit_intake: target already exists (no clobber): {target}")
        except OSError as exc:
            raise IoError(f"deposit_intake: failed to link temp file to target {target}: {exc}") from exc

        # The target now holds the content; drop the temp name.  A failure
        # here leaves a stray temp file beside a correctly deposited target,
        # which is hygiene litter rather than a failed deposit, so it does
        # not turn a successful placement into an error for the caller.
        try:
            tmp_path.unlink()
        except OSError:
            pass
        tmp_path = None

    except (OpsError, IoError, Refused):
        # Clean up temp file on failure before re-raising.
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    except OSError as exc:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise IoError(f"deposit_intake: filesystem error: {exc}") from exc

    return target


# ---------------------------------------------------------------------------
# close_item
# ---------------------------------------------------------------------------


def close_item(
    ctx: OpsContext,
    project: str,
    key: str,
    state: str = "done",
    note: str = "",
    dry_run: bool = False,
) -> str:
    """Set the terminal state on a task or intake item identified by key.

    For AGENT TASKS (task folder under tasks/):
        ``state`` ``wont-do`` retires the task through :func:`wontdo_item`
        (the function wontdo.sh calls): ## State becomes WONT-DO and a
        non-empty ``note`` is recorded in ## Close Note.  Any other closed
        state (``done``, the default, or ``duplicate``) writes DONE to
        ## State, recording a non-empty ``note`` in ## Close Note the same
        way.  Either way ## Blockers is cleared to "none" and ## Needs Human
        to "no", the agent queue marker flips to [x], and the task's open
        block on the blocked ledger is closed, class any (best-effort; see
        "Blocked ledger" in the module docstring).  A DONE close also writes
        the task's finalize record (``logs/finalize.record``), so the wake's
        sweep accepts the operator's DONE instead of running the completion
        gate over it; a record that already reads ``final_state=DONE`` is
        left as it is, so closing a task already closed DONE writes nothing
        there; a failed write is one stderr warning.

    For INTAKE ITEMS (bug/priority/requirement):
        Sets ## Status to ``state`` (one of ``CLOSED_STATES``:
        done|wont-do|duplicate), optionally records ``note`` in a
        ## Close Note section, and flips the intake backlog marker to [x].
        A file with no ## Status section (a requirement filed from a
        template that had none) gets one, after ## Title when present,
        else after the file's first ``# `` heading.
        ``duplicate`` needs a pointer: ``note`` must name the surviving
        item -- a bug, priority or requirement key other than this item's
        own, e.g. "duplicate of BUG-NNNN" -- and is recorded as given.  An
        item closed from ``needs-operator`` also has its open operator-inbox
        entries (those whose Source names it) closed, since nobody needs
        their answer any more; that close is best-effort and a failure is
        one stderr warning.

    The write is atomic: a temp file in the same directory is written, then
    renamed over the target (os.replace is atomic on POSIX).

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name as registered in projects.cfg.
        key:     Task folder name or intake file base name.
        state:   Terminal state for intake items.  One of ``CLOSED_STATES``
                 ("done", "wont-do", "duplicate"); a legacy alias such as
                 "superseded" is refused with a remedy naming "wont-do".
                 For agent tasks "wont-do" writes WONT-DO and any other
                 closed state DONE.  Defaults to "done".
        note:    Optional free-form note recorded in the ## Close Note
                 section of the item or task; required, and naming the
                 surviving item, for an intake "duplicate".
        dry_run: When True, report the intended change to stdout without
                 writing anything.  Exits 0.

    Returns:
        The state written (or, with ``dry_run``, the state that would be
        written): ``DONE`` or ``WONT-DO`` for a task, ``state`` for an
        intake item.

    Raises:
        OpsError:  If ``state`` is not a closed state (a dual-channel
                   ``close.invalid_state`` refusal, exit 1), ``duplicate``
                   comes without a note naming the surviving item (a
                   dual-channel ``close.duplicate_pointer_missing`` refusal,
                   exit 1, nothing written), the project root
                   is missing, key resolves to a bad path, or the
                   status.md/intake file cannot be read.
        NotFound:  If no item matches the key.
        Ambiguous: If the key prefix matches multiple items (real run and
                   ``dry_run`` alike); its message says nothing was changed
                   and lists every candidate, never the resolver's
                   first-match notice.
        IoError:   If the atomic write fails.
    """
    _check_close_state(state, project, key)

    try:
        result = resolve_item(ctx, project, key)
    except Ambiguous as exc:
        raise _ambiguous_write_refusal("close_item", "close", "nothing was changed", key, exc) from exc

    if result.item_type == "task":
        task_dir = result.path
        status_file = task_dir / "status.md"

        if not status_file.is_file():
            raise OpsError(f"close_item: status.md not found for task {key!r}: {status_file}")

        task_state = "WONT-DO" if state == "wont-do" else "DONE"
        if dry_run:
            print(f"close_item (dry-run): would set task {key!r} state: " f"{result.state} -> {task_state}")
            if note:
                print(f"close_item (dry-run): would record note: {note}")
            return task_state

        if task_state == "WONT-DO":
            wontdo_item(ctx, project, result.path.name, note=note)
            return task_state

        _write_task_terminal_state(status_file, task_state, "close_item", note=note)
        _write_close_finalize_record(task_dir)
        _close_task_block(ctx, project, result.path.name, _BLOCK_CLASS_ANY, "done")

        marker_file = _get_marker_file(ctx.project_root(project), result.item_type, result.path)
        marker_key = _get_item_key_in_marker(result.item_type, result.path)
        set_marker(marker_file, marker_key, "x")
        return task_state

    # --- Intake item branch ---
    item_path = result.path

    if state == DUPLICATE_STATE:
        _check_duplicate_pointer(ctx, project, key, item_path, note)

    if dry_run:
        print(f"close_item (dry-run): would set {result.item_type} {key!r} status: " f"{result.state} -> {state}")
        if note:
            print(f"close_item (dry-run): would record note: {note}")
        return state

    _write_intake_close(item_path, state, note)

    marker_file = _get_marker_file(ctx.project_root(project), result.item_type, result.path)
    marker_key = _get_item_key_in_marker(result.item_type, result.path)
    set_marker(marker_file, marker_key, "x", ignore_case=True)

    if _canonical_state(result.state) == NEEDS_OPERATOR_STATE:
        _close_inbox_entries_for(ctx, project, item_path)
    return state


def _check_close_state(state: str, project: str, key: str) -> None:
    """Refuse a close *state* that is not one of ``CLOSED_STATES``.

    A legacy alias (``superseded``) is refused with a remedy that closes the
    item as the state it stands for, with a note; any other value with a
    remedy that closes it as ``done``. Both remedies name the real project
    and key so they run as printed.
    """
    if state in CLOSED_STATES:
        return
    target = f"--project {shlex.quote(project)} --key {shlex.quote(key)}"
    valid = " | ".join(CLOSED_STATES)
    alias_of = LEGACY_STATE_ALIASES.get(state.strip().lower())
    if alias_of is not None:
        message = (
            f"close.sh: '{state}' is not a kanban state (valid: {valid}); an item "
            f"another item subsumed closes as '{alias_of}' with a note saying why."
        )
        remedy = f"close.sh {target} --state {alias_of} " f"--note {shlex.quote('superseded by another item')}"
    else:
        message = f"close.sh: invalid --state value: {state} (valid: {valid})"
        remedy = f"close.sh {target} --state {CLOSED_STATES[0]}"
    # BLOCK-WORTHY (docs/blocking-site-census.md): an item closes only to one
    # of the closed states -- any other value would leave a status no reader
    # treats as closed. Refused before anything is resolved or written.
    # CENSUS-ANCHOR: write-close-invalid-state-01
    raise OpsError(format_error_contract("close.invalid_state", message, remedy))


# A token in a duplicate close note that may name the surviving item: a plain
# name carrying at least one digit (a bug or priority ID, a requirement name), so
# ordinary words are never looked up.
_POINTER_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _duplicate_pointer(ctx: OpsContext, project: str, item_path: Path, note: str) -> Path | None:
    """Return the surviving item *note* points at, or ``None`` when it names none.

    The pointer is the first token of *note* that resolves (``resolve_item``,
    exact then prefix) to one bug, priority or requirement file other than
    *item_path* itself.  A token that matches nothing, a task, or more than
    one item is skipped.
    """
    for token in _POINTER_TOKEN_RE.findall(note):
        token = token.rstrip(".-_")
        if not any(ch.isdigit() for ch in token):
            continue
        try:
            found = resolve_item(ctx, project, token)
        except OpsError:
            continue
        if found.item_type != "task" and found.path.resolve() != item_path.resolve():
            return found.path
    return None


def _check_duplicate_pointer(ctx: OpsContext, project: str, key: str, item_path: Path, note: str) -> None:
    """Refuse a ``duplicate`` close whose *note* does not name the surviving item."""
    if _duplicate_pointer(ctx, project, item_path, note) is not None:
        return
    message = (
        f"close.sh: closing {key!r} as '{DUPLICATE_STATE}' needs a pointer to the "
        f"surviving item: pass --note naming an existing bug, priority or requirement "
        f"other than this one (for example --note 'duplicate of BUG-NNNN'); "
        f"{'no --note was given' if not note.strip() else 'the --note names none'}, "
        f"so nothing was written."
    )
    remedy = f"ls {shlex.quote(str(item_path.parent))}"
    # BLOCK-WORTHY (docs/blocking-site-census.md): a duplicate always points
    # at the item that survives it -- one without a pointer is a closed
    # record nobody can follow. Refused before anything is written.
    # CENSUS-ANCHOR: write-close-duplicate-pointer-01
    raise OpsError(format_error_contract("close.duplicate_pointer_missing", message, remedy))


def _close_inbox_entries_for(ctx: OpsContext, project: str, item_path: Path) -> None:
    """Close every open operator-inbox entry whose Source names *item_path*.

    Called when a needs-operator item is closed, reset or deleted: its
    question no longer needs an answer.  Entries are matched to the item through its
    file, so a caller that removes the file calls this first.  The inbox is
    written only through overwatch.inbox.
    """
    # Imported here: overwatch.inbox imports this package.
    from pgai_agent_kanban.overwatch import inbox as _inbox

    try:
        for entry in _inbox.list_open(ctx, project):
            found = _intake_item_for_source(ctx, project, entry.source)
            if found is not None and found.path.resolve() == item_path.resolve():
                _inbox.close_entry(ctx, project, entry.entry_id)
    except OpsError as exc:
        # CONVERT: the item no longer waits on an answer either way; a
        # question left open in the inbox is clutter the operator can close
        # by hand, not damage.
        print(
            f"ops: WARNING: {item_path.stem} no longer waits on an operator's answer but its open "
            f"operator-inbox entries were not all closed: {exc}",
            file=sys.stderr,
        )


# ---------------------------------------------------------------------------
# needs-operator: set_needs_operator / reopen_needs_operator_item
# ---------------------------------------------------------------------------

#: Intake item types a needs-operator question can be parked on.
_NEEDS_OPERATOR_ITEM_TYPES = ("bug", "priority")


class NeedsOperatorRefused(ContractError, Refused):
    """set_needs_operator refused its input before writing (ops exit code 2)."""


class NeedsOperatorNotFound(ContractError, NotFound):
    """set_needs_operator found no item for the key (ops exit code 3)."""


def _refuse_needs_operator(kind: type, error: str, message: str, remedy: str) -> NoReturn:
    """Raise *kind* -- the one refusal site every set_needs_operator check shares.

    Nothing has been written when this runs: every check happens before the
    item or the inbox is touched.
    """
    # AGENT-RESOLVABLE: a refused needs-operator call leaves the item and the
    # inbox exactly as they were; the caller corrects its own next call (a
    # real key, a non-empty question, an item still open) in the same
    # session and nothing needs a human.
    # CENSUS-ANCHOR: write-needs-operator-refusal-01
    raise kind(error, message, remedy)


def _ops_cli_command(kanban_root: Path, *args: str) -> str:
    """Return a runnable ``python3 -m pgai_agent_kanban.ops ...`` command from the install root."""
    quoted = " ".join(shlex.quote(str(arg)) for arg in args)
    return f"cd {shlex.quote(str(kanban_root))} && python3 -m pgai_agent_kanban.ops {quoted}"


def _intake_item_for_source(ctx: OpsContext, project: str, source: str) -> ResolveResult | None:
    """Return the bug or priority item an inbox entry's *source* names, or ``None``.

    The source's first line, stripped, is resolved like any key (exact, then
    an unambiguous prefix).  A source that is not one plain name (an RC such
    as ``rc:v1.2.3``), names nothing, names a task or requirement, or is
    ambiguous names no item.
    """
    first = source.strip().split("\n", 1)[0].strip()
    if not first or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", first):
        return None
    try:
        found = resolve_item(ctx, project, first)
    except OpsError:
        return None
    if found.item_type not in _NEEDS_OPERATOR_ITEM_TYPES:
        return None
    return found


def _checked_needs_operator_item(ctx: OpsContext, project: str, key: str, question: str) -> tuple[ResolveResult, str]:
    """Run every set_needs_operator check and return ``(item, stem)``.

    Reads only: a refusal (``_refuse_needs_operator``) leaves the item and
    the inbox untouched. Shared by :func:`check_needs_operator` and
    :func:`set_needs_operator`, so both refuse exactly the same inputs.
    """
    project_root = ctx.project_root(project)
    listing = f"ls {shlex.quote(str(project_root / 'bugs'))} {shlex.quote(str(project_root / 'priority'))}"

    try:
        result = resolve_item(ctx, project, key)
    except Ambiguous:
        _refuse_needs_operator(
            NeedsOperatorRefused,
            "needs_operator.ambiguous_key",
            f"key {key!r} matches more than one item in project {project!r}; give the "
            f"whole file name. Nothing was written.",
            listing,
        )
    except NotFound:
        _refuse_needs_operator(
            NeedsOperatorNotFound,
            "needs_operator.unknown_key",
            f"no bug or priority item matches key {key!r} in project {project!r}; " f"nothing was written.",
            listing,
        )

    stem = result.path.stem if result.item_type != "task" else result.path.name
    if result.item_type not in _NEEDS_OPERATOR_ITEM_TYPES:
        _refuse_needs_operator(
            NeedsOperatorRefused,
            "needs_operator.not_intake_item",
            f"{stem} is a {result.item_type}, not a bug or priority item; only bugs and "
            f"priorities are parked on an operator question. Nothing was written.",
            listing,
        )

    current = _canonical_state(result.state)
    if current not in ACTIVE_INTAKE_STATES:
        closed = _is_terminal_state(current)
        _refuse_needs_operator(
            NeedsOperatorRefused,
            "needs_operator.item_closed" if closed else "needs_operator.bad_status",
            f"{stem} has ## Status {result.state.strip() or '(none)'!r}; only an item at "
            f"{', '.join(ACTIVE_INTAKE_STATES)} can be set to {NEEDS_OPERATOR_STATE}. "
            f"Nothing was written.",
            (
                installed_script_command(ctx.kanban_root, "reset.sh", "--project", project, "--key", stem)
                if closed
                else f"cat {shlex.quote(str(result.path))}"
            ),
        )

    if not question.strip():
        _refuse_needs_operator(
            NeedsOperatorRefused,
            "needs_operator.empty_question",
            f"the question for {stem} is empty; the item is parked only together with the "
            f"question the operator must answer. Nothing was written.",
            _ops_cli_command(
                ctx.kanban_root,
                "set_needs_operator",
                str(project_root),
                stem,
                "Which value should this use?",
            ),
        )
    return result, stem


def check_needs_operator(ctx: OpsContext, project: str, key: str, question: str) -> Path:
    """Refuse, writing nothing, every input :func:`set_needs_operator` would refuse.

    For a caller that must know all of its needs-operator writes will be
    accepted before it writes anything (the PM materializer checks every
    plan entry before the first task folder). The checks are the ones
    ``set_needs_operator`` runs; an accepted input can still fail later on
    a filesystem error or a status changed in between.

    Returns:
        The item's path.

    Raises:
        NeedsOperatorRefused / NeedsOperatorNotFound: as set_needs_operator.
    """
    result, _stem = _checked_needs_operator_item(ctx, project, key, question)
    return result.path


def set_needs_operator(
    ctx: OpsContext,
    project: str,
    key: str,
    question: str,
    *,
    now: object | None = None,
):
    """Park a bug or priority item on an operator question.

    Sets the item's ``## Status`` to ``needs-operator`` and writes one open
    operator-inbox entry through ``overwatch.inbox.write_entry``: Source is
    the item's key (its file name without ``.md``), Question is *question*.
    Answering that entry (``overwatch.inbox.answer_entry``, from any
    surface) sets the item back to ``open``.

    An item already at ``needs-operator`` asked the same question again is
    left as it is and its existing open entry returned (``write_entry``
    with ``once``); a different question adds a second entry.

    The status is written first and restored if the inbox write fails, so a
    failed call leaves no item parked without its question.

    Args:
        ctx:      OpsContext carrying the kanban root path.
        project:  Project name as registered in projects.cfg.
        key:      Bug or priority key (file base name or unambiguous prefix).
        question: The question for the operator; must not be blank.
        now:      The inbox entry's date (a datetime); ``None`` for now.

    Returns:
        The ``overwatch.inbox.InboxEntry`` written (or the matching one
        already open).

    Raises:
        NeedsOperatorRefused:  a blank question, an ambiguous key, an item
            that is not a bug or priority, or one whose status is not
            open, running or needs-operator (exit 2).
        NeedsOperatorNotFound: no item matches the key (exit 3).
        OpsError / IoError:    the item or inbox could not be read or written.
    """
    # Imported here: overwatch.inbox imports this package.
    from pgai_agent_kanban.overwatch import inbox as _inbox

    result, stem = _checked_needs_operator_item(ctx, project, key, question)
    current = _canonical_state(result.state)
    previous = result.state.strip()
    if current != NEEDS_OPERATOR_STATE:
        _set_sections_or_raise(
            result.path, {"Status": NEEDS_OPERATOR_STATE}, "set_needs_operator", closed_fences=True
        )

    try:
        return _inbox.write_entry(
            ctx,
            project,
            source=stem,
            question=question,
            meanwhile=(f"Set {stem} to {NEEDS_OPERATOR_STATE}; bundling leaves it out until " f"the answer."),
            how_to_answer=(
                f"Answer this entry with the inbox answer command; answering sets {stem} " f"back to {OPEN_STATE}."
            ),
            now=now,
            once=True,
        )
    except OpsError:
        if current != NEEDS_OPERATOR_STATE:
            _set_sections_or_raise(result.path, {"Status": previous}, "set_needs_operator", closed_fences=True)
        raise


def reopen_needs_operator_item(ctx: OpsContext, project: str, source: str) -> Path | None:
    """Set the needs-operator item an inbox entry's *source* names back to ``open``.

    ``overwatch.inbox.answer_entry`` calls this after recording an answer,
    so every answer surface reopens the item.  The backlog marker is set to
    ``[ ]`` as ``reset_item`` sets it.  A source that names no bug or
    priority item (an RC, a task), or one whose status is not
    ``needs-operator``, changes nothing.

    Returns:
        The reopened item's path, or ``None`` when nothing was changed.

    Raises:
        OpsError / IoError: the item could not be rewritten.
    """
    found = _intake_item_for_source(ctx, project, source)
    if found is None or _canonical_state(found.state) != NEEDS_OPERATOR_STATE:
        return None
    _set_sections_or_raise(found.path, {"Status": OPEN_STATE}, "reopen_needs_operator_item", closed_fences=True)
    set_marker(
        _get_marker_file(ctx.project_root(project), found.item_type, found.path),
        _get_item_key_in_marker(found.item_type, found.path),
        " ",
        ignore_case=True,
    )
    return found.path


#: The bug and priority section an answered inbox entry is recorded in: one
#: ``- <answered at> <entry ID>: <answer>`` line per answer, oldest first.
OPERATOR_ANSWERS_HEADING = "Operator Answers"


def recorded_operator_answers(item_path: Path) -> list[str]:
    """The ``## Operator Answers`` lines of a bug or priority file, oldest first.

    Each is ``- <answered at> <entry ID>: <answer>``; ``[]`` when the item
    carries no answer or cannot be read.
    """
    try:
        text = item_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return _task_status.section_lines(text, OPERATOR_ANSWERS_HEADING, closed_fences=True)


def record_operator_answer(
    ctx: OpsContext, project: str, source: str, entry_id: str, answer: str, answered_at: str
) -> Path | None:
    """Append an inbox answer to the bug or priority item its entry's *source* names.

    ``overwatch.inbox.answer_entry`` calls this before reopening the item, so
    the answer lives in the item a planner reads, not only in the inbox. The
    line ``- <answered_at> <entry_id>: <answer>`` goes at the end of the
    item's ``## Operator Answers`` section, which is created after
    ``## Status`` when absent; earlier answers are kept. A source that names
    no bug or priority item changes nothing.

    Returns:
        The item's path, or ``None`` when *source* names no item.

    Raises:
        OpsError / IoError: the item could not be rewritten.
    """
    found = _intake_item_for_source(ctx, project, source)
    if found is None:
        return None
    one_line = " ".join(answer.split())
    lines = recorded_operator_answers(found.path) + [f"- {answered_at} {entry_id}: {one_line}"]
    _set_sections_or_raise(
        found.path,
        {OPERATOR_ANSWERS_HEADING: "\n".join(lines)},
        "record_operator_answer",
        insert_after="Status",
        closed_fences=True,
    )
    return found.path


# ---------------------------------------------------------------------------
# ride_along_item: a deferred bug ticketed inside a requirement RC
# ---------------------------------------------------------------------------

#: The heading a ride-along is listed under in its requirement -- the same
#: section a bundle lists its items in, so the release promotes, carries and
#: unwinds a ride-along exactly as it does a bundled item.
_RIDE_ALONG_HEADING = "Bundled Items"
#: The trailing text on a ride-along's ``## Bundled Items`` line.
RIDE_ALONG_SUFFIX = "ride-along"


class RideAlongRefused(ContractError, Refused):
    """ride_along_item refused its input before writing (ops exit code 2)."""


class RideAlongNotFound(ContractError, NotFound):
    """ride_along_item found no bug for the key (ops exit code 3)."""


def _refuse_ride_along(kind: type, error: str, message: str, remedy: str) -> NoReturn:
    """Raise *kind* -- the one refusal site every ride_along_item check shares.

    Nothing has been written when this runs: every check happens before the
    requirement or the bug is touched.
    """
    # AGENT-RESOLVABLE: a refused ride-along leaves the bug, the requirement
    # and the backlog exactly as they were; the caller corrects its own next
    # call (a real bug key, a bug still open, the project's own requirement)
    # in the same session and nothing needs a human.
    # CENSUS-ANCHOR: write-ride-along-refusal-01
    raise kind(error, message, remedy)


def ride_along_listing_line(bug_path: Path) -> str:
    """The ``## Bundled Items`` line that lists *bug_path* as a ride-along."""
    return f"- {bug_path.name} (`{bug_path}`) — {RIDE_ALONG_SUFFIX}"


def _listed_names(requirement_text: str) -> set[str]:
    """File names the requirement's ``## Bundled Items`` already lists."""
    # Imported here, as overwatch.inbox is above: a lib reader kept off this
    # module's import path.
    from pgai_agent_kanban.lib.bundle_items import parse_bundled_item_paths

    return {Path(path).name for path in parse_bundled_item_paths(requirement_text)}


def ride_along_item(ctx: OpsContext, project: str, key: str, requirement: Path | str) -> Path:
    """List an open bug in a requirement as a ride-along and set it ``running``.

    A ride-along is a bug ticketed inside a requirement RC. The bug is added
    to the requirement's ``## Bundled Items`` section (created at the end of
    the file when absent) as ``- NAME (`PATH`) — ride-along``, then its
    ``## Status`` is set to ``running`` and its ``bug_backlog.md`` line, when
    it has one, to ``[x]`` -- what discovery writes for a bundled bug. Listed
    there, the bug is in flight while the requirement is, and the release
    step promotes it, or carries it, exactly as a bundled item; an RC unwind
    sets it back to ``open``.

    The listing is written before the status, so the bug is never
    ``running`` without a requirement that lists it. A bug already listed
    in *requirement* and already ``running`` is left as it is (a repeated
    call writes nothing).

    Args:
        ctx:         OpsContext carrying the kanban root path.
        project:     Project name as registered in projects.cfg.
        key:         Bug key (file base name or unambiguous prefix).
        requirement: The requirement file; must sit in the project's
                     ``requirements/`` directory, where the release and
                     discovery read listings.

    Returns:
        The bug's path.

    Raises:
        RideAlongRefused:  an ambiguous key, an item that is not a bug, a
            bug whose status is not ``open`` (or ``running`` already listed
            here), or a requirement outside the project's requirements/
            directory (exit 2).
        RideAlongNotFound: no bug matches the key (exit 3).
        OpsError / IoError: a file could not be read or written.
    """
    project_root = ctx.project_root(project)
    requirements_dir = ctx.requirements_dir(project)
    requirement_path = Path(requirement)
    listing = f"ls {shlex.quote(str(project_root / 'bugs'))}"

    if not requirement_path.is_file() or requirement_path.resolve().parent != requirements_dir.resolve():
        _refuse_ride_along(
            RideAlongRefused,
            "ride_along.requirement_outside",
            f"{requirement_path} is not a requirement file in {requirements_dir}; a "
            f"ride-along is listed only in its own project's requirement, where the "
            f"release step and discovery read it. Nothing was written.",
            f"ls {shlex.quote(str(requirements_dir))}",
        )

    try:
        result = resolve_item(ctx, project, key)
    except Ambiguous:
        _refuse_ride_along(
            RideAlongRefused,
            "ride_along.ambiguous_key",
            f"key {key!r} matches more than one item in project {project!r}; give the "
            f"whole bug file name. Nothing was written.",
            listing,
        )
    except NotFound:
        _refuse_ride_along(
            RideAlongNotFound,
            "ride_along.unknown_key",
            f"no bug matches key {key!r} in project {project!r}; nothing was written.",
            listing,
        )

    if result.item_type != "bug":
        _refuse_ride_along(
            RideAlongRefused,
            "ride_along.not_bug",
            f"{result.path.name} is a {result.item_type}, not a bug; only a bug rides "
            f"along in a requirement RC. Nothing was written.",
            listing,
        )

    try:
        text = requirement_path.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError as exc:
        raise IoError(f"ride_along_item: cannot read {requirement_path}: {exc}") from exc
    listed = result.path.name in _listed_names(text)
    current = _canonical_state(result.state) or OPEN_STATE
    if current != OPEN_STATE and not (current == RUNNING_STATE and listed):
        _refuse_ride_along(
            RideAlongRefused,
            "ride_along.bad_status",
            f"{result.path.stem} has ## Status {result.state.strip() or '(none)'!r}; only an "
            f"{OPEN_STATE} bug can ride along (one already {RUNNING_STATE} belongs to "
            f"another bundle or requirement). Nothing was written.",
            f"cat {shlex.quote(str(result.path))}",
        )

    if not listed:
        line = ride_along_listing_line(result.path)
        body = _task_status.read_section(text, _RIDE_ALONG_HEADING, end_at_subheading=True, closed_fences=True)
        if body is None:
            new_text = f"{text.rstrip()}\n\n## {_RIDE_ALONG_HEADING}\n\n{line}\n"
        else:
            new_text = _task_status.replace_section(
                text,
                _RIDE_ALONG_HEADING,
                f"{body.strip()}\n{line}" if body.strip() else line,
                closed_fences=True,
            )
        _write_or_raise_io(requirement_path, new_text)

    if current != RUNNING_STATE:
        _set_sections_or_raise(result.path, {"Status": RUNNING_STATE}, "ride_along_item", closed_fences=True)
    set_marker(
        _get_marker_file(project_root, result.item_type, result.path),
        _get_item_key_in_marker(result.item_type, result.path),
        "x",
        ignore_case=True,
    )
    return result.path


# ---------------------------------------------------------------------------
# wontdo_item
# ---------------------------------------------------------------------------


def wontdo_item(ctx: OpsContext, project: str, key: str, note: str = "") -> None:
    """Mark an agent task as WONT-DO.

    Writes WONT-DO to ## State, clears ## Blockers to "none" and ## Needs Human
    to "no", and flips the agent queue marker to [x].  The task's open block
    on the blocked ledger is closed, class any (best-effort).  Produces WONT-DO only;
    cannot set DONE through any argument combination.

    A non-empty *note* is the reason the task is retired: it is written to
    ## Close Note (replaced in place when present, else created directly after
    ## State), in the same atomic write as the state.  With no note the write
    is exactly the state change above and nothing else.

    The write is atomic: temp file in the same directory, then os.replace.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name as registered in projects.cfg.
        key:     Task folder name or identifying prefix.
        note:    Optional reason recorded in ## Close Note; empty means none.

    Raises:
        OpsError:  If the project root is missing or status.md is absent; or
                   ``wontdo.not_a_task`` (dual-channel) when the key resolves
                   to an intake item, whose remedy is the ``close.sh ...
                   --state wont-do`` command that retires that item, carrying
                   *note* (or an example reason) as its ``--note``.
        NotFound:  If no task matches the key.
        Ambiguous: If the prefix matches multiple items; its message says
                   nothing was changed and lists every candidate, as
                   close_item's and reset_item's do, never the resolver's
                   first-match notice.
        IoError:   If the atomic write fails.
    """
    try:
        result = resolve_item(ctx, project, key)
    except Ambiguous as exc:
        raise _ambiguous_write_refusal("wontdo_item", "retire", "nothing was changed", key, exc) from exc

    if result.item_type != "task":
        item = result.path.stem if result.path.is_file() else result.path.name
        # AGENT-RESOLVABLE (docs/blocking-site-census.md): the wrong verb for
        # the target -- an intake item is retired by close.sh, which the
        # remedy names with this project and item filled in. Refused before
        # anything is written.
        # CENSUS-ANCHOR: write-wontdo-not-a-task-01
        raise OpsError(
            format_error_contract(
                "wontdo.not_a_task",
                f"wontdo.sh: {item} is a {result.item_type}, not a task; wontdo.sh retires tasks only, "
                f"so nothing was changed.",
                installed_script_command(
                    ctx.kanban_root,
                    "close.sh",
                    "--project",
                    project,
                    "--key",
                    item,
                    "--state",
                    "wont-do",
                    "--note",
                    note or "not planned",
                ),
            )
        )

    task_dir = result.path
    status_file = task_dir / "status.md"

    if not status_file.is_file():
        raise OpsError(f"wontdo_item: status.md not found for task {key!r}: {status_file}")

    _write_task_terminal_state(status_file, "WONT-DO", "wontdo_item", note=note)
    _close_task_block(ctx, project, task_dir.name, _BLOCK_CLASS_ANY, "wont-do")

    marker_file = _get_marker_file(ctx.project_root(project), result.item_type, result.path)
    marker_key = _get_item_key_in_marker(result.item_type, result.path)
    set_marker(marker_file, marker_key, "x")


# ---------------------------------------------------------------------------
# delete_item
# ---------------------------------------------------------------------------


def delete_item(
    ctx: OpsContext,
    project: str,
    key: str,
    force: bool = False,
    dry_run: bool = False,
) -> ResolveResult:
    """Delete a task (directory) or intake item (file) identified by key.

    TERMINAL-STATE GUARD (the safety-critical property):
        Deletion is refused unless the item is in a terminal state:
        "done", "wont-do" or "duplicate", or the retired "superseded",
        which reads as "wont-do" (any case; ``lib.terminal_states.is_terminal``).
        Pass ``force=True`` to override the guard unconditionally.

    The guard exists because deleting an in-flight item ends its work.

    A task is taken off the board, not destroyed: its folder moves to the
    project's archive (``archive.apply.archive_deleted_task``, restored with
    ``archive.sh --restore``), which keeps its queue line marked ``[x]``,
    and its live queue line is removed. The archived
    folder is the record that the task was finished, so the tasks that wait
    on it are released and the release close still counts the items it
    fixed. A task that was not finished (only with *force*) is retired
    first: its ``## State`` becomes ``WONT-DO`` (the section is added when
    absent), so it claims no item as fixed. When the move fails the folder,
    its state and its queue line stay as they were.

    An intake file is removed; it is not archived. A bug or priority that
    waited on an operator's answer has its open inbox entries closed first,
    as ``close_item`` closes them. A requirement whose listed items are
    ``running`` names them on stderr before it is removed; their status
    stays as it is.

    A delete that stopped after it moved the task's folder (its queue line
    is still live) is finished by running it again with the same key: the
    task is found in the archive, its queue line is removed and the
    archived task is returned. A key whose task is in the archive and has
    no live line is refused as one that names nothing.

    Deleting a task closes its open block on the blocked ledger with class
    human, reason_code ``delete``; best-effort, and a task with no open
    block writes nothing to the ledger.

    Args:
        ctx:     OpsContext carrying the kanban root path.
        project: Project name as registered in projects.cfg.
        key:     Task folder name or intake file base name.
        force:   When True, skip the terminal-state guard and delete
                 regardless of state.
        dry_run: When True, resolve the key and apply the guard exactly as
                 a real run does -- raising the same refusals -- then return
                 without removing anything or touching a queue file.

    Returns:
        The resolved item: deleted, or (``dry_run``) the one a real run
        would delete.

    Raises:
        OpsError:  If the project root is missing or an argument is invalid.
        NotFound:  If no item matches the key.
        Ambiguous: If the key prefix matches multiple items (real run and
                   ``dry_run`` alike); its message says nothing was deleted
                   and lists every candidate, never the resolver's
                   first-match notice.
        Refused:   If the guard rejects deletion (state is not terminal and
                   force is False).
        IoError:   If the task cannot be moved to the archive, or the
                   intake file cannot be removed.
    """
    try:
        result = resolve_item(ctx, project, key)
    except Ambiguous as exc:
        raise _ambiguous_write_refusal("delete_item", "delete", "nothing was deleted", key, exc) from exc
    except NotFound:
        finished = _finish_interrupted_delete(ctx, project, key, dry_run)
        if finished is None:
            raise
        return finished

    # --- Terminal-state guard ---
    # Routes through the shared predicate from lib.terminal_states so the
    # vocabulary is defined exactly once.  Accepts both uppercase task forms
    # ("DONE", "WONT-DO") and lowercase intake forms ("done", "wont-do").
    if not force:
        if not _is_terminal_state(result.state):
            raise Refused(
                f"delete_item: refused to delete {key!r} — state is {result.state!r} "
                f"(not a terminal state).\n"
                f"delete_item: use --force to delete regardless, or move the item to "
                f"one of {', '.join(CLOSED_STATES)} first."
            )

    if dry_run:
        return result

    # --- Resolve marker file and key BEFORE deletion ---
    project_root = ctx.project_root(project)
    marker_file = _get_marker_file(project_root, result.item_type, result.path)
    marker_key = _get_item_key_in_marker(result.item_type, result.path)

    # --- Archive the task, or remove the intake file ---
    if result.item_type == "task":
        _archive_task_for_delete(ctx, project, result)
    else:
        if _canonical_state(result.state) == NEEDS_OPERATOR_STATE:
            _close_inbox_entries_for(ctx, project, result.path)
        if result.item_type == "requirement":
            # Imported here, as the other lib readers in this module are.
            from pgai_agent_kanban.lib.bundle_items import running_items

            left = [Path(name).stem for name in running_items(result.path)]
            if left:
                print(
                    f"delete_item: {result.path.name} lists {len(left)} item(s) it leaves at running "
                    f"with no bundle: {', '.join(left)}",
                    file=sys.stderr,
                )
        try:
            result.path.unlink()
        except OSError as exc:
            raise IoError(f"delete_item: failed to remove {result.item_type} {result.path}: {exc}") from exc

    # --- Remove marker line from the queue/backlog file ---
    if result.item_type == "task":
        remove_marker(marker_file, marker_key)
        # The operator removed the task: close its open block on the blocked
        # ledger as one a human cleared (best-effort; no open block writes nothing).
        _close_task_block(ctx, project, result.path.name, _BLOCK_CLASS_HUMAN, "delete")
    else:
        remove_marker(marker_file, marker_key, ignore_case=True)
    return result


def _finish_interrupted_delete(ctx: OpsContext, project: str, key: str, dry_run: bool) -> ResolveResult | None:
    """Remove the queue line a delete left behind when it stopped after moving the task.

    Called when *key* names nothing live. When it names a task in the
    project's archive and the live queue still holds a line for it, that
    line is removed (nothing with *dry_run*) and the task's open block on
    the blocked ledger is closed, as the delete would have done, and the
    archived task is returned. Anything else returns ``None``, so the
    caller raises the live search's ``NotFound``: a key that names nothing,
    or a deleted task whose line is already gone.
    """
    try:
        archived = resolve_item(ctx, project, key, include_archive=True)
    except OpsError:
        return None
    if archived.item_type != "task" or not archived.archived:
        return None
    marker_file = _get_marker_file(ctx.project_root(project), "task", archived.path)
    marker_key = archived.path.name
    if not queue_markers(marker_file, marker_key):
        return None
    if dry_run:
        return archived
    remove_marker(marker_file, marker_key)
    _close_task_block(ctx, project, marker_key, _BLOCK_CLASS_HUMAN, "delete")
    print(
        f"delete_item: task {marker_key} is already in the archive at {archived.path}; "
        f"removed its queue line from {marker_file}",
        file=sys.stderr,
    )
    return archived


def _archive_task_for_delete(ctx: OpsContext, project: str, result: ResolveResult) -> None:
    """Retire an unfinished task, then move its folder to the project's archive.

    The ``## State`` of a task that is not terminal becomes ``WONT-DO``
    before the move; when the move fails, status.md is written back as it
    was and ``IoError`` is raised, so the folder is still live and unchanged.
    """
    # Imported here: archive.apply imports this module.
    from pgai_agent_kanban.archive.apply import archive_deleted_task
    from pgai_agent_kanban.archive.move import ArchiveMoveError

    status_file = result.path / "status.md"
    original: str | None = None
    if not _is_terminal_state(result.state):
        try:
            original = status_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise IoError(f"delete_item: failed to read {status_file}: {exc}") from exc
        retired = _task_status.upsert_section(original, "State", "WONT-DO")
        for heading, value in (("Blockers", "none"), ("Needs Human", "no")):
            if _task_status.read_section(retired, heading) is not None:
                retired = _task_status.replace_section(retired, heading, value)
        _write_or_raise_io(status_file, retired)

    try:
        archive_deleted_task(project, result.path, kanban_root=ctx.kanban_root)
    except (ArchiveMoveError, OSError) as exc:
        if original is not None:
            with contextlib.suppress(IoError):
                _write_or_raise_io(status_file, original)
        cause = getattr(exc, "message", None) or str(exc)
        raise IoError(
            f"delete_item: task {result.path.name} was not deleted: moving it to the archive failed: {cause}"
        ) from exc


def _ambiguous_write_refusal(op: str, verb: str, outcome: str, key: str, exc: Ambiguous) -> Ambiguous:
    """The refusal a write verb raises for an ambiguous KEY.

    The resolver's message says it is resolving to the first match, which
    holds for a read but not for a write: the write verbs refuse and change
    nothing. This message says so and names every candidate, one
    ``<op>:   <path>`` line each, then how to re-run with a key that names
    one item. The candidates and first-match result are carried over
    unchanged, so the exit code (2) and the REST status (409) stay those of
    any other ``Ambiguous``.

    Args:
        op:      The ops function name every line starts with, e.g. ``close_item``.
        verb:    What was refused, e.g. ``close`` ("refused to close ...").
        outcome: What did not happen, e.g. ``nothing was changed``.
        key:     The KEY as the caller gave it.
        exc:     The resolver's ``Ambiguous``.
    """
    candidates = list(exc.candidates)
    listing = "".join(f"\n{op}:   {candidate}" for candidate in candidates)
    example = candidates[0].name.removesuffix(".md") if candidates else key
    return Ambiguous(
        f"{op}: refused to {verb} {key!r} — the key is ambiguous, so {outcome}; "
        f"{len(candidates)} items match:{listing}\n"
        f"{op}: give one item's whole name as the key, for example --key {example}",
        candidates=candidates,
        result=exc.result,
    )


# ---------------------------------------------------------------------------
# reset_item
# ---------------------------------------------------------------------------


def reset_item(
    ctx: OpsContext,
    project: str,
    key: str,
    keep_artifacts: bool = False,
    force: bool = False,
    discard_branch: bool = False,
) -> None:
    """Reset a task or intake item to a re-pickable state.

    DESIGN PHILOSOPHY: operator power tool — assumes intent, refuses only
    filesystem races (WORKING state, a stale worktree without force,
    ambiguous key), warns-and-proceeds on everything else.
    No confirmation prompts; the call is the confirmation.

    RESET MEANS AMNESIA for agent tasks:
        After a task reset, the task is indistinguishable from one the PM
        materializer created moments ago.  The next wake picks it up as if it
        had never run.  No prior summary, no prior artifacts, no repo residue
        an agent could read as dirty knowledge.  The one exception is
        committed work: a feature branch holding commits no other branch
        has is kept (unless discard_branch), together with the task's
        logs/progress.log, and the regenerated status.md carries
        ``## Resume Mode`` ``branch`` so the next dispatch attaches that
        branch at its tip instead of re-creating it.

    For AGENT TASKS:
        - Raises Refused (exit 2) if state is WORKING (filesystem race guard).
        - Regenerates status.md from the BACKLOG template (template regeneration,
          not surgical edit — this is the amnesia guarantee).
        - Closes the task's open block on the blocked ledger with class
          human, reason_code ``reset`` (a human released it); best-effort.
        - Clears artifacts/ (unless keep_artifacts=True) and the task's
          logs/ directory (logs/progress.log survives when the feature
          branch is kept).  A saved patch of uncommitted work in
          artifacts/block-evidence/ survives unless discard_branch, and the
          regenerated status.md names it.  The journal of a plan run that
          never finished (``.materializing.<hash>`` without its
          ``.materialized.<hash>``) survives too: the next plan of the
          version reads it to replace the tickets that run left.
        - Flips the agent queue marker to [ ] in <agent>_backlog.md.
        - Deletes feature/<task-id> branch from the project dev tree (if
          configured in project.cfg) when every commit on it is on another
          branch; keeps it, printing its tip and commit count, when it holds
          unmerged commits, unless discard_branch force-deletes it.  Warns
          and proceeds if deletion fails.
        - Runs git worktree prune on the dev tree.
        - Appends one line to <kanban_root>/logs/reset.log.

    For INTAKE ITEMS (bug/priority/requirement):
        - Resets ## Status to "open".
        - For a bug or priority, empties a ``## Fixed In`` that holds a
          version, in the same write (the heading stays).
        - For a bug or priority that was ``needs-operator``, closes its open
          operator-inbox entries, as closing it does (best-effort; a failure
          is one stderr warning).
        - For a bug or priority, flips the backlog marker to [ ] in the
          appropriate backlog file; a requirement's reset touches no queue file.
        - For requirements additionally: clears the PM materializer's
          .materialized.* hash-marker from the PM task's artifacts directory.
        - Warns and proceeds when ## Status is "running" (bundle may be in flight).
          When a bundle of the version under ``## Active RC`` lists a running
          bug or priority, one more stderr line names that release and says
          it goes on and the item stays open when it ships.

    Args:
        ctx:            OpsContext carrying the kanban root path.
        project:        Project name as registered in projects.cfg.
        key:            Task folder name, intake file base name, or key prefix.
        keep_artifacts: When True, preserve artifacts/ for agent task resets.
                        Logs are always cleared.  Ignored for intake resets.
        force:          When True, perform stale-worktree cleanup (save the
                        worktree's uncommitted changes to
                        artifacts/block-evidence/ unless discard_branch, git
                        worktree remove --force, git worktree prune, rm -rf of
                        the on-disk path if still present) before proceeding to
                        the normal reset, whose own step keeps or deletes the
                        feature branch.  Without force, a detected
                        stale worktree causes a Refused error and non-zero exit
                        with the removal recipe printed to stderr.
        discard_branch: When True, an agent task's feature branch holding
                        unmerged commits is force-deleted ("discarding N
                        commits at <hash>") instead of kept for the next
                        dispatch to resume from, and a saved patch of
                        uncommitted work is deleted with the rest of
                        artifacts/.  Ignored for intake resets.

    Raises:
        OpsError:     If the project root is missing or an argument is invalid.
        NotFound:     If no item matches the key.
        Ambiguous:    If the key prefix matches multiple items; its message
                      says nothing was changed and lists every candidate,
                      never the resolver's first-match notice.
        Refused:      If the item is in WORKING state (agent task only), or if
                      a stale worktree exists and force is False.
        MountPinned:  If force is True and the stale worktree on-disk path is
                      an active mount target; no cleanup is attempted.
        IoError:      If a filesystem operation fails.
    """
    try:
        result = resolve_item(ctx, project, key)
    except Ambiguous as exc:
        raise _ambiguous_write_refusal("reset_item", "reset", "nothing was changed", key, exc) from exc
    project_root = ctx.project_root(project)
    kanban_root = ctx.kanban_root

    if result.item_type == "task":
        _reset_agent_task(
            ctx=ctx,
            project=project,
            project_root=project_root,
            kanban_root=kanban_root,
            task_dir=result.path,
            task_id=result.path.name,
            current_state=result.state,
            keep_artifacts=keep_artifacts,
            force=force,
            discard_branch=discard_branch,
        )
    elif result.item_type in ("bug", "priority"):
        _reset_intake_item(
            item_path=result.path,
            current_status=result.state,
            backlog_file=_get_marker_file(project_root, result.item_type, result.path),
            item_key=_get_item_key_in_marker(result.item_type, result.path),
        )
        if _canonical_state(result.state) == NEEDS_OPERATOR_STATE:
            _close_inbox_entries_for(ctx, project, result.path)
        if result.state == "running":
            # The release that bundles the item goes on, and its close moves only running items to done.
            # Imported here, as the other lib and cm readers above are.
            from pgai_agent_kanban.cm.read_state_field import read_state_field
            from pgai_agent_kanban.lib.bundle_items import is_superseded_name, listing_bundles

            try:
                active = read_state_field(str(ctx.release_state_path(project)), "Active RC", errors="replace")
            except OSError:
                active = "none"
            listing = listing_bundles(ctx.requirements_dir(project)).get(result.path.name, [])
            if _semver.parse_version(active) is not None and any(
                bundle.path.name.startswith(f"{active}-") and not is_superseded_name(bundle.path.name)
                for bundle in listing
            ):
                print(
                    f"  The open release {active} bundles this item and goes on; when {active} ships, "
                    f"{result.path.stem} stays open.",
                    file=sys.stderr,
                )
    elif result.item_type == "requirement":
        pm_task_id = _read_md_field(result.path, "PM Task")
        # Fresh-decompose recipe: set ## Status to 'open' and clear ## PM Task
        # to 'none' atomically in a single write.  pm_backlog.md is intentionally
        # left untouched — discovery mints a fresh decompose ticket on the next
        # tick, which is the selection model GUARD 4 assumes.
        _write_requirement_reset(
            item_path=result.path,
            current_status=result.state,
        )
        if pm_task_id and pm_task_id.lower() != "none":
            _reset_requirement_extras(
                kanban_root=kanban_root,
                project=project,
                pm_task_id=pm_task_id,
            )
    else:
        raise OpsError(f"reset_item: unexpected resolved item type {result.item_type!r} for key {key!r}")


# ---------------------------------------------------------------------------
# Internal reset helpers
# ---------------------------------------------------------------------------


def _reset_agent_task(
    ctx: OpsContext,
    project: str,
    project_root: Path,
    kanban_root: Path,
    task_dir: Path,
    task_id: str,
    current_state: str,
    keep_artifacts: bool,
    force: bool = False,
    discard_branch: bool = False,
) -> None:
    """Execute the agent-task reset procedure.

    Refuses if current_state is WORKING.  Then checks for a stale worktree:
    - Without force: prints the detection summary and the exact three-command
      removal recipe to stderr, then raises Refused (exit 2).
    - With force: performs cleanup (puts the commits only the worktree's
      detached HEAD reaches on the feature branch, or counts them under
      discard_branch; saves the worktree's uncommitted changes
      to artifacts/block-evidence/ unless discard_branch, git worktree remove
      --force, git worktree prune, rm -rf of the on-disk path if still
      present) narrating each step to stderr; it touches no branch.  Raises MountPinned (exit 4)
      if the path is an active mount target.  On success, falls through to the
      normal amnesia procedure.
    - When no stale state: force and bare behave identically; no worktree
      cleanup narration; normal reset proceeds.

    After any stale-worktree handling: regenerates status.md, closes the
    task's open blocked-ledger block (class human), clears artifacts/ (all
    but the journal of a plan run that never finished, which the next plan
    of the version reads) and logs/, flips the queue marker, deletes the
    feature branch, runs git worktree prune, and appends to the reset log.

    A feature branch holding commits no other branch has is kept instead of
    deleted (unless discard_branch): the regenerated status.md then carries
    ``## Resume Mode`` ``branch`` -- the section the wake's worktree stage
    reads for a task with no Block Record -- so the next dispatch attaches
    the branch at its tip, and logs/progress.log is kept as the resume
    evidence with one line appended naming the kept tip.

    Args:
        ctx:           OpsContext (used to construct dev-tree paths via config).
        project:       Project name.
        project_root:  Absolute path to the project root.
        kanban_root:   Absolute path to the kanban root.
        task_dir:      Absolute path to the task folder.
        task_id:       Task folder basename (e.g. CODER-20260607-001-slug).
        current_state: Current ## State value from status.md.
        keep_artifacts: When True, skip clearing artifacts/ (logs always cleared).
        force:         When True, perform stale-worktree cleanup before reset.
        discard_branch: When True, force-delete a feature branch holding
                       unmerged commits instead of keeping it.

    Raises:
        Refused:      If current_state is "WORKING", or if a stale worktree
                      exists and force is False.
        MountPinned:  If force is True and the stale on-disk path is mount-pinned.
        OpsError:     If force is True and the worktree's uncommitted changes
                      cannot all be saved, or the commits only its detached
                      HEAD reaches cannot be put on a branch (nothing is
                      removed or reset).
        IoError:      If the status.md write or directory-clear fails.
    """
    # --- GUARD: refuse on WORKING (filesystem race) ---
    if current_state == "WORKING":
        raise Refused(
            f"reset_item: REFUSED — task {task_id!r} is in state WORKING.\n"
            f"  An agent process may currently hold this task.\n"
            f"  Wait for the agent to finish or investigate before resetting."
        )

    # --- Stale worktree detection and warn/cleanup ---
    # Read dev_tree and branch_prefix early so detection can use them; they are
    # also consumed by Step 4 below.
    dev_tree = _read_dev_tree_path(project_root)
    try:
        branch_prefix = _branch_prefix.ini_branch_prefix_for_project_root(project_root)
    except _branch_prefix.InvalidBranchPrefixError:
        # A prefix pp_branch_prefix refuses reads as none, as an unreadable project.cfg does.
        branch_prefix = ""
    feature_branch = f"{branch_prefix}feature/{task_id}"
    if dev_tree is not None and dev_tree.is_dir():
        stale_wt = _detect_stale_worktree(dev_tree, task_id, branch_prefix, project, kanban_root)
        # A worktree an earlier forced reset renamed and was stopped before it deleted: it was saved.
        removed_left = (
            force and stale_wt.worktree_path is not None and os.path.lexists(f"{stale_wt.worktree_path}.removed")
        )
        if stale_wt.registration_exists or stale_wt.path_exists or removed_left:
            if not force:
                # Warn path: print diagnostic + recipe to stderr, then refuse.
                _warn_stale_worktree(task_id, stale_wt, dev_tree)
                raise Refused(
                    f"reset_item: REFUSED — task {task_id!r} has a stale worktree.\n"
                    f"  Run the three commands above to clear it, then retry.\n"
                    f"  Or re-run with --force to have reset.sh handle cleanup automatically."
                )
            else:
                # Force path: perform cleanup with narration, then fall through.
                # Commits only the worktree's detached HEAD reaches go on the
                # feature branch first, so the kept-branch test below sees them.
                if stale_wt.path_exists and stale_wt.worktree_path is not None:
                    _keep_detached_commits_for_reset(task_id, stale_wt.worktree_path, feature_branch, discard_branch)
                save_to = None if discard_branch else task_dir / "artifacts" / _BLOCK_EVIDENCE_DIR_NAME
                _cleanup_stale_worktree(dev_tree, task_id, stale_wt, save_to)

    # --- Committed work decides what the reset keeps ---
    # A feature branch holding commits no other branch has is kept unless the
    # operator discards it; the task then resumes from it on its next dispatch.
    kept_branch: tuple[int, str] | None = None
    if not discard_branch and dev_tree is not None and dev_tree.is_dir():
        kept_branch = _unmerged_branch_commits(dev_tree, feature_branch)

    # --- A saved patch of uncommitted work is kept like unmerged commits ---
    # It is the only copy of that work; --discard-branch deletes it with the
    # rest of artifacts/, and --keep-artifacts keeps everything anyway.
    artifacts_dir = task_dir / "artifacts"
    evidence_dir = artifacts_dir / _BLOCK_EVIDENCE_DIR_NAME
    saved_patch = _saved_patch_files(evidence_dir)
    keep_patch = bool(saved_patch) and (keep_artifacts or not discard_branch)

    # --- Read Participant and Role from README.md ---
    readme = task_dir / "README.md"
    participant = "Claude"
    role = task_id.split("-")[0]
    if readme.is_file():
        participant_from_readme = _read_md_field(readme, "Owner", skip_code_blocks=False) or _read_md_field(
            readme, "Participant", skip_code_blocks=False
        )
        if participant_from_readme:
            participant = participant_from_readme
        role_from_readme = _read_md_field(readme, "Role", skip_code_blocks=False)
        if role_from_readme:
            role = role_from_readme

    # --- Step 1: Regenerate status.md (amnesia guarantee) ---
    status_file = task_dir / "status.md"
    fresh_status = _generate_status_md(task_id, participant, role)
    if keep_patch:
        fresh_status = _status_naming_saved_patch(fresh_status, saved_patch)
    if kept_branch is not None:
        # The wake-owned section the worktree stage reads for a task with no
        # Block Record: 'branch' attaches the existing feature branch.
        fresh_status += "\n## Resume Mode\nbranch\n"
    _write_or_raise_io(status_file, fresh_status)

    # --- Step 1b: the operator released the task: close its open block on
    # the blocked ledger as one a human had to clear (best-effort). ---
    _close_task_block(ctx, project, task_id, _BLOCK_CLASS_HUMAN, "reset")

    # --- Step 2: Clear artifacts/ and task logs/ ---
    # A saved patch (artifacts/block-evidence/dirty*.patch with its lists and
    # hashes) survives unless the operator discards it with --discard-branch.
    task_logs_dir = task_dir / "logs"

    # The journal of a plan run that stopped before its receipt is the only
    # list of the tickets it wrote; the next plan of the version reads it to
    # replace them, so it survives the reset as well.
    if not keep_artifacts:
        journals = _unfinished_run_journals(artifacts_dir)
        if keep_patch:
            _clear_directory_contents(artifacts_dir, keep=(_BLOCK_EVIDENCE_DIR_NAME, *journals))
            _clear_directory_contents(evidence_dir, keep=saved_patch)
        else:
            _clear_directory_contents(artifacts_dir, keep=journals)
        _report_saved_patch(saved_patch, kept=keep_patch)

    if kept_branch is None:
        _clear_directory_contents(task_logs_dir)
    else:
        # The progress log is the resume evidence that goes with the kept branch.
        _clear_directory_contents(task_logs_dir, keep=(_PROGRESS_LOG_NAME,))
        _append_progress_log_reset_line(task_logs_dir, feature_branch, kept_branch)

    # --- Step 3: Flip queue marker to [ ] ---
    marker_file = _get_marker_file(project_root, "task", task_dir)
    marker_key = _get_item_key_in_marker("task", task_dir)
    set_marker(marker_file, marker_key, " ")

    # --- Step 4: Dev tree operations (feature branch + worktree prune) ---
    # dev_tree, branch_prefix and feature_branch were resolved earlier for
    # stale-worktree detection; reuse them rather than reading the cfg again.
    # An unmerged branch is kept here (its tip and count printed) unless the
    # operator passed discard_branch.
    if dev_tree is not None and dev_tree.is_dir():
        _git_delete_feature_branch(dev_tree, feature_branch, branch_prefix, discard_unmerged=discard_branch)
        _git_worktree_prune(dev_tree)

    # --- Step 5: Log to ops reset record ---
    _append_reset_log(kanban_root, task_id)


def _reset_intake_item(
    item_path: Path,
    current_status: str,
    backlog_file: Path,
    item_key: str,
) -> None:
    """Reset an intake item (bug/priority) to 'open' status.

    Warns to stderr (via print) when current_status is 'running' but proceeds
    anyway.  Sets ## Status to 'open' atomically, then flips the backlog marker
    to [ ] using item_key.

    Args:
        item_path:      Path to the intake .md file.
        current_status: Current ## Status value.
        backlog_file:   Path to the backlog .md file for marker flip.
        item_key:       Key as it appears in the backlog file.

    Raises:
        OpsError: If the ## Status heading is absent.
        IoError:  If the atomic write fails.
    """
    _reset_intake_item_status_only(item_path, current_status)
    set_marker(backlog_file, item_key, " ", ignore_case=True)


def _reset_intake_item_status_only(item_path: Path, current_status: str) -> None:
    """Reset an intake item's ## Status to 'open' without touching any marker file.

    A file with no ## Status section gets one (:func:`_write_intake_status`).
    A ``## Fixed In`` section that holds a version has its body emptied in
    the same write, its heading kept: an open item has no release that fixed
    it, and the release that closes it again stamps its own version there.
    A file with no value there gets no such section, and every other section
    is left as it was.

    Args:
        item_path:      Path to the intake .md file.
        current_status: Current ## Status value (for the running-state warning).

    Raises:
        OpsError: If the file cannot be read.
        IoError:  If the atomic write fails.
    """
    if current_status == "running":
        import sys as _sys

        print(
            f"WARNING: intake item has ## Status: running (bundle RC may be in flight).\n"
            f"  Resetting now may cause double-handling on the next discovery idle tick.\n"
            f"  Proceeding with reset anyway.",
            file=_sys.stderr,
        )

    updates = {"Status": "open"}
    if _read_md_field(item_path, "Fixed In"):
        updates["Fixed In"] = ""
    _write_intake_status(item_path, updates, "reset_item")


def _write_requirement_reset(item_path: Path, current_status: str) -> None:
    """Set ## Status to 'open' and ## PM Task to 'none' in a requirement file atomically.

    Implements the fresh-decompose reset recipe for requirements: the status
    is reopened and the recorded PM task reference is cleared so discovery
    mints a new decompose ticket on the next tick.  pm_backlog.md is never
    touched by this function.

    Both bodies are written through the shared section writer
    (``task_status.replace_section`` inside ``rewrite_status_file``), as
    :func:`_write_intake_status` writes a bug or priority: only the two
    section bodies change, an empty section is filled in place without
    touching the heading after it, and every heading form a bug or priority
    reset reads (any letter case, extra spaces, a trailing space, an inline
    ``: value``) is accepted.  A file with no ## Status section gets one
    holding ``open`` (:func:`_with_status_section`); a file with no
    ## PM Task section does not gain one.

    Args:
        item_path:      Path to the requirement .md file.
        current_status: Current ## Status value (for the running-state warning).

    A byte that is not UTF-8 in the file is written back as it was
    (:func:`_rewrite_keeping_bytes`).

    Raises:
        OpsError: If the file cannot be read (nothing is written).
        IoError:  If the atomic write fails.
    """
    if current_status == "running":
        import sys as _sys

        print(
            f"WARNING: intake item has ## Status: running (bundle RC may be in flight).\n"
            f"  Resetting now may cause double-handling on the next discovery idle tick.\n"
            f"  Proceeding with reset anyway.",
            file=_sys.stderr,
        )

    def _transform(text: str) -> str:
        # A requirement filed without the heading reads as open to discovery;
        # the reset writes it so the file says so.
        text = _with_status_section(text, "open")
        text = _task_status.replace_section(text, "Status", "open", closed_fences=True)
        # An absent ## PM Task is left absent: discovery reads it as an
        # unrecorded requirement, still selectable.
        if _task_status.read_section(text, "PM Task", closed_fences=True) is not None:
            text = _task_status.replace_section(text, "PM Task", "none", closed_fences=True)
        return text

    _rewrite_keeping_bytes(item_path, _transform, {"Status": "open"}, "reset_item")


def _reset_requirement_extras(
    kanban_root: Path,
    project: str,
    pm_task_id: str,
) -> None:
    """Clear the PM materializer's idempotence hash-marker for a requirement.

    Finds the PM task folder under <kanban_root>/projects/<project>/tasks/<pm_task_id>/
    and deletes any .materialized.* files in its artifacts/ directory.

    This allows the PM materializer to re-decompose the requirement on the
    next pickup without skipping due to the "already materialized" idempotence
    check.

    Prints informational messages to stdout about the hash-marker deletion.

    Args:
        kanban_root: Absolute path to the kanban root.
        project:     Project name.
        pm_task_id:  PM task ID read from ## PM Task in the requirements file.
    """
    pm_task_dir = kanban_root / "projects" / project / "tasks" / pm_task_id
    pm_artifacts = pm_task_dir / "artifacts"
    if not pm_artifacts.is_dir():
        print(
            f"hash-marker: PM task artifacts dir not found: {pm_artifacts}\n"
            f"  (PM may not have run yet, or task folder was already cleared)"
        )
        return
    cleared_count = 0
    for marker in pm_artifacts.glob(".materialized.*"):
        if marker.is_file():
            try:
                marker.unlink()
                print(f"hash-marker: deleted '{marker.name}' from {pm_artifacts}")
                cleared_count += 1
            except OSError:
                pass
    if cleared_count == 0:
        print(f"hash-marker: no .materialized.* marker found in {pm_artifacts} (already absent)")


def _generate_status_md(task_id: str, participant: str, role: str) -> str:
    """Return a freshly-generated status.md content string (State=BACKLOG).

    This is the amnesia guarantee: template regeneration, not surgical edit.
    Mirrors the _reset_generate_status_md bash function in lib/reset.sh.

    Args:
        task_id:     Full task ID (e.g. CODER-20260607-001-slug).
        participant: Task owner/participant name.
        role:        Agent role (e.g. CODER, PM, WRITER).

    Returns:
        A UTF-8 string suitable for writing to status.md.
    """
    return (
        f"# Status\n"
        f"\n"
        f"## Task\n"
        f"{task_id}\n"
        f"\n"
        f"## Participant\n"
        f"{participant}\n"
        f"\n"
        f"## Role\n"
        f"{role}\n"
        f"\n"
        f"## State\n"
        f"BACKLOG\n"
        f"\n"
        f"## Summary\n"
        f"Task created by PM Agent. Waiting for {participant} to pull from backlog and begin work.\n"
        f"\n"
        f"## Artifacts\n"
        f"none\n"
        f"\n"
        f"## Blockers\n"
        f"none\n"
        f"\n"
        f"## Needs Human\n"
        f"no\n"
        f"\n"
        f"## Next Recommended Step\n"
        f"{participant} should read task README.md and begin work. Move to WORKING when starting.\n"
        f"\n"
        f"## Instruction Conflicts\n"
        f"none\n"
    )


def _clear_directory_contents(directory: Path, keep: tuple[str, ...] = ()) -> None:
    """Remove all contents of directory (files, links and subdirectories).

    A link is removed itself and never followed, whatever it points at (a
    folder, a file, or nothing): what it points at is left as it was.  A real
    subdirectory is removed with everything in it.  An entry that cannot be
    removed is one stderr warning naming it, and the rest are still cleared.

    Idempotent: no error if directory is absent or already empty.

    Args:
        directory: Path to the directory to clear.
        keep:      Entry names left in place (e.g. ``("progress.log",)``).
    """
    if not directory.is_dir():
        return
    for entry in directory.iterdir():
        if entry.name in keep:
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except OSError as exc:
            print(f"WARNING: could not remove {entry} ({exc}); it is left in place", file=sys.stderr)


def _unfinished_run_journals(artifacts_dir: Path) -> tuple[str, ...]:
    """Names of the plan-run journals in *artifacts_dir* whose run never finished.

    The materializer writes ``.materializing.<plan hash>`` before a plan's first
    ticket folder and removes it after the receipt ``.materialized.<plan hash>``;
    a journal with no receipt of the same hash beside it belongs to a run that
    stopped part way. A journal beside its receipt, and a ``.tmp`` journal still
    being written, are not listed.
    """
    if not artifacts_dir.is_dir():
        return ()
    prefix = ".materializing."
    return tuple(
        sorted(
            entry.name
            for entry in artifacts_dir.iterdir()
            if entry.name.startswith(prefix)
            and not entry.name.endswith(".tmp")
            and entry.is_file()
            and not (artifacts_dir / f".materialized.{entry.name[len(prefix):]}").exists()
        )
    )


_PROGRESS_LOG_NAME = "progress.log"

# The folder of a task's artifacts/ where OVERWATCH (and a forced reset) save
# a worktree's uncommitted changes as a patch.
_BLOCK_EVIDENCE_DIR_NAME = "block-evidence"


def _saved_patch_files(evidence_dir: Path) -> tuple[str, ...]:
    """Names of the files of every saved patch of uncommitted work in *evidence_dir*, oldest save first.

    A save writes ``dirty.patch``, ``untracked.txt`` and ``dirty.patch.sha256``;
    a later save into the same folder numbers its files (``dirty-2.patch``,
    ``untracked-2.txt``, ``dirty-2.patch.sha256``), so the names are matched
    by pattern.  Empty when the folder is absent or holds none.
    """
    import fnmatch as _fnmatch

    from pgai_agent_kanban.overwatch.block_gate import DIRTY_PATCH_NAME, UNTRACKED_LIST_NAME

    patterns = []
    for name in (DIRTY_PATCH_NAME, UNTRACKED_LIST_NAME):
        stem, _dot, ext = name.partition(".")
        patterns.append(f"{stem}*.{ext}*")
    try:
        entries = [e for e in evidence_dir.iterdir() if e.is_file() and not e.is_symlink()]
    except OSError:
        return ()
    names = (e.name for e in entries if any(_fnmatch.fnmatchcase(e.name, p) for p in patterns))
    # Shorter first puts each save before the numbered ones that came after it.
    return tuple(sorted(names, key=lambda n: (len(n), n)))


def _saved_patch_paths(saved: tuple[str, ...]) -> list[str]:
    """The task-folder-relative path of each patch among *saved* (its lists and hashes left out)."""
    return [f"artifacts/{_BLOCK_EVIDENCE_DIR_NAME}/{name}" for name in saved if name.endswith(".patch")]


def _status_naming_saved_patch(status_text: str, saved: tuple[str, ...]) -> str:
    """*status_text* with one line under ``## Next Recommended Step`` naming each kept patch."""
    patches = ", ".join(_saved_patch_paths(saved)) or f"artifacts/{_BLOCK_EVIDENCE_DIR_NAME}/"
    line = (
        f"The reset kept the uncommitted work an earlier attempt saved: {patches} (the matching untracked*.txt "
        f"lists the files it adds). Apply it with git apply in the task worktree, keep what belongs to the task, "
        f"and commit it.\n"
    )
    heading = "## Next Recommended Step\n"
    at = status_text.find(heading)
    if at < 0:
        return status_text + f"\n{heading}{line}"
    end = status_text.find("\n\n", at + len(heading))
    end = len(status_text) if end < 0 else end + 1
    return status_text[:end] + line + status_text[end:]


def _report_saved_patch(saved: tuple[str, ...], *, kept: bool) -> None:
    """Print one stderr line naming the saved patches the reset kept or deleted; nothing when there are none."""
    import sys as _sys

    patches = _saved_patch_paths(saved)
    if not patches:
        return
    names = ", ".join(patches)
    if kept:
        print(
            f"reset: keeping the saved patch of uncommitted work {names}: no other copy of that work exists. "
            f"The next session re-applies it; re-run the reset with --discard-branch to delete it.",
            file=_sys.stderr,
        )
    else:
        print(
            f"reset: deleting the saved patch of uncommitted work {names} with the rest of artifacts/ "
            f"(--discard-branch).",
            file=_sys.stderr,
        )


def _append_progress_log_reset_line(task_logs_dir: Path, feature_branch: str, kept: tuple[int, str]) -> None:
    """Append one line to the task's logs/progress.log recording a kept branch.

    The line tells the next dispatch's agent the reset kept its committed
    work: the branch, its tip, and how many commits only it holds.  Creates
    the log when absent.  Best-effort: a write failure does not abort the
    reset (the branch and the ``## Resume Mode`` section carry the resume).

    Args:
        task_logs_dir:  The task's logs/ directory.
        feature_branch: The kept feature branch.
        kept:           ``(count, short_tip)`` from :func:`_unmerged_branch_commits`.
    """
    import datetime as _dt

    count, tip = kept
    ts = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        task_logs_dir.mkdir(parents=True, exist_ok=True)
        with (task_logs_dir / _PROGRESS_LOG_NAME).open("a", encoding="utf-8") as fh:
            fh.write(
                f"{ts} reset by operator: feature branch {feature_branch} kept at {tip} "
                f"({_commit_count_phrase(count)} not on any other branch); "
                f"the next dispatch resumes from it\n"
            )
    except OSError:
        pass  # Non-fatal: the kept branch and ## Resume Mode still carry the resume.


def _read_project_cfg_value(project_root: Path, section: str, key: str) -> str:
    """Read a single value from project.cfg (INI format) or PROJECT.cfg (legacy).

    Tries project.cfg first, then PROJECT.cfg; the first file holding a
    non-empty value wins.  Returns '' when neither file exists, neither can
    be parsed as INI, or the key is absent or empty.

    Args:
        project_root: Absolute path to the project root.
        section:      INI section name (e.g. "project").
        key:          Key name within the section (e.g. "dev_tree_path").

    Returns:
        The value with surrounding whitespace and double quotes (the bash
        convention) stripped, or '' when not found.
    """
    for cfg_name in ("project.cfg", "PROJECT.cfg"):
        value = ini.get_value(project_root / cfg_name, section, key).strip('"')
        if value:
            return value
    return ""


def _read_dev_tree_path(project_root: Path) -> Path | None:
    """Return the repository the wake makes this project's worktrees in, or None.

    The documented dev_tree_path chain (:func:`pgai_agent_kanban.lib.dev_tree.resolve_dev_tree`):
    the project's own value, else ``PGAI_DEV_TREE_PATH``, else kanban.cfg
    ``[paths] dev_tree_path``.

    Args:
        project_root: Absolute path to the project root.

    Returns:
        The dev tree, or None when no tier names one.
    """
    val = _dev_tree.resolve_dev_tree(_dev_tree.kanban_root_of(project_root), project_root)
    return Path(val) if val else None


def _commit_count_phrase(count: int) -> str:
    """Return "1 commit", "N commits", or, for a negative (unknown) count,
    "an unknown number of commits" -- the count as reset messages print it."""
    if count < 0:
        return "an unknown number of commits"
    return f"{count} commit" if count == 1 else f"{count} commits"


def _unmerged_branch_commits(dev_tree: Path, branch: str) -> tuple[int, str] | None:
    """Return ``(count, short_tip)`` for the commits only *branch* holds, or None.

    A commit counts when no other local branch, no tag and no remote-tracking
    ref reaches it: deleting the branch would leave exactly those commits
    dangling.  This is wider than ``git branch -d``'s merged-into-HEAD test on
    purpose -- a feature branch already merged into the RC branch while the
    dev tree is parked elsewhere holds nothing that a delete loses.  The dev
    tree's HEAD never counts as a holder: a detached HEAD is a position the
    next checkout moves, not a ref that keeps commits, and a HEAD on another
    branch is already covered by that branch.

    Returns None when git is not on PATH, the branch does not exist, or every
    commit on it is reachable from elsewhere.  When the branch exists but the
    count cannot be computed, returns ``(-1, short_tip)``: the caller treats
    an unknown count as work to keep rather than guess it is safe to delete.

    The ``unmerged_branch_commits`` CLI verb prints this result for bash
    callers: the wake's stale-active sweep keeps the branch of an orphaned
    task by the same test the operator reset applies.

    Args:
        dev_tree: Absolute path to the git repository.
        branch:   Local branch name (without ``refs/heads/``).
    """
    import subprocess as _sp

    if shutil.which("git") is None:
        return None
    git = ["git", "-C", str(dev_tree)]
    tip = _sp.run(
        [*git, "rev-parse", "--short", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
    )
    if tip.returncode != 0 or not tip.stdout.strip():
        return None
    short_tip = tip.stdout.strip()

    walk = [*git, "rev-list", "--count", f"refs/heads/{branch}", "--not"]
    walk += [f"--exclude={branch}", "--branches", "--tags", "--remotes"]
    r = _sp.run(walk, capture_output=True, text=True)
    try:
        count = int(r.stdout.strip()) if r.returncode == 0 else -1
    except ValueError:
        count = -1
    if count == 0:
        return None
    return count, short_tip


#: Task ID prefixes whose worktree is on a feature branch by design; another
#: role's worktree (a TESTER's) is detached by design and never gets a branch.
_FEATURE_BRANCH_ROLES = ("CODER-", "WRITER-")


class DetachedCommitsNotKept(OpsError):
    """Commits only a worktree's detached HEAD reaches could not be put on a branch."""


@dataclasses.dataclass(frozen=True)
class KeptDetachedCommits:
    """Commits only a worktree's detached HEAD reached, and the branch they were put on.

    ``branch`` is empty when they were discarded (``discard``).
    """

    branch: str
    count: int
    tip: str

    def line(self, worktree: Path | str) -> str:
        """One line naming the branch, the count and the tip."""
        if not self.branch:
            return (
                f"discarding {_commit_count_phrase(self.count)} at {self.tip} that only the detached HEAD of "
                f"{worktree} reaches (--discard-branch)"
            )
        return (
            f"{_commit_count_phrase(self.count)} only the detached HEAD of {worktree} reached "
            f"put on branch {self.branch} at {self.tip}"
        )


def _keep_detached_commits(worktree: Path, branch: str, *, discard: bool = False) -> KeptDetachedCommits | None:
    """Put the commits only *worktree*'s detached HEAD reaches on the task's branch *branch*.

    A session can commit with its worktree on no branch; removing the
    worktree, or judging the task by its feature branch alone, then loses
    those commits. When the worktree's HEAD is detached and reaches commits
    that no branch, tag or remote-tracking ref holds
    (:func:`~pgai_agent_kanban.overwatch.worktree_residue.unique_commits`):

    - *branch* absent, or its tip an ancestor of that HEAD: *branch* is
      created at, or moved forward to, that HEAD;
    - the two diverged (or *branch* cannot be moved): *branch* stays, and
      the commits go on ``<branch>-detached-<short hash>``.

    With *discard* nothing is put on a branch; the result counts the
    commits the caller is about to discard.

    Costs one ``git symbolic-ref`` when the worktree is on a branch and
    nothing when *worktree* is not a folder; the commit walk runs for a
    detached HEAD only.

    Returns:
        None when there is nothing to keep (no worktree, a folder git does
        not read as a worktree, HEAD on a branch, or every commit HEAD
        reaches is held by a ref), else what was kept.

    Raises:
        DetachedCommitsNotKept: such commits exist, or git cannot tell, and
            they were not put on a branch (no branch name, or git refused).
    """
    import subprocess as _sp

    from pgai_agent_kanban.overwatch import worktree_residue as _residue

    if shutil.which("git") is None or worktree.is_symlink() or not worktree.is_dir():
        return None
    git = ["git", "-C", str(worktree)]
    if _sp.run([*git, "symbolic-ref", "-q", "HEAD"], capture_output=True).returncode == 0:
        return None
    entries = _residue.list_worktrees(worktree)
    here = worktree.resolve()
    if entries is None:
        top = _sp.run([*git, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != here:
            return None  # not a worktree git can read (residue of a stopped create): no commit lives in it
        raise DetachedCommitsNotKept(f"git cannot list the worktrees of {worktree}, so its commits cannot be checked")
    entry = next((e for e in entries if e.path.resolve() == here), None)
    if entry is None or entry.branch or not entry.head:
        return None
    shas = _residue.unique_commits(worktree, entry)
    if shas is None:
        raise DetachedCommitsNotKept(f"git cannot read the commits the detached HEAD of {worktree} reaches")
    if not shas:
        return None
    short = _sp.run([*git, "rev-parse", "--short", entry.head], capture_output=True, text=True).stdout.strip()
    short = short or entry.head[:12]
    if discard:
        return KeptDetachedCommits("", len(shas), short)
    if not branch:
        raise DetachedCommitsNotKept(
            f"{_commit_count_phrase(len(shas))} only the detached HEAD of {worktree} reaches "
            f"have no branch name to go on"
        )
    targets = [f"{branch}-detached-{short}"]
    current = _sp.run(
        [*git, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], capture_output=True, text=True
    )
    tip = current.stdout.strip()
    if not tip or _sp.run([*git, "merge-base", "--is-ancestor", tip, entry.head], capture_output=True).returncode == 0:
        targets.insert(0, branch)
    for target in targets:
        if _sp.run([*git, "branch", "-f", target, entry.head], capture_output=True).returncode == 0:
            return KeptDetachedCommits(target, len(shas), short)
    raise DetachedCommitsNotKept(
        f"git refused to put the {_commit_count_phrase(len(shas))} only the detached HEAD of {worktree} reaches "
        f"on {' or '.join(targets)}"
    )


def _keep_detached_commits_for_reset(task_id: str, wt_path: str, feature_branch: str, discard: bool) -> None:
    """Before the forced cleanup removes *wt_path*: put the commits only its detached HEAD reaches on a branch.

    Prints one stderr line naming the branch, the count and the tip, or,
    with *discard* (``--discard-branch``), the number of commits discarded.
    A worktree on a branch, or a task of a role other than CODER and WRITER
    (a TESTER's worktree is detached by design), is left as it is.

    Raises:
        OpsError: ``reset.detached_commits_not_kept`` -- such commits exist,
            or git cannot tell, and they were not put on a branch. Nothing
            has been removed.
    """
    import sys as _sys

    if not task_id.startswith(_FEATURE_BRANCH_ROLES):
        return
    try:
        kept = _keep_detached_commits(Path(wt_path), feature_branch, discard=discard)
    except DetachedCommitsNotKept as exc:
        # BLOCK-WORTHY (docs/blocking-site-census.md): removing the worktree
        # now would leave commits no ref holds to be garbage-collected.
        # Raised before the worktree, its registration or the task changes.
        # CENSUS-ANCHOR: write-reset-detached-commits-not-kept-01
        raise OpsError(
            format_error_contract(
                "reset.detached_commits_not_kept",
                f"reset: [worktree cleanup] REFUSED for task {task_id!r} — {exc}. Nothing was removed and the "
                f"task was not reset.",
                f"git -C {shlex.quote(wt_path)} branch {shlex.quote(feature_branch + '-kept')} HEAD",
            )
        ) from exc
    if kept is not None:
        print(f"reset: [worktree cleanup] {kept.line(wt_path)}", file=_sys.stderr)


def _git_delete_feature_branch(
    dev_tree: Path,
    feature_branch: str,
    branch_prefix: str = "",
    discard_unmerged: bool = False,
) -> str:
    """Delete a feature branch from the dev tree, keeping unmerged work by default.

    A branch whose every commit is reachable from another branch, a tag or a
    remote-tracking ref is deleted: ``-d`` first, then
    ``-D`` (nothing is lost either way).  A branch holding commits nothing
    else reaches (:func:`_unmerged_branch_commits`) is kept, and one stderr
    line names its tip and commit count -- unless *discard_unmerged* is set,
    in which case it is force-deleted with a warning that reads "discarding
    N commits at <hash>".

    Every outcome is non-fatal: a failed delete warns and the reset proceeds.
    A missing git binary is checked before the first git invocation, so a
    reset on a gitless host degrades to a warning (the branch, if any, is left
    in place for an operator with git to clean up later) instead of an
    unhandled FileNotFoundError aborting the whole reset.

    Args:
        dev_tree:         Absolute path to the git repository.
        feature_branch:   Branch name to delete (e.g. "feature/CODER-...").
        branch_prefix:    The project's configured branch_prefix (e.g. "ai_"),
                          or "" for an unprefixed project. Passed through to
                          _warn_if_merged so its RC-branch scan looks for
                          <branch_prefix>rc/* rather than a bare "rc/*" that
                          would never match on a prefixed project.
        discard_unmerged: When True, a branch holding unmerged commits is
                          force-deleted (reset.sh's ``--discard-branch``)
                          instead of kept.

    Returns:
        ``"absent"`` (no such branch), ``"kept"`` (unmerged work kept),
        ``"deleted"``, ``"failed"`` (git refused the delete) or ``"no-git"``.
    """
    import subprocess as _sp
    import sys as _sys

    if shutil.which("git") is None:
        print(
            f"WARNING: git binary not found on PATH; skipping feature branch "
            f"cleanup for '{feature_branch}' (dev tree: {dev_tree}).",
            file=_sys.stderr,
        )
        return "no-git"

    # Check if branch exists.
    check = _sp.run(
        ["git", "-C", str(dev_tree), "rev-parse", "--verify", f"refs/heads/{feature_branch}"],
        capture_output=True,
    )
    if check.returncode != 0:
        return "absent"  # Branch does not exist; nothing to do.

    unmerged = _unmerged_branch_commits(dev_tree, feature_branch)
    if unmerged is not None and not discard_unmerged:
        count, tip = unmerged
        print(
            f"reset: keeping feature branch '{feature_branch}': it holds "
            f"{_commit_count_phrase(count)} at {tip} that no other branch has. "
            f"The task resumes from this branch on its next dispatch; re-run the "
            f"reset with --discard-branch to delete it instead.",
            file=_sys.stderr,
        )
        return "kept"

    # Check if branch is merged into any RC branch before deleting.
    _warn_if_merged(dev_tree, feature_branch, branch_prefix)

    # Try safe delete first.
    r = _sp.run(
        ["git", "-C", str(dev_tree), "branch", "-d", feature_branch],
        capture_output=True,
    )
    if r.returncode == 0:
        return "deleted"

    # Fall back to force-delete with a warning naming what it costs.
    if unmerged is None:
        print(
            f"WARNING: feature branch '{feature_branch}' is not merged into the "
            f"dev tree's HEAD, but every commit on it is on another branch; "
            f"deleting it with -D.",
            file=_sys.stderr,
        )
    else:
        count, tip = unmerged
        print(
            f"WARNING: feature branch '{feature_branch}' is not fully merged; "
            f"discarding {_commit_count_phrase(count)} at {tip} (--discard-branch).",
            file=_sys.stderr,
        )
    forced = _sp.run(
        ["git", "-C", str(dev_tree), "branch", "-D", feature_branch],
        capture_output=True,
        text=True,
    )
    if forced.returncode == 0:
        return "deleted"
    print(
        f"WARNING: could not delete feature branch '{feature_branch}': "
        f"{forced.stderr.strip() or 'git branch -D failed'}; the branch is left in place.",
        file=_sys.stderr,
    )
    return "failed"


def _warn_if_merged(dev_tree: Path, feature_branch: str, branch_prefix: str = "") -> None:
    """Print a warning to stderr if feature_branch is already merged into an RC branch.

    Non-fatal: warns and returns regardless.

    Args:
        dev_tree:       Absolute path to the git repository.
        feature_branch: Branch name to check.
        branch_prefix:  The project's configured branch_prefix (e.g. "ai_"),
                        or "" for an unprefixed project. RC branches are
                        scanned as <branch_prefix>rc/* so this warning still
                        fires on a prefixed project, where the RC branch is
                        named "ai_rc/vX.Y.Z", never bare "rc/vX.Y.Z".
    """
    import subprocess as _sp
    import sys as _sys

    # List all RC branches.
    r = _sp.run(
        ["git", "-C", str(dev_tree), "branch", "--list", f"{branch_prefix}rc/*"],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return

    for line in r.stdout.splitlines():
        candidate = line.strip().lstrip("* ").strip()
        if not candidate:
            continue
        is_ancestor = _sp.run(
            [
                "git",
                "-C",
                str(dev_tree),
                "merge-base",
                "--is-ancestor",
                f"refs/heads/{feature_branch}",
                f"refs/heads/{candidate}",
            ],
            capture_output=True,
        )
        if is_ancestor.returncode == 0:
            print(
                f"WARNING: feature branch '{feature_branch}' is already merged into "
                f"'{candidate}'.\n"
                f"  Re-running this task will produce a second merge commit on that branch.\n"
                f"  Proceeding with reset anyway.",
                file=_sys.stderr,
            )
            return


def _git_worktree_prune(dev_tree: Path) -> None:
    """Run git worktree prune on the dev tree, ignoring errors.

    A missing git binary is one more error this ignores: pruning worktree
    registrations is metadata housekeeping, not a step the reset's caller
    depends on to complete successfully, so a gitless host silently skips it
    rather than raising an unhandled FileNotFoundError.

    Args:
        dev_tree: Absolute path to the git repository.
    """
    import subprocess as _sp

    if shutil.which("git") is None:
        return
    _sp.run(
        ["git", "-C", str(dev_tree), "worktree", "prune"],
        capture_output=True,
    )


# ---------------------------------------------------------------------------
# Stale worktree detection
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class StaleWorktreeInfo:
    """Describes the stale-worktree state for a given task.

    Returned by _detect_stale_worktree.  All fields are read-only snapshots;
    the detection function never mutates anything on disk.

    Attributes:
        registration_exists: True when a worktree registration directory
            exists under <dev_tree>/.git/worktrees/<task_id>.
        path_exists:         True when the resolved on-disk worktree directory
            (per the pgai_worktree_path convention) exists on disk.
        worktree_path:       The resolved worktree path string (using the same
            convention as worktree.sh pgai_worktree_path), or None when the
            path could not be determined.
        branch_pinned:       True when the worktree registration's HEAD points
            at the task's feature branch (indicating the branch is checked out
            in the stale worktree and cannot be deleted without cleanup).
            None when registration_exists is False or HEAD could not be read.
    """

    registration_exists: bool
    path_exists: bool
    worktree_path: str | None
    branch_pinned: bool | None


def _worktree_override_base(kanban_root: Path | None = None) -> str:
    """``PGAI_WORKTREE_BASE``, else ``kanban.cfg [paths] worktree_base``, without a trailing ``/``; ``""`` for none.

    kanban.cfg is ``<kanban_root>/kanban.cfg``; with no *kanban_root* it is
    ``$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg``. ``/`` reads as no override.
    The twin of worktree.sh ``_wt_override_base``.
    """
    base = os.environ.get("PGAI_WORKTREE_BASE", "").strip()
    if not base:
        cfg_root: Path | None = Path(kanban_root) if kanban_root is not None else None
        if cfg_root is None:
            try:
                cfg_root = _resolve_kanban_root()
            except RuntimeError:
                cfg_root = None  # PGAI_AGENT_KANBAN_ROOT_PATH unset: no kanban.cfg to read.
        if cfg_root is not None:
            base = (ini.read_line_value(cfg_root / "kanban.cfg", "paths", "worktree_base") or "").strip()
    return "" if base == "/" else base.rstrip("/")


def _worktree_base(project: str, kanban_root: Path | None = None) -> str:
    """Return the directory the wake creates *project*'s task worktrees under.

    The Python twin of worktree.sh ``pgai_worktree_base``, highest
    precedence first:

    1. ``PGAI_WORKTREE_BASE`` when set and not blank -- an override base.
    2. ``kanban.cfg [paths] worktree_base`` when set -- an override base.
       kanban.cfg is ``<kanban_root>/kanban.cfg``; with no *kanban_root* it
       is ``$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg``, the file
       ``pgai_worktree_base`` reads.
       Under either override the base is ``<override>/<project>``, or
       ``<override>`` when *project* is blank.
    3. ``<project folder>/worktrees`` -- the per-project default the wake
       gets from ``PP_project_name``, where ``<project folder>`` is this
       install's temp folder for the project,
       :func:`pgai_agent_kanban.lib.temp_root.project_temp_dir`
       (``<temp root>/projects/<project>``, or ``<project>@<hash>`` when
       another install's project of the same name owns that one). Here the
       project is the one the caller names, so the answer does not depend
       on whether the caller's environment loaded a project config.
    3b. ``<temp root>/worktrees`` when *project* is blank.

    <temp root> is :func:`pgai_agent_kanban.lib.temp_root.resolve_temp_root`
    for the same kanban root (``pgai_temp_dir``'s answer). A base that is
    ``/`` reads as no override, as in bash. Read-only: the directory is not
    created.

    Args:
        project:     Project name the worktrees belong to; blank for none.
        kanban_root: Kanban root whose kanban.cfg tiers 2 and 3 read, or
                     None for the environment's.
    """
    project = (project or "").strip()
    override = _worktree_override_base(kanban_root)
    if override:
        return os.path.join(override, project) if project else override
    temp_root = _temp_root.resolve_temp_root(kanban_root)
    if project:
        return os.path.join(_temp_root.project_temp_dir(temp_root, project, kanban_root), "worktrees")
    return os.path.join(temp_root, "worktrees")


def _registered_worktree_path(dev_tree: Path, task_id: str) -> str | None:
    """The worktree path ``<dev_tree>/.git/worktrees/<task_id>/gitdir`` names, or None when unreadable."""
    try:
        gitdir = (dev_tree / ".git" / "worktrees" / task_id / "gitdir").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return os.path.dirname(gitdir) if gitdir else None


def _legacy_worktree_path(dev_tree: Path, task_id: str, project: str, kanban_root: Path | None) -> str | None:
    """Where an earlier version put the task's worktree, when a directory is there and *dev_tree* registers it.

    The path worktree.sh ``pgai_worktree_legacy_path`` gives: under an
    override base, ``<override>/<task_id>``, the layout before the base was
    separated per project; with no override, when this install's project
    folder is ``<temp root>/projects/<project>@<hash>``,
    ``<temp root>/projects/<project>/worktrees/<task_id>``, where the task's
    worktree was made before a second install with a project of the same
    name got a folder of its own. None when neither applies, there is no
    *project*, no directory there, or the registration of *task_id* in
    *dev_tree* names another path -- another project's or another install's
    worktree of the same task id is never answered.
    """
    project = (project or "").strip()
    if not project:
        return None
    override = _worktree_override_base(kanban_root)
    if override:
        legacy = os.path.join(override, task_id)
    else:
        temp_root = _temp_root.resolve_temp_root(kanban_root)
        plain = os.path.join(temp_root, "projects", project)
        if _temp_root.project_temp_dir(temp_root, project, kanban_root) == plain:
            return None
        legacy = os.path.join(plain, "worktrees", task_id)
    if not os.path.isdir(legacy):
        return None
    registered = _registered_worktree_path(dev_tree, task_id)
    if registered is None or os.path.realpath(registered) != os.path.realpath(legacy):
        return None
    return legacy


def _detect_stale_worktree(
    dev_tree: Path,
    task_id: str,
    branch_prefix: str,
    project: str = "",
    kanban_root: Path | None = None,
) -> StaleWorktreeInfo:
    """Detect whether a stale worktree exists for the given task.

    This function is read-only: it inspects the git repository and filesystem
    but NEVER modifies anything.  Consumption (warn or teardown) is the
    responsibility of the caller.

    Worktree path convention: ``<base>/<task_id>``, where ``<base>`` is
    :func:`_worktree_base` for *project* and *kanban_root* -- the directory
    worktree.sh's ``pgai_worktree_base`` gives the wake for that project
    (``<PGAI_WORKTREE_BASE>/<project>``, else ``<kanban.cfg [paths]
    worktree_base>/<project>``, else ``<project folder>/worktrees``, the
    project folder being ``<temp root>/projects/<project>`` or
    ``<project>@<hash>``). When nothing is there, a worktree an earlier
    version made at ``<override>/<task_id>``, or in
    ``<temp root>/projects/<project>/worktrees`` for an install whose folder
    is now the ``@`` one, and *dev_tree* registers is the one found
    (:func:`_legacy_worktree_path`).

    Registration detection: checks for the presence of the directory
    <dev_tree>/.git/worktrees/<task_id>.  Git creates this directory when a
    worktree is added and removes it when the worktree is properly torn down
    and pruned.  Its presence indicates a registration exists.

    branch_pinned detection: reads <dev_tree>/.git/worktrees/<task_id>/HEAD
    and checks whether it references the task's feature branch.  A branch is
    considered pinned when the HEAD file contains the feature branch ref.

    Args:
        dev_tree:      Absolute path to the canonical dev-tree git repository.
        task_id:       Task folder basename (e.g. CODER-20260607-001-slug).
        branch_prefix: Branch prefix from project.cfg (e.g. 'ai_'), used to
                       construct the expected feature branch name.
        project:       Project the task belongs to (the name reset_item is
                       given); blank selects the shared ``<temp root>/worktrees``.
        kanban_root:   Kanban root whose kanban.cfg is read, or None for the
                       environment's.

    Returns:
        StaleWorktreeInfo with the detection results.
    """
    feature_branch = f"{branch_prefix}feature/{task_id}"

    # --- Resolve the worktree path (mirrors worktree.sh pgai_worktree_existing_path) ---
    worktree_path: str | None = os.path.join(_worktree_base(project, kanban_root), task_id)
    if not os.path.exists(worktree_path):
        worktree_path = _legacy_worktree_path(dev_tree, task_id, project, kanban_root) or worktree_path

    # --- Check on-disk path existence ---
    path_exists = worktree_path is not None and os.path.isdir(worktree_path)

    # --- Check git registration (presence of .git/worktrees/<task_id>/) ---
    git_dir = dev_tree / ".git"
    worktrees_dir = git_dir / "worktrees" / task_id
    registration_exists = worktrees_dir.is_dir()

    # --- Detect branch_pinned (reads HEAD from the registration dir) ---
    branch_pinned: bool | None = None
    if registration_exists:
        head_file = worktrees_dir / "HEAD"
        if head_file.is_file():
            try:
                head_content = head_file.read_text(encoding="utf-8").strip()
                # Typical format: "ref: refs/heads/<branch_name>"
                expected_ref = f"ref: refs/heads/{feature_branch}"
                branch_pinned = head_content == expected_ref
            except OSError:
                branch_pinned = None

    return StaleWorktreeInfo(
        registration_exists=registration_exists,
        path_exists=path_exists,
        worktree_path=worktree_path,
        branch_pinned=branch_pinned,
    )


def _warn_stale_worktree(task_id: str, stale: StaleWorktreeInfo, dev_tree: Path | None = None) -> None:
    """Print the stale-worktree detection summary and removal recipe to stderr.

    Called when a stale worktree is detected and force is False.  The output
    gives the operator enough context to perform manual cleanup, and names the
    three commands in the exact order required to safely remove the registration
    and on-disk path before retrying the reset.

    This function never modifies anything on disk.

    Args:
        task_id: Task folder basename (e.g. CODER-20260607-001-slug).
        stale:   Detection snapshot from _detect_stale_worktree.
        dev_tree: The project dev tree the recipe's git commands run in;
                 None prints ``<dev_tree>`` in its place.
    """
    import sys as _sys

    wt_path = stale.worktree_path or "<path-unknown>"
    git_c = shlex.quote(str(dev_tree)) if dev_tree is not None else "<dev_tree>"

    found_parts = []
    if stale.registration_exists:
        found_parts.append("git worktree registration (.git/worktrees/<task_id>)")
    if stale.path_exists:
        found_parts.append(f"on-disk worktree directory ({wt_path})")
    if stale.branch_pinned:
        found_parts.append("feature branch is checked out in the stale worktree")
    uncommitted = _count_uncommitted_paths(wt_path) if stale.path_exists and stale.worktree_path else None
    if uncommitted:
        found_parts.append(
            f"{_uncommitted_phrase(uncommitted)} in the worktree, which --force saves to "
            f"artifacts/{_BLOCK_EVIDENCE_DIR_NAME}/ before it removes the worktree"
        )
    found_desc = "; ".join(found_parts) if found_parts else "stale worktree state"

    print(
        f"reset: STALE WORKTREE DETECTED for task {task_id!r}\n"
        f"  Found: {found_desc}\n"
        f"  On-disk path: {wt_path}\n"
        f"\n"
        f"  To clear the stale worktree manually, run these three commands:\n"
        f"    git -C {git_c} worktree remove --force --force {wt_path}\n"
        f"    git -C {git_c} worktree prune\n"
        f"    rm -rf {wt_path}\n"
        f"\n"
        f"  Then retry the reset, or re-run with --force to have reset handle"
        f" cleanup automatically.",
        file=_sys.stderr,
    )


def _probe_mount_pin(path: str) -> str | None:
    """Return the blocking mount description if path is itself a mount point, else None.

    Only returns a result when the exact path is listed as a mount point — a
    broader filesystem that merely contains the path is not a pin.  This is the
    critical distinction: we want to know whether the worktree directory IS a
    mount target, not just whether it lives on some mounted filesystem.

    Probes with ``findmnt --mountpoint`` first (exact-match semantics: exits 1
    when the path is not itself a mount point) and falls back to a scan of
    ``/proc/mounts`` (column 2, exact string match) when findmnt is unavailable.
    Never attempts unmounting or any other mutation.

    Args:
        path: Absolute path string to probe.

    Returns:
        A human-readable description of the blocking mount (e.g. the source
        device and filesystem type) if the exact path is an active mount point,
        or None when no such mount is found.
    """
    import subprocess as _sp

    # Tier 1: findmnt --mountpoint <path> exits 0 only when path IS itself a
    # mount point (exact match semantics).  --target matches ANY path under a
    # mount — that is too broad and would fire on /tmp under the root fs.
    try:
        r = _sp.run(
            ["findmnt", "--mountpoint", path, "--output", "SOURCE,TARGET,FSTYPE", "--noheadings"],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
        # returncode != 0: path is not a mount point — return None below.
        return None
    except FileNotFoundError:
        pass  # findmnt not available; fall through to /proc/mounts scan.

    # Tier 2: scan /proc/mounts for an exact match on the mount point column (col 2).
    # /proc/mounts columns: device mountpoint fstype options dump pass
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == path:
                    return f"{parts[0]} on {parts[1]} type {parts[2] if len(parts) > 2 else '?'}"
    except OSError:
        pass  # /proc/mounts not readable; cannot determine mount status.

    return None


def _cleanup_stale_worktree(
    dev_tree: Path,
    task_id: str,
    stale: StaleWorktreeInfo,
    save_to: Path | None,
) -> None:
    """Perform stale-worktree cleanup when --force is given.

    Executes in order: delete a ``<path>.removed`` an earlier stopped run
    left (its content was saved before it was renamed), save the worktree's
    uncommitted changes, rename the worktree folder to ``<path>.removed``
    (git worktree remove --force in place when the rename fails), git
    worktree prune, rm -rf of the on-disk path (if it still exists after the
    git remove), and delete ``<path>.removed``.  The rename is one step, so
    a run stopped at any point leaves either the whole worktree at its path
    or none there, never a half-deleted worktree a later run would save as
    deletions.  A ``<path>.removed`` that cannot be deleted is named in one
    WARNING line and the cleanup goes on; the temp purge removes it later.
    A folder git no longer reads as a worktree holds files nobody saved:
    it is renamed beside itself to ``<path>.leftover-<UTC time>`` with
    nothing in it deleted, and one line names the new place.  Narrates each
    action to stderr before running it.  Raises on unrecoverable failures so
    the caller's amnesia procedure does not run if cleanup is incomplete.
    It deletes no branch: the reset's own Step 4 keeps or deletes the
    task's one feature branch by its exact name.

    Before anything else, probes for an active mount at the path; raises
    MountPinned if one is found (no partial cleanup).

    Args:
        dev_tree: Absolute path to the git repository.
        task_id:  Task folder basename.
        stale:    Detection snapshot from _detect_stale_worktree.
        save_to:  The folder the uncommitted changes are saved in
                  (:func:`_save_uncommitted_changes`), or None to discard
                  them (``--discard-branch``), one line counting them.

    Raises:
        MountPinned: If the on-disk path is an active mount target.
        OpsError:    If the uncommitted changes cannot all be saved
                     (``reset.uncommitted_not_saved``; nothing is removed),
                     if git worktree remove --force fails and the directory
                     still exists, if shutil.rmtree fails, or if the
                     worktree's registration or directory is still present
                     after the remove, prune and rm -rf, or a folder git no
                     longer reads as a worktree cannot be renamed
                     (``reset.worktree_cleanup_incomplete``).
    """
    import subprocess as _sp
    import sys as _sys

    wt_path = stale.worktree_path

    # --- Pre-flight: probe for mount pin before any destructive action ---
    # If the on-disk path is an active mount target, abort immediately so
    # no partial cleanup occurs and the kanban state remains untouched.
    if wt_path is not None and stale.path_exists:
        blocking_mount = _probe_mount_pin(wt_path)
        if blocking_mount is not None:
            raise MountPinned(
                f"reset: [worktree cleanup] ABORTED — on-disk path {wt_path!r}"
                f" is an active mount target.\n"
                f"  Blocking mount: {blocking_mount}\n"
                f"  Unmount it manually, then retry with --force."
            )

    print(
        f"reset: [worktree cleanup] starting stale-worktree removal for task {task_id!r}",
        file=_sys.stderr,
    )

    # --- A worktree an earlier stopped run renamed: it was saved before the rename ---
    removed = f"{wt_path}.removed" if wt_path is not None else None
    if removed is not None and os.path.lexists(removed):
        _delete_removed_worktree(removed)

    # --- Step 0: save what nobody has committed, before anything is removed ---
    renamed = False
    if wt_path is not None and stale.path_exists and not os.path.islink(wt_path):
        readable = _save_uncommitted_changes(task_id, wt_path, save_to)
        # A killed 'git worktree add' leaves git's own lock on the entry,
        # which one --force and prune both refuse; lift it on this path
        # only (a symlink is skipped, so a lock elsewhere is never opened).
        # An entry that is not locked fails the unlock, which is ignored.
        _sp.run(["git", "-C", str(dev_tree), "worktree", "unlock", wt_path], capture_output=True)
        if not readable:
            # Nothing in it was saved, so nothing in it is deleted.
            if _move_leftover_aside(wt_path) is None:
                _require_worktree_gone(dev_tree, task_id, wt_path)
            renamed = True
        else:
            try:
                os.rename(wt_path, removed)
                renamed = True
                print(f"reset: [worktree cleanup] renamed {wt_path} to {removed}", file=_sys.stderr)
            except OSError as exc:
                print(
                    f"reset: [worktree cleanup] could not rename {wt_path} to {removed} ({exc.strerror or exc}); "
                    f"removing it in place",
                    file=_sys.stderr,
                )

    # --- Step 1: git worktree remove --force ---
    if not renamed and (stale.registration_exists or (wt_path is not None and stale.path_exists)):
        if wt_path is not None:
            if not os.path.islink(wt_path) and not stale.path_exists:
                _sp.run(["git", "-C", str(dev_tree), "worktree", "unlock", wt_path], capture_output=True)
            print(
                f"reset: [worktree cleanup] git worktree remove --force {wt_path}",
                file=_sys.stderr,
            )
            r = _sp.run(
                ["git", "-C", str(dev_tree), "worktree", "remove", "--force", wt_path],
                capture_output=True,
                text=True,
            )
            if r.returncode != 0:
                # Check whether the directory is gone despite the non-zero exit.
                import os as _os

                if _os.path.isdir(wt_path):
                    raise OpsError(
                        f"reset: [worktree cleanup] 'git worktree remove --force' failed"
                        f" for {wt_path!r} and the directory still exists.\n"
                        f"  git stderr: {r.stderr.strip() or '(empty)'}\n"
                        f"  Manual cleanup required before retrying."
                    )
                # Non-zero exit but directory is gone (git may exit 1 when the
                # worktree was only partially registered): the prune below
                # drops the registration, and Step 3b checks that it did.
                print(
                    f"reset: [worktree cleanup] git worktree remove exited {r.returncode}"
                    f" but {wt_path!r} is already gone — pruning the registration",
                    file=_sys.stderr,
                )
            else:
                print(
                    f"reset: [worktree cleanup] git worktree remove completed",
                    file=_sys.stderr,
                )
        else:
            print(
                f"reset: [worktree cleanup] git registration exists but path unknown;"
                f" skipping 'git worktree remove' (no path to target)",
                file=_sys.stderr,
            )

    # --- Step 2: git worktree prune ---
    print(
        f"reset: [worktree cleanup] git worktree prune",
        file=_sys.stderr,
    )
    _sp.run(
        ["git", "-C", str(dev_tree), "worktree", "prune"],
        capture_output=True,
    )
    print(
        f"reset: [worktree cleanup] git worktree prune completed",
        file=_sys.stderr,
    )

    # --- Step 3: rm -rf the on-disk path if it still exists ---
    # Mount-pin check was done at pre-flight above; proceed directly to removal.
    if wt_path is not None:
        import os as _os

        if _os.path.isdir(wt_path):
            print(
                f"reset: [worktree cleanup] rm -rf {wt_path}",
                file=_sys.stderr,
            )
            try:
                shutil.rmtree(wt_path)
            except OSError as exc:
                raise OpsError(f"reset: [worktree cleanup] rm -rf {wt_path!r} failed: {exc}") from exc
            print(
                f"reset: [worktree cleanup] rm -rf completed",
                file=_sys.stderr,
            )

    # --- Step 3a: delete the renamed worktree, saved before the rename ---
    if renamed and removed is not None and os.path.lexists(removed):
        _delete_removed_worktree(removed)

    # --- Step 3b: the worktree and its registration are really gone ---
    # A removal git refused, or one aimed at a path the registration does not
    # name, leaves the registration behind; the cleanup is then not done.
    _require_worktree_gone(dev_tree, task_id, wt_path)

    print(
        f"reset: [worktree cleanup] stale worktree cleanup complete for task {task_id!r}",
        file=_sys.stderr,
    )


def _delete_folder_tree(path: str) -> bool:
    """Delete the folder *path* with everything in it; True when nothing is left there.

    Each folder in it, itself included, that lacks read, write or search
    permission for its owner gets them first, so a package cache made
    read-only on purpose is deleted too.  Only folders change mode, never a
    file (a file can be a hard link into a cache outside the folder), and a
    link is deleted, never followed.  What still cannot be deleted (a file
    of another user) is left and the answer is False; never raises.
    """
    import stat as _stat

    def owner_rwx(folder: str) -> None:
        try:
            mode = os.lstat(folder).st_mode
            if _stat.S_ISDIR(mode) and mode & 0o700 != 0o700:
                os.chmod(folder, _stat.S_IMODE(mode) | 0o700)
        except OSError:
            pass  # not ours to change: the delete below leaves it, and the answer says so

    if not os.path.islink(path):
        owner_rwx(path)
        for top, folders, _files in os.walk(path):
            for name in folders:
                owner_rwx(os.path.join(top, name))
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            os.unlink(path)
    return not os.path.lexists(path)


def _delete_removed_worktree(removed: str) -> None:
    """Delete *removed*, a worktree folder the forced cleanup renamed after saving it; one WARNING when it stays."""
    import sys as _sys

    if _delete_folder_tree(removed):
        print(f"reset: [worktree cleanup] deleted {removed}", file=_sys.stderr)
        return
    # Not a stop: what it held was saved before the rename, and the temp
    # purge removes it by its age; the reset goes on.
    print(
        f"reset: [worktree cleanup] WARNING: {removed} could not be deleted completely; "
        f"its content was saved before it was renamed, and cleanup.sh removes it once it is old",
        file=_sys.stderr,
    )


def _move_leftover_aside(wt_path: str) -> str | None:
    """Rename *wt_path* beside itself to ``<path>.leftover-<UTC time>`` and name the new place; None when it fails.

    The time is ``YYYYMMDDTHHMMSSZ``; ``-2``, ``-3`` ... are added when that
    name is taken.  Nothing in the folder changes.  The temp purge removes
    the renamed folder by the worktree age rule.
    """
    import datetime as _dt
    import sys as _sys

    stamp = _dt.datetime.now(_dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    target, number = f"{wt_path}.leftover-{stamp}", 1
    while os.path.lexists(target):
        number += 1
        target = f"{wt_path}.leftover-{stamp}-{number}"
    try:
        os.rename(wt_path, target)
    except OSError as exc:
        print(
            f"reset: [worktree cleanup] could not move {wt_path} aside to {target}: {exc.strerror or exc}",
            file=_sys.stderr,
        )
        return None
    print(
        f"reset: [worktree cleanup] moved {wt_path}, which git does not read as a worktree, aside to {target} "
        f"with nothing in it deleted",
        file=_sys.stderr,
    )
    return target


def _uncommitted_phrase(count: int) -> str:
    """"1 uncommitted path" or "N uncommitted paths"."""
    return f"{count} uncommitted path" if count == 1 else f"{count} uncommitted paths"


def _count_uncommitted_paths(wt_path: str) -> int | None:
    """The number of uncommitted paths the forced cleanup would save from *wt_path*, or None when unreadable."""
    from pgai_agent_kanban.overwatch import block_gate as _block_gate

    if os.path.islink(wt_path) or not os.path.isdir(wt_path):
        return None
    try:
        changes = _block_gate.read_uncommitted_changes(Path(wt_path))
    except _block_gate.GateTriageError:
        return None
    return 0 if changes is None else changes.paths


def _save_uncommitted_changes(task_id: str, wt_path: str, save_to: Path | None) -> bool:
    """Save *wt_path*'s uncommitted changes in *save_to* before the forced cleanup removes the worktree.

    Writes the three files OVERWATCH writes for a dirty worktree
    (``dirty.patch``, ``untracked.txt``, ``dirty.patch.sha256``; a name
    already taken is numbered) and prints the path count and the patch.
    Reads what the completion gate counts as uncommitted: ignored files and
    an untracked virtual environment (only its installed packages, in a
    folder git tracks a file in) are not saved, and a worktree whose
    creation stopped half way (no index) holds nothing to save.  With
    *save_to* None (``--discard-branch``) nothing is written and one line
    counts the paths discarded.  A folder git does not read as a worktree
    (its registration is gone) is named in one line and False is returned:
    the cleanup then moves it aside whole, deleting nothing in it.

    Returns:
        True when git reads *wt_path* as a worktree (its changes are saved,
        discarded, or there are none), False when it does not.

    Raises:
        OpsError: ``reset.uncommitted_not_saved`` -- an untracked file is
            over the save limit or unreadable, a folder is a git repository
            of its own, git cannot read the changes, or they cannot be
            written.  Nothing has been removed.
    """
    import datetime as _dt
    import sys as _sys

    from pgai_agent_kanban.overwatch import block_gate as _block_gate

    worktree = Path(wt_path)
    try:
        changes = _block_gate.read_uncommitted_changes(worktree)
    except _block_gate.NotAWorktree:
        print(
            f"reset: [worktree cleanup] git does not read {wt_path} as a worktree (its registration is gone); "
            f"its files are not saved",
            file=_sys.stderr,
        )
        return False
    except _block_gate.GateTriageError as exc:
        _refuse_unsaved_uncommitted(task_id, wt_path, str(exc), f"git -C {shlex.quote(wt_path)} status")
    if changes is None:
        return True
    if save_to is None:
        print(
            f"reset: [worktree cleanup] discarding {_uncommitted_phrase(changes.paths)} in {wt_path} "
            f"(--discard-branch)",
            file=_sys.stderr,
        )
        return True
    if changes.skipped:
        files = [os.path.join(wt_path, rel) for rel in changes.skipped]
        _refuse_unsaved_uncommitted(
            task_id,
            wt_path,
            f"{', '.join(files)} cannot be saved (over the "
            f"{_block_gate.UNTRACKED_FILE_LIMIT}-byte limit, unreadable, or a git repository of its own); "
            f"move it out of the worktree, "
            f"or re-run the reset with --discard-branch to delete every uncommitted change",
            " && ".join(f'mv -- {shlex.quote(f)} "$HOME"/' for f in files),
        )
    try:
        snap = _block_gate.write_uncommitted_changes(changes, save_to, now=_dt.datetime.now(_dt.UTC))
    except OSError as exc:
        artifacts = save_to.parent
        _refuse_unsaved_uncommitted(
            task_id,
            wt_path,
            f"they cannot be written to {save_to}: {exc}",
            f"chmod u+w -- {shlex.quote(str(artifacts))} && mkdir -p -- {shlex.quote(str(save_to))} "
            f"&& chmod u+w -- {shlex.quote(str(save_to))}",
        )
    print(
        f"reset: [worktree cleanup] saved {_uncommitted_phrase(changes.paths)} from {wt_path} to {snap.patch}",
        file=_sys.stderr,
    )
    return True


def _refuse_unsaved_uncommitted(task_id: str, wt_path: str, reason: str, remedy: str) -> NoReturn:
    """Refuse the forced reset of *task_id*: the uncommitted changes in *wt_path* cannot all be saved."""
    # BLOCK-WORTHY (docs/blocking-site-census.md): removing the worktree now
    # would destroy uncommitted work no other copy holds. Raised before the
    # worktree, its registration or the task changes.
    # CENSUS-ANCHOR: write-reset-uncommitted-not-saved-01
    raise OpsError(
        format_error_contract(
            "reset.uncommitted_not_saved",
            f"reset: [worktree cleanup] REFUSED for task {task_id!r} — the uncommitted changes in {wt_path} "
            f"were not saved: {reason}. Nothing was removed and the task was not reset.",
            remedy,
        )
    )


def _registered_worktree_path(dev_tree: Path, task_id: str) -> str | None:
    """The worktree path ``<dev_tree>/.git/worktrees/<task_id>/gitdir`` names, or None.

    git writes ``<worktree>/.git`` there when it adds the worktree; the
    trailing ``/.git`` is dropped. None when the file is absent, unreadable
    or empty.
    """
    try:
        text = (dev_tree / ".git" / "worktrees" / task_id / "gitdir").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    return text[: -len("/.git")] if text.endswith("/.git") else text


def _require_worktree_gone(dev_tree: Path, task_id: str, wt_path: str | None) -> None:
    """Raise unless the task's worktree registration and on-disk path are both gone.

    Run after the forced cleanup's remove, prune and rm -rf, so a cleanup
    that left the worktree registered (or its directory in place) is
    reported as failed rather than as complete.

    Raises:
        OpsError: naming what is left, with the commands that clear it.
    """
    registration = dev_tree / ".git" / "worktrees" / task_id
    registered = registration.is_dir()
    on_disk = wt_path is not None and os.path.isdir(wt_path)
    if not registered and not on_disk:
        return
    left: list[str] = []
    target = wt_path
    if registered:
        named = _registered_worktree_path(dev_tree, task_id)
        target = named or wt_path
        left.append(f"git registration {registration} (worktree {named or 'path unknown'})")
    if on_disk:
        left.append(f"on-disk directory {wt_path}")
    git_c = shlex.quote(str(dev_tree))
    remedy = f"git -C {git_c} worktree remove --force --force {shlex.quote(target)} && " if target else ""
    remedy += f"git -C {git_c} worktree prune"
    if on_disk:
        remedy += f" && rm -rf {shlex.quote(str(wt_path))}"
    remedy += f" && git -C {git_c} worktree list"
    # BLOCK-WORTHY (docs/blocking-site-census.md): resetting while the task's
    # worktree is still registered would report a cleanup that did not
    # happen and leave the feature branch pinned for the next dispatch.
    # Raised before the reset changes the task.
    # CENSUS-ANCHOR: write-reset-worktree-cleanup-incomplete-01
    raise OpsError(
        format_error_contract(
            "reset.worktree_cleanup_incomplete",
            f"reset: [worktree cleanup] FAILED for task {task_id!r} — still present: "
            f"{'; '.join(left)}. The task was not reset; clear what is left, then re-run the reset.",
            remedy,
        )
    )


def _close_task_block(ctx: OpsContext, project: str, task_id: str, block_class: str, reason_code: str) -> None:
    """Close task *task_id*'s open block on the project's blocked ledger.

    *block_class* is the class of the resolution (``human`` for a reset,
    ``any`` for a close or wontdo).  No open block is a silent no-op.
    Best-effort and never raises -- CENSUS CLASS CONVERT
    (docs/blocking-site-census.md): the status.md write has already landed.
    """
    _task_status.stamp_ledger_block_end(
        ctx.kanban_root,
        project,
        _task_status.task_ledger_source(task_id),
        block_class=block_class,
        reason_code=reason_code,
    )


def _append_reset_log(kanban_root: Path, task_id: str) -> None:
    """Append one line to the operator reset log.

    The log lives at <kanban_root>/logs/reset.log.  This path is outside the
    per-project task logs that agents read, so it is not injected into agent
    prompts.

    Args:
        kanban_root: Absolute path to the kanban root.
        task_id:     Task ID to record in the log.
    """
    import datetime as _dt

    ops_log = kanban_root / "logs" / "reset.log"
    try:
        ops_log.parent.mkdir(parents=True, exist_ok=True)
        ts = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        with ops_log.open("a", encoding="utf-8") as fh:
            fh.write(f"reset: {task_id} reset by operator at {ts}\n")
    except OSError:
        pass  # Non-fatal: log write failure does not abort the reset.


# ---------------------------------------------------------------------------
# Internal state-write helpers (atomic: temp+rename)
# ---------------------------------------------------------------------------


# What a close writes as a task's finalize record. Fixed content, with no pid or
# clock, so a repeated close and the REST and CLI closes leave identical bytes.
_CLOSE_FINALIZE_RECORD = "final_state=DONE\nfinalized_by=close\n"


def _write_close_finalize_record(task_dir: Path) -> None:
    """Write ``<task_dir>/logs/finalize.record`` for a task the operator closed DONE.

    The record is the wake's evidence that a DONE needs no completion gate;
    the wake reads only whether the file exists.  Without it the next wake's
    sweep would gate an operator's close as if an agent had claimed it and
    could turn it back to BLOCKED.  The wake removes the record again before
    it dispatches the task, so a later agent DONE is still gated.

    When it is written: a DONE close of a task with no record, or whose record
    names another final state.  The content is fixed (``final_state=DONE`` and
    ``finalized_by=close``): unlike the wake's own record
    (``task_finalize_record_write`` in wake_reconcile_sweeps.sh) it carries no
    pid and no time, so the same close from close.sh and from the REST route
    leaves the same bytes.

    When it is not written: the record already reads ``final_state=DONE``
    (a repeated close, or a DONE the wake's finalize already recorded), so a
    second close of a task closed DONE writes nothing here.  A write that
    fails is one stderr warning; the close stands.
    """
    record = task_dir / "logs" / "finalize.record"
    try:
        current = record.read_text(encoding="utf-8", errors="replace")
    except OSError:
        current = ""
    if "final_state=DONE" in current.splitlines():
        return
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(record, _CLOSE_FINALIZE_RECORD)
    except OSError as exc:
        print(
            f"close_item: WARNING: finalize record {record} not written ({exc}); "
            "the next wake runs the completion gate over this DONE",
            file=sys.stderr,
        )


def _write_task_terminal_state(status_file: Path, state: str, op: str, *, note: str = "") -> None:
    """Write STATE to ## State, clear ## Blockers and ## Needs Human atomically.

    Used by close_item (DONE) and wontdo_item (WONT-DO).  The sections are
    read and rewritten through ``pgai_agent_kanban.task_status`` — the one
    status.md implementation — in a single atomic write; ## Blockers and
    ## Needs Human are reset only when present, a non-empty *note* is written
    to ## Close Note (created directly after ## State when absent), the
    ``## Block Record`` is removed (a task that ends keeps no record of a
    block that is over), and every other section is preserved byte-for-byte,
    a byte that is not UTF-8 and a CRLF line end included
    (:func:`_rewrite_keeping_bytes`). The note itself is written as valid
    UTF-8: a sequence in it that is not becomes U+FFFD. When every section already holds what would be written
    -- a second close of a closed task -- nothing is written, so the file
    keeps its time and inode.

    Args:
        status_file: Path to the task's status.md.
        state:       New state string to write (e.g. "DONE", "WONT-DO").
        op:          Calling operation name, used in error messages.
        note:        Optional close reason for ## Close Note; empty writes none.

    Raises:
        OpsError: If status.md cannot be read or has no ## State heading.
        IoError:  If the atomic write fails.
    """
    updates = {"State": state}
    if note:
        updates["Close Note"] = _task_status.valid_utf8_text(note)

    def _transform(text: str) -> str:
        if _task_status.read_section(text, "State") is None:
            raise OpsError(f"{op}: no ## State heading found in {status_file}; left untouched")
        text = _task_status.replace_section(text, "State", state)
        for heading, value in (("Blockers", "none"), ("Needs Human", "no")):
            if _task_status.read_section(text, heading) is not None:
                text = _task_status.replace_section(text, heading, value)
        if note:
            text = _task_status.replace_section(text, "Close Note", updates["Close Note"], insert_after="State")
        return _strip_block_record(text)

    text, new_text = _transformed_keeping_bytes(status_file, _transform, updates, op)
    if new_text != text:
        _write_or_raise_io(status_file, new_text)


def _write_intake_close(item_path: Path, state: str, note: str) -> None:
    """Write STATE to ## Status and optionally record NOTE in ## Close Note.

    A missing ## Status section is created (see :func:`_write_intake_status`);
    a missing ## Close Note section is created directly after ## Status.
    The write is one atomic rewrite of the file.

    Args:
        item_path: Path to the intake .md file.
        state:     New status string (one of CLOSED_STATES, e.g. "done", "wont-do").
        note:      Optional close note text.  Empty string means no change
                   to ## Close Note.

    Raises:
        OpsError: If the file cannot be read.
        IoError:  If the atomic write fails.
    """
    updates = {"Status": state}
    if note:
        updates["Close Note"] = note
    _write_intake_status(item_path, updates, "close_item")


def _with_status_section(text: str, value: str) -> str:
    """Return *text* carrying a ``## Status`` section; *text* itself when it has one.

    An absent section is created holding *value*: directly after the
    ``## Title`` section when the file has one, else after the first
    ``# `` heading line (the file title), else at the start
    (``md_fields.set_status_text``).
    """
    if _task_status.read_section(text, "Status", closed_fences=True) is not None:
        return text
    if _task_status.read_section(text, "Title", closed_fences=True) is not None:
        return _task_status.replace_section(text, "Status", value, insert_after="Title", closed_fences=True)
    return _md_set_status_text(text, value)


def _write_intake_status(item_path: Path, updates: dict[str, str], op: str) -> None:
    """Write *updates* (``Status`` first) to an intake file in one atomic rewrite.

    A file with no ``## Status`` section gets one
    (:func:`_with_status_section`), so an item filed without the heading can
    still be closed or reset; a file that has it is written exactly as
    :func:`_set_sections_or_raise` writes it. Any other absent section in
    *updates* is created directly after ## Status. A byte that is not UTF-8
    in the file is written back as it was (:func:`_rewrite_keeping_bytes`);
    a body in *updates* is written as valid UTF-8, a sequence in it that is
    not becoming U+FFFD.

    Raises:
        OpsError: If the file cannot be read (naming *op*).
        IoError:  If the atomic write fails.
    """
    bodies = {heading: _task_status.valid_utf8_text(body) for heading, body in updates.items()}

    def _transform(text: str) -> str:
        text = _with_status_section(text, bodies["Status"])
        for heading, body in bodies.items():
            text = _task_status.replace_section(text, heading, body, insert_after="Status", closed_fences=True)
        return text

    _rewrite_keeping_bytes(item_path, _transform, bodies, op)


def _rewrite_keeping_bytes(target: Path, transform: Callable[[str], str], updates: dict[str, str], op: str) -> None:
    """Rewrite *target* as ``transform(text)`` in one atomic write, keeping bytes that are not UTF-8.

    The writer of an intake file or a task's status.md that an operator or
    a task may have written by hand: the file is read with
    ``surrogateescape`` and written back with it (:func:`_write_or_raise_io`),
    so a byte that is not UTF-8 -- a curly quote pasted from another
    program -- stays exactly as it was instead of stopping the reset, the
    close or the recovery of a canceled release. The text written ends with
    a newline, and keeps the file's line ends, as the status writer's does. *updates* names the sections
    the change writes, for the refusal of one that is absent.

    Raises:
        OpsError: The file cannot be read, or *transform* finds no heading
            it needs (naming *op*); nothing is written.
        IoError:  The atomic write fails; *target* is untouched.
    """
    _old_text, new_text = _transformed_keeping_bytes(target, transform, updates, op)
    _write_or_raise_io(target, new_text)


def _transformed_keeping_bytes(
    target: Path, transform: Callable[[str], str], updates: dict[str, str], op: str
) -> tuple[str, str]:
    """Read *target* as :func:`_rewrite_keeping_bytes` does; return ``(text read, text to write)``.

    Nothing is written. The file is read without translating its line ends:
    *transform* sees it with LF line ends, and the text to write is
    ``transform(text)``, ending with a newline, with each line the change
    kept on the line end the file gave it and each line it added or changed
    on the file's usual one (``task_status.with_line_ends_of``). Both texts
    returned carry the file's own line ends, so equal texts mean the write
    would change nothing. The refusals are :func:`_rewrite_keeping_bytes`'s.
    """
    try:
        with open(target, encoding="utf-8", errors="surrogateescape", newline="") as handle:
            raw = handle.read()
    except OSError as exc:
        raise OpsError(f"{op}: failed to read {target}: {exc}") from exc
    try:
        new_text = transform(_task_status.with_lf_line_ends(raw))
    except _task_status.TaskStatusError as exc:
        _raise_for_task_status_error(exc, target, updates, op)
    if not new_text.endswith("\n"):
        new_text += "\n"
    return raw, _task_status.with_line_ends_of(raw, new_text)


def _set_sections_or_raise(
    target: Path,
    updates: dict[str, str],
    op: str,
    *,
    insert_after: str | None = None,
    closed_fences: bool = False,
) -> None:
    """Call ``task_status.set_sections``, mapping its refusals onto ops errors.

    A failed write becomes ``IoError`` (as every writer in this module
    reports one); a missing heading or unreadable file becomes ``OpsError``
    naming *op*. *closed_fences* is ``set_sections``'s: on for a bug,
    priority or requirement file, whose code samples are never written
    into; off, the default, for a task's status.md.
    """
    try:
        _task_status.set_sections(target, updates, insert_after=insert_after, closed_fences=closed_fences)
    except _task_status.TaskStatusError as exc:
        _raise_for_task_status_error(exc, target, updates, op)


def _raise_for_task_status_error(
    exc: _task_status.TaskStatusError, target: Path, updates: dict[str, str], op: str
) -> NoReturn:
    """Raise the ops error a ``task_status`` refusal of a write to *target* maps to.

    A failed write becomes ``IoError`` (as every writer in this module
    reports one); a missing heading or unreadable file becomes ``OpsError``
    naming *op*.
    """
    if exc.error_key == "task-status.write-failed":
        raise IoError(f"_atomic_write: {exc.message}") from exc
    if exc.error_key == "task-status.missing-section":
        heading = next((h for h in updates if f"'## {h}'" in exc.message), "section")
        raise OpsError(f"{op}: no ## {heading} heading found in {target}; left untouched") from exc
    raise OpsError(f"{op}: {exc.message}") from exc


def _write_or_raise_io(target: Path, content: str) -> None:
    """Replace *target*'s contents atomically, reporting failure as IoError.

    The write itself is the shared ``atomic_write`` (same-directory temp
    file, fsync, ``os.replace``); this wrapper maps its ``OSError`` onto the
    ops layer's ``IoError`` so every writer in this module fails the same
    way. Text read with ``surrogateescape`` is written back byte for byte,
    so a byte that is not UTF-8 in a rewritten file stays as it was.

    Args:
        target:  Destination path.
        content: The new text, written as UTF-8.

    Raises:
        IoError: If the temp-file create, write, or rename step fails.
    """
    try:
        atomic_write(target, content, prefix=".write_tmp_", errors="surrogateescape")
    except OSError as exc:
        raise IoError(f"_atomic_write: failed writing {target}: {exc}") from exc


# ---------------------------------------------------------------------------
# Internal marker-routing helpers
#
# Resolve which queue/backlog file holds an item's line and the key that line
# carries.  The marker write itself is set_marker / remove_marker, below;
# both are operate-if-present: a missing file is a no-op.
# ---------------------------------------------------------------------------


def _get_marker_file(
    project_root: Path,
    item_type: str,
    item_path: Path,
) -> Path:
    """Return the path to the queue/backlog file for the given item.

    Routing (mirrors _op_get_marker_file in operator_ops.sh):
        task        → PROJECT_ROOT/tasks/queues/<agent>_backlog.md
        bug         → PROJECT_ROOT/tasks/queues/bug_backlog.md
        priority    → PROJECT_ROOT/tasks/queues/priority_backlog.md
        requirement → PROJECT_ROOT/tasks/queues/pm_backlog.md

    The agent for a task is derived from the task folder basename:
    AGENT-YYYYMMDD-NNN-slug → agent (lowercased).

    Args:
        project_root: Absolute path to the project root directory.
        item_type:    One of "task", "bug", "priority", "requirement".
        item_path:    Absolute path to the item (directory for tasks, file for intake).

    Returns:
        Path to the marker file (may not exist; callers check existence).
    """
    queues_dir = project_root / "tasks" / "queues"

    if item_type == "task":
        basename = item_path.name
        # ROLE-YYYYMMDD-NNN-slug → ROLE → lowercase
        agent_upper = basename.split("-")[0]
        agent_lower = agent_upper.lower()
        return queues_dir / f"{agent_lower}_backlog.md"
    elif item_type == "bug":
        return queues_dir / "bug_backlog.md"
    elif item_type == "priority":
        return queues_dir / "priority_backlog.md"
    elif item_type == "requirement":
        return queues_dir / "pm_backlog.md"
    else:
        raise OpsError(f"_get_marker_file: unknown item type {item_type!r}")


def _get_item_key_in_marker(item_type: str, item_path: Path) -> str:
    """Return the key as it appears in the queue/backlog file.

    For tasks:   the full task folder basename
    For intake:  the file basename without .md extension

    Args:
        item_type: One of "task", "bug", "priority", "requirement".
        item_path: Absolute path to the item.

    Returns:
        The key string used in the marker file.
    """
    if item_type == "task":
        return item_path.name
    else:
        return item_path.stem


# ---------------------------------------------------------------------------
# Queue-marker helpers (public)
#
# The one implementation of the queue-line marker write, and of the queue
# reads the wake acts on (queue_markers here; scan_queue, parse_scan_rule,
# bracket_marker and CANONICAL_MARKERS in lib/queue_scan, imported above and
# re-exported, so a scan loads no ops module).  A queue line is a
# Markdown list item: leading "- ", the bracketed marker, the item key, and an
# optional description.  Reading is liberal (any spacing around the dash and
# key, any bracket content including the "[]" alias); writing is canonical
# (one of CANONICAL_MARKERS, "[ ]" for pending) and touches nothing on the
# line except the bracket content, so the list prefix and description suffix
# survive byte-for-byte.
# ---------------------------------------------------------------------------

def _canonical_marker(marker: str) -> str:
    """Return the canonical form of *marker*, or raise OpsError.

    Surrounding whitespace is ignored and an empty value reads as the
    pending marker, so "", " " and "[]"-style callers all write "[ ]".
    """
    value = marker.strip() or " "
    if value not in CANONICAL_MARKERS:
        raise OpsError(f"set_marker: marker {marker!r} is not one of the queue markers " "' ', 'W', 'A', 'B', 'x'")
    return value


def _marker_entry_re(item_key: str, ignore_case: bool) -> re.Pattern[str]:
    """Compile the queue-entry pattern for *item_key*.

    Groups: 1 = list prefix up to the opening bracket's left edge ("- "),
    2 = the whitespace and key after the closing bracket.  The key must be
    followed by whitespace or end of line, so "TASK-1" never matches a line
    for "TASK-1-slug".
    """
    flags = re.MULTILINE | (re.IGNORECASE if ignore_case else 0)
    return re.compile(
        rf"^([ \t]*-[ \t]*)\[[^\]\n]*\]([ \t]+{re.escape(item_key)})(?=\s|$)",
        flags,
    )


def _read_queue_text(queue_file: Path, op: str) -> str | None:
    """Return *queue_file*'s text, None when it does not exist.

    A byte that is not UTF-8 is read as a lone surrogate
    (``surrogateescape``), so a queue writer puts it back as it was.

    Raises:
        IoError: The file exists but cannot be read.
    """
    if not queue_file.is_file():
        return None
    try:
        return queue_file.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError as exc:
        raise IoError(f"{op}: cannot read queue file {queue_file}: {exc}") from exc


#: The program name a queue write in this module records in the queue lock.
_QUEUE_LOCK_HOLDER = "pgai_agent_kanban.ops.write"


def queue_lock_path(queue_file: Path | str) -> Path:
    """Return the lock file every read-change-write of *queue_file* holds: ``<queue file>.lock``."""
    return Path(f"{os.fspath(queue_file)}.lock")


@contextlib.contextmanager
def queue_update(queue_file: Path | str, *, holder: str, op: str, task: str = "none") -> Iterator[None]:
    """Hold *queue_file*'s lock from the read to the write of one change to it.

    ``serialized_update`` on :func:`queue_lock_path`: the call waits while
    another writer holds the lock, and the lock file exists only while it is
    held, so two writers changing different entries of one queue file each
    keep their change. The lock is not re-entrant: a holder never calls
    another queue writer on the same file inside the block.

    Raises:
        IoError: The lock file could not be created, opened or locked; the
                 queue file is untouched.
    """
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(serialized_update(queue_lock_path(queue_file), holder=holder, op=op, task=task))
        except OSError as exc:
            raise IoError(f"{op}: cannot lock queue file {queue_file} ({queue_lock_path(queue_file)}): {exc}") from exc
        yield


def _new_file_mode() -> int:
    """Return the mode a plain ``>`` redirection gives a new file under the current umask."""
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def commit_queue_text(path: Path, text: str | None, new_text: str, op: str) -> None:
    """Write *new_text* over *path* atomically, keeping its permission bits.

    The commit half of a queue read-change-write, for a caller holding
    :func:`queue_update` since it read *text* (``None`` when the file did
    not exist). Nothing is written when *new_text* equals *text*. A file
    that does not exist yet is created with the mode a shell redirection
    would give it (the umask default), not ``mkstemp``'s 0600. Text read
    with ``surrogateescape`` (:func:`_read_queue_text`) is written back with
    it, so a byte that is not UTF-8 in the file stays as it was.

    Raises:
        IoError: The write failed; *path* is untouched.
    """
    if new_text == text:
        return
    try:
        atomic_write(path, new_text, prefix=".write_tmp_", errors="surrogateescape", preserve_mode=True)
        if text is None:
            os.chmod(path, _new_file_mode())
    except OSError as exc:
        raise IoError(f"{op}: failed writing queue file {path}: {exc}") from exc


def _rewrite_queue(
    path: Path,
    op: str,
    change: Callable[[str | None], str | None],
    *,
    keep_mode: bool = False,
) -> bool:
    """Rewrite *path* as ``change(current text)``, holding the queue lock for a write.

    *change* gets the file's text (``None`` when it does not exist) and
    returns the new text, or ``None`` when the file holds nothing to change.
    It is first applied to an unlocked read: a result of ``None``, or text
    equal to what was read, is a read alone and returns at once, taking no
    lock and touching nothing beside the file. Otherwise the read and
    *change* are made again holding :func:`queue_update`, so a write
    another holder made in between is kept, and the result is written in
    the same hold. No lock is taken when the file's directory is missing:
    the write's own failure reports it.

    Returns:
        False when *change* returned ``None``; True otherwise.

    Raises:
        IoError: The file cannot be locked, read or written.
    """
    text = _read_queue_text(path, op)
    new_text = change(text)
    if new_text is None:
        return False
    if new_text == text:
        return True
    lock = queue_update(path, holder=_QUEUE_LOCK_HOLDER, op=op)
    with lock if path.parent.is_dir() else contextlib.nullcontext():
        text = _read_queue_text(path, op)
        new_text = change(text)
        if new_text is None:
            return False
        if keep_mode:
            commit_queue_text(path, text, new_text, op)
        elif new_text != text:
            _write_or_raise_io(path, new_text)
    return True


def set_marker(
    queue_file: Path | str,
    item_key: str,
    marker: str,
    *,
    ignore_case: bool = False,
    keep_mode: bool = False,
) -> bool:
    """Rewrite the marker of every queue line for *item_key* to *marker*.

    Matches ``<ws>-<ws>[<anything>]<ws><item_key>`` followed by whitespace or
    end of line; the "[]" alias and any stale bracket content are accepted.
    Only the bracket content changes.  The file is rewritten atomically, and
    only when its bytes would change; that write's read and rename are made
    holding the queue lock (:func:`queue_update`).

    Args:
        queue_file:  Path to the queue or backlog .md file.
        item_key:    The key as it appears on the queue line (task folder
                     name, or intake file stem).
        marker:      One of CANONICAL_MARKERS; "" is read as " ".
        ignore_case: Match *item_key* case-insensitively (intake backlogs).
        keep_mode:   Keep the file's permission bits (the wake's marker
                     write); otherwise the rewritten file has the shared
                     atomic writer's mode.

    Returns:
        True when at least one line for *item_key* exists (whether or not
        its marker already read *marker*); False when the file is missing
        or holds no line for the key.

    Raises:
        OpsError: *marker* is not a queue marker.
        IoError:  The file exists but cannot be read or rewritten.
    """
    target = _canonical_marker(marker)

    def _change(text: str | None) -> str | None:
        if text is None:
            return None
        new_text, count = replace_marker(text, item_key, target, ignore_case=ignore_case)
        return new_text if count else None

    return _rewrite_queue(Path(queue_file), "set_marker", _change, keep_mode=keep_mode)


def replace_marker(
    text: str,
    item_key: str,
    marker: str,
    *,
    ignore_case: bool = False,
) -> tuple[str, int]:
    """Return *text* with every queue line for *item_key* set to *marker*.

    The text-level half of :func:`set_marker`, with the same entry match and
    the same canonical marker, for a caller that commits the result through
    its own atomic writer.

    Returns:
        ``(new_text, lines_matched)``; *new_text* equals *text* when no line
        matched.

    Raises:
        OpsError: *marker* is not a queue marker.
    """
    target = _canonical_marker(marker)
    return _marker_entry_re(item_key, ignore_case).subn(lambda m: f"{m.group(1)}[{target}]{m.group(2)}", text)


def ensure_marker(text: str | None, item_key: str, marker: str) -> str:
    """Return queue-file text whose line for *item_key* carries *marker*.

    The text-level writer behind discovery's backlog-cache flip, for a
    caller that commits the result through its own atomic writer.

    - A line for *item_key* exists: every such line is rewritten by
      :func:`replace_marker` (only the bracket changes).
    - *text* is ``None`` (no file yet): a new cache,
      ``# Backlog Cache`` / ``## Queue`` / ``- [<marker>] <item_key>``.
    - No line, a ``## Queue`` section present: ``- [<marker>] <item_key>``
      is added after the last line of that section, its trailing blank
      lines cut so the entry follows directly; one blank line separates it
      from a heading after the section.  The section is found by
      :func:`task_status.read_section` and bounded where that reader
      bounds it (see :func:`_append_queue_entry`).
    - No line and no ``## Queue``: a ``## Queue`` section holding the entry
      is appended at the end.

    Args:
        text:     Current file contents, or ``None`` when the file is absent.
        item_key: Key as it appears on the queue line (an intake file stem).
        marker:   One of CANONICAL_MARKERS; "" is read as " ".

    Returns:
        The new file contents.

    Raises:
        OpsError: *marker* is not a queue marker.
    """
    target = _canonical_marker(marker)
    entry = f"- [{target}] {item_key}"
    if text is None:
        return f"# Backlog Cache\n\n## Queue\n\n{entry}\n"
    new_text, count = replace_marker(text, item_key, target)
    if count:
        return new_text
    if _task_status.read_section(text, "Queue") is not None:
        return _append_queue_entry(text, entry)
    suffix = "" if text.endswith("\n") else "\n"
    return text + suffix + f"\n## Queue\n\n{entry}\n"


def write_ensure_marker(queue_file: Path | str, item_key: str, marker: str) -> None:
    """Give *item_key*'s line in *queue_file* the marker *marker*, adding the line if needed.

    :func:`ensure_marker` committed in one locked read-change-write
    (:func:`queue_update`): discovery's backlog-cache flip. A missing file
    becomes a new cache; its directory must exist. The file keeps its
    permission bits and is not rewritten when its bytes would not change.

    Raises:
        OpsError: *marker* is not a queue marker.
        IoError:  The file cannot be locked, read or written.
    """
    _rewrite_queue(
        Path(queue_file), "write_ensure_marker", lambda text: ensure_marker(text, item_key, marker), keep_mode=True
    )


def _append_queue_entry(text: str, entry: str) -> str:
    """Return *text* with *entry* on its own line at the end of ``## Queue``.

    The section's bounds are :func:`task_status.section_span`'s -- the ones
    :func:`task_status.read_section` and :func:`task_status.replace_section`
    share -- so this writer carries no section regex of its own.  Everything up to the end of the section's body is kept with its
    trailing whitespace cut, the entry follows on the next line, and a
    heading after the section follows the entry after one blank line.  At
    the end of the file the entry's line is the last line.  The caller has
    already confirmed the section is present.
    """
    span = _task_status.section_span(text, "Queue")
    head = text[: span.body_end].rstrip()
    later = "\n" + text[span.next_heading :] if span.next_heading is not None else ""
    return f"{head}\n{entry}\n{later}"


def queue_markers(
    queue_file: Path | str,
    item_key: str,
    *,
    ignore_case: bool = False,
) -> list[str]:
    """Return the marker of every queue line for *item_key*, in file order.

    Uses the same entry match as :func:`set_marker`.  Each marker is read
    by :func:`bracket_marker`: ``[ ]`` reads " ", the ``[]`` alias reads
    "", and other content reads as written, stripped.

    Returns:
        The markers; ``[]`` when the file is missing or holds no line for
        *item_key*.

    Raises:
        IoError: The file exists but cannot be read.
    """
    text = _read_queue_text(Path(queue_file), "queue_markers")
    if text is None:
        return []
    markers = []
    for m in _marker_entry_re(item_key, ignore_case).finditer(text):
        entry = m.group(0)
        markers.append(bracket_marker(entry[len(m.group(1)) + 1 : len(entry) - len(m.group(2)) - 1]))
    return markers


def remove_marker(
    queue_file: Path | str,
    item_key: str,
    *,
    ignore_case: bool = False,
) -> bool:
    """Delete every queue line for *item_key*, newline included.

    Uses the same entry match as set_marker.  The file is rewritten
    atomically when a line was removed, holding the queue lock
    (:func:`queue_update`) from the read to the write.

    Args:
        queue_file:  Path to the queue or backlog .md file.
        item_key:    The key as it appears on the queue line.
        ignore_case: Match *item_key* case-insensitively (intake backlogs).

    Returns:
        True when a line was removed; False when the file is missing or
        holds no line for the key.

    Raises:
        IoError: The file exists but cannot be read or rewritten.
    """
    entry_re = _marker_entry_re(item_key, ignore_case)
    line_re = re.compile(entry_re.pattern + r"[^\n]*\n?", entry_re.flags)

    def _change(text: str | None) -> str | None:
        if text is None:
            return None
        new_text, count = line_re.subn("", text)
        return new_text if count else None

    return _rewrite_queue(Path(queue_file), "remove_marker", _change)


def queue_entries(
    queue_file: Path | str,
    item_key: str,
    *,
    ignore_case: bool = False,
) -> list[str]:
    """Return every queue line for *item_key*, whole and in file order.

    Uses the same entry match as :func:`set_marker` and
    :func:`remove_marker`, so the lines returned are exactly the lines
    :func:`remove_marker` deletes.  Each line is returned as written —
    marker, list prefix and description untouched — without its line
    ending.

    Returns:
        The lines; ``[]`` when the file is missing or holds no line for
        *item_key*.

    Raises:
        IoError: The file exists but cannot be read.
    """
    text = _read_queue_text(Path(queue_file), "queue_entries")
    if text is None:
        return []
    entry_re = _marker_entry_re(item_key, ignore_case)
    line_re = re.compile(entry_re.pattern + r"[^\n]*", entry_re.flags)
    return [m.group(0).rstrip("\r") for m in line_re.finditer(text)]


def append_queue_lines(queue_file: Path | str, lines: list[str] | tuple[str, ...]) -> int:
    """Append *lines* to the end of *queue_file*, each exactly as given.

    A line already present in the file, byte for byte, is not appended
    again, so re-running a move that was interrupted after this write
    leaves one copy.  A missing file is created holding just the appended
    lines; its directory must exist.  The file is rewritten atomically,
    and only when at least one line is appended, holding the queue lock
    (:func:`queue_update`) from the read to the write.  Markers are written as
    given — this is how a line moves between queue files with its marker
    unchanged.

    Args:
        queue_file: Path to the queue or backlog .md file.
        lines:      Whole queue lines, without line endings.

    Returns:
        The number of lines appended.

    Raises:
        OpsError: A line contains a line break.
        IoError:  The file exists but cannot be read, or cannot be
                  written.
    """
    path = Path(queue_file)
    for line in lines:
        if "\n" in line or "\r" in line:
            raise OpsError(f"append_queue_lines: a queue line must be one line, got {line!r}")
    appended = 0

    def _change(current: str | None) -> str | None:
        nonlocal appended
        text = current or ""
        present = set(text.splitlines())
        new_lines = []
        for line in lines:
            if line not in present:
                new_lines.append(line)
                present.add(line)
        appended = len(new_lines)
        if not new_lines:
            return current
        if text and not text.endswith("\n"):
            text += "\n"
        return text + "".join(f"{line}\n" for line in new_lines)

    _rewrite_queue(path, "append_queue_lines", _change)
    return appended


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _require_dir(path: Path, op: str) -> None:
    """Raise OpsError if path is not an existing directory.

    Args:
        path: Path to validate.
        op:   Operation name for the error message.

    Raises:
        OpsError: If path does not exist or is not a directory.
    """
    if not path.is_dir():
        raise OpsError(f"{op}: path does not exist or is not a directory: {path}")


# ---------------------------------------------------------------------------
# CLI entrypoint (bash delegation shim)
# ---------------------------------------------------------------------------


#: The ops CLI verbs :func:`_cli_main` serves. ``ops/__main__.py`` routes each
#: of them here except ``scan_queue``, which it runs through
#: ``lib.queue_scan.ops_cli_main`` (same output and exit status) so a scan
#: loads no ops verb module.
CLI_VERBS: tuple[str, ...] = (
    "halt",
    "unhalt",
    "halt_after",
    "halt_global",
    "unhalt_global",
    "defer",
    "undefer",
    "set_version_ceiling",
    "set_integration_tests",
    "switch_provider",
    "deposit_intake",
    "close_item",
    "set_needs_operator",
    "wontdo_item",
    "delete_item",
    "reset_item",
    "set_marker",
    "remove_marker",
    "render_marker",
    "render_ensure_marker",
    "commit_marker",
    "commit_ensure_marker",
    "append_queue_lines",
    "get_markers",
    "scan_queue",
    "unmerged_branch_commits",
    "keep_detached_commits",
)


def _cli_main(argv: list[str] | None = None) -> int:
    """CLI shim for bash wrapper delegation.

    Canonical invocation is via the package entry point:
        python3 -m pgai_agent_kanban.ops halt        PROJECT_ROOT
        python3 -m pgai_agent_kanban.ops unhalt       PROJECT_ROOT
        python3 -m pgai_agent_kanban.ops halt_after   PROJECT_ROOT [TOKEN]
        python3 -m pgai_agent_kanban.ops halt_global  KANBAN_ROOT
        python3 -m pgai_agent_kanban.ops unhalt_global KANBAN_ROOT
        python3 -m pgai_agent_kanban.ops defer        KANBAN_ROOT PROJECT UNTIL
        python3 -m pgai_agent_kanban.ops undefer      KANBAN_ROOT PROJECT
        python3 -m pgai_agent_kanban.ops set_version_ceiling KANBAN_ROOT PROJECT SHOW PATCH MINOR MAJOR
                                                             NO_PATCH NO_MINOR NO_MAJOR DRY_RUN
        python3 -m pgai_agent_kanban.ops set_integration_tests KANBAN_ROOT PROJECT SHOW LEVEL DRY_RUN
        python3 -m pgai_agent_kanban.ops switch_provider KANBAN_ROOT PROVIDER
        python3 -m pgai_agent_kanban.ops close_item  PROJECT_ROOT KEY [STATE] [NOTE] [DRY_RUN]
        python3 -m pgai_agent_kanban.ops set_needs_operator PROJECT_ROOT KEY QUESTION
        python3 -m pgai_agent_kanban.ops wontdo_item PROJECT_ROOT KEY [NOTE]
        python3 -m pgai_agent_kanban.ops delete_item PROJECT_ROOT KEY [FORCE] [DRY_RUN]
        python3 -m pgai_agent_kanban.ops reset_item  PROJECT_ROOT KEY [KEEP_ARTIFACTS] [FORCE] [DISCARD_BRANCH]
        python3 -m pgai_agent_kanban.ops set_marker    QUEUE_FILE KEY MARKER [IGNORE_CASE]
        python3 -m pgai_agent_kanban.ops remove_marker QUEUE_FILE KEY [IGNORE_CASE]
        python3 -m pgai_agent_kanban.ops render_marker QUEUE_FILE KEY MARKER [IGNORE_CASE]
        python3 -m pgai_agent_kanban.ops render_ensure_marker QUEUE_FILE KEY MARKER
        python3 -m pgai_agent_kanban.ops commit_marker QUEUE_FILE KEY MARKER [IGNORE_CASE]
        python3 -m pgai_agent_kanban.ops commit_ensure_marker QUEUE_FILE KEY MARKER
        python3 -m pgai_agent_kanban.ops append_queue_lines QUEUE_FILE LINE...
        python3 -m pgai_agent_kanban.ops get_markers   QUEUE_FILE KEY [IGNORE_CASE]
        python3 -m pgai_agent_kanban.ops scan_queue    QUEUE_FILE TASKS_ROOT ID_PATTERN LIMIT RULE...
        python3 -m pgai_agent_kanban.ops unmerged_branch_commits DEV_TREE BRANCH
        python3 -m pgai_agent_kanban.ops keep_detached_commits WORKTREE BRANCH

    IGNORE_CASE, like the other trailing flags, is "1" to enable.

    Exit codes:
        0  Success
        1  Error / argument error (printed to stderr)
        2  Ambiguous key (multiple matches); also used by delete_item for guard refusal;
           also used by reset_item for WORKING state refusal or stale-worktree-without-force
        3  Not found; also set_marker/remove_marker with no line for KEY
        4  State mutation failed / I/O error; also reset_item mount-pinned path
        5  deposit_intake: a BUG-* draft reporting the same defect as a live bug,
           or a copy of a closed bug's file
    """
    args = argv if argv is not None else sys.argv[1:]

    if not args:
        print(
            "write: VERB argument is required\n"
            "  verbs: halt, unhalt, halt_after, halt_global, unhalt_global,"
            " defer, undefer, set_version_ceiling, set_integration_tests, switch_provider,"
            " deposit_intake,"
            " close_item, set_needs_operator, wontdo_item, delete_item, reset_item,"
            " set_marker, remove_marker",
            file=sys.stderr,
        )
        return 1

    verb = args[0]
    rest = args[1:]

    try:
        if verb == "halt":
            if len(rest) != 1:
                print("write halt: PROJECT_ROOT argument is required", file=sys.stderr)
                return 1
            project_root = Path(rest[0])
            ctx, project = context_for_project(project_root)
            outcome = halt(ctx, project)
            print(halt_narration(project, ctx.project_root(project) / "HALT", outcome))

        elif verb == "unhalt":
            if len(rest) != 1:
                print("write unhalt: PROJECT_ROOT argument is required", file=sys.stderr)
                return 1
            project_root = Path(rest[0])
            ctx, project = context_for_project(project_root)
            unhalt(ctx, project)

        elif verb == "halt_after":
            if len(rest) < 1:
                print("write halt_after: PROJECT_ROOT argument is required", file=sys.stderr)
                return 1
            project_root = Path(rest[0])
            token = rest[1] if len(rest) > 1 else "rc"
            ctx, project = context_for_project(project_root)
            try:
                halt_after(ctx, project, token)
            except Refused as exc:
                # The unsupported-token refusal, through the shared emitter
                # like every other dual-channel CLI refusal; exit 2.
                _print_refusal(exc)
                return cli_exit_code(exc)

        elif verb == "halt_global":
            if len(rest) != 1:
                print("write halt_global: KANBAN_ROOT argument is required", file=sys.stderr)
                return 1
            kanban_root = Path(rest[0])
            ctx = OpsContext(kanban_root=kanban_root)
            halt_global(ctx)

        elif verb == "unhalt_global":
            if len(rest) != 1:
                print("write unhalt_global: KANBAN_ROOT argument is required", file=sys.stderr)
                return 1
            kanban_root = Path(rest[0])
            ctx = OpsContext(kanban_root=kanban_root)
            unhalt_global(ctx)

        elif verb in ("defer", "undefer"):
            return _cli_campaign(verb, rest)

        elif verb == "set_version_ceiling":
            return _cli_set_version_ceiling(rest)

        elif verb == "set_integration_tests":
            return _cli_set_integration_tests(rest)

        elif verb == "switch_provider":
            return _cli_switch_provider(rest)

        elif verb == "deposit_intake":
            if len(rest) != 2:
                print(
                    "write deposit_intake: PROJECT_ROOT and FILE_PATH arguments are required",
                    file=sys.stderr,
                )
                return 1
            project_root = Path(rest[0])
            file_path = Path(rest[1])
            ctx, project = context_for_project(project_root)
            try:
                deposited = deposit_intake(ctx, project, file_path)
            except SameDefectRefused as exc:
                # Through the shared emitter, so the refusal is recorded
                # like every other dual-channel CLI refusal; exit 5.
                _print_refusal(exc)
                return cli_exit_code(exc)
            # Print the deposited path to stdout (Seam 1: bash wrapper captures this).
            print(deposited)
            if deposited.name != file_path.name:
                # A BUG-* draft whose number was taken: say so on stderr, so
                # stdout stays the one deposited-path line.
                print(
                    f"deposit_intake: {file_path.name[:len('BUG-NNNN')]} is already taken;"
                    f" deposited as {deposited.name} with its title and **Bug ID:** lines"
                    " renumbered",
                    file=sys.stderr,
                )

        elif verb == "close_item":
            if len(rest) < 2:
                print(
                    "write close_item: PROJECT_ROOT and KEY arguments are required",
                    file=sys.stderr,
                )
                return 1
            project_root = Path(rest[0])
            key = rest[1]
            state = rest[2] if len(rest) > 2 else "done"
            note = rest[3] if len(rest) > 3 else ""
            dry_run = len(rest) > 4 and rest[4] == "1"
            ctx, project = context_for_project(project_root)
            written = close_item(ctx, project, key, state=state, note=note, dry_run=dry_run)
            if not dry_run:
                print(f"close: {key} closed (status: {written})")

        elif verb == "set_needs_operator":
            return _cli_set_needs_operator(rest)

        elif verb == "wontdo_item":
            if len(rest) < 2:
                print(
                    "write wontdo_item: PROJECT_ROOT and KEY arguments are required",
                    file=sys.stderr,
                )
                return 1
            project_root = Path(rest[0])
            key = rest[1]
            note = rest[2] if len(rest) > 2 else ""
            ctx, project = context_for_project(project_root)
            wontdo_item(ctx, project, key, note=note)

        elif verb == "delete_item":
            if len(rest) < 2:
                print(
                    "write delete_item: PROJECT_ROOT and KEY arguments are required",
                    file=sys.stderr,
                )
                return 1
            project_root = Path(rest[0])
            key = rest[1]
            force = len(rest) > 2 and rest[2] == "1"
            dry_run = len(rest) > 3 and rest[3] == "1"
            ctx, project = context_for_project(project_root)
            found = delete_item(ctx, project, key, force=force, dry_run=dry_run)
            if dry_run:
                # What a real run would delete: type, path and state, one per
                # line, the resolver shim's shape (delete.sh prints the preview).
                print(found.item_type)
                print(found.path)
                print(found.state)

        elif verb == "reset_item":
            if len(rest) < 2:
                print(
                    "write reset_item: PROJECT_ROOT and KEY arguments are required",
                    file=sys.stderr,
                )
                return 1
            project_root = Path(rest[0])
            key = rest[1]
            keep_artifacts = len(rest) > 2 and rest[2] == "1"
            force = len(rest) > 3 and rest[3] == "1"
            discard_branch = len(rest) > 4 and rest[4] == "1"
            ctx, project = context_for_project(project_root)
            reset_item(
                ctx,
                project,
                key,
                keep_artifacts=keep_artifacts,
                force=force,
                discard_branch=discard_branch,
            )

        elif verb == "set_marker":
            if len(rest) < 3:
                print(
                    "write set_marker: QUEUE_FILE, KEY and MARKER arguments are required",
                    file=sys.stderr,
                )
                return 1
            queue_file, key, marker = Path(rest[0]), rest[1], rest[2]
            ignore_case = len(rest) > 3 and rest[3] == "1"
            if not set_marker(queue_file, key, marker, ignore_case=ignore_case):
                print(
                    f"write set_marker: no queue line for {key} in {queue_file}; "
                    f"expected a line shaped '- [ ] {key} — description'",
                    file=sys.stderr,
                )
                return 3

        elif verb == "remove_marker":
            if len(rest) < 2:
                print(
                    "write remove_marker: QUEUE_FILE and KEY arguments are required",
                    file=sys.stderr,
                )
                return 1
            queue_file, key = Path(rest[0]), rest[1]
            ignore_case = len(rest) > 2 and rest[2] == "1"
            if not remove_marker(queue_file, key, ignore_case=ignore_case):
                print(
                    f"write remove_marker: no queue line for {key} in {queue_file}",
                    file=sys.stderr,
                )
                return 3

        elif verb == "render_marker":
            # Text-level set_marker for the wake's mark_backlog, which commits
            # stdout through atomic_write.sh (keeping the queue file's mode).
            # The "no line" message is the wake writer's own.
            if len(rest) < 3:
                print(
                    "write render_marker: QUEUE_FILE, KEY and MARKER arguments are required",
                    file=sys.stderr,
                )
                return 1
            queue_file, key, marker = Path(rest[0]), rest[1], rest[2]
            ignore_case = len(rest) > 3 and rest[3] == "1"
            text = _read_queue_text(queue_file, "render_marker")
            new_text, count = replace_marker(text or "", key, marker, ignore_case=ignore_case)
            if count == 0:
                print(f"Could not update backlog entry for {key}", file=sys.stderr)
                return 3
            sys.stdout.write(new_text)

        elif verb == "render_ensure_marker":
            # Text-level ensure_marker for discovery's backlog-cache flip,
            # which commits stdout through atomic_write.sh. A missing file
            # renders a new cache.
            if len(rest) < 3:
                print(
                    "write render_ensure_marker: QUEUE_FILE, KEY and MARKER arguments are required",
                    file=sys.stderr,
                )
                return 1
            text = _read_queue_text(Path(rest[0]), "render_ensure_marker")
            sys.stdout.write(ensure_marker(text, rest[1], rest[2]))

        elif verb == "commit_marker":
            # The wake's mark_backlog: render_marker's change made in one
            # locked read-change-write, keeping the queue file's mode. The
            # "no line" message is the wake writer's own.
            if len(rest) < 3:
                print(
                    "write commit_marker: QUEUE_FILE, KEY and MARKER arguments are required",
                    file=sys.stderr,
                )
                return 1
            queue_file, key, marker = Path(rest[0]), rest[1], rest[2]
            ignore_case = len(rest) > 3 and rest[3] == "1"
            if not set_marker(queue_file, key, marker, ignore_case=ignore_case, keep_mode=True):
                print(f"Could not update backlog entry for {key}", file=sys.stderr)
                return 3

        elif verb == "commit_ensure_marker":
            # Discovery's backlog-cache flip: render_ensure_marker's change
            # made in one locked read-change-write (write_ensure_marker).
            if len(rest) < 3:
                print(
                    "write commit_ensure_marker: QUEUE_FILE, KEY and MARKER arguments are required",
                    file=sys.stderr,
                )
                return 1
            write_ensure_marker(Path(rest[0]), rest[1], rest[2])

        elif verb == "append_queue_lines":
            # Append whole queue lines (each skipped when already present)
            # holding the queue lock: pm-agent.sh's PM backlog entry.
            if len(rest) < 2:
                print(
                    "write append_queue_lines: QUEUE_FILE and at least one LINE argument are required",
                    file=sys.stderr,
                )
                return 1
            append_queue_lines(Path(rest[0]), rest[1:])

        elif verb == "get_markers":
            if len(rest) < 2:
                print(
                    "write get_markers: QUEUE_FILE and KEY arguments are required",
                    file=sys.stderr,
                )
                return 1
            ignore_case = len(rest) > 2 and rest[2] == "1"
            markers = queue_markers(Path(rest[0]), rest[1], ignore_case=ignore_case)
            if not markers:
                return 3
            for found in markers:
                print(f"[{found}]")

        elif verb == "scan_queue":
            # lib/queue_scan owns the verb (its snapshot runs it too); an
            # OpsError it raises is reported by the handler below.
            return scan_verb(rest)

        elif verb == "unmerged_branch_commits":
            # The committed-work test the reset path applies, for a bash caller
            # (the wake's stale-active sweep) deciding whether to keep a branch.
            if len(rest) != 2:
                print(
                    "write unmerged_branch_commits: DEV_TREE and BRANCH arguments are required",
                    file=sys.stderr,
                )
                return 1
            unique = _unmerged_branch_commits(Path(rest[0]), rest[1])
            if unique is not None:
                print(f"{unique[0]} {unique[1]}")

        elif verb == "keep_detached_commits":
            # The wake's gate, teardown and create put the commits only a
            # worktree's detached HEAD reaches on the task's branch first.
            if len(rest) != 2:
                print("write keep_detached_commits: WORKTREE and BRANCH arguments are required", file=sys.stderr)
                return 1
            try:
                kept = _keep_detached_commits(Path(rest[0]), rest[1])
            except DetachedCommitsNotKept as exc:
                print(str(exc))
                return 3
            if kept is not None:
                print(f"{kept.branch} {kept.count} {kept.tip}")

        else:
            print(
                f"write: unknown verb {verb!r}\n"
                "  verbs: halt, unhalt, halt_after, halt_global, unhalt_global,"
                " defer, undefer, set_version_ceiling, set_integration_tests, switch_provider,"
                " deposit_intake,"
                " close_item, set_needs_operator, wontdo_item, delete_item, reset_item,"
                " set_marker, remove_marker, render_marker, render_ensure_marker,"
                " commit_marker, commit_ensure_marker, append_queue_lines,"
                " get_markers, scan_queue, unmerged_branch_commits, keep_detached_commits",
                file=sys.stderr,
            )
            return 1

    except OpsError as exc:
        # The message goes to stderr -- a dual-channel block through the
        # shared emitter, so it is recorded for the ambient project; the exit
        # code comes from the one shared table (ops.errors.cli_exit_code) the
        # operator API's ops adapter also uses: Ambiguous/Refused 2, NotFound
        # 3, MountPinned/IoError 4, an intake no-clobber 3, any other
        # OpsError 1.
        _print_ops_error(exc)
        return cli_exit_code(exc)

    return 0


def _cli_campaign(verb: str, rest: list[str]) -> int:
    """Run the defer / undefer CLI verbs: ``KANBAN_ROOT PROJECT [UNTIL]``.

    Prints the success narration to stdout. Every refusal exits 1, the code
    defer.sh / undefer.sh exit with; a refusal that carries the dual-channel
    block is printed through the shared emitter, so it is recorded for the
    ambient project exactly as the bash emitter records it.
    """
    want = 3 if verb == "defer" else 2
    if len(rest) != want:
        args = "KANBAN_ROOT, PROJECT and UNTIL" if verb == "defer" else "KANBAN_ROOT and PROJECT"
        print(f"write {verb}: {args} arguments are required", file=sys.stderr)
        return 1
    ctx = OpsContext(kanban_root=Path(rest[0]))
    try:
        change = defer(ctx, rest[1], rest[2]) if verb == "defer" else undefer(ctx, rest[1])
    except OpsError as exc:
        _print_refusal(exc)
        return 1
    print(change.narration)
    return 0


def _print_refusal(exc: OpsError) -> None:
    """Print an ops refusal to stderr as the CLI scripts do.

    A refusal carrying the dual-channel block goes through the shared
    emitter, so it is recorded for the ambient project exactly as the bash
    emitter records it; any other refusal is printed as is. The project
    resolver's own refusals (``names_no_project``) are recorded for no
    project: no project resolved, and the ambient name -- the one the
    command was given, or an unrelated inherited one -- is the name that
    failed, as the bash resolver clears it for its own two refusals.
    """
    contract = parse_error_contract(str(exc))
    if contract is None:
        print(exc, file=sys.stderr)
        return
    with _ambient_project_cleared(getattr(exc, "names_no_project", False)):
        emit_error_contract(contract["error"], contract["message"], contract["remedy"])


@contextlib.contextmanager
def _ambient_project_cleared(clear: bool) -> Iterator[None]:
    """Run the body with ``PGAI_PROJECT_NAME`` unset when *clear*, then restore it."""
    saved = os.environ.pop("PGAI_PROJECT_NAME", None) if clear else None
    try:
        yield
    finally:
        if saved is not None:
            os.environ["PGAI_PROJECT_NAME"] = saved


def _print_ops_error(exc: OpsError) -> None:
    """Print an OpsError that reached the CLI's final handler, recording a refusal.

    When the error's text is exactly one dual-channel block -- the shape
    ``format_error_contract`` builds, as ``close.invalid_state`` and
    ``close.duplicate_pointer_missing`` are -- it is printed through
    :func:`_print_refusal`, so the shared emitter records it for the ambient
    project (``PGAI_PROJECT_NAME``) like every other dual-channel CLI
    refusal. Re-emitting reproduces the text byte for byte, so stderr is
    unchanged. Any other text -- plain prose, or a block with text around it
    that re-emitting would drop -- is printed as is and records nothing.
    """
    text = str(exc)
    contract = parse_error_contract(text)
    if contract is not None and all(contract.values()):
        if format_error_contract(contract["error"], contract["message"], contract["remedy"]) == text:
            _print_refusal(exc)
            return
    print(exc, file=sys.stderr)


def _cli_set_needs_operator(rest: list[str]) -> int:
    """Run ``set_needs_operator PROJECT_ROOT KEY QUESTION``.

    Prints the inbox entry written (or the matching one already open) to
    stdout.  A refusal prints the dual-channel block through the shared
    emitter and exits with the ops exit code (``cli_exit_code``).
    """
    if len(rest) != 3:
        print(
            "write set_needs_operator: PROJECT_ROOT, KEY and QUESTION arguments are required",
            file=sys.stderr,
        )
        return 1
    # Imported here: overwatch.inbox imports this package.
    from pgai_agent_kanban.overwatch.inbox import render_entry

    try:
        ctx, project = context_for_project(Path(rest[0]))
        entry = set_needs_operator(ctx, project, rest[1], rest[2])
    except OpsError as exc:
        _print_refusal(exc)
        return cli_exit_code(exc)
    print(render_entry(entry))
    return 0


def _cli_set_version_ceiling(rest: list[str]) -> int:
    """Run ``set_version_ceiling KANBAN_ROOT PROJECT SHOW PATCH MINOR MAJOR NO_PATCH NO_MINOR NO_MAJOR DRY_RUN``.

    Prints the report lines to stdout. Exits 2 when the project has no
    project.cfg and 1 on every other refusal (set_version_ceiling_exit_code).
    """
    if len(rest) != 10:
        print(
            "write set_version_ceiling: KANBAN_ROOT, PROJECT, SHOW, PATCH, MINOR, MAJOR, NO_PATCH, "
            "NO_MINOR, NO_MAJOR and DRY_RUN arguments are required",
            file=sys.stderr,
        )
        return 1
    kanban_root, project, show, patch, minor, major, no_patch, no_minor, no_major, dry_run = rest
    ctx = OpsContext(kanban_root=Path(kanban_root))
    try:
        report = set_version_ceiling(
            ctx,
            project,
            show=show == "true",
            patch=patch,
            minor=minor,
            major=major,
            no_patch=no_patch == "true",
            no_minor=no_minor == "true",
            no_major=no_major == "true",
            dry_run=dry_run == "true",
        )
    except OpsError as exc:
        _print_refusal(exc)
        return set_version_ceiling_exit_code(exc)
    for line in report.lines:
        print(line)
    return 0


def _cli_set_integration_tests(rest: list[str]) -> int:
    """Run ``set_integration_tests KANBAN_ROOT PROJECT SHOW LEVEL DRY_RUN``.

    Prints the report lines to stdout. Exits 2 when the project has no
    project.cfg and 1 on every other refusal (set_integration_tests_exit_code).
    """
    if len(rest) != 5:
        print(
            "write set_integration_tests: KANBAN_ROOT, PROJECT, SHOW, LEVEL and DRY_RUN arguments are required",
            file=sys.stderr,
        )
        return 1
    kanban_root, project, show, level, dry_run = rest
    ctx = OpsContext(kanban_root=Path(kanban_root))
    try:
        report = set_integration_tests(
            ctx, project, show=show == "true", level=level, dry_run=dry_run == "true"
        )
    except OpsError as exc:
        _print_refusal(exc)
        return set_integration_tests_exit_code(exc)
    for line in report.lines:
        print(line)
    return 0


def _cli_switch_provider(rest: list[str]) -> int:
    """Run ``switch_provider KANBAN_ROOT PROVIDER``; every refusal exits 1."""
    if len(rest) != 2:
        print("write switch_provider: KANBAN_ROOT and PROVIDER arguments are required", file=sys.stderr)
        return 1
    ctx = OpsContext(kanban_root=Path(rest[0]))
    try:
        change = switch_provider(ctx, rest[1], check_scheduler=True)
    except OpsError as exc:
        _print_refusal(exc)
        return 1
    print(change.narration)
    return 0


if __name__ == "__main__":
    sys.exit(_cli_main())
