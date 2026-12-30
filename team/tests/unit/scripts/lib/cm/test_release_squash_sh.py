"""Tests of scripts/lib/cm/release_squash.sh: one squash into main, its conflicts, and the check that follows it."""

from __future__ import annotations

import json
import pathlib
import re
import shlex
import subprocess

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.cm.bundle_family import compute_bundle_family
from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.release_lane import ReleaseLane
from tests.fixtures.release_lane import lane as lane  # the fixture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

VERSION = "v1.1.0"
TAG = f"ai_{VERSION}"
RC_BRANCH = f"ai_rc/{VERSION}"
SQUASH_THEN_TAG = f'cm_release_squash_to_main; git -C "$REPO_ROOT" tag {TAG}'


def _add_notes_on_the_rc(lane: ReleaseLane) -> None:
    lane.repo.git("checkout", "-q", RC_BRANCH)
    lane.repo.commit(f"release-notes/{VERSION}.md", "# Notes\n\n## Status\nFUNCTIONAL\n", "docs: notes")
    lane.repo.git("checkout", "-q", "ai_main")


@pytest.mark.rule("REL-05")
@pytest.mark.parametrize("notes_on_rc", [False, True], ids=["no-notes-yet", "notes-already-on-the-rc"])
def test_a_main_that_differs_from_the_rc_halts_with_an_inbox_entry_and_no_tag(lane, notes_on_rc):
    if notes_on_rc:
        _add_notes_on_the_rc(lane)
    lane.repo.commit("foreign.txt", "not from the RC\n", "a commit made on main during the RC")

    result = lane.run(SQUASH_THEN_TAG)

    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
    assert len(lane.inbox()) == 1
    assert lane.tag_commit() == ""


@pytest.mark.rule("REL-05")
def test_a_main_that_equals_the_rc_goes_on_to_the_tag(lane):
    _add_notes_on_the_rc(lane)

    result = lane.run(SQUASH_THEN_TAG)

    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    assert not lane.inbox()
    assert lane.repo.git("rev-parse", f"{TAG}^{{tree}}") == lane.repo.git("rev-parse", f"{RC_BRANCH}^{{tree}}")


@pytest.mark.rule("REL-05", "REL-29")
@pytest.mark.parametrize("rc_changed", [False, True], ids=["rc-unchanged", "rc-took-its-feature-back"])
def test_a_commit_made_on_main_after_an_interrupted_release_still_halts_the_rerun(lane, rc_changed):
    assert lane.run("cm_release_squash_to_main").returncode == 0
    # The interrupted run had committed the release's own notes; then somebody else committed on main.
    lane.repo.commit(f"release-notes/{VERSION}.md", "# Notes\n", f"Add release notes for {VERSION}")
    foreign = lane.repo.commit("foreign.txt", "not from the RC\n", "a commit made on main during the RC")
    if rc_changed:
        _take_the_feature_back(lane)

    result = lane.run(SQUASH_THEN_TAG)

    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
    assert "trigger-11" in result.stderr
    assert len(lane.inbox()) == 1
    assert lane.tag_commit() == ""
    assert lane.repo.git("merge-base", "--is-ancestor", foreign, "ai_main") == ""


def _remedies(lane: ReleaseLane, stderr: str) -> dict[str, str]:
    """The stop's remedy as the HALT file, the HALT Event, the inbox entry and stderr each hold it."""
    halt = re.search(r"^# remedy:\s+(.*)$", lane.halt_file.read_text(encoding="utf-8"), re.MULTILINE)
    event = (lane.project / "release-state.md").read_text(encoding="utf-8").partition("## HALT Event")[2]
    (entry,) = lane.inbox()
    return {
        "halt file": halt.group(1) if halt else "",
        "halt event": next((line[9:] for line in event.splitlines() if line.startswith("remedy:  ")), ""),
        "inbox": entry.how_to_answer.splitlines()[0].removeprefix("Remedy: "),
        "stderr": next((line[9:] for line in stderr.splitlines() if line.startswith("remedy:  ")), ""),
    }


