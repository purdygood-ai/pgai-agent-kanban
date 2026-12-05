#!/usr/bin/env python3
"""
drain.py — Per-event drain-condition evaluator for the HALT-AFTER mechanism.

Dispatches on the event token and returns True when the drain condition is
satisfied (i.e. no in-flight work remains for that event type).

Drain conditions:

  rc            : bare token — captures the in-flight RC at first evaluation.
                  If Active RC is not "none", rewrites the HALT-AFTER file to
                  ``rc:vX.Y.Z`` (the arm-time version) and returns False (not
                  yet drained).  If Active RC is "none" (no RC in flight),
                  treats the drain condition as already satisfied and returns
                  True immediately -- it does NOT promote itself; promotion
                  is the RC-close gate's job (see rc_gate.py), which is what
                  actually creates HALT, removes HALT-AFTER, and writes the
                  audit entry.  The operator intent for ``HALT-AFTER rc`` is
                  "stop after the current RC finishes"; when there is no
                  current RC, the stop takes effect immediately rather than
                  spinning forever.
  rc:vX.Y.Z     : version-pinned token — drain is satisfied when
                  release-state.md "Last Released" is present and semver >=
                  the captured version (latching/monotonic).
  pm      : drained iff no status.md under project_root/tasks/ has Role=PM
            with State in {WORKING, BACKLOG, WAITING}.  Both actively-running
            tasks (WORKING) and ready-to-run tasks (BACKLOG, WAITING) must be
            absent before the drain is considered satisfied.  This prevents
            false-positive drain when the agent has a queued task it has not
            yet started, or when a second task is queued and
            the first just finished.
            Note: WAITING tasks are treated as pending regardless of whether
            their prerequisites are satisfied (conservative approximation —
            never halts early when a WAITING task exists for the role).
  coder   : same broadened condition as pm, for Role=CODER, PLUS the
            PM-pending guard: drain is also blocked when any PM-role
            task is in BACKLOG, WAITING, or WORKING (PM may be decomposing
            work for the target agent that has not yet materialized in the
            task queue).
  writer  : same broadened condition as pm, with the PM-pending guard.
  tester  : same broadened condition as pm, with the PM-pending guard.
  cm      : same broadened condition as pm, with the PM-pending guard.

The bare ``rc`` capture rewrite appends a ``drain_capture`` record to
``<kanban_root>/logs/sentinel-writes.log`` (see
pgai_agent_kanban.lib.sentinel_provenance) whenever it changes the file; a
record that cannot be appended is a stderr warning and changes nothing else.

A sentinel at the kanban root stops every project at once, so its drain is
judged by :func:`check_fleet_drain` on every enabled project, each on its
own tasks and release-state.md: a role token drains when its condition
holds in every project, a bare ``rc`` drains when every project's Active RC
reads "none", and ``rc:vX.Y.Z`` drains when every project has released at
or past the version (the project-scope rule) with no RC open. The root
sentinel is never rewritten -- no one captured version could stand for
every project's version line.

While the drain condition is NOT yet satisfied, the chain runs normally.
HALT-AFTER does not gate wakes during drain — it only triggers promotion when
drain completes.

This module answers ONLY "is the underlying condition satisfied right now" —
it never decides whether that satisfaction may act.  Whether a satisfied
drain condition is allowed to promote is the RC-close gate's question
(rc_gate.py): a drain satisfied while the project's Active RC is not "none"
is latched and deferred rather than acted on, so a role-token drain caught
mid-RC never halts the chain with a half-shipped release still on the
branch.  See rc_gate.py's module docstring for the full RC-close invariant.
"""

import logging
import pathlib
from collections.abc import Iterable

# Version ordering: ``ge`` compares two normalized X.Y.Z strings numerically.
from pgai_agent_kanban.lib.semver import ge as _semver_ge

# status.md sections are read through the one status.md reader.
from pgai_agent_kanban.task_status import section_value

# release-state.md fields are read through the one release-state reader. The
# raw (non-validating) form is used: a missing file, heading or value reads as
# "none", and an "rc/"-prefixed Active RC is accepted and normalised below.
from pgai_agent_kanban.cm.read_state_field import read_state_field

