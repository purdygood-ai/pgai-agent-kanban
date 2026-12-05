"""
test_codegraph_generic_treesitter.py
====================================
Unit tests for pgai_agent_kanban.codegraph.extractors.generic_treesitter — the
extractor that reads every language with a shipped tag query through
tree-sitter-language-pack:

  - Golden answers, one parametrised case per language: each fixture
    repository under tests/fixtures/codegraph/<language>/ with a golden set at
    tests/fixtures/codegraph/golden/<language>.json builds ``available``, and
    where, callers, callees and tests-for for every symbol in the set equal
    the recorded answers, its ``imports`` edges equal the set's ``imports``
    list when it has one, and its status line shows the extraction mode with
    no mention of the language pack. A new language adds its fixture and its
    golden file; the case appears with no edit here. The Rust, Go, Java,
    JavaScript and TypeScript sets each hold a method qualified by its type
    (impl type, receiver type, class) and an import; the TypeScript fixture's
    .tsx file is indexed clean.
  - Registration: one extractor per shipped query, claiming the extensions
    EXTENSION_LANGUAGES maps to its language (C: .c and .h; JavaScript: .js,
    .mjs, .cjs, .jsx and the node shebang; TypeScript: .ts and .tsx),
    extraction mode tree-sitter; a .tsx file reads with the tsx grammar and
    every other file with its language's own; a query whose language maps to
    no extension, or whose claim is held, registers nothing and says why.
  - Extraction (C): definitions with file and lines, a container-qualified
    name for a nested definition, calls resolved to a same-file definition,
    a call to a name the file defines nowhere an external node, an include an
    imports edge; a syntax error records error-nodes(N) with a diagnostic per
    region and the build still succeeds; a grammar that will not load or a
    query that will not compile leaves the file unparsed with the reason,
    as a diagnostic and as the result's uncovered_reason, and a dialect
    grammar that will not load leaves only its own files unparsed; nothing
    it is given makes it raise.
  - Extraction (Go, Rust, Java, JavaScript, TypeScript): a method is
    qualified by its receiver, impl type or class, its defines edge running
    from that type when the file defines it.
  - Extraction (TSX): a valid .tsx file is clean, where the same text read
    with the plain typescript grammar records error nodes.
  - With tree_sitter_language_pack unimportable (missing, or present and
    raising a bare ImportError), load_extractors skips the module with its
    reason, and for each of the C, Rust, Go, Java, JavaScript and TypeScript
    fixtures its files are uncovered and its state is unavailable naming the
    missing pack, in the state reason, the status line (``rust: no extractor
    (language pack not installed), ...``) and the status JSON alike, and a build of the pybash
    fixture answers exactly as one with every importable extractor loaded, its
    status naming no reason.
  - With the pack importable but get_language stubbed to fail (a shim pack
    first on PYTHONPATH, so no grammar is fetched): the Go fixture's files
    are not indexed, refresh and status exit 3 naming the load failure, and
    status read back from the recorded verdict says the same; where Add is
    not a complete answer. A Python and bash root holding one Go file builds
    partial, its status naming the load failure, and where Add answers
    incomplete with a gap naming the Go file.

The with-pack cases skip when tree_sitter_language_pack is not installed
(it is optional: requirements-codegraph-languages.txt), or when it cannot
load the grammar a case needs (the pack fetches grammars on first use).
The pack-unimportable cases run in a subprocess of their own.

Each checkout is a copy of a fixture under tmp_path, and each kanban root a
throwaway directory under tmp_path passed explicitly.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.codegraph import __main__ as cli
from pgai_agent_kanban.codegraph import builder, census, query
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractorRegistry, Extractor, load_extractors
from pgai_agent_kanban.codegraph.model import CLEAN, UNPARSED, ConfidenceKind, EdgeKind, NodeKind
from pgai_agent_kanban.codegraph.store import GraphStore
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_ROOT = pathlib.Path(__file__).resolve().parents[2]
_FIXTURES = _TEAM_ROOT / "tests" / "fixtures" / "codegraph"
_GOLDEN_DIR = _FIXTURES / "golden"
_MODULE = "pgai_agent_kanban.codegraph.extractors.generic_treesitter"
_PACK = "tree_sitter_language_pack"
_PACK_ABSENT = "language pack not installed"
_PROJECT = "sample"
_QUESTIONS = ("where", "callers", "callees", "tests-for")
_WALK_QUESTIONS = frozenset({"callers", "callees", "tests-for"})
# The hit fields a golden answer records; an edge hit adds the walk fields.
_HIT_FIELDS = ("kind", "qualified_name", "file", "line", "confidence")
_EDGE_FIELDS = ("depth", "relation", "resolved", "via")
_GOLDEN_LANGUAGES = sorted(path.stem for path in _GOLDEN_DIR.glob("*.json"))
_PYBASH_SYMBOLS = ("area", "greet", "lib/common.sh::greet", "shapes.geometry.Rectangle", "bin/cleanup.sh")


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path, so a plain fixture copy is walked, not listed by git."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    return root


def _require_grammar(language: str):
    """The loaded generic module once *language*'s grammar loads; skips when the optional pack cannot provide it."""
    if importlib.util.find_spec(_PACK) is None:
        pytest.skip(f"{_PACK} is not installed (optional: pip install -r requirements-codegraph-languages.txt)")
    skipped = load_extractors()
    assert _MODULE not in skipped, skipped
    import tree_sitter_language_pack

    try:
        tree_sitter_language_pack.get_language(language)
    except Exception as exc:  # noqa: BLE001 - any pack failure to provide the grammar is the optional dependency.
        pytest.skip(f"{_PACK} could not load the {language} grammar ({type(exc).__name__}: {exc})")
    from pgai_agent_kanban.codegraph.extractors import generic_treesitter

    return generic_treesitter


