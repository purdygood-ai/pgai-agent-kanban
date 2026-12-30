"""Tests of ``scripts/dashboard/lib/pane_readiness.sh``: the first line the dashboard types into a pane."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TAG = "# pgai-agent-kanban-dashboard"
#: The two wraps of a pane's first command; {armed} is the armed folder, {inner} the quoted command.
WRAPS = {
    "armed": "dashboard_pane_wrap_cmd {armed} board.0 {inner}",
    "no-marker": "dashboard_pane_wrap_cmd_no_marker {inner}",
}


@pytest.mark.rule("DASH-19")
@pytest.mark.parametrize("wrap", WRAPS.values(), ids=WRAPS.keys())
def test_a_first_line_empties_histfile_after_its_trap_and_before_its_command(tmp_path: pathlib.Path, wrap: str):
    seen = tmp_path / "seen"
    inner = f'printf %s "${{HISTFILE-unset}}" > {shlex.quote(str(seen))}'
    call = wrap.format(armed=shlex.quote(str(tmp_path)), inner=shlex.quote(inner))
    # A start-up file of the user may have set HISTFILE again after the pane's own empty value.
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"HISTFILE": str(tmp_path / ".bash_history")})

    done = run_bash(
        tmp_path,
        f'source scripts/dashboard/lib/pane_readiness.sh && line="$({call})" && printf %s "$line" && eval "$line"',
        base_env=env,
    )

    assert done.returncode == 0, done.stderr
    line = done.stdout
    assert line.startswith("trap '' USR1; ")
    assert -1 < line.find("; HISTFILE=; ") < line.find(inner)
    assert line.endswith(f" {TAG}")
    assert seen.read_text() == ""
