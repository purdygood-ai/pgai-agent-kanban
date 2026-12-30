"""Tests of team/pgai_agent_kanban/dashboard/rejected_listing.py."""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.dashboard.rejected_listing import render_rejected_listing
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.read import list_rejected

# The two name patterns docs/quarantine-recovery.md gives ("Filename patterns").
PRIORITY_PATTERN = r"^PRIORITY-(?:[0-9]{4}|[1-9][0-9]{4,5})(?:-[0-9]{8})?-[a-z0-9][a-z0-9-]*\.md$"
BUG_PATTERN = r"^BUG-(?:[0-9]{4}|[1-9][0-9]{4,5})(?:-[0-9]{8})?-[a-z0-9][a-z0-9-]*\.md$"


def _quarantine(
    root: pathlib.Path,
    project: str,
    folder: str,
    name: str,
    *,
    origin: str = "",
    reason: str = "malformed",
) -> None:
    """Put *name* in *folder* of *project*, with a sidecar when *origin* is given."""
    held = root / "projects" / project / folder / name
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_text("# A draft\n", encoding="utf-8")
    if origin:
        held.with_name(f"{name}.reason").write_text(
            f"original_type={origin}\noriginal_dir={root / 'projects' / project / origin}\n"
            f"rejected_at=2026-01-15T12:00:00Z\nreason={reason}\nretry_count=0\n",
            encoding="utf-8",
        )


def _listed(root: pathlib.Path, project: str | None = None) -> dict[tuple[str, str, str], str]:
    """The printed inventory: (project, intake folder, file name) -> the reason line's text."""
    text = render_rejected_listing(list_rejected(OpsContext(root), project), use_color=False, project=project)
    found = {}
    section = ("", "")
    name = ""
    for line in text.splitlines():
        if heading := re.fullmatch(r"project=(\S+) dir=(\S+)", line):
            section = (heading[1], heading[2])
        elif entry := re.fullmatch(r"  (.+?)  \(quarantined .+\)", line):
            name = entry[1]
            found[(*section, name)] = ""
        elif reason := re.fullmatch(r"  Reason: (.+)", line):
            found[(*section, name)] = reason[1]
    return found


@pytest.mark.rule("INTAKE-07")
def test_every_quarantined_file_of_both_layouts_is_listed_with_a_reason(
    two_project_root: pathlib.Path,
) -> None:
    _quarantine(
        two_project_root,
        "project-a",
        "rejected",
        "PRIORITY-2-sound-effects.md",
        origin="priority",
    )
    _quarantine(two_project_root, "project-a", "rejected", "notes.md")
    _quarantine(two_project_root, "project-a", "priority/.rejected", "PRIORITY-3-faster-boot.md")
    _quarantine(two_project_root, "project-a", "bugs/.rejected", "BUG-7-login-fails.md")
    _quarantine(two_project_root, "project-b", "requirements/.rejected", "v1.2-bad.md")

    listed = _listed(two_project_root)

    assert sorted(listed) == [
        ("project-a", "bugs", "BUG-7-login-fails.md"),
        ("project-a", "priority", "PRIORITY-2-sound-effects.md"),
        ("project-a", "priority", "PRIORITY-3-faster-boot.md"),
        ("project-a", "rejected", "notes.md"),
        ("project-b", "requirements", "v1.2-bad.md"),
    ]
    assert [entry for entry, reason in listed.items() if not reason] == []


@pytest.mark.rule("INTAKE-07")
def test_one_projects_listing_holds_that_projects_files_only(
    two_project_root: pathlib.Path,
) -> None:
    _quarantine(two_project_root, "project-a", "rejected", "BUG-7-login-fails.md", origin="bugs")
    _quarantine(
        two_project_root,
        "project-b",
        "rejected",
        "BUG-8-logout-fails.md",
        origin="bugs",
    )
    _quarantine(two_project_root, "project-b", "bugs/.rejected", "BUG-9-reset-fails.md")

    assert sorted(_listed(two_project_root, "project-b")) == [
        ("project-b", "bugs", "BUG-8-logout-fails.md"),
        ("project-b", "bugs", "BUG-9-reset-fails.md"),
    ]


@pytest.mark.rule("INTAKE-07")
@pytest.mark.parametrize(
    ("name", "origin", "recorded", "pattern"),
    [
        pytest.param(
            "PRIORITY-2-sound-effects.md",
            "priority",
            "under-padded",
            PRIORITY_PATTERN,
            id="broken-priority-name",
        ),
        pytest.param(
            "BUG-20260517-7-login-fails.md",
            "bugs",
            "date first",
            BUG_PATTERN,
            id="broken-bug-name",
        ),
        pytest.param(
            "BUG-0007-login-fails.md",
            "priority",
            "wrong prefix for priority",
            None,
            id="well-formed-name-in-the-wrong-folder",
        ),
    ],
)
def test_the_reason_listed_is_why_the_file_was_quarantined(
    two_project_root: pathlib.Path,
    name: str,
    origin: str,
    recorded: str,
    pattern: str | None,
) -> None:
    _quarantine(two_project_root, "project-a", "rejected", name, origin=origin, reason=recorded)

    listed = _listed(two_project_root)[("project-a", origin, name)]

    # The recorded reason says why; so does the pattern a broken name fails.
    assert recorded in listed or (pattern is not None and pattern in listed), listed


@pytest.mark.rule("INTAKE-07")
@pytest.mark.parametrize(
    ("name", "origin", "recorded", "expected"),
    [
        pytest.param(
            "PRIORITY-2-sound-effects.md",
            "priority",
            "under-padded",
            f"filename does not match expected pattern ({PRIORITY_PATTERN})",
            id="broken-name-keeps-its-pattern",
        ),
        pytest.param(
            "BUG-0007-login-fails.md",
            "",
            "",
            "pattern matches — unknown rejection reason (see logs)",
            id="well-formed-name-without-a-note",
        ),
        pytest.param(
            "BUG-0007-login-fails.md",
            "bugs",
            "  ",
            "pattern matches — unknown rejection reason (see logs)",
            id="well-formed-name-with-a-blank-reason",
        ),
        pytest.param(
            "BUG-0007-login-fails.md",
            "priority",
            "wrong prefix\\nfor priority",
            "wrong prefix\\nfor priority",
            id="escaped-line-break-stays-on-one-line",
        ),
    ],
)
def test_the_reason_line_reads(
    two_project_root: pathlib.Path, name: str, origin: str, recorded: str, expected: str
) -> None:
    folder = "rejected" if origin else "bugs/.rejected"
    _quarantine(two_project_root, "project-a", folder, name, origin=origin, reason=recorded)
    text = render_rejected_listing(list_rejected(OpsContext(two_project_root)), use_color=False)

    assert [line for line in text.splitlines() if line.lstrip().startswith("Reason:")] == [f"  Reason: {expected}"]
