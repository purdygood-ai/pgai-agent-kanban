"""
test_detached_run.py
====================
pgai_agent_kanban.lib.detached_run starts a command detached and lets a
caller wait on it in bounded calls:

  1. start returns at once even to a reader that waits for end-of-file on
     its output, prints the running state line, and leaves the job leading
     a process group of its own, with command, pgid, supervisor, started
     and output.log in its job directory.
  2. wait on a running job returns at its bound with the state line and
     the newest output line; on a job that ends first it returns soon after
     the end with the finished state line and the last lines.
  3. The command's own exit status (or 128 plus the signal) reaches the
     exit file and the exit codes of wait and status; a command that cannot
     be executed reads 127.
  4. The command runs in the caller's working directory with the caller's
     environment plus PGAI_DETACHED_RUN, and nothing else; with
     PGAI_DETACHED_CALLER_ENV_FD set it gets the env -0 snapshot that
     descriptor holds instead, and a value that is not a readable
     descriptor warns once and falls back to the module's own environment.
  5. A job whose supervisor and group leader are both gone reads lost (67)
     and its name can be started again; a recorded pid now held by a
     process with another start time reads lost, never running.
  6. Runner errors exit 64 (usage), 65 (name running) and 66 (unknown
     name), each with a one-line dual-channel block.
  7. Printed output is bounded: the requested line count, 500 characters a
     line, 24 KB a call.
  8. stop on a running job writes stopped before it signals, ends the job
     (SIGKILL after the grace when SIGTERM is ignored) and reaps what left
     its group by PGAI_DETACHED_RUN; on a job that already ended it signals
     nothing, not even a process now standing at the old group id.
  9. A job started without PGAI_AGENT_RUN_ID is stopped by its supervisor
     once it has run [wake] max_task_seconds from a fixture kanban.cfg,
     leaving nothing that carries its PGAI_DETACHED_RUN, a setsid child
     included, once exit is written; one started with it is not.

Every command-line call runs the module by file path in a process group of
its own, from a working directory under tmp_path, with an environment built
from an explicit set. Every process a test starts carries one marker
variable with a value unique to the test, and teardown kills whatever
still carries it.
"""

from __future__ import annotations

import dataclasses
import io
import os
import pathlib
import signal
import subprocess
import sys
import time
import uuid

import pytest

from pgai_agent_kanban.lib import detached_run
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.process_progress import (
    proc_stat_fields,
    processes_carrying_env,
    reap_processes_carrying_env,
    require_procfs,
    wait_while_progressing,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MODULE = _TEAM_DIR / "pgai_agent_kanban" / "lib" / "detached_run.py"
_MARK = "DETACHED_RUN_TEST_MARK"
_TASK = "test-task"
# Hang guard for one command-line call; no verdict depends on it.
_CALL_HANG_SECONDS = 120
# Names a shell sets or changes in its own environment; left out of comparisons.
_SHELL_OWN_NAMES = frozenset({"_", "SHLVL", "PWD"})


@dataclasses.dataclass(frozen=True)
class _Result:
    returncode: int
    stdout: str
    stderr: str
    seconds: float
    returned_at: float

    def diagnostic(self) -> str:
        return f"--- exit {self.returncode} ---\n--- stdout ---\n{self.stdout}\n--- stderr ---\n{self.stderr}"


@dataclasses.dataclass
class _Runner:
    base: pathlib.Path
    work: pathlib.Path
    env: dict

    def raw(self, *args: str) -> _Result:
        """Run the module by path with *args*, reading its output to end-of-file."""
        began = time.monotonic()
        proc = subprocess.Popen(
            [sys.executable, str(_MODULE), *args],
            cwd=str(self.work),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=_CALL_HANG_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise
        return _Result(proc.returncode, stdout, stderr, time.monotonic() - began, time.time())

    def cli(self, *args: str) -> _Result:
        """Run the module with ``--base`` set to this runner's base."""
        return self.raw("--base", str(self.base), *args)

    def job(self, name: str) -> pathlib.Path:
        return self.base / "detached" / _TASK / name

    def log(self, name: str) -> pathlib.Path:
        return self.job(name) / "output.log"


@pytest.fixture
def runner(tmp_path: pathlib.Path):
    require_procfs("detached_run")
    mark = uuid.uuid4().hex
    work = tmp_path / "work"
    work.mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "PGAI_TASK_ID": _TASK,
            "PGAI_AGENT_RUN_ID": f"agent-run-{mark}",
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "kanban"),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
            _MARK: mark,
        },
    )
    yield _Runner(base=tmp_path / "base", work=work, env=env)
    reap_processes_carrying_env(_MARK, mark)


