"""Tests of scripts/lint_doc_command_truth.py, run over small trees the test makes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import lint_doc_command_truth

# A page whose one command names a script no tree holds.
BROKEN_PAGE = "# Page\n\n```bash\nscripts/no-such-script.sh --project my-app\n```\n"
SKILL = "---\nname: helper\n---\n# Helper\n"
# The shared prelude every operator script sources before it reads its arguments.
PRELUDE = Path(lint_doc_command_truth.__file__).resolve().parent / "lib" / "env_bootstrap.sh"
# A script that sources the prelude first, as the operator scripts do, and prints its usage on --help.
PRELUDE_SCRIPT = f'#!/usr/bin/env bash\nsource "{PRELUDE}" || exit 1\necho "Usage: probe.sh [--help]"\n'
PRELUDE_PAGE = "# Intro\n\n```bash\nscripts/probe.sh --help\n```\n"


def make_tree(root: Path, files: dict[str, str]) -> Path:
    """A tree holding one manifest page, ``docs/intro.md``, with no command, and *files* beside it."""
    files = {"team/config/docs-manifest.txt": "intro.md\n", "docs/intro.md": "# Intro\n\nNo command.\n", **files}
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def missing_pages(out: str) -> list[str]:
    """The pages named by the lint's MISSING COMMAND findings in *out*, in order."""
    lines = out.splitlines()
    return [
        lines[i + 1].split("in:", 1)[1].strip().rsplit(":", 1)[0]
        for i, line in enumerate(lines)
        if line.startswith("MISSING COMMAND:")
    ]


@pytest.mark.rule("LINT-09")
def test_a_missing_script_on_any_markdown_page_of_a_shipped_skill_is_reported_with_its_page(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = make_tree(
        tmp_path,
        {
            "skills/claude/helper/SKILL.md": SKILL,
            "skills/claude/helper/references/deep/page.md": BROKEN_PAGE,
            "skills/codex/helper/SKILL.md": SKILL,
            "skills/codex/helper/references/page.md": BROKEN_PAGE,
            "skills/codex/helper/references/notes.txt": BROKEN_PAGE,
            # A folder without a SKILL.md is no shipped skill.
            "skills/codex/not-a-skill/page.md": BROKEN_PAGE,
        },
    )

    assert lint_doc_command_truth.main(["--repo-root", str(tree)]) == 1

    out = capsys.readouterr().out
    assert missing_pages(out) == [
        "skills/claude/helper/references/deep/page.md",
        "skills/codex/helper/references/page.md",
    ]


@pytest.mark.rule("LINT-09")
def test_a_tree_without_a_skills_folder_is_scanned_without_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = make_tree(tmp_path, {})

    assert lint_doc_command_truth.main(["--repo-root", str(tree)]) == 0

    err = capsys.readouterr().err.replace(str(tree), "<tree>")
    assert "skills" not in err
    assert "ERROR" not in err


@pytest.mark.rule("LINT-09")
def test_doc_reads_only_the_page_it_names_and_no_skill_page(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tree = make_tree(
        tmp_path,
        {
            "skills/claude/helper/SKILL.md": SKILL,
            "skills/claude/helper/references/page.md": BROKEN_PAGE,
            "docs/broken.md": BROKEN_PAGE,
        },
    )

    assert lint_doc_command_truth.main(["--repo-root", str(tree), "--doc", str(tree / "docs/broken.md")]) == 1
    assert missing_pages(capsys.readouterr().out) == ["docs/broken.md"]


def finding_count(out: str) -> str:
    """The finding count of the lint's summary line in *out*."""
    found = re.search(r"(\d+) finding\(s\)", out)
    assert found, out
    return found.group(1)


@pytest.mark.rule("LINT-10")
def test_a_help_run_starts_without_the_live_paths_of_the_install_the_lint_runs_from(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = make_tree(tmp_path / "tree", {"docs/intro.md": PRELUDE_PAGE, "team/scripts/probe.sh": PRELUDE_SCRIPT})
    clean_status = lint_doc_command_truth.main(["--repo-root", str(tree)])
    clean = capsys.readouterr().out
    live = tmp_path / "live-install"
    monkeypatch.setenv("PGAI_PROJECT_ROOT", str(live / "projects" / "demo"))
    monkeypatch.setenv("PGAI_TASKS_DIR", str(live / "projects" / "demo" / "tasks"))
    monkeypatch.setenv("STOP_FILE", str(live / "STOP"))

    status = lint_doc_command_truth.main(["--repo-root", str(tree)])

    out = capsys.readouterr().out
    assert "env.live_path_mismatch" not in out
    assert (status, finding_count(out)) == (clean_status, finding_count(clean))
