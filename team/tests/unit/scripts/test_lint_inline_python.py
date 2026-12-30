"""Tests of scripts/lint_inline_python.py, run over small trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_inline_python

SCRIPT = "team/scripts/job.sh"
TWO_LINE_BLOCK = "python3 - <<'PY'\nimport os\nprint(os.name)\nPY\n"
ONE_LINE_BLOCK = "python3 -c 'print(1)'\n"


def _run_lint(tree: Path, files: dict[str, str], record: str = "") -> list[dict]:
    """Write *files* and the baseline *record* below *tree*, run the lint and return its findings file."""
    (tree / "team/scripts").mkdir(parents=True)
    for name, text in {**files, lint_inline_python.DEFAULT_ALLOWLIST: record}.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    findings = tree / "out/inline_python.json"
    assert lint_inline_python.main(["--root", str(tree), "--findings-file", str(findings)]) == 0
    return json.loads(findings.read_text(encoding="utf-8"))


def _named(findings: list[dict]) -> list[tuple[str, str]]:
    return [(finding["kind"], finding["file"]) for finding in findings]


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    ("text", "record", "expected"),
    [
        pytest.param(TWO_LINE_BLOCK, "", [("unlisted", SCRIPT)], id="no-entry"),
        pytest.param(TWO_LINE_BLOCK + ONE_LINE_BLOCK, f"{SCRIPT} 1 3\n", [("above", SCRIPT)], id="more-blocks"),
        pytest.param(TWO_LINE_BLOCK, f"{SCRIPT} 1 1\n", [("above", SCRIPT)], id="more-lines"),
        pytest.param(TWO_LINE_BLOCK, f"{SCRIPT} 1 2\n", [], id="exactly-the-entry"),
        pytest.param(TWO_LINE_BLOCK, f"{SCRIPT} 2 3\n", [("below", SCRIPT)], id="fewer-than-the-entry"),
        pytest.param("true\n", f"{SCRIPT} 1 2\n", [("below", SCRIPT)], id="entry-of-a-converted-script"),
        pytest.param(
            "true\n", "team/scripts/gone.sh 1 2\n", [("below", "team/scripts/gone.sh")], id="entry-of-a-gone-file"
        ),
    ],
)
def test_only_a_script_that_differs_from_its_baseline_entry_is_reported(tmp_path, text, record, expected):
    assert _named(_run_lint(tmp_path, {SCRIPT: text}, record)) == expected


@pytest.mark.rule("LINT-02")
def test_an_unquoted_python_heredoc_within_its_baseline_is_reported(tmp_path):
    text = TWO_LINE_BLOCK.replace("'PY'", "PY")
    assert _named(_run_lint(tmp_path, {SCRIPT: text}, f"{SCRIPT} 1 2\n")) == [("unquoted-delimiter", SCRIPT)]


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("python3 <<< 'print(1)'\n", id="here-string"),
        pytest.param("cat <<'PY' | python3 -\nprint(1)\nPY\n", id="heredoc-piped-in"),
        pytest.param("python3 -Ic 'print(1)'\n", id="joined-options"),
        pytest.param("python3 -Bc 'print(1)'\n", id="joined-options-ending-in-c"),
    ],
)
def test_inline_python_in_any_shape_is_beyond_an_empty_baseline(tmp_path, text):
    assert _named(_run_lint(tmp_path, {SCRIPT: text})) == [("unlisted", SCRIPT)]


@pytest.mark.rule("LINT-01")
def test_a_clean_tree_still_writes_an_empty_findings_file(tmp_path):
    assert _run_lint(tmp_path, {SCRIPT: "true\n"}) == []


@pytest.mark.rule("LINT-01")
def test_comments_nested_examples_and_test_scripts_are_not_findings(tmp_path):
    example = "# python3 -c 'print(1)'\ncat <<'TEXT'\npython3 -c 'print(1)'\npython3 - <<'PY'\nprint(1)\nPY\nTEXT\n"
    files = {SCRIPT: example, "team/scripts/tests/fixture.sh": ONE_LINE_BLOCK}
    assert _run_lint(tmp_path, files) == []


@pytest.mark.rule("LINT-01")
def test_the_last_line_of_every_scanned_file_is_read(tmp_path):
    files = {SCRIPT: "true\n" * 3000 + ONE_LINE_BLOCK, "install.sh": "cat <<'TEXT'\nhello\nTEXT\n" + ONE_LINE_BLOCK}
    findings = _run_lint(tmp_path, files)
    assert {(f["file"], f["line"]) for f in findings} == {(SCRIPT, 3001), ("install.sh", 4)}


@pytest.mark.rule("LINT-01")
def test_a_script_in_a_folder_below_the_scripts_folder_is_read(tmp_path):
    library = "team/scripts/lib/cm/job.sh"
    assert _named(_run_lint(tmp_path, {SCRIPT: "true\n", library: ONE_LINE_BLOCK})) == [("unlisted", library)]


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(TWO_LINE_BLOCK.replace("- <<", "- \\\n    one two \\\n    <<"), id="heredoc"),
        pytest.param("python3 \\\n    -c 'print(1)'\n", id="program-string"),
    ],
)
def test_a_command_continued_on_the_next_line_is_read_whole(tmp_path, text):
    assert _named(_run_lint(tmp_path, {SCRIPT: text})) == [("unlisted", SCRIPT)]


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    "first_line",
    [
        pytest.param("mask=$(( 1 << bits ))\n", id="arithmetic-shift"),
        pytest.param("true  # like cat <<EOF\n", id="trailing-comment"),
        pytest.param("x=$(( y<<2 ))\n", id="arithmetic-shift-unspaced"),
    ],
)
def test_a_shift_or_a_mention_of_a_heredoc_does_not_end_the_scan(tmp_path, first_line):
    assert _named(_run_lint(tmp_path, {SCRIPT: first_line + ONE_LINE_BLOCK})) == [("unlisted", SCRIPT)]


@pytest.mark.rule("LINT-01")
def test_a_heredoc_that_never_ends_is_reported(tmp_path):
    findings = _run_lint(tmp_path, {SCRIPT: "true\ncat <<'TEXT'\nhello\n"})
    assert [(f["kind"], f["file"], f["line"]) for f in findings] == [("unterminated-heredoc", SCRIPT, 2)]


@pytest.mark.rule("LINT-02")
def test_the_line_of_a_continued_python3_is_the_line_reported(tmp_path):
    findings = _run_lint(tmp_path, {SCRIPT: "true\npython3 \\\n    -c 'print(1)'\n"})
    assert [(f["kind"], f["line"]) for f in findings] == [("unlisted", 2)]