def _record(path: pathlib.Path) -> tuple[int, str]:
    pid, start = path.read_text(encoding="utf-8").split()
    return int(pid), start


def _job_run_id(runner: _Runner, name: str) -> str:
    """The PGAI_DETACHED_RUN value of job *name*, from its supervisor record."""
    return detached_run.run_id(_TASK, name, *_record(runner.job(name) / "supervisor"))


def _wait_for_a_process_outside_the_group(runner: _Runner, name: str) -> str:
    """Wait until a process of job *name* runs outside the job's group; return the job's run id."""
    run_id = _job_run_id(runner, name)
    group = _record(runner.job(name) / "pgid")[0]

    def _left_group() -> bool:
        return any(
            (fields := proc_stat_fields(pid)) is not None and int(fields[2]) != group
            for pid, _cmd in processes_carrying_env(detached_run.ENV_RUN_ID, run_id)
        )

    wait_while_progressing(
        _left_group,
        lambda: processes_carrying_env(detached_run.ENV_RUN_ID, run_id),
        what=f"job {name}'s setsid child starting",
    )
    return run_id


def _environment_lines(path: pathlib.Path) -> dict[str, str]:
    """An ``env -0`` dump as a mapping, without the names a shell sets for itself."""
    entries = (entry.partition("=") for entry in path.read_text(encoding="utf-8").split("\0") if entry)
    return {name: value for name, _sep, value in entries if name not in _SHELL_OWN_NAMES}


def _wait_for_log_line(runner: _Runner, name: str, line: str) -> None:
    wait_while_progressing(
        lambda: line in runner.log(name).read_text(encoding="utf-8").splitlines(),
        lambda: runner.log(name).read_text(encoding="utf-8"),
        what=f"job {name} printing {line!r}",
    )


def _write_kanban_cfg(runner: _Runner, text: str) -> pathlib.Path:
    """Write the sandboxed kanban.cfg the runner's environment resolves to."""
    root = pathlib.Path(runner.env["PGAI_AGENT_KANBAN_ROOT_PATH"])
    root.mkdir(parents=True, exist_ok=True)
    cfg = root / "kanban.cfg"
    cfg.write_text(text, encoding="utf-8")
    return cfg


# ---------------------------------------------------------------------------
# start
# ---------------------------------------------------------------------------


def test_start_returns_at_once_with_the_job_leading_its_own_process_group(runner: _Runner) -> None:
    result = runner.cli("start", "--name", "sleeper", "--", "sleep", "30")

    assert result.returncode == 0, result.diagnostic()
    assert result.seconds < 2, f"start held its output open for {result.seconds:.2f}s\n{result.diagnostic()}"
    lines = result.stdout.splitlines()
    assert len(lines) == 1, result.diagnostic()
    assert lines[0].startswith("run sleeper: running elapsed="), result.diagnostic()
    assert lines[0].endswith(f"s log={runner.log('sleeper')}"), result.diagnostic()
    job = runner.job("sleeper")
    for name in ("command", "pgid", "supervisor", "started", "output.log"):
        assert (job / name).is_file(), f"{name} missing from {sorted(p.name for p in job.iterdir())}"
    assert (job / "command").read_text(encoding="utf-8").strip() == "sleep 30"
    leader, _start = _record(job / "pgid")
    fields = proc_stat_fields(leader)
    assert fields is not None, "the job's group leader is not running"
    assert int(fields[2]) == leader, f"job {leader} is in group {fields[2]}, not a group of its own"
    assert int(fields[2]) != os.getpgrp()


def test_start_refuses_a_name_that_is_still_running(runner: _Runner) -> None:
    assert runner.cli("start", "--name", "gated", "--", "sleep", "30").returncode == 0
    before = runner.job("gated").joinpath("pgid").read_text(encoding="utf-8")

    result = runner.cli("start", "--name", "gated", "--", "sleep", "30")

    assert result.returncode == detached_run.EXIT_NAME_RUNNING, result.diagnostic()
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "detached_run.name_running", result.diagnostic()
    assert "\n" not in contract["message"] and "<" not in contract["remedy"], result.diagnostic()
    assert runner.job("gated").joinpath("pgid").read_text(encoding="utf-8") == before


