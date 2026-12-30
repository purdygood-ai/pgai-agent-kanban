"""
release_lane.py
===============
A project with an open RC and the repository its release works in, for the
tests of the release stages in ``scripts/lib/cm/release_*.sh``. A stage is
sourced and run in one bash process, with the libraries, the globals and the
EXIT trap that ``scripts/cm/release.sh`` gives it.

    from tests.fixtures.release_lane import ReleaseLane
    from tests.fixtures.release_lane import lane as lane  # the fixture

    def test_the_rc_is_squashed(lane: ReleaseLane):
        assert lane.run("cm_release_squash_to_main").returncode == 0

The project is "demo", the version v1.1.0, the main branch ``ai_main`` and
the RC branch ``ai_rc/v1.1.0``. Fixture ``lane`` is the lane before its
squash; fixture ``squashed`` (import ``lane`` too, it builds on it) is the
lane with the release commit on main and no tag. A lane built for the ship
policy, with a TESTER report, is ship_policy_sandbox.py.
"""

from __future__ import annotations

import dataclasses
import pathlib

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import InboxEntry, list_open
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

_VERSION = "v1.1.0"
_TAG = f"ai_{_VERSION}"
_RC_BRANCH = f"ai_rc/{_VERSION}"
_LIBS = (
    "error_contract pp_run_ops config_loader project_paths cm_release_hooks "
    "cm/release_preflight cm/release_squash cm/release_finalize"
)


@dataclasses.dataclass(frozen=True)
class ReleaseLane:
    """A registered project "demo" with an open RC, and the repository its release works in."""

    base: pathlib.Path
    root: pathlib.Path
    repo: ThrowawayRepo

    @property
    def project(self) -> pathlib.Path:
        return self.root / "projects" / "demo"

    @property
    def halt_file(self) -> pathlib.Path:
        return self.project / "HALT"

    def inbox(self) -> list[InboxEntry]:
        return list_open(OpsContext(self.root), "demo")

    def tag_commit(self) -> str:
        """The commit the release tag names, or "" when there is no tag."""
        return self.repo.git("for-each-ref", "--format=%(objectname)", f"refs/tags/{_TAG}")

    def run(self, script: str, *, push: bool = False, **variables: str) -> BashResult:
        """Run bash with the release's libraries, globals and EXIT trap in place, as release.sh sets them."""
        env = build_scrubbed_env(
            home_dir=self.base,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.base / "temp"),
                "PROJECT_NAME": "demo",
                "ACTIVE_RC": _VERSION,
                "REPO_ROOT": str(self.repo.tree),
                "MAIN_BRANCH": "ai_main",
                "RC_BRANCH": _RC_BRANCH,
                "PROJECT_HOOKS_DIR": str(self.project / "hooks"),
                "PROJECT_HALT_FILE": str(self.halt_file),
                "RELEASE_STATE": str(self.project / "release-state.md"),
                "_CM_PROJECT_ROOT": str(self.project),
                "_CM_PUSH_TO_REMOTE": "true" if push else "false",
                **variables,
            },
        )
        setup = (
            f"for lib in {_LIBS}; do source scripts/lib/$lib.sh; done; set -euo pipefail\n"
            'git_step() { shift; "$@"; }\ntrap cm_release_cleanup_on_exit EXIT\n'
        )
        return run_bash(self.base, setup + script, base_env=env)


@pytest.fixture
def lane(tmp_path: pathlib.Path, two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo) -> ReleaseLane:
    """The lane with one commit on the RC branch and main not moved yet."""
    project = add_registered_project(two_project_root, "demo")
    cfg = project / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace(
            "dev_tree_path = /dev/null", f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_"
        ),
        encoding="utf-8",
    )
    throwaway_repo.git("checkout", "-q", "-b", _RC_BRANCH)
    throwaway_repo.commit("feature.txt", "feature\n", "a feature")
    throwaway_repo.git("checkout", "-q", "ai_main")
    return ReleaseLane(tmp_path, two_project_root, throwaway_repo)


@dataclasses.dataclass(frozen=True)
class Squashed:
    """A lane whose main already holds the release commit; *before* is main as the release found it."""

    lane: ReleaseLane
    before: str
    release: str

    def finalize(
        self, *, pre_tag: str = ":", resolve: str = ":", post_tag: str = "exit 9", stubs: str = "", push: bool = False
    ) -> BashResult:
        """Run the stage with hook steps that print whether the tag exists, then run the given bash.

        The post-tag step ends the run by default: what follows it belongs to release_close.sh.
        """
        script = f"""
saw() {{ git -C "$REPO_ROOT" rev-parse -q --verify "refs/tags/{_TAG}" >/dev/null && echo "$1 tagged" || echo "$1 untagged"; }}
pre_tag() {{ saw pre-tag; {pre_tag}; }}
post_tag() {{ if [[ "${{1:-}}" == resolve ]]; then saw resolve; {resolve}; else saw post-tag; {post_tag}; fi; }}
{stubs}
cm_release_finalize pre_tag post_tag"""
        return self.lane.run(script, push=push, MAIN_SHA=self.before, _CLEAN_RELEASE_VERSION=_VERSION)

    def main(self) -> str:
        return self.lane.repo.git("rev-parse", "ai_main")


@pytest.fixture
def squashed(lane: ReleaseLane) -> Squashed:
    """The lane with the RC squashed into main as its release commit, and no tag yet."""
    before = lane.repo.git("rev-parse", "ai_main")
    lane.repo.git("merge", "-q", "--squash", _RC_BRANCH)
    return Squashed(lane, before, lane.repo.commit("VERSION", f"{_VERSION}\n", f"Release {_VERSION}"))
