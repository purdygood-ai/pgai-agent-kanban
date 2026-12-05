"""
test_dashboard_log_pane_timestamps.py
=====================================
The dashboard's merged log panes (team/scripts/dashboard/logs.sh and
debug-logs.sh) stamp every line with the time without starting a process
per line.

A hidden pane is stopped and resumed when shown, and ``tail -F`` then
replays the whole backlog through the pane's awk program at once; a
``date`` fork per line turns a day's backlog into tens of thousands of
processes on a CPU-capped host. The awk program now reads the time from
awk's own ``strftime()``, or -- in an awk without it -- runs ``date`` at
most once per second.

Each case runs the real script end to end in a sandbox root, with shims
ahead of the standard toolchain on PATH:
  * ``tail`` prints one ``==> <path> <==`` header naming a real log path the
    script passed it, then 2,000 lines, and exits (standing in for a resumed
    ``tail -F`` replaying its backlog);
  * ``date`` counts each ``+%H:%M:%S`` call, then runs the real ``date``;
  * ``sleep`` returns at once (the scripts pause after the stream ends);
  * for the fallback case, ``awk`` is gawk in ``--posix`` mode, which has no
    ``strftime()``.

Asserted for each pane and each awk: at most a handful of ``date`` calls
for 2,000 lines, every line tagged, and the tag formats unchanged --
``[agent HH:MM:SS]`` for logs.sh and single-project debug-logs.sh,
``[project/agent HH:MM:SS]`` for debug-logs.sh with two verbose projects.

Also: logs.sh follows the cleanup jobs' and the OVERWATCH sweep's logs
under the names the cron templates write them to -- ``cron-cleanup.log``
tagged ``cleanup``, ``cron-cleanup-logs.log`` tagged ``cleanup-logs`` and
``cron-overwatch-sweep.log`` tagged ``overwatch-sweep`` -- in the stream
and in ``--stdout`` mode, where the other seven logs print as before.

Also: a stream stopped and continued (as a hidden pane is) prints one mark
naming the hidden span ahead of the lines replayed on resume, and a line
appended after the resume carries the current time; a pane left quiet for
longer than the mark's gap, but never stopped, shows no mark. These run the
real ``tail -F`` on a pseudo-terminal (the pane's own kind of output, which
awk writes line by line), stopping the script's process group.

Also: logs.sh renders a role's cron log whose minutes hold only wake-batch.sh
firing lines (a firing that started no batch) with no file under logs/agents,
in ``--stdout`` mode and in the stream, a firing line appended later included.

Also: debug-logs.sh with no readable project registry reports the registry
error on stderr and, in its placeholder, names the registry instead of the
verbose-mode hint; ``--stdout`` exits 1 after the error.

Also: debug-logs.sh started while no project has verbose mode on shows its
placeholder, re-reads the setting after each wait and starts the tagged
stream once a project's ``[debug] verbose_mode`` turns true (here the
``sleep`` shim turns it on during the first wait, and stops the script
after a few waits so a pane that never notices fails fast).
"""

from __future__ import annotations

import os
import pathlib
import pty
import re
import shutil
import signal
import subprocess
import threading
import time

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LOGS_SH = _TEAM_DIR / "scripts" / "dashboard" / "logs.sh"
_DEBUG_LOGS_SH = _TEAM_DIR / "scripts" / "dashboard" / "debug-logs.sh"
_LINES = 2000
_MAX_DATE_CALLS = 5
_GAWK = shutil.which("gawk")
_DATE = shutil.which("date") or "/usr/bin/date"


