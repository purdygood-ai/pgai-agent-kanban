"""
dispatch.py — build a checkout root's code graph within the build time box, and say in a prompt what it offers.

:func:`prepare` is the one call the wake's dispatch step and ``cm/open-rc.sh``
share. Given a project and a checkout root it builds or refreshes that root's
graph (:func:`.builder.refresh`, which makes a cold build when the root has no
graph) within the build time box, decides the graph state, measures the build
seconds, and returns the text a prompt carries about the graph. Both callers
inject that text as it is, so every prompt says the same thing.

The text
--------
``available`` and ``partial`` get the full graph paragraph: the state and its
reason, the root, the installed verb with ``--project`` and ``--root``, the
coverage line the verb prints, and the rule. For example::

    Code graph: available — every source language is indexed: python, bash.
    Root: /srv/checkout
    Verb: /home/op/pgai_agent_kanban/scripts/code-graph.sh --project demo --root /srv/checkout SUBCOMMAND (search TEXT, where ...)
    coverage: python 100% bash 100%
    Rule: ask the graph first (`search`, `where`, `callers`, `callees`, `file`, `tests-for`); ...

When docs are available (the graph's docs state is ``indexed``), the verb's
usage also names ``docs-for SYMBOL or --file PATH``, after ``tests-for SYMBOL``;
otherwise the paragraph is exactly as shown.

``unavailable`` gets one sentence naming the reason, with no verb in it::

    Code graph: unavailable (build exceeded 60 s), so read and search the tree as usual.

A dispatch with no checkout root (no worktree, no dev tree) gets the same
sentence from :func:`no_root`, with :data:`NO_ROOT_REASON` and no build.

The time box
------------
``kanban.cfg [codegraph] dispatch_build_seconds`` (kanban.cfg only; default
:data:`DISPATCH_BUILD_SECONDS_DEFAULT`). Absent or blank is the default; any
value that is not a positive whole number is the default too, with one warning
naming the key in :attr:`DispatchGraph.warnings` (the command line prints it on
stderr). The build runs as a child process in its own process group
(:func:`pgai_agent_kanban.lib.bounded_run.run_in_process_group`); past the box
the whole group is stopped (SIGTERM, then SIGKILL after
:data:`KILL_GRACE_SECONDS`), so no build process outlives the call, and the
state is ``unavailable (build exceeded N s)``. The builder only ever renames a
complete graph over ``graph.sqlite``, so a stopped build leaves the root's
previous graph whole; its ``graph.sqlite.building-<pid>`` scratch file is
deleted here.

Never a gate
------------
Nothing here refuses or stops a caller. A builder refusal
(:class:`.builder.BuildRefused`), a ``[codegraph]`` value the key does not
accept, a build that fails or cannot start, a build past the box, and no
kanban root in the environment each give ``unavailable`` with a reason, and the
command line exits 0. The build runs the builder directly, never the
agent-facing verb, so nothing done here is counted as an agent query.

The repo map
------------
:func:`map_text` gives the block a PM prompt carries after an ``available``
or ``partial`` graph paragraph: the heading :data:`MAP_HEADING`, then the
repo map's text form (:func:`.repomap.map_lines`, ending with its coverage
line). The budget is the project's resolved ``[codegraph] map_budget_lines``
(:func:`~.census.resolve_budgets`: ``project.cfg``, then ``kanban.cfg``, then
200), and it is a hard cut on every line of the block, the heading included;
a budget of 1 leaves no room for the heading and gets the map's own text
alone. ``map_budget_lines = 0`` adds nothing. The map is read from the root's
graph as built, so nothing is built and no query is counted. It never raises:
a root the builder refuses, a graph that cannot answer, or any error gives
empty text and a log line saying why (:attr:`DispatchMap.log_line`)::

    repo map: added 37 of 200 lines (budget from default) root=/srv/checkout
    repo map: off (map_budget_lines = 0 in /kanban/projects/demo/project.cfg) root=/srv/checkout
    repo map: not added (the code graph of /srv/checkout is not built ...) root=/srv/checkout

The context pack
----------------
:func:`pack_text` gives the block a CODER prompt carries after an
``available`` or ``partial`` graph paragraph: the heading
:data:`PACK_HEADING`, then the context pack's text form
(:func:`.pack.pack_lines`, ending with its coverage line) for the files and
symbols the task README names (:mod:`.ticket_names`: the files under the root
its ``## Inputs`` and ``## Required Output`` name, and the backticked
identifiers there the graph defines). The budget is the project's resolved
``[codegraph] pack_budget_lines`` (default 150), cut as the map's is: every
line of the block counts, the heading included, and a budget of 1 gets the
pack's own text alone. ``pack_budget_lines = 0`` adds nothing, as does a
README that names no file under the root and no symbol the graph defines, and
one whose named files and symbols are none of them indexed. The pack is read
from the root's graph as built and never raises; the log line says what
happened (:attr:`DispatchPack.log_line`)::

    context pack: added 42 of 150 lines for 2 files and 1 symbol (budget from default) root=/srv/checkout
    context pack: off (pack_budget_lines = 0 in /kanban/projects/demo/project.cfg) root=/srv/checkout
    context pack: not added (the ticket names no file under the root and no symbol the graph defines) root=...

The doc list
------------
:func:`.doc_list.doc_list_text` gives the block a WRITER or TESTER prompt
carries after the graph paragraph: the heading ``Docs that mention this RC's
changes:``, then the docs that mention what changed since the merge base of
the root's ``HEAD`` with the project's prefixed main branch, under the
project's ``[codegraph] doc_list_budget_lines`` (default 60, 0 adds nothing).
It is added only when docs are available, builds nothing, counts no query and
never raises; :mod:`.doc_list` describes the block, its cut and every case
that adds nothing. Its log line::

    doc list: added 5 lines root=/srv/checkout
    doc list: off (doc_list_budget_lines = 0 in /kanban/projects/demo/project.cfg) root=/srv/checkout
    doc list: not added (no file changed since the merge base 1a2b3c4d5e6f of HEAD with ai_main) root=/srv/checkout

Command line
------------
::

    python3 -m pgai_agent_kanban.codegraph.dispatch --project NAME [--root PATH | --no-root] [--kanban-root PATH] [--json]
    python3 -m pgai_agent_kanban.codegraph.dispatch --map --project NAME [--root PATH] [--kanban-root PATH] [--json]
    python3 -m pgai_agent_kanban.codegraph.dispatch --pack --task-readme PATH --project NAME [--root PATH] \\
        [--kanban-root PATH] [--json]
    python3 -m pgai_agent_kanban.codegraph.dispatch --doc-list --project NAME [--root PATH] \\
        [--kanban-root PATH] [--json]

stdout carries the text to inject (``--json``: :meth:`DispatchGraph.to_dict`
instead). stderr carries any warning, then the one log line
``codegraph: <state> root=<path> build=<seconds>s``. With ``--map`` nothing is
built: stdout carries the map block (empty when none is added; ``--json``:
:meth:`DispatchMap.to_dict`) and stderr any budget warning, then the one log
line ``repo map: ... root=<path>``. ``--pack`` is the same for the context
pack (:meth:`DispatchPack.to_dict`; the log line ``context pack: ...
root=<path>``), and ``--doc-list`` for the doc list
(:meth:`.doc_list.DispatchDocList.to_dict`; the log line ``doc list: ...
root=<path>``). Exit status 0 whatever the state; 2 only for a command line
argparse cannot read.

Public API
----------
``KEY_DISPATCH_BUILD_SECONDS``, ``DISPATCH_BUILD_SECONDS_DEFAULT``, ``KILL_GRACE_SECONDS``, ``NO_ROOT_REASON``
``RULE_SUBCOMMANDS``, ``RULE``                 the subcommands the rule names, and the rule's sentence.
``DispatchGraph``                              what one :func:`prepare` call found and the text to inject.
``resolve_build_seconds(kanban_root) -> tuple[int, str | None]``  the time box and any warning.
``prepare(project, root=None, *, kanban_root=None, build_command=None) -> DispatchGraph``
``no_root(project) -> DispatchGraph``           the ``unavailable`` result for a dispatch with no checkout root.
``MAP_HEADING``                                the first line of the map block, with ``{budget}`` to fill.
``DispatchMap``                                what one :func:`map_text` call found and the map block to inject.
``map_text(project, root=None, *, kanban_root=None) -> DispatchMap``
``PACK_HEADING``                               the first line of the pack block, with ``{budget}`` to fill.
``NOTHING_NAMED_REASON``                       why a README that names nothing the pack can use gets no pack.
``DispatchPack``                               what one :func:`pack_text` call found and the pack block to inject.
``pack_text(project, task_readme, root=None, *, kanban_root=None) -> DispatchPack``
``main(argv=None) -> int``                     the command line; ``--doc-list`` calls
                                               :func:`.doc_list.doc_list_text`.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from typing import Any

if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.codegraph import builder, census, pack, query, repomap, ticket_names  # noqa: E402
from pgai_agent_kanban.codegraph.model import GraphState  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.bounded_run import parse_timeout_seconds, run_in_process_group  # noqa: E402
from pgai_agent_kanban.lib.text import one_line  # noqa: E402

__all__ = [
    "DISPATCH_BUILD_SECONDS_DEFAULT",
    "KEY_DISPATCH_BUILD_SECONDS",
    "KILL_GRACE_SECONDS",
    "MAP_HEADING",
    "NOTHING_NAMED_REASON",
    "NO_ROOT_REASON",
    "PACK_HEADING",
    "RULE",
    "RULE_SUBCOMMANDS",
    "DispatchGraph",
    "DispatchMap",
    "DispatchPack",
    "main",
    "map_text",
    "no_root",
    "pack_text",
    "prepare",
    "resolve_build_seconds",
]

#: The time-box key, in kanban.cfg's ``[codegraph]`` section only.
KEY_DISPATCH_BUILD_SECONDS = "dispatch_build_seconds"
#: Seconds the build may take when the key is absent, blank or unusable; the value kanban.cfg_example ships.
DISPATCH_BUILD_SECONDS_DEFAULT = 60
#: Seconds a stopped build's process group gets after SIGTERM before SIGKILL.
KILL_GRACE_SECONDS = 2.0
#: Why a dispatch with no checkout root has no graph; :func:`no_root` puts it in the sentence.
NO_ROOT_REASON = "this dispatch has no checkout root"
#: The root a no-root result names, so its log line still reads ``root=<value>``.
_NO_ROOT = "none"

#: The questions the rule tells an agent to ask first, in the order it names them.
RULE_SUBCOMMANDS = ("search", "where", "callers", "callees", "file", "tests-for")
#: The rule, as every prompt and role file states it.
RULE = (
    "ask the graph first (" + ", ".join(f"`{name}`" for name in RULE_SUBCOMMANDS) + "); "
    "scan the tree only when this paragraph says `unavailable`, an answer says `not indexed`, or an answer for a bash function or a file path is empty, "
    "and say so in `## Summary`; run `refresh` after your own edits before relying on an answer."
)

#: The first line of the map block a PM prompt carries; ``{budget}`` is the line budget, which counts this line.
MAP_HEADING = "Repo map: the most-referenced definitions by rank, grouped by file, at most {budget} lines."
#: The first line of the pack block a CODER prompt carries; ``{budget}`` is the line budget, which counts this line.
PACK_HEADING = (
    "Context pack: the definitions this ticket names, with their callers, callees and tests, at most {budget} lines."
)
#: Why a README gets no pack when it names nothing the pack can use.
NOTHING_NAMED_REASON = "the ticket names no file under the root and no symbol the graph defines"

_MODULE = "pgai_agent_kanban.codegraph.dispatch"
_PROG = f"python3 -m {_MODULE}"
_PACKAGE_ROOT = pathlib.Path(__file__).resolve().parents[2]
_VERB_USAGE = (
    "SUBCOMMAND (search TEXT, where SYMBOL, callers SYMBOL, callees SYMBOL, file PATH, tests-for SYMBOL, refresh)"
)
# The usage when docs are available: the graph is offered and its docs are indexed.
_VERB_USAGE_WITH_DOCS = _VERB_USAGE.replace("tests-for SYMBOL, ", "tests-for SYMBOL, docs-for SYMBOL or --file PATH, ")
_STDERR_TAIL_CHARS = 300


# -- the time box ----------------------------------------------------------------


def _kanban_cfg(kanban_root: pathlib.Path) -> pathlib.Path:
    return kanban_root / "kanban.cfg"


def resolve_build_seconds(kanban_root: str | os.PathLike[str]) -> tuple[int, str | None]:
    """kanban.cfg ``[codegraph] dispatch_build_seconds``: the build time box, and a warning or None.

    Fleet-wide only (a project.cfg value is not read). Absent or blank is
    :data:`DISPATCH_BUILD_SECONDS_DEFAULT` with no warning; a value that is not
    a positive whole number is the default with one warning line naming the key.
    """
    source = _kanban_cfg(pathlib.Path(kanban_root))
    # The section is census.SECTION, named literally so lint_config_key_coverage.py sees this read.
    raw = ini.read_line_value(source, "codegraph", KEY_DISPATCH_BUILD_SECONDS)
    return parse_timeout_seconds(
        raw,
        DISPATCH_BUILD_SECONDS_DEFAULT,
        setting=f"[{census.SECTION}] {KEY_DISPATCH_BUILD_SECONDS}",
        source=str(source),
    )


# -- the result ------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class DispatchGraph:
    """What one :func:`prepare` call found, and the text a prompt carries about it.

    ``state`` and ``reason`` are the graph state and why; ``rule`` the census
    rule that decided it (empty when no census was taken: a refusal, a failed
    or stopped build). ``root`` is the checkout root as resolved (as given when
    it could not be). ``seconds`` is the build's wall time, 0 when no build ran.
    ``mode`` is the builder's ``cold`` or ``refresh``, empty when no build
    finished. ``box_seconds`` is the time box the build ran under (the default
    when the root was refused and no build ran); ``warnings`` holds the lines a
    caller prints (an unusable ``dispatch_build_seconds``).
    """

    project: str
    root: str
    state: GraphState
    reason: str
    rule: str
    seconds: float
    mode: str
    box_seconds: int
    text: str
    warnings: tuple[str, ...] = ()

    @property
    def state_text(self) -> str:
        """``available``, ``partial``, or ``unavailable (<reason>)``."""
        if self.state is GraphState.UNAVAILABLE:
            return f"unavailable ({self.reason})"
        return self.state.value

    @property
    def log_line(self) -> str:
        """``codegraph: <state> root=<path> build=<seconds>s``, the one line a caller logs per build."""
        return f"codegraph: {self.state_text} root={self.root} build={self.seconds:.1f}s"

    def to_dict(self) -> dict[str, Any]:
        """The result as JSON-ready data, with ``state_text`` and ``log_line`` beside the fields."""
        data = dataclasses.asdict(self)
        data["state"] = self.state.value
        data["warnings"] = list(self.warnings)
        data["state_text"] = self.state_text
        data["log_line"] = self.log_line
        return data


# -- the text --------------------------------------------------------------------


def _reason_text(reason: str) -> str:
    """*reason* on one line with no trailing full stop, so it reads inside a sentence."""
    return one_line(reason).rstrip(" .") or "no reason was given"


def _unavailable_sentence(reason: str) -> str:
    """The one sentence an ``unavailable`` graph gets: the reason, and to read the tree as usual."""
    return f"Code graph: unavailable ({reason}), so read and search the tree as usual."


def _paragraph(
    state: GraphState, reason: str, root: str, invocation: str, coverage_line: str, docs_indexed: bool = False
) -> str:
    """The full graph paragraph for an ``available`` or ``partial`` graph; its usage names
    ``docs-for SYMBOL or --file PATH`` when *docs_indexed*."""
    usage = _VERB_USAGE_WITH_DOCS if docs_indexed else _VERB_USAGE
    return "\n".join(
        (
            f"Code graph: {state.value} — {reason}.",
            f"Root: {root}",
            f"Verb: {invocation} {usage}",
            coverage_line,
            f"Rule: {RULE}",
        )
    )


def _invocation(kanban_root: pathlib.Path, project: str, root: str) -> str:
    """The installed verb with ``--project`` and ``--root``, quoted to run as printed."""
    return f"{builder.verb_command(kanban_root)} --project {shlex.quote(project)} --root {shlex.quote(root)}"


# -- the build -------------------------------------------------------------------


def _default_build_command() -> list[str]:
    """This module's own build step, run by the interpreter running this call.

    ``-P`` keeps the working directory off the child's ``sys.path``, so the step imports
    the package :func:`_child_env` puts on ``PYTHONPATH``, never one in the caller's folder.
    """
    return [sys.executable, "-P", "-m", _MODULE, "--build-step"]


def _child_env() -> dict[str, str]:
    """This process's environment with this tree's package root first on PYTHONPATH, so the child imports it."""
    env = dict(os.environ)
    paths = [str(_PACKAGE_ROOT), *(env.get("PYTHONPATH", "").split(os.pathsep))]
    env["PYTHONPATH"] = os.pathsep.join(path for path in paths if path)
    return env


def _clear_stopped_build(location: builder.CacheLocation) -> None:
    """Delete the scratch files a stopped build left beside the root's graph, and its directory if now empty.

    Only a scratch file whose writer is not a running code-graph build is deleted
    (:func:`.builder.clear_stale_builds`); ``graph.sqlite`` itself is never touched.
    """
    graph_dir = location.graph_dir
    if not graph_dir.is_dir():
        return
    builder.clear_stale_builds(graph_dir)
    if not any(graph_dir.iterdir()):
        graph_dir.rmdir()


def _failure_tail(stderr: str | None) -> str:
    """The last non-blank line of a failed build's stderr, cut to a readable length."""
    lines = [line for line in (stderr or "").splitlines() if line.strip()]
    return one_line(lines[-1])[:_STDERR_TAIL_CHARS] if lines else "it printed nothing on stderr"


