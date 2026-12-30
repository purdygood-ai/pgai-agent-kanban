"""Tests of ``scripts/lib/wake_lifecycle.sh``: the intake census a wake makes for the documents that run."""

from __future__ import annotations

import pathlib
import shutil

import pytest

from tests.fixtures.chain_lane import Lane
from tests.fixtures.git_lane import GitLane
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.status_sections import block_record, field, section
from tests.fixtures.throwaway_repo import ThrowawayRepo

TASK = "CODER-20260115-001-add-login"
SOURCE = "ai_rc/v0.2.0"
FEATURE = f"ai_feature/{TASK}"
_WORKFLOWS = pathlib.Path(__file__).resolve().parents[4] / "workflows"
_TASK = "TESTER-20260115-001-report"


class Census:
    """The requirement documents of project-a, and one census over them with each Python start recorded."""

    def __init__(self, lane: Lane, shims: RecordingShims) -> None:
        self._lane = lane
        self._shims = shims
        self._python = shims.add("python3", passthrough=True)
        self.folder = lane.project("project-a") / "requirements"
        self.folder.mkdir(exist_ok=True)
        self.log = ""  # what the last census logged
        # The only shipped workflow whose finished document the census itself closes.
        shutil.copytree(_WORKFLOWS / "testing-only", lane.root / "workflows/testing-only")

    def add(
        self, name: str, status: str, goal: str = "Test the product.", workflow_type: str = "testing-only"
    ) -> pathlib.Path:
        path = self.folder / f"{name}.md"
        path.write_text(
            f"# {name}\n\n## Status\n{status}\n\n## Workflow Type\n{workflow_type}\n\n## Goal\n{goal}\n",
            encoding="utf-8",
        )
        return path

    def add_finished_task(self, document: pathlib.Path) -> None:
        """The one task of *document*, DONE."""
        status = self._lane.add_task(_TASK, role="tester")
        status.write_text(status.read_text(encoding="utf-8").replace("BACKLOG", "DONE"), encoding="utf-8")
        with status.with_name("README.md").open("a", encoding="utf-8") as readme:
            readme.write(f"\n## Inputs\n- {document}\n")

    def run(self) -> list[str]:
        """Make the census; the command line of each python3 it started."""
        self.log = self._lane.run(f"""
_CURRENT_PROJECT=project-a
PGAI_PROJECT_ROOT="$TEAM_ROOT/projects/project-a"
TASKS_ROOT="$PGAI_PROJECT_ROOT/tasks"
PATH="{self._shims.bin_dir}:$PATH"
_loader="$(declare -f wf_load_plugin)"
eval "_recorded_$_loader"
wf_load_plugin() {{ printf '%s\\n' "$*" >> "$WORK/plugin-loads"; _recorded_wf_load_plugin "$@"; }}
cd "$WORK"
sweep_running_intake_census
""").stderr
        return [" ".join(call) for call in self._python.calls]

    @property
    def plugin_loads(self) -> list[str]:
        """The arguments of each plugin load the census made, oldest first."""
        loads = self._lane.work / "plugin-loads"
        return loads.read_text(encoding="utf-8").splitlines() if loads.exists() else []


def _status(document: pathlib.Path) -> str:
    return document.read_text(encoding="utf-8").split("## Status\n", 1)[1].split("\n", 1)[0]


