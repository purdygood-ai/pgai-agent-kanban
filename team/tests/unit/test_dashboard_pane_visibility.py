"""
test_dashboard_pane_visibility.py
=================================
End-to-end coverage of the dashboard's render-only-what-is-visible
behaviour (team/scripts/dashboard/lib/cadence.sh, cadence-loop.sh,
activation-hook-sender.sh, lib/activation_hook.sh):

  * A dashboard left detached on a private tmux socket (`tmux -L`) renders
    each pane once on arrival and never again -- including the window tmux
    marks active -- because nobody is attached to see it.
  * When a client attaches, the active window renders within one cadence
    (the client-attached hook wakes its loops); other windows stay quiet.
  * On a window switch the arriving window renders within one cadence and
    the departed window's loops stop: their next wait is the hidden
    re-check, with no renderer running.
  * A --stream pane's renderer is stopped while hidden and continued when
    visible, and never outlives its loop. The test finds the renderer as
    the one loop child that leads its own process group (the loop starts
    it under setsid), never by command line, which the loop's own
    subshells share.
  * A loop registers its pid for its pane only after its wake handler is
    installed; the sender wakes only a registered, still-running
    cadence-loop.sh -- a stale registration never signals another process.
  * The rule's cost, measured: the full dashboard create.sh builds, over
    cron logs of about 30 MB each, uses under 5% of one core in total over
    30 seconds once its arrival renders are done and nobody is attached.
    With a client attached, for the main window and then the schedule
    window (whose bands read the cron logs), the panes of every other
    window together use under 2% and the active window's under 20%. CPU
    is utime+stime from /proc of every process carrying the test's socket
    marker; a failure lists the costliest panes, their CPU seconds and
    what each runs.

The tmux tests run every pane through the real pane preamble
(lib/pane_readiness.sh dashboard_pane_wrap_cmd), the real cadence-loop.sh,
and the real activation hook, on a private socket; a client is attached on
a pseudo-terminal. Renders are counted by a renderer that appends one line
per render to a per-pane file. tmux-dependent tests narrate a skip when
tmux is not on PATH.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import pathlib
import pty
import select
import shlex
import shutil
import signal
import struct
import subprocess
import termios
import threading
import time
import uuid
from typing import NamedTuple
from collections.abc import Callable, Iterator

import pytest

from tests.fixtures.binary_guard import (
    narrate_binary_skip,
    teardown_private_tmux,
    try_resolve_binary,
)
from tests.fixtures.dashboard_redraw_harness import build_redraw_fixture
from tests.fixtures.local_timestamps import local_at, shift
from tests.fixtures.process_progress import (
    proc_cpu_ticks,
    proc_stat_fields,
    processes_carrying_env,
    reap_processes_carrying_env,
    require_procfs,
    wait_while_progressing,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_DASHBOARD = _TEAM_DIR / "scripts" / "dashboard"
_CADENCE_LOOP = _DASHBOARD / "cadence-loop.sh"
_CADENCE_LIB = _DASHBOARD / "lib" / "cadence.sh"
_READINESS_LIB = _DASHBOARD / "lib" / "pane_readiness.sh"
_HOOK_LIB = _DASHBOARD / "lib" / "activation_hook.sh"

_INTERVAL = 3
_HIDDEN_INTERVAL = _INTERVAL * 10
_HANG_GUARD_SECONDS = 60.0


def _wait_until(condition: Callable[[], bool], what: str, diagnostics: Callable[[], str] = lambda: "") -> float:
    """Poll <condition>; return the seconds it took. Fails as hung after
    _HANG_GUARD_SECONDS."""
    started = time.monotonic()
    while not condition():
        if time.monotonic() - started > _HANG_GUARD_SECONDS:
            pytest.fail(f"waiting for {what}: nothing happened within {_HANG_GUARD_SECONDS:.0f}s\n{diagnostics()}")
        time.sleep(0.05)
    return time.monotonic() - started


class Fixture(NamedTuple):
    tmux: str
    socket: str
    session: str
    root: pathlib.Path
    env: dict[str, str]

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([self.tmux, "-L", self.socket, *args], capture_output=True, text=True, timeout=15)

    def counter(self, window: str) -> pathlib.Path:
        return self.root / f"renders-{window}.log"

    def renders(self, window: str) -> int:
        path = self.counter(window)
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def _bash(env: dict[str, str], script: str) -> str:
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def dashboard(tmp_path: pathlib.Path) -> Iterator[Fixture]:
    """Two windows (winA, winB), one counting cadence-loop pane each,
    built detached on a private socket, all panes armed, activation hooks
    installed. winB (created last) is the active window."""
    guard = try_resolve_binary("tmux")
    socket = f"pgai-vis-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    try:
        if not guard.resolved:
            narrate_binary_skip("tmux", label="dashboard-pane-visibility")
        root = tmp_path / "kanban_root"
        (root / "tmp").mkdir(parents=True)
        shim = tmp_path / "bin"
        shim.mkdir()
        (shim / "tmux").write_text(
            f'#!/usr/bin/env bash\nexec {shlex.quote(guard.path)} -L {shlex.quote(socket)} "$@"\n', encoding="utf-8"
        )
        (shim / "tmux").chmod(0o755)
        env = {
            k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "PGAI_DASHBOARD_CADENCE_FORCE_STATE")
        }
        env.update(
            PATH=f"{shim}{os.pathsep}{env.get('PATH', '')}",
            PGAI_AGENT_KANBAN_ROOT_PATH=str(root),
            PGAI_AGENT_KANBAN_TEMP_DIR=str(root / "tmp"),
            TERM="xterm-256color",
        )
        session = f"vis-{uuid.uuid4().hex[:6]}"
        fx = Fixture(guard.path, socket, session, tmp_path, env)
        # The server inherits this environment (PATH with the shim, the
        # sandboxed roots), as create.sh's server does.
        subprocess.run(
            [guard.path, "-L", socket, "new-session", "-d", "-s", session, "-n", "winA", "-x", "120", "-y", "30"],
            env=env,
            check=True,
            timeout=15,
        )
        assert fx.run("new-window", "-t", session, "-n", "winB").returncode == 0

        armed_dir = _bash(
            env,
            f"source {shlex.quote(str(_READINESS_LIB))}; "
            f"dashboard_pane_armed_dir {shlex.quote(str(root))} {shlex.quote(session)}",
        ).strip()
        for window in ("winA", "winB"):
            renderer = f"echo render >> {shlex.quote(str(fx.counter(window)))}; date +%s.%N"
            inner = (
                f"{shlex.quote(str(_CADENCE_LOOP))} --interval {_INTERVAL} --jitter-bound 0 -- "
                f"bash -c {shlex.quote(renderer)}"
            )
            wrapped = _bash(
                env,
                f"source {shlex.quote(str(_READINESS_LIB))}; "
                f"dashboard_pane_wrap_cmd {shlex.quote(armed_dir)} {window}.0 {shlex.quote(inner)}",
            )
            assert fx.run("send-keys", "-t", f"{session}:{window}.0", wrapped, "Enter").returncode == 0
        for window in ("winA", "winB"):
            _wait_until(lambda w=window: fx.renders(w) >= 1, f"the arrival render of {window}")
        _wait_until(lambda: all(_loop_pid(fx, w) for w in ("winA", "winB")), "both loops to register")
        _bash(
            env,
            f"source {shlex.quote(str(_HOOK_LIB))}; dashboard_install_activation_hook "
            f"{shlex.quote(str(root))} {shlex.quote(session)} {shlex.quote(str(_DASHBOARD))}",
        )
        yield fx
    finally:
        teardown_private_tmux(guard, socket)


def _pane_id(fx: Fixture, window: str) -> str:
    return fx.run("display-message", "-p", "-t", f"{fx.session}:{window}.0", "#{pane_id}").stdout.strip()


def _loop_pid(fx: Fixture, window: str) -> int | None:
    registry = _bash(
        fx.env,
        f"source {shlex.quote(str(_CADENCE_LIB))}; "
        f"dashboard_cadence_loop_registry_path {shlex.quote(_pane_id(fx, window))}",
    ).strip()
    try:
        text = pathlib.Path(registry).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def _children(pid: int) -> list[tuple[int, str]]:
    out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
    result = []
    for child in out:
        with contextlib.suppress(OSError):
            cmd = pathlib.Path(f"/proc/{child}/cmdline").read_bytes().replace(b"\0", b" ").decode().strip()
            result.append((int(child), cmd))
    return result


def _pending_wait_seconds(fx: Fixture, window: str) -> str | None:
    """The argument of the `sleep` the window's loop is waiting on, or None
    when it is not waiting (e.g. mid-render)."""
    pid = _loop_pid(fx, window)
    if pid is None:
        return None
    for _, cmd in _children(pid):
        parts = cmd.split()
        if parts and parts[0].endswith("sleep") and len(parts) == 2:
            return parts[1]
    return None


@contextlib.contextmanager
def _attached(fx: Fixture, size: tuple[int, int] | None = None) -> Iterator[None]:
    """A tmux client attached to the fixture's session on a pseudo-terminal
    of *size* (columns, rows) when given, else the pty's default."""
    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - child process
        os.environ["TERM"] = "xterm-256color"
        if size is not None:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", size[1], size[0], 0, 0))
        os.execv(fx.tmux, [fx.tmux, "-L", fx.socket, "attach-session", "-t", fx.session])
    stop = threading.Event()

    def _drain() -> None:
        while not stop.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 0.1)
                if ready and not os.read(fd, 65536):
                    return
            except OSError:
                return

    drainer = threading.Thread(target=_drain, daemon=True)
    drainer.start()
    try:
        _wait_until(
            lambda: fx.run("display-message", "-p", "-t", fx.session, "#{session_attached}").stdout.strip()
            not in ("", "0"),
            "a client to attach",
        )
        yield
    finally:
        fx.run("detach-client", "-s", fx.session)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, 0)
        stop.set()
        drainer.join(timeout=5)
        with contextlib.suppress(OSError):
            os.close(fd)


