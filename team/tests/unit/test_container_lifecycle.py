"""
test_container_lifecycle.py
===========================
The container lifecycle module (pgai_agent_kanban.container.lifecycle) is the
one place the lifecycle scripts read the kanban container's state from:

  * container state -- absent / stopped / running, image and uptime -- from
    ``container inspect`` output, with "no such container" read as absent and
    any other engine failure refused;
  * the scheduler -- pseudocron processes in the container's process table,
    counting the scheduler itself and not the tmux / sh wrappers around it;
  * the heartbeat -- the last ``fired (minute=NN)`` line in
    logs/pseudocron.log; a banner-only log or no log has none;
  * host-crontab wake lines -- the shipped templates' wake-batch.sh lines,
    and nothing that is a comment, an assignment or another job; with a
    kanban root only that root's (as written, resolved or spelled through a
    symlink); the removal pattern, run through grep -Ev, drops the root's
    wake, sweep and cleanup job lines and keeps everything else;
  * agent sessions -- liveness records whose pid runs in the container and
    whose command line names the record's task or provider;
  * wake drivers -- wake-batch.sh, wake.sh and wake-now.sh processes in the
    container's table, which keep the container busy with no liveness
    record at all;
  * the temp root -- mounted when a container mount sits at it or above
    it, not mounted when none does, unknown when there is no container;
    reported in the status block and JSON without changing the exit code.

The contract is asserted at the module's functions; the command-line verbs
the bash scripts call are asserted for their exit codes and output shape.
The engine-output cases run the fake engine (tests/fixtures/
fake_container_engine.py) through the real pgai_docker helper, with the fake
first on a PATH this test builds, so no real container engine is ever
reached.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import signal
import subprocess
import sys

import pytest

from pgai_agent_kanban.container import lifecycle
from pgai_agent_kanban.container.lifecycle import (
    STATE_ABSENT,
    STATE_RUNNING,
    STATE_STOPPED,
    ContainerQueryError,
    ContainerState,
    Mount,
    Process,
    build_status_report,
    classify_query_failure,
    crontab_job_lines,
    crontab_removal_pattern,
    crontab_wake_lines,
    list_agent_sessions,
    parse_container_state,
    parse_heartbeat,
    parse_process_table,
    read_heartbeat,
    render_status_text,
    overwatch_sweep_processes,
    scheduler_processes,
    temp_root_mount,
    wake_driver_processes,
)
from tests.fixtures.fake_container_engine import (
    FakeEngine,
    agent_process,
    bind_mount,
    container,
    install_fake_crontab,
    scheduler_process,
    wake_driver_process,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_DOCKER_USE = _TEAM_DIR / "scripts" / "lib" / "docker_use.sh"
_TEMPLATES = _TEAM_DIR / "templates" / "install"
_NAME = "pgai-kanban"
_IMAGE = "pgai-kanban:latest"
_NOW = datetime.datetime(2026, 10, 11, 8, 0, 0, tzinfo=datetime.UTC)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"--- exit {result.returncode} ---\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _run(argv: list[str], *, env: dict, cwd: pathlib.Path, input_text: str = "") -> subprocess.CompletedProcess:
    """Run *argv* in its own process group; a timeout kills the whole group."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(cwd),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=60)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


@pytest.fixture()
def kanban_root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "logs").mkdir(parents=True)
    (root / "locks" / "task-liveness").mkdir(parents=True)
    return root


def _env(tmp_path: pathlib.Path, kanban_root: pathlib.Path, *path_dirs: pathlib.Path) -> dict:
    """A rebuilt environment: the fake engine first on PATH, the throwaway
    kanban root (where docker_use.sh writes its log), the package importable."""
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=path_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root),
            "KANBAN_ROOT": str(kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
            "PYTHONPATH": str(_TEAM_DIR),
        },
    )


def _engine_call(
    engine: FakeEngine, tmp_path: pathlib.Path, kanban_root: pathlib.Path, *engine_args: str
) -> subprocess.CompletedProcess:
    """Run one engine command through the real pgai_docker helper."""
    script = f'source "{_DOCKER_USE}"; pgai_docker {engine.name} "$@"'
    return _run(
        ["bash", "-c", script, "engine-call", *engine_args],
        env=_env(tmp_path, kanban_root, engine.bin_dir),
        cwd=tmp_path,
    )


def _lifecycle_cli(
    tmp_path: pathlib.Path, kanban_root: pathlib.Path, *args: str, input_text: str = ""
) -> subprocess.CompletedProcess:
    return _run(
        [sys.executable, "-m", "pgai_agent_kanban.container.lifecycle", *args],
        env=_env(tmp_path, kanban_root),
        cwd=tmp_path,
        input_text=input_text,
    )


def _write_record(kanban_root: pathlib.Path, task_id: str, pid: int, holder: str = "claude") -> None:
    path = kanban_root / "locks" / "task-liveness" / f"{task_id}.record"
    path.write_text(f"holder={holder}\npid={pid}\nop=dispatch\ntask={task_id}\n", encoding="utf-8")


def _template_crontab(name: str, root: os.PathLike | str = "/srv/kanban") -> str:
    text = (_TEMPLATES / name).read_text(encoding="utf-8")
    return text.replace("__KANBAN_ROOT__", str(root)).replace("__CLAUDE_PATH__", "/usr/local/bin")


# ---------------------------------------------------------------------------
# Container state, from fake engine output
# ---------------------------------------------------------------------------


def _inspect_via_fake(tmp_path, kanban_root, scenario) -> subprocess.CompletedProcess:
    engine = FakeEngine(tmp_path / "engine", scenario=scenario)
    return _engine_call(engine, tmp_path, kanban_root, "container", "inspect", _NAME)


def test_absent_container_from_fake_engine_reads_absent(tmp_path, kanban_root):
    result = _inspect_via_fake(tmp_path, kanban_root, {"images": [_IMAGE]})
    assert result.returncode != 0, _diagnostic(result)
    assert classify_query_failure(result.stderr, result.returncode) == STATE_ABSENT, _diagnostic(result)
    state = parse_container_state(result.stdout, name=_NAME, now=_NOW)
    assert state.state == STATE_ABSENT, _diagnostic(result)
    assert state.image is None and state.uptime_seconds is None


def test_stopped_container_from_fake_engine_reads_stopped_with_image_and_no_uptime(tmp_path, kanban_root):
    scenario = {"images": [_IMAGE], "containers": {_NAME: container(status="exited", image="pgai-kanban:rocky9")}}
    result = _inspect_via_fake(tmp_path, kanban_root, scenario)
    assert result.returncode == 0, _diagnostic(result)
    state = parse_container_state(result.stdout, name=_NAME, now=_NOW)
    assert state.state == STATE_STOPPED
    assert state.image == "pgai-kanban:rocky9"
    assert state.uptime_seconds is None, "a stopped container has no uptime"


def test_running_container_from_fake_engine_reads_image_and_uptime(tmp_path, kanban_root):
    scenario = {"images": [_IMAGE], "containers": {_NAME: container(started_at="2026-10-11T06:58:30Z")}}
    result = _inspect_via_fake(tmp_path, kanban_root, scenario)
    assert result.returncode == 0, _diagnostic(result)
    state = parse_container_state(result.stdout, name=_NAME, now=_NOW)
    assert state.state == STATE_RUNNING and state.running
    assert state.image == _IMAGE
    assert state.uptime_seconds == 3690  # 06:58:30 -> 08:00:00
    assert state.to_dict()["uptime"] == "1h 1m"


