"""
dashboard_redraw_harness.py
===========================
The shared harness for dashboard pane-redraw tests: a two-project kanban
root every census refresh pane can render against, PATH shims that count
each ``python3`` and ``git`` start, a driver that runs ``cadence-loop.sh``
for a given number of ticks without tmux, and the one masking rule for
time-driven text that every pane comparison uses.

WHAT THE FIXTURE ROOT HOLDS
---------------------------
``build_redraw_fixture(parent)`` lays out, under ``parent/redraw-fixture``:

    kanban/              -- the kanban root: two_project.py's project-a and
                            project-b, each with a real dev tree; project-a
                            also carries golden_board.py's tasks, bugs, CODER
                            queue and DEFER-LOW-BUGS campaign, project-b
                            stays empty. The pgai_agent_kanban package is
                            copied in, as install.sh does.
    dev/<project>/       -- one git repository per project, one commit and
                            one annotated release tag, both at a fixed date.
    bin/                 -- the shims, first on PATH (see SHIMS).
    starts/<prog>.starts -- one line per start of a counted program.
    crontab              -- the fixed agent roster the crontab shim lists.
    home/, tmux/         -- the scratch HOME and a private TMUX_TMPDIR.

SHIMS
-----
``python3`` and ``git`` append their argv to ``starts/<prog>.starts`` and
exec the real binary. ``tmux`` records its argv and refuses (exit 1) without
contacting any server, so nothing reaches the default socket; TMUX_TMPDIR
is private as well. ``crontab -l`` lists the fixture roster (and
PGAI_CRONTAB_CMD names the same shim). ``sleep`` passes through, except
for the interval sleeps of a loop started by ``run_cadence_loop``: those
count the loop's ticks, return after ``tick_seconds``, and end the loop
(SIGTERM) when the requested ticks have run. With ``tick_hook`` the sleep
of tick N first runs ``<tick_hook> N`` (N from 1; its output goes to
stderr) and waits for it, so a test can change the fixture between two
ticks at a known point.

DETERMINISM
-----------
TERM, the pane size (COLUMNS/LINES), TZ and the locale are pinned in
``fixture_env``, so the ``tput`` sequences in loop frames are the same on
every run. Every capture gets its own temp root and starts from an empty
dashboard state folder (<kanban root>/logs/dashboard), so board panes
always start from a cold snapshot directory. ``mask_time_text`` is the single rule
for clock times, dates, countdowns and elapsed figures; ``mask_output``
applies it after replacing the fixture's own paths. Later tests reuse both
and never write their own.

USAGE
-----
    from tests.fixtures.dashboard_redraw_harness import (
        build_redraw_fixture, census_refresh_panes, capture_standalone,
        run_cadence_loop, mask_output,
    )

    fixture = build_redraw_fixture(tmp_path)
    pane = census_refresh_panes()[0]
    result = capture_standalone(fixture, pane)
    run = run_cadence_loop(fixture, pane_command(fixture, pane), ticks=10)
    assert run.ticks == 10 and fixture.read_starts("python3") == [...]
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from pgai_agent_kanban.dashboard.window_census import load_census, load_pane_cadence
from pgai_agent_kanban.reports.process_starts import count_process_starts, executed_programs
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.dashboard_render_fixture import install_package_anchor, make_valid_dev_tree
from tests.fixtures.golden_board import seed_board_content
from tests.fixtures.real_command import real_command
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.session_guard import end_guarded_session, popen_in_guarded_session
from tests.fixtures.two_project import PROJECT_A, PROJECT_B, build_two_project_root

_TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent
DASHBOARD_DIR = _TEAM_DIR / "scripts" / "dashboard"
CADENCE_LOOP = DASHBOARD_DIR / "cadence-loop.sh"
GOLDEN_DIR = _TEAM_DIR / "tests" / "fixtures" / "golden" / "pane_frames"

#: Pinned terminal: the loop's tput sequences and every width-aware
#: renderer depend on these.
PANE_TERM = "xterm-256color"
PANE_COLUMNS = 100
PANE_LINES = 40
PANE_TZ = "UTC"

#: The two fixture projects; drill panes render DRILL_PROJECT.
PROJECTS = (PROJECT_A, PROJECT_B)
DRILL_PROJECT = PROJECT_A

#: Census cadences with no render loop: these panes get no golden.
NO_RENDER_LOOP_CADENCES = frozenset({"stream", "-"})

#: Interval passed to cadence-loop.sh for the "refresh" cadence (the
#: [dashboard] refresh_seconds default). Ticks are driven by the sleep
#: shim, so the value only names the loop's interval sleep.
REFRESH_SECONDS = "5"

COUNTED_PROGRAMS = ("python3", "git")

_CAPTURE_TIMEOUT_SECONDS = 120

# The roster crontab the crontab shim lists: every pipeline agent every
# minute at its stagger, plus the weekly cleanup -- the shape install.sh
# writes. {root} is the fixture kanban root.
_ROSTER_CRONTAB = (
    "* * * * * {root}/scripts/wake-batch.sh --agent=pm     --sleep=0\n"
    "* * * * * {root}/scripts/wake-batch.sh --agent=coder  --sleep=12\n"
    "* * * * * {root}/scripts/wake-batch.sh --agent=writer --sleep=24\n"
    "* * * * * {root}/scripts/wake-batch.sh --agent=tester --sleep=36\n"
    "* * * * * {root}/scripts/wake-batch.sh --agent=cm     --sleep=48\n"
    "0 4 * * 0 {root}/scripts/cleanup.sh\n"
)


# ---------------------------------------------------------------------------
# The masking rule
# ---------------------------------------------------------------------------

# One part of a duration: a number and a unit, either a letter written
# tight ("12s", "3m", "320d") or a word, spaced or not ("6 min", "2 hours").
_DURATION_PART = (
    r"\d+(?:\.\d+)?(?:(?:ms|s|m|h|d|w)\b|\s?(?:secs?|seconds?|mins?|minutes?|hrs?|hours?|days?|weeks?)\b)"
)
_DURATION = rf"{_DURATION_PART}(?:,?\s*{_DURATION_PART})*"

#: (pattern, replacement) pairs, applied in order. Each names one kind of
#: text that changes with the wall clock alone: an earlier, wider pattern
#: runs first so a narrower one never sees half of a date-time.
TIME_DRIVEN_TEXT: tuple[tuple[re.Pattern[str], str], ...] = (
    # Date-times: 2026-11-17 05:20:42, 2026-11-17T05:20:42+00:00, ...Z
    (
        re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"),
        "<DATETIME>",
    ),
    # Dates: 2026-11-17
    (re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), "<DATE>"),
    # Clock times and h:mm countdowns: 05:20:30, 5:20, 0:12, 4:05pm
    (re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AaPp][Mm])?\b"), "<TIME>"),
    # Minute-of-hour of a next firing: ":21"
    (re.compile(r"(?<![\w:]):\d{2}\b"), ":<MM>"),
    # Elapsed figures and countdowns in words: "320d ago", "in 3m 12s",
    # "in 6 min", "for 2h 5m", "elapsed 12s", "age 4m", "up 3d"
    (re.compile(rf"\b{_DURATION}\s+ago\b"), "<ELAPSED> ago"),
    (re.compile(rf"\b(in|for|elapsed:?|age:?|up)\s+{_DURATION}\b"), r"\1 <DURATION>"),
    # Epoch seconds (2020-2033)
    (re.compile(r"\b1[6-9]\d{8}\b"), "<EPOCH>"),
)


#: Terminal escape sequences (CSI such as colours and cursor moves, OSC,
#: and two-byte escapes). Masking never looks inside one: "\x1b[2m320d ago"
#: is a dim attribute followed by an elapsed figure, not "2m320d".
_TERMINAL_ESCAPE = re.compile(r"(\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_]))")


def mask_time_text(text: str) -> str:
    """Replace every clock time, date, countdown and elapsed figure in *text*.

    THE masking rule for time-driven pane text: two renders of an unchanged
    board taken at different wall-clock times compare equal after it.
    Terminal escape sequences pass through untouched; the patterns in
    ``TIME_DRIVEN_TEXT`` apply to the text between them. Extend that tuple
    when a pane prints a new time-driven shape; never mask in a test of
    its own.
    """
    pieces = _TERMINAL_ESCAPE.split(text)
    for index in range(0, len(pieces), 2):
        piece = pieces[index]
        for pattern, replacement in TIME_DRIVEN_TEXT:
            piece = pattern.sub(replacement, piece)
        pieces[index] = piece
    return "".join(pieces)


def mask_output(data: bytes, fixture: RedrawFixture) -> str:
    """*data* (a pane's raw bytes) as text with the fixture's paths and the
    time-driven text masked: the form goldens are stored and compared in."""
    text = data.decode("utf-8", errors="surrogateescape")
    for path in fixture.masked_paths():
        text = text.replace(path, "<FIXTURE>")
    return mask_time_text(text)


# ---------------------------------------------------------------------------
# The fixture root
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RedrawFixture:
    """The result of build_redraw_fixture()."""

    base: pathlib.Path
    kanban_root: pathlib.Path
    dev_trees: Mapping[str, pathlib.Path]
    bin_dir: pathlib.Path
    starts_dir: pathlib.Path
    home: pathlib.Path
    tmux_tmpdir: pathlib.Path
    crontab_cmd: pathlib.Path
    sequences: Mapping[str, bytes] = field(default_factory=dict)

    def masked_paths(self) -> list[str]:
        """The fixture's base path as printed (and resolved), longest first."""
        return sorted({str(self.base), os.path.realpath(self.base)}, key=len, reverse=True)

    def read_starts(self, program: str) -> list[str]:
        """The argv (one string each) of every recorded start of *program*."""
        log = self.starts_dir / f"{program}.starts"
        if not log.exists():
            return []
        return log.read_text(encoding="utf-8", errors="replace").splitlines()

    def reset_starts(self) -> None:
        """Forget every recorded start, so the next count starts at zero."""
        for program in (*COUNTED_PROGRAMS, "tmux"):
            (self.starts_dir / f"{program}.starts").unlink(missing_ok=True)

    @property
    def state_dir(self) -> pathlib.Path:
        """The fixture's dashboard state folder (dashboard/lib/state_dir.sh)."""
        return self.kanban_root / "logs" / "dashboard"

    def new_temp_root(self) -> pathlib.Path:
        """A fresh PGAI_AGENT_KANBAN_TEMP_DIR, with the dashboard state folder
        emptied: a cold snapshot directory and empty pane debug logs for one
        capture."""
        shutil.rmtree(self.state_dir, ignore_errors=True)
        return pathlib.Path(tempfile.mkdtemp(prefix="capture-", dir=self.base / "temp"))


def _write_executable(path: pathlib.Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _counting_shim(program: str, real: str, starts_dir: pathlib.Path) -> str:
    log = shlex.quote(str(starts_dir / f"{program}.starts"))
    return (
        "#!/bin/bash\n"
        f"# Redraw-harness shim: record this {program} start, then run the real one.\n"
        f'printf \'%s\\n\' "$*" >> {log}\n'
        f'exec {shlex.quote(real)} "$@"\n'
    )


def _tmux_shim(starts_dir: pathlib.Path) -> str:
    log = shlex.quote(str(starts_dir / "tmux.starts"))
    return (
        "#!/bin/bash\n"
        "# Redraw-harness shim: tmux is never reached. Records the call and\n"
        "# answers as a tmux with no server would, so no test touches the\n"
        "# default socket (or any socket).\n"
        f'printf \'%s\\n\' "$*" >> {log}\n'
        "printf 'no server running (redraw-harness tmux shim)\\n' >&2\n"
        "exit 1\n"
    )


def _crontab_shim(crontab_file: pathlib.Path) -> str:
    return (
        "#!/bin/bash\n"
        "# Redraw-harness shim: lists the fixture roster; refuses every change.\n"
        'if [[ "${1:-}" == "-l" ]]; then\n'
        f"    exec cat {shlex.quote(str(crontab_file))}\n"
        "fi\n"
        "printf 'redraw-harness crontab shim: only -l is supported, got: %s\\n' \"$*\" >&2\n"
        "exit 1\n"
    )


def _sleep_shim(real_sleep: str) -> str:
    # Reads the per-run variables run_cadence_loop sets. Without them, or
    # for any sleep the loop itself did not start, it is the real sleep.
    return f"""#!/bin/bash
# Redraw-harness shim: counts a cadence loop's ticks.
# A sleep started by the loop whose pid is in PGAI_REDRAW_LOOP_PIDFILE is
# one tick: it is recorded in PGAI_REDRAW_TICKS_FILE and lasts
# PGAI_REDRAW_TICK_SECONDS, after PGAI_REDRAW_TICK_HOOK (when set) has run
# with the tick's number. The sleep after PGAI_REDRAW_TICK_LIMIT ticks
# ends the loop instead (SIGTERM; the loop's handler reaps this sleep).
# Every other sleep is the real one.
REAL_SLEEP={shlex.quote(real_sleep)}
if [[ -n "${{PGAI_REDRAW_LOOP_PIDFILE:-}}" && -n "${{PGAI_REDRAW_TICKS_FILE:-}}" ]]; then
    loop_pid=""
    {{ read -r loop_pid < "$PGAI_REDRAW_LOOP_PIDFILE"; }} 2>/dev/null
    if [[ -n "$loop_pid" && "$PPID" == "$loop_pid" && ! -e "${{PGAI_REDRAW_TICKS_FILE}}.stopped" ]]; then
        ticks=()
        [[ -e "$PGAI_REDRAW_TICKS_FILE" ]] && mapfile -t ticks < "$PGAI_REDRAW_TICKS_FILE"
        if (( ${{#ticks[@]}} >= ${{PGAI_REDRAW_TICK_LIMIT:-0}} )); then
            : > "${{PGAI_REDRAW_TICKS_FILE}}.stopped"
            kill -TERM "$PPID"
            exec "$REAL_SLEEP" "$@"
        fi
        printf '%s\\n' "$*" >> "$PGAI_REDRAW_TICKS_FILE"
        if [[ -n "${{PGAI_REDRAW_TICK_HOOK:-}}" ]]; then
            "$PGAI_REDRAW_TICK_HOOK" "$(( ${{#ticks[@]}} + 1 ))" >&2
        fi
        exec "$REAL_SLEEP" "${{PGAI_REDRAW_TICK_SECONDS:-0}}"
    fi
fi
exec "$REAL_SLEEP" "$@"
"""


def _terminal_sequences(tput: str) -> dict[str, bytes]:
    """The cursor-home, clear-line, clear-below and clear strings for PANE_TERM."""
    sequences: dict[str, bytes] = {}
    for name, args in (("home", ["cup", "0", "0"]), ("el", ["el"]), ("ed", ["ed"]), ("clear", ["clear"])):
        result = subprocess.run(
            [tput, "-T", PANE_TERM, *args], capture_output=True, timeout=10, check=False, stdin=subprocess.DEVNULL
        )
        if result.returncode != 0 or not result.stdout:
            raise RuntimeError(
                f"tput -T {PANE_TERM} {' '.join(args)} gave exit {result.returncode} and no sequence "
                f"(stderr: {result.stderr.decode(errors='replace').strip()!r}); install the terminfo entry "
                f"for {PANE_TERM}: sudo dnf install ncurses-term"
            )
        sequences[name] = result.stdout
    return sequences


def build_redraw_fixture(parent: pathlib.Path) -> RedrawFixture:
    """Build the redraw fixture under *parent* (see the module docstring).

    Skips, narrated, when git or tput is absent: the dev trees are real
    repositories and the loop frames are tput output.
    """
    tput = require_binary("tput", label="dashboard-redraw-harness").path
    real_sleep = require_binary("sleep", label="dashboard-redraw-harness").path
    real_git = real_command("git")

    base = parent / "redraw-fixture"
    base.mkdir(parents=True, exist_ok=False)
    root = build_two_project_root(base, subdir="kanban")
    install_package_anchor(root)

    dev_trees: dict[str, pathlib.Path] = {}
    for project in PROJECTS:
        dev_tree = base / "dev" / project
        make_valid_dev_tree(dev_tree)
        dev_trees[project] = dev_tree
        cfg = root / "projects" / project / "project.cfg"
        cfg.write_text(
            cfg.read_text(encoding="utf-8").replace("dev_tree_path = /dev/null", f"dev_tree_path = {dev_tree}"),
            encoding="utf-8",
        )
        for subdir in ("requirements", "requirements/priority", "bugs"):
            (root / "projects" / project / subdir).mkdir(parents=True, exist_ok=True)
    seed_board_content(root, DRILL_PROJECT, with_queues=True)
    # The cron-roster tiles read the parser from the live-install anchor.
    (root / "pm-agent" / "lib").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_TEAM_DIR / "pm-agent" / "lib" / "cron_parser.py", root / "pm-agent" / "lib" / "cron_parser.py")

    bin_dir = base / "bin"
    starts_dir = base / "starts"
    for directory in (bin_dir, starts_dir, base / "home", base / "tmux", base / "temp"):
        directory.mkdir(parents=True, exist_ok=True)
    (base / "tmux").chmod(0o700)

    crontab_file = base / "crontab"
    crontab_file.write_text(_ROSTER_CRONTAB.format(root=root), encoding="utf-8")
    _write_executable(bin_dir / "python3", _counting_shim("python3", sys.executable, starts_dir))
    _write_executable(bin_dir / "git", _counting_shim("git", real_git, starts_dir))
    _write_executable(bin_dir / "tmux", _tmux_shim(starts_dir))
    _write_executable(bin_dir / "crontab", _crontab_shim(crontab_file))
    _write_executable(bin_dir / "sleep", _sleep_shim(real_sleep))

    return RedrawFixture(
        base=base,
        kanban_root=root,
        dev_trees=dev_trees,
        bin_dir=bin_dir,
        starts_dir=starts_dir,
        home=base / "home",
        tmux_tmpdir=base / "tmux",
        crontab_cmd=bin_dir / "crontab",
        sequences=_terminal_sequences(tput),
    )


def fixture_env(
    fixture: RedrawFixture,
    *,
    temp_root: pathlib.Path,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The subprocess environment for one capture: built from an explicit
    set, the shims first on PATH, the kanban root and temp root naming the
    fixture (the project README's sandbox recipe: PGAI_TASKS_DIR and
    PGAI_PROJECT_ROOT are never set), the terminal pinned."""
    env = build_scrubbed_env(
        home_dir=fixture.home,
        extra_path_dirs=[fixture.bin_dir],
        extra_env={
            "KANBAN_ROOT": str(fixture.kanban_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(fixture.kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root),
            "PGAI_CRONTAB_CMD": str(fixture.crontab_cmd),
            "TMUX_TMPDIR": str(fixture.tmux_tmpdir),
            "TERM": PANE_TERM,
            "COLUMNS": str(PANE_COLUMNS),
            "LINES": str(PANE_LINES),
            "TZ": PANE_TZ,
        },
    )
    if extra_env:
        env.update(extra_env)
    return env


# ---------------------------------------------------------------------------
# Census panes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RefreshPane:
    """One census pane that runs under a render loop."""

    tmux_index: int
    window: str
    variant: str
    pane_seq: int
    cadence: str
    standalone_cmd: str

    @property
    def key(self) -> str:
        """Stable name for the pane's goldens and test ids: 00-main-p0,
        01-operator-merged-p3, 14-drill-N-release-p0."""
        variant = "" if self.variant == "-" else f"-{self.variant}"
        return f"{self.tmux_index:02d}-{self.window}{variant}-p{self.pane_seq}"

    @property
    def interval(self) -> str:
        """The --interval create.sh passes the pane's loop."""
        return REFRESH_SECONDS if self.cadence == "refresh" else self.cadence


def census_refresh_panes(census: pathlib.Path | None = None) -> list[RefreshPane]:
    """Every census pane whose cadence is a render loop, in census order,
    read through window_census.py (never a hand list)."""
    cadences = load_pane_cadence(census)
    panes: list[RefreshPane] = []
    for window in load_census(census):
        for pane in window.panes:
            record = cadences.get((pane.tmux_index, pane.variant, pane.pane_seq))
            cadence = record.cadence if record is not None else "-"
            if cadence in NO_RENDER_LOOP_CADENCES:
                continue
            panes.append(
                RefreshPane(
                    tmux_index=pane.tmux_index,
                    window=window.name,
                    variant=pane.variant,
                    pane_seq=pane.pane_seq,
                    cadence=cadence,
                    standalone_cmd=pane.standalone_cmd,
                )
            )
    return panes


@dataclass(frozen=True)
class PaneCommand:
    """A pane's renderer argv and the variables its census command sets."""

    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...]


def pane_command(fixture: RedrawFixture, pane: RefreshPane) -> PaneCommand:
    """The pane's census standalone command, resolved against the fixture:
    the kanban root and dev tree variables, ``<name>`` as DRILL_PROJECT, the
    script as an absolute path under team/scripts/dashboard/."""
    substitutions = {
        "$PGAI_AGENT_KANBAN_ROOT_PATH": str(fixture.kanban_root),
        "$PGAI_DEV_TREE_PATH": str(fixture.dev_trees[DRILL_PROJECT]),
        "<name>": DRILL_PROJECT,
    }
    command = pane.standalone_cmd
    for placeholder, value in substitutions.items():
        command = command.replace(placeholder, value)
    if "$" in command or "<" in command:
        raise ValueError(
            f"pane {pane.key}: census command {pane.standalone_cmd!r} names a placeholder the redraw "
            f"harness does not resolve; add it to pane_command's substitutions"
        )
    tokens = shlex.split(command)
    env: list[tuple[str, str]] = []
    while tokens and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0]):
        name, _, value = tokens.pop(0).partition("=")
        env.append((name, value))
    script = DASHBOARD_DIR / tokens[0]
    if not script.is_file():
        raise ValueError(f"pane {pane.key}: census command names {tokens[0]!r}, which is not in {DASHBOARD_DIR}")
    return PaneCommand(argv=(str(script), *tokens[1:]), env=tuple(env))