def _config_message(kanban_root: pathlib.Path, location: builder.CacheLocation) -> str | None:
    """The refusal message of an invalid ``[codegraph]`` value, without its remedy; None when every value is valid."""
    try:
        census.resolve_settings(kanban_root, location.project_root)
    except census.CodegraphConfigError as exc:
        return exc.message
    return None


@dataclasses.dataclass
class _Outcome:
    state: GraphState
    reason: str
    root: str
    rule: str = ""
    seconds: float = 0.0
    mode: str = ""
    coverage_line: str = ""
    docs_indexed: bool = False


def _unavailable(reason: str, root: str, **fields: Any) -> _Outcome:
    return _Outcome(GraphState.UNAVAILABLE, reason, root, **fields)


def _run_build(
    project: str,
    kanban_root: pathlib.Path,
    location: builder.CacheLocation,
    box_seconds: int,
    build_command: Sequence[str] | None,
) -> _Outcome:
    """Run the build step under the box and read what it reports."""
    root = str(location.root)
    argv = [*(build_command or _default_build_command())]
    argv += ["--project", project, "--root", root, "--kanban-root", str(kanban_root)]
    started = time.monotonic()
    try:
        done = run_in_process_group(
            argv,
            timeout_seconds=box_seconds,
            kill_grace_seconds=KILL_GRACE_SECONDS,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=_child_env(),
        )
    except OSError as exc:
        return _unavailable(f"the build could not start: {one_line(exc)}", root)
    seconds = round(time.monotonic() - started, 1)
    if done.timed_out:
        _clear_stopped_build(location)
        return _unavailable(f"build exceeded {box_seconds} s", root, seconds=seconds)
    if done.returncode != 0:
        tail = _failure_tail(done.stderr)
        return _unavailable(f"the build failed with exit status {done.returncode}: {tail}", root, seconds=seconds)
    try:
        data = json.loads(done.stdout or "")
        if "refused" in data:
            return _unavailable(one_line(data["refused"]["message"]), root, seconds=seconds)
        verdict = data["verdict"]
        state, reason, rule = GraphState(verdict["state"]), verdict["reason"], verdict["rule"]
        root = data.get("root") or root
        mode = data.get("mode", "")
    except (ValueError, KeyError, TypeError) as exc:
        return _unavailable(f"the build reported nothing readable ({one_line(exc)})", root, seconds=seconds)
    if state is GraphState.UNAVAILABLE:
        if rule == census.Rule.CONFIG_INVALID:
            reason = _config_message(kanban_root, location) or reason
        return _unavailable(reason, root, rule=rule, seconds=seconds, mode=mode)
    status = query.status(project, root=root, kanban_root=kanban_root)
    if status["outcome"] != query.Outcome.ANSWERED.value:
        return _unavailable(status["reason"], root, rule=status["rule"], seconds=seconds, mode=mode)
    return _Outcome(
        GraphState(status["state"]),
        status["state_reason"],
        root,
        rule=status["rule"],
        seconds=seconds,
        mode=mode,
        coverage_line=status["coverage"]["line"],
        docs_indexed=status["docs"]["state"] == builder.DOCS_INDEXED,
    )


