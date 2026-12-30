"""Tests of scripts/lint_python_duplicates.py, run over small trees the test makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import lint_python_duplicates
from tests.fixtures.lint_findings import run_main

SCRIPT = "team/scripts/job.py"
COPY = "def _parse_iso(text):\n    return text\n"
ENTRY = f"iso-parse {SCRIPT} _parse_iso"

SHARED_BODY = """\
def load_rows(path):
    rows = []
    for line in path.read_text().splitlines():
        if line.strip():
            rows.append(line.split(","))
    return rows
"""
SAME_BODY_RESTYLED = '''\
def read_table(source: object) -> list:
    """Read the table."""
    rows = []  # one list per line
    for line in source.read_text().splitlines():
        if line.strip():
            rows.append(
                line.split(","),
            )
    return rows
'''

INI_COPY = "import configparser\n\nPARSER = configparser.ConfigParser()\n"
STATE_COPY = 'import re\n\nSTATE = re.compile(r"^## State\\s*$")\n'
OWNED_HELPERS = {
    "team/pgai_agent_kanban/lib/atomic_write.py": "def atomic_write(path):\n    return path\n",
    "team/pgai_agent_kanban/api/validation.py": "def _has_traversal(path):\n    return path\n",
    "team/pgai_agent_kanban/lib/semver.py": "def __parse_version(text):\n    return text\n",
    "team/pgai_agent_kanban/lib/timeutil.py": "def _parse_iso(text):\n    return text\n",
    "team/pgai_agent_kanban/lib/md_sections.py": "def read_section(text):\n    return text\n",
    "team/pgai_agent_kanban/lib/ini.py": INI_COPY,
    "team/pgai_agent_kanban/task_status.py": STATE_COPY,
}


def _reported(tree: Path, files: dict[str, str], record: str = "") -> list[tuple[str, str]]:
    """Run the lint on a tree of *files* and the baseline *record*; the kind and file of each finding."""
    for scan_root in lint_python_duplicates.DEFAULT_SCAN_ROOTS:
        (tree / scan_root).mkdir(parents=True)
    for name, text in {**files, lint_python_duplicates.DEFAULT_ALLOWLIST: record}.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    code, findings = run_main(lint_python_duplicates.main, ["--root", str(tree)], tree / "out/python_duplicates.json")
    assert code == 0
    return [(found["kind"], found["file"]) for found in findings]


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    ("text", "record", "expected"),
    [
        pytest.param(COPY, "", [("unlisted", SCRIPT)], id="no-entry"),
        pytest.param(COPY + COPY, f"{ENTRY} 1\n", [("above", SCRIPT)], id="more-than-the-entry"),
        pytest.param(COPY, f"{ENTRY} 1\n", [], id="exactly-the-entry"),
        pytest.param(COPY, f"{ENTRY} 2\n", [("below", SCRIPT)], id="fewer-than-the-entry"),
        pytest.param("", f"{ENTRY} 1\n", [("below", SCRIPT)], id="entry-of-a-removed-copy"),
    ],
)
def test_only_a_helper_copy_that_differs_from_its_baseline_entry_is_reported(tmp_path, text, record, expected):
    assert _reported(tmp_path, {SCRIPT: text}, record) == expected


@pytest.mark.rule("LINT-02")
def test_a_new_copy_of_a_recorded_function_body_is_the_only_one_reported(tmp_path):
    files = {
        "team/scripts/first.py": SHARED_BODY,
        "team/pm-agent/second.py": SHARED_BODY,
        "team/pgai_agent_kanban/third.py": SAME_BODY_RESTYLED,
    }
    record = "duplicate-body team/scripts/first.py load_rows 1\nduplicate-body team/pm-agent/second.py load_rows 1\n"
    assert _reported(tmp_path, files, record) == [("unlisted", "team/pgai_agent_kanban/third.py")]


@pytest.mark.rule("LINT-02")
def test_each_owned_helper_is_reported_outside_its_owning_module_and_not_in_it(tmp_path):
    copies = {f"team/scripts/copy_{Path(owner).name}": text for owner, text in OWNED_HELPERS.items()}
    reported = _reported(tmp_path, {**OWNED_HELPERS, **copies})
    assert sorted(reported) == sorted(("unlisted", copy) for copy in copies)
