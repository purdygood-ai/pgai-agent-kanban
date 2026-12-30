"""Tests of team/scripts/lib/worktree.sh: what may be deleted at a task's worktree path, and what is kept first."""

from __future__ import annotations

import os
import pathlib
import shlex
import stat
from collections.abc import Iterator, Sequence

import pytest

from tests.fixtures.project_dev_tree import use_dev_tree
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash


def _call(
    tmp_path: pathlib.Path, *words: object, path_dirs: Sequence[pathlib.Path] = (), **extra_env: str
) -> BashResult:
    """Call one function of the library as a strict caller does, the worktree base at ``tmp_path/base``.

    *extra_env* is laid over that environment.
    """
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "PGAI_WORKTREE_BASE": str(tmp_path / "base"),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "kanban"),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            **extra_env,
        },
    )
    call = shlex.join(str(word) for word in words)
    return run_bash(
        tmp_path,
        f"set -euo pipefail; source scripts/lib/worktree.sh; {call}",
        base_env=env,
    )


@pytest.fixture
def outside(tmp_path: pathlib.Path) -> pathlib.Path:
    """A folder with a file in it beside the worktree base, which holds a link to it."""
    folder = tmp_path / "base-outside"
    folder.mkdir()
    (folder / "keep.txt").write_text("keep\n", encoding="utf-8")
    (tmp_path / "base").mkdir()
    (tmp_path / "base/link-out").symlink_to(folder)
    return folder


@pytest.mark.rule("GIT-04")
@pytest.mark.parametrize(
    ("candidate", "base", "inside"),
    [
        pytest.param("base/T-1", "base", True, id="below-the-base"),
        pytest.param("base/T-1", "base-link", True, id="base-given-through-a-link"),
        pytest.param("base/T-1/..", "base", False, id="the-base-itself"),
        pytest.param("base/..", "base", False, id="its-parent"),
        pytest.param("base/link-out", "base", False, id="link-leading-out"),
        pytest.param("base-outside", "base", False, id="sibling-with-the-same-start"),
    ],
)
def test_only_a_path_that_resolves_below_the_resolved_base_is_inside(
    tmp_path: pathlib.Path, outside: pathlib.Path, candidate: str, base: str, inside: bool
):
    (tmp_path / "base/T-1").mkdir()
    (tmp_path / "base-link").symlink_to(tmp_path / "base")

    result = _call(tmp_path, "pgai_worktree_path_strictly_inside", f"{tmp_path}/{candidate}", tmp_path / base)

    assert (result.returncode == 0) is inside


@pytest.mark.rule("GIT-04")
def test_residue_inside_the_base_gives_way_to_the_new_worktree(tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo):
    residue = tmp_path / "base/T-1/old/residue.txt"
    residue.parent.mkdir(parents=True)
    residue.write_text("left over\n", encoding="utf-8")

    result = _call(tmp_path, "create_task_worktree", "T-1", "ai_main", "feature/T-1", throwaway_repo.tree)

    assert (result.returncode, result.stdout.strip()) == (0, str(tmp_path / "base/T-1")), result.stderr
    assert not residue.exists()
    assert (tmp_path / "base/T-1/base.txt").is_file()


@pytest.mark.rule("GIT-04")
@pytest.mark.parametrize("task_id", [".", "..", "link-out"])
def test_a_worktree_path_not_inside_the_base_is_refused_with_nothing_deleted(
    tmp_path: pathlib.Path, outside: pathlib.Path, throwaway_repo: ThrowawayRepo, task_id: str
):
    result = _call(tmp_path, "create_task_worktree", task_id, "ai_main", "feature/T-1", throwaway_repo.tree)

    assert (result.returncode, result.stdout) == (1, "")
    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["error", "message", "remedy"]
    assert (outside / "keep.txt").is_file()
    assert (tmp_path / "base/link-out").is_symlink()
    assert (throwaway_repo.tree / "base.txt").is_file()