def prepare(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
    build_command: Sequence[str] | None = None,
) -> DispatchGraph:
    """Build or refresh *project*'s graph of checkout *root* within the time box; return its state and text.

    *root* defaults to the project's ``[project] dev_tree_path``; *kanban_root*
    to ``KANBAN_ROOT``, else ``PGAI_AGENT_KANBAN_ROOT_PATH``. *build_command*
    replaces the build step (this module run with ``--build-step``); it is run
    with ``--project``, ``--root`` and ``--kanban-root`` appended and must print
    :meth:`.builder.BuildResult.to_dict` as JSON on stdout and exit 0.

    Never raises for anything the build or the configuration does: every
    failure is an ``unavailable`` result whose reason says what happened.
    """
    given_root = os.fspath(root) if root is not None else ""
    box_seconds, warning = DISPATCH_BUILD_SECONDS_DEFAULT, None
    kanban = pathlib.Path()
    try:
        try:
            location = builder.locate(project, root, kanban_root=kanban_root)
        except builder.BuildRefused as refusal:
            outcome = _unavailable(one_line(refusal.message), given_root)
        else:
            kanban = location.kanban_root
            box_seconds, warning = resolve_build_seconds(kanban)
            outcome = _run_build(project, kanban, location, box_seconds, build_command)
    except Exception as exc:  # noqa: BLE001 -- the caller always gets an answer; the reason names the failure
        outcome = _unavailable(f"the graph could not be prepared: {one_line(exc)}", given_root)
    reason = _reason_text(outcome.reason)
    if outcome.state is GraphState.UNAVAILABLE:
        text = _unavailable_sentence(reason)
    else:
        invocation = _invocation(kanban, project, outcome.root)
        text = _paragraph(outcome.state, reason, outcome.root, invocation, outcome.coverage_line, outcome.docs_indexed)
    return DispatchGraph(
        project=project,
        root=outcome.root,
        state=outcome.state,
        reason=reason,
        rule=str(outcome.rule),
        seconds=outcome.seconds,
        mode=outcome.mode,
        box_seconds=box_seconds,
        text=text,
        warnings=(f"codegraph: {warning}",) if warning else (),
    )


