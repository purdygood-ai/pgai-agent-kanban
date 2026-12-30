"""
throwaway_repo.py
=================
A git repository made for one test, with a bare remote beside it: both are
under the test's own root, so a push, fetch or pull reaches no network.

    def test_a_push_reaches_the_remote(throwaway_repo):
        throwaway_repo.commit("notes.txt", "text\\n", "add notes")
        throwaway_repo.git("push", "-q", "origin", "ai_main")
        assert throwaway_repo.remote_git("rev-parse", "ai_main") == throwaway_repo.git("rev-parse", "HEAD")

``commit_on_remote`` makes a commit on the remote's branch as somebody else
would, and leaves ``origin/<branch>`` at it.
``post_checkout_hook`` gives the repository a post-checkout hook that writes
one line per run and ends with the status the test chose.

It holds branch ``ai_main``, checked out, with one commit that tracks
``base.txt``, pushed to the remote ``origin`` and tracking it. The committer
identity is in the repository's own config, so a script under test can
commit in it from an environment with an empty HOME.

The repository is built once per session and copied per test. A tree whose
newest release never reached the remote is unpushed_release_tree.py; one
with another branch prefix and remote name is nondefault_git_config.py.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import shlex
import shutil
import subprocess

import pytest

from tests.fixtures.binary_guard import require_binary

#: The branch the repository has checked out.
BRANCH = "ai_main"

_REPO_CONFIG = {
    "user.name": "Test",
    "user.email": "test@example.invalid",
    "commit.gpgsign": "false",
    "tag.gpgsign": "false",
}


def _run_git(directory: pathlib.Path, *args: str) -> str:
    # The operator's git config and any repository the caller sits in stay out of it.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    done = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, env=env)
    assert done.returncode == 0, f"git {' '.join(args)} in {directory} failed: {done.stderr}"
    return done.stdout.strip()


@dataclasses.dataclass(frozen=True)
class ThrowawayRepo:
    """The working tree and its bare remote."""

    tree: pathlib.Path
    remote: pathlib.Path

    def git(self, *args: str) -> str:
        """Run git in the working tree; its stripped stdout. A failing command fails the test."""
        return _run_git(self.tree, *args)

    def remote_git(self, *args: str) -> str:
        """Run git in the bare remote; its stripped stdout."""
        return _run_git(self.remote, *args)

    def commit(self, name: str, text: str, message: str = "change") -> str:
        """Write *text* to the file *name*, commit it on the current branch; the new commit's hash."""
        path = self.tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", "--", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def post_checkout_hook(self, log: pathlib.Path, status: int, hooks_folder: pathlib.Path | None = None) -> None:
        """Give the repository a post-checkout hook that appends one line to *log* per run and exits *status*.

        The hook goes in ``.git/hooks``, or in *hooks_folder* with the repository's ``core.hooksPath`` set
        to it. From then on a checkout this class runs fails the test unless *status* is 0.
        """
        folder = hooks_folder or self.tree / ".git" / "hooks"
        folder.mkdir(parents=True, exist_ok=True)
        hook = folder / "post-checkout"
        hook.write_text(f'#!/bin/sh\necho "$*" >> {shlex.quote(str(log))}\nexit {int(status)}\n', encoding="utf-8")
        hook.chmod(0o755)
        if hooks_folder is not None:
            self.git("config", "core.hooksPath", str(hooks_folder))

    def commit_on_remote(self, name: str, text: str, message: str = "change", branch: str = BRANCH) -> str:
        """Commit *text* to *name* on the remote's *branch*, as somebody else would; the new commit's hash.

        The working tree, its checked-out branch and its uncommitted changes are left as they are; the
        remote-tracking ref ``origin/<branch>`` ends at the new commit, as a fetch would leave it.
        """
        other = self.tree.parent / "somebody-else"
        self.git("fetch", "-q", "origin")
        self.git("worktree", "add", "-q", "--detach", str(other), f"origin/{branch}")
        try:
            (other / name).parent.mkdir(parents=True, exist_ok=True)
            (other / name).write_text(text, encoding="utf-8")
            _run_git(other, "add", "--", name)
            _run_git(other, "commit", "-q", "-m", message)
            commit = _run_git(other, "rev-parse", "HEAD")
            _run_git(other, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        finally:
            self.git("worktree", "remove", "--force", str(other))
        self.git("fetch", "-q", "origin")
        return commit


def build_throwaway_repo(parent: pathlib.Path) -> ThrowawayRepo:
    """Build ``<parent>/repo`` and its bare remote ``<parent>/origin.git``."""
    require_binary("git", label="throwaway-repo")
    repo = ThrowawayRepo(parent / "repo", parent / "origin.git")
    for directory in (repo.tree, repo.remote):
        directory.mkdir(parents=True)
    repo.remote_git("init", "-q", "--bare", "-b", BRANCH)
    repo.git("init", "-q", "-b", BRANCH)
    for key, value in _REPO_CONFIG.items():
        repo.git("config", key, value)
    repo.commit("base.txt", "base\n", "base")
    repo.git("remote", "add", "origin", str(repo.remote))
    repo.git("push", "-q", "-u", "origin", BRANCH)
    return repo


def copy_throwaway_repo(template: ThrowawayRepo, parent: pathlib.Path) -> ThrowawayRepo:
    """Copy *template* to ``<parent>/repo`` and ``<parent>/origin.git``, its remote the copied one."""
    repo = ThrowawayRepo(parent / "repo", parent / "origin.git")
    shutil.copytree(template.tree, repo.tree)
    shutil.copytree(template.remote, repo.remote)
    repo.git("remote", "set-url", "origin", str(repo.remote))
    return repo


@pytest.fixture(scope="session")
def throwaway_repo_template(tmp_path_factory: pytest.TempPathFactory) -> ThrowawayRepo:
    """Pytest fixture: the session's one built repository. Copied, never changed, by the tests."""
    return build_throwaway_repo(tmp_path_factory.mktemp("throwaway_repo"))


@pytest.fixture
def throwaway_repo(throwaway_repo_template: ThrowawayRepo, tmp_path: pathlib.Path) -> ThrowawayRepo:
    """Pytest fixture: a repository of the test's own at ``tmp_path/repo``, its bare remote beside it."""
    return copy_throwaway_repo(throwaway_repo_template, tmp_path)
