"""Tests of ``scripts/lib/wake_idle_stamp.sh``: the stamp a clean idle pass leaves, and how long it stands.

The pass is recorded through the calls a batch makes around its chain, and the
stamp is read by the function the next firing decides with.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.coder_queue_lane import Lane
from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.throwaway_repo import BRANCH, ThrowawayRepo

PROJECT = "project-a"
_FULL_PASS_SECONDS = 600

# A pass that began at $START and found nothing to do, and the firings after it.
_IDLE_PASS = f"""
source scripts/lib/discovery_hold_ends.sh
IDLE_FULL_PASS_MINUTES={_FULL_PASS_SECONDS // 60}
idle_pass() {{  # [<end of a settle window the pass met>...]
  local STOP_REASON="no more BACKLOG tasks" TASKS_COMPLETED=0 _project_lock_lost=false end
  local -a _CONTENDED_PROJECTS=()
  WAKE_BATCH_START_EPOCH=$START
  # Every input is older than the pass.
  find "$TEAM_ROOT" -exec touch -d "@$((START - 3600))" {{}} +
  wake_idle_stamp_begin_chain {PROJECT}
  for end in "$@"; do _disc_note_hold_end "$end" "the settle window of an item"; done
  wake_idle_stamp_note_chain {PROJECT}
  wake_idle_stamp_finish {PROJECT}
}} >&2
firing_at() {{  # <epoch>: what a firing at that time gives the project
  unset EPOCHSECONDS
  EPOCHSECONDS="$1"
  if wake_batch_precheck_idle_skip "$TEAM_ROOT" "$AGENT" {PROJECT}; then echo skip; else echo full; fi
}}
"""


@pytest.fixture
def lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Lane:
    # A document project has no dev tree, so every input is a path under the root.
    (two_project_root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\nproject_name = {PROJECT}\nworkflow_type = document\n", encoding="utf-8"
    )
    return Lane(two_project_root, tmp_path)


def _firings(lane: Lane, start: int, script: str) -> list[str]:
    """Run *script* with a pass that begins at *start*; what each firing in it gave the project."""
    result = lane.run(f"START={start}\n{_IDLE_PASS}\n{script}")
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


@pytest.mark.rule("WAKE-12")
@pytest.mark.parametrize(
    ("windows", "stands"),
    [
        pytest.param([90], 90, id="a window ending sooner"),
        pytest.param([400, 90, 300], 90, id="the first of several windows to end"),
        pytest.param([3600], _FULL_PASS_SECONDS, id="a window ending later changes nothing"),
    ],
)
def test_a_stamp_stands_until_the_first_settle_window_ends_or_a_full_pass_is_due(
    lane: Lane, fixed_clock: FixedClock, windows: list[int], stands: int
) -> None:
    start = fixed_clock.epoch
    ends = " ".join(str(start + seconds) for seconds in windows)

    given = _firings(lane, start, f"idle_pass {ends}\nfiring_at {start + stands - 1}\nfiring_at {start + stands}")

    assert given == ["skip", "full"]


@pytest.mark.rule("WAKE-12")
def test_an_input_changed_in_the_second_its_pass_began_gives_a_full_pass(lane: Lane, fixed_clock: FixedClock) -> None:
    start = fixed_clock.epoch
    changed = lane.root / "projects" / PROJECT / "release-state.md"

    given = _firings(
        lane,
        start,
        f"idle_pass\nfiring_at {start + 60}\ntouch -d @{start} '{changed}'\nfiring_at {start + 60}",
    )

    assert given == ["skip", "full"]


# What an operator, an agent or a release changes that can bring the coder work: each is new to the pass before it.
_PROJECT_CHANGES = {
    "a new bug": "touch bugs/BUG-0001.md",
    "a changed bug": "echo more >> bugs/BUG-0001.md",
    "a new requirement": "touch requirements/v1.1.0-more.md",
    "a changed requirement": "echo more >> requirements/v1.1.0-more.md",
    "a new priority entry": "touch priority/PRIORITY-0001.md",
    "a changed priority entry": "echo more >> priority/PRIORITY-0001.md",
}
_DEV_TREE_CHANGES = {
    "another branch checked out": "git checkout -q other",
    "a moved branch": f"git update-ref refs/heads/{BRANCH} other",
    "a new tag": "git tag v1.0.0",
    "a moved tag": "git tag -f v1.0.0 other",
}


def _skipped_after(lane: Lane, start: int, folder: pathlib.Path, changes: dict[str, str]) -> list[str]:
    """Make each change in *folder* a minute after an idle pass of its own; those the next firing skipped over."""
    script = "".join(
        f"find '{folder}' -exec touch -h -d @{start - 3600} {{}} +\nidle_pass\nfiring_at {start + 60}\n"
        f"(cd '{folder}' && {change}) >&2\nfiring_at {start + 60}\n"
        for change in changes.values()
    )
    given = _firings(lane, start, script)
    assert given[::2] == ["skip"] * len(changes)
    return [change for change, after in zip(changes, given[1::2], strict=True) if after != "full"]


@pytest.mark.rule("WAKE-12")
def test_a_new_or_changed_bug_requirement_or_priority_file_gives_a_full_pass(
    lane: Lane, fixed_clock: FixedClock
) -> None:
    project = lane.root / "projects" / PROJECT
    for folder in ("bugs", "requirements", "priority"):
        (project / folder).mkdir(exist_ok=True)

    assert _skipped_after(lane, fixed_clock.epoch, project, _PROJECT_CHANGES) == []


# The project's and the install's other files; one changed in place leaves its folder's time alone.
_STATE_CHANGES = {
    "a task folder": "touch tasks/CODER-20260115-001-old/status.md",
    "a new task folder": "mkdir tasks/CODER-20260115-002-new",
    "a queue": "echo '- [x] CODER-20260115-001-old' >> tasks/queues/coder_backlog.md",
    "project.cfg": "echo >> project.cfg",
    "the operator's inbox": "echo more >> operator-inbox.md",
    "the project's deferral mark": "echo more >> DEFER-LOW-BUGS",
    "the project's HALT, made and removed": "touch HALT; rm HALT",
}
_INSTALL_CHANGES = {
    "the install's deferral mark": "echo more >> DEFER-LOW-BUGS",
    "the install's HALT-AFTER, made and removed": "touch HALT-AFTER; rm HALT-AFTER",
    "kanban.cfg": "echo >> kanban.cfg",
    "projects.cfg": "echo >> projects.cfg",
    "VERSION": "echo v2.0.0 > VERSION",
    "a provider pause that ended": "touch provider-pause/claude.pause; rm provider-pause/claude.pause",
    "a new workflow": "mkdir workflows/poem",
    "a shipped workflow": "touch workflows/document/more.sh",
}


@pytest.mark.rule("WAKE-12")
def test_a_changed_queue_task_folder_or_state_file_of_the_project_gives_a_full_pass(
    lane: Lane, fixed_clock: FixedClock
) -> None:
    project = lane.root / "projects" / PROJECT
    (project / "tasks/CODER-20260115-001-old").mkdir()
    for name in ("operator-inbox.md", "DEFER-LOW-BUGS"):
        (project / name).write_text("first\n", encoding="utf-8")

    assert _skipped_after(lane, fixed_clock.epoch, project, _STATE_CHANGES) == []


@pytest.mark.rule("WAKE-12")
def test_a_changed_file_of_the_install_gives_a_full_pass(lane: Lane, fixed_clock: FixedClock) -> None:
    (lane.root / "provider-pause").mkdir()
    for name in ("VERSION", "DEFER-LOW-BUGS"):
        (lane.root / name).write_text("first\n", encoding="utf-8")

    assert _skipped_after(lane, fixed_clock.epoch, lane.root, _INSTALL_CHANGES) == []


# A pass with something in it: what happens before its chain ends, and what clears that away again.
_BUSY_PASS = f"""
busy_pass() {{  # <what happens in the pass>
  local STOP_REASON="no more BACKLOG tasks" TASKS_COMPLETED=0 _project_lock_lost=false _WD_QUEUE_WRITES_DEFERRED=false
  local -a _CONTENDED_PROJECTS=()
  WAKE_BATCH_START_EPOCH=$START
  wake_idle_stamp_begin_chain {PROJECT}
  eval "$1"
  find "$TEAM_ROOT" -path "$TEAM_ROOT/locks" -prune -o -exec touch -d "@$((START - 3600))" {{}} +
  wake_idle_stamp_note_chain {PROJECT}
  wake_idle_stamp_finish {PROJECT}
}} >&2
"""
_QUEUE = f"$TEAM_ROOT/projects/{PROJECT}/tasks/queues/coder_backlog.md"
_PAUSE_FILE = "$TEAM_ROOT/provider-pause/claude.pause"
_MET_IN_THE_PASS = {
    "a task was dispatched": ("TASKS_COMPLETED=1", ":"),
    "its time budget ended": ('STOP_REASON="MAX_RUNTIME_SECONDS reached"', ":"),
    "discovery made work": ("DISCOVERY_LAST_STATUS=produced_work", ":"),
    "the repo lock was lost": ("_project_lock_lost=true", ":"),
    "a write waits for the repo lock": ("_WD_QUEUE_WRITES_DEFERRED=true", ":"),
    "the project was put off for its lock": (f"_CONTENDED_PROJECTS=(project-b {PROJECT})", ":"),
    "an item is held back with no known end": ('_disc_note_hold_end unknown "an item"', ":"),
    "the batch died in its chain": ("return 0", ":"),
}
_THERE_AT_ITS_END = {
    "an open queue entry": (f'echo "- [ ] CODER-20260115-009-new" >> "{_QUEUE}"', f"sed -i '$d' \"{_QUEUE}\""),
    "a malformed queue entry": (f'echo "- [x CODER-20260115-009-new" >> "{_QUEUE}"', f"sed -i '$d' \"{_QUEUE}\""),
    "a provider pause": (
        'mkdir -p "${_PAUSE%/*}"; printf "provider=claude\\nresumes_at=%s\\n" "$(date -Is -d "+1 hour")" > "$_PAUSE"',
        'rm "$_PAUSE"',
    ),
} | {
    name: (f'touch "$TEAM_ROOT/{path}"', f'rm "$TEAM_ROOT/{path}"')
    for name, path in {
        "the stop file": "STOP",
        "the install's HALT": "HALT",
        "the project's HALT": f"projects/{PROJECT}/HALT",
        "the project's HALT-AFTER": f"projects/{PROJECT}/HALT-AFTER",
    }.items()
}


@pytest.mark.rule("WAKE-12")
@pytest.mark.parametrize("cases", [_MET_IN_THE_PASS, _THERE_AT_ITS_END], ids=["met in the pass", "there at its end"])
def test_a_pass_that_was_not_a_clean_idle_pass_gives_a_full_pass(
    lane: Lane, fixed_clock: FixedClock, cases: dict[str, tuple[str, str]]
) -> None:
    start = fixed_clock.epoch
    # Before each one, a clean idle pass leaves its stamp.
    passes = "".join(
        f"idle_pass\nfiring_at {start + 60}\nbusy_pass '{happens}'\nfiring_at {start + 60}\n{{ {clear}; }} >&2\n"
        for happens, clear in cases.values()
    )

    given = _firings(lane, start, f'{_BUSY_PASS}\n_PAUSE="{_PAUSE_FILE}"\n{passes}')

    assert given[::2] == ["skip"] * len(cases)
    assert [name for name, after in zip(cases, given[1::2], strict=True) if after != "full"] == []


@pytest.mark.rule("WAKE-12")
def test_no_idle_full_pass_minutes_means_a_full_pass_at_every_firing(lane: Lane, fixed_clock: FixedClock) -> None:
    start = fixed_clock.epoch

    # The key is kanban.cfg's: a wake has read it, and the firing's check before the wake has not.
    given = _firings(
        lane,
        start,
        f"idle_pass\nIDLE_FULL_PASS_MINUTES=0\nidle_pass\nunset IDLE_FULL_PASS_MINUTES\nfiring_at {start}",
    )

    assert given == ["full"]


@pytest.fixture
def dev_tree(lane: Lane, throwaway_repo: ThrowawayRepo) -> pathlib.Path:
    """The project's dev tree: beside the branch checked out, ``other`` is one commit ahead, ``ai_rc/v1.0.0`` level."""
    throwaway_repo.git("branch", "ai_rc/v1.0.0")
    throwaway_repo.git("checkout", "-q", "-b", "other")
    throwaway_repo.commit("other.txt", "other\n")
    throwaway_repo.git("checkout", "-q", BRANCH)
    (lane.root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\nproject_name = {PROJECT}\ndev_tree_path = {throwaway_repo.tree}\nworkflow_type = release\n",
        encoding="utf-8",
    )
    return throwaway_repo.tree


@pytest.mark.rule("WAKE-12")
def test_a_moved_branch_or_tag_of_the_dev_tree_gives_a_full_pass(
    lane: Lane, fixed_clock: FixedClock, dev_tree: pathlib.Path
) -> None:
    assert _skipped_after(lane, fixed_clock.epoch, dev_tree, _DEV_TREE_CHANGES) == []


@pytest.mark.rule("WAKE-12")
def test_a_moved_branch_with_a_prefix_in_its_name_gives_a_full_pass(
    lane: Lane, fixed_clock: FixedClock, dev_tree: pathlib.Path
) -> None:
    moved = {
        "a moved release branch": "git update-ref refs/heads/ai_rc/v1.0.0 other",
        "a new branch beside it": "git branch ai_rc/v1.0.1",
        "a new branch with a new prefix": "git branch ai_feature/new",
        "a new tag with a new prefix": "git tag rel/v1.0.0",
        "a new tag beside it": "git tag rel/v1.0.1",
    }

    assert _skipped_after(lane, fixed_clock.epoch, dev_tree, moved) == []


@pytest.mark.rule("WAKE-12")
def test_the_idle_check_starts_no_git(
    lane: Lane, fixed_clock: FixedClock, dev_tree: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    calls = tmp_path / "git-calls"
    start = fixed_clock.epoch
    script = (
        f"find '{dev_tree}' -exec touch -h -d @{start - 3600} {{}} +\n"
        f"git() {{ echo \"$*\" >> '{calls}'; }}\nidle_pass\nfiring_at {start + 60}\nfiring_at {start + 120}\n"
    )

    assert _firings(lane, start, script) == ["skip", "skip"]
    assert not calls.exists()