@pytest.fixture
def generic():
    """The generic module with the C grammar loadable."""
    return _require_grammar("c")


def _copy(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / name, root)
    return root


def _project(hit: dict) -> dict:
    """A hit reduced to the fields a golden answer records."""
    fields = _HIT_FIELDS + (_EDGE_FIELDS if "depth" in hit else ())
    return {field: hit[field] for field in fields}


def golden_answers(root: pathlib.Path, kanban: pathlib.Path, symbols, depth: int) -> dict:
    """Every question's outcome and projected hits for each of *symbols*, as a golden file records them."""
    answers = {}
    for symbol in symbols:
        answers[symbol] = {}
        for question in _QUESTIONS:
            extra = {"depth": depth} if question in _WALK_QUESTIONS else {}
            result = query.ask(question, _PROJECT, symbol, root=root, kanban_root=kanban, **extra)
            answers[symbol][question] = {
                "outcome": result["outcome"],
                "hits": [_project(hit) for hit in result["hits"]],
            }
    return answers


def golden_imports(graph: pathlib.Path) -> list[dict]:
    """Every ``imports`` edge in the built *graph*, as a golden file's ``imports`` list records them."""
    with GraphStore(graph) as store:
        edges = [edge for edge in store.edges() if edge.kind == EdgeKind.IMPORTS.value]
    fields = [
        {"file": e.file, "source": e.source, "target": e.target, "line": e.line, "resolved": e.resolved} for e in edges
    ]
    return sorted(fields, key=lambda edge: (edge["file"], edge["line"], edge["target"]))


# ---------------------------------------------------------------------------
# Golden answers, one case per language
# ---------------------------------------------------------------------------


def test_every_golden_set_has_a_fixture_and_a_shipped_query():
    assert _GOLDEN_LANGUAGES, f"no golden answer set under {_GOLDEN_DIR}"
    queries = _TEAM_ROOT / "pgai_agent_kanban" / "codegraph" / "extractors" / "queries"
    for language in _GOLDEN_LANGUAGES:
        golden = json.loads((_GOLDEN_DIR / f"{language}.json").read_text(encoding="utf-8"))
        assert (_FIXTURES / golden["fixture"]).is_dir(), f"{language}: no fixture {golden['fixture']}"
        assert (queries / f"{language}.scm").is_file(), f"{language}: no shipped query {language}.scm"
        assert golden["answers"], f"{language}: the golden set names no symbol"


@pytest.mark.parametrize("language", _GOLDEN_LANGUAGES)
def test_a_fixture_builds_available_and_answers_as_its_golden_set(tmp_path, kanban, language):
    _require_grammar(language)
    golden = json.loads((_GOLDEN_DIR / f"{language}.json").read_text(encoding="utf-8"))
    root = _copy(tmp_path, golden["fixture"])
    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    assert result.built, result
    assert result.verdict.state.value == golden["state"] == "available", result.verdict
    status = query.status(_PROJECT, root=root, kanban_root=kanban)
    entry = next(item for item in status["coverage"]["languages"] if item["language"] == language)
    assert (entry["not_indexed"], entry["mode"]) == (0, "tree-sitter"), entry
    actual = golden_answers(root, kanban, golden["answers"], golden["depth"])
    for symbol, expected in golden["answers"].items():
        for question in _QUESTIONS:
            assert actual[symbol][question] == expected[question], (
                f"{language}: {question} {symbol} differs from {_GOLDEN_DIR / (language + '.json')}\n"
                f"actual:   {json.dumps(actual[symbol][question], indent=1)}\n"
                f"expected: {json.dumps(expected[question], indent=1)}"
            )
    if "imports" in golden:
        assert golden_imports(result.graph) == golden["imports"], f"{language}: imports edges differ"


@pytest.mark.parametrize("language", ["rust", "go", "java", "javascript", "typescript"])
def test_a_golden_set_holds_a_method_qualified_by_its_type_and_an_import(language):
    golden = json.loads((_GOLDEN_DIR / f"{language}.json").read_text(encoding="utf-8"))
    methods = {
        hit["qualified_name"]
        for answers in golden["answers"].values()
        for hit in answers["where"]["hits"]
        if hit["kind"] == "method"
    }
    assert any("::Tally." in name for name in methods), methods
    assert golden.get("imports"), f"{language}: the golden set records no imports edge"