@pytest.mark.rule("GIT-04")
def test_a_teardown_through_a_link_leading_out_of_the_base_deletes_nothing(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    elsewhere = tmp_path / "elsewhere"
    throwaway_repo.git("worktree", "add", "-q", "-b", "feature/other", str(elsewhere))
    (elsewhere / "unsaved.txt").write_text("not committed\n", encoding="utf-8")
    (tmp_path / "base").mkdir()
    (tmp_path / "base/T-1").symlink_to(elsewhere)

    result = _call(tmp_path, "teardown_task_worktree", "T-1", throwaway_repo.tree)

    assert (elsewhere / "unsaved.txt").is_file()
    assert result.returncode != 0
    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["error", "message", "remedy"]
    assert str(tmp_path / "base/T-1") in result.stderr
    assert str(elsewhere) in throwaway_repo.git("worktree", "list")


@pytest.mark.rule("GIT-04")
def test_a_registered_worktree_in_the_older_place_is_torn_down(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    older = tmp_path / "base/T-1"
    throwaway_repo.git("worktree", "add", "-q", "-b", "feature/T-1", str(older))

    result = _call(tmp_path, "teardown_task_worktree", "T-1", throwaway_repo.tree, PP_project_name="proj")

    assert result.returncode == 0, result.stderr
    assert not older.exists()
    assert str(older) not in throwaway_repo.git("worktree", "list")


@pytest.mark.rule("GIT-04")
def test_a_teardown_of_a_task_without_a_worktree_succeeds(tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo):
    result = _call(tmp_path, "teardown_task_worktree", "T-1", throwaway_repo.tree)

    assert result.returncode == 0, result.stderr


@pytest.mark.rule("GIT-04")
def test_a_worktree_in_a_base_reached_through_a_link_is_torn_down(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    (tmp_path / "real-base").mkdir()
    (tmp_path / "base-link").symlink_to(tmp_path / "real-base")
    worktree = tmp_path / "base-link/T-1"
    throwaway_repo.git("worktree", "add", "-q", "-b", "feature/T-1", str(worktree))

    result = _call(
        tmp_path, "teardown_task_worktree", "T-1", throwaway_repo.tree, PGAI_WORKTREE_BASE=str(tmp_path / "base-link")
    )

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "real-base/T-1").exists()


@pytest.mark.rule("GIT-04")
def test_a_detached_worktree_whose_path_leads_out_of_the_base_is_refused_with_nothing_deleted(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    elsewhere = tmp_path / "elsewhere"
    throwaway_repo.git("worktree", "add", "-q", "--detach", str(elsewhere))
    (elsewhere / "unsaved.txt").write_text("not committed\n", encoding="utf-8")
    (tmp_path / "base").mkdir()
    (tmp_path / "base/T-1").symlink_to(elsewhere)

    result = _call(tmp_path, "create_detached_worktree", "T-1", "ai_main", throwaway_repo.tree)

    assert (elsewhere / "unsaved.txt").is_file()
    assert (result.returncode, result.stdout) == (1, "")


# -- commits a session made on no branch --------------------------------------------

_CODER_TASK = "CODER-20260115-001-add-a-thing"
_FEATURE = f"feature/{_CODER_TASK}"


@pytest.fixture
def detached(tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo) -> tuple[pathlib.Path, str]:
    """A CODER task's worktree with a commit on its detached HEAD, and that commit."""
    worktree = tmp_path / "base" / _CODER_TASK
    throwaway_repo.git("worktree", "add", "-q", "--detach", str(worktree))
    (worktree / "work.txt").write_text("work\n", encoding="utf-8")
    throwaway_repo.git("-C", str(worktree), "add", ".")
    throwaway_repo.git("-C", str(worktree), "commit", "-q", "-m", "work")
    return worktree, throwaway_repo.git("-C", str(worktree), "rev-parse", "HEAD")


@pytest.mark.rule("DISP-20")
def test_a_teardown_puts_the_commits_of_a_detached_head_on_the_feature_branch_first(
    tmp_path: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    detached: tuple[pathlib.Path, str],
):
    worktree, commit = detached

    result = _call(tmp_path, "teardown_task_worktree", _CODER_TASK, throwaway_repo.tree)

    assert result.returncode == 0, result.stderr
    assert not worktree.exists()
    assert throwaway_repo.git("rev-parse", f"refs/heads/{_FEATURE}") == commit


@pytest.mark.rule("DISP-20")
def test_a_teardown_keeps_the_worktree_when_its_commits_cannot_go_on_a_branch(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, detached: tuple[pathlib.Path, str]
):
    worktree, commit = detached
    # git makes no branch "feature/..." beside one named "feature".
    throwaway_repo.git("branch", "feature")

    result = _call(tmp_path, "teardown_task_worktree", _CODER_TASK, throwaway_repo.tree)

    assert result.returncode != 0
    assert str(worktree) in result.stderr
    assert (worktree / "work.txt").is_file()
    assert throwaway_repo.git("-C", str(worktree), "rev-parse", "HEAD") == commit


@pytest.mark.rule("DISP-20")
def test_the_commits_of_a_detached_head_go_on_the_branch_with_the_projects_prefix(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    detached: tuple[pathlib.Path, str],
):
    _worktree, commit = detached
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_WORKTREE_BASE": str(tmp_path / "base"),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "KANBAN_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "_CURRENT_PROJECT": "project-a",
        },
    )

    result = run_bash(
        tmp_path,
        "set -euo pipefail; for lib in project_paths worktree; do source scripts/lib/$lib.sh; done; "
        f"teardown_task_worktree {_CODER_TASK} {shlex.quote(str(throwaway_repo.tree))}",
        base_env=env,
    )

    assert result.returncode == 0, result.stderr
    branches = throwaway_repo.git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads").splitlines()
    assert [line for line in branches if "feature/" in line] == [f"ai_{_FEATURE} {commit}"]


@pytest.mark.rule("DISP-20")
def test_a_new_worktree_in_the_place_of_a_detached_one_holds_the_commits_made_there(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, detached: tuple[pathlib.Path, str]
):
    worktree, commit = detached

    result = _call(tmp_path, "create_task_worktree", _CODER_TASK, "ai_main", _FEATURE, throwaway_repo.tree)

    assert (result.returncode, result.stdout.strip()) == (0, str(worktree)), result.stderr
    assert throwaway_repo.git("rev-parse", f"refs/heads/{_FEATURE}") == commit
    assert throwaway_repo.git("-C", str(worktree), "symbolic-ref", "--short", "HEAD") == _FEATURE
    assert (worktree / "work.txt").is_file()


# -- the code-graph cache of a worktree that goes -----------------------------------


@pytest.mark.rule("CG-07")
def test_a_code_graph_cache_that_cannot_be_removed_does_not_fail_the_teardown(
    tmp_path: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
):
    worktree = tmp_path / "base/T-1"
    throwaway_repo.git("worktree", "add", "-q", "-b", "feature/T-1", str(worktree))
    (tmp_path / "kanban/projects/project-a/codegraph/roots").mkdir(parents=True)
    python = recording_shims.add("python3", stderr="broken\n", exit_code=3)

    result = _call(
        tmp_path,
        "teardown_task_worktree",
        "T-1",
        throwaway_repo.tree,
        path_dirs=[recording_shims.bin_dir],
    )

    assert any("remove-root" in call and str(worktree) in call for call in python.calls)
    assert result.returncode == 0, result.stderr
    assert not worktree.exists()
    assert str(worktree) not in throwaway_repo.git("worktree", "list")


# -- a leftover at the task's path that git no longer has registered ----------------

_not_as_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


@pytest.fixture
def modes_restored(tmp_path: pathlib.Path) -> Iterator[None]:
    """Give every folder under the test's root its owner's permissions back afterwards, so it can be deleted."""
    yield
    for top, folders, _files in os.walk(tmp_path):
        for name in folders:
            folder = os.path.join(top, name)
            if not os.path.islink(folder):
                os.chmod(folder, 0o755)


def _read_only_cache(worktree: pathlib.Path, files: int = 1) -> pathlib.Path:
    """A package cache three folders deep in *worktree*, each without write permission, one named with a space."""
    deepest = worktree / ".cache" / "pkg mod" / "v1"
    deepest.mkdir(parents=True)
    for number in range(files):
        (deepest / f"f{number}.go").write_text("package x\n", encoding="utf-8")
    for folder in (deepest, deepest.parent, deepest.parent.parent):
        folder.chmod(0o555)
    return deepest


def _moved_aside(worktree: pathlib.Path) -> list[pathlib.Path]:
    return sorted(worktree.parent.glob(f"{worktree.name}.leftover-*"))


@_not_as_root
@pytest.mark.rule("GIT-07")
def test_a_leftover_without_write_permission_gives_way_to_the_new_worktree(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, modes_restored: None
):
    _read_only_cache(tmp_path / "base/T-1")

    result = _call(tmp_path, "create_task_worktree", "T-1", "ai_main", "feature/T-1", throwaway_repo.tree)

    assert (result.returncode, result.stdout.strip()) == (0, str(tmp_path / "base/T-1")), result.stderr
    assert (tmp_path / "base/T-1/base.txt").is_file()
    assert not (tmp_path / "base/T-1/.cache").exists()
    assert _moved_aside(tmp_path / "base/T-1") == []


@_not_as_root
@pytest.mark.rule("GIT-07")
def test_a_leftover_that_still_cannot_be_deleted_is_moved_aside_with_its_files(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, modes_restored: None
):
    # A folder its owner may not read hides the one inside it; that one keeps its mode, and its file stays.
    inner = tmp_path / "base/T-1/hidden/inner"
    inner.mkdir(parents=True)
    (inner / "wanted.txt").write_text("keep me\n", encoding="utf-8")
    inner.chmod(0o555)
    inner.parent.chmod(0o000)

    result = _call(tmp_path, "create_task_worktree", "T-1", "ai_main", "feature/T-1", throwaway_repo.tree)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "base/T-1/base.txt").is_file()
    [aside] = _moved_aside(tmp_path / "base/T-1")
    assert (aside / "hidden/inner/wanted.txt").read_text(encoding="utf-8") == "keep me\n"
    assert len([line for line in result.stderr.splitlines() if str(aside) in line]) == 1


