"""
test_container_up.py
====================
scripts/container-up.sh runs the kanban detached in one named container:

  * from nothing, it issues exactly one detached run named pgai-kanban, with
    --init (a reaping PID 1) and the HOME, kanban-root and temp-root mounts
    and environment lib/container_mounts.sh assembles -- the temp root from
    PGAI_AGENT_KANBAN_TEMP_DIR, the root's kanban.cfg [paths] or the default,
    created with mode 700 when absent -- then one scheduler start (the tmux session "pseudocron"),
    then reports the scheduler's confirmed heartbeat; a heartbeat that never
    comes is reported with a non-zero exit inside the bounded wait;
  * the session's command shows the scheduler's output in the pane and
    appends it to logs/pseudocron.log, and ends with the scheduler's exit
    status;
  * it is idempotent: a container already running with a live scheduler gets
    no run and no second scheduler; one running without a scheduler gets a
    scheduler and no run; a stopped one is removed and recreated;
  * cron XOR pseudocron: with a wake line of this kanban root in the user's
    crontab it refuses (exit 1, dual-channel) before any engine call, and
    the remedy it prints, run as printed, removes this root's wake, sweep
    and cleanup job lines and keeps another root's lines and every other
    line; another root's wake lines alone are no refusal;
  * without --build a missing image is refused with no run, build or pull;
    for pgai-kanban:latest or a flavor tag the remedy is the same command
    with --build, and it runs as printed; any other remedy names
    scripts/container-build.sh, never docker/build.sh; --flavor FLAVOR is
    short for --image-tag pgai-kanban:FLAVOR, and the two together are a
    usage error; --image-tag and --name override kanban.cfg [docker];
  * --build builds a missing kanban image through scripts/container-build.sh
    before the run (pgai-kanban:latest from the first declared flavor, with
    the default tag set to it), a present one not at all; --rebuild builds
    it even when present; a non-kanban image is never built or pulled, and a
    failed build stops the command before the run, naming the flavor;
  * an image whose configured entrypoint is not /entrypoint.sh is not a
    kanban image: it is refused before the run (and a running container of
    one before its scheduler starts); the remedy builds the flavor whose
    Dockerfile is built on that image, else the first declared flavor, runs
    as printed, and the images of the shipped flavors are accepted;
  * typing the command authorizes it: it runs with no PGAI_CONTAINER_TIER
    and no flag, and the variable and --operator-approved change nothing;
    inside an agent wake it prints SKIPPED and calls no engine, with or
    without the variable.

No test reaches a real engine or the real crontab. Every subprocess runs
with an environment built from an explicit set
(tests.fixtures.scrubbed_subprocess_env), a throwaway kanban root and HOME,
a fake engine (tests.fixtures.fake_container_engine) and a crontab stub
first on PATH. The checkout container-build.sh builds from is this tree
(PGAI_DEV_TREE_PATH), whose docker/build.sh runs against the fake engine. The operator runs carry neither PGAI_CONTAINER_TIER nor
PGAI_AGENT_WAKE_ACTIVE, which build_scrubbed_env never inherits.
"""

from __future__ import annotations

import pathlib
import shlex
import stat
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.container import lifecycle
from tests.fixtures.fake_container_engine import (
    FakeEngine,
    container,
    install_fake_crontab,
    scheduler_process,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_UP_SH = _TEAM_DIR / "scripts" / "container-up.sh"
_BUILD_CMD_SH = _TEAM_DIR / "scripts" / "container-build.sh"
_REPO_ROOT = _TEAM_DIR.parent
_CRONTAB_TEMPLATE = _TEAM_DIR / "templates" / "install" / "crontab-small.example"

_IMAGE = "pgai-kanban:latest"
_NAME = "pgai-kanban"
_SKIP_KEY = "key=container_tier.operator_only"


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"rc={result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _contract(stderr: str, error_prefix: str = "") -> dict:
    """The error/message/remedy fields of the dual-channel block in *stderr*:
    the first one, or with *error_prefix* the last whose error key starts with it
    (a nested container-build.sh prints its own block first)."""
    lines = stderr.splitlines()
    if error_prefix:
        starts = [
            i for i, line in enumerate(lines) if line.startswith("error:") and line[6:].strip().startswith(error_prefix)
        ]
        lines = lines[starts[-1] :] if starts else []
    fields = {}
    for line in lines:
        for key in ("error", "message", "remedy"):
            prefix = f"{key}:"
            if line.startswith(prefix) and key not in fields:
                fields[key] = line[len(prefix) :].strip()
    return fields


def _template_crontab(root: pathlib.Path | str) -> str:
    """The shipped crontab template, filled in for *root*."""
    text = _CRONTAB_TEMPLATE.read_text(encoding="utf-8")
    return (
        text.replace("__KANBAN_ROOT__", str(root))
        .replace("__PYTHON_PATH__", "/usr/bin")
        .replace("__CLAUDE_PATH__", "/usr/local/bin")
    )


def _template_wake_line(root: pathlib.Path) -> str:
    """The first wake-batch.sh job line the shipped crontab template carries."""
    for line in _CRONTAB_TEMPLATE.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "scripts/wake-batch.sh" in line:
            return line.replace("__KANBAN_ROOT__", str(root))
    raise AssertionError(f"{_CRONTAB_TEMPLATE} carries no wake-batch.sh line")


class _Sandbox:
    """A throwaway kanban root, HOME and temp dir, a fake engine and a
    crontab stub (no crontab unless a test installs one) first on PATH."""

    def __init__(self, tmp_path: pathlib.Path, root_name: str = "kanban_root") -> None:
        self.tmp = tmp_path
        self.root = (tmp_path / root_name).resolve()
        self.root.mkdir()
        self.home = (tmp_path / "home").resolve()
        self.home.mkdir()
        self.temp = tmp_path / "pgai_tmp"
        self.temp.mkdir()
        # The temp root container-up.sh resolves: PGAI_AGENT_KANBAN_TEMP_DIR
        # names self.temp unless a test drops the override.
        self.temp_root = self.temp.resolve()
        self.temp_override: str | None = str(self.temp)
        self.scratch_parent = tmp_path / "scratch"
        self.engine = FakeEngine(
            tmp_path / "engine",
            name="docker",
            scenario={
                "images": [_IMAGE],
                "scheduler": {"log": str(self.root / "logs" / "pseudocron.log"), "fires": True},
            },
        )
        self.cron_bin = tmp_path / "cron_bin"
        install_fake_crontab(self.cron_bin, None)
        # The interpreter running this test answers python3 inside the script.
        self.py_bin = tmp_path / "py_bin"
        self.py_bin.mkdir()
        (self.py_bin / "python3").symlink_to(pathlib.Path(sys.executable))

    @property
    def heartbeat_log(self) -> pathlib.Path:
        return self.root / "logs" / "pseudocron.log"

    def scenario(self, **changes) -> None:
        scenario = self.engine.scenario()
        scenario.update(changes)
        self.engine.set_scenario(scenario)

    def write_cfg(self, text: str) -> None:
        (self.root / "kanban.cfg").write_text(text, encoding="utf-8")

    def env(self, *, wake: bool = False, tier: str | None = None) -> dict:
        extra = {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_DEV_TREE_PATH": str(_REPO_ROOT),
            "PGAI_TEST_TEMP_PARENT": str(self.scratch_parent),
        }
        if self.temp_override is not None:
            extra["PGAI_AGENT_KANBAN_TEMP_DIR"] = self.temp_override
        if wake:
            extra["PGAI_AGENT_WAKE_ACTIVE"] = "1"
        if tier is not None:
            extra["PGAI_CONTAINER_TIER"] = tier
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=(self.engine.bin_dir, self.cron_bin, self.py_bin),
            extra_env=extra,
        )
        if not wake:
            assert "PGAI_AGENT_WAKE_ACTIVE" not in env
        if tier is None:
            assert "PGAI_CONTAINER_TIER" not in env
        return env

    def up(self, *args: str, wake: bool = False, tier: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(_UP_SH), *args],
            capture_output=True,
            text=True,
            env=self.env(wake=wake, tier=tier),
            cwd=str(self.tmp),
            timeout=60,
        )

    def commands(self) -> list[str]:
        return self.engine.commands()

    def calls_named(self, command: str) -> list[list[str]]:
        return [r["argv"] for r in self.engine.records() if r["command"] == command]

    def crontab_calls(self) -> list[str]:
        log = self.cron_bin / "crontab-calls.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> _Sandbox:
    return _Sandbox(tmp_path)