# The capture rewrite records who changed the sentinel, so a gated suite's
# sentinel-leak check does not blame the suite for it.
from pgai_agent_kanban.lib.sentinel_provenance import (
    kanban_root_for_scope,
    record_sentinel_write,
)

# The capture rewrite goes through the one HALT-AFTER writer (atomic).
from pgai_agent_kanban.halt_after.sentinel import write_halt_after

logger = logging.getLogger(__name__)


def _normalize_version(version_str: str) -> str:
    """Normalize a version string for semver comparison.

    Strips:
    - Leading/trailing whitespace
    - Case-insensitive ``rc/`` prefix (e.g. ``rc/v0.44.2`` → ``v0.44.2``)
    - Leading ``v`` or ``V`` prefix so the result is ``X.Y.Z`` for the semver
      helper (which also accepts the ``v`` prefix, but explicit normalization
      makes the intent clear).

    Returns the empty string when the input is empty, 'none', or unparseable.
    """
    s = version_str.strip()
    if not s or s.lower() == "none":
        return ""
    # Strip rc/ prefix (case-insensitive)
    if s.lower().startswith("rc/"):
        s = s[3:]
    # Strip leading v/V
    if s and s[0] in ("v", "V"):
        s = s[1:]
    return s


_HALT_AFTER_FILENAME = "HALT-AFTER"


def _parse_status_md(text: str) -> "dict[str, str]":
    """Extract State and Role from the text of a status.md file.

    Returns a dict with keys 'State' and 'Role', each holding the value of
    the respective ``## <key>`` section as task_status reads it (first
    non-blank line, HTML comments dropped, a bold wrapper removed).
    Missing fields return the empty string.
    """
    return {key: section_value(text, key) for key in ("State", "Role")}


def _has_working_role(project_root: pathlib.Path, role: str) -> bool:
    """Return True if any task status.md reports State=WORKING and Role=<role>.

    Scans all ``status.md`` files under ``<project_root>/tasks/`` (any depth).
    The comparison is case-insensitive for robustness.
    """
    tasks_dir = project_root / "tasks"
    if not tasks_dir.exists():
        logger.debug("drain._has_working_role: tasks dir not found: %s", tasks_dir)
        return False

    role_upper = role.upper()
    for status_path in tasks_dir.rglob("status.md"):
        try:
            text = status_path.read_text(encoding="utf-8")
        except OSError:
            logger.warning("drain: could not read %s; skipping", status_path)
            continue

        fields = _parse_status_md(text)
        if fields["State"].upper() == "WORKING" and fields["Role"].upper() == role_upper:
            logger.debug("drain: found WORKING %s task at %s", role, status_path)
            return True

    return False


# States that indicate the agent has actionable work it has not yet completed.
# BACKLOG tasks are always ready to be picked up.
# WAITING tasks are treated as pending regardless of prerequisite status —
# this is a conservative approximation that prevents premature drain.  If a
# WAITING task turns out to be permanently blocked it would still prevent drain,
# but that is safer than halting before the agent has done expected work.
# An operator can remove a stuck WAITING task to unblock drain.
_PENDING_STATES = frozenset({"BACKLOG", "WAITING"})


def _has_pending_role(project_root: pathlib.Path, role: str) -> bool:
    """Return True if any task status.md reports a pending state and Role=<role>.

    A pending task is one with State in {BACKLOG, WAITING}: the agent has not
    yet started it, but it is queued and the agent would pick it up.  BACKLOG
    tasks are immediately actionable; WAITING tasks are treated as actionable
    (conservative approximation — see module docstring).

    This supplements :func:`_has_working_role` to prevent the false-positive
    drain that occurs when the agent's task has not yet transitioned to WORKING.

    Scans all ``status.md`` files under ``<project_root>/tasks/`` (any depth).
    The comparison is case-insensitive for robustness.
    """
    tasks_dir = project_root / "tasks"
    if not tasks_dir.exists():
        logger.debug("drain._has_pending_role: tasks dir not found: %s", tasks_dir)
        return False

    role_upper = role.upper()
    for status_path in tasks_dir.rglob("status.md"):
        try:
            text = status_path.read_text(encoding="utf-8")
        except OSError:
            logger.warning("drain: could not read %s; skipping", status_path)
            continue

        fields = _parse_status_md(text)
        if fields["State"].upper() in _PENDING_STATES and fields["Role"].upper() == role_upper:
            logger.debug(
                "drain: found pending (%s) %s task at %s",
                fields["State"],
                role,
                status_path,
            )
            return True

    return False


