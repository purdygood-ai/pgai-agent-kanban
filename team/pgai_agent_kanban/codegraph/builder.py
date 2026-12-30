"""
builder.py — build a checkout root's code graph into the per-project cache, refresh it, rebuild it, remove it.

The graph of one checkout root lives in one SQLite store (:mod:`.store`)::

    <kanban root>/projects/<project>/codegraph/roots/<root-hash>/graph.sqlite
    <kanban root>/projects/<project>/codegraph/roots/<root-hash>/verdict.json
    <kanban root>/projects/<project>/codegraph/roots/index.tsv

``<root-hash>`` is the first 16 hex digits of the sha256 of the root's absolute
path, so each root a project is built from (its dev tree, a task's worktree)
has its own graph. ``index.tsv`` holds one tab-separated line per root under a
``root_hash  root  commit  built_at`` header: the hash, the root's path, the
commit the graph was built from (empty outside git) and when the graph was last
built or refreshed. A tab, newline or backslash inside a field is written as
``\\t``, ``\\n`` or ``\\\\``. ``verdict.json`` is what an ``unavailable`` build leaves in
place of a graph (see "Census and state"). The cache is disposable: deleting it costs one build.

The checkout root
-----------------
Passed explicitly, else the project's own ``[project] dev_tree_path``
(:func:`pgai_agent_kanban.lib.dev_tree.project_dev_tree`); never a
self-located parent or a literal path. The kanban root is passed explicitly,
else ``KANBAN_ROOT``, else ``PGAI_AGENT_KANBAN_ROOT_PATH``.

Nothing is written inside the checkout root. A cache that would sit inside it
(the root contains the kanban root) is refused, and git runs with
``GIT_OPTIONAL_LOCKS=0`` so a listing never refreshes the root's index; a
diff (:mod:`.changes`) reads a copy of the index kept in the root's cache
directory instead of the root's own.

Which files
-----------
In a git work tree, ``git ls-files -co --exclude-standard``: tracked files and
untracked ones not ignored. Elsewhere, or when git cannot list the root, a walk
that skips ``.git``, ``__pycache__``, ``node_modules`` and virtual environments
(a directory holding ``pyvenv.cfg``, or named ``.venv`` or ``venv``). Only
regular files count; symlinks are skipped. Git lists a submodule, and a
repository nested untracked in the root, as one entry and never their files:
the listing records each as an unread directory (:mod:`.reading_gaps`),
``meta`` ``unread_directories`` keeps them, and an answer that a file in one
could change says it is incomplete. They never enter the census. Each file is classified by the
extractor registry (:mod:`.extractors.base`): a file in no known language is
not source and is not recorded; a source file gets a ``files`` row whether an
extractor claims it or not. While a file is extracted its row records its
sha256, ``lines``, ``code_lines`` (non-blank lines that are not comments, by
the language's comment syntax) and ``is_test``
(:func:`~pgai_agent_kanban.codegraph.model.is_test_path`), so the size figures
cost no second pass. A file read with error regions has their line spans
recorded in ``meta`` ``partly_read`` (:mod:`.reading_gaps`). A file no extractor claims is ``unparsed`` with no nodes.
A file its extractor could not read at all (the result's ``uncovered_reason``
is set, as when the generic tree-sitter extractor's grammar will not load or
``python_ast`` cannot parse the file) is ``unparsed`` and uncovered as well:
the census and state are taken again from the files as extracted, its
language's census entry carries the reason (at most
:data:`_UNREAD_REASON_LIMIT` distinct reasons, then how many more), ``meta``
``unread`` records each such file with its own reason, and a refresh tries the
file again. When that rules the graph out, ``verdict.json`` records the files
and the reason (``unread``), as for a failed plugin below.

Project plugins
---------------
Each build also loads the project's own extractors from
``<kanban root>/projects/<project>/codegraph/extractors/``
(:mod:`.extractors.plugins`), registered after the shipped ones into a
registry made for that build alone, so no other project's build or answer
sees them. Shipped extractors keep their claims. A plugin that fails to load,
is refused a claim, or raises while extracting never fails the build: its
files are ``unparsed`` and uncovered (a refresh tries them again), the census
and state are taken again from the files as extracted, and each failed
plugin module is one entry in ``meta`` (``plugin_failures``) and in the
result. When those uncovered files rule the graph out, the outcome is the one
the same root gives with no plugin claiming them: nothing is built, and
``verdict.json`` records the failure and the files it left uncovered, so
:func:`assess` with ``last_build`` (what ``status`` reads for a root with no
graph) gives the same state and coverage. A shipped extractor's exception
still propagates.

Cold build, refresh, rebuild
----------------------------
:func:`cold_build` extracts every source file into a new store beside the
graph and renames it over ``graph.sqlite``, so a reader never sees half a
graph. :func:`refresh` re-extracts only the files whose sha256 changed, or
whose extractor did (as when ``tree_sitter`` becomes importable), or whose
extractor's code did: each build records a fingerprint of every extractor's
code in ``meta`` (``extractor_fingerprints``), taken from the files of the
shipped extractor package, the file defining the extractor's ``extract``, every
module of this package it imports (as ``model.py``), the installed version of
each library it imports (a grammar package) and, for a project plugin, its
module file and the modules it imports from its own folder, so an upgraded
shipped extractor or shared module, a new grammar version or an edited plugin
or plugin helper is read again with no schema change. It adds new files and
deletes every row a removed file owns; with no readable graph it makes a cold
build. A refresh works on a copy of the graph beside it and
renames the copy over ``graph.sqlite`` the same way, so a build stopped at
any point leaves the previous graph whole; the only litter it can leave is
its own ``graph.sqlite.building-<pid>`` scratch file. :func:`rebuild` makes a
cold build and renames it over the root's graph, dropping the graph's SQLite
journal files, so a rebuild stopped part-way leaves the previous graph whole
too. Every build first removes the scratch files in its cache directory whose
writer is not a running code-graph build (:func:`clear_stale_builds`): the
process named by the file's pid has exited, or its command line names
neither the ``codegraph`` package nor the ``code-graph`` verb. Each returns a :class:`BuildResult` and records in ``meta``: the root,
the commit, the listing method, when the graph was cold-built
(``built_at``) and how many seconds that cold build took
(``cold_build_seconds``; a refresh keeps both from the graph it refreshed),
when it was last built or refreshed (``updated_at``), which
extractor modules were skipped for a missing library, which project plugin
modules failed, which files no extractor could read (``unread``), the census
and state (below), and the docs state (``docs``; see
"Doc pass"). A language a skipped module would have claimed carries why it
is uncovered in its census entry (``language pack not installed``).

Cross-file resolution
---------------------
An extractor reads one file; the builder joins what one file references to
what another defines, after every file is extracted, on each build and
refresh alike:

- **bash calls**: a call to a function the file does not define resolves to
  the function of that name in another file: the one defined in a file this
  file sources (directly or through what those files source) when exactly one
  such file defines it, else the only definition in the root. Two candidates
  either way leave the call unresolved. A name defined nowhere stays an
  ``external`` node; a resolved name's ``external`` node is dropped.
- **bash sources and invokes**: a path whose trailing file name is literal (no
  expansion or glob) resolves to the bash script of that name when no other
  file in the root shares the name. A path never resolves to the file that
  holds it: it stays as written, also when a script runs itself by its own
  path. ``python3 -m <module>`` resolves to the Python module of that name, as
  an imported name does below.
- **Python imported names** (``imports``, ``calls`` and ``tests`` edges the
  extractor left unresolved): the definition or module whose qualified name
  is the imported name; else that name inside the file's own directory (a
  script importing its sibling); else that name under a package root (the
  directory above a top-level package, such as ``src``), when exactly one root
  matches. A name inside a module that the module binds at its top level is
  followed to what it binds (a re-export): ``from a import b``, ``from a
  import b as c`` and ``import a.b as c`` bind ``b``, ``c`` and ``c``, and
  ``from a import *`` binds the names of ``a``'s literal ``__all__``, else every
  top-level name ``a`` defines or imports that does not start with ``_``
  (:func:`~.extractors.python_ast.module_bindings`). When none of that
  resolves the name and its first part is no standard library module, it is
  looked up the same way under each plain source folder (a directory with no
  ``__init__.py`` inside no package that holds Python, such as a flat
  ``src``), and resolves when exactly one gives a match. Python ``external``
  nodes are never cross-resolved.

A refresh leaves the graph a cold build of the same files would. It
re-resolves every bash file, undoing every ``sources`` and ``invokes`` link
an earlier build made, and the Python files whose references name a
definition the changed files added or removed, or a name whose re-export
they changed (all of them when the package roots or plain source folders
change, or the graph records no bindings), without re-extracting them:
where resolution rewrote a target, ``meta`` keeps the target as written
(``written_targets``), so a reference whose definition goes away reads as
written again. ``meta`` keeps, too, what each module that aliases,
star-imports or sets ``__all__`` binds (``python_bindings``), since its import
edges cannot say it; the other modules' bindings are read from their edges.

:func:`module_references` applies these rules to a file the checkout no
longer holds: the unresolved references that would resolve to it were it
still there; and to a changed Python file the graph still holds, read as
holding any name: the references to its constants and to a definition the
change renamed or removed.

Ranks
-----
Once references are resolved, every cold build, refresh and rebuild ranks the
whole graph (:mod:`.rank`) and stores each node's rank in the store
(:meth:`~.store.GraphStore.set_ranks`), so a question reads ranks and never
computes them. A refresh ranks the same graph a cold build would, so the two
store the same ranks.

Doc pass
--------
After ranking, every cold build, refresh and rebuild runs the doc pass
(:func:`~.doclinks.link_docs`) over the listing, the indexed files and the
nodes, with the project's ``[codegraph]`` doc-link settings
(:func:`~.census.resolve_doc_links`), and writes the three doc tables whole
(:meth:`~.store.GraphStore.replace_docs`). A refresh recomputes the pass in
full rather than reusing an unchanged doc's rows, because a source change can
add or remove a mention in a doc that did not change; it therefore gives the
doc tables a cold build of the same tree gives. Doc files are not source:
they never enter the ``files`` rows, the census, the state or the sizes.

``meta`` ``docs`` records the outcome (:class:`DocsState`, read back by
:func:`read_docs_state`): ``indexed`` with the figures (doc files read, doc
files skipped as too large, mentions, unresolved mentions); ``off`` when
``doc_links = false``, with the doc tables empty; or ``not indexed`` with a
one-line reason. An invalid ``doc_links``, ``doc_paths`` or ``doc_exclude``
value is replaced by its default and warned about once per build, on stderr
and in the result's ``diagnostics``.

The pass is isolated: it runs after the graph is settled, reads it and writes
only the doc tables. Any failure in it (a doc file that cannot be read, any
exception) leaves the doc tables empty and the docs state ``not indexed
(<reason>)``, and the build completes with the same ``files``, ``nodes`` and
``edges`` rows, census, state and ranks it has with doc links on or off.

Census and state
----------------
Before anything is extracted, every build takes the census of the source
files it read (:func:`~pgai_agent_kanban.codegraph.census.take_census`) and
decides the graph state from it and the project's ``[codegraph]`` settings
(:func:`~pgai_agent_kanban.codegraph.census.project_state`). An
``unavailable`` state builds nothing: no ``graph.sqlite`` is written, and an
earlier graph of the root is deleted with its ``index.tsv`` line, so a graph
that must not be offered is never read. In its place the build records its
verdict in the root's ``verdict.json`` (:func:`read_verdict`): the root, the
commit, when it was recorded, the state (``state``, ``reason``, ``rule``),
the census it took (its ``tests.functions`` is zero: no ``test`` node was
counted), the plugin modules that failed (``plugin_failures``), for
each whose extraction failed, its file's sha256 and the files it left
uncovered (``plugin_uncovered``), and the files an extractor could not read
with why (``unread``), so a
reader can tell an ``unavailable`` root from one never built without
listing the root again. Otherwise the build goes ahead, deletes any
``verdict.json`` of the root once the new graph is in place, and records in
``meta`` the census (``census``, JSON, with the ``test`` node count) and the
state (``state``, JSON: ``state``, ``reason``, ``rule``). :func:`assess` takes
the census and decides the state without writing; with ``last_build`` it
also counts the files ``plugin_uncovered`` records as uncovered while the same
plugin file still claims them, and the files ``unread`` records as uncovered,
with the recorded reason, while the same extractor still claims them.

Removing root caches
--------------------
:func:`remove_root` takes one root's cache out of the project's cache, or of
every project's: its ``roots/<root-hash>/`` directory and its ``index.tsv``
line. The root need not exist; a worktree's teardown calls it once the
worktree is gone. :func:`sweep_missing_roots` removes each cache whose root,
as ``index.tsv`` or the cache's own ``verdict.json`` records it, is an
absolute path that no longer exists; a root that exists keeps its cache. Only a directory named like a root hash is
ever deleted, and other roots' directories and lines are left as they are. Nothing outside ``codegraph/roots/`` is
touched: the project's plugin directory, ``codegraph/extractors/``, is the operator's and is never removed.

Command line
------------
::

    python3 -m pgai_agent_kanban.codegraph.builder locate --project NAME [--root PATH] [--kanban-root PATH]
    python3 -m pgai_agent_kanban.codegraph.builder remove-root --root PATH [--project NAME] [--kanban-root PATH]
    python3 -m pgai_agent_kanban.codegraph.builder sweep --project NAME [--kanban-root PATH] [--dry-run]

``locate`` prints the cache directory of one checkout root (:attr:`CacheLocation.graph_dir`,
which need not exist yet) and writes nothing; ``--root`` defaults to the project's
``[project] dev_tree_path``. For the other two, stdout carries one line per cache
removed (under ``--dry-run``, per cache that would be): ``<cache dir> (project <name>,
root <path>)``, and stderr one line per cache that could not be removed (exit 1). A
refusal prints the error contract on stderr and exits 2: a malformed project, no
kanban root, or for ``locate`` every refusal :func:`locate` makes. Exit 0 otherwise,
nothing to remove included.

Public API
----------
``CacheLocation``                         where one root's graph lives; ``locate(project, root)``.
``project_dir(project, *, kanban_root=None) -> pathlib.Path``  a project's directory, its name checked.
``BuildResult``                           what one build or refresh did.
``BuildRefused``                          a refusal, carrying ``error``, ``message`` and ``remedy``.
``Assessment``, ``assess(project, root=None, *, kanban_root=None, registry=None, last_build=False) -> Assessment``
                                          the census and state of a root, writing nothing.
``cold_build(project, root=None, *, kanban_root=None, registry=None) -> BuildResult``
``refresh(project, root=None, *, kanban_root=None, registry=None) -> BuildResult``
``rebuild(project, root=None, *, kanban_root=None, registry=None) -> BuildResult``
``BUILDING_PREFIX``, ``build_writer_running(pid) -> bool``  a build's scratch file name, and whether its writer runs.
``live_build(graph_dir) -> pathlib.Path | None``  a scratch file a running build is writing.
``clear_stale_builds(graph_dir) -> tuple[str, ...]``  remove the scratch files no running build writes.
``Listing``, ``list_files(root) -> Listing``  the files a build reads.
``root_hash(root) -> str``                the cache directory name of a root.
``read_index(index_path) -> list[IndexEntry]``  the roots a project's cache holds.
``module_references(store, deleted, changed=()) -> tuple[list[Edge], list[Edge]]``
                                          the unresolved references that would reach a deleted file, and the
                                          unresolved Python references reaching a name in a changed file.
``DocsState``, ``read_docs_state(store) -> DocsState | None``
                                          what the last build's doc pass recorded.
``DOCS_INDEXED``, ``DOCS_OFF``, ``DOCS_NOT_INDEXED``  the three docs states.
``read_unread(store) -> tuple[UnreadFiles, ...]``  the files the last build of a graph could not read, and why.
``RecordedVerdict``, ``read_verdict(location) -> RecordedVerdict | None``
                                          what the last ``unavailable`` build of a root recorded.
``PluginUncoveredFiles``                  the files one failed plugin module left uncovered in that build.
``UnreadFiles``                           the files one extractor could not read in that build, and why.
``code_line_count(data, language) -> int``  non-blank, non-comment lines.
``META_*``                                the ``meta`` keys the builder writes.
``VERB``, ``verb_command(kanban_root) -> str``  the installed ``scripts/code-graph.sh``, as a remedy names it.
``CacheRemoval``                          one root cache removed, or that could not be.
``remove_root(root, *, project=None, kanban_root=None) -> tuple[CacheRemoval, ...]``
``sweep_missing_roots(project, *, kanban_root=None, dry_run=False) -> tuple[CacheRemoval, ...]``
``main(argv=None) -> int``                the command line.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import dataclasses
import hashlib
import importlib.metadata
import json
import os
import pathlib
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from typing import NoReturn

if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.codegraph.extractors.base import (  # noqa: E402
    REGISTRY,
    Extractor,
    ExtractorRegistry,
    ExtractResult,
    line_count,
    load_extractors,
    skipped_language_reasons,
)
from pgai_agent_kanban.codegraph.extractors.plugins import (  # noqa: E402
    PluginFailure,
    PluginSet,
    failures_from_json,
    load_plugins,
    no_plugins,
    plugin_dir,
)
from pgai_agent_kanban.codegraph.census import (  # noqa: E402
    project_state,
    registry_bash_mode,
    resolve_doc_links,
    take_census,
)
from pgai_agent_kanban.codegraph.doclinks import DocLinkError, link_docs  # noqa: E402
from pgai_agent_kanban.codegraph.extractors.python_ast import (  # noqa: E402
    ModuleBindings,
    module_bindings,
    module_name,
)
from pgai_agent_kanban.codegraph.model import (  # noqa: E402
    CLEAN,
    UNPARSED,
    Census,
    Confidence,
    Edge,
    EdgeKind,
    FileRecord,
    GraphState,
    Node,
    NodeKind,
    StateVerdict,
    is_test_path,
)
from pgai_agent_kanban.codegraph.rank import rank  # noqa: E402
from pgai_agent_kanban.codegraph.reading_gaps import (  # noqa: E402
    META_PARTLY_READ,
    META_UNREAD_DIRECTORIES,
    UnreadDirectory,
    partly_read_after,
    read_partly_read,
    unread_directory,
)
from pgai_agent_kanban.codegraph.store import GraphStore, StoreSchemaError  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write, serialized_update  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.dev_tree import project_dev_tree  # noqa: E402
from pgai_agent_kanban.lib.error_contract import (  # noqa: E402
    emit_error_contract,
    format_error_contract,
    module_file_command,
)
from pgai_agent_kanban.lib.project_cfg import project_cfg_file  # noqa: E402
from pgai_agent_kanban.lib.text import one_line  # noqa: E402
from pgai_agent_kanban.lib.timeutil import utc_now_iso  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402

__all__ = [
    "BUILDING_PREFIX",
    "DOCS_INDEXED",
    "DOCS_NOT_INDEXED",
    "DOCS_OFF",
    "GRAPH_FILE",
    "INDEX_FILE",
    "META_BUILT_AT",
    "META_CENSUS",
    "META_COLD_BUILD_SECONDS",
    "META_COMMIT",
    "META_DOCS",
    "META_EXTRACTORS_SKIPPED",
    "META_LISTING",
    "META_PLUGIN_FAILURES",
    "META_PYTHON_ROOTS",
    "META_ROOT",
    "META_STATE",
    "META_UNREAD",
    "META_UPDATED_AT",
    "META_WRITTEN_TARGETS",
    "VERB",
    "VERDICT_FILE",
    "Assessment",
    "BuildRefused",
    "BuildResult",
    "CacheLocation",
    "CacheRemoval",
    "DocsState",
    "IndexEntry",
    "Listing",
    "PluginUncoveredFiles",
    "RecordedVerdict",
    "UnreadFiles",
    "assess",
    "build_writer_running",
    "clear_stale_builds",
    "code_line_count",
    "cold_build",
    "list_files",
    "live_build",
    "locate",
    "main",
    "project_dir",
    "read_docs_state",
    "read_index",
    "read_unread",
    "read_verdict",
    "rebuild",
    "refresh",
    "remove_root",
    "root_hash",
    "sweep_missing_roots",
    "verb_command",
]

#: The graph file inside a root's cache directory.
GRAPH_FILE = "graph.sqlite"
#: A build's scratch file beside the graph is this name followed by the pid of the process writing it.
BUILDING_PREFIX = f"{GRAPH_FILE}.building-"
_BUILDING_RE = re.compile(rf"{re.escape(BUILDING_PREFIX)}(\d+)")
# What the command line of a process running a build names: the package (``pgai_agent_kanban.codegraph`` run
# with -m, or a path through its ``codegraph/`` folder) or the ``code-graph.sh`` verb.
_BUILD_COMMAND_MARKERS = (b"codegraph", b"code-graph")
# The SQLite files that belong to the graph file alone; a rebuild drops them as it renames its graph in.
_GRAPH_COMPANIONS = ("-journal", "-wal", "-shm")
#: The per-project index of built roots, beside the roots' directories.
INDEX_FILE = "index.tsv"
#: What an ``unavailable`` build records inside a root's cache directory in place of a graph.
VERDICT_FILE = "verdict.json"
_CACHE_PARTS = ("codegraph", "roots")
#: The operator verb that builds and asks the graph; installed as ``<kanban root>/scripts/code-graph.sh``.
VERB = "code-graph.sh"
# The example checkout a remedy names when the project names no usable checkout of its own.
_EXAMPLE_CHECKOUT = "/srv/checkout"
_INDEX_HEADER = ("root_hash", "root", "commit", "built_at")

#: ``meta`` keys the builder writes.
META_ROOT = "root"
META_COMMIT = "commit"
META_LISTING = "listing"
META_BUILT_AT = "built_at"
#: The wall time of the last cold build (a rebuild, or a refresh that found no readable graph), in seconds as a
#: decimal string, from the start of the build to its last ``meta`` write; a refresh keeps the value it found.
META_COLD_BUILD_SECONDS = "cold_build_seconds"
META_UPDATED_AT = "updated_at"
META_EXTRACTORS_SKIPPED = "extractors_skipped"
#: The project's plugin modules that failed in the last build or refresh, as a JSON list of
#: :meth:`~.extractors.plugins.PluginFailure.to_dict` entries (empty when none failed).
META_PLUGIN_FAILURES = "plugin_failures"
#: The census at the built commit, as JSON (:meth:`~pgai_agent_kanban.codegraph.model.Census.to_dict`).
META_CENSUS = "census"
#: The graph state, its reason and its rule, as JSON (:meth:`~pgai_agent_kanban.codegraph.model.StateVerdict.to_dict`).
META_STATE = "state"
#: The builder's own bookkeeping: how each reference whose target resolution rewrote was written (JSON).
META_WRITTEN_TARGETS = "written_targets"
#: The builder's own bookkeeping: the Python package roots the last resolution used (JSON list).
META_PYTHON_ROOTS = "python_roots"
#: What each Python module that aliases, star-imports or sets ``__all__`` binds at its top level (JSON).
META_PYTHON_BINDINGS = "python_bindings"
#: What the last build's doc pass recorded, as JSON (:meth:`DocsState.to_dict`).
META_DOCS = "docs"
#: The builder's own bookkeeping: a fingerprint of each extractor's code the files were last read with, by
#: extractor name (JSON; see :func:`_extractor_fingerprints`).
META_EXTRACTOR_FINGERPRINTS = "extractor_fingerprints"
#: The files the last build or refresh could not read at all, as a JSON list of :meth:`UnreadFiles.to_dict`
#: entries (empty when it read every file its extractors claim).
META_UNREAD = "unread"
#: The most distinct unread reasons one language's coverage entry lists before saying how many more there are.
_UNREAD_REASON_LIMIT = 3

#: The three docs states (:class:`DocsState`): the doc tables hold the doc pass's result; ``doc_links = false``
#: left them empty; the doc pass failed, so they are empty and the reason says why.
DOCS_INDEXED = "indexed"
DOCS_OFF = "off"
DOCS_NOT_INDEXED = "not indexed"

_ROOT_HASH_CHARS = 16
_PROJECT_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
_GIT_TIMEOUT_SECONDS = 120
# Variables that would point git at a repository other than the root's own.
_GIT_LOCATION_VARS = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_NAMESPACE"}
    | {"GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX"}
)
_WALK_SKIP_NAMES = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv"})
_VENV_MARKER = "pyvenv.cfg"
# Enough of a file to read its ``#!`` line; the rest is read only for a source file.
_HEAD_BYTES = 512

# Comment syntax per language: the line-comment prefix and the block-comment delimiters.
_HASH_LANGUAGES = ("python", "bash", "zsh", "ksh", "ruby", "perl", "r", "elixir", "powershell")
_SLASH_LANGUAGES = ("javascript", "typescript", "go", "rust", "c", "cpp", "java", "kotlin", "scala", "csharp")
_SLASH_LANGUAGES += ("swift", "dart", "php")
_LINE_COMMENTS: Mapping[str, bytes] = {
    **dict.fromkeys(_HASH_LANGUAGES, b"#"),
    **dict.fromkeys(_SLASH_LANGUAGES, b"//"),
    "lua": b"--",
    "haskell": b"--",
    "clojure": b";",
    "erlang": b"%",
}
_BLOCK_COMMENTS: Mapping[str, tuple[bytes, bytes]] = dict.fromkeys(_SLASH_LANGUAGES, (b"/*", b"*/"))

# A trailing file name with nothing the shell would expand or glob.
_LITERAL_FILE_NAME_RE = re.compile(r"[A-Za-z0-9_.+@%,=-]+")
_DOTTED_NAME_RE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_BASH_QUALIFIER = "::"
_PYTHON_REFERENCE_KINDS = frozenset({EdgeKind.CALLS, EdgeKind.IMPORTS, EdgeKind.TESTS})
#: How many modules' imports one Python name is followed through before it is left unresolved.
_REEXPORT_DEPTH = 4
_PYTHON_SUFFIXES = (".py", ".pyi")
# A name whose first part is one of these is never looked up under a plain source folder.
_STDLIB_MODULES = frozenset(sys.stdlib_module_names)
# A file that may alias, star-import or set __all__ at its top level; one that cannot binds what its edges say.
_BINDING_HINT_RE = re.compile(rb"__all__|\bimport\b[^\n]*(?:\*|\bas\b|\(|\\\r?$)", re.MULTILINE)
_BASH_PATH_KINDS = frozenset({EdgeKind.SOURCES, EdgeKind.INVOKES})
_NO_BINDINGS = ModuleBindings({})


# -- refusals ----------------------------------------------------------------


class BuildRefused(RuntimeError):
    """The builder refused before writing anything.

    ``str()`` is the three-line error contract; :meth:`to_dict` gives the same
    three fields as JSON-ready data for a command line or REST surface.
    """

    def __init__(self, error: str, message: str, remedy: str) -> None:
        super().__init__(format_error_contract(error, message, remedy))
        self.error, self.message, self.remedy = error, message, remedy

    def to_dict(self) -> dict[str, str]:
        """``{"error": ..., "message": ..., "remedy": ...}``."""
        return {"error": self.error, "message": self.message, "remedy": self.remedy}


def _refuse(error: str, message: str, remedy: str) -> NoReturn:
    """Raise :class:`BuildRefused`; the one site every builder refusal goes through."""
    # BLOCK-WORTHY: each refusal stops before the first write. Building from a root
    # nobody configured, under a project that does not exist, or into a cache inside
    # the checkout would write a graph where it does not belong.
    # CENSUS-ANCHOR: codegraph-builder-01
    raise BuildRefused(error, message, remedy)


# -- where the cache lives ---------------------------------------------------


def root_hash(root: str | os.PathLike[str]) -> str:
    """The cache directory name of checkout *root*: 16 hex digits of the sha256 of its absolute path."""
    absolute = os.path.abspath(os.fspath(root))
    return hashlib.sha256(absolute.encode("utf-8", errors="surrogateescape")).hexdigest()[:_ROOT_HASH_CHARS]


@dataclasses.dataclass(frozen=True)
class CacheLocation:
    """Where the graph of one checkout root of one project lives. :func:`locate` builds one."""

    project: str
    root: pathlib.Path
    kanban_root: pathlib.Path

    @property
    def project_root(self) -> pathlib.Path:
        """``<kanban root>/projects/<project>``, where the project's ``project.cfg`` lives."""
        return self.kanban_root / "projects" / self.project

    @property
    def roots_dir(self) -> pathlib.Path:
        """``<kanban root>/projects/<project>/codegraph/roots``."""
        return self.project_root.joinpath(*_CACHE_PARTS)

    @property
    def root_hash(self) -> str:
        """The root's directory name under :attr:`roots_dir`."""
        return root_hash(self.root)

    @property
    def graph_dir(self) -> pathlib.Path:
        """The root's own cache directory."""
        return self.roots_dir / self.root_hash

    @property
    def graph_path(self) -> pathlib.Path:
        """The root's ``graph.sqlite``."""
        return self.graph_dir / GRAPH_FILE

    @property
    def index_path(self) -> pathlib.Path:
        """The project's ``roots/index.tsv``."""
        return self.roots_dir / INDEX_FILE

    @property
    def verdict_path(self) -> pathlib.Path:
        """The root's ``verdict.json``: what its last ``unavailable`` build recorded."""
        return self.graph_dir / VERDICT_FILE