@pytest.mark.parametrize("language", _GOLDEN_LANGUAGES)
def test_with_the_pack_a_fixture_status_line_shows_its_mode_and_never_the_pack(
    tmp_path, kanban, language, monkeypatch, capsys
):
    _require_grammar(language)
    golden = json.loads((_GOLDEN_DIR / f"{language}.json").read_text(encoding="utf-8"))
    root = _copy(tmp_path, golden["fixture"])
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    monkeypatch.setenv("KANBAN_ROOT", str(kanban))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban))
    flags = ["--project", _PROJECT, "--root", str(root)]
    assert cli.main([*flags, "status"]) == cli.EXIT_ANSWERED
    text = capsys.readouterr().out
    assert any(line.startswith(f"{language}: tree-sitter, ") for line in text.splitlines()), text
    cli.main([*flags, "--json", "status"])
    document = capsys.readouterr().out
    assert _PACK_ABSENT not in text and _PACK_ABSENT not in document


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


# A source path, its first line, the language that claims it and the grammar it reads with.
_CLAIMS = [
    ("src/util.c", b"", "c", "c"),
    ("include/util.h", b"", "c", "c"),
    ("SRC/MAIN.C", b"", "c", "c"),
    ("src/main/java/Tally.java", b"", "java", "java"),
    ("src/tally.js", b"", "javascript", "javascript"),
    ("src/mathx.mjs", b"", "javascript", "javascript"),
    ("src/report.cjs", b"", "javascript", "javascript"),
    ("src/badge.jsx", b"", "javascript", "javascript"),
    ("bin/ledger", b"#!/usr/bin/env node\n", "javascript", "javascript"),
    ("src/tally.ts", b"", "typescript", "typescript"),
    ("src/badge.tsx", b"", "typescript", "tsx"),
    ("SRC/BADGE.TSX", b"", "typescript", "tsx"),
]


@pytest.mark.parametrize("path, first_line, language, grammar", _CLAIMS, ids=[item[0] for item in _CLAIMS])
def test_source_files_go_to_the_generic_extractor_in_tree_sitter_mode(generic, path, first_line, language, grammar):
    classification = REGISTRY.classify(path, first_line)
    assert classification.extractor is generic.EXTRACTORS[language], classification
    assert classification.language == language
    assert census.extraction_mode(classification.extractor.name) == "tree-sitter"
    assert not classification.extractor.fallback
    assert classification.extractor.grammar_for(path) == grammar


def test_every_shipped_query_registers(generic):
    shipped = sorted(path.stem for path in generic.QUERY_DIR.glob("*.scm"))
    assert sorted(generic.EXTRACTORS) == shipped, generic.UNREGISTERED
    assert generic.UNREGISTERED == {}


class _HoldsC(Extractor):
    name = "c_elsewhere"
    language = "c"
    extensions = (".c",)

    def extract(self, path, data):  # pragma: no cover - never called
        raise AssertionError("not called")


def test_a_query_registers_only_with_a_claim_free_to_take(generic, tmp_path):
    queries = tmp_path / "queries"
    queries.mkdir()
    (queries / "c.scm").write_text("(identifier) @name\n", encoding="utf-8")
    (queries / "klingon.scm").write_text("(identifier) @name\n", encoding="utf-8")
    registry = ExtractorRegistry()
    registered, unregistered = generic.register_queries(queries, registry)
    assert list(registered) == ["c"] and set(registered["c"].extensions) == {".c", ".h"}
    assert registry.lookup("x.h") is registered["c"]
    assert list(unregistered) == ["klingon"] and "EXTENSION_LANGUAGES" in unregistered["klingon"]

    held = ExtractorRegistry([_HoldsC()])
    registered, unregistered = generic.register_queries(queries, held)
    assert "c" not in registered and "already claimed" in unregistered["c"], unregistered
    assert held.lookup("x.h") is None, "a refused registration must register nothing"


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

_SAMPLE = """\
#include <stdio.h>
#include "util.h"

struct point {
    int x;
};

static int clamp(int value)
{
    return value > 9 ? 9 : value;
}

int *make(void) { return 0; }

void outer(struct ops *ops)
{
    int inner(int x) { return clamp(x); }
    printf("%d", inner(1));
    ops->run(2);
}
"""


def _extract(generic, source: str, path: str = "src/sample.c"):
    return generic.EXTRACTORS["c"].extract(path, textwrap.dedent(source).encode("utf-8"))


def _edges(result, kind: EdgeKind) -> list[tuple]:
    return [(edge.source, edge.target, edge.line, edge.resolved) for edge in result.edges if edge.kind is kind]


