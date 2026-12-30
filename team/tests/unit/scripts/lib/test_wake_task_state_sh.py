"""Tests of ``scripts/lib/wake_task_state.sh``: which task is served, the re-checks, and the dispatch record.

The wake's own libraries are loaded for one project, the way its chain loads
them, and one of the library's functions runs over real queue and status files.
"""

from __future__ import annotations

import json
import pathlib
import shlex
import sys

import pytest

from pgai_agent_kanban.metrics import blocked_ledger
from pgai_agent_kanban.overwatch.block_record import load_block_record, update_block_record, write_block_record
from tests.fixtures.coder_queue_lane import Lane
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims

PROJECT = "project-a"
FIRST = "CODER-20260115-001-first"
SECOND = "CODER-20260115-002-second"
THIRD = "CODER-20260115-003-third"

_BLOCKER = "## Blockers\nWaits for the release.\n\n## Blocked By Agent\nCM\n\n## Blocked Reason\nActive RC is open\n"


def _status(state_body: str, more: str = "") -> str:
    return f"# Status\n\n## State\n{state_body}\n\n## Summary\nnone\n\n{more}"


def _section(status: pathlib.Path, name: str) -> str:
    """The body of a section of *status*."""
    return status.read_text(encoding="utf-8").partition(f"## {name}\n")[2].partition("\n## ")[0].strip()


@pytest.fixture
def lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Lane:
    return Lane(two_project_root, tmp_path)


# --- the next task served ---


@pytest.mark.rule("TASK-06")
@pytest.mark.parametrize("marker", [" ", "B"], ids=["open", "blocked"])
def test_the_first_open_or_blocked_entry_in_backlog_is_served(lane: Lane, marker: str):
    for number, (other, state) in enumerate(
        [("x", "DONE"), ("A", "WORKING"), ("W", "WAITING"), ("B", "BLOCKED"), (" ", "WAITING"), ("x", "BACKLOG")]
    ):
        lane.add(f"CODER-20260114-00{number}-other", other, _status(state))
    lane.add(FIRST, marker, _status("BACKLOG"))
    lane.add(SECOND, " ", _status("BACKLOG"))

    result = lane.run("get_first_pending_task")

    assert (result.returncode, result.stdout) == (0, f"{FIRST}\n"), result.stderr


@pytest.mark.rule("TASK-06")
@pytest.mark.parametrize(
    "state_body",
    ["BACKLOG <!-- note -->", "<!-- note\non two lines -->\nBACKLOG", "\n   BACKLOG  \n"],
    ids=["comment-after", "comment-before", "spacing"],
)
def test_a_backlog_state_is_read_through_comments_and_spacing(lane: Lane, state_body: str):
    lane.add(FIRST, " ", _status(state_body))
    lane.add(SECOND, " ", _status("BACKLOG"))

    result = lane.run(f'get_first_pending_task; get_state "$TASKS_ROOT/{FIRST}/status.md"')

    # Served as a BACKLOG task, not as one whose state cannot be used.
    assert result.stdout.splitlines() == [FIRST, "BACKLOG"], result.stderr


@pytest.mark.rule("TASK-06")
@pytest.mark.parametrize(
    "status",
    ["# Status\n\n## Summary\nnone\n", _status(""), _status("PAUSED"), None, ""],
    ids=["no-state-heading", "empty-state", "unknown-state", "no-status-file", "empty-status-file"],
)
def test_a_task_without_a_usable_state_is_served_in_its_turn_with_its_status_as_it_was(lane: Lane, status: str | None):
    path = lane.add(FIRST, " ", status)
    lane.add(SECOND, " ", _status("BACKLOG"))

    result = lane.run("get_first_pending_task")

    assert (result.returncode, result.stdout) == (0, f"{FIRST}\n"), result.stderr
    # No fresh BACKLOG file was written over it, nor one made where it had none.
    assert (path.read_text(encoding="utf-8") if path.exists() else None) == status


# --- scans that meet something malformed ---

_RECHECKS = pytest.mark.parametrize(
    ("recheck", "marker", "status"),
    [
        ("recheck_waiting_tasks", "W", _status("WAITING", "## Blockers\nWaits.\n")),
        ("recheck_blocked_tasks", "B", _status("BLOCKED", f"{_BLOCKER}\n## Needs Human\nno\n")),
    ],
    ids=["waiting", "blocked"],
)