def _printed_command(remedy: str, word: str) -> str:
    """The one command the remedy prints in backticks that holds *word*."""
    (command,) = [c for c in re.findall(r"`([^`]+)`", remedy) if word in c]
    return command


def _run_printed(lane: ReleaseLane, command: str) -> None:
    """Run a printed command as the operator would paste it into a shell."""
    done = subprocess.run(
        ["bash", "-c", command], capture_output=True, text=True, env=build_scrubbed_env(home_dir=lane.base)
    )
    assert done.returncode == 0, f"{command}\n{done.stdout}\n{done.stderr}"


def _tree_files(lane: ReleaseLane, ref: str) -> set[str]:
    return set(lane.repo.git("ls-tree", "-r", "--name-only", ref).splitlines())


def _merge_on_main(lane: ReleaseLane, name: str) -> str:
    """Land *name* on main through a merge commit of a side branch; the merge commit."""
    lane.repo.git("checkout", "-q", "-b", "side")
    lane.repo.commit(name, "from a side branch\n", "work on a side branch")
    lane.repo.git("checkout", "-q", "ai_main")
    lane.repo.git("merge", "-q", "--no-ff", "-m", "merge the side branch", "side")
    return lane.repo.git("rev-parse", "ai_main")


@pytest.mark.rule("REL-31", "REL-05")
@pytest.mark.parametrize("way_out", ["keep", "drop"])
def test_the_fidelity_stop_prints_both_ways_out_and_either_ships_on_the_next_run(lane, way_out):
    foreign = lane.repo.commit("foreign.txt", "not from the RC\n", "a commit made on main during the RC")

    stopped = lane.run(
        SQUASH_THEN_TAG, _TESTER_TASK_ID="TESTER-20260101-001-verify", PGAI_TASK_ID="CM-20260101-002-release"
    )

    assert stopped.returncode == 1, stopped.stderr
    assert "cm-release.trigger-11.fidelity-gate-divergence" in lane.halt_file.read_text(encoding="utf-8")
    assert lane.tag_commit() == ""
    assert lane.repo.git("rev-parse", "ai_main") == foreign
    remedies = _remedies(lane, stopped.stderr)
    remedy = remedies["halt file"]
    assert set(remedies.values()) == {remedy}, remedies
    assert "printed above" not in remedy and "next RC" not in remedy and "--force" not in remedy
    assert foreign[:12] in remedy
    git = f"git -C {shlex.quote(str(lane.repo.tree))}"
    keep = _printed_command(remedy, " merge --no-edit ")
    drop = _printed_command(remedy, " revert --no-edit ")
    assert keep == f"{git} checkout {RC_BRANCH} && {git} merge --no-edit ai_main"
    assert drop == f"{git} checkout ai_main && {git} revert --no-edit {foreign}"
    for key in ("TESTER-20260101-001-verify", "CM-20260101-002-release"):
        assert f"--key {key} --state BACKLOG" in _printed_command(remedy, key)

    _run_printed(lane, keep if way_out == "keep" else drop)
    lane.halt_file.unlink()
    rerun = lane.run(SQUASH_THEN_TAG)

    assert rerun.returncode == 0, rerun.stderr
    shipped = _tree_files(lane, TAG)
    assert "feature.txt" in shipped
    assert ("foreign.txt" in shipped) == (way_out == "keep")


@pytest.mark.rule("REL-31")
def test_the_fidelity_stop_reverts_every_commit_newest_first_a_merge_with_m_1(lane):
    merge = _merge_on_main(lane, "merged.txt")
    newest = lane.repo.commit("foreign.txt", "not from the RC\n", "a commit made on main during the RC")

    stopped = lane.run(SQUASH_THEN_TAG)

    assert stopped.returncode == 1, stopped.stderr
    remedy = _remedies(lane, stopped.stderr)["halt file"]
    assert remedy.index(newest[:12]) < remedy.index(merge[:12])
    drop = _printed_command(remedy, " revert --no-edit ")
    assert drop.endswith(
        f"revert --no-edit {newest} && git -C {shlex.quote(str(lane.repo.tree))} revert --no-edit -m 1 {merge}"
    )

    _run_printed(lane, drop)
    lane.halt_file.unlink()
    rerun = lane.run(SQUASH_THEN_TAG)

    assert rerun.returncode == 0, rerun.stderr
    assert _tree_files(lane, TAG) == _tree_files(lane, RC_BRANCH)


