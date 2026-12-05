"""
plugins.py — a project's own extractors: found in the project's directory, loaded for one build, contained.

Where plugins live
------------------
::

    <kanban root>/projects/<project>/codegraph/extractors/<module>.py

Every ``*.py`` file there is one plugin module, loaded in file-name order; a
file whose name starts with ``_`` or ``.`` is not. The directory is the
operator's: the builder's cache removal (``remove-root``, ``sweep``) and
cleanup only ever delete ``codegraph/roots/<root-hash>/``, never it.

The interface
-------------
A plugin module sets ``EXTRACTOR`` to one :class:`~.base.Extractor` instance,
or ``EXTRACTORS`` to a sequence of them, each implementing the interface
:mod:`.base` describes. Before the module runs, the loader puts the interface
in its namespace, so a plugin needs no import of its own for it:
``Extractor``, ``ExtractResult``, ``Node``, ``Edge``, ``NodeKind``,
``EdgeKind``, ``Confidence``, ``CLEAN``, ``UNPARSED`` and ``line_count``
(the same objects :mod:`.base` and :mod:`~pgai_agent_kanban.codegraph.model`
export). ``extract`` returns an :class:`~.base.ExtractResult` whose nodes and
edges all name the file it was given.

Loading, per build
------------------
:func:`load_plugins` runs every plugin module afresh and registers its
extractors into a copy of the shipped registry made for this build, after
every shipped extractor. A module is run from its source; it is never added to
``sys.modules`` beyond its own run, and nothing is registered into the shared
:data:`~.base.REGISTRY`, so one project's plugins never classify a file in
another project's build or answer, in this process or any other. A plugin
module that writes into the shared registry (or the shipped one it was given)
has that write undone and is reported.

Shipped extractors win. A plugin extractor that claims an extension or
interpreter a shipped extractor registered in this build holds (a fallback
one included) registers nothing at all; neither does one with no name,
language or claim, one whose name a registered extractor already uses, or one
whose claim an earlier plugin holds. An extension no shipped extractor holds
is open: with the language pack absent the generic extractor holds no claim,
so a plugin may claim its extensions.

Failures
--------
A plugin never fails a build. Each failure is a :class:`PluginFailure` with a
``stage``: ``import`` (the module raised while running, or sets neither
``EXTRACTOR`` nor ``EXTRACTORS``), ``register`` (an extractor was refused, as
above) or ``extract`` (its ``extract`` raised or returned something that is
not an ``ExtractResult`` for that file). :meth:`PluginSet.extract` turns a
failed extraction into ``None``, and the builder records that file as
uncovered. :meth:`PluginSet.failures` gives one entry per plugin module,
however many files or extractors failed in it, naming the module and the
error; an ``extract`` entry names the first file that failed and how many did.

Public API
----------
``PLUGIN_DIR_PARTS``                      ``("codegraph", "extractors")``, under the project's directory.
``plugin_dir(project_root) -> Path``      where a project's plugins live.
``PluginFailure``                         one plugin module's failure in one build.
``PluginSet``                             the registry a build classifies with, and the plugins in it.
``load_plugins(directory, shipped) -> PluginSet``
``no_plugins(shipped) -> PluginSet``      the shipped registry alone.
``failures_from_json(value) -> tuple[PluginFailure, ...]``  failures as a build recorded them.
"""

from __future__ import annotations

import dataclasses
import itertools
import os
import pathlib
import sys
import types
from collections.abc import Iterable, Mapping, Sequence

from pgai_agent_kanban.codegraph.extractors.base import (
    REGISTRY,
    Extractor,
    ExtractorRegistry,
    ExtractResult,
    line_count,
)
from pgai_agent_kanban.codegraph.model import CLEAN, UNPARSED, Confidence, Edge, EdgeKind, Node, NodeKind

__all__ = [
    "PLUGIN_DIR_PARTS",
    "PluginFailure",
    "PluginSet",
    "failures_from_json",
    "load_plugins",
    "no_plugins",
    "plugin_dir",
]

#: A project's plugin directory, relative to ``<kanban root>/projects/<project>``.
PLUGIN_DIR_PARTS = ("codegraph", "extractors")

#: The names a plugin module finds in its namespace before it runs.
_INTERFACE: Mapping[str, object] = {
    "Extractor": Extractor,
    "ExtractResult": ExtractResult,
    "Node": Node,
    "Edge": Edge,
    "NodeKind": NodeKind,
    "EdgeKind": EdgeKind,
    "Confidence": Confidence,
    "CLEAN": CLEAN,
    "UNPARSED": UNPARSED,
    "line_count": line_count,
}

IMPORT = "import"
REGISTER = "register"
EXTRACT = "extract"

# Each run of a plugin module gets a module name of its own, so two loads never share one.
_RUNS = itertools.count(1)


def plugin_dir(project_root: str | os.PathLike[str]) -> pathlib.Path:
    """``<project root>/codegraph/extractors``: where the project's plugin modules live."""
    return pathlib.Path(project_root).joinpath(*PLUGIN_DIR_PARTS)


