"""
test_dashboard_pane_set_coverage.py
===================================
Each census refresh pane's declared input sets
(team/scripts/dashboard/lib/pane_inputs.sh) cover every file its renderer
reads, and no refresh pane's renderer changes kanban state. Every pane runs
standalone, once per distinct command, on the redraw fixture
(tests/fixtures/dashboard_redraw_harness.py) under
``strace -f -y`` (opens, the stat family, access and readlink, program
starts and connects), with the harness's
recording shims and a flock shim added here first on PATH.

  1. Set coverage. For every census pane whose redraw class is ``change``
     or ``change+slow``, and for the bottom status line
     (``status-bottom.sh --tmux-format``, which status-bottom-loop.sh
     renders in change mode), each file its run opens or probes (stat,
     access, readlink), found or absent, under the kanban root or a dev
     tree is covered by the pane's expanded sets (``pane_inputs_patterns``)
     when
       - it matches a declared (base, glob) pair, read as a bash glob with
         globstar and without dotglob: a path absent now becomes a member
         the moment it appears, and an appearance reads as changed;
       - or it is absent and the nearest folder above it that exists
         matches a pair: creating it changes that folder's time;
       - or it is a loose git object ``<common dir>/objects/<xx>/<name>``
         whose fan-out folder matches a pair: an object is named by its
         content and never rewritten, so a new one changes that folder.
     The install's code under the kanban root (the pgai_agent_kanban
     package and the pm-agent and scripts folders, which the fixture lays
     down as install.sh does) is not an input: an upgrade replaces it and
     the dashboard is restarted after one. Nor is the dashboard state
     folder (``<kanban root>/logs/dashboard``, lib/state_dir.sh), where the
     renderers keep their snapshots. A ``periodic`` pane renders on every
     tick and needs no declaration to be current.
  2. Read-only renderers. For every census refresh pane, periodic
     included, and the status line, the same run
       - writes nothing under the kanban root outside the dashboard state
         folder: no open for writing there, and every path below it keeps
         its type, size and modification time (the fixture's Python code
         is byte-compiled first, as a running install's already is, so an
         import writes no cache); the state folder's own creation may
         touch logs/;
       - takes no wake lock: no process opens anything in the kanban
         root's or a project's locks folder, and no flock start names a
         path under the kanban root outside the state folder (a board
         snapshot's build lock sits beside the snapshot);
       - contacts no git remote: no recorded git start runs ls-remote,
         fetch, pull, push or clone (lint_dashboard_network_git_gate.py's
         verbs), no git transport helper or ssh is executed, and no inet
         socket connects.

Skips, narrated through binary_guard, when strace, flock, git or tput is
absent. Every run is against the fixture root with a private
TMUX_TMPDIR and the harness's tmux shim, never the default socket
(docs/test-authoring-guidelines.md, "Live-install safety").
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass

import pytest

from pgai_agent_kanban.dashboard.window_census import load_pane_cadence
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.dashboard_redraw_harness import (
    PaneCommand,
    RedrawFixture,
    RefreshPane,
    StraceRun,
    build_redraw_fixture,
    census_refresh_panes,
    pane_command,
    run_command,
    run_under_strace,
)

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "pane_inputs.sh"

#: Redraw classes that skip a render when nothing in the sets changed.
_CHANGE_CLASSES = frozenset({"change", "change+slow"})

#: The install's code folders under the kanban root (see the module docstring).
_CODE_FOLDERS = ("pgai_agent_kanban", "pm-agent", "scripts")
#: The dashboard state folder under the kanban root (lib/state_dir.sh).
_STATE_FOLDER = os.path.join("logs", "dashboard")

#: lint_dashboard_network_git_gate.py's network-capable git verbs.
_NETWORK_VERBS = frozenset({"ls-remote", "fetch", "pull", "push", "clone"})

#: git's global options that take a separate value word.
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"})

#: Opens, existence and type probes (the stat family, access, readlink),
#: program starts and socket connects.
_TRACE = "openat,%%stat,access,faccessat,faccessat2,readlink,readlinkat,execve,connect"
#: The traced calls that name a path relative to a decoded folder descriptor.
_AT_CALLS = frozenset({"openat", "newfstatat", "statx", "faccessat", "faccessat2", "readlinkat"})
#: The traced calls whose first argument is the path itself.
_PATH_CALLS = frozenset({"stat", "lstat", "access", "readlink"})
_WRITE_FLAGS = ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND")

# One strace -y line: pid, call, arguments, result (and the result's path).
_CALL_LINE = re.compile(r"^(\d+)\s+(\w+)\((.*)\)\s+=\s+(-?\d+)(?:<(.*)>)?(?:\s+(\w+))?")
_AT_ARGS = re.compile(r'^(?:AT_FDCWD|-?\d+)<(.*?)>,\s+"((?:[^"\\]|\\.)*)"(?:,\s+([A-Z_|]+))?')
_PATH_ARGS = re.compile(r'^"((?:[^"\\]|\\.)*)"')
_UNFINISHED = re.compile(r"^(\d+)\s+(.*)\s+<unfinished \.\.\.>$")
_RESUMED = re.compile(r"^(\d+)\s+<\.\.\.\s+\w+\s+resumed>\s*(.*)$")
_LOOSE_OBJECT = re.compile(r"(?P<folder>.*/objects/[0-9a-f]{2})/[0-9a-f]{38,62}")

# The flock shim: records its argv and the file each numeric argument names
# as one of its open descriptors, then runs the real flock.
_FLOCK_SHIM = """#!/bin/bash
# Set-coverage shim: record this flock start, then run the real one.
{{
    printf '%s' "$*"
    for arg in "$@"; do
        if [[ "$arg" =~ ^[0-9]+$ && -e "/proc/$$/fd/$arg" ]]; then
            printf ' fd%s=%s' "$arg" "$(readlink "/proc/$$/fd/$arg")"
        fi
    done
    printf '\\n'
}} >> {log}
exec {real} "$@"
"""


# ---------------------------------------------------------------------------
# The fixture and one traced run per distinct pane command
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _PaneGroup:
    """The census refresh panes that run one identical command (or the status line)."""

    panes: tuple[RefreshPane, ...]
    redraw: str
    label: str = ""

    @property
    def keys(self) -> str:
        return self.label or ", ".join(pane.key for pane in self.panes)


def _pane_groups() -> list[_PaneGroup]:
    """Every census refresh pane, grouped by its standalone command, in census order."""
    cadences = load_pane_cadence()
    groups: dict[str, list[RefreshPane]] = {}
    redraws: dict[str, str] = {}
    for pane in census_refresh_panes():
        record = cadences[(pane.tmux_index, pane.variant, pane.pane_seq)]
        groups.setdefault(pane.standalone_cmd, []).append(pane)
        redraws.setdefault(pane.standalone_cmd, record.redraw)
    return [_PaneGroup(panes=tuple(panes), redraw=redraws[command]) for command, panes in groups.items()]


#: The bottom status line: no census pane, but status-bottom-loop.sh renders
#: it under change+slow from the sets declared for status-bottom.sh.
_STATUS_LINE = _PaneGroup(
    panes=(
        RefreshPane(
            tmux_index=0,
            window="status-line",
            variant="-",
            pane_seq=0,
            cadence="refresh",
            standalone_cmd="status-bottom.sh --tmux-format $PGAI_AGENT_KANBAN_ROOT_PATH",
        ),
    ),
    redraw="change+slow",
    label="status-line",
)

_CENSUS_GROUPS = _pane_groups()
_GROUPS = [*_CENSUS_GROUPS, _STATUS_LINE]
_CHANGE_GROUPS = [group for group in _GROUPS if group.redraw in _CHANGE_CLASSES]


def _group_id(group: _PaneGroup) -> str:
    return group.label or group.panes[0].key


@dataclass(frozen=True)
class _Opened:
    path: str
    flags: str
    found: bool
    program: str


@dataclass(frozen=True)
class _TracedRun:
    run: StraceRun
    opened: tuple[_Opened, ...]
    connects: tuple[str, ...]
    tree_changes: tuple[str, ...]
    flock_starts: tuple[str, ...]


@dataclass
class _Harness:
    fixture: RedrawFixture
    flock_log: pathlib.Path
    traced: dict[str, _TracedRun]


def _real(path: str | os.PathLike) -> str:
    """*path* with every folder above it resolved (the last name kept as is)."""
    text = os.path.normpath(os.fspath(path))
    return os.path.join(os.path.realpath(os.path.dirname(text)), os.path.basename(text))


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


@pytest.fixture(scope="module")
def harness(tmp_path_factory: pytest.TempPathFactory) -> _Harness:
    require_binary("strace", label="dashboard-pane-set-coverage")
    real_flock = require_binary("flock", label="dashboard-pane-set-coverage").path
    fixture = build_redraw_fixture(tmp_path_factory.mktemp("pane-set-coverage"))
    flock_log = fixture.starts_dir / "flock.starts"
    shim = fixture.bin_dir / "flock"
    shim.write_text(_FLOCK_SHIM.format(log=shlex.quote(str(flock_log)), real=shlex.quote(real_flock)), encoding="utf-8")
    shim.chmod(0o755)
    (fixture.base / "loops").mkdir()
    # A running install's Python code is already byte-compiled; compile the
    # fixture's copy so an import does not write a cache under the root.
    code = [str(fixture.kanban_root / name) for name in _CODE_FOLDERS if (fixture.kanban_root / name).is_dir()]
    compiled = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", *code], capture_output=True, text=True, timeout=300, check=False
    )
    assert compiled.returncode == 0, f"compileall over the fixture's code failed:\n{compiled.stdout}{compiled.stderr}"
    return _Harness(fixture=fixture, flock_log=flock_log, traced={})


def _tree_state(root: pathlib.Path) -> dict[str, tuple[int, int, int]]:
    """Every path under *root* (itself included): (type and mode, size, modification time)."""
    state: dict[str, tuple[int, int, int]] = {}
    for folder, names, files in os.walk(root):
        for path in [folder, *(os.path.join(folder, name) for name in files)]:
            info = os.lstat(path)
            state[path] = (info.st_mode, info.st_size, info.st_mtime_ns)
        for name in names:
            path = os.path.join(folder, name)
            if os.path.islink(path):
                info = os.lstat(path)
                state[path] = (info.st_mode, info.st_size, info.st_mtime_ns)
    return state


def _tree_changes(before: dict[str, tuple[int, int, int]], after: dict[str, tuple[int, int, int]]) -> list[str]:
    changes = [f"created {path}" for path in sorted(after.keys() - before.keys())]
    changes += [f"removed {path}" for path in sorted(before.keys() - after.keys())]
    changes += [
        f"changed {path} (mode, size, mtime_ns {before[path]} -> {after[path]})"
        for path in sorted(before.keys() & after.keys())
        if before[path] != after[path]
    ]
    return changes


def _joined_lines(trace: str) -> Iterable[str]:
    """The trace's lines with each call another process split in two joined again."""
    pending: dict[str, str] = {}
    for line in trace.splitlines():
        unfinished = _UNFINISHED.match(line)
        if unfinished:
            pending[unfinished.group(1)] = unfinished.group(2)
            continue
        resumed = _RESUMED.match(line)
        if resumed and resumed.group(1) in pending:
            yield f"{resumed.group(1)} {pending.pop(resumed.group(1))}{resumed.group(2)}"
            continue
        yield line