def no_root(project: str) -> DispatchGraph:
    """The ``unavailable`` result for a dispatch with no checkout root: no build, root ``none``, the one sentence."""
    return DispatchGraph(
        project=project,
        root=_NO_ROOT,
        state=GraphState.UNAVAILABLE,
        reason=NO_ROOT_REASON,
        rule="",
        seconds=0.0,
        mode="",
        box_seconds=DISPATCH_BUILD_SECONDS_DEFAULT,
        text=_unavailable_sentence(NO_ROOT_REASON),
    )


# -- the repo map ----------------------------------------------------------------


def _block_dict(result: Any) -> dict[str, Any]:
    """A block result (a dataclass with ``warnings`` and ``log_line``) as JSON-ready data, ``log_line`` last."""
    data = dataclasses.asdict(result)
    data["warnings"] = list(result.warnings)
    data["log_line"] = result.log_line
    return data


@dataclasses.dataclass(frozen=True)
class DispatchMap:
    """What one :func:`map_text` call found, and the map block a PM prompt carries.

    ``root`` is the checkout root as resolved (as given when it could not be).
    ``budget`` is the line budget in force (0 when the map is off) and
    ``source`` the file it came from, or ``default``. ``text`` is the block to
    inject, empty when none is added; ``lines`` how many lines it holds, never
    more than ``budget``. ``note`` says what happened (``added ...``,
    ``off ...``, ``not added (<reason>)``); ``warnings`` holds the lines a
    caller prints (a ``map_budget_lines`` that is not a whole number).
    """

    project: str
    root: str
    budget: int
    source: str
    text: str
    lines: int
    note: str
    warnings: tuple[str, ...] = ()

    @property
    def log_line(self) -> str:
        """``repo map: <note> root=<path>``, the one line a caller logs per map."""
        return f"repo map: {self.note} root={self.root}"

    def to_dict(self) -> dict[str, Any]:
        """The result as JSON-ready data, with ``log_line`` beside the fields."""
        return _block_dict(self)


