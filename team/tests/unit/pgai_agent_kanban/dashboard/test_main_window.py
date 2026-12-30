"""Tests of ``pgai_agent_kanban/dashboard/main_window.py``: the one gather behind the main window."""

from __future__ import annotations

import os
import pathlib
from typing import Any

import pytest

from pgai_agent_kanban.dashboard import main_window
from pgai_agent_kanban.dashboard.main_window import (
    build_snapshot,
    format_snapshot,
    parse_snapshot,
)
from tests.fixtures.configured_rc import record_remote_contacts
from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.project_dev_tree import use_dev_tree
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.throwaway_repo import ThrowawayRepo, copy_throwaway_repo


@pytest.fixture(autouse=True)
def _own_git_surroundings(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No git settings of the operator's, and no repository above the test's folder."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _document(root: pathlib.Path, clock: FixedClock) -> dict[str, Any]:
    """The main window's document of *root*, read back."""
    return parse_snapshot(format_snapshot(build_snapshot(root, now=clock.epoch)))


def _project_facts(root: pathlib.Path, clock: FixedClock) -> dict[str, dict[str, str]]:
    """The keys the main window's document holds for each project of *root*."""
    return _document(root, clock)["projects"]


def _misspell_active_rc(root: pathlib.Path, project: str) -> None:
    """Make *project*'s Active RC a value that names no version."""
    state = root / "projects" / project / "release-state.md"
    text = state.read_text(encoding="utf-8")
    state.write_text(text.replace("## Active RC\nnone\n", "## Active RC\nv1.2\n"), encoding="utf-8")


def _shipped(facts: dict[str, str]) -> list[str]:
    """The tags of the last-shipped list, in the order shown."""
    return [facts[f"LAST_SHIPPED_{slot}"] for slot in range(1, 6) if facts[f"LAST_SHIPPED_{slot}"]]


@pytest.mark.rule("DASH-06")
def test_the_last_shipped_list_reads_each_projects_own_dev_tree_with_its_branch_prefix(
    two_project_root: pathlib.Path,
    throwaway_repo_template: ThrowawayRepo,
    tmp_path: pathlib.Path,
    fixed_clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
):
    versions = {
        "project-a": ["v1.10.0", "v1.9.0"],
        "project-b": ["v2.1.0"],
        "dashboard": ["v3.0.0"],
    }
    prefixes = {"project-a": "ai_", "project-b": "rel_", "dashboard": "ai_"}
    for name, prefix in prefixes.items():
        repo = copy_throwaway_repo(throwaway_repo_template, tmp_path / name)
        for version in versions[name]:
            repo.git("tag", f"{prefix}{version}")
        # A tag the project's prefix does not cover is not the project's.
        repo.git("tag", "other_v7.0.0")
        if name == "dashboard":
            # The checkout the dashboard itself was started with.
            monkeypatch.setenv("PGAI_DEV_TREE_PATH", str(repo.tree))
        else:
            use_dev_tree(two_project_root, name, repo.tree, prefix)

    shown = _project_facts(two_project_root, fixed_clock)

    for name in ("project-a", "project-b"):
        assert [tag.removeprefix(prefixes[name]) for tag in _shipped(shown[name])] == versions[name]
        assert shown[name]["LAST_SHIPPED_NOTE"] == ""


@pytest.mark.rule("DASH-06")
@pytest.mark.parametrize("is_folder", [False, True], ids=["missing", "not-a-repository"])
def test_a_dev_tree_that_cannot_be_read_is_named_and_the_next_project_still_listed(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    tmp_path: pathlib.Path,
    fixed_clock: FixedClock,
    is_folder: bool,
):
    unreadable = tmp_path / "gone-tree"
    if is_folder:
        unreadable.mkdir()
    use_dev_tree(two_project_root, "project-a", unreadable, "ai_")
    throwaway_repo.git("tag", "ai_v1.0.0")
    use_dev_tree(two_project_root, "project-b", throwaway_repo.tree, "ai_")

    shown = _project_facts(two_project_root, fixed_clock)

    assert str(unreadable) in shown["project-a"]["LAST_SHIPPED_NOTE"]
    assert _shipped(shown["project-a"]) == []
    assert len(_shipped(shown["project-b"])) == 1


@pytest.mark.rule("DASH-02", "DASH-06")
def test_a_repository_whose_tags_cannot_be_read_is_named(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    fixed_clock: FixedClock,
):
    throwaway_repo.git("tag", "ai_v1.0.0")
    (throwaway_repo.tree / ".git" / "packed-refs").write_text("not a ref line\n", encoding="utf-8")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

    shown = _project_facts(two_project_root, fixed_clock)

    assert shown["project-a"]["LAST_SHIPPED_NOTE"] == f"git tree not available: {throwaway_repo.tree}"
    assert _shipped(shown["project-a"]) == []


@pytest.mark.rule("DASH-06")
def test_a_repository_with_no_release_tags_shows_an_empty_list_and_no_note(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    fixed_clock: FixedClock,
):
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

    shown = _project_facts(two_project_root, fixed_clock)

    assert _shipped(shown["project-a"]) == []
    assert shown["project-a"]["LAST_SHIPPED_NOTE"] == ""


@pytest.mark.rule("DASH-02")
@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a file whatever its mode")
def test_a_release_state_that_cannot_be_read_shows_as_unknown_and_the_next_project_is_still_shown(
    two_project_root: pathlib.Path, fixed_clock: FixedClock
):
    for name in ("project-a", "project-b"):
        state = two_project_root / "projects" / name / "release-state.md"
        state.write_text(
            "# Release State\n\n## Active RC\nv1.2.0\n\n## RC Opened At\n2026-01-15T12:00:00Z\n\n"
            "## RC Opened By Task\nnone\n\n## Last Released\nv1.1.0\n",
            encoding="utf-8",
        )
    (two_project_root / "projects" / "project-a" / "release-state.md").chmod(0)

    shown = _project_facts(two_project_root, fixed_clock)

    fields = ("ACTIVE_RC", "LAST_RELEASED")
    assert [shown["project-b"][field] for field in fields] == ["v1.2.0", "v1.1.0"]
    assert [shown["project-a"][field] for field in fields] == ["unknown", "unknown"]


@pytest.mark.rule("DASH-02")
def test_a_release_state_that_fails_validation_carries_its_refusal(
    two_project_root: pathlib.Path, fixed_clock: FixedClock
):
    _misspell_active_rc(two_project_root, "project-a")

    shown = _project_facts(two_project_root, fixed_clock)

    assert "release-state" in shown["project-a"]["RELEASE_STATE_ERROR"]
    assert shown["project-b"]["RELEASE_STATE_ERROR"] == ""


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize(
    ("active_rc", "shown_as"),
    [
        pytest.param("v1.2", "unknown", id="not-a-version"),
        pytest.param(" v1.2.0 ", "v1.2.0", id="a-padded-version"),
        pytest.param("none", "none", id="none"),
        pytest.param(None, "none", id="missing-file"),
    ],
)
def test_an_active_rc_that_is_not_a_version_shows_as_unknown(
    two_project_root: pathlib.Path, fixed_clock: FixedClock, active_rc: str | None, shown_as: str
):
    state = two_project_root / "projects" / "project-a" / "release-state.md"
    if active_rc is None:
        state.unlink(missing_ok=True)
    else:
        text = state.read_text(encoding="utf-8")
        state.write_text(text.replace("## Active RC\nnone\n", f"## Active RC\n{active_rc}\n"), encoding="utf-8")

    assert _project_facts(two_project_root, fixed_clock)["project-a"]["ACTIVE_RC"] == shown_as


@pytest.mark.rule("DASH-02", "DASH-03")
def test_a_halt_state_that_cannot_be_read_shows_as_unknown_everywhere(
    two_project_root: pathlib.Path, fixed_clock: FixedClock, monkeypatch: pytest.MonkeyPatch
):
    def unreadable(_scopes: object) -> None:
        raise PermissionError("the halt files cannot be listed")

    monkeypatch.setattr(main_window, "halt_rows", unreadable)

    shown = _document(two_project_root, fixed_clock)

    assert shown["window"]["HALT_SUMMARY"] == "unknown"
    assert [state for state, _scope, _event in shown["halt_rows"]] == ["unknown"]
    assert {name: facts["HALT_LOCAL"] for name, facts in shown["projects"].items()} == {
        "project-a": "unknown",
        "project-b": "unknown",
    }


@pytest.mark.rule("DASH-03")
def test_a_global_halt_is_the_summary_and_the_projects_own_stops_are_still_shown(
    two_project_root: pathlib.Path, fixed_clock: FixedClock
):
    (two_project_root / "HALT").touch()
    (two_project_root / "projects" / "project-a" / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    (two_project_root / "projects" / "project-b" / "HALT").touch()

    shown = _document(two_project_root, fixed_clock)

    assert shown["window"]["HALT_SUMMARY"] == "GLOBAL"
    assert shown["halt_rows"] == [
        ("halted", "GLOBAL", ""),
        ("draining", "project-a", "coder"),
        ("halted", "project-b", ""),
    ]
    assert [shown["projects"][name]["HALT_LOCAL"] for name in ("project-a", "project-b")] == ["draining", "halted"]


@pytest.mark.rule("DASH-03")
def test_a_projects_halt_and_its_pending_halt_after_are_both_shown(
    two_project_root: pathlib.Path, fixed_clock: FixedClock
):
    project = two_project_root / "projects" / "project-a"
    (project / "HALT").touch()
    (project / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    # A HALT-AFTER at the kanban root is for no project: it adds nothing.
    (two_project_root / "HALT-AFTER").write_text("tester\n", encoding="utf-8")

    shown = _document(two_project_root, fixed_clock)

    assert shown["window"]["HALT_SUMMARY"] == "PROJECT"
    assert shown["halt_rows"] == [("halted", "project-a", ""), ("draining", "project-a", "coder")]
    facts = shown["projects"]["project-a"]
    assert (facts["HALT_LOCAL"], facts["HALT_TEXT"]) == ("halted", "HALT, HALT-AFTER coder")


@pytest.mark.rule("DASH-03")
def test_a_halt_in_a_folder_the_registry_does_not_list_is_not_reported(
    two_project_root: pathlib.Path, fixed_clock: FixedClock
):
    stray = two_project_root / "projects" / "stray"
    stray.mkdir()
    (stray / "HALT").touch()

    shown = _document(two_project_root, fixed_clock)

    assert shown["window"]["HALT_SUMMARY"] == "none"
    assert shown["halt_rows"] == [("normal", "", "")]


@pytest.mark.rule("DASH-06")
def test_the_gather_contacts_no_remote(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
    fixed_clock: FixedClock,
):
    throwaway_repo.git("tag", "ai_v1.0.0")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    record_remote_contacts(recording_shims, throwaway_repo)

    shown = _project_facts(two_project_root, fixed_clock)

    assert _shipped(shown["project-a"]) == ["ai_v1.0.0"]
    assert recording_shims.calls == []
