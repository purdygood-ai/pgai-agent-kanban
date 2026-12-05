"""
test_release_integration_level.py
=================================
The release's integration-level record, team/scripts/lib/cm/release_integration_level.sh:
where the level comes from (the TESTER task's artifacts/integration-level.txt, else the
report's ``## Integration Tests`` field, else ``not reported``), the per-RC JSON it writes
through write_rc_state.py ship, and the closing summary's Verification line.

Each test sources the stage alone in a throwaway kanban root under tmp_path whose
pgai_agent_kanban/ links to this tree's own package, so the stage's
``$KANBAN_ROOT/pgai_agent_kanban/cm/write_rc_state.py`` call runs the real writer. The full
release path, and that the level changes no ship decision, notes status or exit code, is
covered end to end by tests/integration/test_cm_release_synthetic.py.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_STAGE = _TEAM_DIR / "scripts" / "lib" / "cm" / "release_integration_level.sh"
_PROJECT = "level-lane"
_VERSION = "v1.4.0"
# provenance-allowlist: synthetic fixture task ID (test data the stage's TESTER lookup reads).
_TESTER_TASK = "TESTER-20260101-001-verify"


def _root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT / "tasks").mkdir(parents=True)
    (root / "pgai_agent_kanban").symlink_to(_TEAM_DIR / "pgai_agent_kanban")
    return root


def _tester_task(root: pathlib.Path, *, level_record: str | None = None, report: str | None = None) -> None:
    task = root / "projects" / _PROJECT / "tasks" / _TESTER_TASK
    (task / "artifacts").mkdir(parents=True)
    (task / "README.md").write_text(
        f"# Task: {_TESTER_TASK}\n\n## Role\nTESTER\n\n## Release Version\n{_VERSION}\n", encoding="utf-8"
    )
    (task / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    if level_record is not None:
        (task / "artifacts" / "integration-level.txt").write_text(level_record, encoding="utf-8")
    if report is not None:
        (task / "artifacts" / "report.md").write_text(report, encoding="utf-8")


def _run(tmp_path: pathlib.Path, root: pathlib.Path, body: str, *, tester_task_id: str | None = _TESTER_TASK):
    preset = "" if tester_task_id is None else f"_TESTER_TASK_ID={tester_task_id!r}"
    script = f"""
set -euo pipefail
source {str(_STAGE)!r}
KANBAN_ROOT={str(root)!r} PROJECT_NAME={_PROJECT!r} ACTIVE_RC={_VERSION!r}
_CM_PROJECT_ROOT="$KANBAN_ROOT/projects/$PROJECT_NAME"
{preset}
{body}
"""
    return run_bash(tmp_path, script, timeout=60)


def _per_rc_json(root: pathlib.Path) -> dict:
    return json.loads((root / "projects" / _PROJECT / "release-state" / f"{_VERSION}.json").read_text())


_REPORT_FULL = "# Verification Report\n\n## Recommendation\nPASS\n\n## Integration Tests\nfull; 0 not run\n"
_REPORT_PLAIN = "# Verification Report\n\n## Recommendation\nPASS\n"


@pytest.mark.parametrize(
    "level_record, report, recorded, line",
    [
        pytest.param(
            "standard 69\n",
            _REPORT_FULL,
            {"level": "standard", "not_run": 69},
            "  - Verification: integration tests at level standard, 69 not run.",
            id="level_record_wins_over_the_report",
        ),
        pytest.param(
            None,
            _REPORT_FULL,
            {"level": "full", "not_run": 0},
            "  - Verification: integration tests at level full, 0 not run.",
            id="report_field_without_a_record",
        ),
        pytest.param(
            None,
            _REPORT_PLAIN,
            {"level": "not reported", "not_run": None},
            "  - Verification: integration tests not reported.",
            id="neither_is_not_reported",
        ),
        pytest.param(
            "off unknown",
            None,
            {"level": "off", "not_run": None},
            "  - Verification: integration tests at level off, unknown not run.",
            id="unknown_count_records_null",
        ),
        pytest.param(
            "\n",
            _REPORT_FULL,
            {"level": "full", "not_run": 0},
            "  - Verification: integration tests at level full, 0 not run.",
            id="an_empty_record_reads_the_report",
        ),
    ],
)
def test_the_level_is_read_recorded_and_printed(
    tmp_path: pathlib.Path, level_record, report, recorded: dict, line: str
) -> None:
    root = _root(tmp_path)
    _tester_task(root, level_record=level_record, report=report)
    result = _run(
        tmp_path,
        root,
        "cm_release_integration_level_read\ncm_release_record_shipped_state_json\n"
        "cm_release_integration_verification_line\n",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _per_rc_json(root)["integration_tests"] == recorded
    assert _per_rc_json(root)["outcome"] == "shipped"
    assert result.stdout.splitlines()[-1] == line, result.stdout
    assert "recorded only" in result.stdout


def test_without_a_tester_task_id_the_task_is_found_by_the_lookup(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    _tester_task(root, level_record="standard 69\n")
    result = _run(tmp_path, root, "cm_release_integration_verification_line\n", tester_task_id=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == ["  - Verification: integration tests at level standard, 69 not run."]


def test_a_release_with_no_tester_task_reads_not_reported(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    _tester_task(root, level_record="standard 69\n")
    result = _run(tmp_path, root, "cm_release_integration_level_read\n", tester_task_id="none")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Integration tests:   not reported" in result.stdout, result.stdout


def test_a_level_already_set_is_kept_and_a_later_write_keeps_the_record(tmp_path: pathlib.Path) -> None:
    """A resumed close restores the level from the close marker and reads nothing;
    Step 14's second write records the same level again."""
    root = _root(tmp_path)
    _tester_task(root, level_record="off 412\n")
    result = _run(
        tmp_path,
        root,
        "_CM_INTEGRATION_LEVEL=full _CM_INTEGRATION_NOT_RUN=0\ncm_release_integration_level_read\n"
        "cm_release_record_shipped_state_json\ncm_release_record_shipped_state_json\n"
        "cm_release_integration_verification_line\n",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Integration tests:" not in result.stdout
    assert _per_rc_json(root)["integration_tests"] == {"level": "full", "not_run": 0}
    assert result.stdout.count("Per-RC release-state JSON updated (shipped)") == 2


def test_a_failed_json_write_warns_and_returns_zero(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    (root / "projects" / _PROJECT / "release-state").write_text("not a directory", encoding="utf-8")
    result = _run(tmp_path, root, "cm_release_record_shipped_state_json\necho AFTER\n", tester_task_id="none")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: could not update per-RC release-state JSON" in result.stderr
    assert result.stdout.splitlines()[-1] == "AFTER"
