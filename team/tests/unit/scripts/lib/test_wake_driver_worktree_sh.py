"""Tests of scripts/lib/wake_driver_worktree.sh: which branch and which checkout one dispatch gives its agent.

Each test runs the wake's worktree stage on a queued task of a project whose
dev tree is a throwaway repository, and reads the result back with git.
"""

from __future__ import annotations

import pathlib
import shlex
import shutil

import pytest

from tests.fixtures.git_lane import SETUP, GitLane
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.status_sections import block_record, field, section
from tests.fixtures.throwaway_repo import ThrowawayRepo

PROJECT = "project-a"
TASK = "CODER-20260115-001-add-login"
OTHER = "CODER-20260115-002-add-logout"
TESTER_TASK = "TESTER-20260115-001-verify"
SOURCE = "ai_rc/v0.2.0"
FEATURE = f"ai_feature/{TASK}"


@pytest.fixture
def lane(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    recording_shims: RecordingShims,
    throwaway_repo: ThrowawayRepo,
) -> GitLane:
    return GitLane(two_project_root, tmp_path, recording_shims, throwaway_repo, source=SOURCE)


# -- the task's own checkout ------------------------------------------------------


@pytest.mark.rule("DISP-03")
@pytest.mark.parametrize(
    ("task_id", "prefix"),
    [("CODER-20260115-001-add-login", "ai_"), ("WRITER-20260115-001-guide", "team_"), (TASK, "")],
    ids=["coder", "writer with another prefix", "no prefix"],
)
def test_a_task_gets_a_worktree_on_its_prefixed_feature_branch_cut_from_its_source_branch(lane, task_id, prefix):
    lane.use_dev_tree(lane.repo.tree, prefix=prefix)
    source = f"{prefix}rc/v0.3.0"
    # A branch of the same name with another prefix, at another commit, is not the source.
    lane.repo.git("branch", source)
    lane.repo.git("branch", "rc/v0.3.0" if prefix else "ai_rc/v0.3.0")
    start = lane.advance(source, "release-work.txt")
    lane.add_git_task(task_id, source=source)

    [worktree] = lane.dispatch(task_id)

    assert worktree.resolve() != lane.repo.tree.resolve()
    assert lane.head(worktree) == (f"{prefix}feature/{task_id}", start)


@pytest.mark.rule("DISP-03")
def test_a_tester_gets_a_detached_worktree_also_when_its_blocked_run_left_one(lane):
    lane.add_git_task(TESTER_TASK)
    before = set(lane.branches())

    [first] = lane.dispatch(TESTER_TASK)
    assert lane.head(first) == ("HEAD", lane.tip(SOURCE))
    (first / "base.txt").write_text("left by the blocked run\n", encoding="utf-8")
    tip = lane.advance(SOURCE, "fix.txt")
    [second] = lane.dispatch(TESTER_TASK)

    assert lane.head(second) == ("HEAD", tip)
    assert (second / "base.txt").read_text(encoding="utf-8") == "base\n"
    assert set(lane.branches()) == before


@pytest.mark.rule("DISP-03")
def test_two_tasks_never_share_a_checkout_also_with_one_id_in_two_projects(lane):
    lane.use_dev_tree(lane.repo.tree, project="project-b", prefix="b_")
    lane.add_git_task(TASK)
    lane.add_git_task(OTHER)
    lane.add_git_task(TASK, project="project-b")

    paths = lane.worktrees(
        f"setup_worktree {TASK}\nsetup_worktree {OTHER}\nenter_project project-b\nsetup_worktree {TASK}",
        PGAI_WORKTREE_BASE=str(lane.work / "one-base"),
    )

    assert len({path.resolve() for path in [*paths, lane.repo.tree]}) == 4
    assert [lane.head(path)[0] for path in paths] == [FEATURE, f"ai_feature/{OTHER}", f"b_feature/{TASK}"]


@pytest.mark.rule("DISP-03")
def test_a_testers_agent_is_given_its_own_worktree_as_the_dev_tree(lane):
    lane.add_git_task(TESTER_TASK)

    result = lane.run(
        f"{SETUP}setup_worktree {TESTER_TASK}\nbash -c 'echo \"$PGAI_DEV_TREE_PATH\"'",
        agent="tester",
        PGAI_DEV_TREE_PATH=str(lane.repo.tree),
    )

    worktree, given = result.stdout.splitlines()[-2:]
    assert pathlib.Path(worktree).is_dir()
    assert given == worktree != str(lane.repo.tree)


