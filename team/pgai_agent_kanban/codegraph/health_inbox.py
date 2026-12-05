"""
health_inbox.py — keep one project's operator inbox in step with its code-graph health record.

The OVERWATCH check ``check-code-graph-health.sh`` runs :mod:`.health`, then
this module, both through ``pp_run_ops``. :func:`reconcile` reads the verdict
the health record holds and changes the project's operator inbox only through
:mod:`pgai_agent_kanban.overwatch.inbox` (``list_open``, ``write_entry``,
``answer_entry``, ``close_entry``). Every entry it writes has the Source
:data:`SOURCE`.

What each verdict does
----------------------
``degraded``           opens one entry for the failing probe, written with ``once``: an open entry for the
                       same project and probe already in the inbox is kept and nothing is written. A
                       different failing probe opens its own entry. A record written with repairs off
                       (a HALT, ``--no-repair``) opens nothing: a repair it did not try might fix the graph.
``healthy``,           closes every open :data:`SOURCE` entry. One with no answer is first answered
``repaired``,          ``healthy again at <UTC time>`` (the record's ``checked_at``); one the operator
``not applicable``     already answered keeps that answer. With no open entry nothing is read or written
                       beyond the inbox file, and a missing inbox file stays missing.
``build in progress``  changes nothing; the next run decides.

The entry
---------
The question names the project and the failing probe and nothing that changes
between runs, so ``once`` matches it on every later run. The meanwhile field
names the probe's reason and the repairs tried. The how-to-answer field gives
the two ways out: the command that fixes it, runnable as printed
(``<kanban root>/scripts/code-graph.sh --project NAME rebuild``, ``refresh`` or
``health`` after the edit the reason calls for; for the ``plugins`` probe, the
failing plugins its reason names, each with its file, to fix before the
``rebuild``), or ``enabled = false`` under ``[codegraph]`` in the project's
``project.cfg``. Answering it is optional; the check closes it.

The Source names no bug or priority item, so answering an entry changes no
intake file (:func:`.inbox.answer_entry`).

Command line
------------
::

    python3 -m pgai_agent_kanban.codegraph.health_inbox --project NAME [--kanban-root PATH]

Reads ``projects/NAME/codegraph/health.json`` and prints one line on stdout:
what changed (:meth:`InboxChange.line`), or ``-`` when nothing did. Exit 0 on
success; 1 when the record is missing or unreadable or the inbox could not be
read or written, with one line on stdout saying why and nothing half-written
(every inbox write is atomic); 2 for a usage error.

Public API
----------
``SOURCE``, ``HEALTHY_AGAIN``
``InboxChange``
``entry_fields(project, record, *, kanban_root=None) -> dict[str, str]``
``reconcile(project, record, *, kanban_root=None) -> InboxChange``
``main(argv=None) -> int``
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import pathlib
import re
import shlex
import sys
from collections.abc import Mapping, Sequence
from typing import Any

if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.codegraph import census, dispatch, health  # noqa: E402
from pgai_agent_kanban.codegraph.extractors import plugins  # noqa: E402
from pgai_agent_kanban.lib.text import one_line  # noqa: E402
from pgai_agent_kanban.lib.timeutil import utc_now_iso  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.overwatch import inbox  # noqa: E402

__all__ = ["HEALTHY_AGAIN", "SOURCE", "InboxChange", "entry_fields", "main", "reconcile"]

#: The Source of every entry this module writes, and the one it closes.
SOURCE = "code-graph-health"
#: The answer recorded on an unanswered entry when the graph is healthy again; ``{at}`` is the UTC time.
HEALTHY_AGAIN = "healthy again at {at}"

_MODULE = "pgai_agent_kanban.codegraph.health_inbox"
_EXAMPLE_PROJECT = "pgai-agent-kanban"
_CLOSING_VERDICTS = frozenset({health.VERDICT_HEALTHY, health.VERDICT_REPAIRED, health.VERDICT_NOT_APPLICABLE})
_EXIT_FAILED = 1
# One ``<plugin> (<stage>): `` failure the plugins probe names, after ``failed:`` or a ``;`` between failures.
_PLUGIN_FAILURE_RE = re.compile(
    rf"(?:failed:|;)\s*([\w.-]+)\s+\((?:{plugins.IMPORT}|{plugins.REGISTER}|{plugins.EXTRACT})\):"
)


@dataclasses.dataclass(frozen=True)
class InboxChange:
    """What :func:`reconcile` did: the entry opened, the open entry kept, the entries closed."""

    opened: str | None = None
    kept: str | None = None
    closed: tuple[str, ...] = ()

    def line(self) -> str:
        """One line for the sweep: ``inbox: opened INBOX-0001``, ``inbox: INBOX-0001 still open``,
        ``inbox: closed INBOX-0001, INBOX-0002 (healthy again)``, or ``-`` when nothing changed."""
        if self.opened:
            return f"inbox: opened {self.opened}"
        if self.kept:
            return f"inbox: {self.kept} still open"
        if self.closed:
            return f"inbox: closed {', '.join(self.closed)} (healthy again)"
        return "-"


def _probe_reason(record: Mapping[str, Any], probe: str) -> str:
    """The failing probe's own reason; the record's reason, without its ``<probe>: `` prefix, when absent."""
    for item in record.get("probes") or ():
        if isinstance(item, Mapping) and item.get("probe") == probe and item.get("reason"):
            return one_line(item["reason"])
    reason = one_line(record.get("reason") or "")
    return reason.removeprefix(f"{probe}: ") or "no reason recorded"


def _repairs_tried(record: Mapping[str, Any]) -> str:
    phrases = [
        f"{item.get('repair', '?')} for {item.get('probe', '?')} {item.get('outcome', '?')} "
        f"({one_line(item.get('reason') or '')})"
        for item in record.get("repairs") or ()
        if isinstance(item, Mapping)
    ]
    return "; ".join(phrases) or "none"


def _failed_plugins(record: Mapping[str, Any]) -> list[str]:
    """The project extractor plugins the plugins probe's reason names as failing, in order, each once."""
    return list(dict.fromkeys(_PLUGIN_FAILURE_RE.findall(_probe_reason(record, "plugins"))))


