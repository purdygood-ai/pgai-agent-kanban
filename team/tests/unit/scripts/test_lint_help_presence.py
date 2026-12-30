"""Tests of scripts/lint_help_presence.py, run over small trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_help_presence

NO_HELP = "#!/usr/bin/env bash\ntrue\n"
WITH_HELP = (
    '#!/usr/bin/env bash\n# usage: job.sh [--help]\ncase "${1:-}" in\n  --help|-h) echo usage; exit 0 ;;\nesac\n'
)


def _write(tree: Path, name: str, text: str, mode: int = 0o755) -> None:
    path = tree / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def _files_without_help(tree: Path, exempt: str = "") -> set[str]:
    """Run the lint over *tree* and return the scripts its findings file names as having no help."""
    exempt_list = tree.parent / "exempt.txt"
    exempt_list.write_text(exempt, encoding="utf-8")
    findings = tree.parent / "out/help_presence.json"
    args = ["--root", str(tree), "--exempt-list", str(exempt_list), "--findings-file", str(findings)]
    assert lint_help_presence.main(args) == 0
    missing = [f["file"] for f in json.loads(findings.read_text(encoding="utf-8")) if f["kind"] == "missing-help"]
    return {Path(name).relative_to(tree).as_posix() if Path(name).is_absolute() else name for name in missing}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """An empty tree with a scripts folder."""
    root = tmp_path / "tree"
    (root / "team/scripts").mkdir(parents=True)
    return root


@pytest.mark.rule("LINT-04")
@pytest.mark.parametrize(
    ("name", "text", "mode"),
    [
        pytest.param("team/scripts/job.sh", NO_HELP, 0o755, id="shell-script"),
        pytest.param("tools/deep/job", NO_HELP, 0o755, id="script-with-no-suffix-in-any-folder"),
        pytest.param(
            "team/scripts/job.py", "import sys\nprint(sys.argv)\n", 0o644, id="python-entry-point-not-executable"
        ),
    ],
)
def test_a_script_without_help_is_reported(tree, name, text, mode):
    _write(tree, name, text, mode)
    assert _files_without_help(tree) == {name}


@pytest.mark.rule("LINT-04")
def test_scripts_that_answer_help_give_an_empty_findings_file(tree):
    _write(tree, "team/scripts/job.sh", WITH_HELP)
    _write(tree, "team/scripts/job.py", "import argparse\nargparse.ArgumentParser().parse_args()\n")
    assert _files_without_help(tree) == set()
    assert json.loads((tree.parent / "out/help_presence.json").read_text(encoding="utf-8")) == []


@pytest.mark.rule("LINT-04")
def test_listed_and_sourced_scripts_are_not_reported(tree):
    for name in ("team/scripts/helper.sh", "team/scripts/lib/temp.sh", "team/workflows/release/workflow.sh"):
        _write(tree, name, NO_HELP)
    _write(tree, "team/scripts/job.sh", NO_HELP)
    assert _files_without_help(tree, exempt="# internal\nhelper.sh  # run by job.sh\n") == {"team/scripts/job.sh"}


@pytest.mark.rule("LINT-04")
@pytest.mark.parametrize(
    "line",
    [
        pytest.param("  --help) echo usage; exit 0 ;;", id="help-branch"),
        pytest.param("  -h|--help) echo usage; exit 0 ;;", id="both-flags-branch"),
        pytest.param('  "--help"|"-h") echo usage; exit 0 ;;', id="quoted-flags-branch"),
        pytest.param('case "${1:-}" in --help) echo usage; exit 0 ;; esac', id="one-line-case"),
    ],
)
def test_a_case_branch_for_the_flag_is_a_help_handler(tree, line):
    _write(tree, "team/scripts/job.sh", f'{NO_HELP}case "${{1:-}}" in\n{line}\nesac\n')
    assert _files_without_help(tree) == set()


@pytest.mark.rule("LINT-04")
@pytest.mark.parametrize(
    "command",
    [
        pytest.param('exec python3 -m tool "$@"', id="exec"),
        pytest.param('pp_run_ops pgai_agent_kanban.tool "$@"', id="delegate"),
        pytest.param('pp_run_ops pgai_agent_kanban.tool report \\\n    --script="$0" \\\n    -- "$@"', id="continued"),
    ],
)
def test_a_script_that_passes_every_argument_to_a_delegate_is_not_reported(tree, command):
    _write(tree, "team/scripts/job.sh", f"{NO_HELP}{command}\n")
    assert _files_without_help(tree) == set()


@pytest.mark.rule("LINT-04")
@pytest.mark.parametrize(
    "line",
    [
        pytest.param("# this script has no usage text (--help)", id="comment"),
        pytest.param("df -h | tail -n 1", id="option-of-another-command"),
        pytest.param("ls -h || true", id="option-before-an-or"),
        pytest.param("# -h | --help", id="comment-with-both-flags"),
    ],
)
def test_a_mention_of_the_flag_is_not_a_help_handler(tree, line):
    _write(tree, "team/scripts/job.sh", f"{NO_HELP}{line}\n")
    assert _files_without_help(tree) == {"team/scripts/job.sh"}
