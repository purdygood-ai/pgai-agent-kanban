"""Tests of team/scripts/install-skills.sh: which skills it copies into a provider home, and what it leaves alone."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

# The documented limit: a description is under 500 characters.
LONGEST_DESCRIPTION = "d" * 499


def _skill(
    parent: pathlib.Path, folder: str, *, name: str | None = None, description: str = "Checks one thing."
) -> None:
    skill = parent / folder
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name or folder}\ndescription: {description}\n---\n\n# {folder}\n\nDo it.\n", encoding="utf-8"
    )
    (skill / "scripts" / "run.sh").write_text("echo shipped\n", encoding="utf-8")


def _files(folder: pathlib.Path) -> dict[str, str]:
    """Every file under *folder*, by relative path, with its text."""
    return {str(p.relative_to(folder)): p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def install(tmp_path, minimal_kanban_root, recording_shims):
    """Run the verb for claude, from ``tmp_path/source`` into ``tmp_path/skill-home``."""
    recording_shims.add("claude")

    def run(*options: str) -> BashResult:
        source, home = str(tmp_path / "source"), str(tmp_path / "skill-home")
        env = build_scrubbed_env(
            home_dir=tmp_path / "home",
            extra_path_dirs=[recording_shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(minimal_kanban_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            },
        )
        command = ["bash", "scripts/install-skills.sh", "--provider", "claude", "--dir", source, "--claude-home", home]
        return run_bash(tmp_path, shlex.join([*command, *options]), base_env=env)

    return run


@pytest.mark.rule("PROJ-10")
def test_only_valid_skills_are_copied_each_as_a_whole_folder(tmp_path, install):
    source = tmp_path / "source"
    _skill(source, "good")
    _skill(source, "longest-description", description=LONGEST_DESCRIPTION)
    _skill(source, "other-name", name="good")
    _skill(source, "long-description", description=LONGEST_DESCRIPTION + "d")
    _skill(source, "blank-description", description='""')
    _skill(source, "no-front-matter")
    (source / "no-front-matter" / "SKILL.md").write_text("# Just text\n", encoding="utf-8")

    result = install()

    assert result.returncode == 0, result.stderr
    home = tmp_path / "skill-home"
    assert sorted(entry.name for entry in home.iterdir()) == ["good", "longest-description"]
    assert _files(home / "good") == _files(source / "good")


@pytest.mark.rule("PROJ-10")
@pytest.mark.parametrize(
    "own_files",
    [
        {"SKILL.md": "---\nname: good\ndescription: My own wording.\n---\n\nMine.\n", "notes.md": "mine\n"},
        {"scripts/run.sh": "echo mine\n"},
    ],
    ids=["edited-skill-file", "own-folder-with-no-skill-file"],
)
def test_an_operator_owned_skill_is_overwritten_only_with_force(tmp_path, install, own_files):
    _skill(tmp_path / "source", "good")
    shipped = _files(tmp_path / "source" / "good")
    installed = tmp_path / "skill-home" / "good"
    for name, text in own_files.items():
        (installed / name).parent.mkdir(parents=True, exist_ok=True)
        (installed / name).write_text(text, encoding="utf-8")

    refused = install()
    left = _files(installed)
    forced = install("--force")

    assert (refused.returncode, left) == (3, own_files)
    assert forced.returncode == 0, forced.stderr
    assert _files(installed) == own_files | shipped


@pytest.mark.rule("PROJ-06")
@pytest.mark.parametrize("over_an_edited_skill", [False, True], ids=["no-skill-home", "forced-over-an-edited-skill"])
def test_a_dry_run_names_the_skills_it_would_install_and_writes_nothing(tmp_path, install, over_an_edited_skill):
    _skill(tmp_path / "source", "first-skill")
    _skill(tmp_path / "source", "second-skill")
    home = tmp_path / "skill-home"
    if over_an_edited_skill:
        _skill(home, "first-skill", description="My own wording.")
    before = home.exists(), _files(home), _files(tmp_path / "home")

    result = install("--dry-run", *(["--force"] if over_an_edited_skill else []))

    assert result.returncode == 0, result.stderr
    assert [name for name in ("first-skill", "second-skill") if name not in result.stdout] == []
    assert (home.exists(), _files(home), _files(tmp_path / "home")) == before