def _kanban_root(kanban_root: str | os.PathLike[str] | None) -> pathlib.Path:
    if kanban_root is not None and os.fspath(kanban_root).strip():
        return pathlib.Path(kanban_root).expanduser().resolve()
    return OpsContext.from_env().kanban_root


def verb_command(kanban_root: str | os.PathLike[str] | None) -> str:
    """The installed :data:`VERB` under *kanban_root*, shell-quoted, so a remedy runs from any directory.

    With no kanban root in hand, the same path through ``$PGAI_AGENT_KANBAN_ROOT_PATH``.
    """
    if kanban_root is None or not os.fspath(kanban_root).strip():
        return f'"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/{VERB}"'
    return shlex.quote(str(pathlib.Path(kanban_root) / "scripts" / VERB))


def _usable_checkout(value: str, cache: pathlib.Path) -> pathlib.Path | None:
    """*value* as a checkout root a remedy may name: an absolute directory not holding *cache*; else None."""
    if not value:
        return None
    path = pathlib.Path(value).expanduser()
    if not path.is_absolute() or not path.is_dir():
        return None
    path = path.resolve()
    return None if path == cache or path in cache.parents else path


def _sed_text(value: str, *, delimiter: str = "") -> str:
    """*value* escaped for sed text: backslashes always; ``&`` and *delimiter* too in a replacement."""
    value = value.replace("\\", "\\\\")
    for special in ("&", delimiter) if delimiter else ():
        value = value.replace(special, "\\" + special)
    return value


def _dev_tree_edit(cfg: pathlib.Path, value: str) -> str:
    """A shell command that sets ``[project] dev_tree_path = value`` in *cfg*, whatever *cfg* holds now.

    A ``sed`` substitution when the key's line exists in ``[project]``, a ``sed`` append after the header
    when only the section does, and a ``printf`` append of the section when neither does or *cfg* is absent.
    """
    header = r"^\[[[:space:]]*project[[:space:]]*\]"
    target = shlex.quote(str(cfg))
    text = cfg.read_text(encoding="utf-8", errors="replace") if cfg.is_file() else ""
    if ini.read_line_value(cfg, "project", "dev_tree_path") is not None:
        line = f"dev_tree_path = {_sed_text(value, delimiter='|')}"
        edit = f"/{header}/,/^\\[/ s|^[[:space:]]*dev_tree_path[[:space:]]*=.*|{line}|"
        return f"sed -i {shlex.quote(edit)} {target}"
    if re.search(r"^\[[ \t]*project[ \t]*\]", text, re.MULTILINE):
        edit = f"/{header}/a dev_tree_path = {_sed_text(value)}"
        return f"sed -i {shlex.quote(edit)} {target}"
    layout = ("\\n" if text else "") + "[project]\\ndev_tree_path = %s\\n"
    return f"printf {shlex.quote(layout)} {shlex.quote(value)} >> {target}"


def _configured_root(project_root: pathlib.Path) -> pathlib.Path:
    """The project's ``[project] dev_tree_path``, absolute; refused when unset or relative.

    The ``root_unconfigured`` remedy writes the example checkout path :data:`_EXAMPLE_CHECKOUT` into the
    project's config, for the operator to replace with the project's own checkout. Any other tree the
    kanban knows of is another repository, so the remedy never names one.
    """
    cfg = project_cfg_file(project_root) or project_root / "project.cfg"
    value = project_dev_tree(project_root)
    if not value:
        _refuse(
            "codegraph_build.root_unconfigured",
            f"no checkout root was given and {cfg} names no [project] dev_tree_path",
            _dev_tree_edit(cfg, _EXAMPLE_CHECKOUT),
        )
    path = pathlib.Path(value).expanduser()
    if not path.is_absolute():
        _refuse(
            "codegraph_build.root_relative",
            f"[project] dev_tree_path {value!r} in {cfg} is relative; the checkout root must be absolute",
            f"set dev_tree_path in {cfg} to the absolute path of the checkout, for example {path.resolve()}",
        )
    return path


