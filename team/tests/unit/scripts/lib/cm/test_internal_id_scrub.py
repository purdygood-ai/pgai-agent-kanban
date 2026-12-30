"""Tests of scripts/lib/cm/internal_id_scrub.py: the scrub every cell of rendered release notes passes through."""

from __future__ import annotations

import importlib.util
import pathlib
import re
from collections.abc import Callable

import pytest

_SOURCE = pathlib.Path(__file__).resolve().parents[5] / "scripts/lib/cm/internal_id_scrub.py"
# provenance-allowlist: synthetic fixture task ID
TASK = "CODER-20260115-001"

pytestmark = pytest.mark.rule("REL-07")


@pytest.fixture(scope="module")
def scrub() -> Callable[[str], str]:
    """The shipped scrub, loaded by path as the renderers load it."""
    spec = importlib.util.spec_from_file_location("internal_id_scrub_under_test", _SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._strip_internal_ids


@pytest.mark.parametrize(
    "task_id",
    [
        pytest.param(f"{TASK}-fix-the-board", id="with-its-slug"),
        pytest.param(TASK, id="without-a-slug"),
        pytest.param(f"{TASK.lower()}-fix-the-board", id="in-lower-case"),
    ],
)
def test_no_part_of_a_task_id_is_left_and_the_words_around_it_stay(scrub, task_id):
    cell = scrub(f"Deferred because {task_id} covers the area.")
    assert not re.search(r"coder|20260115|fix-the-board", cell, re.IGNORECASE)
    assert cell.startswith("Deferred because ")
    assert cell.endswith(" covers the area.")


def test_the_task_ids_of_every_role_are_scrubbed(scrub):
    # The agents of the task ID format <AGENT>-YYYYMMDD-NNN-slug.
    left = {
        role: cell
        for role in ("PM", "PO", "CODER", "WRITER", "TESTER", "CM")
        if "20260115" in (cell := scrub(f"Raised by {role}-20260115-001-a-slug today."))
    }
    assert left == {}


def test_every_task_id_of_a_cell_is_scrubbed(scrub):
    cell = scrub("Found by TESTER-20260115-002-verify; CODER-20260115-001 and CODER-20260115-003-board cover it.")
    assert "20260115" not in cell
    assert cell.startswith("Found by ")
    assert cell.endswith(" cover it.")


def test_a_cell_without_an_internal_id_is_left_as_it_is(scrub):
    cell = "KI-1.2.0.1: the board (narrow panes) freezes since v1.2.0; run `kanban  status`."
    assert scrub(cell) == cell