def test_generated_names_are_unique_within_the_task(runner: _Runner) -> None:
    first = runner.cli("start", "--wait", "--seconds", "30", "--", "true")
    second = runner.cli("start", "--wait", "--seconds", "30", "--", "true")

    assert first.stdout.splitlines()[0].startswith("run r1: "), first.diagnostic()
    assert second.stdout.splitlines()[0].startswith("run r2: "), second.diagnostic()
    assert sorted(p.name for p in runner.job("r1").parent.iterdir()) == ["r1", "r2"]


# ---------------------------------------------------------------------------
# wait
# ---------------------------------------------------------------------------


def test_wait_on_a_running_job_returns_at_its_bound_with_the_newest_line(runner: _Runner) -> None:
    started = runner.cli("start", "--name", "long", "--", "sh", "-c", "echo first; echo newest; exec sleep 30")
    assert started.returncode == 0, started.diagnostic()

    result = runner.cli("wait", "long", "--seconds", "3")

    assert result.returncode == 0, result.diagnostic()
    assert 3 <= result.seconds <= 5, f"wait --seconds 3 returned after {result.seconds:.2f}s"
    lines = result.stdout.splitlines()
    assert len(lines) == 2, result.diagnostic()
    assert lines[0].startswith("run long: running elapsed="), result.diagnostic()
    assert lines[1] == "newest", result.diagnostic()


def test_wait_on_a_job_that_ends_returns_soon_after_with_the_last_lines(runner: _Runner) -> None:
    script = "i=1; while [ $i -le 70 ]; do echo line$i; i=$((i+1)); done; sleep 2"
    started = runner.cli("start", "--name", "short", "--", "sh", "-c", script)
    assert started.returncode == 0, started.diagnostic()

    result = runner.cli("wait", "short", "--seconds", "30")

    assert result.returncode == 0, result.diagnostic()
    ended = runner.job("short").joinpath("exit").stat().st_mtime
    assert result.returned_at - ended <= 1.5, f"wait returned {result.returned_at - ended:.2f}s after the job ended"
    lines = result.stdout.splitlines()
    assert lines[0].startswith("run short: finished exit=0 elapsed="), result.diagnostic()
    assert lines[1:] == [f"line{i}" for i in range(11, 71)], result.diagnostic()


# ---------------------------------------------------------------------------
# exit status, working directory, environment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "status"),
    [
        ("exit 0", 0),
        ("exit 1", 1),
        ("exit 2", 2),
        ("exit 3", 3),
        ("exit 77", 77),
        ("kill -TERM $$", 143),
    ],
)
def test_the_commands_own_exit_status_reaches_exit_wait_and_status(runner: _Runner, script: str, status: int) -> None:
    waited = runner.cli("start", "--name", "job", "--wait", "--seconds", "30", "--", "sh", "-c", script)

    assert waited.returncode == status, waited.diagnostic()
    assert runner.job("job").joinpath("exit").read_text(encoding="utf-8").strip() == str(status)
    assert f"run job: finished exit={status} elapsed=" in waited.stdout, waited.diagnostic()
    status_result = runner.cli("status", "job")
    assert status_result.returncode == status, status_result.diagnostic()
    assert status_result.stdout.startswith(f"run job: finished exit={status} "), status_result.diagnostic()


def test_a_command_that_cannot_be_executed_finishes_127(runner: _Runner) -> None:
    result = runner.cli("start", "--name", "missing", "--wait", "--seconds", "30", "--", "no-such-command-here")

    assert result.returncode == 127, result.diagnostic()
    assert "run missing: finished exit=127" in result.stdout, result.diagnostic()
    assert "cannot run no-such-command-here" in runner.log("missing").read_text(encoding="utf-8")


