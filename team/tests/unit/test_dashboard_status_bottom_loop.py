"""
test_dashboard_status_bottom_loop.py
====================================
team/scripts/dashboard/status-bottom-loop.sh renders the bottom status line
into a tmux user option on a fixed cadence, so status-format[2] reads it
with no fork.

Pinned on a private tmux server (tmux -L <private>) with a bare session and
a counting renderer stub (it appends one line per start to a file):

  * one render at start, then none while no client is attached;
  * renders resume, one per interval, while a client is attached, and the
    rendered text lands in the session's option;
  * a render that prints nothing leaves the previous line in the option,
    and a render that prints a line is stored whatever its exit status;
  * the loop exits once its session is gone;
  * a malformed command line exits 2 and --help exits 0.

The cadence pins above hold for both periodic forms: no --redraw, and
--redraw change+slow under redraw_on_change = false. Change mode
(--redraw change / change+slow) runs on the redraw harness's two-project
fixture (tests.fixtures.dashboard_redraw_harness), whose sleep shim turns
each interval sleep into one counted tick and runs a hook at a known tick,
with a tmux wrapper that records every tmux start of the loop and a client
attached throughout:

  * an idle tick creates at most 5 processes (strace -f on the loop alone)
    and runs no tmux set-option;
  * one change to a Control, Work or Tags member renders once and sets the
    option once; a render printing the line last set sets nothing;
  * a slow tick, a full repaint and the activation signal (sent by
    activation-hook-sender.sh) each render once;
  * in both periodic forms every tick renders and sets the option, the same
    line or not.

Every read of the option that a verdict rests on comes from a wait that
polls the option itself, so the verdict is what the option demonstrably
held, and a read tmux answers with no output at all is retried rather
than taken as the value.

Skipped (narrated) when tmux is not on PATH.
"""

from __future__ import annotations

import os
import pathlib
import pty
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
from typing import NamedTuple
from collections.abc import Callable, Iterator

import pytest

from pgai_agent_kanban.reports.process_starts import count_process_starts
from tests.fixtures.binary_guard import require_binary, teardown_private_tmux
from tests.fixtures.dashboard_redraw_harness import DRILL_PROJECT, RedrawFixture, build_redraw_fixture, fixture_env
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LOOP = _TEAM_DIR / "scripts" / "dashboard" / "status-bottom-loop.sh"
_SENDER = _TEAM_DIR / "scripts" / "dashboard" / "activation-hook-sender.sh"
_OPTION = "@pgai_status_bottom"
_INTERVAL = 1

#: The two ways the loop renders on every interval: no --redraw (periodic),
#: and change mode under the off-switch.
_PERIODIC_MODES = [
    pytest.param((), {}, id="periodic"),
    pytest.param(
        ("--redraw", "change+slow"), {"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "false"}, id="change-under-the-off-switch"
    ),
]


class PrivateTmux(NamedTuple):
    real_tmux: str
    socket_name: str
    env: dict

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.real_tmux, "-L", self.socket_name, *args],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )


@pytest.fixture
def private_tmux(tmp_path: pathlib.Path) -> Iterator[PrivateTmux]:
    guard = require_binary("tmux", label="status-bottom-loop")
    socket_name = f"pgai-test-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "tmux"
    wrapper.write_text(
        f'#!/usr/bin/env bash\nexec {shlex.quote(guard.path)} -L {shlex.quote(socket_name)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    # A fixture kanban root: the loop's status-bottom.log goes to its
    # dashboard state folder (logs/dashboard), never the dev tree's.
    kanban_root = tmp_path / "kanban"
    kanban_root.mkdir()
    env = build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=[bin_dir, pathlib.Path(sys.executable).parent],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
            "TERM": "xterm-256color",
        },
    )
    try:
        yield PrivateTmux(guard.path, socket_name, env)
    finally:
        teardown_private_tmux(guard, socket_name, env=env)


