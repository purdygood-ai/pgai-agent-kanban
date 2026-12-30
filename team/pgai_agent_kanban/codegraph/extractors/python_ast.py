"""
python_ast.py — the Python extractor: definitions and references read with the standard-library ``ast``.

:class:`PythonAstExtractor` (name ``python_ast``) claims ``.py`` and ``.pyi``
files and files whose ``#!`` line names a ``python`` interpreter. It
registers itself into :data:`~.base.REGISTRY` when this module is imported.
It reads one file and records only what that file shows; joining an imported
name to its definition in another file is the builder's job.

Nodes
-----
``module``    one per file, named by the file's dotted path relative to the checkout
              root with the extension dropped (``pkg/sub/mod.py`` is ``pkg.sub.mod``;
              ``pkg/__init__.py`` is ``pkg``), spanning line 1 to the last line.
``class``     every ``class`` statement.
``method``    a ``def`` or ``async def`` directly in a class body.
``function``  every other ``def`` or ``async def``, nested ones included.
``test``      a function or method named ``test_*``, and the module node of a file
              under a ``test``/``tests`` directory or named ``test_*``/``*_test``
              (:func:`~pgai_agent_kanban.codegraph.model.is_test_path`). A test module is
              the one ``test`` node no ``defines`` edge targets.
``external``  a called name this file never defines or imports, one node per name,
              carrying the line of its first call.

Every ``class``, ``method``, ``function`` and ``test`` definition carries a
``signature``: its header as ``ast.unparse`` writes it, on one line, without
decorators, body or trailing colon (``def area(width, height)``,
``async def load(self) -> int``, ``class Rectangle(Shape)``). One with a
docstring carries its ``doc``: the docstring's first line, cleaned as
``ast.get_docstring`` cleans it. Module and ``external`` nodes carry neither.

Every definition has the qualified name ``<module>.<enclosing definitions>.<name>``
(``pkg.mod.Class.method``) and the lines from its ``def``/``class`` keyword to
its last line. Definitions are recorded wherever they appear — under ``if``,
``try`` or ``with``, nested in functions — so the definition count equals the
number of ``FunctionDef``, ``AsyncFunctionDef`` and ``ClassDef`` nodes in the
file's tree. A name defined twice yields two nodes with one qualified name.

Edges
-----
``defines``  from the enclosing module or definition to each definition; resolved.
``imports``  from the importing scope to each imported name: ``import a.b`` targets
             ``a.b``, ``from a import b`` targets ``a.b``, ``from a import *`` targets
             ``a``; relative imports are made absolute against the file's own package.
             Unresolved: the target lives in another file.
``calls``    from the calling scope, for every call whose callee is a name or an
             attribute; from a definition to each of its decorators and from a class
             to each of its bases.
``tests``    from a ``test`` node to every same-module definition or imported name it
             mentions, once per target. A test function owns what its body (and its
             decorators) mention; a test module owns what the rest of the file mentions.

Resolving a callee
------------------
1. A bare name is looked up through the enclosing scopes, innermost first (a
   class body is visible only from the class body itself): a definition there
   gives that definition, resolved; an import binding there gives the imported
   name, unresolved.
2. ``self.name`` and ``cls.name`` give the enclosing class's member when it has one.
3. A dotted name whose first part is an import binding gives the imported
   name with the rest appended (``os.path.join``), unresolved; one whose first
   part is a same-module definition gives that definition's member, resolved.
4. Otherwise an attribute's tail name gives every same-module definition with
   that name, resolved, one edge each.
5. Anything still unmatched targets an ``external`` node named by the bare
   name or attribute tail, unresolved.

A callee with no name (``handlers[key]()``, ``make()()``) records no edge of
its own; calls inside it still do. When a name has several definitions in one
scope, a reference resolves to the last one defined at or above it.

Confidence
----------
A file ``ast`` parses is ``clean``. One it cannot parse — a syntax error, a bad
encoding declaration, null bytes, nesting too deep — is ``unparsed`` with no
nodes or edges, one diagnostic naming the line and the parser's message, and
an ``uncovered_reason`` (``python_ast could not parse broken.py:3: invalid
syntax``), so the builder counts the file as not indexed.
Python's parser does not recover from errors, so ``error-nodes(N)`` never
applies. :meth:`PythonAstExtractor.extract` never raises.

Module bindings
---------------
:func:`module_bindings` reads what a module binds at its top level (outside
every ``def`` and ``class``), for the builder to follow a name a package
re-exports. The import edges do not carry it: an edge keeps the imported name
as its target, whatever name the import binds.

``names``     each bound name to the imported name: ``from a import b`` and
              ``import a.b`` bind the imported name's last part (``b``);
              ``from a import b as c`` binds ``c`` to ``a.b`` and ``import a.b as c``
              binds ``c`` to ``a.b``, neither binding ``b``. A later import of a name
              replaces an earlier one.
``star``      each module a ``from a import *`` names, in source order.
``exported``  the names of a top-level ``__all__`` assigned a literal list or tuple
              of strings; ``None`` when there is none, or it is built any other way.

Public API
----------
``PythonAstExtractor``       the extractor class.
``EXTRACTOR``                the registered instance.
``module_name(path) -> str`` the dotted module name a file path gives.
``ModuleBindings``, ``module_bindings(path, data) -> ModuleBindings | None``
                             what a module binds at its top level; ``None`` for a file
                             the parser rejects.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import pathlib
import warnings
from collections.abc import Iterator

from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractResult, Extractor, line_count
from pgai_agent_kanban.codegraph.model import UNPARSED, Edge, EdgeKind, Node, NodeKind, is_test_path

__all__ = ["EXTRACTOR", "ModuleBindings", "PythonAstExtractor", "module_bindings", "module_name"]

_LANGUAGE = "python"
_SOURCE_SUFFIXES = (".py", ".pyi")
_TEST_FUNCTION_PREFIX = "test_"
_RECEIVER_NAMES = frozenset({"self", "cls"})

type _Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
type _Target = tuple[str, bool]


def module_name(path: str) -> str:
    """The dotted module name of *path*, a file path relative to the checkout root.

    The ``.py``/``.pyi`` extension is dropped and a package's ``__init__`` names
    the package: ``pkg/sub/mod.py`` gives ``pkg.sub.mod``, ``pkg/__init__.py``
    gives ``pkg``, an extensionless script ``bin/tool`` gives ``bin.tool``.
    """
    pure = pathlib.PurePosixPath(path.replace("\\", "/"))
    parts = [part for part in pure.parts if part != "/"]
    if not parts:
        return ""
    if pure.suffix.lower() in _SOURCE_SUFFIXES:
        parts[-1] = parts[-1][: -len(pure.suffix)]
    if len(parts) > 1 and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _package_parts(path: str, module: str) -> list[str]:
    """The package a relative import in *path* starts from, as dotted parts."""
    parts = module.split(".") if module else []
    if pathlib.PurePosixPath(path).stem == "__init__":
        return parts
    return parts[:-1]


def _absolute_module(module: str | None, level: int, package: list[str]) -> str:
    """*module* imported at relative *level* from *package*, as an absolute dotted name.

    A level that climbs above the file's top directory keeps its leading dots.
    """
    if level == 0:
        return module or ""
    climb = level - 1
    if climb > len(package):
        return "." * level + (module or "")
    parts = package[: len(package) - climb]
    if module:
        parts.append(module)
    return ".".join(parts)


def _import_bindings(node: ast.Import | ast.ImportFrom, package: list[str]) -> Iterator[tuple[str | None, str, str]]:
    """Each name *node* imports, as ``(bound name or None, what the name is bound to, imported name)``.

    ``import a.b`` binds ``a`` to ``a`` and imports ``a.b``; ``import a.b as x``
    binds ``x`` to ``a.b``; ``from a import b as c`` binds ``c`` to ``a.b``;
    ``from a import *`` binds nothing and imports ``a``.
    """
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.asname:
                yield alias.asname, alias.name, alias.name
            else:
                top = alias.name.split(".", 1)[0]
                yield top, top, alias.name
        return
    base = _absolute_module(node.module, node.level, package)
    for alias in node.names:
        if alias.name == "*":
            yield None, base, base
            continue
        target = f"{base}.{alias.name}" if base and not base.endswith(".") else f"{base}{alias.name}"
        yield alias.asname or alias.name, target, target


@dataclasses.dataclass(frozen=True)
class ModuleBindings:
    """What a module binds at its top level; see "Module bindings" in the module docstring."""

    names: dict[str, str]
    star: tuple[str, ...] = ()
    exported: tuple[str, ...] | None = None


def _top_level(statements: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Every statement of *statements* and of the blocks nested in them, outside every ``def`` and ``class``."""
    for statement in statements:
        yield statement
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ("body", "orelse", "finalbody"):
            yield from _top_level(getattr(statement, field, None) or [])
        for handler in getattr(statement, "handlers", None) or []:
            yield from _top_level(handler.body)
        for case in getattr(statement, "cases", None) or []:
            yield from _top_level(case.body)


