#!/usr/bin/env python3
"""
process_starts.py — count what a command starts: process starts, programs
by name and Python starts by module, read from an ``strace -f`` process
trace.

This module is the one parser of ``strace -f -e trace=process`` output in
the tree (the dashboard redraw harness reads its traces through it), and
the engine behind ``scripts/measure-starts.sh``, which runs one wake batch
or one dashboard pane's census standalone command under strace and prints
the counts.

What is counted
---------------
process starts   successful clone, clone3, fork and vfork calls that made a
                 process; a thread (CLONE_THREAD) is not a process.
programs         successful execve calls, by the basename of the path
                 executed. A failed execve (the ENOENT a PATH search leaves
                 behind) is not a program.
Python starts    programs named ``python3`` or ``python3.N``, grouped by
                 what they ran: the ``-m`` module, the script path, ``-c``,
                 ``--version``, ``--help`` or ``(interactive)``.

strace -f prints a call another process interrupts as an
``<unfinished ...>`` line and a later ``<... NAME resumed>`` line carrying
the result; such a call is counted once, where its result is.

Public API
----------
    parse_trace(trace) -> Trace
    executed_programs(trace) -> list[str]
    count_process_starts(trace) -> int
    python_entry(argv) -> str
    summarise(trace) -> StartReport

Command line (what measure-starts.sh runs)
------------------------------------------
    python3 -m pgai_agent_kanban.reports.process_starts --strace PATH
        --scripts-dir DIR --kanban-root DIR
        (--batch ROLE PROJECT | --pane WINDOW.PANE [--variant NAME] [--project NAME])
        [--timeout SECONDS] [--json] [--show-output]

Exit codes: 0 measured (the measured command's own status is reported, not
returned), 1 usage error, 2 target refused (nothing was run).
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import pathlib
import re
import shlex
import signal
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

# Run by file path (``python3 .../process_starts.py``) or loaded from a file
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

from pgai_agent_kanban.dashboard.window_census import Pane, Window, load_census  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract  # noqa: E402
from pgai_agent_kanban.lib.temp_root import resolve_temp_root  # noqa: E402

# ---------------------------------------------------------------------------
# Trace parsing
# ---------------------------------------------------------------------------

# Every traced line starts with the pid: "123 " when strace writes to a file
# (-o), "[pid 123] " when it writes to the terminal.
_PID = r"^\s*(?:\[pid\s+)?(?P<pid>\d+)\]?\s+"
_EXECVE = re.compile(_PID + r'execve\("(?P<path>(?:[^"\\]|\\.)*)"(?P<rest>.*)$')
_CREATE = re.compile(_PID + r"(?P<call>clone3?|fork|vfork)\((?P<rest>.*)$")
_RESUMED = re.compile(_PID + r"<\.\.\.\s+(?P<call>\w+)\s+resumed>(?P<rest>.*)$")
# The call's result: the last "= N" on the line ("= -1 ENOENT (...)" for a
# failure, "= ?" for a call that never returned).
_RESULT = re.compile(r"=\s+(?P<result>-?\d+|\?)[^=]*$")
_UNFINISHED = re.compile(r"<unfinished\s*\.\.\.>\s*$")
# The argv array of an execve: the first [...] after the path, quoted
# strings (strace's C escapes inside) and an optional trailing "...".
_ARGV_ARRAY = re.compile(r'\[(?P<items>(?:"(?:[^"\\]|\\.)*"(?:\.\.\.)?|[^"\]])*)\]')
_ARGV_ITEM = re.compile(r'"((?:[^"\\]|\\.)*)"')
_CREATE_CALLS = frozenset({"clone", "clone3", "fork", "vfork"})
_PYTHON_PROGRAM = re.compile(r"python3(?:\.\d+)?")


@dataclass(frozen=True)
class Exec:
    """One successful execve: the pid, the path executed and its argv."""

    pid: str
    path: str
    argv: tuple[str, ...]

    @property
    def program(self) -> str:
        """The program's name: the basename of the path executed."""
        return os.path.basename(self.path) or self.path


@dataclass(frozen=True)
class Trace:
    """What one strace -f process trace records."""

    process_starts: int
    execs: tuple[Exec, ...]