def test_detached_dashboard_renders_nothing_after_its_arrival_renders(dashboard: Fixture) -> None:
    fx = dashboard
    # Three full visible intervals: a pane that still rendered while
    # detached would have rendered at least twice more by now.
    time.sleep(_INTERVAL * 3)
    assert fx.renders("winA") == 1, "a hidden window rendered after its arrival render"
    assert fx.renders("winB") == 1, "the window tmux marks active rendered while nobody was attached"
    assert _pending_wait_seconds(fx, "winA") == str(_HIDDEN_INTERVAL)
    assert _pending_wait_seconds(fx, "winB") == str(_HIDDEN_INTERVAL)


def test_attach_renders_the_active_window_and_a_switch_moves_rendering_with_it(dashboard: Fixture) -> None:
    fx = dashboard
    with _attached(fx):
        latency = _wait_until(lambda: fx.renders("winB") >= 2, "the active window to render after attach")
        assert latency <= _INTERVAL, f"the active window took {latency:.2f}s to render after attach"
        _wait_until(lambda: fx.renders("winB") >= 3, "the active window's next cadence render")
        assert fx.renders("winA") == 1, "a hidden window rendered while another window was active"

        assert fx.run("select-window", "-t", f"{fx.session}:winA").returncode == 0
        departed_at_switch = fx.renders("winB")
        latency = _wait_until(lambda: fx.renders("winA") >= 2, "the arriving window to render")
        assert latency <= _INTERVAL, f"the arriving window took {latency:.2f}s to render"

        # The departed window's loop notices at its next tick and suspends:
        # its pending wait becomes the hidden re-check, with no renderer.
        _wait_until(
            lambda: _pending_wait_seconds(fx, "winB") == str(_HIDDEN_INTERVAL), "the departed window's loop to suspend"
        )
        settled = fx.renders("winB")
        assert settled <= departed_at_switch + 1, "the departed window kept rendering after the switch"
        time.sleep(_INTERVAL * 2)
        assert fx.renders("winB") == settled, "the departed window rendered while hidden"
        assert fx.renders("winA") >= 3, "the visible window stopped refreshing"

    # Detached again: everything suspends.
    _wait_until(
        lambda: _pending_wait_seconds(fx, "winA") == str(_HIDDEN_INTERVAL),
        "the last visible window to suspend after detach",
    )
    after_detach = fx.renders("winA")
    time.sleep(_INTERVAL * 2)
    assert fx.renders("winA") == after_detach


