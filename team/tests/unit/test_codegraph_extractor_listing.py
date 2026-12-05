"""
test_codegraph_extractor_listing.py — pgai_agent_kanban.codegraph.extractor_listing.list_extractors.

Coverage:
  - On the Python-plus-bash fixture in a project holding the .foo plugin, the
    listing names python_ast, the bash extractor in force and foo_lines, each
    with its source (shipped or project), its plugin module, its mode and the
    extensions and interpreters it holds; shipped extractors come first.
  - With the bash pattern fallback in force (no tree-sitter bash) it is the one
    bash extractor listed, in mode patterns.
  - On the mixed fixture ruby is uncovered with no reason; with the language
    pack unimportable the C fixture's c is uncovered for the reason status gives
    it, "language pack not installed", and no generic extractor is listed.
  - A plugin that fails to import, or is refused a claim a shipped extractor
    holds, is one plugin_failures entry and lists no extractor; the others are
    still listed.
  - The listing never builds or writes the cache, and answers the same for a
    root with a graph, a root with none and a project with enabled = false.
  - The result is JSON-ready.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import uuid

import pytest

from pgai_agent_kanban.codegraph import builder, query
from pgai_agent_kanban.codegraph.extractor_listing import list_extractors
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractorRegistry, load_extractors
from pgai_agent_kanban.codegraph.extractors.bash_patterns import BashPatternExtractor
from pgai_agent_kanban.codegraph.extractors.python_ast import PythonAstExtractor

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_PLUGINS = _FIXTURES / "plugins" / "extractors"
_GENERIC_MODULE = "pgai_agent_kanban.codegraph.extractors.generic_treesitter"
_PACK_ABSENT = "language pack not installed"
_IMPORT_ERROR = "ModuleNotFoundError: No module named 'a_library_that_is_not_installed'"


@pytest.fixture
def kanban(tmp_path, monkeypatch) -> pathlib.Path:
    """A throwaway kanban root; git is kept from finding a repository above tmp_path."""
    root = tmp_path / "kanban"
    (root / "projects").mkdir(parents=True)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    return root


def _project(kanban: pathlib.Path, *plugins: str) -> str:
    """A project under a generated name holding the named fixture plugins."""
    name = f"listing-{uuid.uuid4().hex[:8]}"
    extractors = kanban / "projects" / name / "codegraph" / "extractors"
    extractors.mkdir(parents=True)
    for plugin in plugins:
        shutil.copy(_PLUGINS / f"{plugin}.py", extractors)
    return name


def _copy(tmp_path: pathlib.Path, fixture: str) -> pathlib.Path:
    root = tmp_path / fixture
    shutil.copytree(_FIXTURES / fixture, root)
    return root


@pytest.fixture
def no_pack(monkeypatch):
    """The shipped registry as it loads without the language pack or tree-sitter bash."""
    registry = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])
    skipped = {_GENERIC_MODULE: "tree_sitter_language_pack would not import (made unimportable by the test)"}
    monkeypatch.setattr(builder, "_registry", lambda given: (given, {}) if given is not None else (registry, skipped))


def _bash_in_force() -> str:
    load_extractors()
    return REGISTRY.lookup("probe.sh").name


def _by_name(result: dict) -> dict[str, dict]:
    return {(entry["name"], entry["language"]): entry for entry in result["extractors"]}


def test_the_listing_names_each_extractor_with_its_source_and_claims(tmp_path, kanban):
    project = _project(kanban, "foo_lines")
    result = list_extractors(project, root=_copy(tmp_path, "pybash"), kanban_root=kanban)

    entries = _by_name(result)
    assert entries[("python_ast", "python")] == {
        "name": "python_ast",
        "language": "python",
        "source": "shipped",
        "plugin": "",
        "mode": "ast",
        "extensions": [".py", ".pyi"],
        "interpreters": ["python"],
    }
    bash = entries[(_bash_in_force(), "bash")]
    assert bash["source"] == "shipped" and bash["extensions"] == [".bash", ".sh"]
    assert entries[("foo_lines", "foo")] == {
        "name": "foo_lines",
        "language": "foo",
        "source": "project",
        "plugin": "foo_lines",
        "mode": "foo_lines",
        "extensions": [".foo"],
        "interpreters": [],
    }
    sources = [entry["source"] for entry in result["extractors"]]
    assert sources == sorted(sources, key=lambda source: source == "project")
    assert [entry["language"] for entry in result["extractors"]].count("bash") == 1
    assert result["project"] == project and result["root"] == str(tmp_path / "pybash")
    assert result["uncovered"] == [] and result["plugin_failures"] == []
    assert json.loads(json.dumps(result)) == result


def test_with_the_pattern_fallback_in_force_it_is_the_one_bash_extractor_listed(tmp_path, kanban, no_pack):
    result = list_extractors(_project(kanban), root=_copy(tmp_path, "pybash"), kanban_root=kanban)
    assert [(entry["name"], entry["mode"]) for entry in result["extractors"]] == [
        ("python_ast", "ast"),
        ("patterns", "patterns"),
    ]


def test_the_listing_order_follows_the_registry_contents_not_the_order_they_registered_in(
    tmp_path, kanban, monkeypatch
):
    load_extractors()
    shipped = REGISTRY.extractors()
    project, root = _project(kanban, "foo_lines"), _copy(tmp_path, "pybash")
    listings = []
    for order in (shipped, tuple(reversed(shipped))):
        registry = ExtractorRegistry(order)
        monkeypatch.setattr(builder, "_registry", lambda given, shared=registry: (given or shared, {}))
        listings.append(list_extractors(project, root=root, kanban_root=kanban))

    assert listings[0] == listings[1]
    listed = [(entry["name"], entry["language"]) for entry in listings[0]["extractors"]]
    generic = listed[2:-1]
    assert listed[:2] + listed[-1:] == [("python_ast", "python"), (_bash_in_force(), "bash"), ("foo_lines", "foo")]
    assert generic == sorted(generic) and {name for name, _language in generic} <= {"generic_treesitter"}


def test_a_language_no_extractor_reads_is_uncovered_with_no_reason(tmp_path, kanban):
    result = list_extractors(_project(kanban), root=_copy(tmp_path, "mixed"), kanban_root=kanban)
    assert result["uncovered"] == [{"language": "ruby", "files": 1, "reason": ""}]


def test_without_the_pack_a_query_language_is_uncovered_for_the_reason_status_gives(tmp_path, kanban, no_pack):
    project, root = _project(kanban), _copy(tmp_path, "c")
    result = list_extractors(project, root=root, kanban_root=kanban)

    assert result["uncovered"] == [{"language": "c", "files": 6, "reason": _PACK_ABSENT}]
    assert not any(entry["name"] == "generic_treesitter" for entry in result["extractors"])
    status = query.status(project, root=root, kanban_root=kanban)
    assert [(item["language"], item["reason"]) for item in status["coverage"]["languages"]] == [("c", _PACK_ABSENT)]


@pytest.mark.parametrize(
    "plugin, failure",
    [
        ("broken_import", ("broken_import", "import", _IMPORT_ERROR)),
        (
            "py_claimer",
            (
                "py_claimer",
                "register",
                "extractor 'py_lines' claims extension '.py', which the shipped extractor 'python_ast' holds; "
                "shipped extractors keep their claims",
            ),
        ),
    ],
)
def test_a_failed_plugin_is_one_failure_with_its_reason_and_lists_no_extractor(tmp_path, kanban, plugin, failure):
    project = _project(kanban, "foo_lines", plugin)
    result = list_extractors(project, root=_copy(tmp_path, "mixed"), kanban_root=kanban)

    assert [(f["plugin"], f["stage"], f["error"]) for f in result["plugin_failures"]] == [failure]
    assert result["plugin_failures"][0]["path"] == str(
        kanban / "projects" / project / "codegraph" / "extractors" / f"{plugin}.py"
    )
    assert [entry["name"] for entry in result["extractors"] if entry["source"] == "project"] == ["foo_lines"]
    assert _by_name(result)[("python_ast", "python")]["source"] == "shipped"


def test_the_listing_never_builds_and_answers_the_same_whatever_the_graph(tmp_path, kanban):
    project, root = _project(kanban, "foo_lines"), _copy(tmp_path, "mixed")
    cache = kanban / "projects" / project / "codegraph" / "roots"

    unbuilt = list_extractors(project, root=root, kanban_root=kanban)
    assert not cache.exists()
    assert builder.cold_build(project, root, kanban_root=kanban).built
    graph_files = sorted(path.name for path in cache.rglob("*"))
    assert list_extractors(project, root=root, kanban_root=kanban) == unbuilt
    assert sorted(path.name for path in cache.rglob("*")) == graph_files

    (kanban / "projects" / project / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    assert list_extractors(project, root=root, kanban_root=kanban) == unbuilt