def _parse(trace: str) -> tuple[list[_Opened], list[str]]:
    """Every open or probe (resolved path, open flags, whether it succeeded,
    the program of its process) and every inet connect."""
    opened: list[_Opened] = []
    connects: list[str] = []
    program: dict[str, str] = {}
    for line in _joined_lines(trace):
        call = _CALL_LINE.match(line)
        if call is None:
            continue
        pid, name, args, result = call.group(1), call.group(2), call.group(3), int(call.group(4))
        if name == "execve":
            if result == 0:
                program[pid] = args.split('"', 2)[1] if '"' in args else args
            continue
        if name == "connect":
            if "sa_family=AF_INET" in args:
                connects.append(line)
            continue
        if name in _AT_CALLS:
            at_args = _AT_ARGS.match(args)
            if at_args is None:
                continue
            directory, path = at_args.group(1), at_args.group(2)
            flags = (at_args.group(3) or "") if name == "openat" else ""
        elif name in _PATH_CALLS:
            path_args = _PATH_ARGS.match(args)
            # No descriptor names the folder a relative path starts from.
            if path_args is None or not path_args.group(1).startswith("/"):
                continue
            directory, path, flags = "/", path_args.group(1), ""
        else:
            continue
        opened.append(
            _Opened(
                path=_real(os.path.join(directory, path)),
                flags=flags,
                found=result >= 0,
                program=program.get(pid, f"pid {pid}"),
            )
        )
    return opened, connects


