"""Tests of pgai_agent_kanban/cm/release_notes_generator.py: how a release's notes name the change it made."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.cm import release_notes_generator
from pgai_agent_kanban.cm.changelog_writer import regenerate
from pgai_agent_kanban.ops.write import ride_along_listing_line
from pgai_agent_kanban.task_status import read_section

VERSION = "v1.2.0"
SLUG = f"{VERSION}-spend-ceiling"


@pytest.mark.rule("REL-22")
@pytest.mark.parametrize(
    ("head", "listed"),
    [
        pytest.param(
            f"# Requirements: {VERSION} — short title\n\n## Title\nStop a project at its spend ceiling\n",
            "Stop a project at its spend ceiling",
            id="title-line",
        ),
        pytest.param(f"# Requirements: {VERSION} — Spend ceiling\n", "Spend ceiling", id="heading-with-version"),
        pytest.param("# Requirements: Spend ceiling\n", "Spend ceiling", id="heading-with-label"),
        pytest.param("# Spend ceiling\n", "Spend ceiling", id="plain-heading"),
        pytest.param(f"# {SLUG}\n", "A project stops at its spend ceiling.", id="heading-that-repeats-the-file-name"),
    ],
)
def test_the_notes_and_the_changelog_list_a_requirement_by_its_title(tmp_path, head, listed):
    document = tmp_path / f"{SLUG}.md"
    document.write_text(
        f"{head}\n## Status\nrunning\n\n## Summary\nA project stops at its spend ceiling. The board says why.\n",
        encoding="utf-8",
    )
    repo, bugs = tmp_path / "repo", tmp_path / "bugs"
    bugs.mkdir()

    code = release_notes_generator.main(
        [str(document), str(repo), VERSION, "FUNCTIONAL", "2026-01-15", "demo", "none", f"ai_rc/{VERSION}"]
    )

    assert code == 0
    notes = (repo / "release-notes" / f"{VERSION}.md").read_text(encoding="utf-8")
    changelog = regenerate(repo, [VERSION], [], bugs)
    for text in (notes, changelog):
        assert [line for line in text.splitlines() if line.startswith("- ")] == [f"- {listed}"]


class _Release:
    """A project's bugs and tasks, and the notes generated from its release's requirements file."""

    def __init__(self, base):
        self.base = base
        self.bugs, self.tasks = base / "bugs", base / "tasks"
        self.bugs.mkdir()
        self.tasks.mkdir()

    def bug(self, number, symptom, *, task_state):
        """A running bug, and a task of the release that names it and is in *task_state*."""
        path = self.bugs / f"BUG-{number:04d}-item.md"
        path.write_text(f"# BUG-{number:04d}-item\n\n## Status\nrunning\n\n## Symptom\n{symptom}.\n", encoding="utf-8")
        task = self.tasks / f"CODER-20260115-{number:03d}-fix"  # provenance-allowlist: synthetic fixture task ID
        task.mkdir()
        (task / "README.md").write_text(
            f"# Task: Fix it\n\n## Role\nCODER\n\n## Release Version\n{VERSION}\n\n## Inputs\n- {path}\n",
            encoding="utf-8",
        )
        (task / "status.md").write_text(f"# Status\n\n## State\n{task_state}\n", encoding="utf-8")
        return path

    def notes(self, requirements, *, status="FUNCTIONAL", known="", skipped=""):
        document = self.base / f"{SLUG}.md"
        document.write_text(requirements, encoding="utf-8")
        argv = [str(document), str(self.base), VERSION, status, "2026-01-15", "demo", "none", f"ai_rc/{VERSION}"]
        assert release_notes_generator.main([*argv, known, skipped, str(self.tasks)]) == 0
        return (self.base / "release-notes" / f"{VERSION}.md").read_text(encoding="utf-8")


@pytest.fixture
def release(tmp_path):
    return _Release(tmp_path)


@pytest.mark.rule("REL-07")
def test_a_requirement_that_carries_a_ride_along_bug_is_listed_in_its_own_notes(release):
    rider = release.bug(1, "The board freezes", task_state="DONE")
    notes = release.notes(
        f"# Requirements: {VERSION} — Spend ceiling\n\n## Status\nrunning\n\n"
        f"## Bundled Items\n{ride_along_listing_line(rider)}\n"
    )
    assert read_section(notes, "Features").strip() == "- Spend ceiling"
    assert "The board freezes" in read_section(notes, "Bug Fixes")


@pytest.mark.rule("REL-07")
def test_a_bug_the_release_only_carried_is_listed_nowhere_in_its_notes(release):
    fixed = release.bug(1, "The board freezes", task_state="DONE")
    carried = release.bug(2, "The clock is wrong", task_state="WONT-DO")
    items = "".join(f"- {bug.name} (`{bug}`)\n" for bug in (fixed, carried))
    notes = release.notes(f"# Bugfix bundle\n\n## Bundled Items\n{items}")
    assert "The board freezes" in read_section(notes, "Bug Fixes")
    assert "The clock is wrong" not in notes


_SKIPPED_HEADER = "| Substance | Public ID | Severity | Rationale |\n|---|---|---|---|\n"
_KNOWN_BUGS_SENTENCE = (
    "This release ships with known bugs that did not block shipping; the Bugs Skipped table above lists them."
)


@pytest.mark.rule("REL-07")
def test_generated_notes_of_a_release_with_known_bugs_list_no_bug_twice(release):
    table = _SKIPPED_HEADER + "| The clock is wrong. | internal-only | MEDIUM | Deferred to a follow-up release. |"
    notes = release.notes(f"# Requirements: {VERSION} — Spend ceiling\n", status="KNOWN-BUGS", skipped=table)
    assert notes.count("The clock is wrong.") == 1
    assert read_section(notes, "Known Issues").strip() == _KNOWN_BUGS_SENTENCE


@pytest.mark.rule("REL-07")
@pytest.mark.parametrize(
    ("rows", "known_issues"),
    [
        pytest.param(
            [
                "| The board freezes. | PUB-7 | HIGH | Needs a redesign. |",
                "| The legend is misaligned. | internal-only | LOW | Cosmetic. |",
                "| The clock is wrong. | internal-only | unclear | Not yet rated. |",
            ],
            _KNOWN_BUGS_SENTENCE,
            id="a-row-above-low-or-not-rated",
        ),
        pytest.param(
            [
                "| The legend is misaligned. | internal-only | LOW | Cosmetic. |",
                "| The tooltip is late. | internal-only | low | Cosmetic. |",
            ],
            "This release ships with low-severity bugs unfixed; the Bugs Skipped table above lists them.",
            id="every-row-low",
        ),
    ],
)
def test_known_bugs_notes_point_at_the_bugs_skipped_table_they_are_given(release, rows, known_issues):
    table = _SKIPPED_HEADER + "\n".join(rows)
    notes = release.notes(f"# Requirements: {VERSION} — Spend ceiling\n", status="KNOWN-BUGS", skipped=table)
    assert read_section(notes, "Bugs Skipped").strip() == table
    for row in rows:
        assert notes.count(row.split("|")[1].strip()) == 1
    assert read_section(notes, "Known Issues").strip() == known_issues


@pytest.mark.rule("REL-07")
def test_known_bugs_notes_with_no_skipped_bug_read_none_under_known_issues(release):
    notes = release.notes(f"# Requirements: {VERSION} — Spend ceiling\n", status="KNOWN-BUGS")
    assert read_section(notes, "Known Issues").strip() == "None"


@pytest.mark.rule("SHIP-04")
@pytest.mark.parametrize("status", ["KNOWN-ISSUE", "NON-FUNCTIONAL"])
def test_known_issue_text_ignores_the_bugs_skipped_rows(release, status):
    known = "- The board freezes. (internal-only, not yet disclosed) — No workaround available."
    table = _SKIPPED_HEADER + "| The clock is wrong. | internal-only | MEDIUM | Deferred. |"
    notes = release.notes(f"# Requirements: {VERSION} — Spend ceiling\n", status=status, known=known, skipped=table)
    known_issues = read_section(notes, "Known Issues")
    assert known in known_issues.splitlines()
    assert "The clock is wrong." not in known_issues


@pytest.mark.rule("REL-07")
def test_generated_notes_carry_the_decided_status(release):
    notes = release.notes(f"# Requirements: {VERSION} — Spend ceiling\n", status="KNOWN-BUGS")
    assert read_section(notes, "Status").strip() == "KNOWN-BUGS"


@pytest.mark.rule("SHIP-04")
def test_generated_notes_of_a_known_issue_ship_tell_the_bugs_substance(release):
    known = "- The board freezes. (internal-only, not yet disclosed) — No workaround available."
    notes = release.notes(f"# Requirements: {VERSION} — Spend ceiling\n", status="KNOWN-ISSUE", known=known)
    assert known in read_section(notes, "Known Issues").splitlines()


def _writer_ticket(tasks, name, goal, *, opened_by, state="DONE"):
    """A WRITER ticket of VERSION whose attempt was opened by *opened_by*."""
    task = tasks / name
    task.mkdir(parents=True)
    (task / "README.md").write_text(
        f"# Task: {goal}\n\n## Role\nWRITER\n\n## Goal\n{goal}.\n\n## Prerequisites\n- {opened_by}\n\n"
        f"## Release Version\n{VERSION}\n",
        encoding="utf-8",
    )
    (task / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


@pytest.mark.rule("REL-13")
def test_a_document_finished_only_in_a_canceled_attempt_is_not_in_the_notes_and_one_of_the_newest_is(tmp_path):
    tasks = tmp_path / "tasks"
    first, second = "CM-20260115-001-open-rc-1-2-0", "CM-20260115-005-open-rc-1-2-0"
    _writer_ticket(tasks, "WRITER-20260115-002-guide", "Describe the old flag", opened_by=first)
    _writer_ticket(tasks, "WRITER-20260115-006-guide", "Describe the spend ceiling", opened_by=second)
    _writer_ticket(tasks, "WRITER-20260115-007-faq", "Answer the ceiling questions", opened_by=second, state="WONT-DO")

    assert release_notes_generator.shipped_documentation(str(tasks), VERSION) == ["- Describe the spend ceiling."]
