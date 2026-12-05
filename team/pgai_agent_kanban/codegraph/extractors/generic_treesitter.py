"""
generic_treesitter.py — one extractor per language with a shipped tag query, read with tree-sitter's language pack.

Each ``queries/<language>.scm`` file beside this module is a tree-sitter tag
query for one grammar of ``tree-sitter-language-pack``, the grammar named by
the file's stem (``c.scm`` reads with the ``c`` grammar). Importing the module
registers one :class:`GenericTreeSitterExtractor` per query file into
:data:`~.base.REGISTRY` (name ``generic_treesitter``, extraction mode
``tree-sitter``), claiming every extension :data:`~.base.EXTENSION_LANGUAGES`
and every interpreter :data:`~.base.INTERPRETER_LANGUAGES` maps to that
language. Adding a language therefore takes a query file, plus the language's
entry in those tables when it has none; no code. A claimed extension listed in
:data:`GRAMMAR_DIALECTS` reads with the grammar named there instead of the
language's own, through the same query (``.tsx`` reads with ``tsx``, since the
plain ``typescript`` grammar reads JSX as errors). A query whose language claims
nothing, or whose claim another extractor already holds, registers nothing and
is listed in :data:`UNREGISTERED` with why.

Importing the module imports ``tree_sitter`` and ``tree_sitter_language_pack``
and reads the query files; it loads no grammar. When either library is
missing the import raises :class:`ImportError` naming it, nothing registers,
and every generic language's files stay uncovered;
:func:`~.base.load_extractors` reads that as a skip, not a failure, and the
census records each query language's files as uncovered because the
``language pack not installed`` (:func:`~.base.skipped_language_reasons`). The
pack is optional (``requirements-codegraph-languages.txt``).

Grammars
--------
A grammar is loaded, and the language's query compiled against it, the first
time a file that reads with it is extracted, then kept for the process. The pack
fetches a grammar it has not yet cached into its own cache directory when it
is first asked for it, so that first load can need the network. A grammar that
will not load, or a query that will not compile, leaves each file that
reads with that grammar ``unparsed`` with one diagnostic saying why, and
sets the result's ``uncovered_reason`` (``go grammar could not be loaded:
<error>``, or ``go tag query does not compile against the go grammar:
<error>``): the builder counts such a file as not indexed and shows the
reason on its language's coverage entry. The failure is kept for the
process; the next build tries the grammar again.

The query
---------
Each pattern captures one node under a kind capture, and the identifier it
names under ``@name``:

``@definition.function``  a ``function`` node.
``@definition.class``     a ``class`` node.
``@definition.method``    a ``method`` node.
``@reference.call``       a ``calls`` edge to the name.
``@reference.import``     an ``imports`` edge to the name, quotes and angle brackets
                          stripped (``#include <stdio.h>`` imports ``stdio.h``).

A definition pattern may also capture ``@container``: the type a definition
belongs to when the grammar names it outside the definition's span, such as
a Go method's receiver type or the type of the Rust ``impl`` block holding a
method. A pattern with no ``@name``, or with none of those kind captures, adds
nothing; other captures are ignored.

What it records
---------------
- A ``file`` node per file, its qualified name the path.
- A node per definition, spanning the captured node's lines. Its qualified
  name is ``<path>::<name>``; a definition inside another definition's span
  is qualified by that container, outermost first:
  ``<path>::<Container>.<name>``. A captured ``@container`` qualifies the name
  the same way, inside any enclosing definition's chain
  (``<path>::<Type>.<method>``). A ``defines`` edge runs from the captured
  container when the file defines it under that qualified name, else from the
  innermost enclosing definition, else the file.
- A ``calls`` edge per call, from the innermost definition whose span holds
  it, else the file. A name exactly one definition in the file carries
  resolves to it; a name several carry stays unresolved, written as the bare
  name; a name none carries is unresolved and gets one ``external`` node per
  file, at its first call.
- An ``imports`` edge per import, from the same owner, always unresolved.

The builder resolves no generic language across files: a call into another
file stays a bare-name reference, which ``callers`` and ``tests-for`` still
match against a definition of that name in a file of the same language
(:mod:`~pgai_agent_kanban.codegraph.query`).

Confidence
----------
The error regions tree-sitter recovered from are counted as every tree-sitter
extractor counts them (:func:`~.syntax_errors.error_regions`): N regions make
the file ``error-nodes(N)`` with one diagnostic per region, and what the
parser recovered is kept. A parse or query run that fails outright leaves the file
``unparsed`` with its file node only, still counted as read; a grammar or query
that will not load leaves it ``unparsed`` and not indexed (see "Grammars").
:meth:`GenericTreeSitterExtractor.extract` never raises.

Public API
----------
``GenericTreeSitterExtractor``  the extractor class; one instance per language.
``EXTRACTORS``                  the registered instances, by language.
``GRAMMAR_DIALECTS``            extensions that read with a grammar other than their language's own.
``UNREGISTERED``                query languages that registered nothing, with why.
``QUERY_DIR``                   the directory the query files are read from (:data:`~.base.QUERY_DIR`).
``register_queries(query_dir, registry)``  register one extractor per query file; what did and did not.
"""