def _literal_names(value: ast.expr) -> tuple[str, ...] | None:
    """The strings of a literal list or tuple of strings, else ``None``."""
    if not isinstance(value, (ast.List, ast.Tuple)):
        return None
    if not all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in value.elts):
        return None
    return tuple(item.value for item in value.elts)  # type: ignore[attr-defined]


def _assigns_all(statement: ast.stmt) -> bool:
    """Whether *statement* binds or changes ``__all__``."""
    if isinstance(statement, ast.Assign):
        return any(isinstance(target, ast.Name) and target.id == "__all__" for target in statement.targets)
    if isinstance(statement, (ast.AugAssign, ast.AnnAssign)):
        return isinstance(statement.target, ast.Name) and statement.target.id == "__all__"
    return False


def module_bindings(path: str, data: bytes) -> ModuleBindings | None:
    """What the module of *path*, with content *data*, binds at its top level; ``None`` when it does not parse."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(data, filename=path)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    package = _package_parts(path, module_name(path))
    names: dict[str, str] = {}
    star: list[str] = []
    exported: tuple[str, ...] | None = None
    try:
        for statement in _top_level(tree.body):
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                # _import_bindings yields one triple per alias, in order.
                for alias, (bound, binding, imported) in zip(
                    statement.names, _import_bindings(statement, package), strict=True
                ):
                    if bound is None:
                        star.append(imported)
                    elif alias.asname:
                        names[bound] = binding
                    else:
                        names[imported.rpartition(".")[2]] = imported
            elif _assigns_all(statement):
                value = getattr(statement, "value", None)
                literal = isinstance(statement, (ast.Assign, ast.AnnAssign)) and value is not None
                exported = _literal_names(value) if literal else None
    except RecursionError:
        return None
    return ModuleBindings(names, tuple(star), exported)


def _dotted_parts(expr: ast.expr) -> list[str] | None:
    """``a.b.c`` as ``["a", "b", "c"]`` when *expr* is a chain of names and attributes, else ``None``."""
    tail: list[str] = []
    while isinstance(expr, ast.Attribute):
        tail.append(expr.attr)
        expr = expr.value
    if not isinstance(expr, ast.Name):
        return None
    return [expr.id, *reversed(tail)]


def _tail_name(expr: ast.expr) -> str | None:
    """The name a callee is called by: a bare name, or an attribute's last part."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _reference_line(expr: ast.expr) -> int:
    """The line a reference sits on: an attribute's tail line, so a chain split over lines names the call's own."""
    if isinstance(expr, ast.Attribute):
        return expr.end_lineno or expr.lineno
    return expr.lineno


