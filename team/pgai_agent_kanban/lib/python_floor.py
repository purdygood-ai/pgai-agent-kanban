"""
python_floor.py — the kanban's Python 3.12+ check, for a Python entry point.

A script run directly (``python3 some_script.py``) by an interpreter older
than the kanban needs dies on the first import that interpreter lacks, with
a traceback that does not say why.  Calling :func:`require_python` before
any other import turns that into the dual-channel refusal the shell side
prints (``team/scripts/lib/python_version_guard.sh``, the same error key and
floor): the interpreter's path and version, and a remedy that runs the same
command again under a 3.12+ interpreter.

Public API
----------
    MIN_PYTHON                       -> tuple[int, int]   (3, 12)
    python_too_old(version_info)     -> bool
    require_python(what, argv=None)  -> None   (exits 1 when too old)

This module is imported by interpreters older than the floor, so it is
written to parse and run on Python 3.7 and newer: it imports nothing from
the kanban but the shared error-contract emitter, its annotations are never
evaluated (``from __future__ import annotations``), and it uses no syntax or
standard-library name newer than 3.7.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys

from pgai_agent_kanban.lib.error_contract import emit_error_contract

#: The oldest Python the kanban runs on; the shell guard's floor is the same.
MIN_PYTHON = (3, 12)

#: Machine key of the refusal; the shell guard prints the same one.
PYTHON_TOO_OLD = "python_version_guard.too_old"


def python_too_old(version_info: tuple[int, ...] | None = None) -> bool:
    """Return True when *version_info* (default: the running interpreter's) is older than :data:`MIN_PYTHON`."""
    found = tuple(sys.version_info if version_info is None else version_info)
    return found[:2] < MIN_PYTHON


def _modern_interpreter() -> str:
    """Return the path of a python3.N (N >= 12) on PATH, newest first, else ``python3.12``."""
    for minor in range(20, MIN_PYTHON[1] - 1, -1):
        found = shutil.which(f"python3.{minor}")
        if found:
            return found
    return f"python3.{MIN_PYTHON[1]}"


def require_python(what: str, argv: list[str] | None = None) -> None:
    """Exit 1 with the dual-channel refusal when the running interpreter is older than 3.12.

    Call it before any import the old interpreter may lack.  Returns
    without output on 3.12 or newer.

    Args:
        what: The program that stopped, named in the message (its file name).
        argv: The command line to re-run in the remedy; defaults to
              ``sys.argv``.  Its first element is the script path.
    """
    if not python_too_old():
        return
    found = ".".join(str(part) for part in sys.version_info[:3])
    floor = ".".join(str(part) for part in MIN_PYTHON)
    command = list(sys.argv if argv is None else argv)
    if command:
        command[0] = os.path.abspath(command[0])
    modern = _modern_interpreter()
    message = (
        f"The python3 running {what}, {sys.executable or 'python3'}, is {found}; pgai-agent-kanban needs "
        f"Python {floor} or newer, so {what} stopped before its imports. "
        f"Run it again with a Python {floor} or newer interpreter."
    )
    remedy = " ".join(shlex.quote(part) for part in [modern] + command)
    # BLOCK-WORTHY (docs/blocking-site-census.md): verification unable to run
    # -- the interpreter lacks names the program imports, so it cannot start.
    # CENSUS-ANCHOR: python-floor-too-old-01
    emit_error_contract(PYTHON_TOO_OLD, message, remedy)
    sys.exit(1)
