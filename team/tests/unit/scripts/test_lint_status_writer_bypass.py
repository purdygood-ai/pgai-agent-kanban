"""Tests of scripts/lint_status_writer_bypass.py, run over small trees the test makes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import lint_status_writer_bypass

SECTIONS = ("State", "Needs Human", "Summary", "Blockers")
SCRIPT = "scripts/job.sh"
MODULE = "pgai_agent_kanban/lib/job.py"
READS = """# sed -i '/^## State$/{n;s/.*/DONE/;}' "$status_file"
state="$(awk '/^## State$/{getline; print; exit}' "$status_file")"
grep -A1 '^## Needs Human$' "$status_file"
bash scripts/task-status.sh --project demo --key "$task" --state DONE --summary "Done."
"""


@pytest.fixture
def lint(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Write files below a team folder and lint it: the exit status and the (file, line) pairs it names."""

    def run(files: dict[str, str]) -> tuple[int, list[tuple[str, int]]]:
        for name, text in {SCRIPT: "true\n", MODULE: "", **files}.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        status = lint_status_writer_bypass.main(["--team-dir", str(tmp_path)])
        named = re.findall(rf"{re.escape(str(tmp_path.resolve()))}/(\S+?):(\d+):", capsys.readouterr().out)
        return status, [(name, int(line)) for name, line in named]

    return run


@pytest.mark.rule("TASK-04")
@pytest.mark.parametrize(
    ("name", "edit"),
    [
        pytest.param(
            SCRIPT, "sed -i '/^## {section}$/{{n;s/.*/none/;}}' \"$status_file\"\n", id="in-place-in-a-script"
        ),
        pytest.param(MODULE, 'text = re.sub(r"## {section}\\n.*", "", text)\n', id="regex-in-the-package"),
    ],
)
def test_a_direct_edit_of_any_of_the_four_sections_is_a_finding(lint, name, edit):
    text = "".join(edit.format(section=section) for section in SECTIONS)
    assert lint({name: text}) == (1, [(name, line) for line in range(1, 5)])


@pytest.mark.rule("TASK-04")
def test_an_edit_with_the_long_in_place_option_is_a_finding(lint):
    edit = "sed --in-place '/^## State$/{n;s/.*/DONE/;}' \"$status_file\"\n"
    assert lint({SCRIPT: edit}) == (1, [(SCRIPT, 1)])


@pytest.mark.rule("TASK-04")
def test_an_edit_written_over_several_lines_is_a_finding(lint):
    edit = 'text = re.sub(\n    r"(## State\\n)\\S+",\n    r"\\1DONE",\n    text,\n)\n'
    assert lint({MODULE: edit}) == (1, [(MODULE, 2)])


@pytest.mark.rule("TASK-04")
def test_reads_edits_of_other_sections_and_the_status_writer_itself_are_not_findings(lint):
    files = {
        SCRIPT: READS,
        "scripts/other.sh": "sed -i '/^## Artifacts$/d' \"$status_file\"\n",
        MODULE: 'state = re.search(r"## State\\n(\\S+)", text)\n',
        "pgai_agent_kanban/task_status.py": 'text = re.sub(r"## State\\n.*", "", text)\n',
    }
    assert lint(files) == (0, [])