@pytest.mark.rule("DISP-03")
def test_the_task_readme_names_the_prefixed_feature_branch_the_worktree_is_on(lane):
    readme = {"Workflow Type": "release", "Source Branch": SOURCE, "Feature Branch": f"feature/{TASK}"}
    lane.add_task(TASK, readme=readme)

    [worktree] = lane.dispatch(TASK)

    assert section(lane.task_dir(TASK) / "README.md", "Feature Branch") == FEATURE == lane.head(worktree)[0]


@pytest.mark.rule("DISP-03")
@pytest.mark.parametrize("task_id", [TASK, TESTER_TASK])
def test_a_top_level_path_named_like_the_main_branch_does_not_stop_the_checkout(lane, task_id):
    tip = lane.repo.commit("ai_main/notes.txt", "a folder with the branch's name\n")
    lane.add_git_task(task_id, source="ai_main")

    [worktree] = lane.dispatch(task_id)

    assert lane.head(worktree) == (FEATURE if task_id == TASK else "HEAD", tip)
    assert (worktree / "ai_main/notes.txt").is_file()


# -- resuming on the branch of an earlier dispatch -----------------------------------


@pytest.mark.rule("DISP-04")
@pytest.mark.parametrize(
    "status",
    [
        pytest.param({}, id="transient retry that left no mark"),
        pytest.param({"Resume_Mode": "branch"}, id="budget stop, sweep or reset"),
        pytest.param({"Block_Record": block_record("branch")}, id="block record says branch"),
        pytest.param({"Block_Record": block_record("fresh")}, id="blocked task returned to backlog"),
    ],
)
def test_a_requeued_task_resumes_on_its_feature_branch_with_its_commits(lane, status):
    lane.repo.git("branch", FEATURE, SOURCE)
    tip = lane.advance(FEATURE, "one.txt", "two.txt")
    lane.advance(SOURCE, "other-work.txt")
    lane.add_git_task(TASK, **status)

    [worktree] = lane.dispatch(TASK)

    assert lane.head(worktree) == (FEATURE, tip)
    assert (worktree / "one.txt").exists() and (worktree / "two.txt").exists()


@pytest.mark.rule("DISP-04")
def test_a_task_resumes_with_its_commits_when_the_dev_tree_is_itself_a_linked_worktree(lane):
    linked = lane.work / "linked"
    lane.repo.git("worktree", "add", "-q", "-b", "ai_feature/elsewhere", str(linked))
    lane.use_dev_tree(linked)
    lane.repo.git("branch", FEATURE, SOURCE)
    tip = lane.advance(FEATURE, "one.txt", "two.txt")
    lane.add_git_task(TASK)

    [worktree] = lane.dispatch(TASK)

    assert lane.head(worktree) == (FEATURE, tip)


@pytest.mark.rule("DISP-04")
@pytest.mark.parametrize(
    ("status", "resumed"),
    [
        pytest.param({}, False, id="no mark"),
        pytest.param({"Resume_Mode": "branch"}, True, id="section alone"),
        pytest.param({"Resume_Mode": "branch", "Block_Record": block_record("fresh")}, False, id="record says fresh"),
        pytest.param({"Resume_Mode": "fresh", "Block_Record": block_record("branch")}, True, id="record says branch"),
    ],
)
def test_the_block_record_outranks_the_resume_section(lane, status, resumed):
    # The feature branch holds no commit of its own, so only the mark decides whether it is attached as it is.
    lane.repo.git("branch", FEATURE, SOURCE)
    old_tip = lane.tip(FEATURE)
    source_tip = lane.advance(SOURCE, "other-work.txt")
    lane.add_git_task(TASK, **status)

    [worktree] = lane.dispatch(TASK)

    assert lane.head(worktree) == (FEATURE, old_tip if resumed else source_tip)