def test_engine_nanosecond_start_time_and_podman_image_field_are_read():
    podman_like = json.dumps(
        [
            {
                "Name": _NAME,
                "ImageName": "localhost/pgai-kanban:latest",
                "State": {"Status": "running", "Running": True, "StartedAt": "2026-10-11T07:59:00.123456789+00:00"},
            }
        ]
    )
    state = parse_container_state(podman_like, now=_NOW)
    assert state.name == _NAME
    assert state.image == "localhost/pgai-kanban:latest"
    assert state.uptime_seconds == 59


@pytest.mark.parametrize("status", ["exited", "created", "paused", "restarting", "dead", "stopped", "configured"])
def test_every_non_running_engine_status_reads_stopped(status):
    text = json.dumps([{"State": {"Status": status}, "Config": {"Image": _IMAGE}}])
    assert parse_container_state(text, now=_NOW).state == STATE_STOPPED


def test_empty_inspect_output_reads_absent():
    assert parse_container_state("", name=_NAME).state == STATE_ABSENT
    assert parse_container_state("[]\n", name=_NAME).state == STATE_ABSENT


def test_engine_failure_other_than_no_such_container_is_refused():
    with pytest.raises(ContainerQueryError, match="Cannot connect to the Docker daemon"):
        classify_query_failure("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.\n", 1)
    with pytest.raises(ContainerQueryError, match="not inspect JSON"):
        parse_container_state("permission denied")


def test_mounts_from_fake_engine_inspect_are_read_and_entries_without_a_destination_skipped(tmp_path, kanban_root):
    scenario = {
        "images": [_IMAGE],
        "containers": {_NAME: container(mounts=[bind_mount("/srv/kanban"), bind_mount("/srv/tmp", "/data/tmp")])},
    }
    result = _inspect_via_fake(tmp_path, kanban_root, scenario)
    assert result.returncode == 0, _diagnostic(result)
    state = parse_container_state(result.stdout, name=_NAME, now=_NOW)
    assert state.mounts == (
        Mount(destination="/srv/kanban", source="/srv/kanban", type="bind"),
        Mount(destination="/srv/tmp", source="/data/tmp", type="bind"),
    )
    assert "mounts" not in state.to_dict()

    text = json.dumps([{"State": {"Status": "running"}, "Mounts": [{"Source": "/x"}, "junk", {"Destination": "/y"}]}])
    assert parse_container_state(text, now=_NOW).mounts == (Mount(destination="/y"),)
    assert parse_container_state(json.dumps([{"State": {"Status": "running"}}]), now=_NOW).mounts == ()


def test_container_state_verb_exit_codes_follow_the_state(tmp_path, kanban_root):
    running = json.dumps(
        [{"State": {"Status": "running", "StartedAt": "2026-10-11T07:00:00Z"}, "Config": {"Image": _IMAGE}}]
    )
    result = _lifecycle_cli(
        tmp_path, kanban_root, "container-state", "--name", _NAME, "--now", "2026-10-11T08:00:00Z", input_text=running
    )
    assert result.returncode == 0, _diagnostic(result)
    assert "state=running" in result.stdout.splitlines(), _diagnostic(result)
    assert "uptime_seconds=3600" in result.stdout.splitlines(), _diagnostic(result)

    result = _lifecycle_cli(tmp_path, kanban_root, "container-state", "--name", _NAME, input_text="[]")
    assert result.returncode == 3, _diagnostic(result)
    assert "state=absent" in result.stdout.splitlines(), _diagnostic(result)

    stderr_file = tmp_path / "inspect.err"
    stderr_file.write_text(
        "Error response from daemon: dial unix docker.sock: connect: permission denied\n", encoding="utf-8"
    )
    result = _lifecycle_cli(
        tmp_path, kanban_root, "container-state", "--exit-code", "1", "--stderr-file", str(stderr_file)
    )
    assert result.returncode == 1, _diagnostic(result)
    assert "permission denied" in result.stderr, _diagnostic(result)


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------


_TEE_SESSION = 'python3 /k/scripts/pseudocron.py 2>&1 | { trap "" HUP; exec tee -a /k/logs/pseudocron.log; }; exit "${PIPESTATUS[0]}"'


@pytest.mark.parametrize(
    "wrappers",
    [
        "     20 tmux new -d -s pseudocron python3 /k/scripts/pseudocron.py >> /k/logs/pseudocron.log 2>&1\n"
        "     21 sh -c python3 /k/scripts/pseudocron.py >> /k/logs/pseudocron.log 2>&1\n",
        f"     20 tmux new -d -s pseudocron bash -c {_TEE_SESSION}\n"
        f"     21 bash -c {_TEE_SESSION}\n"
        "     23 tee -a /k/logs/pseudocron.log\n",
    ],
    ids=["log-redirect", "tee-to-pane-and-log"],
)
def test_one_scheduler_counts_once_despite_its_tmux_and_shell_wrappers(wrappers):
    table = parse_process_table("      1 bash -l\n" + wrappers + "     22 python3 /k/scripts/pseudocron.py\n")
    assert [p.pid for p in scheduler_processes(table)] == [22]


def test_two_schedulers_are_both_counted_and_no_scheduler_is_none():
    table = [Process(30, "/usr/bin/python3.12 -u /k/scripts/pseudocron.py"), Process(31, "/k/scripts/pseudocron.py")]
    assert [p.pid for p in scheduler_processes(table)] == [30, 31]
    assert scheduler_processes([Process(1, "bash -l"), Process(9, "tail -f /k/logs/pseudocron.log")]) == []


_SPACE_ROOT = "/x/my kanban/root two"


def test_scheduler_under_a_root_with_a_space_is_found_and_another_roots_is_not():
    table = parse_process_table(
        "      1 bash -l\n"
        f"     20 tmux new -d -s pseudocron python3 {_SPACE_ROOT}/scripts/pseudocron.py\n"
        f"     21 sh -c python3 {_SPACE_ROOT}/scripts/pseudocron.py >> {_SPACE_ROOT}/logs/pseudocron.log 2>&1\n"
        f"     44 python3 {_SPACE_ROOT}/scripts/pseudocron.py\n"
        f"     45 {_SPACE_ROOT}/scripts/pseudocron.py\n"
        "     46 python3 /x/other/scripts/pseudocron.py\n"
        "     47 python3 /x/my kanban/root three/scripts/pseudocron.py\n"
        f"     48 tail -f {_SPACE_ROOT}/scripts/pseudocron.py\n"
    )
    assert [p.pid for p in scheduler_processes(table, _SPACE_ROOT)] == [44, 45]
    assert [p.pid for p in scheduler_processes(table, _SPACE_ROOT + "/")] == [44, 45]
    # Another root's scheduler is not this root's.
    assert [p.pid for p in scheduler_processes(table, "/x/other")] == [46]
    # A relative path is the root's own: pseudocron runs from the root.
    assert [p.pid for p in scheduler_processes([Process(9, "python3 scripts/pseudocron.py")], "/k")] == [9]


def test_scheduler_verb_reads_a_root_with_a_space(tmp_path):
    root = tmp_path / "my kanban" / "root two"
    root.mkdir(parents=True)
    table = f"  1 bash -l\n 44 python3 {root}/scripts/pseudocron.py\n 46 python3 /x/other/scripts/pseudocron.py\n"
    result = _lifecycle_cli(tmp_path, root, "scheduler", "--kanban-root", str(root), input_text=table)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines() == ["scheduler=yes", "pids=44"], _diagnostic(result)


