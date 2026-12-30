"""Tests of tests/fixtures/wake_batch_firing.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.wake_batch_firing import Firing, firing_line
from tests.unit.shell_harness import BashResult

pytestmark = pytest.mark.rule("TEST-29")


def test_a_firing_of_the_idle_install_starts_the_one_projects_batch(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
):
    firing = Firing(two_project_root, tmp_path)

    assert firing.fires_a_batch()
    assert firing.stamp.is_file()
    assert [path.name for path in firing.stamp.parent.glob("wake-idle-*.stamp")] == [firing.stamp.name]


def test_the_firing_line_is_taken_from_among_the_batches_output():
    own = "[2026-01-15T12:00:00+00:00] wake-batch(coder): starting batches"
    other = own.replace("(coder)", "(writer)")

    assert firing_line(BashResult(f"a batch line\n{own}\n{other}\n", "", 0), "coder") == "starting batches"
    with pytest.raises(AssertionError):
        firing_line(BashResult("a batch line\n", "", 0), "coder")