# ---------------------------------------------------------------------------
# CPU cost of a full dashboard on reproduction-size cron logs
# ---------------------------------------------------------------------------

_CRON_AGENTS = ("pm", "coder", "writer", "tester", "cm")

# Each cron log: several hundred thousand prior-day wake lines, then a day
# of today's wakes several times the event band's read bound -- about
# 28 MB per log, the size of the logs that made the event band's loop spend
# a whole core.
_CRON_LOG_PRIOR_DAY_LINES = 300_000
_CRON_LOG_TODAY_LINES = 60_000

# The measurement window, and the share of one core the dashboard's
# processes may use over it.
_MEASURE_SECONDS = 30.0
_DETACHED_SHARE_BOUND = 0.05
_HIDDEN_WINDOWS_SHARE_BOUND = 0.02
_ACTIVE_WINDOW_SHARE_BOUND = 0.20

# The windows the attached client looks at, in turn: the one create.sh
# selects last, which an operator sees on attach (it streams the cron
# logs), and the one whose bands read the cron logs on every tick.
_ACTIVE_WINDOWS = ("main", "schedule")

# The size create.sh builds the session at; the attached client's terminal
# matches it, so attaching starts no resize.
_CLIENT_SIZE = (220, 50)

# Every process the dashboard starts inherits this variable (the tmux
# server takes create.sh's environment, the panes the server's): it is how
# the measurement finds the dashboard's processes, and how teardown reaps
# the ones create.sh starts outside tmux.
_SOCKET_MARKER_ENV = "PGAI_TEST_DASHBOARD_SOCKET"

# create.sh's all-armed handshake refuses when no pane arms for this long;
# set far above a contended build, so only a pane that never arms trips it.
_ARM_STALL_BACKSTOP_SECONDS = 600

_CREATE_SH = _DASHBOARD / "create.sh"
_CLOCK_TICKS = os.sysconf("SC_CLK_TCK")

# How many of the costliest panes a failure message lists.
_REPORTED_PANES = 12