@_not_as_root
@pytest.mark.rule("GIT-07", "DISP-04")
def test_a_teardown_clears_what_git_could_not_delete_and_keeps_the_branch(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, modes_restored: None
):
    worktree = tmp_path / "base/T-1"
    throwaway_repo.git("worktree", "add", "-q", "-b", "feature/T-1", str(worktree))
    throwaway_repo.git("-C", str(worktree), "commit", "-q", "--allow-empty", "-m", "work")
    tip = throwaway_repo.git("rev-parse", "refs/heads/feature/T-1")
    _read_only_cache(worktree)

    result = _call(tmp_path, "teardown_task_worktree", "T-1", throwaway_repo.tree)

    assert result.returncode == 0, result.stderr
    assert not worktree.exists()
    assert str(worktree) not in throwaway_repo.git("worktree", "list")
    assert throwaway_repo.git("rev-parse", "refs/heads/feature/T-1") == tip


@_not_as_root
@pytest.mark.rule("GIT-07")
def test_a_locked_worktree_keeps_its_files_and_its_lock_after_a_teardown(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, modes_restored: None
):
    worktree = tmp_path / "base/T-1"
    throwaway_repo.git("worktree", "add", "-q", "-b", "feature/T-1", str(worktree))
    (worktree / "unsaved.txt").write_text("not committed\n", encoding="utf-8")
    _read_only_cache(worktree)
    throwaway_repo.git("worktree", "lock", "--reason", "the operator's", str(worktree))

    result = _call(tmp_path, "teardown_task_worktree", "T-1", throwaway_repo.tree)

    assert result.returncode != 0
    assert (worktree / "unsaved.txt").is_file()
    assert "locked the operator's" in throwaway_repo.git("worktree", "list", "--porcelain")