@pytest.mark.rule("REL-31")
def test_a_fidelity_stop_that_names_no_commit_prints_the_log_that_lists_them(lane):
    # A commit whose subject is one a release writes is not named as a commit the release did not make.
    landed = lane.repo.commit("README.md", "# Demo\nSee CHANGELOG.md\n", "Add CHANGELOG.md reference to README.md")

    stopped = lane.run(SQUASH_THEN_TAG)

    assert stopped.returncode == 1, stopped.stderr
    remedy = _remedies(lane, stopped.stderr)["halt file"]
    log = _printed_command(remedy, " log --oneline ")
    done = subprocess.run(
        ["bash", "-c", log], capture_output=True, text=True, env=build_scrubbed_env(home_dir=lane.base)
    )
    assert done.stdout.split()[0] == landed[: len(done.stdout.split()[0])]
    assert _printed_command(remedy, " merge --no-edit ")


def _take_the_feature_back(lane: ReleaseLane) -> None:
    """The RC removes its feature and adds a fix, after a release of it was interrupted."""
    lane.repo.git("checkout", "-q", RC_BRANCH)
    lane.repo.git("rm", "-q", "feature.txt")
    lane.repo.commit("fix.txt", "fix\n", "take the feature back")
    lane.repo.git("checkout", "-q", "ai_main")


def _rename_the_feature(lane: ReleaseLane) -> None:
    lane.repo.git("checkout", "-q", RC_BRANCH)
    lane.repo.git("mv", "feature.txt", "renamed.txt")
    lane.repo.git("commit", "-q", "-m", "rename the feature")
    lane.repo.git("checkout", "-q", "ai_main")


def _add_a_late_commit(lane: ReleaseLane) -> None:
    lane.repo.git("checkout", "-q", RC_BRANCH)
    lane.repo.commit("late.txt", "late\n", "a late commit")
    lane.repo.git("checkout", "-q", "ai_main")


def _release_commits(lane: ReleaseLane) -> list[str]:
    return [s for s in lane.repo.git("log", "--format=%s", "ai_main").splitlines() if s == f"Release {VERSION}"]


@pytest.mark.rule("REL-29")
@pytest.mark.parametrize(
    ("killed_after", "rc_change"),
    [
        pytest.param("notes", _take_the_feature_back, id="after-the-notes-rc-took-its-feature-back"),
        pytest.param("squash", _take_the_feature_back, id="after-the-squash-rc-took-its-feature-back"),
        pytest.param("readme", _add_a_late_commit, id="after-the-readme-line-rc-gained-a-commit"),
        pytest.param("notes", _rename_the_feature, id="after-the-notes-rc-renamed-a-file"),
    ],
)
def test_a_rerun_after_the_rc_changed_squashes_the_rc_as_it_is_now_onto_main_as_it_was(lane, killed_after, rc_change):
    before = lane.repo.git("rev-parse", "ai_main")
    lane.repo.git("checkout", "-q", RC_BRANCH)
    lane.repo.commit("README.md", "# Demo\nRC line\n", "the RC changes the end of the README")
    lane.repo.git("checkout", "-q", "ai_main")
    assert lane.run("cm_release_squash_to_main").returncode == 0
    if killed_after in ("notes", "readme"):
        lane.repo.commit(f"release-notes/{VERSION}.md", "# Notes\n", f"Add release notes for {VERSION}")
    if killed_after == "readme":
        lane.repo.commit("README.md", "# Demo\nRC line\nSee CHANGELOG.md\n", "Add CHANGELOG.md reference to README.md")
    interrupted = lane.repo.git("rev-parse", "ai_main")
    rc_change(lane)

    result = lane.run(SQUASH_THEN_TAG)

    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    assert lane.repo.git("rev-parse", f"{TAG}^{{tree}}") == lane.repo.git("rev-parse", f"{RC_BRANCH}^{{tree}}")
    assert _release_commits(lane) == [f"Release {VERSION}"]
    assert lane.repo.git("rev-parse", "ai_main^") == before
    assert f"it was at {interrupted[:12]}, now at {before[:12]}" in result.stdout
    assert "Fidelity gate: OK" in result.stdout