def test_definitions_carry_kind_file_lines_and_a_container_qualified_name(generic):
    result = _extract(generic, _SAMPLE)
    assert result.confidence == CLEAN and result.diagnostics == ()
    nodes = [(n.kind, n.name, n.qualified_name, n.line_start, n.line_end) for n in result.nodes]
    assert nodes[0] == (NodeKind.FILE, "sample.c", "src/sample.c", 1, 20)
    assert (NodeKind.CLASS, "point", "src/sample.c::point", 4, 6) in nodes
    assert (NodeKind.FUNCTION, "clamp", "src/sample.c::clamp", 8, 11) in nodes
    assert (NodeKind.FUNCTION, "make", "src/sample.c::make", 13, 13) in nodes
    assert (NodeKind.FUNCTION, "inner", "src/sample.c::outer.inner", 17, 17) in nodes
    assert all(node.file == "src/sample.c" and node.language == "c" for node in result.nodes)
    defines = _edges(result, EdgeKind.DEFINES)
    assert ("src/sample.c", "src/sample.c::outer", 15, True) in defines
    assert ("src/sample.c::outer", "src/sample.c::outer.inner", 17, True) in defines


def test_calls_resolve_in_file_and_an_undefined_name_is_an_external_node(generic):
    result = _extract(generic, _SAMPLE)
    assert _edges(result, EdgeKind.CALLS) == [
        ("src/sample.c::outer.inner", "src/sample.c::clamp", 17, True),
        ("src/sample.c::outer", "printf", 18, False),
        ("src/sample.c::outer", "src/sample.c::outer.inner", 18, True),
        ("src/sample.c::outer", "run", 19, False),
    ]
    externals = [(n.name, n.qualified_name, n.line_start) for n in result.nodes if n.kind is NodeKind.EXTERNAL]
    assert externals == [("printf", "printf", 18), ("run", "run", 19)]


def test_an_include_is_an_unresolved_imports_edge_from_the_file(generic):
    result = _extract(generic, _SAMPLE)
    assert _edges(result, EdgeKind.IMPORTS) == [
        ("src/sample.c", "stdio.h", 1, False),
        ("src/sample.c", "util.h", 2, False),
    ]


def test_an_ambiguous_call_is_unresolved_with_no_external_node(generic):
    source = """\
    #ifdef FAST
    int step(void) { return 1; }
    #else
    int step(void) { return 2; }
    #endif
    int run(void) { return step(); }
    """
    result = _extract(generic, source)
    assert ("src/sample.c::run", "step", 6, False) in _edges(result, EdgeKind.CALLS)
    assert not [node for node in result.nodes if node.kind is NodeKind.EXTERNAL]


def test_a_syntax_error_records_error_nodes_with_a_diagnostic_per_region(generic):
    source = "int ok(void) { return 1; }\nint broken( { return 1\nint after(void) { return ok(); }\n"
    result = _extract(generic, source, "src/broken.c")
    assert result.confidence.kind is ConfidenceKind.ERROR_NODES
    assert result.confidence.error_regions == len(result.diagnostics) >= 1
    assert all(note.startswith("src/broken.c: line ") for note in result.diagnostics), result.diagnostics
    assert "src/broken.c::ok" in {node.qualified_name for node in result.nodes}


def test_a_build_with_a_syntax_error_succeeds_and_records_it(tmp_path, kanban, generic):
    root = _copy(tmp_path, "c")
    (root / "src" / "broken.c").write_text("int broken( { return add(1, 2)\n", encoding="utf-8")
    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    assert result.built and result.verdict.state.value == "available", result
    assert any(note.startswith("src/broken.c: line ") for note in result.diagnostics), result.diagnostics
    hits = query.file(_PROJECT, "src/broken.c", root=root, kanban_root=kanban)
    assert hits["file"]["confidence"].startswith("error-nodes("), hits["file"]
    clean = query.file(_PROJECT, "src/util.c", root=root, kanban_root=kanban)
    assert clean["file"]["confidence"] == "clean"


@pytest.mark.parametrize(
    "data",
    [b"", b"\x00\xff\xfe {{{ (((", b"int f(" * 2000, bytes(range(256)), "int café(void);".encode()],
    ids=["empty", "binary", "deep", "every-byte", "non-ascii"],
)
def test_nothing_it_is_given_makes_it_raise(generic, data):
    result = generic.EXTRACTORS["c"].extract("src/odd.c", data)
    assert result.nodes and result.nodes[0].kind is NodeKind.FILE


def test_a_grammar_that_will_not_load_leaves_the_file_unparsed(generic):
    extractor = generic.GenericTreeSitterExtractor("no-such-grammar", "(identifier) @name", [".nsg"])
    result = extractor.extract("a.nsg", b"anything\n")
    assert result.confidence == UNPARSED and [n.kind for n in result.nodes] == [NodeKind.FILE]
    assert "could not load the no-such-grammar grammar" in result.diagnostics[0], result.diagnostics
    assert result.uncovered_reason.startswith("no-such-grammar grammar could not be loaded: "), result


