"""
syntax_errors.py — the error regions tree-sitter recovered from in a syntax tree, counted one way for every extractor.

tree-sitter always yields a tree, recovering from what it cannot parse. Each
region it recovered from is counted once: each ``ERROR`` node, except one
nested in an ``ERROR`` that ends where it does (that is the same unread
stretch, seen twice), and each ``MISSING`` token it inserted. A file with N
regions is ``error-nodes(N)``
(:meth:`~pgai_agent_kanban.codegraph.model.Confidence.from_error_count`).

It also holds the two node readers those extractors share. It imports
nothing outside the standard library: it reads a tree through the attributes
every ``tree_sitter.Node`` carries (``type``, ``is_missing``, ``children``,
``text``, ``start_point``, ``end_point``, ``end_byte``), so an extractor shares
it whichever grammar package it loads.

Each region also has a line span: an ``ERROR`` node's first and last lines,
or a ``MISSING`` token's one line. An extractor records the spans
(``ExtractResult.error_lines``) so a question can tell when a name sits where
the parser could not read with certainty.

Public API
----------
``error_regions(root) -> list[str]``  one plain-language message per region, in document order.
``error_spans(root) -> list[tuple[int, int]]``  each region's first and last line, in the same order.
``start_line(node) -> int``           the 1-based line a node starts on.
``node_text(node) -> str``            a node's source text, undecodable bytes replaced.
"""

from __future__ import annotations

from typing import Any

__all__ = ["error_regions", "error_spans", "node_text", "start_line"]


def node_text(node: Any) -> str:
    """The source text of the tree-sitter *node*, undecodable bytes replaced."""
    return (node.text or b"").decode("utf-8", errors="replace")


def start_line(node: Any) -> int:
    """The 1-based line the tree-sitter *node* starts on."""
    return node.start_point[0] + 1


def error_regions(root: Any) -> list[str]:
    """One message per error region under the tree-sitter node *root*, in document order; see the module docstring.

    Each message names the region's line, for example
    ``line 4: the parser could not read lines 4-6; it recovered and read on``.
    The walk keeps its own stack, so a deep tree cannot overflow.
    """
    return [message for _first, _last, message in _regions(root)]


def error_spans(root: Any) -> list[tuple[int, int]]:
    """The first and last line (1-based, inclusive) of each error region under *root*, as :func:`error_regions`
    counts them and in the same order."""
    return [(first, last) for first, last, _message in _regions(root)]


def _regions(root: Any) -> list[tuple[int, int, str]]:
    """Each error region under *root*: its first line, its last line and its message, in document order."""
    regions: list[tuple[int, int, str]] = []
    stack: list[tuple[Any, Any]] = [(root, None)]
    while stack:
        node, enclosing_error = stack.pop()
        if node.type == "ERROR":
            if enclosing_error is None or node.end_byte != enclosing_error.end_byte:
                first, last = start_line(node), node.end_point[0] + 1
                what = "this line" if first == last else f"lines {first}-{last}"
                message = f"line {first}: the parser could not read {what}; it recovered and read on"
                regions.append((first, last, message))
            enclosing_error = node
        elif node.is_missing:
            line = start_line(node)
            regions.append((line, line, f"line {line}: the parser expected {node.type!r} here and read on"))
        stack.extend((child, enclosing_error) for child in reversed(node.children))
    return regions
