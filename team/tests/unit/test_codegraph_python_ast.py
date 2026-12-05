"""
test_codegraph_python_ast.py
============================
Unit tests for pgai_agent_kanban.codegraph.extractors.python_ast — the Python
extractor built on the standard-library ast:

  - The shared registry hands .py and .pyi files, and files with a python
    shebang, to the python_ast extractor.
  - Functions, async functions, methods and classes become nodes with
    qualified names module.Class.method, carrying file, lines and language;
    each is the target of a defines edge from its enclosing scope.
  - A call resolves to a same-module definition (resolved), to an imported
    name (unresolved, no external node), or else to an external node;
    imports become imports edges; decorators and class bases become calls.
  - Every class, method and function carries its header on one line as its
    signature (no decorators, body or colon, a multi-line header joined) and
    its docstring's first line as its doc; one with no docstring, and every
    module and external node, keeps the doc (and the latter the signature) empty.
  - Functions named test_* and modules on a test path are kind test, with a
    tests edge to every same-module definition or imported name they mention.
  - A file the parser rejects is unparsed with one diagnostic and an uncovered
    reason naming the file, line and parser message, and never raises; a
    file it parses has no uncovered reason.
  - Over the repository's own team/ Python files the definition count equals
    a direct ast count, and every file is clean.
"""

from __future__ import annotations

import ast
import pathlib
import textwrap
import warnings

import pytest

from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractResult
from pgai_agent_kanban.codegraph.extractors.python_ast import EXTRACTOR, PythonAstExtractor, module_name
from pgai_agent_kanban.codegraph.model import CLEAN, UNPARSED, EdgeKind, NodeKind

_TEAM_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _extract(source: str, path: str = "pkg/mod.py") -> ExtractResult:
    return EXTRACTOR.extract(path, textwrap.dedent(source).encode("utf-8"))


def _node(result: ExtractResult, qualified_name: str):
    matches = [node for node in result.nodes if node.qualified_name == qualified_name]
    assert len(matches) == 1, f"expected one node {qualified_name!r}, got {matches}; nodes: {result.nodes}"
    return matches[0]


def _edges(result: ExtractResult, kind: EdgeKind, source: str | None = None) -> list[tuple[str, str, int, bool]]:
    return [
        (edge.source, edge.target, edge.line, edge.resolved)
        for edge in result.edges
        if edge.kind is kind and (source is None or edge.source == source)
    ]


def _externals(result: ExtractResult) -> set[str]:
    return {node.qualified_name for node in result.nodes if node.kind is NodeKind.EXTERNAL}


# ---------------------------------------------------------------------------
# Registration and module names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("pkg/mod.py", b""),
        ("pkg/stubs.pyi", b""),
        ("bin/tool", b"#!/usr/bin/env python3\nprint(1)\n"),
        ("bin/tool", b"#!/usr/bin/python3.12 -u\n"),
    ],
)
def test_registry_hands_python_files_to_python_ast(path, data):
    classification = REGISTRY.classify(path, data)
    assert classification.extractor is EXTRACTOR, f"{path} was not claimed by python_ast: {classification}"
    assert classification.language == "python"
    assert isinstance(EXTRACTOR, PythonAstExtractor)
    assert EXTRACTOR.name == "python_ast"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("pkg/sub/mod.py", "pkg.sub.mod"),
        ("pkg/__init__.py", "pkg"),
        ("mod.pyi", "mod"),
        ("bin/tool", "bin.tool"),
        ("./pkg/mod.py", "pkg.mod"),
    ],
)
def test_module_name_is_the_dotted_path_without_extension(path, expected):
    assert module_name(path) == expected


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------

_DEFINITIONS = """\
def plain(value):
    def nested():
        return value
    return nested


async def fetch():
    return 1


class Shape:
    def area(self):
        return 0

    async def load(self):
        return 2

    class Inner:
        pass


if True:
    def conditional():
        pass
"""


