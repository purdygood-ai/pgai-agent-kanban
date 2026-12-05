"""
env.py — Canonical resolver for the kanban root environment variables.

This module is the single, authoritative reader of the kanban root variables
(PGAI_AGENT_KANBAN_ROOT_PATH and KANBAN_ROOT) in Python.  Every Python entry
point that needs the kanban root must call ``resolve_kanban_root()``; no other module may call
``os.environ["PGAI_AGENT_KANBAN_ROOT_PATH"]`` or
``os.environ.get("PGAI_AGENT_KANBAN_ROOT_PATH")`` directly.

Design contract (mirrors team/scripts/lib/env_bootstrap.sh):

  1. Takes the root in the order team/scripts/lib/env_bootstrap.sh states:
     an explicit root (a ``--kanban-root`` value) first, then
     ``PGAI_AGENT_KANBAN_ROOT_PATH``, then ``KANBAN_ROOT``. A difference
     between the two variables is never refused; the order decides.
     Python never parses shell-env files — bash owns sourcing; Python owns
     consuming.  The api-server launcher (api-server.sh) sources shell-env and
     hands the resolved value to uvicorn via the inherited process environment,
     so by the time any Python code runs the variable is already present.

  2. Absolutizes the value with ``pathlib.Path.resolve()`` so the returned
     path is always absolute regardless of how the caller set the env var.

  3. Fails loud when no root is given and both variables are unset or empty,
     raising ``RuntimeError`` with a message that matches the bash prelude
     grammar:

         PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken

     Callers should let this propagate; it is a programmer / configuration
     error, not a recoverable condition.

Usage::

    from pgai_agent_kanban.env import resolve_kanban_root

    kanban_root = resolve_kanban_root()   # Path, always absolute
    kanban_root = resolve_kanban_root(args.kanban_root)

``resolve_kanban_root(override)`` is the CLI form: an explicit root first,
then the variables. ``resolve_kanban_root_or_default`` is the form the PM
planner's helpers use: the same precedence, the value returned as given, not
absolutized. Neither falls back to a fixed path such as one under ``HOME``:
with no root given and both variables unset or blank, both raise the
``RuntimeError`` above.
"""

from __future__ import annotations

import os
from pathlib import Path

# The canonical message prefix matches the bash prelude's fail-loud grammar
# (env_bootstrap.sh line: "PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env
# missing or broken at <candidate>/shell-env").  Python has no candidate path
# because bash owns sourcing; the clause after the em-dash adapts accordingly.
_FAIL_LOUD_MSG = "PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken"


def root_from_environment() -> str:
    """The kanban root the environment names, stripped; ``""`` when it names none.

    ``PGAI_AGENT_KANBAN_ROOT_PATH`` when set and non-blank, else
    ``KANBAN_ROOT`` -- the order team/scripts/lib/env_bootstrap.sh states.
    """
    return os.environ.get("PGAI_AGENT_KANBAN_ROOT_PATH", "").strip() or os.environ.get("KANBAN_ROOT", "").strip()


def resolve_kanban_root(override: str | os.PathLike[str] | None = None) -> Path:
    """Read, absolutize, and return the kanban root path.

    Precedence: *override* when given and non-empty, then
    ``PGAI_AGENT_KANBAN_ROOT_PATH``, then ``KANBAN_ROOT``
    (:func:`root_from_environment`). There is no fixed fallback path. A
    leading ``~`` is expanded and the result absolutized, so the returned
    path is always absolute.

    Args:
        override: An explicit root, such as a ``--kanban-root`` CLI value.

    Raises:
        RuntimeError: When no root is given and both variables are unset or
            empty, with the message:
            ``PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken``

    Returns:
        An absolute :class:`pathlib.Path`. Whether it exists is the caller's
        check.

    Note:
        This function reads the environment on every call.  Callers that
        construct long-lived objects (e.g. ``OpsContext``) should call this
        once at construction time and store the result.
    """
    raw = str(override).strip() if override is not None else ""
    if not raw:
        raw = root_from_environment()
    if not raw:
        raise RuntimeError(_FAIL_LOUD_MSG)
    return Path(raw).expanduser().resolve()


def resolve_kanban_root_or_default(kanban_root: str | os.PathLike[str] | None = None) -> Path:
    """The kanban root: *kanban_root* when given, else the environment's.

    The environment is read on every call (no caching), so a test that sets
    the variable gets its own root. The value is returned as given, not
    absolutized.

    Raises:
        RuntimeError: When *kanban_root* is None and both variables are
            unset or blank (:func:`root_from_environment`), with the shared
            fail-loud message; no path under ``HOME`` is ever returned.
    """
    if kanban_root is not None:
        return Path(kanban_root)
    raw = root_from_environment()
    if not raw:
        raise RuntimeError(_FAIL_LOUD_MSG)
    return Path(raw)


def no_root_line(prog: str, flag: str = "--kanban-root") -> str:
    """The one line a CLI prints, before exiting 2, when it is named no kanban root.

    It carries the shared fail-loud message and names *flag* -- the CLI's own
    root option, ``--kanban-root`` unless the CLI spells it otherwise -- in
    the ``<prog>: error: ...`` shape argparse uses for every other usage
    error, so the CLI ends with one line rather than a traceback.
    """
    return f"{prog}: error: {_FAIL_LOUD_MSG}; pass {flag} PATH or export PGAI_AGENT_KANBAN_ROOT_PATH\n"