def _shims(tmp_path: pathlib.Path, *, posix_awk: bool, extra: dict[str, str] | None = None) -> pathlib.Path:
    bin_dir = tmp_path / "shim-bin"
    bin_dir.mkdir()
    shims = {
        "tail": (
            "#!/usr/bin/env bash\n"
            'pick=""\n'
            'for a in "$@"; do case "$a" in *"/$PANE_TEST_PICK") pick="$a" ;; esac; done\n'
            "printf '==> %s <==\\n' \"$pick\"\n"
            f"seq -f 'line %g' {_LINES}\n"
        ),
        "date": (
            "#!/usr/bin/env bash\n"
            'case " $* " in *"+%H:%M:%S"*) echo call >> "$PANE_TEST_DATE_COUNT" ;; esac\n'
            f'exec {_DATE} "$@"\n'
        ),
        "sleep": "#!/usr/bin/env bash\nexit 0\n",
    }
    if posix_awk:
        shims["awk"] = f'#!/usr/bin/env bash\nexec {_GAWK} --posix "$@"\n'
    shims.update(extra or {})
    for name, body in shims.items():
        path = bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    return bin_dir


def _root(tmp_path: pathlib.Path, verbose_projects: tuple[str, ...]) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "logs").mkdir(parents=True)
    (root / "tmp").mkdir()
    registry = ""
    for priority, name in enumerate(verbose_projects, start=1):
        registry += f"[project:{name}]\npriority = {priority}\n\n"
        project = root / "projects" / name
        (project / "logs" / "debug").mkdir(parents=True)
        (project / "project.cfg").write_text(
            f"[project]\nproject_name = {name}\n\n[debug]\nverbose_mode = true\n", encoding="utf-8"
        )
    (root / "projects.cfg").write_text(registry, encoding="utf-8")
    return root


def _run_pane(
    tmp_path: pathlib.Path,
    script: pathlib.Path,
    root: pathlib.Path,
    pick: str,
    *,
    posix_awk: bool,
    extra_shims: dict[str, str] | None = None,
):
    count_file = tmp_path / "date-calls"
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=[_shims(tmp_path, posix_awk=posix_awk, extra=extra_shims)],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            "NO_COLOR": "1",
            "TERM": "dumb",
            "PANE_TEST_PICK": pick,
            "PANE_TEST_DATE_COUNT": str(count_file),
        },
    )
    result = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=120,
        stdin=subprocess.DEVNULL,
    )
    calls = len(count_file.read_text(encoding="utf-8").splitlines()) if count_file.exists() else 0
    return result, calls


_AWKS = [
    pytest.param(False, id="host-awk"),
    pytest.param(
        True,
        id="posix-awk-fallback",
        marks=pytest.mark.skipif(_GAWK is None, reason="gawk is needed to run an awk without strftime"),
    ),
]


def _assert_tagged(stdout: str, label: str) -> None:
    tag = re.compile(rf"^\[{re.escape(label)} \d\d:\d\d:\d\d\] line (\d+)$")
    tagged = [m for m in (tag.match(line) for line in stdout.splitlines()) if m]
    assert (
        len(tagged) == _LINES
    ), f"expected {_LINES} lines tagged [{label} HH:MM:SS]; got {len(tagged)}:\n{stdout[:600]}"
    assert [int(m.group(1)) for m in tagged[:3]] == [1, 2, 3]


@pytest.mark.parametrize("posix_awk", _AWKS)
def test_cron_log_pane_does_not_fork_date_per_line(tmp_path: pathlib.Path, posix_awk: bool) -> None:
    root = _root(tmp_path, ())

    result, calls = _run_pane(tmp_path, _LOGS_SH, root, "cron-coder.log", posix_awk=posix_awk)

    assert "log stream ended" in result.stdout, result.stderr
    assert calls <= _MAX_DATE_CALLS, f"{calls} date calls for {_LINES} lines"
    _assert_tagged(result.stdout, "coder")


@pytest.mark.parametrize(
    ("log_name", "label"),
    [
        ("cron-cleanup.log", "cleanup"),
        ("cron-cleanup-logs.log", "cleanup-logs"),
        ("cron-overwatch-sweep.log", "overwatch-sweep"),
    ],
)
def test_cron_log_pane_follows_the_cleanup_logs_cron_writes(tmp_path: pathlib.Path, log_name: str, label: str) -> None:
    root = _root(tmp_path, ())

    result, _calls = _run_pane(tmp_path, _LOGS_SH, root, log_name, posix_awk=False)

    assert "log stream ended" in result.stdout, result.stderr
    _assert_tagged(result.stdout, label)


