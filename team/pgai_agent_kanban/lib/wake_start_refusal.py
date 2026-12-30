"""
wake_start_refusal.py — whether every wake on a kanban root refuses to start, and why.

A wake loads its environment and its settings before it enters any project:
it checks and sources the root's ``secrets``, then ``load_config`` checks
``kanban.cfg``. A refusal there ends every wake of every role for every
project. :func:`read_wake_start_refusal` asks the same code in a child
process -- ``scripts/lib/wake_start_check.sh`` beside this package -- and
returns the refusal it prints as a :class:`WakeStartRefusal`, or ``None``
when a wake would start. The accepted values are the loader's own; none is
listed here.

The child starts from an environment cleared down to ``HOME``, ``PATH``,
``USER`` and ``LOGNAME``, with the kanban root as
``PGAI_AGENT_KANBAN_ROOT_PATH`` (and ``PYTHONDONTWRITEBYTECODE``): the loader takes a set variable over the
``kanban.cfg`` key, so a value exported in the caller's shell would hide
what a scheduled wake reads, and with no ``PGAI_PROJECT_NAME`` the refusal
is recorded in no project's refusal ledger. The check creates and changes
nothing. Only the refusal's ``error:``, ``message:`` and ``remedy:`` lines
are read (or, for a refusal that is one ``ERROR:`` line, that line), so no
text of a file the wake sources reaches a report.

A root with no ``kanban.cfg`` is not checked (``None``): there is nothing
for the loader to read, and the callers name a missing ``kanban.cfg`` in
their own way.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import re
import shlex
import subprocess

#: The check script, relative to the folder holding ``pgai_agent_kanban/``.
CHECK_SCRIPT = pathlib.PurePosixPath("scripts") / "lib" / "wake_start_check.sh"

#: The only variables of the caller's environment the check inherits.
INHERITED_VARIABLES = ("HOME", "PATH", "USER", "LOGNAME")

#: Seconds the check may run before it is given up (it answers in well under one).
CHECK_TIMEOUT_SECONDS = 30.0

#: The check's exit status when the wake environment could not be built.
EXIT_ENVIRONMENT = 125
#: The check's exit status when ``load_config`` refused ``kanban.cfg``.
EXIT_SETTINGS = 3

#: Where a refusal stands: building the wake environment (``secrets`` or
#: ``claude-env``), or loading the settings (``kanban.cfg``).
STAGE_ENVIRONMENT = "environment"
STAGE_SETTINGS = "settings"

_CONTRACT_FIELD_RE = re.compile(r"^\s*(error|message|remedy):\s*(.*?)\s*$", re.MULTILINE)
_ERROR_LINE_RE = re.compile(r"^\s*ERROR:\s*(.*?)\s*$", re.MULTILINE)


@dataclasses.dataclass(frozen=True)
class WakeStartRefusal:
    """The refusal that ends every wake on a kanban root before any project is entered."""

    #: :data:`STAGE_ENVIRONMENT` or :data:`STAGE_SETTINGS`.
    stage: str
    #: The refusal's error key; ``""`` for a refusal that is one ``ERROR:`` line.
    error: str
    #: The refusal's message, or its ``ERROR:`` line, without a trailing period.
    message: str
    #: The refusal's own remedy, or for an ``ERROR:`` line the command that opens the file to correct.
    remedy: str

    @property
    def reason(self) -> str:
        """``<error key>: <message>``, or the message alone when there is no key."""
        return f"{self.error}: {self.message}" if self.error else self.message

    @property
    def cause(self) -> str:
        """One clause naming the refusal, shared by every report that names it."""
        return f"every wake refuses to start ({self.reason})"


def check_script(own_tree: os.PathLike | str | None = None) -> pathlib.Path:
    """The check script of *own_tree*, by default the tree this package sits in (never another)."""
    tree = pathlib.Path(own_tree) if own_tree is not None else pathlib.Path(__file__).resolve().parents[2]
    return tree / CHECK_SCRIPT


def wake_environment(kanban_root: str) -> dict[str, str]:
    """The environment the check starts from: :data:`INHERITED_VARIABLES` of this process, the root, no bytecode."""
    env = {name: os.environ[name] for name in INHERITED_VARIABLES if name in os.environ}
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = kanban_root
    # The Python the loader starts writes no bytecode beside the install's package.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def parse_refusal(returncode: int, stdout: str, stderr: str, cfg: str) -> WakeStartRefusal | None:
    """The refusal the check reported by *returncode* and its output, or ``None`` when it reported none.

    Exit :data:`EXIT_ENVIRONMENT` reads the refusal from *stderr*, exit
    :data:`EXIT_SETTINGS` from *stdout*; each field is its last line there,
    the refusal being the last thing printed. A settings refusal with no
    ``error:`` line is its last ``ERROR:`` line, its remedy opening *cfg*.
    Any other status (a check that could not run) reports nothing.
    """
    if returncode == EXIT_ENVIRONMENT:
        stage, text = STAGE_ENVIRONMENT, stderr
    elif returncode == EXIT_SETTINGS:
        stage, text = STAGE_SETTINGS, stdout
    else:
        return None
    fields = dict(_CONTRACT_FIELD_RE.findall(text))
    if fields.get("error"):
        return WakeStartRefusal(stage, fields["error"], fields.get("message", "").rstrip("."), fields.get("remedy", ""))
    lines = _ERROR_LINE_RE.findall(text)
    if stage == STAGE_SETTINGS and lines:
        remedy = f"correct that line of {cfg}: ${{EDITOR:-vi}} {shlex.quote(cfg)}"
        return WakeStartRefusal(stage, "", f"ERROR: {lines[-1]}".rstrip("."), remedy)
    script = CHECK_SCRIPT.name
    return WakeStartRefusal(stage, "", f"{script} exited with status {returncode} and named no refusal", "")


def read_wake_start_refusal(
    kanban_root: os.PathLike | str, *, script: os.PathLike | str | None = None
) -> WakeStartRefusal | None:
    """The refusal every wake on *kanban_root* would stop on, or ``None`` when a wake would start.

    Runs :func:`check_script` (or *script*) once in :func:`wake_environment`.
    ``None`` too when the root has no ``kanban.cfg`` or the check could not
    run or finish within :data:`CHECK_TIMEOUT_SECONDS`.
    """
    root = os.fspath(kanban_root)
    cfg = os.path.join(root, "kanban.cfg")
    if not os.path.isfile(cfg):
        return None
    try:
        done = subprocess.run(
            ["bash", os.fspath(script) if script is not None else str(check_script()), root],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            env=wake_environment(root),
            timeout=CHECK_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_refusal(done.returncode, done.stdout, done.stderr, cfg)
