"""
pgai_agent_kanban.codegraph — ask a checkout's code graph from the command line.

Usage::

    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] SUBCOMMAND [ARG] [--json] [--depth N]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] search TEXT [--kind KIND]... [--limit N]
        [--json]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] impact [--changed PATH...] [--base REF]
        [--depth N] [--json | --tests-only]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] map [--budget-lines N] [--json]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] pack [--symbol NAME]... [--file PATH]...
        [--budget-lines N] [--json]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] docs-for SYMBOL [--json]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] docs-for --file PATH [--json]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] docs-for --for-changes
        [--changed PATH...] [--base REF] [--json]
    python3 -m pgai_agent_kanban.codegraph --project NAME [--root PATH] docs-for --unresolved [--json]
    python3 -m pgai_agent_kanban.codegraph --project NAME health [--no-repair] [--json]

The shared flags may come before or after the subcommand; impact's own
flags (``--changed``, ``--base``, ``--tests-only``), pack's ``--symbol`` and
``--file``, and the ``--budget-lines`` of map and pack follow it, as does health's ``--no-repair``,
search's ``--kind`` and ``--limit``,
and docs-for's ``--file``, ``--for-changes`` (with ``--changed`` and ``--base``) and ``--unresolved``.

``--project NAME``  the kanban project the graph belongs to (required).
``--root PATH``     the checkout root to read; default the project's ``[project] dev_tree_path``.
``--json``          print the result as JSON instead of text.
``--depth N``       call levels ``callers``, ``callees`` and ``tests-for`` walk (default 1, at least 1);
                    caller levels ``impact`` walks (default 2; 0 lists only the changed symbols and their tests).

Subcommands
-----------
``search TEXT``       the definitions whose name or qualified name contains every whitespace-separated
                      word of *TEXT* (one argument), ASCII letter case ignored, best first
                      (:mod:`.search`): ``--kind KIND`` keeps only that kind (repeatable; one of
                      ``function``, ``method``, ``class``, ``test``, ``module``, ``script``), and
                      ``--limit N`` prints at most *N* hits (default 20, from 1 to 200).
``where SYMBOL``      where *SYMBOL* is defined.
``callers SYMBOL``    what calls, sources or invokes *SYMBOL*, each at its call site.
``callees SYMBOL``    what *SYMBOL* calls, sources or invokes, each at its definition.
``file PATH``         the definitions in one file (relative to the root, or absolute inside it).
``tests-for SYMBOL``  the tests that reach *SYMBOL*.
``impact``            what a change touches: the changed symbols, their callers to ``--depth``, the
                      tests that cover them (:mod:`.impact`).
``map``               the repo map: the most-referenced definitions by stored rank, grouped by file,
                      cut at ``--budget-lines N`` (default the project's ``map_budget_lines`` when
                      positive, else 200; :mod:`.repomap`).
``pack``              the context pack: for each ``--symbol NAME`` and each definition of each
                      ``--file PATH`` (both repeatable, at least one name), its definition line and
                      signature, doc line, direct callers, callees and tests, cut at ``--budget-lines N``
                      (default the project's ``pack_budget_lines`` when positive, else 150; :mod:`.pack`).
``docs-for``          the docs that mention something, from the doc tables the build's doc pass wrote, in
                      exactly one of four forms (:mod:`.docs_for`): ``docs-for SYMBOL``, the mentions of the
                      definition; ``docs-for --file PATH``, of the file or any definition in it;
                      ``docs-for --for-changes``, of any changed symbol or file, the change read as impact
                      reads it (``--changed PATH...``, else git against ``--base REF``), plus each
                      unresolved mention of a path the change deleted; ``docs-for --unresolved``, every
                      path a doc names that no file in the checkout has.
``status``            the graph's state and reason, its coverage and size figures, its last build.
``extractors``        the registered extractors (shipped or project) and the extensions each claims, the
                      root's languages no extractor reads, and the plugins that failed to load
                      (:mod:`.extractor_listing`).
``refresh``           bring the graph in step with the checkout, re-reading only changed files.
``rebuild``           drop the graph and build it again from nothing.
``health``            check the project's dev-tree graph with the five probes of :mod:`.health`, repairing
                      it with at most one refresh and one rebuild (none with ``--no-repair``), and write
                      the health record. It checks the ``[project] dev_tree_path`` root only, so
                      ``--root`` is refused.

The first ten are questions (:mod:`.search`, :mod:`.query`, :mod:`.impact`, :mod:`.repomap`,
:mod:`.pack`, :mod:`.docs_for`). A question asked
of a root with no graph, or with a graph that cannot be read, builds the graph
first (:func:`.builder.refresh`) and then answers; a note on stderr says so.
``status`` never builds: it reports a missing graph and the command that
builds it. ``extractors`` never builds either, and answers whatever the
graph's state, since it reports the registry and the root rather than the graph.

impact's flags
--------------
``--changed PATH...``  the changed files, one or more after the flag (relative to the root, or
                       absolute inside it); the flag may also repeat. Each file changed whole.
``--base REF``         with no ``--changed``, read the changed files and lines from git against
                       *REF*; default the merge base with the project's RC branch, else its main
                       branch (:mod:`.changes`). Not read when ``--changed`` is given.
``--tests-only``       print only the covering test files, one path per line.

Output
------
A question prints one line per hit, ``kind name file:line [confidence]``,
then one coverage line::

    function area shapes/geometry.py:4 [clean]
    method area shapes/geometry.py:21 [clean]
    coverage: python 100% bash 100%

A question with no hits prints the answer's reason in place of hits (``no
indexed file calls greet``). Where a file the graph does not read could add a
hit (a file not indexed, a partly read file whose unread lines name the
subject, or a submodule or nested repository the build did not enter), a line
starting ``incomplete:`` says which. A subject that is not in the
graph prints ``not indexed: <reason>``, then for ``callers`` and ``tests-for``
the call sites the graph knows of the name, one hit line each (and
``similar: ...`` when there are near names); a graph that is not offered prints ``unavailable: <reason>``.
The coverage line names every source language, for example
``coverage: python 100% rust 0% (142 files not indexed)``.

``impact`` prints three sections, ``changed:``, ``callers (depth N):`` and
``tests:``, each followed by one hit line per hit (``(none)`` when it has
none), then the ``incomplete:`` or ``not indexed:`` line when one applies,
then the coverage line. A changed file the graph does not index is listed
under ``changed:`` as ``not indexed: <path>``, a deleted one as
``deleted: <path>``, and the coverage line ends naming the files not
indexed. For example::

    changed:
    module c chain/c.py:1 [clean]
    function step_c chain/c.py:6 [clean]
    not indexed: tools/chain_report.rb
    callers (depth 2):
    function step_b chain/b.py:6 [clean]
    tests:
    test test_step_c tests/test_c.py:4 [clean]
    incomplete: 2 changed symbols in 1 indexed file, ...
    coverage: python 100% ruby 0% (1 file not indexed); changed but not indexed: tools/chain_report.rb

``search`` prints one ``kind qualified_name file:line`` line per hit, the
signature after it when the graph has one, best first; then ``more: N not
shown`` when ``--limit`` cut the list; then the coverage line
(:func:`.search.search_lines`)::

    class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle
    method shapes.geometry.Rectangle.area shapes/geometry.py:21 def area(self)
    more: 3 not shown
    coverage: python 100% bash 100%

A *TEXT* no definition matches prints what ``where`` prints for the same text
(``not indexed: <reason>``, ``similar: ...`` when there are near names).

``map`` prints one ``kind qualified_name file:line`` line per definition, the
signature after it when the graph has one, then the coverage line; it never
prints more lines than the budget (:func:`.repomap.map_lines`).

``pack`` prints each entry as a ``kind qualified_name file:line`` line (the
signature after it), then indented ``doc:``, ``callers:``, ``callees:`` and
``tests:`` lines, highest rank first; then one ``not indexed:`` line naming
each symbol or file that is not indexed, then the coverage line. It never
prints more lines than the budget, dropping the lowest-ranked entries whole
(:func:`.pack.pack_lines`).

``docs-for`` prints one line per mention, then one per unresolved mention,
then the docs line ``status`` prints (the root's doc tables, not this
answer's) and the coverage line::

    doc docs/guide.md:16 restock -> function inventory.stock.restock inventory/stock.py:4
    unresolved docs/paths.md:3 scripts/gone.sh
    docs: 5 files, 8 mentions, 1 unresolved
    coverage: python 100% bash 100%

Each mention is ``doc <doc path>:<line> <token> -> <kind> <qualified_name>
<file>:<line>``, the token as the doc writes it and the definition it names;
each unresolved mention is ``unresolved <doc path>:<line> <path as written>``.
An answer with no mention prints the docs and coverage lines alone. A symbol
or file not indexed prints ``not indexed: <reason>`` (and ``similar: ...``)
in place of mentions, and a graph that is unavailable, or whose docs are off
or not indexed, ``unavailable: <reason>``.

``impact --tests-only`` prints each covering test file once, closest to the
change first, one path per line, with no section, reason or coverage line
(nothing at all when no test covers the change); a graph that cannot answer
puts its ``unavailable:`` or ``not built:`` line on stderr instead.

``status`` prints one ``label: value`` line per figure, each language as
``<language>: <how it is read>, <indexed> of <files> files indexed (<pct>),
<lines> lines, <code lines> code lines`` (``bash: patterns, ...`` when the
pattern fallback reads bash; ``c: no extractor (language pack not installed), ...``
for a language a shipped query covers when the language pack is absent),
after the ``tests:`` line, when the census left test data out, one
``test data: N files under a test directory left out of the census`` line, when the
build met any, one ``not read: <dir> (submodule), <dir> (nested repository)`` line,
when any file was read with error regions, one ``partly read: N files with error
regions`` line, then one docs line, ``docs: N files, M mentions, U unresolved``
when the doc pass indexed the root's docs, ``docs: off`` with ``doc_links = false``,
or ``docs: not indexed (<reason>)``,
one ``plugin failed: <plugin> (<stage>): <error>`` line per project plugin
module that failed in the last build, then the coverage line. After the
``updated:`` line it prints one health line read from the project's stored
health record, never a probe: ``health: <verdict> (<reason>), checked <UTC time>``
(the reason only when the record has one), or ``health: not checked`` when there
is no record.

``health`` prints the same health line for the record it has just written,
then one ``<probe>: <result>`` line per probe in order (``ok``, ``repaired``,
``failed: <reason>`` or ``not run``), then one line per repair tried,
``repair: <refresh|rebuild> for <probe>: <outcome> (<reason>, <seconds> s)``,
or ``repairs: none``::

    health: repaired, checked 2026-11-11T03:00:00+00:00
    built: ok
    current: repaired
    answers: ok
    plugins: ok
    headroom: ok
    repair: refresh for current: ok (refresh: the graph is available, 0.4 s)

``extractors`` prints one line per registered extractor, then one per
uncovered language (``uncovered: none`` when there is none), then one
``plugin failed:`` line per plugin module that failed to load or register::

    extractor: python_ast (python): shipped, extensions .py .pyi, interpreters python
    extractor: foo_lines (foo): project, plugin foo_lines, extensions .foo
    uncovered: ruby, no extractor, 1 file
    uncovered: c, no extractor (language pack not installed), 6 files

``refresh`` and
``rebuild`` print what the build did (with the same ``plugin failed:`` lines),
then the coverage line. A failed plugin's files count as not indexed, so it
changes an exit code only as those files being unread would: when that leaves
the main language unread, ``refresh``, ``rebuild`` and ``status`` all exit 3.

``--json`` prints, on one document: for a question and ``status``, the query
module's result unchanged (the same JSON the REST routes return); for
``impact``, :func:`.impact.impact`'s result unchanged; for ``map``, :func:`.repomap.repo_map`'s
result unchanged; for ``search``, :func:`.search.search`'s result unchanged;
for ``pack``, :func:`.pack.pack`'s result unchanged; for ``docs-for``,
:func:`.docs_for.docs_for`'s result unchanged; for ``extractors``,
:func:`.extractor_listing.list_extractors`' result unchanged; for ``refresh`` and
``rebuild``, :meth:`.builder.BuildResult.to_dict`; for ``health``, the health
record exactly as ``health.json`` holds it (:meth:`.health.HealthRecord.to_dict`).
``status --json`` carries the stored record, or ``{"verdict": "not checked"}``,
as ``health``, and the docs line's figures as ``docs`` (:mod:`.query`). ``--json`` and ``--tests-only`` together are refused.

Exit codes
----------
``0``  answered (for ``status``: the state was reported; for ``extractors``: the listing was printed;
       for ``refresh`` and ``rebuild``: built; for ``health``: ``healthy``, ``repaired``,
       ``not applicable`` or ``build in progress``).
``2``  usage error: a bad flag or argument, a malformed or unknown project, a root that is not
       a directory, or no kanban root in the environment.
``3``  the graph is unavailable for this project: the census or ``[codegraph] enabled = false``
       rules it out (the reason is printed and nothing is built), no checkout root is configured,
       or the build failed. For ``health``: the verdict is ``degraded``. For ``docs-for``: also the
       root's docs are off (``doc_links = false``) or not indexed.
``4``  the symbol or file is not indexed: no file the graph reads defines it, or the file is
       one no extractor reads. An uncovered file's symbol answers ``not indexed``, never ``no callers``.
       For ``impact``: every changed file is not indexed (one indexed or deleted file answers 0).
       For ``pack``: every symbol and file named is not indexed (one indexed name answers 0).
       For ``search``: no definition of the kinds asked matches *TEXT*.
       For ``docs-for``: the SYMBOL or the ``--file`` is not indexed; ``--for-changes`` and
       ``--unresolved`` never exit 4, and a symbol no doc mentions answers 0.

``impact`` also exits 2 for a root that is not a git checkout or a ``--base``
that names no commit (:mod:`.changes`' refusals), and for a malformed
``--changed`` path. ``pack`` exits 2 when it is given no ``--symbol`` and no
``--file``, or a blank one. ``docs-for`` exits 2 when it is given no form,
or more than one, or ``--changed`` or ``--base`` without ``--for-changes``,
and for :mod:`.changes`' refusals in its change form, phrased for docs-for.
``health`` exits 2 for ``--root``.
``search`` exits 2 for a blank *TEXT*, a ``--kind`` it does not list and a
``--limit`` that is not a whole number from 1 to 200, before anything is read
or built.

Refusals (exit 2, and exit 3 for a root the project cannot provide) are
printed on stderr in the three-line ``error:`` / ``message:`` / ``remedy:`` form.
A remedy that reruns the command names the installed ``scripts/code-graph.sh``
by its full path under the kanban root, so it runs as printed from any directory.

The kanban root comes from ``KANBAN_ROOT``, else ``PGAI_AGENT_KANBAN_ROOT_PATH``.
Nothing is written inside the checkout root; the graph lives in the
project's cache (see :mod:`.builder`).

Query counts
------------
Run inside a task (``PGAI_TASK_ID`` and ``PGAI_TASKS_DIR`` name an existing
task folder, as the wake exports them for an agent session), every run that
reaches its subcommand adds one to that subcommand's count in the task's
``artifacts/codegraph_queries.json``
(:mod:`pgai_agent_kanban.metrics.codegraph_queries`); ``health``, a check
rather than a question, is not counted. Outside a task nothing is written,
and a count that cannot be written changes neither the output nor the exit
code.

Public API
----------
``main(argv=None) -> int``  the command line; ``EXIT_*``  the exit codes.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import shlex
import sqlite3
import sys
from collections.abc import Callable
from typing import Any

if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.codegraph import (  # noqa: E402
    builder,
    docs_for,
    extractor_listing,
    health,
    impact,
    pack,
    query,
    repomap,
    search,
)
from pgai_agent_kanban.lib.error_contract import emit_error_contract  # noqa: E402
from pgai_agent_kanban.lib.ini import is_project_name  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402
from pgai_agent_kanban.metrics import codegraph_queries  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402

__all__ = ["EXIT_ANSWERED", "EXIT_NOT_INDEXED", "EXIT_UNAVAILABLE", "EXIT_USAGE", "main"]

#: The question was answered (or the status reported, or the graph built).
EXIT_ANSWERED = 0
#: A bad flag, argument or project, or no kanban root in the environment.
EXIT_USAGE = 2
#: The graph is not offered for this project, or could not be built.
EXIT_UNAVAILABLE = 3
#: The symbol or file is not in the graph.
EXIT_NOT_INDEXED = 4

_PROG = "python3 -m pgai_agent_kanban.codegraph"
_EXAMPLE_PROJECT = "pgai-agent-kanban"
_SUBJECT_HELP = {
    "SYMBOL": "the symbol to look up, by name or qualified name (area, shapes.geometry.Rectangle.area)",
    "PATH": "the file to list, relative to the root or absolute inside it",
    "TEXT": "part of a definition's name, one argument; every word in it must be in the name or qualified name "
    "(rect, 'rect area')",
}
# Builder refusals that mean the project cannot provide a checkout to build from,
# rather than that the command line named something wrong.
_UNAVAILABLE_REFUSALS = frozenset(
    {"codegraph_build.root_unconfigured", "codegraph_build.root_relative", "codegraph_build.cache_inside_root"}
)
_OUTCOME_EXITS = {
    query.Outcome.ANSWERED.value: EXIT_ANSWERED,
    query.Outcome.NOT_INDEXED.value: EXIT_NOT_INDEXED,
    query.Outcome.UNAVAILABLE.value: EXIT_UNAVAILABLE,
    query.Outcome.NOT_BUILT.value: EXIT_UNAVAILABLE,
}


class _Refusal(Exception):
    """A refusal to report on stderr as the three-line error contract, with the exit code it ends with."""

    def __init__(self, error: str, message: str, remedy: str, exit_code: int) -> None:
        super().__init__(message)
        self.error, self.message, self.remedy, self.exit_code = error, message, remedy, exit_code


# -- what every subcommand needs -------------------------------------------------


def _kanban_root() -> pathlib.Path:
    """The kanban root from ``KANBAN_ROOT``, else ``PGAI_AGENT_KANBAN_ROOT_PATH``; refused when neither is set."""
    try:
        return OpsContext.from_env().kanban_root
    except RuntimeError as exc:
        raise _Refusal(
            "codegraph_cli.kanban_root_unset",
            f"no kanban root is set in the environment ({exc})",
            'export PGAI_AGENT_KANBAN_ROOT_PATH="$HOME/pgai_agent_kanban"',
            EXIT_USAGE,
        ) from None


def _kanban_root_or_none() -> pathlib.Path | None:
    """The kanban root from the environment, or None when none is set (a remedy then names the variable)."""
    try:
        return OpsContext.from_env().kanban_root
    except RuntimeError:
        return None


def _rerun(args: argparse.Namespace, project: str, *words: str) -> str:
    """The installed verb with ``--project``, any ``--root`` given, then *words*: a remedy that runs as printed."""
    command = [builder.verb_command(_kanban_root_or_none()), "--project", shlex.quote(project)]
    if _root(args):
        command += ["--root", shlex.quote(_root(args))]
    return " ".join(command + [shlex.quote(word) for word in words])


def _example_project() -> str:
    """The project a remedy names: the example project when it exists, else the first project directory."""
    kanban_root = _kanban_root_or_none()
    projects = sorted(path.name for path in (kanban_root / "projects").glob("*/")) if kanban_root else []
    valid = [name for name in projects if is_project_name(name)]
    return _EXAMPLE_PROJECT if _EXAMPLE_PROJECT in valid or not valid else valid[0]


def _project(args: argparse.Namespace) -> str:
    project = (getattr(args, "project", None) or "").strip()
    if not project:
        raise _Refusal(
            "codegraph_cli.project_missing",
            "--project NAME is required: the code graph belongs to one kanban project",
            _rerun(args, _example_project(), args.subcommand, *_subject_example(args)),
            EXIT_USAGE,
        )
    return project


def _subject_example(args: argparse.Namespace) -> list[str]:
    """The subcommand's own words a rerun repeats: its SYMBOL or PATH, search's TEXT with its ``--kind`` and
    ``--limit``, impact's ``--changed`` or ``--base``, pack's ``--symbol`` and ``--file``, or the first
    docs-for form given (``--unresolved`` when none is)."""
    if getattr(args, "subcommand", None) == search.QUESTION:
        return [args.subject, *_search_words(args)]
    if getattr(args, "subcommand", None) == docs_for.QUESTION:
        forms = _docs_for_forms(args)
        if forms:
            return _docs_for_words(args, forms[0])
        return ["--for-changes", *_change_words(args)] if _change_words(args) else ["--unresolved"]
    subject = getattr(args, "subject", None)
    if subject:
        return [subject]
    if getattr(args, "changed", None):
        return ["--changed", *args.changed]
    names = [
        word for flag in ("symbol", "file") for name in getattr(args, flag, None) or () for word in (f"--{flag}", name)
    ]
    if names:
        return names
    base = getattr(args, "base", None)
    return ["--base", base] if base else []


def _search_words(args: argparse.Namespace) -> list[str]:
    """search's ``--kind`` flags and ``--limit``, as given: the narrowing a rerun repeats."""
    words = [word for kind in getattr(args, "kind", None) or () for word in ("--kind", kind)]
    limit = getattr(args, "limit", None)
    return words + (["--limit", limit] if limit is not None else [])


