"""Tests of pgai_agent_kanban/codegraph/builder.py: which files a build indexes, what a refresh keeps, reads and removes."""

from __future__ import annotations

import ast
import collections
import json
import os
import pathlib
import sqlite3
from collections.abc import Callable

import pytest

from pgai_agent_kanban.codegraph import builder, query
from pgai_agent_kanban.codegraph.model import NodeKind
from pgai_agent_kanban.codegraph.store import SCHEMA_VERSION, GraphStore
from tests.fixtures.codegraph_checkout import snapshot, write_tree
from tests.fixtures.throwaway_repo import ThrowawayRepo

PROJECT = "project-a"
MODULE = "def work():\n    return 1\n"
LONG_AGO = 1_600_000_000


@pytest.fixture
def checkout(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """An empty checkout root outside any git work tree, wherever the test's temp directory lies."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "checkout"
    root.mkdir()
    return root


def indexed_files(build: builder.BuildResult) -> set[str]:
    """The files the graph *build* wrote holds."""
    with GraphStore(build.graph) as store:
        return {record.path for record in store.files()}


def graph_content(build: builder.BuildResult) -> dict[str, object]:
    """Everything the graph *build* wrote says about the tree, in an order of its own."""
    with GraphStore(build.graph) as store:
        return {
            "files": sorted(map(repr, store.files())),
            "nodes": sorted(map(repr, store.nodes())),
            "edges": sorted(map(repr, store.edges())),
            "ranks": sorted((name, round(rank, 9)) for name, rank in store.ranks()),
            "doc mentions": sorted(map(repr, store.doc_mentions())),
            "unresolved doc paths": sorted(map(repr, store.unresolved_mentions())),
            "census": build.census,
            "state": build.verdict,
        }


def hit_files(result: dict[str, object]) -> set[str]:
    """The files the hits of a question's *result* are in."""
    return {hit["file"] for hit in result["hits"]}


# -- which files a build indexes ----------------------------------------------


@pytest.mark.rule("CG-01")
def test_a_build_in_git_indexes_tracked_and_unignored_files_only(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
) -> None:
    throwaway_repo.commit("tracked.py", MODULE)
    write_tree(
        throwaway_repo.tree,
        {
            ".gitignore": "ignored.py\nbuilt/\n",
            "ignored.py": MODULE,
            "built/out.py": MODULE,
            "untracked.py": MODULE,
        },
    )
    (throwaway_repo.tree / "link.py").symlink_to("tracked.py")

    build = builder.cold_build(PROJECT, throwaway_repo.tree, kanban_root=two_project_root)

    assert indexed_files(build) == {"tracked.py", "untracked.py"}


@pytest.mark.rule("CG-01")
def test_a_build_outside_git_walks_the_root_without_caches_virtual_environments_and_symlinks(
    two_project_root: pathlib.Path, checkout: pathlib.Path
) -> None:
    write_tree(
        checkout,
        {
            "top.py": MODULE,
            "pkg/deep/inner.py": MODULE,
            "pkg/__pycache__/cached.py": MODULE,
            "web/node_modules/lib/tool.py": MODULE,
            ".venv/lib/site.py": MODULE,
            "custom-env/pyvenv.cfg": "home = /usr/bin\n",
            "custom-env/lib/site.py": MODULE,
            "../elsewhere/outside.py": MODULE,
        },
    )
    (checkout / "link.py").symlink_to("top.py")
    (checkout / "linked").symlink_to("../elsewhere", target_is_directory=True)

    build = builder.cold_build(PROJECT, checkout, kanban_root=two_project_root)

    assert indexed_files(build) == {"top.py", "pkg/deep/inner.py"}


# -- an unavailable graph, and a cache of another schema version ---------------


@pytest.mark.rule("CG-04")
def test_a_refresh_of_an_unavailable_graph_leaves_only_the_verdict_of_that_root(
    two_project_root: pathlib.Path, checkout: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    other = tmp_path / "other"
    write_tree(checkout, {"mod.py": MODULE})
    write_tree(other, {"mod.py": MODULE})
    for root in (checkout, other):
        builder.cold_build(PROJECT, root, kanban_root=two_project_root)
    with (two_project_root / "projects" / PROJECT / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[codegraph]\nenabled = false\n")

    builder.refresh(PROJECT, checkout, kanban_root=two_project_root)

    location = builder.locate(PROJECT, checkout, kanban_root=two_project_root)
    assert [path.name for path in location.graph_dir.iterdir()] == ["verdict.json"]
    verdict = json.loads(location.verdict_path.read_text(encoding="utf-8"))
    assert (verdict["root"], verdict["state"]["state"]) == (
        str(checkout),
        "unavailable",
    )
    # The other root's graph and its line in the index are not this refresh's to remove.
    assert [entry.root for entry in builder.read_index(location.index_path)] == [str(other)]
    assert builder.locate(PROJECT, other, kanban_root=two_project_root).graph_path.is_file()


@pytest.mark.rule("CG-04")
@pytest.mark.parametrize("version", [SCHEMA_VERSION - 1, SCHEMA_VERSION + 1], ids=["older", "newer"])
def test_a_refresh_rebuilds_a_cache_of_another_schema_version(
    two_project_root: pathlib.Path, checkout: pathlib.Path, version: int
) -> None:
    write_tree(checkout, {"mod.py": MODULE})
    first = builder.cold_build(PROJECT, checkout, kanban_root=two_project_root)
    expected = graph_content(first)
    with sqlite3.connect(first.graph) as cache:
        cache.execute("UPDATE nodes SET name = 'stale', qualified_name = 'mod.stale' WHERE name = 'work'")
        cache.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(version),))
    cache.close()

    again = builder.refresh(PROJECT, checkout, kanban_root=two_project_root)

    # The unchanged file is read again and nothing of the old cache is left.
    assert again.extracted == ("mod.py",)
    assert graph_content(again) == expected


# -- a refresh -----------------------------------------------------------------

TREE = {
    "README.md": "Call `area` from `lib/common.sh`, not `lib/gone.sh`.\n",
    "pkg/__init__.py": "from .shapes import area as surface\n",
    "pkg/shapes.py": "def area(w, h):\n    return w * h\n\n\ndef volume(w, h, d):\n    return area(w, h) * d\n",
    "app.py": "from pkg import surface\nfrom pkg.shapes import volume\n\n\ndef main():\n    surface(1, 2)\n    volume(1, 2, 3)\n",
    "tests/test_shapes.py": "from pkg.shapes import area\n\n\ndef test_area():\n    assert area(1, 2) == 2\n",
    "lib/common.sh": "greet() {\n  echo hello\n}\n",
    "bin/run.sh": 'source "$(dirname "$0")/../lib/common.sh"\ngreet\n',
}


@pytest.mark.rule("CG-05")
@pytest.mark.parametrize(
    ("edit", "read"),
    [
        pytest.param({}, set(), id="nothing changed"),
        pytest.param(
            {"app.py": TREE["app.py"] + "\n\ndef extra():\n    main()\n"},
            {"app.py"},
            id="a file edited",
        ),
        pytest.param(
            {"pkg/shapes.py": TREE["pkg/shapes.py"].replace("def area", "def size")},
            {"pkg/shapes.py"},
            id="a definition other files call renamed",
        ),
        pytest.param(
            {"lib/common.sh": None, "lib/words.sh": TREE["lib/common.sh"]},
            {"lib/words.sh"},
            id="a definition moved to a new file",
        ),
        pytest.param(
            {"pkg/__init__.py": "from .shapes import volume as surface\n"},
            {"pkg/__init__.py"},
            id="a re-export pointed elsewhere",
        ),
    ],
)
def test_a_refresh_reads_only_the_changed_files_and_gives_the_graph_of_a_cold_build(
    two_project_root: pathlib.Path,
    checkout: pathlib.Path,
    edit: dict[str, str | None],
    read: set[str],
) -> None:
    write_tree(checkout, TREE)
    builder.cold_build(PROJECT, checkout, kanban_root=two_project_root)
    write_tree(checkout, edit)

    refreshed = builder.refresh(PROJECT, checkout, kanban_root=two_project_root)
    kept = graph_content(refreshed)
    cold = builder.cold_build(PROJECT, checkout, kanban_root=two_project_root)

    assert set(refreshed.extracted) == read
    assert kept == graph_content(cold)


@pytest.mark.rule("CG-05")
def test_the_graph_holds_as_many_definitions_as_the_source_has(
    two_project_root: pathlib.Path, checkout: pathlib.Path
) -> None:
    source = (
        "import functools\n\n\n"
        "class Box:\n"
        "    class Lid:\n        def lift(self):\n            pass\n\n"
        "    @property\n    def size(self):\n        return 1\n\n"
        "    @size.setter\n    def size(self, value):\n        pass\n\n\n"
        "if functools:\n    def pick():\n        pass\n"
        "else:\n    def pick():\n        pass\n\n\n"
        "async def fetch():\n    def inner():\n        pass\n    return inner\n\n\n"
        "def test_box():\n    assert Box\n"
    )
    write_tree(checkout, {"box.py": source})
    written = collections.Counter(
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    )

    build = builder.cold_build(PROJECT, checkout, kanban_root=two_project_root)

    definitions = {NodeKind.FUNCTION, NodeKind.METHOD, NodeKind.CLASS, NodeKind.TEST}
    with GraphStore(build.graph) as store:
        held = collections.Counter(node.name for node in store.nodes() if node.kind in definitions)
    assert held == written


@pytest.fixture
def build_and_refresh(two_project_root: pathlib.Path, checkout: pathlib.Path) -> Callable[[dict[str, str], str], None]:
    """Build the graph of a tree, then refresh it after an edit that moves no definition of the named file."""

    def run(files: dict[str, str], edited: str) -> None:
        write_tree(checkout, files)
        assert builder.cold_build(PROJECT, checkout, kanban_root=two_project_root).built
        write_tree(checkout, {edited: files[edited] + "\n# a remark\n"})
        assert builder.refresh(PROJECT, checkout, kanban_root=two_project_root).extracted == (edited,)

    return run


@pytest.mark.rule("CG-05")
def test_a_module_in_a_source_folder_without_init_keeps_its_callers_and_tests(
    two_project_root: pathlib.Path,
    checkout: pathlib.Path,
    build_and_refresh: Callable[[dict[str, str], str], None],
) -> None:
    build_and_refresh(
        {
            "src/shapes.py": "def area(w, h):\n    return w * h\n",
            "tools/report.py": "from shapes import area\n\n\ndef report():\n    return area(1, 2)\n",
            "tests/test_shapes.py": "import shapes\n\n\ndef test_area():\n    assert shapes.area(1, 2) == 2\n",
        },
        "src/shapes.py",
    )

    where = {"root": checkout, "kanban_root": two_project_root}
    assert "tools/report.py" in hit_files(query.callers(PROJECT, "area", **where))
    assert hit_files(query.tests_for(PROJECT, "area", **where)) == {"tests/test_shapes.py"}


@pytest.mark.rule("CG-05")
@pytest.mark.parametrize(
    ("package", "caller"),
    [
        pytest.param(
            "from .impl import work as run\n",
            "from pkg import run\n\n\ndef main():\n    run()\n",
            id="from-import as",
        ),
        pytest.param(
            "import pkg.impl as engine\n",
            "from pkg import engine\n\n\ndef main():\n    engine.work()\n",
            id="import as",
        ),
        pytest.param(
            "from .impl import *\n",
            "from pkg import work\n\n\ndef main():\n    work()\n",
            id="star import",
        ),
    ],
)
def test_a_reexported_function_keeps_the_callers_that_use_the_reexport(
    two_project_root: pathlib.Path,
    checkout: pathlib.Path,
    build_and_refresh: Callable[[dict[str, str], str], None],
    package: str,
    caller: str,
) -> None:
    build_and_refresh(
        {"pkg/__init__.py": package, "pkg/impl.py": MODULE, "app.py": caller},
        "pkg/impl.py",
    )

    result = query.callers(PROJECT, "pkg.impl.work", root=checkout, kanban_root=two_project_root)

    assert ("main", "app.py") in {(hit["name"], hit["file"]) for hit in result["hits"]}


@pytest.mark.rule("CG-05")
def test_a_script_that_runs_its_namesake_outside_the_checkout_does_not_call_itself(
    two_project_root: pathlib.Path,
    checkout: pathlib.Path,
    build_and_refresh: Callable[[dict[str, str], str], None],
) -> None:
    build_and_refresh(
        {
            "bin/deploy.sh": "#!/usr/bin/env bash\nbash /opt/tools/deploy.sh\n",
            "bin/all.sh": "bash bin/deploy.sh\n",
        },
        "bin/deploy.sh",
    )

    result = query.callers(PROJECT, "bin/deploy.sh", root=checkout, kanban_root=two_project_root)

    assert hit_files(result) == {"bin/all.sh"}


# -- the checkout is left alone ------------------------------------------------


@pytest.mark.rule("CG-12")
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(builder.cold_build, id="cold build"),
        pytest.param(builder.refresh, id="refresh"),
        pytest.param(builder.rebuild, id="rebuild"),
    ],
)
def test_a_build_writes_nothing_inside_the_checkout(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    build: Callable[..., builder.BuildResult],
) -> None:
    tree = throwaway_repo.tree
    write_tree(tree, TREE)
    throwaway_repo.commit("kept.py", MODULE)
    if build is not builder.cold_build:
        builder.cold_build(PROJECT, tree, kanban_root=two_project_root)
    write_tree(
        tree,
        {"app.py": TREE["app.py"] + "\n\ndef extra():\n    main()\n", "new.py": MODULE},
    )
    # Same content under another time: a git that may write the index records the new time in it.
    os.utime(tree / "kept.py", (LONG_AGO, LONG_AGO))
    before = snapshot(tree)

    result = build(PROJECT, tree, kanban_root=two_project_root)

    assert {"app.py", "new.py"} <= set(result.extracted)
    assert snapshot(tree) == before


@pytest.mark.rule("CG-12")
def test_a_build_whose_cache_would_lie_inside_the_checkout_is_refused_and_writes_nothing(
    two_project_root: pathlib.Path,
) -> None:
    write_tree(two_project_root, {"app.py": MODULE})
    before = snapshot(two_project_root)

    with pytest.raises(builder.BuildRefused):
        builder.cold_build(PROJECT, two_project_root, kanban_root=two_project_root)

    assert snapshot(two_project_root) == before