@pytest.mark.parametrize(
    ("qualified_name", "kind", "line_start", "line_end"),
    [
        ("pkg.mod.plain", NodeKind.FUNCTION, 1, 4),
        ("pkg.mod.plain.nested", NodeKind.FUNCTION, 2, 3),
        ("pkg.mod.fetch", NodeKind.FUNCTION, 7, 8),
        ("pkg.mod.Shape", NodeKind.CLASS, 11, 19),
        ("pkg.mod.Shape.area", NodeKind.METHOD, 12, 13),
        ("pkg.mod.Shape.load", NodeKind.METHOD, 15, 16),
        ("pkg.mod.Shape.Inner", NodeKind.CLASS, 18, 19),
        ("pkg.mod.conditional", NodeKind.FUNCTION, 23, 24),
    ],
)
def test_definitions_become_nodes_with_qualified_names_and_lines(qualified_name, kind, line_start, line_end):
    result = _extract(_DEFINITIONS)
    node = _node(result, qualified_name)
    assert (node.kind, node.line_start, node.line_end) == (kind, line_start, line_end)
    assert (node.file, node.language) == ("pkg/mod.py", "python")
    assert node.name == qualified_name.rsplit(".", 1)[-1]
    assert result.confidence == CLEAN and result.diagnostics == ()


def test_module_node_spans_the_file_and_defines_each_top_level_definition():
    result = _extract(_DEFINITIONS)
    module = _node(result, "pkg.mod")
    assert (module.kind, module.name, module.line_start, module.line_end) == (NodeKind.MODULE, "mod", 1, 24)
    defines = _edges(result, EdgeKind.DEFINES)
    assert ("pkg.mod", "pkg.mod.plain", 1, True) in defines
    assert ("pkg.mod.plain", "pkg.mod.plain.nested", 2, True) in defines
    assert ("pkg.mod.Shape", "pkg.mod.Shape.area", 12, True) in defines
    assert ("pkg.mod", "pkg.mod.conditional", 23, True) in defines
    assert len(defines) == 8


def test_a_name_defined_twice_yields_two_nodes_and_references_take_the_latest_above():
    result = _extract("""\
        def pick():
            return 1
        first = pick()
        def pick():
            return 2
        second = pick()
        """)
    picks = [node for node in result.nodes if node.qualified_name == "pkg.mod.pick"]
    assert [node.line_start for node in picks] == [1, 4]
    assert _edges(result, EdgeKind.CALLS) == [
        ("pkg.mod", "pkg.mod.pick", 3, True),
        ("pkg.mod", "pkg.mod.pick", 6, True),
    ]


# ---------------------------------------------------------------------------
# Signatures and docstrings
# ---------------------------------------------------------------------------

_SIGNATURES = '''\
"""The module docstring."""


@decorated(1)
def documented(width: int, height: int = 2) -> int:
    """

    The area,   first line.
    More detail.
    """
    return width * height


def bare(value):
    # A comment is not a docstring.
    return value


async def fetch[T](
    source: T,  # a comment inside the header
    *,
    retries=3,
    **options,
) -> list[T]:
    \'\'\'Fetch once.\'\'\'
    return [source]


class Shape(Base, metaclass=Meta):
    """A shape."""

    def area(self):
        "One-line string docstring."
        return 0

    def test_area(self):
        pass


def multiline_default(text="first\\nsecond", fmt=f"""a
{b}"""):
    pass
'''


@pytest.mark.parametrize(
    ("qualified_name", "signature", "doc"),
    [
        ("pkg.mod.documented", "def documented(width: int, height: int=2) -> int", "The area,   first line."),
        ("pkg.mod.bare", "def bare(value)", ""),
        ("pkg.mod.fetch", "async def fetch[T](source: T, *, retries=3, **options) -> list[T]", "Fetch once."),
        ("pkg.mod.Shape", "class Shape(Base, metaclass=Meta)", "A shape."),
        ("pkg.mod.Shape.area", "def area(self)", "One-line string docstring."),
        ("pkg.mod.Shape.test_area", "def test_area(self)", ""),
        ("pkg.mod.multiline_default", "def multiline_default(text='first\\nsecond', fmt=f'a\\n{b}')", ""),
    ],
    ids=["docstring", "no-docstring", "multi-line-header", "class", "method", "test-method", "multi-line-default"],
)
def test_definitions_carry_a_one_line_signature_and_their_docstrings_first_line(qualified_name, signature, doc):
    node = _node(_extract(_SIGNATURES), qualified_name)
    assert (node.signature, node.doc) == (signature, doc)
    assert "\n" not in node.signature and "\n" not in node.doc


def test_module_and_external_nodes_carry_neither_signature_nor_doc():
    result = _extract(_SIGNATURES)
    others = [node for node in result.nodes if node.kind in (NodeKind.MODULE, NodeKind.EXTERNAL)]
    assert {node.kind for node in others} == {NodeKind.MODULE, NodeKind.EXTERNAL}
    assert [(node.qualified_name, node.signature, node.doc) for node in others if node.signature or node.doc] == []


