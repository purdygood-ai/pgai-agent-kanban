"""
test_codegraph.py — the read-only code-graph routes, GET /projects/{name}/codegraph/*.

Coverage:
  - For each question on the Python-plus-bash fixture, for a not-indexed
    symbol on the mixed fixture, the status of the main-language-uncovered
    fixture and of the pydocs fixture (its docs object indexed), and for impact on the call-chain fixture (one covered changed
    file at the default depth and at depth 0, and with a not-indexed changed
    file beside it or alone), ``code-graph.sh ... --json`` (the real script,
    run as a subprocess) and the route's body minus ``warnings`` are the same
    JSON, and the script's exit code is the outcome's.
  - map (at the default budget and at a budget of 10 lines) and pack (one
    known symbol, one file, and one symbol no indexed file defines beside a
    known one) on the Python-plus-bash fixture: ``code-graph.sh ... map
    --json`` / ``pack ... --json`` and the route's body minus ``warnings`` are
    the same JSON, and the script's exit code is the outcome's.
  - search on the Python-plus-bash fixture (two kinds and a limit that cuts
    the list, a two-word text, and a text nothing matches): ``code-graph.sh
    ... search TEXT --kind ... --limit N --json`` and the route's body minus
    ``warnings`` are the same JSON, and the script's exit code is the
    outcome's. A missing or blank ``q``, an unknown ``kind``, and a ``limit``
    of 0, 201 or not a whole number are refused 422
    ``codegraph_api.argument_invalid``, and the remedy's URL, re-sent, is
    answered 200.
  - extractors on the Python-plus-bash fixture, in a project with no plugin,
    with the .foo plugin, and with the .foo plugin beside one that fails to
    import, answers the JSON ``code-graph.sh ... extractors --json`` prints,
    on a root with no graph, and writes no graph and nothing in the checkout.
  - One project's plugins never reach another project's extractors listing
    or the shared registry.
  - status of an ``unavailable`` project (main language uncovered, or
    ``[codegraph] enabled = false``) answers 200 with the state and reason.
  - A root with no graph answers ``not_built`` with the command that builds
    it on every route, and no route writes a graph or touches the checkout.
  - ``root`` defaults to the project's dev tree; a root recorded in the
    project's ``codegraph/roots/index.tsv`` is accepted; any other root,
    a relative one included, is refused 403 ``codegraph_api.root_not_allowed``
    with a runnable remedy, and nothing is cached for it.
  - A ghost project is refused with the machine key the CLI prints; a depth
    below 1 on callers, callees and tests-for, and a negative or non-integer
    depth on impact, is refused 422 ``codegraph_api.argument_invalid``; impact
    with no changed list on a root that is not a git checkout is refused 422
    with the changes module's key; pack with no symbol and no file, a blank
    pack name, and a budget_lines below 1 or not a whole number on map and
    pack are refused 422 ``codegraph_api.argument_invalid``; an unknown query
    parameter is a warning, not a failure.
  - health, for a healthy project (its dev tree a git checkout with a built
    graph) and a degraded one (no graph, checked with repairs off): the
    object ``code-graph.sh ... health --json`` prints, the record
    ``projects/<name>/codegraph/health.json`` holds, the route's body minus
    ``warnings`` and the ``health`` object of ``status`` on the CLI and the
    route are one object; reading it changes no file under the project's
    ``codegraph/`` or the checkout, and creates no build scratch file. A
    registered project with no record answers ``{"verdict": "not checked"}``;
    an unregistered or malformed project is refused as ``/status`` refuses it.
  - docs-for on the pydocs fixture -- a symbol, a file, a symbol no doc
    mentions, a symbol no indexed file defines, the change form with a given
    changed list and read from git against a base after a named script is
    deleted, and the unresolved form (also asked with a ``yes`` flag beside
    ``for_changes=false``) -- answers the JSON ``code-graph.sh ... docs-for
    ... --json`` prints, minus ``warnings``, and the script's exit code is the
    outcome's. No form, two forms, a change given to another form, a blank
    symbol and a flag that is not a flag word are refused 422
    ``codegraph_api.argument_invalid``, and the remedy's URL, re-sent, is
    answered 200. The change form on a root that is not a git checkout, or
    with a base that names no commit, is refused 422 with the changes
    module's key, a message that does not say impact and a remedy that reruns
    ``docs-for --for-changes``.
  - The API registers exactly thirteen code-graph routes, all GET; there is no
    refresh or rebuild route.

Each test builds a kanban root and copies the fixture checkouts under
tmp_path; the API is rooted at that kanban root and the script is pointed at
it through KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH in an environment
built from an explicit set.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess

import pytest
from fastapi.testclient import TestClient

from pgai_agent_kanban.api.app import create_app
from pgai_agent_kanban.api.config import ApiConfig
from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, load_extractors
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[3]
_SCRIPT = _TEAM_DIR / "scripts" / "code-graph.sh"
_FIXTURES = _TEAM_DIR / "tests" / "fixtures" / "codegraph"
_PROJECT = "sample"
_QUESTIONS = ("where", "callers", "callees", "file", "tests-for")
_PLUGINS = _FIXTURES / "plugins" / "extractors"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")


# -- the board -------------------------------------------------------------------


@pytest.fixture
def kanban(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A kanban root with one project directory; git never finds a repository above tmp_path."""
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    return root


