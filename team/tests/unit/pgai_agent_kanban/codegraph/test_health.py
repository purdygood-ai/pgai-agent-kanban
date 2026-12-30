"""Tests of pgai_agent_kanban/codegraph/health.py: what the check repairs and removes, and the inbox entry it drives."""

from __future__ import annotations

import json
import pathlib
import shutil

import pytest

from pgai_agent_kanban.codegraph import builder, health, health_inbox, query
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.codegraph_checkout import write_tree

PROJECT = "project-a"
FAILING_BUILDS = {"refresh": ["false"], "rebuild": ["false"]}


@pytest.fixture
def dev_tree(two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo) -> ThrowawayRepo:
    """The project's dev tree, holding one module; no graph of it is built."""
    cfg = two_project_root / "projects" / PROJECT / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    text = text.replace("dev_tree_path = /dev/null", f"dev_tree_path = {throwaway_repo.tree}")
    cfg.write_text(text, encoding="utf-8")
    throwaway_repo.commit("shapes.py", "def area(w, h):\n    return w * h\n")
    return throwaway_repo


def run_check(kanban_root: pathlib.Path, capsys: pytest.CaptureFixture[str], *flags: str) -> tuple[int, dict]:
    """The exit code and the record of one run of the check's command line."""
    capsys.readouterr()
    code = health.main(["--project", PROJECT, "--kanban-root", str(kanban_root), *flags])
    return code, json.loads(capsys.readouterr().out)


def cache_of(kanban_root: pathlib.Path) -> builder.CacheLocation:
    """Where the graph of the project's dev tree lives."""
    return builder.locate(PROJECT, kanban_root=kanban_root)


# -- repairs -------------------------------------------------------------------


@pytest.mark.rule("CG-09")
@pytest.mark.parametrize("fault", ["never built", "behind the dev tree", "unreadable"])
def test_a_graph_a_build_can_fix_is_repaired(
    two_project_root: pathlib.Path,
    dev_tree: ThrowawayRepo,
    capsys: pytest.CaptureFixture[str],
    fault: str,
) -> None:
    if fault != "never built":
        builder.cold_build(PROJECT, kanban_root=two_project_root)
    if fault == "unreadable":
        cache_of(two_project_root).graph_path.write_bytes(b"not a graph")
    head = dev_tree.commit("extra.py", "def added():\n    return 1\n")

    code, record = run_check(two_project_root, capsys)

    assert (code, record["verdict"]) == (0, "repaired")
    status = query.status(PROJECT, kanban_root=two_project_root)
    assert (status["state"], status["commit"]) == ("available", head)
    assert query.where(PROJECT, "added", kanban_root=two_project_root)["outcome"] == "answered"


@pytest.mark.rule("CG-09")
def test_a_repair_past_the_time_box_is_stopped_and_leaves_the_previous_graph(
    two_project_root: pathlib.Path, dev_tree: ThrowawayRepo
) -> None:
    builder.cold_build(PROJECT, kanban_root=two_project_root)
    graph = cache_of(two_project_root).graph_path
    before = graph.read_bytes()
    dev_tree.commit("extra.py", "def added():\n    return 1\n")
    with (two_project_root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[codegraph]\ndispatch_build_seconds = 1\n")
    stuck = ["bash", "-c", "exec tail -f /dev/null"]

    record = health.check(
        PROJECT,
        kanban_root=two_project_root,
        build_commands={"refresh": stuck, "rebuild": stuck},
    ).to_dict()

    assert (record["verdict"], record["failing_probe"]) == ("degraded", "current")
    assert [repair["outcome"] for repair in record["repairs"]] == ["failed"]
    assert "build exceeded 1 s" in record["repairs"][0]["reason"]
    assert graph.read_bytes() == before


@pytest.mark.rule("CG-09")
def test_a_build_in_progress_is_reported_and_nothing_is_repaired(
    two_project_root: pathlib.Path,
    dev_tree: ThrowawayRepo,
    process_holder: ProcessHolder,
    capsys: pytest.CaptureFixture[str],
) -> None:
    graph_dir = cache_of(two_project_root).graph_dir
    build = process_holder.start(["bash", "-c", "read -r _", "code-graph.sh", "rebuild"])
    write_tree(graph_dir, {f"graph.sqlite.building-{build.pid}": "half a graph"})

    code, record = run_check(two_project_root, capsys)

    assert (code, record["verdict"], record["repairs"]) == (0, "build in progress", [])
    assert [path.name for path in graph_dir.iterdir()] == [f"graph.sqlite.building-{build.pid}"]


# -- caches of roots that are gone -----------------------------------------------


@pytest.mark.rule("CG-09")
def test_the_sweep_removes_only_the_caches_whose_root_is_gone(
    two_project_root: pathlib.Path,
    dev_tree: ThrowawayRepo,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gone, kept = tmp_path / "gone", tmp_path / "kept"
    caches = {}
    for root in (gone, kept, dev_tree.tree):
        write_tree(root, {"mod.py": "def work():\n    return 1\n"})
        caches[root] = pathlib.Path(builder.cold_build(PROJECT, root, kanban_root=two_project_root).graph).parent
    shutil.rmtree(gone)

    code, record = run_check(two_project_root, capsys, "--sweep")

    assert (code, record["orphans_swept"]) == (0, 1)
    assert {root for root, cache in caches.items() if cache.exists()} == {
        kept,
        dev_tree.tree,
    }
    index = builder.read_index(cache_of(two_project_root).index_path)
    assert {entry.root for entry in index} == {str(kept), str(dev_tree.tree)}


# -- the inbox entry -------------------------------------------------------------


@pytest.mark.rule("CG-09")
def test_a_degraded_graph_has_one_inbox_entry_which_closes_once_it_is_healthy(
    two_project_root: pathlib.Path,
    dev_tree: ThrowawayRepo,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def sweep(**builds: object) -> tuple[str, list[str], list[str]]:
        """One check, then its inbox step: the verdict and the sources of the open and the closed entries."""
        record = health.check(PROJECT, kanban_root=two_project_root, **builds)
        assert health_inbox.main(["--project", PROJECT, "--kanban-root", str(two_project_root)]) == 0
        found = inbox.read_inbox(OpsContext(kanban_root=two_project_root), PROJECT)
        return (
            record.verdict,
            [entry.source for entry in found.open],
            [entry.source for entry in found.done],
        )

    entry = "code-graph-health"

    assert sweep(build_commands=FAILING_BUILDS) == ("degraded", [entry], [])
    assert sweep(build_commands=FAILING_BUILDS) == ("degraded", [entry], [])
    assert sweep() == ("repaired", [], [entry])
    assert sweep() == ("healthy", [], [entry])