def _traced(harness: _Harness, group: _PaneGroup) -> _TracedRun:
    """The group's command run once under strace (cached for the module)."""
    key = group.panes[0].standalone_cmd
    if key in harness.traced:
        return harness.traced[key]
    fixture = harness.fixture
    command = pane_command(fixture, group.panes[0])
    harness.flock_log.unlink(missing_ok=True)
    before = _tree_state(fixture.kanban_root)
    run = run_under_strace(fixture, list(command.argv), trace=_TRACE, decode_paths=True, extra_env=dict(command.env))
    after = _tree_state(fixture.kanban_root)
    assert run.trace, f"panes {group.keys}: strace wrote no trace\n{run.capture.diagnostic()}"
    assert run.capture.returncode == 0, f"panes {group.keys}: the renderer failed\n{run.capture.diagnostic()}"
    opened, connects = _parse(run.trace)
    flock_starts = (
        tuple(harness.flock_log.read_text(encoding="utf-8").splitlines()) if harness.flock_log.exists() else ()
    )
    traced = _TracedRun(
        run=run,
        opened=tuple(opened),
        connects=tuple(connects),
        tree_changes=tuple(_tree_changes(before, after)),
        flock_starts=flock_starts,
    )
    harness.traced[key] = traced
    return traced


# ---------------------------------------------------------------------------
# 1. Set coverage
# ---------------------------------------------------------------------------


