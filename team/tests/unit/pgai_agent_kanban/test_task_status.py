"""Tests of pgai_agent_kanban/task_status.py: what a status write accepts, changes and leaves alone."""

from __future__ import annotations

import json
import os
import pathlib
import re

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.overwatch.block_record import load_block_record

PROJECT = "demo"
KEY = "CODER-20260110-001-add-login"
TARGET = ("--project", PROJECT, "--key", KEY)
STATES = ("BACKLOG", "WAITING", "WORKING", "BLOCKED", "DONE", "WONT-DO")

# Uneven blank lines, trailing blanks and a subheading: spacing a careless rewrite would change.
STATUS = """# Status

## Task
CODER-20260110-001-add-login

## Role
CODER


## State
WORKING

## Summary
First line.  \n
### Detail
\tSecond line.

## Artifacts

none



## Blockers
none

## Needs Human
no

## Next Recommended Step
Review \u00e9t\u00e9.
"""


@pytest.fixture
def status(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """The status.md of one WORKING task under a kanban root the environment names."""
    root = tmp_path / "root"
    task = root / "projects" / PROJECT / "tasks" / KEY
    task.mkdir(parents=True)
    (task / "status.md").write_text(STATUS, encoding="utf-8")
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    return task / "status.md"


def _with(text: str, **bodies: str) -> str:
    """*text* with the one-paragraph body of each named section replaced (``_`` for a space)."""
    for name, body in bodies.items():
        heading = f"## {name.replace('_', ' ')}\n"
        before, rest = text.split(heading)
        text = before + heading + body + rest[re.search(r"\n+(?=## )", rest).start() :]
    return text


def _without_block_record(text: str) -> tuple[str, int]:
    """*text* without its ``## Block Record`` sections, and how many it had."""
    chunks = re.split(r"(?m)^(?=## )", text)
    kept = [chunk for chunk in chunks if not chunk.startswith("## Block Record\n")]
    return "".join(kept).rstrip("\n") + "\n", len(chunks) - len(kept)


def _assert_refused(capsys: pytest.CaptureFixture[str], *args: str) -> dict:
    """Run the writer with *args*; assert exit 1 and an error, message and remedy on stderr only."""
    code = task_status.main(list(args))
    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    refusal = parse_error_contract(captured.err)
    assert refusal and all(refusal[part] for part in ("error", "message", "remedy")), captured.err
    assert "Traceback" not in captured.err
    return refusal


@pytest.mark.rule("TASK-01")
def test_each_of_the_six_state_names_is_stored(status: pathlib.Path):
    stored = {}
    for state in STATES:
        assert task_status.main([*TARGET, "--state", state]) == 0
        stored[state] = _without_block_record(status.read_text(encoding="utf-8"))[0]
    assert stored == {state: _with(STATUS, State=state) for state in STATES}


@pytest.mark.rule("TASK-01")
@pytest.mark.parametrize(("given", "stored"), [("done", "DONE"), (" DONE ", "DONE"), ("\tWont-Do\n", "WONT-DO")])
def test_letter_case_and_stray_spaces_in_a_state_are_forgiven(status: pathlib.Path, given: str, stored: str):
    assert task_status.main([*TARGET, "--state", given]) == 0
    assert status.read_text(encoding="utf-8") == _with(STATUS, State=stored)


@pytest.mark.rule("TASK-01")
@pytest.mark.parametrize("given", ["COMPLETED", "WONTDO", "DONE BLOCKED"])
def test_any_other_state_is_refused_and_writes_nothing(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], given: str
):
    refusal = _assert_refused(capsys, *TARGET, "--state", given, "--summary", "new text")
    assert given in refusal["message"]
    assert status.read_text(encoding="utf-8") == STATUS


@pytest.mark.rule("TASK-01")
@pytest.mark.parametrize("flag", ["--project", "--key", "--state"])
@pytest.mark.parametrize("blank", [False, True], ids=["absent", "blank"])
def test_a_missing_project_key_or_state_is_refused_and_writes_nothing(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], flag: str, blank: bool
):
    given = {"--project": PROJECT, "--key": KEY, "--state": "DONE"}
    if blank:
        given[flag] = "  "
    else:
        del given[flag]
    refusal = _assert_refused(capsys, *(part for pair in given.items() for part in pair))
    assert flag in refusal["message"]
    assert status.read_text(encoding="utf-8") == STATUS


