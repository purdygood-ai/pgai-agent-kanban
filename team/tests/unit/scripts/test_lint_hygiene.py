"""Tests of scripts/lint_hygiene.py, run over small trees the test makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import lint_hygiene
from tests.fixtures.lint_findings import run_main
from tests.fixtures.throwaway_repo import ThrowawayRepo

CITATION = "# Added for BUG-4711\n"
SIDECAR = "out/allowlist.json"


def _write(tree: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _findings(tree: Path, files: dict[str, str], *options: str) -> list[tuple[str, int, str]]:
    """Run the lint on a tree of *files* with the default folders; the file, line and label of each finding."""
    _write(tree, files)
    # The code folders and the allowlist default to the lint's own checkout, so both are named here.
    code_dirs = ["--code-dirs", str(tree / "team/scripts"), str(tree / "team/pgai_agent_kanban")]
    code, findings = run_main(
        lint_hygiene.main,
        ["--repo-root", str(tree), "--sidecar", str(tree / SIDECAR), *code_dirs, *options],
        tree / "out/hygiene.json",
    )
    assert code == 0
    assert {found["severity"] for found in findings} <= {"quality"}
    return sorted((found["file"], found["line"], found["label"]) for found in findings)


# ---------------------------------------------------------------------------
# The whole subject is read
# ---------------------------------------------------------------------------


@pytest.mark.rule("LINT-01")
def test_a_citation_is_found_on_every_surface_and_a_clean_tree_leaves_an_empty_findings_file(tmp_path: Path) -> None:
    surfaces = [
        "team/scripts/job.sh",
        "team/scripts/cm/job.py",
        "team/scripts/tests/test_beside_the_code.py",
        "team/pgai_agent_kanban/job.py",
        "team/tests/unit/test_job.py",
        "team/tests/fixtures/shared_helper.py",
        "team/config/windows.census",
        "team/config/list.txt",
        "team/roles/CM.md",
        "team/SOP-core.md",
        "team/templates/crontab.example",
        "docker/Dockerfile",
        "docs/guide.md",
        "docs/api/routes.md",
        "README.md",
        "kanban.cfg_example",
    ]

    # Far down each file: no surface is cut off after its first lines.
    found = _findings(tmp_path, dict.fromkeys(surfaces, "\n" * 3000 + CITATION))
    assert found == sorted((name, 3001, "BUG-ID") for name in surfaces)

    assert _findings(tmp_path, dict.fromkeys(surfaces, "# Reads the queue\n")) == []


@pytest.mark.rule("LINT-01")
def test_an_executable_with_no_extension_is_read(tmp_path: Path) -> None:
    files = {"team/scripts/git": f"#!/usr/bin/env bash\n{CITATION}", "team/scripts/notes": CITATION}
    _write(tmp_path, files)
    (tmp_path / "team/scripts/git").chmod(0o755)

    assert _findings(tmp_path, files) == [("team/scripts/git", 2, "BUG-ID")]


@pytest.mark.rule("LINT-01")
def test_a_file_that_cannot_be_read_is_a_finding_and_the_rest_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read_text = Path.read_text

    def refuse_one(path: Path, *args: object, **kwargs: object) -> str:
        if path.name == "a.sh":
            raise PermissionError(f"{path} cannot be read")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refuse_one)
    files = {"team/scripts/a.sh": "true\n", "team/scripts/b.sh": CITATION}

    found = _findings(tmp_path, files, "--classes", "provenance")

    assert found == [("team/scripts/a.sh", 0, "READ-ERROR"), ("team/scripts/b.sh", 1, "BUG-ID")]


# ---------------------------------------------------------------------------
# Examples, test data and records are not findings
# ---------------------------------------------------------------------------


@pytest.mark.rule("LINT-01")
def test_examples_test_data_and_change_records_are_not_reported(tmp_path: Path) -> None:
    files = {
        "team/scripts/fixtures/sample.sh": CITATION,
        "team/scripts/usage.sh": "# Pass the bug ID, e.g. BUG-0042\n",
        "team/tests/unit/test_job.py": 'BUG = "BUG-4711"\n\n\ndef test_job():\n    assert BUG == "BUG-4711"\n',
        "team/tests/artifacts/old_run.py": CITATION,
        "team/demos/shop/intake/BUG-4711.md": "# BUG-4711\n",
        "release-notes/v1.2.0.md": "- BUG-4711: the queue was read twice (v1.2.0)\n",
        "CHANGELOG.md": "- BUG-4711: the queue was read twice\n",
        "docs/api/ICD_CHANGELOG.md": "The field was added in v1.2.0.\n",
    }

    assert _findings(tmp_path, files) == []


@pytest.mark.rule("LINT-01")
def test_prose_in_a_test_file_is_read_although_its_values_are_not(tmp_path: Path) -> None:
    text = (
        '"""Proves BUG-1 is gone."""\n\n\n'
        "def test_job():\n"
        '    found = "BUG-2"\n'
        "    # BUG-3 broke this\n"
        '    assert found, "BUG-4 is back"\n'
    )

    found = _findings(tmp_path, {"team/tests/unit/test_job.py": text})

    assert [line for _file, line, _label in found] == [1, 6, 7]


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    ("name", "text", "harmless", "found"),
    [
        pytest.param(
            "team/tests/unit/test_release.py",
            "def test_v1_2_0_fix():\n    assert run()\n",
            'def test_v1_2_0_entry():\n    assert "v1.2.0" in run()\n',
            (1, "version-named-test-function"),
            id="test-named-for-a-release",
        ),
        pytest.param(
            "team/scripts/add.py",
            "# Takes three arguments\ndef add(a, b):\n    return a + b\n",
            "# Takes two arguments\ndef add(a, b):\n    return a + b\n",
            (1, "argument-count-drift"),
            id="comment-that-contradicts-the-code",
        ),
    ],
)
def test_a_class_reports_its_violation_and_not_the_harmless_form(
    tmp_path: Path, name: str, text: str, harmless: str, found: tuple[int, str]
) -> None:
    assert _findings(tmp_path, {name: text}) == [(name, *found)]
    assert _findings(tmp_path, {name: harmless}) == []


@pytest.mark.rule("LINT-01")
def test_an_operator_literal_is_found_in_every_tracked_file_and_a_placeholder_is_not(
    throwaway_repo: ThrowawayRepo,
) -> None:
    files = {
        "notes/setup.ini": "path = /home/alice/kanban\n",
        "docs/remote.md": "Clone git@forge-alice:shop/app.git\n",
        "team/tests/unit/data.txt": f"author = {lint_hygiene._OPERATOR_HANDLES[0]}\npath = /home/alice/kanban\n",
        "docs/neutral.md": "Use $HOME/kanban, /home/<user>/kanban, /home/user/kanban or git@github.com:shop/app.git\n",
    }
    _write(throwaway_repo.tree, files)
    throwaway_repo.git("add", "--all")

    assert _findings(throwaway_repo.tree, files, "--classes", "operator-literal") == [
        ("docs/remote.md", 1, "ssh-host-alias"),
        ("notes/setup.ini", 1, "home-path"),
        ("team/tests/unit/data.txt", 1, "operator-handle"),
    ]


# ---------------------------------------------------------------------------
# The allowlist
# ---------------------------------------------------------------------------


@pytest.mark.rule("LINT-01")
def test_an_allowlist_entry_covers_its_one_line_until_that_line_changes(tmp_path: Path) -> None:
    script = "team/scripts/job.sh"
    _write(tmp_path, {script: f"# Kept: BUG-1\n{CITATION}"})
    where = ["--repo-root", str(tmp_path), "--sidecar", str(tmp_path / SIDECAR)]
    assert lint_hygiene.main(["--add-suppression", script, "1", "provenance", "names the format", *where]) == 0

    # The entry follows its line down the file and covers no other one.
    assert _findings(tmp_path, {script: f"true\n# Kept: BUG-1\n{CITATION}"}) == [(script, 3, "BUG-ID")]
    assert _findings(tmp_path, {script: "# Kept again: BUG-1\n"}) == [(script, 1, "BUG-ID")]


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    ("intact", "broken"),
    [pytest.param('"kept"', '" "', id="blank-reason"), pytest.param("[", "[{", id="not-json")],
)
def test_a_broken_allowlist_is_a_finding_that_covers_nothing_and_fails_no_run(
    tmp_path: Path, intact: str, broken: str
) -> None:
    script = "team/scripts/job.sh"
    _write(tmp_path, {script: CITATION})
    where = ["--repo-root", str(tmp_path), "--sidecar", str(tmp_path / SIDECAR)]
    assert lint_hygiene.main(["--add-suppression", script, "1", "provenance", "kept", *where]) == 0
    assert _findings(tmp_path, {}) == []

    entries = (tmp_path / SIDECAR).read_text(encoding="utf-8")
    (tmp_path / SIDECAR).write_text(entries.replace(intact, broken), encoding="utf-8")

    assert _findings(tmp_path, {}) == [(SIDECAR, 0, "SIDECAR-MALFORMED"), (script, 1, "BUG-ID")]