@pytest.fixture
def client(kanban: pathlib.Path) -> TestClient:
    return TestClient(create_app(cfg=ApiConfig(host="127.0.0.1", port=0, kanban_root=kanban)))


def _checkout(tmp_path: pathlib.Path, fixture: str, name: str | None = None) -> pathlib.Path:
    root = tmp_path / (name or fixture)
    shutil.copytree(_FIXTURES / fixture, root)
    return root


def _built(kanban: pathlib.Path, root: pathlib.Path) -> pathlib.Path:
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def _write_project_cfg(kanban: pathlib.Path, text: str) -> None:
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(text, encoding="utf-8")


def _cache(kanban: pathlib.Path) -> pathlib.Path:
    return kanban / "projects" / _PROJECT / "codegraph"


def _with_plugins(kanban: pathlib.Path, project: str, *plugins: str) -> None:
    """Put the named fixture plugin modules in *project*'s codegraph/extractors/ directory."""
    extractors = kanban / "projects" / project / "codegraph" / "extractors"
    extractors.mkdir(parents=True, exist_ok=True)
    for plugin in plugins:
        shutil.copy(_PLUGINS / f"{plugin}.py", extractors)


def _snapshot(root: pathlib.Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _git_dev_tree(tmp_path: pathlib.Path, kanban: pathlib.Path) -> pathlib.Path:
    """The Python-plus-bash fixture as a git checkout with one commit, named as the project's dev tree."""
    root = _checkout(tmp_path, "pybash", "dev-tree").resolve()
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "fixture")):
        subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {root}\n")
    return root


# -- the CLI ---------------------------------------------------------------------


def _run_verb(tmp_path: pathlib.Path, kanban: pathlib.Path, *argv: str) -> subprocess.CompletedProcess:
    """Run code-graph.sh in its own process group from a directory outside the repository."""
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "scratch").mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
    )
    args = ["bash", str(_SCRIPT), *argv]
    proc = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(tmp_path),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"exit {result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _body(response) -> dict:
    """The route's body minus ``warnings``, which must be empty on these calls."""
    body = response.json()
    assert body.pop("warnings") == [], body
    return body


# -- one document on both surfaces -------------------------------------------------


@pytest.mark.parametrize(
    "fixture, question, params, exit_code, outcome",
    [
        ("pybash", "where", {"symbol": "area"}, 0, "answered"),
        ("pybash", "callers", {"symbol": "log_info"}, 0, "answered"),
        ("pybash", "callees", {"symbol": "bin/run_report.sh::main", "depth": 2}, 0, "answered"),
        ("pybash", "file", {"path": "bin/cleanup.sh"}, 0, "answered"),
        ("pybash", "tests-for", {"symbol": "area"}, 0, "answered"),
        ("pybash", "status", {}, 0, "answered"),
        ("pydocs", "status", {}, 0, "answered"),
        ("mixed", "where", {"symbol": "audit_levels"}, 4, "not_indexed"),
        ("main_uncovered", "status", {}, 3, "unavailable"),
        ("chains", "impact", {"changed": ["chain/c.py"]}, 0, "answered"),
        ("chains", "impact", {"changed": ["chain/c.py"], "depth": 0}, 0, "answered"),
        ("chains", "impact", {"changed": ["chain/c.py", "tools/chain_report.rb"], "depth": 1}, 0, "answered"),
        ("chains", "impact", {"changed": ["tools/chain_report.rb"]}, 4, "not_indexed"),
    ],
)
def test_every_question_answers_the_same_json_on_the_cli_and_the_route(
    tmp_path, kanban, client, fixture, question, params, exit_code, outcome
):
    root = _checkout(tmp_path, fixture)
    if fixture == "main_uncovered":
        # Nothing is ever built for it, so the dev tree is the root the route accepts.
        _write_project_cfg(kanban, f"[project]\ndev_tree_path = {root}\n")
    else:
        _built(kanban, root)
    argv = ["--project", _PROJECT, "--root", str(root), question]
    argv += [str(params[key]) for key in ("symbol", "path") if key in params]
    argv += ["--changed", *params["changed"]] if "changed" in params else []
    argv += ["--depth", str(params["depth"])] if "depth" in params else []

    cli = _run_verb(tmp_path, kanban, *argv, "--json")
    response = client.get(f"/projects/{_PROJECT}/codegraph/{question}", params={**params, "root": str(root)})

    assert cli.returncode == exit_code, _diagnostic(cli)
    assert response.status_code == 200, response.text
    body = _body(response)
    assert body == json.loads(cli.stdout), _diagnostic(cli)
    assert body["outcome"] == outcome
    if outcome == "answered" and question not in ("status", "impact"):
        assert body["hits"], body
    if question == "impact":
        assert body["depth"] == params.get("depth", 2)
        assert [entry["path"] for entry in body["changed_files"]] == params["changed"]
        assert body["changed"], body
        assert bool(body["callers"]) == (outcome == "answered" and body["depth"] > 0), body
        if "tools/chain_report.rb" in params["changed"]:
            assert body["coverage"]["line"].endswith("; changed but not indexed: tools/chain_report.rb"), body
    if question == "status" and outcome == "answered":
        assert body["nodes"] > 0 and body["coverage"]["line"] == "coverage: python 100% bash 100%"
    if fixture == "pydocs":
        assert body["docs"]["state"] == "indexed" and body["docs"]["mentions"] > 0, body["docs"]


