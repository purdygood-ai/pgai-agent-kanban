"""
test_deep_verify_hook_result.py
===============================
Unit tests for pgai_agent_kanban.deep_verify.hook_result — reading a
deep-verify hook run (exit code, whether it timed out, its captured standard
output) into one of four verdicts with its failed checks, partial reasons
and notes.

Coverage:
  - exit 0 with no fail and no partial line -> passed.
  - one or more DEEP-VERIFY-FAIL lines -> failed whatever the exit code,
    each yielding its check name, reason and log path (empty log path
    allowed; a reason holding ``::`` keeps it).
  - a non-zero exit with no fail line -> failed with exactly one check
    named ``hook`` whose reason carries the exit code and the last
    non-empty output line.
  - a timed-out run -> timed-out with exactly one failed check ``hook``.
  - no failed check and a DEEP-VERIFY-PARTIAL line -> partial, each reason
    kept; a fail line outranks a partial line.
  - DEEP-VERIFY-NOTE lines are kept in order under every verdict.
  - a marker not at the line's first character is ignored; a marker run on
    into a longer word is ignored.
  - a DEEP-VERIFY-FAIL line missing its separators still counts as one
    failed check.
  - the CLI prints verdict=/failed_check=/partial=/note= lines and writes
    the JSON the ledger's append-hook-run reads.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from pgai_agent_kanban.deep_verify import hook_result
from pgai_agent_kanban.deep_verify.hook_result import (
    HOOK_VERDICTS,
    FailedCheck,
    HookResult,
    classify_hook_run,
    parse_fail_text,
)

_MODULE_PATH = Path(hook_result.__file__)


def _classify(output: str = "", *, exit_code: int = 0, timed_out: bool = False, timeout_seconds=None) -> HookResult:
    return classify_hook_run(exit_code=exit_code, timed_out=timed_out, output=output, timeout_seconds=timeout_seconds)


def test_vocabulary_is_the_four_hook_verdicts() -> None:
    assert HOOK_VERDICTS == ("passed", "failed", "partial", "timed-out")


# ---------------------------------------------------------------------------
# passed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("output", ["", "building...\nall good\n", "  DEEP-VERIFY-FAIL alpha :: indented :: \n"])
def test_exit_zero_with_no_fail_and_no_partial_line_is_passed(output: str) -> None:
    result = _classify(output)
    assert result.verdict == "passed"
    assert result.failed_checks == []
    assert result.partial_reasons == []


# ---------------------------------------------------------------------------
# failed: fail lines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("exit_code", [0, 1, 3])
def test_fail_lines_classify_as_failed_whatever_the_exit_code(exit_code: int) -> None:
    output = (
        "running alpha\n"
        "DEEP-VERIFY-FAIL alpha :: install exited 2 :: /tmp/run/alpha.log\n"
        "DEEP-VERIFY-FAIL beta :: version mismatch :: \n"
    )
    result = _classify(output, exit_code=exit_code)
    assert result.verdict == "failed"
    assert result.failed_checks == [
        FailedCheck("alpha", "install exited 2", "/tmp/run/alpha.log"),
        FailedCheck("beta", "version mismatch", ""),
    ]
    assert result.failed_check_names == ["alpha", "beta"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("alpha :: boom :: /logs/a.log", FailedCheck("alpha", "boom", "/logs/a.log")),
        ("clean install :: exit 2 ::", FailedCheck("clean install", "exit 2", "")),
        ("alpha :: no log separator", FailedCheck("alpha", "no log separator", "")),
        ("alpha :: expected a :: b, got c :: /l.log", FailedCheck("alpha", "expected a :: b, got c", "/l.log")),
        ("alpha", FailedCheck("alpha", "", "")),
        ("alpha broke badly", FailedCheck("alpha", "broke badly", "")),
        ("", FailedCheck("unnamed", "", "")),
        (":: reason only :: /l.log", FailedCheck("unnamed", "reason only", "/l.log")),
    ],
)
def test_fail_text_splits_into_name_reason_and_log_path(text: str, expected: FailedCheck) -> None:
    assert parse_fail_text(text) == expected


def test_fail_line_missing_its_separators_still_counts_as_one_failed_check() -> None:
    result = _classify("DEEP-VERIFY-FAIL alpha went wrong\n", exit_code=0)
    assert result.verdict == "failed"
    assert result.failed_checks == [FailedCheck("alpha", "went wrong", "")]

    bare = _classify("DEEP-VERIFY-FAIL\n", exit_code=0)
    assert bare.verdict == "failed"
    assert bare.failed_check_names == ["unnamed"]


# ---------------------------------------------------------------------------
# failed: a non-zero exit with no fail line
# ---------------------------------------------------------------------------


def test_non_zero_exit_with_no_fail_line_is_one_hook_check_naming_exit_code_and_last_line() -> None:
    output = "step one\nstep two: could not reach the registry\n\n   \n"
    result = _classify(output, exit_code=3)
    assert result.verdict == "failed"
    assert len(result.failed_checks) == 1
    (check,) = result.failed_checks
    assert check.name == "hook"
    assert "exited 3" in check.reason
    assert "step two: could not reach the registry" in check.reason
    assert check.log_path == ""


def test_non_zero_exit_with_no_output_says_it_printed_nothing() -> None:
    (check,) = _classify("", exit_code=1).failed_checks
    assert check.name == "hook"
    assert "exited 1" in check.reason
    assert "no output" in check.reason


def test_non_zero_exit_with_a_partial_line_is_still_failed_and_keeps_the_partial_reason() -> None:
    result = _classify("DEEP-VERIFY-PARTIAL no image selected\n", exit_code=2)
    assert result.verdict == "failed"
    assert result.failed_check_names == ["hook"]
    assert result.partial_reasons == ["no image selected"]


# ---------------------------------------------------------------------------
# timed-out
# ---------------------------------------------------------------------------


def test_timed_out_run_is_timed_out_with_one_hook_check() -> None:
    output = "DEEP-VERIFY-FAIL alpha :: early :: \nDEEP-VERIFY-NOTE started\nsleeping\n"
    result = _classify(output, exit_code=143, timed_out=True, timeout_seconds=2)
    assert result.verdict == "timed-out"
    assert result.failed_check_names == ["hook"]
    assert "2-second time limit" in result.failed_checks[0].reason
    assert result.notes == ["started"]


def test_timed_out_without_a_known_limit_still_names_the_limit() -> None:
    (check,) = _classify("", exit_code=0, timed_out=True).failed_checks
    assert check.name == "hook"
    assert "time limit" in check.reason


# ---------------------------------------------------------------------------
# partial and notes
# ---------------------------------------------------------------------------


def test_no_failed_check_and_a_partial_line_is_partial_with_each_reason_kept() -> None:
    output = (
        "DEEP-VERIFY-PARTIAL container tier not authorized\n"
        "ordinary line\n"
        "DEEP-VERIFY-PARTIAL registry unreachable: docker.io\n"
    )
    result = _classify(output)
    assert result.verdict == "partial"
    assert result.failed_checks == []
    assert result.partial_reasons == ["container tier not authorized", "registry unreachable: docker.io"]


def test_a_fail_line_outranks_a_partial_line() -> None:
    output = "DEEP-VERIFY-PARTIAL left out beta\nDEEP-VERIFY-FAIL alpha :: boom :: \n"
    result = _classify(output)
    assert result.verdict == "failed"
    assert result.partial_reasons == ["left out beta"]


@pytest.mark.parametrize(
    "exit_code,extra", [(0, ""), (1, "DEEP-VERIFY-FAIL a :: b :: c\n"), (0, "DEEP-VERIFY-PARTIAL x\n")]
)
def test_note_lines_are_kept_in_order_under_every_verdict(exit_code: int, extra: str) -> None:
    output = "DEEP-VERIFY-NOTE docker/debian: built\nnoise\n" + extra + "DEEP-VERIFY-NOTE podman/debian: built\n"
    result = _classify(output, exit_code=exit_code)
    assert result.notes == ["docker/debian: built", "podman/debian: built"]


# ---------------------------------------------------------------------------
# What is not a result line
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        " DEEP-VERIFY-FAIL alpha :: indented :: ",
        "\tDEEP-VERIFY-PARTIAL tabbed",
        "[hook deep-verify] DEEP-VERIFY-FAIL alpha :: prefixed :: ",
        "echo DEEP-VERIFY-NOTE quoted",
        "DEEP-VERIFY-FAILURE alpha :: run-on marker :: ",
        "DEEP-VERIFY-NOTES run-on marker",
    ],
)
def test_marker_not_at_the_first_character_or_run_on_is_ignored(line: str) -> None:
    result = _classify(line + "\n")
    assert result == HookResult("passed", [], [], [])


def test_carriage_return_line_endings_are_read() -> None:
    result = _classify("DEEP-VERIFY-FAIL alpha :: boom :: /l.log\r\nDEEP-VERIFY-NOTE n\r\n")
    assert result.failed_checks == [FailedCheck("alpha", "boom", "/l.log")]
    assert result.notes == ["n"]


# ---------------------------------------------------------------------------
# Round trip and CLI
# ---------------------------------------------------------------------------


def test_result_round_trips_through_its_dict() -> None:
    output = "DEEP-VERIFY-FAIL alpha :: boom :: /l.log\nDEEP-VERIFY-PARTIAL p\nDEEP-VERIFY-NOTE n\n"
    result = _classify(output, exit_code=1)
    assert HookResult.from_dict(json.loads(json.dumps(result.to_dict()))) == result


def test_cli_prints_result_lines_and_writes_the_json(tmp_path: Path) -> None:
    output_file = tmp_path / "hook-output.txt"
    output_file.write_text(
        "DEEP-VERIFY-FAIL alpha :: install\texited 2 :: /logs/alpha.log\n"
        "DEEP-VERIFY-PARTIAL no image selected\n"
        "DEEP-VERIFY-NOTE one note\n",
        encoding="utf-8",
    )
    json_path = tmp_path / "result.json"
    proc = subprocess.run(
        [sys.executable, str(_MODULE_PATH), "--exit-code", "1", "--json", str(json_path), str(output_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "verdict=failed",
        "failed_check=alpha\tinstall exited 2\t/logs/alpha.log",
        "partial=no image selected",
        "note=one note",
    ]
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["verdict"] == "failed"
    assert data["failed_checks"] == [{"name": "alpha", "reason": "install\texited 2", "log_path": "/logs/alpha.log"}]


def test_cli_timed_out_flag_and_unreadable_output(tmp_path: Path, capsys) -> None:
    output_file = tmp_path / "out.txt"
    output_file.write_text("", encoding="utf-8")
    assert hook_result.main(["--exit-code", "0", "--timed-out", "--timeout-seconds", "5", str(output_file)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "verdict=timed-out"
    assert lines[1].startswith("failed_check=hook\t")

    assert hook_result.main(["--exit-code", "0", str(tmp_path / "missing.txt")]) == 2
    assert "could not read the hook output" in capsys.readouterr().err