def _change_words(args: argparse.Namespace) -> list[str]:
    """``--changed`` and its paths, else ``--base REF``, else nothing: the change a rerun repeats."""
    if getattr(args, "changed", None):
        return ["--changed", *args.changed]
    base = getattr(args, "base", None)
    return ["--base", base] if base is not None else []


# How a docs-for command line names each form, in the order the forms are read.
_DOCS_FOR_FLAGS = {
    docs_for.Form.SYMBOL: "SYMBOL",
    docs_for.Form.FILE: "--file",
    docs_for.Form.FOR_CHANGES: "--for-changes",
    docs_for.Form.UNRESOLVED: "--unresolved",
}


def _docs_for_forms(args: argparse.Namespace) -> list[docs_for.Form]:
    """The docs-for forms the command line names: SYMBOL, ``--file``, ``--for-changes``, ``--unresolved``."""
    named = {
        docs_for.Form.SYMBOL: getattr(args, "subject", None) is not None,
        docs_for.Form.FILE: getattr(args, "file", None) is not None,
        docs_for.Form.FOR_CHANGES: bool(getattr(args, "for_changes", False)),
        docs_for.Form.UNRESOLVED: bool(getattr(args, "unresolved", False)),
    }
    return [form for form in _DOCS_FOR_FLAGS if named[form]]


