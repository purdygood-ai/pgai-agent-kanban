"""Tests of tests/fixtures/recording_shims.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.real_command import wake_git_guard as wake_git_guard  # the fixture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("TEST-29")


def _run(tmp_path: pathlib.Path, shims, script: str) -> BashResult:
    return run_bash(
        tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=[shims.bin_dir]), cwd=tmp_path
    )


def test_a_shim_answers_as_told_and_records_each_argument_whole(recording_shims, tmp_path: pathlib.Path):
    gh = recording_shims.add("gh", stdout="50% 'done'\n", stderr="warned\n", exit_code=3)
    result = _run(tmp_path, recording_shims, "gh one 'two words' '' $'two\\nlines'; gh")
    assert (result.returncode, result.stdout, result.stderr) == (3, "50% 'done'\n" * 2, "warned\n" * 2)
    assert gh.calls == [["one", "two words", "", "two\nlines"], []]


def test_shims_that_run_a_command_are_recorded_in_call_order(recording_shims, tmp_path: pathlib.Path):
    base = recording_shims.add("basename", passthrough=True)
    recording_shims.add("save", body='cat > "$1"')
    result = _run(tmp_path, recording_shims, "echo text | save out.txt; cat out.txt; basename /a/b")
    assert result.stdout == "text\nb\n"
    assert recording_shims.calls == [("save", ["out.txt"]), ("basename", ["/a/b"])]
    assert base.calls == [["/a/b"]]


def test_a_shim_placed_at_a_link_leaves_the_linked_file_alone(recording_shims, tmp_path: pathlib.Path):
    real = tmp_path / "real.sh"
    real.write_text("echo real\n")
    callee = tmp_path / "tree" / "callee.sh"
    callee.parent.mkdir()
    callee.symlink_to(real)
    shim = recording_shims.add("callee.sh", at=callee, stdout="stub\n")
    assert _run(tmp_path, recording_shims, f"bash '{callee}' --x").stdout == "stub\n"
    assert shim.calls == [["--x"]]
    assert real.read_text() == "echo real\n"


@pytest.mark.rule("TEST-30")
def test_a_git_shim_that_passes_through_reaches_git_once_with_the_git_guard_first_on_path(
    recording_shims, tmp_path: pathlib.Path, wake_git_guard
):
    git = recording_shims.add("git", passthrough=True)
    result = run_bash(
        tmp_path,
        "git --version",
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=[recording_shims.bin_dir]),
        cwd=tmp_path,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("git version ")
    assert git.calls == [["--version"]]