# ---------------------------------------------------------------------------
# Captures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Capture:
    """One run of a renderer or a loop: its raw output and what it started."""

    stdout: bytes
    stderr: bytes
    returncode: int
    starts: Mapping[str, tuple[str, ...]]

    def diagnostic(self) -> str:
        """The run's own words, for an assertion message."""
        return (
            f"exit {self.returncode}\n--- stdout ---\n{self.stdout.decode(errors='replace')}\n"
            f"--- stderr ---\n{self.stderr.decode(errors='replace')}"
        )


def _run_owned(
    argv: list[str], *, env: Mapping[str, str], cwd: pathlib.Path, timeout: float, out_dir: pathlib.Path
) -> tuple[int, bytes, bytes]:
    """Run *argv* in its own guarded session with output to files; kill the
    whole group on timeout (and re-raise), and sweep it after a normal exit
    so no descendant outlives the run. The session guard ends what is left
    of the session -- a --stream renderer the loop started under setsid
    included -- after that sweep, and also when the test process dies
    while the run is still going."""
    out_path, err_path = out_dir / "stdout", out_dir / "stderr"
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        proc = popen_in_guarded_session(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            env=dict(env),
            cwd=str(cwd),
        )
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            end_guarded_session(proc)
    return proc.returncode, out_path.read_bytes(), err_path.read_bytes()