@pytest.mark.rule("DISP-04")
def test_an_unreadable_resume_mark_counts_as_resume(lane):
    lane.repo.git("branch", FEATURE, SOURCE)
    old_tip = lane.tip(FEATURE)
    lane.advance(SOURCE, "other-work.txt")
    lane.add_git_task(TASK, Resume_Mode="fresh")
    status = lane.task_dir(TASK) / "status.md"
    status.write_bytes(status.read_bytes() + b"\n## Notes\n\xff\xfe\n")

    [worktree] = lane.dispatch(TASK)

    assert lane.head(worktree) == (FEATURE, old_tip)


def _python_fails_when_asked_for(lane: GitLane, words: str) -> None:
    """Any python3 the stage starts with *words* in its arguments exits 1."""
    real = shlex.quote(shutil.which("python3"))
    lane.shims.add("python3", body=f'[[ "$*" != *{shlex.quote(words)}* ]] || exit 1\nexec {real} "$@"')


@pytest.mark.rule("DISP-04")
def test_a_resume_section_that_cannot_be_read_counts_as_resume(lane):
    lane.repo.git("branch", FEATURE, SOURCE)
    old_tip = lane.tip(FEATURE)
    lane.advance(SOURCE, "other-work.txt")
    lane.add_git_task(TASK, Resume_Mode="fresh")
    _python_fails_when_asked_for(lane, "--section=Resume Mode")

    [worktree] = lane.dispatch(TASK)

    assert lane.head(worktree) == (FEATURE, old_tip)


@pytest.mark.rule("DISP-04")
def test_a_branch_whose_commits_cannot_be_counted_is_kept_with_them(lane):
    lane.repo.git("branch", FEATURE, SOURCE)
    tip = lane.advance(FEATURE, "one.txt", "two.txt")
    lane.add_git_task(TASK)
    _python_fails_when_asked_for(lane, "unmerged_branch_commits")

    [worktree] = lane.dispatch(TASK)

    assert lane.head(worktree) == (FEATURE, tip)


@pytest.mark.rule("DISP-04")
def test_a_missing_feature_branch_is_created_fresh_and_no_branch_is_deleted(lane):
    lane.repo.git("branch", f"ai_feature/{OTHER}")
    lane.advance(f"ai_feature/{OTHER}", "unmerged.txt")
    source_tip = lane.advance(SOURCE, "other-work.txt")
    before = lane.branches()
    lane.add_git_task(TASK, Resume_Mode="branch")

    [worktree] = lane.dispatch(TASK)

    assert lane.head(worktree) == (FEATURE, source_tip)
    assert lane.branches() == before | {FEATURE: source_tip}


# -- a checkout that cannot be made ----------------------------------------------------


