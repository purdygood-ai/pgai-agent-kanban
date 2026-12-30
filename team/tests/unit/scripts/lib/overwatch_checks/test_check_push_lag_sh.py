"""Tests of team/scripts/lib/overwatch-checks/check-push-lag.sh: what the scheduled check pushes, and when."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("REL-11")

PROJECT = "project-a"
MAIN = "ai_main"
NETWORK_VERBS = {"fetch", "ls-remote", "pull", "push"}


class Lane:
    """project-a over the test's repository, the check run against it, and what the check left."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path, repo: ThrowawayRepo, git: Shim) -> None:
        self.repo = repo
        self.git = git
        self._tmp_path = tmp_path
        self._root = root
        self._project = root / "projects" / PROJECT
        self.configure("push_to_remote = true")

    def configure(self, *lines: str) -> None:
        config = ["[project]", f"dev_tree_path = {self.repo.tree}", "branch_prefix = ai_", *lines]
        (self._project / "project.cfg").write_text("\n".join(config) + "\n", encoding="utf-8")

    def write_release_state(self, active_rc: str, more: str = "") -> None:
        text = f"# Release State\n\n## Active RC\n{active_rc}\n\n## Last Released\nnone\n{more}"
        (self._project / "release-state.md").write_text(text, encoding="utf-8")

    def check(self) -> str:
        """Run the check once; its stderr."""
        env = build_scrubbed_env(
            home_dir=self._tmp_path,
            extra_path_dirs=[self.git.path.parent],
            extra_env={
                "KANBAN_ROOT": str(self._root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self._root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self._tmp_path / "temp"),
                "OVERWATCH_PROJECT": PROJECT,
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )
        result = run_bash(self._tmp_path, "bash scripts/lib/overwatch-checks/check-push-lag.sh", base_env=env)
        assert result.returncode == 0, result.stderr
        return result.stderr

    def network_calls(self) -> list[list[str]]:
        return [call for call in self.git.calls if NETWORK_VERBS & set(call)]

    def logged(self) -> list[tuple[str, str]]:
        """The (action, target) of each row of the action log."""
        rows = (self._project / "overwatch" / "actions.log").read_text(encoding="utf-8").splitlines()
        return [(fields[3], fields[2]) for fields in (row.split("\t") for row in rows)]

    def remote_refs(self, kind: str) -> set[str]:
        """The short names of the remote's branches (kind ``heads``) or tags (kind ``tags``)."""
        listing = self.repo.remote_git("for-each-ref", "--format=%(refname:lstrip=2)", f"refs/{kind}")
        return set(listing.splitlines())


@pytest.fixture
def lane(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
) -> Lane:
    """A project that pushes and has no RC open; its git calls are recorded."""
    return Lane(tmp_path, two_project_root, throwaway_repo, recording_shims.add("git", passthrough=True))


def test_main_and_each_missing_release_tag_reach_the_remote(lane):
    lane.repo.git("tag", "ai_v1.0.0")
    released = lane.repo.commit("release.txt", "released\n")
    lane.repo.git("tag", "ai_v1.1.0")

    lane.check()

    assert lane.repo.remote_git("rev-parse", MAIN) == released
    assert lane.remote_refs("tags") == {"ai_v1.0.0", "ai_v1.1.0"}


@pytest.mark.parametrize(
    ("setting", "refused"),
    [pytest.param((), False, id="absent"), pytest.param(("push_to_remote = True",), True, id="another-letter-case")],
)
def test_with_push_to_remote_absent_or_not_exactly_true_no_remote_is_contacted(lane, setting, refused):
    # What each spelling of the setting reads as is proven in test_push_decision_sh.py.
    lane.configure(*setting)
    lane.repo.commit("release.txt", "released\n")
    lane.repo.git("tag", "ai_v1.0.0")

    stderr = lane.check()

    assert lane.network_calls() == []
    assert [action for action, _ in lane.logged()] == ["staged-by-design"]
    assert ("push_decision.push_to_remote.not_a_boolean" in stderr) is refused


def test_the_rc_branch_a_release_left_on_the_remote_is_not_deleted(lane):
    branch = "ai_rc/v1.0.0"
    lane.repo.git("branch", branch)
    lane.repo.git("push", "-q", "origin", branch)
    released = lane.repo.commit("release.txt", "released\n")
    lane.repo.git("tag", "ai_v1.0.0")
    lane.write_release_state(
        "none",
        "\n## Push Lag Event\nTimestamp: 2026-01-15T12:00:00Z\nVersion: v1.0.0\nRemote: origin\n"
        f"Not On Remote:\n  - {branch} (still on origin; deletion failed)\n",
    )

    lane.check()

    assert lane.repo.remote_git("rev-parse", MAIN) == released
    assert lane.remote_refs("heads") == {MAIN, branch}
    assert lane.repo.git("branch", "--list", "--format=%(refname:short)", branch) == branch


@pytest.mark.parametrize(
    ("active_rc", "tip_tagged", "held"),
    [
        pytest.param("v1.1.0", False, True, id="open-rc-untagged-tip"),
        pytest.param("v1.1.0", True, False, id="open-rc-tagged-tip"),
        pytest.param("none", False, False, id="no-rc-untagged-tip"),
    ],
)
def test_main_is_held_only_while_an_rc_is_open_and_its_tip_has_no_release_tag(lane, active_rc, tip_tagged, held):
    lane.write_release_state(active_rc)
    before = lane.repo.git("rev-parse", MAIN)
    lane.repo.git("tag", "ai_v1.0.0")
    tip = lane.repo.commit("release.txt", "released\n")
    if tip_tagged:
        lane.repo.git("tag", "ai_v1.1.0")

    lane.check()

    assert lane.repo.remote_git("rev-parse", MAIN) == (before if held else tip)
    assert (("held-untagged-release", MAIN) in lane.logged()) is held
    assert "ai_v1.0.0" in lane.remote_refs("tags"), "a missing release tag is pushed whether main is held or not"


def test_an_unreachable_remote_is_reported_as_such_and_no_tag_counts_as_unpushed(lane, tmp_path):
    lane.repo.git("tag", "ai_v1.0.0")
    lane.repo.git("push", "-q", "origin", "ai_v1.0.0")
    lane.repo.commit("release.txt", "released\n")
    lane.repo.git("remote", "set-url", "origin", str(tmp_path / "gone.git"))

    lane.check()

    assert lane.logged() == [("remote-unreachable", "origin")]
    assert [call for call in lane.git.calls if "push" in call] == []