def _glob_component(component: str) -> str:
    """One path component of a bash glob as a regex: no dotglob, so a
    leading wildcard never matches a name starting with "."."""
    regex = "(?!\\.)" if component[:1] in ("*", "?", "[") else ""
    for char in component:
        regex += "[^/]*" if char == "*" else "[^/]" if char == "?" else re.escape(char)
    return regex


def _pattern(base: str, glob: str) -> re.Pattern[str]:
    """The paths a (base, glob) pair names, existing or not, as pane_inputs.sh's
    scan reads them (globstar on; a trailing "/" is dropped from a member)."""
    regex = re.escape(_real(base))
    for component in glob.split("/")[1:] if glob else []:
        if component == "**":
            regex += r"(?:/(?!\.)[^/]+)*"
        elif component:
            regex += "/" + _glob_component(component)
    return re.compile(regex)


def _patterns(harness: _Harness, group: _PaneGroup, command: PaneCommand) -> list[re.Pattern[str]]:
    fixture = harness.fixture
    stamp = fixture.base / "loops" / f"stamp-{group.panes[0].key}"
    script = fixture.base / "loops" / f"patterns-{group.panes[0].key}.sh"
    script.write_text(
        "set -euo pipefail\n"
        f"source {shlex.quote(str(_LIB))}\n"
        f"pane_inputs_init {shlex.quote(str(stamp))} {' '.join(shlex.quote(word) for word in command.argv)}\n"
        'for note in "${PANE_INPUTS_NOTES[@]}"; do echo "NOTE $note" >&2; done\n'
        "pane_inputs_patterns\n",
        encoding="utf-8",
    )
    capture = run_command(fixture, ["bash", str(script)], extra_env=dict(command.env))
    assert capture.returncode == 0, f"panes {group.keys}: pane_inputs_init refused the renderer\n{capture.diagnostic()}"
    assert b"NOTE " not in capture.stderr, f"panes {group.keys}: an input could not be resolved\n{capture.diagnostic()}"
    pairs = [line.split("\t", 1) for line in capture.stdout.decode().splitlines()]
    assert pairs, f"panes {group.keys}: the pane's sets expanded to nothing\n{capture.diagnostic()}"
    return [_pattern(base, glob) for base, glob in pairs]


def _covered(path: str, patterns: list[re.Pattern[str]]) -> bool:
    def matched(candidate: str) -> bool:
        return any(pattern.fullmatch(candidate) for pattern in patterns)

    if matched(path):
        return True
    loose = _LOOSE_OBJECT.fullmatch(path)
    if loose and matched(loose.group("folder")):
        return True
    if os.path.lexists(path):
        return False
    folder = os.path.dirname(path)
    while not os.path.lexists(folder):
        folder = os.path.dirname(folder)
    return matched(folder)


