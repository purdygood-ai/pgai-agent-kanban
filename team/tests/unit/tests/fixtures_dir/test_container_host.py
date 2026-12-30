"""Tests of tests/fixtures/container_host.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.container_host import Host
from tests.fixtures.fake_container_engine import FakeEngine, scheduler_process

pytestmark = pytest.mark.rule("TEST-29")


@pytest.fixture
def host(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> Host:
    host = Host(tmp_path, two_project_root, FakeEngine(tmp_path / "engine"))
    host.home.mkdir()
    return host


def test_the_engine_has_the_default_image_unless_told_otherwise(host):
    host.set_engine()
    assert host.engine.scenario()["images"] == ["pgai-kanban:latest"]
    host.set_engine(images=["pgai-kanban:mine"])
    assert host.engine.scenario()["images"] == ["pgai-kanban:mine"]


def test_only_a_scheduler_process_of_the_own_container_is_counted(host):
    host.set_engine(containers=host.own_container())
    assert host.schedulers() == []
    host.set_engine(containers=host.own_container(processes=[scheduler_process(40, host.root)]))
    assert [process["pid"] for process in host.schedulers()] == [40]


def test_the_start_runs_on_the_fake_engine_for_the_hosts_own_root(host):
    host.set_engine()

    result = host.up()

    assert result.returncode == 0, result.stderr
    (run,) = host.runs()
    assert f"PGAI_AGENT_KANBAN_ROOT_PATH={host.root}" in run
