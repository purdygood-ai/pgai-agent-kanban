"""Tests of scripts/lint_section_parsers.py, run over small trees the test makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import lint_section_parsers
from tests.fixtures.lint_findings import run_main

SCRIPT = "team/scripts/job.sh"
MODULE = "team/pgai_agent_kanban/job.py"
SITE = 'grep -q "^## Notes" "$file"\n'
ENTRY = f"{SCRIPT}\tpresence-check\ttests that the notes exist\t{SITE}"


def _reported(tree: Path, files: dict[str, str], record: str = "") -> list[tuple[str, str, int]]:
    """Run the lint on a tree of *files* and the allowlist *record*; the kind, file and line of each finding."""
    for scan_dir in (*lint_section_parsers.DEFAULT_PYTHON_DIRS, *lint_section_parsers.DEFAULT_BASH_DIRS):
        (tree / scan_dir).mkdir(parents=True, exist_ok=True)
    for name, text in {**files, lint_section_parsers.DEFAULT_ALLOWLIST: record}.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    code, findings = run_main(lint_section_parsers.main, ["--root", str(tree)], tree / "out/section_parsers.json")
    assert code == 0
    return [(found["kind"], found["file"], found["line"]) for found in findings]


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    ("text", "record", "expected"),
    [
        pytest.param(SITE, "", [("unlisted", SCRIPT, 1)], id="no-entry"),
        pytest.param(f"true\n\n  {SITE}", ENTRY, [], id="exactly-the-entry-wherever-it-moved"),
        pytest.param(SITE + SITE, ENTRY, [("unlisted", SCRIPT, 2)], id="more-than-the-entry"),
        pytest.param("true\n", ENTRY, [("stale", SCRIPT, 0)], id="entry-of-a-removed-site"),
        pytest.param(
            SITE.replace("Notes", "State"),
            ENTRY,
            [("unlisted", SCRIPT, 1), ("stale", SCRIPT, 0)],
            id="entry-of-a-changed-site",
        ),
    ],
)
def test_only_a_section_parser_that_differs_from_its_baseline_entry_is_reported(tmp_path, text, record, expected):
    assert _reported(tmp_path, {SCRIPT: text}, record) == expected


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    ("name", "lines"),
    [
        pytest.param(
            MODULE,
            [
                'if line.startswith("## "):',
                'if line.strip() == "## State":',
                'found = re.search(r"^##\\s+State", text, re.MULTILINE)',
                'found = re.match(r"## State", line)',
            ],
            id="python",
        ),
        pytest.param(
            SCRIPT,
            [
                "awk '/^## State$/{getline; print}' \"$file\"",
                'grep -A1 "## State" "$file"',
                'if [[ "$line" == "## State" ]]; then',
                'python3 -m pgai_agent_kanban.task_status read "$file"',
            ],
            id="bash",
        ),
    ],
)
def test_a_heading_is_found_out_however_the_code_matches_it(tmp_path, name, lines):
    reported = _reported(tmp_path, {name: "\n".join(lines) + "\n"})
    assert reported == [("unlisted", name, number) for number in range(1, len(lines) + 1)]


@pytest.mark.rule("LINT-02")
def test_the_section_reader_and_code_that_calls_it_are_not_reported(tmp_path):
    files = {
        "team/pgai_agent_kanban/lib/md_sections.py": 'HEADING = re.compile(r"^## (.+)$")\n',
        "team/scripts/lib/md_field.sh": 'python3 -m pgai_agent_kanban.task_status read "$file"\n',
        MODULE: '"""Not by hand:\nline == "## State"\n"""\nstate = read_section(text, "State")\n',
        SCRIPT: '# grep "^## State" "$file"\nstate="$(read_md_field "$file" State)"\n',
    }
    assert _reported(tmp_path, files) == []
