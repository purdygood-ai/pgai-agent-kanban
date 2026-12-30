"""Tests of the HALT intervals a wake records on each project's block ledger."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.lib.sentinel_provenance import record_sentinel_write
from tests.fixtures.claude_provider_stub import install_claude_provider_stub
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

A = "project-a"
B = "project-b"
START = "block-start"
END = "block-end"

# The wake's own load order for these libraries, then the two moves a test makes between firings.
WAKE_LIBRARIES = """
set -euo pipefail
for lib in project_paths projects discovery_guards pp_run_ops wake_blocked_ledger wake_halt_marker; do
    source "scripts/lib/${lib}.sh"
done
active_rc() { printf '# Release State\\n\\n## Active RC\\n%s\\n' "$1" > "$KANBAN_ROOT/projects/project-a/release-state.md"; }
stamp() { pgai_stamp_halt_boundary project-a halt:project "$1"; }
"""


def _env(root: pathlib.Path, tmp_path: pathlib.Path) -> dict[str, str]:
    """A wake's environment on *root*, its provider CLI the stub."""
    install_claude_provider_stub(tmp_path / "bin", tmp_path / "control")
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[tmp_path / "bin"],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )


def _wake(root: pathlib.Path, tmp_path: pathlib.Path, script: str) -> BashResult:
    """Run *script* with the wake's ledger libraries loaded and its log going to ``wake.log``."""
    text = WAKE_LIBRARIES + make_log_stub_fragment(tmp_path / "wake.log") + script
    result = run_bash(tmp_path, text, base_env=_env(root, tmp_path))
    assert result.returncode == 0, result.stderr
    return result


def _ledger(root: pathlib.Path, project: str = A) -> pathlib.Path:
    return root / "projects" / project / "metrics/blocked-intervals.jsonl"


def _records(root: pathlib.Path, project: str = A) -> list[dict]:
    ledger = _ledger(root, project)
    return [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()] if ledger.exists() else []


def _boundaries(root: pathlib.Path, project: str = A) -> list[tuple[str, str, str]]:
    return [(record["kind"], record["version"], record["source"]) for record in _records(root, project)]


@pytest.mark.rule("BLOCK-11")
@pytest.mark.parametrize(
    ("raised_by", "active_rc", "version"),
    [("chain", "v0.2.0", "v0.2.0"), ("operator", "none", "no-rc")],
    ids=["chain-halt-in-an-rc", "operator-halt-between-releases"],
)
def test_a_project_halt_is_one_interval_from_its_first_firing_to_the_unhalt(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, raised_by: str, active_rc: str, version: str
) -> None:
    halt = two_project_root / "projects" / A / "HALT"
    halt.write_text("", encoding="utf-8")
    if raised_by == "operator":
        record_sentinel_write(two_project_root, halt, "halt")

    _wake(
        two_project_root,
        tmp_path,
        f'active_rc {active_rc}; stamp start; stamp start; rm "{halt}"; stamp end; stamp end',
    )

    assert _boundaries(two_project_root) == [(START, version, "halt:project"), (END, version, "halt:project")]
    assert _records(two_project_root)[0]["cause"] == raised_by
    assert _boundaries(two_project_root, B) == []