@pytest.mark.parametrize(
    "question, params, exit_code, outcome",
    [
        ("map", {}, 0, "answered"),
        ("map", {"budget_lines": 10}, 0, "answered"),
        ("pack", {"symbol": ["greet"]}, 0, "answered"),
        ("pack", {"file": ["shapes/geometry.py"], "budget_lines": 12}, 0, "answered"),
        ("pack", {"symbol": ["area", "no_such_symbol"]}, 0, "answered"),
        ("pack", {"symbol": ["no_such_symbol"]}, 4, "not_indexed"),
    ],
    ids=["map", "map-budget", "pack-symbol", "pack-file-budget", "pack-with-unknown", "pack-unknown-only"],
)
def test_map_and_pack_answer_the_same_json_on_the_cli_and_the_route(
    tmp_path, kanban, client, question, params, exit_code, outcome
):
    root = _built(kanban, _checkout(tmp_path, "pybash"))
    argv = ["--project", _PROJECT, "--root", str(root), question]
    for key in ("symbol", "file"):
        for value in params.get(key, ()):
            argv += [f"--{key}", value]
    argv += ["--budget-lines", str(params["budget_lines"])] if "budget_lines" in params else []

    cli = _run_verb(tmp_path, kanban, *argv, "--json")
    response = client.get(f"/projects/{_PROJECT}/codegraph/{question}", params={**params, "root": str(root)})

    assert cli.returncode == exit_code, _diagnostic(cli)
    assert response.status_code == 200, response.text
    body = _body(response)
    assert body == json.loads(cli.stdout), _diagnostic(cli)
    assert (body["question"], body["outcome"]) == (question, outcome)
    assert body["budget"]["source"] == ("given" if "budget_lines" in params else "default")
    if "budget_lines" in params:
        assert body["budget"]["lines"] == params["budget_lines"]
    if outcome == "answered":
        assert body["entries"], body
    if question == "pack":
        asked = {(item["kind"], item["name"]) for item in body["names"]}
        assert asked == {(key, value) for key in ("symbol", "file") for value in params.get(key, ())}
        assert [item["name"] for item in body["not_indexed"]] == [
            value for value in params.get("symbol", ()) if value == "no_such_symbol"
        ]


@pytest.mark.parametrize(
    "params, exit_code, outcome, not_shown",
    [
        ({"q": "shapes", "kind": ["class", "function"], "limit": 3}, 0, "answered", 2),
        ({"q": "rect area"}, 0, "answered", 0),
        ({"q": "no_such_text", "kind": ["class", "function"], "limit": 3}, 4, "not_indexed", 0),
    ],
    ids=["kinds-and-limit", "two-words", "no-match"],
)
def test_search_answers_the_same_json_on_the_cli_and_the_route(
    tmp_path, kanban, client, params, exit_code, outcome, not_shown
):
    root = _built(kanban, _checkout(tmp_path, "pybash"))
    argv = ["--project", _PROJECT, "--root", str(root), "search", params["q"]]
    for kind in params.get("kind", ()):
        argv += ["--kind", kind]
    argv += ["--limit", str(params["limit"])] if "limit" in params else []

    cli = _run_verb(tmp_path, kanban, *argv, "--json")
    response = client.get(f"/projects/{_PROJECT}/codegraph/search", params={**params, "root": str(root)})

    assert cli.returncode == exit_code, _diagnostic(cli)
    assert response.status_code == 200, response.text
    body = _body(response)
    assert body == json.loads(cli.stdout), _diagnostic(cli)
    assert (body["question"], body["outcome"], body["not_shown"]) == ("search", outcome, not_shown)
    assert body["limit"] == params.get("limit", 20)
    if "kind" in params:
        assert body["kinds"] == ["function", "class"]
    if outcome == "answered":
        assert body["hits"] and len(body["hits"]) <= body["limit"], body
        assert {hit["kind"] for hit in body["hits"]} <= set(body["kinds"]), body