@pytest.mark.rule("TASK-09")
@_RECHECKS
def test_a_malformed_queue_line_is_logged_and_the_rest_of_the_queue_is_re_checked(
    lane: Lane, recheck: str, marker: str, status: str
):
    bad_line = lane.queue_line(marker, "../elsewhere a step")
    good = lane.add(FIRST, marker, status)

    result = lane.run(f"{recheck}\necho went-on")

    assert (result.returncode, result.stdout.splitlines()[-1:]) == (0, ["went-on"]), result.stderr
    assert f"{lane.queue} line {bad_line} " in result.stdout + result.stderr
    assert (lane.marker(FIRST), _section(good, "State")) == (" ", "BACKLOG")


@pytest.mark.rule("TASK-09")
@_RECHECKS
def test_a_malformed_status_file_does_not_stop_the_re_check_of_the_next_task(
    lane: Lane, recheck: str, marker: str, status: str
):
    not_text = b"# Status\n\n## State\nWAITING\xff\n"
    unreadable = lane.add(FIRST, marker, not_text)
    lane.add(SECOND, marker, "# Status\n\n## Summary\nnone\n")
    good = lane.add(THIRD, marker, status)

    result = lane.run(f"{recheck}\necho went-on")

    assert (result.returncode, result.stdout.splitlines()[-1:]) == (0, ["went-on"]), result.stderr
    assert (lane.marker(THIRD), _section(good, "State")) == (" ", "BACKLOG")
    assert (lane.marker(FIRST), unreadable.read_bytes()) == (marker, not_text)


@pytest.mark.rule("TASK-09")
@pytest.mark.parametrize(
    "scan",
    ["recheck_waiting_tasks", "recheck_blocked_tasks", "get_first_pending_task || true"],
    ids=["waiting", "blocked", "pending"],
)
def test_a_failing_queue_scan_is_logged_and_ends_only_that_scan(lane: Lane, scan: str):
    lane.add(FIRST, "W", _status("WAITING"))
    broken = lane.queue.read_bytes() + b"- [ ] \xff\n"
    lane.queue.write_bytes(broken)
    sibling = lane.root / "projects" / "project-b" / "tasks"
    (sibling / SECOND).mkdir()
    (sibling / SECOND / "status.md").write_text(_status("BACKLOG"), encoding="utf-8")
    (sibling / "queues" / "coder_backlog.md").write_text(f"- [ ] {SECOND} \u2014 a step\n", encoding="utf-8")

    result = lane.run(
        f"{scan}\necho went-on\n"
        f'TASKS_ROOT="{sibling}" BACKLOG="{sibling}/queues/coder_backlog.md"\nget_first_pending_task\n'
    )

    # The next step runs, and the next scan, of a sound queue, answers.
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-2:] == ["went-on", SECOND]
    assert str(lane.queue) in result.stdout.partition("went-on")[0] + result.stderr
    assert lane.queue.read_bytes() == broken


# --- back from BLOCKED ---


@pytest.mark.rule("TASK-11")
@pytest.mark.parametrize("requeue_reason", ["", "transient_api_error"], ids=["blocker-cleared", "counted-as-a-retry"])
def test_a_blocked_task_returned_to_backlog_loses_its_blocker_and_keeps_its_counts(lane: Lane, requeue_reason: str):
    retry = "reason_code: transient_api_error\nretry_count: 2\nretry_limit: 3\nprovider: claude\nlast_error: overloaded"
    zero_progress = "reason_code: stale_active_orphan\ncount: 1\nlimit: 3\ndetail: no live process"
    counts = f"## Transient Retry\n{retry}\n\n## Zero Progress\n{zero_progress}\n"
    status = lane.add(FIRST, "B", _status("BLOCKED", f"{_BLOCKER}\n## Needs Human\nyes\n\n{counts}"))
    write_block_record(status, "transient_api_error", "CODER", ["worktree=gone"], now="2026-01-10T08:00:00+00:00")
    before = update_block_record(status, bump_attempts=True, record_requeue="worktree_create_failed")

    result = lane.run(
        f'promote_blocked_to_backlog {FIRST} "$TASKS_ROOT/{FIRST}/status.md" "the blocker is gone" "{requeue_reason}"'
    )

    assert result.returncode == 0, result.stderr
    assert (lane.marker(FIRST), _section(status, "State")) == (" ", "BACKLOG")
    fields = ("Blockers", "Blocked By Agent", "Blocked Reason", "Needs Human")
    assert [_section(status, name) for name in fields] == ["none", "none", "none", "no"]
    assert (_section(status, "Transient Retry"), _section(status, "Zero Progress")) == (retry, zero_progress)
    after = load_block_record(status)
    assert after is not None
    kept = ("reason_code", "owner_role", "attempts", "first_blocked_at", "last_blocked_at", "evidence")
    assert [getattr(after, name) for name in kept] == [getattr(before, name) for name in kept]
    # The earlier returns stay counted, this one behind them when it is a retry.
    assert after.requeue_reason_list()[:1] == ["worktree_create_failed"]