@pytest.mark.rule("TASK-01")
@pytest.mark.parametrize("heading", ["State", "state"])
def test_the_section_writer_refuses_the_state_section(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], heading: str
):
    _assert_refused(capsys, "set-section", *TARGET, "--section", heading, "--body", "COMPLETED")
    assert status.read_text(encoding="utf-8") == STATUS


@pytest.mark.rule("TASK-04")
def test_one_write_sets_the_four_managed_sections_and_nothing_else(status: pathlib.Path):
    flags = ["--state", "WAITING", "--needs-human", "yes", "--summary", "Half done.", "--blockers", "No dev tree."]
    assert task_status.main([*TARGET, *flags]) == 0
    assert status.read_text(encoding="utf-8") == _with(
        STATUS, State="WAITING", Needs_Human="yes", Summary="Half done.", Blockers="No dev tree."
    )


@pytest.mark.rule("TASK-02")
def test_the_section_writer_changes_only_the_named_section(status: pathlib.Path):
    assert task_status.main(["set-section", *TARGET, "--section", "Artifacts", "--body", "artifacts/report.md"]) == 0
    before, rest = STATUS.split("\nnone\n\n\n\n")
    assert status.read_text(encoding="utf-8") == f"{before}artifacts/report.md\n\n\n\n{rest}"


