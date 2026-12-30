"""Tests of pgai_agent_kanban/discovery/items.py: the items a bundle is made of."""

from __future__ import annotations

import io
import pathlib
import subprocess

import pytest

from pgai_agent_kanban.discovery.items import bug_severity, order_bundle_items, scan_unhandled_items
from pgai_agent_kanban.ops.write import ride_along_listing_line

TEAM = pathlib.Path(__file__).resolve().parents[4]


@pytest.mark.rule("SHIP-04")
def test_items_with_a_carry_forward_marker_lead_the_next_bundle(tmp_path):
    markers = {"a": None, "b": "v1.3.0", "c": "", "d": "v1.4.0"}
    lines = []
    for name, marker in markers.items():
        item = tmp_path / f"{name}.md"
        section = "" if marker is None else f"\n## Known Issue Carry Forward\n{marker}\n"
        item.write_text(f"# Bug\n\n## Status\nopen\n{section}", encoding="utf-8")
        lines.append(str(item))
    a, b, c, d = lines
    assert order_bundle_items("\n".join(lines)) == [b, d, a, c]


@pytest.mark.rule("SHIP-04")
def test_a_marked_item_leads_with_its_ride_along_note_kept(tmp_path):
    plain, marked = tmp_path / "plain.md", tmp_path / "marked.md"
    plain.write_text("# Bug\n\n## Status\nopen\n", encoding="utf-8")
    marked.write_text("# Bug\n\n## Status\nopen\n\n## Known Issue Carry Forward\nv1.3.0\n", encoding="utf-8")
    ride_along = f"{marked}\tRIDE_ALONG:BUG-0007"

    assert order_bundle_items(f"{plain}\n{ride_along}") == [ride_along, str(plain)]


@pytest.mark.rule("DISC-14")
def test_every_shipped_example_bug_carries_a_severity_line_discovery_reads():
    shipped = sorted(path for folder in ("demos", "templates") for path in (TEAM / folder).rglob("BUG-*.md"))

    assert shipped, "no shipped example bug file was found under team/demos or team/templates"
    assert [str(path.relative_to(TEAM)) for path in shipped if not bug_severity(str(path))] == []
    demo = TEAM / "demos/chomp-man-demo/intake/BUG-0002-no-color-change-power-pellet.md"
    assert bug_severity(str(demo)) == "low"


def _project(root: pathlib.Path, last_released: str = "v0.1.0") -> pathlib.Path:
    """A project folder with empty intake folders and a release-state.md at *last_released*."""
    for folder in ("bugs", "requirements"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\nnone\n\n## Last Released\n{last_released}\n", encoding="utf-8"
    )
    return root


def _bug(project: pathlib.Path, number: int, status: str = "open") -> pathlib.Path:
    path = project / "bugs" / f"BUG-{number:04d}-defect-{number}.md"
    path.write_text(f"# Bug\n\n**Severity:** low\n\n## Status\n{status}\n", encoding="utf-8")
    return path


def _listing(project: pathlib.Path, name: str, lines: list[str], *, status: str = "open") -> pathlib.Path:
    """A requirements file *name* at *status* whose ``## Bundled Items`` holds *lines*."""
    path = project / "requirements" / name
    items = "\n".join(lines)
    path.write_text(f"# Requirement\n\n## Status\n{status}\n\n## Bundled Items\n{items}\n", encoding="utf-8")
    return path


def _scan(project: pathlib.Path) -> tuple[list[str], str]:
    err = io.StringIO()
    offered = scan_unhandled_items(project / "bugs", "BUG-", err=err)
    return [pathlib.Path(path).name for path in offered], err.getvalue()


@pytest.mark.rule("DISC-16", "DISC-12")
def test_an_open_bug_an_open_requirement_rides_along_waits_and_the_rest_are_offered(tmp_path):
    project = _project(tmp_path)
    waiting, other = _bug(project, 1), _bug(project, 2)
    carried, orphan = _bug(project, 3, "running"), _bug(project, 4, "running")
    _listing(project, "v0.1.1-add-widget.md", [ride_along_listing_line(waiting)])
    _listing(project, "v0.0.9-bugfix-bundle-20260101.md", [f"- {carried.name} (`{carried}`)"], status="done")

    offered, err = _scan(project)

    assert offered == [other.name, orphan.name]
    assert f"skipping {waiting.name}: listed as a ride-along" in err
    assert "v0.1.1-add-widget.md" in err
    assert f"skipping {carried.name}: carried" in err
    assert f"WARNING: re-offering {orphan.name}" in err


@pytest.mark.rule("DISC-16")
@pytest.mark.parametrize(
    ("name", "listing_status", "ride_along", "last_released"),
    [
        ("v0.1.1-bugfix-bundle-20260101.md", "wont-do", False, "v0.1.0"),
        ("v0.1.1-bugfix-bundle-20260101.SUPERSEDED-on-cancel-20260102T000000Z.md", "open", False, "v0.1.0"),
        ("v0.1.1-bugfix-bundle-20260101.md", "open", False, "v0.1.0"),
        ("v0.1.1-add-widget.md", "wont-do", True, "v0.1.0"),
        ("v0.1.1-add-widget.md", "open", True, "v0.1.1"),
        ("v0.1.1-add-widget.SUPERSEDED-on-cancel-20260102T000000Z.md", "open", True, "v0.1.0"),
    ],
    ids=[
        "wont-do bundle",
        "superseded bundle",
        "open bugfix bundle",
        "requirement set to wont-do",
        "requirement at the last release",
        "superseded requirement",
    ],
)
def test_an_open_bug_no_open_requirement_rides_along_is_offered(tmp_path, name, listing_status, ride_along, last_released):
    project = _project(tmp_path, last_released)
    bug = _bug(project, 1)
    line = ride_along_listing_line(bug) if ride_along else f"- {bug.name} (`{bug}`)"
    _listing(project, name, [line], status=listing_status)

    offered, err = _scan(project)

    assert offered == [bug.name]
    assert "skipping" not in err


@pytest.mark.rule("DISC-16")
def test_the_ride_along_check_reads_the_requirement_as_often_for_200_bugs_as_for_2(tmp_path, monkeypatch):
    def reads_of_requirement(bug_count: int) -> int:
        project = _project(tmp_path / str(bug_count))
        bugs = [_bug(project, number) for number in range(1, bug_count + 1)]
        requirement = _listing(project, "v0.1.1-add-widget.md", [ride_along_listing_line(bugs[0])])
        reads = []
        real_read_text = pathlib.Path.read_text

        def counting_read_text(self, *args, **kwargs):
            if self == requirement:
                reads.append(self)
            return real_read_text(self, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(pathlib.Path, "read_text", counting_read_text)
            offered, _err = _scan(project)
        assert len(offered) == bug_count - 1
        return len(reads)

    def no_process(*args, **kwargs):
        raise AssertionError(f"the scan started a process: {args!r}")

    monkeypatch.setattr(subprocess.Popen, "__init__", no_process)

    assert reads_of_requirement(200) == reads_of_requirement(2)
