"""Tests of scripts/lib/wake_driver_devtree.sh: the project's dev tree around one dispatch."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

_RESTING = "ai_main"
_SOURCE = "ai_rc/v1.0.0"
_TASK = "CODER-20260115-001-add-a-thing"
_FEATURE = f"ai_feature/{_TASK}"

# The library and what it calls, in the wake's strict mode.
_LOAD = """
set -euo pipefail
source scripts/lib/temp.sh
source scripts/lib/project_paths.sh
source scripts/lib/pp_run_ops.sh
source scripts/lib/wake_driver_devtree.sh
_CURRENT_PROJECT=project-a SUBAGENT=coder task_id="$TASK" task_status="$TREE/../status.md"
_task_source_branch="$SOURCE" _task_feature_branch="$FEATURE" _sweep_canonical_tree="$TREE"
_park_resting_branch=""
"""
_PARK = 'wd_devtree_park "$TASK" "$TREE" ai_main "$SOURCE" "$FEATURE"\n'
_RESTORE = 'wd_devtree_restore "the dispatch ended"\n'
# How the wake reaches its exit hooks: the EXIT list, and a trap per signal.
_WAKE_TRAPS = """
source scripts/lib/script_common.sh
source scripts/lib/exit_trap.sh
exit_trap_add cleanup_on_exit
trap 'cleanup_on_exit TERM' SIGTERM
"""


@dataclasses.dataclass(frozen=True)
class _TreeState:
    """What a switch, a commit or a clean-up of the tree would change."""

    branch: str
    commit: str
    head_moves: int
    status: tuple[str, ...]


def _state(repo: ThrowawayRepo) -> _TreeState:
    return _TreeState(
        branch=repo.git("rev-parse", "--abbrev-ref", "HEAD"),
        commit=repo.git("rev-parse", "HEAD"),
        head_moves=len(repo.git("reflog", "show", "HEAD").splitlines()),
        status=tuple(repo.git("status", "--porcelain").splitlines()),
    )


@pytest.fixture
def dev_tree(throwaway_repo: ThrowawayRepo) -> ThrowawayRepo:
    """A dev tree with a source branch and a task's feature branch, one commit each; the source is checked out."""
    throwaway_repo.git("checkout", "-q", "-b", _SOURCE)
    throwaway_repo.commit("source.txt", "source\n")
    throwaway_repo.git("checkout", "-q", "-b", _FEATURE)
    throwaway_repo.commit("feature.txt", "feature\n")
    throwaway_repo.git("checkout", "-q", _SOURCE)
    return throwaway_repo


def _dispatch(tmp_path: Path, repo: ThrowawayRepo, script: str, source: str = _SOURCE, **env: str) -> None:
    """Run *script*, the wake's side of one dispatch, against *repo*; it must reach its last line."""
    done_file = tmp_path / "reached-the-end"
    base = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "TREE": str(repo.tree),
            "TASK": _TASK,
            "SOURCE": source,
            "FEATURE": _FEATURE,
            "DONE_FILE": str(done_file),
            **env,
        },
    )
    log = make_log_stub_fragment(tmp_path / "wake.log")
    done = run_bash(tmp_path, f"{log}\n{_LOAD}\n{script}", base_env=base)
    if not done_file.exists():
        raise RuntimeError(f"the dispatch script stopped early: {done.stdout}{done.stderr}")


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize(
    ("checked_out", "source"),
    [
        pytest.param(_SOURCE, _SOURCE, id="source-branch"),
        pytest.param(_FEATURE, _SOURCE, id="feature-branch"),
        pytest.param(_RESTING, _RESTING, id="source-is-the-main-branch"),
    ],
)
def test_a_clean_tree_on_the_tasks_own_branch_gives_it_up_for_the_dispatch_and_gets_it_back(
    tmp_path: Path, dev_tree: ThrowawayRepo, checked_out: str, source: str
) -> None:
    dev_tree.git("checkout", "-q", checked_out)
    (dev_tree.tree / "operator-notes.txt").write_text("mine\n", encoding="utf-8")
    before = _state(dev_tree)
    # git refuses the task's worktree a branch the dev tree still has checked out.
    script = f"""{_PARK}
git -C "$TREE" worktree add -q "$TREE/../wt" "{checked_out}"
git -C "$TREE" worktree remove "$TREE/../wt"
{_RESTORE}touch "$DONE_FILE"
"""
    _dispatch(tmp_path, dev_tree, script, source=source)
    after = _state(dev_tree)
    assert (after.branch, after.commit, after.status) == (before.branch, before.commit, before.status)


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize("found", ["edited-file", "staged-file", "detached-head", "operator-branch"])
def test_an_operators_tree_is_neither_switched_nor_swept(
    tmp_path: Path, dev_tree: ThrowawayRepo, two_project_root: Path, found: str
) -> None:
    cfg = two_project_root / "projects/project-a/project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace("[versioning]", "branch_prefix = ai_\n\n[versioning]"),
        encoding="utf-8",
    )
    if found in ("edited-file", "staged-file"):
        (dev_tree.tree / "base.txt").write_text("the operator's edit\n", encoding="utf-8")
    if found == "staged-file":
        dev_tree.git("add", "base.txt")
    elif found == "detached-head":
        dev_tree.git("checkout", "-q", "--detach")
    elif found == "operator-branch":
        dev_tree.git("checkout", "-q", "-b", "my-experiment")
    before = _state(dev_tree)
    script = f"""{_PARK}
wd_pollution_pre_snapshot
echo text > "$TREE/new-file.txt"
wd_pollution_sweep
{_RESTORE}touch "$DONE_FILE"
"""
    root = str(two_project_root)
    _dispatch(tmp_path, dev_tree, script, PGAI_AGENT_KANBAN_ROOT_PATH=root, KANBAN_ROOT=root, TEAM_ROOT=root)
    assert _state(dev_tree) == dataclasses.replace(before, status=(*before.status, "?? new-file.txt"))


