"""Tests of tests/fixtures/fixed_clock.py."""

from __future__ import annotations

import datetime
import pathlib
import time
import types

import pytest

from tests.fixtures.fixed_clock import FixedClock
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("TEST-29")


def test_bash_reads_the_fixed_instant_everywhere(fixed_clock, tmp_path: pathlib.Path):
    assert (fixed_clock.epoch, fixed_clock.iso) == (1768478400, "2026-01-15T12:00:00Z")
    assert fixed_clock.now == datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC)
    asked = {
        "date +%s": "1768478400",
        "date -u +%Y-%m-%dT%H:%M:%SZ": "2026-01-15T12:00:00Z",
        "date -Iseconds": "2026-01-15T12:00:00+00:00",
        "echo $EPOCHSECONDS": "1768478400",
        "bash -c 'date +%F'": "2026-01-15",
        "date -u -d '-7 days' +%F": "2026-01-08",
        "date --date='1 hour ago' +%T": "11:00:00",
        "date -d 'tomorrow 08:30' -Iseconds": "2026-01-16T08:30:00+00:00",
        "date -d 2025-12-31T23:59:59Z +%s": "1767225599",
        "date -d @60 +%T": "00:01:00",
        "date -d 'no date' 2>/dev/null || echo refused": "refused",
    }
    result = run_bash(tmp_path, "\n".join(asked), extra_env=fixed_clock.env)
    assert dict(zip(asked, result.stdout.splitlines(), strict=True)) == asked


def test_a_frozen_module_reads_the_fixed_instant_until_the_test_ends(tmp_path: pathlib.Path):
    module = types.ModuleType("reads_the_clock")
    exec("import datetime as dt, time\nfrom datetime import datetime, date\n", module.__dict__)
    with pytest.MonkeyPatch.context() as patches:
        clock = FixedClock(tmp_path, patches)
        clock.freeze(module)
        assert module.dt.datetime.now(datetime.UTC) == module.datetime.now(datetime.UTC) == clock.now
        assert module.datetime.now() == datetime.datetime.fromtimestamp(clock.epoch)
        assert module.date.today() == module.datetime.now().date()
        assert module.time.time() == clock.epoch
        assert isinstance(clock.now, module.datetime)
        assert not isinstance(clock.iso, module.datetime)
    assert module.time is time
    assert module.datetime is datetime.datetime
