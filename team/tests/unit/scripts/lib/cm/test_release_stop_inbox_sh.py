"""Tests of scripts/lib/cm/release_stop_inbox.sh: the operator inbox entry a release stop leaves."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("SHIP-11")

KEY = "cm-release.trigger-9.stamp-step-failed"
MESSAGE = "The release-notes stamp step exited non-zero."
REMEDY = "Inspect the notes file and run the release again."


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root whose project demo has an empty folder."""
    (tmp_path / "root" / "projects" / "demo").mkdir(parents=True)
    return tmp_path / "root"


def _run(tmp_path: pathlib.Path, root: pathlib.Path, script: str) -> BashResult:
    setup = f"""set -euo pipefail
source scripts/lib/error_contract.sh; source scripts/lib/pp_run_ops.sh; source scripts/lib/cm/release_stop_inbox.sh
PROJECT_NAME=demo ACTIVE_RC=v1.4.0 RELEASE_TAG=v1.4.0 REPO_ROOT=/repo KANBAN_ROOT='{root}'
PROJECT_HALT_FILE='{root}/projects/demo/HALT'
"""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, setup + script, base_env=env)


def _stop(key: str = KEY) -> str:
    return f"cm_release_stop_inbox_entry '{key}' '{MESSAGE}' '{REMEDY}' yes\n"


def test_a_stop_leaves_one_entry_with_its_key_message_and_remedy(tmp_path: pathlib.Path, root: pathlib.Path):
    result = _run(tmp_path, root, _stop() + _stop())
    assert result.returncode == 0, result.stderr
    (entry,) = list_open(OpsContext(root), "demo")
    assert entry.source == "rc:v1.4.0"
    assert KEY in entry.question
    assert MESSAGE in entry.question
    assert entry.how_to_answer.removeprefix("Remedy: ").startswith(REMEDY)


def test_another_stop_leaves_an_entry_of_its_own(tmp_path: pathlib.Path, root: pathlib.Path):
    other = "cm-release.trigger-10.squash-pollution"
    _run(tmp_path, root, _stop() + _stop(other))
    first, second = list_open(OpsContext(root), "demo")
    assert KEY in first.question
    assert other in second.question


def test_an_inbox_that_cannot_be_written_leaves_the_stop_as_it_was(tmp_path: pathlib.Path, root: pathlib.Path):
    halt = root / "projects" / "demo" / "HALT"
    halt.write_text("# HALT created by CM\n", encoding="utf-8")
    (root / "projects" / "demo" / "operator-inbox.md").mkdir()
    result = _run(tmp_path, root, _stop())
    assert result.returncode == 0
    assert KEY in result.stderr
    assert halt.read_text(encoding="utf-8") == "# HALT created by CM\n"


def test_a_wrong_version_file_before_the_tag_leaves_one_entry(tmp_path: pathlib.Path, root: pathlib.Path):
    result = _run(tmp_path, root, "cm_release_version_gate_report v1.3.0 v1.4.0")
    assert result.returncode == 0, result.stderr
    (entry,) = list_open(OpsContext(root), "demo")
    assert "cm-release.pre-tag-version-mismatch" in entry.question
    assert "/repo/VERSION" in entry.how_to_answer