def _map_block(project: str, location: builder.CacheLocation, budget: int) -> tuple[list[str], str | None]:
    """The block's lines under *budget* (at least 1), or no lines and why the graph could not answer."""
    map_budget = budget - 1 if budget > 1 else budget
    result = repomap.repo_map(project, budget_lines=map_budget, root=location.root, kanban_root=location.kanban_root)
    if result["outcome"] != query.Outcome.ANSWERED.value:
        return [], _reason_text(result["reason"])
    block = repomap.map_lines(result)
    if budget > 1:
        block = [MAP_HEADING.format(budget=budget), *block]
    # The cut counts printed lines, so the budget holds whatever a name or a signature carries.
    return "\n".join(block).split("\n")[:budget], None


def map_text(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
) -> DispatchMap:
    """The map block for *project*'s graph of checkout *root*, under the project's ``map_budget_lines``.

    *root* and *kanban_root* default as for :func:`prepare`. Nothing is built:
    the map is read from the graph the root already has. Never raises: any
    failure is empty text and a ``not added`` note naming it.
    """
    given_root = os.fspath(root) if root is not None else ""
    shown_root, budget, source, warnings = given_root or _NO_ROOT, 0, "default", ()
    try:
        location = builder.locate(project, root, kanban_root=kanban_root)
        shown_root = str(location.root)
        budgets = census.resolve_budgets(location.kanban_root, location.project_root)
        budget, source, warnings = budgets.map_budget_lines, budgets.map_source or "default", budgets.warnings
        if budget == 0:
            note, lines = f"off ({census.KEY_MAP_BUDGET_LINES} = 0 in {source})", []
        else:
            lines, failed = _map_block(project, location, budget)
            note = f"not added ({failed})" if failed else f"added {len(lines)} of {budget} lines (budget from {source})"
    except builder.BuildRefused as refusal:
        note, lines = f"not added ({_reason_text(refusal.message)})", []
    except Exception as exc:  # noqa: BLE001 -- the caller always gets an answer; the note names the failure
        note, lines = f"not added (the map could not be produced: {_reason_text(str(exc))})", []
    return DispatchMap(
        project=project,
        root=shown_root,
        budget=budget,
        source=source,
        text="\n".join(lines),
        lines=len(lines),
        note=note,
        warnings=tuple(f"codegraph: {warning}" for warning in warnings),
    )