def _docs_for_words(args: argparse.Namespace, form: docs_for.Form) -> list[str]:
    """The words that ask docs-for *form* as this command line gave it: a rerun with that form alone."""
    if form is docs_for.Form.SYMBOL:
        return [args.subject]
    if form is docs_for.Form.FILE:
        return ["--file", args.file]
    if form is docs_for.Form.FOR_CHANGES:
        return ["--for-changes", *_change_words(args)]
    return ["--unresolved"]


def _root(args: argparse.Namespace) -> str | None:
    root = getattr(args, "root", None)
    return root if root and root.strip() else None


def _wants_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False))


def _print_json(data: dict[str, Any]) -> None:
    print(json.dumps(data, indent=2))


# -- text output -------------------------------------------------------------------


def _hit_line(hit: dict[str, Any]) -> str:
    """``kind name file:line [confidence]``."""
    return f"{hit['kind']} {hit['name']} {hit['file']}:{hit['line']} [{hit['confidence']}]"


def _question_lines(result: dict[str, Any]) -> list[str]:
    """The text answer of a question result: hits, or why there are none, then the coverage line."""
    outcome = result["outcome"]
    lines: list[str] = []
    if outcome == query.Outcome.UNAVAILABLE.value:
        lines.append(f"unavailable: {result['reason']}")
    elif outcome == query.Outcome.NOT_BUILT.value:
        lines.append(f"not built: {result['reason']}")
        if result["remedy"]:
            lines.append(f"build it: {result['remedy']}")
    elif outcome == query.Outcome.NOT_INDEXED.value:
        lines.append(f"not indexed: {result['reason']}")
        lines.extend(_hit_line(hit) for hit in result["hits"])
        if result["suggestions"]:
            lines.append("similar: " + ", ".join(result["suggestions"]))
    else:
        lines.extend(_hit_line(hit) for hit in result["hits"])
        if not result["complete"]:
            lines.append(f"incomplete: {result['reason']}")
        elif not result["hits"]:
            lines.append(result["reason"])
    lines.append(result["coverage"]["line"])
    return lines