def test_a_dialect_grammar_that_will_not_load_leaves_only_its_own_files_unparsed(generic):
    query_text = (generic.QUERY_DIR / "c.scm").read_text(encoding="utf-8")
    extractor = generic.GenericTreeSitterExtractor("c", query_text, [".c", ".cx"], dialects={".cx": "no-such-grammar"})
    source = b"int main(void) { return 0; }\n"
    dialect = extractor.extract("a.cx", source)
    assert dialect.confidence == UNPARSED
    assert "could not load the no-such-grammar grammar" in dialect.diagnostics[0], dialect.diagnostics
    own = extractor.extract("a.c", source)
    assert own.confidence == CLEAN and "a.c::main" in {node.qualified_name for node in own.nodes}
    assert dialect.uncovered_reason and not own.uncovered_reason


def test_a_query_that_will_not_compile_leaves_the_file_unparsed_naming_the_query(generic):
    extractor = generic.GenericTreeSitterExtractor("c", "(no_such_node) @name", [".c"])
    result = extractor.extract("a.c", b"int main(void) { return 0; }\n")
    assert result.confidence == UNPARSED
    assert "tag query does not compile" in result.diagnostics[0] and "c.scm" in result.diagnostics[0]
    assert result.uncovered_reason.startswith("c tag query does not compile against the c grammar: "), result


# A method's type named outside its span (a Go receiver, a Rust impl block)
# qualifies it, as the class around it does (Java, JavaScript, TypeScript); its
# defines edge runs from the type when the file defines it.
_CONTAINER_CASES = {
    "go": (
        "pkg/box.go",
        """\
        package pkg

        type Box struct{ w int }

        func (b *Box) Grow() { b.w++ }

        func (b Box) Width() int { return b.w }

        func (s *Stack[T]) Push(v T) {}
        """,
        [
            (NodeKind.CLASS, "pkg/box.go::Box", "pkg/box.go"),
            (NodeKind.METHOD, "pkg/box.go::Box.Grow", "pkg/box.go::Box"),
            (NodeKind.METHOD, "pkg/box.go::Box.Width", "pkg/box.go::Box"),
            (NodeKind.METHOD, "pkg/box.go::Stack.Push", "pkg/box.go"),
        ],
    ),
    "rust": (
        "src/shape.rs",
        """\
        struct Square { side: i64 }

        impl Square {
            fn grow(&mut self) {
                fn step() {}
            }
        }

        impl<T> Stack<T> {
            fn push(&mut self) {}
        }

        trait Shape {
            fn area(&self) -> i64;
            fn twice(&self) -> i64 { 2 }
        }

        impl Shape for Square {
            fn area(&self) -> i64 { self.side }
        }
        """,
        [
            (NodeKind.CLASS, "src/shape.rs::Square", "src/shape.rs"),
            (NodeKind.METHOD, "src/shape.rs::Square.grow", "src/shape.rs::Square"),
            (NodeKind.FUNCTION, "src/shape.rs::Square.grow.step", "src/shape.rs::Square.grow"),
            (NodeKind.METHOD, "src/shape.rs::Stack.push", "src/shape.rs"),
            (NodeKind.CLASS, "src/shape.rs::Shape", "src/shape.rs"),
            (NodeKind.METHOD, "src/shape.rs::Shape.twice", "src/shape.rs::Shape"),
            (NodeKind.METHOD, "src/shape.rs::Square.area", "src/shape.rs::Square"),
        ],
    ),
    "java": (
        "src/Box.java",
        """\
        class Box {
            Box() {}

            int grow() { return 1; }

            abstract static class Lid {
                abstract void close();

                void open() {}
            }
        }

        interface Shape {
            int area();

            default int twice() { return 2; }
        }
        """,
        [
            (NodeKind.CLASS, "src/Box.java::Box", "src/Box.java"),
            (NodeKind.METHOD, "src/Box.java::Box.Box", "src/Box.java::Box"),
            (NodeKind.METHOD, "src/Box.java::Box.grow", "src/Box.java::Box"),
            (NodeKind.CLASS, "src/Box.java::Box.Lid", "src/Box.java::Box"),
            (NodeKind.METHOD, "src/Box.java::Box.Lid.open", "src/Box.java::Box.Lid"),
            (NodeKind.CLASS, "src/Box.java::Shape", "src/Box.java"),
            (NodeKind.METHOD, "src/Box.java::Shape.twice", "src/Box.java::Shape"),
        ],
    ),
    "javascript": (
        "src/box.js",
        """\
        export class Box {
          constructor() {}
          grow() { return this.#step(); }
          #step() { return 1; }
        }

        export const make = () => new Box();

        function* sizes() {}
        """,
        [
            (NodeKind.CLASS, "src/box.js::Box", "src/box.js"),
            (NodeKind.METHOD, "src/box.js::Box.constructor", "src/box.js::Box"),
            (NodeKind.METHOD, "src/box.js::Box.grow", "src/box.js::Box"),
            (NodeKind.METHOD, "src/box.js::Box.#step", "src/box.js::Box"),
            (NodeKind.FUNCTION, "src/box.js::make", "src/box.js"),
            (NodeKind.FUNCTION, "src/box.js::sizes", "src/box.js"),
        ],
    ),
    "typescript": (
        "src/box.ts",
        """\
        export abstract class Box<T> {
          abstract seal(): void;
          grow(by: number): number { return by; }
        }

        export interface Shape { area(): number }

        export type Size = number;

        export function make(): Size;
        export function make(): Size { return 1; }
        """,
        [
            (NodeKind.CLASS, "src/box.ts::Box", "src/box.ts"),
            (NodeKind.METHOD, "src/box.ts::Box.grow", "src/box.ts::Box"),
            (NodeKind.CLASS, "src/box.ts::Shape", "src/box.ts"),
            (NodeKind.CLASS, "src/box.ts::Size", "src/box.ts"),
            (NodeKind.FUNCTION, "src/box.ts::make", "src/box.ts"),
        ],
    ),
}


