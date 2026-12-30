"""Tests of ``scripts/wake-now.sh``: what a firing by hand starts.

Every script and provider tool it could start is a stand-in that records its call.
"""

from __future__ import annotations

import pathlib
import shutil

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[3]
_CALLEES = ("overwatch-sweep.sh", "wake-batch.sh", "wake/claude.sh", "wake/codex.sh")


def _started(
    tmp_path: pathlib.Path, root: pathlib.Path, shims: RecordingShims, args: str
) -> list[tuple[str, list[str]]]:
    """Run ``wake-now.sh`` with *args*; every script or provider tool it started, by name, with its arguments."""
    # The script finds what it starts beside its own real path, so it is a copy; what it loads is linked.
    scripts = tmp_path / "team/scripts"
    scripts.mkdir(parents=True)
    script = shutil.copy(_TEAM / "scripts/wake-now.sh", scripts)
    (scripts / "lib").symlink_to(_TEAM / "scripts/lib")
    (scripts.parent / "pgai_agent_kanban").symlink_to(_TEAM / "pgai_agent_kanban")
    for callee in _CALLEES:
        shims.add(callee, at=scripts / callee)
    for tool in ("claude", "codex"):
        shims.add(tool)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[shims.bin_dir],
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )

    # A firing in the background keeps the output open, so this returns only when it has ended too.
    result = run_bash(tmp_path, f"bash '{script}' {args}", base_env=env)

    assert result.returncode == 0, result.stderr
    return sorted(shims.calls)


@pytest.mark.rule("WAKE-02")
@pytest.mark.parametrize("args", ["--agent overwatch", "--agent overwatch --bg"], ids=["foreground", "background"])
def test_waking_overwatch_by_hand_runs_the_sweep_and_never_a_model(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims, args: str
) -> None:
    assert _started(tmp_path, two_project_root, recording_shims, args) == [("overwatch-sweep.sh", [])]


@pytest.mark.rule("WAKE-12")
@pytest.mark.parametrize(
    ("args", "roles"),
    [("--agent coder", ["coder"]), ("--all", ["cm", "coder", "pm", "tester", "writer"])],
    ids=["one-role", "every-role"],
)
def test_a_firing_by_hand_goes_through_the_batch_script_that_decides_the_skips(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims, args: str, roles: list[str]
) -> None:
    # The whole argument list is compared: nothing in it asks for a pass the skips would leave out.
    assert _started(tmp_path, two_project_root, recording_shims, args) == [
        ("wake-batch.sh", [f"--agent={role}", "--sleep=0"]) for role in roles
    ]