@dataclasses.dataclass(frozen=True)
class PluginFailure:
    """One plugin module's failure in one build.

    ``plugin`` is the module's name (its file name without ``.py``), ``path``
    its file, ``stage`` the first stage that failed (``import``, ``register``
    or ``extract``) and ``error`` every distinct failure of the module, joined
    by ``; ``.
    """

    plugin: str
    path: str
    stage: str
    error: str

    def to_dict(self) -> dict[str, str]:
        """``{"plugin", "path", "stage", "error"}``."""
        return dataclasses.asdict(self)

    def line(self) -> str:
        """One line for a command line: ``<plugin> (<stage>): <error>``."""
        return f"{self.plugin} ({self.stage}): {self.error}"


def failures_from_json(value: object) -> tuple[PluginFailure, ...]:
    """*value*, a list of :meth:`PluginFailure.to_dict` mappings, as failures; an entry of another shape is skipped."""
    if not isinstance(value, list):
        return ()
    failures = []
    for entry in value:
        if isinstance(entry, Mapping) and entry.get("plugin"):
            failures.append(
                PluginFailure(
                    str(entry.get("plugin", "")),
                    str(entry.get("path", "")),
                    str(entry.get("stage", "")),
                    str(entry.get("error", "")),
                )
            )
    return tuple(failures)


def _error_text(exc: BaseException) -> str:
    """``<type>: <message>``, or the type alone when the message is empty."""
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


@dataclasses.dataclass
class _Plugin:
    """One plugin module as loaded: its name, file, extractors registered, and what failed."""

    name: str
    path: pathlib.Path
    stage: str = ""
    errors: list[str] = dataclasses.field(default_factory=list)
    extract_error: str = ""
    extract_path: str = ""
    extract_files: int = 0

    def fail(self, stage: str, error: str) -> None:
        self.stage = self.stage or stage
        if error not in self.errors:
            self.errors.append(error)

    def failure(self) -> PluginFailure | None:
        errors = list(self.errors)
        if self.extract_files:
            files = f"{self.extract_files} file" + ("" if self.extract_files == 1 else "s")
            errors.append(f"{self.extract_error} (reading {self.extract_path}; {files} left uncovered)")
        if not errors:
            return None
        return PluginFailure(self.name, str(self.path), self.stage or EXTRACT, "; ".join(errors))


class PluginSet:
    """The registry one build classifies with, the plugin extractors in it, and how each plugin fared.

    Made by :func:`load_plugins` or :func:`no_plugins`; never shared between builds.
    """

    def __init__(
        self,
        registry: ExtractorRegistry,
        plugins: Sequence[_Plugin] = (),
        owners: Mapping[int, _Plugin] | None = None,
    ) -> None:
        self.registry = registry
        self._plugins = list(plugins)
        self._owners: dict[int, _Plugin] = dict(owners or {})

    def owns(self, extractor: Extractor) -> bool:
        """True when *extractor* came from one of this build's plugin modules."""
        return id(extractor) in self._owners

    def plugin_of(self, extractor: Extractor) -> str | None:
        """The name of the plugin module *extractor* came from, or ``None`` for a shipped extractor."""
        owner = self._owners.get(id(extractor))
        return owner.name if owner is not None else None

    def extract(self, extractor: Extractor, path: str, data: bytes) -> ExtractResult | None:
        """*extractor*'s result for *path*, or ``None`` when it raised or returned something unusable.

        A failure is recorded against the extractor's plugin module and never raised.
        """
        owner = self._owners[id(extractor)]
        try:
            result = extractor.extract(path, data)
            problem = _unusable(result, path)
        except (Exception, SystemExit) as exc:  # a plugin's own defect never fails the build
            problem = _error_text(exc)
        if not problem:
            return result
        if not owner.extract_files:
            owner.stage = owner.stage or EXTRACT
            owner.extract_error, owner.extract_path = problem, path
        owner.extract_files += 1
        return None

    @property
    def extract_failed(self) -> bool:
        """True when some plugin extraction failed in this build."""
        return any(plugin.extract_files for plugin in self._plugins)

    def failures(self) -> tuple[PluginFailure, ...]:
        """One entry per plugin module that failed in this build, by module name."""
        failures = (plugin.failure() for plugin in sorted(self._plugins, key=lambda plugin: plugin.name))
        return tuple(failure for failure in failures if failure is not None)


def _unusable(result: object, path: str) -> str:
    """Why *result* cannot go into the graph for *path*; ``""`` when it can."""
    if not isinstance(result, ExtractResult):
        return f"TypeError: extract returned {type(result).__name__}, not an ExtractResult"
    for item, kind in [*((node, Node) for node in result.nodes), *((edge, Edge) for edge in result.edges)]:
        if not isinstance(item, kind):
            return f"TypeError: extract returned a {type(item).__name__} among its {kind.__name__.lower()}s"
        if item.file != path:
            return f"ValueError: extract returned a {kind.__name__.lower()} of {item.file!r}, not of {path!r}"
    return ""