def test_process_table_skips_header_and_noise_lines():
    table = parse_process_table("    PID COMMAND\n      7 sleep 60\n\nps: warning\n")
    assert table == [Process(7, "sleep 60")]


# ---------------------------------------------------------------------------
# Heartbeat
# ---------------------------------------------------------------------------

_BANNER = (
    "pseudocron starting: 60 jobs loaded from /k/pseudocron.cfg\n"
    "pseudocron starting: 4 vars loaded from /k/pseudocron.env\n"
)


def test_fired_lines_yield_the_last_heartbeat_age(kanban_root):
    log = kanban_root / "logs" / "pseudocron.log"
    log.write_text(
        _BANNER
        + "2026-10-11T07:55:00Z fired (minute=55): scripts/wake-batch.sh --agent=pm --sleep=0 >> logs/cron-pm.log 2>&1\n"
        + "2026-10-11T07:58:00Z fired (minute=58): scripts/wake-batch.sh --agent=coder --sleep=0 >> logs/cron-coder.log 2>&1\n"
        + "ERROR 2026-10-11T07:59:00Z spawn failed (minute=59): scripts/x.sh (OSError: boom)\n",
        encoding="utf-8",
    )
    heartbeat = read_heartbeat(log, now=_NOW)
    assert heartbeat.found
    assert heartbeat.last_fired_at == datetime.datetime(2026, 10, 11, 7, 58, tzinfo=datetime.UTC)
    assert heartbeat.age_seconds == 120


def test_banner_only_log_has_no_heartbeat(kanban_root):
    log = kanban_root / "logs" / "pseudocron.log"
    log.write_text(_BANNER, encoding="utf-8")
    heartbeat = read_heartbeat(log, now=_NOW)
    assert not heartbeat.found and heartbeat.age_seconds is None


def test_missing_log_has_no_heartbeat(kanban_root):
    heartbeat = read_heartbeat(kanban_root / "logs" / "pseudocron.log", now=_NOW)
    assert not heartbeat.found and heartbeat.last_fired_at is None


def test_heartbeat_before_since_does_not_count():
    text = _BANNER + "2026-10-11T07:58:00Z fired (minute=58): scripts/wake-batch.sh\n"
    since = datetime.datetime(2026, 10, 11, 7, 59, tzinfo=datetime.UTC)
    assert not parse_heartbeat(text, now=_NOW, since=since).found
    assert parse_heartbeat(text, now=_NOW, since=since - datetime.timedelta(minutes=5)).found


def test_backward_scan_finds_a_fired_line_split_across_read_chunks(kanban_root, monkeypatch):
    log = kanban_root / "logs" / "pseudocron.log"
    log.write_text(
        _BANNER
        + "".join(
            f"2026-10-11T07:{m:02d}:00Z fired (minute={m:02d}): scripts/wake-batch.sh --agent=pm\n"
            for m in range(40, 50)
        )
        + "pseudocron shutting down (signal 15)\n"
        + _BANNER,
        encoding="utf-8",
    )
    # Chunks far smaller than one line force every line across a boundary.
    monkeypatch.setattr(lifecycle, "_TAIL_CHUNK_BYTES", 7)
    heartbeat = read_heartbeat(log, now=_NOW)
    assert heartbeat.last_fired_at == datetime.datetime(2026, 10, 11, 7, 49, tzinfo=datetime.UTC)


def test_heartbeat_verb_reads_the_kanban_root_log(tmp_path, kanban_root):
    (kanban_root / "logs" / "pseudocron.log").write_text(
        _BANNER + "2026-10-11T07:59:30Z fired (minute=59): scripts/wake-batch.sh\n", encoding="utf-8"
    )
    result = _lifecycle_cli(
        tmp_path, kanban_root, "heartbeat", "--kanban-root", str(kanban_root), "--now", "2026-10-11T08:00:00Z"
    )
    assert result.returncode == 0, _diagnostic(result)
    assert "age_seconds=30" in result.stdout.splitlines(), _diagnostic(result)

    result = _lifecycle_cli(
        tmp_path, kanban_root, "heartbeat", "--kanban-root", str(kanban_root), "--since", "2026-10-11T08:00:00Z"
    )
    assert result.returncode == 3, _diagnostic(result)
    assert "heartbeat=no" in result.stdout.splitlines(), _diagnostic(result)


def test_heartbeat_verb_defaults_to_the_environment_kanban_root(tmp_path, kanban_root):
    (kanban_root / "logs" / "pseudocron.log").write_text(
        _BANNER + "2026-10-11T07:59:30Z fired (minute=59): scripts/wake-batch.sh\n", encoding="utf-8"
    )
    result = _lifecycle_cli(tmp_path, kanban_root, "heartbeat", "--now", "2026-10-11T08:00:00Z")
    assert result.returncode == 0, _diagnostic(result)
    assert "age_seconds=30" in result.stdout.splitlines(), _diagnostic(result)


@pytest.mark.parametrize("unset_value", [None, ""])
def test_root_needing_verbs_without_a_kanban_root_are_usage_errors(tmp_path, kanban_root, unset_value):
    env = _env(tmp_path, kanban_root)
    del env["PGAI_AGENT_KANBAN_ROOT_PATH"], env["KANBAN_ROOT"]
    if unset_value is not None:
        env["PGAI_AGENT_KANBAN_ROOT_PATH"] = env["KANBAN_ROOT"] = unset_value
    for verb, message in (
        ("heartbeat", "heartbeat needs --log or --kanban-root (or PGAI_AGENT_KANBAN_ROOT_PATH set)"),
        ("sessions", "sessions needs --kanban-root (or PGAI_AGENT_KANBAN_ROOT_PATH set)"),
    ):
        result = _run(
            [sys.executable, "-m", "pgai_agent_kanban.container.lifecycle", verb],
            env=env,
            cwd=tmp_path,
        )
        assert result.returncode == 2, _diagnostic(result)
        assert message in result.stderr, _diagnostic(result)
        assert "Traceback" not in result.stderr, _diagnostic(result)


# ---------------------------------------------------------------------------
# Host crontab
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "template",
    ["crontab.example", "crontab-small.example", "crontab-medium.example", "crontab-large.example"],
)
def test_shipped_template_wake_lines_are_detected(template):
    text = _template_crontab(template)
    expected = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#") and re.search(r"/scripts/wake-batch\.sh[\"' ]", line)
    ]
    assert expected, f"{template} carries no wake-batch.sh job line to detect"
    assert crontab_wake_lines(text) == expected
    assert crontab_wake_lines(text, "/srv/kanban") == expected
    assert crontab_wake_lines(text, "/srv/kanban/") == expected
    assert crontab_wake_lines(text, "/srv/other") == []


def test_empty_crontab_has_no_wake_lines():
    assert crontab_wake_lines("") == []
    assert crontab_wake_lines("\n\n") == []