def _expected_mount_args(sb: _Sandbox) -> list[str]:
    home, root, temp = str(sb.home), str(sb.root), str(sb.temp_root)
    return [
        "-v",
        f"{home}:{home}",
        "-v",
        f"{root}:{root}",
        "-v",
        f"{temp}:{temp}",
        "-e",
        f"HOME={home}",
        "-e",
        f"PGAI_AGENT_KANBAN_ROOT_PATH={root}",
        "-e",
        f"PGAI_AGENT_KANBAN_TEMP_DIR={temp}",
    ]


def _assert_scheduler_start(argv: list[str], sb: _Sandbox, name: str = _NAME) -> None:
    assert argv[0] == "exec" and name in argv, argv
    tmux = argv[argv.index("tmux") :]
    assert tmux[:5] == ["tmux", "new", "-d", "-s", "pseudocron"], tmux
    command = tmux[5]
    assert f"python3 {sb.root}/scripts/pseudocron.py 2>&1 |" in command, command
    assert f"tee -a {sb.root}/logs/pseudocron.log" in command, command


_SCHEDULER_STAND_IN = """import subprocess, sys
print("pseudocron starting: 1 jobs loaded from pseudocron.cfg", file=sys.stderr)
print("2026-11-29T00:00:00Z fired (minute=00): scripts/wake-batch.sh --agent=pm", file=sys.stderr)
print("a line on stdout", flush=True)
subprocess.run(["bash", "-c", "echo a job line"], check=True)
sys.exit(7)
"""


# ---------------------------------------------------------------------------
# Fresh start: one run, one scheduler, a confirmed heartbeat
# ---------------------------------------------------------------------------


def test_fresh_start_runs_one_detached_container_then_one_scheduler_and_confirms_heartbeat(sandbox):
    result = sandbox.up()
    assert result.returncode == 0, _diagnostic(result)

    runs = sandbox.calls_named("run")
    assert len(runs) == 1, sandbox.commands()
    run = runs[0]
    # --init: the engine's init is PID 1 and reaps orphans, whatever the entrypoint ends in.
    assert run[:6] == ["run", "-d", "-i", "-t", "--init", "--name"] and run[6] == _NAME, run
    assert run[7:-1] == _expected_mount_args(sandbox), run
    assert run[-1] == _IMAGE

    starts = sandbox.calls_named("exec tmux")
    assert len(starts) == 1, sandbox.commands()
    _assert_scheduler_start(starts[0], sandbox)

    commands = sandbox.commands()
    assert commands.index("run") < commands.index("exec tmux"), commands
    assert not {"build", "pull", "rm"} & set(commands), commands
    assert "heartbeat confirmed" in result.stdout, _diagnostic(result)

    # One docker-use session records the whole run with its exit code.
    use_log = (sandbox.root / "logs" / "docker-use.log").read_text(encoding="utf-8")
    assert "START actor=operator" in use_log and "script=container-up.sh" in use_log, use_log
    assert "exit=0" in use_log, use_log


@pytest.mark.parametrize("source", ["default-root", "kanban-cfg-paths-with-a-space"])
def test_fresh_start_mounts_and_exports_the_resolved_temp_root_creating_it_mode_700(sandbox, source):
    """Without PGAI_AGENT_KANBAN_TEMP_DIR the temp root is the root's kanban.cfg
    [paths] one, else the default root (rebased under PGAI_TEST_TEMP_PARENT,
    so the live one is never touched); an absent one is created mode 700
    and a path holding a space reaches the engine as one argument."""
    sandbox.temp_override = None
    if source == "default-root":
        sandbox.temp_root = sandbox.scratch_parent / "pgai_kanban_tmp"
    else:
        parent = sandbox.tmp / "configured parent"
        sandbox.write_cfg(f"[paths]\ntmp_root = {parent}\ntmp_subdir = kanban temp\n")
        sandbox.temp_root = parent / "kanban temp"
    assert not sandbox.temp_root.exists()

    result = sandbox.up()
    assert result.returncode == 0, _diagnostic(result)

    runs = sandbox.calls_named("run")
    assert len(runs) == 1, sandbox.commands()
    assert runs[0][7:-1] == _expected_mount_args(sandbox), runs[0]
    assert stat.S_IMODE(sandbox.temp_root.stat().st_mode) == 0o700