def _signature(node: _Definition) -> str:
    """*node*'s header on one line: ``def name(args) -> returns`` or ``class Name(bases)``, no decorators or colon.

    Written by ``ast.unparse``, so the same definition always gives the same
    text whatever its source layout; a header ``ast.unparse`` writes over
    several lines (a multi-line string default) is joined with single spaces.
    """
    header = copy.copy(node)
    header.decorator_list = []
    header.body = [ast.Pass()]
    text = ast.unparse(header).removesuffix("pass").rstrip().removesuffix(":")
    return " ".join(part.strip() for part in text.splitlines() if part.strip())


def _doc_line(node: _Definition) -> str:
    """The first line of *node*'s docstring, stripped; empty when it has none."""
    docstring = ast.get_docstring(node, clean=True)
    if not docstring:
        return ""
    return docstring.splitlines()[0].strip()


@dataclasses.dataclass(eq=False)
class _Scope:
    """One module or definition: what it defines and which names its imports bind."""

    qualified_name: str
    kind: NodeKind
    line: int
    parent: _Scope | None = None
    is_module: bool = False
    definitions: dict[str, list[_Scope]] = dataclasses.field(default_factory=dict)
    imports: dict[str, str] = dataclasses.field(default_factory=dict)

    def member(self, name: str, line: int) -> _Scope | None:
        """The definition of *name* directly in this scope current at *line*: the last one at or above it."""
        candidates = self.definitions.get(name)
        if not candidates:
            return None
        earlier = [scope for scope in candidates if scope.line <= line]
        return earlier[-1] if earlier else candidates[0]


