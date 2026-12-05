"""
health.py — check one project's watched code graph with five probes, repair it within the build time box, record it.

The watched graph is the graph of the project's dev-tree root, its
``[project] dev_tree_path`` (the root ``cm/open-rc.sh`` prebuilds). A task
worktree's graph is built at dispatch and is never checked here.

:func:`check` runs the probes in order, makes the repairs a failing probe
allows, and writes the health record to
``<kanban root>/projects/<project>/codegraph/health.json``.

Reading and building
--------------------
The graph is read only through :func:`.query.status`, :func:`.repomap.repo_map`
and :func:`.query.where`; the dev tree's ``HEAD`` commit comes from the
builder's own listing (:func:`.builder.list_files`), never from a git call of
this module's. A repair is a ``refresh`` or a ``rebuild`` made by
:func:`.dispatch.prepare`: the build runs as a child process under
``kanban.cfg [codegraph] dispatch_build_seconds``
(:func:`.dispatch.resolve_build_seconds`) and is stopped past it, exactly as a
dispatch build is. The refresh is the dispatch's own build step; the rebuild
is this module's ``--rebuild-step``, which calls :func:`.builder.rebuild`.
Nothing is written outside ``projects/<project>/codegraph/``: the record,
and what the builder's refresh and rebuild write in the cache.

The verdict
-----------
``not applicable``     ``[codegraph] enabled = false``, or ``status`` reports the graph ``unavailable``
                       by a coverage rule (``main_language_uncovered``, ``coverage_below_floor``) with no
                       project plugin failing. Nothing is probed or repaired.
``build in progress``  a build of the root is running: a ``graph.sqlite.building-<pid>`` scratch file
                       whose writer is a running code-graph build (its pid alive and its command line
                       naming the code graph, :func:`.builder.build_writer_running`), found before the
                       probes or before a repair. No build is started and nothing more is probed; the
                       next run decides. Before it decides, every run removes the scratch files whose
                       writer is not a running build (:func:`.builder.clear_stale_builds`), with repairs
                       off too, so a file a stopped build left never holds the check back.
``healthy``            every probe passed and no repair ran.
``repaired``           a repair ran and every probe then passed.
``degraded``           a probe still fails; ``failing_probe`` and ``reason`` say which and why.

A graph that ``status`` reports unavailable by a coverage rule while it lists
``plugin_failures`` is ruled out by the failing project plugin, not by the
build: ``built`` fails, no repair is made (or none after the one that found
it), and ``plugins`` is the failing probe, its reason naming the plugin and
its error, then why the graph is not built. The probes between and after
read ``not run``.

A dev-tree root the builder refuses (unset, relative, not a directory, or
holding the cache) is ``degraded`` on ``built`` with the refusal's message
and no repair, since any build would be refused the same way.

The probes
----------
In this order; the first that still fails ends the run, and the probes after
it read ``not run`` (a plugin that rules the graph out is the one exception,
under "The verdict"):

``built``     ``status`` answers: the graph is built and offered. Repair: ``refresh``; when still
              not built, ``rebuild``.
``current``   the ``commit`` ``status`` reports equals the dev tree's ``HEAD`` commit. Repair: ``refresh``.
``answers``   the first definition ``map --budget-lines 2`` prints is found by ``where`` at the same
              ``file:line`` (a graph with no definitions passes). Repair: ``rebuild``, then ask again.
``plugins``   ``status`` lists no ``plugin_failures``. No repair.
``headroom``  the last cold build took less than :data:`HEADROOM_FRACTION` of ``dispatch_build_seconds``
              (a graph that records no cold build passes). No repair.

The repair bound: at most one ``refresh`` and one ``rebuild`` per run, each
under the box; with ``repair=False`` nothing is built at all.

The health record
-----------------
One JSON object (:meth:`HealthRecord.to_dict`), the same one the command line
prints::

    {"project": "demo", "root": "/srv/demo", "verdict": "healthy", "failing_probe": null, "reason": "",
     "probes": [{"probe": "built", "result": "ok", "reason": ""}, ...],
     "repairs": [{"repair": "refresh", "probe": "built", "outcome": "ok", "reason": "...", "seconds": 1.2}],
     "repair_allowed": true, "cold_build_seconds": 1.234, "box_seconds": 60, "orphans_swept": 0,
     "checked_at": "2026-11-11T03:00:00+00:00"}

``probes`` holds one entry per probe in order; ``result`` is ``ok``,
``repaired``, ``failed`` or ``not run``. ``repairs`` holds one entry per
repair tried; ``outcome`` is ``ok``, ``failed`` or ``not started`` (a build of
the root was in progress). ``cold_build_seconds`` is ``null`` when the graph
records none. ``orphans_swept`` is the number of caches of roots that no
longer exist a sweep removed in the same run (0 when the caller swept
nothing). ``checked_at`` is the UTC time of the check. Two runs that find the
graph the same way write records that differ only in ``checked_at``.

Command line
------------
::

    python3 -m pgai_agent_kanban.codegraph.health --project NAME [--no-repair] [--sweep] [--line]
        [--kanban-root PATH]

stdout carries the health record as JSON. Exit 3 for ``degraded``; 0 for
every other verdict; 2 for a refusal (a malformed or missing project, no
kanban root), printed on stderr as the error contract.

``--sweep`` first removes the project's caches whose root no longer exists
(:func:`.builder.sweep_missing_roots`) and records how many went in
``orphans_swept``; without it nothing is swept and the record holds 0.

``--line`` prints :func:`summary_line` instead of the JSON, for a shell
caller (the OVERWATCH check ``check-code-graph-health.sh``): one line of three
tab-separated fields, ``<verdict>\\t<deferred repairs>\\t<description>``. The
second field names the repairs a ``degraded`` run with repairs off left
undone (``refresh,rebuild``), or ``-``. The exit status is the same.

Public API
----------
``VERDICT_*``, ``PROBES``, ``RESULT_*``, ``OUTCOME_*``, ``HEADROOM_FRACTION``, ``HEALTH_FILE``
``ProbeResult``, ``RepairAttempt``, ``HealthRecord``
``check(project, *, kanban_root=None, repair=True, build_commands=None, orphans_swept=0) -> HealthRecord``
``sweep_orphans(project, *, kanban_root=None) -> tuple[int, tuple[str, ...]]``
``summary_line(record, *, not_removed=()) -> str``
``record_path(project, *, kanban_root=None) -> pathlib.Path``
``read_record(project, *, kanban_root=None) -> dict | None``
``recorded_health(project, *, kanban_root=None) -> dict``  the record, or ``{"verdict": "not checked"}``
``main(argv=None) -> int``
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import sys
from collections.abc import Mapping, Sequence
from typing import Any

if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.codegraph import builder, census, dispatch, query, repomap  # noqa: E402
from pgai_agent_kanban.codegraph.model import GraphState  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, module_file_command  # noqa: E402
from pgai_agent_kanban.lib.text import one_line  # noqa: E402
from pgai_agent_kanban.lib.timeutil import utc_now_iso  # noqa: E402

__all__ = [
    "HEADROOM_FRACTION",
    "HEALTH_FILE",
    "OUTCOME_FAILED",
    "OUTCOME_NOT_STARTED",
    "OUTCOME_OK",
    "PROBES",
    "RESULT_FAILED",
    "RESULT_NOT_RUN",
    "RESULT_OK",
    "RESULT_REPAIRED",
    "VERDICT_BUILD_IN_PROGRESS",
    "VERDICT_DEGRADED",
    "VERDICT_HEALTHY",
    "VERDICT_NOT_APPLICABLE",
    "VERDICT_NOT_CHECKED",
    "VERDICT_REPAIRED",
    "HealthRecord",
    "ProbeResult",
    "RepairAttempt",
    "check",
    "main",
    "read_record",
    "record_path",
    "recorded_health",
    "summary_line",
    "sweep_orphans",
]

#: Every probe passed and no repair ran.
VERDICT_HEALTHY = "healthy"
#: A repair ran and every probe then passed.
VERDICT_REPAIRED = "repaired"
#: A probe still fails.
VERDICT_DEGRADED = "degraded"
#: The graph is turned off, or ruled out by a coverage rule; nothing was probed.
VERDICT_NOT_APPLICABLE = "not applicable"
#: A build of the root was running; nothing was built and the next run decides.
VERDICT_BUILD_IN_PROGRESS = "build in progress"
#: The verdict of :func:`recorded_health` for a project with no record: it has never been checked.
VERDICT_NOT_CHECKED = "not checked"

#: The probes, in the order they run.
PROBES = ("built", "current", "answers", "plugins", "headroom")
#: A probe's ``result``.
RESULT_OK = "ok"
RESULT_REPAIRED = "repaired"
RESULT_FAILED = "failed"
RESULT_NOT_RUN = "not run"
#: A repair's ``outcome``.
OUTCOME_OK = "ok"
OUTCOME_FAILED = "failed"
OUTCOME_NOT_STARTED = "not started"

#: The share of ``dispatch_build_seconds`` the last cold build must stay under.
HEADROOM_FRACTION = 0.8
#: The record's file name, in the project's ``codegraph/`` directory.
HEALTH_FILE = "health.json"

_REFRESH = "refresh"
_REBUILD = "rebuild"
# The repairs each probe may make, in the order it makes them.
_PROBE_REPAIRS: Mapping[str, tuple[str, ...]] = {
    "built": (_REFRESH, _REBUILD),
    "current": (_REFRESH,),
    "answers": (_REBUILD,),
}
# The map budget the answers probe asks with: one definition and the coverage line.
_MAP_BUDGET_LINES = 2
# The coverage rules that make the graph not applicable rather than broken.
_NOT_APPLICABLE_RULES = frozenset({census.Rule.MAIN_LANGUAGE_UNCOVERED, census.Rule.COVERAGE_BELOW_FLOOR})
# Refusals that mean the caller named no project at all; nothing can be recorded for one.
_PROJECT_REFUSALS = frozenset({"codegraph_build.project_invalid", "codegraph_build.project_missing"})
_MODULE = "pgai_agent_kanban.codegraph.health"
_EXAMPLE_PROJECT = "pgai-agent-kanban"
_COMMIT_CHARS = 12
_EXIT_DEGRADED = 3
_EXIT_REFUSED = 2


# -- the record ------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ProbeResult:
    """One probe: its name, ``ok``, ``repaired``, ``failed`` or ``not run``, and why when it is not ``ok``."""

    probe: str
    result: str
    reason: str = ""

    def to_dict(self) -> dict[str, str]:
        """One entry of the record's ``probes``: ``{"probe", "result", "reason"}``."""
        return {"probe": self.probe, "result": self.result, "reason": self.reason}


