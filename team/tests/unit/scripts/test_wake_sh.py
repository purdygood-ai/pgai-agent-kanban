"""Tests of ``scripts/wake.sh``: what a single-task wake by hand does with a project nothing changed in."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.wake_batch_firing import Firing
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("WAKE-12")
def test_a_second_wake_that_finds_nothing_changed_in_the_project_skips_it(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    firing = Firing(two_project_root, tmp_path)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[tmp_path / "bin"],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    first, second = (run_bash(tmp_path, "bash scripts/wake.sh --agent=coder", base_env=env) for _ in range(2))

    assert (first.returncode, second.returncode) == (0, 0), first.stderr + second.stderr
    skipped = f"project project-a (idle stamp {firing.stamp})"
    assert (skipped in first.stdout, skipped in second.stdout) == (False, True), first.stdout + second.stdout