def _changed_line(hit: dict[str, Any]) -> str:
    """One ``changed:`` hit: its hit line, or ``not indexed: PATH`` (``deleted: PATH``) for a file not in the graph."""
    if hit.get("indexed", True):
        return _hit_line(hit)
    return f"{'deleted' if hit.get('deleted') else 'not indexed'}: {hit['file']}"


def _section(title: str, lines: list[str]) -> list[str]:
    """``title:`` and its lines, or ``(none)`` under it when it has none."""
    return [f"{title}:", *(lines or ["(none)"])]


def _impact_lines(result: dict[str, Any]) -> list[str]:
    """The text answer of an impact result: the three sections, why it is partial, then the coverage line."""
    outcome = result["outcome"]
    if outcome in {query.Outcome.UNAVAILABLE.value, query.Outcome.NOT_BUILT.value}:
        return _question_lines(result)
    lines = [
        *_section("changed", [_changed_line(hit) for hit in result["changed"]]),
        *_section(f"callers (depth {result['depth']})", [_hit_line(hit) for hit in result["callers"]]),
        *_section("tests", [_hit_line(hit) for hit in result["tests"]]),
    ]
    if outcome == query.Outcome.NOT_INDEXED.value:
        lines.append(f"not indexed: {result['reason']}")
    elif not result["complete"]:
        lines.append(f"incomplete: {result['reason']}")
    elif not result["changed"]:
        lines.append(result["reason"])
    lines.append(result["coverage"]["line"])
    return lines


def _language_line(language: dict[str, Any], size: dict[str, Any] | None) -> str:
    """``python: ast, 6 of 6 files indexed (100%), 120 lines, 95 code lines``.

    A language nothing reads shows ``not indexed`` in place of the mode, or
    ``no extractor (<reason>)`` when its entry says why.
    """
    reason = language.get("reason", "")
    mode = language["mode"] or (f"no extractor ({reason})" if reason else "not indexed")
    line = f"{language['language']}: {mode}, {language['indexed']} of {language['files']} files indexed"
    line += f" ({language['pct']:g}%)"
    if size is not None:
        line += f", {size['lines']} lines, {size['code_lines']} code lines"
    return line


def _status_lines(result: dict[str, Any]) -> list[str]:
    """The text form of a status result: one ``label: value`` line per figure, then the coverage line."""
    lines = [f"state: {result['state']}" + (f" ({result['state_reason']})" if result["state_reason"] else "")]
    if result["outcome"] == query.Outcome.NOT_BUILT.value:
        lines.append(f"not built: {result['reason']}")
        if result["remedy"]:
            lines.append(f"build it: {result['remedy']}")
    lines.append(f"root: {result['root']}")
    if result["graph"]:
        lines.append(f"graph: {result['graph']}")
    lines.append(f"commit: {result['commit'] or 'none'}")
    lines.append(f"files: {result['files']['indexed']} indexed of {result['files']['seen']} seen")
    lines.append(f"nodes: {result['nodes']}")
    lines.append(f"edges: {result['edges']}")
    sizes = {size["language"]: size for size in result["sizes"]["languages"]}
    lines.extend(
        _language_line(language, sizes.get(language["language"])) for language in result["coverage"]["languages"]
    )
    tests = result["sizes"]["tests"]
    lines.append(f"tests: {tests['files']} files, {tests['lines']} lines, {tests['functions']} test functions")
    test_data = result["coverage"].get("files_test_data", 0)
    if test_data:
        lines.append(f"test data: {query._plural(test_data, 'file')} under a test directory left out of the census")
    unread = result.get("unread_directories") or []
    if unread:
        lines.append("not read: " + ", ".join(f"{entry['path']} ({entry['kind']})" for entry in unread))
    partly = result.get("files_partly_read", 0)
    if partly:
        lines.append(f"partly read: {query._plural(partly, 'file')} with error regions")
    lines.append(_docs_line(result["docs"]))
    lines.append(f"built: {result['built_at'] or 'never'}")
    lines.append(f"updated: {result['updated_at'] or 'never'}")
    lines.append(_health_line(result["health"]))
    lines.extend(
        f"plugin failed: {failure['plugin']} ({failure['stage']}): {failure['error']}"
        for failure in result.get("plugin_failures", ())
    )
    lines.append(result["coverage"]["line"])
    return lines


def _docs_line(docs: dict[str, Any]) -> str:
    """``docs: 5 files, 8 mentions, 1 unresolved``, ``docs: off`` or ``docs: not indexed (<reason>)``.

    *docs* is a status result's ``docs`` object (:meth:`.builder.DocsState.to_dict`).
    """
    if docs["state"] == builder.DOCS_INDEXED:
        return f"docs: {docs['files']} files, {docs['mentions']} mentions, {docs['unresolved']} unresolved"
    if docs["state"] == builder.DOCS_OFF:
        return "docs: off"
    return f"docs: not indexed ({docs['reason']})" if docs["reason"] else "docs: not indexed"


def _mention_line(mention: dict[str, Any]) -> str:
    """``doc docs/guide.md:16 restock -> function inventory.stock.restock inventory/stock.py:4``."""
    target = mention["target"]
    return (
        f"doc {mention['doc']}:{mention['line']} {mention['token']} -> "
        f"{target['kind']} {target['qualified_name']} {target['file']}:{target['line']}"
    )


def _unresolved_line(unresolved: dict[str, Any]) -> str:
    """``unresolved docs/paths.md:3 scripts/gone.sh``: the doc, its line and the path as written."""
    return f"unresolved {unresolved['doc']}:{unresolved['line']} {unresolved['path']}"