def _counting_renderer(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    starts = tmp_path / "starts.log"
    renderer = tmp_path / "renderer.sh"
    renderer.write_text(
        f"#!/usr/bin/env bash\necho start >> {shlex.quote(str(starts))}\n"
        "printf 'rendered line %s' \"$(wc -l < " + shlex.quote(str(starts)) + ')"\n',
        encoding="utf-8",
    )
    renderer.chmod(0o755)
    return renderer, starts


def _starts(starts: pathlib.Path) -> int:
    return len(starts.read_text().splitlines()) if starts.exists() else 0


def _wait_for(predicate, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def _option_value(tmux: PrivateTmux, session: str) -> str | None:
    """The session's status option, surrounding whitespace dropped.

    tmux prints a set option's value followed by a newline, so an option
    holding an empty string reads back as an empty line, which is "" here.
    A read that prints nothing at all (the option is unset, or no reply came
    back) says nothing about the value and is None.
    """
    stdout = tmux.run("show-options", "-v", "-t", f"={session}:", _OPTION).stdout
    return stdout.strip() if stdout else None


def _rendered_number(value: str | None) -> int:
    """N from a ``rendered line N`` value; 0 for anything else, empty included."""
    match = re.fullmatch(r"rendered\s+line\s+(\d+)", (value or "").strip())
    return int(match.group(1)) if match else 0


def _wait_for_option(
    tmux: PrivateTmux, session: str, accept: Callable[[str | None], bool], timeout: float, what: str
) -> str | None:
    """Poll the session's option until ``accept`` takes its value; return that value.

    The value returned is the read the verdict rests on, so a test asserts on
    what the option demonstrably held rather than on a single read taken
    after some other readiness signal.
    """
    deadline = time.monotonic() + timeout
    seen = None
    while time.monotonic() < deadline:
        seen = _option_value(tmux, session)
        if accept(seen):
            return seen
        time.sleep(0.1)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}; the option last read {seen!r}")


class _AttachedClient:
    """A tmux client attached through a pseudo-terminal, its output drained."""

    def __init__(self, tmux: PrivateTmux, session: str) -> None:
        master, slave = pty.openpty()
        self._master = master
        self.proc = subprocess.Popen(
            [tmux.real_tmux, "-L", tmux.socket_name, "attach-session", "-t", f"={session}"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=tmux.env,
            close_fds=True,
        )
        os.close(slave)
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()

    def _drain(self) -> None:
        while True:
            try:
                if not os.read(self._master, 65536):
                    return
            except OSError:
                return

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        os.close(self._master)


@pytest.mark.parametrize(("loop_args", "loop_env"), _PERIODIC_MODES)
def test_loop_renders_only_while_attached_and_ends_with_its_session(
    private_tmux: PrivateTmux, tmp_path: pathlib.Path, loop_args: tuple[str, ...], loop_env: dict
) -> None:
    session = f"loop-{uuid.uuid4().hex[:6]}"
    assert private_tmux.run("new-session", "-d", "-s", session, "-x", "120", "-y", "30").returncode == 0
    renderer, starts = _counting_renderer(tmp_path)

    loop = subprocess.Popen(
        ["bash", str(_LOOP), "--session", session, "--interval", str(_INTERVAL), *loop_args, "--", str(renderer)],
        env={**private_tmux.env, **loop_env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_option(
            private_tmux,
            session,
            lambda value: value == "rendered line 1",
            15,
            "the loop's first render to land in the option",
        )
        # No client: several intervals pass with no further render. Proving
        # an absence needs a window; the verdict is the start count, which
        # only a render moves.
        time.sleep(_INTERVAL * 4 + 0.5)
        assert _starts(starts) == 1, "the loop rendered while no client was attached"

        client = _AttachedClient(private_tmux, session)
        try:
            # Renders resume: the option comes to hold a third render's line,
            # which only a render made while the client is attached can write.
            shown = _wait_for_option(
                private_tmux,
                session,
                lambda value: _rendered_number(value) >= 3,
                20,
                "a render made while a client is attached to land in the option",
            )
        finally:
            client.close()
        assert shown is not None and shown.startswith("rendered line "), shown
        assert _starts(starts) >= 3, f"the option read {shown!r} after only {_starts(starts)} renders"

        assert private_tmux.run("kill-session", "-t", f"={session}").returncode == 0
        loop.wait(timeout=_INTERVAL * 5 + 10)
        assert loop.returncode == 0, loop.stderr.read() if loop.stderr else ""
    finally:
        if loop.poll() is None:
            loop.kill()
            loop.wait()


@pytest.mark.parametrize(("loop_args", "loop_env"), _PERIODIC_MODES)
def test_an_empty_render_leaves_the_previous_line_in_the_option(
    private_tmux: PrivateTmux, tmp_path: pathlib.Path, loop_args: tuple[str, ...], loop_env: dict
) -> None:
    """The first render prints a line and exits 3; every later render prints
    nothing and exits 3. The option keeps the first line throughout.

    The loop renders one tick at a time, so a third renderer start proves the
    loop has finished with the second (empty) render's output -- stored it or
    withheld it -- before the option is read.
    """
    session = f"keep-{uuid.uuid4().hex[:6]}"
    assert private_tmux.run("new-session", "-d", "-s", session, "-x", "120", "-y", "30").returncode == 0
    starts = tmp_path / "starts.log"
    renderer = tmp_path / "renderer.sh"
    renderer.write_text(
        "#!/usr/bin/env bash\n"
        f"echo start >> {shlex.quote(str(starts))}\n"
        f"if [ \"$(wc -l < {shlex.quote(str(starts))})\" -eq 1 ]; then printf 'rendered line 1'; fi\n"
        "exit 3\n",
        encoding="utf-8",
    )
    renderer.chmod(0o755)

    loop = subprocess.Popen(
        ["bash", str(_LOOP), "--session", session, "--interval", str(_INTERVAL), *loop_args, "--", str(renderer)],
        env={**private_tmux.env, **loop_env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # A line is stored even though its render exited non-zero.
        _wait_for_option(
            private_tmux,
            session,
            lambda value: value == "rendered line 1",
            15,
            "the first render's line to land in the option",
        )

        client = _AttachedClient(private_tmux, session)
        try:
            _wait_for(lambda: _starts(starts) >= 3, 20, "the loop to move past an empty render")
            # The first read tmux answers with a value is the verdict; an
            # option overwritten with "" would read back as "".
            shown = _wait_for_option(
                private_tmux,
                session,
                lambda value: value is not None,
                15,
                "tmux to report the option's value",
            )
        finally:
            client.close()
        assert (
            shown == "rendered line 1"
        ), f"after {_starts(starts)} renders, the last of them empty, the option read {shown!r}"

        assert private_tmux.run("kill-session", "-t", f"={session}").returncode == 0
        loop.wait(timeout=_INTERVAL * 5 + 10)
        assert loop.returncode == 0, loop.stderr.read() if loop.stderr else ""
    finally:
        if loop.poll() is None:
            loop.kill()
            loop.wait()


def test_loop_exits_at_once_when_the_session_does_not_exist(private_tmux: PrivateTmux, tmp_path: pathlib.Path) -> None:
    renderer, starts = _counting_renderer(tmp_path)
    result = subprocess.run(
        ["bash", str(_LOOP), "--session", "no-such-session", "--interval", "1", "--", str(renderer)],
        env=private_tmux.env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert _starts(starts) == 0


@pytest.mark.parametrize(
    ("loop_args", "loop_env"),
    [*_PERIODIC_MODES, pytest.param(("--redraw", "change"), {}, id="change")],
)
def test_status_bottom_log_is_copied_to_dot_1_and_truncated_past_its_cap(
    private_tmux: PrivateTmux, tmp_path: pathlib.Path, loop_args: tuple[str, ...], loop_env: dict
) -> None:
    """status-bottom.log fed past [dashboard] pane_debug_log_max_bytes (the
    bytes written straight into it) is copied to status-bottom.log.1 and
    truncated in place; a second overflow replaces the .1 copy and no .2 is
    made."""
    session = f"cap-{uuid.uuid4().hex[:6]}"
    assert private_tmux.run("new-session", "-d", "-s", session, "-x", "120", "-y", "30").returncode == 0
    renderer, _ = _counting_renderer(tmp_path)
    log_dir = pathlib.Path(private_tmux.env["PGAI_AGENT_KANBAN_ROOT_PATH"]) / "logs" / "dashboard" / "logs"
    log, copy = log_dir / "status-bottom.log", log_dir / "status-bottom.log.1"
    env = {
        **private_tmux.env,
        **loop_env,
        "PGAI_DASHBOARD_PANE_DEBUG_LOG_MAX_BYTES": "2048",
        "PGAI_DASHBOARD_DEBUG_LOG_CHECK_SECONDS": "1",
    }

    def read(path: pathlib.Path) -> str:
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    loop = subprocess.Popen(
        ["bash", str(_LOOP), "--session", session, "--interval", str(_INTERVAL), *loop_args, "--", str(renderer)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_option(
            private_tmux, session, lambda value: value == "rendered line 1", 15, "the loop's first render"
        )
        log_dir.mkdir(parents=True, exist_ok=True)
        log.touch()
        inode = log.stat().st_ino
        for marker in ("FILLER-ONE", "FILLER-TWO"):
            with open(log, "a", encoding="utf-8") as handle:
                handle.write("x" * 3000 + f"\n{marker}\n")
            _wait_for(lambda: marker in read(copy) and marker not in read(log), 30, f"{marker} copied and truncated")
        assert "FILLER-ONE" not in read(copy), "the second overflow did not replace the older .1 copy"
        assert log.stat().st_ino == inode, "status-bottom.log was replaced instead of truncated in place"
        assert len(log.read_bytes()) < 2048, read(log)
        assert sorted(p.name for p in log_dir.iterdir()) == ["status-bottom.log", "status-bottom.log.1"]
    finally:
        loop.kill()
        loop.wait()


@pytest.mark.parametrize(
    "args",
    [
        ["--interval", "5", "--", "true"],
        ["--session", "s", "--", "true"],
        ["--session", "s", "--interval", "0", "--", "true"],
        ["--session", "s", "--interval", "5"],
        ["--session", "s", "--interval", "5", "--option", "status-right", "--", "true"],
    ],
    ids=["no-session", "no-interval", "zero-interval", "no-renderer", "not-a-user-option"],
)
def test_malformed_command_line_exits_2(args: list[str], tmp_path: pathlib.Path) -> None:
    result = subprocess.run(
        ["bash", str(_LOOP), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        # A root is named so the prelude resolves one and the loop's own
        # parser is what answers; a prelude refusal stops the loop with 1.
        env=build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path)}),
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "Usage:" in result.stderr


def test_help_exits_0_and_describes_every_flag(tmp_path: pathlib.Path) -> None:
    result = subprocess.run(
        ["bash", str(_LOOP), "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=build_scrubbed_env(home_dir=tmp_path),
    )
    assert result.returncode == 0, result.stderr
    for flag in ("--session", "--interval", "--option", "--help"):
        assert flag in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# Change mode
# ---------------------------------------------------------------------------

#: The requirement's bound on the processes one idle change-mode tick creates.
_IDLE_TICK_PROCESS_BUDGET = 5
_IDLE_TICKS = 10

# The stand-in renderer, named status-bottom.sh so the loop watches the sets
# lib/pane_inputs.sh declares for the status line. It appends the number of
# ticks run so far (0 for the arrival render) to BAR_TEST_RENDER_LOG and
# prints BAR_TEST_TEXT when set, else a line naming its render count.
_STAND_IN_RENDERER = """#!/bin/bash
n=0
if [[ -e "${PGAI_REDRAW_TICKS_FILE:-}" ]]; then
    mapfile -t _ticks < "$PGAI_REDRAW_TICKS_FILE"
    n=${#_ticks[@]}
fi
printf '%s\\n' "$n" >> "$BAR_TEST_RENDER_LOG"
mapfile -t _renders < "$BAR_TEST_RENDER_LOG"
printf '%s' "${BAR_TEST_TEXT:-bar render ${#_renders[@]}}"
"""


class ChangeBar(NamedTuple):
    """A private tmux server with one attached session, on the redraw fixture."""

    board: RedrawFixture
    tmux: PrivateTmux
    session: str
    calls: pathlib.Path
    renderer: pathlib.Path
    work: pathlib.Path


class LoopResult(NamedTuple):
    renders: list[int]
    set_options: int
    returncode: int
    trace: str
    diagnostic: str


@pytest.fixture(scope="module")
def board(tmp_path_factory: pytest.TempPathFactory) -> RedrawFixture:
    return build_redraw_fixture(tmp_path_factory.mktemp("status-bar-board"))


@pytest.fixture
def change_bar(board: RedrawFixture, tmp_path: pathlib.Path) -> Iterator[ChangeBar]:
    guard = require_binary("tmux", label="status-bottom-loop")
    socket_name = f"pgai-test-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    calls = tmp_path / "tmux.calls"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "tmux"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        f'printf \'%s\\n\' "$*" >> {shlex.quote(str(calls))}\n'
        f'exec {shlex.quote(guard.path)} -L {shlex.quote(socket_name)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    renderer = tmp_path / "renderer" / "status-bottom.sh"
    renderer.parent.mkdir()
    renderer.write_text(_STAND_IN_RENDERER, encoding="utf-8")
    renderer.chmod(0o755)
    env = fixture_env(
        board,
        temp_root=board.new_temp_root(),
        extra_env={"PGAI_DASHBOARD_SLOW_REFRESH_SECONDS": "3600", "PGAI_DASHBOARD_FULL_REPAINT_SECONDS": "3600"},
    )
    # The wrapper goes ahead of the fixture's refusing tmux shim; the server
    # lives where PrivateTmux.run and the attached client look for it.
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env.pop("TMUX_TMPDIR", None)
    tmux = PrivateTmux(guard.path, socket_name, env)
    session = f"bar-{uuid.uuid4().hex[:6]}"
    client = None
    try:
        assert tmux.run("new-session", "-d", "-s", session, "-x", "120", "-y", "30").returncode == 0
        client = _AttachedClient(tmux, session)
        _wait_for(
            lambda: tmux.run("display-message", "-p", "-t", f"={session}:", "#{session_attached}").stdout.strip()
            not in ("", "0"),
            15,
            "the client to attach",
        )
        yield ChangeBar(board, tmux, session, calls, renderer, tmp_path)
    finally:
        if client is not None:
            client.close()
        teardown_private_tmux(guard, socket_name, env=env)


def _hook(path: pathlib.Path, steps: dict[int, str]) -> pathlib.Path:
    """A tick hook running *steps[N]* (shell text) at tick N."""
    cases = "".join(f"    {tick}) {text} ;;\n" for tick, text in sorted(steps.items()))
    path.write_text(f'#!/bin/bash\ncase "$1" in\n{cases}esac\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def _run_loop(
    bar: ChangeBar,
    name: str,
    *,
    ticks: int,
    redraw: str = "change+slow",
    tick_seconds: str = "0",
    steps: dict[int, str] | None = None,
    extra_env: dict[str, str] | None = None,
    strace: bool = False,
) -> LoopResult:
    """Run the loop over the stand-in for *ticks* ticks (the sleep shim ends
    it at the next one); returns the tick each render followed and the
    set-option calls the loop made."""
    work = bar.work / name
    work.mkdir()
    pidfile, ticks_file, render_log = work / "loop.pid", work / "loop.ticks", work / "renders.log"
    bar.calls.unlink(missing_ok=True)
    env = {
        **bar.tmux.env,
        "PGAI_REDRAW_LOOP_PIDFILE": str(pidfile),
        "PGAI_REDRAW_TICKS_FILE": str(ticks_file),
        "PGAI_REDRAW_TICK_LIMIT": str(ticks),
        "PGAI_REDRAW_TICK_SECONDS": tick_seconds,
        "BAR_TEST_RENDER_LOG": str(render_log),
        **({"PGAI_REDRAW_TICK_HOOK": str(_hook(work / "hook.sh", steps))} if steps else {}),
        **(extra_env or {}),
    }
    # The wrapper records its pid before exec'ing the loop, so the sleep shim
    # knows the loop's pid before the loop's first sleep starts.
    argv = [
        "bash",
        "-c",
        'printf "%s\\n" "$$" > "$0"; exec "$@"',
        str(pidfile),
        str(_LOOP),
        "--session",
        bar.session,
        "--interval",
        "5",
        "--redraw",
        redraw,
        "--",
        str(bar.renderer),
    ]
    trace_file = work / "strace.txt"
    if strace:
        strace_path = require_binary("strace", label="status-bottom-loop").path
        argv = [strace_path, "-f", "-qq", "-e", "trace=process", "-o", str(trace_file), *argv]
    with open(work / "stdout", "wb") as out, open(work / "stderr", "wb") as err:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, start_new_session=True)
        try:
            proc.wait(timeout=90)
        finally:
            try:
                os.killpg(proc.pid, 9)
            except ProcessLookupError:
                pass
            proc.wait()
    renders = [int(line) for line in render_log.read_text().split()] if render_log.exists() else []
    calls = bar.calls.read_text().splitlines() if bar.calls.exists() else []
    ran = len(ticks_file.read_text().splitlines()) if ticks_file.exists() else 0
    diagnostic = (
        f"exit {proc.returncode}, {ran} ticks, renders {renders}\n--- tmux calls ---\n" + "\n".join(calls)
        + f"\n--- stderr ---\n{(work / 'stderr').read_text(errors='replace')}"
    )
    assert ran == ticks, f"the loop ran {ran} ticks, not {ticks}\n{diagnostic}"
    return LoopResult(
        renders=renders,
        set_options=sum(1 for call in calls if call.split()[:1] == ["set-option"]),
        returncode=proc.returncode,
        trace=trace_file.read_text(errors="replace") if trace_file.exists() else "",
        diagnostic=diagnostic,
    )


def test_an_idle_change_mode_tick_creates_at_most_five_processes_and_sets_nothing(change_bar: ChangeBar) -> None:
    arrival = _run_loop(change_bar, "arrival", ticks=0, strace=True)
    idle = _run_loop(change_bar, "idle", ticks=_IDLE_TICKS, strace=True)
    assert idle.renders == [0], f"an idle tick rendered\n{idle.diagnostic}"
    assert idle.set_options == 1, f"only the arrival render may set the option\n{idle.diagnostic}"
    per_tick = (count_process_starts(idle.trace) - count_process_starts(arrival.trace)) / _IDLE_TICKS
    assert per_tick <= _IDLE_TICK_PROCESS_BUDGET, (
        f"{count_process_starts(idle.trace)} processes over {_IDLE_TICKS} idle ticks against "
        f"{count_process_starts(arrival.trace)} for the arrival alone: {per_tick:.1f} per idle tick, over the "
        f"budget of {_IDLE_TICK_PROCESS_BUDGET}\n{idle.diagnostic}"
    )


def _change_step(bar: ChangeBar, kind: str) -> str:
    project = bar.board.kanban_root / "projects" / DRILL_PROJECT
    if kind == "control":
        return f"touch {shlex.quote(str(bar.board.kanban_root / 'VERSION'))}"
    if kind == "work":
        status = sorted(project.glob("tasks/*/status.md"))[0]
        return f"touch {shlex.quote(str(status))}"
    dev_tree = bar.board.dev_trees[DRILL_PROJECT]
    return f"git -C {shlex.quote(str(dev_tree))} tag bar-change-{uuid.uuid4().hex[:8]}"


@pytest.mark.parametrize("kind", ["control", "work", "tags"])
def test_one_change_to_a_watched_set_renders_once_and_sets_the_option_once(change_bar: ChangeBar, kind: str) -> None:
    result = _run_loop(change_bar, kind, ticks=4, steps={2: _change_step(change_bar, kind)})
    assert result.renders == [0, 2], f"a {kind} change should render at tick 2 only\n{result.diagnostic}"
    assert result.set_options == 2, f"the arrival and the change each set the option once\n{result.diagnostic}"


def test_a_render_printing_the_line_last_set_sets_nothing(change_bar: ChangeBar) -> None:
    result = _run_loop(
        change_bar,
        "same-line",
        ticks=4,
        steps={2: _change_step(change_bar, "work")},
        extra_env={"BAR_TEST_TEXT": "the same bar every time"},
    )
    assert result.renders == [0, 2], result.diagnostic
    assert result.set_options == 1, f"the change render printed the line already set\n{result.diagnostic}"
    assert (
        _option_value(change_bar.tmux, change_bar.session) == "the same bar every time"
    ), "the option lost its line"


@pytest.mark.parametrize("cause", ["slow-tick", "full-repaint", "activation"])
def test_a_slow_tick_a_full_repaint_and_the_activation_signal_each_render(change_bar: ChangeBar, cause: str) -> None:
    root = change_bar.board.kanban_root
    if cause == "slow-tick":
        result = _run_loop(
            change_bar, cause, ticks=2, tick_seconds="1", extra_env={"PGAI_DASHBOARD_SLOW_REFRESH_SECONDS": "1"}
        )
        expected = [0, 1, 2]
    elif cause == "full-repaint":
        result = _run_loop(
            change_bar,
            cause,
            ticks=2,
            redraw="change",
            tick_seconds="1",
            extra_env={"PGAI_DASHBOARD_FULL_REPAINT_SECONDS": "1"},
        )
        expected = [0, 1, 2]
    else:
        sender = f"{shlex.quote(str(_SENDER))} --kanban-root {shlex.quote(str(root))} --session {change_bar.session}"
        result = _run_loop(change_bar, cause, ticks=4, redraw="change", steps={2: sender})
        expected = [0, 2]
    assert result.renders == expected, f"{cause}: renders after ticks {result.renders}\n{result.diagnostic}"
    assert result.set_options == len(expected), result.diagnostic


@pytest.mark.parametrize(("loop_args", "loop_env"), _PERIODIC_MODES)
def test_a_periodic_loop_renders_and_sets_the_option_on_every_tick(
    change_bar: ChangeBar, loop_args: tuple[str, ...], loop_env: dict
) -> None:
    redraw = loop_args[1] if loop_args else "periodic"
    result = _run_loop(
        change_bar,
        f"periodic-{redraw}",
        ticks=3,
        redraw=redraw,
        extra_env={**loop_env, "BAR_TEST_TEXT": "the same bar every time"},
    )
    assert result.renders == [0, 1, 2, 3], result.diagnostic
    assert result.set_options == 4, f"every render sets the option, the same line or not\n{result.diagnostic}"
