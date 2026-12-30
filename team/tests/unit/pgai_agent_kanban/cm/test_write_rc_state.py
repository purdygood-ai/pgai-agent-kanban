"""Tests of team/pgai_agent_kanban/cm/write_rc_state.py: the release-state fields and the per-RC record."""

from __future__ import annotations

import errno
import json
import os
import pathlib
import sys

import pytest

from pgai_agent_kanban.cm import write_rc_state
from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.archive_sandbox import ArchiveSandbox

SHIPPED = "v1.10.0"
CLOSED_AT = "2026-01-15T12:00:00Z"


@pytest.mark.rule("REL-12")
@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        pytest.param("none", SHIPPED, id="first-release"),
        pytest.param("v1.9.0", SHIPPED, id="lower-as-a-version-not-as-text"),
        pytest.param("v2.0.0", "v2.0.0", id="higher-is-kept"),
    ],
)
def test_the_release_clears_the_active_rc_and_only_ever_raises_last_released(
    tmp_path, monkeypatch: pytest.MonkeyPatch, recorded, expected
):
    state = ArchiveSandbox(tmp_path).set_release_state(active_rc=SHIPPED, last_released=recorded)
    argv = ["write_rc_state.py", "release-state", str(state), "--active-rc", "none", "--raise-last-released", SHIPPED]
    monkeypatch.setattr(sys, "argv", argv)

    write_rc_state.main()

    assert read_state_field(str(state), "Active RC") == "none"
    assert read_state_field(str(state), "Last Released") == expected


@pytest.mark.rule("REL-12")
@pytest.mark.parametrize("closing", ["ship", "cancel"])
def test_a_failed_close_of_the_per_rc_record_leaves_the_old_record_whole(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, closing
):
    record = tmp_path / "release-state" / f"{SHIPPED}.json"
    record.parent.mkdir()
    record.write_text(json.dumps({"rc": SHIPPED, "outcome": "in_progress"}), encoding="utf-8")
    before = record.read_bytes()

    def disk_full(*_args: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "fsync", disk_full)
    with pytest.raises(OSError, match=os.strerror(errno.ENOSPC)):
        getattr(write_rc_state, f"write_{closing}")(str(record), SHIPPED, CLOSED_AT)

    assert record.read_bytes() == before
    assert list(record.parent.iterdir()) == [record]


@pytest.mark.rule("REL-12")
def test_clearing_the_rc_fields_as_a_cancel_does_leaves_last_released_as_it_was(tmp_path: pathlib.Path):
    state = ArchiveSandbox(tmp_path).set_release_state(active_rc=SHIPPED, last_released="v1.9.0")
    cleared = dict.fromkeys(("Active RC", "RC Opened At", "RC Opened By Task"), "none")

    write_rc_state.update_release_state_fields(str(state), cleared)

    assert {field: read_state_field(str(state), field) for field in cleared} == cleared
    assert read_state_field(str(state), "Last Released") == "v1.9.0"
