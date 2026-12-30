"""Tests of scripts/lint_dashboard_network_git_gate.py, run over small trees the test makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import lint_dashboard_network_git_gate
from tests.fixtures.lint_findings import run_main

DASHBOARD = "team/scripts/dashboard"


def _network_calls(tree: Path, scripts: dict[str, str]) -> set[tuple[str, int, str]]:
    """Run the lint on a tree of the dashboard *scripts*; the file, line and verb of each finding."""
    for name, text in scripts.items():
        path = tree / DASHBOARD / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/usr/bin/env bash\n{text}", encoding="utf-8")
    code, findings = run_main(
        lint_dashboard_network_git_gate.main, ["--team-dir", str(tree / "team")], tree / "out/network_git.json"
    )
    assert code == 0
    return {(found["file"], found["line"], found["verb"]) for found in findings}


@pytest.mark.rule("DASH-06")
def test_each_network_verb_is_reported_in_every_dashboard_script(tmp_path):
    scripts = {
        "git-status.sh": 'git -C "$dev_tree" fetch origin --tags\n',
        "git-recent-tags.sh": 'tags="$(git -C "$dev_tree" ls-remote --tags origin)"\n',
        "attention.sh": 'if ! git pull; then\n  git --no-pager -C "$dev_tree" push origin main\nfi\n',
        "lib/refresh.sh": 'git -C "$dev_tree" \\\n  clone "$url"\n',
    }
    assert _network_calls(tmp_path, scripts) == {
        (f"{DASHBOARD}/git-status.sh", 2, "fetch"),
        (f"{DASHBOARD}/git-recent-tags.sh", 2, "ls-remote"),
        (f"{DASHBOARD}/attention.sh", 2, "pull"),
        (f"{DASHBOARD}/attention.sh", 3, "push"),
        (f"{DASHBOARD}/lib/refresh.sh", 2, "clone"),
    }


@pytest.mark.rule("DASH-06")
def test_local_git_reads_and_comments_that_name_a_network_verb_are_not_reported(tmp_path):
    local = 'git -C "$dev_tree" log -1\n# no git fetch, pull, push, clone or ls-remote runs here\ngit tag --list\n'
    assert _network_calls(tmp_path, {"git-status.sh": local}) == set()