def test_fresh_start_mounts_a_registered_projects_dev_tree_outside_the_home_folder(sandbox):
    tree = sandbox.tmp / "srv" / "checkouts" / "demo"
    tree.mkdir(parents=True)
    (sandbox.root / "projects.cfg").write_text("[project:demo]\npriority = 1\n", encoding="utf-8")
    (sandbox.root / "projects" / "demo").mkdir(parents=True)
    (sandbox.root / "projects" / "demo" / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {tree}\n", encoding="utf-8"
    )

    result = sandbox.up("--mount", "/srv/extra:/extra")

    assert result.returncode == 0, _diagnostic(result)
    run = sandbox.calls_named("run")[0]
    assert run[7:-1] == [*_expected_mount_args(sandbox), "-v", f"{tree}:{tree}", "-v", "/srv/extra:/extra"], run


def test_scheduler_session_shows_its_output_in_the_pane_and_appends_it_to_the_log(sandbox):
    """The session command, run the way tmux runs it (by sh -c), writes every
    scheduler line to its own stdout (the pane) and appends the same lines to
    logs/pseudocron.log, and exits with the scheduler's status, not tee's."""
    result = sandbox.up()
    assert result.returncode == 0, _diagnostic(result)
    tmux = sandbox.calls_named("exec tmux")[0]
    command = tmux[tmux.index("tmux") + 5]

    (sandbox.root / "scripts").mkdir()
    (sandbox.root / "scripts" / "pseudocron.py").write_text(_SCHEDULER_STAND_IN, encoding="utf-8")
    sandbox.heartbeat_log.write_text("an earlier line\n", encoding="utf-8")
    pane = subprocess.run(
        ["sh", "-c", command], capture_output=True, text=True, env=sandbox.env(), cwd=str(sandbox.root), timeout=30
    )

    lines = [
        "pseudocron starting: 1 jobs loaded from pseudocron.cfg",
        "2026-11-29T00:00:00Z fired (minute=00): scripts/wake-batch.sh --agent=pm",
        "a line on stdout",
        "a job line",
    ]
    assert pane.returncode == 7, _diagnostic(pane)
    assert pane.stdout.splitlines() == lines, _diagnostic(pane)
    assert sandbox.heartbeat_log.read_text(encoding="utf-8").splitlines() == ["an earlier line", *lines]


def test_unconfirmed_heartbeat_is_reported_non_zero_within_the_bounded_wait(sandbox):
    sandbox.scenario(scheduler={"log": str(sandbox.heartbeat_log), "fires": False})
    started = time.monotonic()
    result = sandbox.up("--heartbeat-timeout", "2")
    elapsed = time.monotonic() - started

    assert result.returncode == 1, _diagnostic(result)
    assert elapsed < 20, f"the bounded wait took {elapsed:.1f}s"
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.heartbeat_unconfirmed", _diagnostic(result)
    assert fields["remedy"] == f"tail -n 20 {sandbox.heartbeat_log}"
    assert "'ERROR pseudocron'" in fields["message"] and "'0 jobs loaded'" in fields["message"]
    assert "'0 vars loaded from' is not one" in fields["message"]
    assert "'pseudocron.already_running'" in fields["message"]
    assert "'pseudocron.lock_unavailable'" in fields["message"]
    assert len(sandbox.calls_named("run")) == 1
    assert len(sandbox.calls_named("exec tmux")) == 1


def test_heartbeat_from_an_earlier_scheduler_run_does_not_count(sandbox):
    sandbox.heartbeat_log.parent.mkdir(parents=True)
    sandbox.heartbeat_log.write_text(
        "2020-01-01T00:00:00Z fired (minute=00): scripts/wake-batch.sh --agent=pm\n", encoding="utf-8"
    )
    sandbox.scenario(scheduler={"log": str(sandbox.heartbeat_log), "fires": False})
    result = sandbox.up("--heartbeat-timeout", "0")
    assert result.returncode == 1, _diagnostic(result)
    assert _contract(result.stderr).get("error") == "container_up.heartbeat_unconfirmed"


# A heartbeat stamped after any start: the line another scheduler of the
# root, outside the container, appends to the shared log.
_OTHER_SCHEDULERS_HEARTBEAT = "2099-01-01T00:00:00Z fired (minute=00): scripts/wake-batch.sh --agent=pm\n"


def test_heartbeat_of_another_scheduler_does_not_confirm_a_refused_start(sandbox):
    sandbox.heartbeat_log.parent.mkdir(parents=True)
    sandbox.heartbeat_log.write_text(_OTHER_SCHEDULERS_HEARTBEAT, encoding="utf-8")
    sandbox.scenario(scheduler={"log": str(sandbox.heartbeat_log), "fires": False, "refused": True})

    result = sandbox.up("--heartbeat-timeout", "2")

    assert result.returncode == 1, _diagnostic(result)
    assert "is up" not in result.stdout, _diagnostic(result)
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.heartbeat_unconfirmed", _diagnostic(result)
    assert "'pseudocron.already_running'" in fields["message"], fields
    assert "inside the container" in fields["message"], fields
    # Left running for inspection.
    assert not {"stop", "rm", "kill"} & set(sandbox.commands()), sandbox.commands()
    assert sandbox.engine.scenario()["containers"][_NAME]["status"] == "running"


def test_heartbeat_with_this_roots_scheduler_running_in_the_container_confirms(sandbox):
    sandbox.heartbeat_log.parent.mkdir(parents=True)
    sandbox.heartbeat_log.write_text(_OTHER_SCHEDULERS_HEARTBEAT, encoding="utf-8")
    sandbox.scenario(scheduler={"log": str(sandbox.heartbeat_log), "fires": False})

    result = sandbox.up("--heartbeat-timeout", "2")

    assert result.returncode == 0, _diagnostic(result)
    assert "heartbeat confirmed at 2099-01-01T00:00:00" in result.stdout, _diagnostic(result)
    # One process listing, after the heartbeat was seen.
    assert sandbox.commands().count("exec ps") == 1, sandbox.commands()


def test_container_that_cannot_be_listed_during_the_wait_is_not_called_up(sandbox):
    sandbox.heartbeat_log.parent.mkdir(parents=True)
    sandbox.heartbeat_log.write_text(_OTHER_SCHEDULERS_HEARTBEAT, encoding="utf-8")
    sandbox.scenario(failures={"exec ps": {"exit": 1, "stderr": "Error: container is not running"}})

    result = sandbox.up("--heartbeat-timeout", "2")

    assert result.returncode == 1, _diagnostic(result)
    assert "is up" not in result.stdout, _diagnostic(result)
    assert "container is not running" in _contract(result.stderr).get("message", ""), _diagnostic(result)


# ---------------------------------------------------------------------------
# Idempotence
# ---------------------------------------------------------------------------


