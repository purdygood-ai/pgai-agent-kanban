"""Tests of the check that a request value used in a path is one plain name, before a route acts on it."""

from __future__ import annotations

import builtins
import functools
import io
import os
import pathlib
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pgai_agent_kanban.api.app import create_app
from pgai_agent_kanban.api.config import ApiConfig
from pgai_agent_kanban.api.validation import ComponentRefused, require_component
from tests.fixtures.route_cli_parity import forbid_subprocess
from tests.fixtures.two_project import PROJECT_A, PROJECT_B

#: The request values that name a folder, a file or a key prefix under the kanban root.
PATH_VALUES = (
    "project",
    "name",
    "key",
    "agent",
    "bug",
    "priority",
    "requirement",
    "restore",
    "release",
    "workflow_type",
)
#: A value for each other parameter a request needs before its path values are looked at.
OTHER_VALUES = {
    "project": PROJECT_A,
    "name": PROJECT_A,
    "key": "BUG-0001",
    "agent": "coder",
    "kind": "agent",
    "pane": "metrics",
    "symbol": "helper",
    "path": "tool.py",
    "until": "v1.0.0",
    "filename": "BUG-0001-a-bug.md",
    "content": "text",
    "id": "INBOX-1",
    "answer": "yes",
}
#: Fields that share a path value's name and are not one: the registry's integer priority.
NOT_PATH_VALUES = {
    ("/operations/create-project", "priority"),
    ("/operations/add-project", "priority"),
}
#: The two routes of a project's own page, which look the name up in the registry instead.
LOOKED_UP_ROUTES = ("/projects/{name}", "/projects/{name}/reliability")
#: What is sent in place of a plain name: in a query or a body, and in a URL path, which cannot carry a slash.
TRAVERSAL = f"../{PROJECT_B}"
GLOB = "project-*"


class Server:
    """The API on a fixture root; it records what a request read under *watched* and what it tried to start."""

    def __init__(self, client: TestClient, watched: pathlib.Path) -> None:
        self.client = client
        self.watched = watched
        self.read: list[str] = []
        self.started: list[str] = []

    def record(self, real: Callable) -> Callable:
        def recorded(target: object = ".", *args: object, **kwargs: object) -> object:
            if str(target).startswith(str(self.watched)):
                self.read.append(str(target))
            return real(target, *args, **kwargs)

        return recorded

    def ask(self, method: str, route: str, values: dict[str, object]) -> Any:
        """Send *values*, those the route holds in its path there and the others as query or body."""
        self.read.clear()
        rest = dict(values)
        for name in values:
            if f"{{{name}}}" in route:
                route = route.replace(f"{{{name}}}", quote(str(rest.pop(name)), safe=""))
        with forbid_subprocess() as self.started:
            if method == "get":
                return self.client.get(route, params=rest)
            return self.client.post(route, json=rest)

    def problem(self, answer: Any) -> str:
        """What kept *answer* from being a refusal made before anything was read or started; empty when it is one."""
        if answer.status_code == 422 and not self.read and not self.started:
            return ""
        return f"{answer.status_code}, read {self.read}, started {self.started}"


@functools.cache
def shared_app() -> FastAPI:
    """The one app these tests ask, built once; the fixture gives it the root it answers for."""
    return create_app(ApiConfig())


@pytest.fixture
def server(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Server]:
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    monkeypatch.setenv("KANBAN_ROOT", str(two_project_root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(tmp_path / "temp"))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)
    monkeypatch.setattr(shared_app().state, "api_cfg", ApiConfig(kanban_root=two_project_root))
    with TestClient(shared_app()) as client:
        made = Server(client, tmp_path)
        for module, name in (
            (builtins, "open"),
            (io, "open"),
            (os, "open"),
            (os, "listdir"),
            (os, "scandir"),
        ):
            monkeypatch.setattr(module, name, made.record(getattr(module, name)))
        yield made


def fields_of(operation: dict) -> list[str]:
    """The names of the parameters or body fields the API declares for *operation*."""
    if "requestBody" not in operation:
        return [parameter["name"] for parameter in operation.get("parameters", [])]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    model = schema["$ref"].rpartition("/")[2]
    return list(shared_app().openapi()["components"]["schemas"][model]["properties"])


def path_values(method: str) -> list[tuple[str, str, list[str]]]:
    """Each *method* route with one of its path values, and all the names it declares."""
    found = [
        (route, field, fields_of(methods[method]))
        for route, methods in shared_app().openapi()["paths"].items()
        if method in methods
        for field in fields_of(methods[method])
        if field in PATH_VALUES and (route, field) not in NOT_PATH_VALUES
    ]
    assert found
    return found


