"""Tests of scripts/verify-visibility-pane-widths.sh: where its reports go."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("CLEAN-07")
def test_every_run_reuses_the_one_report_folder(
    tmp_path: pathlib.Path, minimal_kanban_root: pathlib.Path, private_tmux: PrivateTmux
) -> None:
    temp_root = tmp_path / "temp"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(minimal_kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root),
            **private_tmux.env,
        },
    )

    left = []
    for _ in range(2):
        result = run_bash(tmp_path, "bash scripts/verify-visibility-pane-widths.sh", base_env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        left.append(sorted(path.relative_to(temp_root).as_posix() for path in temp_root.rglob("*") if path.is_file()))

    assert left[0] == left[1]
    assert len({name.split("/")[0] for name in left[1]}) == 1
