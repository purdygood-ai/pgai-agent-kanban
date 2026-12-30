"""Tests of ``scripts/lib/wake_batch_precheck.sh``: what a firing decides before it starts any batch.

The decisions are read from the functions where one file more or less makes the
difference, and from a real ``wake-batch.sh`` firing where the rule is about
what the firing starts, writes and prints.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.wake_batch_firing import Firing, firing_line
from tests.unit.shell_harness import run_bash

A = "project-a"
_CHAIN_ROLES = ("pm", "coder", "writer", "tester", "cm", "po")
# The programs the bootstrap of wake-batch.sh runs to find the root and itself.
_BOOTSTRAP = ("readlink", "dirname", "realpath")
_HOUR = 3600

needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root can read a file whatever its mode")


def _files(folder: pathlib.Path) -> dict[str, tuple[int, bytes]]:
    """Every path under *folder*: its modification time, and a file's bytes."""
    return {
        str(path.relative_to(folder)): (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else b"")
        for path in folder.rglob("*")
        if os.access(path, os.R_OK)
    }


@pytest.fixture
def firing(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Firing:
    return Firing(two_project_root, tmp_path)


@pytest.mark.rule("WAKE-09")
@pytest.mark.parametrize("registry_mode", [0o644, 0o000], ids=["registry readable", "registry unreadable"])
def test_a_global_halt_ends_every_chain_roles_firing_at_its_one_line(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims, registry_mode: int
) -> None:
    for program in _BOOTSTRAP:
        recording_shims.add(program, passthrough=True)
    halt = two_project_root / "HALT"
    halt.touch()
    temp = tmp_path / "temp"
    (two_project_root / "projects.cfg").chmod(registry_mode)
    before = _files(two_project_root)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp)},
    )

    for role in _CHAIN_ROLES:
        # No program but the bootstrap's is on PATH: a sleep, a python3 or a batch would fail the firing.
        script = f"PATH='{recording_shims.bin_dir}' /bin/bash scripts/wake-batch.sh --agent={role} --sleep=50"
        result = run_bash(tmp_path, script, base_env=env)

        assert (result.returncode, result.stderr) == (0, "")
        assert firing_line(result, role) == f'done: completed=0 reason="HALT present at {halt}"'
        assert len(result.stdout.splitlines()) == 1

    assert _files(two_project_root) == before
    assert not temp.exists()


@pytest.mark.rule("WAKE-11")
def test_a_halted_project_gets_one_batch_and_one_more_after_its_release_state_changes(firing: Firing) -> None:
    halt = firing.project / "HALT"
    halt.touch()

    assert firing.fires_a_batch()
    recorded = firing.ledger
    assert len(recorded) == 1
    before = _files(firing.root)

    assert firing.fire() == f'done: completed=0 reason="HALT present at {halt}"'
    assert _files(firing.root) == before

    (firing.project / "release-state.md").write_text("# Release State\n\n## Active RC\nv0.2.0\n", encoding="utf-8")

    assert firing.fires_a_batch()
    assert firing.ledger[:1] == recorded
    assert len(firing.ledger) == 2
    assert not firing.fires_a_batch()


def _decides_to_skip(tmp_path: pathlib.Path, root: pathlib.Path, function: str, **extra_env: str) -> bool:
    """Whether *function* tells a coder firing to start no batch for project-a."""
    script = f'source scripts/lib/wake_batch_precheck.sh; {function} "$ROOT" coder {A} && echo skip || echo full'
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"ROOT": str(root)} | extra_env)
    result = run_bash(tmp_path, script, base_env=env)
    assert result.stderr == ""
    assert result.stdout in ("skip\n", "full\n")
    return result.stdout == "skip\n"


@pytest.mark.rule("WAKE-11")
@pytest.mark.parametrize(
    ("stale", "skipped"),
    [
        (None, True),
        (f"projects/{A}/HALT", False),
        (f"projects/{A}/release-state.md", False),
        ("kanban.cfg", False),
        ("projects.cfg", False),
        ("no marker", False),
    ],
    ids=["current", "newer HALT", "newer release state", "newer kanban.cfg", "newer projects.cfg", "no marker"],
)
def test_a_halted_project_is_skipped_only_while_its_marker_is_newer_than_what_it_covers(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, fixed_clock, stale: str | None, skipped: bool
) -> None:
    covered = [f"projects/{A}/HALT", f"projects/{A}/release-state.md", "kanban.cfg", "projects.cfg"]
    (two_project_root / covered[0]).touch()
    for name in covered:
        at = fixed_clock.epoch + (1 if name == stale else -_HOUR)
        os.utime(two_project_root / name, (at, at))
    marker = two_project_root / f"locks/wake-halt-coder-{A}.stamp"
    if stale != "no marker":
        marker.touch()
        os.utime(marker, (fixed_clock.epoch, fixed_clock.epoch))

    assert _decides_to_skip(tmp_path, two_project_root, "wake_batch_precheck_project_halt") == skipped