# --- the dispatch record ---


def _start_time(pid: int) -> str:
    """The kernel's start time of *pid*: field 22 of its stat line, counted past the command name."""
    return pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(") ")[2].split()[19]


def _boot_id() -> str:
    return pathlib.Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


@pytest.mark.rule("LOCK-09")
def test_a_dispatch_records_the_pid_with_its_start_time_and_the_boot_id(lane: Lane, process_holder: ProcessHolder):
    provider = process_holder.start()

    result = lane.run(f"task_liveness_record {FIRST} wake {provider.pid} dispatch\ntask_liveness_record_path {FIRST}")

    assert result.returncode == 0, result.stderr
    record = pathlib.Path(result.stdout.splitlines()[-1]).read_text(encoding="utf-8")
    fields = dict(line.split("=", 1) for line in record.splitlines())
    assert {name: fields.get(name) for name in ("task", "pid", "pid_start", "boot_id")} == {
        "task": FIRST,
        "pid": str(provider.pid),
        "pid_start": _start_time(provider.pid),
        "boot_id": _boot_id(),
    }


@pytest.mark.rule("LOCK-09")
def test_a_second_dispatch_is_judged_by_its_own_process_and_not_by_the_first_ones(
    lane: Lane, process_holder: ProcessHolder
):
    first, second = process_holder.dead_pid(), process_holder.start().pid
    result = lane.run(
        f"task_liveness_record {FIRST} wake {first} dispatch\ntask_liveness_record {FIRST} wake {second} dispatch\n"
        f"task_liveness_verdict {FIRST}"
    )
    assert (result.returncode, result.stdout.split()) == (0, ["held"]), result.stderr


@pytest.mark.rule("LOCK-09")
@pytest.mark.parametrize(
    ("dispatch", "verdict", "for_a_clean_up"),
    [
        ("running", "held", "alive"),
        ("ended", "stale", "dead"),
        ("pid-reused", "stale", "dead"),
        ("rebooted", "stale", "dead"),
        ("no-record", "absent", "alive"),
    ],
    ids=["running", "ended", "pid-reused", "rebooted", "no-record"],
)
def test_a_dispatch_reads_as_alive_unless_its_own_process_is_known_to_be_gone(
    lane: Lane, process_holder: ProcessHolder, dispatch: str, verdict: str, for_a_clean_up: str
):
    pid = process_holder.dead_pid() if dispatch == "ended" else process_holder.start().pid
    start = "1" if dispatch in ("ended", "pid-reused") else _start_time(pid)
    boot = "00000000-0000-4000-8000-000000000000" if dispatch == "rebooted" else _boot_id()
    if dispatch != "no-record":
        folder = lane.root / "locks" / "task-liveness"
        folder.mkdir(parents=True)
        (folder / f"{FIRST}.record").write_text(
            f"holder=wake\npid={pid}\nop=dispatch\ntask={FIRST}\npid_start={start}\nboot_id={boot}\n",
            encoding="utf-8",
        )

    result = lane.run(
        f"task_liveness_verdict {FIRST}\nif task_liveness_is_alive {FIRST}; then echo alive; else echo dead; fi"
    )

    # A missing record is told apart from a stale one, so a WORKING task without one can still be requeued.
    assert result.stdout.splitlines() == [verdict, for_a_clean_up], result.stderr


# --- the re-checks: which tasks come back by themselves ---

_LONG_AGO = "2026-01-10T08:00:00+00:00"
_NOT_YET = "2999-01-01T00:00:00+00:00"


def _markers_and_states(lane: Lane, tasks: list[str]) -> dict[str, tuple[str, str]]:
    """Each task's name (its ID past the number), queue marker and state."""
    return {
        task.split("-", 3)[3]: (lane.marker(task), _section(lane.tasks / task / "status.md", "State")) for task in tasks
    }


