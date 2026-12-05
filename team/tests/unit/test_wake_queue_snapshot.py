"""
test_wake_queue_snapshot.py
===========================
The wake's queue scans and id-gate checks read one kept snapshot
(team/scripts/lib/wake_queue_snapshot.sh).

What is locked in:
  - The five readers (get_first_pending_task, recheck_waiting_tasks,
    recheck_blocked_tasks, reconcile_stale_active and, through them,
    _narrate_malformed_queue_task_ids), run in the wake's order, make one
    Python start between them while nothing they read changes.
  - Each prints, logs and decides exactly what its separate calls print,
    log and decide: the same output with the snapshot as with it failed
    (every use then makes the separate call), malformed lines refused and
    unreadable status files narrated once per scan.
  - A status.md another process edits in place, creates or removes between
    two readers is seen by the second.
  - A snapshot is not served once a subshell rewrote the stamp after it.
  - A failed snapshot falls back to the separate calls and is not retried
    while nothing it read changed.
  - The bash section table matches the snapshot verb's SNAPSHOT_SECTIONS.

Every case runs the real stage files in a sandbox root under tmp_path, its
python3 starts logged by a first-on-PATH wrapper.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import textwrap
import time

import pytest

from pgai_agent_kanban.lib.queue_scan import SNAPSHOT_SECTIONS
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.section_reader_starts import install_start_log

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "lib"

_WAITING = "CODER-20260101-001-waiting-on-a-blocked-task"
_BLOCKED = "CODER-20260101-002-blocked-on-a-question"
_PENDING = "CODER-20260101-003-ready"
_DONE = "CODER-20260101-004-finished"
_UNREADABLE = "CODER-20260101-005-not-utf8"
_LATE = "CODER-20260101-006-no-status-yet"

_SNAPSHOT_START = "-m pgai_agent_kanban.lib.queue_scan snapshot "
_SEPARATE_STARTS = ("-m pgai_agent_kanban.ops scan_queue ", "-m pgai_agent_kanban.lib.queue_task_id_scan ")


def _status(state: str, needs_human: str = "no") -> str:
    return f"## State\n{state}\n\n## Summary\nTBD\n\n## Needs Human\n{needs_human}\n\n## Blocked Reason\nnone\n"


class _Box:
    """A sandbox kanban root with one project's tasks and CODER queue."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.root = tmp_path / "kanban"
        self.tasks = self.root / "projects" / "demo" / "tasks"
        self.queue = self.tasks / "queues" / "coder_backlog.md"
        self.temp = self.root / "tmp"
        for path in (self.tasks / "queues", self.temp, self.root / "home"):
            path.mkdir(parents=True, exist_ok=True)
        self.bin_dir, self.starts = install_start_log(tmp_path)

    def task(self, task_id: str, status: str | bytes | None, prerequisites: str = "none") -> pathlib.Path:
        folder = self.tasks / task_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "README.md").write_text(f"# Task\n\n## Prerequisites\n{prerequisites}\n", encoding="utf-8")
        status_file = folder / "status.md"
        if isinstance(status, bytes):
            status_file.write_bytes(status)
        elif status is not None:
            status_file.write_text(status, encoding="utf-8")
        return status_file

    def write_queue(self, *lines: str) -> None:
        self.queue.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")

    def age_inputs(self) -> None:
        """Date every fixture file a minute back, so a stamp written now is newer."""
        past = time.time() - 60
        for path in [self.queue, *self.tasks.rglob("*")]:
            os.utime(path, (past, past))

    def run(self, body: str, *, temp_root: bool = True) -> subprocess.CompletedProcess:
        self.starts.write_text("", encoding="utf-8")
        script = textwrap.dedent(f"""\
            set -euo pipefail
            cd '{_TEAM_DIR}'
            log() {{ echo "[test] wake: $*" >&2; }}
            BACKLOG='{self.queue}'
            TASKS_ROOT='{self.tasks}'
            KANBAN_ROOT='{self.root}'
            TEAM_ROOT='{self.root}'
            AGENT=coder
            get_release_state_field() {{ echo none; }}
            transient_retry_field() {{ printf '%s\\n' "${{3:-}}"; }}
            transient_retry_limit() {{ echo 3; }}
            source '{_LIB}/pp_run_ops.sh'
            source '{_LIB}/error_contract.sh'
            source '{_LIB}/block_record.sh'
            source '{_LIB}/wake_task_state.sh'
            source '{_LIB}/wake_reconcile_sweeps.sh'
            PATH='{self.bin_dir}':"$PATH"
            """) + textwrap.dedent(body)
        extra = {"PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root)}
        if temp_root:
            extra["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(self.temp)
        env = build_scrubbed_env(home_dir=self.root / "home", extra_env=extra)
        if not temp_root:
            env.pop("PGAI_AGENT_KANBAN_TEMP_DIR", None)
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120, env=env)

    def start_count(self, *needles: str) -> int:
        lines = self.starts.read_text(encoding="utf-8").splitlines()
        return sum(1 for line in lines if any(needle in f"{line} " for needle in needles))


def _explain(proc: subprocess.CompletedProcess) -> str:
    return f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


# A queue every reader acts on, none of them writes: a WAITING task held by
# an unmet prerequisite, a BLOCKED task waiting on a human, a BACKLOG task, a
# done line, a status.md that is not UTF-8, and a malformed line per class.
def _quiet_queue(box: _Box) -> None:
    box.task(_UNREADABLE, b"## State\nBACKLOG \xff\n")
    box.task(_WAITING, _status("WAITING"), prerequisites=_BLOCKED)
    box.task(_BLOCKED, _status("BLOCKED", needs_human="yes"))
    box.task(_PENDING, _status("BACKLOG"))
    box.task(_DONE, _status("DONE"))
    box.write_queue(
        f"- [ ] {_UNREADABLE} — its status is not UTF-8",
        f"- [W] {_WAITING} — fixture task",
        f"- [B] {_BLOCKED}",
        "- [ ] ../escape",
        "- [W] bad.id",
        "- [B] Lower-1",
        "- [A] ../active",
        f"- [ ] {_PENDING}",
        f"- [x] {_DONE}",
    )
    box.age_inputs()


_WAKE_ORDER = """\
    reconcile_stale_active
    echo "pending: $(get_first_pending_task || echo none)"
    recheck_waiting_tasks
    recheck_blocked_tasks
    echo "pending: $(get_first_pending_task || echo none)"
    """

# The snapshot fails outright: every use makes the separate call it stands for.
_NO_SNAPSHOT = """\
    _wake_queue_snapshot_run() { printf '1\\0'; }
    """


def test_a_pass_makes_one_python_start_for_its_queue_scans_and_id_gate_checks(tmp_path: pathlib.Path) -> None:
    box = _Box(tmp_path)
    _quiet_queue(box)
    proc = box.run(_WAKE_ORDER)
    assert proc.returncode == 0, _explain(proc)
    assert box.start_count(_SNAPSHOT_START) == 1, box.starts.read_text(encoding="utf-8")
    assert box.start_count(*_SEPARATE_STARTS) == 0, box.starts.read_text(encoding="utf-8")


@pytest.mark.parametrize("temp_root", [True, False], ids=["kept", "no-temp-root"])
def test_each_reader_prints_and_decides_as_its_separate_calls(tmp_path: pathlib.Path, temp_root: bool) -> None:
    box = _Box(tmp_path)
    _quiet_queue(box)
    with_snapshot = box.run(_WAKE_ORDER, temp_root=temp_root)
    separate = box.run(_NO_SNAPSHOT + _WAKE_ORDER, temp_root=temp_root)
    assert with_snapshot.returncode == separate.returncode == 0, _explain(with_snapshot) + _explain(separate)
    assert with_snapshot.stdout == separate.stdout
    assert with_snapshot.stderr == separate.stderr
    assert with_snapshot.stdout.splitlines() == [f"pending: {_PENDING}"] * 2, _explain(with_snapshot)
    # Two pending scans refuse two lines each; WAITING two, BLOCKED one, [A] one.
    assert with_snapshot.stderr.count("error:   wake.queue.malformed-task-id") == 8, _explain(with_snapshot)
    # The status that is not UTF-8 is named by each scan that reads it: both
    # pending scans, the WAITING scan ([ ] lines) and the [A] scan ([ ] lines).
    assert with_snapshot.stderr.count(f"scan_queue: WARNING: skipped {_UNREADABLE}") == 4, _explain(with_snapshot)
    assert f"BLOCKED task {_BLOCKED}: Needs Human=yes, skipping auto-resolve" in with_snapshot.stderr


def test_a_status_edited_created_or_removed_between_two_readers_is_seen(tmp_path: pathlib.Path) -> None:
    box = _Box(tmp_path)
    box.task(_LATE, None)
    pending_status = box.task(_PENDING, _status("BACKLOG"))
    box.task(_BLOCKED, _status("BLOCKED", needs_human="yes"))
    box.write_queue(f"- [ ] {_LATE}", f"- [ ] {_PENDING}", f"- [B] {_BLOCKED}")
    box.age_inputs()
    late_status = box.tasks / _LATE / "status.md"
    # Each edit is made by another process, in place where the file exists.
    proc = box.run(f"""\
        recheck_blocked_tasks
        get_first_pending_task > '{tmp_path}/kept' || true
        bash -c "printf '## State\\nDONE\\n' > '{late_status}'"
        get_first_pending_task > '{tmp_path}/created' || true
        bash -c "printf '## State\\nWAITING\\n' > '{pending_status}'"
        get_first_pending_task > '{tmp_path}/edited' || echo "nothing pending after the edit"
        bash -c "rm -f '{pending_status}'"
        get_first_pending_task > '{tmp_path}/removed' || true
        """)
    assert proc.returncode == 0, _explain(proc)
    served = {name: (tmp_path / name).read_text(encoding="utf-8").strip() for name in ("kept", "created", "removed")}
    assert served == {"kept": _LATE, "created": _PENDING, "removed": _PENDING}, _explain(proc)
    assert (tmp_path / "edited").read_text(encoding="utf-8") == "", _explain(proc)
    assert "nothing pending after the edit" in proc.stdout, _explain(proc)
    # One snapshot served the first two readers; each edit made the next reader take a new one.
    assert box.start_count(_SNAPSHOT_START) == 4, box.starts.read_text(encoding="utf-8")


def test_a_snapshot_is_not_served_after_a_subshell_rewrote_the_stamp(tmp_path: pathlib.Path) -> None:
    box = _Box(tmp_path)
    pending_status = box.task(_PENDING, _status("BACKLOG"))
    box.write_queue(f"- [ ] {_PENDING}")
    box.age_inputs()
    # The edit lands after the parent's snapshot and before the subshell's,
    # so only the stamp's token tells the parent its snapshot is stale.
    proc = box.run(f"""\
        recheck_blocked_tasks
        sleep 0.1
        bash -c "printf '## State\\nWAITING\\n' > '{pending_status}'"
        sleep 0.1
        ( get_first_pending_task > /dev/null || true )
        get_first_pending_task || echo "nothing pending"
        """)
    assert proc.returncode == 0, _explain(proc)
    assert proc.stdout.strip() == "nothing pending", _explain(proc)
    assert box.start_count(_SNAPSHOT_START) == 3, box.starts.read_text(encoding="utf-8")


def test_a_failed_snapshot_makes_the_separate_calls_and_is_not_retried(tmp_path: pathlib.Path) -> None:
    box = _Box(tmp_path)
    box.task(_PENDING, _status("BACKLOG"))
    box.task(_BLOCKED, _status("BLOCKED", needs_human="yes"))
    box.write_queue("- [ ] ../escape", f"- [ ] {_PENDING}", f"- [B] {_BLOCKED}")
    box.age_inputs()
    attempts = tmp_path / "attempts"
    proc = box.run(f"""\
        _wake_queue_snapshot_run() {{ echo attempt >> '{attempts}'; printf 'not a snapshot\\0' ; printf '0\\0'; }}
        recheck_blocked_tasks
        get_first_pending_task
        """)
    assert proc.returncode == 0, _explain(proc)
    assert proc.stdout.strip() == _PENDING, _explain(proc)
    assert proc.stderr.count("error:   wake.queue.malformed-task-id") == 1, _explain(proc)
    assert attempts.read_text(encoding="utf-8").count("attempt") == 1
    assert box.start_count("-m pgai_agent_kanban.ops scan_queue ") == 2, box.starts.read_text(encoding="utf-8")


def test_the_bash_section_table_matches_the_snapshot_verb(tmp_path: pathlib.Path) -> None:
    box = _Box(tmp_path)
    proc = box.run("""\
        for name in pending waiting blocked active malformed-pending malformed-waiting \\
            malformed-blocked malformed-active; do
          at=-1; rules=()
          _wake_queue_snapshot_section at rules "$name"
          printf '%s\\t%s' "$name" "$at"; printf '\\t%s' "${rules[@]}"; printf '\\n'
        done
        """)
    assert proc.returncode == 0, _explain(proc)
    expected = [
        "\t".join([name, str(at), *(extra if kind == "scan" else ("",))])
        for at, (name, kind, extra) in enumerate(SNAPSHOT_SECTIONS)
    ]
    assert proc.stdout.splitlines() == expected