@_not_as_root
@pytest.mark.rule("GIT-07")
def test_nothing_a_link_or_a_hard_link_in_a_leftover_leads_to_outside_changes(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, modes_restored: None
):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "cached.txt").write_text("cached\n", encoding="utf-8")
    shared = tmp_path / "shared.txt"
    shared.write_text("shared\n", encoding="utf-8")
    shared.chmod(0o444)
    outside.chmod(0o555)
    cache = _read_only_cache(tmp_path / "base/T-1")
    cache.chmod(0o755)
    (cache / "to-outside").symlink_to(outside)
    os.link(shared, cache / "hard.txt")
    cache.chmod(0o555)

    result = _call(tmp_path, "create_task_worktree", "T-1", "ai_main", "feature/T-1", throwaway_repo.tree)

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "base/T-1/.cache").exists()
    assert (outside / "cached.txt").read_text(encoding="utf-8") == "cached\n"
    assert stat.S_IMODE(outside.stat().st_mode) == 0o555
    assert stat.S_IMODE(shared.stat().st_mode) == 0o444


@_not_as_root
@pytest.mark.rule("GIT-07")
def test_a_leftover_costs_the_same_process_starts_whatever_its_number_of_files(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims, modes_restored: None
):
    for name in ("find", "chmod", "mv"):
        recording_shims.add(name, passthrough=True)
    starts = {}
    for task_id, files in (("T-0", 0), ("T-5", 5), ("T-5000", 5000)):
        if files:
            _read_only_cache(tmp_path / "base" / task_id, files)
        before = len(recording_shims.calls)
        result = _call(
            tmp_path,
            "create_task_worktree",
            task_id,
            "ai_main",
            f"feature/{task_id}",
            throwaway_repo.tree,
            path_dirs=[recording_shims.bin_dir],
        )
        assert result.returncode == 0, result.stderr
        place = str(tmp_path / "base" / task_id)
        calls = recording_shims.calls[before:]
        starts[task_id] = sorted(name for name, args in calls if any(arg.startswith(place) for arg in args))

    assert starts["T-0"] == []
    assert starts["T-5"] == starts["T-5000"] == ["chmod", "find"]


