"""Tests of pgai_agent_kanban/cm/changelog_writer.py: which known issues the changelog discloses, and under which ID."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.changelog_writer import regenerate
from pgai_agent_kanban.task_status import read_section

pytestmark = pytest.mark.rule("REL-08")

#: Every release of the project, newest first, and the ones that were published.
RELEASES = ["v1.3.0", "v1.2.0", "v1.1.0", "v1.0.0"]
PUBLISHED = ["v1.0.0", "v1.2.0"]


class Project:
    """A repository with release notes, and the project folder with its bugs and tasks."""

    def __init__(self, base: pathlib.Path) -> None:
        self.repo = base / "repo"
        self.bugs = base / "kanban" / "projects" / "demo" / "bugs"
        self.tasks = self.bugs.parent / "tasks"
        for directory in (self.repo / "release-notes", self.bugs, self.tasks):
            directory.mkdir(parents=True)
        for version in RELEASES:
            self.notes(version)

    def notes(
        self,
        version: str,
        body: str = "## Features\n- A feature\n",
        date: str = "**Release Date:** 2026-01-15\n",
    ) -> pathlib.Path:
        path = self.repo / "release-notes" / f"{version}.md"
        path.write_text(f"# Release Notes: demo {version}\n\n{date}\n{body}", encoding="utf-8")
        return path

    def bug(
        self,
        number: int,
        symptom: str,
        *,
        status: str = "open",
        affects: str = "v1.0.0",
        fixed_in: str = "",
    ) -> pathlib.Path:
        path = self.bugs / f"BUG-{number:04d}-item.md"
        path.write_text(
            f"# BUG-{number:04d}-item\n\n## Status\n{status}\n\n## Symptom\n{symptom}\n\n"
            f"## Affects\n{affects}\n\n## Fixed In\n{fixed_in}\n",
            encoding="utf-8",
        )
        return path

    def render(self, *, releasing: str | None = None) -> str:
        """Render the changelog as a release does, and leave it in the repository."""
        text = regenerate(
            self.repo,
            RELEASES,
            PUBLISHED,
            self.bugs,
            releasing=releasing,
            tasks_dir=self.tasks if releasing else None,
        )
        (self.repo / "CHANGELOG.md").write_text(text, encoding="utf-8")
        return text


@pytest.fixture
def project(tmp_path: pathlib.Path) -> Project:
    return Project(tmp_path)


def entry(changelog: str, version: str, section: str) -> str:
    """The body of one ### section in the entry of *version*."""
    release = changelog.split(f"\n## {version} ", 1)[1].split("\n## ", 1)[0]
    return release.split(f"### {section}\n", 1)[1].split("\n\n", 1)[0]


def public_id(bug: pathlib.Path) -> str:
    return (read_section(bug.read_text(encoding="utf-8"), "Public ID") or "").strip()


@pytest.mark.parametrize(
    ("affects", "fixed_in", "disclosed_as"),
    [
        pytest.param("v1.0.0", "", "KI-1.0.0.1", id="in-a-published-release"),
        pytest.param("v1.1.0", "v1.3.0", "KI-1.2.0.1", id="still-there-when-published"),
        pytest.param("v1.1.0", "v1.2.0", "", id="born-and-fixed-between-published"),
        pytest.param("v1.3.0", "", "", id="newer-than-any-published"),
    ],
)
def test_a_known_issue_is_disclosed_only_when_a_published_release_had_it(project, affects, fixed_in, disclosed_as):
    bug = project.bug(1, "The board freezes", affects=affects, fixed_in=fixed_in)
    changelog = project.render()
    assert public_id(bug) == disclosed_as
    assert ("The board freezes" in changelog) is bool(disclosed_as)
    assert "BUG-0001" not in changelog
    if disclosed_as:
        version = "v" + disclosed_as.removeprefix("KI-").rpartition(".")[0]
        assert disclosed_as in entry(changelog, version, "Known Issues")


def test_a_public_id_stays_with_its_bug_and_is_never_used_again(project):
    kept = project.bug(5, "The board freezes")
    removed = project.bug(6, "The queue is slow")
    project.render()
    assert (public_id(kept), public_id(removed)) == ("KI-1.0.0.1", "KI-1.0.0.2")

    removed.unlink()
    # A lower number sorts ahead of the bug that already holds the first ID.
    added = project.bug(2, "The clock is wrong")
    known = entry(project.render(), "v1.0.0", "Known Issues").splitlines()

    assert public_id(kept) == "KI-1.0.0.1"
    assert public_id(added) == "KI-1.0.0.3"
    titles = {"KI-1.0.0.1": "The board freezes", "KI-1.0.0.3": "The clock is wrong"}
    for ki, title in titles.items():
        assert [line for line in known if ki in line and title in line], known


def test_a_release_without_a_date_is_warned_about_and_shown_as_unknown(project, capsys):
    notes = project.notes("v1.3.0", date="")
    changelog = project.render()
    heading = next(line for line in changelog.splitlines() if line.startswith("## v1.3.0"))
    assert "unknown" in heading
    assert str(notes) in capsys.readouterr().err


@pytest.mark.parametrize(
    "requirement",
    [
        pytest.param("Requirements: v1.3.0 — Spend ceiling", id="by-its-title"),
        pytest.param("v1.3.0-spend-ceiling", id="by-its-file-name"),
    ],
)
def test_a_requirement_release_is_not_labeled_a_bugfix_release(project, requirement):
    project.notes("v1.3.0", f"## Features\nNone\n\n## Other Changes\n- {requirement}\n")
    implemented = entry(project.render(), "v1.3.0", "Implemented").lower()
    assert "bugfix" not in implemented
    assert "spend" in implemented and "ceiling" in implemented


def test_a_duplicate_bug_is_no_known_issue_and_gets_no_public_id(project):
    duplicate = project.bug(1, "The board freezes", status="duplicate")
    before = duplicate.read_bytes()
    assert "The board freezes" not in project.render()
    assert duplicate.read_bytes() == before


def test_a_done_bug_without_a_fixed_in_is_not_shown_as_open(project):
    project.bug(1, "The board freezes", status="done")
    project.bug(2, "The clock is wrong", status="open")
    done, still_open = entry(project.render(), "v1.0.0", "Known Issues").splitlines()
    assert "The board freezes" in done and not done.endswith("open")
    assert "The clock is wrong" in still_open and still_open.endswith("open")


@pytest.mark.parametrize(
    ("task_version", "shown_open"),
    [
        pytest.param("v1.3.0", False, id="fixed-by-this-release"),
        pytest.param("v1.2.0", True, id="fix-belongs-to-another-release"),
    ],
)
def test_a_bug_the_release_fixes_is_not_called_open_in_its_changelog(project, task_version, shown_open):
    bug = project.bug(1, "The board freezes", status="running")
    task = project.tasks / "CODER-20260115-001-fix-board"  # provenance-allowlist: synthetic fixture task ID
    task.mkdir()
    (task / "README.md").write_text(
        f"# Task\n\n## Release Version\n{task_version}\n\n## Inputs\n- {bug}\n",
        encoding="utf-8",
    )
    (task / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    (known,) = entry(project.render(releasing="v1.3.0"), "v1.0.0", "Known Issues").splitlines()
    assert "The board freezes" in known
    assert known.endswith("open") is shown_open
    text = bug.read_text(encoding="utf-8")
    assert read_section(text, "Status").strip() == "running"
    assert not read_section(text, "Fixed In").strip()
