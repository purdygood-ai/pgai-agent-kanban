#!/usr/bin/env python3
"""
halt_state.py — Compute the current halt state of a kanban project root.

The core function:

    compute_halt_state(project_root: Path) -> tuple[str, str | None]

Returns a ``(state, event)`` pair that describes whether the project is
running normally, draining toward a halt, or fully halted. Where every stop
in force is wanted rather than one state, :func:`halt_stops` lists them: the
``HALT`` first, then a pending ``HALT-AFTER``. The display pair
:func:`halt_flag_and_text` (data.sh's per-project ``HALT_FLAG`` /
``HALT_TEXT``, where a fleet ``HALT`` halts every project) builds on it.

``HALT-AFTER`` is for one project: a file of that name at the kanban root
is not a stop and no function here reads it.

State values
------------
``'halted'``
    A ``HALT`` sentinel file is present in *project_root*.  The event string
    is read from the file body (stripped and lowercased).  Known event tokens
    are the supported halt_after tokens plus 'rc' and 'pm': rc, pm, coder,
    writer, tester, cm.  An unrecognised token passes through as the raw
    lowercased value rather than raising.  An empty or whitespace-only body
    yields ``None`` for the event.  The file halts whatever its bytes: a body
    that is not valid UTF-8 is decoded with each undecodable byte replaced
    by U+FFFD, never raised.

``'draining'``
    A ``HALT-AFTER`` sentinel file is present and its body parses to a valid
    token (via :func:`pgai_agent_kanban.halt_after.token.parse_token`).  The
    event string is the parsed token; an empty body is ``rc``.  If
    ``parse_token`` returns ``None`` (a readable body that is no valid
    token) the file is treated as absent and state falls through to
    ``'normal'``.  A ``HALT-AFTER`` that cannot be opened, or whose body is
    not valid UTF-8, is still a stop: ``'draining'`` with event ``None``.

``'normal'``
    Neither ``HALT`` nor a valid ``HALT-AFTER`` file is present.  Event is
    always ``None``.

Priority: ``HALT`` beats ``HALT-AFTER``; if both files exist, the result is
``'halted'``.

Usage (CLI)
-----------
::

    python3 -m pgai_agent_kanban.dashboard.halt_state <project_root>

Prints one ``state\\tevent`` line per stop :func:`halt_stops` lists -- the
``halted`` line first -- or the one line ``normal\\tNone`` when there is
none (``event`` is the string ``None`` when no event was found).  Bash
callers read each line with ``IFS=$'\\t' read -r state event``.

Usage (import)
--------------
::

    from pgai_agent_kanban.dashboard.halt_state import compute_halt_state
    from pgai_agent_kanban.env import resolve_kanban_root

    # $PGAI_AGENT_KANBAN_ROOT_PATH, the fleet-scope HALT's home
    state, event = compute_halt_state(resolve_kanban_root())
"""

import pathlib
import sys
from pathlib import Path

# Run by file path (``python3 .../halt_state.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package import below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.halt_after.token import parse_token  # noqa: E402

# Supported event tokens for the HALT file body.  Unknown tokens fall through
# as-is (raw lowercased string) rather than raising.
_SUPPORTED_EVENTS = frozenset({"rc", "pm", "coder", "writer", "tester", "cm"})


def read_halt(project_root: Path) -> "tuple[str, str | None] | None":
    """``('halted', event_or_None)`` when *project_root* holds a ``HALT``, else ``None``.

    The event is the body stripped and lowercased, ``None`` for an empty
    body or one that cannot be opened; undecodable bytes are replaced.

    Raises:
        OSError: *project_root* cannot be searched (its ``HALT`` cannot be
            looked for).
    """
    halt_path = project_root / "HALT"
    if not halt_path.exists():
        return None
    try:
        body = halt_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        body = ""
    normalised = body.strip().lower()
    return ("halted", normalised if normalised else None)


def read_drain(project_root: Path) -> "tuple[str, str | None] | None":
    """``('draining', token)`` for a pending ``HALT-AFTER`` in *project_root*, else ``None``.

    A body that parses to a valid token gives that token (an empty body is
    ``rc``); a readable body that is no valid token gives ``None`` (not a
    stop). A ``HALT-AFTER`` that cannot be opened, or whose body is not
    valid UTF-8, gives ``('draining', None)``: a stop whose event is not
    known, never another event or no stop.

    Raises:
        OSError: *project_root* cannot be searched.
    """
    halt_after_path = project_root / "HALT-AFTER"
    if not halt_after_path.exists():
        return None
    try:
        content = halt_after_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return ("draining", None)
    token = parse_token(content)
    return ("draining", token) if token is not None else None


def halt_stops(project_root: Path) -> "list[tuple[str, str | None]]":
    """Every stop in force at *project_root*: the ``HALT`` first, then a pending ``HALT-AFTER``.

    Each stop is the pair :func:`read_halt` or :func:`read_drain` gives; a
    directory with neither gives ``[]``. A ``HALT`` does not hide the
    ``HALT-AFTER`` beside it: that one promotes once the ``HALT`` is cleared.

    Raises:
        OSError: *project_root* cannot be searched.
    """
    return [stop for stop in (read_halt(project_root), read_drain(project_root)) if stop is not None]