def no_plugins(shipped: ExtractorRegistry) -> PluginSet:
    """The shipped registry alone, with no plugin in it."""
    return PluginSet(shipped)


def _modules(directory: pathlib.Path) -> list[pathlib.Path]:
    """The plugin module files in *directory*, by name; none when it is absent or unreadable."""
    try:
        paths = list(directory.iterdir()) if directory.is_dir() else []
    except OSError:
        return []
    return sorted(
        (path for path in paths if path.suffix == ".py" and not path.name.startswith(("_", ".")) and path.is_file()),
        key=lambda path: path.name,
    )


def _run_module(plugin: _Plugin) -> types.ModuleType | None:
    """Run *plugin*'s file as a module of its own; ``None`` (with the failure recorded) when it raised."""
    name = f"_codegraph_plugin_{next(_RUNS)}_{plugin.name}"
    module = types.ModuleType(name)
    module.__file__ = str(plugin.path)
    module.__dict__.update(_INTERFACE)
    sys.modules[name] = module  # dataclasses and typing look a class's module up while it is defined
    try:
        code = compile(plugin.path.read_bytes(), str(plugin.path), "exec")
        exec(code, module.__dict__)  # noqa: S102 — running the operator's own plugin module is the design
    except (Exception, SystemExit) as exc:  # a plugin's own defect never fails the build
        plugin.fail(IMPORT, _error_text(exc))
        return None
    finally:
        sys.modules.pop(name, None)
    return module


def _declared(module: types.ModuleType, plugin: _Plugin) -> list[object]:
    """The extractors *module* declares in ``EXTRACTOR`` or ``EXTRACTORS``; empty, with the failure, otherwise."""
    if "EXTRACTORS" in module.__dict__:
        declared = module.__dict__["EXTRACTORS"]
        if isinstance(declared, (str, bytes)) or not isinstance(declared, Iterable):
            plugin.fail(IMPORT, f"EXTRACTORS is a {type(declared).__name__}, not a sequence of extractors")
            return []
        declared = list(declared)
    elif "EXTRACTOR" in module.__dict__:
        declared = [module.__dict__["EXTRACTOR"]]
    else:
        plugin.fail(IMPORT, "the module sets neither EXTRACTOR nor EXTRACTORS")
        return []
    if not declared:
        plugin.fail(IMPORT, "EXTRACTORS is empty")
    return declared


def _refusal(candidate: object, registry: ExtractorRegistry, shipped: frozenset[int]) -> str:
    """Why *candidate* may not register into *registry*; ``""`` when it may."""
    if not isinstance(candidate, Extractor):
        return f"{type(candidate).__name__} is not an Extractor"
    taken = {extractor.name for extractor in registry.extractors()}
    if candidate.name and candidate.name in taken:
        return f"extractor name {candidate.name!r} is already used by a registered extractor"
    for what, key, holder in registry.holders(candidate):
        if id(holder) in shipped:
            return (
                f"extractor {candidate.name!r} claims {what} {key!r}, which the shipped extractor "
                f"{holder.name!r} holds; shipped extractors keep their claims"
            )
    return ""


def load_plugins(directory: str | os.PathLike[str], shipped: ExtractorRegistry) -> PluginSet:
    """Run each plugin module in *directory* and register its extractors into a copy of *shipped*.

    With no plugin module there, the set holds *shipped* itself. *shipped* and
    the shared :data:`~.base.REGISTRY` are left as they were. Never raises for
    a plugin's own defect; see "Failures" in the module docstring.
    """
    paths = _modules(pathlib.Path(directory))
    if not paths:
        return no_plugins(shipped)
    registry = shipped.copy()
    shipped_ids = frozenset(id(extractor) for extractor in shipped.extractors())
    guarded = {id(REGISTRY): REGISTRY, id(shipped): shipped}
    plugins, owners = [], {}
    for path in paths:
        plugin = _Plugin(path.stem, path)
        plugins.append(plugin)
        before = {key: (table, table.copy()) for key, table in guarded.items()}
        module = _run_module(plugin)
        for table, snapshot in before.values():
            if table.claims() != snapshot.claims():
                table.restore(snapshot)
                plugin.fail(IMPORT, "the module registered into the shared registry; set EXTRACTOR or EXTRACTORS")
        if module is None:
            continue
        for candidate in _declared(module, plugin):
            try:
                refusal = _refusal(candidate, registry, shipped_ids)
                if not refusal:
                    registry.register(candidate)  # type: ignore[arg-type]
            except Exception as exc:  # a malformed claim list; register() changes nothing when it refuses
                refusal = _error_text(exc)
            if refusal:
                plugin.fail(REGISTER, refusal)
            else:
                owners[id(candidate)] = plugin
    return PluginSet(registry, plugins, owners)