def _unescape(text: str) -> str:
    """Undo strace's C-style string escapes (\\", \\n, \\x41, \\101)."""
    try:
        return codecs.escape_decode(text.encode("utf-8"))[0].decode("utf-8", errors="replace")
    except ValueError:
        return text


def _argv(rest: str) -> tuple[str, ...]:
    match = _ARGV_ARRAY.search(rest)
    if match is None:
        return ()
    return tuple(_unescape(item) for item in _ARGV_ITEM.findall(match.group("items")))


def _result(rest: str) -> int | None:
    match = _RESULT.search(rest)
    if match is None or match.group("result") == "?":
        return None
    return int(match.group("result"))


def parse_trace(trace: str) -> Trace:
    """Read an ``strace -f -e trace=process`` trace.

    Counts every successful process-creating call that made a process (not
    a thread) and collects every successful execve in trace order. A call
    strace split across an ``<unfinished ...>`` and a ``resumed`` line is
    taken once, where its result is. Lines of any other call are ignored.
    """
    starts = 0
    execs: list[Exec] = []
    # pid -> the unfinished call it is in: ("execve", Exec) or ("create", is_thread)
    pending: dict[str, tuple[str, Exec | bool]] = {}
    for line in trace.splitlines():
        match = _EXECVE.match(line)
        if match:
            pid, rest = match.group("pid"), match.group("rest")
            record = Exec(pid=pid, path=_unescape(match.group("path")), argv=_argv(rest))
            if _UNFINISHED.search(rest):
                pending[pid] = ("execve", record)
            elif _result(rest) == 0:
                execs.append(record)
            continue
        match = _CREATE.match(line)
        if match:
            pid, rest = match.group("pid"), match.group("rest")
            is_thread = "CLONE_THREAD" in rest
            if _UNFINISHED.search(rest):
                pending[pid] = ("create", is_thread)
            elif not is_thread and (_result(rest) or 0) > 0:
                starts += 1
            continue
        match = _RESUMED.match(line)
        if not match or match.group("pid") not in pending:
            continue
        call = match.group("call")
        kind, payload = pending[match.group("pid")]
        if kind == "execve" and call == "execve":
            del pending[match.group("pid")]
            if _result(match.group("rest")) == 0 and isinstance(payload, Exec):
                execs.append(payload)
        elif kind == "create" and call in _CREATE_CALLS:
            del pending[match.group("pid")]
            if not payload and (_result(match.group("rest")) or 0) > 0:
                starts += 1
    return Trace(process_starts=starts, execs=tuple(execs))


def executed_programs(trace: str) -> list[str]:
    """The path of every successful execve in *trace*, in trace order."""
    return [record.path for record in parse_trace(trace).execs]


def count_process_starts(trace: str) -> int:
    """The processes *trace* records being created (threads excluded)."""
    return parse_trace(trace).process_starts


def is_python(path: str) -> bool:
    """Whether *path* names a Python 3 interpreter (python3, python3.12)."""
    return _PYTHON_PROGRAM.fullmatch(os.path.basename(path)) is not None


def python_entry(argv: Sequence[str]) -> str:
    """What a Python start ran, read from its argv (argv[0] is the interpreter).

    The ``-m`` module, the script path, ``-c`` for inline code,
    ``--version``, ``--help``, ``-`` for a script on stdin, or
    ``(interactive)`` when nothing is named. Interpreter options before it
    (``-I``, ``-S``, ``-X dev``, ``-W error``, ...) are skipped.
    """
    args = list(argv[1:])
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ("--version", "-V", "-VV"):
            return "--version"
        if arg in ("--help", "--help-all", "-h", "-?"):
            return "--help"
        if arg == "--":
            return args[index + 1] if index + 1 < len(args) else "(interactive)"
        if arg == "-" or not arg.startswith("-"):
            return arg
        if arg.startswith("--"):
            index += 1
            continue
        letters = arg[1:]
        for position, letter in enumerate(letters):
            tail = letters[position + 1 :]
            if letter == "m":
                module = tail or (args[index + 1] if index + 1 < len(args) else "")
                return module or "-m"
            if letter == "c":
                return "-c"
            if letter in "XW":
                if not tail:
                    index += 1  # the option's value is the next word
                break
        index += 1
    return "(interactive)"


