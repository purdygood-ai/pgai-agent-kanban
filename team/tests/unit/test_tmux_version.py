"""
test_tmux_version.py
====================
pgai_agent_kanban.lib.tmux_version reads the version number out of
``tmux -V`` output, both as a function (the cold image test imports it) and
as a command line (the dashboard launcher runs it):

  * a release, a patch release, a development build and a release
    candidate read as the release they belong to;
  * output with no version number reads as None, and the command line
    prints nothing and exits 1 for it;
  * the command line takes the text as an argument or on stdin.

No tmux is involved: every case passes the text tmux would print.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib.tmux_version import read_tmux_version
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MODULE = "pgai_agent_kanban.lib.tmux_version"

_READABLE = [
    ("tmux 3.3a", (3, 3)),
    ("tmux 3.4", (3, 4)),
    ("tmux next-3.4", (3, 4)),
    ("tmux 3.4-rc", (3, 4)),
    ("tmux 2.8\n", (2, 8)),
    ("3.2a", (3, 2)),
    ("tmux 3", (3, 0)),
]
_UNREADABLE = ["", "tmux", "tmux master", "tmux next"]


@pytest.mark.parametrize(("text", "expected"), _READABLE, ids=[t.strip() for t, _ in _READABLE])
def test_version_word_reads_as_its_release(text: str, expected: tuple[int, int]) -> None:
    assert read_tmux_version(text) == expected


@pytest.mark.parametrize("text", _UNREADABLE, ids=[t or "empty" for t in _UNREADABLE])
def test_output_without_a_version_number_reads_as_none(text: str) -> None:
    assert read_tmux_version(text) is None


def _run(home: pathlib.Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-P", "-m", _MODULE, *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=home, extra_env={"PYTHONPATH": str(_TEAM_DIR)}),
        timeout=30,
    )


@pytest.mark.parametrize(
    ("text", "printed"),
    [("tmux 3.3a", "3.3"), ("tmux 3.4", "3.4"), ("tmux next-3.4", "3.4")],
    ids=["patch-release", "release", "development-build"],
)
def test_command_line_prints_major_dot_minor_from_an_argument_or_stdin(
    tmp_path: pathlib.Path, text: str, printed: str
) -> None:
    for result in (_run(tmp_path, text), _run(tmp_path, stdin=f"{text}\n")):
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"{printed}\n"


def test_command_line_prints_nothing_and_exits_one_when_no_version_can_be_read(tmp_path: pathlib.Path) -> None:
    result = _run(tmp_path, "tmux master")
    assert result.returncode == 1
    assert result.stdout == ""