def test_running_container_with_live_scheduler_gets_no_run_and_no_second_scheduler(sandbox):
    sandbox.scenario(containers={_NAME: container(processes=[scheduler_process(40, sandbox.root)])})
    result = sandbox.up()

    assert result.returncode == 0, _diagnostic(result)
    assert "already running" in result.stdout, _diagnostic(result)
    assert sandbox.calls_named("run") == []
    assert sandbox.calls_named("exec tmux") == []


def test_second_invocation_issues_no_second_run_or_scheduler(sandbox):
    first = sandbox.up()
    assert first.returncode == 0, _diagnostic(first)
    second = sandbox.up()

    assert second.returncode == 0, _diagnostic(second)
    assert "already running" in second.stdout, _diagnostic(second)
    assert len(sandbox.calls_named("run")) == 1, sandbox.commands()
    assert len(sandbox.calls_named("exec tmux")) == 1, sandbox.commands()


def test_stopped_container_is_removed_and_recreated_with_one_run(sandbox):
    sandbox.scenario(containers={_NAME: container(status="exited")})
    result = sandbox.up()

    assert result.returncode == 0, _diagnostic(result)
    commands = sandbox.commands()
    assert sandbox.calls_named("rm") == [["rm", _NAME]], commands
    assert len(sandbox.calls_named("run")) == 1, commands
    assert commands.index("rm") < commands.index("run") < commands.index("exec tmux"), commands


def test_running_container_without_scheduler_gets_one_scheduler_and_no_run(sandbox):
    sandbox.scenario(containers={_NAME: container()})
    result = sandbox.up()

    assert result.returncode == 0, _diagnostic(result)
    assert sandbox.calls_named("run") == []
    starts = sandbox.calls_named("exec tmux")
    assert len(starts) == 1, sandbox.commands()
    _assert_scheduler_start(starts[0], sandbox)


@pytest.mark.parametrize("status", ["running", "exited"])
def test_container_of_another_install_gets_no_scheduler_and_is_not_removed(sandbox, status):
    other = sandbox.tmp / "other install"
    other.mkdir()
    env = [f"PGAI_AGENT_KANBAN_ROOT_PATH={other}"]
    sandbox.scenario(containers={_NAME: container(status=status, env=env)})

    result = sandbox.up()

    assert result.returncode == 1, _diagnostic(result)
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.container_of_another_root", _diagnostic(result)
    assert str(other) in fields["message"] and "container_name" in fields["message"], fields
    assert not {"run", "rm", "exec tmux", "exec ps"} & set(sandbox.commands()), sandbox.commands()

    # The remedy runs as printed: the same start under a name of this install's own.
    _apply_remedy(sandbox, fields["remedy"])
    runs = sandbox.calls_named("run")
    assert len(runs) == 1 and runs[0][6] == f"{_NAME}-{sandbox.root.name}", runs
    assert sandbox.engine.scenario()["containers"][_NAME]["status"] == status


def test_stopped_container_of_this_root_is_recreated(sandbox):
    env = [f"PGAI_AGENT_KANBAN_ROOT_PATH={sandbox.root}"]
    sandbox.scenario(containers={_NAME: container(status="exited", env=env)})
    result = sandbox.up()

    assert result.returncode == 0, _diagnostic(result)
    assert sandbox.calls_named("rm") == [["rm", _NAME]], sandbox.commands()
    assert len(sandbox.calls_named("run")) == 1, sandbox.commands()


def _leftover_session_container(sb: _Sandbox) -> None:
    """A running container whose scheduler was stopped while a wake it started
    still runs: the wake (in a session of its own) holds the pipe to the tee
    of the scheduler's tmux session "pseudocron", which stays open, and no
    scheduler process is listed."""
    tee = {"pid": 41, "args": f"tee -a {sb.heartbeat_log}", "session": "pseudocron"}
    wake = {"pid": 88, "args": f"bash {sb.root}/scripts/wake-batch.sh --agent=coder"}
    sb.scenario(containers={_NAME: container(processes=[tee, wake])})


def test_session_left_open_by_a_stopped_scheduler_is_closed_and_the_scheduler_restarted(sandbox):
    _leftover_session_container(sandbox)

    result = sandbox.up()

    assert result.returncode == 0, _diagnostic(result)
    tmux = [argv[argv.index("tmux") + 1] for argv in sandbox.calls_named("exec tmux")]
    assert tmux == ["new", "kill-session", "new"], sandbox.engine.calls()
    assert "closing the tmux session 'pseudocron'" in result.stdout, _diagnostic(result)
    assert "scheduler started in tmux session 'pseudocron'" in result.stdout, _diagnostic(result)
    assert "heartbeat confirmed" in result.stdout, _diagnostic(result)
    # The wake that kept the session open goes on.
    processes = sandbox.engine.scenario()["containers"][_NAME]["processes"]
    assert any(p["pid"] == 88 for p in processes), processes


def test_scheduler_start_failing_for_another_reason_or_twice_is_refused_with_tmuxs_text(sandbox):
    _leftover_session_container(sandbox)
    sandbox.scenario(tmux_new_error="duplicate session: pseudocron")
    twice = sandbox.up("--heartbeat-timeout", "0")

    assert twice.returncode == 1, _diagnostic(twice)
    fields = _contract(twice.stderr)
    assert fields.get("error") == "container_up.engine_failed", _diagnostic(twice)
    assert "duplicate session: pseudocron" in fields["message"], fields
    tmux = [argv[argv.index("tmux") + 1] for argv in sandbox.calls_named("exec tmux")]
    assert tmux == ["new", "kill-session", "new"], sandbox.engine.calls()

    sandbox.scenario(containers={_NAME: container()}, tmux_new_error="no server running on /tmp/tmux-0/default")
    other = sandbox.up("--heartbeat-timeout", "0")

    assert other.returncode == 1, _diagnostic(other)
    assert "no server running" in _contract(other.stderr).get("message", ""), _diagnostic(other)
    tmux = [argv[argv.index("tmux") + 1] for argv in sandbox.calls_named("exec tmux")]
    assert tmux[3:] == ["new"], sandbox.engine.calls()


# ---------------------------------------------------------------------------
# Cron XOR pseudocron
# ---------------------------------------------------------------------------


