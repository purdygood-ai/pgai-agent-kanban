"""
rollup_freshness.py — which token roll-ups no longer match the tokens.json they are built from.

A roll-up (``usage/daily/<day>.json``, ``usage/rc/<version>-tokens.json``,
``metrics/day/<day>.json``) is a snapshot of the task ``tokens.json`` files
on disk when it was written. A task that lands its ``tokens.json`` later is
left out until the roll-up is rebuilt, and a task whose record moves to
another day or release (a later dispatch re-stamps its timestamp; its
README's ``## Release Version`` changes) is still counted where it was. The
reports ask this module which roll-ups in their scope need a rebuild before
they read them.

A roll-up's **inputs** are the tasks that map to it now: for a day roll-up
the tasks whose ``tokens.json`` timestamp falls on that UTC day, for an RC
roll-up the tasks whose README ``## Release Version`` names that release --
the attribution both aggregators use
(:mod:`pgai_agent_kanban.metrics.task_tokens`), live and archived task
folders alike.

A roll-up is never rebuilt into less than it holds. A task it counted whose
``tokens.json`` is gone from the project (its folder was purged) is carried
into a rebuild from the roll-up's own per-task figures -- each ``tasks``
entry of an RC roll-up, each ``task_figures`` entry of a day roll-up
(:mod:`pgai_agent_kanban.metrics.saved_task_figures`) -- while every other
task is recomputed, so such a roll-up is rebuilt by the rules below like any
other. An existing roll-up is **kept as saved** only when a rebuild would
drop history neither the task folders nor its per-task figures hold
(:func:`kept_reason` says why when its inputs have changed since it was
written, so a rule below would otherwise rebuild it) --

  * it names the tasks it counted (``task_ids`` in a day roll-up, the
    ``task_id`` of each ``tasks`` entry in an RC roll-up) and one of them
    has no ``tokens.json`` anywhere in the project now and no figures of
    its own in the roll-up; or
  * it does not name its tasks and no input maps to it now (every task it
    counted was purged, or the roll-up predates ``task_ids``).

Otherwise a roll-up is **stale** when:

  * its file is missing;
  * its mtime is older than the newest ``tokens.json`` among its inputs;
  * it names the tasks it counted and one of its inputs is not among them,
    or one of them is a task of the project that now maps elsewhere (a task
    dispatched again on a later day is counted on that day only);
  * it does not name its tasks, and a ``tokens.json`` of the project that
    does not map to it is newer than it -- a re-recorded task that may have
    left it. When it carries a task count (``tasks.total``, the metrics day
    roll-up), it is stale on that only when the count differs from its
    inputs'.

Everything here reads; nothing is written. The aggregators do the rebuilding.

Usage (CLI -- what ``metrics-report.sh --day`` runs)::

    python3 -m pgai_agent_kanban.metrics.rollup_freshness day --tasks-dir DIR --day YYYY-MM-DD ROLLUP

prints ``stale`` or ``fresh`` and exits 0; exit 2 is a usage error.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import sys
from collections.abc import Iterable, Sequence

# Run by file path, this module has no parent package and only its own
# directory is on sys.path. Put this file's own package root -- the
# directory holding the pgai_agent_kanban/ this file sits in -- first, so
# the imports below resolve from the same tree, never another. Imported as
# a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.metrics.saved_task_figures import held_task_ids  # noqa: E402
from pgai_agent_kanban.metrics.task_tokens import (  # noqa: E402
    TOKENS_JSON,
    normalise_version,
    record_timestamp,
    scan_tasks,
    timestamp_utc_day,
)

__all__ = [
    "TokensInput",
    "day_inputs",
    "kept_reason",
    "needs_rebuild",
    "rc_inputs",
    "recorded_tasks",
    "scan_inputs",
    "stale_days",
]

STALE = "stale"
FRESH = "fresh"


@dataclasses.dataclass(frozen=True)
class TokensInput:
    """One task's ``tokens.json`` as a roll-up input.

    Attributes:
        day:        The UTC day (``YYYY-MM-DD``) its timestamp falls on; None
                    when it has no parseable timestamp.
        rc_version: The release it is attributed to (``vX.Y.Z``); ``""`` when none.
        mtime:      The file's modification time.
        task_id:    The task folder's name, the ``task_id`` the roll-ups record.
    """

    day: str | None
    rc_version: str
    mtime: float
    task_id: str = ""


def scan_inputs(tasks_dir: pathlib.Path) -> list[TokensInput]:
    """Every task ``tokens.json`` under *tasks_dir* (and the project's archive), as roll-up inputs."""
    inputs: list[TokensInput] = []
    for record in scan_tasks(pathlib.Path(tasks_dir)):
        try:
            mtime = (record["task_dir"] / TOKENS_JSON).stat().st_mtime
        except OSError:
            continue
        day = timestamp_utc_day(record_timestamp(record))
        version = normalise_version(record.get("rc_version") or "")
        inputs.append(TokensInput(day.isoformat() if day else None, version, mtime, str(record["task_id"])))
    return inputs


@dataclasses.dataclass(frozen=True)
class _Recorded:
    """What a roll-up says about the tasks it counted: their IDs, or only how many.

    ``held`` names the tasks whose own figures it holds, which a rebuild can
    carry when their folder is gone.
    """

    task_ids: frozenset[str] | None = None
    count: int | None = None
    held: frozenset[str] = frozenset()


def _read_recorded(rollup: pathlib.Path) -> _Recorded:
    """The tasks *rollup* records; both fields None when it records neither or cannot be read."""
    try:
        data = json.loads(pathlib.Path(rollup).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return _Recorded()
    if not isinstance(data, dict):
        return _Recorded()
    ids = data.get("task_ids")
    if isinstance(ids, list):
        return _Recorded(task_ids=frozenset(str(i) for i in ids), held=held_task_ids(data))
    tasks = data.get("tasks")
    if isinstance(tasks, list):
        return _Recorded(
            task_ids=frozenset(str(t.get("task_id")) for t in tasks if isinstance(t, dict)), held=held_task_ids(data)
        )
    if isinstance(tasks, dict) and isinstance(tasks.get("total"), int) and not isinstance(tasks["total"], bool):
        return _Recorded(count=tasks["total"])
    return _Recorded()


def recorded_tasks(rollup: pathlib.Path) -> frozenset[str] | None:
    """The task IDs *rollup* says it counted; None when it does not name them."""
    return _read_recorded(rollup).task_ids


def _shrink_reason(rollup: pathlib.Path, own: list[TokensInput], project_inputs: list[TokensInput]) -> str | None:
    """Why a rebuild of the existing *rollup* would drop history nothing else holds; None if not.

    A task it counted that is gone from the project but whose own figures
    it holds is carried by the rebuild, so it is no reason to keep it.
    """
    if not pathlib.Path(rollup).is_file():
        return None
    recorded = _read_recorded(rollup)
    if recorded.task_ids is not None:
        existing = {i.task_id for i in own} | {i.task_id for i in project_inputs}
        lost = recorded.task_ids - existing - recorded.held
        if lost:
            return (
                f"{len(lost)} of the {len(recorded.task_ids)} task(s) it counts no longer exist "
                "and it holds no figures of their own to carry"
            )
        return None
    if not own:
        return "it names no tasks and no task tokens.json falls in its scope now"
    return None


def _stale(rollup: pathlib.Path, own: list[TokensInput], project_inputs: list[TokensInput]) -> bool:
    """True when *rollup* no longer matches its inputs (the module docstring's staleness rules)."""
    try:
        written = pathlib.Path(rollup).stat().st_mtime
    except OSError:
        return True
    newest = max((i.mtime for i in own), default=None)
    if newest is not None and written < newest:
        return True
    own_ids = {i.task_id for i in own}
    elsewhere = [i for i in project_inputs if i.task_id not in own_ids]
    recorded = _read_recorded(rollup)
    if recorded.task_ids is not None:
        if own_ids - recorded.task_ids:
            return True
        return any(i.task_id in recorded.task_ids for i in elsewhere)
    if recorded.count is not None and recorded.count == len(own):
        return False
    return any(i.mtime > written for i in elsewhere)


def kept_reason(
    rollup: pathlib.Path,
    inputs: Iterable[TokensInput],
    project_inputs: Iterable[TokensInput] = (),
) -> str | None:
    """Why *rollup* is read as saved although its inputs changed since it was written; None otherwise.

    It is kept rather than rebuilt when a rebuild would shrink it (the
    module docstring's rules); a roll-up that still matches its inputs, or
    that a rebuild would not shrink, gets None.

    Args:
        rollup:         The roll-up file; a missing one is never kept.
        inputs:         The tasks that map to it now.
        project_inputs: Every task ``tokens.json`` of the project (may include
                        *inputs*); a task it names that is in neither is gone.
    """
    own, everything = list(inputs), list(project_inputs)
    reason = _shrink_reason(rollup, own, everything)
    return reason if reason is not None and _stale(rollup, own, everything) else None


def needs_rebuild(
    rollup: pathlib.Path,
    inputs: Iterable[TokensInput],
    project_inputs: Iterable[TokensInput] = (),
) -> bool:
    """True when *rollup* is stale and a rebuild would not shrink it (the module docstring's rules).

    Args:
        rollup:         The roll-up file.
        inputs:         The tasks that map to it now.
        project_inputs: Every task ``tokens.json`` of the project (may include
                        *inputs*); without them a task that moved away from
                        the roll-up is not noticed, and every task it names
                        outside *inputs* reads as gone.
    """
    own, everything = list(inputs), list(project_inputs)
    return _stale(rollup, own, everything) and _shrink_reason(rollup, own, everything) is None


def day_inputs(inputs: Iterable[TokensInput], day: str) -> list[TokensInput]:
    """The inputs whose timestamp falls on the UTC *day*."""
    return [i for i in inputs if i.day == day]


def rc_inputs(inputs: Iterable[TokensInput], version: str) -> list[TokensInput]:
    """The inputs attributed to the release *version* (a missing ``v`` is added)."""
    wanted = normalise_version(version)
    return [i for i in inputs if i.rc_version == wanted]


def stale_days(rollup_dir: pathlib.Path, inputs: Sequence[TokensInput], first: str, last: str) -> list[str]:
    """The days from *first* to *last* (inclusive) whose roll-up is stale.

    The roll-up of day D is ``<rollup_dir>/<D>.json``. A day is considered
    when it has inputs or a roll-up file; a day with neither has nothing to
    build. A roll-up file left with no input -- every task it counted now
    maps to another day -- is stale, so its rebuild empties it; one that
    :func:`kept_reason` keeps (a task it counted is gone, or it names no
    tasks) is not.
    """
    inputs = list(inputs)
    rollup_dir = pathlib.Path(rollup_dir)
    days = {i.day for i in inputs if i.day is not None and first <= i.day <= last}
    if rollup_dir.is_dir():
        days.update(
            p.stem for p in rollup_dir.glob("*.json") if len(p.stem) == 10 and first <= p.stem <= last
        )
    return [
        day for day in sorted(days) if needs_rebuild(rollup_dir / f"{day}.json", day_inputs(inputs, day), inputs)
    ]


def main(argv: list[str] | None = None) -> int:
    """Print ``stale`` or ``fresh`` for one day roll-up (see the module docstring)."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.metrics.rollup_freshness",
        description="Say whether a token roll-up no longer matches the tokens.json files it is built from.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    day = subparsers.add_parser(
        "day",
        help="one day's roll-up",
        description=(
            "Print 'stale' when ROLLUP is missing, older than the newest tokens.json whose "
            "timestamp falls on DAY, or still counts a task now recorded on another day; else 'fresh'. "
            "A roll-up a rebuild would shrink -- a task it counts is gone and it holds no figures of that "
            "task's own, or it names no tasks and no tokens.json falls on DAY -- is 'fresh'."
        ),
    )
    day.add_argument("rollup", metavar="ROLLUP", help="the roll-up, e.g. projects/<name>/metrics/day/2026-11-22.json")
    day.add_argument("--tasks-dir", required=True, help="the project's tasks/ directory")
    day.add_argument("--day", required=True, metavar="YYYY-MM-DD", help="the UTC day the roll-up covers")
    args = parser.parse_args(argv)
    inputs = scan_inputs(pathlib.Path(args.tasks_dir))
    print(STALE if needs_rebuild(pathlib.Path(args.rollup), day_inputs(inputs, args.day), inputs) else FRESH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
