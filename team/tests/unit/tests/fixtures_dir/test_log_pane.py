"""Tests of tests/fixtures/log_pane.py."""

from __future__ import annotations

import os

import pytest

from tests.fixtures.log_pane import LogPane

pytestmark = pytest.mark.rule("TEST-29")


def test_a_started_pane_shows_what_is_appended_to_a_log_of_its_root(tmp_path, process_holder, recording_shims):
    pane = LogPane(tmp_path, process_holder, recording_shims.bin_dir)
    pane.write("cron-coder.log", "first", "second")
    assert (tmp_path / "root/logs/cron-coder.log").read_text(encoding="utf-8") == "first\nsecond\n"
    assert pane.lines() == []

    pane.start()
    pane.wait_for("second")

    assert [line.rpartition(" ")[2] for line in pane.lines()] == ["first", "second"]
    assert pane.process.poll() is None
    pane.close()


def test_closing_a_pane_closes_its_terminal(tmp_path, process_holder, recording_shims):
    before = set(os.listdir("/proc/self/fd"))
    pane = LogPane(tmp_path, process_holder, recording_shims.bin_dir)
    assert len(os.listdir("/proc/self/fd")) == len(before) + 2
    pane.close()
    assert set(os.listdir("/proc/self/fd")) == before
