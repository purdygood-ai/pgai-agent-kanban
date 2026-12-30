#!/usr/bin/env python3
"""
approval_gate.py -- the approval gate of the RC being released: which
HUMAN-APPROVE tasks hold it, and whether each is DONE.

A release whose requirements brief asked for human approval carries one gate
task, ``HUMAN-APPROVE-vX.Y.Z-NNN``. The materializer
(``pm_materialize.claim_human_approve_ids``) names it after the version and
the open task's sequence plus two, or the next free sequence above that when
a gate of an earlier cut already holds the name; it lists the plan's work
tasks and TESTER task under its ``## Prerequisites``, the plan's open task
under ``## RC Open Task`` and the moment it was written under ``## Created
At``. The gate is approved with ``close.sh`` (DONE) and rejected with
``wontdo.sh`` (WONT-DO); only DONE lets the release go ahead.
``cm/release.sh`` asks this module before the squash
(``team/scripts/lib/cm/release_approval_gate.sh``) and refuses while a gate
it counts is anything but DONE.

Which gates count
-----------------
- A candidate is a task folder under the tasks directory, or under the
  project's archive (``archive/<project>/tasks/``, where ``delete.sh`` moves
  a task), whose name has the approval-gate shape (``HUMAN-APPROVE-`` then
  the version, its ``v`` optional, then ``-NNN``;
  ``kanban_approval_gate_id_pattern`` in ``team/scripts/lib/task_ids.sh``)
  and whose version is the RC's. A deleted gate therefore holds or releases
  the RC as it did before the delete, and a live folder wins over an
  archived one of the same ID. Its state
  is its ``status.md`` ``## State``, upper-cased; a folder without a
  ``status.md`` reads ``MISSING`` and a State with no value ``NONE``, so a
  gate that cannot be read is never met.
- A gate belongs to one cut, and only the gate of the RC's current cut
  counts. A cancel leaves an earlier cut's tasks in place, its approved or
  rejected gate included, and that gate neither releases nor holds a later
  cut of the same version.
- A retired gate never counts. ``cm/cancel-rc.sh`` retires every gate of
  the version it cancels (:func:`retire_gates`, "Retiring" below); a gate
  left by a cut cancelled before cancels retired gates is placed by the
  rules that follow. The current cut starts where the TESTER-task
  lookup says it does (``ship_policy_report_inputs.current_open_cutoff``:
  the ``## RC Opened By Task`` id's date and sequence, else the day of
  ``## RC Opened At``).
- Opened by a task (the cutoff came from RC Opened By Task): a gate that
  names its open task belongs to the current cut exactly when that task is
  RC Opened By Task. A gate written before gates named their open task
  belongs to it when a dated task id under its ``## Prerequisites`` or
  ``## Inputs`` is created at or after the cutoff, or when its sequence is
  the open task's plus two and its dated ids are not all from an earlier
  day than the open task's.
- Opened by hand (RC Opened By Task ``none``, ``cm/open-rc.sh (manual)`` or
  any value that is not the open's task id): the earlier cuts of the version
  end at the ``closed_at`` of their records under ``release-state/`` and
  ``release-state/history/`` (beside release-state.md) that close no later
  than RC Opened At. A gate belongs to the current cut when it was created
  after the last of those closes: its ``## Created At`` is later than that
  close, or, for a gate without one, its latest dated task id is from a
  later day than the close's. Every gate the materializer writes records
  its Created At, so a gate without one was written before gates recorded
  their cut, and one whose dated ids are all from the close's day or
  earlier is of an earlier cut whatever day the open is -- the close's day
  included. A gate with neither a Created At nor a dated id cannot be
  placed: it counts, as a gate of uncertain cut. With no earlier cut on
  record, the gates dated from the open's day (a dated id at or after the
  cutoff, or a Created At on or after that day) belong to the current cut;
  when none is, an earlier cut's gate cannot be told apart and every gate
  counts, each as a gate of uncertain cut.
- A gate whose README.md is missing or cannot be read cannot be placed
  either: it counts in every branch above, as a gate of uncertain cut.
- A gate of uncertain cut fails closed, and the refusal ("The refusal"
  below) names it as possibly of an earlier cut, retired by the cancel.
- When no candidate belongs to the current cut, none counts: the current
  cut's brief asked for no gate.
- Without a release-state.md, or with an RC Opened At that is ``none``,
  missing or not a timestamp, every candidate counts.
- Each exclusion and each fallback is narrated.

Retiring
--------
A cancel appends a ``## Retired`` section to each gate README of the
cancelled version that has none, naming the moment and the cancelled RC
branch; a gate without a README.md gets one holding only that section, and a
README.md that exists but cannot be read is named among the cancel's
failures. The README is rewritten through ``atomic_write``, so it keeps its
mode and a linked README stays a link. The gate's ``status.md`` and its
State are left as they are: only a person approves or rejects a gate. A materializer run never reuses a retired
gate folder for a new cut. The materializer retires the same way the gates of an unfinished plan run it replaces
(``pm_materialize.retire_unfinished_runs``), naming that run in place of the RC branch.

Standing: one rule for every reader
-----------------------------------
:func:`gate_standing` answers, for each gate id, how a reader of the gate
treats it -- the wake's prerequisite check, why.sh's verdict and the
human-review window all ask it, so they follow ``release.sh``:

- ``retired``: retired, whatever the Active RC is -- asked before any
  comparison with it, so a later cut of the same version opened after the
  cancel does not release it. A task still waiting on it belongs to the
  cancelled cut: the wake holds that task (an approval given before the
  cancel releases nothing), and it is never listed as pending or as a
  rejection.
- ``counted``: the gate's own State decides, as it always has. A gate of the
  open cut of its version, or any unretired gate while its version has no
  open cut (no release-state.md, Active RC ``none`` or another version).
- ``earlier-cut``: unretired, its version is the Active RC and
  :func:`approval_gate_check` does not count it (a gate of an earlier cut a
  cancel never retired). It neither meets nor holds anything, and is never
  listed as pending or as a rejection.

The refusal: one text for every path that ships
-----------------------------------------------
:func:`gate_refusal` builds the ``cm-release.approval-gate-not-done`` refusal
``cm/release.sh`` and ``ship-rc`` (script and ``POST /operations/ship-rc``)
print for an RC whose counted gate is not DONE: the same key and message
everywhere, and a remedy that approves each undecided gate with ``close.sh``,
then names the one next step for how the release was run, then names the
cancel command (``cm/cancel-rc.sh``). Every counted gate WONT-DO (rejected)
leaves the cancel command alone. When an unmet gate is of uncertain cut, the
message also names it as possibly a leftover of an earlier cut, which
cancelling the RC retires. The next step after approval is:

- the wake's scripted release (the wake runs ``release.sh`` with
  ``PGAI_CM_SCRIPTED_RELEASE_TASK`` naming the release task): return that
  task to the queue with ``reset.sh``, and the wake runs the release
  (:func:`requeue_step`);
- ``release.sh`` run by hand: re-run it (:func:`rerun_step`);
- ``ship-rc``: re-run ``ship-rc.sh`` for the version (:func:`rerun_step`).

Usage (CLI):
    python3 -m pgai_agent_kanban.cm.approval_gate check [--release-state <path>] <tasks_dir> <active_rc>

    Prints one ``gate=<id> state=<STATE>`` line per gate that counts, in
    folder-name order, then ``unmet=<id>:<STATE>[,<id>:<STATE>...]`` naming
    each counted gate that is not DONE, or ``unmet=none``. Narration goes to
    stderr, flushed before the first stdout line. Exits 0 whatever it reads,
    a missing tasks directory included; 1 when the tasks directory exists but
    cannot be listed (its error, message and remedy on stderr, nothing on
    stdout); 2 is a usage error.

    python3 -m pgai_agent_kanban.cm.approval_gate standing [--release-state <path>] <tasks_dir> <gate_id>...

    Prints one ``<gate_id> <standing>`` line per id, in the order given
    (``counted``, ``earlier-cut`` or ``retired``; "Standing" above). Exits 0;
    2 is a usage error.

    python3 -m pgai_agent_kanban.cm.approval_gate refusal [--release-state <path>] --kanban-root <root>
        --project <name> --rc-branch <branch> --main-branch <branch> [--release-task <task id>]
        <tasks_dir> <active_rc>

    Prints what ``check`` prints, then, when a counted gate is not DONE,
    ``error=``, ``message=`` and ``remedy=`` lines carrying the refusal
    (:func:`gate_refusal`; the next step is :func:`requeue_step` with
    ``--release-task``, else :func:`rerun_step` for ``cm/release.sh``).
    Exits 0 whatever it reads; 1 when the tasks directory cannot be listed,
    as ``check`` does; 2 is a usage error.

Usage (import):
    from pgai_agent_kanban.cm.approval_gate import approval_gate_check
    check = approval_gate_check("/path/to/tasks", "v1.2.3", "/path/to/release-state.md")
    check.gates, check.unmet, check.notes
    gate_refusal(check, "v1.2.3", "rc/v1.2.3", "main", kanban_root="/k", project="demo",
                 after_approval=rerun_step("/k/scripts/cm/release.sh --project demo"))
    gate_standing("/path/to/tasks", ["HUMAN-APPROVE-v1.2.3-003"], "/path/to/release-state.md")
    retire_gates("/path/to/tasks", "v1.2.3", "rc/v1.2.3")
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import os
import pathlib
import re
import shlex
import sys

# Run by file path this module has no parent package; put this tree's own
# package root first so the package imports resolve from the same tree.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.cm.bundle_family import _iter_state_records  # noqa: E402
from pgai_agent_kanban.cm.read_state_field import read_state_field  # noqa: E402
from pgai_agent_kanban.cm.ship_policy_report_inputs import (  # noqa: E402
    _task_id_created,
    current_open_cutoff,
)
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.error_contract import format_error_contract  # noqa: E402
from pgai_agent_kanban.task_status import first_value_line, read_section  # noqa: E402

__all__ = [
    "ApprovalGateCheck",
    "CREATED_AT_SECTION",
    "GATE_ID_RE",
    "OPEN_TASK_SECTION",
    "RETIRED_SECTION",
    "STANDING_COUNTED",
    "STANDING_EARLIER_CUT",
    "STANDING_RETIRED",
    "approval_gate_check",
    "NOT_DONE_ERROR",
    "UNREADABLE_ERROR",
    "check_lines",
    "gate_refusal",
    "gate_unreadable_refusal",
    "gate_retired",
    "gate_standing",
    "main",
    "release_check",
    "requeue_step",
    "rerun_step",
    "retire_gates",
]

#: An approval-gate task id: the version (``v`` optional) and the sequence.
GATE_ID_RE = re.compile(r"^HUMAN-APPROVE-v?(?P<version>\d+\.\d+\.\d+)-(?P<seq>\d{3,})$")

#: A gate's natural sequence is the open task's plus this (pm_materialize.build_cm_task_ids).
GATE_SEQUENCE_OFFSET = 2

#: The gate README section naming the open task of the plan the gate was written for.
OPEN_TASK_SECTION = "RC Open Task"

#: The gate README section holding the ISO-8601 moment the gate was written.
CREATED_AT_SECTION = "Created At"

#: The gate README section a cancel writes when it retires the gate with its cut.
RETIRED_SECTION = "Retired"

#: :func:`gate_standing` answers: the gate's State decides.
STANDING_COUNTED = "counted"
#: :func:`gate_standing` answers: unretired, and a later cut of the version is open; the gate neither meets nor holds.
STANDING_EARLIER_CUT = "earlier-cut"
#: :func:`gate_standing` answers: retired, whatever cut is open; a task waiting on it stays held.
STANDING_RETIRED = "retired"

#: The refusal key of a release or ship whose counted approval gate is not DONE.
NOT_DONE_ERROR = "cm-release.approval-gate-not-done"
#: The refusal key of a release or ship whose approval gates could not be read.
UNREADABLE_ERROR = "cm-release.approval-gate-unreadable"

# The sections whose task ids date a gate: the plan's work and TESTER tasks.
_DATING_SECTIONS = ("Prerequisites", "Inputs")
_ID_TOKEN_SPLIT_RE = re.compile(r"[\s,]+")


@dataclasses.dataclass
class ApprovalGateCheck:
    """What :func:`approval_gate_check` found.

    ``gates`` holds ``(task id, state)`` for every gate that counts, in
    folder-name order; ``unmet`` the ones whose state is not ``DONE``;
    ``notes`` one narration sentence per exclusion or fallback;
    ``uncertain`` the ids of counted gates whose cut cannot be placed, which
    count only so the check fails closed.
    """

    gates: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)
    uncertain: list[str] = dataclasses.field(default_factory=list)

    @property
    def unmet(self) -> list[tuple[str, str]]:
        """The counted gates that are not DONE."""
        return [(gate, state) for gate, state in self.gates if state != "DONE"]


@dataclasses.dataclass
class _Gate:
    """One candidate gate folder and what its README says about its cut."""

    task_id: str
    seq: int
    task_dir: str
    open_task: str = ""
    created_at: datetime.datetime | None = None
    retired: bool = False
    unreadable: bool = False
    stamps: list[tuple[datetime.date, int]] = dataclasses.field(default_factory=list)


def _gate_state(task_dir: str) -> str:
    """The gate's ``## State`` upper-cased; ``MISSING`` without a status.md."""
    status = os.path.join(task_dir, "status.md")
    if not os.path.isfile(status):
        return "MISSING"
    return read_state_field(status, "State", errors="replace").strip().upper() or "NONE"


