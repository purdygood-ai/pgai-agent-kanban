"""Tests of the operator data actions block triage may run for a blocked task."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from pgai_agent_kanban.overwatch.allowlisted_verbs import VerbRefused, run_allowlisted_verb, validated_args
from pgai_agent_kanban.overwatch.block_record import BlockRecord
from tests.fixtures.two_project import add_registered_project

_WHEN = "2026-01-15T12:00:00+00:00"
_RESTAMP = "verb=restamp-fixed-in; project=demo; version=v1.2.3; bugs={bugs}"


@pytest.fixture
def bugs(two_project_root: pathlib.Path) -> pathlib.Path:
    """The bug folder of project demo: two fixed bugs, one already stamped, and an open one."""
    folder = add_registered_project(two_project_root, "demo") / "bugs"
    folder.mkdir()
    for number, status, fixed_in in ((1, "done", ""), (2, "done", "v1.0.0"), (3, "open", "")):
        (folder / f"BUG-000{number}.md").write_text(
            f"# BUG-000{number}\n\n## Status\n{status}\n\n## Fixed In\n{fixed_in}\n\n## Severity\nlow\n",
            encoding="utf-8",
        )
    return folder


def _record(evidence: str) -> BlockRecord:
    return BlockRecord("agent_operator_data_action", "CODER", 0, _WHEN, _WHEN, "none", evidence, "fresh")


def _contents(folder: pathlib.Path) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(folder.iterdir())}


@pytest.mark.rule("OVW-08")
def test_the_restamp_fills_an_empty_fixed_in_and_never_overwrites_one(bugs, two_project_root):
    before = _contents(bugs)

    run = run_allowlisted_verb(two_project_root, validated_args(_record(_RESTAMP.format(bugs="BUG-0001,BUG-0002"))))

    assert run.changes == 1
    assert read_state_field(str(bugs / "BUG-0001.md"), "Fixed In").strip() == "v1.2.3"
    assert _contents(bugs) | {"BUG-0001.md": ""} == before | {"BUG-0001.md": ""}


@pytest.mark.rule("OVW-08")
@pytest.mark.parametrize(
    "evidence",
    [
        pytest.param("worktree=none; note=please restamp the bugs", id="remedy-in-prose-only"),
        pytest.param("verb=delete-bug; project=demo; bugs=BUG-0001", id="verb-not-on-the-list"),
        pytest.param(_RESTAMP.format(bugs="BUG-0001 && rm x"), id="argument-of-the-wrong-shape"),
        pytest.param(_RESTAMP.format(bugs="BUG-0001,BUG-0003"), id="one-bug-not-done"),
        pytest.param(_RESTAMP.format(bugs="BUG-0001,BUG-0009"), id="one-bug-that-does-not-exist"),
        pytest.param(
            "verb=restamp-fixed-in; project=stranger; version=v1.2.3; bugs=BUG-0001", id="project-not-registered"
        ),
    ],
)
def test_an_action_outside_the_allowlist_or_its_checks_is_refused_and_changes_no_bug(bugs, two_project_root, evidence):
    before = _contents(bugs)

    with pytest.raises(VerbRefused):
        run_allowlisted_verb(two_project_root, validated_args(_record(evidence)))

    assert _contents(bugs) == before