@dataclasses.dataclass(frozen=True)
class RepairAttempt:
    """One repair tried: ``refresh`` or ``rebuild``, the probe it was for, its outcome, why, and its seconds."""

    repair: str
    probe: str
    outcome: str
    reason: str
    seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """One entry of the record's ``repairs``: ``{"repair", "probe", "outcome", "reason", "seconds"}``."""
        return {
            "repair": self.repair,
            "probe": self.probe,
            "outcome": self.outcome,
            "reason": self.reason,
            "seconds": self.seconds,
        }


@dataclasses.dataclass(frozen=True)
class HealthRecord:
    """What one :func:`check` found; :meth:`to_dict` is the health record (see the module docstring)."""

    project: str
    root: str
    verdict: str
    failing_probe: str | None
    reason: str
    probes: tuple[ProbeResult, ...]
    repairs: tuple[RepairAttempt, ...]
    repair_allowed: bool
    cold_build_seconds: float | None
    box_seconds: int
    orphans_swept: int
    checked_at: str

    def to_dict(self) -> dict[str, Any]:
        """The record as JSON-ready data, in the field order the file holds."""
        return {
            "project": self.project,
            "root": self.root,
            "verdict": self.verdict,
            "failing_probe": self.failing_probe,
            "reason": self.reason,
            "probes": [probe.to_dict() for probe in self.probes],
            "repairs": [repair.to_dict() for repair in self.repairs],
            "repair_allowed": self.repair_allowed,
            "cold_build_seconds": self.cold_build_seconds,
            "box_seconds": self.box_seconds,
            "orphans_swept": self.orphans_swept,
            "checked_at": self.checked_at,
        }