@pytest.mark.parametrize(
    "params, wanted, remedy_param",
    [
        ({}, "blank", "q=main"),
        ({"q": " "}, "blank", "q=main"),
        ({"q": "area", "kind": ["nonsense"]}, "kind 'nonsense'", "q=area"),
        ({"q": "area", "limit": 0}, "limit", "limit=20"),
        ({"q": "area", "limit": 201}, "limit", "limit=20"),
        ({"q": "area", "limit": "ten"}, "limit", "limit=20"),
    ],
    ids=["missing-q", "blank-q", "unknown-kind", "limit-0", "limit-201", "limit-text"],
)
def test_a_search_the_module_cannot_ask_is_refused_with_a_remedy_that_answers(
    tmp_path, kanban, client, params, wanted, remedy_param
):
    root = _built(kanban, _checkout(tmp_path, "pybash"))

    response = client.get(f"/projects/{_PROJECT}/codegraph/search", params={**params, "root": str(root)})

    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"project", "error", "message", "remedy", "warnings"}
    assert body["error"] == "codegraph_api.argument_invalid"
    assert wanted in body["message"], body["message"]
    remedy = shlex.split(body["remedy"])
    assert remedy[:2] == ["curl", "-sS"] and len(remedy) == 3, body["remedy"]
    assert not re.search(r"<[^<>]+>", body["remedy"])
    query_string = remedy[2].split("?", 1)[1]
    assert remedy_param in query_string and "kind=" not in query_string, query_string
    resent = client.get(f"/projects/{_PROJECT}/codegraph/search?{query_string}")
    assert resent.status_code == 200, resent.text
    assert _body(resent)["question"] == "search"


def test_a_search_with_no_text_on_a_disallowed_root_is_refused_for_the_root(tmp_path, kanban, client):
    dev_tree = _built(kanban, _checkout(tmp_path, "pybash", "dev-tree"))
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {dev_tree}\n")

    response = client.get(f"/projects/{_PROJECT}/codegraph/search", params={"root": str(tmp_path / "elsewhere")})

    assert response.status_code == 403, response.text
    assert response.json()["error"] == "codegraph_api.root_not_allowed"


@pytest.mark.parametrize(
    "plugins", [(), ("foo_lines",), ("foo_lines", "broken_import")], ids=["no-plugin", "foo", "foo-and-broken"]
)
def test_extractors_answers_the_same_json_on_the_cli_and_the_route_and_writes_nothing(
    tmp_path, kanban, client, plugins
):
    root = _checkout(tmp_path, "pybash")
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {root}\n")
    _with_plugins(kanban, _PROJECT, *plugins)
    before = _snapshot(root)

    cli = _run_verb(tmp_path, kanban, "--project", _PROJECT, "--root", str(root), "extractors", "--json")
    response = client.get(f"/projects/{_PROJECT}/codegraph/extractors", params={"root": str(root)})

    assert cli.returncode == 0, _diagnostic(cli)
    assert response.status_code == 200, response.text
    body = _body(response)
    assert body == json.loads(cli.stdout), _diagnostic(cli)
    assert body["root"] == str(root.resolve())
    project_extractors = {(entry["name"], entry["plugin"]) for entry in body["extractors"] if entry["source"] == "project"}
    assert project_extractors == ({("foo_lines", "foo_lines")} if "foo_lines" in plugins else set()), body
    assert [failure["plugin"] for failure in body["plugin_failures"]] == [p for p in plugins if p == "broken_import"]
    assert not (_cache(kanban) / "roots").exists(), sorted(p.as_posix() for p in _cache(kanban).rglob("*"))
    assert _snapshot(root) == before


def test_one_projects_plugins_never_reach_another_projects_extractors_listing(tmp_path, kanban, client):
    with_plugin = _checkout(tmp_path, "pybash", "with-plugin")
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {with_plugin}\n")
    _with_plugins(kanban, _PROJECT, "foo_lines")
    other_root = _checkout(tmp_path, "plugins/root", "other-root")
    (kanban / "projects" / "other").mkdir()
    (kanban / "projects" / "other" / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {other_root}\n", encoding="utf-8"
    )

    first = client.get(f"/projects/{_PROJECT}/codegraph/extractors")
    other = client.get("/projects/other/codegraph/extractors")

    assert first.status_code == other.status_code == 200, (first.text, other.text)
    assert "foo_lines" in {entry["name"] for entry in _body(first)["extractors"]}
    other_body = _body(other)
    assert "foo_lines" not in {entry["name"] for entry in other_body["extractors"]}, other_body
    load_extractors()
    assert REGISTRY.lookup("lib/report.foo") is None


@pytest.mark.parametrize(
    "fixture, config", [("main_uncovered", ""), ("pybash", "[codegraph]\nenabled = false\n")], ids=["uncovered", "disabled"]
)
def test_status_of_an_unavailable_project_is_a_successful_answer_with_the_state_and_reason(
    tmp_path, kanban, client, fixture, config
):
    root = _checkout(tmp_path, fixture)
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {root}\n\n{config}")

    response = client.get(f"/projects/{_PROJECT}/codegraph/status")

    assert response.status_code == 200, response.text
    body = _body(response)
    assert (body["outcome"], body["state"]) == ("unavailable", "unavailable")
    assert body["reason"] and body["reason"] == body["state_reason"]
    assert "error" not in body


