"""Tests of scripts/retire-empty-bundles.sh: which bundles it retires, and when."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.discovery_lane import Lane, lane  # noqa: F401 -- the fixture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("DISC-06")

BUNDLE = "v0.1.2-bugfix-bundle-20260110.md"


def _bundle(lane: Lane, *items: str, name: str = BUNDLE, status: str = "open") -> pathlib.Path:
    """A requirements file with *items* as its bundled item lines."""
    path = lane.requirement(name, status=status, target="v0.1.2")
    with path.open("a", encoding="utf-8") as file:
        file.write("\n## Bundled Items\n" + "".join(f"- {item}\n" for item in items))
    return path


def _item(path: pathlib.Path) -> str:
    """The item line text discovery writes for the bug file *path*."""
    return f"{path.stem} (`{path}`)"


def _retire(lane: Lane, *arguments: str) -> BashResult:
    env = build_scrubbed_env(
        home_dir=lane.tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(lane.tmp_path / "temp"),
        },
    )
    command = " ".join(["bash scripts/retire-empty-bundles.sh --project demo", *arguments])
    return run_bash(lane.tmp_path, command, base_env=env)


@pytest.mark.parametrize("items", ["all missing", "none"])
def test_a_bundle_with_no_real_item_is_reported_and_retired_only_with_apply(lane, items):
    gone = [_item(lane.project / f"bugs/BUG-000{number}-gone.md") for number in (1, 2)]
    path = _bundle(lane, *(gone if items == "all missing" else []))
    before = path.read_text(encoding="utf-8")

    report = _retire(lane)

    assert report.returncode == 0, report.stderr
    assert re.findall(r"^(file|verdict): +(\S+)", report.stdout, re.M) == [("file", BUNDLE), ("verdict", "retirable")]
    assert path.read_text(encoding="utf-8") == before

    applied = _retire(lane, "--apply")

    assert applied.returncode == 0, applied.stderr
    assert path.read_text(encoding="utf-8") == before.replace("## Status\nopen\n", "## Status\ndone\n")


@pytest.mark.parametrize("name", [BUNDLE, "v0.1.2-feature.md"], ids=["one item is real", "not a bundle"])
def test_a_bundle_with_a_real_item_or_another_requirement_is_never_retired(lane, name):
    gone = _item(lane.project / "bugs/BUG-0002-gone.md")
    path = _bundle(lane, gone, *([_item(lane.bug(1))] if name == BUNDLE else []), name=name)
    before = path.read_bytes()

    result = _retire(lane, "--apply")

    assert result.returncode == 0, result.stderr
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "status",
    ["running", "done", "running (PM queued)", "done (shipped)", "**Running** since Monday"],
)
def test_an_empty_bundle_that_is_running_or_done_is_never_retired(lane, status):
    path = _bundle(lane, status=status)
    before = path.read_bytes()

    result = _retire(lane, "--apply")

    assert result.returncode == 0, result.stderr
    assert path.read_bytes() == before
    assert re.search(r"^verdict: +skipped", result.stdout, re.M), result.stdout


def test_an_empty_bundle_with_no_status_counts_as_open(lane):
    path = _bundle(lane)
    path.write_text(path.read_text(encoding="utf-8").replace("## Status\nopen\n", ""), encoding="utf-8")
    assert "## Status" not in path.read_text(encoding="utf-8")

    result = _retire(lane)

    assert result.returncode == 0, result.stderr
    assert re.findall(r"^verdict: +(\S+)", result.stdout, re.M) == ["retirable"]