def test_host_cron_wake_line_refuses_before_any_engine_call(sandbox):
    install_fake_crontab(sandbox.cron_bin, 'MAILTO=""\n' + _template_wake_line(sandbox.root) + "\n")
    result = sandbox.up()

    assert result.returncode == 1, _diagnostic(result)
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.host_cron_wake_lines", _diagnostic(result)
    assert "1 kanban wake line" in fields["message"]
    assert f"of this kanban root ({sandbox.root}/scripts/wake-batch.sh)" in fields["message"]
    assert "without this kanban's job lines" in fields["message"]
    assert "overwatch-sweep.sh" in fields["message"] and "cleanup" in fields["message"]
    assert "--wake-tier none" not in fields["message"]
    assert "A plain upgrade.sh run does not put them back" in fields["message"]
    remedy = fields["remedy"]
    assert "<" not in remedy and "upgrade.sh" not in remedy, remedy
    assert sandbox.engine.records() == [], sandbox.commands()
    assert sandbox.crontab_calls() == ["-l"]


def _install_stateful_crontab(bin_dir: pathlib.Path, text: str) -> pathlib.Path:
    """A crontab stub that lists (-l) and installs (-) one stored crontab.

    Like the real crontab, ``-`` reads all of stdin before it replaces the
    stored crontab, so ``crontab -l | ... | crontab -`` is not a race."""
    store = bin_dir / "crontab.state"
    store.write_text(text, encoding="utf-8")
    stub = bin_dir / "crontab"
    q = shlex.quote(str(store))
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ "$*" == "-l" ]]; then cat {q}; exit 0; fi\n'
        f'if [[ "$*" == "-" ]]; then new="$(cat; echo .)"; printf \'%s\' "${{new%.}}" > {q}; exit 0; fi\n'
        'echo "stub crontab: unsupported: $*" >&2; exit 1\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return store


def _apply_remedy(sandbox: _Sandbox, remedy: str) -> None:
    applied = subprocess.run(
        ["bash", "-c", remedy],
        capture_output=True,
        text=True,
        env=sandbox.env(),
        cwd=str(sandbox.tmp),
        timeout=30,
    )
    assert applied.returncode == 0, _diagnostic(applied)


def test_cron_refusal_remedy_removes_the_wake_lines_when_run_as_printed(sandbox):
    keep = "15 3 * * * /usr/local/bin/backup.sh --nightly"
    other_root = f"{sandbox.root}-other"
    other_lines = [_template_wake_line(pathlib.Path(other_root))]
    original = f"{keep}\n{_template_crontab(sandbox.root)}{other_lines[0]}\n"
    assert len(lifecycle.crontab_job_lines(original, sandbox.root)) == 8
    store = _install_stateful_crontab(sandbox.cron_bin, original)
    refused = sandbox.up()
    assert refused.returncode == 1, _diagnostic(refused)
    fields = _contract(refused.stderr)
    assert "5 kanban wake line" in fields["message"], _diagnostic(refused)

    _apply_remedy(sandbox, fields["remedy"])

    after = store.read_text(encoding="utf-8")
    assert lifecycle.crontab_job_lines(after, sandbox.root) == [], after
    assert lifecycle.crontab_wake_lines(after, other_root) == other_lines, after
    assert keep in after.splitlines()
    assert (sandbox.home / "crontab-before-container-up.bak").read_text(encoding="utf-8") == original

    retried = sandbox.up()
    assert retried.returncode == 0, _diagnostic(retried)
    assert len(sandbox.calls_named("run")) == 1


def _documented_crontab(root: pathlib.Path | str) -> str:
    """The crontab block of docs/OPERATIONS.md ("Crontab convention"): the
    root in a variable, five wake lines and the sweep line reaching it
    through ``$PGAI_AGENT_KANBAN_ROOT_PATH``."""
    var = "$PGAI_AGENT_KANBAN_ROOT_PATH"
    agents = [("*/2", "pm"), ("*/2", "cm"), ("*/2", "tester"), ("1-59/2", "coder"), ("1-59/2", "writer")]
    lines = [f"PGAI_AGENT_KANBAN_ROOT_PATH={root}", "PATH=/usr/local/bin:/usr/bin:/bin"]
    lines += [
        f"{minute} * * * * {var}/scripts/wake-batch.sh --agent={agent} --sleep=0 >> {var}/logs/cron-{agent}.log 2>&1"
        for minute, agent in agents
    ]
    lines.append(f"30 * * * * {var}/scripts/overwatch-sweep.sh >> {var}/logs/cron-overwatch-sweep.log 2>&1")
    return "\n".join(lines) + "\n"


def test_documented_crontab_naming_the_root_through_a_variable_is_refused_and_removed_as_printed(sandbox):
    keep = "15 3 * * * /usr/local/bin/backup.sh --nightly"
    original = _documented_crontab(sandbox.root) + keep + "\n"
    store = _install_stateful_crontab(sandbox.cron_bin, original)

    refused = sandbox.up()

    assert refused.returncode == 1, _diagnostic(refused)
    fields = _contract(refused.stderr)
    assert fields.get("error") == "container_up.host_cron_wake_lines", _diagnostic(refused)
    assert "5 kanban wake line" in fields["message"], _diagnostic(refused)
    assert "crontab -e" in fields["message"], _diagnostic(refused)
    assert sandbox.engine.records() == [], sandbox.commands()

    _apply_remedy(sandbox, fields["remedy"])

    after = store.read_text(encoding="utf-8")
    assert after.splitlines() == [
        f"PGAI_AGENT_KANBAN_ROOT_PATH={sandbox.root}",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        keep,
    ]
    retried = sandbox.up()
    assert retried.returncode == 0, _diagnostic(retried)
    assert len(sandbox.calls_named("run")) == 1


def test_variable_shared_with_another_root_leaves_both_roots_lines_and_refuses_again(sandbox):
    other = sandbox.tmp / "other root"
    original = _documented_crontab(sandbox.root) + _documented_crontab(other)
    store = _install_stateful_crontab(sandbox.cron_bin, original)
    refused = sandbox.up()
    assert refused.returncode == 1, _diagnostic(refused)
    fields = _contract(refused.stderr)
    assert "5 kanban wake line" in fields["message"], _diagnostic(refused)

    _apply_remedy(sandbox, fields["remedy"])

    after = store.read_text(encoding="utf-8")
    assert lifecycle.crontab_job_lines(after, other) == lifecycle.crontab_job_lines(original, other)
    again = sandbox.up()
    assert again.returncode == 1, _diagnostic(again)
    assert _contract(again.stderr).get("error") == "container_up.host_cron_wake_lines", _diagnostic(again)
    assert sandbox.engine.records() == [], sandbox.commands()


def test_only_another_roots_wake_lines_are_no_refusal(sandbox):
    install_fake_crontab(sandbox.cron_bin, _template_crontab(f"{sandbox.root}-other"))
    result = sandbox.up()

    assert result.returncode == 0, _diagnostic(result)
    assert "container_up.host_cron_wake_lines" not in result.stderr, _diagnostic(result)
    assert len(sandbox.calls_named("run")) == 1


