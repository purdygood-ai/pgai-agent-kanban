"""Tests of scripts/check_breakage_class.py, run over a small tree the test makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import check_breakage_class


@pytest.fixture
def team(tmp_path: Path) -> Path:
    """A team/ folder with a package of two modules that import each other's names correctly."""
    root = tmp_path / "team"
    package = root / "pgai_agent_kanban/lib"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").touch()
    (package / "__init__.py").touch()
    (package / "semver.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package / "ini.py").write_text("from .semver import VALUE\nfrom ..lib import semver\n", encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts/job.py").write_text("import pgai_agent_kanban.lib.ini\nimport os\n", encoding="utf-8")
    (root / "scripts/job.sh").write_text("if true; then\n  echo ok\nfi\n", encoding="utf-8")
    return root


@pytest.mark.rule("TEST-03")
def test_a_tree_that_parses_and_whose_imports_resolve_passes(team):
    assert check_breakage_class.main(["--team-dir", str(team)]) == 0


@pytest.mark.rule("TEST-03")
@pytest.mark.parametrize(
    ("name", "text", "line"),
    [
        pytest.param("scripts/bad.py", "import os\ndef broken(:\n", 2, id="python-syntax"),
        pytest.param("scripts/bad.sh", "echo ok\nfi\n", 2, id="bash-syntax"),
        pytest.param(
            "tests/unit/test_bad.py", "\nimport pgai_agent_kanban.lib.gone\n", 2, id="import-of-a-gone-module"
        ),
        pytest.param("scripts/bad.py", "from pgai_agent_kanban.gone import x\n", 1, id="from-import-of-a-gone-module"),
        pytest.param("pgai_agent_kanban/lib/bad.py", "from .gone import x\n", 1, id="relative-import-of-a-gone-module"),
        pytest.param(
            "pgai_agent_kanban/bad.py", "def f():\n    from .gone import x\n", 2, id="import-inside-a-function"
        ),
    ],
)
def test_a_breakage_class_failure_fails_the_gate_and_names_file_and_line(team, capsys, name, text, line):
    path = team / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    assert check_breakage_class.main(["--team-dir", str(team)]) == 1
    assert f"{name}:{line}" in capsys.readouterr().out
