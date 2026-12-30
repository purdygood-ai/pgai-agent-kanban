"""Tests of team/scripts/lib/container_tier.sh: who may run the container tier, and what a skipped call leaves."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.fake_container_engine import FakeEngine, install_fake_crontab
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

#: The harnesses of the tier, each asked for a container build.
HARNESSES = {
    "cold-build": ["scripts/run-cold-build-tests.sh", "--image", "all"],
    "host-matrix": ["scripts/run-three-host-matrix.sh", "--image", "all"],
    "deep-verify-image-part": ["scripts/harness/deep-verify-hook.sh", "--no-matrix", "--image", "all"],
}

#: The container commands an operator types.
OPERATOR_COMMANDS = {
    "container-build": ["scripts/container-build.sh", "--all"],
    "container-up": ["scripts/container-up.sh"],
    "container-down": ["scripts/container-down.sh"],
    "docker-build": ["../docker/build.sh", "debian"],
}


@pytest.fixture
def engine(tmp_path: pathlib.Path) -> FakeEngine:
    engine = FakeEngine(tmp_path / "engine", scenario={"images": ["pgai-kanban:latest"]})
    install_fake_crontab(engine.bin_dir, None)
    return engine


@pytest.fixture
def run(tmp_path, two_project_root, engine):
    """Run bash text against the fixture root, with the fake engine on PATH and *env* exported."""

    def run(script: str, **env: str) -> BashResult:
        base = build_scrubbed_env(
            home_dir=tmp_path,
            extra_path_dirs=[engine.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
                **env,
            },
        )
        return run_bash(tmp_path, script, base_env=base)

    return run


def _gated(gate: str, *args: str) -> str:
    """A script behind *gate* that prints ``ran`` when the gate lets it through."""
    return f"""
        set -euo pipefail
        source scripts/lib/container_tier.sh
        set -- {shlex.join(args)}
        container_tier_take_args "$@"
        {gate} scripts/run-cold-build-tests.sh "$@"
        echo ran
    """


def _files(root: pathlib.Path) -> dict[pathlib.Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _skipped_lines(result: BashResult) -> list[str]:
    return [line for line in (result.stdout + result.stderr).splitlines() if "SKIPPED" in line]


@pytest.mark.rule("PROJ-12")
@pytest.mark.parametrize(
    ("args", "env", "runs"),
    [
        ([], {"PGAI_CONTAINER_TIER": "1"}, True),
        (["--operator-approved"], {}, True),
        ([], {}, False),
        ([], {"PGAI_CONTAINER_TIER": "0"}, False),
        ([], {"PGAI_CONTAINER_TIER": "true"}, False),
    ],
    ids=["variable-1", "flag", "nothing", "variable-0", "variable-true"],
)
def test_a_harness_runs_only_when_the_operator_authorized_it(run, args, env, runs):
    result = run(_gated("container_tier_require_operator", *args), **env)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    if runs:
        assert lines == ["ran"]
    else:
        assert len(lines) == 1 and lines == _skipped_lines(result)


@pytest.mark.rule("PROJ-12")
@pytest.mark.parametrize("name", HARNESSES)
def test_an_authorized_harness_inside_an_agent_wake_is_skipped_and_records_no_verdict(
    run, two_project_root, engine, name
):
    before = _files(two_project_root)

    result = run(
        shlex.join(["bash", *HARNESSES[name], "--operator-approved"]),
        PGAI_CONTAINER_TIER="1",
        PGAI_AGENT_WAKE_ACTIVE="1",
    )

    assert result.returncode == 0, result.stderr
    assert len(_skipped_lines(result)) == 1
    assert engine.calls() == []
    after = _files(two_project_root)
    after.pop(two_project_root / "logs" / "docker-use.log", None)  # the log of engine use, not a verdict
    assert after == before


@pytest.mark.rule("PROJ-12")
def test_a_command_the_operator_types_needs_no_authorization(run):
    result = run(_gated("container_tier_require_outside_wake"))

    assert (result.returncode, result.stdout) == (0, "ran\n")


@pytest.mark.rule("PROJ-12", "PROJ-15")
@pytest.mark.parametrize("name", OPERATOR_COMMANDS)
def test_an_operator_command_inside_an_agent_wake_prints_one_skipped_line(run, engine, name):
    result = run(shlex.join(["bash", *OPERATOR_COMMANDS[name]]), PGAI_AGENT_WAKE_ACTIVE="1")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == _skipped_lines(result) and len(_skipped_lines(result)) == 1
    assert engine.calls() == []


@pytest.mark.rule("PROJ-12")
def test_the_scrub_the_wake_applies_keeps_an_exported_authorization_from_its_children(run):
    result = run(
        "source scripts/lib/container_tier.sh; container_tier_scrub_env; "
        "bash -c 'echo \"${PGAI_CONTAINER_TIER-not set}\"'",
        PGAI_CONTAINER_TIER="1",
    )

    assert (result.returncode, result.stdout) == (0, "not set\n")