def test_comments_assignments_and_other_jobs_are_not_wake_lines():
    text = (
        "# pgai-agent-kanban crontab\n"
        "# */5 * * * * /srv/kanban/scripts/wake-batch.sh --agent=pm --sleep=0\n"
        "   #3-59/5 * * * * /srv/kanban/scripts/wake-batch.sh --agent=coder\n"
        "PGAI_AGENT_KANBAN_ROOT_PATH=/srv/kanban\n"
        "WAKE=/srv/kanban/scripts/wake-batch.sh\n"
        "0 4 * * 0 /srv/kanban/scripts/cleanup/cleanup.sh >> /srv/kanban/logs/cron-cleanup.log 2>&1\n"
        "30 * * * * /srv/kanban/scripts/overwatch-sweep.sh >> /srv/kanban/logs/cron-overwatch-sweep.log 2>&1\n"
        "15 2 * * * /usr/local/bin/backup.sh --wake-batch.sh-style-flag\n"
        "@daily /home/op/bin/rotate-logs\n"
    )
    assert crontab_wake_lines(text) == []


def test_wake_line_forms_beyond_the_template_are_detected():
    text = (
        "@reboot /srv/kanban/scripts/wake-batch.sh --agent=pm\n"
        "*/2 * * * * cd /srv/kanban && scripts/wake.sh --agent=cm\n"
        "*/2 * * * * bash /srv/kanban/scripts/wake-now.sh\n"
    )
    assert len(crontab_wake_lines(text)) == 3


def test_crontab_verb_prints_wake_lines_and_exits_zero_only_when_present(tmp_path, kanban_root):
    result = _lifecycle_cli(
        tmp_path, kanban_root, "crontab-wake-lines", input_text=_template_crontab("crontab-small.example", kanban_root)
    )
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines(), _diagnostic(result)
    assert all(f'"{kanban_root}/scripts/wake-batch.sh"' in line for line in result.stdout.splitlines()), _diagnostic(
        result
    )

    result = _lifecycle_cli(tmp_path, kanban_root, "crontab-wake-lines", input_text="# nothing here\n")
    assert result.returncode == 3, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)


def test_crontab_verb_counts_only_the_kanban_root_it_is_given(tmp_path, kanban_root):
    text = _template_crontab("crontab-small.example", "/srv/other")
    # The environment names kanban_root: another root's wake lines are none.
    result = _lifecycle_cli(tmp_path, kanban_root, "crontab-wake-lines", input_text=text)
    assert result.returncode == 3, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)

    result = _lifecycle_cli(tmp_path, kanban_root, "crontab-wake-lines", "--kanban-root", "/srv/other", input_text=text)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines() == crontab_wake_lines(text, "/srv/other"), _diagnostic(result)


# A crontab line no kanban owns, which every removal must keep.
_NON_KANBAN_JOB = "15 3 * * * /usr/local/bin/backup.sh --nightly >> /var/log/backup.log 2>&1"


def _other_root_wake_lines(root: str) -> str:
    return (
        f'*/5 * * * * "{root}/scripts/wake-batch.sh" --agent=pm --sleep=0 >> "{root}/logs/cron-pm.log" 2>&1\n'
        f"3-59/5 * * * * {root}/scripts/wake.sh --agent=coder\n"
    )


def test_wake_lines_of_two_roots_count_only_the_root_under_test(tmp_path):
    root_a = tmp_path / "kanban a"
    root_b = tmp_path / "kanban a2"
    nested = tmp_path / "opt" / root_a.relative_to("/")
    text = (
        _template_crontab("crontab-small.example", root_a)
        + _other_root_wake_lines(str(root_b))
        + _other_root_wake_lines(str(nested))
        + f"*/2 * * * * cd '{root_a}' && scripts/wake.sh --agent=cm\n"
        + _NON_KANBAN_JOB
        + "\n"
    )
    own = [line.strip() for line in _template_crontab("crontab-small.example", root_a).splitlines()]
    expected = [line for line in own if line and not line.startswith("#") and "/scripts/wake-batch.sh" in line]
    assert len(expected) == 5

    assert crontab_wake_lines(text, root_a) == expected
    assert crontab_wake_lines(text, root_b) == _other_root_wake_lines(str(root_b)).splitlines()
    assert crontab_wake_lines(text, tmp_path / "kanban") == []
    # Without a root every wake line counts, a relative one included.
    assert len(crontab_wake_lines(text)) == 5 + 2 + 2 + 1


def test_only_another_roots_wake_lines_count_none(tmp_path):
    text = 'MAILTO=""\n' + _other_root_wake_lines("/srv/other") + _NON_KANBAN_JOB + "\n"
    assert crontab_wake_lines(text, tmp_path / "kanban") == []
    assert crontab_job_lines(text, tmp_path / "kanban") == []


def test_wake_lines_spelled_through_a_symlink_count_for_the_root(tmp_path):
    root = tmp_path / "real-root"
    root.mkdir()
    link = tmp_path / "link-root"
    link.symlink_to(root)
    text = _template_crontab("crontab-small.example", link)
    assert len(crontab_wake_lines(text, root)) == 5
    assert len(crontab_wake_lines(text, link)) == 5
    assert crontab_wake_lines(text, tmp_path / "elsewhere") == []


def test_sweep_and_cleanup_lines_are_job_lines_but_not_wake_lines(tmp_path):
    text = _template_crontab("crontab-small.example", tmp_path)
    jobs = crontab_job_lines(text, tmp_path)
    wakes = crontab_wake_lines(text, tmp_path)
    extra = [line for line in jobs if line not in wakes]
    assert [re.search(r"/scripts/(\S+?\.sh)", line).group(1) for line in extra] == [
        "cleanup/cleanup.sh",
        "overwatch-sweep.sh",
        "cleanup/cleanup_logs.sh",
    ]
    assert crontab_job_lines(text) == jobs


def _grep_remove(pattern: str, text: str) -> str:
    result = subprocess.run(["grep", "-Ev", pattern], input=text, capture_output=True, text=True, timeout=30)
    assert result.returncode in (0, 1), result.stderr
    return result.stdout


@pytest.mark.parametrize(
    "template",
    ["crontab.example", "crontab-small.example", "crontab-medium.example", "crontab-large.example"],
)
@pytest.mark.parametrize("root_name", ["kanban", "kan ban", "k'an.b+an[1](x)"])
def test_removal_pattern_drops_every_job_line_of_the_root_and_keeps_the_rest(tmp_path, template, root_name):
    root = tmp_path / root_name
    other = f"{root}2"
    own = _template_crontab(template, root)
    before = own + _template_crontab(template, other) + _NON_KANBAN_JOB + "\n"
    own_jobs = crontab_job_lines(before, root)
    assert len(own_jobs) > len(crontab_wake_lines(before, root)), "the template carries sweep or cleanup jobs"

    after = _grep_remove(crontab_removal_pattern(before, root), before)

    assert crontab_job_lines(after, root) == []
    assert crontab_job_lines(after, other) == crontab_job_lines(before, other)
    assert crontab_wake_lines(after, other), "the other root's wake lines are kept"
    assert _NON_KANBAN_JOB in after.splitlines()
    removed = [line.strip() for line in before.splitlines() if line not in after.splitlines()]
    assert removed == own_jobs


def test_removal_pattern_drops_a_root_spelled_through_a_symlink_and_keeps_comments(tmp_path):
    root = tmp_path / "real-root"
    root.mkdir()
    link = tmp_path / "link-root"
    link.symlink_to(root)
    commented = f'# */5 * * * * "{root}/scripts/wake-batch.sh" --agent=pm'
    assignment = f"PGAI_AGENT_KANBAN_ROOT_PATH={root}"
    before = "\n".join([assignment, commented, *_other_root_wake_lines(str(link)).splitlines(), _NON_KANBAN_JOB]) + "\n"

    after = _grep_remove(crontab_removal_pattern(before, root), before)

    assert after.splitlines() == [assignment, commented, _NON_KANBAN_JOB]