def _add_blocked(lane: Lane, name: str, *, needs_human: str | None = "no", reason: str = "none", more: str = "") -> str:
    """Queue a BLOCKED task called *name* (*needs_human* None: the section is absent); its ID."""
    task = f"CODER-20260115-{len(lane.queue.read_text(encoding='utf-8').splitlines()):03d}-{name}"
    human = "" if needs_human is None else f"\n## Needs Human\n{needs_human}\n"
    lane.add(task, "B", _status("BLOCKED", f"## Blockers\nWaits.\n\n## Blocked Reason\n{reason}\n{human}{more}"))
    return task


@pytest.mark.rule("BLOCK-01")
@pytest.mark.parametrize("active_rc", ["none", "v1.2.0"], ids=["no-rc-open", "rc-open"])
def test_a_block_on_the_active_rc_is_lifted_only_once_no_rc_is_open_and_no_human_is_needed(lane: Lane, active_rc: str):
    release_state = lane.root / "projects" / PROJECT / "release-state.md"
    release_state.write_text(f"# Release State\n\n## Active RC\n{active_rc}\n", encoding="utf-8")
    on_the_rc = "Active RC is open"
    tasks = [
        _add_blocked(lane, "on-the-rc", reason=on_the_rc),
        _add_blocked(lane, "needs-a-human", reason=on_the_rc, needs_human="yes"),
        _add_blocked(lane, "human-flag-absent", reason=on_the_rc, needs_human=None),
        _add_blocked(lane, "on-something-else", reason="The test database is gone"),
    ]

    result = lane.run("recheck_blocked_tasks")

    assert result.returncode == 0, result.stderr
    assert _markers_and_states(lane, tasks) == {
        "on-the-rc": (" ", "BACKLOG") if active_rc == "none" else ("B", "BLOCKED"),
        "needs-a-human": ("B", "BLOCKED"),
        "human-flag-absent": ("B", "BLOCKED"),
        "on-something-else": ("B", "BLOCKED"),
    }


@pytest.mark.rule("BLOCK-01")
def test_a_transient_api_error_is_retried_only_below_its_cap_and_past_its_backoff(lane: Lane):
    def add(name: str, *, count: int = 1, blocked_at: str = _LONG_AGO, needs_human: str | None = "no", **codes: str):
        retry = codes.get("retry", "transient_api_error")
        record = f"\n## Transient Retry\nreason_code: {retry}\nretry_count: {count}\nretry_limit: 3\nprovider: claude\n"
        task = _add_blocked(lane, name, needs_human=needs_human, more=f"{record}last_error: overloaded\n")
        block = codes.get("block", "transient_api_error")
        write_block_record(lane.tasks / task / "status.md", block, "CODER", now=blocked_at)
        return task

    tasks = [
        add("due"),
        add("last-try-below-the-cap", count=2),
        add("at-the-cap", count=3),
        add("inside-its-backoff", blocked_at=_NOT_YET),
        add("needs-a-human", needs_human="yes"),
        add("human-flag-absent", needs_human=None),
        add("blocked-again-for-another-reason", block="gate_dirty_worktree"),
        add("retry-record-of-another-reason", retry="zero_progress"),
    ]

    result = lane.run("recheck_blocked_tasks")

    assert result.returncode == 0, result.stderr
    outcome = _markers_and_states(lane, tasks)
    assert {name for name, seen in outcome.items() if seen == (" ", "BACKLOG")} == {"due", "last-try-below-the-cap"}
    assert {name for name, seen in outcome.items() if seen == ("B", "BLOCKED")} == {
        "at-the-cap",
        "inside-its-backoff",
        "needs-a-human",
        "human-flag-absent",
        "blocked-again-for-another-reason",
        "retry-record-of-another-reason",
    }


@pytest.mark.rule("TASK-07")
@pytest.mark.parametrize("marker", ["W", " "], ids=["waiting-marker", "open-marker"])
def test_every_waiting_task_whose_prerequisites_are_met_returns_to_backlog(lane: Lane, marker: str):
    finished, declined, unfinished = (f"CODER-20260114-00{n}-{name}" for n, name in enumerate("abc", start=1))
    lane.add(finished, "x", _status("DONE"))
    lane.add(declined, "x", _status("WONT-DO"))
    lane.add(unfinished, "A", _status("WORKING"))
    for task, needed in [(FIRST, [unfinished, finished]), (SECOND, [finished, declined]), (THIRD, [declined])]:
        lane.add(task, marker, _status("WAITING", "## Blockers\nWaits.\n\n## Needs Human\nno\n"))
        names = "".join(f"- {name}\n" for name in needed)
        readme = f"# {task}\n\n## Role\nCODER\n\n## Prerequisites\n{names}"
        (lane.tasks / task / "README.md").write_text(readme, encoding="utf-8")

    result = lane.run("recheck_waiting_tasks >&2\nget_first_pending_task")

    assert _markers_and_states(lane, [SECOND, THIRD]) == {"second": (" ", "BACKLOG"), "third": (" ", "BACKLOG")}
    assert _section(lane.tasks / FIRST / "status.md", "State") == "WAITING"
    # No human step is left: the first task that returned is the next one served.
    assert (result.returncode, result.stdout) == (0, f"{SECOND}\n"), result.stderr


