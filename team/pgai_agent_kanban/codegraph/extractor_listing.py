"""
extractor_listing.py — which extractors read a project's checkout, and which of its languages none reads.

:func:`list_extractors` answers from the extractor registry a build of the root
would classify with — the shipped extractors that loaded, then the project's
own plugins (:mod:`.extractors.plugins`) — and from the root's files as they
are now. It reports the registry and the root, never the graph: it answers the
same whatever the graph's state (``available``, ``partial``, ``unavailable``,
not built, ``enabled = false``), and it never builds, refreshes or writes
anything, in the cache or in the checkout root (:func:`~.builder.assess`).

The result
----------
One JSON-ready dict, which the command line's ``extractors --json`` prints and
a REST route returns unchanged::

    {
      "project": "sample",
      "root": "/abs/checkout",
      "extractors": [
        {"name": "python_ast", "language": "python", "source": "shipped", "plugin": "",
         "mode": "ast", "extensions": [".py", ".pyi"], "interpreters": ["python"]},
        ...
      ],
      "uncovered": [{"language": "ruby", "files": 1, "reason": ""}],
      "plugin_failures": [{"plugin": "...", "path": "...", "stage": "import", "error": "..."}]
    }

``extractors``       every registered extractor, once each: the shipped ones first, in the order their modules
                     load (:data:`~.extractors.base.EXTRACTOR_MODULES`), then the project's, by plugin module;
                     language, then name, break a tie. The order follows from the registry's contents alone, never
                     from the order the extractors registered in, so every process lists the same registry the
                     same way. ``source`` is ``shipped`` or ``project``; ``plugin`` names a project extractor's
                     plugin module (empty for a shipped one); ``mode`` is how it reads its language
                     (:func:`~.census.extraction_mode`); ``extensions`` and ``interpreters`` are the claims it
                     holds in this registry, sorted. A fallback extractor whose every claim another extractor
                     took over holds none and is not listed, so bash is listed once, by the extractor in force.
``uncovered``        each language with files in the root that no extractor claims, main language first, with
                     ``files`` (how many) and ``reason``: why it has no extractor, exactly as ``status`` gives it
                     (``language pack not installed`` for a language a shipped query covers when the pack is
                     absent), else empty.
``plugin_failures``  one entry per project plugin module that failed to load or register, as ``status`` reports
                     them (:class:`~.extractors.plugins.PluginFailure`). Nothing is extracted, so no ``extract``
                     failure appears here.

Public API
----------
``list_extractors(project, *, root=None, kanban_root=None) -> dict``

Arguments and refusals as :func:`~.builder.assess`: ``root`` defaults to the
project's ``[project] dev_tree_path``, ``kanban_root`` to ``KANBAN_ROOT``, else
``PGAI_AGENT_KANBAN_ROOT_PATH``, and :class:`~.builder.BuildRefused` is raised
when the project or root is refused.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.census import extraction_mode
from pgai_agent_kanban.codegraph.extractors.base import EXTRACTOR_MODULES, REGISTRY, Extractor, ExtractorRegistry
from pgai_agent_kanban.codegraph.extractors.plugins import PluginSet, no_plugins

__all__ = ["list_extractors"]

SHIPPED = "shipped"
PROJECT = "project"

#: Each shipped extractor module's place in the listing: the order :func:`~.extractors.base.load_extractors` loads it.
_MODULE_RANK = {module: rank for rank, (module, _needs) in enumerate(EXTRACTOR_MODULES)}


def _claims_by_holder(registry: ExtractorRegistry) -> dict[int, dict[str, list[str]]]:
    """Each claim-holding extractor's claims, by ``id``: ``{"extension": [...], "interpreter": [...]}``, sorted."""
    held: dict[int, dict[str, list[str]]] = {}
    for what, key, holder in registry.claims():
        held.setdefault(id(holder), {"extension": [], "interpreter": []})[what].append(key)
    return held


def _listing_order(plugins: PluginSet) -> Callable[[Extractor], tuple[bool, int, str, str, str]]:
    """The sort key that puts *plugins*' registry in listing order, whatever order it registered in.

    Shipped extractors come first, by their module's place in :data:`EXTRACTOR_MODULES` (a module not
    named there after every one that is, by module name); the project's follow, by plugin module. The
    language, then the name, break a tie, as between the shipped generic extractor's languages.
    """

    def key(extractor: Extractor) -> tuple[bool, int, str, str, str]:
        plugin = plugins.plugin_of(extractor)
        if plugin is not None:
            return True, 0, plugin, extractor.language, extractor.name
        module = type(extractor).__module__
        return False, _MODULE_RANK.get(module, len(_MODULE_RANK)), module, extractor.language, extractor.name

    return key


def _entry(extractor: Extractor, plugins: PluginSet, claims: dict[str, list[str]]) -> dict[str, Any]:
    """One ``extractors`` entry."""
    plugin = plugins.plugin_of(extractor)
    return {
        "name": extractor.name,
        "language": extractor.language,
        "source": PROJECT if plugin is not None else SHIPPED,
        "plugin": plugin or "",
        "mode": extraction_mode(extractor.name),
        "extensions": sorted(claims["extension"]),
        "interpreters": sorted(claims["interpreter"]),
    }


def list_extractors(
    project: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The extractors registered for *project*'s *root*, the root's languages none reads, and failed plugins.

    See the module docstring for the result. Never builds or writes; raises
    :class:`~.builder.BuildRefused` when the project or root is refused.
    """
    assessment = builder.assess(project, root, kanban_root=kanban_root)
    plugins = assessment.plugins or no_plugins(REGISTRY)
    held = _claims_by_holder(plugins.registry)
    extractors = [
        _entry(extractor, plugins, held[id(extractor)])
        for extractor in sorted(plugins.registry.extractors(), key=_listing_order(plugins))
    ]
    uncovered = [
        {"language": entry.language, "files": entry.uncovered, "reason": entry.reason}
        for entry in assessment.census.coverage
        if entry.uncovered
    ]
    return {
        "project": assessment.location.project,
        "root": str(assessment.location.root),
        "extractors": extractors,
        "uncovered": uncovered,
        "plugin_failures": [failure.to_dict() for failure in assessment.plugin_failures],
    }