def test_removal_pattern_verb_prints_the_pattern_and_needs_a_root(tmp_path, kanban_root):
    text = _template_crontab("crontab-small.example", kanban_root)
    result = _lifecycle_cli(tmp_path, kanban_root, "crontab-removal-pattern", input_text=text)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == crontab_removal_pattern(text, kanban_root) + "\n", _diagnostic(result)

    result = _lifecycle_cli(tmp_path, kanban_root, "crontab-removal-pattern", "--format", "json", input_text=text)
    assert json.loads(result.stdout) == {"pattern": crontab_removal_pattern(text, kanban_root)}, _diagnostic(result)

    env = _env(tmp_path, kanban_root)
    env.pop("PGAI_AGENT_KANBAN_ROOT_PATH")
    env.pop("KANBAN_ROOT")
    result = _run(
        [sys.executable, "-m", "pgai_agent_kanban.container.lifecycle", "crontab-removal-pattern"],
        env=env,
        cwd=tmp_path,
        input_text=text,
    )
    assert result.returncode == 2, _diagnostic(result)
    assert "needs --kanban-root" in result.stderr, _diagnostic(result)


def test_fake_crontab_stub_lists_its_text_and_refuses_changes(tmp_path, kanban_root):
    bin_dir = tmp_path / "cronbin"
    install_fake_crontab(bin_dir, _template_crontab("crontab-small.example"))
    env = _env(tmp_path, kanban_root, bin_dir)
    listed = _run(["crontab", "-l"], env=env, cwd=tmp_path)
    assert listed.returncode == 0, _diagnostic(listed)
    assert crontab_wake_lines(listed.stdout), _diagnostic(listed)
    removed = _run(["crontab", "-r"], env=env, cwd=tmp_path)
    assert removed.returncode == 1, _diagnostic(removed)
    assert (bin_dir / "crontab-calls.log").read_text(encoding="utf-8").splitlines() == ["-l", "-r"]

    install_fake_crontab(bin_dir, None)
    none = _run(["crontab", "-l"], env=env, cwd=tmp_path)
    assert none.returncode == 1 and "no crontab for" in none.stderr, _diagnostic(none)


# ---------------------------------------------------------------------------
# Agent sessions
# ---------------------------------------------------------------------------

_TASK = "CODER-20261011-001-add-widget"


def test_no_records_means_no_sessions(kanban_root):
    assert list_agent_sessions(kanban_root, [Process(1, "bash -l"), Process(50, "claude -p x")]) == []


def test_one_running_session_reports_role_and_task(kanban_root):
    _write_record(kanban_root, _TASK, 77)
    sessions = list_agent_sessions(
        kanban_root, parse_process_table(f"  1 bash -l\n 77 claude -p process the kanban task at /k/tasks/{_TASK}\n")
    )
    assert len(sessions) == 1
    assert (sessions[0].role, sessions[0].task_id, sessions[0].pid, sessions[0].provider) == (
        "CODER",
        _TASK,
        77,
        "claude",
    )


def test_records_whose_process_is_gone_or_unrelated_are_not_sessions(kanban_root):
    _write_record(kanban_root, _TASK, 77)  # pid no longer in the table
    _write_record(kanban_root, "WRITER-20261011-002-docs", 88)  # pid reused by an unrelated process
    (kanban_root / "locks" / "task-liveness" / "TESTER-20261011-003-x.record").write_text(
        "holder=claude\npid=\n", encoding="utf-8"
    )
    table = [Process(1, "bash -l"), Process(88, "sleep 30")]
    assert list_agent_sessions(kanban_root, table) == []


def test_session_matches_on_provider_when_command_line_omits_the_task(kanban_root):
    _write_record(kanban_root, "WRITER-20261011-002-docs", 91, holder="codex")
    sessions = list_agent_sessions(kanban_root, [Process(91, "/usr/local/bin/codex exec --full-auto")])
    assert [(s.role, s.task_id) for s in sessions] == [("WRITER", "WRITER-20261011-002-docs")]


def test_sessions_verb_lists_role_and_task(tmp_path, kanban_root):
    result = _lifecycle_cli(
        tmp_path, kanban_root, "sessions", "--kanban-root", str(kanban_root), input_text="  1 bash -l\n"
    )
    assert result.returncode == 3, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)

    _write_record(kanban_root, _TASK, 77)
    result = _lifecycle_cli(
        tmp_path,
        kanban_root,
        "sessions",
        "--kanban-root",
        str(kanban_root),
        input_text=f"  1 bash -l\n 77 claude -p task {_TASK}\n",
    )
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines() == [f"role=CODER task={_TASK} pid=77 provider=claude"], _diagnostic(result)


# ---------------------------------------------------------------------------
# Wake drivers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args, script",
    [
        ("bash /k/scripts/wake-batch.sh --agent=coder --sleep=0", "wake-batch.sh"),
        ("/bin/bash /k/scripts/wake.sh --agent=pm", "wake.sh"),
        ("/k/scripts/wake-now.sh --all", "wake-now.sh"),
        ("bash -c scripts/wake-batch.sh --agent=pm --sleep=0", "wake-batch.sh"),
        ("sh scripts/wake.sh", "wake.sh"),
    ],
    ids=["shebang-batch", "absolute-shell", "direct", "bash-c", "sh"],
)
def test_wake_script_processes_are_drivers(args, script):
    assert wake_driver_processes([Process(1, "bash -l"), Process(50, args)]) == [
        lifecycle.WakeDriver(pid=50, script=script)
    ]


@pytest.mark.parametrize(
    "args",
    [
        "bash -l",
        "python3 /k/scripts/pseudocron.py",
        "tail -f /k/logs/wake.sh.log",
        "vim /k/scripts/wake-batch.sh",
        "bash /k/scripts/wake-batch-helper.sh",
        "claude -p process the kanban task via scripts/wake.sh",
    ],
)
def test_processes_that_only_mention_a_wake_script_are_not_drivers(args):
    assert wake_driver_processes([Process(60, args)]) == []


def test_wake_drivers_and_sweeps_under_a_root_with_a_space_are_found_by_absolute_path():
    table = [
        Process(50, f"bash {_SPACE_ROOT}/scripts/wake-batch.sh --agent=coder --sleep=0"),
        Process(51, f"{_SPACE_ROOT}/scripts/wake-now.sh --all"),
        Process(52, "bash scripts/wake.sh --agent=pm"),
        Process(53, "bash /x/other/scripts/wake.sh --agent=pm"),
        Process(54, f"vim {_SPACE_ROOT}/scripts/wake-batch.sh"),
        Process(60, f"bash {_SPACE_ROOT}/scripts/overwatch-sweep.sh --only block-triage"),
    ]
    assert [(d.pid, d.script) for d in wake_driver_processes(table, _SPACE_ROOT)] == [
        (50, "wake-batch.sh"),
        (51, "wake-now.sh"),
        (52, "wake.sh"),
    ]
    sweeps = overwatch_sweep_processes(table, _SPACE_ROOT)
    assert sweeps == [lifecycle.OverwatchSweep(pid=60, script="overwatch-sweep.sh")]