@dataclass(frozen=True)
class StartReport:
    """The counts one trace gives."""

    process_starts: int
    programs: Mapping[str, int] = field(default_factory=dict)
    python_starts: Mapping[str, int] = field(default_factory=dict)

    @property
    def programs_total(self) -> int:
        """Every program started."""
        return sum(self.programs.values())

    @property
    def python_starts_total(self) -> int:
        """Every Python start."""
        return sum(self.python_starts.values())


def _ranked(counts: Counter) -> dict[str, int]:
    """Most started first, then by name, so two reports read the same way."""
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def summarise(trace: str) -> StartReport:
    """Count *trace*'s process starts, programs by name and Python starts by entry."""
    parsed = parse_trace(trace)
    programs = Counter(record.program for record in parsed.execs)
    pythons = Counter(python_entry(record.argv) for record in parsed.execs if is_python(record.path))
    return StartReport(process_starts=parsed.process_starts, programs=_ranked(programs), python_starts=_ranked(pythons))


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------


class TargetRefused(Exception):
    """A --batch or --pane target that cannot be run; carries the error contract."""

    def __init__(self, error: str, message: str, remedy: str) -> None:
        super().__init__(error, message, remedy)

    @property
    def error(self) -> str:
        """The stable machine key."""
        return self.args[0]

    @property
    def message(self) -> str:
        """The plain-language message naming the target."""
        return self.args[1]

    @property
    def remedy(self) -> str:
        """The runnable command that measures a target the census does name."""
        return self.args[2]


@dataclass(frozen=True)
class Target:
    """A resolved command to measure: what it is, its argv and the variables it sets."""

    label: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()


#: The entry script of this tree, named in every remedy so it runs as printed.
_ENTRY_SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "measure-starts.sh"


def _rerun(args: Sequence[str]) -> str:
    """A runnable measure-starts.sh command line for a remedy."""
    return shlex.join([str(_ENTRY_SCRIPT), *args])


def _first_project(kanban_root: pathlib.Path) -> str:
    """A project of *kanban_root* to name in a remedy (an example name when it has none)."""
    projects = kanban_root / "projects"
    names = sorted(p.name for p in projects.iterdir() if p.is_dir()) if projects.is_dir() else []
    return names[0] if names else "pgai-agent-kanban"


def batch_target(scripts_dir: pathlib.Path, kanban_root: pathlib.Path, role: str, project: str) -> Target:
    """One wake batch: scripts/wake/claude.sh for *role*, scoped to *project*."""
    wake = scripts_dir / "wake" / "claude.sh"
    if not wake.is_file():
        raise TargetRefused(
            "measure_starts.wake_script_missing",
            f"measure-starts.sh: --batch runs {wake}, which does not exist, so nothing was run.",
            _rerun(["--scripts-dir", str(_ENTRY_SCRIPT.parent), "--kanban-root", str(kanban_root), "--batch", role, project]),
        )
    if not (kanban_root / "projects" / project).is_dir():
        example = _first_project(kanban_root)
        raise TargetRefused(
            "measure_starts.unknown_project",
            f"measure-starts.sh: --batch {role} {project}: {kanban_root}/projects/{project} does not exist, "
            "so there is no batch to run.",
            _rerun(["--kanban-root", str(kanban_root), "--batch", role, example]),
        )
    return Target(
        label=f"batch {role} {project}",
        argv=(str(wake), f"--agent={role}"),
        env=(("PGAI_WAKE_BATCH_PROJECT", project),),
    )


_PANE_TARGET = re.compile(r"^\s*(?P<window>[^.\s]+)\.(?P<pane>\d+)\s*$")
_NOT_RUNNABLE = re.compile(r"^\s*N/A\b")


def _window_matches(window: Window, name: str) -> bool:
    return name == str(window.tmux_index) or name.lower() == window.name.lower()