def test_cron_refusal_remedy_runs_as_printed_for_a_root_holding_a_space_and_a_quote(tmp_path):
    sandbox = _Sandbox(tmp_path, root_name="kan ban's [root]")
    keep = "15 3 * * * /usr/local/bin/backup.sh --nightly"
    other_root = tmp_path / "kan ban's [root]2"
    original = f"{_template_crontab(sandbox.root)}{_template_crontab(other_root)}{keep}\n"
    store = _install_stateful_crontab(sandbox.cron_bin, original)
    refused = sandbox.up()
    assert refused.returncode == 1, _diagnostic(refused)
    fields = _contract(refused.stderr)
    assert fields.get("error") == "container_up.host_cron_wake_lines", _diagnostic(refused)

    _apply_remedy(sandbox, fields["remedy"])

    after = store.read_text(encoding="utf-8")
    assert lifecycle.crontab_job_lines(after, sandbox.root) == [], after
    assert lifecycle.crontab_job_lines(after, other_root) == lifecycle.crontab_job_lines(original, other_root)
    assert keep in after.splitlines()


@pytest.mark.parametrize("root_name", ["kanban_root", "kan ban root"], ids=["plain-root", "root-with-a-space"])
def test_cron_refusal_remedy_removes_quoted_root_and_cd_lines_and_keeps_the_rest(tmp_path, root_name):
    sandbox = _Sandbox(tmp_path, root_name=root_name)
    root = sandbox.root
    removed = [
        f'* * * * * bash "{root}/scripts/wake-batch.sh" --agent=pm',
        f'* * * * * bash "{root}"/scripts/wake-batch.sh --agent=pm',
        f"* * * * * bash '{root}'/scripts/wake-batch.sh --agent=cm",
        f'* * * * * cd "{root}" && bash scripts/wake-batch.sh --agent=tester',
        f'* * * * * cd "{root}"; ./scripts/wake.sh coder',
    ]
    kept = [
        f'* * * * * cd "{root}" && ./my-own-job.sh',
        f'* * * * * bash "{root}-2"/scripts/wake-batch.sh --agent=pm',
        f'* * * * * cd "{root}-2" && bash scripts/wake-batch.sh --agent=pm',
        "* * * * * bash scripts/wake-batch.sh --agent=pm",
        f'#* * * * * bash "{root}"/scripts/wake-batch.sh --agent=pm',
        f'#* * * * * cd "{root}" && bash scripts/wake-batch.sh --agent=pm',
    ]
    if " " not in root_name:
        removed.append(f"* * * * * cd {root} && bash scripts/wake-batch.sh --agent=writer")
        kept.append(f"* * * * * cd {root} && ./my-own-job.sh")
    original = "\n".join(removed + kept) + "\n"
    assert lifecycle.crontab_wake_lines(original, root) == removed
    store = _install_stateful_crontab(sandbox.cron_bin, original)
    refused = sandbox.up()
    assert refused.returncode == 1, _diagnostic(refused)
    fields = _contract(refused.stderr)
    assert fields.get("error") == "container_up.host_cron_wake_lines", _diagnostic(refused)
    assert sandbox.engine.records() == [], sandbox.commands()

    _apply_remedy(sandbox, fields["remedy"])

    assert store.read_text(encoding="utf-8").splitlines() == kept
    retried = sandbox.up()
    assert retried.returncode == 0, _diagnostic(retried)
    assert len(sandbox.calls_named("run")) == 1


# ---------------------------------------------------------------------------
# Image and name
# ---------------------------------------------------------------------------


def _built_flavors(sb: _Sandbox) -> list[str]:
    """The flavor of each build the fake engine ran: the folder holding its -f Dockerfile."""
    return [pathlib.Path(argv[argv.index("-f") + 1]).parent.name for argv in sb.calls_named("build")]


@pytest.mark.parametrize(
    "args,remedy",
    [
        ((), [str(_UP_SH), "--build"]),
        (("--flavor", "rocky9"), [str(_UP_SH), "--flavor", "rocky9", "--build"]),
        (("--image-tag", "pgai-kanban:rocky9"), [str(_UP_SH), "--image-tag", "pgai-kanban:rocky9", "--build"]),
        (
            ("--image-tag", "pgai-kanban:claude-abliterated"),
            [str(_UP_SH), "--image-tag", "pgai-kanban:claude-abliterated", "--build"],
        ),
        (
            ("--image-tag", "pgai-kanban:mytag"),
            [str(_BUILD_CMD_SH), "debian", "&&", "docker", "tag", "pgai-kanban:debian", "pgai-kanban:mytag"],
        ),
        (("--image-tag", "some/other:image"), [str(_BUILD_CMD_SH), "debian"]),
    ],
    ids=["default-latest", "flavor-option", "declared-flavor", "checkout-only-flavor", "other-tag", "not-kanban"],
)
def test_missing_image_without_build_refuses_and_runs_builds_and_pulls_nothing(sandbox, args, remedy):
    """A latest or flavor tag's remedy is the same command with --build; any
    other names scripts/container-build.sh with the first declared flavor."""
    sandbox.scenario(images=[])
    result = sandbox.up(*args)

    assert result.returncode == 1, _diagnostic(result)
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.image_missing", _diagnostic(result)
    assert shlex.split(fields["remedy"]) == remedy, _diagnostic(result)
    assert "docker/build.sh" not in fields["remedy"], _diagnostic(result)
    assert not {"run", "build", "pull", "tag", "exec tmux"} & set(sandbox.commands()), sandbox.commands()


def test_missing_image_remedy_runs_as_printed_and_starts_the_container(sandbox):
    sandbox.scenario(images=[])
    refused = sandbox.up("--flavor", "rocky9")
    assert refused.returncode == 1, _diagnostic(refused)
    remedy = _contract(refused.stderr)["remedy"]

    applied = subprocess.run(
        ["bash", "-c", remedy], capture_output=True, text=True, env=sandbox.env(), cwd=str(sandbox.tmp), timeout=120
    )
    assert applied.returncode == 0, _diagnostic(applied)
    assert _built_flavors(sandbox) == ["rocky9"], sandbox.commands()
    (run,) = sandbox.calls_named("run")
    assert run[-1] == "pgai-kanban:rocky9", run