# -- health ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "verdict, health_args, exit_code",
    [("healthy", (), 0), ("degraded", ("--no-repair",), 3)],
    ids=["healthy", "degraded"],
)
def test_health_json_the_record_and_the_route_carry_one_object_and_reading_it_changes_nothing(
    tmp_path, kanban, client, verdict, health_args, exit_code
):
    root = _git_dev_tree(tmp_path, kanban)
    if verdict == "healthy":
        _built(kanban, root)

    cli = _run_verb(tmp_path, kanban, "--project", _PROJECT, "health", *health_args, "--json")
    assert cli.returncode == exit_code, _diagnostic(cli)
    printed = json.loads(cli.stdout)
    recorded = json.loads((_cache(kanban) / "health.json").read_text(encoding="utf-8"))
    cache_before, checkout_before = _snapshot(_cache(kanban)), _snapshot(root)

    response = client.get(f"/projects/{_PROJECT}/codegraph/health")
    status = client.get(f"/projects/{_PROJECT}/codegraph/status")
    cli_status = _run_verb(tmp_path, kanban, "--project", _PROJECT, "status", "--json")

    assert response.status_code == 200, response.text
    assert status.status_code == 200, status.text
    assert printed["verdict"] == verdict
    if verdict == "degraded":
        assert printed["failing_probe"] == "built" and printed["repairs"] == []
    assert _body(response) == printed == recorded
    assert _body(status)["health"] == printed == json.loads(cli_status.stdout)["health"], _diagnostic(cli_status)
    assert _snapshot(_cache(kanban)) == cache_before
    assert _snapshot(root) == checkout_before
    assert not any(".building-" in path for path in _snapshot(_cache(kanban))), sorted(cache_before)


def test_health_of_a_project_never_checked_answers_not_checked_and_writes_nothing(tmp_path, kanban, client):
    root = _built(kanban, _checkout(tmp_path, "pybash"))
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {root}\n")
    cache_before = _snapshot(_cache(kanban))

    response = client.get(f"/projects/{_PROJECT}/codegraph/health")
    status = client.get(f"/projects/{_PROJECT}/codegraph/status")

    assert response.status_code == 200, response.text
    assert _body(response) == {"verdict": "not checked"} == _body(status)["health"]
    assert _snapshot(_cache(kanban)) == cache_before
    assert not (_cache(kanban) / "health.json").exists()


def test_health_of_a_project_with_no_dev_tree_configured_still_answers_its_record(kanban, client):
    response = client.get(f"/projects/{_PROJECT}/codegraph/health")

    assert response.status_code == 200, response.text
    assert _body(response) == {"verdict": "not checked"}
    assert not _cache(kanban).exists()


@pytest.mark.parametrize(
    "project, status_code, error",
    [("ghost-project", 404, "codegraph_build.project_missing"), ("Not_A_Name", 422, "codegraph_build.project_invalid")],
    ids=["unregistered", "malformed"],
)
def test_health_refuses_a_project_as_status_does(kanban, client, project, status_code, error):
    response = client.get(f"/projects/{project}/codegraph/health")
    status = client.get(f"/projects/{project}/codegraph/status")

    assert (response.status_code, status.status_code) == (status_code, status_code), response.text
    assert response.json() == status.json()
    assert set(response.json()) == {"project", "error", "message", "remedy", "warnings"}
    assert response.json()["error"] == error
    assert not re.search(r"<[^<>]+>", response.json()["remedy"])


# -- read-only -------------------------------------------------------------------


@pytest.mark.parametrize(
    "question, params",
    [
        ("status", {}),
        ("where", {"symbol": "area"}),
        ("callers", {"symbol": "log_info"}),
        ("callees", {"symbol": "area"}),
        ("file", {"path": "bin/cleanup.sh"}),
        ("tests-for", {"symbol": "area"}),
        ("impact", {"changed": ["shapes/geometry.py"]}),
        ("search", {"q": "area", "kind": ["function"], "limit": 3}),
        ("map", {}),
        ("pack", {"symbol": ["area"]}),
        ("pack", {"file": ["shapes/geometry.py"], "budget_lines": 5}),
        ("docs-for", {"symbol": "area"}),
        ("docs-for", {"file": "bin/cleanup.sh"}),
        ("docs-for", {"for_changes": "true", "changed": ["shapes/geometry.py"]}),
        ("docs-for", {"unresolved": "true"}),
    ],
)
def test_a_root_with_no_graph_answers_not_built_with_the_build_command_and_nothing_is_written(
    tmp_path, kanban, client, question, params
):
    root = _checkout(tmp_path, "pybash")
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {root}\n")
    before = _snapshot(root)

    response = client.get(f"/projects/{_PROJECT}/codegraph/{question}", params=params)

    assert response.status_code == 200, response.text
    body = _body(response)
    assert body["outcome"] == "not_built"
    assert "no code graph has been built" in body["reason"]
    verb = str(kanban / "scripts" / "code-graph.sh")
    assert shlex.split(body["remedy"]) == [verb, "--project", _PROJECT, "--root", str(root), "refresh"]
    assert not _cache(kanban).exists(), sorted(p.as_posix() for p in _cache(kanban).rglob("*"))
    assert _snapshot(root) == before


def test_the_api_offers_thirteen_code_graph_routes_all_get_and_none_that_builds(client):
    routes = {
        (method, route.path)
        for route in client.app.routes
        if "/codegraph" in getattr(route, "path", "")
        for method in getattr(route, "methods", ())
    }
    expected = ("status", "health", "search", *_QUESTIONS, "impact", "extractors", "map", "pack", "docs-for")
    assert routes == {("GET", f"/projects/{{name}}/codegraph/{q}") for q in expected}
    for verb in ("refresh", "rebuild"):
        assert client.get(f"/projects/{_PROJECT}/codegraph/{verb}").status_code == 404
        assert client.post(f"/projects/{_PROJECT}/codegraph/{verb}", json={}).status_code in (404, 405)


