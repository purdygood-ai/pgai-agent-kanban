"""Tests of team/scripts/container-build.sh: which flavors a run builds, under which tags, and how it ends."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.fake_container_engine import FakeEngine
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

REPO = pathlib.Path(__file__).resolve().parents[4]
DECLARED = ["alpha", "beta"]
UNDECLARED = "extra"


@pytest.fixture
def checkout(tmp_path: pathlib.Path) -> pathlib.Path:
    """A checkout of flavors of its own around the real build script: two declared, one not."""
    tree = tmp_path / "checkout"
    for flavor in (*DECLARED, UNDECLARED):
        (tree / "docker" / flavor).mkdir(parents=True)
        (tree / "docker" / flavor / "Dockerfile").write_text("FROM example.invalid/base:1\n", encoding="utf-8")
    (tree / "docker" / "cli-versions.env").write_text("CLAUDE_CODE_VERSION=1.0.0\nCODEX_VERSION=1.0.0\n")
    (tree / "docker" / "build.sh").symlink_to(REPO / "docker" / "build.sh")
    (tree / "team" / "config").mkdir(parents=True)
    (tree / "team" / "config" / "container-images.txt").write_text("\n".join(DECLARED) + "\n", encoding="utf-8")
    for name in ("scripts", "pgai_agent_kanban"):
        (tree / "team" / name).symlink_to(REPO / "team" / name)
    return tree


@pytest.fixture
def engine(tmp_path: pathlib.Path) -> FakeEngine:
    """An image store that holds the default tag, so no run sets it unasked."""
    return FakeEngine(tmp_path / "engine", scenario={"images": ["pgai-kanban:latest"]})


@pytest.fixture
def build(tmp_path, minimal_kanban_root, checkout, engine):
    def run(*args: str) -> BashResult:
        env = build_scrubbed_env(
            home_dir=tmp_path,
            extra_path_dirs=[engine.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(minimal_kanban_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            },
        )
        command = ["bash", "scripts/container-build.sh", *args, "--dev-tree", str(checkout)]
        return run_bash(tmp_path, shlex.join(command), base_env=env)

    return run


def _builds(engine: FakeEngine) -> dict[str, list[str]]:
    """The tags of each build the engine was asked for, by flavor, in build order."""
    found = {}
    for argv in engine.calls():
        if argv[0] == "build":
            flavor = pathlib.Path(argv[argv.index("-f") + 1]).parent.name
            assert flavor not in found, f"{flavor} was built twice"
            found[flavor] = [argv[i + 1] for i, word in enumerate(argv) if word == "-t"]
    return found


@pytest.mark.rule("PROJ-15")
def test_a_flavor_is_tagged_and_reported_once_under_its_own_name(build, engine):
    result = build("beta")

    assert result.returncode == 0, result.stderr
    assert _builds(engine) == {"beta": ["pgai-kanban:beta"]}
    reports = [line for line in (result.stdout + result.stderr).splitlines() if "pgai-kanban:beta" in line]
    assert reports and all(line.count("pgai-kanban:beta") == 1 for line in reports)


@pytest.mark.rule("PROJ-15")
@pytest.mark.parametrize(
    ("args", "flavors"),
    [(["--all"], DECLARED), (["--all", UNDECLARED], [*DECLARED, UNDECLARED]), ([UNDECLARED], [UNDECLARED])],
    ids=["all-is-every-declared-flavor", "all-and-an-undeclared-one-named", "an-undeclared-one-named"],
)
def test_an_undeclared_flavor_is_built_only_when_named(build, engine, args, flavors):
    result = build(*args)

    assert result.returncode == 0, result.stderr
    assert _builds(engine) == {flavor: [f"pgai-kanban:{flavor}"] for flavor in flavors}


@pytest.mark.rule("PROJ-15")
def test_latest_points_the_default_tag_at_the_flavor_it_names(build, engine):
    result = build("--all", "--latest", "beta")

    assert result.returncode == 0, result.stderr
    assert _builds(engine) == {flavor: [f"pgai-kanban:{flavor}"] for flavor in DECLARED}
    images = engine.scenario()["image_meta"]
    assert images["pgai-kanban:latest"]["id"] == images["pgai-kanban:beta"]["id"]


@pytest.mark.rule("PROJ-15")
def test_a_flavor_that_fails_does_not_stop_the_rest_and_fails_the_run(build, engine):
    engine.set_scenario({"images": ["pgai-kanban:latest"], "build_failures": ["alpha"]})

    result = build("--all")

    assert result.returncode != 0
    assert list(_builds(engine)) == DECLARED
    images = engine.scenario()["images"]
    assert "pgai-kanban:beta" in images and "pgai-kanban:alpha" not in images


@pytest.mark.rule("PROJ-15")
def test_the_user_and_group_ids_reach_every_build(build, engine):
    result = build("--all", "--uid", "2001", "--gid", "2002")

    assert result.returncode == 0, result.stderr
    calls = [argv for argv in engine.calls() if argv[0] == "build"]
    assert len(calls) == len(DECLARED)
    assert all({"KANBAN_UID=2001", "KANBAN_GID=2002"} <= set(argv) for argv in calls)


@pytest.mark.rule("PROJ-15")
def test_list_builds_nothing(build, engine):
    before = engine.scenario()

    result = build("--list")

    assert result.returncode == 0, result.stderr
    assert engine.scenario()["images"] == before["images"]
    assert set(engine.commands()) <= {"images"}


@pytest.mark.rule("PROJ-15")
def test_a_dry_run_starts_no_engine_command(build, engine):
    result = build("--all", "--latest", "beta", "--dry-run")

    assert result.returncode == 0, result.stderr
    assert engine.calls() == []
