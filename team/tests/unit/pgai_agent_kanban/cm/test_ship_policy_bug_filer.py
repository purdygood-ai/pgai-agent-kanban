"""pgai_agent_kanban/cm/ship_policy_bug_filer.py: one bug per unreadable input, none while a live bug covers it."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.ship_policy_bug_filer import FilingResult, file_or_cite_input_bug

# One input of each kind the release hands over: kind, field, raw value, source path.
INPUTS = {
    "report-value": ("Recommendation", "SHIPP-IT", "tasks/TESTER-1/artifacts/report.md"),
    "lookup-field": ("Release Version", "`v1.0.1`", "tasks/TESTER-1/README.md"),
    "tester-state": ("State", "WORKNG", "tasks/TESTER-1/status.md"),
    "release-pattern": ("Status", "v1.0.1.md=NON-FUNCTIONAL", "release-notes"),
}


@pytest.fixture
def bugs_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    folder = tmp_path / "bugs"
    folder.mkdir()
    return folder


def _file(
    bugs_dir: pathlib.Path,
    kind: str,
    *,
    field: str | None = None,
    raw_value: str | None = None,
    version: str = "v1.0.1",
) -> FilingResult:
    """Hand the filer the input of *kind* in INPUTS, with the given parts replaced."""
    default_field, default_value, source_path = INPUTS[kind]
    return file_or_cite_input_bug(
        str(bugs_dir),
        project="demo",
        version=version,
        kind=kind,
        field=field or default_field,
        raw_value=raw_value or default_value,
        source_path=source_path,
    )


def _contents(bugs_dir: pathlib.Path) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in bugs_dir.glob("BUG-*")}


@pytest.mark.rule("INTAKE-06")
@pytest.mark.parametrize("kind", list(INPUTS))
def test_an_input_a_live_bug_records_adds_nothing_whatever_that_bug_is_titled(bugs_dir, kind):
    first = _file(bugs_dir, kind)
    # Another title in the file name leaves the recorded key alone to say what the bug covers.
    path = pathlib.Path(first.bug_path)
    path.rename(path.with_name("BUG-0001-retitled-by-hand.md"))
    before = _contents(bugs_dir)

    again = _file(bugs_dir, kind, raw_value="another value", version="v1.0.2")

    assert (first.outcome, again.outcome, again.bug_id) == ("filed", "duplicate", first.bug_id)
    assert _contents(bugs_dir) == before


@pytest.mark.rule("INTAKE-06")
def test_each_class_of_unreadable_input_gets_a_bug_of_its_own(bugs_dir):
    results = [_file(bugs_dir, kind) for kind in INPUTS]
    results.append(_file(bugs_dir, "report-value", field="Systemic Risk"))

    assert [result.outcome for result in results] == ["filed"] * 5
    assert len({result.bug_id for result in results}) == 5
    assert len(_contents(bugs_dir)) == 5