def _write_reproduction_cron_logs(folder: pathlib.Path) -> None:
    """Five cron logs the size of a live host's after several days of
    wakes: _CRON_LOG_PRIOR_DAY_LINES prior-day lines, then
    _CRON_LOG_TODAY_LINES of today's from midnight, one a second. Every
    twenty lines a firing closes as a real wake's does (its project's
    "done: completed=..." line, then "done: iterated ..."); between those,
    today's lines mix boilerplate with the signal lines the event band
    shows (task transitions, finished tasks, sweep-census skips, a
    dual-channel error block)."""
    prior_anchor = local_at(days_ago=1, hour=0)
    today_anchor = local_at(0, 0, 0, 0)
    prior_stamps = [
        shift(prior_anchor, seconds=i // 4).isoformat(timespec="seconds") for i in range(_CRON_LOG_PRIOR_DAY_LINES)
    ]
    today_stamps = [shift(today_anchor, seconds=k).isoformat(timespec="seconds") for k in range(_CRON_LOG_TODAY_LINES)]
    for agent in _CRON_AGENTS:
        closing = (
            f"wake({agent}): project project-a: done: completed=0 project_elapsed=7s batch_elapsed=8s "
            f'reason="no more BACKLOG tasks in {agent} queue"\n'
        )
        with (folder / f"cron-{agent}.log").open("w", encoding="utf-8") as log:
            for i, stamp in enumerate(prior_stamps):
                if i % 20 == 18:
                    log.write(f"[{stamp}] {closing}")
                elif i % 20 == 19:
                    log.write(f"[{stamp}] wake({agent}): done: iterated 1 project(s), total elapsed=8s\n")
                else:
                    log.write(f"[{stamp}] wake({agent}): no WAITING tasks to re-check (pass {i})\n")
            for k, stamp in enumerate(today_stamps):
                slot = k % 20
                if slot == 3:
                    log.write(f"[{stamp}] wake({agent}): task {agent.upper()}-{k:05d}: transitioned to WORKING [A]\n")
                elif slot == 9:
                    log.write(f"[{stamp}] wake({agent}): finished task {agent.upper()}-{k:05d} with state DONE\n")
                elif slot == 13:
                    log.write(
                        f"[{stamp}] wake({agent}): sweep-census: skipped — "
                        f"/p/req/v3.{(k // 20) % 7}-bundle.md: finalize=tag — not report\n"
                    )
                elif slot == 15 and k % 500 == 15:
                    log.write(f"[{stamp}] wake({agent}): gate refused CODER-{k:05d}\n")
                    log.write(f"error:   gate.refusal.example-{k}\n")
                    log.write(f"message: the gate refused probe {k}\n")
                    log.write("remedy:  bash scripts/example.sh --project pgai-agent-kanban\n")
                elif slot == 18:
                    log.write(f"[{stamp}] {closing}")
                elif slot == 19:
                    log.write(f"[{stamp}] wake({agent}): done: iterated 1 project(s), total elapsed=8s\n")
                else:
                    log.write(f"[{stamp}] wake({agent}): re-checking BLOCKED tasks for cleared blockers...\n")


@pytest.fixture(scope="module")
def reproduction_cron_logs(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """The reproduction-size cron logs (_write_reproduction_cron_logs),
    built once per module; each dashboard links them into its own root."""
    folder = tmp_path_factory.mktemp("cron-logs")
    _write_reproduction_cron_logs(folder)
    return folder


class _ProcessCost(NamedTuple):
    start: str  # kernel start time: a recycled pid is a different process
    ppid: int
    ticks: int  # own CPU plus that of the children it has reaped
    cmd: str


def _dashboard_processes(fx: Fixture) -> dict[int, _ProcessCost]:
    """Every live process the dashboard started (it carries the socket
    marker), with the CPU it and its reaped children have used."""
    found: dict[int, _ProcessCost] = {}
    for pid, cmd in processes_carrying_env(_SOCKET_MARKER_ENV, fx.socket):
        fields = proc_stat_fields(pid)
        if fields is not None:
            found[pid] = _ProcessCost(fields[19], int(fields[1]), sum(int(v) for v in fields[11:15]), cmd)
    return found


def _create_full_dashboard(fx: Fixture) -> str:
    """Run create.sh to completion against the fixture's root and session;
    return its output. It ends by attaching, which fails without a
    terminal once the session is built, armed and hooked."""
    log_path = fx.root / f"create-{fx.session}.log"
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            ["bash", str(_CREATE_SH), "--kanban-root", fx.env["PGAI_AGENT_KANBAN_ROOT_PATH"], "--session", fx.session],
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=fx.env,
        )
        try:
            # Progress: create.sh's own CPU (with the tmux commands it has
            # reaped), the panes it has built and the output it has written.
            wait_while_progressing(
                lambda: proc.poll() is not None,
                lambda: (
                    proc_cpu_ticks(proc.pid),
                    len(fx.run("list-panes", "-a", "-F", "#{pane_id}").stdout.split()),
                    log_path.stat().st_size,
                ),
                what="create.sh building the full dashboard",
            )
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return log_path.read_text(encoding="utf-8", errors="replace")


def _session_panes(fx: Fixture) -> list[tuple[str, int, str, bool]]:
    """(pane id, pane pid, "<window>.<pane index>", window active) for every
    pane of the session."""
    listed = fx.run(
        "list-panes",
        "-s",
        "-t",
        fx.session,
        "-F",
        "#{pane_id}\t#{pane_pid}\t#{window_name}.#{pane_index}\t#{window_active}",
    )
    assert listed.returncode == 0, listed.stderr
    panes = []
    for line in listed.stdout.splitlines():
        pane_id, pid, label, active = line.split("\t")
        panes.append((pane_id, int(pid), label, active == "1"))
    return panes


def _loop_registry(fx: Fixture, pane_ids: list[str]) -> dict[str, pathlib.Path]:
    """{pane id: the file a cadence loop in that pane registers its pid in}."""
    script = f"source {shlex.quote(str(_CADENCE_LIB))}; for p in " + " ".join(shlex.quote(p) for p in pane_ids)
    script += '; do dashboard_cadence_loop_registry_path "$p"; done'
    paths = _bash(fx.env, script).split("\n")
    return {pane_id: pathlib.Path(path) for pane_id, path in zip(pane_ids, paths, strict=False)}


def _owning_pane(pid: int, procs: dict[int, _ProcessCost], pane_pids: dict[int, str]) -> str | None:
    seen = set()
    while pid not in pane_pids:
        if pid in seen or pid not in procs:
            return None
        seen.add(pid)
        pid = procs[pid].ppid
    return pane_pids[pid]


def _waiting_loop_sleeps(
    fx: Fixture, registry: dict[str, pathlib.Path], panes: list[str]
) -> tuple[dict[str, int | None], int]:
    """{pane id: pid of the interval sleep its cadence loop is waiting in,
    or None while the loop is not waiting (mid-render, or not registered
    yet)} for the panes in *panes* that run a cadence loop, and the CPU
    ticks those panes' processes have used so far."""
    procs = _dashboard_processes(fx)
    pane_pids = {pid: pane_id for pane_id, pid, _label, _active in _session_panes(fx) if pane_id in panes}
    ticks = sum(p.ticks for pid, p in procs.items() if _owning_pane(pid, procs, pane_pids) is not None)
    sleeps: dict[str, int | None] = {}
    for pane_id in panes:
        try:
            text = registry[pane_id].read_text(encoding="utf-8").strip()
        except OSError:
            sleeps[pane_id] = None
            continue
        loop = int(text) if text.isdigit() else None
        sleeps[pane_id] = next(
            (pid for pid, p in procs.items() if p.ppid == loop and p.cmd.split(" ")[0].endswith("sleep")), None
        )
    return sleeps, ticks


def _cadence_panes(fx: Fixture) -> list[str]:
    """Pane ids whose processes include a cadence loop."""
    procs = _dashboard_processes(fx)
    panes = _session_panes(fx)
    pane_pids = {pid: pane_id for pane_id, pid, _label, _active in panes}
    return sorted(
        {
            owner
            for pid, p in procs.items()
            if "cadence-loop.sh" in p.cmd and (owner := _owning_pane(pid, procs, pane_pids)) is not None
        }
    )


def _wait_for_loops_to_wait(
    fx: Fixture, panes: list[str], what: str, previous: dict[str, int | None] | None = None
) -> dict[str, int | None]:
    """Wait until every cadence loop in *panes* is waiting in an interval
    sleep -- a new one when *previous* names the sleep it was in before --
    so the renders it was doing are over; return the sleeps. Progress is
    those loops' sleeps and their panes' CPU, so a loop that is never woken
    fails the wait as stalled, naming its pane."""
    registry = _loop_registry(fx, panes)
    state: dict[str, tuple[dict[str, int | None], int]] = {}

    def _done() -> bool:
        state["now"] = _waiting_loop_sleeps(fx, registry, panes)
        return all(
            sleep is not None and (previous is None or sleep != previous.get(pane_id))
            for pane_id, sleep in state["now"][0].items()
        )

    wait_while_progressing(_done, lambda: state.get("now"), what=what)
    return state["now"][0]


class _Measurement(NamedTuple):
    seconds: float
    by_label: dict[str, float]  # "<window>.<pane>" (or a non-pane group) -> CPU seconds
    command: dict[str, str]  # label -> what the pane runs (a cadence loop's renderer argv)
    active: frozenset[str]  # labels of the active window's panes
    processes: int  # dashboard processes alive at the end of the window


def _measure_cpu(fx: Fixture, seconds: float) -> _Measurement:
    """The CPU each pane's processes use over *seconds*, read from /proc:
    for every process alive at the end, the growth of its own and its
    reaped children's utime+stime (all of it for a process started in the
    window). A child that exits in the window counts once its parent reaps
    it; one alive at the start counts whole, so the figure errs high.
    The tmux server and processes outside every pane are grouped apart."""
    panes = _session_panes(fx)
    pane_pids = {pid: label for _pane_id, pid, label, _active in panes}
    active = frozenset(label for _pane_id, _pid, label, is_active in panes if is_active)
    server = fx.run("display-message", "-p", "#{pid}").stdout.strip()
    before = _dashboard_processes(fx)
    started = time.monotonic()
    time.sleep(seconds)
    after = _dashboard_processes(fx)
    elapsed = time.monotonic() - started

    by_label: dict[str, float] = {}
    command: dict[str, str] = {}
    for pid, p in sorted(after.items()):
        label = _owning_pane(pid, after, pane_pids)
        if label is None:
            label = "(tmux server)" if str(pid) == server else "(outside the panes)"
        if label not in command or ("cadence-loop.sh" in p.cmd and " -- " in p.cmd):
            command[label] = p.cmd.split(" -- ", 1)[-1].replace(f"{_DASHBOARD}/", "")
        prior = before.get(pid)
        ticks = p.ticks - (prior.ticks if prior is not None and prior.start == p.start else 0)
        if ticks > 0:
            by_label[label] = by_label.get(label, 0.0) + ticks / _CLOCK_TICKS
    return _Measurement(elapsed, by_label, command, active, len(after))


def _cost_report(m: _Measurement, labels: set[str] | frozenset[str], heading: str) -> str:
    """*heading*, then the costliest of *labels* with their CPU seconds and
    what each runs."""
    ranked = sorted(((m.by_label.get(label, 0.0), label) for label in labels), reverse=True)
    lines = [heading]
    for cpu, label in ranked[:_REPORTED_PANES]:
        if cpu <= 0:
            break
        lines.append(f"  {label:<24} {cpu:6.2f}s CPU  {m.command.get(label, '')[:120]}")
    return "\n".join(lines)


@pytest.fixture
def full_dashboard(tmp_path: pathlib.Path, reproduction_cron_logs: pathlib.Path) -> Iterator[Fixture]:
    """The real dashboard -- every window create.sh builds -- on a private
    tmux socket, over the redraw harness's two-project kanban root (its
    board content, dev trees and cron roster, so every pane renders real
    content) holding the reproduction-size cron logs; left detached once
    every cadence loop has done its arrival render and is waiting.
    Teardown stops the server and reaps every process that carries the
    socket marker."""
    require_procfs("dashboard idle CPU")
    guard = try_resolve_binary("tmux")
    socket = f"pgai-cpu-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    try:
        if not guard.resolved:
            narrate_binary_skip("tmux", label="dashboard-idle-cpu")
        board = build_redraw_fixture(tmp_path)
        root = board.kanban_root
        (root / "logs").mkdir(parents=True, exist_ok=True)
        for log in reproduction_cron_logs.iterdir():
            (root / "logs" / log.name).unlink(missing_ok=True)
            try:
                os.link(log, root / "logs" / log.name)
            except OSError:
                shutil.copyfile(log, root / "logs" / log.name)
        # Only tmux is shimmed: the harness's own bin folder (counting
        # shims, a refusing tmux) stays off PATH, so no python3 or git start
        # pays for a wrapper.
        shim = tmp_path / "bin"
        shim.mkdir()
        (shim / "tmux").write_text(
            f'#!/usr/bin/env bash\nexec {shlex.quote(guard.path)} -L {shlex.quote(socket)} "$@"\n', encoding="utf-8"
        )
        (shim / "tmux").chmod(0o755)
        extra = {
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(board.new_temp_root()),
            "PGAI_CRONTAB_CMD": str(board.crontab_cmd),
            "PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS": str(_ARM_STALL_BACKSTOP_SECONDS),
            "TERM": "xterm-256color",
            _SOCKET_MARKER_ENV: socket,
        }
        if os.environ.get("TMUX_TMPDIR"):
            # Fixture.run and the attached client reach the server through
            # this process's TMUX_TMPDIR; create.sh must start it there too.
            extra["TMUX_TMPDIR"] = os.environ["TMUX_TMPDIR"]
        env = build_scrubbed_env(home_dir=board.home, extra_path_dirs=[shim], extra_env=extra)
        fx = Fixture(guard.path, socket, f"cpu-{uuid.uuid4().hex[:6]}", tmp_path, env)
        # The server starts first, from the same environment without the
        # shim, and stays up with no session. Its panes take that PATH and
        # reach it through the TMUX variable tmux gives them, as on a real
        # host, so no pane's tmux call pays for a wrapper; create.sh and the
        # status loop it starts outside tmux reach it through the shim.
        subprocess.run(
            [guard.path, "-L", socket, "start-server", ";", "set-option", "-g", "exit-empty", "off"],
            env=build_scrubbed_env(home_dir=board.home, extra_env=extra),
            check=True,
            timeout=15,
        )

        output = _create_full_dashboard(fx)
        assert fx.run("has-session", "-t", f"={fx.session}").returncode == 0, f"create.sh built no session:\n{output}"
        assert "dashboard_create.pane_arm_timeout" not in output, output
        _wait_for_loops_to_wait(fx, _cadence_panes(fx), "every cadence loop to finish its arrival render")
        yield fx
    finally:

        def _stop(path: str) -> None:
            try:
                subprocess.run([path, "-L", socket, "kill-server"], capture_output=True, timeout=10)
            finally:
                reap_processes_carrying_env(_SOCKET_MARKER_ENV, socket)

        teardown_private_tmux(guard, socket, kill=_stop)


def test_detached_full_dashboard_uses_under_five_percent_of_a_core(full_dashboard: Fixture) -> None:
    """With nobody attached, every pane is hidden: after the arrival
    renders, the whole dashboard -- panes, tmux server, the status loop
    create.sh starts beside it -- stays under _DETACHED_SHARE_BOUND of one
    core over the measurement window."""
    fx = full_dashboard
    m = _measure_cpu(fx, _MEASURE_SECONDS)
    total = sum(m.by_label.values())
    share = total / m.seconds
    report = _cost_report(
        m,
        set(m.by_label),
        f"detached dashboard, {m.processes} processes: {total:.2f}s CPU over {m.seconds:.1f}s = "
        f"{share:.1%} of one core (bound {_DETACHED_SHARE_BOUND:.0%}); costliest:",
    )
    print(report)
    assert share < _DETACHED_SHARE_BOUND, report


def _assert_window_costs(fx: Fixture, m: _Measurement, window: str) -> None:
    """The panes outside *window* together under _HIDDEN_WINDOWS_SHARE_BOUND
    of one core, and *window*'s own under _ACTIVE_WINDOW_SHARE_BOUND."""
    pane_labels = {label for _pane_id, _pid, label, _active in _session_panes(fx)}
    hidden = pane_labels - m.active
    hidden_cpu = sum(m.by_label.get(label, 0.0) for label in hidden)
    active_cpu = sum(m.by_label.get(label, 0.0) for label in m.active)
    hidden_report = _cost_report(
        m,
        hidden,
        f"{window} active, every other window: {hidden_cpu:.2f}s CPU over {m.seconds:.1f}s = "
        f"{hidden_cpu / m.seconds:.1%} of one core (bound {_HIDDEN_WINDOWS_SHARE_BOUND:.0%}); costliest panes:",
    )
    active_report = _cost_report(
        m,
        m.active,
        f"{window} active, its own panes: {active_cpu:.2f}s CPU over {m.seconds:.1f}s = "
        f"{active_cpu / m.seconds:.1%} of one core (bound {_ACTIVE_WINDOW_SHARE_BOUND:.0%}); costliest panes:",
    )
    other = _cost_report(m, set(m.by_label) - pane_labels, "outside the panes (not bounded):")
    print(f"{hidden_report}\n{active_report}\n{other}")
    assert hidden_cpu / m.seconds < _HIDDEN_WINDOWS_SHARE_BOUND, hidden_report
    assert active_cpu / m.seconds < _ACTIVE_WINDOW_SHARE_BOUND, active_report


def test_attached_full_dashboard_spends_its_cpu_on_the_active_window(full_dashboard: Fixture) -> None:
    """With a client attached, for each of _ACTIVE_WINDOWS in turn: once
    that window's loops have done the render its activation wakes them for,
    the panes of every other window together stay under
    _HIDDEN_WINDOWS_SHARE_BOUND of one core and the active window's panes
    under _ACTIVE_WINDOW_SHARE_BOUND over the measurement window."""
    fx = full_dashboard
    cadence = _cadence_panes(fx)
    with contextlib.ExitStack() as client:
        for window in _ACTIVE_WINDOWS:
            in_window = {pane_id for pane_id, _pid, label, _act in _session_panes(fx) if label.split(".")[0] == window}
            loops = [pane_id for pane_id in cadence if pane_id in in_window]
            waiting = _wait_for_loops_to_wait(fx, loops, f"the {window} window's loops to wait")
            if window == _ACTIVE_WINDOWS[0]:
                # create.sh left this window active; attaching is what wakes it.
                client.enter_context(_attached(fx, size=_CLIENT_SIZE))
            else:
                assert fx.run("select-window", "-t", f"{fx.session}:{window}").returncode == 0
            _wait_for_loops_to_wait(fx, loops, f"the {window} window's activation renders", previous=waiting)
            m = _measure_cpu(fx, _MEASURE_SECONDS)
            assert {label.split(".")[0] for label in m.active} == {window}, sorted(m.active)
            _assert_window_costs(fx, m, window)


# ---------------------------------------------------------------------------
# --stream panes (no tmux: the file-backed FORCE_STATE override)
# ---------------------------------------------------------------------------


def _proc_state(pid: int) -> str:
    try:
        return pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[0]
    except OSError:
        return "gone"


def _group_members(pgid: int) -> list[int]:
    members = []
    for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError, IndexError, ValueError):
            fields = stat.read_text().rsplit(") ", 1)[1].split()
            if int(fields[2]) == pgid:
                members.append(int(stat.parent.name))
    return members