def test_a_batch_and_the_wake_it_started_count_as_two_drivers_in_pid_order():
    table = parse_process_table(
        "  1 bash -l\n 72 bash /k/scripts/wake.sh --agent=coder\n 70 bash /k/scripts/wake-batch.sh --agent=coder\n"
    )
    assert [(d.pid, d.script) for d in wake_driver_processes(table)] == [(70, "wake-batch.sh"), (72, "wake.sh")]


def test_sessions_verb_reports_busy_for_a_wake_driver_with_no_provider_pid(tmp_path, kanban_root):
    """A wake-batch.sh process and no liveness record: the container is busy."""
    table = f"  1 bash -l\n 40 python3 {kanban_root}/scripts/pseudocron.py\n 50 bash {kanban_root}/scripts/wake-batch.sh --agent=coder\n"
    result = _lifecycle_cli(tmp_path, kanban_root, "sessions", "--kanban-root", str(kanban_root), input_text=table)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines() == ["driver=wake-batch.sh pid=50"], _diagnostic(result)

    as_json = _lifecycle_cli(
        tmp_path,
        kanban_root,
        "sessions",
        "--kanban-root",
        str(kanban_root),
        "--format",
        "json",
        input_text=table,
    )
    assert as_json.returncode == 0, _diagnostic(as_json)
    assert json.loads(as_json.stdout) == {
        "sessions": [],
        "wake_drivers": [{"pid": 50, "script": "wake-batch.sh"}],
        "overwatch_sweeps": [],
    }


def test_sessions_verb_reports_idle_with_no_session_and_no_wake_driver(tmp_path, kanban_root):
    table = (
        f"  1 bash -l\n 40 python3 {kanban_root}/scripts/pseudocron.py\n 61 tail -f {kanban_root}/logs/wake.sh.log\n"
    )
    result = _lifecycle_cli(tmp_path, kanban_root, "sessions", "--kanban-root", str(kanban_root), input_text=table)
    assert result.returncode == 3, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)


def test_sessions_verb_lists_sessions_before_drivers(tmp_path, kanban_root):
    _write_record(kanban_root, _TASK, 77)
    table = f"  1 bash -l\n 70 bash {kanban_root}/scripts/wake-batch.sh\n 77 claude -p task {_TASK}\n"
    result = _lifecycle_cli(tmp_path, kanban_root, "sessions", "--kanban-root", str(kanban_root), input_text=table)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines() == [
        f"role=CODER task={_TASK} pid=77 provider=claude",
        "driver=wake-batch.sh pid=70",
    ], _diagnostic(result)


# ---------------------------------------------------------------------------
# OVERWATCH sweeps
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        "bash /k/scripts/overwatch-sweep.sh --only block-triage --lock-wait 60",
        "/k/scripts/overwatch-sweep.sh",
    ],
    ids=["nudge-shebang", "direct"],
)
def test_overwatch_sweep_processes_are_found(args):
    table = [Process(1, "bash -l"), Process(50, args), Process(51, "tail -f /k/logs/overwatch-trigger.log")]
    assert overwatch_sweep_processes(table) == [lifecycle.OverwatchSweep(pid=50, script="overwatch-sweep.sh")]
    assert wake_driver_processes(table) == []


def test_processes_that_only_mention_the_sweep_are_not_sweeps():
    table = [Process(60, "vim /k/scripts/overwatch-sweep.sh"), Process(61, "bash /k/scripts/overwatch-sweep-helper.sh")]
    assert overwatch_sweep_processes(table) == []


def test_sessions_verb_reports_busy_for_a_running_overwatch_sweep(tmp_path, kanban_root):
    """A detached sweep and nothing else: the container is busy."""
    table = f"  1 bash -l\n 40 python3 {kanban_root}/scripts/pseudocron.py\n 90 bash {kanban_root}/scripts/overwatch-sweep.sh --only block-triage --lock-wait 60\n"
    result = _lifecycle_cli(tmp_path, kanban_root, "sessions", "--kanban-root", str(kanban_root), input_text=table)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines() == ["sweep=overwatch-sweep.sh pid=90"], _diagnostic(result)

    as_json = _lifecycle_cli(
        tmp_path,
        kanban_root,
        "sessions",
        "--kanban-root",
        str(kanban_root),
        "--format",
        "json",
        input_text=table,
    )
    assert json.loads(as_json.stdout) == {
        "sessions": [],
        "wake_drivers": [],
        "overwatch_sweeps": [{"pid": 90, "script": "overwatch-sweep.sh"}],
    }


def test_fake_engine_wake_driver_is_read_as_a_driver(kanban_root):
    proc = wake_driver_process(50, kanban_root, script="wake-now.sh", args="--all")
    assert wake_driver_processes([Process(proc["pid"], proc["args"])]) == [lifecycle.WakeDriver(50, "wake-now.sh")]


# ---------------------------------------------------------------------------
# The fake engine itself, through pgai_docker
# ---------------------------------------------------------------------------


def test_fake_engine_logs_each_invocation_and_answers_from_its_scenario(tmp_path, kanban_root):
    engine = FakeEngine(
        tmp_path / "engine",
        scenario={
            "images": [_IMAGE],
            "containers": {_NAME: container(processes=[scheduler_process(40, kanban_root)])},
        },
    )
    result = _engine_call(engine, tmp_path, kanban_root, "exec", _NAME, "ps", "-eo", "pid=,args=")
    assert result.returncode == 0, _diagnostic(result)
    assert [p.pid for p in scheduler_processes(parse_process_table(result.stdout))] == [40], _diagnostic(result)

    missing = _engine_call(engine, tmp_path, kanban_root, "image", "inspect", "pgai-kanban:nosuch")
    assert missing.returncode == 1 and "No such image" in missing.stderr, _diagnostic(missing)

    assert engine.calls() == [
        ["exec", _NAME, "ps", "-eo", "pid=,args="],
        ["image", "inspect", "pgai-kanban:nosuch"],
    ]
    assert engine.commands() == ["exec ps", "image inspect"]


def test_fake_engine_keeps_state_across_run_scheduler_start_stop_and_rm(tmp_path, kanban_root):
    log = kanban_root / "logs" / "pseudocron.log"
    engine = FakeEngine(
        tmp_path / "engine",
        scenario={
            "images": [_IMAGE],
            "scheduler": {"log": str(log), "fires": True},
        },
    )
    run = _engine_call(engine, tmp_path, kanban_root, "run", "-d", "--name", _NAME, "-v", "/a:/a", _IMAGE)
    assert run.returncode == 0, _diagnostic(run)
    inspect = _engine_call(engine, tmp_path, kanban_root, "container", "inspect", _NAME)
    assert parse_container_state(inspect.stdout).state == STATE_RUNNING, _diagnostic(inspect)

    start = _engine_call(
        engine,
        tmp_path,
        kanban_root,
        "exec",
        _NAME,
        "tmux",
        "new",
        "-d",
        "-s",
        "pseudocron",
        f"python3 {kanban_root}/scripts/pseudocron.py >> {log} 2>&1",
    )
    assert start.returncode == 0, _diagnostic(start)
    assert read_heartbeat(log).found, "a scheduler start with fires=true writes a heartbeat"
    second = _engine_call(
        engine, tmp_path, kanban_root, "exec", _NAME, "tmux", "new", "-d", "-s", "pseudocron", "python3 x/pseudocron.py"
    )
    assert second.returncode == 1, _diagnostic(second)

    assert (
        _engine_call(engine, tmp_path, kanban_root, "rm", _NAME).returncode == 1
    ), "a running container is not removed without -f"
    assert _engine_call(engine, tmp_path, kanban_root, "stop", _NAME).returncode == 0
    assert _engine_call(engine, tmp_path, kanban_root, "rm", _NAME).returncode == 0
    gone = _engine_call(engine, tmp_path, kanban_root, "container", "inspect", _NAME)
    assert classify_query_failure(gone.stderr, gone.returncode) == STATE_ABSENT, _diagnostic(gone)

    docker_use = (kanban_root / "logs" / "docker-use.log").read_text(encoding="utf-8")
    assert "command=docker_run" in docker_use and "command=docker_rm" in docker_use