def files(folder: pathlib.Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


# -- one plain name -----------------------------------------------------------


@pytest.mark.rule("API-07")
def test_a_plain_name_is_accepted_unchanged() -> None:
    names = [
        "my-app",
        "my_app.2",
        "BUG-0001",
        "BUG-0001-a-bug",
        "v1.2.3",
        "coder",
        "a",
        "caf\u00e9",
    ]

    assert [require_component(name, "project") for name in names] == names


@pytest.mark.rule("API-07")
def test_a_value_that_is_not_one_plain_name_is_refused_naming_its_field() -> None:
    values = [
        *("", None, 7, [PROJECT_A]),
        *(".", "..", "a..b", "../b", "a/b", "/etc", "a\\b", "a/"),
        *("%2e%2e", "a%2Fb", "a%2fb", "a%5Cb", "a%00b", "a\0b"),
        *("a\nb", "a\n", "a\rb", "a\tb", "a\x7fb", "a\x85b", "a\u2028b", "a\u2029b"),
        *("*", "a?", "a[b", "a]b"),
        *("-", "-x", "--force"),
    ]
    accepted = []

    for value in values:
        try:
            require_component(value, "key")
        except ComponentRefused as refused:
            assert refused.field == "key"
        else:
            accepted.append(value)

    assert accepted == []


# -- every route --------------------------------------------------------------


@pytest.mark.rule("API-07")
def test_every_operation_refuses_a_path_value_that_is_not_a_plain_name_before_it_acts(
    server: Server,
) -> None:
    before = files(server.watched)
    problems = {}

    for route, field, declared in path_values("post"):
        values = {name: value for name, value in OTHER_VALUES.items() if name in declared}
        answer = server.ask("post", route, values | {field: TRAVERSAL})
        if problem := server.problem(answer):
            problems[f"{route} {field}"] = problem

    assert problems == {}
    assert files(server.watched) == before


@pytest.mark.rule("API-07")
def test_every_read_refuses_a_path_value_that_is_not_a_plain_name_before_it_reads(
    server: Server,
) -> None:
    problems = {}

    for route, field, declared in path_values("get"):
        if route in LOOKED_UP_ROUTES:
            continue
        values = {name: value for name, value in OTHER_VALUES.items() if name in declared}
        answer = server.ask(
            "get",
            route,
            values | {field: GLOB if f"{{{field}}}" in route else TRAVERSAL},
        )
        if problem := server.problem(answer):
            problems[f"{route} {field}"] = problem

    assert problems == {}


@pytest.mark.rule("API-07")
def test_a_projects_own_page_answers_404_to_a_name_not_plain_reading_only_the_registry(
    server: Server,
) -> None:
    seen = {}

    for route in LOOKED_UP_ROUTES:
        answer = server.ask("get", route, {"name": GLOB})
        seen[route] = (answer.status_code, {pathlib.Path(path).name for path in server.read}, list(server.started))

    assert seen == dict.fromkeys(LOOKED_UP_ROUTES, (404, {"projects.cfg"}, []))


@pytest.mark.rule("API-07")
def test_an_intake_file_name_that_leaves_its_folder_is_refused_before_anything_is_written(
    server: Server,
) -> None:
    before = files(server.watched)
    names = [
        "../BUG-0001-a-bug.md",
        "../../../../BUG-0001-a-bug.md",
        "BUG-0001-a/../../b.md",
        "/srv/BUG-0001-a-bug.md",
        "bugs/BUG-0001-a-bug.md",
        "BUG-0001-a\\b.md",
        "BUG-0001-..%2F..%2Fb.md",
        "BUG-0001-a%5cb.md",
        "BUG-0001-%2e%2e.md",
        "BUG-0001-a\0b.md",
    ]
    problems = {}

    for name in names:
        answer = server.ask(
            "post",
            "/operations/intake",
            {"project": PROJECT_A, "filename": name, "content": "# A bug\n"},
        )
        if problem := server.problem(answer):
            problems[name] = problem
        assert answer.json()["error"] == "intake.filename_not_bare", name

    assert problems == {}
    assert files(server.watched) == before


# -- the dev tree of a new project --------------------------------------------


@pytest.mark.rule("API-07")
def test_a_new_projects_dev_tree_may_lie_outside_the_kanban_root(
    server: Server, two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    dev_tree = tmp_path / "develop" / "new-app"

    answer = server.ask(
        "post",
        "/operations/create-project",
        {"project": "new-app", "dev_tree": str(dev_tree)},
    )

    assert answer.status_code == 200, answer.text
    cfg = (two_project_root / "projects" / "new-app" / "project.cfg").read_text(encoding="utf-8")
    assert f"dev_tree_path = {dev_tree}" in cfg.splitlines()


@pytest.mark.rule("API-07")
def test_a_new_projects_dev_tree_that_is_relative_or_climbs_is_refused_and_nothing_is_created(
    server: Server,
) -> None:
    before = files(server.watched)
    problems = {}

    for dev_tree in (
        "develop/new-app",
        "./new-app",
        "../new-app",
        "/srv/develop/../new-app",
        "/srv/develop/..",
    ):
        answer = server.ask(
            "post",
            "/operations/create-project",
            {"project": "new-app", "dev_tree": dev_tree},
        )
        if problem := server.problem(answer):
            problems[dev_tree] = problem

    assert problems == {}
    assert files(server.watched) == before
