"""Tests of team/scripts/set-version-ceiling.sh: what it changes in a project.cfg and what it leaves alone."""

from __future__ import annotations

import pathlib
import stat

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("VER-03")

CFG = """\
# Our project \u2014 edited by hand
[project]
project_name = project-a
max_patch = not a ceiling here

[versioning]
; caps agreed with the team
max_patch = 21
   # indented comment
max_minor=13
max_major   =   0
max_priorities_per_run = 1

[release]
ship_posture = matrix\t
"""


def _cfg_file(root: pathlib.Path, text: str = CFG) -> pathlib.Path:
    path = root / "projects/project-a/project.cfg"
    path.write_bytes(text.encode("utf-8"))
    return path


def _run(tmp_path: pathlib.Path, root: pathlib.Path, *flags: str) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(
        tmp_path,
        f"bash scripts/set-version-ceiling.sh --project project-a {' '.join(flags)}",
        base_env=env,
    )


def _split(text: str, keys: set[str]) -> tuple[dict[str, str], list[str]]:
    """The [versioning] values of *keys*, and every other line of the file with its line ending."""
    values, others, section = {}, [], ""
    for line in text.splitlines(keepends=True):
        key, _, value = line.partition("=")
        section = line.strip() if line.startswith("[") else section
        if section == "[versioning]" and key.strip() in keys:
            values[key.strip()] = value.strip()
        else:
            others.append(line)
    return values, others


@pytest.mark.parametrize(
    ("flags", "written"),
    [
        (["--patch", "40"], {"max_patch": "40"}),
        (["--minor", "7", "--major", "2"], {"max_minor": "7", "max_major": "2"}),
        (
            ["--no-patch", "--no-minor", "--no-major"],
            {"max_patch": "none", "max_minor": "none", "max_major": "none"},
        ),
    ],
    ids=["patch", "minor-and-major", "all-lifted"],
)
def test_only_the_ceilings_given_change_and_the_rest_of_the_file_stays(tmp_path, two_project_root, flags, written):
    cfg = _cfg_file(two_project_root)
    cfg.chmod(0o640)

    result = _run(tmp_path, two_project_root, *flags)

    assert result.returncode == 0, result.stderr
    values, others = _split(cfg.read_bytes().decode("utf-8"), set(written))
    assert values == written
    assert others == _split(CFG, set(written))[1]
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o640


def test_a_ceiling_the_file_does_not_have_is_added_beside_the_others(tmp_path, two_project_root):
    before = CFG.replace("max_patch = 21\n", "")
    cfg = _cfg_file(two_project_root, before)

    result = _run(tmp_path, two_project_root, "--patch", "40")

    assert result.returncode == 0, result.stderr
    values, others = _split(cfg.read_bytes().decode("utf-8"), {"max_patch"})
    assert (values, "".join(others)) == ({"max_patch": "40"}, before)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(
            "max_patch = 21\r\nmax_minor = 13\r\n",
            "\nmax_patch=40\r\nmax_minor = 13\r\n",
            id="windows-line-endings",
        ),
        pytest.param(
            "max_minor = 13\r\n",
            "max_minor = 13\r\nmax_patch=40\r\n",
            id="windows-line-endings-and-a-key-to-add",
        ),
        pytest.param(
            "max_patch = 21\nmax_minor = 13",
            "max_minor = 13\n",
            id="no-final-newline",
        ),
        pytest.param(
            "max_patch = 21  # agreed in the review\n",
            "\nmax_patch=40  # agreed in the review\n",
            id="comment-on-the-changed-line",
        ),
    ],
)
def test_line_endings_and_a_comment_beside_the_value_survive_a_change(tmp_path, two_project_root, before, after):
    cfg = _cfg_file(two_project_root, f"[versioning]\n{before}")

    result = _run(tmp_path, two_project_root, "--patch", "40")

    assert result.returncode == 0, result.stderr
    assert cfg.read_bytes().endswith(after.encode())


def test_show_marks_a_default_a_lifted_and_an_invalid_ceiling(tmp_path, two_project_root):
    text = "[versioning]\nmax_patch = none\nmax_major = O\n"
    cfg = _cfg_file(two_project_root, text)

    result = _run(tmp_path, two_project_root, "--show")

    assert result.returncode == 0, result.stderr
    shown = dict(line.split("=", 1) for line in result.stdout.splitlines() if line.startswith("max_"))
    assert (shown["max_patch"], shown["max_minor"]) == ("none", "13 (default)")
    assert shown["max_major"].startswith("O ") and "invalid" in shown["max_major"]
    assert cfg.read_text(encoding="utf-8") == text


def test_a_call_with_no_action_is_refused_and_changes_nothing(tmp_path, two_project_root):
    cfg = _cfg_file(two_project_root)

    result = _run(tmp_path, two_project_root)

    assert result.returncode == 1
    assert "--no-patch" in result.stderr and result.stdout == ""
    assert cfg.read_bytes() == CFG.encode("utf-8")
