"""
ticket_names.py — the files and symbols a task README names, for the context pack a dispatch carries.

:func:`ticket_names` reads the ``## Inputs`` and ``## Required Output``
sections of a task README (through :func:`~pgai_agent_kanban.task_status.read_section`)
and returns two sorted, de-duplicated lists:

``files``
    Every path token that names an existing file under the checkout root,
    relative to the root with ``/`` separators. A token is a run of text
    between blanks, backticks, quotes, brackets, parentheses, commas and
    semicolons, with a trailing ``.`` or ``:`` and a ``:LINE`` or
    ``:LINE-LINE`` suffix dropped. A relative token is read against the root;
    an absolute one must resolve inside it. A path outside the root (the
    requirements path a materialized README starts its inputs with, say), a
    directory, and a path through a symlink that leaves the root never count.

``symbols``
    Every backticked span that reads as an identifier: a name, a dotted
    qualified name (``shapes.geometry.area``), or a bash ``file::function``
    name (``lib/common.sh::greet``), with a trailing ``()`` dropped. These are
    candidates: the caller keeps the ones the graph defines.

Nothing outside those two sections is read. No file under the root is opened,
only checked for existence. Never raises for what the README says; reading the
README itself can raise :class:`OSError` (:func:`read_ticket_names`).

Public API
----------
``SECTIONS``                                  the headings read, in order.
``TicketNames``                               the two lists.
``ticket_names(text, root) -> TicketNames``   from README text.
``read_ticket_names(path, root) -> TicketNames``  from a README file.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import re

from pgai_agent_kanban.task_status import read_section

__all__ = ["SECTIONS", "TicketNames", "read_ticket_names", "ticket_names"]

#: The task README sections whose text names the ticket's files and symbols.
SECTIONS = ("Inputs", "Required Output")

# A path token: anything between the delimiters prose and markdown wrap a path in.
_TOKEN_RE = re.compile(r"[^\s`'\"()\[\]{}<>,;]+")
# A ``file:12`` or ``file:12-30`` location suffix.
_LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")
_BACKTICKED_RE = re.compile(r"`([^`\n]+)`")
# A name, a dotted qualified name, or a bash ``path::function`` name.
_IDENTIFIER_RE = re.compile(r"(?:[\w./-]+::)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


@dataclasses.dataclass(frozen=True)
class TicketNames:
    """The files under the root a README names, and the backticked identifiers it names, each sorted once."""

    files: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.files or self.symbols)


def _sections_text(text: str) -> str:
    """The bodies of :data:`SECTIONS` in *text*, joined; an absent section adds nothing."""
    bodies = (read_section(text, heading, fences=True) for heading in SECTIONS)
    return "\n".join(body for body in bodies if body)


def _file_under(root: pathlib.Path, token: str) -> str | None:
    """*token* as a path relative to *root* when it names an existing file inside it, else None."""
    token = _LINE_SUFFIX_RE.sub("", token.rstrip(".:"))
    if not token or token in (".", ".."):
        return None
    candidate = pathlib.Path(token)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
    except (OSError, ValueError):
        # A token too long for the filesystem, or one holding a NUL byte, names no file.
        return None
    return resolved.relative_to(root).as_posix()


def _identifier(span: str) -> str | None:
    """*span* without a trailing ``()`` when it reads as an identifier, else None."""
    name = span.strip().removesuffix("()")
    return name if _IDENTIFIER_RE.fullmatch(name) else None


def ticket_names(text: str, root: str | os.PathLike[str]) -> TicketNames:
    """The files under *root* and the backticked identifiers that README *text*'s :data:`SECTIONS` name."""
    body = _sections_text(text)
    if not body:
        return TicketNames()
    resolved_root = pathlib.Path(root).resolve()
    files = {path for token in _TOKEN_RE.findall(body) if (path := _file_under(resolved_root, token))}
    symbols = {name for span in _BACKTICKED_RE.findall(body) if (name := _identifier(span))}
    return TicketNames(files=tuple(sorted(files)), symbols=tuple(sorted(symbols)))


def read_ticket_names(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> TicketNames:
    """:func:`ticket_names` for the task README at *path*. Raises OSError when it cannot be read."""
    return ticket_names(pathlib.Path(path).read_text(encoding="utf-8", errors="replace"), root)