@pytest.mark.rule("REL-29")
def test_a_tag_that_holds_the_interrupted_run_stops_with_trigger_5b_until_it_is_deleted(lane):
    assert lane.run(SQUASH_THEN_TAG).returncode == 0
    main, tag = lane.repo.git("rev-parse", "ai_main"), lane.tag_commit()
    _take_the_feature_back(lane)

    stopped = lane.run(SQUASH_THEN_TAG)

    assert stopped.returncode == 1, stopped.stderr
    assert "cm-release.trigger-5b.tag-points-at-wrong-commit" in lane.halt_file.read_text(encoding="utf-8")
    assert f"git tag -d {TAG}" in stopped.stderr
    assert (lane.repo.git("rev-parse", "ai_main"), lane.tag_commit()) == (main, tag)

    lane.repo.git("tag", "-d", TAG)
    lane.halt_file.unlink()
    rerun = lane.run(SQUASH_THEN_TAG)

    assert rerun.returncode == 0, rerun.stderr
    assert lane.repo.git("rev-parse", f"{TAG}^{{tree}}") == lane.repo.git("rev-parse", f"{RC_BRANCH}^{{tree}}")
    assert _release_commits(lane) == [f"Release {VERSION}"]


@pytest.mark.rule("REL-23", "REL-05")
def test_a_rerun_after_the_remote_main_moved_takes_the_interrupted_run_off_main_and_still_halts(lane):
    assert lane.run("cm_release_squash_to_main").returncode == 0
    lane.repo.commit(f"release-notes/{VERSION}.md", "# Notes\n", f"Add release notes for {VERSION}")
    theirs = lane.repo.commit_on_remote("theirs.txt", "hello\n", "colleague: theirs")

    result = lane.run(SQUASH_THEN_TAG, push=True)

    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
    assert lane.tag_commit() == ""
    assert lane.repo.git("rev-parse", "ai_main") == theirs


@pytest.mark.rule("SHIP-11")
def test_a_rerun_stopped_before_the_tag_puts_main_back_behind_the_earlier_runs_squash(lane):
    before = lane.repo.git("rev-parse", "ai_main")
    assert lane.run("cm_release_squash_to_main").returncode == 0
    assert lane.repo.git("rev-parse", "ai_main") != before

    result = lane.run('cm_release_squash_to_main; cm_halt a.stop "a gate failed" "fix it"')

    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
    assert lane.repo.git("rev-parse", "ai_main") == before


@pytest.mark.rule("REL-04")
def test_the_rc_becomes_one_commit_on_main_and_a_rerun_adds_none(lane):
    before = lane.repo.git("rev-parse", "ai_main")
    lane.repo.git("checkout", "-q", RC_BRANCH)
    lane.repo.commit("second.txt", "second\n", "a second feature")

    first = lane.run("cm_release_squash_to_main")
    squashed = lane.repo.git("rev-parse", "ai_main")
    rerun = lane.run("cm_release_squash_to_main")

    assert (first.returncode, rerun.returncode) == (0, 0), first.stderr + rerun.stderr
    assert lane.repo.git("log", "--format=%P", f"{before}..{squashed}") == before
    assert lane.repo.git("rev-parse", f"{squashed}^{{tree}}") == lane.repo.git("rev-parse", f"{RC_BRANCH}^{{tree}}")
    assert lane.repo.git("rev-parse", "ai_main") == squashed