# -- which roots -----------------------------------------------------------------


def test_root_defaults_to_the_project_dev_tree(tmp_path, kanban, client):
    root = _built(kanban, _checkout(tmp_path, "pybash"))
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {root}\n")

    response = client.get(f"/projects/{_PROJECT}/codegraph/where", params={"symbol": "area"})

    assert response.status_code == 200, response.text
    body = _body(response)
    assert (body["outcome"], body["root"]) == ("answered", str(root.resolve()))


def test_a_root_recorded_in_the_index_is_accepted(tmp_path, kanban, client):
    dev_tree = _checkout(tmp_path, "pybash", "dev-tree")
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {dev_tree}\n")
    worktree = _built(kanban, _checkout(tmp_path, "pybash", "worktree"))
    recorded = [entry.root for entry in builder.read_index(_cache(kanban) / "roots" / "index.tsv")]
    assert recorded == [str(worktree.resolve())]

    response = client.get(f"/projects/{_PROJECT}/codegraph/status", params={"root": str(worktree)})

    assert response.status_code == 200, response.text
    assert _body(response)["root"] == str(worktree.resolve())


@pytest.mark.parametrize("which", ["unrelated", "inside-the-dev-tree", "relative"])
def test_a_root_that_is_neither_the_dev_tree_nor_recorded_is_refused_and_nothing_is_cached(
    tmp_path, kanban, client, which
):
    dev_tree = _built(kanban, _checkout(tmp_path, "pybash", "dev-tree"))
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {dev_tree}\n")
    other = _checkout(tmp_path, "mixed", "elsewhere")
    root = {"unrelated": str(other), "inside-the-dev-tree": str(dev_tree / "shapes"), "relative": "elsewhere"}[which]
    cached_before = sorted(p.name for p in (_cache(kanban) / "roots").iterdir())

    for question, params in (
        ("status", {}),
        ("search", {"q": "area"}),
        ("where", {"symbol": "area"}),
        ("callers", {"symbol": "area"}),
        ("impact", {"changed": ["shapes/geometry.py"]}),
        ("extractors", {}),
        ("map", {}),
        ("pack", {"symbol": ["area"]}),
        ("docs-for", {"unresolved": "true"}),
    ):
        response = client.get(f"/projects/{_PROJECT}/codegraph/{question}", params={**params, "root": root})

        assert response.status_code == 403, response.text
        body = response.json()
        assert set(body) == {"project", "error", "message", "remedy", "warnings"}
        assert body["error"] == "codegraph_api.root_not_allowed"
        assert "dev_tree_path" in body["message"] and "index.tsv" in body["message"]
        remedy = shlex.split(body["remedy"])
        assert remedy[0] == str(kanban / "scripts" / "code-graph.sh") and remedy[-1] == "refresh", body["remedy"]
        assert not re.search(r"<[^<>]+>", body["remedy"])
    assert sorted(p.name for p in (_cache(kanban) / "roots").iterdir()) == cached_before


# -- refusals ----------------------------------------------------------------------


def test_a_ghost_project_is_refused_with_the_machine_key_the_cli_prints(tmp_path, kanban, client):
    cli = _run_verb(tmp_path, kanban, "--project", "ghost-project", "status")
    response = client.get("/projects/ghost-project/codegraph/status")

    cli_error = re.search(r"^error:\s*(\S+)", cli.stderr, re.MULTILINE)
    assert cli.returncode == 2 and cli_error, _diagnostic(cli)
    assert response.status_code == 404, response.text
    assert response.json()["error"] == cli_error.group(1) == "codegraph_build.project_missing"


@pytest.mark.parametrize(
    "question, params, default_depth",
    [
        ("callers", {"symbol": "log_info", "depth": 0}, 1),
        ("callees", {"symbol": "area", "depth": 0}, 1),
        ("tests-for", {"symbol": "area", "depth": -1}, 1),
        ("impact", {"changed": ["shapes/geometry.py"], "depth": -1}, 2),
        ("impact", {"changed": ["shapes/geometry.py"], "depth": "two"}, 2),
        ("impact", {"changed": ["shapes/geometry.py"], "depth": "1.5"}, 2),
    ],
)
def test_a_depth_the_route_does_not_take_is_refused_with_a_runnable_remedy(
    tmp_path, kanban, client, question, params, default_depth
):
    root = _built(kanban, _checkout(tmp_path, "pybash"))

    response = client.get(f"/projects/{_PROJECT}/codegraph/{question}", params={**params, "root": str(root)})

    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"project", "error", "message", "remedy", "warnings"}
    assert body["error"] == "codegraph_api.argument_invalid"
    assert "depth" in body["message"]
    assert shlex.split(body["remedy"])[:2] == ["curl", "-sS"] and f"depth={default_depth}" in body["remedy"]
    assert not re.search(r"<[^<>]+>", body["remedy"])


