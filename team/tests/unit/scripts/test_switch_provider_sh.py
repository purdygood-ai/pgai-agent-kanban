"""Tests of ``scripts/switch-provider.sh``: what it refuses and what it changes in kanban.cfg."""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_KEY_LINE = "active = claude"
_CFG = f"""\
# The active key below picks the provider.
; active = codex
[wake]
max_tasks_per_wake = 5   # a small batch
active = claude

[providers]
# active = claude is what a fresh install ships.
llm_effort   =   high
{_KEY_LINE}
stack_in_system_prompt = false

[models]
active=claude
"""


def _path_without(command: str, path: str, scratch: pathlib.Path) -> str:
    """*path* with no *command* on it: a folder that holds one is replaced by links to its other files."""
    folders = []
    for number, folder in enumerate(map(pathlib.Path, path.split(os.pathsep))):
        if (folder / command).exists():
            mirror = scratch / f"path-{number}"
            mirror.mkdir(parents=True)
            for entry in folder.iterdir():
                if entry.name != command:
                    (mirror / entry.name).symlink_to(entry)
            folder = mirror
        folders.append(str(folder))
    return os.pathsep.join(folders)


class Switch:
    """A kanban root with a kanban.cfg, and the command run on it."""

    def __init__(self, tmp_path: pathlib.Path, shims: RecordingShims) -> None:
        self.tmp_path = tmp_path
        self.shims = shims
        self.root = tmp_path / "root"
        self.root.mkdir()
        self.cfg = self.root / "kanban.cfg"
        self.cfg.write_text(_CFG, encoding="utf-8")
        shims.add("crontab", exit_code=1)

    def to(self, provider: str) -> BashResult:
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
            },
        )
        if not (self.shims.bin_dir / "codex").exists():
            env["PATH"] = _path_without("codex", env["PATH"], self.tmp_path / "no-codex")
        return run_bash(self.tmp_path, f"bash scripts/switch-provider.sh --provider {provider}", base_env=env)


@pytest.fixture
def switch(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Switch:
    return Switch(tmp_path, recording_shims)


@pytest.mark.rule("PROV-02")
@pytest.mark.parametrize("provider", ["gpt", "codex"], ids=["unknown provider", "CLI missing"])
def test_a_provider_that_cannot_run_is_refused_and_the_file_left_alone(switch: Switch, provider: str) -> None:
    result = switch.to(provider)

    assert result.returncode != 0
    assert provider in result.stderr
    assert switch.cfg.read_text(encoding="utf-8") == _CFG


@pytest.mark.rule("PROV-02")
def test_a_switch_changes_the_one_key_and_keeps_every_other_line(switch: Switch) -> None:
    switch.shims.add("codex")

    result = switch.to("codex")

    assert result.returncode == 0, result.stderr
    expected = _CFG.replace(f"high\n{_KEY_LINE}\n", "high\nactive = codex\n")
    assert switch.cfg.read_text(encoding="utf-8") == expected


@pytest.mark.rule("PROV-02")
def test_a_switch_keeps_the_comment_on_the_keys_own_line(switch: Switch) -> None:
    switch.shims.add("codex")
    switch.cfg.write_text("[providers]\nactive = claude  # ask before changing\n", encoding="utf-8")

    result = switch.to("codex")

    assert result.returncode == 0, result.stderr
    key_line = switch.cfg.read_text(encoding="utf-8").splitlines()[1]
    assert key_line.split("#")[0].split() == ["active", "=", "codex"]
    assert key_line.endswith("# ask before changing")


@pytest.mark.rule("PROV-02")
def test_a_switch_in_a_file_with_windows_line_endings_keeps_every_line_ending(switch: Switch) -> None:
    switch.shims.add("codex")
    switch.cfg.write_bytes(_CFG.replace("\n", "\r\n").encode())

    result = switch.to("codex")

    assert result.returncode == 0, result.stderr
    expected = _CFG.replace(f"high\n{_KEY_LINE}\n", "high\nactive = codex\n").replace("\n", "\r\n")
    assert switch.cfg.read_bytes() == expected.encode()


@pytest.mark.rule("PROV-02")
def test_a_file_without_the_key_keeps_every_line_and_no_switch_is_reported_that_did_not_happen(switch: Switch) -> None:
    switch.shims.add("codex")
    without = _CFG.replace(f"high\n{_KEY_LINE}\n", "high\n")
    switch.cfg.write_text(without, encoding="utf-8")

    result = switch.to("codex")

    # The rule leaves open whether the key is added or the switch refused.
    lines = switch.cfg.read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line != "active = codex"] == without.splitlines()
    assert (result.returncode == 0) == ("active = codex" in lines)