def test_the_command_runs_in_the_callers_directory_and_environment(runner: _Runner) -> None:
    (runner.work / "scripts").mkdir()
    (runner.work / "scripts" / "report.sh").write_text(
        'echo "cwd=$(pwd)"\necho "agent=$PGAI_AGENT_RUN_ID"\necho "detached=$PGAI_DETACHED_RUN"\n',
        encoding="utf-8",
    )

    result = runner.cli("start", "--name", "where", "--wait", "--seconds", "30", "--", "sh", "scripts/report.sh")

    assert result.returncode == 0, result.diagnostic()
    output = runner.log("where").read_text(encoding="utf-8").splitlines()
    assert output[0] == f"cwd={runner.work}", output
    assert output[1] == f"agent={runner.env['PGAI_AGENT_RUN_ID']}", output
    supervisor_pid, supervisor_start = _record(runner.job("where") / "supervisor")
    expected = detached_run.run_id(_TASK, "where", supervisor_pid, supervisor_start)
    assert output[2] == f"detached={expected}", output

    dumped = runner.cli("start", "--name", "env", "--wait", "--seconds", "30", "--", "sh", "-c", "env -0 > job.env")

    assert dumped.returncode == 0, dumped.diagnostic()
    caller = {k: v for k, v in runner.env.items() if k not in _SHELL_OWN_NAMES}
    assert _environment_lines(runner.work / "job.env") == {**caller, "PGAI_DETACHED_RUN": _job_run_id(runner, "env")}


def test_a_caller_env_snapshot_on_a_descriptor_is_the_jobs_environment(runner: _Runner) -> None:
    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"SNAPSHOT_ONLY=1\0PATH=/usr/bin:/bin\0WITH_EQUALS=a=b\0EMPTY=\0")
    os.close(write_fd)
    env = {**runner.env, detached_run.ENV_CALLER_ENV_FD: str(read_fd)}
    try:
        proc = subprocess.run(
            [sys.executable, str(_MODULE), "--base", str(runner.base), "start", "--name", "snap", "--wait"]
            + ["--seconds", "30", "--", "sh", "-c", f"env -0 > {runner.work}/job.env"],
            cwd=str(runner.work),
            env=env,
            pass_fds=(read_fd,),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_CALL_HANG_SECONDS,
            check=False,
        )
    finally:
        os.close(read_fd)

    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == "", proc.stderr
    assert _environment_lines(runner.work / "job.env") == {
        "SNAPSHOT_ONLY": "1",
        "PATH": "/usr/bin:/bin",
        "WITH_EQUALS": "a=b",
        "EMPTY": "",
        "PGAI_DETACHED_RUN": _job_run_id(runner, "snap"),
    }


@pytest.mark.parametrize("value", ["abc", "closed"])
def test_an_unreadable_caller_env_descriptor_warns_once_and_uses_the_own_environment(value: str) -> None:
    if value == "closed":
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        os.close(write_fd)
        value = str(read_fd)
    warn = io.StringIO()

    env = detached_run.job_environment({"OWN": "o", detached_run.ENV_CALLER_ENV_FD: value}, warn=warn)

    assert env == {"OWN": "o"}
    lines = warn.getvalue().splitlines()
    assert len(lines) == 1 and detached_run.ENV_CALLER_ENV_FD in lines[0], warn.getvalue()


def test_without_a_caller_env_descriptor_the_job_gets_the_own_environment() -> None:
    warn = io.StringIO()

    assert detached_run.job_environment({"OWN": "o"}, warn=warn) == {"OWN": "o"}
    assert warn.getvalue() == ""


# ---------------------------------------------------------------------------
# lost
# ---------------------------------------------------------------------------


def test_a_job_whose_supervisor_and_job_were_killed_reads_lost_and_can_restart(runner: _Runner) -> None:
    assert runner.cli("start", "--name", "gone", "--", "sleep", "30").returncode == 0
    job = runner.job("gone")
    supervisor, _s = _record(job / "supervisor")
    leader, _l = _record(job / "pgid")
    os.kill(supervisor, signal.SIGKILL)
    os.killpg(leader, signal.SIGKILL)
    wait_while_progressing(
        lambda: detached_run.read_state(job).state == "lost",
        lambda: detached_run.read_state(job),
        what="the killed supervisor and job exiting",
    )

    status = runner.cli("status", "gone")
    waited = runner.cli("wait", "gone", "--seconds", "5")

    expected = f"run gone: lost log={runner.log('gone')}"
    assert status.returncode == detached_run.EXIT_LOST and status.stdout.strip() == expected, status.diagnostic()
    assert waited.returncode == detached_run.EXIT_LOST, waited.diagnostic()
    assert waited.stdout.splitlines()[0] == expected, waited.diagnostic()

    again = runner.cli("start", "--name", "gone", "--wait", "--seconds", "30", "--", "sh", "-c", "echo again")
    assert again.returncode == 0, again.diagnostic()
    assert (job / "command").read_text(encoding="utf-8").strip() == "sh -c 'echo again'"
    assert runner.log("gone").read_text(encoding="utf-8") == "again\n"


