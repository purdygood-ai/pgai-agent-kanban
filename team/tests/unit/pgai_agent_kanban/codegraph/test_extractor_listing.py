"""Tests of pgai_agent_kanban/codegraph/extractor_listing.py: which extractors read a checkout, and what none reads."""

from __future__ import annotations

import json
import pathlib
import sys
from collections.abc import Iterator
from typing import Any

import pytest

import pgai_agent_kanban.api.app  # noqa: F401 -- loaded once here, not inside the first test's time
from pgai_agent_kanban.codegraph import builder, query
from pgai_agent_kanban.codegraph.__main__ import main
from pgai_agent_kanban.codegraph.extractor_listing import list_extractors
from pgai_agent_kanban.codegraph.extractors import bash_patterns, python_ast
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractorRegistry
from tests.fixtures.route_cli_parity import build_api_client
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.codegraph_checkout import snapshot, write_tree

PROJECT = "project-a"
EXTRACTORS = "pgai_agent_kanban.codegraph.extractors"

FOO_PLUGIN = """\
class FooLines(Extractor):
    name = "foo_lines"
    language = "foo"
    extensions = (".foo",)

    def extract(self, path, data):
        return ExtractResult([Node(NodeKind.FILE, path, path, path, 1, line_count(data), self.language)])


EXTRACTOR = FooLines()
"""
TREE = {
    "shapes.py": "def area(w, h):\n    return w * h\n",
    "sides.py": "def sides():\n    return 4\n",
    "run.sh": "greet() {\n  echo hello\n}\n",
    "notes.foo": "def one\n",
    "report.rb": "puts 1\n",
    "tally.c": "int one;\n",
    "count.c": "int two;\n",
    "README.md": "# Not source\n",
}


@pytest.fixture(autouse=True)
def no_grammars(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A host with neither the bash grammar nor the language pack, whatever this one has installed."""
    for name in ("tree_sitter_bash", "tree_sitter_language_pack"):
        monkeypatch.setitem(sys.modules, name, None)
    for name in ("bash_treesitter", "generic_treesitter"):
        monkeypatch.delitem(sys.modules, f"{EXTRACTORS}.{name}", raising=False)
    registered = REGISTRY.copy()
    REGISTRY.restore(ExtractorRegistry([python_ast.EXTRACTOR, bash_patterns.EXTRACTOR]))
    yield
    REGISTRY.restore(registered)


@pytest.fixture
def project(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> pathlib.Path:
    """The project's directory: its dev tree holds TREE, it has one plugin, and no graph is built."""
    monkeypatch.setenv("KANBAN_ROOT", str(two_project_root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    monkeypatch.delenv("PGAI_TASK_ID", raising=False)
    write_tree(throwaway_repo.tree, TREE)
    directory = two_project_root / "projects" / PROJECT
    cfg = (directory / "project.cfg").read_text(encoding="utf-8")
    cfg = cfg.replace("dev_tree_path = /dev/null", f"dev_tree_path = {throwaway_repo.tree}")
    cfg += "\n[codegraph]\nmin_coverage_pct = 0\n"  # the unread files never rule the graph out
    write_tree(directory, {"project.cfg": cfg, "codegraph/extractors/foo_lines.py": FOO_PLUGIN})
    return directory


def readers(listing: dict[str, Any]) -> dict[str, tuple[str, str, list[str]]]:
    """Each listed language with its extractor's source, its plugin and the extensions it claims."""
    entries = listing["extractors"]
    found = {entry["language"]: (entry["source"], entry["plugin"], entry["extensions"]) for entry in entries}
    assert len(found) == len(entries), f"a language is listed twice: {entries}"
    return found


def uncovered(listing: dict[str, Any]) -> dict[str, tuple[int, str]]:
    """Each language no extractor reads with its number of files and the reason."""
    return {entry["language"]: (entry["files"], entry["reason"]) for entry in listing["uncovered"]}


READERS = {
    "python": ("shipped", "", [".py", ".pyi"]),
    "bash": ("shipped", "", [".bash", ".sh"]),
    "foo": ("project", "foo_lines", [".foo"]),
}
UNCOVERED = {"c": (2, "language pack not installed"), "ruby": (1, "")}


# -- what is listed ----------------------------------------------------------------


@pytest.mark.rule("CG-13")
@pytest.mark.parametrize(
    ("setting", "outcome"),
    [
        pytest.param(None, "not_built", id="no graph"),
        pytest.param("enabled = true", "answered", id="a graph"),
        pytest.param("enabled = false", "unavailable", id="enabled = false"),
    ],
)
def test_the_listing_is_the_same_in_every_state_of_the_graph_and_writes_nothing(
    project: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    setting: str | None,
    outcome: str,
) -> None:
    if setting is not None:
        with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
            cfg.write(f"{setting}\n")
        builder.cold_build(PROJECT)
    assert query.status(PROJECT)["outcome"] == outcome
    before = snapshot(project), snapshot(throwaway_repo.tree)

    listing = list_extractors(PROJECT)

    assert readers(listing) == READERS
    assert uncovered(listing) == UNCOVERED
    assert listing["plugin_failures"] == []
    assert (snapshot(project), snapshot(throwaway_repo.tree)) == before


@pytest.mark.rule("CG-13")
@pytest.mark.parametrize(
    ("plugin", "stage", "named"),
    [
        pytest.param(
            "raise RuntimeError('half written')\n",
            "import",
            "half written",
            id="raises",
        ),
        pytest.param("READER = None\n", "import", "EXTRACTOR", id="declares no extractor"),
        pytest.param(
            FOO_PLUGIN.replace("foo", "bar").replace(".bar", ".py"),
            "register",
            ".py",
            id="claims .py",
        ),
    ],
)
def test_a_project_extractor_that_fails_to_load_is_listed_as_a_failure(
    project: pathlib.Path, plugin: str, stage: str, named: str
) -> None:
    path = project / "codegraph" / "extractors" / "broken.py"
    path.write_text(plugin, encoding="utf-8")

    listing = list_extractors(PROJECT)

    assert readers(listing) == READERS
    [failure] = listing["plugin_failures"]
    assert (failure["plugin"], failure["path"], failure["stage"]) == (
        "broken",
        str(path),
        stage,
    )
    assert named in failure["error"]


@pytest.mark.rule("CG-13")
def test_bash_is_read_by_patterns_without_its_grammar_and_status_says_so(
    project: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    builder.cold_build(PROJECT)

    modes = {entry["language"]: entry["mode"] for entry in list_extractors(PROJECT)["extractors"]}
    assert modes["bash"] == "patterns"
    assert [hit["name"] for hit in query.where(PROJECT, "greet")["hits"]] == ["greet"]
    assert main(["--project", PROJECT, "status"]) == 0
    assert "bash: patterns," in capsys.readouterr().out


# -- the two ways to ask -------------------------------------------------------------


@pytest.mark.rule("CG-13")
def test_the_json_listing_is_the_object_of_the_rest_route(
    project: pathlib.Path,
    two_project_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_tree(
        project,
        {"codegraph/extractors/broken.py": "raise RuntimeError('half written')\n"},
    )

    assert main(["--project", PROJECT, "extractors", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    response = build_api_client(two_project_root).get(f"/projects/{PROJECT}/codegraph/extractors")

    assert response.status_code == 200
    body = response.json()
    assert body.pop("warnings") == []  # the one key the route adds
    assert body == printed
    assert readers(printed) == READERS