# --- a queue with nothing open ---

_SCANS = {
    "pending": "get_first_pending_task || true",
    "waiting": "recheck_waiting_tasks",
    "blocked": "recheck_blocked_tasks",
}


def _run_scans(lane: Lane, shims: RecordingShims) -> dict[str, str]:
    """Run each queue scan with *shims* on PATH once the chain is loaded; what each printed on either channel."""
    steps = "".join(f"{{ {scan}; }} 2>&1\nprintf '\\0'\n" for scan in _SCANS.values())
    result = lane.run(f'PATH="{shims.bin_dir}:$PATH"\nhash -r\n{steps}')
    assert result.returncode == 0, result.stderr
    return dict(zip(_SCANS, result.stdout.split("\0")[:-1], strict=True))


@pytest.mark.rule("WAKE-13")
def test_the_scans_of_a_queue_with_no_open_entry_start_no_python(lane: Lane, recording_shims: RecordingShims):
    python = recording_shims.add("python3", passthrough=True)
    lane.add(FIRST, "x", _status("DONE"))
    lane.add(SECOND, "x", _status("WONT-DO"))

    _run_scans(lane, recording_shims)

    assert python.calls == []
    # The same shim does see the scans of a queue that has an open entry.
    lane.add(THIRD, "W", _status("WAITING"))
    _run_scans(lane, recording_shims)
    assert python.calls


@pytest.mark.rule("WAKE-13")
def test_a_malformed_line_among_finished_tasks_still_warns(lane: Lane, recording_shims: RecordingShims):
    lane.add(FIRST, "x", _status("DONE"))
    waiting = lane.queue_line("W", "../elsewhere a step")
    blocked = lane.queue_line("B", "../nowhere a step")

    printed = _run_scans(lane, recording_shims)

    named = {
        scan: [n for n in (waiting, blocked) if f"{lane.queue} line {n} " in text] for scan, text in printed.items()
    }
    assert named == {"pending": [blocked], "waiting": [waiting], "blocked": [blocked]}


# --- the record of a block ---


@pytest.mark.rule("BLOCK-02")
def test_each_blocking_write_leaves_the_task_one_block_record_with_its_reason_code(lane: Lane):
    sections_lost = lane.add(FIRST, " ", "# Status\n\n## Summary\nnone\n")
    no_status = lane.add(SECOND, " ", None)
    blocked_before = lane.add(THIRD, " ", _status("PAUSED"))
    write_block_record(blocked_before, "zero_progress", "CODER", now=_LONG_AGO)

    result = lane.run(
        f'block_task_with_record {FIRST} "{sections_lost}" invalid_assignment CODER "No such role." diag=none\n'
        f'block_task_with_unreadable_state {SECOND} "{no_status}" "" CODER\n'
        f'block_task_with_unreadable_state {THIRD} "{blocked_before}" PAUSED CODER\n'
    )

    assert result.returncode == 0, result.stderr
    codes = []
    for status in (sections_lost, no_status, blocked_before):
        record = load_block_record(status)
        assert record is not None, status.read_text(encoding="utf-8")
        assert _section(status, "State") == "BLOCKED"
        assert status.read_text(encoding="utf-8").count("## Block Record") == 1
        codes.append(record.reason_code)
    assert codes == ["invalid_assignment", "invalid_state", "invalid_state"]


# --- the interval of a block that ends ---


