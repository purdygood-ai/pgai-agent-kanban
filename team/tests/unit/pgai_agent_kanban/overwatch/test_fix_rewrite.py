"""Tests of team/pgai_agent_kanban/overwatch/fix_rewrite.py: when a bug gets a new fix direction, and when not."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.overwatch.fix_rewrite import FixRewriteError, rewrite_bug_fix_section

_BUG = "# BUG-0007\n\n## Status\nopen\n\n## Symptom\nThe collector runs twice.\n"


@pytest.fixture
def bug(two_project_root: pathlib.Path) -> pathlib.Path:
    """A bug of project-a as the bug template leaves it: with no ``## Fix`` section."""
    path = two_project_root / "projects" / "project-a" / "bugs" / "BUG-0007-example.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(_BUG, encoding="utf-8")
    return path


def _rewrite(
    bug: pathlib.Path,
    *,
    name: str | None = None,
    forbidden: str = "Collect twice.",
    direction: str = "Collect once.",
    refs=("a1b2c3d",),
):
    return rewrite_bug_fix_section(
        str(bug.with_name(name or bug.name)),
        forbidden_approach=forbidden,
        correct_direction=direction,
        ground_truth_refs=refs,
        kanban_root=str(bug.parents[3]),
        project_name="project-a",
    )


def _tree(root: pathlib.Path) -> dict[pathlib.Path, bytes | None]:
    return {path: path.read_bytes() if path.is_file() else None for path in root.rglob("*")}


@pytest.mark.rule("OVW-08")
@pytest.mark.parametrize(
    "missing",
    [
        pytest.param({"name": "BUG-0008-other.md"}, id="bug file"),
        pytest.param({"forbidden": " "}, id="forbidden approach"),
        pytest.param({"refs": ()}, id="references"),
        pytest.param({"refs": (" ",)}, id="blank reference"),
        pytest.param({"refs": ("a1b2c3d", " ")}, id="blank reference among good ones"),
        pytest.param({"direction": " \t"}, id="blank correct direction"),
    ],
)
def test_a_rewrite_with_a_part_missing_is_refused_and_changes_nothing(bug, two_project_root, missing):
    before = _tree(two_project_root)

    with pytest.raises(FixRewriteError):
        _rewrite(bug, **missing)

    assert _tree(two_project_root) == before


@pytest.mark.rule("OVW-08")
def test_a_reference_is_written_exactly_as_given_with_its_blanks(bug):
    _rewrite(bug, refs=("  a1b2c3d ",))

    assert "-   a1b2c3d \n" in bug.read_text(encoding="utf-8")


@pytest.mark.rule("OVW-08")
def test_a_bug_with_no_fix_section_gets_the_rewrite_below_its_own_text(bug):
    _rewrite(bug)

    text = bug.read_text(encoding="utf-8")
    assert text.startswith(_BUG)
    added = text.removeprefix(_BUG)
    assert "## Fix (OVERWATCH rewrite)" in added.splitlines()
    assert all(part in added for part in ("Collect twice.", "Collect once.", "a1b2c3d"))


@pytest.mark.rule("OVW-25")
def test_a_bug_holding_bytes_that_are_not_utf8_gets_the_rewrite_and_keeps_them(bug):
    before = _BUG.encode() + b"It\x92s slow \xff here.\n"
    bug.write_bytes(before)

    _rewrite(bug)

    after = bug.read_bytes()
    assert after.startswith(before)
    assert b"## Fix (OVERWATCH rewrite)" in after.removeprefix(before).splitlines()