@pytest.mark.parametrize(
    "args", [("--flavor", "rocky9", "--image-tag", "pgai-kanban:debian"), ("--image-tag=x:y", "--flavor=rocky9")]
)
def test_flavor_with_image_tag_is_a_usage_error(sandbox, args):
    result = sandbox.up(*args)

    assert result.returncode == 2, _diagnostic(result)
    assert _contract(result.stderr).get("error") == "container_up.usage", _diagnostic(result)
    assert sandbox.engine.records() == []


def test_flavor_build_with_the_image_absent_builds_that_flavor_then_runs_it(sandbox):
    sandbox.scenario(images=[])
    result = sandbox.up("--flavor", "rocky9", "--build")

    assert result.returncode == 0, _diagnostic(result)
    assert _built_flavors(sandbox) == ["rocky9"], sandbox.commands()
    commands = sandbox.commands()
    assert commands.index("build") < commands.index("run") < commands.index("exec tmux"), commands
    (run,) = sandbox.calls_named("run")
    assert run[-1] == "pgai-kanban:rocky9", run
    assert "pull" not in commands, commands
    assert "pgai-kanban:rocky9 is not in the image store; building it (--build)" in result.stdout, _diagnostic(result)


def test_flavor_build_with_the_image_present_runs_it_and_builds_nothing(sandbox):
    sandbox.scenario(images=["pgai-kanban:rocky9"])
    result = sandbox.up("--flavor", "rocky9", "--build")

    assert result.returncode == 0, _diagnostic(result)
    assert sandbox.calls_named("build") == [], sandbox.commands()
    (run,) = sandbox.calls_named("run")
    assert run[-1] == "pgai-kanban:rocky9", run


def test_flavor_rebuild_with_the_image_present_builds_it_then_runs_it(sandbox):
    sandbox.scenario(images=["pgai-kanban:rocky9"])
    result = sandbox.up("--flavor", "rocky9", "--rebuild")

    assert result.returncode == 0, _diagnostic(result)
    assert _built_flavors(sandbox) == ["rocky9"], sandbox.commands()
    commands = sandbox.commands()
    assert commands.index("build") < commands.index("run"), commands


def test_build_with_no_image_builds_the_first_declared_flavor_and_sets_the_default_tag(sandbox):
    sandbox.scenario(images=[])
    result = sandbox.up("--build")

    assert result.returncode == 0, _diagnostic(result)
    assert _built_flavors(sandbox) == ["debian"], sandbox.commands()
    assert sandbox.calls_named("tag") == [["tag", "pgai-kanban:debian", _IMAGE]], sandbox.commands()
    commands = sandbox.commands()
    assert commands.index("build") < commands.index("tag") < commands.index("run"), commands
    (run,) = sandbox.calls_named("run")
    assert run[-1] == _IMAGE, run
    assert (
        f"{_IMAGE} is not in the image store; building debian, the first declared flavor, and setting {_IMAGE} to it"
        in result.stdout
    ), _diagnostic(result)
    assert "heartbeat confirmed" in result.stdout, _diagnostic(result)


def test_rebuild_of_the_default_tag_rebuilds_the_flavor_it_names_and_moves_it(sandbox):
    sandbox.scenario(
        images=[_IMAGE, "pgai-kanban:rocky9", "pgai-kanban:debian"],
        image_meta={
            _IMAGE: {"id": "sha256:r9"},
            "pgai-kanban:rocky9": {"id": "sha256:r9"},
            "pgai-kanban:debian": {"id": "sha256:deb"},
        },
    )
    result = sandbox.up("--rebuild")

    assert result.returncode == 0, _diagnostic(result)
    assert _built_flavors(sandbox) == ["rocky9"], sandbox.commands()
    assert sandbox.calls_named("tag") == [["tag", "pgai-kanban:rocky9", _IMAGE]], sandbox.commands()
    meta = sandbox.engine.scenario()["image_meta"]
    assert meta[_IMAGE]["id"] == meta["pgai-kanban:rocky9"]["id"] != "sha256:r9", meta


@pytest.mark.parametrize("flag", ["--build", "--rebuild"])
def test_build_of_an_image_that_is_not_a_kanban_image_refuses_and_builds_nothing(sandbox, flag):
    sandbox.scenario(images=["some/other:image"] if flag == "--rebuild" else [])
    result = sandbox.up("--image-tag", "some/other:image", flag)

    assert result.returncode == 1, _diagnostic(result)
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.image_not_buildable", _diagnostic(result)
    assert shlex.split(fields["remedy"]) == [str(_BUILD_CMD_SH), "debian"], _diagnostic(result)
    assert not {"run", "build", "pull", "tag", "exec tmux"} & set(sandbox.commands()), sandbox.commands()


def test_a_failed_build_stops_before_the_run_naming_the_flavor(sandbox):
    sandbox.scenario(images=[], containers={_NAME: container(status="exited")}, build_failures=["rocky9"])
    result = sandbox.up("--flavor", "rocky9", "--build")

    assert result.returncode == 1, _diagnostic(result)
    fields = _contract(result.stderr, "container_up.")
    assert fields.get("error") == "container_up.build_failed", _diagnostic(result)
    assert "flavor rocky9" in fields["message"], _diagnostic(result)
    assert shlex.split(fields["remedy"]) == [str(_BUILD_CMD_SH), "rocky9"], _diagnostic(result)
    assert not {"run", "rm", "exec tmux"} & set(sandbox.commands()), sandbox.commands()


_NOT_KANBAN_ENTRYPOINT = ["docker-entrypoint.sh"]


@pytest.mark.parametrize(
    "image,flavor",
    [
        ("python:3.12-bookworm", "debian"),
        ("quay.io/rockylinux/rockylinux:9", "rocky9"),
        ("t2fn/claude-abliterated:latest-amd64", "claude-abliterated"),
        ("some/other:image", "debian"),
    ],
    ids=["debian-base", "rocky9-base", "claude-abliterated-base", "unrelated-image"],
)
def test_an_image_that_is_not_a_kanban_image_is_refused_before_any_run(sandbox, image, flavor):
    sandbox.scenario(
        images=[image],
        image_meta={image: {"entrypoint": _NOT_KANBAN_ENTRYPOINT}},
        containers={_NAME: container(status="exited")},
    )
    result = sandbox.up("--image-tag", image)

    assert result.returncode == 1, _diagnostic(result)
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.not_kanban_image", _diagnostic(result)
    assert f"image '{image}'" in fields["message"] and "is not a kanban image" in fields["message"], fields
    assert '["docker-entrypoint.sh"]' in fields["message"], fields
    assert shlex.split(fields["remedy"]) == [str(_UP_SH), "--flavor", flavor, "--build"], fields
    assert not {"run", "rm", "build", "pull", "exec tmux"} & set(sandbox.commands()), sandbox.commands()


