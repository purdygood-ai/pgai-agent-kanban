"""
test_run_detached.py
====================
team/scripts/run-detached.sh is the bash entry over
pgai_agent_kanban.lib.detached_run:

  1. --help exits 0 against an empty install root and names the five forms,
     their flags with defaults and limits, the exit codes, and that the
     state line, not the exit code, tells a runner error from the command's
     own status. A --help after -- belongs to the command.
  2. Every form reaches the module with --base set to the project temp dir
     (pgai_project_temp_dir: <temp root>/projects/<project>, or the temp
     root itself outside a project), so its job directory is
     <base>/detached/<task>/<name>/. start and wait get --seconds from
     kanban.cfg [testing] detached_wait_seconds unless --seconds is given;
     the other forms get no --seconds.
  3. The wait bound is --seconds, else the key, else 110; an invalid key
     value prints exactly one warning line and uses 110, and an absent key
     prints nothing on stderr.
  4. start --wait prints the state line and then waits exactly as wait
     does; the module's exit codes pass through unchanged.
  5. A second start of a running name exits 65; once the first has
     finished the same command replaces its directory.
  5a. A job started through the entry gets exactly the environment the
     entry was called with plus PGAI_DETACHED_RUN: no PYTHONPATH when the
     caller has none, the caller's own when it has one, and nothing the
     bootstrap or pp_run_ops sets for the module.
  6. The two documented lines -- start --name gated --wait -- bash
     team/scripts/run-gated-suites.sh, and start --name pre-merge --wait --
     bash team/scripts/run-unit-tests.sh --pre-merge -- each followed by
     wait <name> until the state line no longer reads running, finish. The
     final call prints the runner's whole closing summary, every line cut
     at 500 characters, and exits with the job's exit, which is the
     runner's own exit status. The gated suites' exit files match a direct
     run's on the same tree.

Every call runs the script with bash from a working directory under
tmp_path, against a sandboxed kanban root and temp root, with an
environment built from an explicit set. Every process a test starts
carries one marker variable with a value unique to the test, and teardown
kills whatever still carries it. The documented-line cases run the REAL
runners in the throwaway REPO_ROOT-shaped trees test_run_gated_suites.py
and test_runner_pre_merge.py build (logging stand-ins below the runners),
with [testing] workers = 1, so no pytest-xdist worker starts inside the
suite running this test. The gated-suites case runs under a temp dir whose
path alone is longer than the cut, so the closing summary's opening header
exercises the cut whatever the runners print.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import queue
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from typing import TextIO

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.process_progress import reap_processes_carrying_env, require_procfs
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.test_run_gated_suites import _both_runner_fixture, _run_owned
from tests.unit.test_runner_pre_merge import _build_git_fixture

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "run-detached.sh"
_MARK = "RUN_DETACHED_TEST_MARK"
_TASK = "test-task"
_PROJECT = "demo-project"
# Hang guard for one call; no verdict depends on it.
_CALL_HANG_SECONDS = 120
# Names a shell sets or changes in its own environment; left out of comparisons.
_SHELL_OWN_NAMES = frozenset({"_", "SHLVL", "PWD"})

# A stand-in for the module, found ahead of the real package on PYTHONPATH
# (pp_run_ops keeps a caller's PYTHONPATH entries first). It records the
# argument vector it was given and exits with STUB_EXIT.
_STUB_MODULE = """\
import json, os, sys
with open(os.environ["STUB_ARGV_FILE"], "w", encoding="utf-8") as fh:
    json.dump(sys.argv[1:], fh)
