"""
docs_for.py — which docs mention a definition, a file or a change, and which paths docs name that no file has.

Four forms, one function each, every one returning a plain JSON-ready dict in
the result envelope every :mod:`.query` question uses, answered from the doc
tables the build's doc pass wrote (:mod:`.doclinks`):

``docs_for_symbol(project, symbol)``     the mentions of every definition whose name or qualified name is *symbol*.
``docs_for_file(project, path)``         the mentions of the file's own node and of every definition in it.
``docs_for_changes(project, changed)``   the mentions of every changed symbol and changed file, and the
                                         unresolved mentions of a path the change deleted.
``docs_for_unresolved(project)``         every unresolved mention in the root.

:func:`docs_for` picks one form by its arguments; it is what the subcommand
and the REST route call, so the two return the same result.

Reading, never writing
----------------------
Nothing here builds, refreshes or writes anything. The graph is opened
through :mod:`.query`, so the state, coverage and refusals are the
questions' own. The change is read as :func:`.impact.impact` reads it: the
given changed files, else the files git reports against *base* or the default
base (:mod:`.changes`); the changed symbols are impact's changed symbols. A
rename reads as a deletion of the old path and an addition of the new.

The change form
---------------
Its mentions are those of every changed symbol (any definition whose span a
changed range touches, every definition of a file changed whole) and of every
changed file's own ``module``, ``script`` or ``file`` node. Its unresolved
mentions are those whose path as written equals a path the change deleted, or
ends that path at a directory boundary (``scripts/gone.sh`` for a deleted
``team/scripts/gone.sh``). A path the change deleted is one git reports as
deleted, or a given changed file the graph does not hold and the root no
longer has.

Outcomes
--------
``answered``     the doc tables answered; ``mentions`` and ``unresolved`` may be empty.
``not_indexed``  the symbol is defined in no indexed file, or the file is not one the graph reads.
``unavailable``  the graph is not offered for this project, or its docs are not indexed:
                 ``reason`` names the docs state (``off``, with ``doc_links = false``, or
                 ``not indexed`` with why) and ``remedy`` the refresh when one would index them.
``not_built``    no readable graph exists for the root yet; ``remedy`` names the build.

The change and unresolved forms never answer ``not_indexed``.

Result fields
-------------
The common fields of every :mod:`.query` result (``question`` is
``docs-for``, ``subject`` the symbol, the path, the changed paths joined by
``", "`` or empty, ``depth`` ``None``), plus, in this order:

``form``           ``symbol``, ``file``, ``for-changes`` or ``unresolved``.
``matches``        the definitions whose mentions were looked for, as :mod:`.query` hits, by file
                   and line (for a symbol not indexed, the external names it matches).
``mentions``       one per mention, in the doc tables' order (doc, line, token, then the definition):
                   ``doc`` (the doc's path), ``line``, ``token`` (as written) and ``target``, the
                   definition named, as a hit (``kind``, ``name``, ``qualified_name``, ``file``,
                   ``line``, ``line_end``, ``language``, ``confidence``).
``unresolved``     one per unresolved mention, by doc, line and path: ``doc``, ``line``, ``path``
                   (as written).
``changed_files``  the change form's changed files, exactly as :func:`.impact.impact` lists them;
                   empty in the other forms.
``base``           the base the change was read against, as impact's ``base``; ``None`` for a given
                   list and in the other forms.
``suggestions``    for a symbol not indexed, similar definition names; else empty.
``docs``           the docs state and the doc tables' counts, the object :func:`.query.status`
                   reports: ``state``, ``reason``, ``files``, ``skipped``, ``mentions``, ``unresolved``.

Public API
----------
``docs_for(project, symbol=None, *, file=None, for_changes=False, changed=None, base=None, unresolved=False)``
``docs_for_symbol``, ``docs_for_file``, ``docs_for_changes``, ``docs_for_unresolved``
``QUESTION``, ``Form``

Every function takes ``root`` and ``kanban_root`` as every :mod:`.query`
question does and raises :class:`~.builder.BuildRefused` as they do (and, for
the change form read from git, the :mod:`.changes` refusals :func:`.impact.impact`
raises, phrased for docs-for and remedied with ``docs-for --for-changes``). ``ValueError``
is raised for a blank symbol or path, a malformed changed file, or
:func:`docs_for` arguments that name no form or more than one.
"""

from __future__ import annotations

import enum
import os
from collections.abc import Iterable
from typing import Any