def _stream_pid(loop_pid: int) -> int | None:
    """The loop's stream: the one direct child that leads its own process
    group. The loop starts its renderer under setsid, so the stream is a
    group leader; every other child -- a command substitution, a visibility
    probe, the interval sleep -- stays in the loop's group, whatever its
    command line carries."""
    for pid, _cmd in _children(loop_pid):
        with contextlib.suppress(OSError):
            if os.getpgid(pid) == pid:
                return pid
    return None


def _end_stream_loop(proc: subprocess.Popen, stream: int | None) -> None:
    """End a --stream loop and everything it started, stopped or not.

    SIGTERM first, so the loop runs its stop trap, which continues and
    terminates the stream's process group. A trap never runs on SIGKILL, and
    a group-kill of the loop's own group never reaches the stream, which
    leads a group of its own -- so whatever is still left afterwards in the
    loop's group or in the stream's group (<stream>, its pgid) is continued
    and then killed: a stopped process only dies once it is continued.
    Safe when the loop or the stream has already exited."""
    proc.send_signal(signal.SIGTERM)  # a no-op once the loop has been reaped
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)
    for pgid in (proc.pid, stream):
        if pgid is None:
            continue
        for sig in (signal.SIGCONT, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pgid, sig)
    proc.wait(timeout=10)