@pytest.mark.parametrize("posix_awk", _AWKS)
def test_debug_log_pane_does_not_fork_date_per_line(tmp_path: pathlib.Path, posix_awk: bool) -> None:
    root = _root(tmp_path, ("alpha",))

    result, calls = _run_pane(tmp_path, _DEBUG_LOGS_SH, root, "alpha/logs/debug/coder.log", posix_awk=posix_awk)

    assert "debug log stream ended" in result.stdout, result.stderr
    assert calls <= _MAX_DATE_CALLS, f"{calls} date calls for {_LINES} lines"
    _assert_tagged(result.stdout, "coder")


@pytest.mark.parametrize("posix_awk", _AWKS)
def test_multi_project_debug_pane_keeps_the_project_agent_tag(tmp_path: pathlib.Path, posix_awk: bool) -> None:
    root = _root(tmp_path, ("alpha", "beta"))

    result, calls = _run_pane(tmp_path, _DEBUG_LOGS_SH, root, "beta/logs/debug/tester.log", posix_awk=posix_awk)

    assert calls <= _MAX_DATE_CALLS, f"{calls} date calls for {_LINES} lines"
    _assert_tagged(result.stdout, "beta/tester")


def test_debug_log_pane_starts_the_stream_when_verbose_mode_is_turned_on(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path, ("alpha",))
    cfg = root / "projects" / "alpha" / "project.cfg"
    enabled = cfg.read_text(encoding="utf-8")
    cfg.write_text(enabled.replace("verbose_mode = true", "verbose_mode = false"), encoding="utf-8")
    enabled_copy = tmp_path / "project.cfg.enabled"
    enabled_copy.write_text(enabled, encoding="utf-8")
    waits = tmp_path / "waits"
    shims = {
        "sleep": (
            "#!/usr/bin/env bash\n"
            f'echo wait >> "{waits}"\n'
            f'n=$(wc -l < "{waits}")\n'
            f'[ "$n" -eq 1 ] && cp "{enabled_copy}" "{cfg}"\n'
            '[ "$n" -gt 4 ] && kill -TERM "$PPID"\n'
            "exit 0\n"
        ),
        "clear": "#!/usr/bin/env bash\nexit 0\n",
    }

    result, _calls = _run_pane(
        tmp_path, _DEBUG_LOGS_SH, root, "alpha/logs/debug/coder.log", posix_awk=False, extra_shims=shims
    )

    assert "verbose mode disabled" in result.stdout, result.stdout[:600]
    assert "debug log stream ended" in result.stdout, (result.stdout[:600], result.stderr)
    _assert_tagged(result.stdout, "coder")


def test_cron_log_pane_stdout_shows_the_sweep_log_after_the_other_seven(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path, ())
    logs = root / "logs"
    (logs / "cron-pm.log").write_text("pm one\n", encoding="utf-8")
    (logs / "cron-overwatch-sweep.log").write_text("sweep: command not found\n", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "KANBAN_ROOT": str(root), "NO_COLOR": "1"},
    )

    result = subprocess.run(
        ["bash", str(_LOGS_SH), "--stdout"], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60
    )

    assert result.returncode == 0, result.stderr
    seven = "=== Recent Cron Logs (last 30 lines each) ===\n\n--- pm ---\n[pm] pm one\n"
    for agent, name in (
        ("coder", "cron-coder.log"),
        ("writer", "cron-writer.log"),
        ("tester", "cron-tester.log"),
        ("cm", "cron-cm.log"),
        ("cleanup", "cron-cleanup.log"),
        ("cleanup-logs", "cron-cleanup-logs.log"),
    ):
        seven += f"\n--- {agent} ---\n  (no log file yet: {logs / name})\n"
    assert result.stdout == seven + "\n--- overwatch-sweep ---\n[overwatch-sweep] sweep: command not found\n"


