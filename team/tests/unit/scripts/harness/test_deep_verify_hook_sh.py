"""Tests of scripts/harness/deep-verify-hook.sh, with stand-ins for the setup matrix, the image lane and the engines."""

from __future__ import annotations

import dataclasses
import pathlib
import shlex

import pytest

from pgai_agent_kanban.deep_verify.hook_result import classify_hook_run
from tests.fixtures.deep_verify_lane_output import (
    ALL_PAIRS_BUILT_OUTPUT,
    BUILD_TEST_FAILURE_WITHOUT_STEP_OUTPUT,
    ENGINE_UNAVAILABLE_OTHER_TESTS_PASSED_OUTPUT,
)
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

MATRIX = "setup-matrix"
LANE = "image-lane"
AUTHORIZED = {"PGAI_CONTAINER_TIER": "1"}


@dataclasses.dataclass(frozen=True)
class Hook:
    """The real hook, its matrix and its lane replaced by the stand-ins its two command variables name."""

    tmp_path: pathlib.Path
    root: pathlib.Path
    shims: RecordingShims

    def lane_prints(self, output: str) -> None:
        self.shims.add(LANE, stdout=output)

    @property
    def started(self) -> list[str]:
        """The matrix, the lane and the engines the hook called, in order."""
        return [name for name, _ in self.shims.calls]

    def run(self, *args: str, env: dict[str, str]) -> BashResult:
        base = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "PGAI_DEEP_VERIFY_LOG_DIR": str(self.tmp_path / "run-logs"),
                "PGAI_DEEP_VERIFY_SETUP_MATRIX_CMD": str(self.shims.bin_dir / MATRIX),
                "PGAI_DEEP_VERIFY_COLD_LANE_CMD": str(self.shims.bin_dir / LANE),
                **env,
            },
        )
        return run_bash(
            self.tmp_path, shlex.join(["bash", "scripts/harness/deep-verify-hook.sh", *args]), base_env=base
        )


def _verdict(done: BashResult) -> str:
    """The verdict deep-verify.sh records for this run of the hook."""
    return classify_hook_run(exit_code=done.returncode, timed_out=False, output=done.stdout).verdict


@pytest.fixture
def hook(tmp_path, two_project_root, recording_shims) -> Hook:
    for name in (MATRIX, "docker", "podman"):
        recording_shims.add(name)
    found = Hook(tmp_path, two_project_root, recording_shims)
    found.lane_prints(ALL_PAIRS_BUILT_OUTPUT)
    return found


@pytest.mark.rule("TEST-26")
def test_an_authorized_run_starts_the_matrix_and_then_the_image_lane(hook):
    done = hook.run("--image", "all", env=AUTHORIZED)
    assert hook.started == [MATRIX, LANE]
    assert _verdict(done) == "passed", done.stdout + done.stderr


@pytest.mark.rule("TEST-26")
def test_a_run_without_authorization_starts_the_matrix_alone_and_is_partial(hook):
    done = hook.run("--image", "all", env={})
    assert hook.started == [MATRIX]
    assert (done.returncode, _verdict(done)) == (0, "partial")


@pytest.mark.rule("TEST-26")
@pytest.mark.parametrize(
    ("option", "started"),
    [
        pytest.param(["--cell", "plain"], [(MATRIX, ["--deep-verify", "--cell", "plain"]), LANE], id="one-cell"),
        pytest.param(["--no-matrix"], [LANE], id="no-matrix"),
    ],
)
def test_a_run_that_leaves_cells_of_the_matrix_out_is_partial(hook, option, started):
    done = hook.run(*option, "--image", "all", env=AUTHORIZED)
    assert [LANE if name == LANE else (name, args) for name, args in hook.shims.calls] == started
    assert _verdict(done) == "partial", done.stdout + done.stderr


@pytest.mark.rule("TEST-26")
def test_an_image_neither_declared_nor_in_the_docker_folder_is_refused_before_the_lane(hook):
    done = hook.run("--image", "no-such-flavor", env=AUTHORIZED)
    assert done.returncode == 3
    assert "no-such-flavor" in done.stderr
    assert hook.started == [MATRIX]


@pytest.mark.rule("PROJ-12")
def test_a_run_whose_engine_did_not_answer_is_partial_and_not_passed(hook):
    hook.lane_prints(ENGINE_UNAVAILABLE_OTHER_TESTS_PASSED_OUTPUT)
    done = hook.run("--image", "all", env=AUTHORIZED)
    assert LANE in hook.started
    assert _verdict(done) == "partial", done.stdout + done.stderr


@pytest.mark.rule("PROJ-12")
@pytest.mark.parametrize(
    ("option", "env"),
    [pytest.param([], AUTHORIZED, id="variable"), pytest.param(["--operator-approved"], {}, id="option")],
)
def test_inside_an_agent_wake_no_authorization_starts_the_image_lane(hook, option, env):
    done = hook.run("--image", "all", *option, env={**env, "PGAI_AGENT_WAKE_ACTIVE": "1"})
    assert hook.started == [MATRIX]
    assert (done.returncode, _verdict(done)) == (0, "partial")
    assert done.stdout.count("SKIPPED") == 1


@pytest.mark.rule("PROJ-12")
def test_a_run_whose_lane_failed_on_one_flavor_is_failed(hook):
    hook.shims.add(LANE, stdout=BUILD_TEST_FAILURE_WITHOUT_STEP_OUTPUT, exit_code=1)
    done = hook.run("--image", "all", env=AUTHORIZED)
    assert LANE in hook.started
    assert (done.returncode, _verdict(done)) == (1, "failed"), done.stdout + done.stderr
