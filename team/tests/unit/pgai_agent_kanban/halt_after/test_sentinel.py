"""Tests of the writer of the HALT-AFTER sentinel: a write that is killed on the way."""

from __future__ import annotations

import pathlib
import signal
import subprocess
import sys

import pytest

from pgai_agent_kanban.halt_after.sentinel import write_halt_after
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

TEAM_DIR = pathlib.Path(__file__).resolve().parents[4]

# Writes the token "coder" for the folder argv[1]; the process is killed where it would call os.<argv[2]>.
KILLED_WRITE = """
import os, signal, sys
from pgai_agent_kanban.halt_after.sentinel import write_halt_after
setattr(os, sys.argv[2], lambda *args, **options: os.kill(os.getpid(), signal.SIGKILL))
write_halt_after(sys.argv[1], "coder")
"""


@pytest.mark.rule("HALT-10")
@pytest.mark.parametrize("killed_at", ["fsync", "replace"], ids=["before-the-text-is-saved", "before-the-swap"])
def test_a_killed_write_leaves_the_old_token(tmp_path, killed_at):
    project = tmp_path / "project"
    project.mkdir()
    write_halt_after(project, "writer")

    result = subprocess.run(
        [sys.executable, "-c", KILLED_WRITE, str(project), killed_at],
        cwd=TEAM_DIR,
        env=build_scrubbed_env(home_dir=tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == -signal.SIGKILL, result.stderr
    assert (project / "HALT-AFTER").read_text(encoding="utf-8") == "writer\n"