def test_signatures_and_docs_are_the_same_on_every_extraction():
    first, second = _extract(_SIGNATURES), _extract(_SIGNATURES)
    assert [(n.signature, n.doc) for n in first.nodes] == [(n.signature, n.doc) for n in second.nodes]


# ---------------------------------------------------------------------------
# Calls: same module, imported name, external
# ---------------------------------------------------------------------------

_CALLS = """\
import json
import pkg.codec as codec
from pkg.tools import shape_of


def helper():
    return 1


def caller(item):
    helper()
    later()
    shape_of(item)
    json.dumps(item)
    codec.encode(item)
    print(item)
    item.strip()
    handlers[item]()


def later():
    return 2


class Box:
    def open(self):
        self.close()
        Box.close()

    def close(self):
        return helper()
"""


@pytest.mark.parametrize(
    ("source", "target", "line", "resolved"),
    [
        pytest.param("pkg.mod.caller", "pkg.mod.helper", 11, True, id="same-module-bare-name"),
        pytest.param("pkg.mod.caller", "pkg.mod.later", 12, True, id="same-module-defined-below"),
        pytest.param("pkg.mod.caller", "pkg.tools.shape_of", 13, False, id="imported-name"),
        pytest.param("pkg.mod.caller", "json.dumps", 14, False, id="imported-module-attribute"),
        pytest.param("pkg.mod.caller", "pkg.codec.encode", 15, False, id="imported-alias-attribute"),
        pytest.param("pkg.mod.caller", "print", 16, False, id="external-bare-name"),
        pytest.param("pkg.mod.caller", "strip", 17, False, id="external-attribute-tail"),
        pytest.param("pkg.mod.Box.open", "pkg.mod.Box.close", 27, True, id="self-method"),
        pytest.param("pkg.mod.Box.open", "pkg.mod.Box.close", 28, True, id="class-attribute"),
        pytest.param("pkg.mod.Box.close", "pkg.mod.helper", 31, True, id="method-to-module-function"),
    ],
)
def test_calls_resolve_to_same_module_imported_or_external(source, target, line, resolved):
    result = _extract(_CALLS)
    calls = _edges(result, EdgeKind.CALLS)
    assert (source, target, line, resolved) in calls, f"missing calls edge; calls: {calls}"


def test_only_unmatched_names_become_external_nodes_and_a_nameless_callee_records_no_edge():
    result = _extract(_CALLS)
    assert _externals(result) == {"print", "strip"}
    external = _node(result, "print")
    assert (external.name, external.file, external.line_start, external.line_end) == ("print", "pkg/mod.py", 16, 16)
    caller_targets = [target for _source, target, _line, _resolved in _edges(result, EdgeKind.CALLS, "pkg.mod.caller")]
    assert len(caller_targets) == 7, caller_targets


def test_an_attribute_tail_matching_several_definitions_calls_each():
    result = _extract("""\
        class Reader:
            def run(self):
                pass

        class Writer:
            def run(self):
                pass

        def drive(worker):
            worker.run()
        """)
    assert sorted(_edges(result, EdgeKind.CALLS, "pkg.mod.drive")) == [
        ("pkg.mod.drive", "pkg.mod.Reader.run", 10, True),
        ("pkg.mod.drive", "pkg.mod.Writer.run", 10, True),
    ]


def test_a_chained_call_split_over_lines_carries_the_line_of_its_own_name():
    result = _extract("""\
        def build(query):
            return (
                query
                .where()
            )
        """)
    assert _edges(result, EdgeKind.CALLS) == [("pkg.mod.build", "where", 4, False)]


# ---------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "statement", "targets"),
    [
        ("pkg/sub/mod.py", "import os.path", ["os.path"]),
        ("pkg/sub/mod.py", "import pkg.store as store", ["pkg.store"]),
        (
            "pkg/sub/mod.py",
            "from pkg.store import open_store, close_store",
            ["pkg.store.open_store", "pkg.store.close_store"],
        ),
        ("pkg/sub/mod.py", "from pkg.store import *", ["pkg.store"]),
        ("pkg/sub/mod.py", "from .sibling import thing", ["pkg.sub.sibling.thing"]),
        ("pkg/sub/mod.py", "from .. import parent", ["pkg.parent"]),
        ("pkg/sub/__init__.py", "from .child import thing", ["pkg.sub.child.thing"]),
        ("top.py", "from ...far import thing", ["...far.thing"]),
    ],
)
def test_imports_become_unresolved_imports_edges(path, statement, targets):
    result = EXTRACTOR.extract(path, statement.encode("utf-8") + b"\n")
    module = module_name(path)
    assert _edges(result, EdgeKind.IMPORTS) == [(module, target, 1, False) for target in targets]
    assert result.confidence == CLEAN


