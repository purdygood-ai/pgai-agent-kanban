"""Tests of scripts/lib/cm/release_notes.sh: the release notes and the changelog a release commits before its tag."""

from __future__ import annotations

import re

import pytest

from tests.fixtures.release_lane import Squashed
from tests.fixtures.release_lane import lane as lane  # a fixture "squashed" builds on
from tests.fixtures.release_lane import squashed as squashed  # the fixture
from tests.fixtures.ship_policy_sandbox import section

VERSION = "v1.1.0"
TAG = f"ai_{VERSION}"
RC_BRANCH = f"ai_rc/{VERSION}"
NOTES = f"release-notes/{VERSION}.md"
SKIPPED_TABLE = "\n".join(
    [
        "| Substance (what was wrong) | Public ID (if disclosed) | Severity | Rationale for Skipping |",
        "|---|---|---|---|",
        "| The legend is cut off | internal-only | LOW | Deferred to a follow-up release. |",
    ]
)


def _run_stage(squashed: Squashed, *, status: str = "FUNCTIONAL", skipped: str = "") -> None:
    """Run the release-notes stage on the squashed release, with what the ship-policy stage decided."""
    script = """
for lib in release_ship_posture release_notes; do source "scripts/lib/cm/$lib.sh"; done
cm_release_generate_notes"""
    result = squashed.lane.run(
        script, MAIN_SHA=squashed.before, _RELEASE_NOTES_STATUS=status, _BUGS_SKIPPED_NOTES_BLOCK=skipped
    )
    assert result.returncode == 0, result.stderr


def _on_main(squashed: Squashed, path: str) -> str:
    """The content of *path* in the commit main is on."""
    return squashed.lane.repo.git("show", f"ai_main:{path}")


@pytest.mark.rule("REL-07")
def test_a_release_without_a_draft_commits_generated_notes_with_the_decided_status(squashed):
    _run_stage(squashed, status="KNOWN-BUGS", skipped=SKIPPED_TABLE)

    notes = _on_main(squashed, NOTES)
    assert section(notes, "Status") == "KNOWN-BUGS"
    assert section(notes, "Bugs Skipped") == SKIPPED_TABLE
    headings = re.findall(r"^## (.+)$", notes, re.MULTILINE)
    at = headings.index("Bugs Skipped")
    assert headings[at - 1 : at + 2] == ["Other Changes", "Bugs Skipped", "Known Issues"]


@pytest.mark.rule("REL-07")
@pytest.mark.parametrize("written_by", ["a-writer", "an-earlier-run"])
def test_notes_already_on_the_head_of_main_are_not_generated_again(squashed, written_by):
    repo = squashed.lane.repo
    if written_by == "a-writer":
        repo.commit(NOTES, "# Notes\n\n## Status\nKNOWN-BUGS\n\n## Features\n- Faster queue\n", "the stamped notes")
    else:
        _run_stage(squashed, status="KNOWN-BUGS", skipped=SKIPPED_TABLE)
        repo.git("branch", "-f", RC_BRANCH, "ai_main")
    notes, commits = _on_main(squashed, NOTES), repo.git("log", "--format=%H", "ai_main", "--", NOTES)

    _run_stage(squashed, status="FUNCTIONAL")

    assert _on_main(squashed, NOTES) == notes
    assert repo.git("log", "--format=%H", "ai_main", "--", NOTES) == commits


@pytest.mark.rule("REL-07")
def test_the_notes_of_a_bundle_list_the_bug_it_fixed_and_not_the_one_it_only_carried(squashed):
    project = squashed.lane.project
    items = []
    for number, (symptom, state) in enumerate((("The board freezes", "DONE"), ("The clock is wrong", "WONT-DO")), 1):
        bug = project / "bugs" / f"BUG-000{number}-item.md"
        bug.parent.mkdir(exist_ok=True)
        bug.write_text(f"# {bug.stem}\n\n## Status\nrunning\n\n## Symptom\n{symptom}.\n", encoding="utf-8")
        items.append(f"- {bug.name} (`{bug}`)\n")
        task = project / "tasks" / f"CODER-20260115-00{number}-fix"  # provenance-allowlist: synthetic fixture task ID
        task.mkdir(parents=True)
        (task / "README.md").write_text(
            f"# Task\n\n## Role\nCODER\n\n## Release Version\n{VERSION}\n\n## Inputs\n- {bug}\n", encoding="utf-8"
        )
        (task / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    requirements = project / "requirements"
    requirements.mkdir(exist_ok=True)
    (requirements / f"{VERSION}-bundle.md").write_text(
        f"# Bugfix bundle\n\n## Bundled Items\n{''.join(items)}", encoding="utf-8"
    )

    _run_stage(squashed)

    notes = _on_main(squashed, NOTES)
    assert "The board freezes" in section(notes, "Bug Fixes")
    assert "The clock is wrong" not in notes


@pytest.mark.rule("REL-08")
def test_the_changelog_of_the_release_is_on_main_while_there_is_no_tag_yet(squashed):
    lane = squashed.lane
    lane.repo.commit("release-notes/PUBLISHED", "", "no published release")
    lane.repo.commit("CHANGELOG.md", "# Changelog\n\nA stale text\n", "a stale changelog")

    _run_stage(squashed)

    changelog = _on_main(squashed, "CHANGELOG.md")
    assert re.search(rf"^## {re.escape(VERSION)}\b", changelog, re.MULTILINE)
    assert "A stale text" not in changelog
    assert lane.repo.git("status", "--porcelain", "CHANGELOG.md", NOTES) == ""
    assert lane.repo.git("tag", "--list", TAG) == ""


@pytest.mark.rule("REL-08")
def test_the_committed_changelog_does_not_call_a_bug_the_release_fixes_open(squashed):
    lane = squashed.lane
    lane.repo.commit("release-notes/v1.0.0.md", "# Notes\n\n**Release Date:** 2026-01-10\n\n## Status\nFUNCTIONAL\n")
    lane.repo.commit("release-notes/PUBLISHED", "v1.0.0\n", "one published release")
    bugs = lane.project / "bugs"
    bugs.mkdir(exist_ok=True)
    for number, symptom in {1: "The board freezes", 2: "The clock is wrong"}.items():
        (bugs / f"BUG-000{number}-item.md").write_text(
            f"# BUG-000{number}-item\n\n## Status\nrunning\n\n## Symptom\n{symptom}.\n\n"
            "## Affects\nv1.0.0\n\n## Fixed In\n",
            encoding="utf-8",
        )
    task = lane.project / "tasks" / "CODER-20260115-001-fix-board"  # provenance-allowlist: synthetic fixture task ID
    task.mkdir(parents=True)
    (task / "README.md").write_text(
        f"# Task\n\n## Release Version\n{VERSION}\n\n## Inputs\n- {bugs}/BUG-0001-item.md\n",
        encoding="utf-8",
    )
    (task / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")

    _run_stage(squashed)

    known = [line for line in _on_main(squashed, "CHANGELOG.md").splitlines() if "KI-1.0.0." in line]
    (fixed,) = [line for line in known if "The board freezes" in line]
    (carried,) = [line for line in known if "The clock is wrong" in line]
    assert not fixed.endswith("open")
    assert carried.endswith("open")