# -- the context pack ------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class DispatchPack:
    """What one :func:`pack_text` call found, and the pack block a CODER prompt carries.

    ``root``, ``budget``, ``source``, ``text``, ``lines`` and ``warnings`` are
    as for :class:`DispatchMap` (a ``pack_budget_lines`` warning only).
    ``files`` and ``symbols`` are the names the pack was asked for: the files
    under the root the README names, and the backticked identifiers it names
    that the graph defines. ``note`` says what happened (``added ...``,
    ``off ...``, ``not added (<reason>)``).
    """

    project: str
    root: str
    budget: int
    source: str
    files: tuple[str, ...]
    symbols: tuple[str, ...]
    text: str
    lines: int
    note: str
    warnings: tuple[str, ...] = ()

    @property
    def log_line(self) -> str:
        """``context pack: <note> root=<path>``, the one line a caller logs per pack."""
        return f"context pack: {self.note} root={self.root}"

    def to_dict(self) -> dict[str, Any]:
        """The result as JSON-ready data, with ``log_line`` beside the fields."""
        data = dataclasses.asdict(self)
        for key in ("files", "symbols", "warnings"):
            data[key] = list(data[key])
        data["log_line"] = self.log_line
        return data


def _defined_symbols(project: str, location: builder.CacheLocation, candidates: tuple[str, ...]) -> list[str]:
    """The *candidates* the root's graph defines; none when the graph cannot answer."""
    if not candidates:
        return []
    probe = pack.pack(project, symbols=candidates, budget_lines=1, root=location.root, kanban_root=location.kanban_root)
    return [item["name"] for item in probe["names"] if item["kind"] == "symbol" and item["indexed"]]