@pytest.mark.rule("DISP-18")
def test_a_tree_on_another_tasks_branch_is_not_switched(tmp_path: Path, dev_tree: ThrowawayRepo) -> None:
    dev_tree.git("checkout", "-q", "-b", "ai_feature/CODER-20260115-002-another-thing")
    before = _state(dev_tree)
    _dispatch(tmp_path, dev_tree, f'{_PARK}{_RESTORE}touch "$DONE_FILE"')
    assert _state(dev_tree) == before


@pytest.mark.rule("DISP-18")
def test_parking_keeps_an_ignored_file_the_main_branch_tracks(tmp_path: Path, dev_tree: ThrowawayRepo) -> None:
    dev_tree.git("checkout", "-q", _RESTING)
    dev_tree.commit("local.cfg", "tracked on main\n")
    dev_tree.git("checkout", "-q", _SOURCE)
    dev_tree.commit(".gitignore", "local.cfg\n")
    (dev_tree.tree / "local.cfg").write_text("the operator's settings\n", encoding="utf-8")
    _dispatch(tmp_path, dev_tree, f'{_PARK}{_RESTORE}touch "$DONE_FILE"')
    assert (dev_tree.tree / "local.cfg").read_text(encoding="utf-8") == "the operator's settings\n"
    assert _state(dev_tree).branch == _SOURCE


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize(
    ("checked_out", "ignored_by", "name"),
    [
        pytest.param(_SOURCE, ".gitignore", "local.cfg", id="source-branch-gitignore"),
        pytest.param(_SOURCE, "info/exclude", "my settings/local.cfg", id="source-branch-exclude-folder-with-space"),
        pytest.param(_FEATURE, ".gitignore", "local.cfg", id="feature-branch-merged-and-deleted"),
    ],
)
def test_putting_the_tree_back_never_overwrites_an_ignored_file_the_session_committed(
    tmp_path: Path, dev_tree: ThrowawayRepo, checked_out: str, ignored_by: str, name: str
) -> None:
    pattern = name.split("/")[-1]
    if ignored_by == ".gitignore":
        for branch in (_RESTING, _SOURCE, _FEATURE):
            dev_tree.git("checkout", "-q", branch)
            dev_tree.commit(".gitignore", f"{pattern}\n")
    else:
        (dev_tree.tree / ".git" / "info" / "exclude").write_text(f"{pattern}\n", encoding="utf-8")
    dev_tree.git("checkout", "-q", checked_out)
    (dev_tree.tree / name).parent.mkdir(parents=True, exist_ok=True)
    (dev_tree.tree / name).write_text("the operator's settings\n", encoding="utf-8")
    # The session commits a default of the file on its branch and merges it into the source branch.
    session = f"""{_PARK}
git -C "$TREE" worktree add -q "$TREE/../wt" "{checked_out}"
mkdir -p "$(dirname "$TREE/../wt/{name}")"; echo default > "$TREE/../wt/{name}"
git -C "$TREE/../wt" add -f -- "{name}"; git -C "$TREE/../wt" commit -q -m "ship a default"
git -C "$TREE" worktree remove "$TREE/../wt"
git -C "$TREE" branch -f "$SOURCE" "{checked_out}"
[ "{checked_out}" = "$SOURCE" ] || git -C "$TREE" branch -D "$FEATURE"
{_RESTORE}touch "$DONE_FILE"
"""
    _dispatch(tmp_path, dev_tree, session)
    assert (dev_tree.tree / name).read_text(encoding="utf-8") == "the operator's settings\n"
    assert _state(dev_tree).branch == _RESTING
    assert dev_tree.git("show", f"{_SOURCE}:{name}") == "default"
    log = (tmp_path / "wake.log").read_text(encoding="utf-8")
    assert f"could not return to {checked_out}" in log and f"left on {_RESTING}" in log


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize("ending", ["exit 1", "kill -TERM $$"], ids=["error-exit", "signal"])
def test_the_branch_is_put_back_when_the_wake_stops_mid_dispatch(
    tmp_path: Path, dev_tree: ThrowawayRepo, ending: str
) -> None:
    script = f'{_WAKE_TRAPS}{_PARK}git -C "$TREE" rev-parse --abbrev-ref HEAD > "$DONE_FILE"\n{ending}\n'
    _dispatch(tmp_path, dev_tree, script)
    assert (tmp_path / "reached-the-end").read_text(encoding="utf-8").strip() != _SOURCE
    assert _state(dev_tree).branch == _SOURCE