def _parse_moment(text: str | None) -> datetime.datetime | None:
    """*text* as an aware ISO-8601 datetime (a naive one read as UTC), or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        moment = datetime.datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.UTC)


def _section_value(text: str, heading: str) -> str:
    """The value of *heading*'s section in *text*, a list marker or backticks dropped; '' for none."""
    value = first_value_line(read_section(text, heading) or "").strip("-*` ").strip()
    return "" if value.lower() == "none" else value


def _read_gate(name: str, seq: int, task_dir: str) -> _Gate:
    """The candidate gate at *task_dir*, with its README's open task, creation moment and dated ids.

    A README.md that is missing or cannot be read marks the gate ``unreadable``: nothing places it in a cut.
    """
    gate = _Gate(name, seq, task_dir)
    try:
        text = pathlib.Path(task_dir, "README.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        gate.unreadable = True
        return gate
    gate.open_task = _section_value(text, OPEN_TASK_SECTION)
    gate.created_at = _parse_moment(_section_value(text, CREATED_AT_SECTION))
    gate.retired = bool(_section_value(text, RETIRED_SECTION))
    for heading in _DATING_SECTIONS:
        for token in _ID_TOKEN_SPLIT_RE.split(read_section(text, heading) or ""):
            stamp = _task_id_created(token.strip("-*`"))
            if stamp is not None:
                gate.stamps.append(stamp)
    return gate


def _last_close(release_state: str, active_rc: str) -> datetime.datetime | None:
    """The latest ``closed_at`` among *active_rc*'s per-RC records that close
    no later than release-state.md's RC Opened At: the end of the cut before
    the current one. None when no such record exists."""
    opened_at = _parse_moment(read_state_field(release_state, "RC Opened At", errors="replace"))
    if opened_at is None:
        return None
    wanted = "v" + active_rc.strip().lower().removeprefix("v")
    state_dir = os.path.join(os.path.dirname(os.path.abspath(release_state)), "release-state")
    last = None
    for _path, record in _iter_state_records(state_dir):
        if str(record.get("rc") or "").strip().lower() != wanted:
            continue
        closed = _parse_moment(record.get("closed_at"))
        if closed is not None and closed <= opened_at and (last is None or closed > last):
            last = closed
    return last


def _of_task_open(gate: _Gate, open_task: str, cutoff: tuple[datetime.date, int]) -> bool:
    """Whether *gate* belongs to the cut that *open_task* (dated *cutoff*) opened."""
    if gate.open_task:
        return gate.open_task == open_task
    if any(stamp >= cutoff for stamp in gate.stamps):
        return True
    same_plan_day = not gate.stamps or max(gate.stamps)[0] >= cutoff[0]
    return gate.seq == cutoff[1] + GATE_SEQUENCE_OFFSET and same_plan_day


def _dated_from_open(gate: _Gate, cutoff: tuple[datetime.date, int]) -> bool:
    """Whether *gate*'s dated ids or Created At put it on or after the open's *cutoff*."""
    if gate.created_at is not None and gate.created_at.astimezone(datetime.UTC).date() >= cutoff[0]:
        return True
    return any(stamp >= cutoff for stamp in gate.stamps)


def _unplaceable(gate: _Gate) -> bool:
    """Whether *gate* carries nothing that places it in a cut: no Created At and no dated id."""
    return gate.created_at is None and not gate.stamps


def _of_hand_open(gate: _Gate, last_close: datetime.datetime) -> bool:
    """Whether *gate* belongs to a cut opened by hand after *last_close*.

    A gate without a Created At was written before gates recorded their cut,
    so its dated ids place it only when the latest is from a later day than
    the close's; the open's day does not, since an earlier cut can close on
    it. A gate that cannot be placed at all counts (:func:`_unplaceable`).
    """
    if gate.created_at is not None:
        return gate.created_at > last_close
    if _unplaceable(gate):
        return True
    return max(gate.stamps)[0] > last_close.astimezone(datetime.UTC).date()


def approval_gate_check(tasks_dir: str, active_rc: str, release_state: str | None = None) -> ApprovalGateCheck:
    """The approval gates that hold *active_rc*'s release; see the module
    docstring, "Which gates count". *release_state* is the project's
    release-state.md, which scopes the gates to the RC's current cut; None
    counts every gate of the version. Reads only; never raises for a
    missing *tasks_dir*, and raises the ``OSError`` for one that exists but
    cannot be listed."""
    result = ApprovalGateCheck()
    candidates = [
        _read_gate(name, int(GATE_ID_RE.match(name).group("seq")), task_dir)
        for name, task_dir in _version_gate_dirs(tasks_dir, active_rc)
    ]
    retired = [gate.task_id for gate in candidates if gate.retired]
    if retired:
        result.notes.append(
            f"approval gate(s) {', '.join(retired)} were retired when a cut of {active_rc} was cancelled "
            "and do not hold its release"
        )
        candidates = [gate for gate in candidates if not gate.retired]
    if not candidates:
        return result

    counted = candidates
    cutoff, origin = current_open_cutoff(release_state)
    if cutoff is None:
        result.notes.append(
            f"no RC Opened At to scope {active_rc}'s approval gates by; every gate of the version counts"
        )
    else:
        open_task = read_state_field(release_state, "RC Opened By Task", errors="replace").strip()
        if _task_id_created(open_task) == cutoff:
            current = [gate for gate in candidates if _of_task_open(gate, open_task, cutoff)]
        else:
            last_close = _last_close(release_state, active_rc)
            if last_close is not None:
                current = [gate for gate in candidates if _of_hand_open(gate, last_close)]
                result.uncertain = [gate.task_id for gate in current if _unplaceable(gate)]
                if result.uncertain:
                    result.notes.append(
                        f"approval gate(s) {', '.join(result.uncertain)} record no Created At and no dated task id, "
                        f"so whether they are of {active_rc}'s current cut or an earlier one cannot be told; "
                        "they count"
                    )
            else:
                current = [gate for gate in candidates if _dated_from_open(gate, cutoff)]
                if not current:
                    current = candidates
                    result.uncertain = [gate.task_id for gate in candidates]
                    result.notes.append(
                        f"no approval gate of {active_rc} dates from its current open ({origin}), no earlier cut "
                        "of it is on record as closed, and without the open's task id an earlier cut's gate "
                        f"cannot be told apart; every gate counts: {', '.join(g.task_id for g in candidates)}"
                    )
        unread = [gate for gate in candidates if gate.unreadable and gate not in current]
        if unread:
            current = [gate for gate in candidates if gate in current or gate in unread]
            result.uncertain += [gate.task_id for gate in unread]
            result.notes.append(
                f"approval gate(s) {', '.join(gate.task_id for gate in unread)} have a README.md that is missing "
                f"or cannot be read, so whether they are of {active_rc}'s current cut or an earlier one cannot "
                "be told; they count"
            )
        earlier = [gate.task_id for gate in candidates if gate not in current]
        counted = current
        if earlier and current:
            result.notes.append(
                f"approval gate(s) {', '.join(earlier)} predate {active_rc}'s current open ({origin}) "
                "and do not hold its release"
            )
        elif earlier:
            result.notes.append(
                f"approval gate(s) {', '.join(earlier)} predate {active_rc}'s current open ({origin}), "
                "which has no approval gate of its own; none holds its release"
            )
    result.gates = [(gate.task_id, _gate_state(gate.task_dir)) for gate in counted]
    return result


def _version_gate_dirs(tasks_dir: str, version: str) -> list[tuple[str, str]]:
    """``(gate id, folder)`` for every approval-gate folder of *version*, by name.

    The live folders under *tasks_dir* come first, then the project's
    archived ones (``archive/<project>/tasks/``), so a deleted gate decides
    as it did before the delete; a live folder wins over an archived one of
    the same ID. The archive costs one directory listing, and only the
    folders of matching gates are looked at.

    A *tasks_dir* that does not exist holds no gate. One that exists but
    cannot be listed raises the ``OSError``, so a caller refuses it as
    unreadable rather than reading it as holding no gate; only the archive
    is skipped when it is absent or cannot be listed.
    """
    # Imported here: the archive package is loaded only when a gate check
    # runs, never by a reader that asks the standing of a gate it holds no
    # check for.
    from pgai_agent_kanban.archive.layout import archive_layout_for_tasks_dir

    wanted = version.strip().lower().removeprefix("v")
    archive = archive_layout_for_tasks_dir(tasks_dir)
    listed: list[tuple[str, list[str]]] = []
    if os.path.isdir(tasks_dir):
        listed.append((tasks_dir, os.listdir(tasks_dir)))
    if archive is not None:
        try:
            listed.append((str(archive.tasks), os.listdir(archive.tasks)))
        except OSError:
            pass
    found: dict[str, str] = {}
    for folder, names in listed:
        for name in names:
            match = GATE_ID_RE.match(name)
            if name in found or not match or match.group("version") != wanted:
                continue
            task_dir = os.path.join(folder, name)
            if os.path.isdir(task_dir):
                found[name] = task_dir
    return sorted(found.items())


def gate_retired(task_dir: str) -> bool:
    """Whether the gate at *task_dir* carries a ``## Retired`` value in its README."""
    try:
        text = pathlib.Path(task_dir, "README.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(_section_value(text, RETIRED_SECTION))


def retire_gates(
    tasks_dir: str, version: str, rc_branch: str, now: datetime.datetime | None = None
) -> tuple[list[tuple[str, str]], list[str]]:
    """Retire every approval gate of *version* under *tasks_dir* that is not yet retired.

    A gate already deleted into the project's archive is retired there, so
    the next cut of the version does not count it either.

    Appends a ``## Retired`` section to each gate's README naming the moment
    (*now*, default the current UTC time) and *rc_branch*; status.md is
    never touched. A gate without a README.md gets one holding only that
    section. Returns ``(retired, failures)``: ``(gate id, State)`` for each
    gate retired, in folder-name order, and one sentence per gate whose
    README could not be read or written, or the one sentence naming
    *tasks_dir* when it cannot be listed. A gate already retired is left
    alone.
    """
    moment = (now or datetime.datetime.now(datetime.UTC)).isoformat(timespec="seconds")
    retired: list[tuple[str, str]] = []
    failures: list[str] = []
    try:
        gates = _version_gate_dirs(tasks_dir, version)
    except OSError as exc:
        return retired, [f"could not list the approval gates of {version} in {tasks_dir}: {exc}"]
    for gate_id, task_dir in gates:
        readme = pathlib.Path(task_dir, "README.md")
        if gate_retired(task_dir):
            continue
        try:
            try:
                text = readme.read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                text = ""
            block = (
                f"## {RETIRED_SECTION}\n{moment} -- retired when {rc_branch} was cancelled; "
                f"no later cut of {version} counts this gate.\n"
            )
            separator = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
            atomic_write(readme, text + separator + block, prefix=f".{readme.name}.retire-")
        except OSError as exc:
            failures.append(f"could not retire approval gate {gate_id} ({readme}): {exc}")
            continue
        retired.append((gate_id, _gate_state(task_dir)))
    return retired, failures


def gate_standing(tasks_dir: str, gate_ids: list[str], release_state: str | None = None) -> dict[str, str]:
    """How every reader treats each gate in *gate_ids*; see the module
    docstring, "Standing: one rule for every reader". *release_state* is the
    project's release-state.md (None, or a path that is not a file: no cut
    is open). An id without the gate shape, or without a folder under
    *tasks_dir*, is ``counted``, so the caller reads it as before. Reads only.
    """
    active = ""
    if release_state and os.path.isfile(release_state):
        active = read_state_field(release_state, "Active RC", errors="replace").strip().lower().removeprefix("v")
    checks: dict[str, set[str]] = {}
    standing: dict[str, str] = {}
    for gate_id in gate_ids:
        match = GATE_ID_RE.match(gate_id)
        task_dir = os.path.join(tasks_dir, gate_id)
        if match is None or not os.path.isdir(task_dir):
            standing[gate_id] = STANDING_COUNTED
            continue
        # Retired is asked first: a cut of the same version opened after the
        # cancel must not turn the cancelled cut's gate into an earlier-cut
        # one, which would release the task still waiting on it.
        if gate_retired(task_dir):
            standing[gate_id] = STANDING_RETIRED
            continue
        version = match.group("version")
        if version == active:
            if version not in checks:
                counted = approval_gate_check(tasks_dir, f"v{version}", release_state).gates
                checks[version] = {gate for gate, _state in counted}
            standing[gate_id] = STANDING_COUNTED if gate_id in checks[version] else STANDING_EARLIER_CUT
        else:
            standing[gate_id] = STANDING_COUNTED
    return standing


def release_check(project_root: str | os.PathLike[str], version: str) -> ApprovalGateCheck:
    """The approval gates holding *version*'s release in the project at *project_root*.

    Scoped to the current cut by the project's release-state.md when its
    Active RC is *version* (as ``cm/release.sh`` asks); otherwise no cut of
    *version* is open and every unretired gate of the version counts.
    """
    root = pathlib.Path(project_root)
    state = root / "release-state.md"
    scope = None
    if state.is_file():
        active = read_state_field(str(state), "Active RC", errors="replace").strip().lower().removeprefix("v")
        if active == version.strip().lower().removeprefix("v"):
            scope = str(state)
    return approval_gate_check(str(root / "tasks"), version, scope)


def rerun_step(command: str) -> str:
    """The step after approval for a release run by hand: re-run *command*."""
    return f"re-run {command}"


def requeue_step(kanban_root: str | os.PathLike[str], project: str, release_task: str) -> str:
    """The step after approval for the wake's own release run: requeue *release_task* with reset.sh."""
    root = shlex.quote(str(kanban_root))
    reset = f"{root}/scripts/reset.sh --project {shlex.quote(project)} --key {shlex.quote(release_task)}"
    return f"return the release task to the queue with {reset}, and the wake runs the release"


def gate_refusal(
    result: ApprovalGateCheck,
    version: str,
    rc_branch: str,
    main_branch: str,
    *,
    kanban_root: str | os.PathLike[str],
    project: str,
    after_approval: str,
) -> tuple[str, str, str] | None:
    """``(error, message, remedy)`` refusing *version* while a counted gate is not DONE; None when none is.

    See the module docstring, "The refusal". *after_approval* is the step
    between approving and the release: :func:`rerun_step` or
    :func:`requeue_step`.
    """
    unmet = result.unmet
    if not unmet:
        return None
    root = shlex.quote(str(kanban_root))
    q_project = shlex.quote(project)
    cancel = f"{root}/scripts/cm/cancel-rc.sh --project {q_project} --key {shlex.quote(version)}"
    approve = " && ".join(
        f"{root}/scripts/close.sh --project {q_project} --key {shlex.quote(gate)}"
        for gate, state in unmet
        if state != "WONT-DO"
    )
    listed = ", ".join(f"{gate}:{state}" for gate, state in unmet)
    message = (
        f"{version} is not released: its approval gate is not DONE ({listed}). A release goes ahead only once "
        "its gate is approved (DONE); WONT-DO means it was rejected. Nothing was changed: "
        f"{rc_branch}, {main_branch} and the tags are as they were."
    )
    uncertain = [gate for gate, _state in unmet if gate in result.uncertain]
    if uncertain:
        message += (
            f" The cut of {', '.join(uncertain)} cannot be placed, so it may be a leftover gate of an earlier cut "
            f"of {version}, counted so the release fails closed; cancelling the RC with cm/cancel-rc.sh retires it."
        )
    if not approve:
        return NOT_DONE_ERROR, message, cancel
    remedy = f"To approve: {approve}, then {after_approval}. To abandon the release instead: {cancel}"
    return NOT_DONE_ERROR, message, remedy


def gate_unreadable_refusal(
    tasks_dir: str, version: str, rc_branch: str, main_branch: str, release_state: str | None, cause: str
) -> tuple[str, str, str]:
    """``(error, message, remedy)`` refusing *version* because its gates could not be read (*cause*)."""
    message = (
        f"{version} is not released: the approval-gate check over {tasks_dir} failed ({cause}), so whether the "
        f"RC's approval gate is DONE is unknown. Nothing was changed: {rc_branch}, {main_branch} and the tags "
        "are as they were."
    )
    args = ["check", *(["--release-state", release_state] if release_state else []), "--", tasks_dir, version]
    remedy = " ".join(["python3", shlex.quote(str(pathlib.Path(__file__).resolve())), *map(shlex.quote, args)])
    return UNREADABLE_ERROR, message, remedy


def check_lines(result: ApprovalGateCheck) -> list[str]:
    """The ``check`` mode's stdout lines for *result* (module docstring, "Usage (CLI)")."""
    lines = [f"gate={gate} state={state}" for gate, state in result.gates]
    unmet = ",".join(f"{gate}:{state}" for gate, state in result.unmet)
    lines.append(f"unmet={unmet or 'none'}")
    return lines


def main(argv: list[str] | None = None) -> int:
    """CLI entry point -- see the module docstring's "Usage (CLI)"."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cm.approval_gate",
        description=(
            "Print the approval gates that hold an RC's release and name each one that is not DONE, "
            "or how every reader treats named gates. Reads only; exits 0 whatever it reads, "
            "1 when the tasks directory cannot be listed."
        ),
    )
    modes = parser.add_subparsers(dest="mode", required=True, metavar="{check,refusal,standing}")
    check = modes.add_parser("check", help="Print the RC's approval gates and the unmet ones.")
    check.add_argument("tasks_dir", help="The project's tasks directory.")
    check.add_argument("active_rc", help="The RC being released (vX.Y.Z).")
    check.add_argument(
        "--release-state",
        default=None,
        help="The project's release-state.md; it limits the gates to the RC's current open.",
    )
    refusal = modes.add_parser(
        "refusal", help="Print what check prints, then the refusal's error, message and remedy when one is due."
    )
    refusal.add_argument("tasks_dir", help="The project's tasks directory.")
    refusal.add_argument("active_rc", help="The RC being released (vX.Y.Z).")
    refusal.add_argument(
        "--release-state",
        default=None,
        help="The project's release-state.md; it limits the gates to the RC's current open.",
    )
    refusal.add_argument("--kanban-root", required=True, help="The kanban root the remedy's commands run from.")
    refusal.add_argument("--project", required=True, help="The project the remedy's commands name.")
    refusal.add_argument("--rc-branch", required=True, help="The RC branch the message names.")
    refusal.add_argument("--main-branch", required=True, help="The main branch the message names.")
    refusal.add_argument(
        "--release-task",
        default="",
        help="The release task of the wake's own run; the remedy then requeues it instead of re-running release.sh.",
    )
    standing = modes.add_parser("standing", help="Print how every reader treats each named gate.")
    standing.add_argument("tasks_dir", help="The project's tasks directory.")
    standing.add_argument("gate_ids", nargs="+", metavar="gate_id", help="An approval-gate task id.")
    standing.add_argument(
        "--release-state",
        default=None,
        help="The project's release-state.md; without it no cut is open.",
    )
    args = parser.parse_args(argv)
    if args.mode == "standing":
        for gate_id, value in gate_standing(args.tasks_dir, args.gate_ids, args.release_state).items():
            print(f"{gate_id} {value}")
        return 0
    try:
        result = approval_gate_check(args.tasks_dir, args.active_rc, args.release_state)
    except OSError as exc:
        rerun = ["check", *(["--release-state", args.release_state] if args.release_state else [])]
        rerun += ["--", args.tasks_dir, args.active_rc]
        q_tasks = shlex.quote(args.tasks_dir)
        command = " ".join(["python3", shlex.quote(str(pathlib.Path(__file__).resolve())), *map(shlex.quote, rerun)])
        # BLOCK-WORTHY: verification unable to run -- a tasks folder that
        # cannot be listed may hold the RC's approval gate, so no answer is
        # given rather than "no gate"; the release callers refuse on exit 1.
        print(
            format_error_contract(
                "approval-gate.tasks-unreadable",
                f"the approval gates of {args.active_rc} cannot be read: {args.tasks_dir} cannot be listed "
                f"({type(exc).__name__}: {exc}). No gate was checked.",
                f"ls -ld {q_tasks} && {command}",
            ),
            file=sys.stderr,
        )
        # CENSUS-ANCHOR: approval-gate-tasks-unreadable-01
        return 1
    for note in result.notes:
        print(note, file=sys.stderr)
    sys.stderr.flush()
    for line in check_lines(result):
        print(line)
    if args.mode == "refusal":
        if args.release_task:
            after = requeue_step(args.kanban_root, args.project, args.release_task)
        else:
            root, project = shlex.quote(args.kanban_root), shlex.quote(args.project)
            after = rerun_step(f"{root}/scripts/cm/release.sh --project {project}")
        refused = gate_refusal(
            result,
            args.active_rc,
            args.rc_branch,
            args.main_branch,
            kanban_root=args.kanban_root,
            project=args.project,
            after_approval=after,
        )
        if refused is not None:
            for field, value in zip(("error", "message", "remedy"), refused):
                print(f"{field}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
