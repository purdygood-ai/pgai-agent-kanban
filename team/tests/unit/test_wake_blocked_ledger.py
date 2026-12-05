"""
test_wake_blocked_ledger.py
============================
Unit tests for team/scripts/lib/wake_blocked_ledger.sh — the thin bash
adapter over pgai_agent_kanban.metrics.blocked_ledger that the wake path's
HALT-skip sites in wake_common.sh call.

These tests source the real library files (project_paths.sh, projects.sh,
discovery.sh, wake_blocked_ledger.sh) against a synthetic kanban root and
call pgai_stamp_halt_boundary / pgai_stamp_fleet_halt_boundary directly,
exactly as wake_common.sh's own HALT checks do -- see
docs/test-authoring-guidelines.md ("the test must invoke that script").
log() is a real capturing function (echoes a tagged line to stdout), not a
no-op stub -- the tests that claim "silent" assert the tag never appears
in stdout, and the genuine-failure test asserts it appears exactly once.

Coverage:
  - A block-start then a matching block-end for a project with an active
    RC round-trips through the real ledger file.
  - Calling "start" a second time before the matching "end" is a silent
    no-op (the ledger's own duplicate-open refusal, swallowed, producing
    no wake-log output) -- this is what makes "first cycle it appears"
    hold without a second state machine in the adapter.
  - Calling "end" with no open interval is likewise a silent no-op,
    producing no wake-log output -- what makes "first cycle it's gone"
    hold the same way. Stamping another project than the ambient one, that
    no-op is recorded in no project's refusal ledger.
  - A HALT seen while a project's Active RC is "none" is recorded under
    the ledger's no-RC version, and closed there.
  - pgai_stamp_fleet_halt_boundary fans out to every project in
    projects_cfg_list, with or without an active RC.
  - The block-start carries the cause from the sentinel-writes log (chain
    with no operator record, operator with an op=promote record; the
    fleet-scoped HALT always operator) and the HALT file's own "error:" key
    as reason_code, or the source's fixed label when it has none.
  - The block-end is class any with reason_code halt_cleared; one that
    unhalt already closed (class human) gets no second line.
  - A HALT that spans an RC opening or closing has every interval closed
    by one end attempt, the RC interval's own timestamps unchanged.
  - An end attempt for a project whose ledger never names the source makes
    no ledger CLI call at all.
  - An end attempt whose ledger is absent, never names the source, or last
    recorded an end for it starts no python3 at all (a recording shim on
    PATH): the Active RC is not read. One whose last record is a start
    still closes it.
  - A start under a HALT the ledger already records -- per project or
    fleet-wide -- makes no ledger CLI call at all (no Python start).
  - One HALT, one interval: a HALT that outlives its RC opens nothing under
    the no-RC version, and one end closes every open block of the source
    whatever its version, the Active RC and Last Released notwithstanding.
  - A HALT written by overwatch_write_repair_halt records reason_code
    overwatch_repair, and ``reliability.py show`` reports neither streak's
    last block as its interval.
  - Real ``scripts/wake/claude.sh`` firings in a two-project sandbox: under
    a root HALT present before the firing, one firing opens exactly one
    halt:global block per project, exits 0 and dispatches no model; a
    second adds nothing; the first after the HALT is removed closes one
    per project. With no HALT a firing runs its chain and writes no ledger
    line, and a HALT created after it is stamped by the next firing.
  - Real ``scripts/wake-batch.sh`` firings with one project under its own
    HALT: the first firing's batch stamps the ledger and writes the halt
    marker; the next four start no batch, write no batch log file and run
    no program for it -- its project.cfg, queues and requirements
    unreadable -- while the other project dispatches every firing, and the
    ledger is unchanged. A release-state.md change starts the batch once
    more, which stamps the new RC; removing the HALT closes every interval
    on the next firing and removes the marker. With [wake]
    idle_full_pass_minutes = 0 set after a marker was written, every firing
    starts the batch and no marker remains.
  - An unwritable metrics directory never raises out of the bash function
    -- the caller (a wake cycle) keeps its own exit code -- and, unlike
    the designed no-ops above, this genuine write failure still produces
    exactly one wake-log line naming the project and the source.

All tests use tmp_path via the shared run_bash harness; no live filesystem
paths, no bare /tmp. Function names describe behaviour under test, never
bug/task IDs (roles/TESTER.md "Test Authoring Guidelines", Anti-pattern 6).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pgai_agent_kanban.lib.sentinel_provenance import FIELDS, log_path
from pgai_agent_kanban.metrics.blocked_ledger import NO_RC_VERSION, block_intervals
from tests.fixtures.claude_provider_stub import call_count, install_claude_provider_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_TEAM_DIR = Path(__file__).resolve().parents[2]

# log() writes a tagged line to stdout (rather than discarding, as a stub
# would) so a test can observe exactly what the wake log would have shown --
# the "silent no-op" tests below assert this tag never appears, and the
# unwritable-directory test asserts it appears exactly once. The tag keeps
# an assertion from accidentally matching unrelated stdout (there is none
# today, since the ledger CLI's own stdout is redirected to /dev/null by
# the adapter, but the tag makes that independent of that redirection).
_LOG_TAG = "WAKE-LOG:"

# An f-string that is later ``.format(kanban_root=...)``-ed: braces meant for
# .format are doubled once, the shell braces of log() are doubled twice.
_LIB_SOURCE_PREAMBLE = f"""
set -euo pipefail
export KANBAN_ROOT="{{kanban_root}}"
export TEAM_ROOT="{{kanban_root}}"
source scripts/lib/project_paths.sh
source scripts/lib/projects.sh
source scripts/lib/discovery.sh
source scripts/lib/pp_run_ops.sh
log() {{{{ echo "{_LOG_TAG} $*"; }}}}
source scripts/lib/wake_blocked_ledger.sh
"""


def _write_release_state(project_dir: Path, active_rc: str = "none", last_released: str | None = None) -> None:
    project_dir.mkdir(parents=True, exist_ok=True)
    last = f"\n## Last Released\n{last_released}\n" if last_released is not None else ""
    (project_dir / "release-state.md").write_text(
        "# Release State\n\n"
        "## Active RC\n"
        f"{active_rc}\n\n"
        "## RC Opened At\n"
        "2026-09-18T00:00:00+00:00\n\n"
        "## RC Opened By Task\n"
        "none\n" + last,
        encoding="utf-8",
    )


def _write_projects_cfg(kanban_root: Path, project_names: list[str]) -> None:
    lines = []
    for i, name in enumerate(project_names, start=1):
        lines.append(f"[project:{name}]\npriority={i}\n\n")
    (kanban_root / "projects.cfg").write_text("".join(lines), encoding="utf-8")


def _ledger_lines(kanban_root: Path, project: str) -> list[dict]:
    ledger_path = kanban_root / "projects" / project / "metrics" / "blocked-intervals.jsonl"
    if not ledger_path.is_file():
        return []
    text = ledger_path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _make_root(tmp_path: Path, projects: dict[str, str]) -> Path:
    """Build a synthetic kanban root. *projects* maps name -> active_rc."""
    root = tmp_path / "kanban"
    for name, active_rc in projects.items():
        _write_release_state(root / "projects" / name, active_rc=active_rc)
    _write_projects_cfg(root, list(projects.keys()))
    return root


# ---------------------------------------------------------------------------
# pgai_stamp_halt_boundary -- single project
# ---------------------------------------------------------------------------


def test_start_then_end_round_trips_through_the_real_ledger(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        'pgai_stamp_halt_boundary demo "halt:project" start\n' 'pgai_stamp_halt_boundary demo "halt:project" end\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr

    records = _ledger_lines(root, "demo")
    assert [r["kind"] for r in records] == ["block-start", "block-end"]
    assert all(r["version"] == "v1.2.3" for r in records)
    assert all(r["source"] == "halt:project" for r in records)


def test_repeated_start_before_matching_end_is_a_silent_no_op(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        'pgai_stamp_halt_boundary demo "halt:project" start\n'
        'pgai_stamp_halt_boundary demo "halt:project" start\n'
        'pgai_stamp_halt_boundary demo "halt:project" start\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr

    records = _ledger_lines(root, "demo")
    # Exactly one block-start recorded, no matter how many wake cycles
    # observe the HALT still present.
    assert [r["kind"] for r in records] == ["block-start"]
    # The second and third attempts found the boundary already in the
    # state they asked for (already blocked) -- the designed steady
    # state, which must produce no wake-log output at all.
    assert _LOG_TAG not in result.stdout, result.stdout


def test_end_with_no_open_interval_is_a_silent_no_op(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        'pgai_stamp_halt_boundary demo "halt:project" end\n' 'pgai_stamp_halt_boundary demo "halt:project" end\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert _ledger_lines(root, "demo") == []
    # Both attempts found no open interval to close -- also the designed
    # steady state (an ordinary wake cycle with no HALT to close out), and
    # likewise must produce no wake-log output at all.
    assert _LOG_TAG not in result.stdout, result.stdout


def test_no_op_end_for_another_project_reaches_no_refusal_ledger(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"alpha": "v2.48.1", "beta": "v0.30.8"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + ('pgai_stamp_halt_boundary beta "halt:project" end\n')
    result = run_bash(
        tmp_path,
        script,
        extra_env={"PGAI_PROJECT_NAME": "alpha", "PGAI_AGENT_KANBAN_ROOT_PATH": str(root)},
    )
    assert result.returncode == 0, result.stderr
    assert _LOG_TAG not in result.stdout, result.stdout
    for project in ("alpha", "beta"):
        assert not (root / "projects" / project / "refusal-ledger.md").exists(), project


def test_active_rc_none_records_the_halt_under_the_no_rc_version(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "none"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        'pgai_stamp_halt_boundary demo "halt:project" start\n' 'pgai_stamp_halt_boundary demo "halt:project" end\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr
    records = _ledger_lines(root, "demo")
    assert [r["kind"] for r in records] == ["block-start", "block-end"]
    assert all(r["version"] == NO_RC_VERSION for r in records)
    assert _LOG_TAG not in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# pgai_stamp_fleet_halt_boundary -- fleet fan-out
# ---------------------------------------------------------------------------


def test_fleet_boundary_stamps_every_project_with_or_without_an_active_rc(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"has-rc": "v2.0.0", "between-rcs": "none"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + ('pgai_stamp_fleet_halt_boundary "halt:global" start\n')
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr

    has_rc_records = _ledger_lines(root, "has-rc")
    assert [r["kind"] for r in has_rc_records] == ["block-start"]
    assert has_rc_records[0]["source"] == "halt:global"
    assert has_rc_records[0]["version"] == "v2.0.0"
    between_records = _ledger_lines(root, "between-rcs")
    assert [(r["kind"], r["version"]) for r in between_records] == [("block-start", NO_RC_VERSION)]


def test_fleet_boundary_pairs_start_and_end_across_two_calls(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"has-rc": "v2.0.0"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        'pgai_stamp_fleet_halt_boundary "halt:global" start\n' 'pgai_stamp_fleet_halt_boundary "halt:global" end\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr
    records = _ledger_lines(root, "has-rc")
    assert [r["kind"] for r in records] == ["block-start", "block-end"]


# ---------------------------------------------------------------------------
# Best-effort: an unwritable metrics directory never raises
# ---------------------------------------------------------------------------


def test_unwritable_metrics_directory_never_breaks_the_caller(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v3.0.0"})
    metrics_dir = root / "projects" / "demo" / "metrics"
    metrics_dir.mkdir(parents=True)
    metrics_dir.chmod(0o000)
    try:
        script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
            'pgai_stamp_halt_boundary demo "halt:project" start\n' 'echo "CALLER_STILL_RUNNING"\n'
        )
        result = run_bash(tmp_path, script)
        # The adapter itself never aborts the caller: the script's own
        # exit code and its trailing echo both survive the failed stamp.
        assert result.returncode == 0, result.stderr
        assert "CALLER_STILL_RUNNING" in result.stdout
        # Unlike the designed no-op above, this is a genuine write failure
        # (an unwritable directory, not the boundary already being in the
        # requested state) -- it must still speak: exactly one wake-log
        # line, naming both the project and the source.
        log_lines = [line for line in result.stdout.splitlines() if _LOG_TAG in line]
        assert len(log_lines) == 1, result.stdout
        assert "demo" in log_lines[0]
        assert "halt:project" in log_lines[0]
    finally:
        metrics_dir.chmod(0o755)


# ---------------------------------------------------------------------------
# Cause, reason_code and class on each interval
# ---------------------------------------------------------------------------

# CM's HALT file shape (release_preflight.sh write_halt_file): every line of
# the dual-channel block is comment-prefixed.
_CM_HALT_TEXT = (
    "# HALT created by CM at 2026-10-18T10:00:00Z\n"
    "# error:   release.example-key\n"
    "# message: an example release trigger stopped the chain\n"
    "# remedy:  cat example\n"
    "# Resolution: Operator review required. See CM task status.md for full reason.\n"
)


def _sentinel_record(halt: Path, op: str, epoch: int = 1791500000) -> str:
    """One sentinel-writes log line, in the writer's own field order; its
    sha256 is the HALT's digest as it is now, as the writer records it."""
    import hashlib

    digest = hashlib.sha256(halt.read_bytes()).hexdigest() if halt.exists() else "absent"
    values = {
        "time": "2026-10-08T22:53:20+00:00",
        "epoch": str(epoch),
        "op": op,
        "path": str(halt),
        "sha256": digest,
        "entry": "python3 -m pgai_agent_kanban.ops " + op,
        "pid": "4242",
        "ppid": "4240",
        "parent": "bash halt-after.sh",
        "user": "op",
        "test": "-",
    }
    return "\t".join(f"{name}={values[name]}" for name in FIELDS) + "\n"