# States that count as "PM is still doing work" for the PM-pending guard.
# Same set as _PENDING_STATES plus WORKING — the full in-flight set.
_PM_IN_FLIGHT_STATES = frozenset({"BACKLOG", "WAITING", "WORKING"})


def _has_in_flight_pm(project_root: pathlib.Path) -> bool:
    """Return True if any PM-role task is still in flight for the project.

    "In flight" means State in {BACKLOG, WAITING, WORKING}: PM has not yet
    finished decomposing or has queued work that downstream agents have not
    received.  Per-agent drain tokens (coder, writer, tester, cm, pm) must
    not fire while PM is still active, because PM may be about to materialize
    tasks into the target agent's queue.

    Scans all ``status.md`` files under ``<project_root>/tasks/`` (any depth).
    The comparison is case-insensitive for robustness.
    """
    tasks_dir = project_root / "tasks"
    if not tasks_dir.exists():
        logger.debug("drain._has_in_flight_pm: tasks dir not found: %s", tasks_dir)
        return False

    for status_path in tasks_dir.rglob("status.md"):
        try:
            text = status_path.read_text(encoding="utf-8")
        except OSError:
            logger.warning("drain: could not read %s; skipping", status_path)
            continue

        fields = _parse_status_md(text)
        if fields["State"].upper() in _PM_IN_FLIGHT_STATES and fields["Role"].upper() == "PM":
            logger.debug(
                "drain: found in-flight PM task (State=%s) at %s; " "per-agent drain blocked",
                fields["State"],
                status_path,
            )
            return True

    return False