@pytest.mark.rule("BLOCK-11")
def test_a_halt_that_outlives_its_rc_stays_one_interval(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> None:
    (two_project_root / "projects" / A / "HALT").write_text("", encoding="utf-8")

    _wake(two_project_root, tmp_path, "active_rc v0.2.0; stamp start; active_rc none; stamp start; stamp end")

    assert _boundaries(two_project_root) == [(START, "v0.2.0", "halt:project"), (END, "v0.2.0", "halt:project")]


@pytest.mark.rule("BLOCK-11")
def test_a_halt_that_spans_an_rc_opening_opens_a_second_interval_and_the_unhalt_closes_both(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    (two_project_root / "projects" / A / "HALT").write_text("", encoding="utf-8")

    _wake(two_project_root, tmp_path, "active_rc none; stamp start; active_rc v0.2.0; stamp start; stamp end")

    boundaries = _boundaries(two_project_root)
    assert boundaries[:2] == [(START, "no-rc", "halt:project"), (START, "v0.2.0", "halt:project")]
    assert sorted(boundaries[2:]) == [(END, "no-rc", "halt:project"), (END, "v0.2.0", "halt:project")]


@pytest.mark.rule("BLOCK-11")
def test_a_provider_wake_script_under_a_standing_global_halt_writes_one_record_per_project(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    (two_project_root / "HALT").write_text("", encoding="utf-8")

    result = run_bash(tmp_path, "bash scripts/wake/claude.sh --agent=coder", base_env=_env(two_project_root, tmp_path))

    assert result.returncode == 0
    for project in (A, B):
        assert _boundaries(two_project_root, project) == [(START, "no-rc", "halt:global")]
        assert _records(two_project_root, project)[0]["cause"] == "operator"


@pytest.mark.rule("BLOCK-11")
def test_a_wake_batch_firing_that_meets_the_global_halt_writes_no_record(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    (two_project_root / "HALT").write_text("", encoding="utf-8")

    result = run_bash(tmp_path, "bash scripts/wake-batch.sh --agent=coder", base_env=_env(two_project_root, tmp_path))

    assert result.returncode == 0
    assert f"HALT present at {two_project_root / 'HALT'}" in result.stdout + result.stderr
    assert (_boundaries(two_project_root, A), _boundaries(two_project_root, B)) == ([], [])


@pytest.mark.rule("BLOCK-12")
def test_a_later_record_leaves_every_earlier_line_as_it_was(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    earlier = (
        '{"version":"v0.1.0", "kind":"block-start", "source":"task:X", "timestamp":"2026-01-01T00:00:00Z"}\n'
        '{"kind": "block-end", "version": "v0.1.0", "source": "task:X", "timestamp": "2026-01-01T01:00:00Z"}\n'
    )
    _ledger(two_project_root).write_text(earlier, encoding="utf-8")
    (two_project_root / "projects" / A / "HALT").write_text("", encoding="utf-8")

    _wake(two_project_root, tmp_path, "stamp start; stamp end")

    assert _ledger(two_project_root).read_text(encoding="utf-8").startswith(earlier)
    assert [record["kind"] for record in _records(two_project_root)[2:]] == [START, END]


@pytest.mark.rule("BLOCK-12")
def test_a_ledger_that_cannot_be_written_warns_once_and_the_wake_goes_on(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    # A plain file where metrics/ belongs: unwritable for any user, root included.
    metrics = two_project_root / "projects" / A / "metrics"
    metrics.rmdir()
    metrics.write_text("not a folder", encoding="utf-8")
    (two_project_root / "projects" / A / "HALT").write_text("", encoding="utf-8")

    result = _wake(two_project_root, tmp_path, "stamp start; echo the wake went on")

    assert result.stdout.splitlines()[-1] == "the wake went on"
    warnings = (tmp_path / "wake.log").read_text(encoding="utf-8").splitlines()
    assert len(warnings) == 1
    assert A in warnings[0]
    assert metrics.read_text(encoding="utf-8") == "not a folder"


# Five firings under one HALT, a change of the Active RC under it, two more firings, the unhalt.
# A firing starts a batch, unless FILE_TESTS=1 and the halt marker says nothing changed.
FIVE_FIRINGS = """
AGENT=coder
fire() {
    if (( FILE_TESTS )) && wake_batch_precheck_project_halt "$TEAM_ROOT" "$AGENT" project-a; then
        echo "$1 tested files"; return 0
    fi
    echo "$1 started a batch"
    local seen_at="${EPOCHREALTIME/,/.}"
    if pp_project_halted project-a; then stamp start; wake_halt_marker_note_halt project-a "$seen_at"
    else stamp end; wake_halt_marker_clear project-a; fi
}
halt="$TEAM_ROOT/projects/project-a/HALT"
active_rc none
touch -d '1 hour ago' "$halt" "${halt%/*}/release-state.md" "$TEAM_ROOT/kanban.cfg" "$TEAM_ROOT/projects.cfg"
for firing in 1 2 3 4 5; do fire "$firing"; done
active_rc v0.2.0
touch -d '1 hour' "${halt%/*}/release-state.md"
fire 6; fire 7
rm "$halt"
fire 8
"""


@pytest.mark.rule("BLOCK-13")
@pytest.mark.parametrize("file_tests", [False, True], ids=["every-firing-starts-a-batch", "later-firings-test-files"])
def test_five_firings_under_one_halt_give_the_same_ledger_lines_either_way(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, file_tests: bool
) -> None:
    result = _wake(two_project_root, tmp_path, f"FILE_TESTS={int(file_tests)}\n{FIVE_FIRINGS}")

    firings = result.stdout.splitlines()[:5]
    later = "tested files" if file_tests else "started a batch"
    assert firings == ["1 started a batch", *(f"{number} {later}" for number in range(2, 6))]
    boundaries = _boundaries(two_project_root)
    assert boundaries[:2] == [(START, "no-rc", "halt:project"), (START, "v0.2.0", "halt:project")]
    assert sorted(boundaries[2:]) == [(END, "no-rc", "halt:project"), (END, "v0.2.0", "halt:project")]


@pytest.mark.rule("WAKE-13")
def test_the_end_stamp_runs_only_after_a_start(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims
) -> None:
    # An open block of another source and a HALT that has already ended: neither leaves a HALT to end.
    line = '{{"version": "no-rc", "kind": "{}", "source": "{}", "timestamp": "2026-01-01T0{}:00:00+00:00"}}\n'
    earlier = (
        line.format(START, "task:X", 0) + line.format(START, "halt:project", 1) + line.format(END, "halt:project", 2)
    )
    _ledger(two_project_root).write_text(earlier, encoding="utf-8")
    python = recording_shims.add("python3", passthrough=True, at=tmp_path / "bin/python3")

    _wake(two_project_root, tmp_path, "stamp end; pgai_stamp_fleet_halt_boundary halt:global end")

    assert python.calls == []
    assert _ledger(two_project_root).read_text(encoding="utf-8") == earlier

    _wake(two_project_root, tmp_path, "stamp start; stamp end; stamp end")

    stamps = [call for call in python.calls if "pgai_agent_kanban.metrics.blocked_ledger" in call]
    assert [("start" in call, "end" in call) for call in stamps] == [(True, False), (False, True)]
    assert [record["kind"] for record in _records(two_project_root)[3:]] == [START, END]


@pytest.mark.rule("BLOCK-11")
def test_the_end_of_a_global_halt_closes_the_interval_of_every_project(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    halt = two_project_root / "HALT"
    halt.touch()

    _wake(
        two_project_root,
        tmp_path,
        f'pgai_stamp_fleet_halt_boundary halt:global start; rm "{halt}"; pgai_stamp_fleet_halt_boundary halt:global end',
    )

    for project in (A, B):
        assert _boundaries(two_project_root, project) == [
            (START, "no-rc", "halt:global"),
            (END, "no-rc", "halt:global"),
        ]
