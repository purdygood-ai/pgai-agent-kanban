"""Tests of scripts/lint_temp_names.py, run over small trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_temp_names


def _findings(tree: Path, script: str, text: str, listed: str = "") -> list[tuple[str, str]]:
    """Run the lint on a tree of one *script* and a name list holding only *listed*; the kind and file of each finding."""
    entries = f"TempName({listed!r}, {script!r}, SELF)," if listed else ""
    files = {
        script: text,
        "team/pgai_agent_kanban/lib/temp_names.py": (
            f"from pgai_agent_kanban.lib.temp_names import SELF, TempName, lookup\n\nTEMP_NAMES = ({entries})\n"
        ),
    }
    for name, content in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    report = tree / "out/temp_names.json"
    assert lint_temp_names.main(["--repo-root", str(tree), "--findings-file", str(report)]) == 0
    return [(found["kind"], found["file"]) for found in json.loads(report.read_text(encoding="utf-8"))]


@pytest.mark.rule("CLEAN-07")
@pytest.mark.parametrize(
    ("script", "line", "pattern"),
    [
        pytest.param(
            "team/scripts/deep-verify.sh", 'words="$(pgai_mktemp new_words)"\n', "new_words.*", id="deep-verify-file"
        ),
        pytest.param("team/scripts/cm/job.sh", 'work="$(pgai_mktemp_d new-work)"\n', "new-work.*", id="bash-folder"),
        pytest.param(
            "team/verification/job.sh", 'report="$(pgai_temp_dir)/new-report"\n', "new-report", id="bash-fixed-name"
        ),
        pytest.param(
            "team/pgai_agent_kanban/job.py",
            "import tempfile\n\nfrom pgai_agent_kanban.lib.temp_root import resolve_temp_root\n\n"
            'WORK = tempfile.mkdtemp(prefix="new-work-", dir=resolve_temp_root())\n',
            "new-work-*",
            id="python-folder",
        ),
    ],
)
def test_a_temp_name_a_script_makes_is_a_finding_until_the_name_list_holds_it(
    tmp_path: Path, script: str, line: str, pattern: str
) -> None:
    text = line if script.endswith(".py") else f"#!/usr/bin/env bash\n{line}"

    assert _findings(tmp_path, script, text) == [("unlisted", script)]
    assert _findings(tmp_path, script, text, listed=pattern) == []