def test_fake_agent_session_leaves_after_its_polls(tmp_path, kanban_root):
    _write_record(kanban_root, _TASK, 77)
    engine = FakeEngine(
        tmp_path / "engine",
        scenario={
            "containers": {_NAME: container(processes=[agent_process(77, _TASK, exits_after_polls=2)])},
        },
    )
    seen = []
    for _ in range(3):
        result = _engine_call(engine, tmp_path, kanban_root, "exec", _NAME, "ps", "-eo", "pid=,args=")
        assert result.returncode == 0, _diagnostic(result)
        seen.append([s.task_id for s in list_agent_sessions(kanban_root, parse_process_table(result.stdout))])
    assert seen == [[_TASK], [_TASK], []]


def test_fake_engine_forced_failure_answers_before_doing_anything(tmp_path, kanban_root):
    engine = FakeEngine(
        tmp_path / "engine",
        scenario={
            "containers": {_NAME: container()},
            "failures": {"inspect": {"exit": 1, "stderr": "Cannot connect to the Docker daemon"}},
        },
    )
    result = _engine_call(engine, tmp_path, kanban_root, "container", "inspect", _NAME)
    assert result.returncode == 1, _diagnostic(result)
    with pytest.raises(ContainerQueryError):
        classify_query_failure(result.stderr, result.returncode)


_LISTING = "{{.Repository}}|{{.Tag}}|{{.ID}}"


def test_fake_engine_build_adds_its_tags_as_one_image_and_tag_points_another_at_it(tmp_path, kanban_root):
    engine = FakeEngine(tmp_path / "engine", scenario={"images": [_IMAGE]})
    tags = ["-t", "pgai-kanban:rocky9", "-t", "pgai-kanban:dev"]
    build = _engine_call(engine, tmp_path, kanban_root, "build", "-f", "/r/docker/rocky9/Dockerfile", *tags, "/r")
    assert build.returncode == 0, _diagnostic(build)
    tag = _engine_call(engine, tmp_path, kanban_root, "tag", "pgai-kanban:rocky9", "pgai-kanban:latest")
    assert tag.returncode == 0, _diagnostic(tag)

    listing = _engine_call(engine, tmp_path, kanban_root, "images", "--format", _LISTING)
    rows = dict(line.rsplit("|", 1) for line in listing.stdout.splitlines())
    assert rows["pgai-kanban|rocky9"] == rows["pgai-kanban|dev"] == rows["pgai-kanban|latest"], listing.stdout
    plain = _engine_call(engine, tmp_path, kanban_root, "images")
    assert plain.stdout.splitlines() == [_IMAGE, "pgai-kanban:rocky9", "pgai-kanban:dev"], plain.stdout

    missing = _engine_call(engine, tmp_path, kanban_root, "tag", "pgai-kanban:nosuch", "pgai-kanban:latest")
    assert missing.returncode == 1 and "No such image" in missing.stderr, _diagnostic(missing)


def test_fake_engine_fails_only_the_builds_of_the_flavors_its_scenario_names(tmp_path, kanban_root):
    engine = FakeEngine(tmp_path / "engine", scenario={"build_failures": ["rocky9"]})
    failed = _engine_call(engine, tmp_path, kanban_root, "build", "-f", "/r/docker/rocky9/Dockerfile", "-t", "x:r", ".")
    built = _engine_call(engine, tmp_path, kanban_root, "build", "-f", "/r/docker/debian/Dockerfile", "-t", "x:d", ".")

    assert failed.returncode == 1 and "rocky9" in failed.stderr, _diagnostic(failed)
    assert built.returncode == 0, _diagnostic(built)
    assert engine.scenario()["images"] == ["x:d"]


def test_fake_engine_image_rm_and_reference_filter(tmp_path, kanban_root):
    engine = FakeEngine(tmp_path / "engine", scenario={"images": ["matrix-a:1", "matrix-b:1", "other:1"]})
    filter_argv = ["images", "--filter", "reference=matrix-*", "--format", _LISTING]
    filtered = _engine_call(engine, tmp_path, kanban_root, *filter_argv)
    assert [line.split("|")[0] for line in filtered.stdout.splitlines()] == ["matrix-a", "matrix-b"], filtered.stdout

    assert _engine_call(engine, tmp_path, kanban_root, "image", "rm", "--force", "matrix-a:1", "gone:1").returncode == 0
    assert _engine_call(engine, tmp_path, kanban_root, "rmi", "gone:1").returncode == 1
    assert engine.scenario()["images"] == ["matrix-b:1", "other:1"]


# ---------------------------------------------------------------------------
# Status report
# ---------------------------------------------------------------------------


def test_status_report_running_with_scheduler_session_and_cron_conflict(kanban_root):
    (kanban_root / "logs" / "pseudocron.log").write_text(
        _BANNER + "2026-10-11T07:59:00Z fired (minute=59): x\n", encoding="utf-8"
    )
    _write_record(kanban_root, _TASK, 77)
    state = parse_container_state(
        json.dumps(
            [
                {
                    "Name": "/" + _NAME,
                    "State": {"Status": "running", "StartedAt": "2026-10-11T07:00:00Z"},
                    "Config": {"Image": _IMAGE},
                }
            ]
        ),
        now=_NOW,
    )
    table = [Process(1, "bash -l"), Process(40, "python3 /k/scripts/pseudocron.py"), Process(77, f"claude -p {_TASK}")]
    report = build_status_report(
        state,
        processes=table,
        kanban_root=kanban_root,
        crontab_text=_template_crontab("crontab-small.example", kanban_root),
        now=_NOW,
    )
    assert report.exit_code == 0
    data = report.to_dict()
    assert data["container"]["state"] == "running" and data["container"]["image"] == _IMAGE
    assert data["container"]["uptime_seconds"] == 3600
    assert data["scheduler"] == {"running": True, "pids": [40]}
    assert data["heartbeat"]["age_seconds"] == 60
    assert data["agent_sessions"] == [{"role": "CODER", "task_id": _TASK, "pid": 77, "provider": "claude"}]
    assert data["host_crontab"]["wake_lines_present"] is True
    text = render_status_text(report)
    assert any(line.startswith("ERROR: host crontab carries") for line in text.splitlines()), text

    # Another root's wake lines are not this kanban's conflict.
    other = build_status_report(
        state,
        processes=table,
        kanban_root=kanban_root,
        crontab_text=_template_crontab("crontab-small.example", "/srv/other"),
        now=_NOW,
    )
    assert other.to_dict()["host_crontab"]["wake_lines_present"] is False
    assert not any(line.startswith("ERROR: host crontab") for line in render_status_text(other).splitlines())