def compute_halt_state(project_root: Path) -> "tuple[str, str | None]":
    """Return ``(state, event)`` reflecting the current halt state.

    Checks for ``HALT`` and ``HALT-AFTER`` sentinel files under
    *project_root* and returns a two-tuple describing the project's halt
    condition.

    Priority order:

    1. ``HALT`` present → ``('halted', event_or_None)``
    2. ``HALT-AFTER`` present with valid token → ``('draining', token)``
    3. ``HALT-AFTER`` present that cannot be read as text → ``('draining', None)``
    4. ``HALT-AFTER`` present with invalid token → falls through to normal
    5. Neither present → ``('normal', None)``

    Args:
        project_root: Path to the project root directory.  The function
            never raises if *project_root* does not exist, contains no
            sentinel files, or holds a sentinel that cannot be read or is
            not valid UTF-8.

    Returns:
        A ``(state, event)`` tuple where *state* is one of ``'halted'``,
        ``'draining'``, or ``'normal'``, and *event* is a lowercase string
        token or ``None``.

    Raises:
        OSError: *project_root* exists but cannot be searched.

    Examples:
        >>> from pathlib import Path
        >>> import tempfile, os
        >>> with tempfile.TemporaryDirectory() as d:
        ...     compute_halt_state(Path(d))
        ('normal', None)
    """
    return read_halt(project_root) or read_drain(project_root) or ("normal", None)


#: The text a HALT over a pending HALT-AFTER reads as: the HALT first,
#: then the HALT-AFTER that promotes once the HALT is cleared.
_HALT_OVER_DRAINING = "HALT, {draining}"


def _draining_text(event: str | None) -> str:
    """``"HALT-AFTER <event>"``, or ``"HALT-AFTER"`` for a token-less drain."""
    return f"HALT-AFTER {event}" if event else "HALT-AFTER"


def halt_flag_and_text(project_root: Path, kanban_root: Path) -> "tuple[str, str]":
    """Return the dashboard's ``(HALT_FLAG, HALT_TEXT)`` pair for a project.

    The same pair ``team/scripts/dashboard/data.sh`` publishes, from
    :func:`halt_stops` on *project_root* and the kanban-wide ``HALT``
    sentinel.  A fleet ``HALT`` stops every project, so it sets the flag
    whatever the project's own state, and every stop in force is named:

    - project halted                              -> ``("yes", "HALT")``
    - project halted, its HALT-AFTER E pending    -> ``("yes", "HALT, HALT-AFTER E")``
    - draining with event E, *kanban_root*/HALT   -> ``("yes", "HALT, HALT-AFTER E")``
    - draining with event E                       -> ``("no", "HALT-AFTER E")``
    - normal, but *kanban_root*/HALT exists       -> ``("yes", "HALT")``
    - otherwise                                   -> ``("no", "")``

    A ``HALT-AFTER`` at *kanban_root* is not a stop: HALT-AFTER is for one
    project.

    Args:
        project_root: The project's root directory; it need not exist (a
            missing directory reads as normal, leaving only the global
            sentinel to consult).
        kanban_root:  The kanban root holding the global ``HALT`` sentinel.

    Returns:
        ``(flag, text)``: flag ``"yes"`` or ``"no"``; text ``""``,
        ``"HALT"``, ``"HALT-AFTER <event>"``, or ``"HALT, HALT-AFTER <event>"``.
    """
    states = dict(halt_stops(project_root))
    draining = _draining_text(states["draining"]) if "draining" in states else ""
    halted = "halted" in states or (kanban_root / "HALT").is_file()
    if halted:
        return ("yes", _HALT_OVER_DRAINING.format(draining=draining) if draining else "HALT")
    return ("no", draining)


def effective_halt_flag_and_text(project_root: Path, kanban_root: Path) -> "tuple[str, str]":
    """Return ``(flag, text)`` for every stop a project is under, as the dashboard header shows it.

    The same pair as :func:`halt_flag_and_text`: a project's own ``HALT``
    and ``HALT-AFTER`` and the kanban-wide ``HALT``. A ``HALT-AFTER`` at
    *kanban_root* is ignored (HALT-AFTER is for one project), so it adds
    nothing here.
    """
    return halt_flag_and_text(project_root, kanban_root)


# ---------------------------------------------------------------------------
# CLI entry point (bash callers)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <project_root>", file=sys.stderr)
        sys.exit(1)

    project_root_arg = Path(sys.argv[1])
    # One "state TAB event" line per stop (the string 'None' for an absent
    # event), or "normal TAB None". Bash callers: IFS=$'\t' read -r state event
    for state, event in halt_stops(project_root_arg) or [("normal", None)]:
        print(f"{state}\t{event}")