def _start_project_halt(tmp_path: Path, root: Path, project: str = "demo"):
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        f'pgai_stamp_halt_boundary {project} "halt:project" start\n'
    )
    return run_bash(tmp_path, script)


@pytest.mark.parametrize(
    "halt_text",
    [_CM_HALT_TEXT, "error: release.example-key\n"],
    ids=["cm-comment-prefixed", "bare-key"],
)
def test_chain_project_halt_records_cause_chain_and_its_error_key(tmp_path: Path, halt_text: str) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    halt = root / "projects" / "demo" / "HALT"
    halt.write_text(halt_text, encoding="utf-8")
    # A sentinel-writes log with a record for another path only: nothing
    # names this HALT, so the chain raised it.
    other = root / "projects" / "demo" / "HALT-AFTER"
    log = log_path(root)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(_sentinel_record(other, "halt_after"), encoding="utf-8")

    result = _start_project_halt(tmp_path, root)
    assert result.returncode == 0, result.stderr

    records = _ledger_lines(root, "demo")
    assert len(records) == 1, records
    assert records[0]["kind"] == "block-start"
    assert records[0]["cause"] == "chain"
    assert records[0]["reason_code"] == "release.example-key"
    assert records[0]["version"] == "v1.2.3"
    assert _LOG_TAG not in result.stdout, result.stdout