sys.exit(int(os.environ.get("STUB_EXIT", "0")))
"""


@dataclasses.dataclass(frozen=True)
class _Result:
    returncode: int
    stdout: str
    stderr: str
    seconds: float

    def diagnostic(self) -> str:
        return f"--- exit {self.returncode} ---\n--- stdout ---\n{self.stdout}\n--- stderr ---\n{self.stderr}"


@dataclasses.dataclass
class _Entry:
    root: pathlib.Path
    temp: pathlib.Path
    work: pathlib.Path
    env: dict

    def _popen(self, args: tuple[str, ...], env: dict | None) -> subprocess.Popen:
        """Start the script with *args* in its own session, stdout and stderr piped as text."""
        return subprocess.Popen(
            ["bash", str(_SCRIPT), *args],
            cwd=str(self.work),
            env=self.env if env is None else env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

    def run(self, *args: str, env: dict | None = None) -> _Result:
        """Run the script with *args*, reading its output to end-of-file."""
        began = time.monotonic()
        proc = self._popen(args, env)
        try:
            stdout, stderr = proc.communicate(timeout=_CALL_HANG_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise
        return _Result(proc.returncode, stdout, stderr, time.monotonic() - began)

    def run_releasing(self, *args: str, release: Callable[[], object], env: dict | None = None) -> _Result:
        """Run the script with *args*; call *release* once its first stdout line is read, then read to end-of-file.

        Every read waits at most the hang guard, so output that never comes
        fails the test instead of hanging it. *release* is not called when
        stdout ends without a line.
        """
        began = time.monotonic()
        lines: list[str] = []
        stderr: list[str] = []
        with self._popen(args, env) as proc:
            pending: queue.Queue[str | None] = queue.Queue()
            readers = [
                threading.Thread(target=_queue_lines, args=(proc.stdout, pending), daemon=True),
                threading.Thread(target=lambda: stderr.append(proc.stderr.read()), daemon=True),
            ]
            for reader in readers:
                reader.start()
            try:
                while (line := pending.get(timeout=_CALL_HANG_SECONDS)) is not None:
                    lines.append(line)
                    if len(lines) == 1:
                        release()
                proc.wait(timeout=_CALL_HANG_SECONDS)
            except (queue.Empty, subprocess.TimeoutExpired):
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                pytest.fail(f"run-detached.sh {' '.join(args)}: no end within {_CALL_HANG_SECONDS}s; stdout: {lines}")
            finally:
                for reader in readers:
                    reader.join(timeout=_CALL_HANG_SECONDS)
        return _Result(proc.returncode, "".join(lines), "".join(stderr), time.monotonic() - began)

    @property
    def base(self) -> pathlib.Path:
        """The project temp dir pgai_project_temp_dir resolves for _PROJECT."""
        return self.temp / "projects" / _PROJECT

    def job(self, name: str) -> pathlib.Path:
        return self.base / "detached" / _TASK / name

    def write_cfg(self, text: str) -> pathlib.Path:
        cfg = self.root / "kanban.cfg"
        cfg.write_text(text, encoding="utf-8")
        return cfg


@pytest.fixture
def entry(tmp_path: pathlib.Path):
    require_procfs("run-detached.sh")
    mark = uuid.uuid4().hex
    root = tmp_path / "kanban"
    temp = tmp_path / "tmp"
    work = tmp_path / "work"
    for path in (root, temp, work):
        path.mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp),
            "PGAI_PROJECT_NAME": _PROJECT,
            "PGAI_TASK_ID": _TASK,
            "PGAI_AGENT_RUN_ID": f"agent-run-{mark}",
            _MARK: mark,
        },
    )
    yield _Entry(root=root, temp=temp, work=work, env=env)
    reap_processes_carrying_env(_MARK, mark)


@pytest.fixture
def stub(entry: _Entry, tmp_path: pathlib.Path):
    """Point the entry at the argv-recording module; return a reader of the argv it got."""
    package = tmp_path / "stub" / "pgai_agent_kanban"
    (package / "lib").mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "lib" / "__init__.py").write_text("", encoding="utf-8")
    (package / "lib" / "detached_run.py").write_text(_STUB_MODULE, encoding="utf-8")
    argv_file = tmp_path / "argv.json"
    entry.env.update(PYTHONPATH=str(package.parent), STUB_ARGV_FILE=str(argv_file))

    def _argv() -> list[str]:
        return json.loads(argv_file.read_text(encoding="utf-8"))

    return _argv


def _queue_lines(stream: TextIO, into: queue.Queue) -> None:
    """Put each line of *stream* on *into*, then None at end-of-file."""
    for line in stream:
        into.put(line)
    into.put(None)


def _state(line: str, name: str) -> str:
    """The state word of a state line for job *name*."""
    prefix = f"run {name}: "
    assert line.startswith(prefix), line
    return line[len(prefix) :].split()[0]


# ---------------------------------------------------------------------------
# --help
# ---------------------------------------------------------------------------


def test_help_exits_zero_against_an_empty_install_root_and_names_the_contract(entry: _Entry) -> None:
    result = entry.run("--help")

    assert result.returncode == 0, result.diagnostic()
    assert list(entry.root.iterdir()) == [], "--help wrote into the install root"
    text = " ".join(result.stdout.split())
    for form in (
        "start [--name N] [--wait] [--seconds S] [--lines L] -- COMMAND [ARG...]",
        "wait NAME [--seconds S] [--lines L]",
        "status NAME",
        "tail NAME [--lines L]",
        "stop NAME [--grace S]",
    ):
        assert f"run-detached.sh {form}" in text, form
    for limit in (
        "at most 40 characters",
        "from 1 to 3600",
        "[testing] detached_wait_seconds, else 110",
        "1 to 400 (default 60)",
        "0 to 120 (default 10)",
        "cut at 500 characters",
        "at most 24 KB",
    ):
        assert limit in text, limit
    for code in (
        "64 usage error",
        "65 start: the name is still running",
        "66 no job of that name",
        "67 the job is lost",
    ):
        assert code in text, code
    assert "0 wait, status, start or stop while the job is running" in text
    assert "command's status wait, status, start --wait or stop once the job finished" in text
    assert "the state line, not the exit code, tells a runner error from the command's own status" in text


def test_help_needs_no_kanban_root_at_all(entry: _Entry) -> None:
    env = {k: v for k, v in entry.env.items() if k not in ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT")}

    result = entry.run("wait", "-h", env=env)

    assert result.returncode == 0, result.diagnostic()
    assert result.stdout.startswith("run-detached.sh\n"), result.diagnostic()
    assert result.stderr == "", result.diagnostic()


def test_help_after_the_double_dash_belongs_to_the_command(entry: _Entry, stub) -> None:
    result = entry.run("start", "--name", "h", "--", "mytool", "--help")

    assert result.returncode == 0, result.diagnostic()
    assert result.stdout == "", "the script printed its own help for the command's --help"
    assert stub()[-2:] == ["mytool", "--help"]


# ---------------------------------------------------------------------------
# What reaches the module
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            ["start", "--name", "gated", "--wait", "--", "sh", "-c", "true"],
            ["start", "--seconds", "110", "--name", "gated", "--wait", "--", "sh", "-c", "true"],
            id="start",
        ),
        pytest.param(
            ["wait", "gated", "--lines", "5"], ["wait", "--seconds", "110", "gated", "--lines", "5"], id="wait"
        ),
        pytest.param(["status", "gated"], ["status", "gated"], id="status"),
        pytest.param(["tail", "gated", "--lines", "5"], ["tail", "gated", "--lines", "5"], id="tail"),
        pytest.param(["stop", "gated", "--grace", "3"], ["stop", "gated", "--grace", "3"], id="stop"),
    ],
)
def test_each_form_reaches_the_module_with_the_project_temp_dir_as_base(
    entry: _Entry, stub, args: list[str], expected: list[str]
) -> None:
    result = entry.run(*args)

    assert result.returncode == 0, result.diagnostic()
    assert stub() == ["--base", str(entry.base), *expected]
    assert result.stderr == "", result.diagnostic()


def test_outside_a_project_the_base_is_the_install_wide_temp_root(entry: _Entry, stub) -> None:
    env = {k: v for k, v in entry.env.items() if k != "PGAI_PROJECT_NAME"}

    result = entry.run("status", "gated", env=env)

    assert result.returncode == 0, result.diagnostic()
    assert stub() == ["--base", str(entry.temp), "status", "gated"]


@pytest.mark.parametrize("status", [0, 3, 64, 65, 66, 67, 71])
def test_the_modules_exit_status_passes_through_unchanged(entry: _Entry, stub, status: int) -> None:
    entry.env["STUB_EXIT"] = str(status)

    assert entry.run("status", "gated").returncode == status


# ---------------------------------------------------------------------------
# The wait bound: --seconds, else [testing] detached_wait_seconds, else 110
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cfg_text", "args", "seconds"),
    [
        pytest.param(None, ["wait", "j"], "110", id="no_cfg_file"),
        pytest.param("[testing]\nworkers = 3\n", ["wait", "j"], "110", id="key_absent"),
        pytest.param("[testing]\ndetached_wait_seconds = 45\n", ["wait", "j"], "45", id="key"),
        pytest.param("[testing]\ndetached_wait_seconds = 45\n", ["wait", "j", "--seconds", "7"], None, id="flag_wins"),
        pytest.param("[testing]\ndetached_wait_seconds = 45\n", ["wait", "--seconds=7", "j"], None, id="flag_equals"),
    ],
)
def test_the_wait_bound_is_the_flag_else_the_key_else_110(
    entry: _Entry, stub, cfg_text: str | None, args: list[str], seconds: str | None
) -> None:
    if cfg_text is not None:
        entry.write_cfg(cfg_text)

    result = entry.run(*args)

    assert result.returncode == 0, result.diagnostic()
    assert result.stderr == "", "a valid or absent key must print nothing on stderr"
    injected = ["wait", "--seconds", seconds] if seconds else ["wait"]
    assert stub() == ["--base", str(entry.base), *injected, *args[1:]]


@pytest.mark.parametrize("raw", ["0", "3601", "abc", "-5", "1.5", "10s", "99999999999999999999"])
def test_an_invalid_key_warns_once_and_uses_110(entry: _Entry, stub, raw: str) -> None:
    cfg = entry.write_cfg(f"[testing]\ndetached_wait_seconds = {raw}\n")

    result = entry.run("wait", "j")

    assert result.returncode == 0, result.diagnostic()
    assert stub() == ["--base", str(entry.base), "wait", "--seconds", "110", "j"]
    lines = result.stderr.splitlines()
    assert len(lines) == 1, result.diagnostic()
    assert "WARNING" in lines[0] and f"'{raw}'" in lines[0] and str(cfg) in lines[0], lines[0]
    assert "1 to 3600" in lines[0] and "110" in lines[0], lines[0]


def test_an_invalid_key_is_not_read_when_the_flag_is_given(entry: _Entry, stub) -> None:
    entry.write_cfg("[testing]\ndetached_wait_seconds = abc\n")

    result = entry.run("start", "--seconds", "5", "--wait", "--", "true")

    assert result.returncode == 0, result.diagnostic()
    assert result.stderr == "", result.diagnostic()
    assert stub() == ["--base", str(entry.base), "start", "--seconds", "5", "--wait", "--", "true"]


def test_the_key_bounds_a_real_wait(entry: _Entry) -> None:
    entry.write_cfg("[testing]\ndetached_wait_seconds = 2\n")
    assert entry.run("start", "--name", "long", "--", "sleep", "30").returncode == 0

    result = entry.run("wait", "long")

    assert result.returncode == 0, result.diagnostic()
    assert 2 <= result.seconds <= 5, f"wait with the key at 2 returned after {result.seconds:.2f}s"
    assert _state(result.stdout.splitlines()[0], "long") == "running", result.diagnostic()


def test_an_invalid_key_still_waits_for_a_job_that_ends_inside_110_seconds(entry: _Entry) -> None:
    entry.write_cfg("[testing]\ndetached_wait_seconds = soon\n")
    assert entry.run("start", "--name", "short", "--", "sleep", "3").returncode == 0

    result = entry.run("wait", "short")

    assert result.returncode == 0, result.diagnostic()
    assert _state(result.stdout.splitlines()[0], "short") == "finished", result.diagnostic()
    assert len(result.stderr.splitlines()) == 1, result.diagnostic()


# ---------------------------------------------------------------------------
# Real jobs through the entry
# ---------------------------------------------------------------------------


def test_start_returns_at_once_with_its_job_under_the_project_temp_dir(entry: _Entry) -> None:
    result = entry.run("start", "--name", "sleeper", "--", "sleep", "30")

    assert result.returncode == 0, result.diagnostic()
    assert result.seconds < 2, f"start held its output open for {result.seconds:.2f}s\n{result.diagnostic()}"
    log = entry.job("sleeper") / "output.log"
    assert result.stdout.splitlines() == [result.stdout.splitlines()[0]], result.diagnostic()
    assert result.stdout.startswith("run sleeper: running elapsed="), result.diagnostic()
    assert result.stdout.strip().endswith(f"log={log}"), result.diagnostic()
    for name in ("command", "pgid", "supervisor", "started", "output.log"):
        assert (entry.job("sleeper") / name).is_file(), name


def test_start_wait_prints_the_state_line_then_waits_as_wait_does(entry: _Entry) -> None:
    # The job cannot end until the go file exists, and the test creates it only
    # after reading start's first line, so that line always reads running. The
    # module's stdout is unbuffered for this call so the line reaches the pipe
    # while the job still waits.
    go = entry.work / "go"
    job = 'while [ ! -e go ]; do sleep 0.05; done\necho "from $(pwd)"\necho second\nexit 3\n'
    (entry.work / "job.sh").write_text(job, encoding="utf-8")

    command = ("start", "--name", "gated", "--wait", "--", "sh", "job.sh")
    started = entry.run_releasing(*command, release=go.touch, env={**entry.env, "PYTHONUNBUFFERED": "1"})
    waited = entry.run("wait", "gated")

    assert started.returncode == 3, started.diagnostic()
    assert waited.returncode == 3, waited.diagnostic()
    lines = started.stdout.splitlines()
    assert _state(lines[0], "gated") == "running", started.diagnostic()
    assert lines[1:] == waited.stdout.splitlines(), f"{started.diagnostic()}\n{waited.diagnostic()}"
    assert lines[1].startswith("run gated: finished exit=3 "), started.diagnostic()
    assert lines[2:] == [f"from {entry.work}", "second"], started.diagnostic()


@pytest.mark.parametrize("pythonpath", [None, "/x"], ids=["pythonpath-unset", "pythonpath-set"])
def test_the_job_gets_the_callers_environment_plus_its_run_id_and_nothing_else(
    entry: _Entry, pythonpath: str | None
) -> None:
    caller = {k: v for k, v in entry.env.items() if k != "PYTHONPATH"}
    if pythonpath is not None:
        caller["PYTHONPATH"] = pythonpath

    result = entry.run("start", "--name", "env", "--wait", "--", "sh", "-c", "env -0 > job.env", env=caller)

    assert result.returncode == 0, result.diagnostic()
    dumped = (entry.work / "job.env").read_text(encoding="utf-8").split("\0")
    job = dict(item.partition("=")[::2] for item in dumped if item)
    supervisor_pid, supervisor_start = (entry.job("env") / "supervisor").read_text(encoding="utf-8").split()
    run_id = f"{_TASK}/env/{supervisor_pid}.{supervisor_start}"
    expected = {**caller, "PGAI_DETACHED_RUN": run_id}
    without_shell_names = {k: v for k, v in job.items() if k not in _SHELL_OWN_NAMES}
    assert without_shell_names == {k: v for k, v in expected.items() if k not in _SHELL_OWN_NAMES}
    assert job.get("PYTHONPATH") == pythonpath


def test_status_tail_and_stop_reach_the_job(entry: _Entry) -> None:
    script = "i=1; while [ $i -le 8 ]; do echo line$i; i=$((i+1)); done; exec sleep 30"
    assert entry.run("start", "--name", "svc", "--", "sh", "-c", script).returncode == 0
    entry.run("wait", "svc", "--seconds", "1")

    status = entry.run("status", "svc")
    tail = entry.run("tail", "svc", "--lines", "3")
    stopped = entry.run("stop", "svc", "--grace", "2")

    assert status.returncode == 0 and _state(status.stdout.strip(), "svc") == "running", status.diagnostic()
    assert (tail.returncode, tail.stdout.splitlines()) == (0, ["line6", "line7", "line8"]), tail.diagnostic()
    assert stopped.returncode == 128 + signal.SIGTERM, stopped.diagnostic()
    assert _state(stopped.stdout.strip(), "svc") == "stopped", stopped.diagnostic()


def test_runner_errors_exit_64_and_66_with_a_one_line_reason(entry: _Entry) -> None:
    usage = entry.run("start", "--name", "bad")
    unknown = entry.run("status", "nobody")

    for result, status, key in ((usage, 64, "detached_run.usage"), (unknown, 66, "detached_run.unknown_name")):
        assert result.returncode == status, result.diagnostic()
        contract = parse_error_contract(result.stderr)
        assert contract is not None and contract["error"] == key, result.diagnostic()
        assert "\n" not in contract["message"], result.diagnostic()


def test_a_running_name_is_refused_65_and_replaced_once_finished(entry: _Entry) -> None:
    command = ("start", "--name", "gated", "--", "sleep", "3")
    assert entry.run(*command).returncode == 0
    pgid = entry.job("gated") / "pgid"
    first = pgid.read_text(encoding="utf-8")

    refused = entry.run(*command)

    assert refused.returncode == 65, refused.diagnostic()
    contract = parse_error_contract(refused.stderr)
    assert contract is not None and contract["error"] == "detached_run.name_running", refused.diagnostic()
    assert pgid.read_text(encoding="utf-8") == first, "a refused start changed the running job's directory"

    finished = entry.run("wait", "gated", "--seconds", "30")
    assert _state(finished.stdout.splitlines()[0], "gated") == "finished", finished.diagnostic()
    replaced = entry.run(*command)

    assert replaced.returncode == 0, replaced.diagnostic()
    assert _state(replaced.stdout.strip(), "gated") == "running", replaced.diagnostic()
    assert not (entry.job("gated") / "exit").exists(), "the finished job's exit survived the replacement"
    assert pgid.read_text(encoding="utf-8") != first


# ---------------------------------------------------------------------------
# The documented lines, on fixture trees, through wait
# ---------------------------------------------------------------------------

# Each case sets the wait bound to 1 s, so start --wait returns while the
# runner is still running and the documented follow-up, wait <name>, is the
# call that sees it end. Hang guard for the whole wait loop; no verdict
# depends on it.
_FIXTURE_WAIT_BOUND = "detached_wait_seconds = 1\n"
_WAIT_LOOP_HANG_SECONDS = 600
_LINE_CUT = 500
# Three path components (each under the 255-byte name limit) that make the
# gated case's temp dir longer than the cut on their own. run-gated-suites.sh
# opens each "Last 20 lines of the <suite> log (<temp>/<suite>.log):" block
# with that path, so the header line opening the closing summary is longer
# than 500 characters whatever the runners print inside the blocks.
_LONG_TEMP_PART = "temp_dir_named_long_enough_to_carry_the_log_header_past_the_cut_" * 3
_LONG_TEMP_PARTS = (_LONG_TEMP_PART,) * 3


def _wait_until_not_running(entry: _Entry, name: str, started: _Result) -> list[_Result]:
    """Repeat wait *name*, as documented, until the state line no longer reads running.

    Returns every call in order, *started* first; the last is the one whose
    state line reads something other than running.
    """
    calls = [started]
    deadline = time.monotonic() + _WAIT_LOOP_HANG_SECONDS
    while True:
        result = calls[-1]
        state_lines = [line for line in result.stdout.splitlines() if line.startswith(f"run {name}: ")]
        assert state_lines, result.diagnostic()
        if _state(state_lines[-1], name) != "running":
            return calls
        assert time.monotonic() < deadline, f"{name} still running after {len(calls)} calls\n{result.diagnostic()}"
        calls.append(entry.run("wait", name))


def _log_lines(log: pathlib.Path) -> list[str]:
    """The job's output.log as lines, read the way the runner module reads them."""
    lines = log.read_bytes().split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    return [raw.decode("utf-8", "replace").rstrip("\r") for raw in lines]


