"""Tests of pgai_agent_kanban/lib/bundle_items.py: which files in requirements/ list which items."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.bundle_items import ride_along_holders
from pgai_agent_kanban.ops.write import ride_along_listing_line

pytestmark = pytest.mark.rule("DISC-16")


def _requirements(project: pathlib.Path, last_released: str | None) -> pathlib.Path:
    """The project's requirements/ folder; a release-state.md at *last_released* unless it is None."""
    folder = project / "requirements"
    folder.mkdir(parents=True)
    if last_released is not None:
        (project / "release-state.md").write_text(
            f"# Release State\n\n## Active RC\nnone\n\n## Last Released\n{last_released}\n", encoding="utf-8"
        )
    return folder


def _write(folder: pathlib.Path, name: str, status: str, lines: list[str], target: str = "") -> pathlib.Path:
    path = folder / name
    version = f"## Target Version\n{target}\n\n" if target else ""
    items = "\n".join(lines)
    path.write_text(f"# R\n\n## Status\n{status}\n\n{version}## Bundled Items\n{items}\n", encoding="utf-8")
    return path


def test_each_item_an_open_requirement_rides_along_maps_to_the_first_such_requirement(tmp_path):
    folder = _requirements(tmp_path, "v0.1.0")
    one, two = tmp_path / "bugs" / "BUG-0001-a.md", tmp_path / "bugs" / "BUG-0002-b.md"
    _write(folder, "v0.1.2-later.md", "open", [ride_along_listing_line(one)])
    _write(folder, "v0.1.1-add-widget.md", "", [ride_along_listing_line(one), ride_along_listing_line(two)])
    _write(folder, "v0.1.3-bugfix-bundle-20260101.md", "open", [f"- BUG-0003-c.md (`{tmp_path}/bugs/BUG-0003-c.md`)"])

    assert ride_along_holders(folder) == {one.name: "v0.1.1-add-widget.md", two.name: "v0.1.1-add-widget.md"}


@pytest.mark.parametrize(
    ("status", "target", "last_released", "held"),
    [
        ("open", "", "none", True),
        ("open", "v0.1.1", "v0.1.1", False),
        ("open", "v0.1.1", "v0.2.0", False),
        ("open", "v0.1.1", "not-a-version", True),
        ("open", "", None, True),
        ("running", "", "v0.1.0", False),
        ("done", "", "v0.1.0", False),
        ("superseded", "", "v0.1.0", False),
    ],
    ids=[
        "nothing released",
        "at the last release",
        "below the last release",
        "unreadable last release",
        "no release-state file",
        "running requirement",
        "shipped requirement",
        "legacy superseded status",
    ],
)
def test_a_requirement_holds_its_ride_alongs_only_while_open_and_above_the_last_release(
    tmp_path, status, target, last_released, held
):
    folder = _requirements(tmp_path, last_released)
    bug = tmp_path / "bugs" / "BUG-0001-a.md"
    _write(folder, "v0.1.1-add-widget.md", status, [ride_along_listing_line(bug)], target)

    assert ride_along_holders(folder) == ({bug.name: "v0.1.1-add-widget.md"} if held else {})


def test_a_missing_requirements_folder_holds_nothing(tmp_path):
    assert ride_along_holders(tmp_path / "requirements") == {}