@pytest.mark.parametrize("group", _CHANGE_GROUPS, ids=[_group_id(group) for group in _CHANGE_GROUPS])
def test_a_change_pane_opens_nothing_outside_its_declared_sets(harness: _Harness, group: _PaneGroup) -> None:
    fixture = harness.fixture
    command = pane_command(fixture, group.panes[0])
    traced = _traced(harness, group)
    patterns = _patterns(harness, group, command)
    kanban_root = _real(fixture.kanban_root)
    watched_roots = [kanban_root, *(_real(tree) for tree in fixture.dev_trees.values())]
    code = [os.path.join(kanban_root, name) for name in (*_CODE_FOLDERS, _STATE_FOLDER)]
    gaps: dict[str, set[str]] = {}
    in_scope = 0
    for opened in traced.opened:
        if not any(_under(opened.path, root) for root in watched_roots):
            continue
        if any(_under(opened.path, folder) for folder in code):
            continue
        in_scope += 1
        if not _covered(opened.path, patterns):
            state = "opened" if opened.found else "probed (absent)"
            gaps.setdefault(opened.path, set()).add(f"{state} by {opened.program}")
    assert in_scope, f"panes {group.keys}: the trace shows no open or probe under the kanban root or a dev tree"
    assert not gaps, (
        f"panes {group.keys} ({group.redraw}): the renderer reads files its declared sets do not cover; "
        "widen its declaration in team/scripts/dashboard/lib/pane_inputs.sh, or reclassify it periodic in "
        "team/config/dashboard_windows.census and create.sh:\n"
        + "\n".join(f"  {path}: {', '.join(sorted(how))}" for path, how in sorted(gaps.items()))
    )


def test_every_change_pane_is_traced_and_periodic_panes_are_the_only_ones_left() -> None:
    traced_keys = {pane.key for group in _CHANGE_GROUPS if group in _CENSUS_GROUPS for pane in group.panes}
    left = {pane.key: group.redraw for group in _CENSUS_GROUPS for pane in group.panes if pane.key not in traced_keys}
    assert traced_keys, "the census lists no change or change+slow refresh pane"
    assert set(left.values()) <= {"periodic"}, f"refresh panes neither traced nor periodic: {left}"


# ---------------------------------------------------------------------------
# 2. Renderers are read-only
# ---------------------------------------------------------------------------


def _listing(lines: Iterable[str]) -> str:
    return "\n".join(f"  {line}" for line in lines)


def _git_subcommand(argv: str) -> str:
    """The subcommand of one recorded git start ("" when none is named)."""
    words = argv.split()
    index = 0
    while index < len(words):
        word = words[index]
        if word in _GIT_VALUE_OPTIONS:
            index += 2
            continue
        if word.startswith("-"):
            index += 1
            continue
        return word
    return ""


@pytest.mark.parametrize("group", _GROUPS, ids=[_group_id(group) for group in _GROUPS])
def test_a_refresh_pane_writes_no_kanban_state_takes_no_wake_lock_and_contacts_no_remote(
    harness: _Harness, group: _PaneGroup
) -> None:
    fixture = harness.fixture
    traced = _traced(harness, group)
    kanban_root = _real(fixture.kanban_root)
    projects = fixture.kanban_root / "projects"
    state_folder = os.path.join(kanban_root, _STATE_FOLDER)
    lock_folders = [
        os.path.join(kanban_root, "locks"),
        *(_real(projects / name / "locks") for name in fixture.dev_trees),
    ]
    writes = sorted(
        {
            f"{opened.path} ({opened.flags}) by {opened.program}"
            for opened in traced.opened
            if _under(opened.path, kanban_root)
            and not _under(opened.path, state_folder)
            and any(flag in opened.flags for flag in _WRITE_FLAGS)
        }
    )
    logs_folder = os.path.dirname(state_folder)
    changes = [
        change
        for change in traced.tree_changes
        if not _under(_real(change.split(" ", 2)[1]), state_folder) and _real(change.split(" ", 2)[1]) != logs_folder
    ]
    written = [f"open for writing: {line}" for line in writes] + changes
    assert not written, f"panes {group.keys}: the renderer writes under the kanban root\n" + _listing(written)

    locked = sorted(
        {
            f"opened {opened.path} by {opened.program}"
            for opened in traced.opened
            if any(_under(opened.path, folder) for folder in lock_folders)
        }
    )
    locked += [
        f"flock {start}"
        for start in traced.flock_starts
        if (kanban_root in start or str(fixture.kanban_root) in start)
        and not (state_folder in start or str(fixture.state_dir) in start)
    ]
    assert not locked, f"panes {group.keys}: the renderer touches a wake lock\n" + _listing(locked)

    remote = [f"git {argv}" for argv in traced.run.capture.starts["git"] if _git_subcommand(argv) in _NETWORK_VERBS]
    remote += [
        f"executed {path}" for path in traced.run.executed if re.fullmatch(r"git-remote-.*|ssh", os.path.basename(path))
    ]
    remote += list(traced.connects)
    assert not remote, f"panes {group.keys}: the renderer contacts a git remote\n" + _listing(remote)