@pytest.mark.parametrize(
    "question, params, wanted, remedy_param",
    [
        ("pack", {}, "at least one name", "symbol=main"),
        ("pack", {"budget_lines": 20}, "at least one name", "symbol=main"),
        ("pack", {"symbol": [" "]}, "blank", "symbol=main"),
        ("pack", {"symbol": ["area"], "budget_lines": 0}, "budget", "budget_lines=150"),
        ("map", {"budget_lines": 0}, "budget", "budget_lines=200"),
        ("map", {"budget_lines": "ten"}, "budget", "budget_lines=200"),
        ("map", {"budget_lines": "2.5"}, "budget", "budget_lines=200"),
    ],
    ids=["pack-no-name", "pack-budget-only", "pack-blank", "pack-budget-0", "map-budget-0", "map-text", "map-float"],
)
def test_a_map_or_pack_the_module_cannot_answer_is_refused_with_a_runnable_remedy(
    tmp_path, kanban, client, question, params, wanted, remedy_param
):
    root = _built(kanban, _checkout(tmp_path, "pybash"))

    response = client.get(f"/projects/{_PROJECT}/codegraph/{question}", params={**params, "root": str(root)})

    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"project", "error", "message", "remedy", "warnings"}
    assert body["error"] == "codegraph_api.argument_invalid"
    assert wanted in body["message"], body["message"]
    assert shlex.split(body["remedy"])[:2] == ["curl", "-sS"] and remedy_param in body["remedy"], body["remedy"]
    assert not re.search(r"<[^<>]+>", body["remedy"])


def test_a_pack_with_no_name_on_a_disallowed_root_is_refused_for_the_root(tmp_path, kanban, client):
    dev_tree = _built(kanban, _checkout(tmp_path, "pybash", "dev-tree"))
    _write_project_cfg(kanban, f"[project]\ndev_tree_path = {dev_tree}\n")

    response = client.get(f"/projects/{_PROJECT}/codegraph/pack", params={"root": str(tmp_path / "elsewhere")})

    assert response.status_code == 403, response.text
    assert response.json()["error"] == "codegraph_api.root_not_allowed"


def test_impact_with_no_changed_list_on_a_root_that_is_not_a_checkout_is_refused_with_the_changes_key(
    tmp_path, kanban, client
):
    root = _built(kanban, _checkout(tmp_path, "pybash"))
    before = _snapshot(root)

    response = client.get(f"/projects/{_PROJECT}/codegraph/impact", params={"root": str(root)})

    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"project", "error", "message", "remedy", "warnings"}
    assert body["error"] == "codegraph_changes.not_a_checkout"
    assert shlex.split(body["remedy"])[0] == str(kanban / "scripts" / "code-graph.sh"), body["remedy"]
    assert _snapshot(root) == before


@pytest.mark.parametrize(
    ("checkout", "params", "error"),
    [
        (False, {}, "codegraph_changes.not_a_checkout"),
        (True, {"base": "no-such-ref"}, "codegraph_changes.base_unresolved"),
    ],
    ids=["not a checkout", "base names no commit"],
)
def test_docs_for_changes_git_cannot_give_is_refused_phrased_and_remedied_for_docs_for(
    tmp_path, kanban, client, checkout, params, error
):
    root = _checkout(tmp_path, "pydocs")
    if checkout:
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "fixture")):
            subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    _built(kanban, root)

    response = client.get(
        f"/projects/{_PROJECT}/codegraph/docs-for", params={"for_changes": "true", **params, "root": str(root)}
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"project", "error", "message", "remedy", "warnings"}
    assert body["error"] == error
    assert "impact" not in body["message"].replace(str(root), ""), body["message"]
    words = shlex.split(body["remedy"])
    assert words[:7] == [
        str(kanban / "scripts" / "code-graph.sh"),
        "--project",
        _PROJECT,
        "--root",
        str(root),
        "docs-for",
        "--for-changes",
    ], words
    assert words[7] == ("--base" if checkout else "--changed"), words


def test_an_unknown_query_parameter_is_a_warning_and_the_question_is_answered(tmp_path, kanban, client):
    root = _built(kanban, _checkout(tmp_path, "pybash"))

    response = client.get(
        f"/projects/{_PROJECT}/codegraph/where", params={"symbol": "area", "root": str(root), "colour": "blue"}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["warnings"] == ["unknown parameter: colour"]
    assert body["outcome"] == "answered"


# -- docs-for ----------------------------------------------------------------------


def _git_pydocs_with_a_named_script_deleted(tmp_path: pathlib.Path, kanban: pathlib.Path) -> pathlib.Path:
    """The pydocs fixture as a git checkout whose last commit deletes tools/deploy.sh, refreshed after it."""
    root = _checkout(tmp_path, "pydocs")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "fixture")):
        subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    _built(kanban, root)
    for args in (("rm", "-q", "tools/deploy.sh"), ("commit", "-q", "-m", "delete a script the docs name")):
        subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    assert builder.refresh(_PROJECT, root, kanban_root=kanban).built
    return root


