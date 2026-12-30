"""Tests of scripts/run-gated-suites.sh, run beside stand-ins for its two runners."""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest

from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"

# The unit runner: lists the output directory into its own log, then exits $UNIT_EXIT.
_UNIT = 'ls "$OUT_DIR"; exit "${UNIT_EXIT:-0}"'
# The integration runner: --count prints the number of tests, a run reports $LEFT_OUT slow-tier tests left out.
_INTEGRATION = """
if [[ "$1" == --count ]]; then echo "$COUNT"; [[ -n "$COUNT" ]]; exit; fi
if [[ -n "${PGAI_SLOW_TIER_DESELECTED_FILE:-}" && -n "$LEFT_OUT" ]]; then
  echo "$LEFT_OUT" >> "$PGAI_SLOW_TIER_DESELECTED_FILE"
fi
exit "${INTEGRATION_EXIT:-0}"
"""


@dataclasses.dataclass(frozen=True)
class GatedRun:
    """The real script beside two recorded runners, over a kanban root with four workers."""

    base: Path
    root: Path
    unit: Shim
    integration: Shim

    @property
    def out(self) -> Path:
        return self.base / "out"

    @property
    def record(self) -> str:
        """The level record of the last run."""
        return (self.out / "integration.level").read_text(encoding="utf-8")

    @property
    def integration_runs(self) -> list[list[str]]:
        """The integration runner's calls that were a run, not a count."""
        return [call for call in self.integration.calls if "--count" not in call]

    def set_project_level(self, level: str) -> None:
        cfg = self.root / "projects/project-a/project.cfg"
        cfg.write_text(f"[testing]\nintegration_tests = {level}\n", encoding="utf-8")

    def run(self, *args: str, **env: str) -> BashResult:
        extra = {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.base / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
            "OUT_DIR": str(self.out),
            "COUNT": "42",
            "LEFT_OUT": "7",
        }
        base_env = build_scrubbed_env(home_dir=self.base, extra_env=extra | env)
        script = f'bash "{self.unit.path.parent}/run-gated-suites.sh" --out-dir "{self.out}" "$@"'
        return run_bash(self.base, f"set -- {' '.join(args)}; {script}", base_env=base_env)


@pytest.fixture
def gated(tmp_path: Path, two_project_root: Path, recording_shims: RecordingShims) -> GatedRun:
    scripts = tmp_path / "tree/scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPTS / "run-gated-suites.sh", scripts)
    for real in (SCRIPTS / "lib", SCRIPTS.parent / "pgai_agent_kanban"):
        (tmp_path / "tree" / real.relative_to(SCRIPTS.parent)).symlink_to(real)
    (two_project_root / "kanban.cfg").write_text("[testing]\nworkers = 4\n", encoding="utf-8")
    (tmp_path / "out").mkdir()
    return GatedRun(
        base=tmp_path,
        root=two_project_root,
        unit=recording_shims.add("unit", at=scripts / "run-unit-tests.sh", body=_UNIT),
        integration=recording_shims.add("integration", at=scripts / "run-integration-tests.sh", body=_INTEGRATION),
    )


@pytest.mark.rule("TEST-21")
@pytest.mark.parametrize(
    ("args", "env", "level"),
    [
        (["--integration", "off"], {"PGAI_INTEGRATION_TESTS": "standard"}, "off"),
        ([], {"PGAI_INTEGRATION_TESTS": "standard"}, "standard"),
        ([], {}, "full"),
    ],
    ids=["the option first", "then the variable", "then the project"],
)
def test_the_level_comes_from_the_option_then_the_variable_then_the_project(gated, args, env, level):
    gated.set_project_level("full")
    gated.run(*args, **env)
    assert gated.record.split()[0] == level


@pytest.mark.rule("TEST-21")
def test_at_off_only_the_unit_suite_runs_with_the_whole_worker_budget(gated):
    (gated.out / "integration.exit").write_text("0\n", encoding="utf-8")
    done = gated.run("--integration", "off")
    assert done.returncode == 0
    assert gated.unit.calls == [["--workers", "4"]]
    assert gated.integration_runs == []
    assert (gated.out / "unit.exit").read_text(encoding="utf-8") == "0\n"
    assert not (gated.out / "integration.exit").exists()


@pytest.mark.rule("TEST-21")
@pytest.mark.parametrize(("level", "slow_tier"), [("standard", False), ("full", True)])
def test_only_full_asks_the_integration_suite_for_the_slow_tier(gated, level, slow_tier):
    done = gated.run("--integration", level)
    assert done.returncode == 0
    assert len(gated.unit.calls) == 1
    (integration,) = gated.integration_runs
    assert ("--full" in integration) is slow_tier


@pytest.mark.rule("TEST-21")
@pytest.mark.parametrize(
    ("level", "env", "record"),
    [
        ("off", {}, "off 42\n"),
        ("standard", {}, "standard 7\n"),
        ("full", {}, "full 0\n"),
        ("off", {"COUNT": ""}, "off unknown\n"),
        ("standard", {"LEFT_OUT": ""}, "standard unknown\n"),
    ],
    ids=["off", "standard", "full", "off, no count", "standard, no count"],
)
def test_the_level_record_counts_the_tests_not_run_and_goes_to_the_tasks_artifacts_too(gated, level, env, record):
    # The task folder sits in the root's project, as a wake's PGAI_TASKS_DIR does.
    task = gated.root / "projects/project-a/tasks/TASK-1"
    task.mkdir(parents=True)
    done = gated.run("--integration", level, PGAI_TASKS_DIR=str(task.parent), PGAI_TASK_ID=task.name, **env)
    assert done.returncode == 0
    assert gated.record == record
    assert (task / "artifacts/integration-level.txt").read_text(encoding="utf-8") == record


@pytest.mark.rule("TEST-21")
def test_the_last_runs_level_record_is_gone_before_a_suite_starts(gated):
    (gated.out / "integration.level").write_text("full 0\n", encoding="utf-8")
    gated.run("--integration", "off")
    seen_by_the_unit_suite = (gated.out / "unit.log").read_text(encoding="utf-8").split()
    assert "unit.log" in seen_by_the_unit_suite
    assert "integration.level" not in seen_by_the_unit_suite


@pytest.mark.rule("TEST-21")
@pytest.mark.parametrize("level", ["off", "standard", "full"])
def test_a_failed_unit_suite_gives_the_same_exit_code_at_every_level(gated, level):
    assert gated.run("--integration", level, UNIT_EXIT="4").returncode == 4