# ---------------------------------------------------------------------------
# A stream stopped and continued, as a hidden pane is
# ---------------------------------------------------------------------------

_HIDDEN_AFTER = int(
    re.search(
        r"^LOG_STREAM_HIDDEN_AFTER_SECONDS=(\d+)$",
        (_TEAM_DIR / "scripts" / "dashboard" / "lib" / "log_stream.sh").read_text(encoding="utf-8"),
        re.MULTILINE,
    ).group(1)
)
_MARK = re.compile(r"^--- pane hidden \d\d:\d\d:\d\d to \d\d:\d\d:\d\d \((\d+)s\); lines written meanwhile follow ---$")


class _PaneStream:
    """A pane script run in its own process group on a pseudo-terminal."""

    def __init__(self, tmp_path: pathlib.Path, script: pathlib.Path, root: pathlib.Path) -> None:
        env = build_scrubbed_env(
            home_dir=tmp_path / "home",
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
                "KANBAN_ROOT": str(root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
                "NO_COLOR": "1",
                "TERM": "dumb",
                "TZ": "UTC",
            },
        )
        master, slave = pty.openpty()
        self._master = master
        self._chunks: list[bytes] = []
        self.proc = subprocess.Popen(
            ["bash", str(script)],
            stdin=subprocess.DEVNULL,
            stdout=slave,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=str(tmp_path),
            start_new_session=True,
        )
        os.close(slave)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        while True:
            try:
                chunk = os.read(self._master, 65536)
            except OSError:
                return
            if not chunk:
                return
            self._chunks.append(chunk)

    def lines(self) -> list[str]:
        return b"".join(self._chunks).decode("utf-8", "replace").replace("\r\n", "\n").splitlines()

    def wait_for(self, text: str, timeout: float = 20.0) -> list[str]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            lines = self.lines()
            if any(line.endswith(text) for line in lines):
                return lines
            time.sleep(0.1)
        raise AssertionError(f"no line ending {text!r} within {timeout}s:\n" + "\n".join(self.lines()[-20:]))

    def signal(self, sig: signal.Signals) -> None:
        os.killpg(self.proc.pid, sig)

    def close(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGCONT)
            os.killpg(self.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=10)
        self._reader.join(timeout=5)
        os.close(self._master)


