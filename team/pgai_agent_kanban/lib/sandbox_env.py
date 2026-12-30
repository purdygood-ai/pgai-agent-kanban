"""
sandbox_env.py
==============
The names a sandbox removes or repoints, listed once, and the environment a
command run in a sandbox root gets.

An agent's session inherits variables that hold resolved paths of the live
install. A command meant to act on a scratch kanban root must not see them:
each one outranks the root names for the code that honours it, so a command
that inherits one acts on the live install whatever root it was given.

Names
-----
``ROOT_NAMES``
    ``KANBAN_ROOT`` and ``PGAI_AGENT_KANBAN_ROOT_PATH``: set to the sandbox root.
``TEMP_NAME``
    ``PGAI_AGENT_KANBAN_TEMP_DIR``: set to the sandbox's own temp root.
``LIVE_NAMES``
    The live names: removed from a sandboxed command's environment. Why each
    one is on the list:

    - ``PGAI_PROJECT_ROOT``: a wake exports it as the live install's
      ``projects/<project>`` folder, and it outranks both root names.
    - ``PGAI_TASKS_DIR``, ``PGAI_QUEUE_DIR``, ``PGAI_RELEASE_STATE_PATH``,
      ``PGAI_REQUIREMENTS_DIR``: resolved paths of one project's task
      folders, queues, release state and requirements in the live install.
    - ``PP_TEMP_DIR``: the project's folder under the live temp root.
    - ``STOP_FILE`` and ``STOP_FILE_SOURCE``: the file that stops every wake,
      and where that answer came from.
    - ``PGAI_DEV_TREE_PATH``: the operator's real checkout, whose origin is
      the real remote; code that needs a source tree finds its own.
``HOME_CLEARED_NAMES``
    ``CLAUDE_CONFIG_DIR`` and ``PGAI_PROJECT_NAME``: removed as well when the
    command gets a home of its own (a probe of ``install.sh`` or
    ``upgrade.sh``, which write under ``$HOME``).
``CRONTAB_CMD_NAME``
    ``PGAI_CRONTAB_CMD``: the crontab command every kanban script that reads
    or writes the crontab runs when it is set; a sandbox sets it to a
    stand-in that changes no crontab.

Every other variable is passed on unchanged -- ``PATH``, ``PGAI_AGENT_ROLE``
and ``PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE`` among them, since the git
boundary guard needs both of the last two to refuse a remote verb.

``scripts/sandbox-run.sh`` is the command that uses this module; the test
harness's autouse fixture ``_block_live_kanban_writes`` reads ``LIVE_NAMES``
too, so the two never disagree on what a live name is.

Command line
------------
Run by file path (``python3 -I sandbox_env.py ...``, as ``sandbox-run.sh``
does) or as ``python3 -m pgai_agent_kanban.lib.sandbox_env``. It imports
nothing but the standard library, so it runs by path with no package root
on ``sys.path``.

  live-names
      Print each live name on a line of its own.

  run --root DIR --temp-dir DIR --crontab-cmd PATH [--home DIR] -- COMMAND [ARG...]
      Replace this process with COMMAND, run with ``sandbox_environ`` of this
      process's environment; the exit status is COMMAND's. A COMMAND that
      cannot be found exits 127 and one that cannot be started 126, as a
      shell does, with one line on stderr. A command line it cannot read
      exits 2.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

ROOT_NAMES: tuple[str, ...] = ("KANBAN_ROOT", "PGAI_AGENT_KANBAN_ROOT_PATH")

TEMP_NAME = "PGAI_AGENT_KANBAN_TEMP_DIR"

LIVE_NAMES: tuple[str, ...] = (
    "PGAI_PROJECT_ROOT",
    "PGAI_TASKS_DIR",
    "PGAI_QUEUE_DIR",
    "PGAI_RELEASE_STATE_PATH",
    "PGAI_REQUIREMENTS_DIR",
    "PP_TEMP_DIR",
    "STOP_FILE",
    "STOP_FILE_SOURCE",
    "PGAI_DEV_TREE_PATH",
)

HOME_CLEARED_NAMES: tuple[str, ...] = ("CLAUDE_CONFIG_DIR", "PGAI_PROJECT_NAME")

CRONTAB_CMD_NAME = "PGAI_CRONTAB_CMD"

# Exit statuses for a command that never started, as a POSIX shell gives them.
EXIT_NOT_FOUND = 127
EXIT_NOT_RUNNABLE = 126
EXIT_USAGE = 2


def sandbox_environ(
    environ: Mapping[str, str],
    *,
    root: str,
    temp_dir: str,
    crontab_cmd: str,
    home: str | None = None,
) -> dict[str, str]:
    """The environment a command run in sandbox *root* gets, built from *environ*.

    Every live name is removed, both root names are set to *root*, the temp
    name to *temp_dir* and the crontab command to *crontab_cmd*. With *home*,
    ``HOME`` is set to it and the home-cleared names are removed too. Every
    other name keeps the value it has in *environ*; *environ* itself is not
    changed.
    """
    env = {name: value for name, value in environ.items() if name not in LIVE_NAMES}
    for name in ROOT_NAMES:
        env[name] = root
    env[TEMP_NAME] = temp_dir
    env[CRONTAB_CMD_NAME] = crontab_cmd
    if home is not None:
        env["HOME"] = home
        for name in HOME_CLEARED_NAMES:
            env.pop(name, None)
    return env


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sandbox_env.py",
        description="The names a sandbox removes or repoints, and running a command with them.",
    )
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("live-names", help="print each live name on a line of its own")
    run = verbs.add_parser(
        "run",
        help="run a command in a sandbox root; the command follows a bare --",
        usage="sandbox_env.py run --root DIR --temp-dir DIR --crontab-cmd PATH [--home DIR] -- COMMAND [ARG...]",
    )
    run.add_argument("--root", required=True, help="the sandbox root both root names are set to")
    run.add_argument("--temp-dir", required=True, help="the temp root the temp name is set to")
    run.add_argument("--crontab-cmd", required=True, help="the crontab stand-in PGAI_CRONTAB_CMD is set to")
    run.add_argument("--home", default=None, help="set HOME to this folder and remove the home-cleared names")
    return parser


def _split_command(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split *argv* at its first bare ``--``: the options before it, the command after it."""
    words = list(argv)
    if "--" in words:
        cut = words.index("--")
        return words[:cut], words[cut + 1 :]
    return words, []


def _exec(command: list[str], env: dict[str, str]) -> int:
    """Replace this process with *command* under *env*; return a shell's status when it cannot start."""
    try:
        os.execvpe(command[0], command, env)
    except FileNotFoundError:
        print(f"sandbox-run: {command[0]}: command not found", file=sys.stderr)
        return EXIT_NOT_FOUND
    except OSError as err:
        print(f"sandbox-run: {command[0]}: cannot run: {err.strerror or err}", file=sys.stderr)
        return EXIT_NOT_RUNNABLE
    return EXIT_NOT_RUNNABLE  # execvpe returns only by raising


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line in *argv* (default: this process's arguments)."""
    options, command = _split_command(sys.argv[1:] if argv is None else argv)
    args = _build_parser().parse_args(options)
    if args.verb == "live-names":
        print("\n".join(LIVE_NAMES))
        return 0
    if not command:
        print("sandbox_env.py run: no command after a bare --", file=sys.stderr)
        return EXIT_USAGE
    env = sandbox_environ(
        os.environ,
        root=args.root,
        temp_dir=args.temp_dir,
        crontab_cmd=args.crontab_cmd,
        home=args.home,
    )
    return _exec(command, env)


if __name__ == "__main__":
    sys.exit(main())
