"""Tests of tests/fixtures/served_root.py."""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.fixtures.served_root import answer_for, serve
from tests.fixtures.two_project import build_two_project_root

pytestmark = pytest.mark.rule("TEST-29")


def test_a_client_answers_for_the_root_given_last(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    first, second = (build_two_project_root(tmp_path, name) for name in ("first", "second"))
    (second / "projects/project-a/HALT").touch()

    client = serve(first, monkeypatch)
    assert client.get("/projects/project-a").json()["halt"] is False
    answer_for(second, monkeypatch)
    assert client.get("/projects/project-a").json()["halt"] is True


def test_the_environment_names_the_served_root_and_a_temp_root_inside_it(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    serve(tmp_path, monkeypatch)

    names = ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT", "PGAI_AGENT_KANBAN_TEMP_DIR")
    assert [os.environ[name] for name in names] == [str(tmp_path), str(tmp_path), str(tmp_path / "temp")]
