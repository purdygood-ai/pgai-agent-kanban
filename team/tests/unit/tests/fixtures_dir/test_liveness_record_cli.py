"""Tests of tests/fixtures/liveness_record_cli.py."""

from __future__ import annotations

import subprocess

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.liveness_record_cli import cli_that_keeps_its_record

pytestmark = pytest.mark.rule("TEST-29")


def test_the_cli_waits_for_a_whole_record_and_keeps_a_copy_beside_its_own_pid(tmp_path, process_holder):
    record, seen = tmp_path / "record", tmp_path / "seen"
    cli = process_holder.start(["bash", "-c", cli_that_keeps_its_record(record, seen)])
    wait_until((tmp_path / "seen.never").exists, what="the start of the CLI")
    record.write_text("task=T\n", encoding="utf-8")
    with pytest.raises(subprocess.TimeoutExpired):
        cli.wait(timeout=0.3)
    assert not seen.exists()

    record.write_text(f"task=T\npid={cli.pid}\nboot_id=b\n", encoding="utf-8")

    assert cli.wait(timeout=5) == 0
    assert seen.read_text(encoding="utf-8") == f"cli={cli.pid}\ntask=T\npid={cli.pid}\nboot_id=b\n"
