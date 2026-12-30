#!/usr/bin/env python3
"""
scripted_run.py -- the wake's own run of a CM open-rc or release task: the
command it runs, the log it writes, and the state it records from the exit.

A scripted operation is a CM task whose script the wake runs itself instead
of dispatching the CM agent (``team/scripts/lib/wake_cm_scripted.sh`` marks
one). This module is everything about that run that is not wake plumbing:

Commands (absolute paths, the same from any working directory)
    open-rc  ``<kanban root>/scripts/cm/open-rc.sh --project <p> --detailed-exit <Release Version> <task id>``
    release  ``<kanban root>/scripts/cm/release.sh --project <p> --detailed-exit``, preceded, when the
             project pushes (:func:`pushes_to_remote`, the shared push-decision resolver
             ``pp_push_policy`` asks: a registered project whose ``project.cfg [project]
             push_to_remote`` is absent, blank or ``true``), by
             ``<kanban root>/scripts/deep-verify-freshness-check.sh --project <p> --version <v>``. The
             freshness check's result is named in the Summary and never changes the outcome.
             release.sh runs with ``PGAI_CM_SCRIPTED_RELEASE_TASK`` set to the task id, so an
             approval-gate refusal's remedy requeues this task with ``reset.sh`` rather than telling
             the operator to run release.sh by hand.

Log
    Output goes to the task's ``logs/open-rc.log`` or ``logs/release.log``. An earlier log is
    first renamed ``<name>.previous-RUN-<n>``, n the first free number from 1, the way the wake
    rotates ``artifacts/report.md``; nothing is overwritten. Each command is framed in the log by a
    ``[scripted-run] $ <command>`` line and a ``[scripted-run] <name> exit=<n>`` line.

Outcome table (the operation script's exit code)
    0    DONE.
    6    DONE; the Summary names the operator inbox entry (release: the tag is already on the
         remote), or, when the task is for a version other than the open release and that
         version is already released, the log's ``[cm-release] Leftover release task:``
         sentence.
    4    WAITING, which the script set (release: verification requeued) -- confirmed, not set.
    5    WONT-DO, which the script set (release: RC cancelled and rebundled, or a task for a
         version that is neither released nor the open release, named by the log's
         ``[cm-release] Leftover release task:`` sentence) -- confirmed, not set.
    7    BLOCKED, Needs Human yes, Blocked By Agent HUMAN, Blockers carrying the error key,
         message and remedy of the project HALT file the script wrote, and a Block Record
         ``agent_unclassified`` owner CM. No inbox entry is written here: the one the HALT wrote
         is the operator's notice.
    9    BLOCKED, Needs Human yes, Blocked By Agent HUMAN (release: the RC's approval gate is not DONE,
         so release.sh refused before the squash and changed nothing), Blockers carrying the error
         key, message and remedy of the ``cm-release.approval-gate-*`` refusal the log records, and a
         Block Record ``agent_unclassified`` owner CM. The Next Recommended Step is that remedy, word
         for word: approve the gate with ``close.sh``, then requeue this task with ``reset.sh`` and
         the wake releases (or cancel the RC). A log that records no refusal gets the same text from
         :func:`pgai_agent_kanban.cm.approval_gate.gate_refusal`. No inbox entry or HALT file is
         written.
    124  ``timeout``: the watchdog stopped the run; the wake's timeout path records the state.
    any other (1, 2, 8, 127 for a missing script, ...)
         ``diagnose``: no state is written; the wake dispatches the CM agent to diagnose.
    An exit 4 or 5 that finds the task not WAITING or WONT-DO is ``diagnose`` too.

What a recorded outcome writes: State, Needs Human, Summary, Blockers and the Block Record through
:func:`pgai_agent_kanban.task_status.write_task_status`; Artifacts, Next Recommended Step, Blocked
By Agent and Blocked Reason (exits 7 and 9) and ``## Model`` (``none (scripted)``) directly, as an agent
writes them. The Summary opens ``Agent: CM (scripted by the wake), Model: none`` and names the
command, exit code, RC branch or tag, log path, any ``[cm-release push-result]`` lines and any
``## Push Lag Event`` for the version. ``logs/progress.log`` gets the start and command lines
(``run``) and the exit and outcome lines (``record``), whatever the outcome.

tokens.json
    ``tokens`` merges the run into the task's ``artifacts/tokens.json`` through
    :func:`pgai_agent_kanban.lib.token_capture.write_tokens_record`, the one writer of that file:
    ``provider`` ``script``, ``agent`` ``cm``, ``rc_version`` the task's release version,
    ``invocations`` 1, ``elapsed_seconds``, ``timestamp``, ``total_cost_usd`` 0.0 (a float), an empty
    ``model_usage`` and one ``dispatches`` entry with ``provider`` ``script``, ``session_id`` null,
    ``cost_source`` ``none``, the script's exit code and every part figure null. A diagnosis call the
    wake dispatches afterwards merges through the same writer as any provider call: a second
    ``dispatches`` entry after the script's, unchanged, the real ``provider`` on top and
    ``invocations`` 2.

Usage (CLI, consumed by the wake's scripted dispatch)::

    python3 -m pgai_agent_kanban.cm.scripted_run commands --project NAME --task-id ID --operation OP
    python3 -m pgai_agent_kanban.cm.scripted_run run      --project NAME --task-id ID --operation OP
    python3 -m pgai_agent_kanban.cm.scripted_run record   --project NAME --task-id ID --operation OP \\
        --exit-code N
    python3 -m pgai_agent_kanban.cm.scripted_run tokens   --project NAME --task-id ID --operation OP \\
        --elapsed-seconds N --exit-code N [--killed]

Every subcommand takes ``--kanban-root DIR`` (default: KANBAN_ROOT, else
PGAI_AGENT_KANBAN_ROOT_PATH). ``commands`` prints each command as one shell-quoted line, in run
order. ``run`` rotates the log, writes the progress lines, runs the commands with their output
appended to the log, and exits with the operation script's own status (127 when the script is
missing, 126 when it cannot be executed). ``record`` prints ``outcome=`` (``recorded``,
``timeout`` or ``diagnose``), ``state=`` (the state recorded, else ``none``), ``inbox_entry=``
(``none`` when none is named) and ``reason=`` lines and exits 0. ``tokens`` writes the task's
``tokens.json`` record and prints nothing; a file it cannot write or merge is one ``scripted_run:
WARNING:`` stderr line and exit 1, the wake's token capture being best effort. A refused input or status write
prints the dual-channel ``error:`` / ``message:`` / ``remedy:`` block on stderr and exits 2,
having written nothing; argparse usage errors exit 2 as well.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import os
import pathlib
import re
import shlex
import subprocess
import sys
from collections.abc import Sequence

# Run by file path the module has no parent package; put this tree's own
# package root first so the package imports resolve from the same tree.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban import task_status as ts  # noqa: E402
from pgai_agent_kanban.cm import approval_gate  # noqa: E402
from pgai_agent_kanban.cm.release_state_records import record_blocks  # noqa: E402
from pgai_agent_kanban.lib.branch_prefix import branch_prefix_for_project_root, release_tag_name  # noqa: E402
from pgai_agent_kanban.lib.error_contract import (  # noqa: E402
    emit_error_contract,
    format_error_contract,
    module_file_command,
)
from pgai_agent_kanban.lib.push_decision import resolve_push_decision  # noqa: E402
from pgai_agent_kanban.lib.token_capture import write_tokens_record  # noqa: E402
from pgai_agent_kanban.lib.version_arg import is_release_version  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.ops.errors import ContractError  # noqa: E402
from pgai_agent_kanban.overwatch.halt_provenance import unhalt_command  # noqa: E402

__all__ = [
    "AGENT_LINE",
    "EXIT_APPROVAL_GATE",
    "EXIT_TIMEOUT",
    "OPERATIONS",
    "OUTCOME_DIAGNOSE",
    "OUTCOME_RECORDED",
    "OUTCOME_TIMEOUT",
    "SCRIPTED_MODEL",
    "SCRIPT_AGENT",
    "SCRIPT_PROVIDER",
    "RecordResult",
    "ScriptedCommand",
    "ScriptedRunError",
    "ScriptedTask",
    "build_commands",
    "classify_exit",
    "load_task",
    "read_halt_contract",
    "record_outcome",
    "rotate_log",
    "run_commands",
    "write_scripted_tokens_record",
]

OPERATIONS = ("open-rc", "release")

#: The first words of every Summary a scripted run records.
AGENT_LINE = "Agent: CM (scripted by the wake), Model: none"
#: The ``## Model`` value a recorded scripted outcome writes.
SCRIPTED_MODEL = "none (scripted)"
#: The ``provider`` a scripted run's tokens.json record and its dispatches entry carry.
SCRIPT_PROVIDER = "script"
#: The ``agent`` a scripted run's tokens.json record is counted under.
SCRIPT_AGENT = "cm"

#: The watchdog's exit status for a run past the task's budget.
EXIT_TIMEOUT = 124
#: What ``run`` exits with when a command's executable is missing / not executable.
EXIT_NOT_FOUND = 127
EXIT_NOT_EXECUTABLE = 126
#: What the CLI exits with on a refused input or status write.
EXIT_REFUSED = 2

OUTCOME_RECORDED = "recorded"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_DIAGNOSE = "diagnose"

FRESHNESS_NAME = "freshness-check"
_LOG_MARK = "[scripted-run]"
_PUSH_RESULT_MARK = "[cm-release push-result]"
_INBOX_RE = re.compile(r"\bINBOX-\d+\b")
#: The environment variable naming the release task to release.sh's approval-gate stage.
SCRIPTED_RELEASE_TASK_ENV = "PGAI_CM_SCRIPTED_RELEASE_TASK"


class ScriptedRunError(ContractError):
    """A refused scripted-run input or status write; nothing was run or written."""


@dataclasses.dataclass(frozen=True)
class ScriptedCommand:
    """One command of a scripted run: a name for the log frame and its argv."""

    name: str
    argv: tuple[str, ...]

    @property
    def line(self) -> str:
        """The command as one shell-quoted line."""
        return shlex.join(self.argv)


@dataclasses.dataclass(frozen=True)
class ScriptedTask:
    """The task a scripted run belongs to, with every path it reads or writes."""

    kanban_root: pathlib.Path
    project: str
    task_id: str
    operation: str
    version: str

    @property
    def project_root(self) -> pathlib.Path:
        """The project folder, ``<kanban root>/projects/<project>``."""
        return self.kanban_root / "projects" / self.project

    @property
    def task_dir(self) -> pathlib.Path:
        """The task folder, ``tasks/<task id>`` under the project folder."""
        return self.project_root / "tasks" / self.task_id

    @property
    def status_file(self) -> pathlib.Path:
        """The task's ``status.md``."""
        return self.task_dir / "status.md"

    @property
    def log_path(self) -> pathlib.Path:
        """``logs/open-rc.log`` or ``logs/release.log``."""
        return self.task_dir / "logs" / f"{self.operation}.log"

    @property
    def tokens_json(self) -> pathlib.Path:
        """The task's ``artifacts/tokens.json``."""
        return self.task_dir / "artifacts" / "tokens.json"

    @property
    def progress_log(self) -> pathlib.Path:
        """The task's ``logs/progress.log``."""
        return self.task_dir / "logs" / "progress.log"

    @property
    def log_rel(self) -> str:
        """The log path relative to the task folder, as an agent names it."""
        return f"logs/{self.operation}.log"

    @property
    def halt_file(self) -> pathlib.Path:
        """The project-scoped HALT file release.sh writes."""
        return self.project_root / "HALT"

    @property
    def release_state(self) -> pathlib.Path:
        """The project's ``release-state.md``."""
        return self.project_root / "release-state.md"