from pgai_agent_kanban.codegraph import builder, impact, query
from pgai_agent_kanban.codegraph import changes as git_changes
from pgai_agent_kanban.codegraph.model import DocMention, Node, NodeKind, UnresolvedMention

__all__ = [
    "QUESTION",
    "Form",
    "docs_for",
    "docs_for_changes",
    "docs_for_file",
    "docs_for_symbol",
    "docs_for_unresolved",
]


class _Question(enum.StrEnum):
    """The question name a docs-for result carries, in the form :mod:`.query`'s envelope reads."""

    DOCS_FOR = "docs-for"


#: The ``question`` field of every docs-for result.
QUESTION = _Question.DOCS_FOR.value


class Form(enum.StrEnum):
    """The four forms of the question, as a result's ``form`` names them."""

    SYMBOL = "symbol"
    FILE = "file"
    FOR_CHANGES = "for-changes"
    UNRESOLVED = "unresolved"


# The subcommand and form flag a refusal to read the change from git names and reruns (:mod:`.changes`).
_CHANGES_ASKING = (QUESTION, f"--{Form.FOR_CHANGES.value}")

# A definition as a doc mention names it: qualified name, file, first line.
type _Identity = tuple[str, str, int]


def _identity(node: Node) -> _Identity:
    return (node.qualified_name, node.file, node.line_start)


def _target(mention: DocMention) -> _Identity:
    return (mention.target, mention.target_file, mention.target_line)


# -- the result ------------------------------------------------------------------