def test_a_recorded_pid_with_another_start_time_reads_lost_never_running(runner: _Runner) -> None:
    job = runner.job("reused")
    job.mkdir(parents=True)
    live_pid = os.getpid()
    real_start = proc_stat_fields(live_pid)[19]
    other_start = str(int(real_start) + 1)
    for name in ("supervisor", "pgid"):
        (job / name).write_text(f"{live_pid} {other_start}\n", encoding="utf-8")
    (job / "started").write_text(f"{int(time.time())}\n", encoding="utf-8")
    (job / "output.log").write_text("", encoding="utf-8")

    assert detached_run.read_state(job).state == "lost"
    result = runner.cli("status", "reused")
    assert result.returncode == detached_run.EXIT_LOST, result.diagnostic()
    assert result.stdout.strip() == f"run reused: lost log={job / 'output.log'}", result.diagnostic()


# ---------------------------------------------------------------------------
# runner errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="no-form"),
        pytest.param(["status", "job"], id="no-base"),
        pytest.param(["--base", "{base}", "status"], id="no-name"),
        pytest.param(["--base", "{base}", "bogus", "job"], id="unknown-form"),
        pytest.param(["--base", "{base}", "start", "true"], id="no-separator"),
        pytest.param(["--base", "{base}", "start", "--"], id="no-command"),
        pytest.param(["--base", "{base}", "status", "job", "--", "true"], id="command-on-status"),
        pytest.param(["--base", "{base}", "start", "--name", "a/b", "--", "true"], id="name-slash"),
        pytest.param(["--base", "{base}", "start", "--name", "..", "--", "true"], id="name-dots"),
        pytest.param(["--base", "{base}", "start", "--name", "n" * 41, "--", "true"], id="name-41-chars"),
        pytest.param(["--base", "{base}", "tail", "job", "--lines", "401"], id="lines-401"),
        pytest.param(["--base", "{base}", "tail", "job", "--lines", "0"], id="lines-0"),
        pytest.param(["--base", "{base}", "wait", "job", "--seconds", "0"], id="seconds-0"),
        pytest.param(["--base", "{base}", "wait", "job", "--seconds", "3601"], id="seconds-3601"),
        pytest.param(["--base", "{base}", "wait", "job", "--seconds", "1.5"], id="seconds-fraction"),
        pytest.param(["--base", "{base}", "wait", "job", "--seconds", "soon"], id="seconds-word"),
        pytest.param(["--base", "{base}", "stop"], id="stop-no-name"),
        pytest.param(["--base", "{base}", "stop", "job", "--grace", "121"], id="grace-121"),
        pytest.param(["--base", "{base}", "stop", "job", "--grace", "-1"], id="grace-negative"),
        pytest.param(["--base", "{base}", "stop", "job", "--", "true"], id="command-on-stop"),
    ],
)
def test_a_usage_error_exits_64_with_a_one_line_contract(runner: _Runner, args: list[str]) -> None:
    result = runner.raw(*(a.replace("{base}", str(runner.base)) for a in args))

    assert result.returncode == detached_run.EXIT_USAGE, result.diagnostic()
    assert result.stdout == "", result.diagnostic()
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "detached_run.usage", result.diagnostic()
    assert "\n" not in contract["message"], result.diagnostic()
    assert "<" not in contract["remedy"], result.diagnostic()
    assert not runner.job("job").exists()


def test_a_usage_remedy_runs_as_printed(runner: _Runner) -> None:
    refused = runner.cli("tail", "job", "--lines", "401")
    remedy = parse_error_contract(refused.stderr)["remedy"]

    proc = subprocess.run(
        ["bash", "-c", remedy], cwd=str(runner.work), env=runner.env, capture_output=True, text=True, timeout=60
    )

    assert proc.returncode == 0, f"{remedy}\n{proc.stdout}\n{proc.stderr}"
    assert "--lines L" in proc.stdout


