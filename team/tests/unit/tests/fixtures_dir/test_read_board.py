"""Tests of tests/fixtures/read_board.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.read_board import STRAY_BYTE_BUG, build_read_board, get_requests
from tests.fixtures.served_root import serve, shared_app

pytestmark = pytest.mark.rule("TEST-29")


def test_the_board_names_the_dev_tree_and_holds_a_bug_that_is_not_utf_8(tmp_path: pathlib.Path):
    root = build_read_board(tmp_path, tmp_path / "repo")

    project = root / "projects/project-a"
    assert str(tmp_path / "repo") in (project / "project.cfg").read_text(encoding="utf-8")
    assert b"\xff" in (project / "bugs" / f"{STRAY_BYTE_BUG}.md").read_bytes()
    assert not (root / "scripts").exists()


def test_every_get_route_has_a_request_with_no_name_left_open(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    requests = get_requests(serve(tmp_path, monkeypatch))

    routes = [route for route, methods in shared_app().openapi()["paths"].items() if "get" in methods]
    assert len(requests) >= len(routes)
    assert {route for route in routes if "{" not in route} <= {url for url, _ in requests}
    assert [url for url, _ in requests if "{" in url] == []