def test_an_import_inside_a_function_is_owned_by_that_function_and_binds_there():
    result = _extract("""\
        def lazy():
            import pkg.heavy as heavy
            heavy.run()
        """)
    assert _edges(result, EdgeKind.IMPORTS) == [("pkg.mod.lazy", "pkg.heavy", 2, False)]
    assert _edges(result, EdgeKind.CALLS) == [("pkg.mod.lazy", "pkg.heavy.run", 3, False)]


# ---------------------------------------------------------------------------
# Decorators and class bases
# ---------------------------------------------------------------------------

_DECORATED = """\
import functools
from pkg.base import Model


def register(func):
    return func


class Base:
    pass


@register
@functools.cache
def cached():
    pass


@functools.lru_cache(maxsize=4)
def bounded():
    pass


class Child(Base, Model, Generic[T], metaclass=Meta):
    @property
    def size(self):
        return 0
"""


@pytest.mark.parametrize(
    ("source", "target", "line", "resolved"),
    [
        pytest.param("pkg.mod.cached", "pkg.mod.register", 13, True, id="decorator-same-module"),
        pytest.param("pkg.mod.cached", "functools.cache", 14, False, id="decorator-imported-attribute"),
        pytest.param("pkg.mod.bounded", "functools.lru_cache", 19, False, id="decorator-call"),
        pytest.param("pkg.mod.Child", "pkg.mod.Base", 24, True, id="base-same-module"),
        pytest.param("pkg.mod.Child", "pkg.base.Model", 24, False, id="base-imported"),
        pytest.param("pkg.mod.Child", "Generic", 24, False, id="base-subscripted-external"),
        pytest.param("pkg.mod.Child.size", "property", 25, False, id="method-decorator-external"),
    ],
)
def test_decorators_and_class_bases_become_calls_edges(source, target, line, resolved):
    result = _extract(_DECORATED)
    calls = _edges(result, EdgeKind.CALLS)
    assert (source, target, line, resolved) in calls, f"missing calls edge; calls: {calls}"


def test_a_decorator_or_base_is_recorded_once():
    result = _extract(_DECORATED)
    assert len(_edges(result, EdgeKind.CALLS, "pkg.mod.cached")) == 2
    assert len(_edges(result, EdgeKind.CALLS, "pkg.mod.bounded")) == 1
    assert len(_edges(result, EdgeKind.CALLS, "pkg.mod.Child")) == 3


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

_TEST_MODULE = """\
import pytest
from pkg.shapes import area, Square


def make_square():
    return Square(2)


def test_area():
    assert area(make_square()) == 4
    assert area(make_square()) == 4


class TestSquare:
    def test_side(self):
        self.check(Square)

    def check(self, kind):
        print(kind)


@pytest.mark.parametrize("n", [1])
def test_with_parameters(n):
    assert n
"""


@pytest.mark.parametrize(
    ("path", "module_kind"),
    [
        ("tests/check_shapes.py", NodeKind.TEST),
        ("pkg/test_shapes.py", NodeKind.TEST),
        ("pkg/shapes_test.py", NodeKind.TEST),
        ("pkg/shapes.py", NodeKind.MODULE),
    ],
)
def test_a_module_on_a_test_path_is_kind_test(path, module_kind):
    result = EXTRACTOR.extract(path, b"x = 1\n")
    assert _node(result, module_name(path)).kind is module_kind