@dataclasses.dataclass(frozen=True)
class RecordResult:
    """What :func:`record_outcome` decided and wrote.

    ``state`` is the state recorded (or confirmed), ``None`` for a timeout or
    diagnose outcome, which write no state. ``reason`` is one plain sentence.
    """

    outcome: str
    state: str | None
    reason: str
    inbox_entry: str | None = None
    summary: str | None = None


# ---------------------------------------------------------------------------
# Task and commands
# ---------------------------------------------------------------------------


def _self_command(*args: str) -> str:
    """This module run by file path with *args*, as a runnable remedy."""
    return module_file_command(pathlib.Path(__file__).resolve(), *args)


def _started_version(task_dir: pathlib.Path, task_id: str, operation: str) -> str:
    """The version the last ``scripted run started`` line of the task's logs/progress.log names, else ``""``."""
    try:
        text = (task_dir / "logs" / "progress.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    pattern = rf"scripted run started:\s+{re.escape(operation)}\s+(\S+)\s+for task\s+{re.escape(task_id)}(?!\S)"
    found = re.findall(pattern, text)
    return found[-1] if found else ""


def load_task(
    kanban_root: os.PathLike[str] | str, project: str, task_id: str, operation: str, *, after_run: bool = False
) -> ScriptedTask:
    """Resolve and check the task a scripted run is for.

    The version is the task README's ``## Release Version``; a release task
    without one falls back to release-state.md's ``## Active RC`` (the
    version release.sh itself ships). With *after_run* (the steps that
    follow a run, ``tokens`` and ``record``) such a task first takes the
    version of the run's own start line in logs/progress.log, the last one
    when there are several: a release that shipped has set Active RC to
    ``none``.

    Raises:
        ScriptedRunError: an operation other than open-rc or release, no
            status.md for the task, or no ``vX.Y.Z`` version to name.
    """
    root = pathlib.Path(kanban_root).expanduser().resolve()
    if operation not in OPERATIONS:
        raise ScriptedRunError(
            "scripted_run.operation_unknown",
            f"operation '{operation}' is not a scripted operation (accepted: {', '.join(OPERATIONS)}); "
            "nothing was run or written.",
            _self_command(
                "commands",
                "--kanban-root",
                str(root),
                "--project",
                project,
                "--task-id",
                task_id,
                "--operation",
                "release",
            ),
        )
    task_dir = root / "projects" / project / "tasks" / task_id
    if not (task_dir / "status.md").is_file():
        raise ScriptedRunError(
            "scripted_run.task_missing",
            f"task {task_id} has no status.md at {task_dir / 'status.md'}; nothing was run or written.",
            f"ls -la {shlex.quote(str(task_dir))}",
        )
    readme = task_dir / "README.md"
    try:
        readme_text = readme.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        readme_text = ""
    version = ts.section_value(readme_text, "Release Version").strip()
    if not is_release_version(version) and operation == "release" and after_run:
        version = _started_version(task_dir, task_id, operation)
    if not is_release_version(version) and operation == "release":
        try:
            state_text = (root / "projects" / project / "release-state.md").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            state_text = ""
        version = ts.section_value(state_text, "Active RC").strip()
    if not is_release_version(version):
        raise ScriptedRunError(
            "scripted_run.version_missing",
            f"task {task_id} names no release version (expected vX.Y.Z under ## Release Version in {readme}); "
            f"the {operation} command cannot be built, so nothing was run or written.",
            f"grep -n -A2 'Release Version' {shlex.quote(str(readme))}",
        )
    return ScriptedTask(root, project, task_id, operation, version)


def pushes_to_remote(kanban_root: os.PathLike[str] | str, project: str) -> bool:
    """True when *project*'s release pushes: the shared push-decision resolver answers ``push``.

    This is the answer ``pp_push_policy`` (team/scripts/lib/project_paths.sh) gives release.sh: a
    registered project with a ``dev_tree_path`` pushes when ``[project] push_to_remote`` is absent,
    blank or ``true``; ``false`` does not push, any other value is refused on stderr and does not
    push, and an unresolved project does not.
    """
    return resolve_push_decision(kanban_root, project).may_push


def build_commands(task: ScriptedTask) -> list[ScriptedCommand]:
    """The commands a scripted run of *task* runs, in order; the last is the operation's."""
    scripts = task.kanban_root / "scripts"
    if task.operation == "open-rc":
        return [
            ScriptedCommand(
                "open-rc",
                (
                    str(scripts / "cm" / "open-rc.sh"),
                    "--project",
                    task.project,
                    "--detailed-exit",
                    task.version,
                    task.task_id,
                ),
            )
        ]
    commands = []
    if pushes_to_remote(task.kanban_root, task.project):
        commands.append(
            ScriptedCommand(
                FRESHNESS_NAME,
                (
                    str(scripts / "deep-verify-freshness-check.sh"),
                    "--project",
                    task.project,
                    "--version",
                    task.version,
                ),
            )
        )
    commands.append(
        ScriptedCommand("release", (str(scripts / "cm" / "release.sh"), "--project", task.project, "--detailed-exit"))
    )
    return commands


# ---------------------------------------------------------------------------
# Log rotation, progress lines, running
# ---------------------------------------------------------------------------


def rotate_log(path: os.PathLike[str] | str) -> pathlib.Path | None:
    """Rename an existing *path* to ``<name>.previous-RUN-<n>``; return the new path.

    n is the first number from 1 with no file of that name. The rename is a
    hard link then an unlink, so a name taken in between is never
    overwritten: the next number is tried instead. Returns None when *path*
    does not exist.
    """
    src = pathlib.Path(path)
    if not src.is_file():
        return None
    n = 1
    while True:
        dest = src.with_name(f"{src.name}.previous-RUN-{n}")
        if not dest.exists():
            try:
                os.link(src, dest)
            except FileExistsError:
                n += 1
                continue
            except OSError:
                # No hard links on this filesystem: rename, the name checked free just above.
                os.rename(src, dest)
                return dest
            src.unlink()
            return dest
        n += 1


def _progress(task: ScriptedTask, message: str) -> None:
    """Append one ``<ISO time> <message>`` line to the task's logs/progress.log."""
    stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    task.progress_log.parent.mkdir(parents=True, exist_ok=True)
    with task.progress_log.open("a", encoding="utf-8") as fh:
        fh.write(f"{stamp} {' '.join(message.split())}\n")


def _run_one(argv: Sequence[str], log, env: dict[str, str] | None = None) -> int:
    """Run *argv* with stdout and stderr appended to the open *log*; return its status.

    *env* is the child's whole environment; None inherits this process's.
    """
    try:
        return subprocess.run(
            list(argv), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env
        ).returncode
    except FileNotFoundError:
        log.write(f"{_LOG_MARK} not found: {argv[0]}\n")
        return EXIT_NOT_FOUND
    except OSError as exc:
        log.write(f"{_LOG_MARK} cannot execute {argv[0]}: {exc}\n")
        return EXIT_NOT_EXECUTABLE


def run_commands(task: ScriptedTask) -> int:
    """Run *task*'s commands into its log and return the operation script's exit status.

    Rotates an earlier log first, writes the progress start line and one
    command line per command, and frames each command in the log. The
    freshness check's status is recorded in the log only: it never stops
    the release command and never becomes the returned status.
    """
    commands = build_commands(task)
    rotated = rotate_log(task.log_path)
    started = f"scripted run started: {task.operation} {task.version} for task {task.task_id}"
    if rotated is not None:
        started += f" (earlier log rotated to logs/{rotated.name})"
    _progress(task, started)
    task.log_path.parent.mkdir(parents=True, exist_ok=True)
    status = 0
    with task.log_path.open("a", encoding="utf-8") as log:
        for command in commands:
            _progress(task, f"command: {command.line}")
            log.write(f"{_LOG_MARK} $ {command.line}\n")
            log.flush()
            env = None
            if command.name == "release":
                env = {**os.environ, SCRIPTED_RELEASE_TASK_ENV: task.task_id}
            status = _run_one(command.argv, log, env)
            log.write(f"{_LOG_MARK} {command.name} exit={status}\n")
            log.flush()
    return status


def write_scripted_tokens_record(
    tokens_json_path: os.PathLike[str] | str,
    rc_version: str,
    elapsed_seconds: int | str,
    exit_code: int | None,
    *,
    killed: bool = False,
    now: str | None = None,
) -> dict:
    """Merge one scripted run into the tokens.json at *tokens_json_path*; return the record written.

    The run is written through ``write_tokens_record`` as a call with no cost and no model:
    ``provider`` ``script``, ``agent`` ``cm``, ``total_cost_usd`` 0.0 and an empty ``model_usage``
    for a new file, and a ``dispatches`` entry with ``session_id`` null, ``cost_source`` ``none``,
    *exit_code*, *killed* and every part figure null. An existing file is merged as the writer
    merges any call (its totals and earlier entries kept, ``invocations`` plus 1).

    Args:
        tokens_json_path: The task's ``artifacts/tokens.json``; its folder is created when absent.
        rc_version:       The release version the operation is for (``none`` keeps the file's).
        elapsed_seconds:  The run's seconds; a string is read with ``coerce_elapsed_seconds``.
        exit_code:        The operation script's exit status, or None.
        killed:           True when the watchdog ended the run.
        now:              The ``timestamp`` to write; default the current UTC time.

    Raises:
        OSError, TypeError, ValueError: as ``write_tokens_record`` raises them; the existing file
            is left in place.
    """
    path = pathlib.Path(tokens_json_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return write_tokens_record(
        {"total_cost_usd": 0.0, "model_usage": {}},
        path,
        "none",
        SCRIPT_PROVIDER,
        SCRIPT_AGENT,
        elapsed_seconds,
        rc_version,
        "",
        now,
        session_id=None,
        exit_code=exit_code,
        killed=killed,
        cost_source="none",
        pricing={},
    )


# ---------------------------------------------------------------------------
# Reading what the run left
# ---------------------------------------------------------------------------

_FIELD_LINE_RE = re.compile(r"^[ \t]*#?[ \t]*(?P<key>[A-Za-z][A-Za-z_-]*)[ \t]*:[ \t]*(?P<value>.*?)[ \t]*$")
_CONTRACT_KEYS = ("error", "message", "remedy")
# Keys of the HALT file's other comment lines, which end a contract field.
_HALT_OTHER_KEYS = ("resolution", "halt-writer", "halt-reason", "halt-trigger")


def _contract_from_lines(lines: Sequence[str], *, continuation: bool) -> dict[str, str] | None:
    """The first ``error``/``message``/``remedy`` triple in *lines*, or None.

    Lines may carry a leading ``#`` (the HALT file comments each line). With
    *continuation*, a line that starts no known field extends the field
    above it, as a multi-line message is written into the HALT file.
    """
    fields: dict[str, str] = {}
    current: str | None = None
    for raw in lines:
        match = _FIELD_LINE_RE.match(raw)
        key = match.group("key").lower() if match else ""
        if key in _CONTRACT_KEYS:
            if key in fields and all(k in fields for k in _CONTRACT_KEYS):
                break
            fields[key] = match.group("value")
            current = key
        elif key in _HALT_OTHER_KEYS or not continuation:
            current = None
        elif current is not None:
            extra = raw.strip().lstrip("#").strip()
            if extra:
                fields[current] = f"{fields[current]} {extra}".strip()
    if all(fields.get(k, "").strip() for k in _CONTRACT_KEYS):
        return {k: fields[k].strip() for k in _CONTRACT_KEYS}
    return None


def read_halt_contract(halt_file: os.PathLike[str] | str) -> dict[str, str] | None:
    """The ``error``/``message``/``remedy`` a project HALT file carries, or None.

    Reads the comment block ``cm_halt`` writes (``# error:   <key>`` and so
    on), liberal in spacing and case.
    """
    try:
        text = pathlib.Path(halt_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _contract_from_lines(text.splitlines(), continuation=True)


def _read_text(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


_HALT_BANNER_RE = re.compile(r"^[ \t]*\[cm-release\][ \t]+HALT[ \t]*$", re.MULTILINE)
#: The ``error:`` line of release.sh's approval-gate refusal (lib/cm/release_approval_gate.sh).
_GATE_ERROR_RE = re.compile(r"^[ \t]*error[ \t]*:[ \t]*cm-release\.approval-gate", re.MULTILINE | re.IGNORECASE)
#: The exit release.sh --detailed-exit gives its approval-gate refusal.
EXIT_APPROVAL_GATE = 9
#: The line release.sh prints when its task is not for the open release (lib/cm/release_leftover_task.sh).
_LEFTOVER_RE = re.compile(r"^[ \t]*\[cm-release\][ \t]+Leftover release task:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)


def _log_halt_contract(log_text: str) -> dict[str, str] | None:
    """The triple release.sh printed after its last ``[cm-release] HALT`` banner line, or None."""
    banners = list(_HALT_BANNER_RE.finditer(log_text))
    if not banners:
        return None
    return _contract_from_lines(log_text[banners[-1].end() :].splitlines(), continuation=False)


def _log_gate_contract(log_text: str) -> dict[str, str] | None:
    """The triple of the last approval-gate refusal release.sh printed, or None."""
    refusals = list(_GATE_ERROR_RE.finditer(log_text))
    if not refusals:
        return None
    return _contract_from_lines(log_text[refusals[-1].start() :].splitlines(), continuation=False)


def _halt_contract(task: ScriptedTask, log_text: str) -> tuple[dict[str, str] | None, str]:
    """The HALT's triple and where it was read: the HALT file, else the log's HALT block."""
    contract = read_halt_contract(task.halt_file)
    if contract is not None:
        return contract, f"the project HALT file {task.halt_file}"
    contract = _log_halt_contract(log_text)
    if contract is not None:
        return contract, f"{task.log_rel} (the HALT file {task.halt_file} carries none)"
    return None, ""


def _leftover_sentence(exit_code: int, log_text: str) -> str | None:
    """The last ``Leftover release task:`` sentence of an exit 5 or 6 log, or None."""
    found = _LEFTOVER_RE.findall(log_text) if exit_code in (5, 6) else []
    return found[-1] if found else None


def _inbox_entry(log_text: str) -> str | None:
    """The last ``INBOX-<n>`` id the log names, or None."""
    found = _INBOX_RE.findall(log_text)
    return found[-1] if found else None


def _freshness_note(log_text: str) -> str | None:
    """One sentence on the freshness check the log records, or None when it did not run."""
    frame = re.search(
        rf"^{re.escape(_LOG_MARK)} \$ (?P<cmd>[^\n]*deep-verify-freshness-check[^\n]*)\n(?P<out>.*?)"
        rf"^{re.escape(_LOG_MARK)} {FRESHNESS_NAME} exit=(?P<rc>\d+)",
        log_text,
        re.MULTILINE | re.DOTALL,
    )
    if frame is None:
        return None
    rc = int(frame.group("rc"))
    if rc == 0:
        return "DEEP-VERIFY freshness check passed (exit 0)."
    lines = [line.strip() for line in frame.group("out").splitlines() if line.strip()]
    detail = f": {lines[-1]}" if lines else ""
    return f"DEEP-VERIFY freshness check failed (exit {rc}){detail}; it does not change the outcome."


def _push_results(log_text: str) -> list[str]:
    """The log's ``[cm-release push-result]`` lines, in order."""
    return [line.strip() for line in log_text.splitlines() if _PUSH_RESULT_MARK in line]


def _push_lag_events(task: ScriptedTask) -> list[str]:
    """Each ``## Push Lag Event`` in release-state.md for the task's version, as one line."""
    version_re = re.compile(r"^\s*version\s*:\s*" + re.escape(task.version) + r"\s*$", re.IGNORECASE)
    events = []
    for block in record_blocks(_read_text(task.release_state), "Push Lag Event"):
        if any(version_re.match(line) for line in block):
            events.append("; ".join(line.strip() for line in block if line.strip()))
    return events


# ---------------------------------------------------------------------------
# Recording the outcome
# ---------------------------------------------------------------------------


def classify_exit(exit_code: int, current_state: str) -> tuple[str, str | None, str]:
    """Map an operation exit code to ``(outcome, state, reason)`` by the outcome table.

    *current_state* is the task's ``## State`` after the run (upper case):
    exits 4 and 5 confirm the WAITING / WONT-DO the script set, and are
    ``diagnose`` when the task is not in it.
    """
    if exit_code in (0, 6):
        return OUTCOME_RECORDED, "DONE", f"exit {exit_code} records DONE"
    if exit_code == 7:
        return OUTCOME_RECORDED, "BLOCKED", "exit 7 is a release HALT: BLOCKED for the operator"
    if exit_code == EXIT_APPROVAL_GATE:
        return (
            OUTCOME_RECORDED,
            "BLOCKED",
            f"exit {EXIT_APPROVAL_GATE} is a release refused at its approval gate: BLOCKED for the operator",
        )
    if exit_code in (4, 5):
        expected = "WAITING" if exit_code == 4 else "WONT-DO"
        if current_state == expected:
            return OUTCOME_RECORDED, expected, f"exit {exit_code} left the task {expected}, as the script sets it"
        return (
            OUTCOME_DIAGNOSE,
            None,
            f"exit {exit_code} should leave the task {expected}, but its state is {current_state or 'unreadable'}",
        )
    if exit_code == EXIT_TIMEOUT:
        return OUTCOME_TIMEOUT, None, f"exit {EXIT_TIMEOUT}: the watchdog stopped the run past the task's budget"
    return OUTCOME_DIAGNOSE, None, f"exit {exit_code} is not an outcome the wake records"


def _target(task: ScriptedTask) -> str:
    """The RC branch (open-rc) or release tag (release) the operation names."""
    prefix = branch_prefix_for_project_root(task.project_root)
    if task.operation == "open-rc":
        return f"RC branch {prefix}rc/{task.version}"
    return f"tag {release_tag_name(task.version, prefix)}"


def _outcome_sentence(task: ScriptedTask, exit_code: int, inbox: str | None) -> str:
    entry = inbox or "none found in the log"
    if exit_code == 0:
        if task.operation == "open-rc":
            return f"Opened {_target(task)} for {task.version}."
        return f"Released {task.version} as {_target(task)}."
    if exit_code == 6:
        return (
            f"Not shipped: {_target(task)} is already on the remote; nothing changed locally. "
            f"Operator inbox entry: {entry}."
        )
    if exit_code == 4:
        return (
            f"Not shipped yet ({_target(task)} not cut): verification of {task.version} was requeued; "
            "task left WAITING."
        )
    if exit_code == 5:
        return (
            f"Not shipped ({_target(task)} not cut): the squash conflicted, the RC was cancelled and its cargo "
            f"returned for rebundling; task closed WONT-DO by the script. Operator inbox entry: {entry}."
        )
    if exit_code == EXIT_APPROVAL_GATE:
        return (
            f"Not shipped ({_target(task)} not cut): the RC's approval gate is not DONE, so release.sh refused "
            "before the squash and changed nothing."
        )
    return f"HALT ({_target(task)}): the project HALT file {task.halt_file} was written. Inbox entry: {entry}."


def _summary(task: ScriptedTask, exit_code: int, log_text: str, inbox: str | None) -> str:
    command = build_commands(task)[-1]
    parts = [
        f"{AGENT_LINE}.",
        f"Ran `{command.line}`: exit {exit_code}.",
        _leftover_sentence(exit_code, log_text) or _outcome_sentence(task, exit_code, inbox),
        f"Log: {task.log_rel}.",
    ]
    if task.operation == "release":
        note = _freshness_note(log_text)
        if note is None and pushes_to_remote(task.kanban_root, task.project):
            note = "DEEP-VERIFY freshness check: no result in the log."
        if note:
            parts.append(note)
    results = _push_results(log_text)
    if results:
        parts.append("Push results: " + "; ".join(f"`{line}`" for line in results) + ".")
    for event in _push_lag_events(task) if task.operation == "release" else []:
        parts.append(f"Push Lag Event: {event}.")
    return " ".join(parts)


def _artifacts(task: ScriptedTask, exit_code: int) -> str:
    lines = [f"- {task.log_rel} (cm/{_script_name(task)} output, exit {exit_code})"]
    for previous in sorted(task.log_path.parent.glob(f"{task.log_path.name}.previous-RUN-*")):
        lines.append(f"- logs/{previous.name} (an earlier run's output)")
    lines.append("- logs/progress.log (start, command, exit and outcome lines)")
    if exit_code == 7:
        lines.append(f"- {task.halt_file} (the project HALT file)")
    return "\n".join(lines)


def _next_step(
    task: ScriptedTask, exit_code: int, inbox: str | None, contract: dict[str, str] | None, leftover: str | None = None
) -> str:
    if leftover:
        return f"Nothing is left to do for this task: {leftover} The open release ships from its own release task."
    if exit_code == 0 and task.operation == "open-rc":
        return f"{_target(task)} is open for {task.version}; the release's tasks may proceed."
    if exit_code == 0:
        return f"{task.version} is released as {_target(task)}; downstream tasks may proceed."
    if exit_code == 6:
        return (
            f"The operator inbox entry ({inbox or 'listed by scripts/inbox.sh'}) carries the decision on the tag "
            "already on the remote; a re-run of the release meets the same tag."
        )
    if exit_code == 4:
        return (
            f"The requeued TESTER task re-verifies {task.version}; the wake runs this release again once it finishes."
        )
    if exit_code == 5:
        return "The RC is cancelled and its cargo is back in the queue; discovery rebundles it into a new RC."
    if exit_code == EXIT_APPROVAL_GATE:
        remedy = contract["remedy"] if contract else _gate_remedy(task)
        return f"Operator: {remedy}"
    remedy = contract["remedy"] if contract else f"read {task.halt_file} and {task.task_dir / task.log_rel}"
    resume = unhalt_command(task.kanban_root, task.project)
    return f"Operator: resolve the HALT (remedy: `{remedy}`), then resume the project's chain with `{resume}`."


def _gate_remedy(task: ScriptedTask) -> str:
    """The approval-gate remedy release.sh gives this task, for a log that records none."""
    prefix = branch_prefix_for_project_root(task.project_root)
    try:
        check = approval_gate.release_check(task.project_root, task.version)
    except OSError:
        check = None
    refused = None
    if check is not None:
        refused = approval_gate.gate_refusal(
            check,
            task.version,
            f"{prefix}rc/{task.version}",
            f"{prefix}main",
            kanban_root=task.kanban_root,
            project=task.project,
            after_approval=approval_gate.requeue_step(task.kanban_root, task.project, task.task_id),
        )
    if refused is not None:
        return refused[2]
    return f"read {task.task_dir / task.log_rel} to see which approval gate holds the release"


def _script_name(task: ScriptedTask) -> str:
    """The operation script's file name, as the Summary and Blockers name it."""
    return f"{task.operation}.sh"


def _halt_blockers(task: ScriptedTask, contract: dict[str, str] | None, source: str) -> str:
    if contract is None:
        return (
            f"{_script_name(task)} exited 7 (HALT), but no error, message and remedy could be read from "
            f"{task.halt_file} or {task.log_rel}; read both to see what stopped the release."
        )
    block = format_error_contract(contract["error"], contract["message"], contract["remedy"])
    return f"{_script_name(task)} HALT (exit 7); {source} records:\n{block}"


def _gate_blockers(task: ScriptedTask, contract: dict[str, str] | None) -> str:
    if contract is None:
        return (
            f"{_script_name(task)} exited {EXIT_APPROVAL_GATE} (refused at the approval gate), but no error, message "
            f"and remedy could be read from {task.log_rel}; read it to see which gate holds the release."
        )
    block = format_error_contract(contract["error"], contract["message"], contract["remedy"])
    where = f"refused at the approval gate (exit {EXIT_APPROVAL_GATE}); {task.log_rel} records"
    return f"{_script_name(task)} {where}:\n{block}"


def _put(text: str, heading: str, body: str, after: str) -> str:
    """*text* with ``## heading`` set to *body*; an absent section goes after ``## after``, else at the end."""
    try:
        return ts.replace_section(text, heading, body, insert_after=after)
    except ts.TaskStatusError:
        return ts.set_or_append_section(text, heading, body)


def _write_direct_sections(task: ScriptedTask, sections: Sequence[tuple[str, str, str]]) -> None:
    """Write the sections an agent writes directly, in one atomic write."""

    def transform(text: str) -> str:
        for heading, body, after in sections:
            text = _put(text, heading, body, after)
        return text

    ts.rewrite_status_file(task.status_file, transform)


def record_outcome(task: ScriptedTask, exit_code: int) -> RecordResult:
    """Record the outcome of *task*'s scripted run from the operation's *exit_code*.

    Writes the progress exit and outcome lines always, and the task's
    status only for a recorded outcome (see the module docstring's table).

    Raises:
        ScriptedRunError: the status writer refused the write; the state
            write happens first, so a refused write leaves status.md as the
            run left it.
    """
    _progress(task, f"exit: {task.operation} exited {exit_code}")
    current = ts.read_state(task.status_file)
    outcome, state, reason = classify_exit(exit_code, current)
    if outcome != OUTCOME_RECORDED:
        follow = "the wake's timeout path records the state" if outcome == OUTCOME_TIMEOUT else "no state written"
        _progress(task, f"outcome: {outcome} ({reason}); {follow}")
        return RecordResult(outcome, None, reason)

    log_text = _read_text(task.log_path)
    inbox = _inbox_entry(log_text) if exit_code in (5, 6, 7) else None
    summary = _summary(task, exit_code, log_text, inbox)
    direct = [
        ("Model", SCRIPTED_MODEL, "Role"),
        ("Artifacts", _artifacts(task, exit_code), "Summary"),
    ]
    contract = None
    # Exits 4 and 5 confirm the state the script set: only Summary is added.
    fields: dict[str, str] = {}
    if exit_code == 7:
        contract, source = _halt_contract(task, log_text)
        fields = {
            "needs_human": "yes",
            "blockers": _halt_blockers(task, contract, source),
            "reason_code": "agent_unclassified",
        }
        halt_key = contract["error"] if contract else "unreadable"
        direct += [
            ("Blocked By Agent", "HUMAN", "Blockers"),
            (
                "Blocked Reason",
                f"{_script_name(task)} HALT ({halt_key}); the operator resolves it and unhalts the project.",
                "Blocked By Agent",
            ),
        ]
    elif exit_code == EXIT_APPROVAL_GATE:
        contract = _log_gate_contract(log_text)
        fields = {
            "needs_human": "yes",
            "blockers": _gate_blockers(task, contract),
            "reason_code": "agent_unclassified",
        }
        gate_key = contract["error"] if contract else "unreadable"
        direct += [
            ("Blocked By Agent", "HUMAN", "Blockers"),
            (
                "Blocked Reason",
                f"{_script_name(task)} refused at the approval gate ({gate_key}); the operator approves the gate "
                "or cancels the RC.",
                "Blocked By Agent",
            ),
        ]
    elif state == "DONE":
        fields = {"needs_human": "no", "blockers": "none"}
    leftover = _leftover_sentence(exit_code, log_text)
    direct.append(("Next Recommended Step", _next_step(task, exit_code, inbox, contract, leftover), "Needs Human"))
    try:
        ts.write_task_status(
            task.status_file, state=state, summary=summary, project=task.project, key=task.task_id, **fields
        )
        _write_direct_sections(task, direct)
    except ts.TaskStatusError as exc:
        raise ScriptedRunError(exc.error_key, exc.message, exc.remedy) from exc
    _progress(task, f"outcome: {state} recorded ({reason})")
    return RecordResult(outcome, state, reason, inbox, summary)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripted_run.py",
        description=(
            "The wake's own run of a CM open-rc or release task: the commands it runs, the log it writes, "
            "and the state it records from the operation script's exit code."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--kanban-root",
            default="",
            help="kanban root (default: KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH)",
        )
        p.add_argument("--project", required=True, help="project name, e.g. pgai-agent-kanban")
        p.add_argument("--task-id", required=True, help="the CM task's ID (its folder name under tasks/)")
        p.add_argument("--operation", required=True, choices=OPERATIONS, help="the task's cm_operation")

    common(sub.add_parser("commands", help="print each command, shell-quoted, one per line, in run order"))
    common(
        sub.add_parser(
            "run",
            help="rotate the log, run the commands into it, exit with the operation script's status",
        )
    )
    record = sub.add_parser("record", help="record the outcome of the operation script's exit code")
    common(record)
    record.add_argument("--exit-code", required=True, type=int, help="the operation script's exit status")
    tokens = sub.add_parser("tokens", help="merge the run into the task's artifacts/tokens.json as a script record")
    common(tokens)
    tokens.add_argument("--elapsed-seconds", required=True, help="the run's seconds; anything but digits reads as 0")
    tokens.add_argument("--exit-code", required=True, type=int, help="the operation script's exit status")
    tokens.add_argument("--killed", action="store_true", help="the watchdog ended the run (default: false)")
    return parser


def _env_kanban_root(args: argparse.Namespace) -> pathlib.Path:
    """The kanban root from the environment, refused when neither variable is set."""
    try:
        return OpsContext.from_env().kanban_root
    except RuntimeError as exc:
        example = pathlib.Path.home() / "pgai_agent_kanban"
        raise ScriptedRunError(
            "scripted_run.kanban_root_unset",
            f"no kanban root: --kanban-root was not given and the environment names none ({exc}); "
            "nothing was run or written.",
            _self_command(
                "commands",
                "--kanban-root",
                str(example),
                "--project",
                args.project,
                "--task-id",
                args.task_id,
                "--operation",
                args.operation,
            ),
        ) from exc


def _write_tokens(task: ScriptedTask, args: argparse.Namespace) -> int:
    """The ``tokens`` subcommand: 0 when the record is written, 1 with one warning line when not."""
    try:
        write_scripted_tokens_record(
            task.tokens_json, task.version, args.elapsed_seconds, args.exit_code, killed=args.killed
        )
    except (OSError, TypeError, ValueError) as exc:
        print(f"scripted_run: WARNING: cannot write {task.tokens_json}: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand; see the module docstring for what each prints and exits with."""
    args = _parser().parse_args(argv)
    try:
        root = args.kanban_root or _env_kanban_root(args)
        after_run = args.command in ("tokens", "record")
        task = load_task(root, args.project, args.task_id, args.operation, after_run=after_run)
        if args.command == "commands":
            for command in build_commands(task):
                print(command.line)
            return 0
        if args.command == "run":
            return run_commands(task)
        if args.command == "tokens":
            return _write_tokens(task, args)
        result = record_outcome(task, args.exit_code)
    except ScriptedRunError as exc:
        # BLOCK-WORTHY: a refused input means the command could not be built
        # for this task (an unknown operation, no task folder, no release
        # version), and a refused status write leaves status.md as the run
        # left it; nothing is run or written, and exit 2 sends the run to
        # the wake's diagnosis path rather than a guessed outcome.
        emit_error_contract(exc.error, exc.message, exc.remedy, project=args.project)
        # CENSUS-ANCHOR: scripted-run-01
        return EXIT_REFUSED
    print(f"outcome={result.outcome}")
    print(f"state={result.state or 'none'}")
    print(f"inbox_entry={result.inbox_entry or 'none'}")
    print(f"reason={' '.join(result.reason.split())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
