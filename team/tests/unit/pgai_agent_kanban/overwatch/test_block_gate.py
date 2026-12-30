"""Tests of team/pgai_agent_kanban/overwatch/block_gate.py: the patch that saves a worktree's uncommitted work."""

from __future__ import annotations

import datetime
import os
import pathlib
import subprocess

import pytest

from pgai_agent_kanban.overwatch import block_gate
from pgai_agent_kanban.overwatch.block_gate import read_uncommitted_changes, save_before_removal
from tests.fixtures.throwaway_repo import ThrowawayRepo

_NOW = datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC)


def _git_in(directory: pathlib.Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run git in *directory* with the settings the test put in ``GIT_CONFIG_GLOBAL``; fails the test on error."""
    done = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, check=False)
    assert done.returncode == 0, f"git {' '.join(args)} in {directory}: {done.stderr.decode(errors='replace')}"
    return done


@pytest.fixture
def settings(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """The global git config file every git of the test reads, empty until a test writes settings into it."""
    config = tmp_path / "gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_EXTERNAL_DIFF", raising=False)
    return config


def _saved(repo: ThrowawayRepo, tmp_path: pathlib.Path) -> block_gate.DirtySnapshot:
    """Read and write the uncommitted work of *repo*'s tree as every caller does; the written snapshot."""
    return block_gate.write_uncommitted_changes(read_uncommitted_changes(repo.tree), tmp_path / "evidence", now=_NOW)


def _restored(repo: ThrowawayRepo, patch: pathlib.Path, tmp_path: pathlib.Path) -> pathlib.Path:
    """A new worktree of *repo*'s HEAD with *patch* applied, as the next session applies it; its path."""
    again = tmp_path / "again"
    _git_in(repo.tree, "worktree", "add", "-q", "--detach", str(again), "HEAD")
    _git_in(again, "apply", str(patch))
    return again


def _files(top: pathlib.Path, names: list[str]) -> dict[str, tuple[bytes, bool]]:
    """Each named file's bytes and whether it is executable."""
    return {name: ((top / name).read_bytes(), os.access(top / name, os.X_OK)) for name in names}


@pytest.mark.rule("OVW-21")
def test_every_saved_file_comes_back_with_the_same_bytes(
    throwaway_repo: ThrowawayRepo, settings: pathlib.Path, tmp_path: pathlib.Path
):
    tree = throwaway_repo.tree
    (tree / "run.bat").write_bytes(b"echo one\r\necho two\r\n")
    (tree / "tool.sh").write_bytes(b"echo tool\n")
    throwaway_repo.git("add", "run.bat", "tool.sh")
    throwaway_repo.git("commit", "-q", "-m", "files")
    (tree / "run.bat").write_bytes(b"echo one\r\necho two\r\necho not committed\r\n")
    (tree / "tool.sh").chmod(0o755)
    contents = {
        "new.bat": b"new, not committed\r\n",
        "lone.txt": b"a\rb",
        "latin.txt": b"caf\xe9\n",
        "small.bin": b"\x01\x0d\x0a\x02",
        "empty.txt": b"",
        "my s\u00ebrver notes.txt": b"accent\n",
    }
    for name, data in contents.items():
        (tree / name).write_bytes(data)
    names = ["run.bat", "tool.sh", *contents]
    before = _files(tree, names)

    snap = _saved(throwaway_repo, tmp_path)

    assert _files(_restored(throwaway_repo, snap.patch, tmp_path), names) == before


@pytest.mark.rule("OVW-21")
@pytest.mark.parametrize(
    "config",
    [
        pytest.param("[diff]\n\texternal = echo\n", id="external-diff-program"),
        pytest.param("[color]\n\tui = always\n", id="colour"),
        pytest.param("[diff]\n\tnoprefix = true\n", id="no-prefix"),
        pytest.param("[diff]\n\tcontext = 0\n", id="zero-context"),
        pytest.param('[diff "up"]\n\ttextconv = tr a-z A-Z\n', id="textconv-driver"),
        pytest.param('[diff "up"]\n\tcommand = echo\n', id="command-driver"),
        pytest.param("GIT_EXTERNAL_DIFF", id="external-diff-variable"),
    ],
)
def test_the_patch_is_the_same_whatever_the_diff_settings(
    throwaway_repo: ThrowawayRepo,
    settings: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    config: str,
):
    tree = throwaway_repo.tree
    throwaway_repo.commit(".gitattributes", "*.doc diff=up\n")
    throwaway_repo.commit("a.doc", "one\ntwo\nthree\nfour\nfive\nsix\nseven\n")
    (tree / "a.doc").write_text("one\ntwo\nthree\nfour changed\nfive\nsix\nseven\n", encoding="utf-8")
    (tree / "base.txt").write_text("edited\n", encoding="utf-8")
    (tree / "new.doc").write_text("new text\n", encoding="utf-8")
    names = ["a.doc", "base.txt", "new.doc"]
    before = _files(tree, names)
    plain = read_uncommitted_changes(tree)
    if config == "GIT_EXTERNAL_DIFF":
        monkeypatch.setenv("GIT_EXTERNAL_DIFF", "echo")
    else:
        settings.write_text(config, encoding="utf-8")

    snap = _saved(throwaway_repo, tmp_path)

    assert snap.patch.read_bytes() == plain.patch
    settings.write_text("", encoding="utf-8")
    monkeypatch.delenv("GIT_EXTERNAL_DIFF", raising=False)
    assert _files(_restored(throwaway_repo, snap.patch, tmp_path), names) == before


def _repository(path: pathlib.Path, commits: int = 1) -> list[str]:
    """Make *path* a git repository of its own with *commits* commits; their hashes, oldest first."""
    path.mkdir(parents=True, exist_ok=True)
    _git_in(path, "init", "-q")
    hashes = []
    for n in range(commits):
        (path / "a.txt").write_text(f"{n}\n", encoding="utf-8")
        _git_in(path, "add", "a.txt")
        _git_in(path, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", str(n))
        hashes.append(_git_in(path, "rev-parse", "HEAD").stdout.decode().strip())
    return hashes


@pytest.mark.rule("OVW-21")
@pytest.mark.parametrize(
    "submodule_config",
    [
        pytest.param("[diff]\n\tsubmodule = log\n", id="submodule-log"),
        pytest.param("[diff]\n\tignoreSubmodules = all\n", id="submodules-hidden"),
    ],
)
def test_a_moved_submodule_of_the_branch_is_in_the_patch_and_does_not_stop_the_save(
    throwaway_repo: ThrowawayRepo, settings: pathlib.Path, tmp_path: pathlib.Path, submodule_config: str
):
    first, second = _repository(throwaway_repo.tree / "sub", commits=2)
    _git_in(throwaway_repo.tree / "sub", "checkout", "-q", first)
    throwaway_repo.git("add", "sub")
    throwaway_repo.git("commit", "-q", "-m", "submodule")
    _git_in(throwaway_repo.tree / "sub", "checkout", "-q", second)
    (throwaway_repo.tree / "base.txt").write_text("edited\n", encoding="utf-8")
    settings.write_text(submodule_config, encoding="utf-8")

    snap = _saved(throwaway_repo, tmp_path)

    patch = snap.patch.read_bytes()
    assert f"-Subproject commit {first}\n+Subproject commit {second}\n".encode() in patch
    assert snap.untracked_skipped == 0
    assert (_restored(throwaway_repo, snap.patch, tmp_path) / "base.txt").read_text(encoding="utf-8") == "edited\n"


@pytest.mark.rule("OVW-21")
@pytest.mark.parametrize(
    ("staged", "submodule_config"),
    [
        pytest.param(False, "", id="untracked"),
        pytest.param(True, "", id="staged"),
        pytest.param(True, "[diff]\n\tignoreSubmodules = all\n", id="staged-with-submodules-hidden"),
    ],
)
def test_a_folder_that_is_a_repository_of_its_own_is_named_as_not_saved_and_the_rest_is_saved(
    throwaway_repo: ThrowawayRepo, settings: pathlib.Path, tmp_path: pathlib.Path, staged: bool, submodule_config: str
):
    tree = throwaway_repo.tree
    _repository(tree / "plugin")
    if staged:
        throwaway_repo.git("add", "plugin")
    (tree / "n.txt").write_text("new\n", encoding="utf-8")
    settings.write_text(submodule_config, encoding="utf-8")

    ok, reason = save_before_removal(tree, tmp_path / "evidence", now=_NOW)
    changes = read_uncommitted_changes(tree)

    assert not ok
    assert str(tree / "plugin") in reason
    assert [rel.rstrip("/") for rel in changes.skipped] == ["plugin"]
    assert changes.paths == 2
    assert b"+new\n" in changes.patch
    (tree / "plugin").rename(tmp_path / "plugin")
    ok, line = save_before_removal(tree, tmp_path / "evidence", now=_NOW)
    assert ok, line
    patch = sorted((tmp_path / "evidence").glob("dirty*.patch"))[-1]
    assert (_restored(throwaway_repo, patch, tmp_path) / "n.txt").read_text(encoding="utf-8") == "new\n"


@pytest.mark.rule("OVW-21")
def test_a_link_is_saved_as_a_link_whatever_it_points_at(
    throwaway_repo: ThrowawayRepo, settings: pathlib.Path, tmp_path: pathlib.Path
):
    tree = throwaway_repo.tree
    (tree / "folder").mkdir()
    (tree / "folder" / "f.txt").write_text("f\n", encoding="utf-8")
    links = {
        "to-folder": "folder",
        "my s\u00ebrver": "folder",
        "tab\tname": "folder",
        "absolute": str(tmp_path),
        "missing": "no/such/target",
        "to-file": "folder/f.txt",
    }
    for name, target in links.items():
        (tree / name).symlink_to(target)

    snap = _saved(throwaway_repo, tmp_path)

    again = _restored(throwaway_repo, snap.patch, tmp_path)
    assert {name: os.readlink(again / name) for name in links} == links
    assert snap.untracked_skipped == 0


@pytest.mark.rule("OVW-21")
def test_new_files_beside_an_environment_in_a_tracked_folder_are_saved_without_its_packages(
    throwaway_repo: ThrowawayRepo, settings: pathlib.Path, tmp_path: pathlib.Path
):
    tree = throwaway_repo.tree
    throwaway_repo.commit("backend/app.py", "app\n")
    throwaway_repo.commit("services/api/main.py", "main\n")
    throwaway_repo.commit("pkg/__init__.py", "")
    for env in ("backend", "services/api", ".venv", "pkg/.venv"):
        (tree / env / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
        (tree / env / "lib" / "python3.12" / "site-packages" / "dep.py").write_text("dep\n", encoding="utf-8")
        (tree / env / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        (tree / env / "lib64").symlink_to("lib")
    (tree / "backend" / "feature.py").write_text("feature\n", encoding="utf-8")
    (tree / "services" / "api" / "routes").mkdir()
    (tree / "services" / "api" / "routes" / "new.py").write_text("route\n", encoding="utf-8")
    (tree / "pkg" / "feature.py").write_text("pkg feature\n", encoding="utf-8")

    snap = _saved(throwaway_repo, tmp_path)

    named = [
        line.split(b" b/")[-1].decode()
        for line in snap.patch.read_bytes().splitlines()
        if line.startswith(b"diff --git")
    ]
    assert {"backend/feature.py", "services/api/routes/new.py", "pkg/feature.py"} <= set(named)
    assert [name for name in named if "/site-packages/" in name or ".venv/" in name] == []
    again = _restored(throwaway_repo, snap.patch, tmp_path)
    assert (again / "backend" / "feature.py").read_text(encoding="utf-8") == "feature\n"


@pytest.mark.rule("OVW-21")
def test_an_environment_s_packages_cost_no_git_start_of_their_own(
    throwaway_repo: ThrowawayRepo, settings: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    tree = throwaway_repo.tree
    throwaway_repo.commit("backend/app.py", "app\n")
    packages = tree / "backend" / "lib" / "python3.12" / "site-packages"
    packages.mkdir(parents=True)
    (tree / "backend" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (tree / "backend" / "feature.py").write_text("feature\n", encoding="utf-8")
    calls: list[tuple[str, ...]] = []
    real = block_gate.run_readonly_git

    def counted(repo, subcommand, *args, **kwargs):
        calls.append((subcommand, *args))
        return real(repo, subcommand, *args, **kwargs)

    monkeypatch.setattr(block_gate, "run_readonly_git", counted)
    read_uncommitted_changes(tree)
    with_no_package = len(calls)
    calls.clear()
    for n in range(200):
        (packages / f"dep{n}.py").write_text("dep\n", encoding="utf-8")
    (packages / "big.so").write_bytes(b"\0" * (block_gate.UNTRACKED_FILE_LIMIT + 1))

    changes = read_uncommitted_changes(tree)

    assert len(calls) == with_no_package
    assert [call for call in calls if call[0] == "ls-files" and "--others" not in call] == [
        ("ls-files", "-z", "--", ":(literal)backend/")
    ]
    assert changes.skipped == ()