# -- the uncommitted changes of a worktree a create replaces -------------------------


@pytest.fixture
def left_worktree(tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo) -> pathlib.Path:
    """A CODER task's registered worktree with a changed tracked file, a staged binary file and an untracked file."""
    worktree = tmp_path / "base" / _CODER_TASK
    throwaway_repo.git("worktree", "add", "-q", "-b", _FEATURE, str(worktree))
    (worktree / "base.txt").write_text("changed\n", encoding="utf-8")
    (worktree / "blob.bin").write_bytes(bytes(range(256)))
    throwaway_repo.git("-C", str(worktree), "add", "blob.bin")
    (worktree / "a new file.txt").write_text("not committed\n", encoding="utf-8")
    return worktree


def _create_with_task_folder(tmp_path: pathlib.Path, repo: ThrowawayRepo, **kwargs) -> BashResult:
    task_dir = tmp_path / "task"
    task_dir.mkdir(exist_ok=True)
    return _call(tmp_path, "create_task_worktree", _CODER_TASK, "ai_main", _FEATURE, repo.tree, "", task_dir, **kwargs)


@pytest.mark.rule("DISP-23")
def test_a_registered_worktree_is_saved_before_it_is_replaced_and_its_patch_restores_every_change(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, left_worktree: pathlib.Path
):
    result = _create_with_task_folder(tmp_path, throwaway_repo)

    assert (result.returncode, result.stdout.strip()) == (0, str(left_worktree)), result.stderr
    patch = tmp_path / "task/artifacts/block-evidence/dirty.patch"
    assert str(patch) in result.stderr
    assert (left_worktree / "base.txt").read_text(encoding="utf-8") == "base\n"
    throwaway_repo.git("-C", str(left_worktree), "apply", str(patch))
    assert (left_worktree / "base.txt").read_text(encoding="utf-8") == "changed\n"
    assert (left_worktree / "blob.bin").read_bytes() == bytes(range(256))
    assert (left_worktree / "a new file.txt").read_text(encoding="utf-8") == "not committed\n"


@_not_as_root
@pytest.mark.rule("DISP-23")
@pytest.mark.parametrize("cause", ["untracked-file-over-the-limit", "artifacts-not-writable", "git-file-gone"])
def test_a_worktree_whose_changes_cannot_all_be_saved_is_moved_aside_whole(
    tmp_path: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    left_worktree: pathlib.Path,
    modes_restored: None,
    cause: str,
):
    if cause == "untracked-file-over-the-limit":
        (left_worktree / "big.bin").write_bytes(b"x" * 6_000_000)
    elif cause == "artifacts-not-writable":
        (tmp_path / "task/artifacts").mkdir(parents=True)
        (tmp_path / "task/artifacts").chmod(0o555)
    else:
        (left_worktree / ".git").unlink()
    files = sorted(path.relative_to(left_worktree) for path in left_worktree.rglob("*") if ".git" not in path.parts)

    result = _create_with_task_folder(tmp_path, throwaway_repo)

    assert (result.returncode, result.stdout.strip()) == (0, str(left_worktree)), result.stderr
    assert throwaway_repo.git("-C", str(left_worktree), "symbolic-ref", "--short", "HEAD") == _FEATURE
    [aside] = _moved_aside(left_worktree)
    assert sorted(path.relative_to(aside) for path in aside.rglob("*") if ".git" not in path.parts) == files
    assert "not saved" in result.stderr
    assert str(aside) in result.stderr
    assert not (tmp_path / "task/artifacts/block-evidence/dirty.patch").exists()