def _closing_summary(log: pathlib.Path, opener: str, *, back: int = 0) -> list[str]:
    """The lines of *log*, uncut, from the first line starting with *opener*
    (moved *back* lines earlier) to the end."""
    lines = _log_lines(log)
    starts = [index for index, line in enumerate(lines) if line.startswith(opener)]
    assert starts and starts[0] >= back, f"no closing summary in {log}:\n" + "\n".join(lines[-80:])
    return lines[starts[0] - back :]


def _assert_final_output(final: _Result, name: str, summary: list[str]) -> None:
    """*final* reads finished and ends with *summary*, each line cut at 500 characters."""
    lines = final.stdout.splitlines()
    assert lines and lines[0].startswith(f"run {name}: finished "), final.diagnostic()
    expected = [line[:_LINE_CUT] for line in summary]
    assert lines[-len(expected) :] == expected, (
        "the final wait must end with the runner's whole closing summary\n"
        + "\n".join(["--- expected ---", *expected, "--- printed ---", *lines])
    )
    assert all(len(line) <= _LINE_CUT for line in lines), final.diagnostic()


def _in_repo(entry: _Entry, repo: pathlib.Path, tmp_path: pathlib.Path, testing_cfg: str) -> _Entry:
    """*entry* working from the fixture *repo*, with [testing] *testing_cfg*
    and the GATE_LOG the fixture's logging stand-ins append to."""
    entry.write_cfg(f"[testing]\n{testing_cfg}{_FIXTURE_WAIT_BOUND}")
    gate_log = tmp_path / "gate.log"
    gate_log.touch()
    entry.env["GATE_LOG"] = str(gate_log)
    return dataclasses.replace(entry, work=repo)