def _diverge(
    lane: ReleaseLane,
    both_edit: str | None = None,
    both_add: str | None = None,
    rc_deletes: str | None = None,
    main_deletes: str | None = None,
) -> str:
    """Change the named files on the RC and on main so that each one conflicts; main's new head."""
    repo = lane.repo
    shared = [name for name in (both_edit, rc_deletes, main_deletes) if name]
    for name in shared:
        repo.commit(name, "as it was\n", "a file both sides start with")
    repo.git("branch", "-f", RC_BRANCH, "ai_main")
    for branch, side, deleted in ((RC_BRANCH, "the RC's", rc_deletes), ("ai_main", "main's", main_deletes)):
        repo.git("checkout", "-q", branch)
        for name in filter(None, (both_edit, both_add, rc_deletes, main_deletes)):
            if name == deleted:
                repo.git("rm", "-q", "--", name)
                repo.git("commit", "-q", "-m", "delete a file")
            else:
                repo.commit(name, f"{side} text\n", "change a file")
    return repo.git("rev-parse", "HEAD")


@pytest.mark.rule("REL-04")
@pytest.mark.parametrize(
    "name", ["plain.txt", "two words.txt", "\u00fcbersicht.txt"], ids=["plain", "space", "non-ascii"]
)
def test_modify_delete_conflicts_take_the_rcs_side_and_leave_one_event(lane, name):
    kept = f"kept {name}"
    before = _diverge(lane, rc_deletes=name, main_deletes=kept)

    result = lane.run("cm_release_squash_to_main; _cm_release_close_auto_resolve_event")

    assert result.returncode == 0, result.stderr
    assert not (lane.repo.tree / name).exists()
    assert (lane.repo.tree / kept).read_text(encoding="utf-8") == "the RC's text\n"
    assert lane.repo.git("rev-parse", "ai_main^") == before
    assert lane.repo.git("status", "--porcelain") == ""
    state = (lane.project / "release-state.md").read_text(encoding="utf-8")
    assert state.count("## Auto-Resolve Event") == 1
    event = state.partition("## Auto-Resolve Event")[2]
    assert f"- {name} (" in event
    assert f"- {kept} (" in event
    assert not lane.halt_file.exists()


BUG = "BUG-0101-a-defect"
PRIORITY = "PRIORITY-0007-a-wish"
CODER_TASK = "CODER-20260115-002-fix"