@pytest.mark.rule("DISP-23")
@pytest.mark.parametrize("at_the_path", ["nothing", "a-folder-git-has-not-registered"])
def test_nothing_is_saved_and_no_process_started_for_it_without_a_registered_worktree_at_the_path(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims, at_the_path: str
):
    if at_the_path != "nothing":
        (tmp_path / "base" / _CODER_TASK).mkdir(parents=True)
        (tmp_path / "base" / _CODER_TASK / "residue.txt").write_text("left over\n", encoding="utf-8")
    python = recording_shims.add("python3", passthrough=True)

    result = _create_with_task_folder(tmp_path, throwaway_repo, path_dirs=[recording_shims.bin_dir])

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "task/artifacts").exists()
    assert not (tmp_path / "base" / _CODER_TASK / "residue.txt").exists()
    assert [call for call in python.calls if "save-uncommitted" in call] == []
    if at_the_path == "nothing":
        assert python.calls == []


@pytest.mark.rule("DISP-23")
def test_many_new_files_cost_one_save(
    tmp_path: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    left_worktree: pathlib.Path,
    recording_shims: RecordingShims,
):
    many = left_worktree / "generated"
    many.mkdir()
    for number in range(1500):
        (many / f"f{number}.txt").write_text(f"{number}\n", encoding="utf-8")
    python = recording_shims.add("python3", passthrough=True)

    result = _create_with_task_folder(tmp_path, throwaway_repo, path_dirs=[recording_shims.bin_dir])

    assert result.returncode == 0, result.stderr
    assert len([call for call in python.calls if "save-uncommitted" in call]) == 1
    assert (tmp_path / "task/artifacts/block-evidence/dirty.patch").is_file()


# -- a repository whose post-checkout hook fails -------------------------------------


@pytest.mark.rule("DISP-03")
@pytest.mark.parametrize(
    ("create", "resume", "head", "status"),
    [
        pytest.param("create_task_worktree", "", _FEATURE, 1, id="feature-branch-new"),
        pytest.param("create_task_worktree", "branch", _FEATURE, 1, id="feature-branch-attached"),
        pytest.param("create_detached_worktree", "", "HEAD", 3, id="detached"),
    ],
)
def test_a_worktree_git_made_is_kept_when_the_repositorys_post_checkout_hook_fails(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, create: str, resume: str, head: str, status: int
):
    throwaway_repo.git("branch", "ai_rc/v1.0.0")
    if resume:
        throwaway_repo.git("branch", _FEATURE, "ai_rc/v1.0.0")
    log = tmp_path / "hook.log"
    throwaway_repo.post_checkout_hook(log, status, tmp_path / "hooks" if status == 3 else None)
    words = [_CODER_TASK, "ai_rc/v1.0.0"]
    words += [_FEATURE, throwaway_repo.tree, resume] if create == "create_task_worktree" else [throwaway_repo.tree]

    result = _call(tmp_path, create, *words)

    worktree = tmp_path / "base" / _CODER_TASK
    assert (result.returncode, result.stdout.strip()) == (0, str(worktree)), result.stderr
    assert (worktree / "base.txt").is_file()
    assert throwaway_repo.git("-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD") == head
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    assert any("post-checkout" in line and f"exited {status}" in line for line in result.stderr.splitlines())


@pytest.mark.rule("DISP-03")
@pytest.mark.parametrize(
    ("create", "ref"),
    [
        pytest.param("create_detached_worktree", "no-such-branch", id="detached-ref-that-does-not-exist"),
        pytest.param("create_task_worktree", "ai_main", id="feature-branch-the-dev-tree-holds"),
    ],
)
def test_a_worktree_git_refused_still_fails_the_create_with_no_folder_left(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, create: str, ref: str
):
    throwaway_repo.post_checkout_hook(tmp_path / "hook.log", 1)
    if create == "create_task_worktree":
        # The branch resume mode attaches the feature branch, which the dev tree has checked out.
        words = [_CODER_TASK, ref, "ai_main", throwaway_repo.tree, "branch"]
    else:
        words = [_CODER_TASK, ref, throwaway_repo.tree]

    result = _call(tmp_path, create, *words)

    assert (result.returncode, result.stdout) == (1, "")
    assert not (tmp_path / "base" / _CODER_TASK).exists()
