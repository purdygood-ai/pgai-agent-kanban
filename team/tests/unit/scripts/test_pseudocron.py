"""Unit tests of the bundled scheduler: one per kanban root, and environment values used as written."""

from __future__ import annotations

import os
import pathlib
import re
import signal
import subprocess
import sys
import time
import types
from collections.abc import Callable

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from scripts import pseudocron
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

SCRIPT = pathlib.Path(pseudocron.__file__).resolve()
JOB = "scripts/job.sh --agent=pm"


def _make_root(root: pathlib.Path, first_minute: int = 0, env_text: str = "") -> pathlib.Path:
    """A kanban root whose schedule runs JOB at *first_minute* and at the minute after it."""
    root.mkdir()
    minutes = (first_minute, (first_minute + 1) % 60)
    (root / "pseudocron.cfg").write_text("".join(f"{minute} {JOB}\n" for minute in minutes))
    (root / "pseudocron.env").write_text(env_text)
    return root


def _lock_of(root: pathlib.Path) -> pathlib.Path:
    """The lock docs/pseudocron.md names."""
    return root / "locks/scheduler/pseudocron.lock"


class SchedulerRun:
    """Runs the scheduler in this process on a clock that its own sleep moves on.

    Each sleep reaches the next minute at once. After *minutes* of them the
    scheduler is stopped as its signal handler stops it. Jobs are recorded in
    ``fired`` as ``(root, command, environment)``, never started.
    """

    def __init__(self, start_epoch: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.first_minute = time.localtime(start_epoch + 60).tm_min
        self.fired: list[tuple[str, str, dict[str, str]]] = []
        self._now = float(start_epoch)
        self._minutes_left = 0
        self._while_waiting: Callable[[], None] | None = None
        self._monkeypatch = monkeypatch
        clock = types.SimpleNamespace(
            time=lambda: self._now,
            sleep=self._sleep,
            gmtime=lambda *seconds: time.gmtime(*(seconds or (self._now,))),
            localtime=lambda *seconds: time.localtime(*(seconds or (self._now,))),
            strftime=time.strftime,
        )
        no_handlers = types.SimpleNamespace(
            signal=lambda signum, handler: None, SIGINT=signal.SIGINT, SIGTERM=signal.SIGTERM
        )
        monkeypatch.setattr(pseudocron, "time", clock)
        monkeypatch.setattr(pseudocron, "signal", no_handlers)
        monkeypatch.setattr(pseudocron, "spawn_job", self._record_job)
        monkeypatch.setattr(sys, "argv", [str(SCRIPT)])

    def _record_job(self, command: str, env: dict[str, str], cwd: str) -> None:
        self.fired.append((cwd, command, dict(env)))

    def _sleep(self, seconds: float) -> None:
        if self._while_waiting is not None:
            action, self._while_waiting = self._while_waiting, None
            action()
        if self._minutes_left == 0:
            raise SystemExit(0)
        self._minutes_left -= 1
        self._now += seconds

    def start(self, root: pathlib.Path) -> int:
        """Start the scheduler for *root*; its exit status."""
        for name in ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT"):
            self._monkeypatch.setenv(name, str(root))
        with pytest.raises(SystemExit) as stopped:
            pseudocron.main()
        return stopped.value.code

    def run(self, root: pathlib.Path, *, minutes: int, while_waiting: Callable[[], None] | None = None) -> int:
        """Start for *root* and stop after *minutes*; *while_waiting* is called once, before the first minute."""
        self._minutes_left = minutes
        self._while_waiting = while_waiting
        return self.start(root)


@pytest.fixture
def scheduler(fixed_clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> SchedulerRun:
    return SchedulerRun(fixed_clock.epoch, monkeypatch)


def _scheduler_env(root: pathlib.Path, tmp_path: pathlib.Path) -> dict[str, str]:
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )


def _start_process(root: pathlib.Path, tmp_path: pathlib.Path, holder: ProcessHolder) -> subprocess.Popen:
    """Start the real script for *root*; returns once it has loaded its schedule."""
    log = tmp_path / "first-scheduler.log"
    with log.open("w") as stderr:
        proc = holder.start(
            [sys.executable, str(SCRIPT)],
            env=_scheduler_env(root, tmp_path),
            cwd=tmp_path,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
        )
    wait_until(lambda: str(root / "pseudocron.env") in log.read_text(), what="the first scheduler's start lines")
    return proc


@pytest.mark.rule("WAKE-14")
def test_a_second_start_for_the_same_root_exits_3_naming_the_holder_and_loads_nothing(
    tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    root = _make_root(tmp_path / "root", env_text="COST=$1\n")
    first = _start_process(root, tmp_path, process_holder)

    second = subprocess.run(
        [sys.executable, str(SCRIPT)],
        env=_scheduler_env(root, tmp_path),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=8,
    )

    assert second.returncode == 3, second.stderr
    assert second.stdout == ""
    refusal = parse_error_contract(second.stderr)
    assert refusal is not None, second.stderr
    assert refusal["error"] == "pseudocron.already_running"
    assert str(_lock_of(root)) in refusal["message"]
    assert re.search(rf"\b{first.pid}\b", refusal["message"])
    assert refusal["remedy"].strip()
    # The start lines and the warnings name the file they come from.
    assert "pseudocron.cfg" not in second.stderr
    assert "pseudocron.env" not in second.stderr
    assert first.poll() is None, "the running scheduler was disturbed"


@pytest.mark.rule("WAKE-14")
def test_a_due_job_fires_once_when_a_second_scheduler_was_started(
    tmp_path: pathlib.Path, scheduler: SchedulerRun
) -> None:
    root = _make_root(tmp_path / "root", scheduler.first_minute)
    second_statuses: list[int] = []

    scheduler.run(root, minutes=1, while_waiting=lambda: second_statuses.append(scheduler.start(root)))

    assert second_statuses == [3]
    assert [(cwd, command) for cwd, command, _env in scheduler.fired] == [(str(root), JOB)]


@pytest.mark.rule("WAKE-14")
def test_the_lock_of_a_killed_scheduler_does_not_refuse_the_next_start(
    tmp_path: pathlib.Path, process_holder: ProcessHolder, scheduler: SchedulerRun
) -> None:
    root = _make_root(tmp_path / "root", scheduler.first_minute)
    killed = _start_process(root, tmp_path, process_holder)
    killed.kill()
    killed.wait(timeout=5)
    assert f"pid={killed.pid}\n" in _lock_of(root).read_text(), "the killed scheduler left no lock to test with"

    status = scheduler.run(root, minutes=1)

    assert status == 0
    assert [command for _cwd, command, _env in scheduler.fired] == [JOB]


@pytest.mark.rule("WAKE-14")
def test_a_job_that_outlives_its_scheduler_does_not_hold_the_lock(tmp_path: pathlib.Path) -> None:
    root = _make_root(tmp_path / "root")
    os.mkfifo(root / "gate")
    # Open for both directions, so neither side of the pipe waits for the other.
    gate = os.open(root / "gate", os.O_RDWR)
    ended_scheduler = pseudocron.take_scheduler_lock(str(root))
    job_env = build_scrubbed_env(home_dir=tmp_path)
    job = pseudocron.spawn_job("echo up > up; read -r _ < gate", env=job_env, cwd=str(root))
    try:
        wait_until((root / "up").exists, what="the job's start")
        # What the kernel does when the scheduler dies: its descriptor closes, the file stays.
        os.close(ended_scheduler.fd)
        assert _lock_of(root).exists()

        with pseudocron.take_scheduler_lock(str(root)) as lock:
            assert job.poll() is None
            assert lock.owns_path()
    finally:
        os.write(gate, b"\n")
        job.wait(timeout=5)
        os.close(gate)


@pytest.mark.rule("WAKE-14")
def test_a_start_that_cannot_take_the_lock_fires_nothing(
    tmp_path: pathlib.Path, scheduler: SchedulerRun, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_root(tmp_path / "root", scheduler.first_minute)
    (root / "locks").write_text("", encoding="utf-8")  # a file where the lock's folder belongs

    status = scheduler.run(root, minutes=1)

    assert (status, scheduler.fired) == (1, [])
    refusal = parse_error_contract(capsys.readouterr().err)
    assert refusal is not None
    assert refusal["error"] == "pseudocron.lock_unavailable"


@pytest.mark.rule("WAKE-14")
def test_a_scheduler_starts_while_the_scheduler_of_another_root_runs(
    tmp_path: pathlib.Path, scheduler: SchedulerRun
) -> None:
    root_a = _make_root(tmp_path / "root-a", scheduler.first_minute)
    root_b = _make_root(tmp_path / "root-b", scheduler.first_minute)

    with pseudocron.take_scheduler_lock(str(root_a)):
        status = scheduler.run(root_b, minutes=1)

    assert status == 0
    assert [(cwd, command) for cwd, command, _env in scheduler.fired] == [(str(root_b), JOB)]


@pytest.mark.rule("WAKE-14")
def test_a_value_a_shell_would_expand_is_warned_about_once_at_start_and_used_as_written(
    tmp_path: pathlib.Path, scheduler: SchedulerRun, capsys: pytest.CaptureFixture[str]
) -> None:
    env_text = "# jobs' environment\nPLAIN=text\nCOST=$1\nexport TOOLS=~/bin\nPRICE=a\\$b\n"
    root = _make_root(tmp_path / "root", scheduler.first_minute, env_text)
    at_start: list[str] = []

    scheduler.run(root, minutes=2, while_waiting=lambda: at_start.append(capsys.readouterr().err))

    env_file = str(root / "pseudocron.env")
    warnings = [line for line in at_start[0].splitlines() if line.startswith("WARNING")]
    assert len(warnings) == 2, at_start[0]
    for warning, (line_number, name) in zip(warnings, [(3, "COST"), (4, "TOOLS")]):
        assert env_file in warning
        assert re.search(rf"\b{line_number}\b", warning.replace(env_file, ""))
        assert re.search(rf"\b{name}\b", warning)
    assert "WARNING" not in capsys.readouterr().err
    written = {"PLAIN": "text", "COST": "$1", "TOOLS": "~/bin", "PRICE": "a\\$b"}
    assert [{name: env.get(name) for name in written} for _cwd, _command, env in scheduler.fired] == [written, written]


@pytest.mark.rule("WAKE-14")
@pytest.mark.parametrize(
    ("value", "flagged"),
    [
        pytest.param("$1", True, id="positional parameter"),
        pytest.param("$$", True, id="process id"),
        pytest.param("~/bin", True, id="leading tilde"),
        pytest.param("$HOME/bin", True, id="variable name"),
        pytest.param("${HOME}/bin", True, id="braced name"),
        pytest.param("$(id -un)", True, id="command substitution"),
        pytest.param("`id -un`", True, id="backquote"),
        pytest.param(r"a\$b", False, id="escaped dollar sign"),
        pytest.param("'$literal'", False, id="single quotes"),
    ],
)
def test_only_a_value_a_shell_would_expand_is_flagged(value: str, flagged: bool) -> None:
    assert pseudocron.unexpanded_values(f"PLAIN=text\nNAME={value}\n") == ([(2, "NAME")] if flagged else [])