def _cache_inside_root_remedy(
    project: str, project_root: pathlib.Path, kanban: pathlib.Path, cache: pathlib.Path
) -> str:
    """A refresh from a checkout root that does not hold the cache.

    The root is the project's own ``[project] dev_tree_path`` when that names a usable directory, else the
    example checkout path :data:`_EXAMPLE_CHECKOUT`; never a tree configured for the kanban as a whole.
    """
    candidate = _usable_checkout(project_dev_tree(project_root), cache)
    checkout = str(candidate) if candidate else _EXAMPLE_CHECKOUT
    return f"{verb_command(kanban)} --project {shlex.quote(project)} --root {shlex.quote(checkout)} refresh"


def project_dir(project: str, *, kanban_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    """``<kanban root>/projects/<project>``, refused as :func:`locate` refuses it; reads no config, writes nothing.

    Raises:
        BuildRefused: the project name is malformed (``codegraph_build.project_invalid``) or names no
            project directory (``codegraph_build.project_missing``).
        RuntimeError: no kanban root was given and none is set in the environment.
    """
    projects_dir = _kanban_root(kanban_root) / "projects"
    if not _PROJECT_NAME_RE.fullmatch(project or ""):
        _refuse(
            "codegraph_build.project_invalid",
            f"{project!r} is not a project name: lower-case letters, digits and '-', starting with a letter or digit",
            f"ls {shlex.quote(str(projects_dir))}",
        )
    project_root = projects_dir / project
    if not project_root.is_dir():
        _refuse(
            "codegraph_build.project_missing",
            f"project {project!r} has no directory under {projects_dir}",
            f"ls {shlex.quote(str(projects_dir))}",
        )
    return project_root


def locate(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
) -> CacheLocation:
    """Where *project*'s graph of checkout *root* lives; writes nothing.

    *root* defaults to the project's ``[project] dev_tree_path``.

    Raises:
        BuildRefused: the project name is malformed or names no project
            directory; no root was given and none is configured, or the
            configured one is relative; the root is not a directory; or the
            cache would sit inside the root.
        RuntimeError: no kanban root was given and none is set in the environment.
    """
    kanban = _kanban_root(kanban_root)
    project_root = project_dir(project, kanban_root=kanban)
    checkout = pathlib.Path(root).expanduser() if root is not None and os.fspath(root) else None
    if checkout is None:
        checkout = _configured_root(project_root)
    checkout = checkout.resolve()
    if not checkout.is_dir():
        _refuse(
            "codegraph_build.root_missing",
            f"checkout root {checkout} is not a directory",
            f"ls -ld {shlex.quote(str(checkout))}",
        )
    location = CacheLocation(project, checkout, kanban)
    roots_dir = location.roots_dir.resolve()
    if roots_dir == checkout or checkout in roots_dir.parents:
        _refuse(
            "codegraph_build.cache_inside_root",
            f"the code-graph cache {roots_dir} would sit inside checkout root {checkout}, "
            "and the builder never writes inside a checkout",
            _cache_inside_root_remedy(project, project_root, kanban, roots_dir),
        )
    return location


# -- listing -----------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Listing:
    """The files a build reads, relative to the root with ``/`` separators, sorted.

    ``method`` is ``git`` or ``walk``; ``commit`` is the root's ``HEAD`` commit,
    empty outside git or before the first commit. ``notes`` say what was skipped.
    ``directories`` are the submodules and nested repositories git listed as one
    entry each, sorted by path; their files are not in ``paths``.
    """

    paths: tuple[str, ...]
    method: str
    commit: str
    notes: tuple[str, ...] = ()
    directories: tuple[UnreadDirectory, ...] = ()


def _git(root: pathlib.Path, *args: str, index_file: pathlib.Path | None = None) -> bytes | None:
    """``git -C root args`` stdout, or ``None`` when git is missing or fails.

    *index_file*, when given, is the index git reads and may rewrite in place of the root's own
    (``GIT_INDEX_FILE``): a ``git diff`` refreshes the index it reads, so a caller that diffs passes a copy
    kept outside the checkout (:mod:`.changes`).
    """
    env = {key: value for key, value in os.environ.items() if key not in _GIT_LOCATION_VARS}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    if index_file is not None:
        env["GIT_INDEX_FILE"] = str(index_file)
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            env=env,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _walk(root: pathlib.Path) -> Iterator[str]:
    """Every file under *root*, skipping the directories the module docstring names; no symlinked directory."""
    for dirpath, dirnames, filenames in os.walk(root):
        kept = []
        for name in dirnames:
            full = os.path.join(dirpath, name)
            if name in _WALK_SKIP_NAMES or os.path.islink(full) or os.path.isfile(os.path.join(full, _VENV_MARKER)):
                continue
            kept.append(name)
        dirnames[:] = kept
        relative = os.path.relpath(dirpath, root)
        for name in filenames:
            if name in _WALK_SKIP_NAMES:
                continue
            yield name if relative == "." else f"{relative}/{name}".replace(os.sep, "/")


def list_files(root: str | os.PathLike[str]) -> Listing:
    """The files under *root* a build reads, as the module docstring describes; writes nothing."""
    path = pathlib.Path(root)
    notes: list[str] = []
    inside = _git(path, "rev-parse", "--is-inside-work-tree")
    listed = _git(path, "ls-files", "-z", "-co", "--exclude-standard") if inside == b"true\n" else None
    if listed is not None:
        method = "git"
        raw = [os.fsdecode(item) for item in listed.split(b"\0") if item]
        head = _git(path, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        commit = head.decode("ascii", errors="replace").strip() if head else ""
    else:
        if inside == b"true\n":
            notes.append(f"git could not list {path}; the directory was walked instead")
        method, raw, commit = "walk", list(_walk(path)), ""
    paths: list[str] = []
    directories: list[UnreadDirectory] = []
    for item in dict.fromkeys(raw):
        try:
            item.encode("utf-8")
        except UnicodeEncodeError:
            notes.append(f"skipped a file whose name is not UTF-8: {item.encode('utf-8', 'replace').decode()}")
            continue
        directory = unread_directory(path, item) if method == "git" else None
        if directory is not None:
            directories.append(directory)
            continue
        paths.append(item)
    directories.sort(key=lambda entry: entry.path)
    return Listing(tuple(sorted(paths)), method, commit, tuple(notes), tuple(directories))


# -- reading one file --------------------------------------------------------


def code_line_count(data: bytes, language: str) -> int:
    """Non-blank lines of *data* that are not wholly comment, by *language*'s comment syntax.

    A language without a known syntax counts every non-blank line. Block
    comments (``/* ... */``) are followed across lines; a string that looks
    like a comment marker is not told apart from one.
    """
    prefix = _LINE_COMMENTS.get(language)
    block = _BLOCK_COMMENTS.get(language)
    count = 0
    in_block = False
    for raw in data.split(b"\n"):
        line = raw.strip()
        if in_block:
            end = line.find(block[1]) if block else -1
            if end < 0:
                continue
            in_block = False
            line = line[end + len(block[1]) :].strip()
        while block and line.startswith(block[0]):
            end = line.find(block[1], len(block[0]))
            if end < 0:
                in_block = True
                line = b""
                break
            line = line[end + len(block[1]) :].strip()
        if not line or (prefix and line.startswith(prefix)):
            continue
        count += 1
    return count


@dataclasses.dataclass
class _FileGraph:
    """One file's record, nodes and edges, as extracted or as read back from the store."""

    record: FileRecord
    nodes: list[Node]
    edges: list[Edge]
    uncovered_reason: str = ""  # Why the claiming extractor could not read the file at all (see _extract).
    error_lines: tuple[tuple[int, int], ...] = ()  # The line spans of the error regions the extractor reported.

    @property
    def path(self) -> str:
        return self.record.path


@dataclasses.dataclass(frozen=True)
class _Source:
    """A source file read from the root: its language, the extractor that claims it, its bytes and size."""

    path: str
    language: str
    extractor: Extractor | None
    data: bytes
    sha256: str
    lines: int
    code_lines: int

    @property
    def extractor_name(self) -> str | None:
        return self.extractor.name if self.extractor is not None else None

    def record(self, confidence: Confidence = CLEAN) -> FileRecord:
        """The file's record, with *confidence* as the extraction left it."""
        return FileRecord(
            path=self.path,
            language=self.language,
            sha256=self.sha256,
            lines=self.lines,
            code_lines=self.code_lines,
            is_test=is_test_path(self.path),
            extractor=self.extractor_name,
            confidence=confidence,
        )


def _read_source(root: pathlib.Path, path: str, registry: ExtractorRegistry) -> _Source | None:
    """*path* read and classified, or ``None`` for a file that is not a regular source file."""
    full = root / path
    try:
        if not stat.S_ISREG(os.lstat(full).st_mode):
            return None
        with open(full, "rb") as handle:
            head = handle.read(_HEAD_BYTES)
            classification = registry.classify(path, head)
            if not classification.is_source:
                return None
            data = head + handle.read()
    except OSError:
        return None
    language = classification.language or ""
    return _Source(
        path,
        language,
        classification.extractor,
        data,
        hashlib.sha256(data).hexdigest(),
        line_count(data) if data else 0,
        code_line_count(data, language),
    )


def _read_sources(root: pathlib.Path, listing: Listing, registry: ExtractorRegistry) -> dict[str, _Source]:
    """Every source file *listing* names, read and classified once, by path."""
    sources = {}
    for path in listing.paths:
        source = _read_source(root, path, registry)
        if source is not None:
            sources[path] = source
    return sources


def _extract(source: _Source, plugins: PluginSet | None = None) -> tuple[_FileGraph, tuple[str, ...]]:
    """*source*'s file graph, its size figures recorded as it is read, and the extractor's diagnostics.

    A plugin extractor (one of *plugins*) that fails leaves the file uncovered, its failure recorded in
    *plugins*; a shipped extractor's exception propagates. A result with an ``uncovered_reason`` (the
    extractor could not read the file at all, its grammar not loading, say) leaves the file uncovered too,
    ``unparsed`` with the result's nodes, and the graph carries the reason.
    """
    if source.extractor is None:
        result = ExtractResult(confidence=UNPARSED)
    elif plugins is not None and plugins.owns(source.extractor):
        contained = plugins.extract(source.extractor, source.path, source.data)
        if contained is None:
            source = dataclasses.replace(source, extractor=None)
            contained = ExtractResult(confidence=UNPARSED)
        result = contained
    else:
        result = source.extractor.extract(source.path, source.data)
    reason = result.uncovered_reason.strip() if isinstance(result.uncovered_reason, str) else ""
    if reason:
        record = dataclasses.replace(source, extractor=None).record(UNPARSED)
        return _FileGraph(record, list(result.nodes), list(result.edges), reason), result.diagnostics
    graph = _FileGraph(source.record(result.confidence), list(result.nodes), list(result.edges))
    graph.error_lines = result.error_lines
    return graph, result.diagnostics


# -- cross-file resolution ---------------------------------------------------

# How each reference resolution rewrote was written: {file: {"kind<TAB>line<TAB>target": written target}}.
type _WrittenTargets = dict[str, dict[str, str]]
# The names each Python file's module binds at its top level: {file: bindings}.
type _ModuleImports = dict[str, ModuleBindings]
# Edges found by module_references, keyed by file, line, kind, source and target so each is kept once.
type _FoundEdges = dict[tuple[str, int, str, str, str], Edge]


def _dotted(directory: str) -> str:
    """A root-relative directory as a dotted prefix (``a/b`` gives ``a.b``)."""
    return ".".join(part for part in directory.split("/") if part)


def _python_roots(paths: Iterable[str]) -> tuple[str, ...]:
    """Dotted package roots: each directory directly above a top-level package (one holding ``__init__.py``)."""
    packages = {path.rpartition("/")[0] for path in paths if path.rpartition("/")[2] == "__init__.py"}
    roots = set()
    for package in packages:
        parent = package.rpartition("/")[0]
        if package and parent and parent not in packages:
            roots.add(_dotted(parent))
    return tuple(sorted(roots))


def _plain_folders(paths: Iterable[str]) -> dict[str, set[str]]:
    """Each dotted plain source folder, with the names of the modules and folders in it that hold Python.

    A plain source folder is a directory below the root with no ``__init__.py``, inside no package, that holds a
    Python file directly or in a folder below it (``src`` for ``src/calc.py`` and for ``src/pkg/calc.py``).
    """
    paths = list(paths)
    packages = {path.rpartition("/")[0] for path in paths if path.rpartition("/")[2] == "__init__.py"}
    folders: dict[str, set[str]] = {}
    for path in paths:
        if not path.endswith(_PYTHON_SUFFIXES):
            continue
        parts = path.split("/")
        for cut in range(1, len(parts)):
            directory = "/".join(parts[:cut])
            if directory in packages:
                break
            child = parts[cut] if cut < len(parts) - 1 else parts[cut].rpartition(".")[0]
            folders.setdefault(_dotted(directory), set()).add(child)
    return folders


def _under(name: str, forms: Container[str]) -> bool:
    """Whether *name* is one of *forms* or a name inside one (``a.b.c`` is under ``a.b``)."""
    parts = name.split(".")
    return any(".".join(parts[:cut]) in forms for cut in range(len(parts), 0, -1))


def _module_imports(edges: Iterable[Edge], path: str, written: Mapping[str, str]) -> ModuleBindings:
    """The names the module of the Python file *path* binds by a top-level import, read from its import edges.

    *edges* are (at least) the file's edges from its module node, as extracted or as stored, *written* the
    written targets of its rewritten references. The bound name is the imported name's last part, as
    ``from a import b`` binds it; a later import of a name replaces an earlier one. An edge does not say
    whether its import aliased the name or was a star import: :func:`_source_bindings` reads those.
    """
    module = module_name(path)
    bound: dict[str, str] = {}
    for edge in edges:
        if edge.kind is EdgeKind.IMPORTS and edge.source == module and edge.file == path:
            imported = _as_written(edge, set(), written, "python").target
            bound[imported.rpartition(".")[2]] = imported
    return ModuleBindings(bound)


def _source_bindings(path: str, data: bytes, derived: ModuleBindings) -> ModuleBindings:
    """What the module of *path* binds, read from its source *data* when it may alias, star-import or set
    ``__all__``; else, or when it does not parse, *derived* (:func:`_module_imports`)."""
    if not _BINDING_HINT_RE.search(data):
        return derived
    read = module_bindings(path, data)
    return derived if read is None else read


def _bindings_to_json(bindings: ModuleBindings) -> dict[str, object]:
    return {
        "names": dict(bindings.names),
        "star": list(bindings.star),
        "all": None if bindings.exported is None else list(bindings.exported),
    }


def _bindings_from_json(value: object) -> dict[str, ModuleBindings]:
    """:data:`META_PYTHON_BINDINGS` as read back; an entry not of the shape written is left out."""
    records: dict[str, ModuleBindings] = {}
    for path, entry in (value if isinstance(value, dict) else {}).items():
        if not isinstance(entry, dict):
            continue
        names, star, exported = entry.get("names"), entry.get("star"), entry.get("all")
        if not isinstance(names, dict) or not isinstance(star, list):
            continue
        records[str(path)] = ModuleBindings(
            {str(name): str(imported) for name, imported in names.items()},
            tuple(str(module) for module in star),
            None if not isinstance(exported, list) else tuple(str(name) for name in exported),
        )
    return records


def _recorded_bindings(store: GraphStore) -> dict[str, ModuleBindings] | None:
    """The bindings *store* recorded; ``None`` for a graph built before they were recorded."""
    raw = store.get_meta(META_PYTHON_BINDINGS)
    if raw is None:
        return None
    try:
        return _bindings_from_json(json.loads(raw))
    except ValueError:
        return None


class _NamesWithin:
    """*names*, and every name that is one of *modules* or inside one: what a deleted module may have defined."""

    def __init__(self, names: Container[str], modules: set[str]) -> None:
        self.names, self.modules = names, modules

    def __contains__(self, name: object) -> bool:
        return name in self.names or (isinstance(name, str) and _under(name, self.modules))


class _Index:
    """What the whole root defines, for resolving one file's references against.

    *imports* (:data:`_ModuleImports`) are what each Python file's module binds at its top level, followed by
    :meth:`python_target` for a name that module re-exports.
    """

    def __init__(
        self, nodes: Iterable[Node], paths: Sequence[str], imports: Mapping[str, ModuleBindings] | None = None
    ) -> None:
        imports = imports or {}
        self.bash_functions: dict[str, set[str]] = {}
        self.scripts: set[str] = set()
        self.python_names: set[str] = set()
        self.python_modules: set[str] = set()
        for node in nodes:
            if node.kind is NodeKind.EXTERNAL:
                continue
            if node.language == "bash":
                if node.kind is NodeKind.FUNCTION:
                    self.bash_functions.setdefault(node.name, set()).add(node.file)
                elif node.kind is NodeKind.SCRIPT:
                    self.scripts.add(node.qualified_name)
            elif node.language == "python":
                self.python_names.add(node.qualified_name)
                if node.kind in (NodeKind.MODULE, NodeKind.TEST) and node.qualified_name == module_name(node.file):
                    self.python_modules.add(node.qualified_name)
        self.basenames: dict[str, list[str]] = {}
        for path in paths:
            self.basenames.setdefault(path.rpartition("/")[2], []).append(path)
        self.python_roots = _python_roots(paths)
        plain = _plain_folders(paths)
        self.plain_folders = tuple(sorted(plain))
        # The first part of a name -> the plain source folders holding a module or folder of that name.
        self.plain_by_child: dict[str, list[str]] = {}
        for folder in self.plain_folders:
            for child in plain[folder]:
                self.plain_by_child.setdefault(child, []).append(folder)
        # Every directory a referencing file may sit in, dotted: the prefixes python_target resolves from.
        self.directories = {_dotted(path.rpartition("/")[0]) for path in paths} - {""}
        # Module name -> bound name -> (imported name as written, the importing file); module name -> (the
        # modules it star-imports, the importing file); module name -> its literal __all__. A module name two
        # files give (``pkg.py`` beside ``pkg/__init__.py``) is left out rather than guessed.
        self.reexports: dict[str, dict[str, tuple[str, str]]] = {}
        self.stars: dict[str, tuple[tuple[str, ...], str]] = {}
        self.exported: dict[str, tuple[str, ...] | None] = {}
        # Modules whose star import provides every name not starting with ``_`` unless a literal __all__ says
        # otherwise: a changed or deleted module, whose constants and lost definitions the graph holds no node for.
        self.open_modules: set[str] = set()
        claimed: dict[str, str] = {}
        for path in sorted(imports):
            module = module_name(path)
            if claimed.setdefault(module, path) != path:
                for table in (self.reexports, self.stars, self.exported):
                    table.pop(module, None)
                continue
            bindings = imports[path]
            self.reexports[module] = {name: (imported, path) for name, imported in bindings.names.items()}
            if bindings.star:
                self.stars[module] = (bindings.star, path)
            if bindings.exported is not None:
                self.exported[module] = bindings.exported

    def roots_record(self) -> dict[str, list[str]]:
        """The package roots and plain source folders, as ``meta`` records them: a refresh that finds them
        changed resolves every Python file again."""
        return {"packages": list(self.python_roots), "plain": list(self.plain_folders)}

    def path_target(self, written: str, path: str) -> str | None:
        """The bash script a path in *path* names by a literal, root-unique trailing file name, else ``None``.

        A path never names the file that holds it.
        """
        name = written.rstrip("/").rpartition("/")[2]
        if name in ("", ".", "..") or not _LITERAL_FILE_NAME_RE.fullmatch(name):
            return None
        hits = self.basenames.get(name, ())
        return hits[0] if len(hits) == 1 and hits[0] in self.scripts and hits[0] != path else None

    def python_target(self, written: str, path: str, names: Container[str]) -> str | None:
        """The qualified name in *names* that *written*, referenced from *path*, resolves to, else ``None``.

        *written* is looked up as it is, then inside *path*'s own directory, then under each package root. When
        no form names anything, a form inside a module that binds the next part by a top-level import (a
        re-export: ``pkg.target`` where ``pkg/__init__.py`` holds ``from pkg.core import target``, ``from
        pkg.core import _target as target`` or ``from pkg.core import *``) is resolved again as that import's
        name, from the importing file, up to :data:`_REEXPORT_DEPTH` modules deep and through each module's
        name once, so an import cycle ends unresolved. When none of that resolves anything and the name's first
        part is no standard library module, it is looked up the same way under each plain source folder
        (:func:`_plain_folders`), and resolves when exactly one gives a match.
        """
        return self._python_target(written, path, names, _REEXPORT_DEPTH, frozenset())

    def _python_target(
        self, written: str, path: str, names: Container[str], depth: int, seen: frozenset[tuple[str, str]]
    ) -> str | None:
        if not _DOTTED_NAME_RE.fullmatch(written):
            return None
        sibling = _dotted(path.rpartition("/")[0])
        tiers = (
            (written,),
            (f"{sibling}.{written}",) if sibling else (),
            tuple(f"{prefix}.{written}" for prefix in self.python_roots),
        )
        found, target = self._tiered(tiers, names, depth, seen)
        if found:
            return target
        first = written.partition(".")[0]
        if first in _STDLIB_MODULES:
            return None
        plain = tuple(f"{folder}.{written}" for folder in self.plain_by_child.get(first, ()))
        return self._tiered((plain,), names, depth, seen)[1]

    def _tiered(
        self,
        tiers: Sequence[Sequence[str]],
        names: Container[str],
        depth: int,
        seen: frozenset[tuple[str, str]],
    ) -> tuple[bool, str | None]:
        """Whether a form of the first tier that names anything did, and what it names when exactly one does.

        Every tier is tried directly first, then (above depth 0) through re-exports.
        """
        for tier in tiers:
            hits = [form for form in tier if form in names]
            if hits:
                return True, hits[0] if len(hits) == 1 else None
        if depth <= 0:
            return False, None
        for tier in tiers:
            found = {hit for form in tier if (hit := self._reexported(form, names, depth, seen)) is not None}
            if found:
                return True, found.pop() if len(found) == 1 else None
        return False, None

    def _reexported(self, form: str, names: Container[str], depth: int, seen: frozenset[tuple[str, str]]) -> str | None:
        """What *form* names through the import its innermost module makes of the next part, else ``None``.

        A name the module binds by name is followed before one it binds by a star import.
        """
        parts = form.split(".")
        cut = next((cut for cut in range(len(parts) - 1, 0, -1) if ".".join(parts[:cut]) in self.python_modules), 0)
        if not cut:
            return None
        key = (".".join(parts[:cut]), parts[cut])
        if key in seen:
            return None
        binding = self.reexports.get(key[0], {}).get(key[1])
        if binding is None:
            source = self._star_source(key[0], key[1], set())
            if source is None:
                return None
            binding = (f"{source}.{key[1]}", self.stars[key[0]][1])
        imported, importer = binding
        return self._python_target(".".join([imported, *parts[cut + 1 :]]), importer, names, depth - 1, seen | {key})

    def _star_source(self, module: str, name: str, visited: set[str]) -> str | None:
        """The module a star import in *module* takes *name* from, the last such import first, else ``None``.

        *visited* holds every module this search for *name* has already entered, on any branch; *module* joins
        it, so each module's star imports are walked at most once per search. A module entered on one branch
        that did not provide the name cannot provide it on another, so the answer is the one a walk of every
        path would give.
        """
        entry = self.stars.get(module)
        if entry is None:
            return None
        visited.add(module)
        written, importer = entry
        for star in reversed(written):
            source = self._python_target(star, importer, self.python_modules, 0, frozenset())
            if source is not None and self._exports(source, name, visited):
                return source
        return None

    def _exports(self, module: str, name: str, visited: set[str]) -> bool:
        """Whether ``from <module> import *`` binds *name*: one of its literal ``__all__``, else a top-level name
        it defines or imports that does not start with ``_`` (any such name, for one of :attr:`open_modules`).
        *visited* (see :meth:`_star_source`) ends a cycle
        of star imports and keeps a module reached by several paths from being searched again."""
        if module in visited:
            return False
        exported = self.exported.get(module)
        if exported is not None:
            return name in exported
        if name.startswith("_"):
            return False
        if module in self.open_modules:
            return True
        qualified = f"{module}.{name}"
        if (qualified in self.python_names and qualified not in self.python_modules) or name in self.reexports.get(
            module, {}
        ):
            return True
        return self._star_source(module, name, visited) is not None

    def python_forms(self, qualified: str, path: str) -> set[str]:
        """Every way a reference may be written to resolve to *qualified*, defined in *path*.

        :meth:`python_target` resolves a name from the referencing file's own directory, which may be any
        directory above the definition (``helpers.util.f`` written in ``tools/a.py`` names
        ``tools.helpers.util.f``), from each package root and from each plain source folder; each dotted
        prefix of *qualified* that is one of those gives the form with it stripped.
        """
        forms = {qualified}
        prefixes = {_dotted(path.rpartition("/")[0]), *self.python_roots, *self.plain_folders}
        parts = qualified.split(".")
        for cut in range(1, len(parts)):
            prefix = ".".join(parts[:cut])
            if prefix in prefixes or prefix in self.directories:
                forms.add(".".join(parts[cut:]))
        return forms


def _written_key(edge: Edge) -> str:
    """The key of a rewritten reference in :data:`META_WRITTEN_TARGETS`."""
    return f"{edge.kind.value}\t{edge.line}\t{edge.target}"


def _as_written(edge: Edge, own: set[str], written: Mapping[str, str], language: str) -> Edge:
    """*edge* as its extractor wrote it, undoing a resolution this module made.

    An edge to one of the file's own definitions (*own*) is the extractor's
    and stays, except a bash ``sources`` or ``invokes`` edge: the bash
    extractors write every one unresolved, so a resolved one is this
    module's, whatever its target. A bash call names its function after
    ``::``; any other rewritten target is looked up in *written*.
    """
    if not edge.resolved:
        return edge
    if edge.target in own and not (language == "bash" and edge.kind in _BASH_PATH_KINDS):
        return edge
    if language == "bash" and edge.kind is EdgeKind.CALLS:
        return dataclasses.replace(
            edge, target=edge.target.partition(_BASH_QUALIFIER)[2] or edge.target, resolved=False
        )
    return dataclasses.replace(edge, target=written.get(_written_key(edge), edge.target), resolved=False)


def _own_names(graph: _FileGraph) -> set[str]:
    return {node.qualified_name for node in graph.nodes if node.kind is not NodeKind.EXTERNAL}


def _resolved(edge: Edge, target: str, rewritten: dict[str, str]) -> Edge:
    """*edge* resolved to *target*, its written target kept in *rewritten* when the two differ."""
    new = dataclasses.replace(edge, target=target, resolved=True)
    if target != edge.target:
        rewritten[_written_key(new)] = edge.target
    return new


@dataclasses.dataclass
class _Resolution:
    """One file's nodes and edges after resolution, and the written form of each target it rewrote."""

    nodes: list[Node]
    edges: list[Edge]
    rewritten: dict[str, str]


def _resolve_bash(graphs: Sequence[_FileGraph], index: _Index, written: _WrittenTargets) -> dict[str, _Resolution]:
    """Each bash file of *graphs* with its cross-file references resolved; see the module docstring."""
    staged: dict[str, tuple[list[Edge], dict[str, str]]] = {}
    sourced: dict[str, set[str]] = {}
    for graph in graphs:
        path, own, rewritten = graph.path, _own_names(graph), {}
        edges = []
        for edge in graph.edges:
            edge = _as_written(edge, own, written.get(path, {}), "bash")
            if edge.kind in _BASH_PATH_KINDS and not edge.resolved:
                target = index.path_target(edge.target, path)
                if target is None and edge.kind is EdgeKind.INVOKES:
                    target = index.python_target(edge.target, path, index.python_modules)
                if target is not None:
                    edge = _resolved(edge, target, rewritten)
                    if edge.kind is EdgeKind.SOURCES:
                        sourced.setdefault(path, set()).add(target)
            edges.append(edge)
        staged[path] = (edges, rewritten)

    closures: dict[str, frozenset[str]] = {}

    def closure(path: str) -> frozenset[str]:
        """Every file *path* sources, directly or through the files it sources."""
        if path not in closures:
            seen: set[str] = set()
            pending = list(sourced.get(path, ()))
            while pending:
                current = pending.pop()
                if current not in seen and current != path:
                    seen.add(current)
                    pending.extend(sourced.get(current, ()))
            closures[path] = frozenset(seen)
        return closures[path]

    results = {}
    for graph in graphs:
        path = graph.path
        staged_edges, rewritten = staged[path]
        edges = []
        unresolved: dict[str, int] = {}
        for edge in staged_edges:
            if edge.kind is EdgeKind.CALLS and not edge.resolved:
                definer = _bash_definer(index, edge.target, path, closure)
                if definer is None:
                    unresolved[edge.target] = min(edge.line, unresolved.get(edge.target, edge.line))
                else:
                    edge = dataclasses.replace(edge, target=definer + _BASH_QUALIFIER + edge.target, resolved=True)
            edges.append(edge)
        nodes = [node for node in graph.nodes if node.kind is not NodeKind.EXTERNAL or node.name in unresolved]
        present = {node.name for node in nodes if node.kind is NodeKind.EXTERNAL}
        for name, line in sorted(unresolved.items(), key=lambda item: (item[1], item[0])):
            if name not in present:
                nodes.append(Node(NodeKind.EXTERNAL, name, name, path, line, line, "bash"))
        results[path] = _Resolution(nodes, edges, rewritten)
    return results


def _bash_definer(index: _Index, name: str, path: str, closure: Callable[[str], frozenset[str]]) -> str | None:
    """The other file whose function *name* a call in *path* reaches, else ``None``."""
    candidates = index.bash_functions.get(name, set()) - {path}
    if not candidates:
        return None
    sourced = candidates & closure(path)
    if sourced:
        return next(iter(sourced)) if len(sourced) == 1 else None
    return next(iter(candidates)) if len(candidates) == 1 else None


def _stored_module_imports(
    store: GraphStore, path: str, written: Mapping[str, str], recorded: Mapping[str, ModuleBindings] | None = None
) -> ModuleBindings:
    """What the module of the Python file *path* binds, as *store* holds it: its *recorded* bindings
    (:data:`META_PYTHON_BINDINGS`), else :func:`_module_imports` of its stored import edges."""
    if recorded is not None and path in recorded:
        return recorded[path]
    return _module_imports(store.edges_from(module_name(path)), path, written)


def _reexport_forms(
    index: _Index,
    defined: Iterable[tuple[str, str]],
    before: _ModuleImports,
    now: _ModuleImports,
    paths: Iterable[str],
) -> set[str]:
    """Every form a reference may be written in whose resolution through a re-export an update can change.

    *defined* are the ``(qualified name, file)`` definitions the update added or removed, *before* and *now*
    the top-level bindings of the files before and after it, and *paths* the files it extracted or removed. A
    module name the update binds anew, unbinds or binds to another name is changed, and a whole module whose
    star imports or ``__all__`` it changes; so, to :data:`_REEXPORT_DEPTH` steps, is one whose import names
    something changed or inside it, and a whole module whose star import names a module holding something
    changed.
    """
    through: dict[str, str] = {}
    for path in paths:
        old, new = before.get(path, _NO_BINDINGS), now.get(path, _NO_BINDINGS)
        module = module_name(path)
        for name in sorted(old.names.keys() | new.names.keys()):
            if old.names.get(name) != new.names.get(name):
                through[f"{module}.{name}"] = path
        if (old.star, old.exported) != (new.star, new.exported):
            through[module] = path
    reach = {form for qualified, path in (*defined, *through.items()) for form in index.python_forms(qualified, path)}
    bindings = [
        (f"{module_name(path)}.{name}", imported, path, False)
        for side in (now, before)
        for path, bound in side.items()
        for name, imported in bound.names.items()
    ]
    bindings += [
        (module_name(path), star, path, True)
        for side in (now, before)
        for path, bound in side.items()
        for star in bound.star
    ]
    for _ in range(_REEXPORT_DEPTH):
        grown = {
            qualified: path
            for qualified, imported, path, star in bindings
            if qualified not in through
            and (any(_under(form, {imported}) for form in reach) if star else _under(imported, reach))
        }
        if not grown:
            break
        through.update(grown)
        reach.update(form for qualified, path in grown.items() for form in index.python_forms(qualified, path))
    return {form for qualified, path in through.items() for form in index.python_forms(qualified, path)}


def _resolve_python(graph: _FileGraph, index: _Index, written: _WrittenTargets) -> _Resolution:
    """*graph* with each imported name joined to its definition elsewhere in the root."""
    path, own, rewritten = graph.path, _own_names(graph), {}
    externals = {node.qualified_name for node in graph.nodes if node.kind is NodeKind.EXTERNAL}
    edges = []
    for edge in graph.edges:
        if edge.kind in _PYTHON_REFERENCE_KINDS:
            edge = _as_written(edge, own, written.get(path, {}), "python")
            if not edge.resolved and not (edge.kind is EdgeKind.CALLS and edge.target in externals):
                target = index.python_target(edge.target, path, index.python_names)
                if target is not None:
                    edge = _resolved(edge, target, rewritten)
        edges.append(edge)
    return _Resolution(graph.nodes, edges, rewritten)


def module_references(
    store: GraphStore, deleted: Iterable[str], changed: Iterable[str] = ()
) -> tuple[list[Edge], list[Edge]]:
    """The unresolved references in *store* that would resolve to a file of *deleted* were it still in the root,
    and the unresolved Python references that resolve to a name inside a Python file of *changed* it still holds.

    Each path of *deleted* the store does not hold is classified by its name (:data:`REGISTRY`). A Python
    module is reached by an ``imports``, ``calls`` or ``tests`` edge, or a bash ``python3 -m`` invocation,
    whose written name the rules of "Cross-file resolution" would resolve to the module or to a name inside it,
    package roots, the referring file's own directory, re-exports and plain source folders included. A bash
    script is reached by a ``sources`` or ``invokes`` path whose literal trailing file name no other file
    has. A file in any other language, or one its name does not classify (an extensionless script), is
    reached by nothing.

    A changed module is read as holding any name, as a deleted one is, so a reference to a constant (which has
    no node) or to a function the change renamed or removed reaches it by the same rules. In these lookups only,
    a star import of a changed or deleted module provides every name not starting with ``_`` unless the graph
    holds the module's literal ``__all__``. Both lists hold each edge once, by file and line; one index of the
    store serves both.
    """
    held = {record.path: record.language for record in store.files()}
    gone = [path for path in dict.fromkeys(deleted) if path not in held]
    languages = {path: REGISTRY.classify(path).language for path in gone}
    python = {path for path in gone if languages[path] == "python"}
    scripts = {path for path in gone if languages[path] == "bash"}
    kept = {path for path in dict.fromkeys(changed) if held.get(path) == "python"}
    if not python and not scripts and not kept:
        return [], []
    nodes = store.nodes()
    written: _WrittenTargets = dict(_read_json_meta(store, META_WRITTEN_TARGETS, {}))  # type: ignore[arg-type]
    recorded = _recorded_bindings(store)
    imports = {
        path: _stored_module_imports(store, path, written.get(path, {}), recorded)
        for path, language in held.items()
        if language == "python"
    }
    index = _Index(nodes, [*held, *gone], imports)
    modules = {module_name(path) for path in python}
    kept_modules = {module_name(path) for path in kept}
    index.python_modules |= modules
    index.scripts |= scripts
    index.open_modules = modules | kept_modules
    module_names = _NamesWithin(index.python_modules, modules)
    externals = {(node.file, node.qualified_name) for node in nodes if node.kind is NodeKind.EXTERNAL}

    def offer(found: _FoundEdges, edge: Edge) -> None:
        found.setdefault((edge.file, edge.line, edge.kind.value, edge.source, edge.target), edge)

    def python_references(paths: set[str], within: set[str]) -> _FoundEdges:
        """The unresolved Python references whose written name resolves to one of *within* or a name inside."""
        found: _FoundEdges = {}
        names = _NamesWithin(index.python_names, within)
        defined = [(module_name(path), path) for path in sorted(paths)]
        forms = {form for qualified, path in defined for form in index.python_forms(qualified, path)}
        forms |= _reexport_forms(index, defined, {}, imports, ())
        for form in sorted(forms):
            for edge in store.edges_under(form):
                if edge.resolved or held.get(edge.file) != "python" or edge.kind not in _PYTHON_REFERENCE_KINDS:
                    continue
                if edge.kind is EdgeKind.CALLS and (edge.file, edge.target) in externals:
                    continue
                target = index.python_target(edge.target, edge.file, names)
                if target is not None and _under(target, within):
                    offer(found, edge)
        return found

    gone_found = python_references(python, modules) if python else {}
    bash = sorted(path for path, language in held.items() if language == "bash") if python or scripts else []
    for path in bash:
        for edge in store.edges(path):
            if edge.resolved or edge.kind not in _BASH_PATH_KINDS:
                continue
            target = index.path_target(edge.target, path)
            if target is None and edge.kind is EdgeKind.INVOKES and python:
                module = index.python_target(edge.target, path, module_names)
                reaches = module is not None and _under(module, modules)
            else:
                reaches = target in scripts
            if reaches:
                offer(gone_found, edge)
    kept_found = python_references(kept, kept_modules) if kept else {}
    return [gone_found[key] for key in sorted(gone_found)], [kept_found[key] for key in sorted(kept_found)]


# -- the build ---------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class BuildResult:
    """What one cold build, refresh or rebuild did.

    ``mode`` is ``cold``, ``refresh`` or ``rebuild`` (a refresh with no
    readable graph reports ``cold``). ``extracted`` lists the files read by
    an extractor this time; ``added``, ``changed`` and ``removed`` compare the
    source files with the graph before. ``files`` counts source files in the
    graph, covered or not; ``seconds`` is the wall time. ``verdict`` and
    ``census`` are the state and census the build recorded.

    When ``verdict`` is ``unavailable`` nothing was built: ``graph`` is
    empty, ``files`` counts the source files seen, and ``nodes``, ``edges``
    and the file lists are empty (``removed`` names the files of an earlier
    graph that was deleted).

    ``plugin_failures`` holds one entry per project plugin module that failed
    in this build (:class:`~.extractors.plugins.PluginFailure`).
    """

    mode: str
    project: str
    root: str
    graph: str
    listing: str
    commit: str
    built_at: str
    files: int
    nodes: int
    edges: int
    extracted: tuple[str, ...]
    added: tuple[str, ...]
    changed: tuple[str, ...]
    removed: tuple[str, ...]
    seconds: float
    verdict: StateVerdict
    census: Census
    extractors_skipped: Mapping[str, str] = dataclasses.field(default_factory=dict)
    diagnostics: tuple[str, ...] = ()
    plugin_failures: tuple[PluginFailure, ...] = ()

    @property
    def built(self) -> bool:
        """True when the state allowed the build, so ``graph`` names a graph."""
        return self.verdict.state is not GraphState.UNAVAILABLE

    def to_dict(self) -> dict[str, object]:
        """The result as JSON-ready data."""
        data = dataclasses.asdict(self)
        data["extractors_skipped"] = dict(self.extractors_skipped)
        data["verdict"] = self.verdict.to_dict()
        data["census"] = self.census.to_dict()
        return data


@dataclasses.dataclass(frozen=True)
class DocsState:
    """What one build's doc pass recorded in ``meta`` (:data:`META_DOCS`).

    ``state`` is :data:`DOCS_INDEXED`, :data:`DOCS_OFF` or
    :data:`DOCS_NOT_INDEXED`; ``reason`` is one line saying why the docs are
    not indexed, empty otherwise. ``files`` counts the doc files read,
    ``skipped`` those over the size limit, ``mentions`` and ``unresolved``
    the rows the pass wrote; all four are zero unless the state is indexed.
    """

    state: str
    reason: str = ""
    files: int = 0
    skipped: int = 0
    mentions: int = 0
    unresolved: int = 0

    def to_dict(self) -> dict[str, object]:
        """The record as ``meta`` holds it."""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DocsState:
        """The record :meth:`to_dict` wrote; a missing count reads as zero."""
        counts = {key: int(data.get(key) or 0) for key in ("files", "skipped", "mentions", "unresolved")}
        return cls(state=str(data["state"]), reason=str(data.get("reason") or ""), **counts)  # type: ignore[arg-type]


def read_docs_state(store: GraphStore) -> DocsState | None:
    """The docs state *store*'s last build recorded; None when it recorded none or the record is unreadable."""
    try:
        data = json.loads(store.get_meta(META_DOCS) or "null")
        return DocsState.from_dict(data) if isinstance(data, dict) else None
    except (ValueError, TypeError, KeyError):
        return None


def _index_docs(store: GraphStore, location: CacheLocation, listing: Listing) -> tuple[DocsState, tuple[str, ...]]:
    """Run the doc pass over *store*'s graph and write the doc tables whole: the docs state and any setting warnings.

    The pass reads only the doc tables' inputs (the listing, the indexed files and nodes, the project's
    doc-link settings) and writes only the doc tables, so nothing it does changes a ``files``, ``nodes`` or
    ``edges`` row, the census, the state or a rank. It is recomputed whole on every build, because a mention
    in an unchanged doc can appear or vanish when a source file changes.
    """
    warnings: tuple[str, ...] = ()
    try:
        settings = resolve_doc_links(location.kanban_root, location.project_root)
        warnings = settings.warnings
        if not settings.doc_links:
            store.replace_docs((), (), ())
            return DocsState(DOCS_OFF), warnings
        links = link_docs(location.root, listing.paths, store.files(), store.nodes(), settings)
        store.replace_docs(links.docs, links.mentions, links.unresolved)
        figures = (len(links.docs), len(links.skipped), len(links.mentions), len(links.unresolved))
        return DocsState(DOCS_INDEXED, "", *figures), warnings
    except DocLinkError as exc:
        reason = one_line(exc.reason)
    except Exception as exc:  # noqa: BLE001 -- the doc pass never fails the build; the docs state names the failure
        reason = one_line(f"the doc pass failed: {type(exc).__name__}: {exc}")
    # CONVERT: a failed doc pass leaves the doc tables empty and the docs state not indexed with the reason;
    # the build completes, and the graph's rows, census, state and ranks are what they would have been.
    with contextlib.suppress(Exception):
        store.replace_docs((), (), ())
    return DocsState(DOCS_NOT_INDEXED, reason), warnings


def _registry(registry: ExtractorRegistry | None) -> tuple[ExtractorRegistry, dict[str, str]]:
    """The registry to classify with and the extractor modules skipped for a missing library."""
    if registry is not None:
        return registry, {}
    return REGISTRY, load_extractors()


def _extractors(
    location: CacheLocation, given: ExtractorRegistry | None
) -> tuple[ExtractorRegistry, dict[str, str], PluginSet]:
    """The registry one build of *location* classifies with, the shipped modules skipped, and its plugin set.

    With no *given* registry: the shared one, with *location*'s project plugins registered into a copy of it
    made for this build alone (:func:`~.extractors.plugins.load_plugins`). A given registry is used as it is.
    """
    shipped, skipped = _registry(given)
    plugins = load_plugins(plugin_dir(location.project_root), shipped) if given is None else no_plugins(shipped)
    return plugins.registry, skipped, plugins


# The shipped extractor package: a change to any file in it changes every extractor's fingerprint.
_SHIPPED_EXTRACTORS_DIR = pathlib.Path(__file__).resolve().parent / "extractors"

# This package's own directory: an extractor's import of one of its modules is followed to the module's file.
_PACKAGE_DIR = pathlib.Path(__file__).resolve().parents[1]


def _tree_digest(directory: pathlib.Path) -> str:
    """The sha256 of the relative path and content of every regular file under *directory*, skipping caches."""
    digest = hashlib.sha256()
    try:
        files = sorted(path for path in directory.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    except OSError:
        files = []
    for path in files:
        digest.update(f"{path.relative_to(directory).as_posix()}\0{_file_sha256(path)}\0".encode())
    return digest.hexdigest()


def _code_file(extractor: Extractor) -> str:
    """The file defining *extractor*'s ``extract`` method; ``""`` when it names none."""
    code = getattr(getattr(type(extractor), "extract", None), "__code__", None)
    return code.co_filename if code is not None else ""


def _python_imports(path: pathlib.Path) -> list[tuple[int, tuple[str, ...]]]:
    """Each module the Python source at *path* imports, anywhere in it, as ``(level, dotted parts)``.

    ``level`` is 0 for an absolute import and the number of leading dots of a relative one. ``from a import b``
    gives both ``a`` and ``a.b``, since ``b`` may be a module. Source that cannot be read or parsed gives none.
    """
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        return []
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend((0, tuple(alias.name.split("."))) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = tuple(node.module.split(".")) if node.module else ()
            imports.append((node.level, base))
            imports.extend((node.level, (*base, alias.name)) for alias in node.names if alias.name != "*")
    return imports


def _module_files(directory: pathlib.Path, parts: Sequence[str]) -> list[pathlib.Path]:
    """The files importing module *parts* from *directory* runs: each package ``__init__.py`` and the module's own.

    ``a.b.c`` gives what exists of ``a/__init__.py``, ``a/b/__init__.py`` and ``a/b/c.py`` (or
    ``a/b/c/__init__.py``); a directory with no ``__init__.py`` is a namespace package, and the walk stops at the
    first part that is neither a directory nor a module.
    """
    files = []
    for depth in range(1, len(parts) + 1):
        base = directory.joinpath(*parts[:depth])
        if (base / "__init__.py").is_file():
            files.append(base / "__init__.py")
        elif depth == len(parts) and base.with_name(f"{base.name}.py").is_file():
            files.append(base.with_name(f"{base.name}.py"))
        elif not base.is_dir():
            break
    return files


def _import_closure(
    starts: Iterable[str | os.PathLike[str]], local: Sequence[pathlib.Path] = ()
) -> tuple[list[pathlib.Path], list[str]]:
    """The Python files *starts* are and import, transitively, and the top-level names of the libraries they import.

    An absolute import of this package's modules is followed to their files under :data:`_PACKAGE_DIR`; any other
    absolute import, to a module below one of the *local* directories (a project plugin's own folder); a relative
    import, below the importing file's own directory. An absolute import found in neither, and not of the
    standard library, is a library's: its top-level name is returned, for :func:`_library_version`.
    """
    files: dict[pathlib.Path, None] = {}
    libraries: set[str] = set()
    pending = [pathlib.Path(start) for start in starts if start]
    while pending:
        path = pending.pop()
        if path in files or not path.is_file():
            continue
        files[path] = None
        for level, parts in _python_imports(path):
            if level:
                found = _module_files(path.parents[level - 1], parts) if len(path.parents) >= level else []
            elif parts[0] == _PACKAGE_DIR.name:
                found = _module_files(_PACKAGE_DIR.parent, parts)
            else:
                found = next((hits for directory in local if (hits := _module_files(directory, parts))), [])
                if not found and parts[0] not in sys.stdlib_module_names:
                    libraries.add(parts[0])
            pending.extend(found)
    return sorted(files), sorted(libraries)


def _library_version(name: str) -> str:
    """The installed version of the distribution named like top-level module *name*; ``""`` when none is found."""
    try:
        return importlib.metadata.version(name)
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return ""


def _extractor_fingerprints(
    registry: ExtractorRegistry, plugins: PluginSet, plugins_directory: pathlib.Path
) -> dict[str, str]:
    """A fingerprint of the code of each extractor in *registry*, by name.

    It covers the shipped extractor package's files, the extractor's class name, the file defining its
    ``extract`` and every module of this package that file imports, transitively (as ``model.py``), and the
    installed version of each library they import (a grammar package such as ``tree_sitter_bash``). For a
    project plugin it also covers the plugin's module file under *plugins_directory*, the modules it imports from
    that folder, and the interface the plugin loader gives it. A change to any of them changes the fingerprint, so
    a refresh reads the extractor's files again (:func:`_update`).
    """
    shipped = _tree_digest(_SHIPPED_EXTRACTORS_DIR)
    fingerprints = {}
    for extractor in registry.extractors():
        digest = hashlib.sha256(f"{shipped}\0{type(extractor).__qualname__}\0".encode())
        starts, local = [_code_file(extractor)], []
        plugin = plugins.plugin_of(extractor)
        if plugin is not None:
            starts += [str(plugins_directory / f"{plugin}.py"), str(_SHIPPED_EXTRACTORS_DIR / "plugins.py")]
            local.append(plugins_directory)
        files, libraries = _import_closure(starts, local)
        # By content alone, in a fixed order: moving the install elsewhere changes no fingerprint.
        for sha256 in sorted(_file_sha256(file) for file in files):
            digest.update(f"{sha256}\0".encode())
        for library in libraries:
            digest.update(f"{library}={_library_version(library)}\0".encode())
        fingerprints[extractor.name] = digest.hexdigest()
    return fingerprints


def _graphs_from_store(
    store: GraphStore, paths: Iterable[str], nodes_by_file: Mapping[str, list[Node]]
) -> list[_FileGraph]:
    """The stored file graphs of *paths*."""
    graphs = []
    for path in paths:
        record = store.get_file(path)
        if record is not None:
            graphs.append(_FileGraph(record, list(nodes_by_file.get(path, ())), store.edges(path)))
    return graphs


def _read_json_meta(store: GraphStore, key: str, default: object) -> object:
    """The JSON value of ``meta`` *key*; *default* when unset or unreadable (the cache heals on the next write)."""
    try:
        return json.loads(store.get_meta(key) or "null") or default
    except ValueError:
        return default


@dataclasses.dataclass
class _Changes:
    """Which source files an update extracted, added, changed and removed, and the extractors' diagnostics.

    ``unread`` maps each file its extractor could not read at all to why (:func:`_extract`); ``partly_read``
    maps each file it read with error regions to their line spans.
    """

    extracted: list[str]
    added: list[str]
    changed: list[str]
    removed: list[str]
    diagnostics: list[str]
    unread: dict[str, str] = dataclasses.field(default_factory=dict)
    partly_read: dict[str, tuple[tuple[int, int], ...]] = dataclasses.field(default_factory=dict)


def _update(
    store: GraphStore,
    listing: Listing,
    sources: Mapping[str, _Source],
    plugins: PluginSet | None = None,
    fingerprints: Mapping[str, str] | None = None,
) -> _Changes:
    """Bring *store* in step with *sources*, the source files *listing* names, then resolve cross-file references.

    *plugins* contains the failures of the project's plugin extractors (see :func:`_extract`). *fingerprints*
    (:func:`_extractor_fingerprints`) re-extracts an unchanged file whose extractor's fingerprint differs from
    the one ``meta`` recorded, and is recorded in its place; ``None`` compares and records none.
    """
    before = {record.path: record for record in store.files()}
    recorded = _read_json_meta(store, META_EXTRACTOR_FINGERPRINTS, {})
    recorded = recorded if isinstance(recorded, dict) else {}

    def unchanged(old: FileRecord | None, source: _Source) -> bool:
        if old is None or old.sha256 != source.sha256 or old.extractor != source.extractor_name:
            return False
        return fingerprints is None or old.extractor is None or recorded.get(old.extractor) == fingerprints.get(
            old.extractor
        )

    written: _WrittenTargets = dict(_read_json_meta(store, META_WRITTEN_TARGETS, {}))  # type: ignore[arg-type]
    roots_before = _read_json_meta(store, META_PYTHON_ROOTS, [])
    # None for a graph built before bindings were recorded: every Python file's are read from its source.
    recorded_bindings = _recorded_bindings(store)
    changes = _Changes([], [], [], [], list(listing.notes))
    fresh: dict[str, _FileGraph] = {}
    current = set(sources)
    for path, source in sources.items():
        old = before.get(path)
        if unchanged(old, source):
            continue
        fresh[path], notes = _extract(source, plugins)
        changes.diagnostics.extend(notes)
        if fresh[path].uncovered_reason:
            changes.unread[path] = fresh[path].uncovered_reason
        elif fresh[path].error_lines:
            changes.partly_read[path] = fresh[path].error_lines
        (changes.added if old is None else changes.changed).append(path)
    changes.extracted = sorted(fresh)
    changes.removed = sorted(set(before) - current)

    # Python definitions the update adds or removes: the unchanged files whose references name one re-resolve.
    defined_before: set[tuple[str, str]] = set()
    for path in (*changes.changed, *changes.removed):
        if before[path].language == "python":
            defined_before.update(
                (qualified, path) for qualified in _own_names(_FileGraph(before[path], store.nodes(path), []))
            )
    defined_now = {
        (qualified, path)
        for path, graph in fresh.items()
        if graph.record.language == "python"
        for qualified in _own_names(graph)
    }
    # The re-exports the update may change: the top-level bindings of the changed and removed files, as stored.
    imports_before: _ModuleImports = {
        path: _stored_module_imports(store, path, written.get(path, {}), recorded_bindings)
        for path in (*changes.changed, *changes.removed)
        if before[path].language == "python"
    }
    for path in changes.removed:
        store.remove_file(path)
    for path in (*changes.removed, *fresh):
        written.pop(path, None)

    nodes_by_file: dict[str, list[Node]] = {}
    for node in store.nodes():
        if node.file not in fresh:
            nodes_by_file.setdefault(node.file, []).append(node)
    for path, graph in fresh.items():
        nodes_by_file[path] = graph.nodes
    language = {record.path: record.language for record in before.values()}
    language.update({path: graph.record.language for path, graph in fresh.items()})
    unchanged = sorted(current - set(fresh))
    # Each Python file's top-level bindings; those its import edges cannot give are recorded in meta.
    imports: _ModuleImports = {}
    bindings_record: dict[str, dict[str, object]] = {}
    for path in unchanged:
        if language[path] == "python":
            stored = _stored_module_imports(store, path, written.get(path, {}), recorded_bindings)
            if recorded_bindings is None:  # stored is what the import edges give
                imports[path] = _source_bindings(path, sources[path].data, stored)
                keep = imports[path] != stored
            else:
                imports[path], keep = stored, path in recorded_bindings
            if keep:
                bindings_record[path] = _bindings_to_json(imports[path])
    for path, graph in fresh.items():
        if graph.record.language == "python":
            derived = _module_imports(graph.edges, path, {})
            imports[path] = _source_bindings(path, sources[path].data, derived)
            if imports[path] != derived:
                bindings_record[path] = _bindings_to_json(imports[path])
    index = _Index((node for nodes in nodes_by_file.values() for node in nodes), listing.paths, imports)

    writes: dict[str, _FileGraph] = dict(fresh)

    def settle(graph: _FileGraph, resolution: _Resolution) -> None:
        if resolution.rewritten:
            written[graph.path] = resolution.rewritten
        else:
            written.pop(graph.path, None)
        if graph.path in fresh or resolution.nodes != graph.nodes or resolution.edges != graph.edges:
            writes[graph.path] = _FileGraph(graph.record, resolution.nodes, resolution.edges)

    bash = [fresh[path] for path in sorted(fresh) if language[path] == "bash"]
    bash += _graphs_from_store(store, (path for path in unchanged if language[path] == "bash"), nodes_by_file)
    for graph, resolution in zip(bash, _resolve_bash(bash, index, written).values(), strict=True):
        settle(graph, resolution)

    stored_python = [path for path in unchanged if language[path] == "python"]
    if (recorded_bindings is None or index.roots_record() != roots_before) and stored_python:
        affected = stored_python
    else:
        defined = defined_before ^ defined_now
        forms = {form for qualified, path in defined for form in index.python_forms(qualified, path)}
        through = _reexport_forms(index, defined, imports_before, imports, (*changes.extracted, *changes.removed))
        files = {edge.file for form in sorted(forms) for edge in store.edges_to(form)}
        files.update(edge.file for form in sorted(through) for edge in store.edges_under(form))
        files.update(
            path
            for path, entries in written.items()
            if not forms.isdisjoint(entries.values()) or any(_under(value, through) for value in entries.values())
        )
        affected = [path for path in stored_python if path in files]
    python = [fresh[path] for path in sorted(fresh) if language[path] == "python"]
    for graph in python + _graphs_from_store(store, affected, nodes_by_file):
        settle(graph, _resolve_python(graph, index, written))

    for path in sorted(writes):
        store.replace_file(writes[path].record, writes[path].nodes, writes[path].edges)
    store.set_meta(META_WRITTEN_TARGETS, json.dumps(written, sort_keys=True, separators=(",", ":")))
    store.set_meta(META_PYTHON_ROOTS, json.dumps(index.roots_record(), sort_keys=True))
    store.set_meta(META_PYTHON_BINDINGS, json.dumps(bindings_record, sort_keys=True, separators=(",", ":")))
    if fingerprints is not None:
        store.set_meta(META_EXTRACTOR_FINGERPRINTS, json.dumps(dict(fingerprints), sort_keys=True))
    return changes


# -- census and state --------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Assessment:
    """A root's census and graph state, taken from its files without extracting or writing anything.

    The census's ``tests.functions`` is zero: counting ``test`` nodes needs a build. ``plugins`` is the plugin
    set a build of the root would classify with: its registry holds the shipped extractors and the project's own.
    """

    location: CacheLocation
    listing: Listing
    census: Census
    verdict: StateVerdict
    plugin_failures: tuple[PluginFailure, ...] = ()
    plugins: PluginSet | None = None


def _assess(
    location: CacheLocation,
    listing: Listing,
    sources: Mapping[str, _Source] | Iterable[FileRecord],
    registry: ExtractorRegistry,
    skipped: Mapping[str, str],
    unread_reasons: Mapping[str, str] | None = None,
) -> tuple[Census, StateVerdict]:
    """The census of *sources* (or of these file records) and the state the project's ``[codegraph]`` settings
    give it.

    *skipped* is the extractor modules skipped for a missing library; each
    language one of them would have claimed records why it is uncovered.
    *unread_reasons* maps a language whose files an extractor could not read
    to why (:func:`_unread_reasons`).
    """
    records = (source.record() for source in sources.values()) if isinstance(sources, Mapping) else sources
    census = take_census(
        records,
        commit=listing.commit,
        bash_mode=registry_bash_mode(registry),
        uncovered_reasons={**skipped_language_reasons(skipped), **(unread_reasons or {})},
    )
    verdict = project_state(census, location.kanban_root, location.project_root)
    return census, verdict


def _file_sha256(path: str | os.PathLike[str]) -> str:
    """The sha256 of the file at *path*; ``""`` when it cannot be read."""
    try:
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _plugin_uncovered(
    sources: Mapping[str, _Source], records: Iterable[FileRecord], plugins: PluginSet
) -> tuple[PluginUncoveredFiles, ...]:
    """The files each plugin module claims in *sources* but *records*, as extracted, leave uncovered, by module."""
    uncovered = {record.path for record in records if not record.covered}
    by_plugin: dict[str, list[str]] = {}
    for path in sorted(uncovered & set(sources)):
        extractor = sources[path].extractor
        plugin = plugins.plugin_of(extractor) if extractor is not None else None
        if plugin is not None:
            by_plugin.setdefault(plugin, []).append(path)
    files = {failure.plugin: failure.path for failure in plugins.failures()}
    return tuple(
        PluginUncoveredFiles(plugin, _file_sha256(files[plugin]) if plugin in files else "", tuple(paths))
        for plugin, paths in sorted(by_plugin.items())
    )


def _unread_files(sources: Mapping[str, _Source], unread: Mapping[str, str]) -> tuple[UnreadFiles, ...]:
    """The files of *unread* (path to reason) grouped by the extractor claiming them in *sources*, and reason."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for path in sorted(unread):
        source = sources.get(path)
        if source is not None and source.extractor_name is not None:
            groups.setdefault((source.extractor_name, source.language, unread[path]), []).append(path)
    return tuple(
        UnreadFiles(extractor, language, reason, tuple(paths))
        for (extractor, language, reason), paths in sorted(groups.items())
    )


def _unread_reasons(entries: Iterable[UnreadFiles]) -> dict[str, str]:
    """Each language of *entries* with why its files were not read.

    Distinct reasons are joined by ``; ``; past :data:`_UNREAD_REASON_LIMIT` of them, the rest are counted
    (``...; and 4 more``), so a tree of many files a parser rejects keeps a one-line coverage reason.
    """
    reasons: dict[str, list[str]] = {}
    for entry in entries:
        known = reasons.setdefault(entry.language, [])
        if entry.reason not in known:
            known.append(entry.reason)
    joined = {}
    for language, known in reasons.items():
        shown = known[:_UNREAD_REASON_LIMIT]
        more = len(known) - len(shown)
        joined[language] = "; ".join(shown) + (f"; and {more} more" if more else "")
    return joined


def _as_last_built(
    location: CacheLocation, sources: Mapping[str, _Source], plugins: PluginSet
) -> tuple[list[FileRecord], tuple[PluginFailure, ...], dict[str, str]]:
    """The records of *sources*, the plugin failures and the unread languages' reasons, as the root's last
    ``unavailable`` build left them.

    A file the build recorded as left uncovered by a plugin module's failed extraction (``plugin_uncovered``
    in ``verdict.json``) is uncovered again while the same module, its file unchanged, still claims it, and
    that module's recorded failure is reported in place of any failure it has now. A module whose file has
    changed since is not held to its old failure: the next build tries its files again.

    A file the build recorded as one its extractor could not read (``unread``) is uncovered again while the
    same extractor still claims it, and its language carries the recorded reason; the next build tries it again.
    """
    records = {path: source.record() for path, source in sources.items()}
    failures = {failure.plugin: failure for failure in plugins.failures()}
    reasons: dict[str, str] = {}
    recorded = read_verdict(location)
    if recorded is not None:
        held = [
            dataclasses.replace(entry, paths=tuple(path for path in entry.paths if _claimed_by(sources, path, entry)))
            for entry in recorded.unread
        ]
        for entry in held:
            for path in entry.paths:
                records[path] = dataclasses.replace(sources[path], extractor=None).record(UNPARSED)
        reasons = _unread_reasons(entry for entry in held if entry.paths)
        recorded_failures = {failure.plugin: failure for failure in recorded.plugin_failures}
        for entry in recorded.plugin_uncovered:
            failure = recorded_failures.get(entry.plugin)
            if failure is None or not entry.sha256 or _file_sha256(failure.path) != entry.sha256:
                continue
            claimed = [
                path
                for path in entry.paths
                if path in sources
                and sources[path].extractor is not None
                and plugins.plugin_of(sources[path].extractor) == entry.plugin
            ]
            for path in claimed:
                # The record a failed extraction leaves (see _extract): no extractor, unparsed.
                records[path] = dataclasses.replace(sources[path], extractor=None).record(UNPARSED)
            if claimed:
                failures[entry.plugin] = failure
    return list(records.values()), tuple(failures[name] for name in sorted(failures)), reasons


def _claimed_by(sources: Mapping[str, _Source], path: str, entry: UnreadFiles) -> bool:
    """Whether *path* is still a source file of *entry*'s language that *entry*'s extractor claims."""
    source = sources.get(path)
    return source is not None and source.extractor_name == entry.extractor and source.language == entry.language


def assess(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
    registry: ExtractorRegistry | None = None,
    last_build: bool = False,
) -> Assessment:
    """*project*'s census of checkout *root* and the state it gives the graph; writes nothing.

    The project's plugins are loaded as a build loads them; ``plugin_failures`` holds those that failed to
    load or register (nothing is extracted, so none fails extracting). Arguments and refusals as :func:`cold_build`.

    With *last_build*, the files the root's last ``unavailable`` build recorded as left uncovered by a failed
    plugin extraction count as uncovered while the same plugin file still claims them, and that plugin's
    recorded failure is reported; the files it recorded as ones their extractor could not read (a grammar
    that would not load) count as uncovered while the same extractor claims them, with the recorded reason.
    So a root whose build either ruled out reads with the state, coverage and reasons that build gave. Only
    the root's ``verdict.json`` is read for it; nothing is extracted.
    """
    location = locate(project, root, kanban_root=kanban_root)
    registry, skipped, plugins = _extractors(location, registry)
    listing = list_files(location.root)
    sources = _read_sources(location.root, listing, registry)
    if last_build:
        records, failures, reasons = _as_last_built(location, sources, plugins)
        census, verdict = _assess(location, listing, records, registry, skipped, reasons)
    else:
        census, verdict = _assess(location, listing, sources, registry, skipped)
        failures = plugins.failures()
    return Assessment(location, listing, census, verdict, failures, plugins)


def _final_census(store: GraphStore, census: Census) -> Census:
    """*census* with the graph's ``test`` node count."""
    functions = sum(1 for node in store.nodes() if node.kind is NodeKind.TEST)
    return dataclasses.replace(census, tests=dataclasses.replace(census.tests, functions=functions))


# -- index.tsv ---------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class IndexEntry:
    """One ``roots/index.tsv`` line: a root's cache directory name, path, commit and last build time."""

    root_hash: str
    root: str
    commit: str
    built_at: str


_TSV_ESCAPES = {"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"}
_TSV_UNESCAPE_RE = re.compile(r"\\(.)")
_TSV_UNESCAPES = {"\\": "\\", "t": "\t", "n": "\n", "r": "\r"}


def _tsv_field(value: str) -> str:
    return "".join(_TSV_ESCAPES.get(char, char) for char in value)


def _tsv_value(field: str) -> str:
    return _TSV_UNESCAPE_RE.sub(lambda match: _TSV_UNESCAPES.get(match.group(1), match.group(1)), field.strip())


def read_index(index_path: str | os.PathLike[str]) -> list[IndexEntry]:
    """The entries of a ``roots/index.tsv``; a missing file has none.

    The header, blank lines, ``#`` comments and lines with fewer than four
    fields are skipped; surrounding blanks around a field are ignored.
    """
    path = pathlib.Path(index_path)
    if not path.is_file():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split("\t")
        if len(fields) < len(_INDEX_HEADER) or line.lstrip().startswith("#"):
            continue
        values = [_tsv_value(field) for field in fields[: len(_INDEX_HEADER)]]
        if values[0] == _INDEX_HEADER[0] or not values[0]:
            continue
        entries.append(IndexEntry(*values))
    return entries


#: Suffix of the lock file beside ``roots/index.tsv`` (``roots/index.tsv.lock``) that every
#: read-change-write of the index holds; readers take no lock, the atomic rename keeps each read whole.
INDEX_LOCK_SUFFIX = ".lock"


def _index_lock(index_path: pathlib.Path, op: str) -> contextlib.AbstractContextManager[None]:
    """The exclusive lock one read-change-write of *index_path* holds, waiting for it, until its rename is done."""
    return serialized_update(
        index_path.with_name(index_path.name + INDEX_LOCK_SUFFIX),
        holder="codegraph.builder",
        op=op,
        task=os.environ.get("PGAI_TASK_ID") or "none",
    )


def _record_in_index(location: CacheLocation, commit: str, built_at: str) -> None:
    """Write *location*'s line into ``roots/index.tsv``, replacing the root's earlier line."""
    with _index_lock(location.index_path, "record"):
        entries = [entry for entry in read_index(location.index_path) if entry.root_hash != location.root_hash]
        entries.append(IndexEntry(location.root_hash, str(location.root), commit, built_at))
        _write_index(location.index_path, entries)


def _drop_from_index(location: CacheLocation) -> None:
    """Remove *location*'s line from ``roots/index.tsv``, if it has one."""
    _drop_hashes_from_index(location.index_path, {location.root_hash})


def _drop_hashes_from_index(index_path: pathlib.Path, hashes: set[str]) -> None:
    """Remove every ``roots/index.tsv`` line whose root hash is in *hashes*; the file is rewritten only if one goes.

    A missing index has no line to drop, so nothing is locked or created for it.
    """
    if not index_path.is_file():
        return
    with _index_lock(index_path, "drop"):
        entries = read_index(index_path)
        kept = [entry for entry in entries if entry.root_hash not in hashes]
        if len(kept) != len(entries):
            _write_index(index_path, kept)


def _write_index(index_path: pathlib.Path, entries: Iterable[IndexEntry]) -> None:
    """Replace *index_path* with *entries* by an atomic rename; the caller holds :func:`_index_lock`."""
    lines = ["\t".join(_INDEX_HEADER)]
    lines += ["\t".join(_tsv_field(value) for value in dataclasses.astuple(entry)) for entry in entries]
    atomic_write(index_path, "\n".join(lines) + "\n", prefix=".index_tsv_tmp_", preserve_mode=True)


# -- verdict.json --------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class PluginUncoveredFiles:
    """The files one project plugin module claimed but left uncovered in a build, its extraction having failed.

    ``plugin`` is the module's name, ``sha256`` the sha256 of its file as the build ran it (empty when the
    file could not be read), and ``paths`` the root-relative files it left uncovered, sorted.
    """

    plugin: str
    sha256: str
    paths: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """``{"plugin", "sha256", "paths"}``."""
        return {"plugin": self.plugin, "sha256": self.sha256, "paths": list(self.paths)}


def _plugin_uncovered_from_json(value: object) -> tuple[PluginUncoveredFiles, ...]:
    """*value*, a list of :meth:`PluginUncoveredFiles.to_dict` mappings; an entry of another shape is skipped."""
    if not isinstance(value, list):
        return ()
    entries = []
    for entry in value:
        if isinstance(entry, Mapping) and entry.get("plugin") and isinstance(entry.get("paths"), list):
            paths = tuple(str(path) for path in entry["paths"])
            entries.append(PluginUncoveredFiles(str(entry["plugin"]), str(entry.get("sha256", "")), paths))
    return tuple(entries)


@dataclasses.dataclass(frozen=True)
class UnreadFiles:
    """The files one extractor claimed but could not read at all in a build, and why.

    ``extractor`` is the claiming extractor's name, ``language`` the files' language, ``reason`` the
    result's ``uncovered_reason`` (``go grammar could not be loaded: ...``), and ``paths`` the root-relative
    files, sorted.
    """

    extractor: str
    language: str
    reason: str
    paths: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """``{"extractor", "language", "reason", "paths"}``."""
        return {
            "extractor": self.extractor,
            "language": self.language,
            "reason": self.reason,
            "paths": list(self.paths),
        }


def _unread_from_json(value: object) -> tuple[UnreadFiles, ...]:
    """*value*, a list of :meth:`UnreadFiles.to_dict` mappings; an entry of another shape is skipped."""
    if not isinstance(value, list):
        return ()
    entries = []
    for entry in value:
        if not (isinstance(entry, Mapping) and isinstance(entry.get("paths"), list)):
            continue
        fields = [str(entry.get(key) or "") for key in ("extractor", "language", "reason")]
        if all(fields):
            entries.append(UnreadFiles(*fields, tuple(str(path) for path in entry["paths"])))
    return tuple(entries)


def read_unread(store: GraphStore) -> tuple[UnreadFiles, ...]:
    """The files *store*'s last build or refresh could not read at all, and why; none when it recorded none."""
    try:
        return _unread_from_json(json.loads(store.get_meta(META_UNREAD) or "null"))
    except ValueError:
        return ()


@dataclasses.dataclass(frozen=True)
class RecordedVerdict:
    """What the last ``unavailable`` build of a root recorded in its ``verdict.json``.

    ``census`` is the census the build took before it stopped (``tests.functions``
    is zero: no ``test`` node was counted); ``verdict`` the state it decided;
    ``plugin_failures`` the project plugin modules that failed in that build;
    ``plugin_uncovered`` the files each plugin module whose extraction failed
    left uncovered (:class:`PluginUncoveredFiles`); ``unread`` the files an
    extractor could not read at all, with why (:class:`UnreadFiles`). The
    last two are what :func:`assess` reads back with ``last_build``.
    """

    root: str
    commit: str
    recorded_at: str
    verdict: StateVerdict
    census: Census
    plugin_failures: tuple[PluginFailure, ...] = ()
    plugin_uncovered: tuple[PluginUncoveredFiles, ...] = ()
    unread: tuple[UnreadFiles, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """The record as ``verdict.json`` holds it."""
        return {
            "root": self.root,
            "commit": self.commit,
            "recorded_at": self.recorded_at,
            "state": self.verdict.to_dict(),
            "census": self.census.to_dict(),
            "plugin_failures": [failure.to_dict() for failure in self.plugin_failures],
            "plugin_uncovered": [entry.to_dict() for entry in self.plugin_uncovered],
            "unread": [entry.to_dict() for entry in self.unread],
        }


def _verdict_from_file(path: pathlib.Path) -> RecordedVerdict | None:
    """The record at *path*; None when it is missing, unreadable or not a record this module wrote."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("state"), dict):
            return None
        census = data.get("census")
        return RecordedVerdict(
            root=str(data.get("root", "")),
            commit=str(data.get("commit", "")),
            recorded_at=str(data.get("recorded_at", "")),
            verdict=StateVerdict.from_dict(data["state"]),
            census=Census.from_dict(census if isinstance(census, dict) else {}),
            plugin_failures=failures_from_json(data.get("plugin_failures")),
            plugin_uncovered=_plugin_uncovered_from_json(data.get("plugin_uncovered")),
            unread=_unread_from_json(data.get("unread")),
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def read_verdict(location: CacheLocation) -> RecordedVerdict | None:
    """What the last ``unavailable`` build of *location*'s root recorded; None when nothing is recorded.

    Reads the one file in the cache; never the checkout root. A record that is
    unreadable or malformed reads as no record.
    """
    return _verdict_from_file(location.verdict_path)


def _record_verdict(
    location: CacheLocation,
    listing: Listing,
    census: Census,
    verdict: StateVerdict,
    plugin_failures: tuple[PluginFailure, ...] = (),
    plugin_uncovered: tuple[PluginUncoveredFiles, ...] = (),
    unread: tuple[UnreadFiles, ...] = (),
) -> str:
    """Write the root's ``verdict.json`` for an ``unavailable`` build; ``""``, or why it could not be written.

    A record that cannot be written never fails the build: the root then reads as never built.
    """
    record = RecordedVerdict(
        str(location.root), listing.commit, utc_now_iso(), verdict, census, plugin_failures, plugin_uncovered, unread
    )
    text = json.dumps(record.to_dict(), indent=2, sort_keys=True) + "\n"
    try:
        location.graph_dir.mkdir(parents=True, exist_ok=True)
        atomic_write(location.verdict_path, text, prefix=".verdict_json_tmp_")
    except OSError as exc:
        return f"the verdict could not be recorded in {location.verdict_path}: {exc}"
    return ""


# -- entry points ------------------------------------------------------------


def build_writer_running(pid: int) -> bool:
    """Whether process *pid* is a running code-graph build: it exists and its command line names the code graph.

    The command line is read from ``/proc/<pid>/cmdline`` and must hold ``codegraph`` or ``code-graph``, so a pid
    the kernel has handed to an unrelated process is not a build. This process is always a build. A process that
    exists but cannot be inspected (another user's, or no ``/proc``) counts as a build, so a scratch file that may
    be in use is never taken for litter.
    """
    if pid == os.getpid():
        return True
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        pass
    try:
        command = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        # Gone since the signal check; with no /proc at all the process cannot be told apart, so it counts.
        return not pathlib.Path("/proc/self").exists()
    except OSError:
        return True
    return any(marker in command for marker in _BUILD_COMMAND_MARKERS)


def _building_files(graph_dir: pathlib.Path) -> list[tuple[pathlib.Path, int]]:
    """Every ``graph.sqlite.building-<pid>`` file in *graph_dir*, its SQLite journal included, with its pid."""
    if not graph_dir.is_dir():
        return []
    found = []
    for entry in sorted(graph_dir.glob(f"{BUILDING_PREFIX}*")):
        match = _BUILDING_RE.match(entry.name)
        if match and entry.is_file():
            found.append((entry, int(match.group(1))))
    return found


def live_build(graph_dir: str | os.PathLike[str]) -> pathlib.Path | None:
    """The first scratch file in *graph_dir* a running code-graph build is writing (:func:`build_writer_running`)."""
    for entry, pid in _building_files(pathlib.Path(graph_dir)):
        if pid != os.getpid() and build_writer_running(pid):
            return entry
    return None


def clear_stale_builds(graph_dir: str | os.PathLike[str]) -> tuple[str, ...]:
    """Remove each scratch file in *graph_dir* whose writer is not a running code-graph build; the names removed.

    A file a running build writes is kept, and so is this process's own (the build that owns it removes it).
    ``graph.sqlite`` and anything else in the directory are never touched; a file that cannot be removed is kept.
    """
    removed = []
    for entry, pid in _building_files(pathlib.Path(graph_dir)):
        if build_writer_running(pid):
            continue
        try:
            entry.unlink()
        except OSError:
            continue
        removed.append(entry.name)
    return tuple(removed)


def _remove_graph(graph_dir: pathlib.Path) -> None:
    """Delete the root's graph and any SQLite journal or build file left beside it."""
    if not graph_dir.is_dir():
        return
    for entry in graph_dir.iterdir():
        if entry.name.startswith(GRAPH_FILE) and entry.is_file():
            entry.unlink()


def _remove_graph_companions(graph_path: pathlib.Path) -> None:
    """Delete the SQLite journal files of the graph at *graph_path*, so none is read against a graph renamed in."""
    for suffix in _GRAPH_COMPANIONS:
        graph_path.with_name(graph_path.name + suffix).unlink(missing_ok=True)


def _sync_file(path: pathlib.Path) -> None:
    """Flush *path*'s content to disk: a store built without per-transaction syncs, before it is renamed in."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _refresh_copy(graph_path: pathlib.Path, building: pathlib.Path) -> GraphStore | None:
    """A scratch copy of the graph at *graph_path*, written to *building* and opened for a refresh.

    None when *graph_path* is not a readable store of the current schema version; the refresh then makes a cold build.
    The original is opened through :class:`GraphStore` first, which checks its schema and rolls back
    a journal an interrupted writer left, so the copy is a consistent graph.
    """
    try:
        with GraphStore(graph_path):
            pass
        with (
            contextlib.closing(sqlite3.connect(graph_path)) as source,
            contextlib.closing(sqlite3.connect(building)) as target,
        ):
            source.backup(target)
        return GraphStore(building, durable=False)
    except (StoreSchemaError, sqlite3.DatabaseError):
        building.unlink(missing_ok=True)
        return None


def _build(
    mode: str,
    project: str,
    root: str | os.PathLike[str] | None,
    kanban_root: str | os.PathLike[str] | None,
    registry: ExtractorRegistry | None,
) -> BuildResult:
    started = time.monotonic()
    location = locate(project, root, kanban_root=kanban_root)
    registry, skipped, plugins = _extractors(location, registry)
    listing = list_files(location.root)
    sources = _read_sources(location.root, listing, registry)
    census, verdict = _assess(location, listing, sources, registry, skipped)
    if verdict.state is GraphState.UNAVAILABLE:
        return _unavailable(mode, location, listing, sources, census, verdict, skipped, started, plugins.failures())
    # A rebuild keeps the graph in place until its own is complete, as every build does: stopped part-way, the
    # previous graph still answers.
    clear_stale_builds(location.graph_dir)
    location.graph_dir.mkdir(parents=True, exist_ok=True)
    building = location.graph_dir / f"{BUILDING_PREFIX}{os.getpid()}"
    building.unlink(missing_ok=True)
    store: GraphStore | None = None
    if mode == "refresh" and location.graph_path.is_file():
        store = _refresh_copy(location.graph_path, building)
    if store is None:
        if mode == "refresh":
            mode = "cold"
        store = GraphStore(building, durable=False)
    now = utc_now_iso()
    try:
        fingerprints = _extractor_fingerprints(registry, plugins, plugin_dir(location.project_root))
        partly_read_before = read_partly_read(store)
        changes = _update(store, listing, sources, plugins, fingerprints)
        uncovered: tuple[PluginUncoveredFiles, ...] = ()
        unread = _unread_files(sources, changes.unread)
        if plugins.extract_failed or unread:
            # A plugin's failed files, and the files an extractor could not read, are uncovered after all: take
            # the census and the state again from the records as extracted, each unread language carrying why.
            # Should that rule the graph out, it is not offered, and the verdict records which files were left
            # uncovered so status reads the same state without a graph.
            records = store.files()
            census, verdict = _assess(location, listing, records, registry, skipped, _unread_reasons(unread))
            if plugins.extract_failed:
                uncovered = _plugin_uncovered(sources, records, plugins)
        if verdict.state is GraphState.UNAVAILABLE:
            store.close()
            building.unlink(missing_ok=True)
            return _unavailable(
                mode,
                location,
                listing,
                sources,
                census,
                verdict,
                skipped,
                started,
                plugins.failures(),
                uncovered,
                unread,
            )
        store.set_ranks(rank(store.qualified_names(), store.links()))
        census = _final_census(store, census)
        docs, doc_warnings = _index_docs(store, location, listing)
        for warning in doc_warnings:
            print(warning, file=sys.stderr)
        if mode != "refresh":
            store.set_meta(META_BUILT_AT, now)
            store.set_meta(META_COLD_BUILD_SECONDS, f"{time.monotonic() - started:.3f}")
        for key, value in (
            (META_ROOT, str(location.root)),
            (META_COMMIT, listing.commit),
            (META_LISTING, listing.method),
            (META_UPDATED_AT, now),
            (META_EXTRACTORS_SKIPPED, json.dumps(skipped, sort_keys=True)),
            (META_PLUGIN_FAILURES, json.dumps([failure.to_dict() for failure in plugins.failures()])),
            (META_CENSUS, json.dumps(census.to_dict(), sort_keys=True)),
            (META_STATE, json.dumps(verdict.to_dict(), sort_keys=True)),
            (META_DOCS, json.dumps(docs.to_dict(), sort_keys=True)),
            (META_UNREAD, json.dumps([entry.to_dict() for entry in unread])),
            (META_UNREAD_DIRECTORIES, json.dumps([entry.to_dict() for entry in listing.directories])),
            (
                META_PARTLY_READ,
                json.dumps(
                    partly_read_after(
                        partly_read_before, changes.partly_read, set(sources) - set(changes.extracted)
                    )
                ),
            ),
        ):
            store.set_meta(key, value)
        counts = store.counts()
    except BaseException:
        store.close()
        building.unlink(missing_ok=True)
        raise
    store.close()
    _sync_file(building)
    if mode == "rebuild":
        _remove_graph_companions(location.graph_path)
    os.replace(building, location.graph_path)
    location.verdict_path.unlink(missing_ok=True)
    _record_in_index(location, listing.commit, now)
    return BuildResult(
        mode=mode,
        project=project,
        root=str(location.root),
        graph=str(location.graph_path),
        listing=listing.method,
        commit=listing.commit,
        built_at=now,
        files=counts["files"],
        nodes=counts["nodes"],
        edges=counts["edges"],
        extracted=tuple(changes.extracted),
        added=tuple(changes.added),
        changed=tuple(changes.changed),
        removed=tuple(changes.removed),
        seconds=round(time.monotonic() - started, 3),
        verdict=verdict,
        census=census,
        extractors_skipped=skipped,
        diagnostics=(*changes.diagnostics, *doc_warnings),
        plugin_failures=plugins.failures(),
    )


def _unavailable(
    mode: str,
    location: CacheLocation,
    listing: Listing,
    sources: Mapping[str, _Source],
    census: Census,
    verdict: StateVerdict,
    skipped: Mapping[str, str],
    started: float,
    plugin_failures: tuple[PluginFailure, ...] = (),
    plugin_uncovered: tuple[PluginUncoveredFiles, ...] = (),
    unread: tuple[UnreadFiles, ...] = (),
) -> BuildResult:
    """Build nothing for an ``unavailable`` state: delete any earlier graph of the root and its index line,
    and record the verdict, the census, the plugin failures, the files they left uncovered and the files no
    extractor could read in the root's ``verdict.json``."""
    removed: tuple[str, ...] = ()
    if location.graph_path.is_file():
        try:
            with GraphStore(location.graph_path) as old:
                removed = tuple(record.path for record in old.files())
        except (StoreSchemaError, OSError, sqlite3.Error):
            removed = ()
    _remove_graph(location.graph_dir)
    _drop_from_index(location)
    unrecorded = _record_verdict(location, listing, census, verdict, plugin_failures, plugin_uncovered, unread)
    return BuildResult(
        mode=mode,
        project=location.project,
        root=str(location.root),
        graph="",
        listing=listing.method,
        commit=listing.commit,
        built_at="",
        files=len(sources),
        nodes=0,
        edges=0,
        extracted=(),
        added=(),
        changed=(),
        removed=removed,
        seconds=round(time.monotonic() - started, 3),
        verdict=verdict,
        census=census,
        extractors_skipped=skipped,
        diagnostics=(*listing.notes, unrecorded) if unrecorded else listing.notes,
        plugin_failures=plugin_failures,
    )


def cold_build(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
    registry: ExtractorRegistry | None = None,
) -> BuildResult:
    """Build *project*'s graph of checkout *root* from nothing and put it in place of any earlier one.

    *root* defaults to the project's ``[project] dev_tree_path``; *kanban_root*
    to ``KANBAN_ROOT``, else ``PGAI_AGENT_KANBAN_ROOT_PATH``. *registry*
    defaults to the shared registry with every extractor module loaded, plus
    the project's plugins (see "Project plugins" above); a registry passed in
    is used as it is, with no plugin.

    The graph state is decided first (see "Census and state" above); an
    ``unavailable`` state builds nothing and the result says why.

    Raises:
        BuildRefused: see :func:`locate`; nothing has been written.
    """
    return _build("cold", project, root, kanban_root, registry)


def refresh(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
    registry: ExtractorRegistry | None = None,
) -> BuildResult:
    """Bring the graph of *root* in step with the checkout, re-extracting only what changed.

    A root with no graph, or one this module cannot read, gets a cold build
    (the result's ``mode`` says ``cold``). Arguments and refusals as :func:`cold_build`.
    """
    return _build("refresh", project, root, kanban_root, registry)


def rebuild(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
    registry: ExtractorRegistry | None = None,
) -> BuildResult:
    """Build the graph of *root* again from nothing and put it in place of the earlier one and its journal files.

    The earlier graph stays whole until the new one is complete, so a rebuild stopped part-way leaves it answering.
    Arguments and refusals as :func:`cold_build`.
    """
    return _build("rebuild", project, root, kanban_root, registry)


# -- removing root caches ----------------------------------------------------

# A root's cache directory name; anything else under ``roots/`` is never removed.
_ROOT_HASH_RE = re.compile(rf"[0-9a-f]{{{_ROOT_HASH_CHARS}}}")


@dataclasses.dataclass(frozen=True)
class CacheRemoval:
    """One root cache taken out of a project's ``codegraph/roots/``: its directory and its ``index.tsv`` line.

    ``root`` is the root the index recorded (the path asked for when the index had no line). ``error`` is
    empty when the cache is gone, or under a dry run would go; otherwise it says why the directory could
    not be removed, and the index line is kept so a later sweep tries again.
    """

    project: str
    root_hash: str
    root: str
    graph_dir: str
    error: str = ""

    @property
    def removed(self) -> bool:
        """True when the cache is gone (under a dry run: would go)."""
        return not self.error

    def line(self) -> str:
        """One line for a log: ``<graph dir> (project <name>, root <path>)``, the root escaped as in index.tsv."""
        return f"{self.graph_dir} (project {self.project}, root {_tsv_field(self.root)})"


def _roots_dir(project: str, kanban: pathlib.Path) -> pathlib.Path:
    """``<kanban root>/projects/<project>/codegraph/roots``; refused for a malformed project name."""
    if not _PROJECT_NAME_RE.fullmatch(project or ""):
        projects_dir = kanban / "projects"
        _refuse(
            "codegraph_build.project_invalid",
            f"{project!r} is not a project name: lower-case letters, digits and '-', starting with a letter or digit",
            f"ls {shlex.quote(str(projects_dir))}",
        )
    return kanban.joinpath("projects", project, *_CACHE_PARTS)


def _remove_cache_dir(roots_dir: pathlib.Path, digest: str) -> None:
    """Delete ``roots/<digest>``, whatever it holds; a symlink there is unlinked, never followed."""
    if not _ROOT_HASH_RE.fullmatch(digest):
        raise ValueError(f"{digest!r} is not a root cache directory name")
    path = roots_dir / digest
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _remove_caches(
    project: str, roots_dir: pathlib.Path, targets: Mapping[str, str], *, dry_run: bool
) -> tuple[CacheRemoval, ...]:
    """Remove each ``root hash -> root`` in *targets*: the directory, then (for those removed) the index lines."""
    removals = []
    for digest, root in sorted(targets.items()):
        error = ""
        if not dry_run:
            try:
                _remove_cache_dir(roots_dir, digest)
            except (OSError, ValueError) as exc:
                error = str(exc) or type(exc).__name__
        removals.append(CacheRemoval(project, digest, root, str(roots_dir / digest), error))
    gone = {removal.root_hash for removal in removals if removal.removed}
    if gone and not dry_run:
        _drop_hashes_from_index(roots_dir / INDEX_FILE, gone)
    return tuple(removals)


def _project_names(kanban: pathlib.Path) -> list[str]:
    """Every project directory under ``<kanban root>/projects`` with a well-formed name."""
    projects_dir = kanban / "projects"
    if not projects_dir.is_dir():
        return []
    return sorted(
        path.name for path in projects_dir.iterdir() if path.is_dir() and _PROJECT_NAME_RE.fullmatch(path.name)
    )


def remove_root(
    root: str | os.PathLike[str],
    *,
    project: str | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> tuple[CacheRemoval, ...]:
    """Remove the cache of checkout *root*: its ``roots/<root-hash>/`` directory and its ``index.tsv`` line.

    The root need not exist any more; this is what a worktree's teardown calls once the worktree is gone.
    It is named by its path as given and as resolved, and by any index line recording either. Only
    *project*'s cache is touched, or, with no project, every project's. Other roots' directories and lines
    are left as they are. A root with no cache removes nothing and returns no removal.

    Raises:
        BuildRefused: *project* is malformed; nothing has been removed.
        RuntimeError: no kanban root was given and none is set in the environment.
    """
    kanban = _kanban_root(kanban_root)
    path = pathlib.Path(root).expanduser()
    names = {os.path.abspath(path), str(path.resolve())}
    removals: list[CacheRemoval] = []
    for name in [project] if project is not None else _project_names(kanban):
        roots_dir = _roots_dir(name, kanban)
        if not roots_dir.is_dir():
            continue
        recorded = {entry.root_hash: entry.root for entry in read_index(roots_dir / INDEX_FILE) if entry.root in names}
        targets = {digest: root_path for digest, root_path in recorded.items() if _ROOT_HASH_RE.fullmatch(digest)}
        for name_path in sorted(names):
            digest = root_hash(name_path)
            if digest not in targets and os.path.lexists(roots_dir / digest):
                targets[digest] = name_path
        removals += _remove_caches(name, roots_dir, targets, dry_run=False)
    return tuple(removals)


def sweep_missing_roots(
    project: str,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
    dry_run: bool = False,
) -> tuple[CacheRemoval, ...]:
    """Remove every cache of *project* whose root, as ``roots/index.tsv`` records it, no longer exists.

    A line whose root is an absolute path that does not exist loses its directory and its line; so does a
    directory no line names whose ``verdict.json`` records such a root. A root that exists keeps its cache,
    the dev tree's own included; so does a line whose root is not an absolute path, and a directory that
    neither a line nor a record names. Under *dry_run* nothing is deleted and the removals that would be
    made are returned.

    Raises:
        BuildRefused: *project* is malformed; nothing has been removed.
        RuntimeError: no kanban root was given and none is set in the environment.
    """
    kanban = _kanban_root(kanban_root)
    roots_dir = _roots_dir(project, kanban)
    entries = read_index(roots_dir / INDEX_FILE)
    recorded = {entry.root_hash: entry.root for entry in entries}
    if roots_dir.is_dir():
        for path in roots_dir.iterdir():
            if path.name not in recorded and _ROOT_HASH_RE.fullmatch(path.name) and path.is_dir():
                record = _verdict_from_file(path / VERDICT_FILE)
                if record is not None:
                    recorded[path.name] = record.root
    targets = {
        digest: root
        for digest, root in recorded.items()
        if _ROOT_HASH_RE.fullmatch(digest) and os.path.isabs(root) and not os.path.exists(root)
    }
    return _remove_caches(project, roots_dir, targets, dry_run=dry_run)


# -- the command line ----------------------------------------------------------

_PROG = "python3 -m pgai_agent_kanban.codegraph.builder"
_EXAMPLE_PROJECT = "pgai-agent-kanban"


def _print_removals(removals: Sequence[CacheRemoval]) -> int:
    """One stdout line per cache removed (or that would be), one stderr line per failure; 1 when any failed."""
    for removal in removals:
        if removal.removed:
            print(removal.line())
        else:
            print(f"could not remove {removal.line()}: {removal.error}", file=sys.stderr)
    return 1 if any(not removal.removed for removal in removals) else 0


def _cmd_remove_root(args: argparse.Namespace) -> int:
    return _print_removals(remove_root(args.root, project=args.project or None, kanban_root=args.kanban_root))


def _cmd_sweep(args: argparse.Namespace) -> int:
    return _print_removals(sweep_missing_roots(args.project, kanban_root=args.kanban_root, dry_run=args.dry_run))


def _cmd_locate(args: argparse.Namespace) -> int:
    print(locate(args.project, args.root or None, kanban_root=args.kanban_root).graph_dir)
    return 0


def _cli_example(args: argparse.Namespace) -> list[str]:
    """The command line *args* came from, with an example kanban root: what a refusal's remedy reruns."""
    words = [args.subcommand, "--kanban-root", str(pathlib.Path.home() / "pgai_agent_kanban")]
    if getattr(args, "root", None):
        words += ["--root", args.root]
    if args.project or args.subcommand in {"sweep", "locate"}:
        words += ["--project", args.project or _EXAMPLE_PROJECT]
    return words


def _cli_refused(handler: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """*handler*, with a refusal printed on stderr as the error contract and ended with exit 2."""

    def run(args: argparse.Namespace) -> int:
        try:
            args.kanban_root = _kanban_root(args.kanban_root)
        except RuntimeError as exc:
            error, message = "codegraph_build.kanban_root_unset", f"no kanban root is set in the environment ({exc})"
            remedy = module_file_command(pathlib.Path(__file__).resolve(), *_cli_example(args))
        else:
            try:
                return handler(args)
            except BuildRefused as refusal:
                error, message, remedy = refusal.error, refusal.message, refusal.remedy
        # BLOCK-WORTHY: removes and prints nothing. A malformed project or no kanban root leaves
        # no cache directory this command could be sure it was asked to delete or to name.
        # CENSUS-ANCHOR: codegraph-builder-02
        emit_error_contract(error, message, remedy)
        return 2

    return run


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description="Locate or remove code-graph root caches in a project's codegraph/roots/: the directory and "
        "the index.tsv line of each.",
        epilog=(
            "stdout: locate prints the cache directory of the root, which need not exist yet. remove-root and "
            "sweep print one line per cache removed (under --dry-run, per cache that would be): "
            "'<cache dir> (project <name>, root <path>)'. stderr: one line per cache that could not be removed.\n"
            "exit codes: 0 done (nothing to remove included), 1 a cache could not be removed, "
            "2 a malformed project, no kanban root, or a root locate refuses.\n"
            f"Example: {_PROG} sweep --project {_EXAMPLE_PROJECT} --dry-run"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subcommands = parser.add_subparsers(dest="subcommand", metavar="SUBCOMMAND", required=True)
    kanban_help = "the kanban root (default: KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH)"

    locate_cmd = subcommands.add_parser(
        "locate",
        help="print the cache directory of one checkout root; writes nothing",
        description="Print the cache directory of one checkout root, which need not exist yet; writes nothing.",
    )
    locate_cmd.add_argument("--project", required=True, metavar="NAME", help="the kanban project the cache is under")
    locate_cmd.add_argument(
        "--root", metavar="PATH", help="the checkout root (default: the project's [project] dev_tree_path)"
    )
    locate_cmd.add_argument("--kanban-root", metavar="PATH", help=kanban_help)
    locate_cmd.set_defaults(func=_cli_refused(_cmd_locate))

    remove = subcommands.add_parser(
        "remove-root",
        help="remove the cache of one checkout root, which need not exist any more",
        description="Remove the cache of one checkout root, which need not exist any more.",
    )
    remove.add_argument("--root", required=True, metavar="PATH", help="the checkout root whose cache goes")
    remove.add_argument("--project", metavar="NAME", help="only this project's cache (default: every project's)")
    remove.add_argument("--kanban-root", metavar="PATH", help=kanban_help)
    remove.set_defaults(func=_cli_refused(_cmd_remove_root))

    sweep = subcommands.add_parser(
        "sweep",
        help="remove every cache whose recorded root no longer exists",
        description="Remove every cache of the project whose root, as index.tsv records it, no longer exists.",
    )
    sweep.add_argument("--project", required=True, metavar="NAME", help="the kanban project whose caches to sweep")
    sweep.add_argument("--kanban-root", metavar="PATH", help=kanban_help)
    sweep.add_argument("--dry-run", action="store_true", help="delete nothing; print the caches that would go")
    sweep.set_defaults(func=_cli_refused(_cmd_sweep))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry: see ``--help``."""
    args = _build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