def test_not_a_kanban_image_remedy_runs_as_printed_and_starts_the_flavor(sandbox):
    base = "t2fn/claude-abliterated:latest-amd64"
    sandbox.scenario(images=[base], image_meta={base: {"entrypoint": None}})
    refused = sandbox.up("--image-tag", base)
    assert refused.returncode == 1, _diagnostic(refused)
    remedy = _contract(refused.stderr)["remedy"]

    applied = subprocess.run(
        ["bash", "-c", remedy], capture_output=True, text=True, env=sandbox.env(), cwd=str(sandbox.tmp), timeout=120
    )
    assert applied.returncode == 0, _diagnostic(applied)
    assert _built_flavors(sandbox) == ["claude-abliterated"], sandbox.commands()
    (run,) = sandbox.calls_named("run")
    assert run[-1] == "pgai-kanban:claude-abliterated", run


@pytest.mark.parametrize("flavor", ["debian", "rocky9", "claude-abliterated"])
def test_a_kanban_image_of_each_flavor_is_accepted(sandbox, flavor):
    image = f"pgai-kanban:{flavor}"
    sandbox.scenario(images=[image], image_meta={image: {"entrypoint": ["/entrypoint.sh"]}})
    result = sandbox.up("--flavor", flavor)

    assert result.returncode == 0, _diagnostic(result)
    (run,) = sandbox.calls_named("run")
    assert run[-1] == image, run


def test_a_running_container_of_a_non_kanban_image_gets_no_scheduler(sandbox):
    base = "python:3.12-bookworm"
    sandbox.scenario(
        images=[base], image_meta={base: {"entrypoint": None}}, containers={_NAME: container(image=base)}
    )
    result = sandbox.up()

    assert result.returncode == 1, _diagnostic(result)
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_up.not_kanban_image", _diagnostic(result)
    down, up = (shlex.split(part) for part in fields["remedy"].split(" && "))
    assert down == [str(_UP_SH.parent / "container-down.sh"), "--name", _NAME], fields
    assert up == [str(_UP_SH), "--name", _NAME, "--flavor", "debian", "--build"], fields
    assert not {"run", "exec tmux"} & set(sandbox.commands()), sandbox.commands()


def test_build_on_a_running_container_builds_nothing_and_says_so(sandbox):
    sandbox.scenario(images=[], containers={_NAME: container(processes=[scheduler_process(40, sandbox.root)])})
    result = sandbox.up("--rebuild")

    assert result.returncode == 0, _diagnostic(result)
    assert "--rebuild built nothing" in result.stdout, _diagnostic(result)
    assert not {"build", "run", "tag"} & set(sandbox.commands()), sandbox.commands()


def test_kanban_cfg_names_the_image_and_container(sandbox):
    sandbox.write_cfg("[docker]\ncontainer_name = cfg-kanban\nimage = pgai-kanban:rocky9\n")
    sandbox.scenario(images=["pgai-kanban:rocky9"])
    result = sandbox.up()

    assert result.returncode == 0, _diagnostic(result)
    (run,) = sandbox.calls_named("run")
    assert run[run.index("--name") + 1] == "cfg-kanban" and run[-1] == "pgai-kanban:rocky9", run
    _assert_scheduler_start(sandbox.calls_named("exec tmux")[0], sandbox, name="cfg-kanban")


def test_image_tag_and_name_flags_override_kanban_cfg(sandbox):
    sandbox.write_cfg("[docker]\ncontainer_name = cfg-kanban\nimage = pgai-kanban:rocky9\n")
    sandbox.scenario(images=["pgai-kanban:rocky9", "pgai-kanban:debian"])
    result = sandbox.up("--image-tag", "pgai-kanban:debian", "--name", "flag-kanban")

    assert result.returncode == 0, _diagnostic(result)
    (run,) = sandbox.calls_named("run")
    assert run[run.index("--name") + 1] == "flag-kanban" and run[-1] == "pgai-kanban:debian", run
    assert "cfg-kanban" not in str(sandbox.engine.calls())


# ---------------------------------------------------------------------------
# Operator-only and usage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tier", [None, "1"], ids=["no-variable", "variable-set"])
def test_agent_wake_prints_skipped_and_calls_no_engine(sandbox, tier):
    result = sandbox.up(wake=True, tier=tier)

    assert result.returncode == 0, _diagnostic(result)
    assert "SKIPPED" in result.stdout and _SKIP_KEY in result.stdout, _diagnostic(result)
    assert "inside an agent wake" in result.stdout, _diagnostic(result)
    assert f'operator_command="bash {_UP_SH}"' in result.stdout, _diagnostic(result)
    assert sandbox.engine.records() == []
    assert sandbox.crontab_calls() == []


@pytest.mark.parametrize(
    "args,tier", [((), "1"), (("--operator-approved",), None)], ids=["variable-set", "operator-approved"]
)
def test_the_old_authorization_is_still_accepted_and_changes_nothing(sandbox, args, tier):
    result = sandbox.up(*args, tier=tier)

    assert result.returncode == 0, _diagnostic(result)
    assert "SKIPPED" not in result.stdout, _diagnostic(result)
    assert len(sandbox.calls_named("run")) == 1, sandbox.commands()
    _assert_scheduler_start(sandbox.calls_named("exec tmux")[0], sandbox)


def test_help_lists_flavor_build_and_rebuild(sandbox):
    result = sandbox.up("--help")

    assert result.returncode == 0, _diagnostic(result)
    for option in ("--flavor FLAVOR", "--build", "--rebuild", "scripts/container-build.sh"):
        assert option in result.stdout, f"{option} missing from --help\n{_diagnostic(result)}"
    assert "docker/build.sh" not in result.stdout, _diagnostic(result)
    assert sandbox.engine.records() == []


def test_unknown_argument_is_a_usage_refusal(sandbox):
    result = sandbox.up("--bogus")

    assert result.returncode == 2, _diagnostic(result)
    assert _contract(result.stderr).get("error") == "container_up.usage"
    assert sandbox.engine.records() == []


def test_root_with_a_space_and_a_live_scheduler_starts_nothing(tmp_path):
    sb = _Sandbox(tmp_path, root_name="my kanban root")
    sb.scenario(containers={_NAME: container(processes=[scheduler_process(44, sb.root)])})
    result = sb.up()

    assert result.returncode == 0, _diagnostic(result)
    assert "already running" in result.stdout, _diagnostic(result)
    assert sb.calls_named("run") == []
    assert sb.calls_named("exec tmux") == []