@pytest.mark.parametrize("language", sorted(_CONTAINER_CASES))
def test_a_method_is_qualified_by_the_type_it_belongs_to(language):
    generic = _require_grammar(language)
    path, source, expected = _CONTAINER_CASES[language]
    result = generic.EXTRACTORS[language].extract(path, textwrap.dedent(source).encode("utf-8"))
    assert result.confidence == CLEAN, result.diagnostics
    defined_by = {edge.target: edge.source for edge in result.edges if edge.kind is EdgeKind.DEFINES}
    definitions = [node for node in result.nodes if node.kind not in (NodeKind.FILE, NodeKind.EXTERNAL)]
    assert [(n.kind, n.qualified_name, defined_by[n.qualified_name]) for n in definitions] == expected


# Valid TSX: a component, a generic arrow function (``<T,>``) and a JSX expression.
_TSX_SOURCE = """\
export function Badge({ label }: { label: string }) {
  return <span className="badge">{label.trim()}</span>;
}

export const first = <T,>(items: T[]): T => items[0];
"""


def test_a_tsx_file_reads_with_the_tsx_grammar_and_is_clean():
    generic = _require_grammar("tsx")
    extractor = generic.EXTRACTORS["typescript"]
    result = extractor.extract("src/badge.tsx", _TSX_SOURCE.encode("utf-8"))
    assert result.confidence == CLEAN, result.diagnostics
    names = [node.qualified_name for node in result.nodes if node.kind is NodeKind.FUNCTION]
    assert names == ["src/badge.tsx::Badge", "src/badge.tsx::first"]
    as_plain_typescript = extractor.extract("src/badge.ts", _TSX_SOURCE.encode("utf-8"))
    assert as_plain_typescript.confidence.kind is ConfidenceKind.ERROR_NODES, as_plain_typescript.confidence


def test_the_typescript_fixture_tsx_file_is_indexed_clean(tmp_path, kanban):
    _require_grammar("tsx")
    root = _copy(tmp_path, "typescript")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    hits = query.file(_PROJECT, "src/badge.tsx", root=root, kanban_root=kanban)
    assert hits["file"]["confidence"] == "clean", hits["file"]


# ---------------------------------------------------------------------------
# With the language pack unimportable
# ---------------------------------------------------------------------------

# Runs in a fresh interpreter: makes the pack unimportable the way argv[1] names
# ("sys.modules" or "shim", a stand-in first on PYTHONPATH raising a bare
# ImportError), loads the extractors, asks the registry about the source file
# argv[2], builds the fixture and pybash copies under argv[3] and argv[4] with
# the kanban root argv[5], and prints what it saw.
_NO_PACK_PROBE = textwrap.dedent("""\
    import contextlib, io, json, os, pathlib, sys
    if sys.argv[1] == "sys.modules":
        sys.modules["tree_sitter_language_pack"] = None
    from pgai_agent_kanban.codegraph import __main__ as cli
    from pgai_agent_kanban.codegraph import builder, query
    from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, load_extractors
    from tests.unit.test_codegraph_generic_treesitter import golden_answers, _PYBASH_SYMBOLS
    skipped = load_extractors()
    fixture_root, pybash_root, kanban = (pathlib.Path(arg) for arg in sys.argv[3:6])
    fixture_build = builder.cold_build("sample", fixture_root, kanban_root=kanban)
    fixture_status = query.status("sample", root=fixture_root, kanban_root=kanban)
    os.environ["KANBAN_ROOT"] = os.environ["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban)
    fixture_text = io.StringIO()
    with contextlib.redirect_stdout(fixture_text):
        fixture_code = cli.main(["--project", "sample", "--root", str(fixture_root), "status"])
    pybash_build = builder.cold_build("sample", pybash_root, kanban_root=kanban)
    pybash_status = query.status("sample", root=pybash_root, kanban_root=kanban)
    print(json.dumps({
        "skipped": skipped,
        "unclaimed": REGISTRY.classify(sys.argv[2]).extractor is None,
        "state": fixture_build.verdict.to_dict(),
        "coverage": fixture_status["coverage"]["languages"],
        "status_state": [fixture_status["state"], fixture_status["state_reason"]],
        "text": [fixture_code, fixture_text.getvalue()],
        "pybash_reasons": [item["reason"] for item in pybash_status["coverage"]["languages"]],
        "pybash_state": pybash_build.verdict.state.value,
        "pybash": golden_answers(pybash_root, kanban, _PYBASH_SYMBOLS, 2),
    }))
    """)

