"""Tests of team/scripts/lib/retired_files_lint.sh: which lines a retired-file manifest may hold."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _lint(tmp_path: pathlib.Path, text: str) -> BashResult:
    """Run the lint on a manifest holding *text*."""
    manifest = tmp_path / "retired-files.txt"
    manifest.write_text(text, encoding="utf-8")
    return run_bash(
        tmp_path,
        'bash scripts/lib/retired_files_lint.sh "$MANIFEST"',
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_env={"MANIFEST": str(manifest)}),
    )


@pytest.mark.rule("CLEAN-13")
def test_a_manifest_of_exact_relative_paths_passes(tmp_path):
    result = _lint(tmp_path, "# moved: see docs/*.md, /etc and ../\nSOP.md\n\nscripts/lib/old.sh\n.hidden/a b.txt")

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.rule("CLEAN-13")
@pytest.mark.parametrize(
    ("entry", "rest"),
    [
        pytest.param("workflows/*.yaml", "\nscripts/new.sh\n", id="star"),
        pytest.param("scripts/old?.sh", "\nscripts/new.sh\n", id="question-mark"),
        pytest.param("scripts/old[12].sh", "\nscripts/new.sh\n", id="bracket"),
        pytest.param("/etc/kanban", "\nscripts/new.sh\n", id="absolute"),
        pytest.param("../sibling/file", "\nscripts/new.sh\n", id="leading-parent"),
        pytest.param("scripts/../../file", "\nscripts/new.sh\n", id="inner-parent"),
        pytest.param("scripts/..", "\nscripts/new.sh\n", id="trailing-parent"),
        pytest.param("../sibling/file", "", id="last-line-without-newline"),
    ],
)
def test_an_entry_that_is_no_exact_relative_path_is_refused_and_named(tmp_path, entry, rest):
    result = _lint(tmp_path, f"SOP.md\n{entry}{rest}")

    assert (result.returncode, result.stdout) == (1, "")
    assert entry in result.stderr
    assert "SOP.md" not in result.stderr and "scripts/new.sh" not in result.stderr
