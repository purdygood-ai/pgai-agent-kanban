"""
test_dispatch_prompt_files.py
=============================
Unit tests for team/scripts/lib/dispatch_prompt_files.sh, the shell side of
a dispatch's prompt files: which argument is a first prompt file, the order
the parts are read in, the joined body, the task's status file, and the line
each provider call appends to the session ids file. The parts are written by
the real pgai_agent_kanban.lib.dispatch_prompt module, so the reader is
checked against the writer, not against a hand-made layout.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.lib.dispatch_prompt import write_prompt_files
from tests.unit.shell_harness import run_bash

_LIB = "scripts/lib/dispatch_prompt_files.sh"


def _bash(tmp_path: pathlib.Path, body: str) -> str:
    result = run_bash(tmp_path, f"set -uo pipefail\nsource {_LIB}\n{body}")
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return result.stdout


def _logs(tmp_path: pathlib.Path) -> pathlib.Path:
    logs = tmp_path / "task" / "logs"
    logs.mkdir(parents=True)
    return logs


@pytest.mark.parametrize(
    ("arg", "expected"),
    [("first", "yes"), ("second", "no"), ("missing", "no"), ("text", "no")],
)
def test_only_an_existing_dispatch_prompt_md_is_a_first_part(tmp_path: pathlib.Path, arg: str, expected: str) -> None:
    logs = _logs(tmp_path)
    write_prompt_files(logs, b"a\n" * 30_000)
    value = {
        "first": str(logs / "dispatch-prompt.md"),
        "second": str(logs / "dispatch-prompt.2.md"),
        "missing": str(tmp_path / "elsewhere" / "dispatch-prompt.md"),
        "text": "Use the coder subagent to process the kanban task at /x.\n\nRead the status at /x/status.md",
    }[arg]

    out = _bash(tmp_path, f"dispatch_prompt_is_first_part {value!r} && echo yes || echo no\n")

    assert out.strip() == expected


def test_parts_are_listed_in_reading_order_and_join_to_the_body(tmp_path: pathlib.Path) -> None:
    logs = _logs(tmp_path)
    body = "".join(f"line {i:05d} é\n" for i in range(12_000)).encode() + b"no final newline\n\n"
    written = write_prompt_files(logs, body)
    assert len(written.paths) > 2
    joined = tmp_path / "joined.out"

    out = _bash(
        tmp_path,
        f"dispatch_prompt_parts {written.paths[0]!r}\n"
        f"dispatch_prompt_read_body {written.paths[0]!r} > {str(joined)!r}\n",
    )

    assert out.splitlines() == written.paths
    assert joined.read_bytes() == body


def test_status_file_and_session_line_sit_beside_the_task_logs(tmp_path: pathlib.Path) -> None:
    logs = _logs(tmp_path)
    write_prompt_files(logs, b"body")

    out = _bash(
        tmp_path,
        f"dispatch_prompt_status_file {str(logs / 'dispatch-prompt.md')!r}; echo\n"
        f"dispatch_prompt_sessions_file {str(logs)!r}; echo\n"
        f"dispatch_prompt_record_session {str(logs)!r} 0d6e1f3c-2b4a-4c5d-8e9f-0a1b2c3d4e5f\n"
        f"dispatch_prompt_record_session {str(logs)!r} ''\n"
        f"dispatch_prompt_record_session {str(logs)!r} '' 2026-01-02T03:01:00+00:00\n",
    )

    assert out.splitlines() == [str(tmp_path / "task" / "status.md"), str(logs / "dispatch-sessions.txt")]
    lines = (logs / "dispatch-sessions.txt").read_text(encoding="utf-8").splitlines()
    timestamp = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:\d\d|Z)"
    assert re.fullmatch(rf"0d6e1f3c-2b4a-4c5d-8e9f-0a1b2c3d4e5f\t{timestamp}", lines[0]), lines
    assert re.fullmatch(rf"\t{timestamp}", lines[1]), lines
    assert lines[2] == "\t2026-01-02T03:01:00+00:00", "a start time given is the one written"
