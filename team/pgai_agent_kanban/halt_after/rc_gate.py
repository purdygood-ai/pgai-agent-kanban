#!/usr/bin/env python3
"""
rc_gate.py — RC-close gate for HALT-AFTER promotion.

drain.check_drain() answers "is the per-event condition satisfied right
now"; this module answers the separate question "may that satisfaction act
right now". The two are decoupled on purpose: a role-token drain (coder,
writer, tester, cm, pm) can become satisfied at any point in an open RC --
CODER's queue can go empty for a moment between tasks while a release is
still in flight on the branch -- and promoting on that moment would freeze
the chain with a half-built RC and no agent left to finish it. That is
exactly the failure this module exists to prevent.

The invariant is universal across every HALT-AFTER token: bare ``rc``,
versioned ``rc:vX.Y.Z``, and all five role tokens wait for the project's
Active RC to read "none" before a satisfied drain is allowed to promote.
No token promotes immediately while an RC is open.

Deferring a satisfied drain must never lose it.  Once a wake evaluation
observes the drain condition true while an RC is open, it writes a latch
file (``HALT-AFTER.rc-gate``, sibling to the sentinel itself) recording the
verbatim token that was satisfied.  Every subsequent evaluation that finds
the latch present skips re-deriving the condition entirely -- it only
checks whether the RC has since closed -- so a role-token drain that later
flips back to "not satisfied" (a new task lands for that role) cannot undo
a promotion that already earned its place in line.

A latch is honoured only while the HALT-AFTER sentinel it was latched
against still names the same token.  When the operator re-arms HALT-AFTER
with a different token, or removes it, the latch is stale: evaluate()
removes it and evaluates the current sentinel afresh, so a stale token never
promotes a HALT at the wrong time.  Re-arming through the operator verb
(``ops.write.halt_after``) clears the latch at write time when the token
changes or no sentinel was in place, and the CLI entry point
(``python3 -m halt_after``) clears it whenever the sentinel is absent or
unreadable as a token; ``clear_latch`` is the one way both do it.  The
wake's scope resolver (``pgai_halt_after_resolve_scope_root`` in
team/scripts/lib/halt_after_invoke.sh), which runs every firing before the
CLI is reached, removes a latch at any scope with no HALT-AFTER, so a
sentinel removed by hand never leaves a latch for a later arm of the same
token.  Otherwise the latch is removed only by promote() succeeding.

HALT-AFTER is for one project: a sentinel is judged on its own project
alone. Asked about a sentinel for another directory (one at the kanban root
evaluated for a project), evaluate() judges nothing and answers NOT_DRAINED
with the warning that the file is ignored (sentinel.root_sentinel_warning).

A satisfied, ungated drain promotes through promote.promote_unless_halted:
when a HALT is already in place (another writer's, or a concurrent
evaluation's), the outcome is HALT_PRESENT and HALT-AFTER and any latch are
kept, so the promotion happens on the first evaluation after that HALT is
cleared.

Two call sites invoke evaluate():

  - The wake loop, once per project per wake
    (team/scripts/lib/wake_project.sh, _check_halt_after_for_project),
    via the ``python3 -m halt_after`` CLI, while that wake holds the
    project's repo lock.
  - CM, synchronously at ship time (team/scripts/lib/cm/release_close.sh,
    Step 12c), right after Active RC is rewritten to "none" and Last
    Released is updated.  The version-pinned rc:vX.Y.Z token in particular
    needs this synchronous spend: a follow-on RC can open before the wake
    loop's next firing, and once it does, Active RC reads a new version
    again and the wake-loop's own RC-close window has already closed
    ("Back-to-back RCs do not defer the drain" -- team/SOP.md, HALT-AFTER
    family). Calling the exact same evaluator from both places keeps this
    to one implementation instead of two that could drift.
"""

import dataclasses
import enum
import logging
import pathlib

from pgai_agent_kanban.cm.read_state_field import read_state_field

from .drain import check_drain
from .promote import promote_unless_halted
from .sentinel import root_sentinel_warning
from .token import parse_token

logger = logging.getLogger(__name__)

_LATCH_FILENAME = "HALT-AFTER.rc-gate"
_SENTINEL_FILENAME = "HALT-AFTER"


class RcGateOutcome(enum.Enum):
    """The four things one evaluate() call can conclude.

    HALT_PRESENT: the drain is satisfied and the gate open, but a HALT this
    call did not write is already in place; HALT-AFTER (and any latch) is
    kept for the first evaluation after that HALT is cleared.
    """

    PROMOTED = "promoted"
    DEFERRED = "deferred"
    NOT_DRAINED = "not-drained"
    HALT_PRESENT = "halt-present"


@dataclasses.dataclass(frozen=True)
class RcGateResult:
    """The outcome of one evaluate() call, plus the event it acted on.

    ``event`` is the canonical token that was (or will be, once the RC
    closes) promoted -- the latched token when a latch already existed,
    otherwise the token check_drain was called with.
    """

    outcome: RcGateOutcome
    event: str


def _latch_path(project_root: pathlib.Path) -> pathlib.Path:
    return project_root / _LATCH_FILENAME


def clear_latch(project_root: "str | pathlib.Path") -> bool:
    """Remove the rc-gate latch beside *project_root*'s HALT-AFTER, if any.

    Returns True when a latch was removed, False when there was none or it
    could not be removed (the failure is logged; a latch that survives is
    still checked against the sentinel by evaluate()).
    """
    latch_path = _latch_path(pathlib.Path(project_root))
    try:
        latch_path.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("rc_gate: could not remove latch file %s: %s", latch_path, exc)
        return False
    return True


