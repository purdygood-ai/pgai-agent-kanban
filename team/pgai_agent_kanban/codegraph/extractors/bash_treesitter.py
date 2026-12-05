"""
bash_treesitter.py — the bash extractor read with ``tree-sitter`` and the ``tree-sitter-bash`` grammar.

:class:`BashTreeSitterExtractor` (name ``bash_treesitter``, so a file it reads
records the extraction mode ``bash_treesitter``) claims ``.sh`` and ``.bash``
files and files whose ``#!`` line names ``bash``, ``sh`` or ``dash``. It is not a
fallback: registering it into :data:`~.base.REGISTRY`, which importing this
module does, takes those claims over from the pattern extractor.

Importing this module imports ``tree_sitter`` and ``tree_sitter_bash`` and loads
the grammar. When either library is missing, or the grammar's ABI is one the
installed ``tree_sitter`` cannot load, the import raises :class:`ImportError`
naming the library and registers nothing, so bash stays with the pattern
extractor; :func:`~.base.load_extractors` reads that as a fallback, not a
failure. Works with ``tree-sitter`` 0.25 and 0.26 and ``tree-sitter-bash`` 0.25.

What it records
---------------
The nodes, edges and their qualified names are exactly the pattern
extractor's (:mod:`.bash_patterns`): a ``script`` node per file, a
``function`` node per definition (``<path>::<name>``), an ``external`` node per
name called but not defined here, and ``defines``, ``calls``, ``sources`` and
``invokes`` edges, each from the innermost function whose body holds it, else
from the script, and each function's doc, the first line of the comment block
directly above it (:mod:`.bash_patterns`, "Header comments"). Both extractors share the meaning of a command
(:func:`~.bash_patterns.command_word_reference`,
:func:`~.bash_patterns.argument_reference`) and the result assembly
(:func:`~.bash_patterns.build_result`); this module only finds the commands
and definitions, from the syntax tree:

- every ``function_definition`` node is a function, its lines the node's lines;
- every ``command`` node's ``name`` is its first word, a call candidate (or an
  invocation, for ``./<path>``), and its ``argument`` children are its
  arguments (redirections are not); ``local``, ``declare``, ``export``,
  ``readonly``, ``typeset`` and ``unset`` are declaration nodes in the
  grammar, never commands, so they are never calls;
- commands inside command and process substitutions and here-document bodies
  the grammar expands are read like any other.

Error regions
-------------
Where the grammar misreads valid shell (``marker="${rest%%\\]*}"``, say), the
region it recovered from can swallow every function after it and turn words
of prose into commands. So for each error region (its lines, as
:func:`~.syntax_errors.error_spans` gives them) the pattern extractor's
reading of the same file (:func:`~.bash_patterns.scan`) is used instead: the
definitions that start on the region's lines and the references on them come
from the scanner, which never reads a comment or a here-document as code, and
the tree's own findings on those lines are dropped. A function found both
ways outside the regions is the tree's. The file stays ``error-nodes(N)``,
and its result's ``error_lines`` carry the regions' spans, so a question can
say an answer is incomplete when the subject's name sits on those lines.

Confidence
----------
tree-sitter always yields a tree, recovering from what it cannot parse. The
error regions it recovered from are counted as every tree-sitter extractor
counts them (:func:`~.syntax_errors.error_regions`): each ``ERROR`` node, except
one nested in an ``ERROR`` that ends where it does, and each ``MISSING`` token it
inserted. A file with N regions is ``error-nodes(N)``, with one diagnostic per
region naming its line; what the parser recovered around and inside the
regions is kept. A file with none is ``clean``. A parse that
fails outright leaves the file ``unparsed`` with only its script node.
:meth:`BashTreeSitterExtractor.extract` never raises.

Public API
----------
``BashTreeSitterExtractor``  the extractor class.
``EXTRACTOR``                the registered instance.
"""

from __future__ import annotations

import pathlib

# Either import failing raises an ImportError whose ``name`` is the missing library.
import tree_sitter_bash
from tree_sitter import Language, Node, Parser

from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractResult, Extractor, line_count
from pgai_agent_kanban.codegraph.extractors.bash_patterns import (
    Definition,
    Reference,
    Scan,
    argument_reference,
    build_result,
    command_word_reference,
    is_function_name,
    scan,
)
from pgai_agent_kanban.codegraph.extractors.syntax_errors import error_regions, error_spans, node_text, start_line
from pgai_agent_kanban.codegraph.model import UNPARSED
from pgai_agent_kanban.codegraph.model import Node as GraphNode
from pgai_agent_kanban.codegraph.model import NodeKind

__all__ = ["EXTRACTOR", "BashTreeSitterExtractor"]


def _load_grammar() -> Language:
    """The bash grammar; an ImportError naming ``tree_sitter_bash`` when this ``tree_sitter`` cannot load it."""
    try:
        return Language(tree_sitter_bash.language())
    except (TypeError, ValueError) as exc:
        raise ImportError(
            f"tree_sitter cannot load the tree_sitter_bash grammar ({exc}); install versions from requirements.txt",
            name="tree_sitter_bash",
        ) from exc


