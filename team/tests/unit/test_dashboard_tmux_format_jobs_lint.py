"""
test_dashboard_tmux_format_jobs_lint.py
=======================================
team/scripts/dashboard/lint_tmux_format_jobs.py reports a tmux option a
dashboard script sets whose value runs a #() job -- tmux re-runs such a job
on almost every redraw, once per attached client -- or expands, with #{T:}
or #{E:}, an option no escaping renderer writes.

Pinned here:
  * the shipped dashboard scripts pass (exit 0);
  * a seeded `#(echo hi)` in status-right fails (exit 1), naming the file
    and line, with the dual-channel error/message/remedy block;
  * a #() in a comment, a #() outside any tmux option setter, and a
    set-hook line are not findings; a backslash-continued setter is one;
  * #{T:} / #{E:} (alone or among ;-joined modifiers) of any option but an
    escaped one is a finding under its own error key; create.sh's
    #{T:@pgai_status_bottom}, other modifiers and comments are not; a line
    with both a #() job and an unescaped #{T:} is reported as both.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LINT = _TEAM_DIR / "scripts" / "dashboard" / "lint_tmux_format_jobs.py"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_LINT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_shipped_dashboard_scripts_pass() -> None:
    result = _run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_seeded_format_job_in_status_right_fails(tmp_path: pathlib.Path) -> None:
    script = tmp_path / "seeded.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        'tmux set-option -g status-left "#[fg=cyan]#S"\n'
        'tmux set-option -g status-right "#(echo hi)"\n',
        encoding="utf-8",
    )
    result = _run("--path", str(script))
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{script}:3:" in result.stderr, result.stderr
    assert "status-right" in result.stderr
    for field in ("error:   dashboard.tmux-format-job", "message: ", "remedy:  "):
        assert field in result.stderr, result.stderr


@pytest.mark.parametrize(
    ("body", "findings"),
    [
        ('# tmux set-option -g status-right "#(echo hi)"\n', 0),
        ('echo "a #(literal) outside tmux"\n', 0),
        ("tmux set-hook -g client-attached \"run-shell '#(echo hi)'\"\n", 0),
        ('tmux setw -g window-status-format "#(date)"\n', 1),
        ('tmux set-option -t "$S" -g "status-format[2]" \\\n  "#[bg=red]#(cmd)#[default]"\n', 1),
        ('tmux select-pane -t "$P" -T "#(hostname)"\n', 1),
    ],
    ids=["comment", "not-a-tmux-option", "set-hook", "setw", "continued-line", "pane-title"],
)
def test_only_tmux_option_setters_are_findings(tmp_path: pathlib.Path, body: str, findings: int) -> None:
    script = tmp_path / "case.sh"
    script.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    result = _run("--path", str(tmp_path))
    assert result.returncode == (1 if findings else 0), result.stdout + result.stderr
    assert result.stderr.count("#() job in a tmux option") == findings, result.stderr


def test_missing_path_is_a_usage_error(tmp_path: pathlib.Path) -> None:
    result = _run("--path", str(tmp_path / "absent"))
    assert result.returncode == 2
    assert "no such file or directory" in result.stderr


@pytest.mark.parametrize(
    ("body", "findings"),
    [
        ('tmux set-option -t "$S" "status-format[2]" "#[bg=#1a1a1a]#{T:@pgai_status_bottom}#[default]"\n', 0),
        ('tmux set-option -t "$S" status-right "#{T:@other}"\n', 1),
        ('tmux set-option -t "$S" status-right "#{E:status-left}"\n', 1),
        ('tmux set-option -t "$S" status-right "#{T;=40:@other}"\n', 1),
        ('tmux set-option -t "$S" status-right "#{T:#{@other}}"\n', 1),
        ('tmux set-option -t "$S" status-right \\\n  "#{T:@other}"\n', 1),
        ('tmux select-pane -t "$P" -T "#{E:@title}"\n', 1),
        ('# tmux set-option -t "$S" status-right "#{T:@other}"\n', 0),
        ('echo "#{T:@other} outside tmux"\n', 0),
        ('tmux set-option -t "$S" status-right "#{t:window_activity} #{W:#{window_name}} #{@other}"\n', 0),
    ],
    ids=[
        "escaped-option",
        "T-of-other-option",
        "E-of-other-option",
        "T-among-modifiers",
        "T-of-a-nested-format",
        "continued-line",
        "pane-title",
        "comment",
        "not-a-tmux-option",
        "other-modifiers",
    ],
)
def test_double_expansion_of_an_unescaped_option_is_a_finding(
    tmp_path: pathlib.Path, body: str, findings: int
) -> None:
    script = tmp_path / "case.sh"
    script.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    result = _run("--path", str(tmp_path))
    assert result.returncode == (1 if findings else 0), result.stdout + result.stderr
    assert result.stderr.count("of an unescaped option") == findings, result.stderr
    assert result.stderr.count("error:   dashboard.tmux-format-unescaped") == findings, result.stderr
    assert "#() job in a tmux option" not in result.stderr, result.stderr


def test_a_job_and_an_unescaped_expansion_on_one_line_are_both_reported(tmp_path: pathlib.Path) -> None:
    script = tmp_path / "both.sh"
    script.write_text(
        '#!/usr/bin/env bash\ntmux set-option -t "$S" status-right "#{T:@other} #(date)"\n', encoding="utf-8"
    )
    result = _run("--path", str(script))
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{script}:2: #() job in a tmux option" in result.stderr, result.stderr
    assert f"{script}:2: #{{T:}}/#{{E:}} of an unescaped option" in result.stderr, result.stderr
    for field in ("error:   dashboard.tmux-format-job", "error:   dashboard.tmux-format-unescaped"):
        assert field in result.stderr, result.stderr
