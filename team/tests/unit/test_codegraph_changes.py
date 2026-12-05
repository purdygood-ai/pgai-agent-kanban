"""
test_codegraph_changes.py
=========================
Unit tests for pgai_agent_kanban.codegraph.changes — the files a checkout
changed since a base, and the lines changed in each, read from git:

  - In a sandbox repository with a prefixed main branch, an RC branch named
    by the sandbox project's Active RC carrying a commit of its own, and a
    task worktree cut from the RC with two commits, the default base is the
    merge base with the RC branch: exactly the two task commits' files, not
    HEAD~1's diff alone and not the RC's own commit. A commit the RC gains
    after the worktree was cut moves nothing.
  - With Active RC none (or no release-state.md) the default base is the
    merge base with the prefixed main branch; an empty prefix names main.
  - A given base replaces the default and is diffed against as is.
  - Modified files carry their hunks' new-side line ranges; a pure removal
    touches the lines around it; added and untracked files are whole;
    deleted files are marked deleted; a rename reads as a deletion and an
    addition; paths with spaces or quotes read back as written; a root
    below the repository's top level sees its own files, relative to it.
  - A root that is not a git checkout, a base that names no commit, an RC
    branch that does not exist and an invalid Active RC are refused with a
    stable key, a message and a remedy with no placeholder.
  - After files are touched, reading the changes leaves the modification
    time and checksum of every file under the git directories unchanged and
    leaves no copy of the index in the cache directory.

Every repository and kanban root is built under tmp_path.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import subprocess

import pytest

from pgai_agent_kanban.codegraph import builder, changes

_PROJECT = "sample"
_RC = "v1.0.0"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _write(root: pathlib.Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _commit(root: pathlib.Path, message: str, files: dict[str, str]) -> str:
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _kanban(tmp_path: pathlib.Path, *, prefix: str = "ai_", active_rc: str | None = _RC) -> pathlib.Path:
    """A sandbox kanban root whose project sets *prefix* and, unless None, an Active RC."""
    project = tmp_path / "kanban" / "projects" / _PROJECT
    project.mkdir(parents=True)
    (project / "project.cfg").write_text(f"[project]\nbranch_prefix = {prefix}\n", encoding="utf-8")
    if active_rc is not None:
        (project / "release-state.md").write_text(f"# Release State\n\n## Active RC\n{active_rc}\n", encoding="utf-8")
    return tmp_path / "kanban"


@pytest.fixture
def sandbox(tmp_path) -> dict:
    """A dev tree (ai_main, ai_rc/v1.0.0 with a commit of its own) and a task worktree with two commits."""
    dev = tmp_path / "dev"
    dev.mkdir()
    _git(dev, "init", "-q", "-b", "ai_main")
    _commit(dev, "base", {"base.py": "def base():\n    return 0\n"})
    _git(dev, "checkout", "-q", "-b", f"ai_rc/{_RC}")
    rc_tip = _commit(dev, "rc", {"rc_only.py": "def rc():\n    return 1\n"})
    worktree = tmp_path / "worktree"
    _git(dev, "worktree", "add", "-q", "-b", "ai_feature/task", str(worktree), f"ai_rc/{_RC}")
    _commit(worktree, "task one", {"task_one.py": "def one():\n    return 1\n"})
    _commit(worktree, "task two", {"task_two.py": "def two():\n    return 2\n"})
    return {"dev": dev, "worktree": worktree, "rc_tip": rc_tip}


def _location(root: pathlib.Path, kanban: pathlib.Path) -> builder.CacheLocation:
    return builder.locate(_PROJECT, root, kanban_root=kanban)


def _paths(found: changes.GitChanges) -> dict[str, str]:
    return {path.path: path.status.value for path in found.paths}


# -- the default base ------------------------------------------------------------


def test_the_default_base_in_a_task_worktree_is_the_merge_base_with_the_rc_branch(sandbox, tmp_path):
    found = changes.changed_since(_location(sandbox["worktree"], _kanban(tmp_path)))
    assert found.base == changes.Base(f"ai_rc/{_RC}", sandbox["rc_tip"], changes.BaseSource.RC_MERGE_BASE)
    assert _paths(found) == {"task_one.py": "added", "task_two.py": "added"}, "both task commits, nothing else"
    assert "rc_only.py" not in _paths(found), "the RC's own commit is not the task's change"


def test_a_commit_the_rc_gains_after_the_worktree_was_cut_moves_nothing(sandbox, tmp_path):
    _commit(sandbox["dev"], "another task merged", {"later.py": "def later():\n    return 3\n"})
    found = changes.changed_since(_location(sandbox["worktree"], _kanban(tmp_path)))
    assert found.base.commit == sandbox["rc_tip"]
    assert _paths(found) == {"task_one.py": "added", "task_two.py": "added"}


@pytest.mark.parametrize("active_rc", ["none", None])
def test_with_no_active_rc_the_default_base_is_the_merge_base_with_the_prefixed_main_branch(
    sandbox, tmp_path, active_rc
):
    found = changes.changed_since(_location(sandbox["worktree"], _kanban(tmp_path, active_rc=active_rc)))
    assert (found.base.ref, found.base.source) == ("ai_main", changes.BaseSource.MAIN_MERGE_BASE)
    assert found.base.commit == _git(sandbox["dev"], "rev-parse", "ai_main")
    assert _paths(found) == {"rc_only.py": "added", "task_one.py": "added", "task_two.py": "added"}


def test_an_empty_prefix_names_the_unprefixed_branches(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    base = _commit(root, "base", {"a.py": "x = 1\n"})
    _git(root, "checkout", "-q", "-b", f"rc/{_RC}")
    _commit(root, "task", {"b.py": "y = 2\n"})
    found = changes.changed_since(_location(root, _kanban(tmp_path, prefix="")))
    assert (found.base.ref, found.base.commit) == (f"rc/{_RC}", _git(root, "rev-parse", "HEAD"))
    assert _paths(found) == {}
    found = changes.changed_since(_location(root, _kanban(tmp_path / "other", prefix="", active_rc="none")))
    assert (found.base.ref, found.base.commit) == ("main", base)
    assert _paths(found) == {"b.py": "added"}


def test_a_given_base_replaces_the_default_and_is_diffed_against_as_is(sandbox, tmp_path):
    location = _location(sandbox["worktree"], _kanban(tmp_path))
    found = changes.changed_since(location, "HEAD~1")
    assert (found.base.ref, found.base.source) == ("HEAD~1", changes.BaseSource.GIVEN)
    assert found.base.commit == _git(sandbox["worktree"], "rev-parse", "HEAD~1")
    assert _paths(found) == {"task_two.py": "added"}
    assert _paths(changes.changed_since(location, " ai_main ")) == _paths(changes.changed_since(location, "ai_main"))
    assert changes.resolve_base(location, "").source is changes.BaseSource.RC_MERGE_BASE


# -- what counts as changed ---------------------------------------------------------


_BEFORE = "def first():\n    a = 1\n    b = 2\n    return a + b\n\n\ndef second():\n    return 2\n"


@pytest.fixture
def edited(tmp_path) -> pathlib.Path:
    """A checkout on ai_main at one commit, ready for working-tree edits against Active RC none."""
    root = tmp_path / "edited"
    root.mkdir()
    _git(root, "init", "-q", "-b", "ai_main")
    _commit(root, "base", {"mod.py": _BEFORE, "gone.py": "x = 1\n", "old_name.py": "y = 1\n", "same.py": "z = 1\n"})
    return root


def _edited_changes(root: pathlib.Path, tmp_path: pathlib.Path) -> dict[str, changes.ChangedPath]:
    found = changes.changed_since(_location(root, _kanban(tmp_path, active_rc="none")))
    return {path.path: path for path in found.paths}


def test_a_modified_file_carries_its_hunks_new_side_line_ranges(edited, tmp_path):
    (edited / "mod.py").write_text(_BEFORE.replace("b = 2", "b = 20").replace("return 2\n", "return 22\n    # x\n"))
    found = _edited_changes(edited, tmp_path)
    assert found["mod.py"] == changes.ChangedPath("mod.py", changes.Status.MODIFIED, ((3, 3), (8, 9)))
    assert "same.py" not in found


def test_a_pure_removal_touches_the_lines_around_it(edited, tmp_path):
    (edited / "mod.py").write_text(_BEFORE.replace("    b = 2\n", ""))
    assert _edited_changes(edited, tmp_path)["mod.py"].ranges == ((2, 3),)


def test_added_untracked_deleted_and_renamed_files(edited, tmp_path):
    _write(edited, {"staged_new.py": "s = 1\n", "untracked.py": "u = 1\n", "ignored.py": "i = 1\n"})
    (edited / ".gitignore").write_text("ignored.py\n")
    _git(edited, "add", "staged_new.py")
    (edited / "gone.py").unlink()
    _git(edited, "mv", "old_name.py", "new_name.py")
    found = _edited_changes(edited, tmp_path)
    statuses = {path: entry.status.value for path, entry in found.items()}
    assert statuses == {
        ".gitignore": "added",
        "staged_new.py": "added",
        "untracked.py": "added",
        "gone.py": "deleted",
        "old_name.py": "deleted",
        "new_name.py": "added",
    }
    assert all(entry.ranges is None for entry in found.values()), "added and deleted files change whole"


def test_a_committed_file_with_no_hunk_changes_no_line(edited, tmp_path):
    (edited / "same.py").chmod(0o755)
    found = _edited_changes(edited, tmp_path)
    assert found["same.py"] == changes.ChangedPath("same.py", changes.Status.MODIFIED, ())


def test_paths_with_spaces_and_quotes_read_back_as_written(edited, tmp_path):
    _commit(edited, "odd names", {"sp ace.py": "a = 1\n", 'q"uote.py': "b = 1\n", "tab\tname.py": "c = 1\n"})
    _write(edited, {"sp ace.py": "a = 2\n", 'q"uote.py': "b = 2\n", "tab\tname.py": "c = 2\n"})
    found = changes.changed_since(_location(edited, _kanban(tmp_path, active_rc="none")), "HEAD")
    assert {path.path: path.ranges for path in found.paths} == {
        "sp ace.py": ((1, 1),),
        'q"uote.py': ((1, 1),),
        "tab\tname.py": ((1, 1),),
    }


def test_a_changed_line_that_looks_like_a_header_is_read_as_content(edited, tmp_path):
    (edited / "mod.py").write_text(_BEFORE.replace("    b = 2\n", "++ b/same.py\n@@ -1 +1 @@\n"))
    found = _edited_changes(edited, tmp_path)
    assert set(found) == {"mod.py"}
    assert found["mod.py"].ranges == ((3, 4),)


def test_a_root_below_the_top_level_sees_its_own_files_relative_to_it(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "ai_main")
    _commit(repo, "base", {"sub/a.py": "a = 1\n", "outside.py": "o = 1\n"})
    _write(repo, {"sub/a.py": "a = 2\n", "outside.py": "o = 2\n", "sub/new.py": "n = 1\n"})
    found = changes.changed_since(_location(repo / "sub", _kanban(tmp_path, active_rc="none")))
    assert _paths(found) == {"a.py": "modified", "new.py": "added"}


# A past instant, in nanoseconds, every stamp of the racily-clean checkout is pinned to.
_RACY_STAMP_NS = 1_700_000_000_123_456_789


def test_a_same_size_edit_whose_stat_matches_the_racily_clean_index_entry_reads_as_modified(tmp_path):
    root = tmp_path / "racy"
    root.mkdir()
    _git(root, "init", "-q", "-b", "ai_main")
    # The rewrite moves the ctime; with ctime untrusted, every stat field git compares is pinned below.
    _git(root, "config", "core.trustctime", "false")
    _write(root, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    for name in ("a.py", "b.py"):
        os.utime(root / name, ns=(_RACY_STAMP_NS, _RACY_STAMP_NS))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    # A same-size rewrite in place, in the same timestamp tick as the index write: the stat the index recorded
    # still matches, and only the index file's own timestamp tells git the entry must be compared by content.
    (root / "a.py").write_text("a = 2\n", encoding="utf-8")
    os.utime(root / "a.py", ns=(_RACY_STAMP_NS, _RACY_STAMP_NS))
    index = pathlib.Path(_git(root, "rev-parse", "--absolute-git-dir")) / "index"
    os.utime(index, ns=(_RACY_STAMP_NS, _RACY_STAMP_NS))
    found = changes.changed_since(_location(root, _kanban(tmp_path, active_rc="none")), "HEAD")
    assert {path.path: (path.status.value, path.ranges) for path in found.paths} == {"a.py": ("modified", ((1, 1),))}
    listed = set(_git(root, "diff", "--name-only", "HEAD").split()) | set(_git(root, "ls-files", "-o").split())
    assert set(_paths(found)) == listed, "the same paths git itself lists in the checkout"


# -- refusals ----------------------------------------------------------------------


def _refusal(location: builder.CacheLocation, base: str | None = None) -> builder.BuildRefused:
    with pytest.raises(builder.BuildRefused) as caught:
        changes.changed_since(location, base)
    refusal = caught.value
    assert refusal.message and refusal.remedy
    assert "<" not in refusal.remedy and ">" not in refusal.remedy, refusal.remedy
    return refusal


def test_a_root_that_is_not_a_git_checkout_is_refused_with_an_explicit_list_remedy(tmp_path):
    root = tmp_path / "plain"
    _write(root, {"tool.sh": "echo hi\n"})
    refusal = _refusal(_location(root, _kanban(tmp_path)))
    assert refusal.error == "codegraph_changes.not_a_checkout"
    assert str(root) in refusal.message
    assert refusal.remedy.endswith(f"--root {root} impact --changed tool.sh")


@pytest.mark.parametrize("base", ["no-such-ref", "-p", "HEAD~99"])
def test_a_base_that_names_no_commit_is_refused_with_a_base_that_resolves(sandbox, tmp_path, base):
    refusal = _refusal(_location(sandbox["worktree"], _kanban(tmp_path)), base)
    assert refusal.error == "codegraph_changes.base_unresolved"
    assert repr(base) in refusal.message
    main = _git(sandbox["dev"], "rev-parse", "ai_main")
    assert refusal.remedy.endswith(f"impact --base {main}"), "the merge base with the main branch resolves"


def test_an_rc_branch_that_does_not_exist_is_refused_naming_it(sandbox, tmp_path):
    refusal = _refusal(_location(sandbox["worktree"], _kanban(tmp_path, active_rc="v9.9.9")))
    assert refusal.error == "codegraph_changes.base_unresolved"
    assert "ai_rc/v9.9.9" in refusal.message


def test_a_checkout_with_no_commit_is_refused_with_an_explicit_list_remedy(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    _git(root, "init", "-q", "-b", "ai_main")
    _write(root, {"first.py": "f = 1\n"})
    refusal = _refusal(_location(root, _kanban(tmp_path, active_rc="none")))
    assert refusal.error == "codegraph_changes.base_unresolved"
    assert refusal.remedy.endswith("impact --changed first.py")


def test_an_invalid_active_rc_is_refused_through_the_loader(sandbox, tmp_path):
    refusal = _refusal(_location(sandbox["worktree"], _kanban(tmp_path, active_rc="NONE")))
    assert refusal.error == "codegraph_changes.release_state_invalid"
    assert "NONE" in refusal.message and "\n" not in refusal.message
    assert refusal.remedy.endswith("impact --base " + _git(sandbox["dev"], "rev-parse", "ai_main"))


def _git_files(root: pathlib.Path) -> dict[pathlib.Path, tuple[int, str]]:
    """The modification time and sha256 of every file under *root*'s git directory and its common directory."""
    directories = {
        pathlib.Path(_git(root, "rev-parse", "--absolute-git-dir")),
        (root / _git(root, "rev-parse", "--git-common-dir")).resolve(),
    }
    return {
        path: (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for directory in directories
        for path in directory.rglob("*")
        if path.is_file()
    }


def _touch(root: pathlib.Path, name: str, text: str | None = None) -> None:
    """Rewrite *name* (with *text* when given) and move its modification time, so the index's stat cache is stale."""
    path = root / name
    path.write_text(path.read_text(encoding="utf-8") if text is None else text, encoding="utf-8")
    stamp = path.stat().st_mtime_ns + 5_000_000_000
    os.utime(path, ns=(stamp, stamp))


@pytest.mark.parametrize("checkout", ["worktree", "edited"])
def test_reading_changes_after_touching_files_leaves_every_file_under_git_unchanged(
    checkout, sandbox, edited, tmp_path
):
    root, kanban = (
        (sandbox["worktree"], _kanban(tmp_path)) if checkout == "worktree" else (edited, _kanban(tmp_path, active_rc="none"))
    )
    tracked = _git(root, "ls-files").split("\n")
    _touch(root, tracked[0])
    _touch(root, tracked[-1], "def touched():\n    return 9\n")
    before = _git_files(root)
    location = _location(root, kanban)
    found = changes.changed_since(location)
    assert _git_files(root) == before
    assert tracked[-1] in _paths(found) and _paths(found)[tracked[-1]] in {"modified", "added"}
    assert not list(location.graph_dir.glob("git-index-*")), "the read's copy of the index is removed"
