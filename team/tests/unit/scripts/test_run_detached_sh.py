"""Tests of ``scripts/run-detached.sh``: jobs that outlive their caller but not their dispatch."""

from __future__ import annotations

import os
import pathlib
import shlex
import signal
from collections.abc import Iterator

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_liveness import is_alive
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[3]


class Jobs:
    """``run-detached.sh`` on a kanban root of the test's own, and a job that runs until the test ends it."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban"
        self.root.mkdir()
        self.jobs = tmp_path / "temp/detached"
        self.gate = tmp_path / "gate"
        os.mkfifo(self.gate)
        self.pid_file = tmp_path / "job.pid"
        self.set_cfg("")
        self.env = build_scrubbed_env(
            home_dir=tmp_path / "home",
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
                "KILL_GRACE_SECONDS": "1",
            },
        )
        # Prints its pid, then waits for a line on the gate.
        held = f"echo $$ > {self.pid_file}.new; mv {self.pid_file}.new {self.pid_file}; read -r _ < {self.gate}"
        self.held = ["bash", "-c", f"{held}; echo the last line; exit 3"]

    def set_cfg(self, text: str) -> None:
        (self.root / "kanban.cfg").write_text(text, encoding="utf-8")

    def command(self, *args: str) -> str:
        return shlex.join(["bash", "scripts/run-detached.sh", *args])

    def run(self, *args: str) -> BashResult:
        return run_bash(self.tmp_path, self.command(*args), base_env=self.env)

    @property
    def held_pid(self) -> int:
        """The pid of the held job, once it runs."""
        wait_until(self.pid_file.exists, what="the job's start")
        return int(self.pid_file.read_text(encoding="utf-8"))

    def release(self) -> None:
        self.gate.write_text("go\n", encoding="utf-8")

    def recorded_pid(self, name: str, record: str) -> int:
        (path,) = self.jobs.glob(f"*/{name}/{record}")
        return int(path.read_text(encoding="utf-8").split()[0])

    def end_all(self) -> None:
        for record in self.jobs.glob("*/*/pgid") if self.jobs.is_dir() else ():
            pid = int(record.read_text(encoding="utf-8").split()[0])
            if is_alive(pid):
                os.killpg(pid, signal.SIGKILL)


@pytest.fixture
def jobs(tmp_path: pathlib.Path) -> Iterator[Jobs]:
    held = Jobs(tmp_path)
    try:
        yield held
    finally:
        held.end_all()


@pytest.mark.rule("DISP-14")
def test_a_job_keeps_running_after_the_call_that_started_it_and_its_end_is_kept_for_a_later_wait(
    jobs,
):
    started = jobs.run("start", "--name", "suite", "--", *jobs.held)
    assert started.returncode == 0, started.stderr
    assert started.stdout.startswith("run suite: running")
    assert is_alive(jobs.held_pid)

    jobs.release()
    ended = jobs.run("wait", "suite", "--seconds", "20")

    assert ended.returncode == 3
    assert ended.stdout.startswith("run suite: finished exit=3")
    assert ended.stdout.splitlines()[-1] == "the last line"


@pytest.mark.rule("DISP-14")
def test_a_job_is_stopped_when_its_dispatch_ends(jobs, process_holder):
    script = f"""
log() {{ :; }}
source scripts/lib/agent_run_reap.sh
agent_run_begin CODER-20260115-001-task
{jobs.command("start", "--name", "suite", "--", *jobs.held)}
read -r _
agent_run_end 1
"""
    dispatch = process_holder.start(["bash", "-c", script], env=jobs.env, cwd=_TEAM)
    job = jobs.held_pid
    assert is_alive(job)

    dispatch.communicate(b"the agent is done\n", timeout=20)

    assert dispatch.returncode == 0
    assert not is_alive(job)


@pytest.mark.rule("DISP-14")
def test_a_job_is_stopped_when_the_wake_that_runs_its_dispatch_is_killed(jobs, process_holder):
    script = f"""
log() {{ :; }}
source scripts/lib/script_common.sh
source scripts/lib/agent_run_reap.sh
trap 'cleanup_on_exit TERM' TERM
agent_run_begin CODER-20260115-001-task
{jobs.command("start", "--name", "suite", "--", *jobs.held)}
read -r _
"""
    wake = process_holder.start(["bash", "-c", script], env=jobs.env, cwd=_TEAM)
    job = jobs.held_pid

    wake.terminate()

    wait_until(lambda: not is_alive(job), limit=20, what="the job's end")


@pytest.mark.rule("DISP-14")
def test_a_job_started_outside_a_dispatch_is_stopped_after_the_task_limit(jobs):
    jobs.set_cfg("[wake]\nmax_task_seconds = 1\n")

    ended = jobs.run("start", "--name", "suite", "--wait", "--seconds", "20", "--", *jobs.held)

    assert ended.returncode == 128 + signal.SIGTERM, ended.stdout
    assert not is_alive(jobs.held_pid)


@pytest.mark.rule("DISP-14")
@pytest.mark.parametrize(
    ("configured", "flags"),
    [("", ["--seconds", "1"]), ("[testing]\ndetached_wait_seconds = 1\n", [])],
    ids=["given on the command line", "configured"],
)
def test_a_wait_returns_at_its_bound_while_the_job_runs_on(jobs, configured, flags):
    jobs.set_cfg(configured)
    jobs.run("start", "--name", "suite", "--", *jobs.held)

    waited = jobs.run("wait", "suite", *flags)

    assert waited.returncode == 0, waited.stderr
    assert waited.stdout.startswith("run suite: running")
    assert is_alive(jobs.held_pid)


@pytest.mark.rule("DISP-14")
@pytest.mark.parametrize(
    ("situation", "args", "code"),
    [
        ("no job", ["start", "--name", "suite"], 64),
        ("a running job", ["start", "--name", "suite", "--", "true"], 65),
        ("no job", ["status", "suite"], 66),
        ("a lost job", ["status", "suite"], 67),
        ("no room for the job", ["start", "--name", "suite", "--", "true"], 71),
    ],
    ids=[
        "usage error",
        "name still running",
        "no such job",
        "lost job",
        "no job directory",
    ],
)
def test_each_runner_error_has_an_exit_code_of_its_own(jobs, situation, args, code):
    if situation in ("a running job", "a lost job"):
        jobs.run("start", "--name", "suite", "--", *jobs.held)
        job = jobs.held_pid
    if situation == "a lost job":
        os.kill(jobs.recorded_pid("suite", "supervisor"), signal.SIGKILL)
        os.killpg(job, signal.SIGKILL)
        wait_until(lambda: not is_alive(job), what="the job's end")
    if situation == "no room for the job":
        jobs.jobs.parent.mkdir()
        jobs.jobs.write_text("a file where the job directories go\n", encoding="utf-8")

    result = jobs.run(*args)

    assert result.returncode == code, result.stdout


@pytest.mark.rule("DISP-14")
def test_a_command_s_own_status_is_told_from_a_runner_error_of_the_same_number(jobs):
    result = jobs.run(
        "start",
        "--name",
        "suite",
        "--wait",
        "--seconds",
        "20",
        "--",
        "bash",
        "-c",
        "exit 65",
    )

    assert result.returncode == 65
    assert result.stdout.splitlines()[-1].startswith("run suite: finished exit=65")
    assert "error:" not in result.stderr
