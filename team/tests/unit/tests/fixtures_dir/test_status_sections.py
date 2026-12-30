"""Tests of tests/fixtures/status_sections.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.status_sections import block_record, field, section

pytestmark = pytest.mark.rule("TEST-29")


@pytest.fixture
def status(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "status.md"
    text = f"# Status\n\n## State\nDONE\n\n## Empty\n\n## Block Record\n{block_record('branch')}\n\n## State Notes\nx\n"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_section_is_the_text_under_its_own_heading_only(status: pathlib.Path):
    assert section(status, "State") == "DONE"
    assert section(status, "Empty") == ""
    assert section(status, "Notes") is None


def test_a_field_is_read_from_the_section_named_and_no_other(status: pathlib.Path):
    assert field(status, "Block Record", "resume") == "branch"
    assert field(status, "State", "resume") is None
    assert field(status, "Notes", "resume") is None