def test_promoted_project_halt_records_cause_operator(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    halt = root / "projects" / "demo" / "HALT"
    halt.write_text(_CM_HALT_TEXT, encoding="utf-8")
    log = log_path(root)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(_sentinel_record(halt, "promote"), encoding="utf-8")

    result = _start_project_halt(tmp_path, root)
    assert result.returncode == 0, result.stderr

    records = _ledger_lines(root, "demo")
    assert [(r["kind"], r["cause"], r["reason_code"]) for r in records] == [
        ("block-start", "operator", "release.example-key")
    ]


def test_project_halt_without_an_error_key_records_the_source_label(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    (root / "projects" / "demo" / "HALT").write_text("# operator full-stop for a hand patch\n", encoding="utf-8")

    result = _start_project_halt(tmp_path, root)
    assert result.returncode == 0, result.stderr

    records = _ledger_lines(root, "demo")
    assert records[0]["reason_code"] == "halt_project"
    assert records[0]["cause"] == "chain"


def test_global_halt_records_cause_operator_for_every_project(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"alpha": "v2.0.0", "beta": "none"})
    (root / "HALT").write_text("# operator stopping every project\n", encoding="utf-8")
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + ('pgai_stamp_fleet_halt_boundary "halt:global" start\n')
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr

    for project, version in (("alpha", "v2.0.0"), ("beta", NO_RC_VERSION)):
        records = _ledger_lines(root, project)
        assert [(r["kind"], r["source"], r["version"], r["cause"], r["reason_code"]) for r in records] == [
            ("block-start", "halt:global", version, "operator", "halt_global")
        ], project


def test_end_records_class_any_and_halt_cleared(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        'pgai_stamp_halt_boundary demo "halt:project" start\n' 'pgai_stamp_halt_boundary demo "halt:project" end\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr

    end = _ledger_lines(root, "demo")[-1]
    assert (end["kind"], end["class"], end["reason_code"]) == ("block-end", "any", "halt_cleared")
    (block,) = block_intervals(str(root / "projects" / "demo" / "metrics" / "blocked-intervals.jsonl"))
    assert block["class"] == "any" and block["cause"] == "chain" and block["end"] is not None


def test_end_after_unhalt_closed_the_block_adds_nothing(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    ledger = root / "projects" / "demo" / "metrics" / "blocked-intervals.jsonl"
    ledger.parent.mkdir(parents=True)
    # What unhalt leaves: the chain HALT's block closed, class human.
    ledger.write_text(
        json.dumps(
            {
                "cause": "chain",
                "kind": "block-start",
                "source": "halt:project",
                "timestamp": "2026-10-18T10:00:00+00:00",
                "version": "v1.2.3",
            },
            sort_keys=True,
        )
        + "\n"
        + json.dumps(
            {
                "class": "human",
                "kind": "block-end",
                "reason_code": "unhalt",
                "source": "halt:project",
                "timestamp": "2026-10-18T11:00:00+00:00",
                "version": "v1.2.3",
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    before = ledger.read_text(encoding="utf-8")
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + ('pgai_stamp_halt_boundary demo "halt:project" end\n')
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert ledger.read_text(encoding="utf-8") == before
    assert _LOG_TAG not in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# A HALT that spans an RC opening or closing
# ---------------------------------------------------------------------------


def test_halt_spanning_an_rc_opening_closes_both_intervals(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "none"})
    project_dir = root / "projects" / "demo"
    preamble = _LIB_SOURCE_PREAMBLE.format(kanban_root=root)
    first = run_bash(tmp_path, preamble + 'pgai_stamp_halt_boundary demo "halt:project" start\n')
    assert first.returncode == 0, first.stderr
    _write_release_state(project_dir, active_rc="v1.3.0")
    second = run_bash(
        tmp_path,
        preamble
        + 'pgai_stamp_halt_boundary demo "halt:project" start\n'
        + 'pgai_stamp_halt_boundary demo "halt:project" end\n',
    )
    assert second.returncode == 0, second.stderr

    records = _ledger_lines(root, "demo")
    assert [(r["kind"], r["version"]) for r in records] == [
        ("block-start", NO_RC_VERSION),
        ("block-start", "v1.3.0"),
        ("block-end", "v1.3.0"),
        ("block-end", NO_RC_VERSION),
    ]
    # The RC's own interval opens on the first cycle the RC is seen and
    # closes on the cycle the HALT is gone, as it always has.
    assert records[1]["timestamp"] <= records[2]["timestamp"]
    blocks = block_intervals(str(project_dir / "metrics" / "blocked-intervals.jsonl"))
    assert all(b["end"] is not None for b in blocks)
    assert _LOG_TAG not in second.stdout, second.stdout


def test_halt_spanning_an_rc_closing_closes_the_released_rc_interval(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.3.0"})
    project_dir = root / "projects" / "demo"
    preamble = _LIB_SOURCE_PREAMBLE.format(kanban_root=root)
    first = run_bash(tmp_path, preamble + 'pgai_stamp_halt_boundary demo "halt:project" start\n')
    assert first.returncode == 0, first.stderr
    _write_release_state(project_dir, active_rc="none", last_released="v1.3.0")
    second = run_bash(tmp_path, preamble + 'pgai_stamp_halt_boundary demo "halt:project" end\n')
    assert second.returncode == 0, second.stderr

    records = _ledger_lines(root, "demo")
    assert [(r["kind"], r["version"]) for r in records] == [("block-start", "v1.3.0"), ("block-end", "v1.3.0")]
    assert _LOG_TAG not in second.stdout, second.stdout


def test_end_for_a_project_with_no_halt_history_makes_no_ledger_call(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3", "idle": "none"})
    ledger = root / "projects" / "demo" / "metrics" / "blocked-intervals.jsonl"
    ledger.parent.mkdir(parents=True)
    # A ledger holding only a task block: it never names halt:project.
    ledger.write_text(
        json.dumps(
            {
                "kind": "block-start",
                "source": "task:EXAMPLE-1",
                "timestamp": "2026-10-18T10:00:00+00:00",
                "version": "v1.2.3",
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        "eval \"$(declare -f pp_run_ops | sed '1s/^pp_run_ops/_real_pp_run_ops/')\"\n"
        'pp_run_ops() { echo "PP_RUN_OPS_CALLED $*"; _real_pp_run_ops "$@"; }\n'
        'pgai_stamp_halt_boundary demo "halt:project" end\n'
        'pgai_stamp_halt_boundary idle "halt:project" end\n'
        'pgai_stamp_fleet_halt_boundary "halt:global" end\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert "PP_RUN_OPS_CALLED" not in result.stdout, result.stdout
    assert not (root / "projects" / "idle" / "metrics").exists()


def _python3_recording_shim(tmp_path: Path) -> tuple[Path, Path]:
    """A python3 on PATH that appends its argv to a record file, then runs the real interpreter."""
    shim_dir = tmp_path / "python3-shim"
    shim_dir.mkdir()
    record = tmp_path / "python3.calls"
    shim = shim_dir / "python3"
    shim.write_text(f'#!/bin/bash\nprintf \'%s\\n\' "$*" >> \'{record}\'\nexec \'{sys.executable}\' "$@"\n')
    shim.chmod(0o755)
    return shim_dir, record


_END_TEST_TS = "2026-10-18T10:00:00+00:00"


@pytest.mark.parametrize(
    "records",
    [
        None,
        [{"kind": "block-start", "source": "task:EXAMPLE-1", "version": "v1.2.3"}],
        [
            {"kind": "block-start", "source": "halt:project", "version": "no-rc"},
            {"kind": "block-end", "source": "halt:project", "version": "no-rc"},
        ],
    ],
    ids=["no-ledger", "source-never-named", "last-record-an-end"],
)
def test_end_with_nothing_open_starts_no_python_and_reads_no_active_rc(
    tmp_path: Path, records: list[dict] | None
) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    ledger = root / "projects" / "demo" / "metrics" / "blocked-intervals.jsonl"
    if records is not None:
        ledger.parent.mkdir(parents=True)
        ledger.write_text(
            "".join(json.dumps({**r, "timestamp": _END_TEST_TS}, sort_keys=True) + "\n" for r in records),
            encoding="utf-8",
        )
    before = ledger.read_bytes() if records is not None else None
    shim_dir, record = _python3_recording_shim(tmp_path)
    script = _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + (
        f'export PATH="{shim_dir}:$PATH"\n'
        'pgai_stamp_halt_boundary demo "halt:project" end\n'
        'pgai_stamp_fleet_halt_boundary "halt:global" end\n'
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert not record.exists(), f"python3 was started: {record.read_text()}"
    assert _LOG_TAG not in result.stdout, result.stdout
    assert (ledger.read_bytes() if ledger.exists() else None) == before

    # The same end with the source's last record a start does reach Python and closes it.
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(
        json.dumps(
            {"kind": "block-start", "source": "halt:project", "timestamp": _END_TEST_TS, "version": "v1.2.3"},
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert record.exists() and "release-state.md" in record.read_text(), "the Active RC is read for a real close"
    assert [(r["kind"], r["source"], r["version"]) for r in _ledger_lines(root, "demo")] == [
        ("block-start", "halt:project", "v1.2.3"),
        ("block-end", "halt:project", "v1.2.3"),
    ]


# ---------------------------------------------------------------------------
# Cheap steady state: an already-recorded HALT starts no Python
# ---------------------------------------------------------------------------

# Wraps pp_run_ops so every ledger CLI (or cause-helper) call appends one
# line to {calls} before running for real. A file, not stdout: the adapter
# captures or discards the output of every call it makes.
_RECORD_PP_RUN_OPS = (
    "eval \"$(declare -f pp_run_ops | sed '1s/^pp_run_ops/_real_pp_run_ops/')\"\n"
    'pp_run_ops() {{ echo "$*" >> "{calls}"; _real_pp_run_ops "$@"; }}\n'
)


def test_start_under_an_already_recorded_halt_makes_no_ledger_call(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"alpha": "v2.0.0", "beta": "none"})
    (root / "HALT").write_text("# operator stopping every project\n", encoding="utf-8")
    (root / "projects" / "alpha" / "HALT").write_text("# operator full-stop\n", encoding="utf-8")
    preamble = _LIB_SOURCE_PREAMBLE.format(kanban_root=root)
    stamps = 'pgai_stamp_fleet_halt_boundary "halt:global" start\npgai_stamp_halt_boundary alpha "halt:project" start\n'
    first_calls = tmp_path / "first-calls.txt"
    first = run_bash(tmp_path, preamble + _RECORD_PP_RUN_OPS.format(calls=first_calls) + stamps)
    assert first.returncode == 0, first.stderr
    # The first firing under the HALT does call the ledger CLI.
    assert "metrics.blocked_ledger start" in first_calls.read_text(encoding="utf-8")
    before = {p: _ledger_lines(root, p) for p in ("alpha", "beta")}

    calls = tmp_path / "again-calls.txt"
    again = run_bash(tmp_path, preamble + _RECORD_PP_RUN_OPS.format(calls=calls) + stamps)

    assert again.returncode == 0, again.stderr
    assert not calls.exists(), calls.read_text(encoding="utf-8")
    assert {p: _ledger_lines(root, p) for p in ("alpha", "beta")} == before
    assert [r["source"] for r in before["alpha"]] == ["halt:global", "halt:project"]
    assert [r["source"] for r in before["beta"]] == ["halt:global"]


# ---------------------------------------------------------------------------
# One HALT, one interval, whatever the version
# ---------------------------------------------------------------------------


def test_halt_outliving_its_rc_stays_one_interval_and_the_end_closes_it(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.0"})
    project_dir = root / "projects" / "demo"
    _write_release_state(project_dir, active_rc="v1.2.0", last_released="v1.1.0")
    halt = project_dir / "HALT"
    halt.write_text("# operator full-stop\n", encoding="utf-8")
    preamble = _LIB_SOURCE_PREAMBLE.format(kanban_root=root)
    start = preamble + 'pgai_stamp_halt_boundary demo "halt:project" start\n'

    assert run_bash(tmp_path, start).returncode == 0
    _write_release_state(project_dir, active_rc="none", last_released="v1.1.0")
    second = run_bash(tmp_path, start)
    assert second.returncode == 0, second.stderr
    assert [(r["kind"], r["version"]) for r in _ledger_lines(root, "demo")] == [("block-start", "v1.2.0")]
    assert _LOG_TAG not in second.stdout, second.stdout

    halt.unlink()
    ended = run_bash(tmp_path, preamble + 'pgai_stamp_halt_boundary demo "halt:project" end\n')

    assert ended.returncode == 0, ended.stderr
    blocks = block_intervals(str(project_dir / "metrics" / "blocked-intervals.jsonl"))
    assert [(b["version"], b["end"] is not None) for b in blocks] == [("v1.2.0", True)]


def test_end_closes_every_open_block_of_the_source_whatever_its_version(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "none"})
    project_dir = root / "projects" / "demo"
    _write_release_state(project_dir, active_rc="v1.1.0", last_released="v0.9.0")
    ledger = project_dir / "metrics" / "blocked-intervals.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        "".join(
            json.dumps(
                {"kind": "block-start", "source": "halt:project", "timestamp": ts, "version": version},
                sort_keys=True,
            )
            + "\n"
            for version, ts in (("v1.0.0", "2026-10-18T10:00:00+00:00"), (NO_RC_VERSION, "2026-10-18T11:00:00+00:00"))
        ),
        encoding="utf-8",
    )

    result = run_bash(
        tmp_path, _LIB_SOURCE_PREAMBLE.format(kanban_root=root) + 'pgai_stamp_halt_boundary demo "halt:project" end\n'
    )

    assert result.returncode == 0, result.stderr
    ends = [r for r in _ledger_lines(root, "demo") if r["kind"] == "block-end"]
    assert sorted(r["version"] for r in ends) == sorted(["v1.0.0", NO_RC_VERSION])
    assert all((r["class"], r["reason_code"]) == ("any", "halt_cleared") for r in ends)
    assert all(b["end"] is not None for b in block_intervals(str(ledger)))
    assert _LOG_TAG not in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# An OVERWATCH repair HALT
# ---------------------------------------------------------------------------


def test_repair_halt_records_its_own_reason_and_stays_out_of_the_streaks(tmp_path: Path) -> None:
    root = _make_root(tmp_path, {"demo": "v1.2.3"})
    halt = root / "projects" / "demo" / "HALT"
    written = run_bash(
        tmp_path,
        f'set -euo pipefail\nsource scripts/lib/overwatch_protocol.sh\noverwatch_write_repair_halt "{halt}" fix_stale_lock\n',
    )
    assert written.returncode == 0, written.stderr
    preamble = _LIB_SOURCE_PREAMBLE.format(kanban_root=root)
    started = run_bash(tmp_path, preamble + 'pgai_stamp_halt_boundary demo "halt:project" start\n')
    assert started.returncode == 0, started.stderr
    halt.unlink()
    ended = run_bash(tmp_path, preamble + 'pgai_stamp_halt_boundary demo "halt:project" end\n')
    assert ended.returncode == 0, ended.stderr

    (block,) = block_intervals(str(root / "projects" / "demo" / "metrics" / "blocked-intervals.jsonl"))
    assert (block["reason_code"], block["cause"], block["end"] is not None) == ("overwatch_repair", "chain", True)

    shown = subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.metrics.reliability", "show", "--project", "demo"]
        + ["--kanban-root", str(root)],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(_TEAM_DIR)}),
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert shown.returncode == 0, shown.stderr
    document = json.loads(shown.stdout)
    for streak in ("hands_off", "clean"):
        assert document[streak]["last_block"] is None, document[streak]


# ---------------------------------------------------------------------------
# Real wake firings in a two-project sandbox
# ---------------------------------------------------------------------------

_FIRING_PROJECTS = {"alpha": "v2.0.0", "beta": "none"}
_FIRING_MIRRORED_DIRS = ("scripts", "pgai_agent_kanban", "workflows", "pm-agent", "config")
_FIRING_AGENTS = ("pm", "coder", "writer", "tester", "cm", "overwatch")
_FIRING_TIMEOUT_S = 240


class _FiringSandbox:
    """A throwaway kanban root with two document-workflow projects, each
    with one BACKLOG writer task, and the PATH-shadowing provider stub."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban"
        self.control_dir = tmp_path / "stub-control"
        self.bin_dir = tmp_path / "stub-bin"
        scratch = tmp_path / "scratch"
        scratch.mkdir(parents=True)
        (self.root / "logs").mkdir(parents=True)
        (self.root / "locks").mkdir(parents=True)
        (self.root / "kanban.cfg").write_text(
            f"[paths]\ntmp_root = {scratch}\ntmp_subdir = pgai_kanban_tmp\n\n"
            "[chain]\npm_mode = manual\n\n[wake]\nmax_tasks_per_wake = 3\n",
            encoding="utf-8",
        )
        _write_projects_cfg(self.root, list(_FIRING_PROJECTS))
        for name, active_rc in _FIRING_PROJECTS.items():
            project = self.root / "projects" / name
            _write_release_state(project, active_rc=active_rc)
            (project / "project.cfg").write_text(
                f"[project]\nproject_name = {name}\nworkflow_type = document\n", encoding="utf-8"
            )
            queues = project / "tasks" / "queues"
            queues.mkdir(parents=True)
            for agent in _FIRING_AGENTS:
                (queues / f"{agent}_backlog.md").write_text(f"# {agent} backlog\n\n", encoding="utf-8")
            self._add_writer_task(project, f"WRITER-20260101-001-{name}-task")
        for name in _FIRING_MIRRORED_DIRS:
            shutil.copytree(_TEAM_DIR / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        install_claude_provider_stub(self.bin_dir, self.control_dir)

    @staticmethod
    def _add_writer_task(project: Path, task_id: str) -> None:
        task_dir = project / "tasks" / task_id
        task_dir.mkdir(parents=True)
        (task_dir / "README.md").write_text(
            f"# Task: {task_id}\n\n## Task ID\n{task_id}\n\n## Role\nWRITER\n\n## Workflow Type\ndocument\n\n"
            "## Git Repo\nnone\n\n## Working Directory\nnone\n\n## Source Branch\nnone\n\n## Prerequisites\nnone\n",
            encoding="utf-8",
        )
        (task_dir / "status.md").write_text(
            f"# Status\n\n## Task\n{task_id}\n\n## State\nBACKLOG\n\n## Summary\nnone\n\n"
            "## Blockers\nnone\n\n## Needs Human\nno\n",
            encoding="utf-8",
        )
        with (project / "tasks" / "queues" / "writer_backlog.md").open("a", encoding="utf-8") as handle:
            handle.write(f"- [ ] {task_id} — fixture task\n")

    def ledger(self, project: str) -> list[dict]:
        return _ledger_lines(self.root, project)

    def wake(self, agent: str = "writer") -> subprocess.CompletedProcess:
        """One real wake firing for *agent* against this root."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path / "home",
            extra_path_dirs=[self.bin_dir, Path(sys.executable).parent],
            extra_env={
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "scratch"),
                "PAUSE_BETWEEN_TASKS": "0",
            },
        )
        (self.tmp_path / "home").mkdir(exist_ok=True)
        cwd = self.tmp_path / "foreign_cwd"
        cwd.mkdir(exist_ok=True)
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "wake" / "claude.sh"), f"--agent={agent}"],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=_FIRING_TIMEOUT_S,
        )


# Programs a batch for the halted project would start; each shim records the
# batch scope it ran under (PGAI_WAKE_BATCH_PROJECT, "-" outside a batch).
_RECORDED_PROGRAMS = ("python3", "grep", "sed", "awk", "date", "mkdir", "touch", "rm", "mv", "cat", "flock", "git")


def _write_scope_shims(shim_dir: Path, record: Path) -> None:
    shim_dir.mkdir(parents=True, exist_ok=True)
    for name in _RECORDED_PROGRAMS:
        real = sys.executable if name == "python3" else shutil.which(name, path="/usr/bin:/bin")
        if real is None:
            continue
        shim = shim_dir / name
        shim.write_text(
            "#!/bin/bash\n"
            f'printf \'%s %s\\n\' "${{PGAI_WAKE_BATCH_PROJECT:--}}" "${{0##*/}}" >> {record}\n'
            f'exec {real} "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)


def _batch_logs(box: "_FiringSandbox", project: str) -> dict[str, int]:
    agents = box.root / "logs" / "agents"
    return {p.name: p.stat().st_size for p in agents.glob(f"*-batch-*-{project}.log")} if agents.is_dir() else {}


def _batch_firing(box: "_FiringSandbox", agent: str = "writer", record: Path | None = None) -> subprocess.CompletedProcess:
    """One real wake-batch.sh firing for *agent*; with *record*, the
    programs in _RECORDED_PROGRAMS are recorded there with their batch scope."""
    env = build_scrubbed_env(
        home_dir=box.tmp_path / "home",
        extra_path_dirs=[box.bin_dir, Path(sys.executable).parent],
        extra_env={
            "KANBAN_ROOT": str(box.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(box.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(box.tmp_path / "scratch"),
            "PAUSE_BETWEEN_TASKS": "0",
        },
    )
    for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME"):
        env.pop(name, None)
    if record is not None:
        shims = box.tmp_path / "scope-shims"
        _write_scope_shims(shims, record)
        env["PATH"] = f"{shims}:{env['PATH']}"
    (box.tmp_path / "home").mkdir(exist_ok=True)
    cwd = box.tmp_path / "foreign_cwd"
    cwd.mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", str(box.root / "scripts" / "wake-batch.sh"), f"--agent={agent}"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=_FIRING_TIMEOUT_S,
    )


def _firing_output(result: subprocess.CompletedProcess) -> str:
    return f"exit={result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def test_firing_under_a_global_halt_opens_one_interval_per_project_and_the_next_clear_firing_closes_it(
    tmp_path: Path,
) -> None:
    box = _FiringSandbox(tmp_path)
    halt = box.root / "HALT"
    halt.write_text("# operator stopping every project\n", encoding="utf-8")

    first = box.wake()
    assert first.returncode == 0, _firing_output(first)
    assert "HALT flag detected" in first.stderr, _firing_output(first)
    assert call_count(box.control_dir) == 0
    for project, version in (("alpha", "v2.0.0"), ("beta", NO_RC_VERSION)):
        assert [(r["kind"], r["source"], r["version"]) for r in box.ledger(project)] == [
            ("block-start", "halt:global", version)
        ], project
    opened = {p: box.ledger(p) for p in _FIRING_PROJECTS}

    second = box.wake()
    assert second.returncode == 0, _firing_output(second)
    assert call_count(box.control_dir) == 0
    assert {p: box.ledger(p) for p in _FIRING_PROJECTS} == opened

    halt.unlink()
    cleared = box.wake()
    assert cleared.returncode == 0, _firing_output(cleared)
    for project in _FIRING_PROJECTS:
        assert [(r["kind"], r["source"]) for r in box.ledger(project)] == [
            ("block-start", "halt:global"),
            ("block-end", "halt:global"),
        ], project


def test_firing_with_no_halt_writes_no_ledger_line_and_a_halt_created_after_it_is_stamped_next(
    tmp_path: Path,
) -> None:
    box = _FiringSandbox(tmp_path)

    clear = box.wake()
    assert clear.returncode == 0, _firing_output(clear)
    # The chain ran: both projects' writer tasks were dispatched.
    assert call_count(box.control_dir) == 2, _firing_output(clear)
    for project in _FIRING_PROJECTS:
        assert box.ledger(project) == [], project
        assert not (box.root / "projects" / project / "metrics" / "blocked-intervals.jsonl").exists()

    # A global HALT created after that batch's own checks ran.
    (box.root / "HALT").write_text("# operator stopping every project\n", encoding="utf-8")
    halted = box.wake()
    assert halted.returncode == 0, _firing_output(halted)
    assert call_count(box.control_dir) == 2
    for project in _FIRING_PROJECTS:
        assert [(r["kind"], r["source"]) for r in box.ledger(project)] == [("block-start", "halt:global")], project


def _halt_marker(box: _FiringSandbox, project: str, agent: str = "writer") -> Path:
    return box.root / "locks" / f"wake-halt-{agent}-{project}.stamp"


def test_a_project_halt_costs_one_batch_per_change_and_the_ledger_keeps_its_lines(tmp_path: Path) -> None:
    box = _FiringSandbox(tmp_path)
    alpha = box.root / "projects" / "alpha"
    halt = alpha / "HALT"
    halt.write_text("# operator stopping alpha\n", encoding="utf-8")
    marker = _halt_marker(box, "alpha")

    first = _batch_firing(box)
    assert first.returncode == 0, _firing_output(first)
    assert call_count(box.control_dir) == 1, _firing_output(first)
    opened = box.ledger("alpha")
    assert [(r["kind"], r["source"], r["version"]) for r in opened] == [("block-start", "halt:project", "v2.0.0")]
    assert marker.is_file(), _firing_output(first)
    assert halt.stat().st_mtime_ns < marker.stat().st_mtime_ns
    logs = _batch_logs(box, "alpha")
    assert logs, "the first firing starts alpha's batch"

    # What a batch for alpha would read, made unreadable: the firings below
    # must not open it.
    (alpha / "requirements").mkdir()
    unreadable = [alpha / "project.cfg", alpha / "tasks" / "queues", alpha / "requirements"]
    record = tmp_path / "programs.log"
    for path in unreadable:
        path.chmod(0o000)
    try:
        for firing in range(2, 6):
            box._add_writer_task(box.root / "projects" / "beta", f"WRITER-20260101-00{firing}-beta-task")
            result = _batch_firing(box, record=record)
            assert result.returncode == 0, _firing_output(result)
            assert call_count(box.control_dir) == firing, f"firing {firing}: beta dispatches\n{_firing_output(result)}"
            assert f"project alpha skipped: HALT present at {halt}" in result.stdout, _firing_output(result)
            assert box.ledger("alpha") == opened, f"firing {firing}"
            assert _batch_logs(box, "alpha") == logs, f"firing {firing} wrote a batch log for alpha"
    finally:
        for path in unreadable:
            path.chmod(0o755)
    scopes = {line.split()[0] for line in record.read_text(encoding="utf-8").splitlines()}
    assert "alpha" not in scopes and "beta" in scopes, sorted(scopes)

    # A release-state.md change under the HALT: one more batch, one more stamp.
    marked = marker.stat().st_mtime_ns
    _write_release_state(alpha, active_rc="v2.1.0")
    changed = _batch_firing(box)
    assert changed.returncode == 0, _firing_output(changed)
    assert [(r["kind"], r["version"]) for r in box.ledger("alpha")] == [
        ("block-start", "v2.0.0"),
        ("block-start", "v2.1.0"),
    ]
    assert marker.stat().st_mtime_ns > marked
    logs = _batch_logs(box, "alpha")
    quiet = _batch_firing(box)
    assert quiet.returncode == 0, _firing_output(quiet)
    assert _batch_logs(box, "alpha") == logs, "the firing after the stamp starts no batch for alpha"

    # The HALT removed: the next firing closes every interval and the marker goes.
    halt.unlink()
    cleared = _batch_firing(box)
    assert cleared.returncode == 0, _firing_output(cleared)
    intervals = block_intervals(str(alpha / "metrics" / "blocked-intervals.jsonl"))
    assert [(i["version"], i["end"] is not None) for i in intervals] == [("v2.0.0", True), ("v2.1.0", True)]
    assert [r["kind"] for r in box.ledger("alpha")][:2] == ["block-start", "block-start"]
    assert {r["reason_code"] for r in box.ledger("alpha")[2:]} == {"halt_cleared"}
    assert not marker.exists(), _firing_output(cleared)


def test_idle_full_pass_minutes_zero_starts_the_halted_batch_every_firing_and_leaves_no_marker(
    tmp_path: Path,
) -> None:
    box = _FiringSandbox(tmp_path)
    (box.root / "projects" / "alpha" / "HALT").write_text("# operator stopping alpha\n", encoding="utf-8")
    marker = _halt_marker(box, "alpha")
    first = _batch_firing(box)
    assert first.returncode == 0, _firing_output(first)
    assert marker.is_file(), _firing_output(first)
    opened = box.ledger("alpha")

    cfg = box.root / "kanban.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8") + "idle_full_pass_minutes = 0\n", encoding="utf-8")
    for firing in (2, 3):
        before = _batch_logs(box, "alpha")
        result = _batch_firing(box)
        assert result.returncode == 0, _firing_output(result)
        assert "project alpha skipped" not in result.stdout, _firing_output(result)
        assert _batch_logs(box, "alpha") != before, f"firing {firing} starts alpha's batch"
        assert not marker.exists(), f"firing {firing}"
        assert box.ledger("alpha") == opened, f"firing {firing}"