def _starts(fixture: RedrawFixture) -> dict[str, tuple[str, ...]]:
    return {program: tuple(fixture.read_starts(program)) for program in (*COUNTED_PROGRAMS, "tmux")}


def run_command(
    fixture: RedrawFixture,
    argv: list[str],
    *,
    extra_env: Mapping[str, str] | None = None,
    timeout: float = _CAPTURE_TIMEOUT_SECONDS,
) -> Capture:
    """Run *argv* once in the fixture environment, with a cold temp root and
    state folder and the counted starts reset first."""
    temp_root = fixture.new_temp_root()
    env = fixture_env(fixture, temp_root=temp_root, extra_env=extra_env)
    fixture.reset_starts()
    returncode, stdout, stderr = _run_owned(argv, env=env, cwd=fixture.base, timeout=timeout, out_dir=temp_root)
    return Capture(stdout=stdout, stderr=stderr, returncode=returncode, starts=_starts(fixture))


def capture_standalone(fixture: RedrawFixture, pane: RefreshPane) -> Capture:
    """Run the pane's standalone command once, with a cold temp root and state folder."""
    command = pane_command(fixture, pane)
    return run_command(fixture, list(command.argv), extra_env=dict(command.env))


@dataclass(frozen=True)
class LoopRun(Capture):
    """A cadence-loop.sh run: the Capture plus the ticks it ran and its frames."""

    ticks: int = 0
    prefix: bytes = b""
    frames: tuple[bytes, ...] = ()
    debug_logs: Mapping[str, str] = field(default_factory=dict)


