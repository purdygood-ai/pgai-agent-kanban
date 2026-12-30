"""Tests of scripts/lint_skip_bug_gate.sh, run over small test trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

FILED = "BUG-9001"
UNFILED = "BUG-9002"


def _findings(tmp_path: Path, files: dict[str, str], tests_dir: str = "tests") -> list[tuple[str, int]]:
    """Write *files* to a test tree beside a bugs folder that holds one bug, and return each finding's file and line."""
    tests, bugs, out = tmp_path / tests_dir, tmp_path / "bugs", tmp_path / "out.json"
    bugs.mkdir()
    (bugs / f"{FILED}-late-start.md").write_text("# A bug\n", encoding="utf-8")
    for name, text in files.items():
        path = tests / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    result = run_bash(
        tmp_path,
        f"bash scripts/lint_skip_bug_gate.sh --tests-dir '{tests}' --bugs-dir '{bugs}' --findings-file '{out}'",
        base_env=build_scrubbed_env(home_dir=tmp_path),
    )
    assert result.returncode == 0, result.stderr
    entries = json.loads(out.read_text(encoding="utf-8"))
    return sorted((Path(entry["file"]).relative_to(tests).as_posix(), entry["line"]) for entry in entries)


@pytest.mark.rule("LINT-07")
@pytest.mark.parametrize(
    ("name", "text", "line"),
    [
        pytest.param(
            "test_a.py",
            '\n@pytest.mark.skip(reason="see BUG-SKIP-floor-case")\ndef test_a(): ...\n',
            2,
            id="placeholder",
        ),
        pytest.param(
            "test_a.py",
            'pytest.skip("see BUG-floor-case")\n',
            1,
            id="words-in-place-of-a-number",
        ),
        pytest.param(
            "test_a.py",
            f'@pytest.mark.skipif(True, reason="{UNFILED}")\ndef test_a(): ...\n',
            1,
            id="no-file",
        ),
        pytest.param(
            "test_a.py",
            f'pytest.skip(\n    "the floor case is late, "\n    "see {UNFILED}",\n)\n',
            1,
            id="over-lines",
        ),
        pytest.param(
            "test_a.py",
            f'pytest.skip("{FILED} and {UNFILED}")\n',
            1,
            id="one-of-two-has-no-file",
        ),
        pytest.param(
            "test_a.sh",
            f"true\n# SKIP: late, see {UNFILED}\n",
            2,
            id="no-file-in-a-shell-test",
        ),
        pytest.param(
            "test_a.sh",
            "# SKIP: late, see BUG-SKIP-floor\n",
            1,
            id="placeholder-in-a-shell-test",
        ),
    ],
)
def test_a_skip_that_cites_no_real_bug_is_reported(tmp_path, name, text, line):
    assert _findings(tmp_path, {name: text}) == [(name, line)]


@pytest.mark.rule("LINT-07")
def test_real_citations_bare_skips_and_text_beside_a_skip_are_not_reported(tmp_path):
    files = {
        "test_filed.py": f'@pytest.mark.skip(reason="see {FILED}")\ndef test_a(): ...\n',
        "test_filed.sh": f"# SKIP: see {FILED}\n",
        "test_bare.py": 'pytest.skip("tmux is not installed")\n',
        "test_bare.sh": "# SKIP: tmux is not installed\n",
        "test_beside.py": f'"""About {UNFILED}."""\n# late until BUG-SKIP-floor\npytest.skip("late")\nX = "{UNFILED}"\n',
    }
    assert _findings(tmp_path, files) == []


@pytest.mark.rule("LINT-07")
@pytest.mark.parametrize(
    ("name", "text"),
    [
        pytest.param(
            "test_a.py",
            'pytest.skip("see BUG-12")\n',
            id="short-number",
        ),
        pytest.param(
            "test_a.py",
            f'pytest.skip("see {UNFILED.lower()}")\n',
            id="lowercase",
        ),
        pytest.param(
            "test_a.sh",
            f"# SKIP: late (see the notes), {UNFILED}\n",
            id="after-parentheses-in-a-shell-test",
        ),
    ],
)
def test_an_id_with_no_bug_file_is_reported_however_it_is_written(tmp_path, name, text):
    assert _findings(tmp_path, {name: text}) == [(name, 1)]


@pytest.mark.rule("LINT-07")
def test_a_short_id_in_mixed_case_is_reported(tmp_path):
    assert _findings(tmp_path, {"test_a.py": 'pytest.skip("see Bug-7")\n'}) == [("test_a.py", 1)]


@pytest.mark.rule("LINT-07")
def test_a_lowercase_id_does_not_hide_another_unfiled_one(tmp_path):
    files = {"test_a.py": f'pytest.skip("see {UNFILED.lower()}")\n', "test_b.py": 'pytest.skip("see BUG-9003")\n'}
    assert _findings(tmp_path, files) == [("test_a.py", 1), ("test_b.py", 1)]


@pytest.mark.rule("LINT-07")
@pytest.mark.parametrize("cited", [FILED, FILED.lower()], ids=["uppercase", "lowercase"])
def test_a_filed_bug_is_not_reported_in_either_case(tmp_path, cited):
    assert _findings(tmp_path, {"test_a.py": f'pytest.skip("see {cited}")\n'}) == []


@pytest.mark.rule("LINT-07")
def test_a_shell_line_that_skips_nothing_is_not_read(tmp_path):
    assert _findings(tmp_path, {"test_a.sh": f'reason="as in {UNFILED}"\n'}) == []


@pytest.mark.rule("LINT-07")
def test_an_id_in_the_path_of_the_test_tree_is_not_a_citation(tmp_path):
    files = {"test_a.py": f'pytest.skip("see {FILED}")\n'}
    assert _findings(tmp_path, files, tests_dir=f"{UNFILED}-work/tests") == []
