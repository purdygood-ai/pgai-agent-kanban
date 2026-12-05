"""
test_discovery_next_patch_marker_slot.py
========================================
Unit tests for the slot sources of ``discovery_compute_next_patch``
(team/scripts/lib/discovery_steps.sh), and for the answer staying the same
however that library is loaded.

WHAT IS PINNED
--------------
``discovery_compute_next_patch`` walks candidate patch versions upward from
the last released version and skips any candidate already taken by a
drafted requirements file or a release tag. Nothing else takes a slot.

The behaviours locked in here:

  1. A ``tasks/queues/plans/.materialized.*`` file naming the first
     candidate does not take it: no code writes plan markers there (the
     materializer's marker lives in the PM task's own artifacts/), so that
     folder is not a slot source.
  2. A project whose git dev tree holds no tag matching its branch prefix
     starts from release-state.md's ``## Last Released`` (v3.5.0 -> v3.5.1),
     not from the v0.0.0 sentinel.
  3. A candidate whose release tag exists in the dev tree is skipped
     whichever way the library is loaded -- through discovery.sh, after
     discovery_guards.sh, or with project_paths.sh and discovery_steps.sh
     alone -- and the standalone load writes nothing to stderr.
  4. With the project's dev tree absent, the standalone load answers
     exactly as the discovery.sh load does.
  5. With the tag check undefined the function refuses (non-zero, nothing
     on stdout, an error contract naming ``_disc_git_tag_exists``) rather
     than treating the candidate as free.
  6. With the project's ``git_remote_name`` invalid and the local-only flag
     unset, every load order writes the one invalid-remote diagnostic line
     to stderr -- the standalone load included, which has no ``log`` shim
     -- and still skips the tagged candidate.
  7. A dev tree that is a linked worktree (a ``.git`` file, not a
     directory) is a repository to the tag check: its tagged candidate is
     skipped just as in a normal clone.
  8. A release tag on local main that never reached the remote is the
     starting version: with the remote holding ``ai_v1.2.0`` and local
     ``ai_main`` carrying ``ai_v1.3.0``, the next patch is v1.3.1, with
     ``push_to_remote`` true and false.

HOW THE FUNCTION IS DRIVEN
--------------------------
Every case runs the real bash function through the shared shell harness
under ``set -euo pipefail`` -- the strict mode pm-agent.sh and the wake run
discovery under.

The sandbox is a throwaway kanban root under ``tmp_path`` with one project
and no ``project.cfg``. That leaves the slot sources inert:
requirements/ is never created, and with no configured dev tree the git-tag
source falls back to the working directory's repository, so the subprocess
runs from a directory inside the sandbox with ``GIT_CEILING_DIRECTORIES``
stopping repository discovery at ``tmp_path``. ``PGAI_GIT_LOCAL_ONLY=1``
keeps any tag lookup on the host. The starting version comes from the
project's ``release-state.md`` ``## Last Released`` (the resolver's
no-config fallback); without that file it is the ``v0.0.0`` sentinel, so
the first candidate is ``v0.0.1``. Behaviour 2 instead gives the project a
``project.cfg`` naming a throwaway git tree under ``tmp_path`` with no
``ai_v*`` tag, so the resolver's no-matching-tag fallback is what supplies the
starting version. Behaviour 3's tree tags ``ai_v1.0.0`` on ``ai_main`` and
``ai_v1.0.1`` on an unmerged RC branch, so the resolver reads v1.0.0 and only
the tag check can see that v1.0.1 is taken. Behaviour 4 names a dev tree path
that does not exist. Behaviour 6 reuses behaviour 3's tree with
``git_remote_name = bad name!`` and ``PGAI_GIT_LOCAL_ONLY`` removed, so the
remote check is reached and refused before git is ever asked for a remote.
Behaviour 7 names a linked worktree of behaviour 3's repository as the dev
tree. Behaviour 8's tree comes from ``tests.fixtures.unpushed_release_tree``; its
remote is a bare repository under ``tmp_path``.

The subprocess environment is built from an explicit set
(``build_scrubbed_env``) with every kanban root name pointed into the
sandbox, so neither the operator's live install nor the invoking shell's
exports can reach the function (docs/test-authoring-guidelines.md,
"Live-install safety" and "Subprocess environments are built from an
explicit set, not inherited").
"""

from __future__ import annotations

import pathlib
import re
import subprocess

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.unpushed_release_tree import build_unpushed_release_tree
from tests.unit.shell_harness import BashResult, run_bash