def check_drain(
    event: str,
    project_root: "str | pathlib.Path",
    release_state_root: "str | pathlib.Path | None" = None,
) -> bool:
    """Return True when the drain condition for *event* is satisfied.

    This function only judges the drain; it never promotes. A satisfied
    drain condition means no in-flight work remains for the named event.
    Promotion is the RC-close gate's: ``rc_gate.evaluate`` calls
    ``promote.promote_unless_halted``, which creates HALT and removes
    HALT-AFTER, and keeps HALT-AFTER (changing nothing) when a HALT is
    already in place.

    For the ``rc`` token family:

    - ``"rc:vX.Y.Z"`` (version-pinned): drained when release-state.md
      "Last Released" is present and semver >= the captured version (latching /
      monotonic — immune to window-miss and monotonically advancing releases).
    - ``"rc"`` (bare, no version): reads "Active RC" from release-state.md.
      If an RC is in flight, captures it as the arm-time version by rewriting
      the HALT-AFTER file to ``rc:vX.Y.Z`` and returns False (not yet drained).
      If Active RC is "none", returns True: with no RC in flight the drain is
      already satisfied, and the caller's gate promotes.

    Args:
        event:              A canonical (lowercase) event token: 'rc', 'rc:vX.Y.Z',
                            'pm', 'coder', 'writer', 'tester', or 'cm'.
        project_root:       Filesystem path to the project root.  May be a string
                            or a ``pathlib.Path``.  Used for HALT-AFTER rewrite and
                            task scanning (role drain conditions).
        release_state_root: Optional path to the directory containing
                            ``release-state.md``.  When provided, this path is used
                            instead of *project_root* for the ``rc`` drain check.
                            Pass this when the HALT-AFTER sentinel lives at a
                            different scope than the project root (e.g. a root-scope
                            HALT-AFTER at ``$KANBAN_ROOT`` while release-state.md is
                            at ``$KANBAN_ROOT/projects/<name>/release-state.md``).
                            Defaults to *project_root* when absent or ``None``.

    Returns:
        ``True`` when the drain condition is satisfied.
        ``False`` when in-flight work is still present, or when the bare ``rc``
        token has just captured its arm-time version.

    Raises:
        ValueError: when *event* is not a supported token.
    """
    project_root = pathlib.Path(project_root)
    # Use release_state_root for release-state.md lookups when provided;
    # otherwise fall back to project_root (backward-compatible default).
    _release_state_dir = pathlib.Path(release_state_root) if release_state_root is not None else project_root

    if event == "rc" or event.startswith("rc:"):
        # release-state.md may live at a different path than the HALT-AFTER
        # sentinel (e.g. root-scope HALT-AFTER at $KANBAN_ROOT while
        # release-state.md is at $KANBAN_ROOT/projects/<name>/release-state.md).
        # _release_state_dir was resolved from the caller-supplied
        # release_state_root (or defaults to project_root when absent).
        release_state = _release_state_dir / "release-state.md"

        if event.startswith("rc:"):
            # Version-pinned: drain when Last Released >= captured version (semver,
            # latching/monotonic).  Uses semver >= comparison against the Last
            # Released field written by release.sh.
            captured_version = event[3:]  # strip "rc:" prefix
            last_released_raw = read_state_field(str(release_state), "Last Released")
            # Normalize both sides: strip rc/ prefix and leading v/V.
            # _normalize_version returns "" for empty/none values.
            captured_norm = _normalize_version(captured_version)
            released_norm = _normalize_version(last_released_raw)
            if not released_norm:
                # Empty or missing Last Released — no release has shipped yet;
                # do not drain (preserve pre-existing behaviour for absent field).
                drained = False
            else:
                try:
                    drained = _semver_ge(released_norm, captured_norm)
                except (ValueError, TypeError) as exc:
                    logger.warning(
                        "drain.check_drain rc (version-pinned): semver comparison "
                        "failed for released=%r captured=%r: %s — treating as not drained",
                        released_norm,
                        captured_norm,
                        exc,
                    )
                    drained = False
            logger.debug(
                "drain.check_drain rc (version-pinned): captured=%r "
                "last_released=%r captured_norm=%r released_norm=%r drained=%s",
                captured_version,
                last_released_raw,
                captured_norm,
                released_norm,
                drained,
            )
            return drained

        # Bare "rc" token — capture the arm-time version
        active_rc = read_state_field(str(release_state), "Active RC")
        if active_rc.lower() == "none":
            # No RC in flight — the operator's intent for HALT-AFTER rc is
            # "stop after the current RC finishes".  When there is no
            # current RC, the drain condition is already satisfied.  This
            # function only REPORTS that (returns True); it does not
            # promote.  Promotion is the RC-close gate's job
            # (rc_gate.evaluate, called from the wake loop or from CM at
            # ship time) so there is exactly one call site that ever
            # invokes promote() -- see rc_gate.py's module docstring for
            # why a second, independent promote() call here would double
            # up the audit-entry append once the gate also promotes.
            logger.info("drain.check_drain rc (bare): active_rc=none — " "no RC in flight; drain condition satisfied")
            return True

        # An RC is in flight — capture it by rewriting the HALT-AFTER file
        # Strip the "rc/" prefix from the branch name to get the version tag
        version_tag = active_rc
        if version_tag.lower().startswith("rc/"):
            version_tag = version_tag[3:]

        halt_after_path = project_root / _HALT_AFTER_FILENAME
        new_token = f"rc:{version_tag}"
        try:
            changed = write_halt_after(project_root, new_token)
            logger.info(
                "drain.check_drain rc (bare): captured arm-time version %r; " "rewrote HALT-AFTER to %r",
                version_tag,
                new_token,
            )
        except OSError as exc:
            logger.warning(
                "drain.check_drain rc (bare): could not rewrite HALT-AFTER at %s: %s",
                halt_after_path,
                exc,
            )
        else:
            if changed:
                # Never raises: a record that cannot be appended is a
                # stderr warning, and the capture above already stands.
                record_sentinel_write(
                    kanban_root_for_scope(project_root),
                    halt_after_path,
                    "drain_capture",
                )
        # Not yet drained — we just armed it with the version
        return False

    if event in ("pm", "coder", "writer", "tester", "cm"):
        still_working = _has_working_role(project_root, event)
        has_pending = _has_pending_role(project_root, event)
        # For per-agent tokens (coder, writer, tester, cm, pm), also block
        # drain whenever a PM-role task is in flight (BACKLOG, WAITING, or
        # WORKING).  PM may be decomposing work that will soon appear in the
        # target agent's queue; draining while that work is pending would cause
        # a false-positive HALT before the agent has had a chance to run the
        # decomposed tasks.
        pm_in_flight = _has_in_flight_pm(project_root)
        drained = not still_working and not has_pending and not pm_in_flight
        logger.debug(
            "drain.check_drain %s: still_working=%s has_pending=%s " "pm_in_flight=%s drained=%s",
            event,
            still_working,
            has_pending,
            pm_in_flight,
            drained,
        )
        return drained

    raise ValueError(
        f"check_drain: unsupported event token {event!r}. " f"Supported: rc, rc:vX.Y.Z, pm, coder, writer, tester, cm."
    )


