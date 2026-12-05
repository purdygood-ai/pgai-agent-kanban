"""
test_dispatch_ledger_module.py
==============================
The per-task dispatch ledger's write and latest read, which
overwatch_protocol.sh's dispatch_record_append and dispatch_record_latest
call through pp_run_ops: ``pgai_agent_kanban.lib.dispatch_ledger``.

Covered behaviour:

  * a record stores digit fields as integers and empty or non-digit
    offset_end / exit_code as null, with a non-digit offset_start read as
    0, and a UTC ``...Z`` timestamp;
  * a dispatched record stores its first call's session id as
    ``session_id`` and a returned record every call's id, in order, as
    ``session_ids``; a blank or absent id is null, never an empty string;
  * an append adds one sorted-key JSON line and keeps the earlier lines;
  * the latest read returns the newest usable record, skipping blank
    lines, torn JSON, non-object JSON and records with no batch_log;
  * negative or non-integer offsets read as ``0`` / open (``""``);
  * an amend corrects only an open dispatched record naming the reserved
    id, to the given id or null, keeping every other line byte for byte and
    the file's mode; any other ledger, a missing one included, is untouched;
  * a ledger with no usable record reads as None, and a missing ledger
    raises so the caller can tell it apart;
  * the command line prints nothing on append and amend-session, one tab-separated line on
    latest, exits 1 silently for a missing or empty ledger, and names the
    ledger on stderr when it cannot be written; latest prints the same line
    for records with and without the session fields, and ``--help`` names
    both fields.

Every ledger is written under pytest's tmp_path. Subprocesses run with an
environment built from an explicit set and a throwaway HOME.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import re
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib import dispatch_ledger
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MODULE = "pgai_agent_kanban.lib.dispatch_ledger"


def _run_module(tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(_TEAM_DIR)})
    return subprocess.run(
        [sys.executable, "-m", _MODULE, *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


# ---------------------------------------------------------------------------
# Record and append
# ---------------------------------------------------------------------------


def test_digit_fields_are_stored_as_integers() -> None:
    now = datetime.datetime(2026, 1, 2, 3, 4, 5, 678, tzinfo=datetime.UTC)
    record = dispatch_ledger.dispatch_record(
        "returned",
        "coder",
        "claude",
        "/logs/coder-batch.log",
        "120",
        "300",
        "1",
        now=now,
    )
    assert record == {
        "recorded_at": "2026-01-02T03:04:05Z",
        "event": "returned",
        "agent": "coder",
        "provider": "claude",
        "batch_log": "/logs/coder-batch.log",
        "offset_start": 120,
        "offset_end": 300,
        "exit_code": 1,
        "session_ids": [],
    }


def test_a_dispatched_record_names_its_first_calls_session_id() -> None:
    record = dispatch_ledger.dispatch_record("dispatched", "coder", "claude", "/b.log", "5", session_ids=["id-1"])
    assert record["session_id"] == "id-1"
    assert "session_ids" not in record


@pytest.mark.parametrize("session_ids", [(), ("",), ("  ",)], ids=["none", "empty", "blank"])
def test_a_dispatched_record_without_an_id_stores_null(session_ids: tuple) -> None:
    record = dispatch_ledger.dispatch_record("dispatched", "coder", "claude", "/b.log", "5", session_ids=session_ids)
    assert record["session_id"] is None


def test_a_returned_record_lists_every_calls_id_in_order_with_null_for_a_missing_one() -> None:
    record = dispatch_ledger.dispatch_record(
        "returned", "coder", "claude", "/b.log", "5", "9", "0", session_ids=["id-1", "", " id-3 "]
    )
    assert record["session_ids"] == ["id-1", None, "id-3"]
    assert "session_id" not in record


@pytest.mark.parametrize("raw", ["", "  ", "abc", "-1", "1.5", "12x"])
def test_non_digit_fields_are_stored_as_null(raw: str) -> None:
    record = dispatch_ledger.dispatch_record("dispatched", "coder", "claude", "/b.log", raw, raw, raw)
    assert record["offset_end"] is None
    assert record["exit_code"] is None
    assert record["offset_start"] == 0, "an unmeasured start offset is recorded as 0"


def test_surrounding_whitespace_around_digits_is_tolerated() -> None:
    assert dispatch_ledger.as_int(" 7 ") == 7
    assert dispatch_ledger.as_int(None) is None


def test_append_writes_sorted_json_lines_and_keeps_earlier_ones(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    first = dispatch_ledger.dispatch_record("dispatched", "coder", "claude", "/b.log", "5")
    second = dispatch_ledger.dispatch_record("returned", "coder", "claude", "/b.log", "5", "9", "0")

    dispatch_ledger.append_dispatch_record(str(ledger), first)
    dispatch_ledger.append_dispatch_record(str(ledger), second)

    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert [json.loads(ln) for ln in lines] == [first, second]
    assert all(ln == json.dumps(json.loads(ln), sort_keys=True) for ln in lines)


# ---------------------------------------------------------------------------
# Latest read
# ---------------------------------------------------------------------------


def test_the_newest_record_wins(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    for record in (
        {"batch_log": "/old.log", "offset_start": 1, "offset_end": 2},
        {"batch_log": "/new.log", "offset_start": 30, "offset_end": 45},
    ):
        dispatch_ledger.append_dispatch_record(str(ledger), record)
    assert dispatch_ledger.latest_dispatch_span(str(ledger)) == ("/new.log", "30", "45")


def test_blank_and_malformed_lines_are_skipped(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    ledger.write_text(
        "\n".join(
            [
                json.dumps({"batch_log": "/good.log", "offset_start": 10, "offset_end": None}),
                "",
                "   ",
                '{"batch_log": "/torn.log", "offset_st',
                "[1, 2]",
                json.dumps({"batch_log": "", "offset_start": 99}),
                json.dumps({"event": "returned"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert dispatch_ledger.latest_dispatch_span(str(ledger)) == ("/good.log", "10", "")


def test_negative_or_non_integer_offsets_read_as_start_and_open(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    ledger.write_text(
        json.dumps({"batch_log": "/b.log", "offset_start": -4, "offset_end": "9"}) + "\n",
        encoding="utf-8",
    )
    assert dispatch_ledger.latest_dispatch_span(str(ledger)) == ("/b.log", "0", "")


def test_ledger_with_no_usable_record_reads_none(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    ledger.write_text("\nnot json\n", encoding="utf-8")
    assert dispatch_ledger.latest_dispatch_span(str(ledger)) is None


def test_missing_ledger_raises(tmp_path: pathlib.Path) -> None:
    with pytest.raises(FileNotFoundError):
        dispatch_ledger.latest_dispatch_span(str(tmp_path / "missing.jsonl"))


# ---------------------------------------------------------------------------
# Amending the open dispatched record's session id
# ---------------------------------------------------------------------------

_EARLIER_LINES = (
    json.dumps({"event": "dispatched", "batch_log": "/b.log", "offset_start": 1, "session_id": "reserved"})
    + "\n"
    + "not json\n"
    + json.dumps({"event": "returned", "batch_log": "/b.log", "offset_start": 1, "session_ids": ["reserved"]})
    + "\n"
)


def _open_dispatch(ledger: pathlib.Path, session_id: str) -> dict:
    ledger.write_text(_EARLIER_LINES, encoding="utf-8")
    record = dispatch_ledger.dispatch_record("dispatched", "coder", "claude", "/b.log", "40", session_ids=[session_id])
    dispatch_ledger.append_dispatch_record(str(ledger), record)
    return record


@pytest.mark.parametrize(("actual", "stored"), [("", None), ("minted", "minted")], ids=["none", "another-id"])
def test_an_amend_corrects_only_the_open_dispatched_record(
    tmp_path: pathlib.Path, actual: str, stored: str | None
) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    record = _open_dispatch(ledger, "reserved")
    ledger.chmod(0o644)

    assert dispatch_ledger.amend_dispatched_session(str(ledger), "reserved", actual) is True

    text = ledger.read_text(encoding="utf-8")
    assert text.startswith(_EARLIER_LINES), "earlier lines are kept byte for byte"
    assert text[len(_EARLIER_LINES) :] == json.dumps({**record, "session_id": stored}, sort_keys=True) + "\n"
    assert ledger.stat().st_mode & 0o777 == 0o644
    assert dispatch_ledger.latest_dispatch_span(str(ledger)) == ("/b.log", "40", "")


@pytest.mark.parametrize("latest", ["another-id", "closed", "blank-reserved"])
def test_an_amend_leaves_any_other_ledger_untouched(tmp_path: pathlib.Path, latest: str) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    _open_dispatch(ledger, "another-id" if latest == "another-id" else "reserved")
    if latest == "closed":
        closed = dispatch_ledger.dispatch_record(
            "returned", "coder", "claude", "/b.log", "40", "50", "0", session_ids=[""]
        )
        dispatch_ledger.append_dispatch_record(str(ledger), closed)
    before = ledger.read_bytes()

    reserved = "" if latest == "blank-reserved" else "reserved"
    assert dispatch_ledger.amend_dispatched_session(str(ledger), reserved) is False
    assert ledger.read_bytes() == before


def test_an_amend_of_a_missing_ledger_creates_nothing(tmp_path: pathlib.Path) -> None:
    missing = tmp_path / "missing.jsonl"
    assert dispatch_ledger.amend_dispatched_session(str(missing), "reserved") is False
    assert not missing.exists()


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def test_append_and_latest_commands_round_trip(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    opened = _run_module(
        tmp_path,
        "append",
        "--",
        str(ledger),
        "dispatched",
        "coder",
        "claude",
        "/b.log",
        "17",
        "",
        "",
    )
    assert (opened.returncode, opened.stdout, opened.stderr) == (0, "", "")
    latest = _run_module(tmp_path, "latest", "--", str(ledger))
    assert (latest.returncode, latest.stdout, latest.stderr) == (0, "/b.log\t17\t\n", "")

    closed = _run_module(
        tmp_path,
        "append",
        "--",
        str(ledger),
        "returned",
        "coder",
        "claude",
        "/b.log",
        "17",
        "40",
        "2",
    )
    assert closed.returncode == 0, closed.stderr
    latest = _run_module(tmp_path, "latest", "--", str(ledger))
    assert latest.stdout == "/b.log\t17\t40\n"
    assert [json.loads(ln)["event"] for ln in ledger.read_text(encoding="utf-8").splitlines()] == [
        "dispatched",
        "returned",
    ]


_OLD_SHAPE = (
    {"event": "dispatched", "batch_log": "/b.log", "offset_start": 17, "offset_end": None, "exit_code": None},
    {"event": "returned", "batch_log": "/b.log", "offset_start": 17, "offset_end": 40, "exit_code": 0},
)


@pytest.mark.parametrize(
    "session_fields",
    [({}, {}), ({"session_id": "id-1"}, {"session_ids": ["id-1", "id-2"]}), ({"session_id": None}, {"session_ids": []})],
    ids=["old-shape", "new-shape", "new-shape-without-ids"],
)
def test_latest_command_prints_the_same_span_for_old_and_new_shape_records(
    tmp_path: pathlib.Path, session_fields: tuple
) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    opened, closed = ({**record, **fields} for record, fields in zip(_OLD_SHAPE, session_fields, strict=True))
    dispatch_ledger.append_dispatch_record(str(ledger), opened)
    assert _run_module(tmp_path, "latest", "--", str(ledger)).stdout == "/b.log\t17\t\n"
    dispatch_ledger.append_dispatch_record(str(ledger), closed)
    latest = _run_module(tmp_path, "latest", "--", str(ledger))
    assert (latest.returncode, latest.stdout, latest.stderr) == (0, "/b.log\t17\t40\n", "")


def test_append_command_records_the_session_ids_it_is_given(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    common = (str(ledger), "coder", "claude", "/b.log", "17")
    opened = _run_module(tmp_path, "append", "--", common[0], "dispatched", *common[1:], "", "", "id-1")
    closed = _run_module(tmp_path, "append", "--", common[0], "returned", *common[1:], "40", "0", "id-1", "", "id-2")
    assert (opened.returncode, closed.returncode) == (0, 0), opened.stderr + closed.stderr
    first, second = (json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines())
    assert (first["session_id"], first["offset_end"], first["exit_code"]) == ("id-1", None, None)
    assert second["session_ids"] == ["id-1", None, "id-2"]


def test_amend_session_command_nulls_an_unused_reserved_id_and_skips_other_ledgers(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    _open_dispatch(ledger, "reserved")

    amended = _run_module(tmp_path, "amend-session", "--", str(ledger), "reserved")
    assert (amended.returncode, amended.stdout, amended.stderr) == (0, "", "")
    assert json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])["session_id"] is None

    for args in ((str(ledger), "reserved", "late"), (str(tmp_path / "missing.jsonl"), "reserved")):
        skipped = _run_module(tmp_path, "amend-session", "--", *args)
        assert (skipped.returncode, skipped.stdout, skipped.stderr) == (0, "", ""), args
    assert json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])["session_id"] is None
    assert not (tmp_path / "missing.jsonl").exists()


def test_amend_session_command_names_the_ledger_it_cannot_rewrite(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "dispatch.jsonl"
    ledger.mkdir()
    result = _run_module(tmp_path, "amend-session", "--", str(ledger), "reserved")
    assert result.returncode == 1
    assert result.stderr.startswith(f"dispatch_record_amend_session: cannot rewrite {ledger}: "), result.stderr
    assert "Traceback" not in result.stderr


def test_help_by_file_path_names_both_session_fields(tmp_path: pathlib.Path) -> None:
    env = build_scrubbed_env(home_dir=tmp_path / "home")
    result = subprocess.run(
        [sys.executable, str(_TEAM_DIR / "pgai_agent_kanban" / "lib" / "dispatch_ledger.py"), "--help"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert re.search(r"^\s+session_id\s+on a dispatched record", result.stdout, re.M), result.stdout
    assert re.search(r"^\s+session_ids\s+on a returned record", result.stdout, re.M), result.stdout


def test_latest_command_exits_one_silently_without_a_usable_record(tmp_path: pathlib.Path) -> None:
    missing = _run_module(tmp_path, "latest", "--", str(tmp_path / "missing.jsonl"))
    assert (missing.returncode, missing.stdout, missing.stderr) == (1, "", "")
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    result = _run_module(tmp_path, "latest", "--", str(empty))
    assert (result.returncode, result.stdout, result.stderr) == (1, "", "")


def test_append_command_names_the_ledger_it_cannot_write(tmp_path: pathlib.Path) -> None:
    ledger = tmp_path / "no-such-dir" / "dispatch.jsonl"
    result = _run_module(
        tmp_path,
        "append",
        "--",
        str(ledger),
        "dispatched",
        "coder",
        "claude",
        "/b.log",
        "0",
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith(f"dispatch_record_append: cannot write {ledger}: "), result.stderr
    assert "Traceback" not in result.stderr