from __future__ import annotations

import dataclasses
import pathlib
from collections.abc import Iterable, Mapping, Sequence

# Either import failing raises an ImportError whose ``name`` is the missing library.
import tree_sitter_language_pack
from tree_sitter import Language, Node, Parser, Query, QueryCursor

from pgai_agent_kanban.codegraph.extractors.base import (
    EXTENSION_LANGUAGES,
    INTERPRETER_LANGUAGES,
    QUERY_DIR,
    REGISTRY,
    ExtractorRegistry,
    ExtractResult,
    Extractor,
    line_count,
)
from pgai_agent_kanban.codegraph.extractors.syntax_errors import error_regions, error_spans, node_text, start_line
from pgai_agent_kanban.codegraph.model import UNPARSED, Confidence, Edge, EdgeKind, NodeKind
from pgai_agent_kanban.codegraph.model import Node as GraphNode

__all__ = [
    "EXTRACTORS",
    "GRAMMAR_DIALECTS",
    "QUERY_DIR",
    "UNREGISTERED",
    "GenericTreeSitterExtractor",
    "register_queries",
]

#: Extensions (lower case, with the dot) whose files read with the named pack grammar
#: instead of their language's own; the language's query must compile against both.
GRAMMAR_DIALECTS: Mapping[str, str] = {".tsx": "tsx"}

_NAME_CAPTURE = "name"
_CONTAINER_CAPTURE = "container"
_DEFINITION_CAPTURES: Mapping[str, NodeKind] = {
    "definition.function": NodeKind.FUNCTION,
    "definition.class": NodeKind.CLASS,
    "definition.method": NodeKind.METHOD,
}
_REFERENCE_CAPTURES: Mapping[str, EdgeKind] = {
    "reference.call": EdgeKind.CALLS,
    "reference.import": EdgeKind.IMPORTS,
}
_QUALIFIER = "::"
_CONTAINER_SEPARATOR = "."
# Quoting an import target may carry: "file.h", <file.h>, 'mod', `mod`.
_IMPORT_QUOTES = "\"'<>`"


@dataclasses.dataclass(frozen=True)
class _Definition:
    kind: NodeKind
    name: str
    start_byte: int
    end_byte: int
    line_start: int
    line_end: int
    container: str = ""  # The @container capture's text: a type named outside the definition's span.


@dataclasses.dataclass(frozen=True)
class _Reference:
    kind: EdgeKind
    target: str
    start_byte: int
    line: int