def _plugin_phrase(kanban: pathlib.Path, project: str, record: Mapping[str, Any]) -> str:
    """``the project extractor plugin bar_raises (<its file>)``; ``... named above`` when the reason names none."""
    names = _failed_plugins(record)
    if not names:
        return "the project extractor plugin named above"
    where = plugins.plugin_dir(kanban / "projects" / project)
    named = [f"{name} ({shlex.quote(str(where / f'{name}.py'))})" for name in names]
    listed = named[0] if len(named) == 1 else f"{', '.join(named[:-1])} and {named[-1]}"
    return f"the project extractor plugin{'s' if len(named) > 1 else ''} {listed}"


def _fix(kanban: pathlib.Path, project: str, record: Mapping[str, Any], probe: str) -> str:
    """The first way out: what to change, if anything, and the command that then fixes it, runnable as printed."""
    verb = f"{shlex.quote(str(kanban / 'scripts' / 'code-graph.sh'))} --project {shlex.quote(project)}"
    if not record.get("root"):
        cfg = shlex.quote(str(kanban / "projects" / project / "project.cfg"))
        return f"correct [project] dev_tree_path in {cfg}, then run {verb} health"
    if probe == "current":
        return f"run {verb} refresh"
    if probe == "plugins":
        return f"fix {_plugin_phrase(kanban, project, record)}, then run {verb} rebuild"
    if probe == "headroom":
        cfg = shlex.quote(str(kanban / "kanban.cfg"))
        return (
            f"raise [{census.SECTION}] {dispatch.KEY_DISPATCH_BUILD_SECONDS} in {cfg} "
            f"(now {record.get('box_seconds')}), then run {verb} health"
        )
    return f"run {verb} rebuild"


def entry_fields(
    project: str, record: Mapping[str, Any], *, kanban_root: str | os.PathLike[str] | None = None
) -> dict[str, str]:
    """The ``source``, ``question``, ``meanwhile`` and ``how_to_answer`` of the entry for a ``degraded`` *record*.

    The question names only the project and the failing probe, so ``write_entry(once=True)`` finds the
    entry an earlier run opened for the same probe.
    """
    kanban = health._kanban(kanban_root)
    probe = record.get("failing_probe") or "built"
    project_cfg = shlex.quote(str(kanban / "projects" / project / "project.cfg"))
    return {
        "source": SOURCE,
        "question": (
            f"The dev-tree code graph of project {project} is degraded: its {probe} probe still fails after the "
            "health check's repairs. Fix the graph, or turn it off for this project?"
        ),
        "meanwhile": (
            f"The {probe} probe found: {_probe_reason(record, probe)}. Repairs tried: {_repairs_tried(record)}. "
            "Agents carry on without the graph, scanning the tree instead, and every OVERWATCH sweep checks it again."
        ),
        "how_to_answer": (
            f"Either fix it: {_fix(kanban, project, record, probe)}. Or turn the graph off for this project: set "
            f"enabled = false under [{census.SECTION}] in {project_cfg}. No answer is needed: the check closes this "
            "entry on the first sweep that finds the graph healthy, repaired or not applicable."
        ),
    }


