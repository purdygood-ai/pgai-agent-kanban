"""Tests of team/scripts/lib/cm/release_archive.sh: the archive a release runs as its last step."""

from __future__ import annotations

import pathlib
import sys

import pytest

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

VERSION = "v1.4.0"
STEP = "source scripts/lib/cm/release_archive.sh; _cm_release_archive_finished_items; echo release-goes-on"


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> ArchiveSandbox:
    """A closed release of VERSION with one done bug beyond the archive count."""
    built = ArchiveSandbox(tmp_path, last_released=VERSION)
    built.set_archive_count(1)
    (built.root / "projects.cfg").write_text(f"[project:{built.project}]\npriority=1\n", encoding="utf-8")
    built.add_bug(1, "done")
    built.add_bug(2, "done")
    return built


def repo_lock(sandbox: ArchiveSandbox) -> pathlib.Path:
    lock = sandbox.root / "locks" / f"repo-wake-{sandbox.project}.lock"
    lock.parent.mkdir(exist_ok=True)
    return lock


def run_step(
    tmp_path: pathlib.Path, sandbox: ArchiveSandbox, repo: pathlib.Path, *, before: str = "", path_dirs: tuple = ()
) -> BashResult:
    """Run the release's archive step in the strict shell the release runs it in."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "KANBAN_ROOT": str(sandbox.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(sandbox.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PROJECT_NAME": sandbox.project,
            "REPO_ROOT": str(repo),
            "RC_BRANCH": f"ai_rc/{VERSION}",
            "ACTIVE_RC": VERSION,
            "RELEASE_STATE": str(sandbox.project_root / "release-state.md"),
        },
    )
    return run_bash(tmp_path, f"set -euo pipefail; {before} {STEP}", base_env=env)


def archived_bugs(sandbox: ArchiveSandbox) -> list[str]:
    return sorted(path.name for path in (sandbox.root / "archive" / sandbox.project / "bugs").glob("BUG-*.md"))


@pytest.mark.rule("REL-15")
@pytest.mark.parametrize("wake", [False, True], ids=["free-lock", "lock-held-by-the-releases-own-wake"])
def test_a_closed_rc_archives_the_finished_items(tmp_path, sandbox, throwaway_repo, wake):
    lock = repo_lock(sandbox)
    hold = f"exec 9>'{lock}'; flock -n 9; printf 'holder=wake\\npid=%s\\nop=chain\\ntask=none\\n' \"$$\" > '{lock}';"

    result = run_step(tmp_path, sandbox, throwaway_repo.tree, before=hold if wake else "")

    assert result.returncode == 0, result.stderr
    assert archived_bugs(sandbox) == ["BUG-0001-item-1.md"], result.stdout + result.stderr
    if wake:
        assert "holder=wake\n" in lock.read_text(encoding="utf-8")


@pytest.mark.rule("REL-15")
@pytest.mark.parametrize("still_open", ["rc-branch-present", "active-rc-named", "rc-canceled"])
def test_an_rc_that_no_release_closed_archives_nothing(tmp_path, sandbox, throwaway_repo, still_open):
    if still_open == "rc-branch-present":
        throwaway_repo.git("branch", f"ai_rc/{VERSION}")
    elif still_open == "active-rc-named":
        sandbox.set_release_state(active_rc=VERSION, last_released=VERSION)
    else:  # a cancel clears the RC fields and leaves Last Released where it was
        sandbox.set_release_state(active_rc="none", last_released="v1.3.0")
    before = sandbox.snapshot()

    result = run_step(tmp_path, sandbox, throwaway_repo.tree)

    assert result.returncode == 0, result.stderr
    assert sandbox.snapshot() == before


@pytest.mark.rule("REL-15")
def test_a_lock_another_process_holds_skips_the_archive_and_the_release_goes_on(
    tmp_path, sandbox, throwaway_repo, process_holder: ProcessHolder
):
    lock = repo_lock(sandbox)
    script = 'exec 9>"$1"; flock 9; printf "holder=other\\npid=%s\\nop=chain\\ntask=none\\n" "$$" > "$1"; read -r _'
    process_holder.start(["bash", "-c", script, "holder", str(lock)])
    wait_until(lambda: lock.exists() and "task=none" in lock.read_text(), what="the held repo lock")
    before = sandbox.snapshot()

    result = run_step(tmp_path, sandbox, throwaway_repo.tree)

    assert (result.returncode, result.stdout.splitlines()[-1]) == (0, "release-goes-on"), result.stderr
    assert sandbox.snapshot() == before
    assert "holder=other" in result.stderr


@pytest.mark.rule("REL-15")
@pytest.mark.parametrize("exit_code", [1, 2])
def test_a_failing_archive_never_changes_the_releases_exit(
    tmp_path, sandbox, throwaway_repo, recording_shims: RecordingShims, exit_code
):
    archive = recording_shims.add(
        "python3",
        body=f'[[ " $* " == *" run_archive "* ]] && exit {exit_code}\nexec "{sys.executable}" "$@"',
    )

    result = run_step(tmp_path, sandbox, throwaway_repo.tree, path_dirs=(recording_shims.bin_dir,))

    assert any("run_archive" in call for call in archive.calls), result.stderr
    assert (result.returncode, result.stdout.splitlines()[-1]) == (0, "release-goes-on"), result.stderr
