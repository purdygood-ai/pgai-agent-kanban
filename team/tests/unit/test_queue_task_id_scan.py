"""
test_queue_task_id_scan.py
==========================
The scan wake_task_id_gate.sh runs before each queue scan reads ids:
``pgai_agent_kanban.lib.queue_task_id_scan``, which names every queue entry
of a marker class whose task id is outside the canonical shape.

Covered behaviour:

  * a class containing the BACKLOG space marker also admits the ``[]``
    alias, so a malformed id behind ``[]`` is reported;
  * a class without the space sees only its own marker characters: ``[]``,
    ``[ ]`` and other markers are not its entries;
  * canonical ids (the legacy CLAUDE- form included) are never reported;
    malformed ids are reported with their line number and stripped line;
  * an unreadable queue file (missing, a directory, or bytes that are not
    UTF-8) reports nothing, and the command line prints nothing and exits 0;
  * the command line prints ``<number>\\t<line>`` per finding, the same under
    a locale whose default encoding is not UTF-8;
  * through the gate, the refusal still names the malformed line when the
    caller defined its own pp_run_ops before sourcing the gate;
  * queue_has_open_entry reads a queue whose every entry is a well-formed
    done line as closed, and every other shape -- an open marker, a
    malformed line, a missing file, bytes or separators bash cannot read as
    Python does -- as open;
  * on a queue with no open entry the pending scan, the WAITING and
    BLOCKED re-checks and the stale-active sweep start no python3 (a
    recording shim on PATH) and log their usual lines.

The canonical pattern is read from task_ids.sh's kanban_task_id_pattern, the
one source the gate passes in. Subprocesses run with an environment built
from an explicit set and a throwaway HOME under tmp_path.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.lib import queue_task_id_scan
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_DONE_ID = "CODER-20261018-005-finished"
_OPEN_ID = "CODER-20261018-006-open"
_LEGEND = "# Coder Backlog\n\nMarkers:\n\n- `[ ]` pending\n- `[x]` done or won't-do\n\n## Queue\n\n"

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "lib"
_TASK_IDS = _LIB / "task_ids.sh"
_GATE = _LIB / "wake_task_id_gate.sh"
_MODULE = "pgai_agent_kanban.lib.queue_task_id_scan"

# The malformed-id check's own non-UTF-8 fixture: a canonical line holding
# undecodable bytes, then a malformed id the scan would otherwise report.
NON_UTF8_QUEUE = b"- [ ] CODER-20260101-001-x \xff\xfe bad\n- [ ] bad-id\n"
# A locale whose default encoding is ASCII: Python's UTF-8 mode and C-locale
# coercion are both off, so only an explicit encoding reads UTF-8.
_ASCII_LOCALE_ENV = {"LANG": "C", "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}

_QUEUE = "\n".join(
    [
        "# Coder Backlog",
        "",
        "## Queue",
        "- [ ] CODER-20261018-001-well-formed — description",
        "- [] ../escape",
        "-[ ]  bad.id",
        "  [B] a.b blocked entry",
        "- [W] Upper_Slug-20261018-001",
        "- [W] CODER-20261018-002-waiting",
        "- [x] ..",
        "- [ ] CLAUDE-PM-20260101-001-legacy-form",
        "- [Q] not-a-marker",
        "",
    ]
)


@pytest.fixture(scope="module")
def canonical_pattern() -> str:
    result = subprocess.run(
        ["bash", "-c", f"source '{_TASK_IDS}'; kanban_task_id_pattern"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip(), result.stderr
    return result.stdout.strip()


def _run_module(tmp_path: pathlib.Path, *args: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(_TEAM_DIR), **(extra_env or {})})
    return subprocess.run(
        [sys.executable, "-m", _MODULE, "--", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


def test_space_marker_class_admits_the_empty_bracket_alias(canonical_pattern: str) -> None:
    found = queue_task_id_scan.malformed_queue_entries(_QUEUE.splitlines(), " B", canonical_pattern)
    assert found == [(5, "- [] ../escape"), (6, "-[ ]  bad.id"), (7, "[B] a.b blocked entry")]


def test_class_without_the_space_sees_only_its_own_markers(canonical_pattern: str) -> None:
    lines = _QUEUE.splitlines()
    assert queue_task_id_scan.malformed_queue_entries(lines, "W", canonical_pattern) == [
        (8, "- [W] Upper_Slug-20261018-001"),
    ]
    assert queue_task_id_scan.malformed_queue_entries(lines, "B", canonical_pattern) == [
        (7, "[B] a.b blocked entry"),
    ]
    assert queue_task_id_scan.malformed_queue_entries(lines, "x", canonical_pattern) == [(10, "- [x] ..")]


def test_canonical_ids_are_never_reported(canonical_pattern: str) -> None:
    lines = [
        "- [ ] CODER-20261018-001-well-formed — description",
        "- [] TESTER-20261018-003-verify",
        "-   [ ]   CLAUDE-PM-20260101-001-legacy-form   — spaced",
        "- [W] CODER-20261018-002-waiting",
    ]
    for marker_class in (" B", "W ", "B", "A"):
        assert queue_task_id_scan.malformed_queue_entries(lines, marker_class, canonical_pattern) == []


def _make_missing(path: pathlib.Path) -> None:
    pass


def _make_directory(path: pathlib.Path) -> None:
    path.mkdir()


def _make_non_utf8(path: pathlib.Path) -> None:
    path.write_bytes(NON_UTF8_QUEUE)


@pytest.mark.parametrize(
    "make_queue", [_make_missing, _make_directory, _make_non_utf8], ids=["missing", "directory", "non-utf8"]
)
def test_unreadable_queue_file_reports_nothing(tmp_path: pathlib.Path, canonical_pattern: str, make_queue) -> None:
    queue = tmp_path / "coder_backlog.md"
    make_queue(queue)
    assert queue_task_id_scan.scan_queue_file(queue, " B", canonical_pattern) == []
    result = _run_module(tmp_path, str(queue), " B", canonical_pattern)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.parametrize("extra_env", [{}, _ASCII_LOCALE_ENV], ids=["utf8-locale", "ascii-locale"])
def test_command_line_prints_number_and_line_per_finding(
    tmp_path: pathlib.Path, canonical_pattern: str, extra_env: dict
) -> None:
    queue = tmp_path / "coder_backlog.md"
    queue.write_text(_QUEUE, encoding="utf-8")
    result = _run_module(tmp_path, str(queue), "W ", canonical_pattern, extra_env=extra_env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ("5\t- [] ../escape\n" "6\t-[ ]  bad.id\n" "8\t- [W] Upper_Slug-20261018-001\n")


def test_gate_refusal_names_the_line_when_the_caller_defined_its_own_runner(tmp_path: pathlib.Path) -> None:
    queue = tmp_path / "coder_backlog.md"
    queue.write_text(_QUEUE, encoding="utf-8")
    script = textwrap.dedent(f"""\
        set -euo pipefail
        pp_run_ops() {{ echo "caller-runner $*"; }}
        source '{_GATE}'
        _narrate_malformed_queue_task_ids '{queue}' ' B' "pending-task scan"
        echo "rc=$?"
    """)
    env = build_scrubbed_env(home_dir=tmp_path / "home")
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    assert result.stdout == "rc=0\n", f"the scan must not print on stdout\nstdout={result.stdout}"
    assert "caller-runner" not in result.stderr, result.stderr
    assert result.stderr.count("error:   wake.queue.malformed-task-id") == 3, result.stderr
    assert f"{queue} line 5 ('- [] ../escape')" in result.stderr, result.stderr
    assert f"sed -n '7p' -- '{queue}'" in result.stderr, result.stderr


# Every queue shape queue_has_open_entry is checked on, with the gate's
# verdict; test_wake_idle_stamp.py holds the idle stamp's decision to the
# same cases. Invalid UTF-8 cannot be a str: it is INVALID_UTF8_QUEUE.
QUEUE_OPEN_ENTRY_CASES = [
    pytest.param(_LEGEND + f"- [x] {_DONE_ID} \u2014 shipped\n", "closed", id="done-lines-under-the-legend"),
    pytest.param(_LEGEND.replace("\n", "\r\n") + f"- [x] {_DONE_ID}\r\n", "closed", id="crlf"),
    pytest.param(
        f"  -   [ x ]   {_DONE_ID}   spaced\n[x] {_DONE_ID}", "closed", id="loose-spacing-no-dash-no-final-newline"
    ),
    pytest.param(f"- [x] {_DONE_ID} mentions [W] in its description\n", "closed", id="bracket-in-description"),
    pytest.param("", "closed", id="empty-file"),
    pytest.param(_LEGEND + f"- [ ] {_OPEN_ID}\n", "open", id="pending"),
    pytest.param(_LEGEND + f"- [] {_OPEN_ID}\n", "open", id="empty-bracket-alias"),
    pytest.param(_LEGEND + f"- [W] {_OPEN_ID}\n", "open", id="waiting"),
    pytest.param(_LEGEND + f"- [B] {_OPEN_ID}\n", "open", id="blocked"),
    pytest.param(_LEGEND + f"- [A] {_OPEN_ID}\n", "open", id="active"),
    pytest.param(_LEGEND + "- [x] bad.id\n", "open", id="done-marker-malformed-id"),
    pytest.param(_LEGEND + f"- [X] {_OPEN_ID}\n", "open", id="upper-case-marker"),
    pytest.param(_LEGEND + f"- [x]{_DONE_ID}\n", "open", id="no-space-after-bracket"),
    pytest.param(f"- [x] {_DONE_ID} d\x0c- [ ] {_OPEN_ID}\n", "open", id="form-feed-splits-the-line-for-python"),
    pytest.param(f"- [x] {_DONE_ID} d\u2028- [A] {_OPEN_ID}\n", "open", id="line-separator-splits-the-line-for-python"),
    pytest.param(f"\u00a0- [ ] {_OPEN_ID}\n", "open", id="unicode-space-before-the-dash"),
]
INVALID_UTF8_QUEUE = f"- [x] {_DONE_ID} \xff\n".encode("latin-1")


def _open_entry_verdict(tmp_path: pathlib.Path, queue: pathlib.Path) -> str:
    """Run queue_has_open_entry on *queue*; return "open" or "closed"."""
    script = f"source '{_GATE}'\nif queue_has_open_entry '{queue}'; then echo open; else echo closed; fi\n"
    env = build_scrubbed_env(home_dir=tmp_path / "home")
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60, check=False
    )
    assert result.returncode == 0 and result.stderr == "", result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize("content, verdict", QUEUE_OPEN_ENTRY_CASES)
def test_queue_has_open_entry_reads_only_well_formed_done_lines_as_closed(
    tmp_path: pathlib.Path, content: str, verdict: str
) -> None:
    queue = tmp_path / "coder_backlog.md"
    queue.write_bytes(content.encode("utf-8"))
    assert _open_entry_verdict(tmp_path, queue) == verdict


def test_queue_has_open_entry_reads_an_unreadable_queue_as_open(tmp_path: pathlib.Path) -> None:
    assert _open_entry_verdict(tmp_path, tmp_path / "missing.md") == "open"
    invalid = tmp_path / "invalid_utf8.md"
    invalid.write_bytes(INVALID_UTF8_QUEUE)
    assert _open_entry_verdict(tmp_path, invalid) == "open"


def test_scans_of_a_queue_with_no_open_entry_start_no_python(tmp_path: pathlib.Path) -> None:
    record = tmp_path / "python3.calls"
    shims = tmp_path / "shims"
    shims.mkdir()
    shim = shims / "python3"
    shim.write_text(f'#!/bin/bash\nprintf \'%s\\n\' "$*" >> \'{record}\'\nexec \'{sys.executable}\' "$@"\n')
    shim.chmod(0o755)
    # As in a 3.12 install, python3.12 names the same file: pp_run_ops's
    # version check then starts no python3 of its own.
    (shims / "python3.12").symlink_to("python3")
    queue = tmp_path / "coder_backlog.md"
    queue.write_text(_LEGEND + f"- [x] {_DONE_ID} \u2014 shipped\n", encoding="utf-8")
    (tmp_path / "tasks").mkdir()
    script = textwrap.dedent(f"""\
        set -uo pipefail
        BACKLOG='{queue}'
        TASKS_ROOT='{tmp_path / "tasks"}'
        AGENT=coder
        log() {{ printf 'LOG: %s\\n' "$*"; }}
        source '{_LIB / "wake_task_state.sh"}'
        source '{_LIB / "wake_reconcile_sweeps.sh"}'
        : > '{record}'
        get_first_pending_task; echo "pending rc=$?"
        recheck_waiting_tasks; echo "waiting rc=$?"
        recheck_blocked_tasks; echo "blocked rc=$?"
        reconcile_stale_active; echo "stale rc=$?"
    """)
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_path_dirs=[shims])
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == "", result.stderr
    assert result.stdout == (
        "pending rc=1\n"
        "LOG: re-checking WAITING tasks for satisfied prerequisites...\n"
        "LOG: no WAITING tasks to re-check\n"
        "waiting rc=0\n"
        "LOG: re-checking BLOCKED tasks for cleared blockers...\n"
        "LOG: no BLOCKED tasks to re-check\n"
        "blocked rc=0\n"
        "stale rc=0\n"
    )
    assert record.read_text() == "", f"python3 was started: {record.read_text()}"
    # The shim records a scan that does reach Python: one open entry restores both calls per scan.
    queue.write_text(_LEGEND + f"- [W] {_OPEN_ID}\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert len(record.read_text().splitlines()) == 8, record.read_text()