@pytest.mark.parametrize("form", ["wait", "status", "tail", "stop"])
def test_an_unknown_name_exits_66_with_a_one_line_contract(runner: _Runner, form: str) -> None:
    result = runner.cli(form, "nobody")

    assert result.returncode == detached_run.EXIT_UNKNOWN_NAME, result.diagnostic()
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "detached_run.unknown_name", result.diagnostic()
    assert "\n" not in contract["message"] and "<" not in contract["remedy"], result.diagnostic()


# ---------------------------------------------------------------------------
# stop
# ---------------------------------------------------------------------------


def test_stop_writes_stopped_before_it_signals_and_the_job_reads_stopped(runner: _Runner) -> None:
    job = runner.job("term")
    script = (
        "trap 'if [ -e \"$1/stopped\" ]; then echo saw-stopped; else echo no-stopped; fi; exit 143' TERM; "
        "echo ready; sleep 300 & wait"
    )
    assert runner.cli("start", "--name", "term", "--", "sh", "-c", script, "sh", str(job)).returncode == 0
    _wait_for_log_line(runner, "term", "ready")
    leader = _record(job / "pgid")

    result = runner.cli("stop", "term")

    assert result.returncode == 143, result.diagnostic()
    lines = result.stdout.splitlines()
    assert len(lines) == 1 and lines[0].startswith("run term: stopped exit=143 elapsed="), result.diagnostic()
    assert "saw-stopped" in runner.log("term").read_text(encoding="utf-8").splitlines()
    assert proc_stat_fields(leader[0]) is None or proc_stat_fields(leader[0])[19] != leader[1], "the job still runs"
    status = runner.cli("status", "term")
    assert status.returncode == 143 and status.stdout.startswith("run term: stopped exit=143 "), status.diagnostic()
    waited = runner.cli("wait", "term", "--seconds", "5")
    assert waited.returncode == 143, waited.diagnostic()
    assert waited.stdout.splitlines()[0].startswith("run term: stopped exit=143 "), waited.diagnostic()


def test_stop_leaves_nothing_carrying_the_jobs_run_id_when_sigterm_is_ignored(runner: _Runner) -> None:
    script = "trap '' TERM; setsid sleep 300 & sleep 300"
    assert runner.cli("start", "--name", "stubborn", "--", "sh", "-c", script).returncode == 0
    run_id = _wait_for_a_process_outside_the_group(runner, "stubborn")

    result = runner.cli("stop", "stubborn", "--grace", "1")

    assert result.returncode == 137, result.diagnostic()
    assert result.stdout.startswith("run stubborn: stopped exit=137 "), result.diagnostic()
    assert processes_carrying_env(detached_run.ENV_RUN_ID, run_id) == []


def test_stop_on_a_finished_job_signals_nothing_at_its_old_group_id(runner: _Runner, tmp_path: pathlib.Path) -> None:
    assert runner.cli("start", "--name", "done", "--wait", "--seconds", "30", "--", "true").returncode == 0
    record = tmp_path / "signals"
    ready = tmp_path / "ready"
    recorder_script = (
        f'for s in TERM INT HUP; do trap "echo $s >> {record}" $s; done; '
        f"echo up > {ready}; while :; do sleep 1 & wait $!; done"
    )
    recorder = subprocess.Popen(
        ["sh", "-c", recorder_script], env=runner.env, start_new_session=True, stdin=subprocess.DEVNULL
    )
    try:
        wait_while_progressing(ready.exists, lambda: recorder.poll(), what="the recording process starting")
        start = proc_stat_fields(recorder.pid)[19]
        runner.job("done").joinpath("pgid").write_text(f"{recorder.pid} {start}\n", encoding="utf-8")

        result = runner.cli("stop", "done", "--grace", "1")

        assert result.returncode == 0, result.diagnostic()
        lines = result.stdout.splitlines()
        assert len(lines) == 1 and lines[0].startswith("run done: finished exit=0 "), result.diagnostic()
        assert not runner.job("done").joinpath("stopped").exists()
        assert recorder.poll() is None, f"the process at the old group id exited {recorder.returncode}"
        assert proc_stat_fields(recorder.pid)[19] == start
        assert not record.exists(), record.read_text(encoding="utf-8")
    finally:
        os.killpg(recorder.pid, signal.SIGKILL)
        recorder.wait()


# ---------------------------------------------------------------------------
# the supervisor's deadline outside a dispatch
# ---------------------------------------------------------------------------