def _captured(matches: Iterable[tuple[int, dict[str, list[Node]]]]) -> tuple[list[_Definition], list[_Reference]]:
    """The definitions and references the query *matches* name, each once, in document order."""
    definitions: dict[tuple[int, int, str], _Definition] = {}
    references: dict[tuple[EdgeKind, int, str], _Reference] = {}
    for _pattern, captures in matches:
        names = captures.get(_NAME_CAPTURE)
        if not names:
            continue
        name_node = names[0]
        containers = captures.get(_CONTAINER_CAPTURE)
        container = node_text(containers[0]).strip() if containers else ""
        for capture, nodes in captures.items():
            if capture in _DEFINITION_CAPTURES:
                node, name = nodes[0], node_text(name_node).strip()
                if name:
                    definitions.setdefault(
                        (node.start_byte, node.end_byte, name),
                        _Definition(
                            _DEFINITION_CAPTURES[capture],
                            name,
                            node.start_byte,
                            node.end_byte,
                            start_line(node),
                            node.end_point[0] + 1,
                            container,
                        ),
                    )
            elif capture in _REFERENCE_CAPTURES:
                kind = _REFERENCE_CAPTURES[capture]
                target = node_text(name_node).strip()
                if kind is EdgeKind.IMPORTS:
                    target = target.strip(_IMPORT_QUOTES).strip()
                if target:
                    references.setdefault(
                        (kind, name_node.start_byte, target),
                        _Reference(kind, target, name_node.start_byte, start_line(name_node)),
                    )
    ordered_definitions = sorted(definitions.values(), key=lambda d: (d.start_byte, -d.end_byte, d.name))
    ordered_references = sorted(references.values(), key=lambda r: (r.start_byte, r.kind.value, r.target))
    return ordered_definitions, ordered_references


def _qualified_names(path: str, definitions: Sequence[_Definition]) -> list[tuple[str, str | None]]:
    """Each of *definitions*' qualified name and the qualified name its ``defines`` edge runs from.

    The second is the captured container when the file defines it under that
    name, else the innermost enclosing definition, else ``None`` (the file).
    *definitions* are in document order, outer before inner for the same start.
    """
    chains: list[tuple[str, str | None, str | None]] = []  # Qualified name, enclosing span's, captured container's.
    open_spans: list[tuple[_Definition, str]] = []  # Enclosing definitions with their dotted chain.
    for definition in definitions:
        while open_spans and open_spans[-1][0].end_byte < definition.end_byte:
            open_spans.pop()
        enclosing = open_spans[-1][1] if open_spans else None
        prefix = "" if enclosing is None else enclosing + _CONTAINER_SEPARATOR
        declared = prefix + definition.container if definition.container else None
        dotted = (prefix if declared is None else declared + _CONTAINER_SEPARATOR) + definition.name
        chains.append(
            (
                path + _QUALIFIER + dotted,
                None if enclosing is None else path + _QUALIFIER + enclosing,
                None if declared is None else path + _QUALIFIER + declared,
            )
        )
        open_spans.append((definition, dotted))
    defined = {name for name, _enclosing, _declared in chains}
    return [(name, declared if declared in defined else enclosing) for name, enclosing, declared in chains]


def _owners(
    definitions: Sequence[_Definition], qualified: Sequence[str], references: Sequence[_Reference], path: str
) -> list[str]:
    """For each of *references*, the qualified name of the innermost definition whose span holds it, else *path*.

    Both sequences are in document order; one sweep keeps the chain of
    definitions open at each reference.
    """
    owners: list[str] = []
    chain: list[int] = []  # Indexes into *definitions*, each span inside the one before it.
    following = 0
    for reference in references:
        while following < len(definitions) and definitions[following].start_byte <= reference.start_byte:
            while chain and definitions[chain[-1]].end_byte < definitions[following].end_byte:
                chain.pop()
            chain.append(following)
            following += 1
        while chain and definitions[chain[-1]].end_byte <= reference.start_byte:
            chain.pop()
        owners.append(qualified[chain[-1]] if chain else path)
    return owners


