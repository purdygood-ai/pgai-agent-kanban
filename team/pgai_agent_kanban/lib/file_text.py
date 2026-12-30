"""
file_text.py -- read a file's text for a reader that treats a missing file as no data.

``read_text_or_none(path)`` returns the file's text decoded as UTF-8, any
undecodable byte replaced with U+FFFD, or None when the file is missing or
cannot be read. It never raises ``OSError``, so a reader of an optional
record (a log, a state file, an intake file) needs no try block of its own.

Usage (import)::

    from pgai_agent_kanban.lib.file_text import read_text_or_none
    text = read_text_or_none(pathlib.Path("bugs/.bug-claims.log"))
    if text is None:
        return []
"""

from __future__ import annotations

import pathlib

__all__ = ["read_text_or_none"]


def read_text_or_none(path: pathlib.Path) -> str | None:
    """*path*'s text, or None when it is missing or cannot be read."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