def _current_sentinel_token(project_root: "pathlib.Path") -> "str | None":
    """The canonical token the HALT-AFTER sentinel names now, or None.

    None when the sentinel is absent, unreadable, or not a valid token.
    """
    try:
        content = (project_root / _SENTINEL_FILENAME).read_text(encoding="utf-8")
    except OSError:
        return None
    return parse_token(content)


def rc_is_open(release_state_root: "str | pathlib.Path") -> bool:
    """Return True when the project has an in-flight RC.

    Reads ``## Active RC`` from *release_state_root*/release-state.md.
    Anything other than the literal (case-insensitive) ``none`` counts as
    open -- including a missing file or missing field, which
    ``read_state_field`` already normalises to the string ``"none"`` (so a
    project with no release-state.md at all reads as RC-closed, matching
    the conservative default drain.py itself uses for "nothing has shipped
    yet").
    """
    release_state_root = pathlib.Path(release_state_root)
    active_rc = read_state_field(str(release_state_root / "release-state.md"), "Active RC")
    return active_rc.strip().lower() != "none"


def _same_path(left: pathlib.Path, right: pathlib.Path) -> bool:
    return left.resolve(strict=False) == right.resolve(strict=False)


def _read_latch(latch_path: pathlib.Path) -> str | None:
    """The latched token, "" for an empty latch, or None when there is no latch."""
    try:
        return latch_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def evaluate(
    project_root: "str | pathlib.Path",
    release_state_root: "str | pathlib.Path",
    event: str,
) -> RcGateResult:
    """Evaluate one HALT-AFTER wake cycle for *event*, gated on RC close.

    Args:
        project_root:       Filesystem path to the scope root -- where the
                            HALT-AFTER sentinel, the HALT file, and the
                            rc-gate latch file all live.
        release_state_root: Filesystem path to the project directory
                            containing release-state.md: the same directory
                            as *project_root*. Any other directory means a
                            sentinel outside its project (one at the kanban
                            root), which is ignored: NOT_DRAINED, with the
                            warning.
        event:              The canonical token parsed from the HALT-AFTER
                            file's contents (token.parse_token's output).
                            Ignored when a latch from an earlier evaluation
                            is already on disk and still matches the
                            sentinel -- the latched token wins, per the
                            "deferring must not lose it" invariant. A latch
                            whose token is not the one the HALT-AFTER file
                            names now (re-armed or removed) is stale: it is
                            removed and *event* is evaluated afresh.

    Returns:
        An RcGateResult naming what happened and which event it concerns.

    Raises:
        ValueError: propagated from check_drain for an unsupported token
                    (only when no latch is present -- a latched call never
                    re-derives the condition, so it never re-raises this).
    """
    project_root = pathlib.Path(project_root)
    release_state_root = pathlib.Path(release_state_root)
    latch_path = _latch_path(project_root)

    if not _same_path(project_root, release_state_root):
        logger.warning("%s", root_sentinel_warning(project_root))
        return RcGateResult(RcGateOutcome.NOT_DRAINED, event)

    latch = _read_latch(latch_path)
    if latch is not None:
        latched_event = latch or event
        current_token = _current_sentinel_token(project_root)
        if current_token != latched_event:
            logger.info(
                "rc_gate.evaluate: latch for event=%r is stale — HALT-AFTER now names %r — "
                "removing the latch and evaluating the current sentinel",
                latched_event,
                current_token if current_token is not None else "nothing",
            )
            clear_latch(project_root)
            return _evaluate_unlatched(project_root, event)
        if rc_is_open(project_root):
            logger.info(
                "rc_gate.evaluate: drain already latched for event=%r; " "RC still open — promotion stays deferred",
                latched_event,
            )
            return RcGateResult(RcGateOutcome.DEFERRED, latched_event)
        logger.info(
            "rc_gate.evaluate: RC closed — promoting latched drain for event=%r",
            latched_event,
        )
        if not promote_unless_halted(project_root, latched_event):
            return RcGateResult(RcGateOutcome.HALT_PRESENT, latched_event)
        try:
            latch_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning(
                "rc_gate.evaluate: could not remove latch file %s after promotion: %s",
                latch_path,
                exc,
            )
        return RcGateResult(RcGateOutcome.PROMOTED, latched_event)

    return _evaluate_unlatched(project_root, event)


def _evaluate_unlatched(project_root: pathlib.Path, event: str) -> RcGateResult:
    """evaluate() with no (valid) latch on disk: derive the drain afresh through check_drain.

    check_drain may capture a bare ``rc`` as the version in flight.
    """
    latch_path = _latch_path(project_root)
    if not check_drain(event, project_root, project_root):
        return RcGateResult(RcGateOutcome.NOT_DRAINED, event)

    if rc_is_open(project_root):
        logger.info(
            "rc_gate.evaluate: drain satisfied for event=%r but Active RC is "
            "open — deferring promotion to RC close and latching the result",
            event,
        )
        try:
            latch_path.write_text(event + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning(
                "rc_gate.evaluate: could not write latch file %s: %s — "
                "the satisfied drain may be lost if the RC closes before "
                "the condition is re-observed satisfied",
                latch_path,
                exc,
            )
        return RcGateResult(RcGateOutcome.DEFERRED, event)

    if not promote_unless_halted(project_root, event):
        return RcGateResult(RcGateOutcome.HALT_PRESENT, event)
    return RcGateResult(RcGateOutcome.PROMOTED, event)