@contextlib.contextmanager
def _hidden_stream_loop(tmp_path: pathlib.Path) -> Iterator[tuple[subprocess.Popen, pathlib.Path, pathlib.Path]]:
    """A --stream cadence loop whose pane reads hidden, in its own session;
    yields (loop process, stream output file, visibility state file).

    On exit it ends the loop and its stream, then asserts that neither the
    loop's process group nor the stream's process group has a member left."""
    state = tmp_path / "state"
    state.write_text("hidden\n", encoding="utf-8")
    out = tmp_path / "stream.out"
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    env.update(
        PGAI_DASHBOARD_CADENCE_FORCE_STATE=f"file:{state}",
        PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "t"),
        TERM="xterm-256color",
    )
    with out.open("wb") as sink:
        proc = subprocess.Popen(
            [
                "bash",
                str(_CADENCE_LOOP),
                "--stream",
                "--interval",
                "0.2",
                "--",
                "bash",
                "-c",
                "while :; do echo tick; sleep 0.05; done",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    try:
        yield proc, out, state
    finally:
        # The stream is found by walking the loop's children, so it can only
        # be found while the loop is still running.
        stream = _stream_pid(proc.pid) if proc.poll() is None else None
        _end_stream_loop(proc, stream)
        groups = {"loop": proc.pid, "stream": stream}
        # An ended process stays in its group until it is reaped (the stream
        # by init, once its loop has gone), so wait for the groups to empty.
        _wait_until(
            lambda: not any(_group_members(g) for g in groups.values() if g is not None),
            "the loop's and the stream's process groups to have no member left",
            lambda: "\n".join(
                f"{name} group {g}: members {[(m, _proc_state(m)) for m in _group_members(g)]}"
                for name, g in groups.items()
                if g is not None
            ),
        )


def test_stream_selector_returns_only_the_stream_during_loop_start_up(tmp_path: pathlib.Path) -> None:
    """Sampled through the loop's start-up, when its short-lived subshells
    carry the same command line as the stream, the selector only ever
    returns the stream: every pid it returned ends stopped (state T) once
    the hidden stream is paused."""
    returned: set[int] = set()
    with _hidden_stream_loop(tmp_path) as (proc, _out, _state):
        sample_until = time.monotonic() + 2.0
        while time.monotonic() < sample_until:
            pid = _stream_pid(proc.pid)
            if pid is not None:
                returned.add(pid)
            time.sleep(0.005)
        assert returned, "the stream never started during the sampled start-up"
        for pid in returned:
            _wait_until(
                lambda p=pid: _proc_state(p) == "T",
                f"selected pid {pid} to be the stopped stream",
                lambda p=pid: f"state of {p}: {_proc_state(p)}; returned pids: {sorted(returned)}",
            )
        assert len(returned) == 1, f"the selector returned more than one pid: {sorted(returned)}"


def test_stream_pane_is_stopped_while_hidden_and_continued_when_visible(tmp_path: pathlib.Path) -> None:
    with _hidden_stream_loop(tmp_path) as (proc, out, state):
        _wait_until(lambda: _stream_pid(proc.pid) is not None, "the stream to start")
        stream = _stream_pid(proc.pid)
        assert stream is not None
        _wait_until(lambda: _proc_state(stream) == "T", "the hidden stream to be stopped")
        size = out.stat().st_size
        time.sleep(0.5)
        assert out.stat().st_size == size, "a stopped stream kept writing"
        assert os.getpgid(stream) == stream, "the stream runs in its own process group"

        state.write_text("active\n", encoding="utf-8")
        os.kill(proc.pid, signal.SIGUSR1)
        _wait_until(lambda: _proc_state(stream) != "T", "the visible stream to continue")
        _wait_until(lambda: out.stat().st_size > size, "the continued stream to write")

        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
        _wait_until(lambda: not _group_members(stream), "the stream group to end with its loop")


# ---------------------------------------------------------------------------
# Loop registration and wake
# ---------------------------------------------------------------------------


def test_registered_loop_is_woken_and_unregisters_on_exit(tmp_path: pathlib.Path) -> None:
    state = tmp_path / "state"
    state.write_text("hidden\n", encoding="utf-8")
    counter = tmp_path / "renders"
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    env.update(
        PGAI_DASHBOARD_CADENCE_FORCE_STATE=f"file:{state}",
        PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "t"),
        TMUX_PANE="%4242",
        TERM="xterm-256color",
    )
    registry = pathlib.Path(
        _bash(env, f"source {shlex.quote(str(_CADENCE_LIB))}; " "dashboard_cadence_loop_registry_path %4242").strip()
    )
    # The pane preamble ignores the pane signal before the loop starts, as
    # it does in a real pane: the loop must still be wakeable.
    script = (
        f"trap '' USR1; exec bash {shlex.quote(str(_CADENCE_LOOP))} --interval 60 --jitter-bound 0 -- "
        f"bash -c {shlex.quote(f'echo r >> {counter}')}"
    )
    proc = subprocess.Popen(
        ["bash", "-c", script],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _wait_until(
            lambda: registry.exists() and registry.read_text().strip() == str(proc.pid), "the loop to register its pid"
        )
        _wait_until(lambda: counter.exists(), "the arrival render")
        state.write_text("active\n", encoding="utf-8")
        _bash(env, f"source {shlex.quote(str(_CADENCE_LIB))}; dashboard_cadence_wake_loop %4242")
        _wait_until(lambda: len(counter.read_text().splitlines()) >= 2, "a render after the wake")
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
        assert not registry.exists(), "the registration must be removed when the loop exits"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


def test_stale_registration_never_signals_an_unrelated_process(tmp_path: pathlib.Path) -> None:
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "t")
    bystander = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        registry = pathlib.Path(
            _bash(env, f"source {shlex.quote(str(_CADENCE_LIB))}; " "dashboard_cadence_loop_registry_path %77").strip()
        )
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(f"{bystander.pid}\n", encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", f"source {shlex.quote(str(_CADENCE_LIB))}; dashboard_cadence_wake_loop %77"],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        assert result.returncode == 1
        time.sleep(0.3)
        assert bystander.poll() is None, "a stale registration signalled a process that is not a cadence loop"
    finally:
        bystander.kill()
        bystander.wait(timeout=10)