def _build_result(
    path: str,
    data: bytes,
    language: str,
    definitions: Sequence[_Definition],
    references: Sequence[_Reference],
    errors: Sequence[str],
    error_lines: Sequence[tuple[int, int]] = (),
) -> ExtractResult:
    """The nodes, edges, diagnostics and confidence of one file, as the module docstring lays them out.

    *error_lines* is each error region's line span (:func:`~.syntax_errors.error_spans`).
    """
    nodes = [GraphNode(NodeKind.FILE, pathlib.PurePosixPath(path).name, path, path, 1, line_count(data), language)]
    edges: list[Edge] = []
    names = _qualified_names(path, definitions)
    qualified = [name for name, _container in names]
    by_name: dict[str, list[str]] = {}
    for definition, (name, container) in zip(definitions, names, strict=True):
        by_name.setdefault(definition.name, []).append(name)
        line_end = max(definition.line_end, definition.line_start)
        nodes.append(GraphNode(definition.kind, definition.name, name, path, definition.line_start, line_end, language))
        edges.append(Edge(container or path, name, EdgeKind.DEFINES, definition.line_start, True, path))
    externals: dict[str, GraphNode] = {}
    for reference, source in zip(references, _owners(definitions, qualified, references, path), strict=True):
        if reference.kind is not EdgeKind.CALLS:
            edges.append(Edge(source, reference.target, reference.kind, reference.line, False, path))
            continue
        candidates = by_name.get(reference.target, [])
        if len(candidates) == 1:
            edges.append(Edge(source, candidates[0], EdgeKind.CALLS, reference.line, True, path))
            continue
        if not candidates and reference.target not in externals:
            externals[reference.target] = GraphNode(
                NodeKind.EXTERNAL, reference.target, reference.target, path, reference.line, reference.line, language
            )
        edges.append(Edge(source, reference.target, EdgeKind.CALLS, reference.line, False, path))
    nodes.extend(externals.values())
    return ExtractResult(
        nodes=nodes,
        edges=edges,
        diagnostics=tuple(f"{path}: {error}" for error in errors),
        confidence=Confidence.from_error_count(len(errors)),
        error_lines=tuple(error_lines),
    )


def _unparsed(path: str, data: bytes, language: str, why: str, uncovered_reason: str = "") -> ExtractResult:
    """A file the extractor could not read at all: its file node, one diagnostic, ``unparsed``.

    *uncovered_reason* is set when the cause is the grammar rather than the file (see "Grammars").
    """
    node = GraphNode(NodeKind.FILE, pathlib.PurePosixPath(path).name, path, path, 1, line_count(data), language)
    return ExtractResult(
        nodes=(node,), diagnostics=(f"{path}: {why}",), confidence=UNPARSED, uncovered_reason=uncovered_reason
    )


def _error_text(exc: BaseException) -> str:
    """``Type: message`` on one line, as a coverage reason quotes an exception."""
    message = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


