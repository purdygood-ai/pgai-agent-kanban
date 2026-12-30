"""Tests of team/workflows/feature/: the shipped shared-branch workflow plugin loads and declares what it can do."""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

TEAM = pathlib.Path(__file__).resolve().parents[4]
SHIPPED_FEATURE = TEAM / "workflows" / "feature"


@pytest.fixture
def workflows(tmp_path: pathlib.Path) -> pathlib.Path:
    """A workflows root holding a copy of the shipped ``feature`` plugin."""
    root = tmp_path / "workflows"
    shutil.copytree(SHIPPED_FEATURE, root / "feature")
    return root


def _env(tmp_path: pathlib.Path) -> dict[str, str]:
    return build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "root")})


def run(tmp_path: pathlib.Path, script: str) -> BashResult:
    """Run *script* with the workflow dispatcher loaded, in a shell started with ``set -euo pipefail``."""
    return run_bash(tmp_path, f"set -euo pipefail\nsource scripts/lib/workflow.sh\n{script}", base_env=_env(tmp_path))


def report(result: BashResult) -> dict[str, str]:
    """The ``key=value`` lines *result* printed, as a mapping."""
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


@pytest.mark.rule("PM-16")
def test_the_feature_workflow_loads_with_read_write_git_a_report_finish_and_no_cm_in_its_roster(tmp_path, workflows):
    result = run(
        tmp_path,
        f"""
        wf_load_plugin --workflows-dir "{workflows}" feature
        echo "rc=$?"
        echo "status=$WF_MANIFEST_STATUS"
        echo "semantics=$WF_MANIFEST_VERSION_SEMANTICS"
        echo "manifest_git_mode=$WF_MANIFEST_GIT_MODE"
        echo "manifest_finalize=$WF_MANIFEST_FINALIZE"
        echo "manifest_agents=$WF_MANIFEST_AGENTS"
        echo "git_mode=$(wf_git_mode)"
        echo "finalize=$(wf_finalize)"
        echo "agents=$(wf_agents)"
        echo "bundle_branch=$(wf_bundle_source_branch v0.1.0)"
        """,
    )

    assert result.returncode == 0, result.stderr
    found = report(result)
    assert (found["rc"], found["status"], found["semantics"]) == ("0", "ready", "semver")
    assert (found["manifest_git_mode"], found["git_mode"]) == ("rw", "rw")
    assert (found["manifest_finalize"], found["finalize"]) == ("report", "report")
    assert found["agents"] == found["manifest_agents"]
    roster = found["agents"].split(",")
    assert {"coder", "writer", "tester"} <= set(roster) and "cm" not in roster
    assert found["bundle_branch"] == "main"


@pytest.mark.rule("PM-16")
@pytest.mark.parametrize(
    ("argument", "rc", "stdout"),
    [
        pytest.param("v0.1.0", 0, "v0.1.0", id="version-echoed"),
        pytest.param("", 1, "", id="no-version-refused"),
    ],
)
def test_the_feature_workflow_echoes_the_target_version_and_refuses_none(tmp_path, workflows, argument, rc, stdout):
    result = run(
        tmp_path,
        f"""
        wf_load_plugin --workflows-dir "{workflows}" feature
        wf_resolve_target_version "{argument}"
        """,
    )

    assert result.returncode == rc
    assert result.stdout.strip() == stdout
    assert bool(result.stderr.strip()) == (rc != 0)


@pytest.mark.rule("PM-16")
def test_the_feature_workflow_passes_every_plugin_contract_check(tmp_path, workflows):
    result = subprocess.run(
        ["bash", str(TEAM / "scripts" / "validate-workflow.sh"), "--type", "feature", "--workflows-dir", str(workflows)],
        capture_output=True,
        text=True,
        cwd=TEAM,
        env=_env(tmp_path),
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