def _definition_kind(node: _Definition, parent: _Scope) -> NodeKind:
    """The node kind of a definition inside *parent*."""
    if isinstance(node, ast.ClassDef):
        return NodeKind.CLASS
    if node.name.startswith(_TEST_FUNCTION_PREFIX):
        return NodeKind.TEST
    if parent.kind is NodeKind.CLASS:
        return NodeKind.METHOD
    return NodeKind.FUNCTION


class _DefinitionPass(ast.NodeVisitor):
    """First pass: every definition's node and ``defines`` edge, the scope tree and the import bindings."""

    def __init__(self, path: str, module: _Scope, package: list[str]) -> None:
        self.path = path
        self.package = package
        self.nodes: list[Node] = []
        self.edges: list[Edge] = []
        self.scopes: dict[int, _Scope] = {}
        self.by_name: dict[str, list[_Scope]] = {}
        self._stack = [module]

    def _visit_definition(self, node: _Definition) -> None:
        parent = self._stack[-1]
        kind = _definition_kind(node, parent)
        scope = _Scope(f"{parent.qualified_name}.{node.name}", kind, node.lineno, parent)
        parent.definitions.setdefault(node.name, []).append(scope)
        self.by_name.setdefault(node.name, []).append(scope)
        self.scopes[id(node)] = scope
        end = node.end_lineno or node.lineno
        self.nodes.append(
            Node(
                kind,
                node.name,
                scope.qualified_name,
                self.path,
                node.lineno,
                end,
                _LANGUAGE,
                signature=_signature(node),
                doc=_doc_line(node),
            )
        )
        self.edges.append(
            Edge(parent.qualified_name, scope.qualified_name, EdgeKind.DEFINES, node.lineno, True, self.path)
        )
        self._stack.append(scope)
        self.generic_visit(node)
        self._stack.pop()

    visit_FunctionDef = _visit_definition
    visit_AsyncFunctionDef = _visit_definition
    visit_ClassDef = _visit_definition

    def _visit_import(self, node: ast.Import | ast.ImportFrom) -> None:
        for bound, binding, _imported in _import_bindings(node, self.package):
            if bound is not None:
                self._stack[-1].imports[bound] = binding

    visit_Import = _visit_import
    visit_ImportFrom = _visit_import