def _open_the_rc(lane: ReleaseLane, *, requirements: str, items: tuple[str, ...] = (), ceiling: int = 3) -> None:
    """Record the lane's RC as open for the requirements file, its items and one task running."""
    root, project = lane.root, lane.project
    with (root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"\n[release]\nmax_rc_retries = {ceiling}\n")
    state = project / "release-state.md"
    state.write_text(
        state.read_text(encoding="utf-8").replace("## Active RC\nnone", f"## Active RC\n{VERSION}"), encoding="utf-8"
    )
    paths = [project / ("bugs" if item.startswith("BUG-") else "priority") / f"{item}.md" for item in items]
    for path in paths:
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"# {path.stem}\n\n## Status\nrunning\n", encoding="utf-8")
    listed = "".join(f"- {path.stem} (`{path}`)\n" for path in paths)
    requirements_dir = project / "requirements"
    requirements_dir.mkdir()
    (requirements_dir / f"{requirements}.md").write_text(
        f"# {requirements}\n\n## Status\nrunning\n" + (f"\n## Bundled Items\n\n{listed}" if listed else ""),
        encoding="utf-8",
    )
    task = project / "tasks" / CODER_TASK
    task.mkdir()
    (task / "README.md").write_text(f"# Task: {CODER_TASK}\n\n## Release Version\n{VERSION}\n", encoding="utf-8")
    (task / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    records = project / "release-state"
    (records / "history").mkdir(parents=True, exist_ok=True)
    family = compute_bundle_family(str(requirements_dir), VERSION, str(records))
    record = {"rc": VERSION, "outcome": "in_progress", "attempt": family["attempt"], "family_key": family["family_key"]}
    (records / f"{VERSION}.json").write_text(json.dumps(record), encoding="utf-8")


def _cancel_earlier_attempt(lane: ReleaseLane, requirements: str) -> None:
    """Leave the record of a cancelled first attempt at the same requirements file, under an earlier version."""
    earlier = lane.base / "earlier"
    earlier.mkdir()
    (earlier / f"v1.0.9-{requirements}.md").write_text("# a requirements file\n", encoding="utf-8")
    family = compute_bundle_family(str(earlier), "v1.0.9", "")
    record = {
        "rc": "v1.0.9",
        "outcome": "cancelled",
        "attempt": family["attempt"],
        "family_key": family["family_key"],
        "closed_at": "2026-01-14T12:00:00Z",
    }
    history = lane.project / "release-state" / "history"
    history.mkdir(parents=True)
    (history / "v1.0.9.json").write_text(json.dumps(record), encoding="utf-8")


def _use_the_real_cancel(lane: ReleaseLane) -> None:
    script = lane.root / "scripts" / "cm" / "cancel-rc.sh"
    script.parent.mkdir(parents=True)
    script.symlink_to(pathlib.Path(__file__).resolve().parents[5] / "scripts" / "cm" / "cancel-rc.sh")


def _status(lane: ReleaseLane, key: str) -> str:
    (path,) = lane.project.glob(f"*/{key}.md")
    return read_state_field(str(path), "Status")


def _task_state(lane: ReleaseLane) -> str:
    text = (lane.project / "tasks" / CODER_TASK / "status.md").read_text(encoding="utf-8")
    return task_status.section_value(text, "State")


def _assert_not_squashed(lane: ReleaseLane, main: str) -> None:
    assert lane.repo.git("rev-parse", "ai_main") == main
    assert lane.repo.git("rev-parse", "--abbrev-ref", "HEAD") == "ai_main"
    assert lane.repo.git("status", "--porcelain") == ""
    assert lane.tag_commit() == ""


def _assert_halted_with_the_rc_kept(lane: ReleaseLane, *items: str) -> None:
    """The HALT is written with one inbox entry, and the RC and its work are as they were."""
    assert lane.halt_file.exists()
    assert len(lane.inbox()) == 1
    assert lane.repo.git("branch", "--list", RC_BRANCH)
    assert read_state_field(str(lane.project / "release-state.md"), "Active RC") == VERSION
    assert [_status(lane, item) for item in items] == ["running"] * len(items)
    assert _task_state(lane) == "BACKLOG"


@pytest.mark.rule("REL-04")
def test_another_conflict_cancels_the_rc_returns_its_cargo_and_exits_5(lane):
    bundle = f"{VERSION}-bugfix-bundle-20260115"
    main = _diverge(lane, both_edit="edited.txt", both_add="added.txt", rc_deletes="deleted.txt")
    _open_the_rc(lane, requirements=bundle, items=(BUG, PRIORITY))
    _use_the_real_cancel(lane)

    result = lane.run("cm_release_squash_to_main")

    assert result.returncode == 5, result.stderr
    _assert_not_squashed(lane, main)
    assert not lane.halt_file.exists()
    (entry,) = lane.inbox()
    assert [name for name in ("edited.txt", "added.txt", "deleted.txt") if name not in entry.question] == []
    assert lane.repo.git("branch", "--list", RC_BRANCH) == ""
    assert read_state_field(str(lane.project / "release-state.md"), "Active RC") == "none"
    assert (_status(lane, BUG), _status(lane, PRIORITY), _status(lane, bundle)) == ("open", "open", "wont-do")
    assert _task_state(lane) == "WONT-DO"


@pytest.mark.rule("REL-04")
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("two words.txt", id="space"),
        pytest.param("docs/caf\u00e9.md", id="non-ascii"),
    ],
)
def test_the_inbox_entry_names_a_conflicting_path_as_it_is_written(lane, recording_shims: RecordingShims, name):
    _diverge(lane, both_edit=name)
    _open_the_rc(lane, requirements=f"{VERSION}-bugfix-bundle-20260115", items=(BUG,))
    recording_shims.add("cancel-rc.sh", at=lane.root / "scripts" / "cm" / "cancel-rc.sh")

    result = lane.run("cm_release_squash_to_main")

    assert result.returncode == 5, result.stderr
    (entry,) = lane.inbox()
    assert name in entry.question
    assert f"path(s): {name}" in result.stdout