def _docs_for_lines(result: dict[str, Any]) -> list[str]:
    """The text answer of a docs-for result: its mentions and unresolved mentions, or why it has none to
    give (not indexed, unavailable), then the docs line and the coverage line."""
    if result["outcome"] == query.Outcome.ANSWERED.value:
        lines = [_mention_line(mention) for mention in result["mentions"]]
        lines += [_unresolved_line(unresolved) for unresolved in result["unresolved"]]
    else:
        lines = _question_lines(result)[:-1]
    return [*lines, _docs_line(result["docs"]), result["coverage"]["line"]]


def _health_line(record: dict[str, Any]) -> str:
    """``health: degraded (current: ...), checked 2026-11-11T03:00:00+00:00``, or ``health: not checked``."""
    line = f"health: {record.get('verdict') or 'not checked'}"
    if record.get("reason"):
        line += f" ({record['reason']})"
    if record.get("checked_at"):
        line += f", checked {record['checked_at']}"
    return line


def _probe_line(probe: dict[str, Any]) -> str:
    """``built: ok``, ``current: repaired``, ``answers: failed: <reason>`` or ``plugins: not run``."""
    line = f"{probe['probe']}: {probe['result']}"
    return line + f": {probe['reason']}" if probe["result"] == health.RESULT_FAILED else line


def _repair_line(repair: dict[str, Any]) -> str:
    """``repair: refresh for built: ok (cold build: the graph is available, 1.2 s)``; no seconds when not started."""
    why = repair["reason"]
    if repair["outcome"] != health.OUTCOME_NOT_STARTED:
        why += f", {repair['seconds']:g} s"
    return f"repair: {repair['repair']} for {repair['probe']}: {repair['outcome']} ({why})"


def _health_lines(record: dict[str, Any]) -> list[str]:
    """The text form of a health record: the health line, one line per probe, one per repair tried."""
    lines = [_health_line(record), *(_probe_line(probe) for probe in record["probes"])]
    lines.extend([_repair_line(repair) for repair in record["repairs"]] or ["repairs: none"])
    return lines


def _extractor_line(extractor: dict[str, Any]) -> str:
    """``extractor: python_ast (python): shipped, extensions .py .pyi, interpreters python``."""
    line = f"extractor: {extractor['name']} ({extractor['language']}): {extractor['source']}"
    if extractor["plugin"]:
        line += f", plugin {extractor['plugin']}"
    for label, claims in (("extensions", extractor["extensions"]), ("interpreters", extractor["interpreters"])):
        if claims:
            line += f", {label} " + " ".join(claims)
    return line


def _uncovered_line(language: dict[str, Any]) -> str:
    """``uncovered: c, no extractor (language pack not installed), 6 files``; the reason as status gives it."""
    why = "no extractor" + (f" ({language['reason']})" if language["reason"] else "")
    files = f"{language['files']} file" + ("" if language["files"] == 1 else "s")
    return f"uncovered: {language['language']}, {why}, {files}"


def _extractors_lines(result: dict[str, Any]) -> list[str]:
    """The text form of an extractors listing: one line per extractor, per uncovered language, per failed plugin."""
    lines = [_extractor_line(extractor) for extractor in result["extractors"]]
    lines.extend([_uncovered_line(language) for language in result["uncovered"]] or ["uncovered: none"])
    lines.extend(
        f"plugin failed: {failure['plugin']} ({failure['stage']}): {failure['error']}"
        for failure in result["plugin_failures"]
    )
    return lines


def _build_lines(build: builder.BuildResult) -> list[str]:
    """The text form of a build result: what it did, or why it built nothing.

    A built graph also gets one ``skipped: <module> (<reason>)`` line per
    extractor module that registered nothing because a library it needs would
    not import; the reason says whether its files stay with a fallback
    extractor or are not read (:func:`~.extractors.base.load_extractors`).
    """
    failed = [f"plugin failed: {failure.line()}" for failure in build.plugin_failures]
    if not build.built:
        lines = [f"unavailable: {build.verdict.reason}"]
        if build.removed:
            lines.append(f"removed: the earlier graph of {build.root} ({len(build.removed)} files)")
        return lines + failed
    lines = [
        f"{build.mode}: {build.files} files, {build.nodes} nodes, {build.edges} edges in {build.seconds:g} s",
        f"extracted: {len(build.extracted)}, added: {len(build.added)}, "
        f"changed: {len(build.changed)}, removed: {len(build.removed)}",
        f"graph: {build.graph}",
    ]
    lines.extend(f"skipped: {module} ({why})" for module, why in sorted(build.extractors_skipped.items()))
    return lines + failed


def _print_lines(lines: list[str]) -> None:
    print("\n".join(lines))


# -- the subcommands ---------------------------------------------------------------


def _ask(args: argparse.Namespace, kanban_root: pathlib.Path) -> dict[str, Any]:
    return query.ask(
        args.subcommand,
        _project(args),
        getattr(args, "subject", "") or "",
        depth=getattr(args, "depth", query.DEFAULT_DEPTH),
        root=_root(args),
        kanban_root=kanban_root,
    )


def _build(
    kind: Callable[..., builder.BuildResult], args: argparse.Namespace, kanban_root: pathlib.Path
) -> builder.BuildResult:
    """Run one builder function; a failure while building ends as exit 3, naming what failed."""
    try:
        return kind(_project(args), _root(args), kanban_root=kanban_root)
    except (OSError, sqlite3.Error) as exc:
        raise _Refusal(
            "codegraph_cli.build_failed",
            f"building the code graph failed: {exc}",
            _rerun(args, _project(args), "rebuild"),
            EXIT_UNAVAILABLE,
        ) from None


def _impact(args: argparse.Namespace, kanban_root: pathlib.Path) -> dict[str, Any]:
    return impact.impact(
        _project(args),
        getattr(args, "changed", None),
        base=getattr(args, "base", None),
        depth=getattr(args, "depth", impact.DEFAULT_DEPTH),
        root=_root(args),
        kanban_root=kanban_root,
    )


def _answer(
    ask: Callable[[argparse.Namespace, pathlib.Path], dict[str, Any]], args: argparse.Namespace
) -> dict[str, Any]:
    """*ask*'s result, building the graph first (with a note on stderr) when the root has none."""
    kanban_root = _kanban_root()
    result = ask(args, kanban_root)
    if result["outcome"] == query.Outcome.NOT_BUILT.value:
        build = _build(builder.refresh, args, kanban_root)
        if build.built:
            print(
                f"code graph: no graph was built for {build.root}; built it "
                f"({build.files} files, {build.seconds:g} s)",
                file=sys.stderr,
            )
        result = ask(args, kanban_root)
    return result


def _cmd_question(args: argparse.Namespace) -> int:
    """where, callers, callees, file, tests-for: answer, building the graph first when the root has none."""
    result = _answer(_ask, args)
    if _wants_json(args):
        _print_json(result)
    else:
        _print_lines(_question_lines(result))
    return _OUTCOME_EXITS[result["outcome"]]


def _cmd_impact(args: argparse.Namespace) -> int:
    """impact: what the changed files touch, as sections, JSON or the bare test file list; builds first."""
    tests_only = bool(getattr(args, "tests_only", False))
    if tests_only and _wants_json(args):
        raise _Refusal(
            "codegraph_cli.output_conflict",
            "--json and --tests-only each choose what impact prints; give one of them",
            _rerun(args, _project(args), "impact", *_subject_example(args), "--tests-only"),
            EXIT_USAGE,
        )
    result = _answer(_impact, args)
    if _wants_json(args):
        _print_json(result)
    elif tests_only:
        files = impact.covering_test_files(result)
        if files:
            _print_lines(files)
        if result["outcome"] in {query.Outcome.UNAVAILABLE.value, query.Outcome.NOT_BUILT.value}:
            print(_question_lines(result)[0], file=sys.stderr)
    else:
        _print_lines(_impact_lines(result))
    return _OUTCOME_EXITS[result["outcome"]]


