"""
codegraph.py — the read-only REST twin of ``code-graph.sh``: thirteen GET routes
under ``/projects/{name}/codegraph/``.

=====================================  =============================================
Route                                  Query parameters
=====================================  =============================================
``GET .../codegraph/status``           ``root``
``GET .../codegraph/health``           (none)
``GET .../codegraph/search``           ``q`` (required), ``kind`` (repeatable), ``limit``, ``root``
``GET .../codegraph/where``            ``symbol`` (required), ``root``
``GET .../codegraph/callers``          ``symbol`` (required), ``root``, ``depth``
``GET .../codegraph/callees``          ``symbol`` (required), ``root``, ``depth``
``GET .../codegraph/file``             ``path`` (required), ``root``
``GET .../codegraph/tests-for``        ``symbol`` (required), ``root``, ``depth``
``GET .../codegraph/impact``           ``changed`` (repeatable), ``base``, ``depth``, ``root``
``GET .../codegraph/extractors``       ``root``
``GET .../codegraph/map``              ``budget_lines``, ``root``
``GET .../codegraph/pack``             ``symbol`` (repeatable), ``file`` (repeatable), ``budget_lines``, ``root``
``GET .../codegraph/docs-for``         exactly one of ``symbol``, ``file``, ``for_changes`` (with ``changed``
                                       (repeatable) and ``base``) or ``unresolved``; ``root``
=====================================  =============================================

Each route calls the function the verb's subcommand of the same name reaches,
in process -- :mod:`pgai_agent_kanban.codegraph.query`'s for the questions,
:func:`pgai_agent_kanban.codegraph.search.search` for ``search``,
:func:`pgai_agent_kanban.codegraph.impact.impact` for ``impact``,
:func:`pgai_agent_kanban.codegraph.extractor_listing.list_extractors` for
``extractors``, :func:`pgai_agent_kanban.codegraph.repomap.repo_map` for
``map``, :func:`pgai_agent_kanban.codegraph.pack.pack` for ``pack``,
:func:`pgai_agent_kanban.codegraph.docs_for.docs_for` for ``docs-for`` -- and
returns its result unchanged plus ``warnings`` (the API's always-present
list): the body minus ``warnings`` is the document ``code-graph.sh ...
--json`` prints for the same question. ``health`` is the exception: it
returns the project's health record as
:func:`pgai_agent_kanban.codegraph.health.recorded_health` reads it, the
object ``code-graph.sh --project NAME health --json`` printed when it wrote
the record, and never runs the check itself. ``depth`` defaults to the verb's
``--depth`` default: 1 for the questions (at least 1), 2 for ``impact`` (at
least 0). ``impact`` with no ``changed`` reads the changed files from git in
the root against ``base`` or the default base, as the verb does without
``--changed``; git runs read-only. ``budget_lines`` is the verb's
``--budget-lines``: omitted, the project's ``[codegraph] map_budget_lines`` or
``pack_budget_lines`` when positive, else the module's default.
``search``'s ``limit`` is the verb's ``--limit``: a whole number from 1 to
200, 20 when omitted. ``docs-for``'s ``for_changes`` and ``unresolved`` are
flags: ``true``, ``1``, ``yes``, ``on`` or a blank value ask the form, ``false``, ``0``, ``no`` or
``off`` do not (any case); ``for_changes`` with no ``changed`` reads the
change from git against ``base``, as ``impact`` does.

Read-only
---------
Nothing here builds, refreshes or rebuilds a graph, and there is no route
for ``refresh`` or ``rebuild``: those are the verb's. Nor does anything here
run a health probe or repair: ``health`` and ``status``'s ``health`` object
read the record the verb's ``health`` subcommand (and the OVERWATCH check)
last wrote. A root with no graph
answers ``outcome: not_built`` with ``reason`` and the ``remedy`` command
that builds it. ``extractors`` reports the extractor registry and the root's
files rather than the graph, so it answers the same whatever the graph's
state. A project's own extractor plugins, which ``status`` and
``extractors`` load to classify the root, are loaded into a registry made
for that one request and never into the shared one, so they never answer for
another project's request in this process.

Status codes
------------
Every outcome the query module returns -- ``answered``, ``not_indexed``,
``unavailable``, ``not_built`` -- is an answer, HTTP 200; the body's
``outcome`` says how to read it, as the verb's exit code does. An
``extractors`` listing carries no ``outcome`` and is always 200. A request the
module cannot ask is refused with ``{project, error, message, remedy,
warnings}``: the builder's own triple for a project or root it refuses
(``codegraph_build.*``: 422 a malformed name, 404 no project directory or a
root that is not a directory, 409 no usable checkout root configured), 422
``codegraph_api.argument_invalid`` for a blank subject or a depth below 1
(below 0, or not a whole number, on ``impact``), a ``budget_lines`` that is
not a whole number of at least 1, or a ``pack`` with no ``symbol`` and no
``file`` (the verb's exit 2), a ``search`` with a missing or blank ``q``, a
``kind`` it does not list or a ``limit`` outside 1 to 200, a ``docs-for`` naming no form or two, ``changed`` or
``base`` without ``for_changes``, or a flag that is not one of the words above, the changes module's
``codegraph_changes.*`` triple (422) when ``impact`` or ``docs-for`` cannot read the changed
files from git (not a checkout, a base that names no commit), 403
``codegraph_api.root_not_allowed`` (below), and 500
``codegraph_api.read_failed`` when the graph cannot be read.

Which roots
-----------
``root`` is accepted only when it names the project's ``[project]
dev_tree_path`` or a root already recorded in the project's
``codegraph/roots/index.tsv`` (a root the operator has built a graph of);
both sides are compared as resolved absolute paths. Omitted, the dev tree is
used, as the verb does. Any other path is refused before anything under it is
read: a question reads the checkout itself (its census, and the uncovered
files a coverage gap scans), and an HTTP caller must not be able to point
that at an arbitrary directory.

Public API: ``router``.
"""