def test_a_job_started_outside_a_dispatch_is_stopped_at_max_task_seconds(runner: _Runner) -> None:
    _write_kanban_cfg(runner, "[wake]\nmax_task_seconds = 3\n")
    outside = dataclasses.replace(runner, env={k: v for k, v in runner.env.items() if k != "PGAI_AGENT_RUN_ID"})
    began = time.time()

    assert outside.cli("start", "--name", "bounded", "--", "sleep", "300").returncode == 0
    waited = outside.cli("wait", "bounded", "--seconds", "60")

    assert waited.returncode in (143, 137), waited.diagnostic()
    exit_file = runner.job("bounded") / "exit"
    assert exit_file.read_text(encoding="utf-8").strip() in ("143", "137")
    ran = exit_file.stat().st_mtime - began
    assert 3 <= ran <= 15, f"the supervisor stopped the job after {ran:.2f}s, not 3 to 15 s"
    assert waited.stdout.startswith("run bounded: finished exit="), waited.diagnostic()


def test_the_deadline_leaves_nothing_carrying_the_jobs_run_id_once_exit_is_written(runner: _Runner) -> None:
    _write_kanban_cfg(runner, "[wake]\nmax_task_seconds = 3\n")
    outside = dataclasses.replace(runner, env={k: v for k, v in runner.env.items() if k != "PGAI_AGENT_RUN_ID"})
    script = "setsid sleep 300 & sleep 300"

    assert outside.cli("start", "--name", "escaped", "--", "sh", "-c", script).returncode == 0
    run_id = _wait_for_a_process_outside_the_group(outside, "escaped")
    waited = outside.cli("wait", "escaped", "--seconds", "60")

    assert waited.returncode in (143, 137), waited.diagnostic()
    assert runner.job("escaped").joinpath("exit").is_file()
    assert processes_carrying_env(detached_run.ENV_RUN_ID, run_id) == []
    assert "warning" not in runner.log("escaped").read_text(encoding="utf-8")


def test_a_job_started_inside_a_dispatch_is_not_stopped_by_its_supervisor(runner: _Runner) -> None:
    _write_kanban_cfg(runner, "[wake]\nmax_task_seconds = 1\n")
    assert runner.cli("start", "--name", "dispatched", "--", "sleep", "300").returncode == 0

    waited = runner.cli("wait", "dispatched", "--seconds", "4")

    assert waited.returncode == 0, waited.diagnostic()
    assert waited.stdout.startswith("run dispatched: running elapsed="), waited.diagnostic()
    assert not runner.job("dispatched").joinpath("exit").exists()


@pytest.mark.parametrize(
    ("environ", "cfg_text", "expected", "warns"),
    [
        pytest.param({}, "[wake]\nmax_task_seconds = 3\n", 3, False, id="configured"),
        pytest.param({}, "[wake]\nmax_task_seconds = 0\n", None, False, id="zero-is-no-deadline"),
        pytest.param({}, "[wake]\nmax_task_seconds =\n", 5400, False, id="blank-is-default"),
        pytest.param({}, "[other]\nmax_task_seconds = 3\n", 5400, False, id="absent-is-default"),
        pytest.param({}, None, 5400, False, id="no-kanban-cfg"),
        pytest.param({}, "[wake]\nmax_task_seconds = 3m\n", 5400, True, id="invalid-warns-and-defaults"),
        pytest.param({"PGAI_AGENT_RUN_ID": "run-1"}, "[wake]\nmax_task_seconds = 3\n", None, False, id="in-dispatch"),
        pytest.param({"PGAI_AGENT_RUN_ID": "  "}, "[wake]\nmax_task_seconds = 3\n", 3, False, id="blank-run-id"),
    ],
)
def test_the_supervisor_deadline_is_max_task_seconds_outside_a_dispatch(
    tmp_path: pathlib.Path, environ: dict, cfg_text: str | None, expected: int | None, warns: bool
) -> None:
    root = tmp_path / "kanban"
    root.mkdir()
    if cfg_text is not None:
        (root / "kanban.cfg").write_text(cfg_text, encoding="utf-8")
    warn = io.StringIO()

    deadline = detached_run.supervisor_deadline({**environ, "PGAI_AGENT_KANBAN_ROOT_PATH": str(root)}, warn=warn)

    assert deadline == expected
    assert len(warn.getvalue().splitlines()) == (1 if warns else 0), warn.getvalue()