def _repo_map(args: argparse.Namespace, kanban_root: pathlib.Path) -> dict[str, Any]:
    return repomap.repo_map(
        _project(args), budget_lines=getattr(args, "budget_lines", None), root=_root(args), kanban_root=kanban_root
    )


def _cmd_map(args: argparse.Namespace) -> int:
    """map: the repo map under its line budget, as text or JSON; builds first. Budget warnings go to stderr."""
    result = _answer(_repo_map, args)
    for warning in result["budget"]["warnings"]:
        print(warning, file=sys.stderr)
    if _wants_json(args):
        _print_json(result)
    else:
        _print_lines(repomap.map_lines(result))
    return _OUTCOME_EXITS[result["outcome"]]


def _context_pack(args: argparse.Namespace, kanban_root: pathlib.Path) -> dict[str, Any]:
    return pack.pack(
        _project(args),
        symbols=getattr(args, "symbol", None),
        files=getattr(args, "file", None),
        budget_lines=getattr(args, "budget_lines", None),
        root=_root(args),
        kanban_root=kanban_root,
    )


def _cmd_pack(args: argparse.Namespace) -> int:
    """pack: the context pack for the named symbols and files under its budget, as text or JSON; builds first.

    No ``--symbol`` and no ``--file`` is refused before anything is read or built. Budget warnings go to stderr.
    """
    if not getattr(args, "symbol", None) and not getattr(args, "file", None):
        # BLOCK-WORTHY: a pack of nothing answers nothing; refused (exit 2) before the graph is read or built.
        # CENSUS-ANCHOR: codegraph-cli-02
        raise _Refusal(
            "codegraph_cli.pack_names_missing",
            "pack needs at least one name to pack: give one or more --symbol NAME or --file PATH",
            _rerun(args, _project(args), "pack", "--symbol", "main"),
            EXIT_USAGE,
        )
    result = _answer(_context_pack, args)
    for warning in result["budget"]["warnings"]:
        print(warning, file=sys.stderr)
    if _wants_json(args):
        _print_json(result)
    else:
        _print_lines(pack.pack_lines(result))
    return _OUTCOME_EXITS[result["outcome"]]


def _search(args: argparse.Namespace, kanban_root: pathlib.Path) -> dict[str, Any]:
    """The search module's result; its blank text, unknown kind and bad limit refusals are ValueErrors,
    raised before anything is read or built, which :func:`_refused` reports (exit 2)."""
    limit = getattr(args, "limit", None)
    return search.search(
        _project(args),
        args.subject,
        kinds=getattr(args, "kind", None),
        limit=search.DEFAULT_LIMIT if limit is None else limit,
        root=_root(args),
        kanban_root=kanban_root,
    )


def _cmd_search(args: argparse.Namespace) -> int:
    """search: the definitions whose name contains every word of TEXT, as text or JSON; builds first."""
    result = _answer(_search, args)
    if _wants_json(args):
        _print_json(result)
    else:
        _print_lines(search.search_lines(result))
    return _OUTCOME_EXITS[result["outcome"]]


def _docs_for_form(args: argparse.Namespace) -> docs_for.Form:
    """The one docs-for form the command line names; refused (exit 2) when it names none or several, or gives
    ``--changed`` or ``--base`` to a form other than ``--for-changes``."""
    forms = _docs_for_forms(args)
    if not forms:
        # BLOCK-WORTHY: a docs-for of no form asks nothing; refused (exit 2) before the graph is read or built.
        # CENSUS-ANCHOR: codegraph-cli-04
        raise _Refusal(
            "codegraph_cli.docs_for_form_missing",
            "docs-for needs one form: a SYMBOL, --file PATH, --for-changes or --unresolved"
            + ("; --changed and --base go with --for-changes" if _change_words(args) else ""),
            _rerun(args, _project(args), docs_for.QUESTION, *_subject_example(args)),
            EXIT_USAGE,
        )
    stray_change = bool(_change_words(args)) and forms[0] is not docs_for.Form.FOR_CHANGES
    if len(forms) > 1 or stray_change:
        given = " and ".join(_DOCS_FOR_FLAGS[form] for form in forms)
        why = (
            f"docs-for answers one form at a time, got {given}; give one of them"
            if len(forms) > 1
            else f"--changed and --base read a change for docs-for --for-changes only, not for {given}; drop them"
        )
        # BLOCK-WORTHY: two forms, or a change given to another form, would answer a question nobody asked;
        # refused (exit 2) before the graph is read or built, with a rerun of the first form given alone.
        # CENSUS-ANCHOR: codegraph-cli-05
        raise _Refusal(
            "codegraph_cli.docs_for_form_conflict",
            why,
            _rerun(args, _project(args), docs_for.QUESTION, *_docs_for_words(args, forms[0])),
            EXIT_USAGE,
        )
    return forms[0]


def _docs_for(args: argparse.Namespace, kanban_root: pathlib.Path) -> dict[str, Any]:
    form = _docs_for_form(args)
    for_changes = form is docs_for.Form.FOR_CHANGES
    return docs_for.docs_for(
        _project(args),
        args.subject if form is docs_for.Form.SYMBOL else None,
        file=args.file if form is docs_for.Form.FILE else None,
        for_changes=for_changes,
        changed=args.changed if for_changes else None,
        base=args.base if for_changes else None,
        unresolved=form is docs_for.Form.UNRESOLVED,
        root=_root(args),
        kanban_root=kanban_root,
    )


def _cmd_docs_for(args: argparse.Namespace) -> int:
    """docs-for: the docs that mention a symbol, a file or a change, or every unresolved mention; builds first.

    No form, or more than one, is refused before anything is read or built.
    """
    _docs_for_form(args)
    result = _answer(_docs_for, args)
    if _wants_json(args):
        _print_json(result)
    else:
        _print_lines(_docs_for_lines(result))
    return _OUTCOME_EXITS[result["outcome"]]


def _cmd_status(args: argparse.Namespace) -> int:
    """status: the query module's status result; never builds."""
    result = query.status(_project(args), root=_root(args), kanban_root=_kanban_root())
    if _wants_json(args):
        _print_json(result)
    else:
        _print_lines(_status_lines(result))
    return EXIT_UNAVAILABLE if result["outcome"] == query.Outcome.UNAVAILABLE.value else EXIT_ANSWERED


def _cmd_health(args: argparse.Namespace) -> int:
    """health: check the project's dev-tree graph, repairing it unless ``--no-repair``; print the record.

    Exit 3 when the verdict is ``degraded``, else 0. ``--root`` is refused before anything is checked.
    """
    project = _project(args)
    if _root(args):
        # BLOCK-WORTHY: the health record is the dev-tree root's alone; checking or recording another
        # checkout would misreport the watched graph, so --root is refused (exit 2) before anything runs.
        # CENSUS-ANCHOR: codegraph-cli-03
        raise _Refusal(
            "codegraph_cli.health_root_given",
            "health checks the project's dev-tree root ([project] dev_tree_path) only; it takes no --root",
            " ".join([builder.verb_command(_kanban_root_or_none()), "--project", shlex.quote(project), "health"]),
            EXIT_USAGE,
        )
    record = health.check(project, kanban_root=_kanban_root(), repair=not getattr(args, "no_repair", False))
    data = record.to_dict()
    if _wants_json(args):
        _print_json(data)
    else:
        _print_lines(_health_lines(data))
    return EXIT_UNAVAILABLE if record.verdict == health.VERDICT_DEGRADED else EXIT_ANSWERED


