"""pgai_agent_kanban/lint/bug_filer.py: at most one bug per lint class, none for a class a bug covers."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.lint.bug_filer import FilingResult, file_or_cite_hygiene_bugs


@pytest.fixture
def run_filer(tmp_path, throwaway_repo):
    """Call it with lint classes, one per finding: it files them and returns the results by class."""
    throwaway_repo.commit("app.py", "".join(f"value_{n} = {n}\n" for n in range(1, 6)))

    def run(*classes: str) -> dict[str, FilingResult]:
        findings = [
            {"lint": "hygiene", "class": cls, "file": "app.py", "line": n, "token": f"value_{n}", "cause": f"cause {n}"}
            for n, cls in enumerate(classes, start=1)
        ]
        findings_file = tmp_path / "findings.json"
        findings_file.write_text(json.dumps({"findings": findings}), encoding="utf-8")
        results = file_or_cite_hygiene_bugs(
            str(tmp_path / "bugs"), project="demo", findings_path=str(findings_file), repo_root=throwaway_repo.tree
        )
        return {result.cls: result for result in results}

    return run


def _bug_files(tmp_path: pathlib.Path) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in (tmp_path / "bugs").glob("BUG-*")}


@pytest.mark.rule("INTAKE-06")
def test_many_findings_of_a_class_make_one_bug_that_lists_them_all(tmp_path, run_filer):
    results = run_filer("provenance", "comment-drift", "provenance", "provenance")

    assert {cls: result.outcome for cls, result in results.items()} == {
        "provenance": "filed",
        "comment-drift": "filed",
    }
    bugs = _bug_files(tmp_path)
    assert len(bugs) == 2
    text = bugs[pathlib.Path(results["provenance"].bug_path).name]
    assert [f"app.py:{n}" in text for n in range(1, 5)] == [True, False, True, True]


@pytest.mark.rule("INTAKE-06")
def test_a_class_an_open_bug_covers_adds_nothing_while_a_new_class_is_filed(tmp_path, run_filer):
    first = run_filer("provenance")["provenance"]
    before = _bug_files(tmp_path)

    results = run_filer("provenance", "provenance", "comment-drift")

    assert (results["provenance"].outcome, results["provenance"].bug_id) == ("duplicate", first.bug_id)
    added = {name: text for name, text in _bug_files(tmp_path).items() if before.get(name) != text}
    assert list(added) == [pathlib.Path(results["comment-drift"].bug_path).name]


@pytest.mark.rule("INTAKE-06")
def test_a_closed_bug_does_not_cover_its_class(tmp_path, run_filer):
    first = pathlib.Path(run_filer("provenance")["provenance"].bug_path)
    first.write_text(first.read_text(encoding="utf-8").replace("## Status\nopen", "## Status\ndone"), encoding="utf-8")

    again = run_filer("provenance")["provenance"]

    assert again.outcome == "filed"
    assert pathlib.Path(again.bug_path) != first