def test_with_no_kanban_root_the_supervisor_deadline_is_the_default_not_a_home_kanban_cfg(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_kanban = tmp_path / "home" / "pgai_agent_kanban"
    home_kanban.mkdir(parents=True)
    (home_kanban / "kanban.cfg").write_text("[wake]\nmax_task_seconds = 3\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)

    assert detached_run.supervisor_deadline({}) == detached_run.MAX_TASK_SECONDS_DEFAULT


# ---------------------------------------------------------------------------
# output bounds
# ---------------------------------------------------------------------------


def test_tail_prints_the_requested_number_of_lines_from_a_long_log(runner: _Runner) -> None:
    assert runner.cli("start", "--name", "many", "--wait", "--", "seq", "1", "10000").returncode == 0

    result = runner.cli("tail", "many", "--lines", "5")

    assert result.returncode == 0, result.diagnostic()
    assert result.stdout.splitlines() == ["9996", "9997", "9998", "9999", "10000"], result.diagnostic()


def test_a_2_mb_single_line_log_prints_at_most_500_characters(runner: _Runner) -> None:
    script = "head -c 2000000 /dev/zero | tr '\\0' x"
    assert runner.cli("start", "--name", "wide", "--wait", "--", "sh", "-c", script).returncode == 0
    assert runner.log("wide").stat().st_size == 2_000_000

    result = runner.cli("tail", "wide")

    assert result.returncode == 0, result.diagnostic()
    assert result.stdout == "x" * 500 + "\n", f"printed {len(result.stdout)} characters"


@pytest.mark.parametrize("form", ["tail", "wait"])
def test_no_call_prints_more_than_24_kb(runner: _Runner, form: str) -> None:
    script = "i=0; while [ $i -lt 400 ]; do printf '%0499d\\n' $i; i=$((i+1)); done"
    assert runner.cli("start", "--name", "big", "--wait", "--", "sh", "-c", script).returncode == 0

    result = runner.cli(form, "big", "--lines", "400")

    assert result.returncode == 0, result.diagnostic()
    printed = result.stdout.encode("utf-8")
    assert len(printed) <= 24 * 1024, f"{form} printed {len(printed)} bytes"
    lines = result.stdout.splitlines()
    assert lines[-1] == f"{399:0499d}", "the newest line must be kept when the bound cuts output"
    assert all(len(line) <= 500 for line in lines)


# ---------------------------------------------------------------------------
# interface
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("gated", True),
        ("pre-merge", True),
        ("a.b_c-9", True),
        ("n" * 40, True),
        ("n" * 41, False),
        ("", False),
        ("a b", False),
        ("a/b", False),
        (".", False),
        ("..", False),
    ],
)
def test_name_problem_accepts_only_the_documented_names(name: str, valid: bool) -> None:
    assert (detached_run.name_problem(name) is None) is valid


def test_the_task_directory_is_the_task_id_or_no_task_and_the_uid() -> None:
    assert detached_run.task_dir_name({"PGAI_TASK_ID": "CODER-20260101-001-example"}) == "CODER-20260101-001-example"
    assert detached_run.task_dir_name({}) == f"no-task-{os.getuid()}"
    assert detached_run.task_dir_name({"PGAI_TASK_ID": "a/../b"}) == "a_.._b"


def test_help_names_stop_its_grace_and_the_supervisors_deadline(runner: _Runner) -> None:
    result = runner.raw("--help")

    assert result.returncode == 0, result.diagnostic()
    text = " ".join(result.stdout.split())
    assert "stop NAME [--grace S]" in text
    assert "--grace S (stop) Seconds from SIGTERM to SIGKILL, a whole number from 0 to 120 (default 10)" in text
    assert "Deadline outside a dispatch: a job started with PGAI_AGENT_RUN_ID unset or empty" in text
    assert "[wake] max_task_seconds: SIGTERM to the job's process group, SIGKILL after 10 s" in text


def test_tail_lines_reads_the_end_of_a_file(tmp_path: pathlib.Path) -> None:
    log = tmp_path / "output.log"
    log.write_text("".join(f"{i}\n" for i in range(1, 1001)) + "partial", encoding="utf-8")

    assert detached_run.tail_lines(log, 3) == ["999", "1000", "partial"]
    assert detached_run.tail_lines(tmp_path / "absent.log", 3) == []
    assert detached_run.newest_line(log) == "partial"
