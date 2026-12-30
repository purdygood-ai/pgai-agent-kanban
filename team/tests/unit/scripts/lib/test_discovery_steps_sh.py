"""Tests of scripts/lib/discovery_steps.sh: bundling bugs and priorities, and the version a bundle gets."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import stat

import pytest

from tests.fixtures.discovery_lane import (
    Lane,
    bundled,
    lane,  # noqa: F401 -- the fixture
    refusals,
    section,
    write_bundle,
)
from tests.fixtures.throwaway_repo import ThrowawayRepo

# Exit status of Lane.run when the call found nothing to do.
NO_WORK = 9

# --- the bug bundle ---------------------------------------------------------


@pytest.mark.rule("DISC-05")
def test_all_open_bugs_go_into_one_next_patch_file_and_start_running(lane):
    first, second = lane.bug(1), lane.bug(2)

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == 0, result.stderr
    (bundle,) = lane.bundles()
    assert bundle.name.startswith("v0.1.2-")
    assert section(bundle, "Target Version") == "v0.1.2"
    assert sorted(bundled(bundle)) == [str(first), str(second)]
    assert [section(bug, "Status") for bug in (first, second)] == ["running", "running"]


@pytest.mark.rule("DISC-05")
def test_a_failed_bundle_write_leaves_every_bug_open(lane):
    bugs = [lane.bug(1), lane.bug(2)]
    requirements = lane.project / "requirements"
    requirements.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        result = lane.run("discovery_step_bugs demo")
    finally:
        requirements.chmod(stat.S_IRWXU)

    assert result.returncode == NO_WORK, result.stderr
    assert lane.bundles() == []
    assert [section(bug, "Status") for bug in bugs] == ["open", "open"]


@pytest.mark.rule("DISC-05")
def test_a_done_bug_with_no_resolved_by_record_is_not_bundled_again(lane):
    closed, live = lane.bug(1, status="done"), lane.bug(2)

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == 0, result.stderr
    (bundle,) = lane.bundles()
    assert bundled(bundle) == [str(live)]
    assert section(closed, "Status") == "done"


@pytest.mark.rule("DISC-05")
def test_a_bug_of_a_document_project_is_not_bundled_as_a_software_release(lane):
    lane.configure(workflow="document")
    lane.bug(1)

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == 0, result.stderr
    (bundle,) = lane.bundles()
    assert section(bundle, "Workflow Type") == "document"
    assert not section(bundle, "Source Branch").startswith("rc/")


# --- one pending bundle at a time -------------------------------------------


@pytest.mark.rule("DISC-06")
@pytest.mark.parametrize(
    ("kind", "status"),
    [("bugfix", "open"), ("bugfix", "running"), ("priority", "open")],
    ids=["open bug bundle", "bug bundle PM is planning", "open priority bundle"],
)
def test_a_pending_bundle_keeps_a_second_one_from_being_minted(lane, kind, status):
    if status == "running":
        lane.pm_task("PM-001-decompose", state="WORKING", marker=" ")
    pending = lane.requirement(
        f"v0.1.2-{kind}-bundle-20260110.md",
        status=status,
        target="v0.1.2",
        pm_task="PM-001-decompose" if status == "running" else "none",
    )
    item, step = (lane.bug(1), "bugs") if kind == "bugfix" else (lane.priority(1), "priority")

    # The chain reads as idle, so only the pending bundle can stop the step.
    result = lane.run(f"_disc_chain_idle() {{ return 0; }}; discovery_step_{step} demo")

    assert result.returncode == NO_WORK, result.stderr
    assert lane.bundles(kind) == [pending]
    assert section(item, "Status") == "open"


@pytest.mark.rule("DISC-06")
@pytest.mark.parametrize(
    ("kind", "suffix", "status"),
    [
        ("bugfix", ".SUPERSEDED-on-cancel-20260111T000000Z", "running"),
        ("priority", ".SUPERSEDED-on-cancel-20260111T000000Z", "wont-do"),
        ("bugfix", "", "done"),
        ("bugfix", "", "wont-do"),
    ],
    ids=["superseded bug bundle", "superseded priority bundle", "done", "wont-do"],
)
def test_a_superseded_or_closed_bundle_does_not_block_the_next_one(lane, kind, suffix, status):
    old = lane.requirement(f"v0.1.2-{kind}-bundle-20260110{suffix}.md", status=status, target="v0.1.2")
    item, step = (lane.bug(1), "bugs") if kind == "bugfix" else (lane.priority(1), "priority")

    result = lane.run(f"discovery_step_{step} demo")

    assert result.returncode == 0, result.stderr
    (new,) = [path for path in lane.bundles(kind) if path != old]
    assert bundled(new) == [str(item)]
    assert section(item, "Status") == "running"


@pytest.mark.rule("DISC-12")
def test_a_running_priority_whose_bundle_has_closed_becomes_needs_operator(lane):
    item = lane.priority(1)
    item.write_text(item.read_text(encoding="utf-8").replace("open", "running"), encoding="utf-8")
    write_bundle(lane, "v0.1.1-priority-bundle-20260101.md", item, status="done")

    result = lane.run("discovery_step_priority demo")

    assert result.returncode == NO_WORK, result.stderr
    assert section(item, "Status") == "needs-operator"


# --- priorities per pass ----------------------------------------------------


@pytest.mark.rule("DISC-08")
@pytest.mark.parametrize(
    ("versioning", "expected"),
    [("", 1), ("max_priorities_per_run = 2", 2)],
    ids=["absent reads as one", "two"],
)
def test_a_pass_bundles_no_more_priorities_than_the_cap(lane, versioning, expected):
    lane.configure(versioning=versioning)
    items = [lane.priority(number) for number in (1, 2, 3)]

    result = lane.run("discovery_step_priority demo")

    assert result.returncode == 0, result.stderr
    (bundle,) = lane.bundles("priority")
    assert len(bundled(bundle)) == expected
    statuses = sorted(section(item, "Status") for item in items)
    assert statuses == ["open"] * (3 - expected) + ["running"] * expected


@pytest.mark.rule("DISC-08")
def test_a_cap_of_zero_bundles_nothing_and_still_hands_a_requirement_to_pm(lane, recording_shims):
    lane.configure(versioning="max_priorities_per_run = 0")
    lane.stub_pm(recording_shims)
    item = lane.priority(1)
    requirement = lane.requirement("v0.2.0-feature.md", target="v0.2.0")

    result = lane.run("discovery_run_pipeline demo")

    assert result.returncode == 0, result.stderr
    assert recording_shims.calls == [("pm-agent.sh", [str(requirement)])]
    assert lane.bundles("priority") == []
    assert section(item, "Status") == "open"


@pytest.mark.rule("VER-02")
def test_no_priority_bundle_is_minted_over_the_patch_ceiling(lane):
    (lane.project / "project.cfg").write_text(
        "[project]\nproject_name = demo\nworkflow_type = release\n\n[versioning]\nmax_patch = 1\n", encoding="utf-8"
    )
    item = lane.priority(1)

    result = lane.run("discovery_step_priority demo")

    assert result.returncode == NO_WORK, result.stderr
    assert lane.bundles("priority") == []
    assert section(item, "Status") == "open"
    assert len(refusals(result.stderr.splitlines(), "v0.1.2", "max_patch=1")) == 1


# --- the next patch version -------------------------------------------------


def _next_patch(lane: Lane, **kwargs) -> str:
    result = lane.run("discovery_compute_next_patch demo", **kwargs)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _release(repo: ThrowawayRepo, tag: str) -> None:
    """Commit on the main branch, tag it and push both."""
    repo.commit("base.txt", f"{tag}\n", tag)
    repo.git("tag", tag)
    repo.git("push", "-q", "origin", "ai_main", tag)


def _tag_off_main(repo: ThrowawayRepo, tag: str) -> None:
    """Tag a commit the main branch does not hold, so it is a taken slot and not the last release."""
    repo.git("checkout", "-q", "-b", f"side-{tag}")
    repo.commit("side.txt", f"{tag}\n", tag)
    repo.git("tag", tag)
    repo.git("checkout", "-q", "ai_main")


@pytest.mark.rule("VER-05")
@pytest.mark.parametrize(
    ("files", "tags", "expected"),
    [
        (["v0.1.2-feature.md"], [], "v0.1.3"),
        ([], ["ai_v0.1.2"], "v0.1.3"),
        (["v0.1.2.md"], [], "v0.1.3"),
        (["v0.1.2-feature.md", "v0.1.50-later.md"], ["ai_v0.1.3", "ai_v0.1.4"], "v0.1.5"),
    ],
    ids=["requirements file", "release tag", "file named by its version alone", "several in a row"],
)
def test_the_next_patch_skips_every_taken_slot(lane, throwaway_repo, files, tags, expected):
    lane.configure(project=f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_")
    _release(throwaway_repo, "ai_v0.1.1")
    for tag in tags:
        _tag_off_main(throwaway_repo, tag)
    for name in files:
        lane.requirement(name)

    assert _next_patch(lane) == expected


@pytest.mark.rule("VER-05")
def test_tags_without_the_branch_prefix_neither_take_a_slot_nor_move_the_version(lane, throwaway_repo):
    lane.configure(project=f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_")
    for tag in ("ai_v0.1.1", "v0.1.2", "human_v0.1.2", "v0.9.9"):
        _release(throwaway_repo, tag)

    assert _next_patch(lane) == "v0.1.2"


@pytest.mark.rule("VER-05")
def test_a_moved_latest_tag_does_not_hide_a_release_made_elsewhere(lane, throwaway_repo):
    lane.configure(project=f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_")
    _release(throwaway_repo, "ai_v0.1.1")
    _release(throwaway_repo, "latest")
    before = throwaway_repo.git("rev-parse", "HEAD")
    # The next release and the moved tag reach the remote; this tree keeps what it had.
    throwaway_repo.commit("base.txt", "newer\n", "newer")
    throwaway_repo.git("tag", "ai_v0.1.2")
    throwaway_repo.git("tag", "-f", "latest")
    throwaway_repo.git("push", "-q", "-f", "origin", "ai_main", "ai_v0.1.2", "latest")
    throwaway_repo.git("tag", "-d", "ai_v0.1.2")
    throwaway_repo.git("tag", "-f", "latest", before)
    throwaway_repo.git("reset", "-q", "--hard", before)
    throwaway_repo.git("update-ref", "refs/remotes/origin/ai_main", before)

    assert _next_patch(lane) == "v0.1.3"


@pytest.mark.rule("VER-05")
@pytest.mark.parametrize(
    "dev_tree",
    [
        pytest.param("", id="none named"),
        pytest.param("not-a-repo", id="not a repository"),
    ],
)
def test_a_project_with_no_repository_never_reads_another_projects_tags(lane, throwaway_repo, tmp_path, dev_tree):
    folder = tmp_path / dev_tree if dev_tree else ""
    if folder:
        folder.mkdir()
    lane.configure(workflow="document", project=f"dev_tree_path = {folder}\nbranch_prefix = ai_")
    for tag in ("ai_v0.1.2", "ai_v0.9.9"):
        _release(throwaway_repo, tag)

    # Both ways to another repository are open: the global dev tree and the current folder.
    version = _next_patch(
        lane,
        extra_env={
            "PGAI_DEV_TREE_PATH": str(throwaway_repo.tree),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
        cwd=throwaway_repo.tree,
    )

    assert version == "v0.1.2"


# --- duplicates are closed before the scan ----------------------------------


@pytest.mark.rule("DISC-11")
def test_a_refiled_duplicate_is_closed_before_the_bugs_are_bundled(lane):
    kept, other = lane.bug(1), lane.bug(3)
    refiled = lane.bug(2)
    refiled = refiled.rename(refiled.with_name("BUG-0002-defect-b-again.md"))

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == 0, result.stderr
    (bundle,) = lane.bundles()
    assert sorted(bundled(bundle)) == [str(kept), str(other)]
    assert [section(bug, "Status") for bug in (kept, refiled, other)] == ["running", "duplicate", "running"]
