"""
doclinks.py — which Markdown docs name a definition or a file in the graph, and which paths they name that are gone.

Given a checkout root, the builder's file listing, the graph's indexed files
and definitions and the ``[codegraph]`` doc-link settings
(:class:`~.census.DocLinkSettings`), :func:`link_docs` selects the doc files,
reads each one's code text, and returns per doc its path, hash and line
count, the mentions it makes and its unresolved mentions. It reads only the
doc files it selects, writes nothing, and keeps no document text: a result
carries paths, lines, hashes and the token or path as written.

Doc files
---------
A path in the listing whose root-relative path matches a ``doc_paths``
pattern and no ``doc_exclude`` pattern, by :func:`fnmatch.fnmatchcase`, so
``*`` matches across ``/`` and case counts. Only regular files inside the
root are read; a symlink, a path that leaves the root and a file gone since
the listing are not doc files. A file over :data:`MAX_DOC_BYTES` is skipped
unread and counted in :attr:`DocLinks.skipped`. ``doc_links = false``
selects nothing.

Code text
---------
Only the text inside a Markdown code span or fenced code block is matched;
prose never is. A fence is a line of three or more backticks or tildes
(any indentation; a backtick fence's info string holds no backtick), closed
by a line of the same character at least as long, or by the end of the doc;
the fence lines and the info string are not code text. A code span opens
with a run of backticks not escaped by a backslash and closes with the next
run of the same length in the same paragraph (a paragraph ends at a blank
line or a fence); a run with no closer is literal text.

Tokens
------
In code text, a maximal run of letters, digits and ``_ . / -``, with every
leading ``./`` and every trailing ``.`` removed. A run directly after ``~``
or ``$`` is taken as starting with it. A token starting with ``/`` or ``~``
is ignored, and so is one starting with ``$`` -- a shell variable such as
``$KANBAN_ROOT/bin/run.sh``, which names no path in the checkout -- and one
that stripping leaves empty.

Mentions and unresolved mentions
--------------------------------
A token is a mention when the things it names, taken together, are exactly
one definition (any node but an ``external`` one):

- (a) a definition whose qualified name is the token;
- (b) an indexed file whose root-relative path is the token, ends with ``/``
  plus the token (the token holding a ``/``), or whose base name is the token
  and carries an extension; the definition named is the file's own node (its
  ``module``, ``script`` or ``file`` node, or a test file's ``test`` module
  node). A matched file with no such node still counts as a thing named;
- (c) a definition whose bare name is the token, when the token has four or
  more characters.

A token naming two or more things, across the three rules together, is not
recorded. A token that is not a mention is an unresolved mention when it
holds a ``/``, its base name ends in an extension some indexed file has, and
no path in the listing (nor any indexed file) equals it or ends with ``/``
plus it. The same mention or unresolved path twice on one line is recorded
once. Results are sorted: docs by path, mentions in the store's order (doc,
line, token, target, target file, target line), unresolved mentions by doc,
line and path.

Public API
----------
``MAX_DOC_BYTES``
``DocLinks``                          the docs read, their mentions and unresolved mentions, the docs skipped.
``DocLinkError``                      a selected doc file could not be read; ``reason`` is one line.
``DocMatcher``                        what one token names, from the indexed files, definitions and listing.
``is_doc_path(path, settings) -> bool``
``select_docs(paths, settings) -> list[str]``
``code_text(text) -> Iterator[tuple[int, str]]``
``tokens(text) -> Iterator[tuple[int, str]]``
``link_docs(root, listing, files, nodes, settings) -> DocLinks``

Everything here imports only the standard library and the package's own records.
"""

from __future__ import annotations

import bisect
import dataclasses
import fnmatch
import hashlib
import os
import pathlib
import posixpath
import re
import stat
from collections.abc import Iterable, Iterator

from pgai_agent_kanban.codegraph.census import DocLinkSettings
from pgai_agent_kanban.codegraph.extractors.base import line_count
from pgai_agent_kanban.codegraph.extractors.python_ast import module_name
from pgai_agent_kanban.codegraph.model import DocFile, DocMention, FileRecord, Node, NodeKind, UnresolvedMention