def resolve_pane(
    windows: Sequence[Window], target: str, variant: str | None = None, *, kanban_root: str = "."
) -> tuple[Window, Pane]:
    """Find the census pane *target* (``WINDOW.PANE``) names.

    WINDOW is the tmux window index or the window name, PANE the pane's
    index within it. A window the census lists under two variants (the
    operator window's merged and split layouts, the drill window's) resolves
    to the first variant in census order unless *variant* names another.
    Raises TargetRefused for a target the census does not name; its remedy
    names *kanban_root*.
    """
    root = ["--kanban-root", kanban_root]
    match = _PANE_TARGET.match(target)
    if match is None:
        raise TargetRefused(
            "measure_starts.malformed_pane_target",
            f"measure-starts.sh: --pane {target!r} is not WINDOW.PANE (a window index or name, a dot, "
            "a pane index), so nothing was run.",
            _rerun(["--pane", "0.0", *root]),
        )
    name, pane_seq = match.group("window"), int(match.group("pane"))
    candidates = [w for w in windows if _window_matches(w, name)]
    if not candidates:
        known = ", ".join(dict.fromkeys(f"{w.tmux_index} ({w.name})" for w in windows))
        raise TargetRefused(
            "measure_starts.unknown_pane_target",
            f"measure-starts.sh: --pane {target}: the dashboard window census names no window {name!r}; "
            f"its windows are {known}. Nothing was run.",
            _rerun(["--pane", "0.0", *root]),
        )
    if variant is not None:
        chosen = [w for w in candidates if w.variant == variant]
        if not chosen:
            variants = ", ".join(w.variant for w in candidates)
            raise TargetRefused(
                "measure_starts.unknown_pane_variant",
                f"measure-starts.sh: --pane {target} --variant {variant}: window {name} has the variants "
                f"{variants} in the census. Nothing was run.",
                _rerun(["--pane", target, "--variant", candidates[0].variant, *root]),
            )
        candidates = chosen
    window = candidates[0]
    for pane in window.panes:
        if pane.pane_seq == pane_seq:
            return window, pane
    raise TargetRefused(
        "measure_starts.unknown_pane_target",
        f"measure-starts.sh: --pane {target}: window {window.tmux_index} ({window.name}"
        f"{'' if window.variant == '-' else ', variant ' + window.variant}) has panes 0 to "
        f"{len(window.panes) - 1} in the census. Nothing was run.",
        _rerun(["--pane", f"{window.tmux_index}.0", *root]),
    )


def pane_target(
    scripts_dir: pathlib.Path,
    kanban_root: pathlib.Path,
    target: str,
    *,
    variant: str | None = None,
    project: str | None = None,
    environ: Mapping[str, str] | None = None,
    windows: Sequence[Window] | None = None,
) -> Target:
    """One run of the census standalone command of the pane *target* names.

    ``$PGAI_AGENT_KANBAN_ROOT_PATH`` in the command becomes *kanban_root*,
    ``<name>`` becomes *project*, and any other ``$VAR`` is read from
    *environ*, each as one word. Leading ``NAME=value`` words become the command's variables;
    the script runs from *scripts_dir*/dashboard/.
    """
    environ = os.environ if environ is None else environ
    windows = load_census() if windows is None else windows
    window, pane = resolve_pane(windows, target, variant, kanban_root=str(kanban_root))
    variant_note = "" if window.variant == "-" else f" {window.variant}"
    label = f"pane {window.tmux_index}.{pane.pane_seq} ({window.name}{variant_note})"
    command = pane.standalone_cmd
    if _NOT_RUNNABLE.match(command):
        raise TargetRefused(
            "measure_starts.pane_has_no_command",
            f"measure-starts.sh: --pane {target} is {label}, whose census standalone command is "
            f"{command!r}: it is not a renderer, so there is nothing to run.",
            _rerun(["--pane", f"{window.tmux_index}.0", "--kanban-root", str(kanban_root)]),
        )
    if "<name>" in command:
        if not project:
            raise TargetRefused(
                "measure_starts.pane_needs_project",
                f"measure-starts.sh: --pane {target} is {label}, whose command renders one project "
                f"({command!r}); name it with --project. Nothing was run.",
                _rerun(["--pane", target, "--project", _first_project(kanban_root), "--kanban-root", str(kanban_root)]),
            )
        command = command.replace("<name>", shlex.quote(project))
    command = command.replace("$PGAI_AGENT_KANBAN_ROOT_PATH", shlex.quote(str(kanban_root)))
    for variable in sorted(set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", command))):
        value = environ.get(variable, "")
        if not value:
            raise TargetRefused(
                "measure_starts.pane_variable_unset",
                f"measure-starts.sh: --pane {target} is {label}, whose command {pane.standalone_cmd!r} reads "
                f"${variable}, which is not set in this shell. Nothing was run.",
                f'export {variable}="$PWD" && ' + _rerun(["--pane", target, "--kanban-root", str(kanban_root)]),
            )
        command = re.sub(r"\$\{?" + variable + r"\}?(?![A-Za-z0-9_])", lambda _m, v=shlex.quote(value): v, command)
    tokens = shlex.split(command)
    env: list[tuple[str, str]] = []
    while tokens and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0]):
        name, _, value = tokens.pop(0).partition("=")
        env.append((name, value))
    script = scripts_dir / "dashboard" / tokens[0] if tokens else scripts_dir / "dashboard"
    if not tokens or not script.is_file():
        raise TargetRefused(
            "measure_starts.pane_script_missing",
            f"measure-starts.sh: --pane {target} is {label}, whose command runs {script}, which does not exist. "
            "Nothing was run.",
            _rerun(["--scripts-dir", str(_ENTRY_SCRIPT.parent), "--pane", target, "--kanban-root", str(kanban_root)]),
        )
    return Target(label=label, argv=(str(script), *tokens[1:]), env=tuple(env))


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

