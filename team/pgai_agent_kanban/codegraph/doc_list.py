"""
doc_list.py — the doc list a prompt carries: the docs that mention what a checkout root's RC changed.

:func:`doc_list_text` gives the block a WRITER or TESTER prompt carries after
an ``available`` or ``partial`` graph paragraph (``python3 -m
pgai_agent_kanban.codegraph.dispatch --doc-list`` prints it). It reads the
root's graph as built, so nothing is built, and it calls
:func:`.docs_for.docs_for_changes` directly rather than the agent-facing verb,
so nothing is counted as an agent query.

The RC change
-------------
What changed from the merge base of the root's ``HEAD`` with the project's
prefixed main branch (``<prefix>main``, the prefix from
:func:`~pgai_agent_kanban.lib.branch_prefix.branch_prefix_for_project_root`)
to ``HEAD`` and its working tree. That merge-base commit is the base the
change form is given, and it is diffed against as is (:mod:`.changes`): every
commit on the RC branch is in the change, and a commit made on the main branch
after the RC branched is not.

The block
---------
The heading :data:`HEADING`; one line per doc file naming each mention's line
and token as written, by line, the doc with the most mentions first and ties
by path; one line per unresolved mention of a path the change deleted; then
the docs line ``code-graph.sh status`` prints. For example::

    Docs that mention this RC's changes:
    docs/stocking.md: 3 restock, 5 inventory.stock.restock
    docs/guide.md: 16 restock
    unresolved docs/paths.md:3 scripts/gone.sh
    docs: 6 files, 10 mentions, 1 unresolved

The budget
----------
The project's resolved ``[codegraph] doc_list_budget_lines``
(:func:`~.census.resolve_budgets`: ``project.cfg``, then ``kanban.cfg``, then
60). Every line of the block counts, the heading included, and the block never
holds more. A list that does not fit drops whole doc lines from the end
(fewest mentions first), then, once no doc line is left, unresolved lines from
the end; it keeps the docs line and ends with one line saying how many were
cut (:func:`cut_line`)::

    cut: 3 docs past doc_list_budget_lines = 6; docs-for --for-changes --base 1a2b3c4d5e6f... lists every one

A budget of 2 drops the docs line too; a budget of 1 has no room for the
heading and the cut line, so a list that does not fit adds nothing. A budget
of 0 adds nothing (``off``).

Docs available
--------------
The list is added only when the graph's state is ``available`` or
``partial`` and its docs state is ``indexed``. Each other case is empty text
and a ``not added`` note saying why: ``doc_links = false``, a graph that is
unavailable or not built, docs not indexed, no merge base with the main
branch, no file changed since it, no doc mentioning what changed, a root the
builder refuses, and any error raised while reading.

Never a gate
------------
:func:`doc_list_text` never raises. The note is the log line's body
(:attr:`DispatchDocList.log_line`)::

    doc list: added 5 lines root=/srv/checkout
    doc list: off (doc_list_budget_lines = 0 in /kanban/projects/demo/project.cfg) root=/srv/checkout
    doc list: not added (no file changed since the merge base 1a2b3c4d5e6f of HEAD with ai_main) root=/srv/checkout

Public API
----------
``HEADING``                                    the first line of the block.
``DispatchDocList``                            what one :func:`doc_list_text` call found and the block to inject.
``rc_base(location) -> tuple[str, str]``       the prefixed main branch and the merge-base commit, ``""`` when none.
``doc_lines(mentions) -> list[str]``           one line per doc, most mentions first, ties by path.
``cut_line(docs, unresolved, budget, base) -> str``  the last line of a cut list.
``doc_list_text(project, root=None, *, kanban_root=None) -> DispatchDocList``
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterable
from typing import Any

from pgai_agent_kanban.codegraph import __main__ as cli
from pgai_agent_kanban.codegraph import builder, census, dispatch, docs_for, query, repomap
from pgai_agent_kanban.codegraph import changes as git_changes
from pgai_agent_kanban.lib.branch_prefix import branch_prefix_for_project_root

__all__ = ["HEADING", "DispatchDocList", "cut_line", "doc_lines", "doc_list_text", "rc_base"]

#: The first line of the doc list block; the line budget counts it.
HEADING = "Docs that mention this RC's changes:"

# The heading and the cut line: the fewest lines a cut list can be.
_CUT_FLOOR = 2
# The heading, the cut line and the docs line: below this a cut list drops the docs line.
_CUT_WITH_DOCS_LINE = 3


@dataclasses.dataclass(frozen=True)
class DispatchDocList:
    """What one :func:`doc_list_text` call found, and the doc list block a prompt carries.

    ``root`` is the checkout root as resolved (as given when it could not be).
    ``budget`` is the line budget in force (0 when the list is off) and
    ``source`` the file it came from, or ``default``. ``branch`` is the
    prefixed main branch and ``base`` the merge-base commit the change was
    read against, empty when none was found. ``text`` is the block to inject,
    empty when none is added; ``lines`` how many lines it holds, never more
    than ``budget``; ``cut`` how many doc and unresolved lines the budget cut.
    ``note`` says what happened (``added N lines``, ``off (...)``,
    ``not added (<reason>)``); ``warnings`` holds the lines a caller prints (a
    ``doc_list_budget_lines`` that is not a whole number).
    """

    project: str
    root: str
    budget: int
    source: str
    branch: str
    base: str
    text: str
    lines: int
    cut: int
    note: str
    warnings: tuple[str, ...] = ()

    @property
    def log_line(self) -> str:
        """``doc list: <note> root=<path>``, the one line a caller logs per list."""
        return f"doc list: {self.note} root={self.root}"

    def to_dict(self) -> dict[str, Any]:
        """The result as JSON-ready data, with ``log_line`` beside the fields."""
        return dispatch._block_dict(self)


class _NotAdded(Exception):
    """Why no list is added, when the reason is an answer rather than an error."""


def rc_base(location: builder.CacheLocation) -> tuple[str, str]:
    """The project's prefixed main branch, and the merge base of the root's ``HEAD`` with it (``""`` when none)."""
    branch = f"{branch_prefix_for_project_root(location.project_root)}main"
    return branch, git_changes._merge_base(location.root, branch)


def doc_lines(mentions: Iterable[dict[str, Any]]) -> list[str]:
    """``<doc>: <line> <token>, ...``, one line per doc, the most mentions first and ties by path.

    Each place (line and token) is named once and in line order, however many
    definitions the token there names.
    """
    places: dict[str, set[tuple[int, str]]] = {}
    for mention in mentions:
        places.setdefault(mention["doc"], set()).add((mention["line"], mention["token"]))
    ordered = sorted(places.items(), key=lambda item: (-len(item[1]), item[0]))
    return [
        f"{repomap.one_line(doc)}: " + ", ".join(f"{line} {token}" for line, token in sorted(found))
        for doc, found in ordered
    ]


def cut_line(docs: int, unresolved: int, budget: int, base: str) -> str:
    """The last line of a cut list: how many doc lines and unresolved lines were cut, and the question that
    lists every one."""
    what = [query._plural(docs, "doc")] if docs or not unresolved else []
    if unresolved:
        what.append(query._plural(unresolved, "unresolved mention"))
    return (
        f"cut: {' and '.join(what)} past {census.KEY_DOC_LIST_BUDGET_LINES} = {budget}; "
        f"docs-for --for-changes --base {base} lists every one"
    )


def _within_budget(
    docs: list[str], unresolved: list[str], docs_line: str, budget: int, base: str
) -> tuple[list[str], int]:
    """The block under *budget* and how many doc and unresolved lines it cut: whole when it fits, else cut as the
    module docstring describes."""
    whole = [HEADING, *docs, *unresolved, docs_line]
    if len(whole) <= budget:
        return whole, 0
    if budget < _CUT_FLOOR:
        raise _NotAdded(
            f"{census.KEY_DOC_LIST_BUDGET_LINES} = {budget} leaves no room for the heading and the cut line"
        )
    tail = [docs_line] if budget >= _CUT_WITH_DOCS_LINE else []
    room = budget - _CUT_FLOOR - len(tail)
    # Doc lines go first, so the unresolved lines take the room first and the doc lines what is left.
    kept_unresolved = unresolved[:room]
    kept_docs = docs[: room - len(kept_unresolved)]
    cut_docs, cut_unresolved = len(docs) - len(kept_docs), len(unresolved) - len(kept_unresolved)
    last = cut_line(cut_docs, cut_unresolved, budget, base)
    return [HEADING, *kept_docs, *kept_unresolved, *tail, last], cut_docs + cut_unresolved


def _docs_available(project: str, location: builder.CacheLocation) -> None:
    """Return when the graph is offered and its docs are indexed; raise :class:`_NotAdded` saying why not."""
    links = census.resolve_doc_links(location.kanban_root, location.project_root)
    if not links.doc_links:
        raise _NotAdded(f"{census.KEY_DOC_LINKS} = false in {links.doc_links_source or 'default'}")
    status = query.status(project, root=location.root, kanban_root=location.kanban_root)
    if status["outcome"] != query.Outcome.ANSWERED.value:
        raise _NotAdded(dispatch._reason_text(status["reason"]))
    docs = status["docs"]
    if docs["state"] == builder.DOCS_OFF:
        raise _NotAdded("the docs are off")
    if docs["state"] != builder.DOCS_INDEXED:
        why = f" ({dispatch._reason_text(docs['reason'])})" if docs["reason"] else ""
        raise _NotAdded(f"the docs are not indexed{why}")


def _block(project: str, location: builder.CacheLocation, budget: int, branch: str, base: str) -> tuple[list[str], int]:
    """The block's lines under *budget* for the change since *base*, and how many lines the budget cut;
    :class:`_NotAdded` when there is no list to add."""
    if not base:
        raise _NotAdded(
            f"HEAD in {location.root} has no merge base with a local branch {branch} "
            "(not a git checkout, no such branch, no commit on HEAD, or no shared history)"
        )
    since = f"the merge base {base[:12]} of HEAD with {branch}"
    result = docs_for.docs_for_changes(project, base=base, root=location.root, kanban_root=location.kanban_root)
    if result["outcome"] != query.Outcome.ANSWERED.value:
        raise _NotAdded(dispatch._reason_text(result["reason"]))
    if not result["changed_files"]:
        raise _NotAdded(f"no file changed since {since}")
    docs = doc_lines(result["mentions"])
    unresolved = [cli._unresolved_line(item) for item in result["unresolved"]]
    if not (docs or unresolved):
        changed = query._plural(len(result["changed_files"]), "changed file")
        raise _NotAdded(f"no doc mentions what changed since {since} ({changed})")
    return _within_budget(docs, unresolved, cli._docs_line(result["docs"]), budget, base)


def doc_list_text(
    project: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
) -> DispatchDocList:
    """The doc list block for *project*'s graph of checkout *root*, under the project's ``doc_list_budget_lines``.

    *root* defaults to the project's ``[project] dev_tree_path``; *kanban_root*
    to ``KANBAN_ROOT``, else ``PGAI_AGENT_KANBAN_ROOT_PATH``. Nothing is built
    and no query is counted. Never raises: any failure is empty text and a
    ``not added`` note naming it.
    """
    given_root = os.fspath(root) if root is not None else ""
    shown_root, budget, source, warnings = given_root or dispatch._NO_ROOT, 0, "default", ()
    branch = base = ""
    lines: list[str] = []
    cut = 0
    try:
        location = builder.locate(project, root, kanban_root=kanban_root)
        shown_root = str(location.root)
        budgets = census.resolve_budgets(location.kanban_root, location.project_root)
        budget, source = budgets.doc_list_budget_lines, budgets.doc_list_source or "default"
        warnings = tuple(line for line in budgets.warnings if census.KEY_DOC_LIST_BUDGET_LINES in line)
        if budget == 0:
            note = f"off ({census.KEY_DOC_LIST_BUDGET_LINES} = 0 in {source})"
        else:
            _docs_available(project, location)
            branch, base = rc_base(location)
            lines, cut = _block(project, location, budget, branch, base)
            note = f"added {len(lines)} lines"
    except _NotAdded as why:
        note, lines, cut = f"not added ({why})", [], 0
    except builder.BuildRefused as refusal:
        note, lines, cut = f"not added ({dispatch._reason_text(refusal.message)})", [], 0
    except Exception as exc:  # noqa: BLE001 -- the caller always gets an answer; the note names the failure
        note, lines, cut = f"not added (the doc list could not be produced: {dispatch._reason_text(str(exc))})", [], 0
    return DispatchDocList(
        project=project,
        root=shown_root,
        budget=budget,
        source=source,
        branch=branch,
        base=base,
        text="\n".join(lines),
        lines=len(lines),
        cut=cut,
        note=note,
        warnings=tuple(f"codegraph: {warning}" for warning in warnings),
    )
