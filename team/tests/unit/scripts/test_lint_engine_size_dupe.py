"""Tests of scripts/lint_engine_size_dupe.py, run over small trees the test makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import lint_engine_size_dupe
from tests.fixtures.lint_findings import run_main

CEILING = 800


def _oversized(tree: Path, line_counts: dict[str, int]) -> dict[str, int]:
    """Run the lint on scripts of the given *line_counts*; the length of each one it reports as too long."""
    scripts = tree.resolve() / "scripts"
    for name, count in line_counts.items():
        path = scripts / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("true\n" * count, encoding="utf-8")
    code, findings = run_main(
        lint_engine_size_dupe.main, ["--scripts-dir", str(scripts)], tree / "out/engine_size_dupe.json"
    )
    assert code == 0
    assert {found["kind"] for found in findings} <= {"engine-size"}
    return {Path(found["file"]).relative_to(scripts).as_posix(): found["lines"] for found in findings}


@pytest.mark.rule("LINT-02")
def test_every_engine_file_over_the_line_ceiling_is_reported(tmp_path):
    too_long = dict.fromkeys(lint_engine_size_dupe.ENGINE_FILES, CEILING + 1)
    assert too_long
    assert _oversized(tmp_path, too_long) == too_long


@pytest.mark.rule("LINT-02")
def test_an_engine_file_at_the_ceiling_and_a_long_file_outside_the_manifest_are_not_reported(tmp_path):
    lengths = {"cm/release.sh": CEILING, "lib/discovery.sh": CEILING + 1, "lib/projects.sh": CEILING * 2}
    assert _oversized(tmp_path, lengths) == {"lib/discovery.sh": CEILING + 1}