def test_functions_and_methods_named_test_are_kind_test_and_helpers_keep_their_kind():
    result = _extract(_TEST_MODULE, "tests/test_shapes.py")
    kinds = {node.qualified_name: node.kind for node in result.nodes if node.kind is not NodeKind.EXTERNAL}
    assert kinds == {
        "tests.test_shapes": NodeKind.TEST,
        "tests.test_shapes.make_square": NodeKind.FUNCTION,
        "tests.test_shapes.test_area": NodeKind.TEST,
        "tests.test_shapes.TestSquare": NodeKind.CLASS,
        "tests.test_shapes.TestSquare.test_side": NodeKind.TEST,
        "tests.test_shapes.TestSquare.check": NodeKind.METHOD,
        "tests.test_shapes.test_with_parameters": NodeKind.TEST,
    }
    defined = {target for _source, target, _line, _resolved in _edges(result, EdgeKind.DEFINES)}
    test_modules = [n for n in result.nodes if n.kind is NodeKind.TEST and n.qualified_name not in defined]
    assert [n.qualified_name for n in test_modules] == ["tests.test_shapes"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "tests.test_shapes.test_area",
            [
                ("tests.test_shapes.test_area", "pkg.shapes.area", 10, False),
                ("tests.test_shapes.test_area", "tests.test_shapes.make_square", 10, True),
            ],
            id="test-function-once-per-target",
        ),
        pytest.param(
            "tests.test_shapes.TestSquare.test_side",
            [
                ("tests.test_shapes.TestSquare.test_side", "tests.test_shapes.TestSquare.check", 16, True),
                ("tests.test_shapes.TestSquare.test_side", "pkg.shapes.Square", 16, False),
            ],
            id="test-method",
        ),
        pytest.param(
            "tests.test_shapes.test_with_parameters",
            [("tests.test_shapes.test_with_parameters", "pytest.mark.parametrize", 22, False)],
            id="test-decorator",
        ),
        pytest.param(
            "tests.test_shapes",
            [("tests.test_shapes", "pkg.shapes.Square", 6, False)],
            id="test-module-owns-helpers",
        ),
    ],
)
def test_a_test_has_a_tests_edge_to_every_symbol_it_mentions(source, expected):
    result = _extract(_TEST_MODULE, "tests/test_shapes.py")
    assert _edges(result, EdgeKind.TESTS, source) == expected


def test_tests_edges_skip_external_names_and_non_test_files_have_none():
    result = _extract(_TEST_MODULE, "tests/test_shapes.py")
    assert "print" in _externals(result)
    assert all(target != "print" for _s, target, _l, _r in _edges(result, EdgeKind.TESTS))
    assert _edges(_extract(_CALLS), EdgeKind.TESTS) == []


# ---------------------------------------------------------------------------
# Unparseable files
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "line_hint"),
    [
        pytest.param(b"def broken(:\n    pass\n", "pkg/mod.py:1:", id="syntax-error"),
        pytest.param(b"x = 1\nif x\n", "pkg/mod.py:2:", id="syntax-error-later-line"),
        pytest.param(b"x = 1\x00\n", "pkg/mod.py", id="null-byte"),
        pytest.param(b"# -*- coding: no-such-codec -*-\nx = 1\n", "pkg/mod.py", id="bad-encoding"),
        pytest.param(b"x = " + b"(" * 300 + b")" * 300 + b"\n", "pkg/mod.py", id="too-deep"),
    ],
)
def test_an_unparseable_file_is_unparsed_with_a_diagnostic_and_never_raises(data, line_hint):
    result = EXTRACTOR.extract("pkg/mod.py", data)
    assert result.confidence == UNPARSED
    assert (result.nodes, result.edges) == ((), ())
    assert len(result.diagnostics) == 1 and result.diagnostics[0].startswith(line_hint), result.diagnostics
    assert result.uncovered_reason.startswith(f"python_ast could not parse {line_hint}"), result.uncovered_reason


def test_invalid_escape_warnings_leave_a_file_clean():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = EXTRACTOR.extract("pkg/mod.py", b'pattern = "\\d+"\n')
    assert result.confidence == CLEAN and result.diagnostics == () and result.uncovered_reason == ""


# ---------------------------------------------------------------------------
# Parity with a direct ast count over this repository's Python files
# ---------------------------------------------------------------------------


def _python_files(root: pathlib.Path) -> list[pathlib.Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def test_definition_count_over_the_repository_equals_a_direct_ast_count():
    files = _python_files(_TEAM_ROOT)
    assert len(files) > 100, f"expected the repository's Python files under {_TEAM_ROOT}, found {len(files)}"
    direct = extracted = 0
    not_clean: list[str] = []
    for path in files:
        data = path.read_bytes()
        relative = path.relative_to(_TEAM_ROOT).as_posix()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(data)
        direct += sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in ast.walk(tree))
        result = EXTRACTOR.extract(relative, data)
        if result.confidence != CLEAN:
            not_clean.append(f"{relative}: {result.confidence} {result.diagnostics}")
        defined = {edge.target for edge in result.edges if edge.kind is EdgeKind.DEFINES}
        extracted += sum(1 for node in result.nodes if node.qualified_name in defined)
    assert not_clean == []
    assert extracted == direct, f"python_ast found {extracted} definitions, ast.walk found {direct}"
