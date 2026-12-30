"""Tests of team/scripts/halt.sh and what it shares with the other halt commands."""

from __future__ import annotations

import dataclasses
import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

CHAIN_HALT = "# HALT created by CM at 2026-01-15T12:00:00Z\n# halt-writer: cm-release\n# halt-reason: a failed hook\n"


@dataclasses.dataclass(frozen=True)
class Command:
    """One halt command: how it is run, the sentinel it changes and what it leaves."""

    run: str
    sentinel: str
    before: str | None
    present_after: bool
    records: int


COMMANDS = {
    "halt": Command("halt.sh --project project-a", "projects/project-a/HALT", None, True, 1),
    "halt-over-a-chain-halt": Command("halt.sh --project project-a", "projects/project-a/HALT", CHAIN_HALT, True, 1),
    "unhalt": Command("unhalt.sh --project project-a", "projects/project-a/HALT", "", False, 1),
    "halt-global": Command("halt-global.sh", "HALT", None, True, 1),
    "unhalt-global": Command("unhalt-global.sh", "HALT", "", False, 0),
    "halt-after": Command(
        "halt-after.sh --project project-a --key coder", "projects/project-a/HALT-AFTER", None, True, 1
    ),
}


def _run(tmp_path: pathlib.Path, root: pathlib.Path, command: Command) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash scripts/{command.run}", base_env=env)


def _content(path: pathlib.Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def _records(root: pathlib.Path, sentinel: pathlib.Path) -> list[str]:
    log = root / "logs" / "sentinel-writes.log"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [line for line in lines if f"path={sentinel}" in line.split("\t")]


@pytest.mark.rule("HALT-06")
@pytest.mark.parametrize("name", COMMANDS)
def test_a_halt_command_run_twice_changes_and_records_its_sentinel_once(tmp_path, two_project_root, name):
    command = COMMANDS[name]
    sentinel = two_project_root / command.sentinel
    if command.before is not None:
        sentinel.write_text(command.before, encoding="utf-8")

    first = _run(tmp_path, two_project_root, command)
    after_first = _content(sentinel)
    second = _run(tmp_path, two_project_root, command)

    assert (first.returncode, second.returncode) == (0, 0), first.stderr + second.stderr
    assert (after_first is not None) is command.present_after
    assert after_first != command.before
    assert _content(sentinel) == after_first
    assert len(_records(two_project_root, sentinel)) == command.records


@pytest.mark.rule("HALT-06")
@pytest.mark.parametrize("name", ["halt", "unhalt", "halt-global", "halt-after"])
def test_a_record_that_cannot_be_written_warns_once_and_the_command_succeeds(tmp_path, two_project_root, name):
    command = COMMANDS[name]
    sentinel = two_project_root / command.sentinel
    if command.before is not None:
        sentinel.write_text(command.before, encoding="utf-8")
    # A plain file where the log folder belongs: no user can write a log in it.
    (two_project_root / "logs").rename(tmp_path / "logs-moved-away")
    (two_project_root / "logs").write_text("", encoding="utf-8")

    result = _run(tmp_path, two_project_root, command)

    assert result.returncode == 0, result.stderr
    assert sentinel.exists() is command.present_after
    warnings = [line for line in result.stderr.splitlines() if "sentinel-writes.log" in line]
    assert len(warnings) == 1, result.stderr