class GenericTreeSitterExtractor(Extractor):
    """Reads one language with its language-pack grammar and tag query; see the module docstring."""

    name = "generic_treesitter"

    def __init__(
        self,
        language: str,
        query_text: str,
        extensions: Iterable[str],
        interpreters: Iterable[str] = (),
        dialects: Mapping[str, str] | None = None,
    ) -> None:
        """*dialects* maps a claimed extension (lower case, with the dot) to the grammar its files read with."""
        self.language = language
        self.extensions = tuple(extensions)
        self.interpreters = tuple(interpreters)
        self._query_text = query_text
        self._dialects = dict(dialects or {})
        self._grammars: dict[str, tuple[Language, Query]] = {}
        # Grammar name -> (the coverage reason, the file diagnostic) for a grammar or query that failed to load.
        self._unavailable: dict[str, tuple[str, str]] = {}

    def grammar_for(self, path: str) -> str:
        """The pack grammar *path* reads with: its extension's dialect, else the language's own."""
        return self._dialects.get(pathlib.PurePosixPath(path).suffix.lower(), self.language)

    def _load(self, grammar_name: str) -> tuple[Language, Query] | None:
        """*grammar_name*'s grammar and the compiled query, loaded on first use; ``None`` once either has failed."""
        if grammar_name not in self._grammars and grammar_name not in self._unavailable:
            try:
                grammar = tree_sitter_language_pack.get_language(grammar_name)
            except Exception as exc:  # noqa: BLE001 - the pack's own errors vary; any of them leaves files unparsed.
                self._unavailable[grammar_name] = (
                    f"{grammar_name} grammar could not be loaded: {_error_text(exc)}",
                    f"tree-sitter-language-pack could not load the {grammar_name} grammar "
                    f"({type(exc).__name__}: {exc}); the file is recorded with no definitions",
                )
                return None
            try:
                self._grammars[grammar_name] = (grammar, Query(grammar, self._query_text))
            except Exception as exc:  # noqa: BLE001 - a query the grammar rejects leaves files unparsed.
                self._unavailable[grammar_name] = (
                    f"{self.language} tag query does not compile against the {grammar_name} grammar: "
                    f"{_error_text(exc)}",
                    f"the {self.language} tag query does not compile against the {grammar_name} grammar "
                    f"({type(exc).__name__}: {exc}); fix {QUERY_DIR / (self.language + '.scm')}",
                )
        return self._grammars.get(grammar_name)

    def extract(self, path: str, data: bytes) -> ExtractResult:
        """Parse *data*, the content of *path*, and run the tag query over it; never raises."""
        grammar_name = self.grammar_for(path)
        grammar = self._load(grammar_name)
        if grammar is None:
            reason, why = self._unavailable[grammar_name]
            return _unparsed(path, data, self.language, why, reason)
        language, query = grammar
        try:
            tree = Parser(language).parse(data)
            matches = QueryCursor(query).matches(tree.root_node)
        except Exception as exc:  # noqa: BLE001 - any parser failure leaves the file unparsed, never fatal.
            why = f"tree-sitter could not parse the file ({type(exc).__name__}: {exc})"
            return _unparsed(path, data, self.language, why)
        definitions, references = _captured(matches)
        root = tree.root_node
        return _build_result(
            path, data, self.language, definitions, references, error_regions(root), error_spans(root)
        )


def _claims(language: str) -> tuple[list[str], list[str]]:
    """The extensions and interpreters the base tables map to *language*."""
    extensions = [extension for extension, named in EXTENSION_LANGUAGES.items() if named == language]
    interpreters = [interpreter for interpreter, named in INTERPRETER_LANGUAGES.items() if named == language]
    return extensions, interpreters


def register_queries(
    query_dir: pathlib.Path, registry: ExtractorRegistry
) -> tuple[dict[str, GenericTreeSitterExtractor], dict[str, str]]:
    """Register into *registry* one extractor per ``<language>.scm`` in *query_dir*.

    Returns the extractors registered, by language, and the languages that
    registered nothing, each with why: no extension or interpreter maps to
    the language, or a claim it would make is already held.
    """
    registered: dict[str, GenericTreeSitterExtractor] = {}
    unregistered: dict[str, str] = {}
    for query_file in sorted(query_dir.glob("*.scm")):
        language = query_file.stem
        extensions, interpreters = _claims(language)
        if not extensions and not interpreters:
            unregistered[language] = (
                f"{query_file.name}: no extension or interpreter maps to {language!r} in "
                "EXTENSION_LANGUAGES or INTERPRETER_LANGUAGES (extractors/base.py); add one to register it"
            )
            continue
        query_text = query_file.read_text(encoding="utf-8")
        dialects = {extension: GRAMMAR_DIALECTS[extension] for extension in extensions if extension in GRAMMAR_DIALECTS}
        try:
            registered[language] = registry.register(
                GenericTreeSitterExtractor(language, query_text, extensions, interpreters, dialects)
            )
        except ValueError as exc:
            unregistered[language] = f"{query_file.name}: {exc}"
    return registered, unregistered


#: The registered instances, by language, and the query languages that registered nothing, with why.
EXTRACTORS, UNREGISTERED = register_queries(QUERY_DIR, REGISTRY)