_ROLE_TOKENS = ("pm", "coder", "writer", "tester", "cm")


def check_fleet_drain(event: str, project_roots: Iterable[str | pathlib.Path]) -> bool:
    """Return True when *event*'s drain condition holds in every one of *project_roots*.

    The drain of a sentinel at the kanban root, which stops every project at
    once. Each project is judged on its own ``tasks/`` and its own
    release-state.md, and nothing is written:

    - a role token (pm, coder, writer, tester, cm): :func:`check_drain`'s
      own condition, in each project;
    - bare ``rc``: each project's Active RC reads "none". The bare token
      captures nothing;
    - ``rc:vX.Y.Z``: each project is judged by the project-scope rule --
      its Last Released is at or past the version (semver) -- and has no
      RC open. Every project that does not yet satisfy it is logged with
      the version it waits for, so a project whose version line never
      reaches the version is named on every evaluation.

    Args:
        event:         A canonical (lowercase) event token, as for check_drain.
        project_roots: The project roots to judge -- for the wake loop and
                       CM, every project projects.cfg leaves enabled.

    Returns:
        ``True`` only when every project is drained. An empty
        *project_roots* is not drained: with no project to judge, the fleet
        is never halted on that.

    Raises:
        ValueError: when *event* is not a supported token.
    """
    rc_family = event == "rc" or event.startswith("rc:")
    if not rc_family and event not in _ROLE_TOKENS:
        raise ValueError(
            f"check_fleet_drain: unsupported event token {event!r}. "
            "Supported: rc, rc:vX.Y.Z, pm, coder, writer, tester, cm."
        )
    roots = [pathlib.Path(root) for root in project_roots]
    if not roots:
        logger.info("drain.check_fleet_drain %s: no project to judge; not drained", event)
        return False
    if event.startswith("rc:"):
        waiting = [root for root in roots if not _project_released_at_or_past(event, root)]
        if waiting:
            return False
    else:
        for root in roots:
            if rc_family:
                active_rc = read_state_field(str(root / "release-state.md"), "Active RC")
                drained = active_rc.strip().lower() == "none"
            else:
                drained = check_drain(event, root)
            if not drained:
                logger.info("drain.check_fleet_drain %s: not drained in project %s", event, root.name)
                return False
    logger.info("drain.check_fleet_drain %s: drained in all %d project(s)", event, len(roots))
    return True


def _project_released_at_or_past(event: str, root: pathlib.Path) -> bool:
    """Judge one project for a root ``rc:vX.Y.Z``: released at or past it, no RC open.

    The version test is :func:`check_drain`'s own project-scope rule (Last
    Released semver >= the version). A project that does not satisfy both
    halves is logged at INFO naming the version it waits for and its own
    Last Released and Active RC, so the operator sees what the root
    sentinel is waiting on.
    """
    version = event[3:]
    release_state = str(root / "release-state.md")
    active_rc = read_state_field(release_state, "Active RC").strip()
    released = check_drain(event, root)
    rc_closed = active_rc.lower() == "none"
    if released and rc_closed:
        return True
    last_released = read_state_field(release_state, "Last Released").strip() or "none"
    logger.info(
        "drain.check_fleet_drain %s: project %s waits for %s (Last Released %s, Active RC %s)",
        event,
        root.name,
        version,
        last_released,
        active_rc or "none",
    )
    return False
