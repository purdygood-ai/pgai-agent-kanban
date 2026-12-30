"""Tests of scripts/run-cold-build-tests.sh: who may run it, and how a run ends when images could not be built."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

# What a stand-in engine answers: the exit status of the last command is the engine's.
EVERYTHING_WORKS = "true"
ENGINE_STOPPED = "echo 'Cannot connect to the daemon. Is it running?' >&2; false"
ROCKY9_BUILD_FAILS = '[[ "$1" != build || "$*" != *rocky9* ]]'
ROCKY9_BASE_UNREACHABLE = '[[ "$1" != pull || "$2" != *rockylinux* ]]'


def _run_lane(
    tmp_path: pathlib.Path, root: pathlib.Path, bin_dir: pathlib.Path, images: str, extra_env: dict[str, str]
) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            # Of the lane's tests, only the one that builds each selected flavor.
            "PYTEST_ADDOPTS": "-k test_image_builds_without_error",
            **extra_env,
        },
    )
    return run_bash(tmp_path, f"bash scripts/run-cold-build-tests.sh --image {images}", base_env=env)


@pytest.mark.rule("PROJ-12")
@pytest.mark.parametrize(
    ("engine", "images", "status", "closing"),
    [
        pytest.param(EVERYTHING_WORKS, "rocky9", 0, "PASSED", id="every-flavor-built"),
        pytest.param(ENGINE_STOPPED, "rocky9", 0, "pairs skipped", id="engine-stopped"),
        pytest.param(ROCKY9_BUILD_FAILS, "rocky9", 1, "", id="build-fails"),
        # rocky9 under both stand-in engines: two pairs skipped.
        pytest.param(ROCKY9_BASE_UNREACHABLE, "debian,rocky9", 0, "PARTIAL: 2 ", id="one-base-image-unreachable"),
    ],
)
def test_a_run_ends_as_passed_only_when_every_selected_flavor_was_built(
    tmp_path, two_project_root, recording_shims, engine, images, status, closing
):
    stand_ins = [recording_shims.add(name, body=engine) for name in ("docker", "podman")]

    done = _run_lane(tmp_path, two_project_root, recording_shims.bin_dir, images, {"PGAI_CONTAINER_TIER": "1"})

    assert done.returncode == status, done.stdout + done.stderr
    assert all(stand_in.calls for stand_in in stand_ins)
    last = done.stdout.splitlines()[-1]
    assert ("PASSED" in last) is (closing == "PASSED")
    assert closing in last


@pytest.mark.rule("PROJ-12")
def test_a_run_nobody_authorized_prints_one_skipped_line_and_asks_no_engine(
    tmp_path, two_project_root, recording_shims
):
    for name in ("docker", "podman"):
        recording_shims.add(name)

    done = _run_lane(tmp_path, two_project_root, recording_shims.bin_dir, "rocky9", {})

    assert done.returncode == 0, done.stderr
    (line,) = done.stdout.splitlines()
    assert "SKIPPED" in line
    assert recording_shims.calls == []


@pytest.mark.rule("PROJ-12")
def test_a_run_inside_an_agent_wake_is_skipped_whatever_authorization_it_inherited(
    tmp_path, two_project_root, recording_shims
):
    for name in ("docker", "podman"):
        recording_shims.add(name)
    inherited = {"PGAI_CONTAINER_TIER": "1", "PGAI_AGENT_WAKE_ACTIVE": "1"}

    done = _run_lane(tmp_path, two_project_root, recording_shims.bin_dir, "rocky9", inherited)

    assert done.returncode == 0, done.stderr
    (line,) = done.stdout.splitlines()
    assert "SKIPPED" in line
    assert recording_shims.calls == []