# team/tests/unit/<this file> -> parents[2] is team/. Library paths are
# absolute because the subprocess runs from inside the sandbox, not team/.
_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB_DIR = _TEAM_DIR / "scripts" / "lib"

_PROJECT = "marker-slot-demo"

# Library load orders, each sourced after project_paths.sh.
_FULL_LOAD = ("discovery.sh",)
_STANDALONE_LOAD = ("discovery_steps.sh",)
_GUARDS_FIRST_LOAD = ("discovery_guards.sh", "discovery_steps.sh")

def _diagnostic(result: BashResult) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


class _Sandbox:
    """A throwaway kanban root holding one project and its plans directory."""

    def __init__(self, tmp_path: pathlib.Path, last_released: str | None = None):
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban-root"
        self.project_root = self.root / "projects" / _PROJECT
        self.plans_dir = self.project_root / "tasks" / "queues" / "plans"
        self.workdir = self.root / "work"
        self.temp_dir = self.root / "tmp"
        self.home = self.root / "home"
        for path in (self.project_root, self.workdir, self.temp_dir, self.home):
            path.mkdir(parents=True, exist_ok=True)
        if last_released is not None:
            (self.project_root / "release-state.md").write_text(
                "# Release State\n\n"
                "## Active RC\nnone\n\n"
                "## RC Opened At\nnone\n\n"
                "## RC Opened By Task\nnone\n\n"
                f"## Last Released\n{last_released}\n",
                encoding="utf-8",
            )

    def add_untagged_dev_tree(self) -> pathlib.Path:
        """Point the project at a throwaway ``ai_``-prefixed git tree holding no ``ai_v*`` tag."""
        tree = self.tmp_path / "dev-tree"
        tree.mkdir()
        identity = ["-c", "user.email=test@example.com", "-c", "user.name=Test", "-c", "commit.gpgsign=false"]
        for args in (["init", "-q", "-b", "ai_main"], ["commit", "-q", "--allow-empty", "-m", "initial"]):
            subprocess.run(["git", *identity, "-C", str(tree), *args], capture_output=True, check=True)
        (self.project_root / "project.cfg").write_text(
            f"[project]\nproject_name = {_PROJECT}\nbranch_prefix = ai_\ndev_tree_path = {tree}\n",
            encoding="utf-8",
        )
        return tree

    def add_dev_tree_with_unmerged_release_tag(self, git_remote_name: str | None = None) -> pathlib.Path:
        """Tag ``ai_v1.0.0`` on ``ai_main`` and ``ai_v1.0.1`` on an RC branch never merged back.

        The last-released resolver reads tags merged into ``ai_main``, so it
        answers v1.0.0; v1.0.1 is taken only by its tag. *git_remote_name*,
        when given, is written to ``project.cfg`` as the project's remote.
        """
        tree = self.tmp_path / "dev-tree"
        tree.mkdir()
        identity = ["-c", "user.email=test@example.com", "-c", "user.name=Test", "-c", "commit.gpgsign=false"]
        for args in (
            ["init", "-q", "-b", "ai_main"],
            ["commit", "-q", "--allow-empty", "-m", "release"],
            ["tag", "ai_v1.0.0"],
            ["checkout", "-q", "-b", "ai_rc/v1.0.1"],
            ["commit", "-q", "--allow-empty", "-m", "rc"],
            ["tag", "ai_v1.0.1"],
            ["checkout", "-q", "ai_main"],
        ):
            subprocess.run(["git", *identity, "-C", str(tree), *args], capture_output=True, check=True)
        self._write_project_cfg(tree, git_remote_name)
        return tree

    def add_linked_worktree_with_unmerged_release_tag(self) -> pathlib.Path:
        """The unmerged-tag repository, with the project's dev tree a linked worktree of it.

        A linked worktree keeps a ``.git`` file, not a directory; the tag
        check must still read the repository's tags through it.
        """
        repo = self.add_dev_tree_with_unmerged_release_tag()
        linked = self.tmp_path / "linked-dev-tree"
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(linked), "ai_main"],
            capture_output=True,
            check=True,
        )
        assert (linked / ".git").is_file()
        self._write_project_cfg(linked)
        return linked

    def add_dev_tree_with_unpushed_release_tag(self, push_to_remote: str) -> pathlib.Path:
        """The remote holds ``ai_v1.2.0``; local ``ai_main`` carries the unpushed ``ai_v1.3.0``."""
        tree, _origin = build_unpushed_release_tree(self.tmp_path)
        self._write_project_cfg(tree, "origin", push_to_remote)
        return tree

    def add_absent_dev_tree(self) -> pathlib.Path:
        """Point the project at a dev tree path that does not exist."""
        tree = self.tmp_path / "missing-dev-tree"
        self._write_project_cfg(tree)
        return tree

    def _write_project_cfg(
        self, tree: pathlib.Path, git_remote_name: str | None = None, push_to_remote: str | None = None
    ) -> None:
        remote_line = "" if git_remote_name is None else f"git_remote_name = {git_remote_name}\n"
        if push_to_remote is not None:
            remote_line += f"push_to_remote = {push_to_remote}\n"
        (self.project_root / "project.cfg").write_text(
            f"[project]\nproject_name = {_PROJECT}\nbranch_prefix = ai_\ndev_tree_path = {tree}\n{remote_line}",
            encoding="utf-8",
        )

    def make_plans_dir(self) -> pathlib.Path:
        self.plans_dir.mkdir(parents=True, exist_ok=True)
        return self.plans_dir

    def add_marker(self, index: int, version: str) -> pathlib.Path:
        """Write one marker whose contents name *version*.

        The filename is a fixed-width lowercase hex string, unique per
        *index*, so it can never contain the version itself.
        """
        plans_dir = self.make_plans_dir()
        marker = plans_dir / f".materialized.{index:064x}"
        marker.write_text(f"plan: bundle-{index}\nversion: {version}\n", encoding="utf-8")
        return marker

    def env(self, local_only: bool = True) -> dict[str, str]:
        """The complete subprocess environment, every kanban root sandboxed.

        *local_only* False leaves ``PGAI_GIT_LOCAL_ONLY`` unset, so a tag the
        dev tree lacks falls through to the project's remote check.
        """
        extra_env = {
            "KANBAN_ROOT": str(self.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp_dir),
            "GIT_CEILING_DIRECTORIES": str(self.tmp_path),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        if local_only:
            extra_env["PGAI_GIT_LOCAL_ONLY"] = "1"
        return build_scrubbed_env(home_dir=self.home, extra_env=extra_env)

    def run(self, body: str, libs: tuple[str, ...] = _FULL_LOAD, local_only: bool = True) -> BashResult:
        """Run *body* under strict mode after sourcing project_paths.sh and then *libs*."""
        sources = "".join(f"source '{_LIB_DIR / lib}'\n" for lib in ("project_paths.sh", *libs))
        script = "set -euo pipefail\n" + sources + body
        return run_bash(self.tmp_path, script, base_env=self.env(local_only), cwd=self.workdir)

    def compute_next_patch(self, libs: tuple[str, ...] = _FULL_LOAD, local_only: bool = True) -> BashResult:
        return self.run(f"discovery_compute_next_patch '{_PROJECT}'\n", libs, local_only)


def _assert_slot(result: BashResult, expected: str, why: str) -> None:
    assert result.returncode == 0, _diagnostic(result)
    assert (
        result.stdout.strip() == expected
    ), f"expected discovery_compute_next_patch to return {expected}: {why}\n" + _diagnostic(result)


class TestPlansFolderIsNotASlotSource:
    def test_marker_naming_the_candidate_leaves_it_free(self, tmp_path):
        sandbox = _Sandbox(tmp_path)
        sandbox.add_marker(0, "v0.0.1")

        _assert_slot(
            sandbox.compute_next_patch(),
            "v0.0.1",
            "tasks/queues/plans/ is not a slot source, so a marker there naming v0.0.1 leaves it free",
        )


class TestStartingVersionFromReleaseState:
    def test_git_tree_without_a_matching_tag_starts_after_last_released(self, tmp_path):
        sandbox = _Sandbox(tmp_path, last_released="v3.5.0")
        sandbox.add_untagged_dev_tree()

        _assert_slot(
            sandbox.compute_next_patch(),
            "v3.5.1",
            "the dev tree holds no ai_v* tag, so the last released version is "
            "release-state.md's v3.5.0 and the next patch is v3.5.1 -- v0.0.1 "
            "means the resolver ignored the state file",
        )


class TestStartingVersionCountsAnUnpushedRelease:
    @pytest.mark.parametrize("push_to_remote", ["true", "false"])
    def test_unpushed_local_release_tag_is_the_starting_version(self, tmp_path, push_to_remote):
        sandbox = _Sandbox(tmp_path, last_released="v1.2.0")
        sandbox.add_dev_tree_with_unpushed_release_tag(push_to_remote)

        _assert_slot(
            sandbox.compute_next_patch(),
            "v1.3.1",
            "local ai_main carries ai_v1.3.0, which never reached origin, so the last release is v1.3.0 -- "
            "v1.2.1 means the remote-tracking floor hid the local release",
        )


class TestNextPatchIsTheSameHoweverTheLibraryIsLoaded:
    @pytest.mark.parametrize(
        "libs",
        [_FULL_LOAD, _GUARDS_FIRST_LOAD, _STANDALONE_LOAD],
        ids=["through-discovery-sh", "guards-then-steps", "steps-alone"],
    )
    def test_candidate_whose_release_tag_exists_is_skipped(self, tmp_path, libs):
        sandbox = _Sandbox(tmp_path, last_released="v1.0.0")
        sandbox.add_dev_tree_with_unmerged_release_tag()

        result = sandbox.compute_next_patch(libs)

        _assert_slot(
            result,
            "v1.0.2",
            "ai_v1.0.1 exists in the dev tree, so v1.0.1 is taken -- v1.0.1 means "
            "the release-tag check did not run for this load order",
        )
        assert result.stderr == "", "the next-patch computation must write nothing to stderr\n" + _diagnostic(result)

    def test_a_linked_worktree_dev_tree_skips_a_tagged_candidate(self, tmp_path):
        sandbox = _Sandbox(tmp_path, last_released="v1.0.0")
        sandbox.add_linked_worktree_with_unmerged_release_tag()

        result = sandbox.compute_next_patch()

        _assert_slot(
            result,
            "v1.0.2",
            "the dev tree is a linked worktree of a repository holding ai_v1.0.1, so v1.0.1 is taken -- v1.0.1 "
            "means the tag check did not recognise a .git file as a repository",
        )
        assert result.stderr == "", _diagnostic(result)

    def test_absent_dev_tree_answers_as_the_discovery_sh_load_does(self, tmp_path):
        sandbox = _Sandbox(tmp_path, last_released="v1.0.0")
        sandbox.add_absent_dev_tree()

        through_discovery = sandbox.compute_next_patch(_FULL_LOAD)
        standalone = sandbox.compute_next_patch(_STANDALONE_LOAD)

        _assert_slot(through_discovery, "v1.0.1", "no dev tree holds a tag, so the first candidate is free")
        _assert_slot(standalone, "v1.0.1", "the standalone load must answer as the discovery.sh load does")
        assert standalone.stderr == "", _diagnostic(standalone)

    def test_undefined_tag_check_refuses_instead_of_answering(self, tmp_path):
        sandbox = _Sandbox(tmp_path, last_released="v1.0.0")
        sandbox.add_dev_tree_with_unmerged_release_tag()

        result = sandbox.run(
            f"unset -f _disc_git_tag_exists\ndiscovery_compute_next_patch '{_PROJECT}'\n",
            _STANDALONE_LOAD,
        )

        assert result.returncode != 0, "a missing tag check must fail the call\n" + _diagnostic(result)
        assert result.stdout.strip() == "", "no version may be answered without the tag check\n" + _diagnostic(result)
        assert "discovery.tag-check-undefined" in result.stderr, _diagnostic(result)
        assert "_disc_git_tag_exists" in result.stderr, _diagnostic(result)

    @pytest.mark.parametrize(
        "libs",
        [_FULL_LOAD, _GUARDS_FIRST_LOAD, _STANDALONE_LOAD],
        ids=["through-discovery-sh", "guards-then-steps", "steps-alone"],
    )
    def test_invalid_remote_name_writes_one_diagnostic_line(self, tmp_path, libs):
        sandbox = _Sandbox(tmp_path, last_released="v1.0.0")
        sandbox.add_dev_tree_with_unmerged_release_tag(git_remote_name="bad name!")

        result = sandbox.compute_next_patch(libs, local_only=False)

        _assert_slot(
            result,
            "v1.0.2",
            "ai_v1.0.1 exists in the dev tree and an invalid remote answers 'not found' for ai_v1.0.2",
        )
        assert "command not found" not in result.stderr, _diagnostic(result)
        lines = result.stderr.splitlines()
        assert len(lines) == 1, "expected exactly one invalid-remote diagnostic line\n" + _diagnostic(result)
        assert re.fullmatch(
            r"\[\S+\] discovery: discovery: \[project\] git_remote_name for project "
            rf"'{_PROJECT}' is not a valid git remote name; skipped the remote check for tag ai_v1\.0\.2 .*",
            lines[0],
        ), ("the invalid-remote line must match the one discovery.sh's log shim writes\n" + _diagnostic(result))