def test_the_documented_gated_suites_line_finishes_through_wait(entry: _Entry, tmp_path: pathlib.Path) -> None:
    """One passing and one failing test per suite, so both suites fail and
    the closing summary holds both 'Last 20 lines' blocks. The detached run's
    temp dir is longer than the cut, so the unit block's header line is too."""
    long_temp = tmp_path.joinpath(*_LONG_TEMP_PARTS)
    long_temp.mkdir(parents=True)
    entry = dataclasses.replace(entry, temp=long_temp, env={**entry.env, "PGAI_AGENT_KANBAN_TEMP_DIR": str(long_temp)})
    team = _both_runner_fixture(tmp_path, integration_fails=True)
    (team / "tests" / "unit" / "test_fixture_unit_fails.py").write_text(
        "def test_fixture_unit_fails():\n    assert False, 'unit fixture failure'\n", encoding="utf-8"
    )
    (team / "tests" / "integration" / "test_fixture_integration_passes.py").write_text(
        "def test_fixture_integration_passes():\n    assert True\n", encoding="utf-8"
    )
    in_repo = _in_repo(entry, team.parent, tmp_path, "workers = 1\n")

    started = in_repo.run("start", "--name", "gated", "--wait", "--", "bash", "team/scripts/run-gated-suites.sh")
    calls = _wait_until_not_running(in_repo, "gated", started)

    direct_temp = tmp_path / "direct_tmp"
    direct_temp.mkdir()
    direct = _run_owned(
        ["bash", "team/scripts/run-gated-suites.sh"],
        {**entry.env, "PGAI_AGENT_KANBAN_TEMP_DIR": str(direct_temp)},
        team.parent,
        _WAIT_LOOP_HANG_SECONDS,
    )

    assert len(calls) >= 2, "start --wait with a 1 s bound saw the gated suites end; no wait ran"
    final = calls[-1]
    assert direct.returncode == 1, f"exit={direct.returncode}\n{direct.stdout}\n{direct.stderr}"
    job = entry.job("gated")
    assert (job / "exit").read_text(encoding="utf-8") == f"{direct.returncode}\n"
    assert final.returncode == direct.returncode, final.diagnostic()
    summary = _closing_summary(job / "output.log", "Last 20 lines of the ")
    _assert_final_output(final, "gated", summary)
    # The header names the log under the long temp dir; run-gated-suites.sh
    # prints it before the tail, so no runner output can push it out.
    assert summary[0].startswith("Last 20 lines of the unit log (") and len(summary[0]) > _LINE_CUT, (
        f"the unit log header was not long enough to exercise the cut: {len(summary[0])} characters"
    )
    for suite in ("unit", "integration"):
        assert any(line.startswith(f"Last 20 lines of the {suite} log (") for line in summary), summary
        detached_exit = (entry.temp / f"{suite}.exit").read_text(encoding="utf-8")
        assert detached_exit == (direct_temp / f"{suite}.exit").read_text(encoding="utf-8") == "1\n", suite
    gated_line = "Gated suites: unit exit 1, integration exit 1 -> exit 1"
    assert summary[-1] == gated_line, summary
    assert gated_line in direct.stdout.splitlines(), direct.stdout