@pytest.mark.rule("REL-04")
def test_a_conflict_under_an_approval_gate_halts_and_cancels_nothing(lane, recording_shims: RecordingShims):
    main = _diverge(lane, both_edit="edited.txt")
    _open_the_rc(lane, requirements=f"{VERSION}-bugfix-bundle-20260115", items=(BUG, PRIORITY))
    (lane.project / "tasks" / f"HUMAN-APPROVE-{VERSION}-003").mkdir()
    cancel = recording_shims.add("cancel-rc.sh", at=lane.root / "scripts" / "cm" / "cancel-rc.sh")

    result = lane.run("cm_release_squash_to_main")

    assert result.returncode == 1, result.stderr
    assert cancel.calls == []
    _assert_not_squashed(lane, main)
    _assert_halted_with_the_rc_kept(lane, BUG, PRIORITY)


@pytest.mark.rule("REL-04")
def test_a_cancel_that_fails_halts_and_reopens_no_bug(lane, recording_shims: RecordingShims):
    main = _diverge(lane, both_edit="edited.txt")
    _open_the_rc(lane, requirements=f"{VERSION}-bugfix-bundle-20260115", items=(BUG, PRIORITY))
    cancel = recording_shims.add("cancel-rc.sh", at=lane.root / "scripts" / "cm" / "cancel-rc.sh", exit_code=1)

    result = lane.run("cm_release_squash_to_main")

    assert result.returncode == 1, result.stderr
    assert len(cancel.calls) == 1
    _assert_not_squashed(lane, main)
    _assert_halted_with_the_rc_kept(lane, BUG, PRIORITY)


@pytest.mark.rule("REL-04")
@pytest.mark.parametrize("attempt", [1, 2])
def test_an_operators_requirements_file_is_planned_again_until_max_rc_retries(
    lane, recording_shims: RecordingShims, attempt
):
    if attempt == 2:
        _cancel_earlier_attempt(lane, "add-widget")
    _diverge(lane, both_edit="edited.txt")
    _open_the_rc(lane, requirements=f"{VERSION}-add-widget", ceiling=2)
    cancel = recording_shims.add("cancel-rc.sh", at=lane.root / "scripts" / "cm" / "cancel-rc.sh")

    result = lane.run("cm_release_squash_to_main")

    if attempt == 1:
        assert result.returncode == 5, result.stderr
        assert len(cancel.calls) == 1
        assert _status(lane, f"{VERSION}-add-widget") == "open"
        assert not lane.halt_file.exists()
    else:
        assert result.returncode == 1, result.stderr
        assert cancel.calls == []
        _assert_halted_with_the_rc_kept(lane, f"{VERSION}-add-widget")


@pytest.mark.rule("REL-04")
def test_a_squash_that_fails_without_a_conflicting_path_halts(lane, recording_shims: RecordingShims):
    main = lane.repo.git("rev-parse", "ai_main")
    _open_the_rc(lane, requirements=f"{VERSION}-bugfix-bundle-20260115", items=(BUG,))
    cancel = recording_shims.add("cancel-rc.sh", at=lane.root / "scripts" / "cm" / "cancel-rc.sh")
    real = shlex.quote(real_command("git"))
    recording_shims.add("git", body=f'[[ " $* " == *" merge "*" --squash "* ]] && exit 128\nexec {real} "$@"')

    result = lane.run(f"PATH={shlex.quote(str(recording_shims.bin_dir))}:$PATH; cm_release_squash_to_main")

    assert result.returncode == 1, result.stderr
    assert cancel.calls == []
    _assert_not_squashed(lane, main)
    _assert_halted_with_the_rc_kept(lane, BUG)


@pytest.mark.rule("REL-04", "REL-28")
def test_the_squash_checks_out_main_when_only_the_post_checkout_hook_fails(lane):
    lane.repo.git("checkout", "-q", RC_BRANCH)
    log = lane.base / "hook.log"
    lane.repo.post_checkout_hook(log, 1)

    result = lane.run("cm_release_squash_to_main")

    assert result.returncode == 0, result.stderr
    assert lane.repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
    assert lane.repo.git("rev-parse", "ai_main^{tree}") == lane.repo.git("rev-parse", f"{RC_BRANCH}^{{tree}}")
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    assert any("post-checkout" in line and "exited 1" in line for line in result.stderr.splitlines())