@pytest.fixture
def census(two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Census:
    return Census(Lane(two_project_root, tmp_path), recording_shims)


@pytest.mark.rule("WAKE-13")
def test_the_census_closes_a_finished_running_document_and_starts_python_for_no_other(census):
    running = census.add("v0.2.0-now", "running")
    census.add_finished_task(running)
    others = [census.add("v0.1.0-before", "done"), census.add("v0.3.0-later", "queued", "Keep it running.")]
    before = [path.read_bytes() for path in others]

    started = census.run()

    assert _status(running) == "done"
    assert any(running.stem in call for call in started)
    assert [call for call in started if any(path.stem in call for path in others)] == []
    assert [path.read_bytes() for path in others] == before


@pytest.mark.rule("WAKE-13")
def test_a_census_with_no_running_document_starts_no_python(census):
    census.add("v0.1.0-before", "done")
    census.add("v0.3.0-later", "queued", "Keep it running.")

    assert census.run() == []


@pytest.mark.rule("WAKE-13")
def test_the_word_at_the_start_of_a_line_does_not_make_a_document_a_running_one(census):
    census.add("v0.1.0-before", "done", "Running the suite twice gives the same verdict.")

    assert census.run() == []


@pytest.mark.rule("WAKE-13")
@pytest.mark.parametrize(
    "status_section",
    [
        "## Status\nrunning\n",
        "## Status\n**running**\n",
        "## Status\nrunning since Monday\n",
        "## Status\r\nrunning\r\n",
        "## Status: running\n",
    ],
    ids=["plain", "bold", "words-behind-it", "crlf", "inline"],
)
def test_every_form_of_a_running_status_is_read(census, status_section):
    document = census.folder / "v0.2.0-now.md"
    document.write_text(f"# v0.2.0-now\n\n{status_section}\n## Workflow Type\ntesting-only\n", encoding="utf-8")

    started = census.run()

    assert any(document.stem in call for call in started)


@pytest.mark.rule("WAKE-16")
@pytest.mark.parametrize(
    "workflow_type",
    ["testing-only (no release)", "testing-only - smoke run", "**Testing-Only**", "`testing-only`"],
    ids=["words-behind-it", "dash-and-words", "bold-capitals", "backticks"],
)
def test_the_census_reads_the_first_word_of_the_type_and_closes_the_finished_document(census, workflow_type):
    running = census.add("v0.2.0-now", "running", workflow_type=workflow_type)
    census.add_finished_task(running)

    census.run()

    assert _status(running) == "done"


@pytest.mark.rule("WAKE-16")
@pytest.mark.parametrize("workflow_type", ["release", "`release`", "none", ""], ids=["release", "backticks", "none", "blank"])
def test_a_release_document_or_one_stating_no_type_is_left_to_its_release(census, workflow_type):
    running = census.add("v0.2.0-now", "running", workflow_type=workflow_type)
    census.add_finished_task(running)

    census.run()

    assert _status(running) == "running"
    assert census.plugin_loads == ["release"]
    assert "finalize=tag" in census.log


@pytest.mark.rule("WAKE-16")
@pytest.mark.parametrize(
    "workflow_type",
    # One word: lower case and with no space, the command survives the first-word reading and still names a type.
    ["$(touch marker)", "`touch marker`", "$({touch,marker};{echo,x})", "`{touch,marker};{echo,x}`", "--workflows-dir"],
    ids=["dollar-paren", "backticks", "dollar-paren-one-word", "backticks-one-word", "loader-option"],
)
def test_no_text_under_the_type_is_run_or_ends_the_wake(census, tmp_path, workflow_type):
    marker = tmp_path / "marker"  # the census runs in the test's own folder, where a relative "marker" lands
    running = census.add("v0.2.0-now", "running", workflow_type=workflow_type)

    census.run()  # the lane fails the test on a non-zero exit

    assert not marker.exists()
    assert _status(running) == "running"
    assert "plugin failed to load" in census.log


@pytest.mark.rule("WAKE-16")
def test_a_type_that_names_no_workflow_is_skipped_with_its_line(census):
    running = census.add("v0.2.0-now", "running", workflow_type="relese")

    census.run()

    assert _status(running) == "running"
    assert "workflow type 'relese' plugin failed to load" in census.log


@pytest.mark.rule("WAKE-13", "WAKE-16")
def test_each_type_is_loaded_once_and_words_behind_it_start_no_more_programs(census):
    documents = [census.add(f"v0.2.{n}-now", "running") for n in range(5)]
    bare = census.run()
    for n, document in enumerate(documents):
        document.write_text(document.read_text(encoding="utf-8").replace("testing-only", f"testing-only ({n})"))

    with_words = census.run()[len(bare) :]

    assert census.plugin_loads == ["testing-only", "testing-only"]
    assert len(with_words) == len(bare)


# -- what the wake writes when it ends an attempt itself ---------------------------------

_STATUS = f'"$TASKS_ROOT/{TASK}/status.md"'
_OVERLOADED = 'echo "API Error: 529 Overloaded" > "$WORK/agent.log"\n'
_AFTER_EXIT = f'{_OVERLOADED}handle_working_after_exit {TASK} {_STATUS} "$WORK/agent.log" 1'


@pytest.fixture
def git_lane(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    recording_shims: RecordingShims,
    throwaway_repo: ThrowawayRepo,
) -> GitLane:
    return GitLane(two_project_root, tmp_path, recording_shims, throwaway_repo, source=SOURCE)


@pytest.mark.rule("DISP-04")
def test_a_transient_retry_resumes_on_the_feature_branch_with_both_its_commits(git_lane):
    git_lane.repo.git("branch", FEATURE, SOURCE)
    tip = git_lane.advance(FEATURE, "one.txt", "two.txt")
    git_lane.advance(SOURCE, "other-work.txt")
    git_lane.add_git_task(TASK, State="WORKING", Blocked_Reason="none")

    [worktree] = git_lane.worktrees(
        f"{_AFTER_EXIT} >&2\n"
        f'promote_blocked_to_backlog {TASK} {_STATUS} "the wait is over" transient_api_error >&2\n'
        f"setup_worktree {TASK}"
    )

    # The stage also keeps a branch with commits when nothing marks it, so the mark is read too.
    assert field(git_lane.task_dir(TASK) / "status.md", "Block Record", "resume") == "branch"
    assert git_lane.head(worktree) == (FEATURE, tip)
    assert (worktree / "one.txt").exists() and (worktree / "two.txt").exists()


def _finished_checkout(lane: GitLane, cause: str) -> pathlib.Path:
    """The worktree of a task whose agent says DONE, with the one fault *cause* names."""
    worktree = lane.work / "checkout"
    branch = "ai_feature/elsewhere" if cause == "feature branch gone" else FEATURE
    lane.repo.git("worktree", "add", "-q", "-b", branch, str(worktree), SOURCE)
    (worktree / "work.txt").write_text("work\n", encoding="utf-8")
    lane.repo.git("-C", str(worktree), "add", "work.txt")
    lane.repo.git("-C", str(worktree), "commit", "-q", "-m", "work")
    if cause == "empty commit":
        lane.repo.git("-C", str(worktree), "commit", "-q", "--allow-empty", "-m", "nothing")
    if cause != "feature branch gone":
        lane.repo.git("checkout", "-q", SOURCE)
        lane.repo.git("merge", "-q", "--no-ff", "-m", "merge the task", FEATURE)
    if cause == "uncommitted change":
        (worktree / "base.txt").write_text("changed\n", encoding="utf-8")
    return worktree


# The gate's fourth refusal, a branch that was never merged, is proven where the sweep reaches it.
@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize(
    ("cause", "reason_code"),
    [
        ("feature branch gone", "gate_merge_evidence_not_found"),
        ("uncommitted change", "gate_dirty_worktree"),
        ("empty commit", "gate_empty_commit"),
    ],
)
def test_each_refusal_of_a_done_claim_blocks_the_task_with_one_record_that_names_it(git_lane, cause, reason_code):
    worktree = _finished_checkout(git_lane, cause)
    git_lane.add_git_task(TASK, State="DONE")

    git_lane.run(f"coder_writer_completion_gate {TASK} {_STATUS} coder {FEATURE} {SOURCE} '{worktree}'")

    _assert_one_block_record(git_lane, reason_code)


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize("left", ["working", "blocked by its agent with no code"])
def test_a_transient_error_blocks_the_task_with_one_record_that_names_it(git_lane, left):
    if left == "working":
        git_lane.add_git_task(TASK, State="WORKING", Blocked_Reason="none")
        git_lane.run(_AFTER_EXIT)
    else:
        unclassified = block_record("fresh").replace("transient_api_error", "agent_unclassified")
        git_lane.add_git_task(TASK, State="BLOCKED", Blocked_Reason="none", Block_Record=unclassified)
        git_lane.run(f"{_AFTER_EXIT} agent-block")

    _assert_one_block_record(git_lane, "transient_api_error")


def _assert_one_block_record(lane: GitLane, reason_code: str) -> None:
    status = lane.task_dir(TASK) / "status.md"
    assert section(status, "State") == "BLOCKED"
    assert status.read_text(encoding="utf-8").count("## Block Record") == 1
    assert field(status, "Block Record", "reason_code") == reason_code
    assert field(status, "Block Record", "owner_role") == "CODER"
