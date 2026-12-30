"""Tests of scripts/run-three-host-matrix.sh: who may run it, and how a run ends when a host could not be built."""

from __future__ import annotations

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

FLAVORS = ("debian", "rocky9")

# What a stand-in engine answers: the exit status of the last command is the engine's.
EVERYTHING_WORKS = "true"
ENGINE_STOPPED = "echo 'Cannot connect to the daemon. Is it running?' >&2; false"
ROCKY9_BUILD_FAILS = '[[ "$1" != build || "$*" != *rocky9* ]]'


@pytest.fixture
def matrix(tmp_path, two_project_root, recording_shims, throwaway_repo):
    """Run the matrix over a small tree of the test's own, whose two suite runners are shims."""
    tree = throwaway_repo.tree
    for suite in ("unit", "integration"):
        script = f"run-{suite}-tests.sh"
        (tree / "team/scripts").mkdir(parents=True, exist_ok=True)
        recording_shims.add(script, at=tree / "team/scripts" / script)
    for flavor in FLAVORS:
        (tree / "docker" / flavor).mkdir(parents=True)
        (tree / "docker" / flavor / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    pins = "CLAUDE_CODE_VERSION=1.0.0\nCODEX_VERSION=1.0.0\n"
    (tree / "docker/cli-versions.env").write_text(pins, encoding="utf-8")

    def run(args: str, engine: str, extra_env: dict[str, str]) -> BashResult:
        for name in ("docker", "podman"):
            recording_shims.add(name, body=engine)
        env = build_scrubbed_env(
            home_dir=tmp_path,
            extra_path_dirs=[recording_shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
                "PGAI_DEV_TREE_PATH": str(tree),
                **extra_env,
            },
        )
        return run_bash(tmp_path, f"bash scripts/run-three-host-matrix.sh {args}", base_env=env)

    return run


@pytest.mark.rule("PROJ-12")
def test_a_run_nobody_authorized_prints_one_skipped_line_and_starts_nothing(matrix, recording_shims):
    done = matrix("--image rocky9", EVERYTHING_WORKS, {})

    assert done.returncode == 0, done.stderr
    (line,) = done.stdout.splitlines()
    assert "SKIPPED" in line
    assert recording_shims.calls == []


@pytest.mark.rule("PROJ-12")
@pytest.mark.parametrize(
    ("engine", "passed"),
    [
        pytest.param(EVERYTHING_WORKS, {"debian", "rocky9"}, id="every-flavor-built"),
        pytest.param(ENGINE_STOPPED, set(), id="engine-stopped"),
        pytest.param(ROCKY9_BUILD_FAILS, {"debian"}, id="one-flavor-cannot-be-built"),
    ],
)
def test_an_authorized_run_ends_as_passed_only_when_every_flavor_ran(matrix, recording_shims, engine, passed):
    done = matrix("--host gitless --image debian,rocky9", engine, {"PGAI_CONTAINER_TIER": "1"})

    assert recording_shims.calls, done.stdout + done.stderr
    blocks = done.stdout.split("--- host: ")[1:]
    verdicts = {block.split(" ", 1)[0].partition("@")[2]: "verdict:  passed" in block for block in blocks}
    assert verdicts == {flavor: flavor in passed for flavor in FLAVORS}, done.stdout + done.stderr
    assert (done.returncode == 0) is (passed == set(FLAVORS))