class _ReferencePass(ast.NodeVisitor):
    """Second pass: ``imports``, ``calls`` and ``tests`` edges and the ``external`` nodes they need.

    ``_scopes`` is the lexical scope stack names resolve through; ``_sources``
    is the definition an edge starts from, which is the decorated definition
    while its decorators are read and the class while its bases are read.
    """

    def __init__(self, path: str, module: _Scope, package: list[str], definitions: _DefinitionPass) -> None:
        self.path = path
        self.package = package
        self.module = module
        self.scope_of = definitions.scopes
        self.by_name = definitions.by_name
        self.by_qualified_name = {scope.qualified_name: scope for scope in definitions.scopes.values()}
        self.edges: list[Edge] = []
        self.externals: dict[str, Node] = {}
        self._tested: set[tuple[str, str]] = set()
        self._scopes = [module]
        self._sources = [module]

    # -- edges ---------------------------------------------------------------

    def _edge(self, source: _Scope, target: str, kind: EdgeKind, line: int, resolved: bool) -> None:
        self.edges.append(Edge(source.qualified_name, target, kind, line, resolved, self.path))

    def _external(self, name: str, line: int) -> str:
        """The qualified name of this file's ``external`` node for *name*, created on first use."""
        if name not in self.externals:
            self.externals[name] = Node(NodeKind.EXTERNAL, name, name, self.path, line, line, _LANGUAGE)
        return name

    def _record_call(self, callee: ast.expr, line: int) -> None:
        """A ``calls`` edge from the current source to each target *callee* resolves to."""
        targets = self._lookup(callee, line)
        if targets is None:
            tail = _tail_name(callee)
            if tail is None:
                return
            targets = [(self._external(tail, line), False)]
        for target, resolved in targets:
            self._edge(self._sources[-1], target, EdgeKind.CALLS, line, resolved)

    def _record_mention(self, expr: ast.expr, targets: list[_Target]) -> None:
        """A ``tests`` edge from the owning test to each target, once per pair."""
        owner = self._test_owner()
        if owner is None:
            return
        for target, resolved in targets:
            key = (owner.qualified_name, target)
            if target == owner.qualified_name or key in self._tested:
                continue
            self._tested.add(key)
            self._edge(owner, target, EdgeKind.TESTS, expr.lineno, resolved)

    def _test_owner(self) -> _Scope | None:
        """The test function a mention belongs to, else the test module, else ``None``."""
        for scope in reversed(self._sources):
            if scope.kind is NodeKind.TEST and not scope.is_module:
                return scope
        return self.module if self.module.kind is NodeKind.TEST else None

    # -- resolution ----------------------------------------------------------

    def _lookup_name(self, name: str, line: int) -> _Target | None:
        """*name* through the enclosing scopes: a definition (resolved) or an import binding (unresolved)."""
        for depth, scope in enumerate(reversed(self._scopes)):
            if scope.kind is NodeKind.CLASS and depth > 0:
                continue
            member = scope.member(name, line)
            if member is not None:
                return member.qualified_name, True
            if name in scope.imports:
                return scope.imports[name], False
        return None

    def _enclosing_class(self) -> _Scope | None:
        """The innermost class around the current scope, stopping at the module."""
        for scope in reversed(self._scopes):
            if scope.kind is NodeKind.CLASS:
                return scope
        return None

    def _lookup(self, expr: ast.expr, line: int) -> list[_Target] | None:
        """The definitions or imported names *expr* refers to, or ``None`` when this file shows none."""
        if isinstance(expr, ast.Name):
            hit = self._lookup_name(expr.id, line)
            return [hit] if hit else None
        if not isinstance(expr, ast.Attribute):
            return None
        parts = _dotted_parts(expr)
        if parts is not None:
            root, rest = parts[0], parts[1:]
            if root in _RECEIVER_NAMES and len(rest) == 1:
                owner = self._enclosing_class()
                member = owner.member(rest[0], line) if owner else None
                if member is not None:
                    return [(member.qualified_name, True)]
            hit = self._lookup_name(root, line)
            if hit is not None:
                target, resolved = hit
                if not resolved:
                    return [(".".join([target, *rest]), False)]
                scope = self.by_qualified_name.get(target)
                for name in rest:
                    scope = scope.member(name, line) if scope else None
                if scope is not None:
                    return [(scope.qualified_name, True)]
        candidates = self.by_name.get(expr.attr)
        if candidates:
            return [(scope.qualified_name, True) for scope in candidates]
        return None

    # -- visitors ------------------------------------------------------------

    def _visit_definition(self, node: _Definition) -> None:
        scope = self.scope_of[id(node)]
        self._sources.append(scope)
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                self._record_call(decorator, _reference_line(decorator))
            self.visit(decorator)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                named = base.value if isinstance(base, ast.Subscript) else base
                if not isinstance(named, ast.Call):
                    self._record_call(named, _reference_line(named))
                self.visit(base)
            for keyword in node.keywords:
                self.visit(keyword)
        self._sources.pop()
        if not isinstance(node, ast.ClassDef):
            self.visit(node.args)
            if node.returns is not None:
                self.visit(node.returns)
        for type_param in node.type_params:
            self.visit(type_param)
        self._scopes.append(scope)
        self._sources.append(scope)
        for statement in node.body:
            self.visit(statement)
        self._sources.pop()
        self._scopes.pop()

    visit_FunctionDef = _visit_definition
    visit_AsyncFunctionDef = _visit_definition
    visit_ClassDef = _visit_definition

    def _visit_import(self, node: ast.Import | ast.ImportFrom) -> None:
        for _bound, _binding, imported in _import_bindings(node, self.package):
            self._edge(self._sources[-1], imported, EdgeKind.IMPORTS, node.lineno, False)

    visit_Import = _visit_import
    visit_ImportFrom = _visit_import

    def visit_Call(self, node: ast.Call) -> None:
        self._record_call(node.func, _reference_line(node.func))
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            targets = self._lookup(node, node.lineno)
            if targets:
                self._record_mention(node, targets)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load) and _dotted_parts(node) is not None:
            targets = self._lookup(node, _reference_line(node))
            if targets:
                self._record_mention(node, targets)
                return
        self.generic_visit(node)


