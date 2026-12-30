"""Tests of ``scripts/dashboard/metadata.sh``: what the metadata pane shows of each project's settings."""

from __future__ import annotations

import pathlib
import re
import shlex
import shutil

import pytest

from tests.fixtures.git_network_stub import NETWORK_CAPABLE_VERBS
from tests.fixtures.project_dev_tree import use_dev_tree
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

#: A regular file whose first read fails with an input/output error, for root too.
UNREADABLE_FILE = "/proc/self/mem"


def _set_ceilings(root: pathlib.Path, project: str, value: str) -> None:
    """Write *value* as every version ceiling of *project*."""
    cfg = root / "projects" / project / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(re.sub(r"(?m)^(max_\w+) = .*$", rf"\1 = {value}", text), encoding="utf-8")


@pytest.mark.rule("DASH-02", "VER-02")
def test_a_malformed_version_ceiling_is_shown_as_invalid_and_not_as_no_ceiling(two_project_root: pathlib.Path):
    _set_ceilings(two_project_root, "project-a", "lots")
    _set_ceilings(two_project_root, "project-b", "none")
    env = build_scrubbed_env(
        home_dir=two_project_root.parent,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(two_project_root.parent / "temp"),
        },
    )

    done = run_bash(two_project_root.parent, "bash scripts/dashboard/metadata.sh --no-color", base_env=env)

    assert done.returncode == 0, done.stderr
    malformed, uncapped = re.split(r"(?m)^project-b$", re.split(r"(?m)^project-a$", done.stdout)[1])
    ceilings = re.compile(r"(?m)^\s*max (minor|major|patch):\s*(\S+)$")
    assert dict(ceilings.findall(malformed)) == dict.fromkeys(("minor", "major", "patch"), "invalid")
    assert dict(ceilings.findall(uncapped)) == dict.fromkeys(("minor", "major", "patch"), "none")


def _render(root: pathlib.Path, *shim_dirs: pathlib.Path) -> str:
    """What the pane prints for the kanban root *root*."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_path_dirs=shim_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
        },
    )
    done = run_bash(root.parent, "bash scripts/dashboard/metadata.sh --no-color", base_env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _values(shown: str, label: str) -> list[str]:
    """Each value the pane *shown* prints beside *label*, from the top."""
    return re.findall(rf"(?m)^ *{label}: +(.*)$", shown)


@pytest.mark.rule("DASH-03")
def test_the_halt_line_names_every_active_halt_and_drain(two_project_root: pathlib.Path):
    # A HALT-AFTER at the kanban root is for no project: it is not named.
    (two_project_root / "HALT-AFTER").write_text("tester\n", encoding="utf-8")
    (two_project_root / "projects/project-a/HALT").touch()
    (two_project_root / "projects/project-a/HALT-AFTER").write_text("rc:v1.2.3\n", encoding="utf-8")
    (two_project_root / "projects/project-b/HALT-AFTER").write_text("coder\n", encoding="utf-8")

    (line,) = _values(_render(two_project_root), "HALT")

    assert re.findall(r"(HALT(?:-AFTER)?) (GLOBAL|project-\w)", line) == [
        ("HALT", "project-a"),
        ("HALT-AFTER", "project-a"),
        ("HALT-AFTER", "project-b"),
    ]
    assert "v1.2.3" in line
    assert "coder" in line


@pytest.mark.rule("DASH-02", "DASH-03")
def test_the_halt_line_is_unknown_when_the_halt_state_cannot_be_read(
    two_project_root: pathlib.Path, recording_shims: RecordingShims
):
    real = shlex.quote(shutil.which("python3"))
    recording_shims.add("python3", body=f'[[ "$*" == *status_line* ]] && exit 1\nexec {real} "$@"')

    assert _values(_render(two_project_root), "HALT") == ["off"]
    assert _values(_render(two_project_root, recording_shims.bin_dir), "HALT") == ["unknown"]


@pytest.mark.rule("VER-02")
def test_each_absent_ceiling_is_shown_as_its_own_default(two_project_root: pathlib.Path):
    cfg = two_project_root / "projects/project-a/project.cfg"
    cfg.write_text(re.sub(r"(?m)^max_\w+ = .*\n", "", cfg.read_text(encoding="utf-8")), encoding="utf-8")

    shown = _render(two_project_root)

    assert [_values(shown, f"max {part}")[0] for part in ("major", "minor", "patch")] == ["0", "13", "21"]


@pytest.mark.rule("DASH-06")
def test_the_metadata_pane_runs_no_network_git(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims
):
    throwaway_repo.git("tag", "ai_v1.0.0")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    git = recording_shims.add("git", passthrough=True)

    shown = _render(two_project_root, recording_shims.bin_dir)

    assert "v1.0.0" in _values(shown, "last released")[0]
    assert git.calls
    assert [call for call in git.calls if not set(NETWORK_CAPABLE_VERBS).isdisjoint(call)] == []


@pytest.mark.rule("DASH-02")
def test_the_active_rc_is_shown_as_unknown_when_the_release_state_cannot_be_read(two_project_root: pathlib.Path):
    release_state = two_project_root / "projects/project-a/release-state.md"
    release_state.unlink()
    release_state.symlink_to(UNREADABLE_FILE)

    assert _values(_render(two_project_root), "active RC") == ["unknown", "none"]


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize(
    ("value", "shown"),
    [(None, "none"), ("none", "none"), ("", "none"), ("v1.2.3", "v1.2.3"), ("next week", "unknown")],
    ids=["no-file", "none", "no-value", "a-version", "not-a-version"],
)
def test_the_active_rc_is_none_only_for_no_rc_and_unknown_for_text_that_is_no_version(
    two_project_root: pathlib.Path, value: str | None, shown: str
):
    release_state = two_project_root / "projects/project-a/release-state.md"
    if value is None:
        release_state.unlink()
    else:
        text = f"# Release State\n\n## Active RC\n{value}\n\n## RC Opened At\nnone\n"
        release_state.write_text(text, encoding="utf-8")

    assert _values(_render(two_project_root), "active RC")[0] == shown