def _kanban(kanban_root: str | os.PathLike[str] | None) -> pathlib.Path:
    # The builder's own resolution: the argument, else KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH.
    return builder._kanban_root(kanban_root)


def record_path(project: str, *, kanban_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    """``<kanban root>/projects/<project>/codegraph/health.json``; *project* is not checked here."""
    return _kanban(kanban_root) / "projects" / project / "codegraph" / HEALTH_FILE


def read_record(project: str, *, kanban_root: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    """The project's last health record as written; None when there is none or it is not a JSON object."""
    try:
        data = json.loads(record_path(project, kanban_root=kanban_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def recorded_health(project: str, *, kanban_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """The project's last health record as written, or ``{"verdict": "not checked"}`` when it has none.

    Reads ``health.json`` and nothing else: it runs no probe and no repair, and builds, lists and writes
    nothing. The ``health`` object of ``status`` and the REST health route are this value.

    Raises:
        BuildRefused: *project* is malformed or has no directory (:func:`.builder.project_dir`).
        RuntimeError: no kanban root was given and none is set in the environment.
    """
    builder.project_dir(project, kanban_root=kanban_root)
    return read_record(project, kanban_root=kanban_root) or {"verdict": VERDICT_NOT_CHECKED}


def _write_record(path: pathlib.Path, record: HealthRecord) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(record.to_dict(), indent=2) + "\n", prefix=".health-", preserve_mode=True)


# -- the probes ------------------------------------------------------------------


def _short(commit: str) -> str:
    return commit[:_COMMIT_CHARS] if commit else "no commit"


class _Probes:
    """The five probes of one project's dev-tree graph. ``status`` is read again only after a build (``stale``)."""

    def __init__(self, location: builder.CacheLocation, box_seconds: int) -> None:
        self.location = location
        self.box_seconds = box_seconds
        self._head: str | None = None
        self.status: dict[str, Any] = {}
        self.stale = True

    def read_status(self) -> dict[str, Any]:
        """``status`` of the root's graph, read again when a build may have changed it since the last read."""
        if self.stale:
            loc = self.location
            self.status = query.status(loc.project, root=loc.root, kanban_root=loc.kanban_root)
            self.stale = False
        return self.status

    @property
    def head(self) -> str:
        """The dev tree's ``HEAD`` commit, from the builder's listing (empty outside git)."""
        if self._head is None:
            self._head = builder.list_files(self.location.root).commit
        return self._head

    def run(self, probe: str) -> str:
        """Run *probe*; ``""`` when it passes, else why it fails."""
        status = self.read_status()
        return getattr(self, f"_{probe}")(status)

    def plugin_rules_out(self) -> bool:
        """Whether a failing project plugin is what rules the graph out, so a build would fail the same way.

        True when ``status`` reports the graph unavailable by a coverage rule and lists ``plugin_failures``:
        the plugin claims the files, raises on them, and leaves them uncovered.
        """
        status = self.read_status()
        return _ruled_out_by_coverage(status) and bool(status.get("plugin_failures"))

    def _built(self, status: dict[str, Any]) -> str:
        if status["outcome"] == query.Outcome.ANSWERED.value:
            return ""
        return one_line(status["reason"]) or f"status answered {status['outcome']}"

    def _current(self, status: dict[str, Any]) -> str:
        built, head = status["commit"] or "", self.head
        if built == head:
            return ""
        return f"the graph is at {_short(built)} and the dev tree at {_short(head)}"

    def _answers(self, _status: dict[str, Any]) -> str:
        loc = self.location
        mapped = repomap.repo_map(
            loc.project, budget_lines=_MAP_BUDGET_LINES, root=loc.root, kanban_root=loc.kanban_root
        )
        if mapped["outcome"] != query.Outcome.ANSWERED.value:
            return f"map answered {mapped['outcome']}: {one_line(mapped['reason'])}"
        if not mapped["entries"]:
            return ""
        entry = mapped["entries"][0]
        name, at = entry["qualified_name"], f"{entry['file']}:{entry['line']}"
        found = query.where(loc.project, name, root=loc.root, kanban_root=loc.kanban_root)
        if any((hit["file"], hit["line"]) == (entry["file"], entry["line"]) for hit in found.get("hits", ())):
            return ""
        places = ", ".join(f"{hit['file']}:{hit['line']}" for hit in found.get("hits", ())) or found["outcome"]
        return f"map names {name} at {at}, where answers {places}"

    def _plugins(self, status: dict[str, Any]) -> str:
        failures = status.get("plugin_failures") or []
        if not failures:
            return ""
        named = "; ".join(
            f"{item.get('plugin', '?')} ({item.get('stage', '?')}): {one_line(item.get('error', ''))}"
            for item in failures
        )
        return f"project extractor plugin failed: {named}"

    def _headroom(self, status: dict[str, Any]) -> str:
        seconds = status.get("cold_build_seconds")
        limit = HEADROOM_FRACTION * self.box_seconds
        if seconds is None or seconds < limit:
            return ""
        return (
            f"the last cold build took {seconds:g} s, at or above {HEADROOM_FRACTION:.0%} of "
            f"[codegraph] {dispatch.KEY_DISPATCH_BUILD_SECONDS} = {self.box_seconds} ({limit:g} s)"
        )


# -- the repairs -----------------------------------------------------------------


def _rebuild_command() -> list[str]:
    """This module's rebuild step, run by the interpreter running this call.

    ``-P`` keeps the working directory off the child's ``sys.path``, so the step imports
    the package the dispatch build puts on ``PYTHONPATH``, never one in the caller's folder.
    """
    return [sys.executable, "-P", "-m", _MODULE, "--rebuild-step"]


class _Repairs:
    """The repairs of one run: at most one refresh and one rebuild, each through :func:`.dispatch.prepare`."""

    def __init__(
        self,
        location: builder.CacheLocation,
        allowed: bool,
        build_commands: Mapping[str, Sequence[str]] | None,
    ) -> None:
        self.location = location
        self.left = {_REFRESH: allowed, _REBUILD: allowed}
        self.commands = dict(build_commands or {})
        self.tried: list[RepairAttempt] = []
        self.in_progress: pathlib.Path | None = None

    def make(self, repair: str, probe: str) -> bool:
        """Make *repair* for *probe* when the bound allows it; whether a build ran (it may still have failed)."""
        if not self.left[repair]:
            return False
        self.left[repair] = False
        loc = self.location
        live = builder.live_build(loc.graph_dir)
        if live is not None:
            self.in_progress = live
            reason = f"a build of {loc.root} is in progress ({live.name})"
            self.tried.append(RepairAttempt(repair, probe, OUTCOME_NOT_STARTED, reason))
            return False
        command = self.commands.get(repair) or (None if repair == _REFRESH else _rebuild_command())
        graph = dispatch.prepare(loc.project, loc.root, kanban_root=loc.kanban_root, build_command=command)
        if graph.state is GraphState.UNAVAILABLE:
            outcome, reason = OUTCOME_FAILED, graph.reason
        else:
            made = "cold build" if graph.mode == "cold" else graph.mode or repair
            outcome, reason = OUTCOME_OK, f"{made}: the graph is {graph.state.value}"
        self.tried.append(RepairAttempt(repair, probe, outcome, reason, graph.seconds))
        return True


# -- the check -------------------------------------------------------------------


def _ruled_out_by_coverage(status: dict[str, Any]) -> bool:
    """Whether ``status`` reports the graph unavailable by a coverage rule (:data:`_NOT_APPLICABLE_RULES`)."""
    return status["outcome"] == query.Outcome.UNAVAILABLE.value and status["rule"] in _NOT_APPLICABLE_RULES


def _not_applicable_reason(location: builder.CacheLocation, status: dict[str, Any]) -> str:
    """Why the graph is not applicable by a coverage rule; ``""`` when it is not, or a project plugin failed."""
    if not _ruled_out_by_coverage(status) or status.get("plugin_failures"):
        return ""
    return one_line(status["state_reason"])


def _disabled_reason(kanban: pathlib.Path, project_root: pathlib.Path) -> str:
    """Why the project's graph is turned off; ``""`` when ``enabled`` is not false (an invalid value included)."""
    try:
        settings = census.resolve_settings(kanban, project_root)
    except census.CodegraphConfigError:
        return ""
    if settings.enabled is not census.Enabled.FALSE:
        return ""
    source = settings.enabled_source or "the configuration"
    return f"[{census.SECTION}] {census.KEY_ENABLED} = false in {source}: the code graph is turned off"


def _not_run(after: int) -> list[ProbeResult]:
    return [ProbeResult(name, RESULT_NOT_RUN) for name in PROBES[after:]]


def check(
    project: str,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
    repair: bool = True,
    build_commands: Mapping[str, Sequence[str]] | None = None,
    orphans_swept: int = 0,
) -> HealthRecord:
    """Probe *project*'s dev-tree graph, repair it when *repair* allows, write and return the health record.

    *build_commands* maps ``refresh`` or ``rebuild`` to a command that replaces
    that repair's build step (run as :func:`.dispatch.prepare` runs one, with
    ``--project``, ``--root`` and ``--kanban-root`` appended); for tests.
    *orphans_swept* is the count a sweep made in the same run put in the record.

    Raises:
        BuildRefused: *project* is malformed or has no directory; nothing is written.
        RuntimeError: no kanban root was given and none is set in the environment.
    """
    kanban = _kanban(kanban_root)
    project_root = kanban / "projects" / project
    box_seconds, _warning = dispatch.resolve_build_seconds(kanban)
    fields: dict[str, Any] = {
        "project": project,
        "repair_allowed": repair,
        "box_seconds": box_seconds,
        "orphans_swept": orphans_swept,
    }

    def finish(root: str, verdict: str, probes: Sequence[ProbeResult], **rest: Any) -> HealthRecord:
        record = HealthRecord(
            root=root,
            verdict=verdict,
            failing_probe=rest.pop("failing_probe", None),
            reason=rest.pop("reason", ""),
            probes=tuple(probes),
            repairs=tuple(rest.pop("repairs", ())),
            cold_build_seconds=rest.pop("cold_build_seconds", None),
            checked_at=utc_now_iso(),
            **fields,
        )
        _write_record(project_root / "codegraph" / HEALTH_FILE, record)
        return record

    try:
        location = builder.locate(project, kanban_root=kanban)
    except builder.BuildRefused as refusal:
        if refusal.error in _PROJECT_REFUSALS:
            raise
        disabled = _disabled_reason(kanban, project_root)
        if disabled:
            return finish("", VERDICT_NOT_APPLICABLE, _not_run(0), reason=disabled)
        probes = [ProbeResult("built", RESULT_FAILED, one_line(refusal.message)), *_not_run(1)]
        return finish("", VERDICT_DEGRADED, probes, failing_probe="built", reason=one_line(refusal.message))
    root = str(location.root)
    disabled = _disabled_reason(kanban, project_root)
    if disabled:
        return finish(root, VERDICT_NOT_APPLICABLE, _not_run(0), reason=disabled)
    builder.clear_stale_builds(location.graph_dir)
    live = builder.live_build(location.graph_dir)
    if live is not None:
        reason = f"a build of {root} is in progress ({live.name})"
        return finish(root, VERDICT_BUILD_IN_PROGRESS, _not_run(0), reason=reason)

    probing = _Probes(location, box_seconds)
    not_applicable = _not_applicable_reason(location, probing.read_status())
    if not_applicable:
        return finish(root, VERDICT_NOT_APPLICABLE, _not_run(0), reason=not_applicable)
    repairs = _Repairs(location, repair, build_commands)
    probes: list[ProbeResult] = []
    for index, probe in enumerate(PROBES):
        reason = probing.run(probe)
        repaired = False
        for name in _PROBE_REPAIRS.get(probe, ()) if reason else ():
            if probing.plugin_rules_out():
                break
            if repairs.make(name, probe):
                probing.stale = True
                reason = probing.run(probe)
                repaired = not reason
            if repairs.in_progress is not None or not reason:
                break
        if repairs.in_progress is not None:
            why = repairs.tried[-1].reason
            probes += [ProbeResult(probe, RESULT_NOT_RUN), *_not_run(index + 1)]
            return finish(root, VERDICT_BUILD_IN_PROGRESS, probes, reason=why, repairs=repairs.tried)
        if reason and probing.plugin_rules_out():
            # The plugin is at fault, not the build: the plugins probe fails in its place, naming it.
            blame = f"{probing.run('plugins')}; so the graph is not built: {reason}"
            probes.append(ProbeResult(probe, RESULT_FAILED, reason))
            probes += [
                ProbeResult(name, RESULT_FAILED, blame) if name == "plugins" else ProbeResult(name, RESULT_NOT_RUN)
                for name in PROBES[index + 1 :]
            ]
            return finish(
                root,
                VERDICT_DEGRADED,
                probes,
                failing_probe="plugins",
                reason=f"plugins: {blame}",
                repairs=repairs.tried,
                cold_build_seconds=probing.status.get("cold_build_seconds"),
            )
        if reason:
            probes += [ProbeResult(probe, RESULT_FAILED, reason), *_not_run(index + 1)]
            return finish(
                root,
                VERDICT_DEGRADED,
                probes,
                failing_probe=probe,
                reason=f"{probe}: {reason}",
                repairs=repairs.tried,
                cold_build_seconds=probing.status.get("cold_build_seconds"),
            )
        probes.append(ProbeResult(probe, RESULT_REPAIRED if repaired else RESULT_OK))
    verdict = VERDICT_REPAIRED if repairs.tried else VERDICT_HEALTHY
    seconds = probing.status.get("cold_build_seconds")
    return finish(root, verdict, probes, repairs=repairs.tried, cold_build_seconds=seconds)


# -- the orphan sweep and the one-line summary -----------------------------------


def sweep_orphans(
    project: str, *, kanban_root: str | os.PathLike[str] | None = None
) -> tuple[int, tuple[str, ...]]:
    """Remove *project*'s caches whose root no longer exists; the number removed and one line per cache kept.

    The sweep is :func:`.builder.sweep_missing_roots`: the dev tree's own cache, and every cache whose
    root exists, is never touched. A cache that could not be removed is not counted; its line says why.
    An error reading the cache directory removes nothing and is returned as the one line.

    Raises:
        BuildRefused: *project* is malformed; nothing has been removed.
        RuntimeError: no kanban root was given and none is set in the environment.
    """
    try:
        removals = builder.sweep_missing_roots(project, kanban_root=kanban_root)
    except OSError as exc:
        return 0, (f"the sweep could not read the caches: {one_line(exc) or type(exc).__name__}",)
    kept = tuple(f"{removal.line()}: {one_line(removal.error)}" for removal in removals if not removal.removed)
    return sum(1 for removal in removals if removal.removed), kept


def _deferred_repairs(record: HealthRecord) -> tuple[str, ...]:
    """The repairs the failing probe of a ``degraded`` run with repairs off would have made; else none."""
    if record.verdict != VERDICT_DEGRADED or record.repair_allowed or record.failing_probe is None:
        return ()
    if not record.root:
        # The builder refused the dev-tree root itself; a build would be refused the same way.
        return ()
    return _PROBE_REPAIRS.get(record.failing_probe, ())


def _repair_phrase(repair: RepairAttempt) -> str:
    return f"{repair.repair} for {repair.probe} {repair.outcome} ({repair.reason})"


def summary_line(record: HealthRecord, *, not_removed: Sequence[str] = ()) -> str:
    """*record* as ``<verdict>\\t<deferred repairs>\\t<description>``: one line, no other tab, for a shell caller.

    The deferred repairs are those a ``degraded`` run with repairs off left undone, comma-separated, or
    ``-``. The description names the verdict, the reason or the repairs made, the orphan caches swept,
    and any *not_removed* line :func:`sweep_orphans` returned.
    """
    description = record.verdict
    if record.verdict == VERDICT_REPAIRED:
        description += ": " + "; ".join(_repair_phrase(repair) for repair in record.repairs)
    elif record.reason:
        description += f": {record.reason}"
    if record.verdict == VERDICT_DEGRADED:
        tried = "; ".join(_repair_phrase(repair) for repair in record.repairs) or "none"
        description += f"; repairs tried: {tried}"
    description += f"; orphan caches swept: {record.orphans_swept}"
    if not_removed:
        description += f"; orphan caches not removed: {len(not_removed)} ({'; '.join(not_removed)})"
    deferred = ",".join(_deferred_repairs(record)) or "-"
    return "\t".join((record.verdict, deferred, one_line(description)))


# -- command line ----------------------------------------------------------------


def _rebuild_step(args: argparse.Namespace) -> int:
    """The child side of a rebuild repair: rebuild the graph and print the result, or the refusal, as JSON."""
    try:
        result = builder.rebuild(args.project, args.root or None, kanban_root=args.kanban_root or None)
    except builder.BuildRefused as refusal:
        print(json.dumps({"refused": refusal.to_dict()}))
        return 0
    print(json.dumps(result.to_dict()))
    return 0


def _parser() -> argparse.ArgumentParser:
    prog = f"python3 -m {_MODULE}"
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Check one project's dev-tree code graph with five probes (built, current, answers, plugins, "
            "headroom), repair it with at most one refresh and one rebuild within kanban.cfg [codegraph] "
            f"{dispatch.KEY_DISPATCH_BUILD_SECONDS}, and write projects/<name>/codegraph/{HEALTH_FILE}."
        ),
        epilog=(
            "stdout: the health record as JSON, or with --line one line of three tab-separated fields: the "
            "verdict, the repairs a degraded run with --no-repair left undone (or -), and a description. Exit 3 "
            "for degraded, 0 for healthy, repaired, not applicable and build in progress, 2 for a refusal "
            "(printed on stderr as error, message and remedy).\n"
            f"Example: {prog} --project {_EXAMPLE_PROJECT}\n"
            f"Example: {prog} --project {_EXAMPLE_PROJECT} --no-repair\n"
            f"Example: {prog} --project {_EXAMPLE_PROJECT} --sweep --line"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--project", required=True, metavar="NAME", help="the kanban project whose graph to check")
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="the kanban root (default: KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH)",
    )
    parser.add_argument("--no-repair", action="store_true", help="probe and record only: build nothing")
    parser.add_argument(
        "--sweep",
        action="store_true",
        help="first remove the project's caches whose root no longer exists, and record how many",
    )
    parser.add_argument("--line", action="store_true", help="print one tab-separated summary line, not the JSON")
    parser.add_argument("--rebuild-step", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--root", help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry: print the health record as JSON (with --line, its summary line); exit 3 when degraded,
    2 when refused, else 0."""
    args = _parser().parse_args(argv)
    if args.rebuild_step:
        return _rebuild_step(args)
    kanban_root = args.kanban_root or None
    try:
        swept, not_removed = sweep_orphans(args.project, kanban_root=kanban_root) if args.sweep else (0, ())
        record = check(args.project, kanban_root=kanban_root, repair=not args.no_repair, orphans_swept=swept)
    except builder.BuildRefused as refusal:
        error, message, remedy = refusal.error, refusal.message, refusal.remedy
    except RuntimeError as exc:
        error, message = "codegraph_health.kanban_root_unset", f"no kanban root is set in the environment ({exc})"
        example = pathlib.Path.home() / "pgai_agent_kanban"
        remedy = module_file_command(
            pathlib.Path(__file__).resolve(), "--project", args.project, "--kanban-root", str(example)
        )
    else:
        print(summary_line(record, not_removed=not_removed) if args.line else json.dumps(record.to_dict(), indent=2))
        return _EXIT_DEGRADED if record.verdict == VERDICT_DEGRADED else 0
    # BLOCK-WORTHY: checks and writes nothing. A malformed or missing project, or no kanban
    # root, leaves no project whose graph this command could check or record.
    # CENSUS-ANCHOR: codegraph-health-01
    emit_error_contract(error, message, remedy)
    return _EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
