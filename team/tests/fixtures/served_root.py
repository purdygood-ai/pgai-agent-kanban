"""The operator API served in this process on a kanban root of the test: one app for all tests, a root per call."""

from __future__ import annotations

import functools
import pathlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pgai_agent_kanban.api.app import create_app
from pgai_agent_kanban.api.config import ApiConfig


@functools.cache
def shared_app() -> FastAPI:
    """The one app these tests ask, built once; :func:`serve` gives it the root it answers for."""
    return create_app(ApiConfig())


def answer_for(root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every client of the shared app get *root*'s answers, in the environment a server started on it has."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(root / "temp"))
    monkeypatch.setattr(shared_app().state, "api_cfg", ApiConfig(kanban_root=root))


def serve(root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A client of a server on *root*, whose environment names that root as a started server's does."""
    answer_for(root, monkeypatch)
    return TestClient(shared_app())
