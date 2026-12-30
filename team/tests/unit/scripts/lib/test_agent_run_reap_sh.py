"""Tests of ``scripts/lib/agent_run_reap.sh``: what is left running when an agent run has ended."""

from __future__ import annotations

import pathlib
import signal
import subprocess

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.process_liveness import is_alive
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM = pathlib.Path(__file__).resolve().parents[4]

_LOAD = """\
source scripts/lib/script_common.sh
source scripts/lib/agent_run_reap.sh
set -euo pipefail
log() { printf '%s\\n' "$*" >> "$WORK/wake.log"; }
KILL_GRACE_SECONDS=1
"""

# One run, and what it leaves behind. Every process started here waits on the
# test's own pipe (descriptor 3) in a session of its own, and its parent is
# gone at once, as a tool the agent put in the background is.
_RUN = """\
exec 3<&0
left() {  # left <name> <command...>
  local name="$1"
  shift
  ( setsid "$@" <&3 >/dev/null 2>&1 & echo "$!" > "$WORK/$name.new" )
  mv "$WORK/$name.new" "$WORK/$name.pid"
}
agent_run_begin CODER-20260115-001-task
run_id="$PGAI_AGENT_RUN_ID"
"""
_LEFT_BEHIND = """\
left run-plain cat
left run-stubborn bash -c 'trap "" TERM; : > "$WORK/deaf"; exec cat'
left other-run env PGAI_AGENT_RUN_ID="${run_id}1" cat
left other-variable env -u PGAI_AGENT_RUN_ID LAST_RUN_ID="$run_id" cat
left other-command-line env -u PGAI_AGENT_RUN_ID bash -c 'read -r _' "PGAI_AGENT_RUN_ID=$run_id"
until [[ -e "$WORK/deaf" ]]; do :; done
"""
# A supervisor that puts a new worker in its place when it is told to stop.
_SUPERVISOR = """\
export -f left
left run-supervisor bash -c 'trap "left run-worker cat; exit" TERM; : > "$WORK/ready"; read -r _'
until [[ -e "$WORK/ready" ]]; do :; done
"""

# The real scan over a folder in /proc's place, where one process of the run has
# a stat that cannot be read (a folder: root cannot read it either).
_UNREADABLE_PROC = """\
eval "real_$(declare -f pp_run_ops)"
pp_run_ops() {
  [[ "$1" == *.process_reap ]] || { real_pp_run_ops "$@"; return; }
  shift
  python3 -c '
import pathlib, sys
from pgai_agent_kanban.lib import process_reap
process_reap._PROC = pathlib.Path(sys.argv[1])
sys.exit(process_reap.main(sys.argv[2:]))' "$WORK/proc" "$@"
}
agent_run_begin CODER-20260115-001-task
mkdir -p "$WORK/proc/4242/stat"
printf 'PGAI_AGENT_RUN_ID=%s\\0' "$PGAI_AGENT_RUN_ID" > "$WORK/proc/4242/environ"
agent_run_end
"""

_ENDINGS = {
    "ended by itself": "agent_run_end",
    "its wake was stopped": "trap 'cleanup_on_exit TERM' TERM\nkill -TERM $$\nread -r _",
}


@pytest.fixture
def wake_env(tmp_path: pathlib.Path) -> dict[str, str]:
    root = tmp_path / "root"
    root.mkdir()
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "WORK": str(tmp_path),
        },
    )


def _run_wake(process_holder: ProcessHolder, env: dict[str, str], script: str) -> subprocess.Popen:
    """Run *script* with the wake's libraries to its end; what it leaves running is ended at teardown."""
    wake = process_holder.start(["bash", "-c", _LOAD + script], env=env, cwd=_TEAM)
    wait_until(lambda: wake.poll() is not None, limit=8, what="the end of the wake")
    return wake


def _still_running(work: pathlib.Path) -> dict[str, bool]:
    """Each process ``left`` started, by name, and whether it still runs."""
    return {path.stem: is_alive(int(path.read_text(encoding="utf-8"))) for path in work.glob("*.pid")}


@pytest.mark.rule("DISP-07")
@pytest.mark.parametrize("ending", _ENDINGS)
def test_a_run_s_end_stops_every_process_that_carries_its_id_and_no_other(process_holder, wake_env, tmp_path, ending):
    wake = _run_wake(process_holder, wake_env, _RUN + _LEFT_BEHIND + _ENDINGS[ending])

    assert wake.returncode == (0 if ending == "ended by itself" else 128 + signal.SIGTERM)
    assert _still_running(tmp_path) == {
        "run-plain": False,
        "run-stubborn": False,
        "other-run": True,
        "other-variable": True,
        "other-command-line": True,
    }


@pytest.mark.rule("DISP-07")
def test_a_worker_started_while_the_run_is_being_stopped_is_stopped_too(process_holder, wake_env, tmp_path):
    _run_wake(process_holder, wake_env, _RUN + _SUPERVISOR + "agent_run_end")

    assert _still_running(tmp_path) == {"run-supervisor": False, "run-worker": False}
    stopped = (tmp_path / "wake.log").read_text(encoding="utf-8")
    for name in ("run-supervisor", "run-worker"):
        assert f"pid={(tmp_path / f'{name}.pid').read_text(encoding='utf-8').strip()} " in stopped


@pytest.mark.rule("DISP-07")
def test_a_reap_that_could_not_read_all_of_proc_says_so_in_the_wake_log(process_holder, wake_env, tmp_path):
    wake = _run_wake(process_holder, wake_env, _UNREADABLE_PROC)

    assert wake.returncode == 0

    warnings = [line for line in (tmp_path / "wake.log").read_text(encoding="utf-8").splitlines() if "WARNING" in line]
    assert any(str(tmp_path / "proc/4242/stat") in line for line in warnings)


@pytest.mark.rule("DISP-07")
def test_the_end_of_a_run_leaves_another_run_of_the_same_task_alone(process_holder, wake_env, tmp_path):
    two_runs = "left first-run cat\nagent_run_begin CODER-20260115-001-task\nleft second-run cat\nagent_run_end"

    _run_wake(process_holder, wake_env, _RUN + two_runs)

    assert _still_running(tmp_path) == {"first-run": True, "second-run": False}