def _cmd_extractors(args: argparse.Namespace) -> int:
    """extractors: the registered extractors, the uncovered languages and failed plugins; never builds."""
    result = extractor_listing.list_extractors(_project(args), root=_root(args), kanban_root=_kanban_root())
    if _wants_json(args):
        _print_json(result)
    else:
        _print_lines(_extractors_lines(result))
    return EXIT_ANSWERED


def _cmd_build(kind: Callable[..., builder.BuildResult]) -> Callable[[argparse.Namespace], int]:
    """refresh or rebuild: run the builder, print what it did and the coverage line."""

    def run(args: argparse.Namespace) -> int:
        kanban_root = _kanban_root()
        build = _build(kind, args, kanban_root)
        if _wants_json(args):
            _print_json(build.to_dict())
        else:
            coverage = query.status(build.project, root=build.root, kanban_root=kanban_root)["coverage"]["line"]
            _print_lines([*_build_lines(build), coverage])
        return EXIT_ANSWERED if build.built else EXIT_UNAVAILABLE

    return run


def _refused(handler: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """*handler*, with every refusal printed on stderr as the error contract and turned into its exit code."""

    def run(args: argparse.Namespace) -> int:
        try:
            return handler(args)
        except _Refusal as refusal:
            error, message, remedy, code = refusal.error, refusal.message, refusal.remedy, refusal.exit_code
        except builder.BuildRefused as refusal:
            error, message, remedy = refusal.error, refusal.message, refusal.remedy
            code = EXIT_UNAVAILABLE if refusal.error in _UNAVAILABLE_REFUSALS else EXIT_USAGE
        except ValueError as exc:
            error, message = "codegraph_cli.argument_invalid", str(exc)
            remedy = f"{builder.verb_command(_kanban_root_or_none())} --help"
            code = EXIT_USAGE
        # BLOCK-WORTHY: a refusal answers nothing and builds nothing; the command line
        # named a project, root or subject the graph cannot be asked about, or the
        # project cannot provide a checkout. Exit 2 or 3 as the module docstring says.
        # CENSUS-ANCHOR: codegraph-cli-01
        emit_error_contract(error, message, remedy)
        return code

    return run


def _counted(subcommand: str, handler: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """*handler*, then one count of *subcommand* in the task's metrics record when run inside a task.

    :func:`.codegraph_queries.record_query` writes nothing outside a task and never raises or prints,
    so the run's output and exit code are the handler's alone.
    """

    def run(args: argparse.Namespace) -> int:
        try:
            return handler(args)
        finally:
            codegraph_queries.record_query(subcommand)

    return run


# -- the parser ----------------------------------------------------------------------


def _whole_number(text: str, least: int, wanted: str) -> int:
    """*text* as a whole number of at least *least*; refused, naming *wanted*, otherwise."""
    try:
        value = int(text.strip())
    except ValueError:
        value = least - 1
    if value < least:
        raise argparse.ArgumentTypeError(f"must be {wanted}, got {text!r}")
    return value


def _depth(text: str) -> int:
    """``--depth`` of where, callers, callees, file and tests-for: a whole number of at least 1."""
    return _whole_number(text, 1, "a whole number of at least 1")


def _budget_lines(text: str) -> int:
    """``--budget-lines`` of map and pack: a whole number of at least 1."""
    return _whole_number(text, 1, "a whole number of at least 1")


def _impact_depth(text: str) -> int:
    """``--depth`` of impact: a whole number of at least 0."""
    return _whole_number(text, 0, "a whole number of at least 0")


def _any_depth(text: str) -> int:
    """``--depth`` before the subcommand: at least 0 here, settled per subcommand after parsing."""
    return _whole_number(text, 0, "a whole number of at least 1 (at least 0 for impact)")


# Each subcommand's --depth: its parser type, its default and its help.
_DEPTH_HELP = f"call levels callers, callees and tests-for walk (default {query.DEFAULT_DEPTH})"
_IMPACT_DEPTH_HELP = (
    f"caller levels impact walks (default {impact.DEFAULT_DEPTH}; 0 lists only the changed symbols and their tests)"
)
_TOP_DEPTH_HELP = (
    f"call levels callers, callees and tests-for walk (default {query.DEFAULT_DEPTH}); "
    f"caller levels impact walks (default {impact.DEFAULT_DEPTH}, 0 allowed)"
)


class _Parser(argparse.ArgumentParser):
    """The top-level parser: once the subcommand is known, it settles ``--depth`` for it.

    ``--depth`` given before the subcommand is read as at least 0; impact keeps
    that, every other subcommand is refused below 1 (exit 2). An absent
    ``--depth`` becomes the subcommand's default: 2 for impact, else 1.
    """

    def parse_args(self, args=None, namespace=None):  # type: ignore[override]
        parsed = super().parse_args(args, namespace)
        is_impact = getattr(parsed, "subcommand", None) == impact.QUESTION
        depth = getattr(parsed, "depth", None)
        if depth is None:
            parsed.depth = impact.DEFAULT_DEPTH if is_impact else query.DEFAULT_DEPTH
        elif depth < 1 and not is_impact:
            self.error(f"argument --depth: must be a whole number of at least 1, got '{depth}'")
        return parsed


def _add_shared_flags(
    parser: argparse.ArgumentParser,
    *,
    top_level: bool,
    depth_type: Callable[[str], int] = _depth,
    depth_help: str = _DEPTH_HELP,
) -> None:
    """The four shared flags. On a subcommand their defaults are suppressed, so a flag given before the
    subcommand is not overwritten by the subcommand's default; the top level's --depth defaults to None,
    which :class:`_Parser` settles."""
    unset = {} if top_level else {"default": argparse.SUPPRESS}
    parser.add_argument("--project", metavar="NAME", help="the kanban project of the graph (required)", **unset)
    parser.add_argument(
        "--root",
        metavar="PATH",
        help="the checkout root to read (default: the project's [project] dev_tree_path)",
        **unset,
    )
    parser.add_argument("--json", action="store_true", help="print the result as JSON", **unset)
    parser.add_argument(
        "--depth",
        metavar="N",
        type=depth_type,
        help=depth_help,
        **({"default": None} if top_level else unset),
    )


def _add_impact_flags(parser: argparse.ArgumentParser) -> None:
    """impact's own flags: the changed files, the base git diffs against, and the bare test list."""
    parser.add_argument(
        "--changed",
        metavar="PATH",
        nargs="+",
        action="extend",
        default=None,
        help="the changed files, one or more (relative to the root or absolute inside it); the flag may repeat",
    )
    parser.add_argument(
        "--base",
        metavar="REF",
        default=None,
        help="with no --changed, the ref git diffs against (default: the merge base with the RC branch, "
        "else the main branch)",
    )
    parser.add_argument(
        "--tests-only",
        action="store_true",
        help="print only the covering test files, one path per line",
    )


def _add_pack_flags(parser: argparse.ArgumentParser) -> None:
    """pack's own flags: the symbols and the files to pack, each repeatable; every one given is packed."""
    parser.add_argument(
        "--symbol",
        metavar="NAME",
        action="append",
        default=None,
        help="a symbol to pack, by name or qualified name (area, shapes.geometry.Rectangle.area); repeatable",
    )
    parser.add_argument(
        "--file",
        metavar="PATH",
        action="append",
        default=None,
        help="a file whose definitions to pack, relative to the root or absolute inside it; repeatable",
    )


def _add_search_flags(parser: argparse.ArgumentParser) -> None:
    """search's own flags: the kinds to keep (repeatable, every one given kept) and the most hits to print.

    Both are read as given and checked by :func:`.search.search`, so a bad value is refused in the error
    contract's three lines (exit 2) rather than argparse's usage form.
    """
    parser.add_argument(
        "--kind",
        metavar="KIND",
        action="append",
        default=None,
        help=f"keep only definitions of this kind, one of {', '.join(search.LISTED_KINDS)}; repeatable "
        "(default: every one)",
    )
    parser.add_argument(
        "--limit",
        metavar="N",
        default=None,
        help=f"the most hits to print, a whole number from {search.MIN_LIMIT} to {search.MAX_LIMIT} "
        f"(default {search.DEFAULT_LIMIT}); 'more: N not shown' says how many it cut",
    )


def _add_docs_for_flags(parser: argparse.ArgumentParser) -> None:
    """docs-for's own words: an optional SYMBOL and the form flags, exactly one form per run;
    ``--changed`` and ``--base`` read the change of ``--for-changes`` as impact's do."""
    parser.add_argument(
        "subject",
        metavar="SYMBOL",
        nargs="?",
        default=None,
        help="the symbol whose doc mentions to list, by name or qualified name "
        "(restock, inventory.stock.restock); give it or one form flag",
    )
    parser.add_argument(
        "--file",
        metavar="PATH",
        default=None,
        help="list the docs that mention this file or a definition in it (relative to the root or absolute inside it)",
    )
    parser.add_argument(
        "--for-changes",
        action="store_true",
        help="list the docs that mention a changed symbol or file, and the unresolved mentions of a deleted path",
    )
    parser.add_argument(
        "--changed",
        metavar="PATH",
        nargs="+",
        action="extend",
        default=None,
        help="with --for-changes: the changed files, one or more (relative to the root or absolute inside it); "
        "the flag may repeat",
    )
    parser.add_argument(
        "--base",
        metavar="REF",
        default=None,
        help="with --for-changes and no --changed: the ref git diffs against (default: the merge base with the "
        "RC branch, else the main branch)",
    )
    parser.add_argument(
        "--unresolved",
        action="store_true",
        help="list every path a doc names that no file in the checkout has",
    )


# The subcommands that take --budget-lines, and each one's default when the project sets none.
_BUDGET_DEFAULTS = {repomap.QUESTION: repomap.DEFAULT_BUDGET_LINES, pack.QUESTION: pack.DEFAULT_BUDGET_LINES}


_SUBCOMMANDS: tuple[tuple[str, str, str], ...] = (
    ("search", "TEXT", "the definitions whose name or qualified name contains every word of TEXT, best first"),
    ("where", "SYMBOL", "where SYMBOL is defined"),
    ("callers", "SYMBOL", "what calls, sources or invokes SYMBOL, each at its call site"),
    ("callees", "SYMBOL", "what SYMBOL calls, sources or invokes, each at its definition"),
    ("file", "PATH", "the definitions in one file, relative to the root or absolute inside it"),
    ("tests-for", "SYMBOL", "the tests that reach SYMBOL"),
    ("impact", "", "what a change touches: changed symbols, their callers to --depth, the tests covering them"),
    ("map", "", "the repo map: the most-referenced definitions by rank, grouped by file, cut at --budget-lines"),
    ("pack", "", "the context pack: each named symbol's definition, doc line, callers, callees and tests"),
    ("docs-for", "", "the docs that mention a symbol, a file or a change, or every doc path no file has"),
    ("status", "", "the graph's state and reason, coverage and size figures, and last build"),
    ("extractors", "", "the registered extractors and their extensions, and the languages no extractor reads"),
    ("refresh", "", "bring the graph in step with the checkout, re-reading only changed files"),
    ("rebuild", "", "drop the graph and build it again from nothing"),
    ("health", "", "check the dev-tree graph with five probes, repair it within the build time box, record it"),
)

_EPILOG = """\
exit codes:
  0  answered (status or extractors reported; refresh or rebuild built the graph;
     health: healthy, repaired, not applicable or build in progress)
  2  usage error: a bad flag, argument or project, or no kanban root in the environment
     (search: a blank TEXT, an unknown --kind or a --limit outside 1 to 200)
  3  the graph is unavailable for this project, or building it failed (the reason is printed);
     health: degraded; docs-for: also the docs are off or not indexed
  4  the symbol or file is not indexed (impact: every changed file is not indexed;
     pack: every symbol and file named is not indexed; search: no definition matches TEXT)

docs-for takes exactly one form: SYMBOL, --file PATH, --for-changes [--changed PATH...]
[--base REF] or --unresolved; none, or more than one, exits 2.

A question on a root with no graph builds it first; status and extractors
never build; health --no-repair never builds. The kanban root comes from KANBAN_ROOT, else
PGAI_AGENT_KANBAN_ROOT_PATH.
"""


def _build_parser() -> argparse.ArgumentParser:
    """The command line: four shared flags, accepted before or after one of fifteen subcommands."""
    parser = _Parser(
        prog=_PROG,
        description="Ask a checkout's code graph where a symbol is defined, what calls it and what it calls.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_shared_flags(parser, top_level=True, depth_type=_any_depth, depth_help=_TOP_DEPTH_HELP)
    subcommands = parser.add_subparsers(dest="subcommand", metavar="SUBCOMMAND", required=True)
    for name, argument, summary in _SUBCOMMANDS:
        sub = subcommands.add_parser(name, help=summary, description=summary)
        if argument:
            sub.add_argument("subject", metavar=argument, help=_SUBJECT_HELP[argument])
        if name == impact.QUESTION:
            _add_shared_flags(sub, top_level=False, depth_type=_impact_depth, depth_help=_IMPACT_DEPTH_HELP)
            _add_impact_flags(sub)
        else:
            _add_shared_flags(sub, top_level=False)
        if name == pack.QUESTION:
            _add_pack_flags(sub)
        if name == docs_for.QUESTION:
            _add_docs_for_flags(sub)
        if name == search.QUESTION:
            _add_search_flags(sub)
        if name in _BUDGET_DEFAULTS:
            sub.add_argument(
                "--budget-lines",
                metavar="N",
                type=_budget_lines,
                default=None,
                help="the most lines to print, the coverage line included (default: the project's "
                f"[codegraph] {name}_budget_lines when positive, else {_BUDGET_DEFAULTS[name]})",
            )
        if name == "health":
            sub.add_argument(
                "--no-repair",
                action="store_true",
                help="probe and record only: build nothing, even when a probe fails",
            )
        if name in {"refresh", "rebuild"}:
            handler = _cmd_build(builder.refresh if name == "refresh" else builder.rebuild)
        elif name == impact.QUESTION:
            handler = _cmd_impact
        elif name == repomap.QUESTION:
            handler = _cmd_map
        elif name == pack.QUESTION:
            handler = _cmd_pack
        elif name == docs_for.QUESTION:
            handler = _cmd_docs_for
        elif name == search.QUESTION:
            handler = _cmd_search
        elif name == "status":
            handler = _cmd_status
        elif name == "extractors":
            handler = _cmd_extractors
        elif name == "health":
            # A check rather than a question: not one of the counted subcommands.
            sub.set_defaults(func=_refused(_cmd_health))
            continue
        else:
            handler = _cmd_question
        sub.set_defaults(func=_counted(name, _refused(handler)))
    return parser


main = subcommand_main(_build_parser)

if __name__ == "__main__":
    sys.exit(main())
