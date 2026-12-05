"""
reading_gaps.py — what a build saw but could not read in full: directories it never entered, lines it misread.

Two kinds of gap make an answer incomplete without making a file uncovered,
so the census and the state never count them; the builder records both in
the graph's ``meta`` and :mod:`.query` names them in an answer's ``gap``.

Unread directories
------------------
``git ls-files`` lists a submodule (a tracked ``gitlink``) and a repository
nested untracked in the checkout (listed with a trailing ``/``) as one entry
each, never their files, so the graph reads nothing inside them. The listing
records each as an :class:`UnreadDirectory`, its ``kind`` :data:`SUBMODULE` or
:data:`NESTED_REPOSITORY`, and the builder writes them to ``meta``
``unread_directories`` (a JSON list of :meth:`UnreadDirectory.to_dict`). Any
file in one could define or call any symbol, so every answer that a file the
graph does not read could change is incomplete while one is listed. A walk
(outside git) reads into a nested repository like any other directory, so it
records none.

Partly read files
-----------------
A file read with error regions (``error-nodes(N)``) holds lines its extractor
could not read with certainty. The extractor gives each region's line span
(``ExtractResult.error_lines``) and the builder writes them to ``meta``
``partly_read``: a JSON object mapping each such file to its spans as
``[first, last]`` pairs. A refresh keeps the spans of the files it did not
read again and replaces those of the files it did. An answer about a name
that appears on one of those lines is incomplete.

Public API
----------
``SUBMODULE``, ``NESTED_REPOSITORY``     the two kinds of unread directory.
``META_UNREAD_DIRECTORIES``, ``META_PARTLY_READ``  the ``meta`` keys the builder writes.
``UnreadDirectory``                      one directory the listing met and did not enter.
``unread_directory(root, entry) -> UnreadDirectory | None``  *entry* of a git listing, when it is one.
``read_unread_directories(store) -> tuple[UnreadDirectory, ...]``
``read_partly_read(store) -> dict[str, tuple[tuple[int, int], ...]]``
``partly_read_after(previous, fresh, kept) -> dict[str, list[list[int]]]``  the spans to record after a build.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import stat
from collections.abc import Iterable, Mapping, Sequence

from pgai_agent_kanban.codegraph.store import GraphStore

__all__ = [
    "META_PARTLY_READ",
    "META_UNREAD_DIRECTORIES",
    "NESTED_REPOSITORY",
    "SUBMODULE",
    "UnreadDirectory",
    "partly_read_after",
    "read_partly_read",
    "read_unread_directories",
    "unread_directory",
]

#: A tracked git submodule.
SUBMODULE = "submodule"
#: A git repository inside the checkout that the checkout does not track.
NESTED_REPOSITORY = "nested repository"
_KINDS = frozenset({SUBMODULE, NESTED_REPOSITORY})

#: The directories the last build's listing met and did not enter, as a JSON list of :meth:`UnreadDirectory.to_dict`.
META_UNREAD_DIRECTORIES = "unread_directories"
#: Each partly read file's error-region line spans, as a JSON object of ``[first, last]`` pair lists by path.
META_PARTLY_READ = "partly_read"


@dataclasses.dataclass(frozen=True)
class UnreadDirectory:
    """A directory under the root, relative with ``/`` separators and no trailing ``/``, that no build reads."""

    path: str
    kind: str

    def to_dict(self) -> dict[str, str]:
        """``{"path": ..., "kind": ...}``."""
        return {"path": self.path, "kind": self.kind}


def unread_directory(root: pathlib.Path, entry: str) -> UnreadDirectory | None:
    """*entry*, one path ``git ls-files -co`` printed under *root*, as an unread directory; else ``None``.

    A trailing ``/`` is an untracked nested repository; an entry that is a directory (not a symlink) is a
    submodule. Anything else, a file or a path that is gone, is not a directory.
    """
    if entry.endswith("/"):
        return UnreadDirectory(entry.rstrip("/"), NESTED_REPOSITORY)
    try:
        is_directory = stat.S_ISDIR(os.lstat(root / entry).st_mode)
    except OSError:
        return None
    return UnreadDirectory(entry, SUBMODULE) if is_directory else None


def _meta_json(store: GraphStore, key: str) -> object:
    try:
        return json.loads(store.get_meta(key) or "null")
    except ValueError:
        return None


def read_unread_directories(store: GraphStore) -> tuple[UnreadDirectory, ...]:
    """The unread directories *store*'s last build recorded; none when unset or unreadable."""
    value = _meta_json(store, META_UNREAD_DIRECTORIES)
    if not isinstance(value, list):
        return ()
    return tuple(
        UnreadDirectory(str(entry["path"]), str(entry["kind"]))
        for entry in value
        if isinstance(entry, Mapping) and entry.get("path") and entry.get("kind") in _KINDS
    )


def _spans(value: object) -> tuple[tuple[int, int], ...]:
    """*value*, a list of ``[first, last]`` pairs, as spans; a pair of another shape is skipped."""
    if not isinstance(value, list):
        return ()
    spans = []
    for pair in value:
        if isinstance(pair, Sequence) and len(pair) == 2 and all(isinstance(line, int) for line in pair):
            spans.append((int(pair[0]), int(pair[1])))
    return tuple(spans)


def read_partly_read(store: GraphStore) -> dict[str, tuple[tuple[int, int], ...]]:
    """Each partly read file's error-region spans, as *store*'s last build recorded them; empty when unset."""
    value = _meta_json(store, META_PARTLY_READ)
    if not isinstance(value, Mapping):
        return {}
    found = {str(path): _spans(spans) for path, spans in value.items()}
    return {path: spans for path, spans in found.items() if spans}


def partly_read_after(
    previous: Mapping[str, Sequence[tuple[int, int]]],
    fresh: Mapping[str, Sequence[tuple[int, int]]],
    kept: Iterable[str],
) -> dict[str, list[list[int]]]:
    """The spans to record after a build: *fresh* for the files it read, *previous* for the *kept* files it did
    not read again, sorted by path."""
    merged = {path: previous[path] for path in kept if path in previous}
    merged.update(fresh)
    return {path: [[first, last] for first, last in merged[path]] for path in sorted(merged) if merged[path]}