def _is_ours(entry: inbox.InboxEntry) -> bool:
    return " ".join(entry.source.split()) == SOURCE


def reconcile(
    project: str, record: Mapping[str, Any], *, kanban_root: str | os.PathLike[str] | None = None
) -> InboxChange:
    """Open, keep or close *project*'s :data:`SOURCE` inbox entries as *record*'s verdict says (module docstring).

    Raises:
        InboxError: the inbox could not be read or written (:mod:`pgai_agent_kanban.overwatch.inbox`); an entry
            closed before the failure stays closed, the one that failed is unchanged.
        ValueError: *record* holds no verdict this module knows.
    """
    verdict = record.get("verdict")
    ctx = OpsContext(kanban_root=health._kanban(kanban_root))
    if verdict == health.VERDICT_DEGRADED:
        if not record.get("repair_allowed"):
            return InboxChange()
        before = {entry.entry_id for entry in inbox.list_open(ctx, project)}
        entry = inbox.write_entry(ctx, project, once=True, **entry_fields(project, record, kanban_root=kanban_root))
        return InboxChange(kept=entry.entry_id) if entry.entry_id in before else InboxChange(opened=entry.entry_id)
    if verdict == health.VERDICT_BUILD_IN_PROGRESS:
        return InboxChange()
    if verdict not in _CLOSING_VERDICTS:
        known = ", ".join(sorted({health.VERDICT_DEGRADED, health.VERDICT_BUILD_IN_PROGRESS, *_CLOSING_VERDICTS}))
        raise ValueError(f"the health record of project {project} holds the verdict {verdict!r}, not one of {known}")
    answer = HEALTHY_AGAIN.format(at=record.get("checked_at") or utc_now_iso())
    closed: list[str] = []
    for entry in inbox.list_open(ctx, project):
        if not _is_ours(entry):
            continue
        if not entry.answer:
            inbox.answer_entry(ctx, project, entry.entry_id, answer)
        closed.append(inbox.close_entry(ctx, project, entry.entry_id).entry_id)
    return InboxChange(closed=tuple(closed))


def _parser() -> argparse.ArgumentParser:
    prog = f"python3 -m {_MODULE}"
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            f"Bring the project's operator inbox in step with projects/<name>/codegraph/{health.HEALTH_FILE}: a "
            f"degraded graph opens one {SOURCE} entry per failing probe, a healthy, repaired or not applicable one "
            "closes them."
        ),
        epilog=(
            "stdout: one line naming the entry opened, kept or closed, or - when nothing changed. Exit 0 on "
            "success, 1 when the record or the inbox could not be read or written (the line says why), 2 for a "
            "usage error.\n"
            f"Example: {prog} --project {_EXAMPLE_PROJECT}"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--project", required=True, metavar="NAME", help="the kanban project whose inbox to update")
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="the kanban root (default: KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry: reconcile the inbox with the record and print what changed; exit 1 when it could not."""
    args = _parser().parse_args(argv)
    kanban_root = args.kanban_root or None
    try:
        record = health.read_record(args.project, kanban_root=kanban_root)
        if record is None:
            path = health.record_path(args.project, kanban_root=kanban_root)
            print(f"inbox not updated: no health record at {path}")
            return _EXIT_FAILED
        change = reconcile(args.project, record, kanban_root=kanban_root)
    except inbox.InboxError as exc:
        print(f"inbox not updated: {exc.error}: {one_line(exc.message)}")
        return _EXIT_FAILED
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"inbox not updated: {one_line(exc) or type(exc).__name__}")
        return _EXIT_FAILED
    print(change.line())
    return 0


if __name__ == "__main__":
    sys.exit(main())