@pytest.mark.parametrize(
    "params, argv, exit_code, outcome, form",
    [
        ({"symbol": "restock"}, ["restock"], 0, "answered", "symbol"),
        ({"symbol": "ship_release"}, ["ship_release"], 0, "answered", "symbol"),
        ({"symbol": "restoc"}, ["restoc"], 4, "not_indexed", "symbol"),
        ({"file": "tools/deploy.sh"}, ["--file", "tools/deploy.sh"], 0, "answered", "file"),
        (
            {"for_changes": "true", "changed": ["inventory/stock.py", "tools/deploy.sh"]},
            ["--for-changes", "--changed", "inventory/stock.py", "tools/deploy.sh"],
            0,
            "answered",
            "for-changes",
        ),
        (
            {"for_changes": "true", "base": "HEAD~1"},
            ["--for-changes", "--base", "HEAD~1"],
            0,
            "answered",
            "for-changes",
        ),
        ({"unresolved": "true"}, ["--unresolved"], 0, "answered", "unresolved"),
        ({"unresolved": "yes", "for_changes": "false"}, ["--unresolved"], 0, "answered", "unresolved"),
    ],
    ids=[
        "symbol",
        "symbol-unmentioned",
        "symbol-unknown",
        "file",
        "changes-given",
        "changes-git-base",
        "unresolved",
        "unresolved-flag-words",
    ],
)
def test_docs_for_answers_the_same_json_on_the_cli_and_the_route(
    tmp_path, kanban, client, params, argv, exit_code, outcome, form
):
    if "base" in params:
        root = _git_pydocs_with_a_named_script_deleted(tmp_path, kanban)
    else:
        root = _built(kanban, _checkout(tmp_path, "pydocs"))

    cli = _run_verb(tmp_path, kanban, "--project", _PROJECT, "--root", str(root), "docs-for", *argv, "--json")
    response = client.get(f"/projects/{_PROJECT}/codegraph/docs-for", params={**params, "root": str(root)})

    assert cli.returncode == exit_code, _diagnostic(cli)
    assert response.status_code == 200, response.text
    body = _body(response)
    assert body == json.loads(cli.stdout), _diagnostic(cli)
    assert (body["question"], body["form"], body["outcome"]) == ("docs-for", form, outcome)
    assert body["docs"]["state"] == "indexed", body["docs"]
    if params.get("symbol") in ("restock",) or "file" in params or "changed" in params:
        assert body["mentions"], body
    if "base" in params:
        assert body["base"] is not None and [item["path"] for item in body["unresolved"]] == [
            "tools/deploy.sh",
            "tools/deploy.sh",
        ], body
    if form == "unresolved":
        assert [item["path"] for item in body["unresolved"]] == ["scripts/gone.sh"], body


@pytest.mark.parametrize(
    "params, wanted, remedy_has, remedy_lacks",
    [
        ({}, "got none", ["unresolved=true"], []),
        ({"for_changes": "false"}, "got none", ["unresolved=true"], ["for_changes"]),
        ({"symbol": "restock", "unresolved": "true"}, "got symbol, unresolved", ["symbol=restock"], ["unresolved"]),
        ({"file": "tools/deploy.sh", "for_changes": "1"}, "got file, for-changes", ["file=tools"], ["for_changes"]),
        ({"symbol": "restock", "changed": ["tools/deploy.sh"]}, "for_changes", ["symbol=restock"], ["changed"]),
        ({"unresolved": "true", "base": "HEAD"}, "for_changes", ["unresolved=true"], ["base"]),
        ({"changed": ["tools/deploy.sh"]}, "got none", ["unresolved=true"], ["changed"]),
        ({"symbol": " "}, "blank", ["symbol=main"], []),
        ({"unresolved": "maybe"}, "unresolved is a flag", ["unresolved=true"], ["maybe"]),
    ],
    ids=[
        "no-form",
        "flag-false-only",
        "symbol-and-unresolved",
        "file-and-changes",
        "changed-with-symbol",
        "base-with-unresolved",
        "changed-alone",
        "blank-symbol",
        "flag-word",
    ],
)
def test_a_docs_for_naming_no_form_or_two_is_refused_with_a_remedy_that_answers(
    tmp_path, kanban, client, params, wanted, remedy_has, remedy_lacks
):
    root = _built(kanban, _checkout(tmp_path, "pydocs"))

    response = client.get(f"/projects/{_PROJECT}/codegraph/docs-for", params={**params, "root": str(root)})

    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"project", "error", "message", "remedy", "warnings"}
    assert body["error"] == "codegraph_api.argument_invalid"
    assert wanted in body["message"], body["message"]
    remedy = shlex.split(body["remedy"])
    assert remedy[:2] == ["curl", "-sS"] and len(remedy) == 3, body["remedy"]
    assert not re.search(r"<[^<>]+>", body["remedy"])
    query_string = remedy[2].split("?", 1)[1]
    assert all(part in query_string for part in remedy_has), query_string
    assert not any(part in query_string for part in remedy_lacks), query_string
    resent = client.get(f"/projects/{_PROJECT}/codegraph/docs-for?{query_string}")
    assert resent.status_code == 200, resent.text
    # The blank symbol's remedy names an example symbol, which the fixture need not define.
    assert _body(resent)["outcome"] == ("not_indexed" if params.get("symbol") == " " else "answered")
