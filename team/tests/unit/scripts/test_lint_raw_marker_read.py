"""Tests of scripts/lint_raw_marker_read.py, run over small trees the test makes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import lint_raw_marker_read

GUARDS = "scripts/lib/discovery_guards.sh"
DRIVER = "scripts/lib/discovery.sh"


@pytest.fixture
def lint(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Write the discovery scripts and lint them: the exit status and the (file, line) pairs it names."""

    def run(files: dict[str, str]) -> tuple[int, list[tuple[str, int]]]:
        for name, text in {GUARDS: "true\n", DRIVER: "true\n", **files}.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        status = lint_raw_marker_read.main(["--team-dir", str(tmp_path)])
        named = re.findall(rf"{re.escape(str(tmp_path.resolve()))}/(\S+?):(\d+):", capsys.readouterr().out)
        return status, [(name, int(line)) for name, line in named]

    return run


@pytest.mark.rule("TASK-04")
@pytest.mark.parametrize("name", [GUARDS, DRIVER])
@pytest.mark.parametrize(
    "read",
    [
        pytest.param(r"""marker="$(sed -E 's/^- \[([^]]*)\].*/\1/' <<<"$line")" """, id="taken-out-of-the-line"),
        pytest.param(r"""grep -qE '^- \[x\] ' "$backlog_file" && return 0""", id="one-marker"),
        pytest.param(r"""grep -qE '^- \[.\] ' "$backlog_file" && return 0""", id="any-one-character"),
    ],
)
def test_a_decision_on_a_raw_marker_is_a_finding(lint, name, read):
    assert lint({name: f"idle() {{\n    {read}\n}}\n"}) == (1, [(name, 2)])


@pytest.mark.rule("TASK-04")
def test_every_raw_marker_decision_of_a_file_is_a_finding_of_its_own(lint):
    reads = r"""grep -qE '^- \[x\] ' "$backlog_file" && return 0
true
grep -qE '^- \[.\] ' "$backlog_file" && return 1
"""
    assert lint({GUARDS: reads}) == (1, [(GUARDS, 1), (GUARDS, 3)])


@pytest.mark.rule("TASK-04")
def test_taking_the_task_id_of_a_queue_line_and_reading_its_state_is_not_a_finding(lint):
    text = r"""# A line reads \[x\] once its task is done.
task="$(sed -E 's/^- \[[^]]*\] +([^ ]+).*/\1/' <<<"$line")"
state="$(awk '/^## State$/{getline; print; exit}' "$tasks_dir/$task/status.md")"
[[ "$state" == "DONE" ]] && return 0
"""
    assert lint({GUARDS: text}) == (0, [])