from __future__ import annotations

import pathlib
import shlex
import sqlite3
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from pgai_agent_kanban.codegraph import (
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
from pgai_agent_kanban.lib.dev_tree import project_dev_tree
from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command

from ..adapter import HTTP_CONFLICT, HTTP_INTERNAL_SERVER_ERROR, HTTP_NOT_FOUND, HTTP_OK, HTTP_UNPROCESSABLE_ENTITY
from ..component_refusal import _component_refusal
from ..dependencies import route_kanban_root, warn_unknown_query_params

__all__ = ["router"]

router = APIRouter(tags=["codegraph"])

HTTP_FORBIDDEN = 403

#: The machine key of a ``root`` that is neither the dev tree nor a recorded root.
ROOT_NOT_ALLOWED = "codegraph_api.root_not_allowed"
#: The machine key of a blank subject, a depth below 1 (on ``impact``, below 0 or not a whole number), a budget
#: that is not a whole number of at least 1, a pack with no name, a search kind it does not list or limit outside
#: 1 to 200, or a docs-for naming no form or two.
ARGUMENT_INVALID = "codegraph_api.argument_invalid"
#: The machine key of a graph that exists but cannot be read.
READ_FAILED = "codegraph_api.read_failed"

# The HTTP status of each refusal, by machine key; a builder refusal not named
# here (none today) answers 422.
_REFUSAL_STATUS = {
    "codegraph_changes.not_a_checkout": HTTP_UNPROCESSABLE_ENTITY,
    "codegraph_changes.base_unresolved": HTTP_UNPROCESSABLE_ENTITY,
    "codegraph_changes.release_state_invalid": HTTP_UNPROCESSABLE_ENTITY,
    "codegraph_changes.diff_failed": HTTP_UNPROCESSABLE_ENTITY,
    "codegraph_build.project_invalid": HTTP_UNPROCESSABLE_ENTITY,
    "codegraph_build.project_missing": HTTP_NOT_FOUND,
    "codegraph_build.root_missing": HTTP_NOT_FOUND,
    "codegraph_build.root_unconfigured": HTTP_CONFLICT,
    "codegraph_build.root_relative": HTTP_CONFLICT,
    "codegraph_build.cache_inside_root": HTTP_CONFLICT,
    ROOT_NOT_ALLOWED: HTTP_FORBIDDEN,
    ARGUMENT_INVALID: HTTP_UNPROCESSABLE_ENTITY,
    READ_FAILED: HTTP_INTERNAL_SERVER_ERROR,
}

_ROOT_DESCRIPTION = (
    "The checkout root to read: the project's [project] dev_tree_path (the default) "
    "or a root recorded in its codegraph/roots/index.tsv; any other path is refused 403."
)
_DEPTH_DESCRIPTION = f"Call levels to walk, at least 1 (default {query.DEFAULT_DEPTH})."
_IMPACT_DEPTH_DESCRIPTION = (
    f"Caller levels to walk, a whole number of at least 0 (default {impact.DEFAULT_DEPTH}); "
    "0 lists only the changed symbols and their tests."
)
_CHANGED_DESCRIPTION = (
    "A changed file, relative to the root or absolute inside it, changed whole; repeat it for each file, "
    "as the verb's --changed PATH... takes them. Omitted, the changed files are read from git against base."
)
_BASE_DESCRIPTION = (
    "With no changed, the ref git diffs the root against; omitted, the merge base of HEAD with the "
    "project's RC branch, else its main branch. Not read when changed is given."
)
_SYMBOL_DESCRIPTION = "A name or qualified name, as the verb's SYMBOL argument takes it."
_PATH_DESCRIPTION = "A file path relative to the root, or absolute inside it, as the verb's PATH argument."
_MAP_BUDGET_DESCRIPTION = (
    "The most lines the map's text form prints, the coverage line included: a whole number of at least 1, "
    "as the verb's --budget-lines. Omitted, the project's [codegraph] map_budget_lines when positive, "
    f"else {repomap.DEFAULT_BUDGET_LINES}."
)
_PACK_BUDGET_DESCRIPTION = (
    "The most lines the pack's text form prints, the coverage line included: a whole number of at least 1, "
    "as the verb's --budget-lines. Omitted, the project's [codegraph] pack_budget_lines when positive, "
    f"else {pack.DEFAULT_BUDGET_LINES}."
)
_PACK_SYMBOL_DESCRIPTION = (
    "A symbol to pack, by name or qualified name, as the verb's --symbol NAME; repeat it for each symbol. "
    "At least one symbol or file is required."
)
_PACK_FILE_DESCRIPTION = (
    "A file whose definitions to pack, relative to the root or absolute inside it, as the verb's --file PATH; "
    "repeat it for each file. At least one symbol or file is required."
)

_SEARCH_Q_DESCRIPTION = (
    "Required: part of a definition's name, as the verb's TEXT argument; every whitespace-separated word must be "
    "in the name or qualified name, ASCII letter case ignored. Missing or blank is refused 422."
)
_SEARCH_KIND_DESCRIPTION = (
    f"A kind to keep, one of {', '.join(search.LISTED_KINDS)}; repeat it for each kind, as the verb's --kind KIND. "
    "Omitted, every one of them is kept."
)
_SEARCH_LIMIT_DESCRIPTION = (
    f"The most hits to return, a whole number from {search.MIN_LIMIT} to {search.MAX_LIMIT}, as the verb's "
    f"--limit (default {search.DEFAULT_LIMIT})."
)

# A question the route asks: (kanban root, root or None) -> the query result.
_Ask = Callable[[pathlib.Path, str | None], dict[str, Any]]


class _Refused(Exception):
    """A refusal this module raises itself, carrying the dual-channel triple."""

    def __init__(self, error: str, message: str, remedy: str) -> None:
        super().__init__(message)
        self.error, self.message, self.remedy = error, message, remedy


# -- the root allow-list ---------------------------------------------------------


def _resolved(path: str) -> pathlib.Path | None:
    """*path* as a resolved absolute path; ``None`` for a blank or relative one."""
    candidate = pathlib.Path(path.strip()).expanduser() if path and path.strip() else None
    if candidate is None or not candidate.is_absolute():
        return None
    return candidate.resolve()


def _readable_roots(kanban_root: pathlib.Path, project: str, root: str) -> list[pathlib.Path]:
    """The roots an HTTP caller may name for *project*: its dev tree, then every root in its index.tsv."""
    project_root = kanban_root / "projects" / project
    roots = [_resolved(project_dev_tree(project_root))]
    index_path = builder.CacheLocation(project, pathlib.Path(root), kanban_root).index_path
    roots.extend(_resolved(entry.root) for entry in builder.read_index(index_path))
    return [path for path in roots if path is not None]


def _check_root(kanban_root: pathlib.Path, project: str, root: str | None) -> None:
    """Refuse *root* unless it is one of :func:`_readable_roots`; an omitted root is the dev tree.

    A project with no directory is left to the query module, which refuses it
    as the verb does (``codegraph_build.project_missing``).
    """
    if root is None or not (kanban_root / "projects" / project).is_dir():
        return
    requested = _resolved(root)
    if requested is not None and requested in _readable_roots(kanban_root, project, root):
        return
    shown = str(requested) if requested is not None else root
    raise _Refused(
        ROOT_NOT_ALLOWED,
        f"root {shown!r} is neither project {project!r}'s [project] dev_tree_path nor a root its code graph "
        "has been built from (codegraph/roots/index.tsv); the REST routes read only those",
        installed_script_command(kanban_root, "code-graph.sh", "--project", project, "--root", shown, "refresh"),
    )


# -- one answer --------------------------------------------------------------------


def _example_url(request: Request, **params: str | int | None) -> str:
    """A curl line re-sending this request with *params* set, and those set to ``None`` dropped; runnable as printed."""
    url = request.url.remove_query_params([key for key, value in params.items() if value is None])
    url = url.include_query_params(**{key: value for key, value in params.items() if value is not None})
    return f"curl -sS {shlex.quote(str(url))}"


def _refusal(name: str, error: str, message: str, remedy: str, warnings: list[str]) -> JSONResponse:
    """The refusal body ``{project, error, message, remedy, warnings}`` at the status the key maps to."""
    # BLOCK-WORTHY: a refused request answers nothing and reads nothing under the
    # root -- the project or root cannot be asked about, or the root is outside
    # what the operator has indexed, and reading it would let an HTTP caller walk
    # any directory on the host. Dual-channel; the status is _REFUSAL_STATUS's.
    # CENSUS-ANCHOR: codegraph-api-01
    return JSONResponse(
        content={"project": name, "error": error, "message": message, "remedy": remedy, "warnings": warnings},
        status_code=_REFUSAL_STATUS.get(error, HTTP_UNPROCESSABLE_ENTITY),
    )


def _answer(
    request: Request,
    name: str,
    root: str | None,
    warnings: list[str],
    ask: _Ask,
    example: dict[str, str | int | None],
) -> JSONResponse:
    """Check the name and root, ask the query module, and return its result plus ``warnings``.

    *example* holds the query parameters an argument refusal's remedy re-sends; one set to ``None`` it drops.
    """
    refused = _component_refusal(request, "codegraph", {"name": name}, None, warnings)
    if refused is not None:
        return refused
    kanban_root = route_kanban_root(request)
    root = root if root and root.strip() else None
    try:
        _check_root(kanban_root, name, root)
        result = ask(kanban_root, root)
    except _Refused as exc:
        return _refusal(name, exc.error, exc.message, exc.remedy, warnings)
    except builder.BuildRefused as exc:
        return _refusal(name, exc.error, exc.message, exc.remedy, warnings)
    except ValueError as exc:
        return _refusal(name, ARGUMENT_INVALID, str(exc), _example_url(request, **example), warnings)
    except (OSError, sqlite3.Error) as exc:
        remedy = installed_script_command(kanban_root, "code-graph.sh", "--project", name, "rebuild")
        return _refusal(name, READ_FAILED, f"the code graph could not be read: {exc}", remedy, warnings)
    return JSONResponse(content={**result, "warnings": warnings}, status_code=HTTP_OK)


_RESPONSE_DESCRIPTION = (
    "The query module's result, the document code-graph.sh --json prints, plus warnings; "
    "outcome is answered, not_indexed, unavailable or not_built. A refusal is "
    "{project, error, message, remedy, warnings}."
)


# -- the routes ----------------------------------------------------------------------


@router.get(
    "/projects/{name}/codegraph/status",
    summary="A project's code-graph state, coverage and size figures (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_status(
    name: str,
    request: Request,
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME status --json``, through ``query.status``.

    The body: ``question`` (``status``), ``project``, ``root``, ``outcome``,
    ``reason``, ``remedy``, ``state`` (``available``, ``partial`` or
    ``unavailable``), ``state_reason``, ``rule``, ``coverage`` (files seen and
    indexed, one entry per language, and the one-line summary ``line``; each
    language's ``reason`` says why its files that are not indexed have no
    extractor, such as ``language pack not installed``, else empty),
    ``sizes`` (per language files, lines and code lines; tests files, lines and
    test functions), ``built``, ``graph``, ``commit``, ``built_at``,
    ``updated_at``, ``cold_build_seconds`` (the seconds the graph's last
    cold build took; absent when the graph records none), ``files``
    (``indexed``, ``seen``), ``nodes``, ``edges``,
    ``plugin_failures`` (one entry per project extractor plugin module that
    failed in the last build -- ``plugin``, ``path``, ``stage``, ``error`` --
    or, for a root with no graph, that fails to load now; empty when none
    did), ``health`` (the project's last health record, the body of
    ``GET .../codegraph/health``: the check of its dev-tree root, whatever
    ``root`` asks about; ``{"verdict": "not checked"}`` when there is none),
    ``docs`` (what the graph's last doc pass recorded: ``state`` --
    ``indexed``, ``off`` or ``not indexed`` --, ``reason``, ``files``,
    ``skipped``, ``mentions`` and ``unresolved``, the doc tables' counts),
    and ``warnings``.

    An ``unavailable`` project answers 200 with ``outcome: unavailable`` and
    the reason, never an error; a root with no graph answers ``outcome:
    not_built`` with the command that builds it. Never builds, and never runs
    a health probe or repair.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: query.status(name, root=chosen, kanban_root=kanban_root),
        {},
    )


_HEALTH_RESPONSE_DESCRIPTION = (
    "The project's health record, the object code-graph.sh health --json prints and "
    "projects/<name>/codegraph/health.json holds, plus warnings; {verdict: not checked} when the "
    "project has none. A refusal is {project, error, message, remedy, warnings}."
)


@router.get(
    "/projects/{name}/codegraph/health",
    summary="A project's last code-graph health check, as recorded (read-only; never probes or repairs)",
    response_description=_HEALTH_RESPONSE_DESCRIPTION,
)
def get_codegraph_health(
    name: str,
    request: Request,
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The record ``code-graph.sh --project NAME health --json`` wrote, through ``health.recorded_health``.

    The body is ``projects/<name>/codegraph/health.json`` as stored, plus
    ``warnings``: ``project``, ``root`` (the dev-tree root checked),
    ``verdict`` (``healthy``, ``repaired``, ``degraded``, ``not applicable``
    or ``build in progress``), ``failing_probe`` and ``reason``, ``probes``
    (one ``{probe, result, reason}`` per probe in order: ``built``,
    ``current``, ``answers``, ``plugins``, ``headroom``; ``result`` is
    ``ok``, ``repaired``, ``failed`` or ``not run``), ``repairs`` (one
    ``{repair, probe, outcome, reason, seconds}`` per repair tried),
    ``repair_allowed``, ``cold_build_seconds``, ``box_seconds``,
    ``orphans_swept`` and ``checked_at`` (UTC). A registered project with no
    record answers ``{"verdict": "not checked", "warnings": [...]}``. It is
    the same object as ``GET .../codegraph/status``'s ``health``.

    Reads the record and nothing else: it runs no probe and no repair,
    builds nothing, and leaves the cache and the checkout as they are. There
    is no ``root`` parameter, since the check reads only the project's
    dev-tree root. A malformed name is refused 422 and an unregistered
    project 404, with the builder's ``codegraph_build.*`` key, as on
    ``/status``.
    """
    return _answer(
        request,
        name,
        None,
        warnings,
        lambda kanban_root, _root: health.recorded_health(name, kanban_root=kanban_root),
        {},
    )


def _search_question(name: str, q: str | None, kind: list[str] | None, limit: str | None) -> _Ask:
    """The search question for the route; its text, kinds and limit are checked by the module, after the root."""

    def ask(kanban_root: pathlib.Path, root: str | None) -> dict[str, Any]:
        return search.search(
            name,
            q,
            kinds=kind,
            limit=search.DEFAULT_LIMIT if limit is None else limit,
            root=root,
            kanban_root=kanban_root,
        )

    return ask


@router.get(
    "/projects/{name}/codegraph/search",
    summary="The definitions whose name contains every word of a text, from the project's code graph (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_search(
    name: str,
    request: Request,
    q: str | None = Query(None, description=_SEARCH_Q_DESCRIPTION),
    kind: list[str] | None = Query(None, description=_SEARCH_KIND_DESCRIPTION),
    limit: str | None = Query(None, description=_SEARCH_LIMIT_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME search TEXT [--kind KIND]... [--limit N] --json``, via
    ``search.search``.

    ``q`` is the text (``rect``, ``rect area``): a definition of a listed kind
    matches when its name or qualified name contains every whitespace-separated
    word, ASCII letter case ignored, best first (an exact qualified name, an
    exact name, a name that starts with the first word, then shorter names).
    ``kind`` keeps only the kinds named (``function``, ``method``, ``class``,
    ``test``, ``module``, ``script``; repeatable); ``limit`` returns at most
    that many hits (1 to 200, default 20). The body is the search result --
    the question fields' common part (``question`` is ``search``, ``subject``
    the text with its ends stripped, ``depth`` ``null``) plus ``matches``,
    ``hits`` (each ``kind``, ``name``, ``qualified_name``, ``file``, ``line``,
    ``line_end``, ``language``, ``confidence`` and ``signature``),
    ``complete``, ``gap``, ``suggestions``, ``kinds`` (the kinds searched),
    ``limit`` (the limit used) and ``not_shown`` (how many matches the limit
    cut) -- and ``warnings``.

    A text no definition of the kinds asked matches answers ``outcome:
    not_indexed`` as ``/where`` does for the same text. Every outcome answers
    200. A missing or blank ``q``, a ``kind`` not listed above, or a ``limit``
    that is not a whole number from 1 to 200 is refused 422
    ``codegraph_api.argument_invalid``, as the verb exits 2; ``limit`` is taken
    as text so a non-integer is refused the same way. Never builds; a root
    with no graph answers ``outcome: not_built``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        _search_question(name, q, kind, limit),
        {"q": q.strip() if q and q.strip() else "main", "kind": None, "limit": search.DEFAULT_LIMIT},
    )


@router.get(
    "/projects/{name}/codegraph/where",
    summary="Where a symbol is defined, from the project's code graph (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_where(
    name: str,
    request: Request,
    symbol: str = Query(..., description=_SYMBOL_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME where SYMBOL --json``, through ``query.where``.

    ``symbol`` is a name or qualified name (``area``,
    ``shapes.geometry.Rectangle.area``, ``lib/common.sh::greet``). The body is
    the question result -- the status fields' common part plus ``subject``,
    ``depth``, ``matches``, ``hits`` (each ``kind``, ``name``,
    ``qualified_name``, ``file``, ``line``, ``line_end``, ``language``,
    ``confidence``), ``complete``, ``gap`` and ``suggestions`` -- and
    ``warnings``. A symbol no indexed file defines answers ``outcome:
    not_indexed``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: query.where(name, symbol, root=chosen, kanban_root=kanban_root),
        {"symbol": "main"},
    )


@router.get(
    "/projects/{name}/codegraph/callers",
    summary="What calls, sources or invokes a symbol, from the project's code graph (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_callers(
    name: str,
    request: Request,
    symbol: str = Query(..., description=_SYMBOL_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    depth: int = Query(query.DEFAULT_DEPTH, description=_DEPTH_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME callers SYMBOL --json``, through ``query.callers``.

    Each hit is a caller at its call site, with ``depth``, ``relation``,
    ``resolved`` and ``via``; ``complete`` is false when a file the graph does
    not index could add a caller, and ``gap`` says which. A symbol no indexed
    file defines answers ``not_indexed``, its known call sites in ``hits``.
    Body as for ``/where``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: query.callers(name, symbol, depth=depth, root=chosen, kanban_root=kanban_root),
        {"symbol": "main", "depth": query.DEFAULT_DEPTH},
    )


@router.get(
    "/projects/{name}/codegraph/callees",
    summary="What a symbol calls, sources or invokes, from the project's code graph (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_callees(
    name: str,
    request: Request,
    symbol: str = Query(..., description=_SYMBOL_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    depth: int = Query(query.DEFAULT_DEPTH, description=_DEPTH_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME callees SYMBOL --json``, through ``query.callees``.

    Each hit is a callee at its definition (at the call site for a name
    defined nowhere, an ``external`` node). Body as for ``/where``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: query.callees(name, symbol, depth=depth, root=chosen, kanban_root=kanban_root),
        {"symbol": "main", "depth": query.DEFAULT_DEPTH},
    )


@router.get(
    "/projects/{name}/codegraph/file",
    summary="The definitions in one file, from the project's code graph (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_file(
    name: str,
    request: Request,
    path: str = Query(..., description=_PATH_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME file PATH --json``, through ``query.file``.

    ``path`` is relative to the root, or absolute inside it. The body adds
    ``file``, the file's record (path, language, lines, code lines, test flag,
    confidence). A file no extractor reads answers ``outcome: not_indexed``.
    Body otherwise as for ``/where``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: query.file(name, path, root=chosen, kanban_root=kanban_root),
        {"path": "README.md"},
    )


@router.get(
    "/projects/{name}/codegraph/tests-for",
    summary="The tests that reach a symbol, from the project's code graph (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_tests_for(
    name: str,
    request: Request,
    symbol: str = Query(..., description=_SYMBOL_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    depth: int = Query(query.DEFAULT_DEPTH, description=_DEPTH_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME tests-for SYMBOL --json``, through ``query.tests_for``.

    Each hit is a ``test`` node that reaches the symbol within ``depth`` call
    levels. A symbol no indexed file defines answers ``not_indexed``, the tests
    known to reach it in ``hits``. Body as for ``/where``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: query.tests_for(name, symbol, depth=depth, root=chosen, kanban_root=kanban_root),
        {"symbol": "main", "depth": query.DEFAULT_DEPTH},
    )


@router.get(
    "/projects/{name}/codegraph/impact",
    summary="What a change touches: changed symbols, their callers and covering tests (read-only)",
    response_description=_RESPONSE_DESCRIPTION,
)
def get_codegraph_impact(
    name: str,
    request: Request,
    changed: list[str] | None = Query(None, description=_CHANGED_DESCRIPTION),
    base: str | None = Query(None, description=_BASE_DESCRIPTION),
    depth: str | None = Query(None, description=_IMPACT_DEPTH_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME impact [--changed PATH...] --json``, through ``impact.impact``.

    The body is the impact result -- the question fields' common part
    (``question`` is ``impact``, ``subject`` the changed paths joined by
    ``", "``, ``depth`` the depth used) plus ``changed``, ``callers`` and
    ``tests`` (hits as for ``/callers``; a changed file the graph does not
    index is one ``file`` hit with ``indexed`` false), ``changed_files``,
    ``base`` (``null`` for a given list), ``complete`` and ``gap`` -- and
    ``warnings``. ``outcome`` is ``not_indexed`` only when every changed file
    is not indexed. ``depth`` is taken as text so a non-integer is refused 422
    ``codegraph_api.argument_invalid`` like a negative one; 0 is accepted.
    Never builds; a root with no graph answers ``outcome: not_built``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: impact.impact(
            name,
            changed,
            base=base,
            depth=impact.DEFAULT_DEPTH if depth is None else depth,
            root=chosen,
            kanban_root=kanban_root,
        ),
        {"changed": "README.md", "depth": impact.DEFAULT_DEPTH},
    )


_EXTRACTORS_RESPONSE_DESCRIPTION = (
    "The extractor listing, the document code-graph.sh extractors --json prints, plus warnings. "
    "A refusal is {project, error, message, remedy, warnings}."
)


@router.get(
    "/projects/{name}/codegraph/extractors",
    summary="The extractors that read a project's checkout and the languages none reads (read-only)",
    response_description=_EXTRACTORS_RESPONSE_DESCRIPTION,
)
def get_codegraph_extractors(
    name: str,
    request: Request,
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME extractors --json``, through ``list_extractors``.

    The body: ``project``, ``root``, ``extractors`` (every registered
    extractor, shipped first: ``name``, ``language``, ``source`` --
    ``shipped`` or ``project`` --, ``plugin``, ``mode``, ``extensions``,
    ``interpreters``), ``uncovered`` (each language with files in the root no
    extractor claims: ``language``, ``files``, ``reason``),
    ``plugin_failures`` (one entry per project plugin module that failed to
    load or register: ``plugin``, ``path``, ``stage``, ``error``) and
    ``warnings``.

    It reports the registry and the root, never the graph, so it answers 200
    the same whatever the graph's state, a root with no graph included. The
    project's plugins are loaded for this request alone. Never builds.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: extractor_listing.list_extractors(name, root=chosen, kanban_root=kanban_root),
        {},
    )


_PREPARED_RESPONSE_DESCRIPTION = (
    "The module's result, the document code-graph.sh map --json or pack --json prints, plus warnings; "
    "outcome is answered, not_indexed (pack only), unavailable or not_built. A refusal is "
    "{project, error, message, remedy, warnings}."
)


@router.get(
    "/projects/{name}/codegraph/map",
    summary="The repo map: a root's most-referenced definitions by rank, under a line budget (read-only)",
    response_description=_PREPARED_RESPONSE_DESCRIPTION,
)
def get_codegraph_map(
    name: str,
    request: Request,
    budget_lines: str | None = Query(None, description=_MAP_BUDGET_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME map [--budget-lines N] --json``, through ``repomap.repo_map``.

    The body is the map result -- the question fields' common part
    (``question`` is ``map``, ``subject`` empty, ``depth`` ``null``) plus
    ``budget`` (``lines``, ``source``, ``warnings``), ``entries`` (each
    ``kind``, ``name``, ``qualified_name``, ``file``, ``line``, ``line_end``,
    ``language``, ``rank``, ``signature``), ``definitions``, ``truncated``,
    ``complete`` and ``gap`` -- and ``warnings``. ``budget_lines`` is taken as
    text so a non-integer is refused 422 ``codegraph_api.argument_invalid``
    like one below 1. Read from the ranks stored at build time; never builds,
    and a root with no graph answers ``outcome: not_built``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        lambda kanban_root, chosen: repomap.repo_map(
            name, budget_lines=budget_lines, root=chosen, kanban_root=kanban_root
        ),
        {"budget_lines": repomap.DEFAULT_BUDGET_LINES},
    )


def _context_pack(name: str, symbols: list[str] | None, files: list[str] | None, budget_lines: str | None) -> _Ask:
    """The pack question for the route; no symbol and no file is refused before the graph is opened."""

    def ask(kanban_root: pathlib.Path, root: str | None) -> dict[str, Any]:
        if not symbols and not files:
            raise ValueError("a pack needs at least one name: give a symbol or a file query parameter")
        return pack.pack(
            name, symbols=symbols, files=files, budget_lines=budget_lines, root=root, kanban_root=kanban_root
        )

    return ask


@router.get(
    "/projects/{name}/codegraph/pack",
    summary="The context pack for named symbols and files, under a line budget (read-only)",
    response_description=_PREPARED_RESPONSE_DESCRIPTION,
)
def get_codegraph_pack(
    name: str,
    request: Request,
    symbol: list[str] | None = Query(None, description=_PACK_SYMBOL_DESCRIPTION),
    file: list[str] | None = Query(None, description=_PACK_FILE_DESCRIPTION),
    budget_lines: str | None = Query(None, description=_PACK_BUDGET_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME pack --symbol NAME... --file PATH... --json``, via ``pack.pack``.

    The body is the pack result -- the question fields' common part
    (``question`` is ``pack``, ``subject`` empty, ``depth`` 1) plus
    ``budget``, ``names`` (one per name asked for: ``kind``, ``name``,
    ``indexed``, ``reason``, ``definitions``), ``entries`` (each definition's
    ``kind``, ``name``, ``qualified_name``, ``file``, ``line``, ``line_end``,
    ``language``, ``rank``, ``signature``, ``doc``, ``callers``, ``callees``
    and ``tests``, then ``docs`` only when the graph's docs are indexed and
    at least one doc mentions the definition: every mention, by doc path and
    line, as ``doc``, ``line`` and ``token``; an entry no doc mentions has no
    ``docs`` key), ``not_indexed``, ``symbols``, ``truncated``, ``complete``
    and ``gap`` -- and ``warnings``. ``outcome`` is ``not_indexed`` only when
    no name is indexed. No ``symbol`` and no ``file`` is refused 422
    ``codegraph_api.argument_invalid``, as the verb exits 2; so is a blank
    name or a ``budget_lines`` that is not a whole number of at least 1.
    Never builds; a root with no graph answers ``outcome: not_built``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        _context_pack(name, symbol, file, budget_lines),
        {"symbol": "main", "budget_lines": pack.DEFAULT_BUDGET_LINES},
    )


_DOCS_FOR_SYMBOL_DESCRIPTION = (
    "The docs-for symbol form: a name or qualified name whose mentions to list, as the verb's SYMBOL argument. "
    "Give exactly one of symbol, file, for_changes and unresolved."
)
_DOCS_FOR_FILE_DESCRIPTION = (
    "The docs-for file form: a file relative to the root, or absolute inside it, whose own mentions and its "
    "definitions' mentions to list, as the verb's --file PATH."
)
_DOCS_FOR_CHANGES_DESCRIPTION = (
    "The docs-for change form, a flag (true, 1, yes, on or blank asks it; false, 0, no or off does not): the "
    "mentions of every changed symbol and file, and the unresolved mentions of each path the change deleted, the "
    "change read as impact reads it, as the verb's --for-changes."
)
_DOCS_FOR_CHANGED_DESCRIPTION = (
    "With for_changes only: a changed file, relative to the root or absolute inside it; repeat it for each file, "
    "as the verb's --changed PATH... takes them. Omitted, the changed files are read from git against base."
)
_DOCS_FOR_BASE_DESCRIPTION = (
    "With for_changes only and no changed: the ref git diffs the root against; omitted, the merge base of HEAD "
    "with the project's RC branch, else its main branch."
)
_DOCS_FOR_UNRESOLVED_DESCRIPTION = (
    "The docs-for unresolved form, a flag as for_changes is: every path a doc names that no file in the root has, "
    "as the verb's --unresolved."
)
_DOCS_FOR_RESPONSE_DESCRIPTION = (
    "The docs_for module's result, the document code-graph.sh docs-for --json prints, plus warnings; "
    "outcome is answered, not_indexed (symbol and file forms only), unavailable (also when the docs are off or "
    "not indexed) or not_built. A refusal is {project, error, message, remedy, warnings}."
)

# A flag's words, read case-insensitively; a blank value asks the form, as a bare flag on the verb does.
_FLAG_TRUE = frozenset({"", "true", "1", "yes", "on"})
_FLAG_FALSE = frozenset({"false", "0", "no", "off"})


def _flag(param: str, value: str | None) -> bool:
    """*value* of the flag query parameter *param* as a bool; omitted is false.

    Raises:
        ValueError: *value* is none of the flag's words.
    """
    if value is None or value.strip().lower() in _FLAG_FALSE:
        return False
    if value.strip().lower() in _FLAG_TRUE:
        return True
    raise ValueError(f"{param} is a flag: give true or false (or 1, yes, on / 0, no, off), not {value!r}")


def _docs_for_example(
    symbol: str | None, file: str | None, for_changes: str | None, unresolved: str | None
) -> dict[str, str | None]:
    """The query parameters a refused docs-for's remedy re-sends: the first form given, alone; ``unresolved``
    when none is. A blank symbol or file is replaced by an example name, as the other routes' remedies do."""
    flags = {"for_changes": for_changes, "unresolved": unresolved}
    asked = [
        form
        for form, value in (("symbol", symbol), ("file", file), *flags.items())
        if value is not None and not (form in flags and value.strip().lower() in _FLAG_FALSE)
    ]
    first = asked[0] if asked else "unresolved"
    example: dict[str, str | None] = {form: None for form in ("symbol", "file", *flags) if form != first}
    named = {"symbol": symbol, "file": file}
    if first in flags:
        example[first] = "true"
    elif not (named[first] or "").strip():
        example[first] = "main" if first == "symbol" else "README.md"
    if first != "for_changes":
        example.update(changed=None, base=None)
    return example


def _docs_for_question(
    name: str,
    symbol: str | None,
    file: str | None,
    for_changes: str | None,
    changed: list[str] | None,
    base: str | None,
    unresolved: str | None,
) -> _Ask:
    """The docs-for question for the route; the flags are read, and the form checked, after the root is."""

    def ask(kanban_root: pathlib.Path, root: str | None) -> dict[str, Any]:
        return docs_for.docs_for(
            name,
            symbol,
            file=file,
            for_changes=_flag("for_changes", for_changes),
            changed=changed,
            base=base,
            unresolved=_flag("unresolved", unresolved),
            root=root,
            kanban_root=kanban_root,
        )

    return ask


@router.get(
    "/projects/{name}/codegraph/docs-for",
    summary="The docs that mention a symbol, a file or a change, or every unresolved doc path (read-only)",
    response_description=_DOCS_FOR_RESPONSE_DESCRIPTION,
)
def get_codegraph_docs_for(
    name: str,
    request: Request,
    symbol: str | None = Query(None, description=_DOCS_FOR_SYMBOL_DESCRIPTION),
    file: str | None = Query(None, description=_DOCS_FOR_FILE_DESCRIPTION),
    for_changes: str | None = Query(None, description=_DOCS_FOR_CHANGES_DESCRIPTION),
    changed: list[str] | None = Query(None, description=_DOCS_FOR_CHANGED_DESCRIPTION),
    base: str | None = Query(None, description=_DOCS_FOR_BASE_DESCRIPTION),
    unresolved: str | None = Query(None, description=_DOCS_FOR_UNRESOLVED_DESCRIPTION),
    root: str | None = Query(None, description=_ROOT_DESCRIPTION),
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """The REST twin of ``code-graph.sh --project NAME docs-for ... --json``, through ``docs_for.docs_for``.

    Exactly one form: ``symbol``, ``file``, ``for_changes`` (with ``changed``
    and ``base``, read as ``/impact`` reads them) or ``unresolved``. The body
    is the docs-for result -- the question fields' common part (``question``
    is ``docs-for``, ``subject`` the symbol, the path, the changed paths
    joined by ``", "`` or empty, ``depth`` ``null``) plus ``form``,
    ``matches``, ``mentions`` (each ``doc``, ``line``, ``token`` and the
    ``target`` definition as a hit), ``unresolved`` (each ``doc``, ``line``
    and ``path`` as written), ``changed_files``, ``base``, ``suggestions``
    and ``docs`` (the object ``/status`` reports) -- and ``warnings``.

    ``outcome`` is ``not_indexed`` for a symbol or file the graph does not
    hold, and ``unavailable`` when the graph is not offered or its docs are
    off or not indexed. No form, two forms, ``changed`` or ``base`` without
    ``for_changes``, a blank name, or a flag that is not ``true`` or
    ``false`` (or ``1``, ``yes``, ``on`` / ``0``, ``no``, ``off``) is refused
    422 ``codegraph_api.argument_invalid``, as the verb exits 2, with a
    remedy re-sending the first form given alone. Never builds; a root with
    no graph answers ``outcome: not_built``.
    """
    return _answer(
        request,
        name,
        root,
        warnings,
        _docs_for_question(name, symbol, file, for_changes, changed, base, unresolved),
        _docs_for_example(symbol, file, for_changes, unresolved),
    )