def split_frames(data: bytes, home: bytes) -> tuple[bytes, tuple[bytes, ...]]:
    """Split a loop's output at each cursor-home sequence: what came before
    the first render (the loop's clear) and one entry per render."""
    parts = data.split(home)
    return parts[0], tuple(home + part for part in parts[1:])


def run_cadence_loop(
    fixture: RedrawFixture,
    command: PaneCommand,
    *,
    ticks: int,
    interval: str = REFRESH_SECONDS,
    tick_seconds: str = "0",
    tick_hook: pathlib.Path | None = None,
    loop_args: Iterable[str] = (),
    extra_env: Mapping[str, str] | None = None,
    temp_root: pathlib.Path | None = None,
    timeout: float = _CAPTURE_TIMEOUT_SECONDS,
) -> LoopRun:
    """Run cadence-loop.sh over *command* for *ticks* ticks, then end it.

    The loop runs with PGAI_DASHBOARD_CADENCE_FORCE_STATE=active (visible,
    no tmux query), the tmux shim ahead of any real tmux and a private
    TMUX_TMPDIR, and no stagger jitter. It makes its arrival render, then
    each of its interval sleeps is one tick lasting *tick_seconds*; the
    sleep after the last tick sends the loop SIGTERM, and the loop's own
    handler ends it. ``ticks=0`` stops it right after the arrival render.
    *tick_hook*, an executable, runs with the tick's number (from 1) at the
    start of each tick, before the loop's next change test and render.
    *loop_args* go to cadence-loop.sh ahead of ``--``; *extra_env* is
    layered last. Counted starts are reset when the run begins.
    """
    temp_root = temp_root or fixture.new_temp_root()
    pidfile = temp_root / "loop.pid"
    ticks_file = temp_root / "loop.ticks"
    env = fixture_env(
        fixture,
        temp_root=temp_root,
        extra_env={
            **dict(command.env),
            "PGAI_DASHBOARD_CADENCE_FORCE_STATE": "active",
            "PGAI_REDRAW_LOOP_PIDFILE": str(pidfile),
            "PGAI_REDRAW_TICKS_FILE": str(ticks_file),
            "PGAI_REDRAW_TICK_LIMIT": str(ticks),
            "PGAI_REDRAW_TICK_SECONDS": tick_seconds,
            **({"PGAI_REDRAW_TICK_HOOK": str(tick_hook)} if tick_hook is not None else {}),
            **dict(extra_env or {}),
        },
    )
    # The wrapper records its pid before exec'ing the loop, so the sleep
    # shim knows the loop's pid before the loop's first sleep can start.
    argv = [
        "bash",
        "-c",
        'printf "%s\\n" "$$" > "$0"; exec "$@"',
        str(pidfile),
        str(CADENCE_LOOP),
        "--interval",
        interval,
        "--jitter-bound",
        "0",
        *loop_args,
        "--",
        *command.argv,
    ]
    fixture.reset_starts()
    returncode, stdout, stderr = _run_owned(argv, env=env, cwd=fixture.base, timeout=timeout, out_dir=temp_root)
    ran = len(ticks_file.read_text(encoding="utf-8").splitlines()) if ticks_file.exists() else 0
    prefix, frames = split_frames(stdout, fixture.sequences["home"])
    logs_dir = fixture.state_dir / "logs"
    debug_logs = (
        {log.name: log.read_text(encoding="utf-8", errors="replace") for log in sorted(logs_dir.glob("*.log"))}
        if logs_dir.is_dir()
        else {}
    )
    return LoopRun(
        stdout=stdout,
        stderr=stderr,
        returncode=returncode,
        starts=_starts(fixture),
        ticks=ran,
        prefix=prefix,
        frames=frames,
        debug_logs=debug_logs,
    )