@pytest.mark.parametrize(
    "scenario_container, expected_state, expected_exit",
    [
        (None, "absent", 3),
        (container(status="exited"), "stopped", 3),
        (container(), "running", 3),
        ("with-scheduler", "running", 0),
    ],
)
def test_status_verb_exit_code_per_state_from_fake_engine(
    tmp_path, kanban_root, scenario_container, expected_state, expected_exit
):
    if scenario_container == "with-scheduler":
        scenario_container = container(processes=[scheduler_process(40, kanban_root)])
    engine = FakeEngine(
        tmp_path / "engine",
        scenario={
            "images": [_IMAGE],
            "containers": {_NAME: scenario_container} if scenario_container else {},
        },
    )
    inspect = _engine_call(engine, tmp_path, kanban_root, "container", "inspect", _NAME)
    inspect_file, stderr_file, ps_file = tmp_path / "inspect.json", tmp_path / "inspect.err", tmp_path / "ps.txt"
    inspect_file.write_text(inspect.stdout, encoding="utf-8")
    stderr_file.write_text(inspect.stderr, encoding="utf-8")
    args = [
        "status",
        "--format",
        "json",
        "--name",
        _NAME,
        "--kanban-root",
        str(kanban_root),
        "--input",
        str(inspect_file),
        "--exit-code",
        str(inspect.returncode),
        "--stderr-file",
        str(stderr_file),
    ]
    if expected_state == "running":
        ps = _engine_call(engine, tmp_path, kanban_root, "exec", _NAME, "ps", "-eo", "pid=,args=")
        ps_file.write_text(ps.stdout, encoding="utf-8")
        args += ["--ps-file", str(ps_file)]
    result = _lifecycle_cli(tmp_path, kanban_root, *args)
    assert result.returncode == expected_exit, _diagnostic(result)
    data = json.loads(result.stdout)
    assert data["container"]["state"] == expected_state, _diagnostic(result)
    assert data["exit_code"] == expected_exit
    assert set(data) >= {"container", "scheduler", "heartbeat", "agent_sessions", "host_crontab", "temp_root", "errors"}
    assert data["temp_root"]["path"] == str(tmp_path / "tmp")
    assert data["temp_root"]["mounted"] is (None if expected_state == "absent" else False), data["temp_root"]


# ---------------------------------------------------------------------------
# Temp root
# ---------------------------------------------------------------------------

_TEMP = "/srv/pgai_kanban_tmp"


def _with_mounts(*mounts: Mount, state: str = STATE_RUNNING) -> ContainerState:
    return ContainerState(name=_NAME, state=state, mounts=tuple(mounts))


@pytest.mark.parametrize(
    "mounts, mounted, destination, text",
    [
        ((Mount(_TEMP, _TEMP, "bind"),), True, _TEMP, f"{_TEMP} (mounted)"),
        ((Mount(_TEMP, "/data/tmp", "bind"),), True, _TEMP, f"{_TEMP} (mounted from /data/tmp)"),
        ((Mount("/srv", "/srv", "bind"),), True, "/srv", f"{_TEMP} (mounted, under the mount at /srv)"),
        ((Mount("/srv", "/srv"), Mount(_TEMP + "/", _TEMP)), True, _TEMP + "/", f"{_TEMP} (mounted)"),
        ((), False, None, f"{_TEMP} (not mounted: on the container's own layer)"),
        ((Mount("/srv/pgai"), Mount("/home/op")), False, None, f"{_TEMP} (not mounted: on the container's own layer)"),
        ((Mount("/", "/"),), False, None, f"{_TEMP} (not mounted: on the container's own layer)"),
    ],
    ids=["same-path", "other-source", "under-parent", "exact-beats-parent", "none", "unrelated", "slash"],
)
def test_temp_root_mount_reads_the_container_mounts(mounts, mounted, destination, text):
    found = temp_root_mount(_TEMP, _with_mounts(*mounts))
    assert found.path == _TEMP and found.mounted is mounted
    assert found.mount_destination == destination
    assert found.describe() == text


def test_temp_root_through_a_symlink_matches_the_mount_of_its_target(tmp_path):
    target = tmp_path / "real_tmp"
    target.mkdir()
    link = tmp_path / "link_tmp"
    link.symlink_to(target)
    found = temp_root_mount(str(link), _with_mounts(Mount(str(target.resolve()), str(target.resolve()), "bind")))
    assert found.mounted is True and found.describe() == f"{link} (mounted)"


def test_temp_root_of_a_stopped_container_is_read_and_of_an_absent_one_is_unknown():
    stopped = temp_root_mount(_TEMP, _with_mounts(Mount(_TEMP, _TEMP), state=STATE_STOPPED))
    assert stopped.mounted is True
    absent = temp_root_mount(_TEMP, ContainerState(name=_NAME, state=STATE_ABSENT))
    assert absent.mounted is None and absent.describe() == f"{_TEMP} (mount unknown: no container)"
    assert absent.to_dict() == {
        "path": _TEMP,
        "mounted": None,
        "mount_type": None,
        "mount_source": None,
        "mount_destination": None,
    }


@pytest.mark.parametrize("mounted", [True, False], ids=["mounted", "not-mounted"])
def test_status_report_carries_the_temp_root_without_an_error_or_a_new_exit_code(kanban_root, mounted):
    mounts = (Mount(_TEMP, _TEMP, "bind"),) if mounted else ()
    table = [Process(1, "bash -l"), Process(40, "python3 /k/scripts/pseudocron.py")]
    report = build_status_report(
        _with_mounts(*mounts), processes=table, kanban_root=kanban_root, now=_NOW, temp_root=_TEMP
    )
    assert report.exit_code == 0 and report.errors == ()
    assert report.to_dict()["temp_root"] == {
        "path": _TEMP,
        "mounted": mounted,
        "mount_type": "bind" if mounted else None,
        "mount_source": _TEMP if mounted else None,
        "mount_destination": _TEMP if mounted else None,
    }
    lines = render_status_text(report).splitlines()
    expected = "(mounted)" if mounted else "(not mounted: on the container's own layer)"
    assert f"temp root:       {_TEMP} {expected}" in lines, lines
    assert not any(line.startswith("ERROR:") for line in lines), lines


def test_status_report_resolves_the_temp_root_from_the_kanban_root(kanban_root, monkeypatch):
    monkeypatch.delenv("PGAI_AGENT_KANBAN_TEMP_DIR", raising=False)
    monkeypatch.delenv("PGAI_TEST_TEMP_PARENT", raising=False)
    (kanban_root / "kanban.cfg").write_text("[paths]\ntmp_root = /srv/scratch\n", encoding="utf-8")
    report = build_status_report(ContainerState(name=_NAME, state=STATE_ABSENT), kanban_root=kanban_root, now=_NOW)
    assert report.temp_root.path == "/srv/scratch/pgai_kanban_tmp" and report.temp_root.mounted is None
    assert report.exit_code == 3


def test_status_verb_reports_the_environment_temp_root_and_its_mount(tmp_path, kanban_root):
    temp = tmp_path / "tmp"
    inspect_file = tmp_path / "inspect.json"
    inspect_file.write_text(
        json.dumps([{"State": {"Status": "exited"}, "Mounts": [bind_mount(temp)]}]), encoding="utf-8"
    )
    result = _lifecycle_cli(
        tmp_path, kanban_root, "status", "--name", _NAME, "--kanban-root", str(kanban_root), "--input", str(inspect_file)
    )
    assert result.returncode == 3, _diagnostic(result)
    assert f"temp root:       {temp} (mounted)" in result.stdout.splitlines(), _diagnostic(result)
