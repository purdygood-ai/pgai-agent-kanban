"""Tests of ``scripts/dashboard/lib/state_dir.sh``: where the dashboard keeps its lasting state."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

#: The parts of the state folder docs/dashboard.md names ("Where dashboard state lives").
STATE_PARTS = ("armed/board", "loops", "logs", "snapshots", "board-reflow")


@pytest.mark.rule("CLEAN-11")
def test_lasting_state_is_kept_under_the_kanban_root_and_outside_the_temp_tree(
    tmp_path: pathlib.Path, minimal_kanban_root: pathlib.Path
):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(minimal_kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root),
        },
    )
    asks = "; ".join(f"dashboard_state_dir {part}" for part in STATE_PARTS)

    done = run_bash(tmp_path, f"set -e; source scripts/dashboard/lib/state_dir.sh; {asks}", base_env=env)

    assert done.returncode == 0, done.stderr
    folders = [pathlib.Path(line) for line in done.stdout.splitlines()]
    assert folders == [minimal_kanban_root / "logs" / "dashboard" / part for part in STATE_PARTS]
    assert [folder for folder in folders if not folder.is_dir()] == []
    assert list(temp_root.iterdir()) == []