def capture_loop_frame(fixture: RedrawFixture, pane: RefreshPane) -> LoopRun:
    """The pane's renderer under cadence-loop.sh at its census interval,
    stopped after the arrival render: everything the loop writes to a new
    pane (its clear and the first frame)."""
    return run_cadence_loop(fixture, pane_command(fixture, pane), ticks=0, interval=pane.interval)


# ---------------------------------------------------------------------------
# strace
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StraceRun:
    """A run under ``strace -f``: the Capture plus the trace it wrote."""

    capture: Capture
    trace: str

    @property
    def executed(self) -> list[str]:
        """The path of every successful execve, in trace order (a split call
        counts where its result is)."""
        return executed_programs(self.trace)

    @property
    def processes_created(self) -> int:
        """Processes created (successful clone, clone3, fork and vfork calls
        that made a process, not a thread; a split call counts once)."""
        return count_process_starts(self.trace)


def run_under_strace(
    fixture: RedrawFixture,
    argv: list[str],
    *,
    trace: str = "process",
    decode_paths: bool = False,
    extra_env: Mapping[str, str] | None = None,
    timeout: float = _CAPTURE_TIMEOUT_SECONDS,
) -> StraceRun:
    """Run *argv* in the fixture environment under ``strace -f -e trace=<trace>``.

    ``trace="process"`` records every execve, clone and exit, for counting
    process starts; ``trace="openat"`` records every file opened, for set
    coverage. *decode_paths* adds ``-y``: every file descriptor argument,
    AT_FDCWD included, is printed with the path it names, so an open by a
    relative path can be resolved. Skips, narrated, when strace is absent.
    """
    strace = require_binary("strace", label="dashboard-redraw-harness").path
    temp_root = fixture.new_temp_root()
    trace_file = temp_root / "strace.txt"
    env = fixture_env(fixture, temp_root=temp_root, extra_env=extra_env)
    fixture.reset_starts()
    returncode, stdout, stderr = _run_owned(
        [strace, "-f", "-qq", *(["-y"] if decode_paths else []), "-e", f"trace={trace}", "-o", str(trace_file), *argv],
        env=env,
        cwd=fixture.base,
        timeout=timeout,
        out_dir=temp_root,
    )
    capture = Capture(stdout=stdout, stderr=stderr, returncode=returncode, starts=_starts(fixture))
    text = trace_file.read_text(encoding="utf-8", errors="replace") if trace_file.exists() else ""
    return StraceRun(capture=capture, trace=text)


# ---------------------------------------------------------------------------
# Goldens
# ---------------------------------------------------------------------------


def golden_paths(pane: RefreshPane, golden_dir: pathlib.Path = GOLDEN_DIR) -> tuple[pathlib.Path, pathlib.Path]:
    """The pane's (standalone-output, loop-frame) golden files."""
    return golden_dir / f"{pane.key}.standalone.txt", golden_dir / f"{pane.key}.loop.txt"