def _unparsed(path: str, line: int | None, reason: str) -> ExtractResult:
    """The result for a file the parser rejected: no nodes or edges, one diagnostic, and why it is not indexed."""
    where = f"{path}:{line}" if line else path
    return ExtractResult(
        diagnostics=(f"{where}: python_ast could not parse the file: {reason}",),
        confidence=UNPARSED,
        uncovered_reason=f"python_ast could not parse {where}: {reason}",
    )


class PythonAstExtractor(Extractor):
    """Reads Python source with the standard-library ``ast``; see the module docstring for what it records."""

    name = "python_ast"
    language = _LANGUAGE
    extensions = _SOURCE_SUFFIXES
    interpreters = ("python",)

    def extract(self, path: str, data: bytes) -> ExtractResult:
        """Parse *data*, the content of *path*, into nodes and edges; an unparseable file is ``unparsed``."""
        try:
            with warnings.catch_warnings():
                # Invalid escape sequences and similar warnings say nothing about the graph.
                warnings.simplefilter("ignore")
                tree = ast.parse(data, filename=path)
        except SyntaxError as exc:
            return _unparsed(path, exc.lineno, exc.msg or str(exc))
        except (ValueError, RecursionError, MemoryError) as exc:
            return _unparsed(path, None, str(exc) or type(exc).__name__)
        try:
            return self._read(path, data, tree)
        except RecursionError:
            return _unparsed(path, None, "the file nests too deeply to walk")

    def _read(self, path: str, data: bytes, tree: ast.Module) -> ExtractResult:
        """The nodes and edges of a parsed *tree*."""
        qualified = module_name(path)
        kind = NodeKind.TEST if is_test_path(path) else NodeKind.MODULE
        module = _Scope(qualified, kind, 1, is_module=True)
        package = _package_parts(path, qualified)
        definitions = _DefinitionPass(path, module, package)
        definitions.visit(tree)
        references = _ReferencePass(path, module, package, definitions)
        references.visit(tree)
        name = qualified.rsplit(".", 1)[-1]
        module_node = Node(kind, name, qualified, path, 1, line_count(data), _LANGUAGE)
        nodes = (module_node, *definitions.nodes, *references.externals.values())
        return ExtractResult(nodes=nodes, edges=(*definitions.edges, *references.edges))


#: The registered instance: the registry hands Python files to it.
EXTRACTOR = REGISTRY.register(PythonAstExtractor())