class IdleStamp:
    """An idle stamp of project-a's coder over three inputs, its pass begun one minute before the fixed clock."""

    def __init__(self, root: pathlib.Path, now: int) -> None:
        self.started = now - 60
        self.path = root / f"locks/wake-idle-coder-{A}.stamp"
        self.folder = root / "projects" / A / "bugs"
        self.folder.mkdir(exist_ok=True)
        self.file = self.folder / "BUG-0001.md"
        self.file.write_text("a bug\n", encoding="utf-8")
        self.config = root / "kanban.cfg"
        for path in (self.file, self.folder, self.config):
            self.set_time(path, self.started - _HOUR)
        self.write(f"{now + 60}\n{self.folder}\n{self.file}\n{self.config}\n")

    def write(self, text: str) -> None:
        """Give the stamp *text* and the time a stamp carries: one second before its pass began."""
        self.path.write_text(text, encoding="utf-8")
        self.set_time(self.path, self.started - 1)

    def expire_at(self, epoch: int) -> None:
        self.write(f"{epoch}\n" + self.path.read_text(encoding="utf-8").split("\n", 1)[1])

    @staticmethod
    def set_time(path: pathlib.Path, epoch: int) -> None:
        os.utime(path, (epoch, epoch))


@pytest.mark.rule("WAKE-12")
def test_an_unexpired_stamp_with_no_input_missing_or_newer_skips_the_project(two_project_root, tmp_path, fixed_clock):
    IdleStamp(two_project_root, fixed_clock.epoch)

    assert _decides_to_skip(tmp_path, two_project_root, "wake_batch_precheck_idle_skip", **fixed_clock.env)


def _move_in_an_old_file(stamp: IdleStamp) -> None:
    old = stamp.path.with_name("old.md")
    old.write_text("an old bug\n", encoding="utf-8")
    stamp.set_time(old, stamp.started - 2 * _HOUR)
    old.rename(stamp.folder / "BUG-0002.md")


_FULL_PASS_CASES = {
    "an input changed in the second the pass began": lambda stamp: stamp.set_time(stamp.config, stamp.started),
    "an input is missing": lambda stamp: stamp.config.unlink(),
    "a file was moved in with an old time": _move_in_an_old_file,
    "expired": lambda stamp: stamp.expire_at(stamp.started + 60),
    "no stamp": lambda stamp: stamp.path.unlink(),
    "empty stamp": lambda stamp: stamp.write(""),
    "stamp cut short": lambda stamp: stamp.write(stamp.path.read_text(encoding="utf-8")[:-4]),
    "stamp without an expiry": lambda stamp: stamp.write(f"soon\n{stamp.file}\n"),
}


@pytest.mark.rule("WAKE-12")
def test_a_changed_input_or_an_expired_or_unreadable_stamp_gives_a_full_pass(two_project_root, tmp_path, fixed_clock):
    skipped = []
    for case, change in _FULL_PASS_CASES.items():
        stamp = IdleStamp(two_project_root, fixed_clock.epoch)
        change(stamp)
        if _decides_to_skip(tmp_path, two_project_root, "wake_batch_precheck_idle_skip", **fixed_clock.env):
            skipped.append(case)
        stamp.path.unlink(missing_ok=True)
        stamp.config.touch()

    assert skipped == []


@needs_file_permissions
@pytest.mark.rule("WAKE-12")
def test_a_stamp_the_firing_may_not_read_gives_a_full_pass(two_project_root, tmp_path, fixed_clock):
    IdleStamp(two_project_root, fixed_clock.epoch).path.chmod(0)

    assert not _decides_to_skip(tmp_path, two_project_root, "wake_batch_precheck_idle_skip", **fixed_clock.env)


@pytest.mark.rule("WAKE-12")
def test_three_firings_of_an_idle_project_are_one_pass_and_two_skips_until_an_input_changes(firing: Firing) -> None:
    before = _files(firing.project)

    assert firing.fires_a_batch()
    after = _files(firing.project)
    assert {name: seen for name, seen in after.items() if name in before} == before, "the idle pass rewrote an input"

    for _ in range(2):
        line = firing.fire()
        assert line.startswith('done: completed=0 reason="')
        assert f"project {A} (idle stamp {firing.stamp})" in line

    firing.queue_line("")

    assert firing.fires_a_batch()


@pytest.mark.rule("WAKE-12")
def test_a_pass_that_leaves_an_open_entry_is_followed_by_another_full_pass(firing: Firing) -> None:
    task = firing.project / "tasks/CODER-20260115-001-parked"
    task.mkdir()
    (task / "README.md").write_text("# Parked\n\n## Role\nCODER\n\n## Prerequisites\n- none\n", encoding="utf-8")
    (task / "status.md").write_text(
        "# Status\n\n## State\nBLOCKED\n\n## Blockers\nan operator's answer\n\n## Needs Human\nyes\n", encoding="utf-8"
    )
    firing.queue_line(f"- [B] {task.name}")
    firing.age()

    assert [firing.fires_a_batch() for _ in range(2)] == [True, True]


@pytest.mark.rule("WAKE-12")
def test_zero_idle_minutes_give_every_firing_a_full_pass(firing: Firing) -> None:
    firing.set_idle_minutes(0)
    firing.age()

    assert [firing.fires_a_batch() for _ in range(2)] == [True, True]
    assert not firing.stamp.exists()


@pytest.mark.rule("WAKE-12")
def test_zero_idle_minutes_in_the_environment_give_a_full_pass_whatever_the_stamp_says(
    two_project_root, tmp_path, fixed_clock
):
    IdleStamp(two_project_root, fixed_clock.epoch)
    skips = {
        minutes: _decides_to_skip(
            tmp_path,
            two_project_root,
            "wake_batch_precheck_idle_skip",
            IDLE_FULL_PASS_MINUTES=minutes,
            **fixed_clock.env,
        )
        for minutes in ("10", "0")
    }

    assert skips == {"10": True, "0": False}