@pytest.mark.rule("DISP-18")
def test_the_branch_is_put_back_while_a_kept_worktree_still_holds_it(tmp_path: Path, dev_tree: ThrowawayRepo) -> None:
    dev_tree.git("checkout", "-q", _FEATURE)
    script = f'{_PARK}git -C "$TREE" worktree add -q "$TREE/../wt" "$FEATURE"\n{_RESTORE}touch "$DONE_FILE"'
    _dispatch(tmp_path, dev_tree, script)
    assert _state(dev_tree).branch == _FEATURE


@pytest.mark.rule("DISP-18")
def test_a_feature_branch_the_task_merged_and_deleted_gives_way_to_the_source_branch(
    tmp_path: Path, dev_tree: ThrowawayRepo
) -> None:
    dev_tree.git("checkout", "-q", _FEATURE)
    merge = 'git -C "$TREE" branch -f "$SOURCE" "$FEATURE"\ngit -C "$TREE" branch -D "$FEATURE"\n'
    _dispatch(tmp_path, dev_tree, f'{_PARK}{merge}{_RESTORE}touch "$DONE_FILE"')
    assert _state(dev_tree).branch == _SOURCE


@pytest.mark.rule("DISP-18")
def test_a_chain_that_lost_its_repo_lock_leaves_the_tree_to_the_new_holder(
    tmp_path: Path, dev_tree: ThrowawayRepo
) -> None:
    dev_tree.git("branch", "ai_rc/v2.0.0", _RESTING)
    script = f"""{_WAKE_TRAPS}{_PARK}
git -C "$TREE" checkout -q ai_rc/v2.0.0
wd_devtree_forget "$TASK" "repo lock ownership lost"
{_RESTORE}touch "$DONE_FILE"
"""
    _dispatch(tmp_path, dev_tree, script)
    assert _state(dev_tree).branch == "ai_rc/v2.0.0"


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize(
    ("checked_out", "in_hooks_path", "status"),
    [
        pytest.param(_SOURCE, False, 1, id="source-branch"),
        pytest.param(_FEATURE, True, 3, id="feature-branch-hook-in-core-hooks-path"),
    ],
)
def test_a_failing_post_checkout_hook_parks_the_tree_and_puts_it_back(
    tmp_path: Path, dev_tree: ThrowawayRepo, checked_out: str, in_hooks_path: bool, status: int
) -> None:
    dev_tree.git("checkout", "-q", checked_out)
    hook_log = tmp_path / "hook.log"
    dev_tree.post_checkout_hook(hook_log, status, tmp_path / "hooks" if in_hooks_path else None)
    before = _state(dev_tree)
    # While parked the task's worktree takes the branch; the hook fails for it too.
    script = f"""{_PARK}git -C "$TREE" rev-parse --abbrev-ref HEAD > "$TREE/../parked-on"
git -C "$TREE" worktree add -q "$TREE/../wt" "{checked_out}" || [ -f "$TREE/../wt/.git" ]
git -C "$TREE" worktree remove "$TREE/../wt"
{_RESTORE}touch "$DONE_FILE"
"""
    _dispatch(tmp_path, dev_tree, script)

    assert (tmp_path / "parked-on").read_text(encoding="utf-8").strip() == _RESTING
    after = _state(dev_tree)
    assert (after.branch, after.commit, after.status) == (before.branch, before.commit, before.status)
    # One run per checkout and worktree add: the park, the task's worktree, the restore.
    assert len(hook_log.read_text(encoding="utf-8").splitlines()) == 3
    log = (tmp_path / "wake.log").read_text(encoding="utf-8")
    assert [line for line in log.splitlines() if "post-checkout" in line and "exited 1" in line] != []
    assert "could not park" not in log


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize("found", ["edited-file", "operator-branch"])
def test_a_tree_left_alone_stays_as_it_was_with_a_failing_post_checkout_hook(
    tmp_path: Path, dev_tree: ThrowawayRepo, found: str
) -> None:
    if found == "edited-file":
        (dev_tree.tree / "base.txt").write_text("the operator's edit\n", encoding="utf-8")
    else:
        dev_tree.git("checkout", "-q", "-b", "my-experiment")
    hook_log = tmp_path / "hook.log"
    dev_tree.post_checkout_hook(hook_log, 1)
    before = _state(dev_tree)

    _dispatch(tmp_path, dev_tree, f'{_PARK}{_RESTORE}touch "$DONE_FILE"')

    assert _state(dev_tree) == before
    assert not hook_log.exists()