# Each shipped-query fixture: its language, a source file in it, and how many source files it has.
_NO_PACK_FIXTURES = [
    ("c", "src/util.c", 6),
    ("rust", "src/tally.rs", 6),
    ("go", "tally/tally.go", 5),
    ("java", "src/main/java/ledger/tally/Tally.java", 6),
    ("javascript", "src/tally.js", 6),
    ("typescript", "src/badge.tsx", 7),
]


@pytest.mark.parametrize("language, sample, files", _NO_PACK_FIXTURES, ids=[item[0] for item in _NO_PACK_FIXTURES])
@pytest.mark.parametrize("how", ["sys.modules", "shim"], ids=["missing", "bare-import-error"])
def test_without_the_pack_the_module_is_skipped_its_languages_are_uncovered_and_pybash_is_unchanged(
    tmp_path, kanban, how, language, sample, files
):
    path = [str(_TEAM_ROOT)]
    if how == "shim":
        shim = tmp_path / "shim" / _PACK
        shim.mkdir(parents=True)
        (shim / "__init__.py").write_text(f'raise ImportError("{_PACK} made unimportable by a test shim")\n')
        path.insert(0, str(shim.parent))
    probe_kanban = tmp_path / "probe-kanban"
    (probe_kanban / "projects" / _PROJECT).mkdir(parents=True)
    fixture_root = _copy(tmp_path, language)
    probe_pybash = tmp_path / "probe" / "pybash"
    shutil.copytree(_FIXTURES / "pybash", probe_pybash)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PYTHONPATH": ":".join(path), "GIT_CEILING_DIRECTORIES": str(tmp_path)},
    )
    argv = [how, sample, str(fixture_root), str(probe_pybash), str(probe_kanban)]
    completed = subprocess.run(
        [sys.executable, "-c", _NO_PACK_PROBE, *argv],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    seen = json.loads(completed.stdout)

    assert _MODULE in seen["skipped"], seen["skipped"]
    assert seen["skipped"][_MODULE].startswith(f"{_PACK} would not import"), seen["skipped"]
    assert seen["unclaimed"], f"{sample} must be unclaimed without the pack"
    assert [(e["language"], e["indexed"], e["not_indexed"]) for e in seen["coverage"]] == [(language, 0, files)]
    assert (seen["state"]["state"], seen["state"]["rule"]) == ("unavailable", "main_language_uncovered")
    assert _PACK_ABSENT in seen["state"]["reason"]
    assert seen["status_state"] == ["unavailable", seen["state"]["reason"]]
    assert [(e["language"], e["reason"]) for e in seen["coverage"]] == [(language, _PACK_ABSENT)]
    code, text = seen["text"]
    assert code == cli.EXIT_UNAVAILABLE
    lines = [line for line in text.splitlines() if line.startswith(f"{language}: ")]
    assert len(lines) == 1 and lines[0].startswith(f"{language}: no extractor ({_PACK_ABSENT})"), text
    assert seen["pybash_reasons"] == ["", ""]

    root = _copy(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).verdict.state.value == seen["pybash_state"]
    assert seen["pybash"] == golden_answers(root, kanban, _PYBASH_SYMBOLS, 2)


# ---------------------------------------------------------------------------
# With the pack importable but a grammar that will not load
# ---------------------------------------------------------------------------

# Why the stub pack refuses every grammar, as the extractor quotes it.
_STUB_LOAD_ERROR = "stubbed get_language: the grammar cannot be fetched"
_STUB_PACK = f"""\
def get_language(name):
    raise RuntimeError({_STUB_LOAD_ERROR!r})
"""
_GO_UNREAD = f"go grammar could not be loaded: RuntimeError: {_STUB_LOAD_ERROR}"

# Runs in a fresh interpreter with the stub pack first on PYTHONPATH: refreshes the root argv[1] through the
# command line with the kanban root argv[2], then asks status (text and JSON), where Add and file, and prints
# what it saw with the root's recorded verdict.
_STUB_PACK_PROBE = textwrap.dedent("""\
    import contextlib, io, json, os, pathlib, sys
    from pgai_agent_kanban.codegraph import __main__ as cli
    from pgai_agent_kanban.codegraph import builder, query
    root, kanban = (pathlib.Path(arg) for arg in sys.argv[1:3])
    os.environ["KANBAN_ROOT"] = os.environ["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban)
    flags = ["--project", "sample", "--root", str(root)]
    def run(*argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main([*flags, *argv])
        return [code, out.getvalue()]
    seen = {"refresh": run("refresh"), "status_text": run("status")}
    seen["status"] = query.status("sample", root=root, kanban_root=kanban)
    seen["where"] = query.ask("where", "sample", "Add", root=root, kanban_root=kanban)
    seen["file"] = query.file("sample", "mathx.go" if (root / "mathx.go").exists() else "mathx/mathx.go",
                              root=root, kanban_root=kanban)
    recorded = builder.read_verdict(builder.locate("sample", root, kanban_root=kanban))
    seen["unread"] = [entry.to_dict() for entry in recorded.unread] if recorded else None
    print(json.dumps(seen))
    """)


def _probe_with_stub_pack(tmp_path: pathlib.Path, root: pathlib.Path) -> dict:
    """What a refresh, status and the questions report for *root* with get_language stubbed to fail."""
    if importlib.util.find_spec("tree_sitter") is None:
        pytest.skip("tree_sitter is not installed; the generic extractor cannot import even with a stub pack")
    shim = tmp_path / "stub-pack" / _PACK
    shim.mkdir(parents=True)
    (shim / "__init__.py").write_text(_STUB_PACK, encoding="utf-8")
    probe_kanban = tmp_path / "probe-kanban"
    (probe_kanban / "projects" / _PROJECT).mkdir(parents=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "PYTHONPATH": f"{shim.parent}:{_TEAM_ROOT}",
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
    )
    completed = subprocess.run(
        [sys.executable, "-c", _STUB_PACK_PROBE, str(root), str(probe_kanban)],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_with_a_grammar_that_will_not_load_the_go_fixture_is_not_indexed_and_status_says_why(tmp_path):
    seen = _probe_with_stub_pack(tmp_path, _copy(tmp_path, "go"))

    code, text = seen["refresh"]
    assert code == cli.EXIT_UNAVAILABLE, text
    assert _GO_UNREAD in text and "coverage: go 0% (5 files not indexed)" in text, text
    code, text = seen["status_text"]
    assert code == cli.EXIT_UNAVAILABLE, text
    assert "state: available" not in text and "100%" not in text, text
    lines = [line for line in text.splitlines() if line.startswith("go: ")]
    assert lines == [f"go: no extractor ({_GO_UNREAD}), 0 of 5 files indexed (0%), 90 lines, 62 code lines"], text

    status = seen["status"]
    assert (status["state"], status["rule"]) == ("unavailable", "main_language_uncovered"), status
    assert _GO_UNREAD in status["state_reason"]
    assert [(e["language"], e["indexed"], e["not_indexed"], e["reason"]) for e in status["coverage"]["languages"]] == [
        ("go", 0, 5, _GO_UNREAD)
    ]
    where = seen["where"]
    assert where["outcome"] == "unavailable" and where["complete"] is False, where
    assert seen["file"]["outcome"] == "unavailable", seen["file"]
    assert seen["unread"] == [
        {
            "extractor": "generic_treesitter",
            "language": "go",
            "reason": _GO_UNREAD,
            "paths": ["main.go", "mathx/mathx.go", "report/report.go", "tally/tally.go", "tally/tally_test.go"],
        }
    ]


def test_with_a_grammar_that_will_not_load_a_partial_graph_answers_incomplete_naming_the_go_file(tmp_path):
    root = _copy(tmp_path, "pybash")
    shutil.copy(_FIXTURES / "go" / "mathx" / "mathx.go", root / "mathx.go")
    seen = _probe_with_stub_pack(tmp_path, root)

    code, text = seen["refresh"]
    assert code == cli.EXIT_ANSWERED and "go 0% (1 file not indexed)" in text, text
    code, text = seen["status_text"]
    assert code == cli.EXIT_ANSWERED and f"state: partial (not indexed: go (1 file, {_GO_UNREAD})" in text, text
    status = seen["status"]
    assert status["state"] == "partial" and status["files"] == {"indexed": 10, "seen": 11}, status
    go = next(entry for entry in status["coverage"]["languages"] if entry["language"] == "go")
    assert (go["indexed"], go["not_indexed"], go["reason"]) == (0, 1, _GO_UNREAD), go

    where = seen["where"]
    assert where["outcome"] == "not_indexed" and where["complete"] is False, where
    assert where["gap"]["files_not_indexed"] == 1 and where["gap"]["languages"] == [{"language": "go", "files": 1}]
    assert ("mathx.go", 5) in {(item["file"], item["line"]) for item in where["gap"]["mentions"]}, where["gap"]
    record = seen["file"]
    assert record["outcome"] == "not_indexed" and _GO_UNREAD in record["reason"], record
    assert seen["unread"] is None, "a built graph records no verdict"
