"""Tests of scripts/lint_block_record_sites.py, run over small trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_block_record_sites

SCRIPT = "team/scripts/lib/job.sh"
MODULE = "team/pgai_agent_kanban/job.py"
SHELL_RECORD = 'block_record_write "$status_file" zero_progress CODER\n'
PYTHON_RECORD = 'write_block_record(path, "zero_progress", "CODER")\n'


def _findings(tree: Path, files: dict[str, str]) -> list[tuple[str, int]]:
    """Write *files* below *tree*, run the lint and return the (file, line) of each finding it wrote."""
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    report = tree / "out/findings.json"
    assert lint_block_record_sites.main(["--root", str(tree), "--findings-file", str(report)]) == 0
    return [(finding["file"], finding["line"]) for finding in json.loads(report.read_text(encoding="utf-8"))]


@pytest.mark.rule("TASK-04", "BLOCK-02")
@pytest.mark.parametrize(
    ("name", "write", "record"),
    [
        pytest.param(SCRIPT, 'set_state "$status_file" "BLOCKED"\n', SHELL_RECORD, id="state-writer"),
        pytest.param(
            SCRIPT,
            'if transition_task_state "$task" "$status_file" BLOCKED; then true; fi\n',
            SHELL_RECORD,
            id="state-and-marker-writer",
        ),
        pytest.param(SCRIPT, 'set_block "$status_file" "State" "BLOCKED"\n', SHELL_RECORD, id="section-writer"),
        pytest.param(
            SCRIPT,
            'python3 -m tool set-section --file "$status_file" --section "State" --body "BLOCKED"\n',
            SHELL_RECORD,
            id="section-command",
        ),
        pytest.param(MODULE, 'set_section(path, "State", "BLOCKED")\n', PYTHON_RECORD, id="python-package"),
    ],
)
def test_only_a_blocked_write_without_its_block_record_is_a_finding(tmp_path, name, write, record):
    folder, _slash, base = name.rpartition("/")
    assert _findings(tmp_path, {name: "\n" + write, f"{folder}/recorded_{base}": "\n" + write + record}) == [(name, 2)]


@pytest.mark.rule("TASK-04", "BLOCK-02")
@pytest.mark.parametrize(
    ("name", "write", "record"),
    [
        pytest.param(SCRIPT, 'set_state "$status_file" BLOCKED\n', SHELL_RECORD, id="shell"),
        pytest.param(MODULE, 'set_section(path, "State", "BLOCKED")\n', PYTHON_RECORD, id="python"),
    ],
)
def test_a_record_just_before_the_blocked_write_counts_and_one_far_below_it_does_not(tmp_path, name, write, record):
    folder, _slash, base = name.rpartition("/")
    files = {f"{folder}/before_{base}": record + write, name: write + "\n" * 60 + record}
    assert _findings(tmp_path, files) == [(name, 1)]


@pytest.mark.rule("TASK-04", "BLOCK-02")
def test_every_unrecorded_blocked_write_of_a_file_is_a_finding(tmp_path):
    files = {
        SCRIPT: 'set_state "$first" BLOCKED\nset_state "$second" BLOCKED\n',
        MODULE: 'set_section(first, "State", "BLOCKED")\nset_section(second, "State", "BLOCKED")\n',
    }
    assert sorted(_findings(tmp_path, files)) == [(MODULE, 1), (MODULE, 2), (SCRIPT, 1), (SCRIPT, 2)]


@pytest.mark.rule("TASK-04")
def test_other_states_and_reads_of_the_blocked_state_are_not_findings(tmp_path):
    files = {
        SCRIPT: '# set_state "$status_file" BLOCKED\nset_state "$status_file" DONE\n[[ "$state" == "BLOCKED" ]]\n',
        MODULE: 'if section(text, "State") == "BLOCKED":\n    set_section(path, "State", "BACKLOG")\n',
    }
    assert _findings(tmp_path, files) == []