#: The one variable kept from the PGAI_ family: the caller's temp root.
_KEPT_PGAI_NAMES = frozenset({"PGAI_AGENT_KANBAN_TEMP_DIR"})
#: Root variables cleared with the PGAI_ family; the kanban root is set anew.
_CLEARED_NAMES = frozenset({"KANBAN_ROOT", "TEAM_ROOT"})
_ROOT_VARIABLE = "PGAI_AGENT_KANBAN_ROOT_PATH"

#: strace's string limit: long enough for a whole argv word, so a Python
#: start's module is never cut.
_STRACE_STRING_LIMIT = "4096"


def measured_env(environ: Mapping[str, str], kanban_root: pathlib.Path, target: Target) -> dict[str, str]:
    """The measured command's environment.

    The caller's environment without any PGAI_ or _PGAI_ variable (an
    agent's or operator's project, tasks and dev-tree paths, tunables) but
    the temp root, and without KANBAN_ROOT and TEAM_ROOT; then the kanban
    root as PGAI_AGENT_KANBAN_ROOT_PATH and KANBAN_ROOT, and the target's own
    variables. The command sees *kanban_root* only, the way cron starts it.
    """
    env = {
        name: value
        for name, value in environ.items()
        if name in _KEPT_PGAI_NAMES or not (name.startswith(("PGAI_", "_PGAI_")) or name in _CLEARED_NAMES)
    }
    env[_ROOT_VARIABLE] = str(kanban_root)
    env["KANBAN_ROOT"] = str(kanban_root)
    env.update(dict(target.env))
    return env


@dataclass(frozen=True)
class Measurement:
    """One measured run: the target, its exit status and the counts."""

    target: Target
    exit_status: int | None
    timed_out: bool
    report: StartReport

    def as_json(self) -> dict:
        """The --json object; its keys are the ones measure-starts.sh --help names."""
        return {
            "target": self.target.label,
            "command": list(self.target.argv),
            "exit_status": self.exit_status,
            "timed_out": self.timed_out,
            "process_starts": self.report.process_starts,
            "programs_total": self.report.programs_total,
            "programs": dict(self.report.programs),
            "python_starts_total": self.report.python_starts_total,
            "python_starts": dict(self.report.python_starts),
        }

    def as_text(self) -> str:
        """The plain report: totals, then each program and Python entry with its count."""
        status = "timed out" if self.timed_out else str(self.exit_status)
        lines = [
            f"target:         {self.target.label}",
            f"command:        {shlex.join(self.target.argv)}",
            f"exit status:    {status}",
            f"process starts: {self.report.process_starts}",
            f"programs:       {self.report.programs_total}",
        ]
        width = max((len(name) for name in self.report.programs), default=0)
        lines += [f"  {name:<{width}}  {count}" for name, count in self.report.programs.items()]
        lines.append(f"python starts:  {self.report.python_starts_total}")
        width = max((len(name) for name in self.report.python_starts), default=0)
        lines += [f"  {name:<{width}}  {count}" for name, count in self.report.python_starts.items()]
        return "\n".join(lines)


