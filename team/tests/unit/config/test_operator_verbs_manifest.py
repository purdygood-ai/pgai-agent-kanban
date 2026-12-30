"""Tests of the operator verb manifest: what every verb it declares comes with."""

from __future__ import annotations

import concurrent.futures
import pathlib

import pytest

from pgai_agent_kanban.api.app import create_app
from pgai_agent_kanban.api.config import ApiConfig
from pgai_agent_kanban.lib.operator_verb_manifest import load_manifest
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TEAM = pathlib.Path(__file__).resolve().parents[3]
#: The one pair of operator scripts the API guide documents as having no route.
SCRIPTS_WITHOUT_A_ROUTE = ("scripts/export-project.sh", "scripts/import-project.sh")


def active_verbs() -> list:
    verbs = [verb for verb in load_manifest().values() if verb.status == "active"]
    assert verbs, "the manifest declares no active verb"
    return verbs


def served_routes() -> set[tuple[str, str]]:
    """The method and path of every route the API serves."""
    paths = create_app(ApiConfig()).openapi()["paths"]
    return {(method.upper(), path) for path, methods in paths.items() for method in methods}


def scripts_without_help(scripts: list[str], tmp_path: pathlib.Path) -> dict[str, str]:
    """The *scripts* whose ``--help`` does not print a text and exit 0, with what each did instead."""
    root = tmp_path / "root"
    root.mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    def ask(script: str) -> str:
        result = run_bash(tmp_path, f"bash {script} --help", base_env=env)
        text = (result.stdout + result.stderr).strip()
        return "" if result.returncode == 0 and text else f"exit {result.returncode}: {text[:200]}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        answers = dict(zip(scripts, pool.map(ask, scripts), strict=True))
    return {script: problem for script, problem in answers.items() if problem}


@pytest.mark.rule("API-04")
def test_every_active_verb_has_a_route_the_api_serves() -> None:
    routes = served_routes()

    missing = {
        verb.name: f"{verb.rest_method} {verb.rest_route}"
        for verb in active_verbs()
        if (verb.rest_method, verb.rest_route) not in routes
    }

    assert missing == {}


@pytest.mark.rule("API-04")
def test_every_active_verb_has_a_script_that_answers_help(
    tmp_path: pathlib.Path,
) -> None:
    scripts = {verb.name: verb.script for verb in active_verbs()}

    absent = {name: script for name, script in scripts.items() if not script or not (TEAM / script).is_file()}

    assert absent == {}
    assert scripts_without_help(sorted(set(scripts.values())), tmp_path) == {}


@pytest.mark.rule("API-04")
def test_the_export_and_import_pair_answers_help_and_has_no_route(
    tmp_path: pathlib.Path,
) -> None:
    assert scripts_without_help(list(SCRIPTS_WITHOUT_A_ROUTE), tmp_path) == {}
    assert [path for _, path in served_routes() if "export" in path or "import" in path] == []