def _pack_block(
    project: str, location: builder.CacheLocation, budget: int, files: tuple[str, ...], symbols: list[str]
) -> tuple[list[str], str | None]:
    """The block's lines under *budget* (at least 1), or no lines and why the graph could not answer."""
    pack_budget = budget - 1 if budget > 1 else budget
    result = pack.pack(
        project,
        symbols=symbols,
        files=files,
        budget_lines=pack_budget,
        root=location.root,
        kanban_root=location.kanban_root,
    )
    if result["outcome"] != query.Outcome.ANSWERED.value:
        return [], _reason_text(result["reason"])
    block = pack.pack_lines(result)
    if budget > 1:
        block = [PACK_HEADING.format(budget=budget), *block]
    # As for the map: the cut counts printed lines, whatever a name or a signature carries.
    return "\n".join(block).split("\n")[:budget], None


def pack_text(
    project: str,
    task_readme: str | os.PathLike[str],
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
) -> DispatchPack:
    """The pack block for the names in *task_readme*, from *project*'s graph of *root*, under ``pack_budget_lines``.

    *root* and *kanban_root* default as for :func:`prepare`. Nothing is built
    and no query is counted: the pack is read from the graph the root already
    has. Never raises: any failure is empty text and a ``not added`` note
    naming it.
    """
    given_root = os.fspath(root) if root is not None else ""
    shown_root, budget, source, warnings = given_root or _NO_ROOT, 0, "default", ()
    files: tuple[str, ...] = ()
    symbols: list[str] = []
    try:
        location = builder.locate(project, root, kanban_root=kanban_root)
        shown_root = str(location.root)
        budgets = census.resolve_budgets(location.kanban_root, location.project_root)
        budget, source = budgets.pack_budget_lines, budgets.pack_source or "default"
        warnings = tuple(line for line in budgets.warnings if census.KEY_PACK_BUDGET_LINES in line)
        lines: list[str] = []
        if budget == 0:
            note = f"off ({census.KEY_PACK_BUDGET_LINES} = 0 in {source})"
        else:
            named = ticket_names.read_ticket_names(task_readme, location.root)
            files, symbols = named.files, _defined_symbols(project, location, named.symbols)
            failed = NOTHING_NAMED_REASON if not (files or symbols) else None
            if failed is None:
                lines, failed = _pack_block(project, location, budget, files, symbols)
            counts = f"{query._plural(len(files), 'file')} and {query._plural(len(symbols), 'symbol')}"
            note = (
                f"not added ({failed})"
                if failed
                else f"added {len(lines)} of {budget} lines for {counts} (budget from {source})"
            )
    except builder.BuildRefused as refusal:
        note, lines = f"not added ({_reason_text(refusal.message)})", []
    except Exception as exc:  # noqa: BLE001 -- the caller always gets an answer; the note names the failure
        note, lines = f"not added (the pack could not be produced: {_reason_text(str(exc))})", []
    return DispatchPack(
        project=project,
        root=shown_root,
        budget=budget,
        source=source,
        files=tuple(files),
        symbols=tuple(symbols),
        text="\n".join(lines),
        lines=len(lines),
        note=note,
        warnings=tuple(f"codegraph: {warning}" for warning in warnings),
    )


# -- the command line ------------------------------------------------------------


