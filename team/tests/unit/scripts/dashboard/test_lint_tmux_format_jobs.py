"""Tests of scripts/dashboard/lint_tmux_format_jobs.py, run over small scripts the test makes."""

from __future__ import annotations

import re

import pytest

from scripts.dashboard import lint_tmux_format_jobs

SHELL_JOBS = """\
tmux set-option -t "$session" "status-format[2]" "#(bar.sh)"
tmux set -g status-right "load #(uptime)"
tmux set-window-option pane-border-format "#(title.sh)"
tmux setw window-status-format "#(name.sh)"
tmux select-pane -t "$pane" -T "#(title.sh)"
tmux set-option -t "$session" "status-format[1]" \\
  "#(bar.sh)"
"""
SECOND_EXPANSIONS = """\
tmux set-option status-left "#{T:@notice}"
tmux set-option status-left "#{E:@notice}"
tmux set-option status-left "#{T;=40:@notice}"
tmux select-pane -T "#{E:@notice}"
"""
ALLOWED = """\
tmux set-option "status-format[2]" "#{T:@pgai_status_bottom}"
tmux set-option "status-format[1]" "#{@notice} #{=40:@notice}"
# tmux set-option status-right "#(uptime)"
"""


@pytest.mark.rule("DASH-15")
@pytest.mark.parametrize(
    ("text", "exit_status", "lines"),
    [
        pytest.param(SHELL_JOBS, 1, {1, 2, 3, 4, 5, 6}, id="shell-job"),
        pytest.param(SECOND_EXPANSIONS, 1, {1, 2, 3, 4}, id="second-expansion-of-unescaped-text"),
        pytest.param(ALLOWED, 0, set(), id="one-expansion-or-escaped-text"),
    ],
)
def test_each_tmux_option_that_could_run_a_shell_job_is_reported(tmp_path, capsys, text, exit_status, lines):
    script = tmp_path / "lib/segment.sh"
    script.parent.mkdir()
    script.write_text(text, encoding="utf-8")

    assert lint_tmux_format_jobs.main(["--path", str(tmp_path)]) == exit_status
    reported = capsys.readouterr().err
    assert {int(number) for number in re.findall(r"segment\.sh:(\d+)", reported)} == lines
