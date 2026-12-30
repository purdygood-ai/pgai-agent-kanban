"""Tests of scripts/lib/wake_task_transition.sh: a task's state and its queue marker move together or not at all."""

from __future__ import annotations

import concurrent.futures
import json
import pathlib
import shlex
import signal
import sys

import pytest

from pgai_agent_kanban.lib.atomic_write import serialized_update
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.metrics import blocked_ledger
from pgai_agent_kanban.ops.write import queue_lock_path
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

TASK = "CODER-20260110-001-add-login"
OTHER = "CODER-20260110-002-add-logout"
THIRD = "CODER-20260110-003-add-reset"
# The marker table of the SOP's queue section.
MARKERS = {"BACKLOG": " ", "WAITING": "W", "WORKING": "A", "BLOCKED": "B", "DONE": "x", "WONT-DO": "x"}

REAL_PYTHON = f'{shlex.quote(sys.executable)} "$@"'


class Lane:
    """One project's task folders and its CODER queue, and the environment a wake reads them in."""

    def __init__(self, tmp_path: pathlib.Path, shims: RecordingShims) -> None:
        self.tmp_path = tmp_path
        self.shims = shims
        self.root = tmp_path / "root"
        self.tasks = self.root / "projects" / "demo" / "tasks"
        self.queue = self.tasks / "queues" / "coder_backlog.md"
        self.queue.parent.mkdir(parents=True)
        self.queue.write_text("# CODER Backlog\n\n", encoding="utf-8")
        (tmp_path / "temp").mkdir()

    def add(self, task_id: str, state: str = "WORKING", *, queued: bool = True) -> pathlib.Path:
        """Create *task_id* in *state* with its queue line; return its status.md."""
        status = self.tasks / task_id / "status.md"
        status.parent.mkdir()
        status.write_text(self.status_text(state), encoding="utf-8")
        if queued:
            with self.queue.open("a", encoding="utf-8") as handle:
                handle.write(self.line(task_id, state))
        return status

    @staticmethod
    def status_text(state: str) -> str:
        return f"# Status\n\n## State\n{state}\n\n## Summary\nHalf done.\n\n## Blockers\nnone\n"

    @staticmethod
    def line(task_id: str, state: str) -> str:
        return f"- [{MARKERS[state]}] {task_id} \u2014 a [small] step\n"

    def queue_text(self, **states: str) -> str:
        """The queue file as it reads when TASK, OTHER and THIRD, those named, are in these states."""
        return "# CODER Backlog\n\n" + "".join(self.line(globals()[name], state) for name, state in states.items())

    def python(self, on_marker_write: str) -> Shim:
        """Run *on_marker_write* in place of the queue-marker write, and every other Python call for real."""
        body = f'case " $* " in *" commit_marker "*) {on_marker_write} ;; esac\nexec {REAL_PYTHON}'
        return self.shims.add("python3", body=body)

    def run(self, script: str) -> BashResult:
        """Run *script* in the wake's strict mode with the task-state libraries loaded; no signal is ignored."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "BACKLOG": str(self.queue),
                "TASKS_ROOT": str(self.tasks),
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
            },
        )
        prelude = (
            "set -euo pipefail\nexport WAKE_PID=$$\n"
            + make_log_stub_fragment(self.tmp_path / "wake.log")
            + "\nsource scripts/lib/wake_task_state.sh\nsource scripts/lib/wake_task_transition.sh\n"
            + 'move() { transition_task_state "$1" "$TASKS_ROOT/$1/status.md" "$2"; }\n'
        )
        # A detached start leaves SIGINT ignored, and bash cannot trap a signal ignored at its own start.
        script = shlex.join(["env", "--default-signal=TERM,INT,HUP", "bash", "-c", prelude + script])
        return run_bash(self.tmp_path, f"exec {script}", base_env=env)


@pytest.fixture
def lane(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Lane:
    return Lane(tmp_path, recording_shims)


def _assert_refused(result: BashResult) -> dict:
    """Assert *result* failed with an error, a message and a remedy on stderr; return the three."""
    assert result.returncode not in (0, None), result.stdout
    refusal = parse_error_contract(result.stderr)
    assert refusal and all(refusal[part] for part in ("error", "message", "remedy")), result.stderr
    return refusal


@pytest.mark.rule("TASK-03")
def test_each_state_is_written_with_the_marker_derived_from_it(lane: Lane):
    ids = {state: f"CODER-20260110-{number:03d}-step" for number, state in enumerate(MARKERS, start=11)}
    for state, task_id in ids.items():
        lane.add(task_id, "BACKLOG" if state == "WORKING" else "WORKING")

    result = lane.run("\n".join(f"move {task_id} {state}" for state, task_id in ids.items()))

    assert result.returncode == 0, result.stderr
    assert lane.queue.read_text(encoding="utf-8") == "# CODER Backlog\n\n" + "".join(
        lane.line(task_id, state) for state, task_id in ids.items()
    )
    stored = {state: (lane.tasks / task_id / "status.md").read_text(encoding="utf-8") for state, task_id in ids.items()}
    assert stored == {state: lane.status_text(state) for state in ids}


@pytest.mark.rule("TASK-03")
def test_a_state_outside_the_six_touches_neither_file(lane: Lane):
    status = lane.add(TASK)
    refusal = _assert_refused(lane.run(f"move {TASK} COMPLETED"))
    assert "COMPLETED" in refusal["message"]
    assert status.read_text(encoding="utf-8") == lane.status_text("WORKING")
    assert lane.queue.read_text(encoding="utf-8") == lane.queue_text(TASK="WORKING")


@pytest.mark.rule("TASK-03")
@pytest.mark.parametrize("fault", ["no-line-for-the-task", "writer-fails"])
def test_a_failed_marker_write_rolls_the_state_back_and_is_reported(lane: Lane, fault: str):
    lane.add(OTHER, "BACKLOG")
    status = lane.add(TASK, queued=fault == "writer-fails")
    if fault == "writer-fails":
        lane.python("exit 1")
    queue_before = lane.queue.read_text(encoding="utf-8")

    refusal = _assert_refused(lane.run(f"move {TASK} DONE\necho moved"))

    assert TASK in refusal["message"]
    assert status.read_text(encoding="utf-8") == lane.status_text("WORKING")
    assert lane.queue.read_text(encoding="utf-8") == queue_before


@pytest.mark.rule("TASK-03")
def test_a_failed_state_write_leaves_the_marker_alone(lane: Lane):
    status = lane.add(TASK)
    without_state = lane.status_text("WORKING").replace("## State\nWORKING\n\n", "")
    status.write_text(without_state, encoding="utf-8")
    refusal = _assert_refused(lane.run(f"move {TASK} DONE"))
    assert str(status) in refusal["message"]
    assert status.read_text(encoding="utf-8") == without_state
    assert lane.queue.read_text(encoding="utf-8") == lane.queue_text(TASK="WORKING")


@pytest.mark.rule("TASK-03")
def test_a_rollback_that_cannot_land_is_its_own_refusal(lane: Lane):
    status = lane.add(TASK)
    lane.python(f"chmod 0555 {shlex.quote(str(status.parent))}; exit 1")
    try:
        refusal = _assert_refused(lane.run(f"move {TASK} DONE\necho moved"))
    finally:
        status.parent.chmod(0o755)

    assert refusal["error"] == "wake.transition.rollback-failed"
    assert status.read_text(encoding="utf-8") == lane.status_text("DONE")
    assert lane.queue.read_text(encoding="utf-8") == lane.queue_text(TASK="WORKING")
    assert str(status) in refusal["message"] and str(lane.queue) in refusal["message"]
    kept = [path for path in (lane.tmp_path / "temp").rglob("*") if path.is_file() and str(path) in refusal["message"]]
    assert [path.read_text(encoding="utf-8") for path in kept] == [lane.status_text("WORKING")]


@pytest.mark.rule("TASK-03")
@pytest.mark.parametrize(("name", "marker_landed"), [("TERM", False), ("INT", False), ("HUP", False), ("TERM", True)])
def test_a_signal_between_the_two_writes_leaves_state_and_marker_in_agreement(
    lane: Lane, name: str, marker_landed: bool
):
    status = lane.add(TASK)
    lane.python(f'{REAL_PYTHON + "; " if marker_landed else ""}kill -{name} "$WAKE_PID"; exit 1')

    result = lane.run(f"move {TASK} BLOCKED\necho moved")

    state = "BLOCKED" if marker_landed else "WORKING"
    assert status.read_text(encoding="utf-8") == lane.status_text(state)
    assert lane.queue.read_text(encoding="utf-8") == lane.queue_text(TASK=state)
    assert (result.returncode, "moved" in result.stdout) == (-getattr(signal, f"SIG{name}"), False)


def _waiting_for(lock: pathlib.Path) -> int:
    """How many processes wait for a flock on *lock* (the ``->`` lines the kernel lists for its inode)."""
    inode = f":{lock.stat().st_ino} "
    held = pathlib.Path("/proc/locks").read_text(encoding="utf-8").splitlines()
    return sum("->" in line and inode in line for line in held)


@pytest.mark.rule("TASK-03")
def test_two_transitions_in_one_queue_file_at_once_both_land(lane: Lane):
    first, second = lane.add(TASK), lane.add(OTHER)
    lane.add(THIRD)
    lock = queue_lock_path(lane.queue)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        with serialized_update(lock, holder="test", op="hold"):
            moves = pool.submit(lane.run, f"move {TASK} DONE & a=$!\nmove {OTHER} BLOCKED & b=$!\nwait $a\nwait $b")
            wait_until(lambda: _waiting_for(lock) == 2, limit=8, what="both marker writers waiting for the lock")
            # The holder's own change: a writer that read the file before its turn would undo it.
            changed = lane.queue_text(TASK="WORKING", OTHER="WORKING", THIRD="WAITING")
            lane.queue.write_text(changed, encoding="utf-8")
        result = moves.result()

    assert result.returncode == 0, result.stderr
    assert lane.queue.read_text(encoding="utf-8") == lane.queue_text(TASK="DONE", OTHER="BLOCKED", THIRD="WAITING")
    assert first.read_text(encoding="utf-8") == lane.status_text("DONE")
    assert second.read_text(encoding="utf-8") == lane.status_text("BLOCKED")


@pytest.mark.rule("TASK-04")
def test_the_state_goes_through_the_status_writer_and_the_marker_through_the_ops_writer(lane: Lane):
    status = lane.add(TASK)
    python = lane.python("exit 0")

    assert lane.run(f"move {TASK} WORKING\nmove {TASK} BLOCKED").returncode == 0

    writes = [call[call.index("-m") + 1 :] for call in python.calls if "-m" in call]
    assert ["pgai_agent_kanban.ops", "commit_marker", str(lane.queue), TASK, "B"] in writes
    assert any(call[0] == "pgai_agent_kanban.task_status" and str(status) in call for call in writes)
    # With the ops writer stubbed no other code wrote the marker.
    assert lane.queue.read_text(encoding="utf-8") == lane.queue_text(TASK="WORKING")


@pytest.mark.rule("BLOCK-11")
def test_a_move_out_of_blocked_or_to_an_end_state_closes_the_tasks_block_interval(lane: Lane):
    ledger = lane.root / "projects" / "demo" / "metrics" / "blocked-intervals.jsonl"
    states = ("BACKLOG", "WAITING", "BLOCKED", "DONE", "WONT-DO")
    ids = {state: f"CODER-20260110-{number:03d}-step" for number, state in enumerate(states, start=11)}
    for task_id in ids.values():
        lane.add(task_id, "BLOCKED")
        blocked_ledger.append_block_start(ledger, "v1.2.0", f"task:{task_id}", "2026-01-10T08:00:00+00:00")

    result = lane.run("\n".join(f"move {task_id} {state}" for state, task_id in ids.items()))

    assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    closed = [record["source"] for record in records if record["kind"] == "block-end"]
    # The one that stays BLOCKED keeps its interval open.
    assert closed == [f"task:{ids[state]}" for state in states if state != "BLOCKED"]
    assert {record["version"] for record in records} == {"v1.2.0"}