def _build_step(args: argparse.Namespace) -> int:
    """The child side of :func:`prepare`: refresh the graph and print the result, or the refusal, as JSON."""
    try:
        result = builder.refresh(args.project, args.root or None, kanban_root=args.kanban_root or None)
    except builder.BuildRefused as refusal:
        print(json.dumps({"refused": refusal.to_dict()}))
        return 0
    print(json.dumps(result.to_dict()))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description=(
            "Build or refresh a checkout root's code graph within kanban.cfg [codegraph] "
            f"{KEY_DISPATCH_BUILD_SECONDS} (default {DISPATCH_BUILD_SECONDS_DEFAULT}), and print the text a "
            "task prompt carries about it: the full graph paragraph when the graph is available or partial, "
            "one sentence when it is unavailable."
        ),
        epilog=(
            "stdout: the text to inject (--json: every field). stderr: any warning, then one line "
            "'codegraph: <state> root=<path> build=<seconds>s'. Exit status 0 whatever the state.\n"
            f"Example: {_PROG} --project pgai-agent-kanban --root /srv/checkout\n"
            f"Example: {_PROG} --map --project pgai-agent-kanban --root /srv/checkout\n"
            f"Example: {_PROG} --pack --task-readme /srv/kanban/projects/demo/tasks/demo-task/README.md "
            "--project pgai-agent-kanban --root /srv/checkout\n"
            f"Example: {_PROG} --doc-list --project pgai-agent-kanban --root /srv/checkout"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--project", required=True, metavar="NAME", help="the kanban project of the graph")
    roots = parser.add_mutually_exclusive_group()
    roots.add_argument(
        "--root", metavar="PATH", help="the checkout root to build (default: the project's [project] dev_tree_path)"
    )
    roots.add_argument(
        "--no-root",
        action="store_true",
        help=f"the dispatch has no checkout root: build nothing and print the sentence saying {NO_ROOT_REASON}",
    )
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="the kanban root (default: KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH)",
    )
    parser.add_argument(
        "--map",
        action="store_true",
        help=(
            "build nothing and print the repo map block a PM prompt carries for the root's graph, under "
            "[codegraph] map_budget_lines (0: print nothing); stderr gets one line 'repo map: <what happened> "
            "root=<path>'"
        ),
    )
    parser.add_argument(
        "--pack",
        action="store_true",
        help=(
            "build nothing and print the context pack block a CODER prompt carries for the files and symbols "
            "--task-readme names, from the root's graph, under [codegraph] pack_budget_lines (0: print nothing); "
            "stderr gets one line 'context pack: <what happened> root=<path>'"
        ),
    )
    parser.add_argument(
        "--doc-list",
        action="store_true",
        help=(
            "build nothing and print the doc list block a WRITER or TESTER prompt carries: the docs that mention "
            "what changed since the merge base of the root's HEAD with the project's prefixed main branch, under "
            "[codegraph] doc_list_budget_lines (0: print nothing); stderr gets one line 'doc list: <what "
            "happened> root=<path>'"
        ),
    )
    parser.add_argument(
        "--task-readme",
        metavar="PATH",
        help="with --pack: the task README whose ## Inputs and ## Required Output name the files and symbols",
    )
    parser.add_argument("--json", action="store_true", help="print every field as JSON instead of the text")
    parser.add_argument(
        "--build-command",
        metavar="COMMAND",
        help=(
            "run COMMAND (split as a shell would) in place of the build step, with --project, --root and "
            "--kanban-root appended; it prints the builder's JSON result and exits 0. For tests."
        ),
    )
    parser.add_argument("--build-step", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry: print the text (or JSON) on stdout, warnings and the log line on stderr; exit 0."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.build_step:
        return _build_step(args)
    if args.doc_list:
        if args.pack or args.map or args.no_root or args.task_readme:
            parser.error(
                "--doc-list reads a root's graph and git history: give --root PATH (or neither root flag for the "
                "dev tree), without --pack, --map, --task-readme or --no-root"
            )
        # Imported here: doc_list reads the code-graph command's own line formats, and that module imports this one.
        from pgai_agent_kanban.codegraph import doc_list

        found = doc_list.doc_list_text(args.project, args.root or None, kanban_root=args.kanban_root)
        if args.json:
            print(json.dumps(found.to_dict(), indent=2))
        elif found.text:
            print(found.text)
        for line in (*found.warnings, found.log_line):
            print(line, file=sys.stderr)
        return 0
    if args.pack:
        if args.map or args.no_root or not args.task_readme:
            parser.error(
                "--pack reads the names in a task README from a root's graph: give --task-readme PATH and "
                "--root PATH (or neither root flag for the dev tree), without --map or --no-root"
            )
        found = pack_text(args.project, args.task_readme, args.root or None, kanban_root=args.kanban_root)
        if args.json:
            print(json.dumps(found.to_dict(), indent=2))
        elif found.text:
            print(found.text)
        for line in (*found.warnings, found.log_line):
            print(line, file=sys.stderr)
        return 0
    if args.map:
        if args.no_root:
            parser.error("--map reads a root's graph: give --root PATH, or neither for the dev tree, not --no-root")
        found = map_text(args.project, args.root or None, kanban_root=args.kanban_root)
        if args.json:
            print(json.dumps(found.to_dict(), indent=2))
        elif found.text:
            print(found.text)
        for line in (*found.warnings, found.log_line):
            print(line, file=sys.stderr)
        return 0
    command = shlex.split(args.build_command) if args.build_command else None
    if args.no_root:
        result = no_root(args.project)
    else:
        result = prepare(args.project, args.root or None, kanban_root=args.kanban_root, build_command=command)
    print(json.dumps(result.to_dict(), indent=2) if args.json else result.text)
    for line in (*result.warnings, result.log_line):
        print(line, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