def _result(
    graph: query._Graph,
    form: Form,
    subject: str,
    outcome: query.Outcome,
    reason: str,
    remedy: str = "",
    *,
    matches: Iterable[Node] = (),
    mentions: list[dict[str, Any]] | None = None,
    unresolved: Iterable[UnresolvedMention] = (),
    changed_files: list[dict[str, Any]] | None = None,
    base: dict[str, str] | None = None,
    suggestions: list[str] | None = None,
    docs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A docs-for result: the envelope, then the fields the module docstring lists, in its order.

    *docs* is the ``docs`` object; by default what the graph's last doc pass recorded, read as
    :func:`.query.status` reads it for a graph that can answer.
    """
    result = query._envelope(_Question.DOCS_FOR, graph, subject, None, outcome, reason, remedy)
    hits = [query._hit(graph, node) for node in matches]
    hits.sort(key=lambda hit: (hit["file"], hit["line"], hit["qualified_name"]))
    result.update(
        form=form.value,
        matches=hits,
        mentions=mentions or [],
        unresolved=[item.to_dict() for item in unresolved],
        changed_files=changed_files or [],
        base=base,
        suggestions=suggestions or [],
        docs=docs if docs is not None else query._docs_status(graph, query.Outcome.ANSWERED, ""),
    )
    return result


def _docs_unavailable(graph: query._Graph) -> tuple[str, str] | None:
    """Why the doc tables cannot answer, and the command that would index them; ``None`` when they can."""
    docs = query._docs_status(graph, query.Outcome.ANSWERED, "")
    if docs["state"] == builder.DOCS_INDEXED:
        return None
    if docs["state"] == builder.DOCS_OFF:
        return (
            "the docs are off: doc_links = false under [codegraph] skips the doc pass; "
            "set doc_links = true and refresh to index them",
            "",
        )
    return f"the docs are not indexed ({docs['reason']})", query._not_built_reason(graph)[1]


def _refusal(graph: query._Graph, form: Form, subject: str, **fields: Any) -> dict[str, Any] | None:
    """The result for a graph or doc tables that cannot answer (unavailable or not built), else ``None``."""
    refused = query._unanswerable(_Question.DOCS_FOR, graph, subject, None)
    if refused is not None:
        outcome, reason = query.Outcome(refused["outcome"]), refused["reason"]
        docs = query._docs_status(graph, outcome, reason)
        return _result(graph, form, subject, outcome, reason, refused["remedy"], docs=docs, **fields)
    docs = _docs_unavailable(graph)
    if docs is not None:
        return _result(graph, form, subject, query.Outcome.UNAVAILABLE, *docs, **fields)
    return None


def _mentions_of(graph: query._Graph, nodes: Iterable[Node]) -> list[dict[str, Any]]:
    """Every mention of one of *nodes*, in the doc tables' order, each with the definition it names as a hit."""
    assert graph.store is not None
    wanted = {_identity(node): node for node in nodes}
    return [
        {"doc": mention.doc, "line": mention.line, "token": mention.token, "target": query._hit(graph, node)}
        for mention in graph.store.doc_mentions()
        if (node := wanted.get(_target(mention))) is not None
    ]


def _definitions(graph: query._Graph, path: str) -> list[Node]:
    """Every definition in indexed file *path*, its own node included."""
    assert graph.store is not None
    return [node for node in graph.store.nodes(path) if node.kind is not NodeKind.EXTERNAL]


def _docs_named(entries: Iterable[dict[str, Any] | UnresolvedMention]) -> int:
    """How many docs *entries* (mentions or unresolved mentions) come from."""
    return len({entry["doc"] if isinstance(entry, dict) else entry.doc for entry in entries})


def _found(count: int, noun: str, docs: int, what: str = "") -> str:
    """``3 mentions of restock in 2 docs``, or without *what* ``3 mentions in 2 docs``."""
    of = f" of {what}" if what else ""
    return f"{query._plural(count, noun)}{of} in {query._plural(docs, 'doc')}"


# -- the forms --------------------------------------------------------------------------


def docs_for_symbol(
    project: str,
    symbol: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The docs that mention *symbol*: each mention of every definition whose name or qualified name it is."""
    symbol = query._check_subject(symbol, "symbol")
    graph = query._open(project, root, kanban_root)
    try:
        refused = _refusal(graph, Form.SYMBOL, symbol)
        if refused is not None:
            return refused
        definitions, references = query._subjects(graph, symbol)
        if not definitions:
            reason = query._undefined_reason(graph, symbol, references)
            suggestions = query._suggestions(graph, symbol)
            return _result(
                graph,
                Form.SYMBOL,
                symbol,
                query.Outcome.NOT_INDEXED,
                reason,
                matches=references,
                suggestions=suggestions,
            )
        mentions = _mentions_of(graph, definitions)
        reason = _found(len(mentions), "mention", _docs_named(mentions), symbol) if mentions else ""
        reason = reason or f"no doc mentions {symbol}"
        return _result(
            graph, Form.SYMBOL, symbol, query.Outcome.ANSWERED, reason, matches=definitions, mentions=mentions
        )
    finally:
        graph.close()


def docs_for_file(
    project: str,
    path: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The docs that mention the file at *path* (relative to the root, or absolute inside it) or a definition in it."""
    path = query._check_subject(path, "file")
    graph = query._open(project, root, kanban_root)
    try:
        refused = _refusal(graph, Form.FILE, path)
        if refused is not None:
            return refused
        relative = query._relative_path(graph.location.root, path)
        record = graph.files.get(relative) if relative is not None else None
        if record is None or not record.covered:
            reason = query._unread_file_reason(graph, path, relative, record)
            return _result(graph, Form.FILE, path, query.Outcome.NOT_INDEXED, reason)
        definitions = _definitions(graph, relative)
        mentions = _mentions_of(graph, definitions)
        what = f"{relative} or a definition in it"
        reason = _found(len(mentions), "mention", _docs_named(mentions), what) if mentions else ""
        reason = reason or f"no doc mentions {what}"
        return _result(graph, Form.FILE, path, query.Outcome.ANSWERED, reason, matches=definitions, mentions=mentions)
    finally:
        graph.close()


def docs_for_changes(
    project: str,
    changed: impact.Changes | None = None,
    *,
    base: str | None = None,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The docs that mention what *changed* changes, and the unresolved mentions of the paths it deleted.

    *changed* and *base* are read exactly as :func:`.impact.impact` reads
    them: with *changed* ``None`` the changed files come from git against
    *base*, or the default base when *base* is ``None``; a given *changed*
    replaces that list and *base* is not read. See "The change form" in the
    module docstring. A refusal to read the change from git names docs-for and
    its remedy reruns ``docs-for --for-changes``.
    """
    changes = impact._changed_files(changed) if changed is not None else []
    graph = query._open(project, root, kanban_root)
    try:
        since = None
        if changed is None:
            from_git = git_changes.changed_since(graph.location, base, asking=_CHANGES_ASKING)
            changes, since = impact._git_changed_files(from_git), from_git.base.to_dict()
        subject = ", ".join(change.path for change in changes)
        refused = _refusal(graph, Form.FOR_CHANGES, subject, base=since)
        if refused is not None:
            return refused
        found = impact._resolve_changes(graph, changes)
        matches = _changed_definitions(graph, found)
        mentions = _mentions_of(graph, matches)
        gone = _deleted_paths(graph, found)
        unresolved = [item for item in graph.store.unresolved_mentions() if _names_gone(item.path, gone)]
        reason = _changes_reason(found, matches, mentions, unresolved, gone, since)
        return _result(
            graph,
            Form.FOR_CHANGES,
            subject,
            query.Outcome.ANSWERED,
            reason,
            matches=matches,
            mentions=mentions,
            unresolved=unresolved,
            changed_files=found.files,
            base=since,
        )
    finally:
        graph.close()


def _changed_definitions(graph: query._Graph, found: Any) -> list[Node]:
    """Impact's changed symbols, plus each changed indexed file's own node, once each."""
    nodes = {_identity(node): node for node in found.symbols}
    for entry in found.files:
        if entry["indexed"]:
            path = entry["path"]
            for node in impact._file_nodes(graph, path, _definitions(graph, path)):
                nodes.setdefault(_identity(node), node)
    return list(nodes.values())


def _deleted_paths(graph: query._Graph, found: Any) -> list[str]:
    """The root-relative paths the change deleted: deleted per git, or given and gone from both graph and root."""
    root = graph.location.root
    gone: list[str] = []
    for entry in found.files:
        relative = query._relative_path(root, entry["given"])
        if relative is None:
            continue
        if entry["deleted"] or (relative not in graph.files and not os.path.lexists(root / relative)):
            gone.append(relative)
    return gone


def _names_gone(written: str, gone: Iterable[str]) -> bool:
    """Whether *written* equals a path in *gone*, or ends one at a directory boundary."""
    return any(path == written or path.endswith("/" + written) for path in gone)


def _changes_reason(
    found: Any,
    matches: list[Node],
    mentions: list[dict[str, Any]],
    unresolved: list[UnresolvedMention],
    gone: list[str],
    base: dict[str, str] | None,
) -> str:
    """One sentence: how many mentions of how many changed definitions, and of the deleted paths."""
    since = f"; changed since {impact._since(base)}" if base is not None else ""
    if not found.files:
        return f"no file changed since {impact._since(base)}" if base is not None else "no changed files were given"
    changed = query._plural(len(matches), "changed definition")
    reason = _found(len(mentions), "mention", _docs_named(mentions), changed)
    if gone:
        deleted = query._plural(len(gone), "deleted path")
        reason += "; " + _found(len(unresolved), "unresolved mention", _docs_named(unresolved), deleted)
    return reason + since


def docs_for_unresolved(
    project: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Every unresolved mention in the root: each path a doc names that no file in the checkout has."""
    graph = query._open(project, root, kanban_root)
    try:
        refused = _refusal(graph, Form.UNRESOLVED, "")
        if refused is not None:
            return refused
        unresolved = graph.store.unresolved_mentions()
        if unresolved:
            reason = _found(len(unresolved), "unresolved mention", _docs_named(unresolved))
        else:
            reason = "no doc names a path that no file has"
        return _result(graph, Form.UNRESOLVED, "", query.Outcome.ANSWERED, reason, unresolved=unresolved)
    finally:
        graph.close()


def docs_for(
    project: str,
    symbol: str | None = None,
    *,
    file: str | None = None,
    for_changes: bool = False,
    changed: impact.Changes | None = None,
    base: str | None = None,
    unresolved: bool = False,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Answer the one form the arguments name: *symbol*, *file*, *for_changes* (with *changed* and *base*) or
    *unresolved*.

    Raises:
        ValueError: no form or more than one is named, or *changed* or *base*
            is given without *for_changes*.
    """
    named = [
        form
        for form, given in (
            (Form.SYMBOL, symbol is not None),
            (Form.FILE, file is not None),
            (Form.FOR_CHANGES, bool(for_changes)),
            (Form.UNRESOLVED, bool(unresolved)),
        )
        if given
    ]
    if len(named) != 1:
        which = ", ".join(form.value for form in named) if named else "none"
        raise ValueError(
            f"docs-for answers one form at a time: a symbol, a file, for_changes or unresolved; got {which}"
        )
    if (changed is not None or base is not None) and not for_changes:
        raise ValueError("changed and base apply only to the for_changes form; give for_changes with them")
    where = {"root": root, "kanban_root": kanban_root}
    if named[0] is Form.SYMBOL:
        return docs_for_symbol(project, symbol, **where)
    if named[0] is Form.FILE:
        return docs_for_file(project, file, **where)
    if named[0] is Form.FOR_CHANGES:
        return docs_for_changes(project, changed, base=base, **where)
    return docs_for_unresolved(project, **where)