def base_that_cannot_be_made(work: pathlib.Path) -> str:
    """A worktree base no checkout can be put in: its parent is a file."""
    (work / "a-file").write_text("not a folder\n", encoding="utf-8")
    return str(work / "a-file/worktrees")


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize("task_id", [TASK, TESTER_TASK])
def test_a_dev_tree_that_gave_up_its_branch_gets_it_back_when_the_worktree_cannot_be_made(lane, task_id):
    lane.add_git_task(task_id)
    lane.repo.git("checkout", "-q", SOURCE)

    # The stage never parks the dev tree of a kanban root below the temp directory, as this one is.
    result = lane.run(
        f"{SETUP}wd_devtree_root_is_sandbox() {{ return 1; }}\nsetup_worktree {task_id}\n"
        'git -C "$PP_dev_tree_path" symbolic-ref --short HEAD',
        agent=task_id.split("-")[0].lower(),
        PGAI_WORKTREE_BASE=base_that_cannot_be_made(lane.work),
    )

    assert section(lane.task_dir(task_id) / "status.md", "State") == "BLOCKED"
    # HEAD left the source branch and came back (newest move first).
    moves = lane.repo.git("reflog", "show", "--format=%gs", "HEAD").splitlines()[:2]
    assert moves == [f"checkout: moving from ai_main to {SOURCE}", f"checkout: moving from {SOURCE} to ai_main"]
    assert result.stdout.splitlines()[-1] == SOURCE


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize(
    ("cause", "roles", "reason_code"),
    [
        pytest.param("branch prefix not usable", ["CODER"], "branch_prefix_failed", id="branch prefix"),
        pytest.param("workflow type not parsed", ["CODER"], "workflow_type_unparseable", id="workflow type"),
        pytest.param("no such workflow", ["CODER"], "plugin_load_failed", id="coder plugin"),
        pytest.param("no such workflow", ["TESTER"], "plugin_load_failed", id="tester plugin"),
        pytest.param("no source branch named", ["CODER", "TESTER"], "source_branch_missing", id="source not named"),
        pytest.param("source branch not in git", ["CODER", "TESTER"], "source_branch_missing", id="source not in git"),
        pytest.param("no room for a worktree", ["CODER", "TESTER"], "worktree_create_failed", id="worktree create"),
    ],
)
def test_each_way_the_checkout_fails_blocks_the_task_with_one_record_that_names_it(lane, cause, roles, reason_code):
    tasks = {role: f"{role}-20260115-007-a-step" for role in roles}
    readme = {"Workflow Type": "release", "Source Branch": SOURCE}
    env, stub = {}, ""
    if cause == "branch prefix not usable":
        lane.use_dev_tree(lane.repo.tree, prefix="not/usable")
    elif cause == "workflow type not parsed":
        stub = "get_workflow_type_from_readme() { return 1; }\n"
    elif cause == "no such workflow":
        readme["Workflow Type"] = "juggling"
    elif cause == "no source branch named":
        del readme["Source Branch"]
    elif cause == "source branch not in git":
        readme["Source Branch"] = "ai_rc/v9.9.9"
    else:
        env["PGAI_WORKTREE_BASE"] = base_that_cannot_be_made(lane.work)
    for task_id in tasks.values():
        lane.add_task(task_id, readme=readme)

    calls = "".join(f"AGENT={role.lower()}\nenter_project {PROJECT}\nsetup_worktree {tasks[role]}\n" for role in roles)
    lane.run(f"{SETUP}{stub}{calls}", **env)

    for role, task_id in tasks.items():
        status = lane.task_dir(task_id) / "status.md"
        assert (section(status, "State"), lane.marker(task_id)) == ("BLOCKED", "B")
        assert status.read_text(encoding="utf-8").count("## Block Record") == 1
        assert field(status, "Block Record", "reason_code") == reason_code
        assert field(status, "Block Record", "owner_role") == role


# -- what an earlier session left uncommitted in the worktree --------------------------

# The worktree stage as the wake runs it, writing the reminder it gives the session to $WORK/reminder.txt.
_REMINDER = """\
_wd_setup_src="$(declare -f wd_setup_task_worktree)"
eval "_wd_setup_as_given${_wd_setup_src#wd_setup_task_worktree}"
wd_setup_task_worktree() { _wd_setup_as_given; printf '%s\\n' "$role_reminder" > "$WORK/reminder.txt"; }
"""


@pytest.mark.rule("DISP-23")
def test_a_second_dispatch_saves_what_the_first_left_uncommitted_and_names_the_patch_in_the_prompt(lane):
    lane.add_git_task(TASK)
    evidence = lane.task_dir(TASK) / "artifacts/block-evidence"

    lane.run(f"{SETUP}{_REMINDER}setup_worktree {TASK}")
    first_reminder = (lane.work / "reminder.txt").read_text(encoding="utf-8")
    worktree = lane.work / "temp/projects/project-a/worktrees" / TASK
    (worktree / "new.txt").write_text("not committed yet\n", encoding="utf-8")
    result = lane.run(f"{SETUP}{_REMINDER}setup_worktree {TASK}")

    assert "dirty" not in first_reminder
    patch = evidence / "dirty.patch"
    assert "not committed yet" in patch.read_text(encoding="utf-8")
    assert str(patch) in result.stderr
    assert "dirty.patch" in (lane.work / "reminder.txt").read_text(encoding="utf-8")
    assert lane.head(worktree)[0] == FEATURE
    assert not (worktree / "new.txt").exists()


@pytest.mark.rule("DISP-23")
def test_a_testers_worktree_is_replaced_with_nothing_saved(lane):
    lane.add_git_task(TESTER_TASK)

    [first] = lane.dispatch(TESTER_TASK)
    (first / "left.txt").write_text("left by a test run\n", encoding="utf-8")
    [second] = lane.dispatch(TESTER_TASK)

    assert second == first
    assert not (second / "left.txt").exists()
    assert not (lane.task_dir(TESTER_TASK) / "artifacts/block-evidence").exists()