@pytest.mark.rule("BLOCK-11")
def test_a_blocked_task_returned_to_backlog_has_its_open_interval_closed_and_no_other(lane: Lane):
    ledger = lane.root / "projects" / PROJECT / "metrics" / "blocked-intervals.jsonl"
    lane.add(FIRST, "B", _status("BLOCKED", f"{_BLOCKER}\n## Needs Human\nno\n"))
    for task in (FIRST, SECOND):
        blocked_ledger.append_block_start(ledger, "v1.2.0", f"task:{task}", _LONG_AGO)

    result = lane.run(f'promote_blocked_to_backlog {FIRST} "$TASKS_ROOT/{FIRST}/status.md" "the blocker is gone"')

    assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert [(record["kind"], record["version"], record["source"]) for record in records] == [
        ("block-start", "v1.2.0", f"task:{FIRST}"),
        ("block-start", "v1.2.0", f"task:{SECOND}"),
        ("block-end", "v1.2.0", f"task:{FIRST}"),
    ]


# --- a re-check that cannot be sure, or cannot finish ---


@pytest.mark.rule("BLOCK-01")
def test_a_block_on_the_active_rc_stays_when_the_release_state_names_none(lane: Lane):
    release_state = lane.root / "projects" / PROJECT / "release-state.md"
    release_state.write_text("# Release State\n\n## Last Release\nv1.1.0\n", encoding="utf-8")
    task = _add_blocked(lane, "on-the-rc", reason="Active RC is open")

    result = lane.run("recheck_blocked_tasks")

    assert result.returncode == 0, result.stderr
    assert _markers_and_states(lane, [task]) == {"on-the-rc": ("B", "BLOCKED")}


@pytest.mark.rule("BLOCK-01")
def test_a_blocked_task_under_a_waiting_marker_is_not_returned_by_the_waiting_re_check(lane: Lane):
    # task-status.sh writes no marker, so a WAITING task an operator blocks keeps its [W].
    status = lane.add(FIRST, "W", _status("BLOCKED", "## Blockers\nWaits for a key.\n\n## Needs Human\nyes\n"))
    # Beside it: a waiting task, one an interrupted promotion left at BACKLOG, and one with no state at all.
    lane.add(SECOND, "W", _status("WAITING", "## Blockers\nWaits.\n"))
    lane.add(THIRD, "W", _status("BACKLOG", "## Blockers\nnone\n"))
    lane.add("CODER-20260115-004-fourth", "W", _status("", "## Blockers\nnone\n"))

    for _ in range(2):
        result = lane.run("recheck_waiting_tasks")
        assert result.returncode == 0, result.stderr

    assert (_section(status, "State"), _section(status, "Blockers")) == ("BLOCKED", "Waits for a key.")
    assert lane.marker(FIRST) == "W"
    assert _markers_and_states(lane, [SECOND, THIRD, "CODER-20260115-004-fourth"]) == {
        "second": (" ", "BACKLOG"),
        "third": (" ", "BACKLOG"),
        "fourth": (" ", "BACKLOG"),
    }


@pytest.mark.rule("TASK-03")
@pytest.mark.parametrize(
    ("recheck", "marker", "status", "marker_after_the_next_wake"),
    [
        # The next wake's WAITING re-check promotes the task again and writes [ ].
        ("recheck_waiting_tasks", "W", _status("WAITING", "## Blockers\nWaits.\n"), " "),
        # The BLOCKED re-check scans only BLOCKED tasks: the next wake serves the task as pending and its
        # dispatch writes the marker.
        ("recheck_blocked_tasks", "B", _status("BLOCKED", f"{_BLOCKER}\n## Needs Human\nno\n"), "B"),
    ],
    ids=["waiting", "blocked"],
)
def test_a_re_check_whose_marker_write_fails_leaves_the_state_at_backlog_for_the_next_wake_to_mark(
    lane: Lane,
    recording_shims: RecordingShims,
    recheck: str,
    marker: str,
    status: str,
    marker_after_the_next_wake: str,
):
    path = lane.add(FIRST, marker, status)
    recording_shims.add(
        "python3",
        body=f'case " $* " in *" commit_marker "*) exit 1 ;; esac\nexec {shlex.quote(sys.executable)} "$@"',
    )

    result = lane.run(f'PATH="{recording_shims.bin_dir}:$PATH"\nhash -r\n{recheck}')

    assert result.returncode == 0, result.stderr
    assert (lane.marker(FIRST), _section(path, "State")) == (marker, "BACKLOG")
    assert FIRST in result.stdout + result.stderr

    again = lane.run(f"{recheck} >&2\nget_first_pending_task")

    assert (again.returncode, again.stdout) == (0, f"{FIRST}\n"), again.stderr
    assert lane.marker(FIRST) == marker_after_the_next_wake