@pytest.mark.rule("TASK-02")
@pytest.mark.parametrize("state", ["WORKING", "BLOCKED"])
@pytest.mark.parametrize("line_end", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_repeating_a_write_adds_no_blank_line(status: pathlib.Path, state: str, line_end: str):
    status.write_bytes(STATUS.replace("\n", line_end).encode())
    args = [*TARGET, "--state", state, "--blockers", "none", "--summary", "Same text."]
    assert task_status.main(args) == 0
    once = status.read_bytes()
    assert task_status.main(args) == task_status.main(args) == 0
    assert status.read_bytes() == once


@pytest.mark.rule("TASK-02")
@pytest.mark.parametrize("final", ["DONE", "WONT-DO"])
@pytest.mark.parametrize("line_end", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_blocked_write_adds_the_block_record_and_a_final_write_removes_it(
    status: pathlib.Path, final: str, line_end: str
):
    status.write_bytes(STATUS.replace("\n", line_end).encode())
    assert task_status.main([*TARGET, "--state", "BLOCKED"]) == 0
    blocked = status.read_bytes().decode().replace(line_end, "\n")
    assert _without_block_record(blocked) == (_with(STATUS, State="BLOCKED"), 1)

    assert task_status.main([*TARGET, "--state", final]) == 0
    assert status.read_bytes().decode() == _with(STATUS, State=final).replace("\n", line_end)


@pytest.mark.rule("TASK-02")
def test_a_write_that_neither_blocks_nor_ends_a_task_keeps_its_block_record(status: pathlib.Path):
    assert task_status.main([*TARGET, "--state", "BLOCKED"]) == 0
    blocked = status.read_text(encoding="utf-8")
    assert load_block_record(status) is not None

    for state in ("BACKLOG", "WAITING", "WORKING"):
        assert task_status.main([*TARGET, "--state", state]) == 0
        assert status.read_text(encoding="utf-8") == _with(blocked, State=state)


@pytest.mark.rule("TASK-02")
@pytest.mark.parametrize(
    ("before", "added_at_the_end"),
    [
        pytest.param(STATUS.encode().replace(b"\n", b"\r\n"), b"", id="crlf-line-ends"),
        pytest.param(
            b"".join(line + (b"\r\n" if n % 2 else b"\n") for n, line in enumerate(STATUS.encode().split(b"\n")[:-1])),
            b"",
            id="mixed-line-ends",
        ),
        pytest.param(STATUS.encode().rstrip(b"\n"), b"\n", id="no-final-newline"),
    ],
)
def test_line_ends_of_the_other_sections_are_kept(status: pathlib.Path, before: bytes, added_at_the_end: bytes):
    status.write_bytes(before)
    assert task_status.main([*TARGET, "--state", "DONE"]) == 0

    def others(data: bytes) -> list[bytes]:
        return [part for part in re.split(rb"(?m)^(?=## )", data) if not part.startswith(b"## State")]

    after = status.read_bytes()
    assert after.endswith(b"\n")
    assert others(after) == others(before + added_at_the_end)


@pytest.mark.rule("TASK-02")
def test_a_crash_in_the_middle_of_a_write_leaves_the_old_file(status: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    seen_by_a_reader = []

    def crash(_descriptor: int) -> None:
        seen_by_a_reader.append(status.read_text(encoding="utf-8"))
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", crash)
    with pytest.raises(KeyboardInterrupt):
        task_status.write_task_status(status, state="DONE", summary="new text")
    assert [*seen_by_a_reader, status.read_text(encoding="utf-8")] == [STATUS, STATUS]


@pytest.mark.rule("TASK-02")
@pytest.mark.parametrize("bad", [b"Sec\xffond", b"caf\xc3"], ids=["stray-byte", "half-a-character"])
def test_a_file_that_is_not_utf8_is_refused_and_kept(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], bad: bytes
):
    before = STATUS.encode().replace(b"Second", bad)
    status.write_bytes(before)
    refusal = _assert_refused(capsys, *TARGET, "--state", "DONE")
    assert str(status) in refusal["message"]
    assert status.read_bytes() == before


@pytest.mark.rule("TASK-02")
def test_a_write_that_names_an_absent_section_changes_no_section(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    before = STATUS.replace("## Blockers\nnone\n\n", "")
    status.write_text(before, encoding="utf-8")
    refusal = _assert_refused(capsys, *TARGET, "--state", "WAITING", "--blockers", "No dev tree.")
    assert "Blockers" in refusal["message"]
    assert status.read_text(encoding="utf-8") == before


@pytest.mark.rule("TASK-02")
def test_a_write_keeps_the_permission_mode_of_the_file(status: pathlib.Path):
    status.chmod(0o664)
    assert task_status.main([*TARGET, "--state", "DONE"]) == 0
    assert (status.stat().st_mode & 0o777, status.read_text(encoding="utf-8")) == (0o664, _with(STATUS, State="DONE"))


# --- a block: its record, its queue marker, its interval ---------------------

SOURCE = f"task:{KEY}"


def _project(status: pathlib.Path) -> pathlib.Path:
    return status.parents[2]


def _set_active_rc(status: pathlib.Path, version: str) -> None:
    (_project(status) / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{version}\n", encoding="utf-8"
    )


def _set_state_by_hand(status: pathlib.Path, state: str) -> None:
    """Change ``## State`` without the writer, as a path that does not call it does."""
    status.write_text(_with(status.read_text(encoding="utf-8"), State=state), encoding="utf-8")


def _boundaries(status: pathlib.Path) -> list[tuple[str, str, str]]:
    """The kind, version and source of each line of the project's block ledger."""
    ledger = _project(status) / "metrics" / "blocked-intervals.jsonl"
    records = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    return [(record["kind"], record["version"], record["source"]) for record in records]


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize("blocked_before", [False, True], ids=["first-block", "after-a-block-with-a-code"])
def test_a_block_without_a_code_is_recorded_as_unclassified(status: pathlib.Path, blocked_before: bool):
    if blocked_before:
        earlier = ["--state", "BLOCKED", "--reason-code", "agent_transient_provider_error"]
        assert task_status.main([*TARGET, *earlier]) == 0
        assert task_status.main([*TARGET, "--state", "BACKLOG"]) == 0

    assert task_status.main([*TARGET, "--state", "BLOCKED"]) == 0

    assert _without_block_record(status.read_text(encoding="utf-8"))[1] == 1
    record = load_block_record(status)
    assert (record.reason_code, record.owner_role) == ("agent_unclassified", "CODER")


@pytest.mark.rule("BLOCK-02")
def test_a_block_with_a_code_outside_the_closed_list_is_refused_and_writes_nothing(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    refusal = _assert_refused(capsys, *TARGET, "--state", "BLOCKED", "--reason-code", "agent_is_tired")
    assert "agent_is_tired" in refusal["message"]
    assert status.read_text(encoding="utf-8") == STATUS


@pytest.mark.rule("BLOCK-02")
def test_a_block_is_recorded_under_the_code_the_agent_names(status: pathlib.Path):
    block = ["--state", "BLOCKED", "--reason-code", "agent_transient_provider_error"]
    assert task_status.main([*TARGET, *block]) == 0
    assert load_block_record(status).reason_code == "agent_transient_provider_error"


@pytest.mark.rule("BLOCK-02")
def test_a_later_write_to_a_blocked_task_does_not_lose_the_code_of_its_block(status: pathlib.Path):
    block = ["--state", "BLOCKED", "--reason-code", "agent_transient_provider_error"]
    assert task_status.main([*TARGET, *block]) == 0

    assert task_status.main([*TARGET, "--state", "BLOCKED", "--blockers", "The provider is down."]) == 0

    assert _without_block_record(status.read_text(encoding="utf-8"))[1] == 1
    assert load_block_record(status).reason_code == "agent_transient_provider_error"


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize("final", ["DONE", "WONT-DO"])
def test_a_status_write_leaves_the_queue_marker_as_it_was(status: pathlib.Path, final: str):
    queue = _project(status) / "tasks" / "queues" / "coder_backlog.md"
    queue.parent.mkdir()
    lines = f"# CODER Backlog\n\n- [B] {KEY}\n- [ ] CODER-20260110-002-add-logout\n"
    queue.write_text(lines, encoding="utf-8")
    _set_state_by_hand(status, "BLOCKED")

    assert task_status.main([*TARGET, "--state", final]) == 0

    assert f"\n## State\n{final}\n" in status.read_text(encoding="utf-8")
    assert queue.read_text(encoding="utf-8") == lines


@pytest.mark.rule("BLOCK-11")
@pytest.mark.parametrize(
    ("rc_at_start", "rc_at_end", "version", "moved_by_hand_to", "end"),
    [
        pytest.param("v0.2.0", "none", "v0.2.0", None, "DONE", id="done-after-its-rc-closed"),
        pytest.param("none", "v0.2.0", "no-rc", None, "BACKLOG", id="back-to-backlog-after-an-rc-opened"),
        pytest.param("v0.2.0", "v0.2.0", "v0.2.0", "WORKING", "DONE", id="done-after-it-left-blocked-by-hand"),
    ],
)
def test_a_block_opens_one_interval_and_the_write_that_ends_it_closes_it(
    status: pathlib.Path, rc_at_start: str, rc_at_end: str, version: str, moved_by_hand_to: str | None, end: str
):
    _set_active_rc(status, rc_at_start)
    assert task_status.main([*TARGET, "--state", "BLOCKED"]) == 0
    assert task_status.main([*TARGET, "--state", "BLOCKED", "--needs-human", "yes"]) == 0
    assert _boundaries(status) == [("block-start", version, SOURCE)]

    _set_active_rc(status, rc_at_end)
    if moved_by_hand_to:
        _set_state_by_hand(status, moved_by_hand_to)
    assert task_status.main([*TARGET, "--state", end, "--needs-human", "no"]) == 0

    assert _boundaries(status) == [("block-start", version, SOURCE), ("block-end", version, SOURCE)]


@pytest.mark.rule("BLOCK-11")
def test_a_promotion_out_of_blocked_closes_the_interval_and_a_standing_block_keeps_it(status: pathlib.Path):
    close = ["close-block", str(status), "--reason-code", "promoted_to_backlog"]
    _set_active_rc(status, "v0.2.0")
    assert task_status.main([*TARGET, "--state", "BLOCKED"]) == 0
    assert task_status.main(close) == 0
    assert _boundaries(status) == [("block-start", "v0.2.0", SOURCE)]

    _set_state_by_hand(status, "BACKLOG")
    assert task_status.main(close) == 0

    assert _boundaries(status) == [("block-start", "v0.2.0", SOURCE), ("block-end", "v0.2.0", SOURCE)]


# docs/dashboard.md, "What counts as a block": a task flagged Needs Human while it is not DONE or WONT-DO is one.
@pytest.mark.rule("BLOCK-11")
def test_a_task_flagged_for_a_human_opens_an_interval_that_lasts_while_the_flag_stands(status: pathlib.Path):
    close = ["close-block", str(status), "--reason-code", "promoted_to_backlog"]
    _set_active_rc(status, "v0.2.0")
    assert task_status.main([*TARGET, "--state", "WORKING", "--needs-human", "yes"]) == 0
    assert _boundaries(status) == [("block-start", "v0.2.0", SOURCE)]

    assert task_status.main(close) == 0

    assert _boundaries(status) == [("block-start", "v0.2.0", SOURCE)]


@pytest.mark.rule("BLOCK-11")
@pytest.mark.parametrize("final", ["DONE", "WONT-DO"])
def test_a_final_write_closes_the_interval_even_when_it_flags_a_human(status: pathlib.Path, final: str):
    _set_active_rc(status, "v0.2.0")
    assert task_status.main([*TARGET, "--state", "BLOCKED"]) == 0

    assert task_status.main([*TARGET, "--state", final, "--needs-human", "yes"]) == 0

    assert _boundaries(status) == [("block-start", "v0.2.0", SOURCE), ("block-end", "v0.2.0", SOURCE)]


@pytest.mark.rule("BLOCK-12")
def test_a_ledger_that_cannot_be_written_warns_once_and_the_status_is_written(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    # A plain file where metrics/ belongs: unwritable for any user, root included.
    metrics = _project(status) / "metrics"
    metrics.write_text("not a folder", encoding="utf-8")

    assert task_status.main([*TARGET, "--state", "BLOCKED", "--blockers", "No dev tree."]) == 0

    warnings = capsys.readouterr().err.splitlines()
    assert len(warnings) == 1
    assert SOURCE in warnings[0]
    written = _without_block_record(status.read_text(encoding="utf-8"))
    assert written == (_with(STATUS, State="BLOCKED", Blockers="No dev tree."), 1)
    assert metrics.read_text(encoding="utf-8") == "not a folder"


# --- an open state on a closed queue line -----------------------------------

OTHER_LINE = "- [x] CODER-20260110-002-add-logout\n"


def _queue(status: pathlib.Path, marker: str) -> tuple[pathlib.Path, str]:
    """Write the project's coder queue with the task's line under *marker*; return the file and its text."""
    queue = _project(status) / "tasks" / "queues" / "coder_backlog.md"
    queue.parent.mkdir(exist_ok=True)
    text = f"# CODER Backlog\n\n- [{marker}] {KEY} \u2014 add login\n{OTHER_LINE}"
    queue.write_text(text, encoding="utf-8")
    return queue, text


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize(("state", "marker"), [("BACKLOG", " "), ("WAITING", "W"), ("BLOCKED", "B")])
def test_an_open_state_on_a_closed_queue_line_gives_the_line_its_marker(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], state: str, marker: str
):
    _set_state_by_hand(status, "WONT-DO")
    queue, before = _queue(status, "x")

    assert task_status.main([*TARGET, "--state", state]) == 0

    assert f"\n## State\n{state}\n" in status.read_text(encoding="utf-8")
    assert queue.read_text(encoding="utf-8") == before.replace(f"- [x] {KEY}", f"- [{marker}] {KEY}")
    assert capsys.readouterr().err == ""


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize(("marker", "state"), [("A", "BLOCKED"), ("B", "BACKLOG"), ("W", "BLOCKED")])
def test_an_open_state_leaves_a_line_that_is_not_closed_as_it_was(
    status: pathlib.Path, marker: str, state: str
):
    queue, before = _queue(status, marker)

    assert task_status.main([*TARGET, "--state", state]) == 0

    assert f"\n## State\n{state}\n" in status.read_text(encoding="utf-8")
    assert queue.read_text(encoding="utf-8") == before


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize("final", ["DONE", "WONT-DO"])
def test_a_closed_state_on_a_closed_line_reads_no_queue_file(
    status: pathlib.Path, monkeypatch: pytest.MonkeyPatch, final: str
):
    from pgai_agent_kanban.ops import write

    queue, before = _queue(status, "x")
    monkeypatch.setattr(write, "queue_markers", lambda *a, **k: pytest.fail("a closed state read the queue file"))

    assert task_status.main([*TARGET, "--state", final]) == 0

    assert queue.read_bytes() == before.encode("utf-8")


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize("queue_file", [False, True], ids=["no-queue-file", "no-line-for-the-task"])
def test_a_task_without_a_queue_line_is_written_as_before(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], queue_file: bool
):
    queue = _project(status) / "tasks" / "queues" / "coder_backlog.md"
    if queue_file:
        queue.parent.mkdir()
        queue.write_text(f"# CODER Backlog\n\n{OTHER_LINE}", encoding="utf-8")

    assert task_status.main([*TARGET, "--state", "BACKLOG"]) == 0

    assert status.read_text(encoding="utf-8") == _with(STATUS, State="BACKLOG")
    assert queue.is_file() is queue_file
    if queue_file:
        assert queue.read_text(encoding="utf-8") == f"# CODER Backlog\n\n{OTHER_LINE}"
    assert capsys.readouterr().err == ""


@pytest.mark.rule("TASK-05")
@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a folder whatever its mode")
def test_a_queue_file_that_cannot_be_written_warns_once_and_a_second_run_opens_the_line(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    _set_state_by_hand(status, "DONE")
    queue, before = _queue(status, "x")
    queue.parent.chmod(0o555)
    try:
        assert task_status.main([*TARGET, "--state", "BACKLOG"]) == 0
        err = capsys.readouterr().err
    finally:
        queue.parent.chmod(0o755)

    assert f"\n## State\nBACKLOG\n" in status.read_text(encoding="utf-8")
    assert queue.read_text(encoding="utf-8") == before
    assert len(err.splitlines()) == 1
    assert err.startswith("warning:") and str(queue) in err and "Traceback" not in err

    assert task_status.main([*TARGET, "--state", "BACKLOG"]) == 0

    assert f"- [ ] {KEY}" in queue.read_text(encoding="utf-8")


# --- the wake's renderer and record reader on a cut character --------------

CUT_SUMMARY = STATUS.encode("utf-8").replace(b"First line.", b"cannot open caf\xc3")


@pytest.mark.rule("TASK-15")
@pytest.mark.parametrize(
    "bad",
    [pytest.param(b"caf\xc3", id="half-a-character"), pytest.param(b"x\xff\x92y", id="two-stray-bytes")],
)
def test_the_renderer_writes_a_byte_that_is_not_utf8_back_as_a_replacement_character(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str], bad: bytes
):
    status.write_bytes(STATUS.encode("utf-8").replace(b"First line.", bad))

    assert task_status.main(["render", str(status), "--section", "State", "--body", "BACKLOG"]) == 0

    expected = _with(STATUS.replace("First line.", bad.decode("utf-8", "replace")), State="BACKLOG")
    assert capsys.readouterr().out == expected


@pytest.mark.rule("TASK-15")
def test_the_renderer_changes_only_the_real_state_of_a_valid_file(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    valid = STATUS.replace("First line.", "Caf\u00e9 build:\n```\n## State\nDONE\n```")
    status.write_bytes(valid.replace("\n", "\r\n").encode("utf-8"))

    assert task_status.main(["render", str(status), "--section", "State", "--body", "BACKLOG"]) == 0

    assert capsys.readouterr().out == valid.replace("\n## State\nWORKING\n", "\n## State\nBACKLOG\n", 1)


@pytest.mark.rule("TASK-15")
def test_the_record_reader_reads_a_field_of_a_file_with_a_byte_that_is_not_utf8(
    status: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    status.write_bytes(CUT_SUMMARY + b"\n## Zero Progress\ncount: 2\n")

    assert task_status.main(["read", str(status), "--section", "Zero Progress", "--field", "count"]) == 0

    assert capsys.readouterr().out == "2\n"


@pytest.mark.rule("TASK-15")
@pytest.mark.skipif(os.geteuid() == 0, reason="root opens a file whatever its mode")
def test_the_record_reader_reports_a_file_it_cannot_open(status: pathlib.Path, capsys: pytest.CaptureFixture[str]):
    status.chmod(0)
    try:
        code = task_status.main(["read", str(status), "--section", "Zero Progress", "--field", "count"])
    finally:
        status.chmod(0o644)

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert str(status) in captured.err
