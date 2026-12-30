"""Tests of ``scripts/lib/dashboard_constants.sh``: the values every dashboard script shares."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("DASH-19")
def test_every_pane_is_started_with_an_empty_histfile_beside_its_terminal_type(tmp_path: pathlib.Path):
    env = build_scrubbed_env(home_dir=tmp_path)

    done = run_bash(
        tmp_path,
        'source scripts/lib/dashboard_constants.sh && printf "%s\\n" "${PGAI_DASHBOARD_PANE_ENV[@]}"',
        base_env=env,
    )

    assert done.returncode == 0, done.stderr
    arguments = done.stdout.splitlines()
    pairs = list(zip(arguments[::2], arguments[1::2], strict=True))
    assert ("-e", "HISTFILE=") in pairs
    assert ("-e", "TERM=tmux-256color") in pairs
