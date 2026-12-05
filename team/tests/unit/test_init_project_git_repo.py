"""
test_init_project_git_repo.py
=============================
Behavioral tests for ``team/scripts/init-project-git-repo.sh``: creating the
chain's base branch from HEAD and pushing it to the project's remote.

Each test builds a throwaway kanban root, a project dev tree and a local bare
"remote" repository inside ``tmp_path``; nothing reaches a real remote, the
operator's install or home directory.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "init-project-git-repo.sh"

_GIT_IDENTITY = ("-c", "user.email=op@example.invalid", "-c", "user.name=op")


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *_GIT_IDENTITY, *args], check=True, capture_output=True, text=True)


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """A kanban root registering project 'demo' (branch prefix ai_), whose dev
    tree is an empty repository with a local bare repository as origin."""
    root = tmp_path / "kanban_root"
    project_dir = root / "projects" / "demo"
    project_dir.mkdir(parents=True)
    (root / "temp").mkdir()
    dev = tmp_path / "dev"
    remote = tmp_path / "remote.git"
    _git("init", "-q", "-b", "main", str(dev))
    _git("init", "-q", "--bare", str(remote))
    _git("-C", str(dev), "remote", "add", "origin", str(remote))
    (root / "projects.cfg").write_text("[project:demo]\npriority=1\nenabled=true\n", encoding="utf-8")
    (project_dir / "project.cfg").write_text(
        f"[project]\nproject_name = demo\ndev_tree_path = {dev}\nbranch_prefix = ai_\n", encoding="utf-8"
    )
    return {"root": root, "dev": dev, "remote": remote, "home": tmp_path / "home"}


def _run(sandbox: dict[str, pathlib.Path], args: list[str] | None = None) -> subprocess.CompletedProcess:
    """Run the script with *args* (default ``--project demo``) against the sandbox.

    With the default arguments both root variables name the sandbox root. With
    explicit *args* no root variable is exported, so the root comes from the
    command line alone (the sandbox root holds no shell-env).
    """
    root = sandbox["root"]
    extra_env = {"PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "temp")}
    if args is None:
        args = ["--project", "demo"]
        extra_env |= {"KANBAN_ROOT": str(root), "PGAI_AGENT_KANBAN_ROOT_PATH": str(root)}
    env = build_scrubbed_env(home_dir=sandbox["home"], extra_env=extra_env)
    return subprocess.run(
        ["bash", str(_SCRIPT), *args],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


def _remote_heads(remote: pathlib.Path) -> str:
    return _git("--git-dir", str(remote), "for-each-ref", "--format=%(refname)", "refs/heads").stdout


def test_a_repository_with_no_commits_refuses_naming_the_missing_first_commit(
    sandbox: dict[str, pathlib.Path],
) -> None:
    result = _run(sandbox)

    assert result.returncode == 3, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert "created branch" not in result.stdout + result.stderr
    assert "Verify you have push credentials" not in result.stderr
    assert "error:   init_project_git_repo.no_first_commit" in result.stderr
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    assert f"git -C '{sandbox['dev']}' commit" in remedy
    assert "--project 'demo'" in remedy
    assert _remote_heads(sandbox["remote"]) == ""
    assert _git("-C", str(sandbox["dev"]), "branch", "--list").stdout == ""


def test_a_repository_with_one_commit_creates_and_pushes_the_base_branch(
    sandbox: dict[str, pathlib.Path],
) -> None:
    _git("-C", str(sandbox["dev"]), "commit", "-q", "--allow-empty", "-m", "first")

    result = _run(sandbox)

    assert result.returncode == 0, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert "[CREATE] created branch 'ai_main' from HEAD (main)." in result.stdout
    assert "[DONE]   ai_main pushed to origin" in result.stdout
    assert _remote_heads(sandbox["remote"]).split() == ["refs/heads/ai_main"]



@pytest.mark.parametrize(
    "args",
    [
        ["--kanban-root", "{root}", "--project", "demo"],
        ["--project", "demo", "--kanban-root", "{root}"],
        ["--project", "demo", "--kanban-root={root}"],
    ],
    ids=["option-first", "option-last", "equals-form"],
)
def test_the_kanban_root_option_names_the_root_with_no_root_exported(
    sandbox: dict[str, pathlib.Path], args: list[str]
) -> None:
    _git("-C", str(sandbox["dev"]), "commit", "-q", "--allow-empty", "-m", "first")
    assert not (sandbox["root"] / "shell-env").exists()

    result = _run(sandbox, [arg.format(root=sandbox["root"]) for arg in args])

    assert result.returncode == 0, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert "Project: demo" in result.stdout
    assert f"Dev tree:  {sandbox['dev']}" in result.stdout
    assert "[DONE]   ai_main pushed to origin" in result.stdout
    assert _remote_heads(sandbox["remote"]).split() == ["refs/heads/ai_main"]


def test_an_unknown_argument_beside_the_kanban_root_option_is_still_refused(
    sandbox: dict[str, pathlib.Path],
) -> None:
    _git("-C", str(sandbox["dev"]), "commit", "-q", "--allow-empty", "-m", "first")

    result = _run(sandbox, ["--kanban-root", str(sandbox["root"]), "--project", "demo", "--bogus"])

    assert result.returncode == 1, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert "--bogus" in result.stderr
    assert "kanban-root" not in result.stderr
    assert _remote_heads(sandbox["remote"]) == ""