__all__ = [
    "MAX_DOC_BYTES",
    "DocLinkError",
    "DocLinks",
    "DocMatcher",
    "code_text",
    "is_doc_path",
    "link_docs",
    "select_docs",
    "tokens",
]

#: A doc file larger than this many bytes (1 MiB) is skipped unread and counted.
MAX_DOC_BYTES = 1024 * 1024

# A fence opener: three or more backticks or tildes, any indentation, then the info string.
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_BACKTICKS_RE = re.compile(r"`+")
# A token, with the ``~`` or ``$`` it may start with so that it can be ignored.
_TOKEN_RE = re.compile(r"[~$]?[\w./-]+")
# A file's own node: what a mention of the file names.
_FILE_NODE_KINDS = frozenset({NodeKind.MODULE, NodeKind.SCRIPT, NodeKind.FILE})
# Bare names shorter than this never make a mention.
_MIN_BARE_NAME = 4


class DocLinkError(RuntimeError):
    """A selected doc file could not be read.

    ``reason`` is one line naming the file and the error, fit for the
    ``not indexed (<reason>)`` docs state.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclasses.dataclass(frozen=True)
class DocLinks:
    """What :func:`link_docs` found: the docs read, their mentions and unresolved mentions, the docs skipped.

    ``skipped`` holds the root-relative paths of the doc files over
    :data:`MAX_DOC_BYTES`, sorted; they have no :class:`DocFile` and were
    not read.
    """

    docs: tuple[DocFile, ...] = ()
    mentions: tuple[DocMention, ...] = ()
    unresolved: tuple[UnresolvedMention, ...] = ()
    skipped: tuple[str, ...] = ()


# -- doc files ---------------------------------------------------------------


def is_doc_path(path: str, settings: DocLinkSettings) -> bool:
    """Whether root-relative *path* matches a ``doc_paths`` pattern and no ``doc_exclude`` pattern."""
    if not any(fnmatch.fnmatchcase(path, pattern) for pattern in settings.doc_paths):
        return False
    return not any(fnmatch.fnmatchcase(path, pattern) for pattern in settings.doc_exclude)


def select_docs(paths: Iterable[str], settings: DocLinkSettings) -> list[str]:
    """The doc files among root-relative *paths*, sorted; none when ``doc_links`` is off. Reads nothing."""
    if not settings.doc_links:
        return []
    return sorted({path for path in paths if is_doc_path(path, settings)})


def _inside(root: pathlib.Path, path: str) -> pathlib.Path | None:
    """*root*/*path* when it resolves to a file inside *root*, else ``None``."""
    if not path or path.startswith("/") or ".." in path.split("/"):
        return None
    full = root / path
    real_root = os.path.realpath(root)
    if os.path.commonpath([real_root, os.path.realpath(full)]) != real_root:
        return None
    return full


def _read_doc(root: pathlib.Path, path: str) -> bytes | int | None:
    """*path*'s bytes; its size when over :data:`MAX_DOC_BYTES` (unread); ``None`` when it is not a doc file to read.

    Raises:
        DocLinkError: the file exists but could not be read.
    """
    full = _inside(root, path)
    if full is None:
        return None
    try:
        info = os.lstat(full)
        if not stat.S_ISREG(info.st_mode):
            return None
        if info.st_size > MAX_DOC_BYTES:
            return info.st_size
        with open(full, "rb") as handle:
            data = handle.read(MAX_DOC_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DocLinkError(f"doc file {path} could not be read: {exc.strerror or exc}") from exc
    return len(data) if len(data) > MAX_DOC_BYTES else data


# -- code text and tokens ----------------------------------------------------


def _closes(line: str, fence: str) -> bool:
    """Whether *line* closes a fence opened by *fence*: the same character, at least as many, nothing after."""
    stripped = line.strip()
    return len(stripped) >= len(fence) and stripped == fence[0] * len(stripped)


def _escaped(text: str, index: int) -> bool:
    """Whether the character at *index* follows an odd number of backslashes."""
    count = 0
    while index - count - 1 >= 0 and text[index - count - 1] == "\\":
        count += 1
    return count % 2 == 1


def _spans(paragraph: list[tuple[int, str]]) -> Iterator[tuple[int, str]]:
    """The code spans in *paragraph* (its lines, numbered), one ``(line, text)`` per line a span covers."""
    text = "\n".join(line for _, line in paragraph)
    starts = [0]
    for _, line in paragraph[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    position = 0
    while True:
        opener = _BACKTICKS_RE.search(text, position)
        if opener is None:
            return
        if _escaped(text, opener.start()):
            position = opener.start() + 1
            continue
        run = len(opener.group())
        closer = re.compile(rf"(?<!`)`{{{run}}}(?!`)").search(text, opener.end())
        if closer is None:
            position = opener.end()
            continue
        offset = opener.end()
        for piece in text[offset : closer.start()].split("\n"):
            yield paragraph[bisect.bisect_right(starts, offset) - 1][0], piece
            offset += len(piece) + 1
        position = closer.end()


def code_text(text: str) -> Iterator[tuple[int, str]]:
    """The code text of Markdown *text*, as ``(line, text)`` pairs in document order; lines count from 1.

    Each line of a fenced block is one pair, and each line a code span
    covers is one pair, as the module docstring describes.
    """
    fence = ""
    paragraph: list[tuple[int, str]] = []
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()  # The newline ending the last line starts no line of its own.
    for number, line in enumerate(lines, start=1):
        line = line.removesuffix("\r")
        if fence:
            if _closes(line, fence):
                fence = ""
            else:
                yield number, line
            continue
        opener = _FENCE_OPEN_RE.match(line)
        if opener and not (opener.group(1)[0] == "`" and "`" in opener.group(2)):
            yield from _spans(paragraph) if paragraph else ()
            paragraph, fence = [], opener.group(1)
            continue
        if not line.strip():
            yield from _spans(paragraph) if paragraph else ()
            paragraph = []
            continue
        paragraph.append((number, line))
    if paragraph:
        yield from _spans(paragraph)


def _token(raw: str) -> str:
    """*raw* as a token: leading ``./`` and trailing ``.`` removed; empty when it is to be ignored."""
    if raw.startswith(("/", "~", "$")):
        return ""
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip(".")
    return "" if raw.startswith("/") else raw


def tokens(text: str) -> Iterator[tuple[int, str]]:
    """Every token in Markdown *text*'s code text, as ``(line, token)`` in document order."""
    for number, piece in code_text(text):
        for match in _TOKEN_RE.finditer(piece):
            token = _token(match.group())
            if token:
                yield number, token


# -- matching ----------------------------------------------------------------


def _extension(path: str) -> str:
    """The extension of *path*'s base name (``.sh``), empty when it has none (a dotfile has none)."""
    return posixpath.splitext(posixpath.basename(path))[1]


def _suffixes(path: str) -> Iterator[str]:
    """*path* and each trailing part of it that starts after a ``/`` and still holds one."""
    yield path
    parts = path.split("/")
    for index in range(1, len(parts) - 1):
        yield "/".join(parts[index:])


def _file_node(path: str, nodes: list[Node]) -> Node | None:
    """The node that stands for file *path* itself among its *nodes*, when exactly one does."""
    own = [node for node in nodes if node.kind in _FILE_NODE_KINDS]
    if not own:
        own = [node for node in nodes if node.kind is NodeKind.TEST and node.qualified_name == module_name(path)]
    return own[0] if len(own) == 1 else None


def _identity(node: Node) -> tuple[str, str, int, str]:
    return (node.qualified_name, node.file, node.line_start, node.kind.value)


class DocMatcher:
    """What one token names, from the indexed *files*, the *nodes* and the builder's *listing*.

    :meth:`mention` gives the one definition a token names, and
    :meth:`unresolved` whether a token is a path no file has, both as the
    module docstring defines them. ``external`` nodes are not definitions.
    """

    def __init__(self, files: Iterable[FileRecord | str], nodes: Iterable[Node], listing: Iterable[str]) -> None:
        indexed = sorted({record if isinstance(record, str) else record.path for record in files})
        by_file: dict[str, list[Node]] = {}
        self._by_qualified: dict[str, list[Node]] = {}
        self._by_name: dict[str, list[Node]] = {}
        for node in nodes:
            if node.kind is NodeKind.EXTERNAL:
                continue
            by_file.setdefault(node.file, []).append(node)
            self._by_qualified.setdefault(node.qualified_name, []).append(node)
            if len(node.name) >= _MIN_BARE_NAME:
                self._by_name.setdefault(node.name, []).append(node)
        self._file_nodes = {path: _file_node(path, by_file.get(path, [])) for path in indexed}
        self._by_path: dict[str, list[str]] = {}
        for path in indexed:
            for suffix in _suffixes(path):
                self._by_path.setdefault(suffix, []).append(path)
            base = posixpath.basename(path)
            if _extension(base) and base != path:
                self._by_path.setdefault(base, []).append(path)
        self._extensions = frozenset(filter(None, (_extension(path) for path in indexed)))
        self._listed = frozenset(suffix for path in (*listing, *indexed) for suffix in _suffixes(path))

    def mention(self, token: str) -> Node | None:
        """The one definition *token* names, or ``None`` when it names none or several."""
        named: dict[tuple, Node | None] = {}
        for node in self._by_qualified.get(token, ()):
            named[_identity(node)] = node
        for path in dict.fromkeys(self._by_path.get(token, ())):
            node = self._file_nodes.get(path)
            named[_identity(node) if node is not None else ("file", path)] = node
        if len(token) >= _MIN_BARE_NAME:
            for node in self._by_name.get(token, ()):
                named[_identity(node)] = node
        if len(named) != 1:
            return None
        return next(iter(named.values()))

    def unresolved(self, token: str) -> bool:
        """Whether *token* is a path, with an indexed file's extension, that no listed file equals or ends with."""
        return "/" in token and _extension(token) in self._extensions and token not in self._listed


# -- the doc pass ------------------------------------------------------------


def _scan(path: str, text: str, matcher: DocMatcher) -> tuple[set[DocMention], set[UnresolvedMention]]:
    """Doc *path*'s mentions and unresolved mentions, read from its *text*."""
    mentions: set[DocMention] = set()
    unresolved: set[UnresolvedMention] = set()
    for line, token in tokens(text):
        node = matcher.mention(token)
        if node is not None:
            mentions.add(DocMention(path, line, token, node.qualified_name, node.file, node.line_start))
        elif matcher.unresolved(token):
            unresolved.add(UnresolvedMention(path, line, token))
    return mentions, unresolved


def link_docs(
    root: str | os.PathLike[str],
    listing: Iterable[str],
    files: Iterable[FileRecord | str],
    nodes: Iterable[Node],
    settings: DocLinkSettings,
) -> DocLinks:
    """The doc files of checkout *root*, their mentions and unresolved mentions; writes nothing.

    *listing* is the builder's file listing (root-relative paths,
    :attr:`~.builder.Listing.paths`), *files* the indexed files (their
    records or paths) and *nodes* the graph's nodes. The doc files are the
    listed paths :func:`select_docs` keeps; each is read once, as UTF-8 with
    undecodable bytes replaced, and only its code text is matched. The same
    inputs always give the same result.

    Raises:
        DocLinkError: a selected doc file exists but could not be read.
    """
    listing = tuple(listing)
    selected = select_docs(listing, settings)
    if not selected:
        return DocLinks()
    root_path = pathlib.Path(root)
    matcher = DocMatcher(files, nodes, listing)
    docs: list[DocFile] = []
    mentions: set[DocMention] = set()
    unresolved: set[UnresolvedMention] = set()
    skipped: list[str] = []
    for path in selected:
        data = _read_doc(root_path, path)
        if data is None:
            continue
        if isinstance(data, int):
            skipped.append(path)
            continue
        docs.append(DocFile(path, hashlib.sha256(data).hexdigest(), line_count(data) if data else 0))
        found, gone = _scan(path, data.decode("utf-8", errors="replace"), matcher)
        mentions |= found
        unresolved |= gone
    return DocLinks(
        docs=tuple(docs),
        mentions=tuple(
            sorted(mentions, key=lambda m: (m.doc, m.line, m.token, m.target, m.target_file, m.target_line))
        ),
        unresolved=tuple(sorted(unresolved, key=lambda u: (u.doc, u.line, u.path))),
        skipped=tuple(skipped),
    )