def _append(path: pathlib.Path, *lines: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(f"{line}\n" for line in lines)


def _stop_append_resume(pane: _PaneStream, log: pathlib.Path) -> None:
    """Stop the stream, append three lines, stay stopped past the mark's gap, continue."""
    pane.signal(signal.SIGSTOP)
    _append(log, "while hidden 1", "while hidden 2", "while hidden 3")
    time.sleep(_HIDDEN_AFTER + 2)
    pane.signal(signal.SIGCONT)


def _assert_replay_marked_then_live(pane: _PaneStream, log: pathlib.Path, label: str) -> list[str]:
    lines = pane.wait_for("while hidden 3")
    marks = [i for i, line in enumerate(lines) if _MARK.match(line)]
    assert len(marks) == 1, "\n".join(lines)
    assert int(_MARK.match(lines[marks[0]]).group(1)) >= _HIDDEN_AFTER
    hidden = [i for i, line in enumerate(lines) if re.match(rf"^\[{re.escape(label)} [\d:]{{8}}\] while hidden \d$", line)]
    assert len(hidden) == 3 and marks[0] < hidden[0], "\n".join(lines)
    time.sleep(1.5)
    appended = time.time()
    _append(log, "live after resume")
    live = [line for line in pane.wait_for("live after resume") if line.endswith("] live after resume")]
    stamp = re.match(rf"^\[{re.escape(label)} (\d\d):(\d\d):(\d\d)\] live after resume$", live[0])
    assert stamp, live
    shown = int(stamp.group(1)) * 3600 + int(stamp.group(2)) * 60 + int(stamp.group(3))
    now = time.gmtime(appended)
    assert abs(shown - (now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec)) <= 2, (live, time.strftime("%T", now))
    return pane.lines()


def test_cron_log_pane_marks_the_replay_after_a_stop_and_stamps_live_lines_now(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path, ())
    log = root / "logs" / "cron-coder.log"
    log.write_text("before\n", encoding="utf-8")
    pane = _PaneStream(tmp_path, _LOGS_SH, root)
    try:
        pane.wait_for("] before")
        # Quiet for longer than the mark's gap without being stopped: no mark.
        time.sleep(_HIDDEN_AFTER + 2)
        _append(log, "after a quiet spell")
        assert not any(_MARK.match(line) for line in pane.wait_for("after a quiet spell")), pane.lines()

        _stop_append_resume(pane, log)
        lines = _assert_replay_marked_then_live(pane, log, "coder")
    finally:
        pane.close()
    tagged = [line for line in lines if line.startswith("[")]
    assert [re.sub(r" [\d:]{8}\]", "]", line) for line in tagged] == [
        "[coder] before",
        "[coder] after a quiet spell",
        "[coder] while hidden 1",
        "[coder] while hidden 2",
        "[coder] while hidden 3",
        "[coder] live after resume",
    ]


def test_debug_log_pane_marks_the_replay_after_a_stop(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path, ("alpha",))
    log = root / "projects" / "alpha" / "logs" / "debug" / "coder.log"
    log.write_text("before\n", encoding="utf-8")
    pane = _PaneStream(tmp_path, _DEBUG_LOGS_SH, root)
    try:
        pane.wait_for("] before")
        _stop_append_resume(pane, log)
        _assert_replay_marked_then_live(pane, log, "coder")
    finally:
        pane.close()


# A role's cron log across three minutes: one firing started a batch (whose
# batch log file is not kept here), two started none and wrote only the
# firing line -- the minutes with no file under logs/agents.
_FIRING_ONLY_MINUTES = (
    "[2026-11-15T09:00:01+00:00] wake-batch(coder): starting batches",
    "[2026-11-15T09:00:05+00:00] wake(coder): project demo: done: completed=0 project_elapsed=4s "
    'batch_elapsed=4s reason="no more BACKLOG tasks in coder queue"',
    "[2026-11-15T09:01:00+00:00] wake-batch(coder): done: completed=0 reason=\"nothing changed since the "
    'last idle pass: project demo (idle stamp /fixture/locks/wake-idle-coder-demo.stamp)"',
    '[2026-11-15T09:02:00+00:00] wake-batch(coder): done: completed=0 reason="HALT present at /fixture/HALT"',
)
_NEXT_FIRING_ONLY_MINUTE = (
    '[2026-11-15T09:03:00+00:00] wake-batch(coder): done: completed=0 reason="HALT present at /f/HALT"'
)


def test_cron_log_pane_renders_minutes_with_no_batch_log_file(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path, ())
    log = root / "logs" / "cron-coder.log"
    log.write_text("\n".join(_FIRING_ONLY_MINUTES) + "\n", encoding="utf-8")
    assert not (root / "logs" / "agents").exists()
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "KANBAN_ROOT": str(root), "NO_COLOR": "1"},
    )

    snapshot = subprocess.run(
        ["bash", str(_LOGS_SH), "--stdout"], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60
    )
    assert snapshot.returncode == 0, snapshot.stderr
    coder = snapshot.stdout.split("--- coder ---\n", 1)[1].split("\n\n", 1)[0]
    assert coder.splitlines() == [f"[coder] {line}" for line in _FIRING_ONLY_MINUTES], snapshot.stdout

    pane = _PaneStream(tmp_path, _LOGS_SH, root)
    try:
        pane.wait_for('reason="HALT present at /fixture/HALT"')
        _append(log, _NEXT_FIRING_ONLY_MINUTE)
        lines = pane.wait_for('reason="HALT present at /f/HALT"')
    finally:
        pane.close()
    tagged = [re.sub(r" [\d:]{8}\]", "]", line) for line in lines if line.startswith("[coder ")]
    expected = [*_FIRING_ONLY_MINUTES, _NEXT_FIRING_ONLY_MINUTE]
    assert tagged[-5:] == [f"[coder] {line}" for line in expected], "\n".join(lines)