_GRAMMAR = _load_grammar()
_LANGUAGE = "bash"


class _Walk:
    """One file's definitions and references, found in its syntax tree."""

    def __init__(self) -> None:
        self.definitions: list[Definition] = []
        self.references: list[Reference] = []

    def walk(self, root: Node) -> None:
        """Visit every node under *root* in document order, without recursion (a deep tree cannot overflow)."""
        stack: list[tuple[Node, Definition | None]] = [(root, None)]
        while stack:
            node, owner = stack.pop()
            children_owner = owner
            if node.type == "function_definition":
                children_owner = self._definition(node, owner) or owner
            elif node.type == "command":
                self._command(node, owner)
            stack.extend((child, children_owner) for child in reversed(node.children))

    def _definition(self, node: Node, owner: Definition | None) -> Definition | None:
        """Record the function *node* defines; the definition, or ``None`` for a name no function carries."""
        name = node.child_by_field_name("name")
        if name is None or not is_function_name(node_text(name)):
            return None
        definition = Definition(node_text(name), start_line(node), node.end_point[0] + 1, owner)
        self.definitions.append(definition)
        return definition

    def _command(self, node: Node, owner: Definition | None) -> None:
        """Record what the command *node*'s first word and arguments reference."""
        name = node.child_by_field_name("name")
        if name is None:
            return
        word = node_text(name)
        found = command_word_reference(word)
        if found is not None:
            self.references.append(Reference(found[0], owner, found[1], start_line(name)))
        arguments = [
            (node_text(argument), start_line(argument)) for argument in node.children_by_field_name("argument")
        ]
        named = argument_reference(word, arguments)
        if named is not None:
            self.references.append(Reference(named[0], owner, named[1], named[2]))


class BashTreeSitterExtractor(Extractor):
    """Reads bash with tree-sitter and the tree-sitter-bash grammar; see the module docstring."""

    name = "bash_treesitter"
    language = _LANGUAGE
    extensions = (".sh", ".bash")
    interpreters = ("bash", "sh", "dash")

    def extract(self, path: str, data: bytes) -> ExtractResult:
        """Parse *data*, the content of *path*, into nodes and edges; never raises."""
        try:
            tree = Parser(_GRAMMAR).parse(data)
        except Exception as exc:  # noqa: BLE001 - any parser failure leaves the file unparsed, never fatal.
            return _unparsed(path, data, f"tree-sitter could not parse the file ({type(exc).__name__}: {exc})")
        root = tree.root_node
        walk = _Walk()
        walk.walk(root)
        spans = error_spans(root)
        definitions, references = walk.definitions, walk.references
        if spans:
            definitions, references = _with_scanned_regions(definitions, references, scan(data), spans)
        return build_result(path, data, definitions, references, error_regions(root), spans)


def _within(spans: list[tuple[int, int]], line: int) -> bool:
    return any(first <= line <= last for first, last in spans)


def _with_scanned_regions(
    definitions: list[Definition], references: list[Reference], scanned: Scan, spans: list[tuple[int, int]]
) -> tuple[list[Definition], list[Reference]]:
    """The tree's definitions and references off the error regions' lines, the scanner's on them.

    A scanned finding whose owner is a function the merged list does not hold takes the nearest enclosing
    function it does hold, else the script; the lists come back in line order.
    """
    kept = [definition for definition in definitions if not _within(spans, definition.line_start)]
    by_place = {(definition.name, definition.line_start): definition for definition in kept}

    def owner_of(found: Definition | None) -> Definition | None:
        while found is not None and (found.name, found.line_start) not in by_place:
            found = found.owner
        return by_place[(found.name, found.line_start)] if found is not None else None

    for found in sorted(scanned.definitions, key=lambda definition: definition.line_start):
        if not _within(spans, found.line_start) or (found.name, found.line_start) in by_place:
            continue
        merged = Definition(found.name, found.line_start, found.line_end, owner_of(found.owner))
        by_place[(found.name, found.line_start)] = merged
    merged_references = [reference for reference in references if not _within(spans, reference.line)]
    merged_references += [
        Reference(reference.kind, owner_of(reference.owner), reference.target, reference.line)
        for reference in scanned.references
        if _within(spans, reference.line)
    ]
    merged_definitions = sorted(by_place.values(), key=lambda definition: definition.line_start)
    return merged_definitions, sorted(merged_references, key=lambda reference: reference.line)


def _unparsed(path: str, data: bytes, why: str) -> ExtractResult:
    """A file the parser could not read at all: its script node, one diagnostic, ``unparsed``."""
    script = GraphNode(NodeKind.SCRIPT, pathlib.PurePosixPath(path).name, path, path, 1, line_count(data), _LANGUAGE)
    return ExtractResult(nodes=(script,), diagnostics=(f"{path}: {why}",), confidence=UNPARSED)


#: The registered instance: it takes bash over from the pattern extractor.
EXTRACTOR = REGISTRY.register(BashTreeSitterExtractor())
