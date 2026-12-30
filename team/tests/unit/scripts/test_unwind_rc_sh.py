"""Tests of team/scripts/unwind-rc.sh: its arguments, exit status and output channel."""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess

import pytest

from tests.fixtures.open_rc import OpenRc
from tests.fixtures.open_rc import open_rc as open_rc  # the fixture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

VERSION = "v1.1.0"


def _unwind(rc: OpenRc, *flags: str) -> BashResult:
    """Run the script on the open RC with *flags*; nothing answers its prompt."""
    env = build_scrubbed_env(
        home_dir=rc.base,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(rc.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(rc.base / "temp"),
        },
    )
    script = f"bash scripts/unwind-rc.sh --project demo --key {VERSION} {' '.join(flags)}"
    return run_bash(rc.base, script, base_env=env, stdin="")


@pytest.mark.rule("REL-17")
def test_an_unwind_without_a_halt_exits_1_with_the_reason_on_stderr(open_rc):
    before = open_rc.fields()

    result = _unwind(open_rc, "--confirm")

    assert result.returncode == 1
    assert "HALT" in result.stderr
    assert "HALT" not in result.stdout
    assert open_rc.fields() == before


@pytest.mark.rule("REL-17")
def test_the_dry_run_and_confirm_flags_reach_the_unwind_which_reports_on_stdout(
    open_rc,
):
    (open_rc.project / "HALT").write_text("halted\n", encoding="utf-8")
    before = open_rc.fields()

    planned = _unwind(open_rc, "--dry-run")

    assert (planned.returncode, planned.stderr) == (0, "")
    assert VERSION in planned.stdout
    assert open_rc.fields() == before

    unwound = _unwind(open_rc, "--confirm")

    assert (unwound.returncode, unwound.stderr) == (0, "")
    assert VERSION in unwound.stdout
    assert open_rc.fields() == dict.fromkeys(before, "none")
    assert open_rc.branches() == ("", "")


@pytest.mark.rule("REL-17")
def test_an_unwind_that_stops_after_its_backup_prints_a_restore_command_for_the_project_folder(
    open_rc,
):
    (open_rc.project / "HALT").write_text("halted\n", encoding="utf-8")
    open_rc.repo.remote_git("config", "receive.denyDeletes", "true")
    before = open_rc.fields()

    result = _unwind(open_rc, "--confirm")

    assert result.returncode == 2, result.stderr
    commands = [shlex.split(text) for text in re.findall(r"cp -a [^()\n]+", result.stdout + result.stderr)]
    assert commands
    assert all(pathlib.Path(command[-2], "release-state.md").is_file() for command in commands)
    assert {pathlib.Path(command[-1]) for command in commands} == {open_rc.project}
    open_rc.write_fields(dict.fromkeys(before, "none"))
    restored = subprocess.run(commands[0], capture_output=True, text=True, check=False)
    assert restored.returncode == 0, restored.stderr
    assert open_rc.fields() == before
