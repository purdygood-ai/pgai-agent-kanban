"""Tests of team/scripts/lib/container_image_ensure.sh: the image a container command is about to start."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.container_host import Host
from tests.fixtures.fake_container_engine import FakeEngine


@pytest.fixture
def host(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> Host:
    host = Host(tmp_path, two_project_root, FakeEngine(tmp_path / "engine"))
    host.home.mkdir()
    host.set_engine(images=[])
    return host


def _contracts(stderr: str) -> list[tuple[str, str]]:
    """Each refusal on *stderr* as (error key, remedy), in order."""
    keys = [line.split(":", 1)[1].strip() for line in stderr.splitlines() if line.startswith("error:")]
    remedies = [line.split(":", 1)[1].strip() for line in stderr.splitlines() if line.startswith("remedy:")]
    return list(zip(keys, remedies, strict=True))


@pytest.mark.rule("PROJ-11")
def test_a_build_with_no_checkout_configured_is_refused_with_a_remedy_naming_one(host):
    result = host.up("--build")

    contracts = _contracts(result.stderr)
    assert result.returncode == 1, result.stderr
    assert [key for key, _ in contracts] == ["container_build.no_checkout", "container_up.build_failed"]
    assert all("--dev-tree" in shlex.split(remedy) for _, remedy in contracts), result.stderr
    assert host.runs() == []


@pytest.mark.rule("PROJ-11")
def test_a_failed_build_from_a_configured_checkout_is_refused_with_the_build_as_its_remedy(host, recording_shims):
    checkout = host.tmp_path / "checkout"
    recording_shims.add("build.sh", at=checkout / "docker" / "build.sh", exit_code=1)
    host.env["PGAI_DEV_TREE_PATH"] = str(checkout)

    result = host.up("--build")

    key, remedy = _contracts(result.stderr)[-1]  # container-build.sh's own refusal of the flavor comes first
    builder, *args = shlex.split(remedy)
    assert (result.returncode, key) == (1, "container_up.build_failed"), result.stderr
    assert (pathlib.Path(builder).name, args) == ("container-build.sh", ["debian", "--latest", "debian"])
    assert host.runs() == []