def _stop_group(proc: subprocess.Popen) -> None:
    """End the traced command's whole process group: TERM, then KILL after 5 s."""
    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, None)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def measure(
    target: Target,
    *,
    strace: str,
    kanban_root: pathlib.Path,
    environ: Mapping[str, str] | None = None,
    timeout: float = 300,
    show_output: bool = False,
) -> Measurement:
    """Run *target* once under ``strace -f`` from *kanban_root* and count what it started.

    The command's output is discarded unless *show_output*, which sends it
    to stderr; stdin is empty. A run past *timeout* seconds is ended and
    reported as timed out, counted up to that point.
    """
    environ = os.environ if environ is None else environ
    scratch_parent = pathlib.Path(resolve_temp_root(kanban_root)) / "measure-starts"
    scratch_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch_parent) as scratch:
        trace_file = pathlib.Path(scratch) / "trace.txt"
        argv = [strace, "-f", "-qq", "-s", _STRACE_STRING_LIMIT, "-e", "trace=process", "-o", str(trace_file)]
        output = sys.stderr if show_output else subprocess.DEVNULL
        proc = subprocess.Popen(
            [*argv, "--", *target.argv],
            env=measured_env(environ, kanban_root, target),
            cwd=kanban_root,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _stop_group(proc)
        trace = trace_file.read_text(encoding="utf-8", errors="replace") if trace_file.exists() else ""
    return Measurement(
        target=target,
        exit_status=None if timed_out else proc.returncode,
        timed_out=timed_out,
        report=summarise(trace),
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="process_starts",
        description="Run one wake batch or one dashboard pane under strace -f and count what it starts "
        "(measure-starts.sh is the operator entry point).",
    )
    parser.add_argument("--strace", required=True, help="the strace binary to run")
    parser.add_argument("--scripts-dir", required=True, type=pathlib.Path, help="the scripts directory measured")
    parser.add_argument("--kanban-root", required=True, type=pathlib.Path, help="the kanban root the command runs against")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--batch", nargs=2, metavar=("ROLE", "PROJECT"), help="one wake batch")
    group.add_argument("--pane", metavar="WINDOW.PANE", help="one pane's census standalone command")
    parser.add_argument("--variant", help="the census variant of a window listed under two")
    parser.add_argument("--project", help="the project a drill pane renders")
    parser.add_argument("--timeout", type=float, default=300, help="seconds before the run is ended (default 300)")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--show-output", action="store_true", help="pass the command's output to stderr")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Resolve the target, measure it once and print the report; see the module docstring."""
    args = _parser().parse_args(argv)
    kanban_root = pathlib.Path(os.path.abspath(args.kanban_root))
    scripts_dir = pathlib.Path(os.path.abspath(args.scripts_dir))
    try:
        if not kanban_root.is_dir():
            raise TargetRefused(
                "measure_starts.kanban_root_missing",
                f"measure-starts.sh: --kanban-root {kanban_root} is not a directory, so nothing was run.",
                f"mkdir -p {shlex.quote(str(kanban_root / 'projects' / 'demo'))} && "
                + _rerun(["--kanban-root", str(kanban_root), "--batch", "coder", "demo"]),
            )
        if args.batch:
            target = batch_target(scripts_dir, kanban_root, args.batch[0], args.batch[1])
        else:
            target = pane_target(scripts_dir, kanban_root, args.pane, variant=args.variant, project=args.project)
    except TargetRefused as refusal:
        # BLOCK-WORTHY: an invariant by design -- a target that names no
        # runnable command (an unknown pane, an N/A pane, a missing project
        # or script) gives no measurement, so nothing is started.
        emit_error_contract(refusal.error, refusal.message, refusal.remedy)
        # CENSUS-ANCHOR: process-starts-target-refused-01
        sys.exit(2)
    result = measure(
        target, strace=args.strace, kanban_root=kanban_root, timeout=args.timeout, show_output=args.show_output
    )
    print(json.dumps(result.as_json(), sort_keys=False) if args.json else result.as_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
