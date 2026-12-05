"""A project extractor for the made-up foo language (``.foo``).

``def NAME`` starts a function; ``call NAME`` inside it calls another one.
Extractor, ExtractResult, Node, Edge, NodeKind, EdgeKind and line_count are
put in this module's namespace by the plugin loader before it runs.
"""

import pathlib
import re

_DEF = re.compile(r"^\s*def\s+(\w+)\s*$")
_CALL = re.compile(r"^\s*call\s+(\w+)\s*$")


class FooLines(Extractor):  # noqa: F821 — provided by the loader
    name = "foo_lines"
    language = "foo"
    extensions = (".foo",)

    def extract(self, path, data):
        base = pathlib.PurePosixPath(path).name
        nodes = [Node(NodeKind.FILE, base, path, path, 1, line_count(data), "foo")]  # noqa: F821
        edges = []
        current = path
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if match := _DEF.match(line):
                current = f"{path}::{match[1]}"
                nodes.append(Node(NodeKind.FUNCTION, match[1], current, path, number, number, "foo"))  # noqa: F821
                edges.append(Edge(path, current, EdgeKind.DEFINES, number, True, path))  # noqa: F821
            elif match := _CALL.match(line):
                edges.append(Edge(current, match[1], EdgeKind.CALLS, number, False, path))  # noqa: F821
        return ExtractResult(nodes, edges)  # noqa: F821


EXTRACTOR = FooLines()