# ---------------------------------------------------------------------------
# debug-logs.sh with no readable project registry
# ---------------------------------------------------------------------------

_REGISTRIES = [
    pytest.param(None, id="no-projects-cfg"),
    pytest.param("[defaults]\nnote = no project section\n", id="no-project-section"),
]


def _registry_root(tmp_path: pathlib.Path, registry: str | None) -> pathlib.Path:
    root = _root(tmp_path, ())
    (root / "projects.cfg").unlink()
    if registry is not None:
        (root / "projects.cfg").write_text(registry, encoding="utf-8")
    return root


@pytest.mark.parametrize("registry", _REGISTRIES)
def test_debug_log_pane_stdout_reports_an_unreadable_registry(tmp_path: pathlib.Path, registry: str | None) -> None:
    root = _registry_root(tmp_path, registry)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "KANBAN_ROOT": str(root), "NO_COLOR": "1"},
    )

    result = subprocess.run(
        ["bash", str(_DEBUG_LOGS_SH), "--stdout"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        stdin=subprocess.DEVNULL,
    )

    assert (result.returncode, result.stdout) == (1, ""), result.stderr
    assert f"projects_cfg_list failed — projects.cfg may be missing or unreadable: {root}/projects.cfg" in result.stderr


@pytest.mark.parametrize("registry", _REGISTRIES)
def test_debug_log_pane_placeholder_names_an_unreadable_registry(tmp_path: pathlib.Path, registry: str | None) -> None:
    root = _registry_root(tmp_path, registry)
    waits = tmp_path / "waits"
    shims = {
        "sleep": f'#!/usr/bin/env bash\necho wait >> "{waits}"\n[ "$(wc -l < "{waits}")" -gt 1 ] && kill -TERM "$PPID"\n',
        "clear": "#!/usr/bin/env bash\nexit 0\n",
    }

    result, _calls = _run_pane(tmp_path, _DEBUG_LOGS_SH, root, "", posix_awk=False, extra_shims=shims)

    assert "projects_cfg_list failed — projects.cfg may be missing or unreadable" in result.stderr
    assert result.stdout.count("[debug-logs] (project registry unreadable") == 2, result.stdout
    assert f"  Registry: {root}/projects.cfg" in result.stdout
    assert "verbose mode disabled" not in result.stdout


def test_debug_log_pane_starts_the_stream_once_the_registry_lists_a_verbose_project(tmp_path: pathlib.Path) -> None:
    complete = _root(tmp_path, ("alpha",))
    registry = (complete / "projects.cfg").read_text(encoding="utf-8")
    (complete / "projects.cfg").unlink()
    waits = tmp_path / "waits"
    shims = {
        "sleep": (
            "#!/usr/bin/env bash\n"
            f'echo wait >> "{waits}"\n'
            f'n=$(wc -l < "{waits}")\n'
            f"[ \"$n\" -eq 1 ] && printf '%s' '{registry}' > \"{complete / 'projects.cfg'}\"\n"
            '[ "$n" -gt 4 ] && kill -TERM "$PPID"\n'
            "exit 0\n"
        ),
        "clear": "#!/usr/bin/env bash\nexit 0\n",
    }

    result, _calls = _run_pane(
        tmp_path, _DEBUG_LOGS_SH, complete, "alpha/logs/debug/coder.log", posix_awk=False, extra_shims=shims
    )

    assert "project registry unreadable" in result.stdout, result.stdout[:600]
    assert "verbose mode disabled" not in result.stdout
    assert "debug log stream ended" in result.stdout, (result.stdout[:600], result.stderr)
    _assert_tagged(result.stdout, "coder")
