"""Tests of pgai_agent_kanban/cm/notes_status_section.py: the last three shipped releases."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.notes_status_section import (
    main,
    non_functional_pattern,
    restamp_status_value,
    stamp_status_placeholder,
    status_section_has_placeholder,
)

NF = "NON-FUNCTIONAL"


def _pattern(tmp_path: pathlib.Path, statuses: dict[str, str], active_rc: str | None = None):
    for version, status in statuses.items():
        (tmp_path / f"{version}.md").write_text(f"# Release Notes\n\n## Status\n{status}\n", encoding="utf-8")
    return non_functional_pattern(tmp_path, active_rc)


@pytest.mark.rule("SHIP-09")
def test_three_non_functional_releases_in_a_row_are_the_pattern(tmp_path: pathlib.Path):
    found = _pattern(
        tmp_path, {"v1.0.0": "FUNCTIONAL", "v1.1.0": NF, "v1.2.0": f"**{NF}**", "v1.3.0": f"<!-- guidance -->\n{NF}"}
    )
    assert found.detected
    assert found.window == ["v1.1.0.md", "v1.2.0.md", "v1.3.0.md"]


@pytest.mark.rule("SHIP-09")
@pytest.mark.parametrize(
    "statuses",
    [
        {"v1.1.0": NF, "v1.2.0": "KNOWN-BUGS", "v1.3.0": NF},
        {"v1.2.0": NF, "v1.3.0": NF},
    ],
    ids=["one of the three works", "only two releases"],
)
def test_fewer_than_three_non_functional_in_a_row_is_no_pattern(tmp_path: pathlib.Path, statuses: dict[str, str]):
    assert not _pattern(tmp_path, statuses).detected


@pytest.mark.rule("SHIP-09")
def test_the_last_three_are_taken_in_version_order(tmp_path: pathlib.Path):
    found = _pattern(tmp_path, {"v1.7.0": NF, "v1.8.0": NF, "v1.9.0": NF, "v1.10.0": "FUNCTIONAL"})
    assert not found.detected
    assert found.window == ["v1.8.0.md", "v1.9.0.md", "v1.10.0.md"]


@pytest.mark.rule("SHIP-09")
@pytest.mark.parametrize(
    ("not_shipped", "earliest", "expected"),
    [
        ({"v1.4.0": NF}, "FUNCTIONAL", False),
        ({"v1.4.0": "KNOWN-BUGS"}, NF, True),
        ({"v1.3.1": "PENDING-RELEASE"}, NF, True),
    ],
    ids=["active RC is not a third failure", "active RC does not break the row", "pending notes do not break the row"],
)
def test_the_active_rc_and_pending_notes_are_not_shipped_releases(
    tmp_path: pathlib.Path, not_shipped: dict[str, str], earliest: str, expected: bool
):
    statuses = {"v1.1.0": earliest, "v1.2.0": NF, "v1.3.0": NF, **not_shipped}
    assert _pattern(tmp_path, statuses, active_rc="v1.4.0").detected is expected


_NOTES_ABOVE_THE_VALUE = {
    "template comment above the value": (
        "# Release Notes\n\n## Status\n<!-- The release stamps the decision over PENDING-RELEASE. -->\n\n{value}\n"
    ),
    "quoted opener": "# Release Notes\n\nA `<!--`, or a bare <!-- in a line, was cut.\n\n## Status\n{value}\n",
}


@pytest.mark.rule("REL-07")
@pytest.mark.parametrize("text", _NOTES_ABOVE_THE_VALUE.values(), ids=_NOTES_ABOVE_THE_VALUE)
def test_the_decided_status_replaces_the_value_and_nothing_else(text: str):
    text += "\n## Known Issues\nNone.\n\n<!-- end of the notes -->\n"
    stamped = text.format(value="KNOWN-BUGS")

    draft = text.format(value="PENDING-RELEASE")
    assert status_section_has_placeholder(draft)
    assert stamp_status_placeholder(draft, "KNOWN-BUGS") == stamped
    assert not status_section_has_placeholder(stamped)

    assert restamp_status_value(text.format(value="FUNCTIONAL"), "KNOWN-BUGS") == (stamped, "FUNCTIONAL")
    assert restamp_status_value(stamped, "KNOWN-BUGS") is None


@pytest.mark.rule("SHIP-09")
@pytest.mark.parametrize(
    ("earliest", "active", "exit_code"),
    [("FUNCTIONAL", NF, 1), (NF, "FUNCTIONAL", 0)],
    ids=["active RC is not a third failure", "active RC does not hide the pattern"],
)
def test_the_release_is_told_of_the_pattern_without_its_own_notes(tmp_path: pathlib.Path, earliest, active, exit_code):
    _pattern(tmp_path, {"v1.1.0": earliest, "v1.2.0": NF, "v1.3.0": NF, "v1.4.0": active})
    assert main(["non-functional-pattern", str(tmp_path), "--active-rc", "v1.4.0"]) == exit_code


@pytest.mark.rule("REL-07")
def test_a_placeholder_that_survives_the_stamp_in_a_second_status_section_is_seen():
    draft = "# Notes\n\n## Status\nPENDING-RELEASE\n\n## Features\nNone\n\n## Status\nPENDING-RELEASE\n"
    stamped = stamp_status_placeholder(draft, "FUNCTIONAL")
    assert "## Status\nFUNCTIONAL\n" in stamped
    assert status_section_has_placeholder(stamped)


@pytest.mark.rule("REL-07")
@pytest.mark.parametrize(
    "body",
    ["PENDING-RELEASE\n", "<!--\n## Status\nPENDING-RELEASE\n-->\n"],
    ids=["no heading", "heading only inside a comment"],
)
def test_notes_without_a_status_heading_are_told_apart_from_stamped_ones(tmp_path: pathlib.Path, capsys, body: str):
    notes = tmp_path / "v1.4.0.md"
    notes.write_text(f"# Notes\n\n{body}\n## Features\nNone\n", encoding="utf-8")
    assert main(["has-placeholder", str(notes)]) == 0
    assert capsys.readouterr().out.strip() == "no-section"