@pytest.mark.parametrize(
    ("greet_change", "status", "verdict"),
    [
        pytest.param("#!/usr/bin/env bash\necho hello there\n", 0, "Pre-merge checks PASSED", id="passed"),
        pytest.param("#!/usr/bin/env bash\necho goodbye\n", 1, "Pre-merge checks FAILED (exit code: 1)", id="failed"),
    ],
)
def test_the_documented_pre_merge_line_finishes_through_wait(
    entry: _Entry, tmp_path: pathlib.Path, greet_change: str, status: int, verdict: str
) -> None:
    """The change keeps the affected unit test passing, or breaks it."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    repo = _build_git_fixture(tmp_path, home, greet_change=greet_change)
    in_repo = _in_repo(entry, repo, tmp_path, "workers = 1\npre_merge_affected_cap = 7\n")

    started = in_repo.run(
        "start", "--name", "pre-merge", "--wait", "--", "bash", "team/scripts/run-unit-tests.sh", "--pre-merge"
    )
    calls = _wait_until_not_running(in_repo, "pre-merge", started)

    assert len(calls) >= 2, "start --wait with a 1 s bound saw the pre-merge run end; no wait ran"
    final = calls[-1]
    job = entry.job("pre-merge")
    runner_exit = (entry.temp / "pre-merge.exit").read_text(encoding="utf-8")
    assert runner_exit == f"{status}\n", runner_exit
    assert (job / "exit").read_text(encoding="utf-8") == runner_exit
    assert final.returncode == status, final.diagnostic()
    # The summary block opens with a rule line, then its "pre-merge summary" title.
    summary = _closing_summary(job / "output.log", "pre-merge summary", back=1)
    _assert_final_output(final, "pre-merge", summary)
    assert summary[0] == "=" * 72, summary
    closing = "pre-merge: PASS -- all 13 check(s) passed" if status == 0 else "pre-merge: FAIL -- 1 of 13 check(s)"
    assert any(line.startswith(closing) for line in summary), summary
    assert any(line.startswith(verdict) for line in summary), summary
