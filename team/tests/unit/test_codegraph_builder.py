"""
test_codegraph_builder.py
=========================
Unit tests for pgai_agent_kanban.codegraph.builder — cold build, refresh and
rebuild of a checkout root's graph into the per-project cache:

  - A cold build of a git checkout lists tracked and untracked-not-ignored
    files; outside git it walks the root, skipping .git, __pycache__,
    node_modules and virtual environments. It writes graph.sqlite under
    roots/<root-hash>/ and a roots/index.tsv line naming the root, its commit
    and the build time.
  - Nothing is written inside the checkout root: git status stays empty after
    cold build, refresh and rebuild, and the work tree is byte-identical.
  - Refresh re-extracts only files whose sha256 changed and adds new ones,
    and every file whose extractor's code changed: a file of the shipped
    extractor package edited with no schema change, a project plugin
    edited to emit another name (where answers the new name, not the old),
    a package module an extractor imports (model.py, with is_test_path
    changed: the unchanged file is read again as a test), or a helper a
    plugin imports from its own folder (a folder file it does not import
    reads nothing again); a new version of a grammar library changes the
    fingerprint of the extractor importing it alone; with nothing changed
    it reads no file again. A caller in tools/a.py of
    helpers.util.f, added to tools/helpers/util.py after the build, is
    linked by refresh with the edges a rebuild gives;
    after a deletion and a rename no row of the deleted path remains and the
    renamed file's symbols sit under the new path only; a refreshed graph
    equals a cold build of the same tree. A refresh or a rebuild that fails
    part-way leaves the earlier graph's rows unchanged and no scratch file
    beside it. Rebuild builds the graph again and drops the old graph's
    journal file. Every build removes the scratch files beside the graph
    whose process has exited or is not a code-graph build by its command
    line, and keeps one a running build writes. A cold build and a rebuild
    record their
    seconds in meta; a refresh keeps the value it found.
  - Every node a build stores carries the rank the rank module gives the
    stored graph; two cold builds of byte-identical copies, and a refresh
    after touching a file without changing it, store identical ranks. A
    cache stamped with the previous schema version is rebuilt in full by the
    next refresh, which exits 0, and questions are answered afterwards.
  - A build stores each Python definition's signature and docstring first
    line and each bash function's header-comment first line, and reads them
    back; with the pattern and the tree-sitter bash extractor alike, the same
    values. Module, script and external nodes store neither.
  - Cross-file references resolve: a bash call to another file's function, a
    sourced path with a root-unique literal file name, an imported Python name;
    an ambiguous path stays unresolved and a name defined nowhere is external.
    A Python name imported through a package re-export (relative, as an
    attribute, through two re-exports, a class member) resolves to the
    definition; an import cycle and a name the package does not import stay
    unresolved. A refresh after a re-export is added, removed, redirected or
    chained, or after the re-exported definition is removed or added, gives
    the rows a rebuild gives.
  - A Python file the parser rejects is not indexed: coverage 7 of 8 with
    the parser's message as the language reason, meta unread naming the file,
    the same rows and census as a rebuild, and covered again once it parses.
    Below min_coverage_pct the graph is unavailable with the file recorded in
    verdict.json, and assess(last_build) agrees. Five rejected files list
    three reasons and count the other two.
  - Each files row carries lines, code lines and is_test equal to an
    independent count; editing one file changes only that row.
  - A malformed project, an unconfigured or relative root, a missing root and
    a cache inside the root are refused before anything is written. The
    unconfigured-root remedy is a sed or printf edit of the project's config
    that, run in a shell, sets dev_tree_path to the example /srv/checkout;
    the cache-inside-root remedy is the installed code-graph.sh refreshing
    the project's own dev tree, else /srv/checkout. Neither names the tree
    PGAI_DEV_TREE_PATH or kanban.cfg [paths] dev_tree_path names.
  - Each build records the census (per language covered and uncovered files,
    the bash mode, the test node count) and the state in meta. An unavailable
    state (main language uncovered, enabled = false, an invalid setting)
    builds nothing, writes no graph.sqlite and deletes an earlier graph of the
    root with its index line; it records its verdict and census in the root's
    verdict.json, the only file it leaves, and a later build that is offered
    deletes that record. assess() decides the state and writes nothing.
  - The doc pass (on the pydocs fixture as a git checkout): a cold build
    writes the doc tables the doc-link module computes and records the docs
    state with its figures, and two cold builds of the same tree dump
    byte-identical doc tables. After editing a doc, editing a source file,
    making a bare name ambiguous and deleting a file a doc names (and the doc
    and source edits in both orders), refresh gives the doc tables a cold
    build of the resulting tree gives. With doc links on, off, and the pass
    shimmed to raise, to fail its write, or to meet an unreadable doc, the
    files, nodes and edges dumps, the census, the state and the ranks are
    the same on cold build, refresh and rebuild; off records off and failures
    record not indexed with the reason, each with empty doc tables. An invalid
    doc_paths or doc_exclude warns once per build and uses the default. A
    cache of the previous schema version gets its doc tables from the next
    refresh, a cold build.
  - remove_root takes one root's directory and index.tsv line out (of one
    project, or of every project), whether or not the root still exists, and
    leaves other roots alone; sweep_missing_roots removes only the caches
    whose recorded root is an absolute path that is gone, and its dry run
    deletes nothing. A cache that cannot be removed keeps its index line.
  - In a sandbox root, teardown_task_worktree (worktree.sh) removes the torn-
    down worktree's cache and keeps the dev tree's cache and the feature
    branch; without a cache of the worktree it returns and prints exactly
    what it did before, and a removal failure leaves its result unchanged.
    cleanup.sh reports one cache removed for a root deleted by hand, keeps
    the live root's cache, and under --dry-run reports the same count.
  - Project plugins (fixtures under team/tests/fixtures/codegraph/plugins/,
    copied into a project with a generated name): the .foo plugin indexes the
    root's .foo files, and a registry passed in loads no plugin. A plugin that
    fails to import, is refused .py, or raises on every .bar file is one
    entry per build in the result and in meta, on cold build, refresh and
    rebuild alike; its files are unparsed and uncovered in the recorded
    census, a refresh tries them again, and the Python and bash rows equal a
    build with no plugin. Of two projects built in one process only the one
    with the plugin indexes .foo, and the shared REGISTRY is unchanged. A
    failure that leaves the main language uncovered builds nothing and
    records the failure in verdict.json. remove_root, the sweep and
    cleanup.sh leave codegraph/extractors/ as it was.
  - A submodule and an untracked nested repository are listed as unread
    directories, never their files, and recorded in meta
    unread_directories; a checkout with neither and a walked tree record
    none. meta partly_read keeps the error spans of files a refresh did not
    read again and replaces those of files it did.

The checkout is a copy of team/tests/fixtures/codegraph/pybash made into a git
repository under tmp_path (the census tests also walk plain copies of the
mixed and main_uncovered fixtures); every kanban root is a throwaway directory under
tmp_path passed explicitly (the autouse sandbox in tests/conftest.py repoints
the root variables too).
"""

from __future__ import annotations

import builtins
import collections
import hashlib
import importlib.metadata
import json
import os
import pathlib
import shlex
import shutil
import sqlite3
import subprocess
import sys
import uuid

import pytest

from pgai_agent_kanban.codegraph import __main__ as cli
from pgai_agent_kanban.codegraph import builder, census, doclinks, query, rank
from pgai_agent_kanban.codegraph.census import DocLinkSettings
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractorRegistry
from pgai_agent_kanban.codegraph.extractors import python_ast
from pgai_agent_kanban.codegraph.extractors.bash_patterns import BashPatternExtractor
from pgai_agent_kanban.codegraph.extractors.plugins import no_plugins
from pgai_agent_kanban.codegraph.extractors.python_ast import PythonAstExtractor
from pgai_agent_kanban.codegraph.model import (
    Census,
    EdgeKind,
    GraphState,
    LanguageCoverage,
    Node,
    NodeKind,
    UNPARSED,
    StateVerdict,
)
from pgai_agent_kanban.codegraph.store import SCHEMA_VERSION, GraphStore
from pgai_agent_kanban.lib.dev_tree import project_dev_tree
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_FIXTURE = _FIXTURES / "pybash"
_SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "scripts"
_PROJECT = "sample"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout


def _make_kanban(path: pathlib.Path) -> pathlib.Path:
    (path / "projects" / _PROJECT).mkdir(parents=True)
    return path


def _install_verbs(kanban: pathlib.Path) -> None:
    """Lay the repository's scripts where an installed kanban root keeps them, so a remedy naming one can run."""
    (kanban / "scripts").symlink_to(_SCRIPTS, target_is_directory=True)


def _first_word_is_a_command(remedy: str) -> bool:
    """True when the remedy's first shell word is an executable on PATH or an executable file."""
    return shutil.which(shlex.split(remedy)[0]) is not None


def _set_kanban_dev_trees(
    monkeypatch, tmp_path: pathlib.Path, kanban: pathlib.Path, tiers: tuple[str, ...]
) -> list[pathlib.Path]:
    """Name an existing directory as the kanban-wide dev tree in each of *tiers* (``env``: ``PGAI_DEV_TREE_PATH``;
    ``kanban.cfg``: ``[paths] dev_tree_path``), and clear the variable otherwise; the directories named."""
    monkeypatch.delenv("PGAI_DEV_TREE_PATH", raising=False)
    trees = []
    if "env" in tiers:
        trees.append(tmp_path / "env-devtree")
        trees[-1].mkdir()
        monkeypatch.setenv("PGAI_DEV_TREE_PATH", str(trees[-1]))
    if "kanban.cfg" in tiers:
        trees.append(tmp_path / "kanban-devtree")
        trees[-1].mkdir()
        (kanban / "kanban.cfg").write_text(f"[paths]\ndev_tree_path = {trees[-1]}\n")
    return trees


def _write(root: pathlib.Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path, so a plain tree is never read as part of one."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    return _make_kanban(tmp_path / "kanban")


@pytest.fixture
def checkout(tmp_path) -> pathlib.Path:
    """The fixture repository as a git checkout with one commit."""
    root = tmp_path / "checkout"
    shutil.copytree(_FIXTURE, root)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    return root


@pytest.fixture
def plain_tree(tmp_path) -> pathlib.Path:
    """The fixture repository as a plain directory, not a git checkout."""
    root = tmp_path / "plain"
    shutil.copytree(_FIXTURE, root)
    return root


def _rows(graph: str | os.PathLike[str]) -> dict[str, collections.Counter]:
    """Every files, nodes and edges row of a graph, as multisets (row ids left out)."""
    conn = sqlite3.connect(graph)
    try:
        return {
            "files": collections.Counter(
                conn.execute(
                    "SELECT path, language, sha256, lines, code_lines, is_test, extractor, confidence FROM files"
                )
            ),
            "nodes": collections.Counter(
                conn.execute("SELECT kind, name, qualified_name, file, line_start, line_end, language FROM nodes")
            ),
            "edges": collections.Counter(conn.execute("SELECT source, target, kind, line, resolved, file FROM edges")),
        }
    finally:
        conn.close()


def _store(result: builder.BuildResult) -> GraphStore:
    return GraphStore(result.graph)


def _tree_snapshot(root: pathlib.Path) -> dict[str, str]:
    """Every file under *root* outside .git, with its sha256."""
    snapshot = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in filenames:
            full = pathlib.Path(dirpath, name)
            snapshot[str(full.relative_to(root))] = hashlib.sha256(full.read_bytes()).hexdigest()
    return snapshot


# -- cold build ----------------------------------------------------------------


def test_a_cold_build_of_a_git_checkout_writes_the_graph_and_an_index_line(kanban, checkout):
    _write(checkout, "extra.py", "def spare():\n    return 0\n")
    _write(checkout, "build/generated.py", "def generated():\n    return 0\n")
    _write(checkout, "debug.log", "noise\n")

    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)

    roots_dir = kanban / "projects" / _PROJECT / "codegraph" / "roots"
    expected_hash = hashlib.sha256(str(checkout.resolve()).encode()).hexdigest()[:16]
    assert pathlib.Path(result.graph) == roots_dir / expected_hash / "graph.sqlite"
    assert pathlib.Path(result.graph).is_file()
    assert result.mode == "cold" and result.listing == "git"
    assert result.commit == _git(checkout, "rev-parse", "HEAD").strip()
    with _store(result) as store:
        paths = {record.path for record in store.files()}
    assert "extra.py" in paths, "an untracked file git does not ignore is indexed"
    assert "build/generated.py" not in paths, "an ignored file is not"
    assert "notes.txt" not in paths, "a file in no source language gets no files row"
    assert {"shapes/geometry.py", "bin/run_report.sh", "tests/test_geometry.py"} <= paths
    entries = builder.read_index(roots_dir / "index.tsv")
    assert [(e.root_hash, e.root, e.commit, e.built_at) for e in entries] == [
        (expected_hash, str(checkout.resolve()), result.commit, result.built_at)
    ]
    assert (roots_dir / "index.tsv").read_text().splitlines()[0] == "root_hash\troot\tcommit\tbuilt_at"


def test_a_tracked_file_deleted_from_the_work_tree_is_not_indexed(kanban, checkout):
    (checkout / "lib" / "colors.sh").unlink()
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    with _store(result) as store:
        assert store.get_file("lib/colors.sh") is None


def test_outside_git_the_root_is_walked_skipping_tool_and_environment_directories(kanban, plain_tree):
    _write(plain_tree, ".git/hooks/pre-commit.sh", "#!/bin/sh\nexit 0\n")
    _write(plain_tree, "__pycache__/cached.py", "x = 1\n")
    _write(plain_tree, "shapes/__pycache__/cached.py", "x = 1\n")
    _write(plain_tree, "node_modules/dep/index.js", "module.exports = 1;\n")
    _write(plain_tree, "env/pyvenv.cfg", "home = /usr/bin\n")
    _write(plain_tree, "env/lib/site.py", "x = 1\n")
    _write(plain_tree, ".venv/lib/site.py", "x = 1\n")
    _write(plain_tree, "venv/lib/site.py", "x = 1\n")
    (plain_tree / "linked.py").symlink_to(plain_tree / "shapes" / "geometry.py")

    result = builder.cold_build(_PROJECT, plain_tree, kanban_root=kanban)

    assert result.listing == "walk" and result.commit == ""
    with _store(result) as store:
        paths = sorted(record.path for record in store.files())
    assert paths == sorted(
        [
            "bin/cleanup.sh",
            "bin/run_report.sh",
            "lib/colors.sh",
            "lib/common.sh",
            "shapes/__init__.py",
            "shapes/geometry.py",
            "shapes/report.py",
            "tests/test_common.sh",
            "tests/test_geometry.py",
            "themes/colors.sh",
        ]
    )
    assert builder.list_files(plain_tree).paths == tuple(sorted(builder.list_files(plain_tree).paths))


def test_the_checkout_root_is_never_written(kanban, checkout):
    builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    _write(
        checkout, "shapes/geometry.py", (checkout / "shapes/geometry.py").read_text() + "\n\ndef spare():\n    pass\n"
    )
    _git(checkout, "commit", "-q", "-am", "edit")
    before = _tree_snapshot(checkout)
    builder.refresh(_PROJECT, checkout, kanban_root=kanban)
    builder.rebuild(_PROJECT, checkout, kanban_root=kanban)

    assert _git(checkout, "status", "--porcelain") == ""
    assert _tree_snapshot(checkout) == before


def test_the_root_defaults_to_the_projects_configured_dev_tree(kanban, checkout):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(f"[project]\ndev_tree_path = {checkout}\n")
    result = builder.cold_build(_PROJECT, kanban_root=kanban)
    assert result.root == str(checkout.resolve())


def test_a_submodule_and_a_nested_repository_are_listed_as_unread_directories_and_recorded(kanban, checkout):
    inner = checkout / "vendor" / "sub"
    _write(inner, "lib/inner.py", "def inner():\n    return 1\n")
    _git(inner, "init", "-q", "-b", "main")
    _git(inner, "add", "-A")
    _git(inner, "commit", "-q", "-m", "inner")
    _git(checkout, "add", "vendor/sub")
    _git(checkout, "commit", "-q", "-m", "add the submodule")
    nested = checkout / "nested"
    _write(nested, "tool.py", "def tool():\n    return 2\n")
    _git(nested, "init", "-q", "-b", "main")

    listing = builder.list_files(checkout)
    assert [(entry.path, entry.kind) for entry in listing.directories] == [
        ("nested", "nested repository"),
        ("vendor/sub", "submodule"),
    ]
    assert not [path for path in listing.paths if path.startswith(("nested", "vendor/sub"))]
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    with _store(result) as store:
        assert json.loads(store.get_meta("unread_directories")) == [
            {"path": "nested", "kind": "nested repository"},
            {"path": "vendor/sub", "kind": "submodule"},
        ]
        assert not [record.path for record in store.files() if record.path.startswith(("nested", "vendor"))]


def test_a_checkout_with_neither_and_a_walked_tree_record_no_unread_directory(kanban, checkout, plain_tree):
    _write(plain_tree, "nested/.git/HEAD", "ref: refs/heads/main\n")
    assert builder.list_files(checkout).directories == ()
    assert builder.list_files(plain_tree).directories == (), "a walk reads into a nested repository"
    for root in (checkout, plain_tree):
        with _store(builder.cold_build(_PROJECT, root, kanban_root=kanban)) as store:
            assert json.loads(store.get_meta("unread_directories")) == []


# -- refusals ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("project", "cfg", "root", "error"),
    [
        ("Not_A_Name", None, "checkout", "codegraph_build.project_invalid"),
        ("../escape", None, "checkout", "codegraph_build.project_invalid"),
        ("absent", None, "checkout", "codegraph_build.project_missing"),
        (_PROJECT, None, None, "codegraph_build.root_unconfigured"),
        (_PROJECT, "[project]\ndev_tree_path = relative/tree\n", None, "codegraph_build.root_relative"),
        (_PROJECT, None, "missing", "codegraph_build.root_missing"),
        (_PROJECT, None, "tmp", "codegraph_build.cache_inside_root"),
    ],
)
def test_a_refused_build_names_why_and_writes_nothing(tmp_path, kanban, checkout, project, cfg, root, error):
    if cfg is not None:
        (kanban / "projects" / _PROJECT / "project.cfg").write_text(cfg)
    roots = {"checkout": checkout, "missing": tmp_path / "missing", "tmp": tmp_path, None: None}
    with pytest.raises(builder.BuildRefused) as refused:
        builder.cold_build(project, roots[root], kanban_root=kanban)
    assert refused.value.error == error
    text = str(refused.value)
    assert text.startswith(f"error:   {error}\n") and "\nmessage: " in text and "\nremedy:  " in text
    assert "<" not in refused.value.remedy
    if error in {"codegraph_build.root_unconfigured", "codegraph_build.cache_inside_root"}:
        _install_verbs(kanban)
        assert _first_word_is_a_command(refused.value.remedy), refused.value.remedy
    assert refused.value.to_dict() == {
        "error": error,
        "message": refused.value.message,
        "remedy": refused.value.remedy,
    }
    assert not (kanban / "projects" / _PROJECT / "codegraph").exists()


@pytest.mark.parametrize(
    "cfg",
    [
        None,
        "[codegraph]\nenabled = auto\n",
        "[codegraph]\nenabled = auto",
        "[project]\nname = sample\n\n[codegraph]\nenabled = auto\n",
        "[project]\ndev_tree_path =\n\n[other]\ndev_tree_path = keep\n",
    ],
    ids=["no-cfg", "no-project-section", "no-final-newline", "no-key", "blank-key"],
)
def test_the_unconfigured_root_remedy_run_in_a_shell_configures_the_example_checkout_not_the_kanbans_tree(
    monkeypatch, tmp_path, kanban, checkout, cfg
):
    cfg_file = kanban / "projects" / _PROJECT / "project.cfg"
    if cfg is not None:
        cfg_file.write_text(cfg)
    trees = _set_kanban_dev_trees(monkeypatch, tmp_path, kanban, ("env", "kanban.cfg"))
    with pytest.raises(builder.BuildRefused) as refused:
        builder.cold_build(_PROJECT, kanban_root=kanban)
    remedy = refused.value.remedy
    assert refused.value.error == "codegraph_build.root_unconfigured"
    assert shlex.split(remedy)[0] in {"sed", "printf"} and _first_word_is_a_command(remedy), remedy
    assert "<" not in remedy
    assert str(cfg_file) in remedy and "/srv/checkout" in remedy
    assert not any(str(tree) in remedy for tree in trees)

    subprocess.run(["bash", "-c", remedy], cwd=str(tmp_path), check=True, timeout=30)

    assert project_dev_tree(kanban / "projects" / _PROJECT) == "/srv/checkout"
    if cfg is not None and "[other]" in cfg:
        assert "[other]\ndev_tree_path = keep\n" in cfg_file.read_text()


@pytest.mark.parametrize("kanban_tiers", [(), ("env",), ("kanban.cfg",), ("env", "kanban.cfg")])
def test_the_unconfigured_root_remedy_names_an_example_checkout_whatever_tree_the_kanban_names(
    monkeypatch, tmp_path, kanban, kanban_tiers
):
    _set_kanban_dev_trees(monkeypatch, tmp_path, kanban, kanban_tiers)
    with pytest.raises(builder.BuildRefused) as refused:
        builder.cold_build(_PROJECT, kanban_root=kanban)
    assert refused.value.remedy == (
        f"printf '[project]\\ndev_tree_path = %s\\n' /srv/checkout >> {kanban / 'projects' / _PROJECT / 'project.cfg'}"
    )


@pytest.mark.parametrize("kanban_tiers", [(), ("env", "kanban.cfg")])
def test_the_cache_inside_root_remedy_refreshes_the_projects_own_dev_tree(
    monkeypatch, tmp_path, kanban, checkout, kanban_tiers
):
    _set_kanban_dev_trees(monkeypatch, tmp_path, kanban, kanban_tiers)
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(f"[project]\ndev_tree_path = {checkout}\n")
    with pytest.raises(builder.BuildRefused) as refused:
        builder.cold_build(_PROJECT, tmp_path, kanban_root=kanban)
    assert refused.value.error == "codegraph_build.cache_inside_root"
    assert refused.value.remedy == (
        f"{kanban / 'scripts' / 'code-graph.sh'} --project {_PROJECT} --root {checkout.resolve()} refresh"
    )


@pytest.mark.parametrize("cfg", [None, "[project]\ndev_tree_path =\n"], ids=["no-cfg", "blank-key"])
@pytest.mark.parametrize("kanban_tiers", [(), ("env",), ("kanban.cfg",), ("env", "kanban.cfg")])
def test_the_cache_inside_root_remedy_names_an_example_checkout_when_the_project_names_none(
    monkeypatch, tmp_path, kanban, cfg, kanban_tiers
):
    if cfg is not None:
        (kanban / "projects" / _PROJECT / "project.cfg").write_text(cfg)
    trees = _set_kanban_dev_trees(monkeypatch, tmp_path, kanban, kanban_tiers)
    with pytest.raises(builder.BuildRefused) as refused:
        builder.cold_build(_PROJECT, tmp_path, kanban_root=kanban)
    assert refused.value.error == "codegraph_build.cache_inside_root"
    remedy = refused.value.remedy
    assert remedy == f"{kanban / 'scripts' / 'code-graph.sh'} --project {_PROJECT} --root /srv/checkout refresh"
    assert not any(str(tree) in remedy for tree in trees)
    _install_verbs(kanban)
    assert "<" not in remedy and _first_word_is_a_command(remedy), remedy


def test_verb_command_is_the_installed_script_or_the_variable_without_a_root(tmp_path):
    assert builder.verb_command(tmp_path / "kanban root") == shlex.quote(
        f"{tmp_path}/kanban root/scripts/code-graph.sh"
    )
    assert builder.verb_command(None) == '"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/code-graph.sh"'


# -- refresh and rebuild -------------------------------------------------------


def test_refresh_re_extracts_only_changed_and_new_files_and_changes_only_their_rows(kanban, checkout):
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    before = {record.path: record for record in _store(cold).files()}
    _write(
        checkout,
        "shapes/geometry.py",
        (checkout / "shapes/geometry.py").read_text() + "\n\ndef square(side):\n    return side * side\n",
    )
    _write(checkout, "shapes/circle.py", "def circumference(radius):\n    return 6.28 * radius\n")

    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban)

    assert result.mode == "refresh"
    assert result.extracted == ("shapes/circle.py", "shapes/geometry.py")
    assert result.added == ("shapes/circle.py",) and result.changed == ("shapes/geometry.py",)
    with _store(result) as store:
        after = {record.path: record for record in store.files()}
        assert store.find_nodes("square")[0].file == "shapes/geometry.py"
    assert after.pop("shapes/circle.py").lines == 2
    assert after["shapes/geometry.py"] != before["shapes/geometry.py"]
    assert after["shapes/geometry.py"].lines == before["shapes/geometry.py"].lines + 4
    del after["shapes/geometry.py"], before["shapes/geometry.py"]
    assert after == before, "every other files row is untouched"


def test_a_refresh_with_nothing_changed_extracts_nothing(kanban, checkout):
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban)
    assert result.extracted == () and result.removed == ()
    assert _rows(result.graph) == _rows(cold.graph)


def test_after_a_delete_and_a_rename_nothing_of_the_old_paths_remains(kanban, checkout):
    builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    (checkout / "lib" / "common.sh").unlink()
    _git(checkout, "mv", "shapes/report.py", "shapes/summary.py")

    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban)

    assert result.removed == ("lib/common.sh", "shapes/report.py") and result.added == ("shapes/summary.py",)
    with _store(result) as store:
        nodes, edges = store.nodes(), store.edges()
    # Other files may still name an old path in their own text; none resolves to it any more.
    for gone in ("lib/common.sh", "shapes/report.py", "shapes.report"):
        assert not [n for n in nodes if n.file == gone or n.qualified_name.startswith(gone)], gone
        assert not [e for e in edges if e.file == gone or e.source == gone or e.source.startswith(gone + ".")], gone
        resolved = [e.target for e in edges if e.resolved]
        assert not [t for t in resolved if t == gone or t.startswith(gone + "::") or t.startswith(gone + ".")], gone
    describe = [n for n in nodes if n.name == "describe"]
    assert [(n.qualified_name, n.file) for n in describe] == [("shapes.summary.describe", "shapes/summary.py")]
    # The calls into the deleted library are unresolved again, each with its external node back.
    calls = [e for e in edges if e.file == "bin/cleanup.sh" and e.target == "log_info"]
    assert calls and not any(e.resolved for e in calls)
    assert any(n.kind is NodeKind.EXTERNAL and n.name == "log_info" and n.file == "bin/cleanup.sh" for n in nodes)


@pytest.mark.parametrize(
    "change",
    ["edit", "delete-library", "rename-module", "duplicate-sourced-name", "remove-then-restore"],
)
def test_a_refreshed_graph_equals_a_cold_build_of_the_same_tree(tmp_path, kanban, checkout, change):
    builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    if change == "edit":
        _write(checkout, "lib/common.sh", (checkout / "lib/common.sh").read_text() + '\nwarn() {\n  log_info "$@"\n}\n')
        _write(
            checkout,
            "shapes/geometry.py",
            (checkout / "shapes/geometry.py").read_text() + "\n\ndef cube(s):\n    return area(s, s) * s\n",
        )
    elif change == "delete-library":
        (checkout / "lib" / "common.sh").unlink()
    elif change == "rename-module":
        _git(checkout, "mv", "shapes/geometry.py", "shapes/plane.py")
    elif change == "duplicate-sourced-name":
        _write(checkout, "vendor/common.sh", "log_info() {\n  :\n}\n")
    elif change == "remove-then-restore":
        saved = (checkout / "shapes" / "geometry.py").read_text()
        (checkout / "shapes" / "geometry.py").unlink()
        builder.refresh(_PROJECT, checkout, kanban_root=kanban)
        _write(checkout, "shapes/geometry.py", saved)

    refreshed = builder.refresh(_PROJECT, checkout, kanban_root=kanban)
    fresh = builder.cold_build(_PROJECT, checkout, kanban_root=_make_kanban(tmp_path / "other-kanban"))
    assert _rows(refreshed.graph) == _rows(fresh.graph)


def test_rebuild_drops_the_graph_and_builds_it_again(kanban, checkout):
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    cold_rows = _rows(cold.graph)
    stray = Node(NodeKind.FUNCTION, "stray", "shapes.geometry.stray", "shapes/geometry.py", 1, 1, "python")
    with _store(cold) as store:
        store.add_nodes([stray])
    assert builder.refresh(_PROJECT, checkout, kanban_root=kanban).extracted == ()
    with GraphStore(cold.graph) as store:
        assert store.find_nodes("stray"), "a refresh leaves an unchanged file's rows alone"
    pathlib.Path(cold.graph + "-journal").write_bytes(b"")

    result = builder.rebuild(_PROJECT, checkout, kanban_root=kanban)

    assert result.mode == "rebuild" and len(result.extracted) == result.files
    with _store(result) as store:
        assert store.find_nodes("stray") == []
    assert _rows(result.graph) == cold_rows
    assert sorted(p.name for p in pathlib.Path(result.graph).parent.iterdir()) == ["graph.sqlite"]


def test_a_refresh_with_no_readable_graph_makes_a_cold_build(kanban, checkout):
    location = builder.locate(_PROJECT, checkout, kanban_root=kanban)
    location.graph_dir.mkdir(parents=True)
    location.graph_path.write_bytes(b"not a database at all")
    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban)
    assert result.mode == "cold"
    with _store(result) as store:
        assert store.get_file("shapes/geometry.py") is not None


@pytest.mark.parametrize("build", [builder.refresh, builder.rebuild], ids=["refresh", "rebuild"])
def test_a_build_that_fails_part_way_leaves_the_earlier_graph_whole(kanban, checkout, monkeypatch, build):
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    before = _rows(cold.graph)
    _write(checkout, "shapes/extra.py", "def extra():\n    return 1\n")

    def emptying_update(store, listing, sources, *_plugins):
        for record in store.files():
            store.remove_file(record.path)
        raise RuntimeError("stopped part-way")

    monkeypatch.setattr(builder, "_update", emptying_update)
    with pytest.raises(RuntimeError, match="stopped part-way"):
        build(_PROJECT, checkout, kanban_root=kanban)

    assert _rows(cold.graph) == before, "a build works beside the graph, so the graph in place is untouched"
    assert sorted(p.name for p in pathlib.Path(cold.graph).parent.iterdir()) == ["graph.sqlite"]


def _sleeper(*command_tail: str) -> subprocess.Popen:
    """A sleeping process whose command line ends with *command_tail*."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *command_tail])


def test_a_build_removes_scratch_files_no_running_build_writes_and_keeps_one_a_running_build_writes(
    kanban, checkout
):
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    graph_dir = pathlib.Path(cold.graph).parent
    exited = subprocess.Popen([sys.executable, "-c", "pass"])
    exited.wait()
    unrelated = _sleeper()
    running = _sleeper("-m", "pgai_agent_kanban.codegraph.dispatch", "--build-step")
    try:
        names = {
            "exited": f"{builder.BUILDING_PREFIX}{exited.pid}",
            "exited journal": f"{builder.BUILDING_PREFIX}{exited.pid}-journal",
            "unrelated": f"{builder.BUILDING_PREFIX}{unrelated.pid}",
            "running": f"{builder.BUILDING_PREFIX}{running.pid}",
        }
        for name in names.values():
            (graph_dir / name).write_bytes(b"")
        assert (builder.build_writer_running(unrelated.pid), builder.build_writer_running(running.pid)) == (
            False,
            True,
        )
        assert builder.live_build(graph_dir) == graph_dir / names["running"]

        builder.refresh(_PROJECT, checkout, kanban_root=kanban)

        assert sorted(p.name for p in graph_dir.iterdir()) == sorted(["graph.sqlite", names["running"]])
        assert builder.clear_stale_builds(graph_dir) == ()
    finally:
        for process in (unrelated, running):
            process.kill()
            process.wait()
    assert builder.clear_stale_builds(graph_dir) == (names["running"],)
    assert builder.live_build(graph_dir) is None


def test_refresh_re_extracts_a_file_whose_extractor_changed(kanban, checkout):
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_bash")
    from pgai_agent_kanban.codegraph.extractors.bash_treesitter import BashTreeSitterExtractor

    patterns = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban, registry=patterns)
    with _store(cold) as store:
        assert {r.extractor for r in store.files() if r.language == "bash"} == {"patterns"}
        assert store.find_nodes("log_info"), "bash definitions are read without tree-sitter"

    parsed = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor(), BashTreeSitterExtractor()])
    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban, registry=parsed)

    with _store(result) as store:
        bash = [r.path for r in store.files() if r.language == "bash"]
        assert {r.extractor for r in store.files() if r.language == "bash"} == {"bash_treesitter"}
    assert result.extracted == tuple(sorted(bash))


def test_refresh_re_extracts_every_file_after_the_shipped_extractor_code_changes(
    tmp_path, kanban, checkout, monkeypatch
):
    shipped = tmp_path / "shipped-extractors"
    _write(shipped, "python_ast.py", "# the extractor as first shipped\n")
    monkeypatch.setattr(builder, "_SHIPPED_EXTRACTORS_DIR", shipped)
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    assert builder.refresh(_PROJECT, checkout, kanban_root=kanban).extracted == ()

    _write(shipped, "python_ast.py", "# the extractor as upgraded, with the schema version unchanged\n")
    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban)

    assert result.extracted == cold.extracted and result.changed == cold.extracted
    assert builder.refresh(_PROJECT, checkout, kanban_root=kanban).extracted == ()


def test_refresh_re_extracts_a_plugins_files_after_the_plugin_is_edited(kanban, plugin_root):
    project = _plugin_project(kanban, "foo_lines")
    builder.cold_build(project, plugin_root, kanban_root=kanban)
    assert builder.refresh(project, plugin_root, kanban_root=kanban).extracted == ()

    plugin = kanban / "projects" / project / "codegraph" / "extractors" / "foo_lines.py"
    plugin.write_text(
        plugin.read_text(encoding="utf-8").replace("match[1], current", 'match[1] + "_v2", current'), encoding="utf-8"
    )
    result = builder.refresh(project, plugin_root, kanban_root=kanban)

    assert result.extracted == ("lib/report.foo", "lib/shapes.foo")
    assert query.where(project, "area_v2", root=plugin_root, kanban_root=kanban)["outcome"] == "answered"
    assert query.where(project, "area", root=plugin_root, kanban_root=kanban)["outcome"] == "not_indexed"
    assert builder.refresh(project, plugin_root, kanban_root=kanban).extracted == ()


def _module_kind(graph: str, qualified_name: str) -> str:
    conn = sqlite3.connect(graph)
    try:
        return conn.execute("SELECT kind FROM nodes WHERE qualified_name = ?", (qualified_name,)).fetchone()[0]
    finally:
        conn.close()


def test_refresh_re_extracts_unchanged_files_after_a_package_module_their_extractor_imports_changes(
    tmp_path, kanban, checkout, monkeypatch
):
    package = tmp_path / "installed" / "pgai_agent_kanban"
    _write(package, "codegraph/model.py", "# is_test_path as first shipped\n")
    monkeypatch.setattr(builder, "_PACKAGE_DIR", package)
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    assert _module_kind(cold.graph, "shapes.geometry") == "module"
    assert builder.refresh(_PROJECT, checkout, kanban_root=kanban).extracted == ()

    # The upgrade changes is_test_path in model.py alone; no checkout file and no extractor file changes.
    shipped = python_ast.is_test_path

    def upgraded(path: str) -> bool:
        return path.startswith("shapes/") or shipped(path)

    monkeypatch.setattr(python_ast, "is_test_path", upgraded)
    monkeypatch.setattr(builder, "is_test_path", upgraded)
    _write(package, "codegraph/model.py", "# is_test_path as upgraded\n")
    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban)

    assert result.extracted == cold.extracted and result.changed == cold.extracted
    assert _module_kind(result.graph, "shapes.geometry") == "test"
    with _store(result) as store:
        assert store.get_file("shapes/geometry.py").is_test
    assert builder.refresh(_PROJECT, checkout, kanban_root=kanban).extracted == ()


def test_the_fingerprint_follows_an_extractors_imports_into_the_package_and_out_of_the_standard_library():
    files, libraries = builder._import_closure([python_ast.__file__])

    package = builder._PACKAGE_DIR
    assert {package / "codegraph" / "model.py", package / "lib" / "dataclass_records.py"} <= set(files)
    assert package / "codegraph" / "extractors" / "python_ast.py" in files
    assert libraries == [], "the standard library and this package are no library's"


def test_refresh_re_extracts_a_plugins_files_after_a_helper_it_imports_from_its_folder_is_edited(
    kanban, plugin_root
):
    project = _plugin_project(kanban, "foo_lines")
    folder = kanban / "projects" / project / "codegraph" / "extractors"
    helper = f"_foo_names_{uuid.uuid4().hex[:8]}"
    _write(folder, f"{helper}.py", 'SUFFIX = ""\n')
    plugin = folder / "foo_lines.py"
    plugin.write_text(
        plugin.read_text(encoding="utf-8")
        + f"\nimport sys\n\nsys.path.insert(0, str(pathlib.Path(__file__).parent))\n"
        f"try:\n    import {helper}\nfinally:\n    sys.path.pop(0)\n",
        encoding="utf-8",
    )
    try:
        cold = builder.cold_build(project, plugin_root, kanban_root=kanban)
        assert not cold.plugin_failures, cold.plugin_failures
        _write(folder, "_notes.py", "# a file in the folder the plugin does not import\n")
        assert builder.refresh(project, plugin_root, kanban_root=kanban).extracted == ()

        _write(folder, f"{helper}.py", 'SUFFIX = "_v2"\n')
        result = builder.refresh(project, plugin_root, kanban_root=kanban)

        assert result.extracted == ("lib/report.foo", "lib/shapes.foo")
        assert builder.refresh(project, plugin_root, kanban_root=kanban).extracted == ()
    finally:
        sys.modules.pop(helper, None)


def test_a_new_grammar_library_version_changes_the_fingerprint_of_only_the_extractor_importing_it(
    tmp_path, monkeypatch
):
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_bash")
    from pgai_agent_kanban.codegraph.extractors import bash_treesitter

    registry = ExtractorRegistry([PythonAstExtractor(), bash_treesitter.BashTreeSitterExtractor()])

    def fingerprints() -> dict[str, str]:
        return builder._extractor_fingerprints(registry, no_plugins(registry), tmp_path / "no-plugins")

    assert builder._import_closure([bash_treesitter.__file__])[1] == ["tree_sitter", "tree_sitter_bash"]
    before = fingerprints()
    assert fingerprints() == before, "the same installed code gives the same fingerprints"

    installed = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata, "version", lambda name: "99.0.0" if name == "tree_sitter_bash" else installed(name)
    )
    after = fingerprints()

    assert after["bash_treesitter"] != before["bash_treesitter"]
    assert after["python_ast"] == before["python_ast"]


def test_refresh_links_a_caller_to_a_python_definition_added_below_its_own_directory(tmp_path, kanban):
    root = tmp_path / "tree"
    _write(root, "tools/a.py", "import helpers.util\n\n\ndef g():\n    helpers.util.f()\n")
    _write(root, "tools/helpers/util.py", "def other():\n    pass\n")
    builder.cold_build(_PROJECT, root, kanban_root=kanban)
    _write(root, "tools/helpers/util.py", "def other():\n    pass\n\n\ndef f():\n    pass\n")

    refreshed = builder.refresh(_PROJECT, root, kanban_root=kanban)

    answer = query.callers(_PROJECT, "tools.helpers.util.f", root=root, kanban_root=kanban)
    assert [hit["qualified_name"] for hit in answer["hits"]] == ["tools.a.g"], answer
    rebuilt = builder.rebuild(_PROJECT, root, kanban_root=_make_kanban(tmp_path / "other-kanban"))
    assert _rows(refreshed.graph)["edges"] == _rows(rebuilt.graph)["edges"]


_MISREAD = "first() {\n    echo 1\n}\nnote() {\n    marker=\"${rest%%\\]*}\"\n}\nlater() {\n    first\n}\n"


def _partly_read(result: builder.BuildResult) -> dict:
    with _store(result) as store:
        return json.loads(store.get_meta("partly_read"))


def test_a_refresh_keeps_the_error_spans_of_files_it_did_not_read_again_and_replaces_the_rest(kanban, checkout):
    pytest.importorskip("tree_sitter_bash", reason="the error regions come from the tree-sitter grammar")
    _write(checkout, "bin/misread.sh", _MISREAD)
    built = _partly_read(builder.cold_build(_PROJECT, checkout, kanban_root=kanban))
    assert list(built) == ["bin/misread.sh"] and built["bin/misread.sh"], built
    _write(checkout, "shapes/extra.py", "def extra():\n    return 3\n")
    assert _partly_read(builder.refresh(_PROJECT, checkout, kanban_root=kanban)) == built
    _write(checkout, "bin/misread.sh", _MISREAD.replace('    marker="${rest%%\\]*}"\n', "    :\n"))
    assert _partly_read(builder.refresh(_PROJECT, checkout, kanban_root=kanban)) == {}


# -- ranks ---------------------------------------------------------------------


def test_every_node_a_build_stores_carries_the_rank_of_the_stored_graph(kanban, checkout):
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    with _store(result) as store:
        expected = rank.rank(store.qualified_names(), store.links())
        stored = dict(store.ranks())
    conn = sqlite3.connect(result.graph)
    unranked = conn.execute("SELECT count(*) FROM nodes WHERE rank <= 0").fetchone()[0]
    conn.close()
    assert result.nodes > 0 and unranked == 0
    assert stored == expected
    # area is called by Rectangle.area and test_area and imported by the test module; nothing refers to test_area.
    assert stored["shapes.geometry.area"] > stored["tests.test_geometry.test_area"]


def test_identical_trees_and_a_touch_refresh_store_identical_ranks(tmp_path, kanban):
    first, second = _copy_fixture(tmp_path, "pybash"), tmp_path / "pybash-copy"
    shutil.copytree(_FIXTURES / "pybash", second)
    builds = [builder.cold_build(_PROJECT, root, kanban_root=kanban) for root in (first, second)]
    assert builds[0].graph != builds[1].graph
    pairs = []
    for build in builds:
        with _store(build) as store:
            pairs.append(store.ranks())
    assert pairs[0] and pairs[0] == pairs[1]

    touched = first / "shapes" / "geometry.py"
    stat = touched.stat()
    os.utime(touched, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    refreshed = builder.refresh(_PROJECT, first, kanban_root=kanban)
    assert refreshed.mode == "refresh" and refreshed.extracted == ()
    with _store(refreshed) as store:
        assert store.ranks() == pairs[0]


# -- signatures and docs ------------------------------------------------------

# Every pybash definition, as (signature, doc); the bash functions' signatures stay empty.
_PYBASH_SIGNATURES = {
    "shapes.geometry.area": ("def area(width, height)", "The area of a width-by-height rectangle."),
    "shapes.geometry.perimeter": ("def perimeter(width, height)", ""),
    "shapes.geometry.Rectangle": ("class Rectangle", "A rectangle with a width and a height."),
    "shapes.geometry.Rectangle.__init__": ("def __init__(self, width, height)", ""),
    "shapes.geometry.Rectangle.area": ("def area(self)", ""),
    "shapes.geometry.Rectangle.perimeter": ("def perimeter(self)", ""),
    "shapes.report.describe": ("def describe(rect)", ""),
    "shapes.report.main": ("def main()", ""),
    "tests.test_geometry.test_area": ("def test_area()", ""),
    "tests.test_geometry.test_rectangle_perimeter": ("def test_rectangle_perimeter()", ""),
    "bin/run_report.sh::main": ("", "Greet, then print the report."),
    "lib/common.sh::log_info": ("", ""),
    "lib/common.sh::greet": ("", "Log a greeting for the name in $1."),
}


@pytest.mark.parametrize("bash", ["patterns", "bash_treesitter"])
def test_a_build_stores_and_reads_back_each_definitions_signature_and_doc(kanban, checkout, bash):
    extractors = [PythonAstExtractor(), BashPatternExtractor()]
    if bash == "bash_treesitter":
        pytest.importorskip("tree_sitter")
        pytest.importorskip("tree_sitter_bash")
        from pgai_agent_kanban.codegraph.extractors.bash_treesitter import BashTreeSitterExtractor

        extractors.append(BashTreeSitterExtractor())
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban, registry=ExtractorRegistry(extractors))
    with _store(result) as store:
        assert {r.extractor for r in store.files() if r.language == "bash"} == {bash}
        nodes = store.nodes()
        defined = {edge.target for edge in store.edges() if edge.kind is EdgeKind.DEFINES}
    definitions = {n.qualified_name: (n.signature, n.doc) for n in nodes if n.qualified_name in defined}
    assert definitions == _PYBASH_SIGNATURES
    assert [n.qualified_name for n in nodes if n.qualified_name not in definitions and (n.signature or n.doc)] == []


def test_a_cold_build_records_its_seconds_in_meta_and_a_refresh_keeps_them(kanban, checkout):
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    with _store(cold) as store:
        recorded = store.get_meta(builder.META_COLD_BUILD_SECONDS)
    assert recorded is not None and 0 <= float(recorded) <= cold.seconds

    _write(checkout, "shapes/extra.py", "def extra():\n    return 1\n")
    refreshed = builder.refresh(_PROJECT, checkout, kanban_root=kanban)
    with _store(refreshed) as store:
        assert refreshed.mode == "refresh" and refreshed.extracted == ("shapes/extra.py",)
        assert store.get_meta(builder.META_COLD_BUILD_SECONDS) == recorded

    rebuilt = builder.rebuild(_PROJECT, checkout, kanban_root=kanban)
    with _store(rebuilt) as store:
        again = store.get_meta(builder.META_COLD_BUILD_SECONDS)
    assert again is not None and 0 <= float(again) <= rebuilt.seconds


def test_a_cache_of_the_previous_schema_version_is_rebuilt_in_full_by_the_next_refresh(
    monkeypatch, capsys, kanban, checkout
):
    monkeypatch.setenv("KANBAN_ROOT", str(kanban))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban))
    cold = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    expected = _rows(cold.graph)
    with _store(cold) as store:
        expected_ranks = store.ranks()
    conn = sqlite3.connect(cold.graph)
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION - 1),))
    conn.commit()
    conn.close()

    code = cli.main(["--project", _PROJECT, "--root", str(checkout), "refresh", "--json"])
    refreshed = json.loads(capsys.readouterr().out)

    assert code == 0
    assert refreshed["mode"] == "cold" and len(refreshed["extracted"]) == refreshed["files"] == cold.files
    with GraphStore(cold.graph) as store:
        assert store.schema_version() == SCHEMA_VERSION
        assert store.ranks() == expected_ranks
    assert _rows(cold.graph) == expected
    answer = query.where(_PROJECT, "area", root=checkout, kanban_root=kanban)
    assert answer["outcome"] == query.Outcome.ANSWERED.value


# -- cross-file resolution -----------------------------------------------------


def test_cross_file_references_resolve_and_names_defined_nowhere_are_external(kanban, checkout):
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    with _store(result) as store:
        edges = store.edges()
        nodes = store.nodes()

    def edge(file: str, kind: str, line: int) -> tuple[str, bool]:
        (hit,) = [(e.target, e.resolved) for e in edges if e.file == file and e.kind == kind and e.line == line]
        return hit

    assert edge("bin/cleanup.sh", "calls", 6) == ("lib/common.sh::log_info", True)
    assert edge("bin/run_report.sh", "calls", 8) == ("lib/common.sh::greet", True)
    assert edge("bin/run_report.sh", "sources", 4) == ("lib/common.sh", True)
    assert edge("bin/run_report.sh", "sources", 5) == ("$DIR/../lib/colors.sh", False), "colors.sh is not unique"
    assert edge("bin/cleanup.sh", "invokes", 8) == ("bin/run_report.sh", True)
    assert edge("bin/run_report.sh", "invokes", 9) == ("shapes.report", True)
    assert edge("bin/cleanup.sh", "calls", 7) == ("remove_output", False)
    externals = {(n.name, n.file) for n in nodes if n.kind is NodeKind.EXTERNAL}
    assert ("remove_output", "bin/cleanup.sh") in externals
    assert not {name for name, _file in externals} & {"log_info", "greet"}, "a resolved name keeps no external node"
    tests = {(e.source, e.target, e.resolved) for e in edges if e.kind == "tests"}
    assert ("tests.test_geometry.test_area", "shapes.geometry.area", True) in tests
    imports = {(e.source, e.target, e.resolved) for e in edges if e.kind == "imports"}
    assert ("shapes.report", "shapes.geometry.Rectangle", True) in imports


def test_a_bash_call_prefers_the_definition_in_a_file_it_sources(kanban, tmp_path):
    root = tmp_path / "tree"
    _write(root, "lib/plain.sh", "say() {\n  :\n}\n")
    _write(root, "lib/loud.sh", "say() {\n  :\n}\n")
    _write(root, "lib/chain.sh", 'source "$D/plain.sh"\n')
    _write(root, "bin/direct.sh", 'source "$D/../lib/plain.sh"\nsay\n')
    _write(root, "bin/through.sh", 'source "$D/../lib/chain.sh"\nsay\n')
    _write(root, "bin/unsourced.sh", "say\n")

    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)

    with _store(result) as store:
        calls = {e.file: (e.target, e.resolved) for e in store.edges() if e.kind == "calls"}
        unsourced_externals = [n.name for n in store.nodes("bin/unsourced.sh") if n.kind is NodeKind.EXTERNAL]
    assert calls["bin/direct.sh"] == ("lib/plain.sh::say", True)
    assert calls["bin/through.sh"] == ("lib/plain.sh::say", True)
    assert calls["bin/unsourced.sh"] == ("say", False), "two definitions and nothing sourced: unresolved"
    assert unsourced_externals == ["say"]


@pytest.mark.parametrize(
    ("files", "importer", "written", "expected"),
    [
        ({"src/pkg/__init__.py": "", "src/pkg/core.py": "def run():\n    pass\n"}, "tools/go.py",
         "from pkg.core import run\nrun()\n", ("src.pkg.core.run", True)),
        ({"tools/helper.py": "def assist():\n    pass\n"}, "tools/go.py",
         "import helper\nhelper.assist()\n", ("tools.helper.assist", True)),
        ({"a/pkg/__init__.py": "", "a/pkg/core.py": "def run():\n    pass\n",
          "b/pkg/__init__.py": "", "b/pkg/core.py": "def run():\n    pass\n"}, "tools/go.py",
         "from pkg.core import run\nrun()\n", ("pkg.core.run", False)),
        ({"pkg/__init__.py": "", "pkg/core.py": "def run():\n    pass\n"}, "go.py",
         "import pkg.core\npkg.core.run()\n", ("pkg.core.run", True)),
        ({"pkg/__init__.py": "from pkg.core import run\n", "pkg/core.py": "def run():\n    pass\n"}, "go.py",
         "from pkg import run\nrun()\n", ("pkg.core.run", True)),
        ({"pkg/__init__.py": "from .core import run\n", "pkg/core.py": "def run():\n    pass\n"}, "go.py",
         "import pkg\npkg.run()\n", ("pkg.core.run", True)),
        ({"pkg/__init__.py": "from .mid import run\n", "pkg/mid.py": "from pkg.core import run\n",
          "pkg/core.py": "def run():\n    pass\n"}, "go.py",
         "from pkg import run\nrun()\n", ("pkg.core.run", True)),
        ({"pkg/__init__.py": "from .core import Shape\n",
          "pkg/core.py": "class Shape:\n    def area(self):\n        pass\n"}, "go.py",
         "from pkg import Shape\nShape.area()\n", ("pkg.core.Shape.area", True)),
        ({"pkg/__init__.py": "from pkg.a import run\n", "pkg/a.py": "from pkg import run\n"}, "go.py",
         "from pkg import run\nrun()\n", ("pkg.run", False)),
        ({"pkg/__init__.py": "from pkg.core import other\n", "pkg/core.py": "def run():\n    pass\n"}, "go.py",
         "from pkg import run\nrun()\n", ("pkg.run", False)),
    ],
    ids=["package-root", "sibling-module", "two-package-roots", "exact-name", "package-re-export",
         "relative-re-export-as-attribute", "two-re-exports", "re-exported-class-member", "re-export-cycle",
         "name-the-package-does-not-import"],
)  # fmt: skip
def test_an_imported_python_name_resolves_to_its_definition_in_another_file(
    kanban, tmp_path, files, importer, written, expected
):
    root = tmp_path / "tree"
    for path, text in {**files, importer: written}.items():
        _write(root, path, text)
    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    with _store(result) as store:
        (call,) = [(e.target, e.resolved) for e in store.edges(importer) if e.kind == "calls"]
    assert call == expected


_REEXPORT_TREE = {
    "pkg/core.py": "def target():\n    return 1\n\n\ndef spare():\n    return 2\n",
    "pkg/shapes.py": "class Shape:\n    def area(self):\n        pass\n",
    "pkg/mid.py": "from pkg.core import target\n",
    "pkg/__init__.py": "from pkg.core import target\n",
    "pkg/app.py": "from pkg import target\n\n\ndef app_main():\n    return target()\n",
    "tests/test_app.py": "from pkg import Shape, target\n\n\ndef test_via_package():\n    assert target() == Shape.area()\n",
}
_CHAINED_INIT = "from pkg.mid import target\n"


@pytest.mark.parametrize(
    ("start", "path", "text"),
    [
        ({}, "pkg/__init__.py", ""),
        ({}, "pkg/__init__.py", "from pkg.core import spare\n"),
        ({}, "pkg/__init__.py", _CHAINED_INIT),
        ({"pkg/__init__.py": ""}, "pkg/__init__.py", _REEXPORT_TREE["pkg/__init__.py"]),
        ({}, "pkg/__init__.py", "from pkg.core import target\nfrom pkg.shapes import Shape\n"),
        ({"pkg/__init__.py": _CHAINED_INIT}, "pkg/mid.py", ""),
        ({}, "pkg/core.py", "def spare():\n    return 2\n"),
        ({"pkg/core.py": "def spare():\n    return 2\n"}, "pkg/core.py", _REEXPORT_TREE["pkg/core.py"]),
    ],
    ids=["re-export-removed", "re-export-redirected", "re-export-through-a-chain", "re-export-added",
         "class-re-export-added", "chain-link-removed", "re-exported-definition-removed",
         "re-exported-definition-added"],
)  # fmt: skip
def test_a_refresh_after_a_re_export_changes_gives_the_graph_a_rebuild_gives(tmp_path, kanban, start, path, text):
    root = tmp_path / "tree"
    for name, body in {**_REEXPORT_TREE, **start}.items():
        _write(root, name, body)
    builder.cold_build(_PROJECT, root, kanban_root=kanban)
    _write(root, path, text)

    refreshed = builder.refresh(_PROJECT, root, kanban_root=kanban)

    assert refreshed.extracted == (path,)
    rebuilt = builder.rebuild(_PROJECT, root, kanban_root=_make_kanban(tmp_path / "other-kanban"))
    assert _rows(refreshed.graph) == _rows(rebuilt.graph)


def test_a_re_export_added_to_a_package_after_the_build_links_its_callers_on_refresh(tmp_path, kanban):
    root = tmp_path / "tree"
    for name, body in {**_REEXPORT_TREE, "pkg/__init__.py": ""}.items():
        _write(root, name, body)
    builder.cold_build(_PROJECT, root, kanban_root=kanban)
    assert query.callers(_PROJECT, "pkg.core.target", root=root, kanban_root=kanban)["hits"] == []
    _write(root, "pkg/__init__.py", _REEXPORT_TREE["pkg/__init__.py"])

    refreshed = builder.refresh(_PROJECT, root, kanban_root=kanban)

    assert refreshed.extracted == ("pkg/__init__.py",)
    answer = query.callers(_PROJECT, "pkg.core.target", root=root, kanban_root=kanban)
    assert sorted(hit["qualified_name"] for hit in answer["hits"]) == [
        "pkg.app.app_main",
        "tests.test_app.test_via_package",
    ], answer


# -- size figures --------------------------------------------------------------


def _independent_size(path: pathlib.Path) -> tuple[int, int]:
    """Lines and code lines (non-blank, not starting with ``#``) of a Python or bash fixture file."""
    lines = path.read_text().splitlines()
    return len(lines), sum(1 for line in lines if line.strip() and not line.strip().startswith("#"))


def test_each_files_row_carries_lines_code_lines_and_the_test_flag(kanban, checkout):
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    with _store(result) as store:
        records = store.files()
    assert records
    for record in records:
        assert (record.lines, record.code_lines) == _independent_size(checkout / record.path), record.path
        assert record.is_test == record.path.startswith("tests/"), record.path


@pytest.mark.parametrize(
    ("language", "text", "expected"),
    [
        ("python", "#!/usr/bin/env python3\n# note\n\nx = 1\n    # indented\ny = '#'\n", 2),
        ("bash", "#!/bin/bash\n\n  # c\necho hi  # trailing\n", 1),
        ("c", "/* one\n * two\n */\nint x; /* tail */\n// line\n/* a */ int y;\n", 2),
        ("lua", "-- c\nlocal x = 1\n", 1),
        ("markdown-ish", "# heading\n\ntext\n", 2),
        ("python", "", 0),
    ],
)
def test_code_lines_skip_blank_lines_and_comments_by_language(language, text, expected):
    assert builder.code_line_count(text.encode(), language) == expected


# -- index.tsv -----------------------------------------------------------------


def test_the_index_holds_one_line_per_root_even_one_with_a_tab_in_its_path(kanban, checkout, tmp_path):
    odd = tmp_path / "odd\tname"
    shutil.copytree(_FIXTURE, odd)
    builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    builder.cold_build(_PROJECT, odd, kanban_root=kanban)
    builder.refresh(_PROJECT, checkout, kanban_root=kanban)

    location = builder.locate(_PROJECT, checkout, kanban_root=kanban)
    entries = builder.read_index(location.index_path)
    assert sorted(e.root for e in entries) == sorted([str(checkout.resolve()), str(odd.resolve())])
    assert {e.root_hash for e in entries} == {builder.root_hash(checkout.resolve()), builder.root_hash(odd.resolve())}
    assert len(location.index_path.read_text().splitlines()) == 3


# -- census and state ----------------------------------------------------------


def _copy_fixture(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / name, root)
    return root


def _project_cfg(kanban: pathlib.Path, text: str) -> pathlib.Path:
    path = kanban / "projects" / _PROJECT / "project.cfg"
    path.write_text(text, encoding="utf-8")
    return path


def _codegraph_dir(kanban: pathlib.Path) -> pathlib.Path:
    return kanban / "projects" / _PROJECT / "codegraph"


def _assert_only_the_verdict_is_recorded(kanban: pathlib.Path, root: pathlib.Path, result) -> None:
    """The cache holds the root's verdict.json and nothing else, carrying the build's verdict and census."""
    location = builder.locate(_PROJECT, root, kanban_root=kanban)
    files = sorted(p.relative_to(_codegraph_dir(kanban)).as_posix() for p in _codegraph_dir(kanban).rglob("*"))
    assert files == ["roots", f"roots/{location.root_hash}", f"roots/{location.root_hash}/verdict.json"]
    recorded = builder.read_verdict(location)
    assert recorded is not None
    assert (recorded.root, recorded.verdict, recorded.census) == (str(location.root), result.verdict, result.census)
    assert recorded.commit == result.commit and recorded.recorded_at


def test_a_build_records_the_census_and_state_in_meta(kanban, checkout):
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    with _store(result) as store:
        recorded = Census.from_dict(json.loads(store.get_meta(builder.META_CENSUS)))
        state = StateVerdict.from_dict(json.loads(store.get_meta(builder.META_STATE)))
        test_nodes = sum(1 for node in store.nodes() if node.kind is NodeKind.TEST)
        files = store.files()
    assert recorded == result.census
    assert state == result.verdict
    assert (state.state, state.rule) == (GraphState.AVAILABLE, census.Rule.ALL_COVERED)
    assert recorded.commit == result.commit == _git(checkout, "rev-parse", "HEAD").strip()
    assert [entry.language for entry in recorded.coverage] == ["python", "bash"]
    for entry in recorded.coverage:
        assert (entry.covered, entry.uncovered) == (sum(1 for f in files if f.language == entry.language), 0)
    assert recorded.bash_mode in ("tree-sitter", "patterns")
    assert recorded.coverage_for("bash").extractor == recorded.bash_mode
    assert recorded.tests.functions == test_nodes > 0
    assert recorded.tests.files == sum(1 for f in files if f.is_test)
    assert result.to_dict()["verdict"] == state.to_dict()


def test_with_the_pattern_extractor_the_census_says_bash_patterns(kanban, plain_tree):
    registry = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])
    result = builder.cold_build(_PROJECT, plain_tree, kanban_root=kanban, registry=registry)
    assert result.census.bash_mode == "patterns"
    assert result.census.coverage_for("bash").extractor == "patterns"
    assert result.census.commit == ""


def test_the_mixed_fixture_builds_a_partial_graph_with_the_uncovered_file_recorded(tmp_path, kanban):
    root = _copy_fixture(tmp_path, "mixed")
    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    assert result.built and pathlib.Path(result.graph).is_file()
    assert (result.verdict.state, result.verdict.rule) == (GraphState.PARTIAL, census.Rule.LANGUAGES_UNCOVERED)
    assert result.census.coverage_for("ruby") == LanguageCoverage("ruby", 0, 1, "")
    with _store(result) as store:
        audit = store.get_file("tools/audit.rb")
        assert audit is not None and not audit.covered
        assert {record.path for record in store.files()}.isdisjoint(
            {"README.md", "config/settings.json", "config/settings.yaml"}
        )


_SEVEN_MODULES = {f"m{n}.py": f"def f{n}():\n    return {n}\n" for n in range(1, 8)}
_BROKEN = "from m1 import f1\n\n\ndef g(:\n    f1()\n"


def test_a_python_file_the_parser_rejects_is_not_indexed_with_its_reason_until_it_parses(tmp_path, kanban):
    root = tmp_path / "tree"
    for name, body in _SEVEN_MODULES.items():
        _write(root, name, body)
    clean = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    with _store(clean) as store:
        assert builder.read_unread(store) == ()
    _write(root, "broken.py", _BROKEN)

    refreshed = builder.refresh(_PROJECT, root, kanban_root=kanban)

    python = refreshed.census.coverage_for("python")
    assert (python.covered, python.uncovered) == (7, 1)
    assert python.reason.startswith("python_ast could not parse broken.py:4: "), python
    assert (refreshed.verdict.state, refreshed.verdict.rule) == (GraphState.PARTIAL, census.Rule.LANGUAGES_UNCOVERED)
    with _store(refreshed) as store:
        record = store.get_file("broken.py")
        assert record is not None and not record.covered and record.confidence == UNPARSED
        assert builder.read_unread(store) == (
            builder.UnreadFiles("python_ast", "python", python.reason, ("broken.py",)),
        )
    rebuilt = builder.rebuild(_PROJECT, root, kanban_root=_make_kanban(tmp_path / "other-kanban"))
    assert (_rows(refreshed.graph), rebuilt.census) == (_rows(rebuilt.graph), refreshed.census)

    _write(root, "broken.py", _BROKEN.replace("g(:", "g():"))
    fixed = builder.refresh(_PROJECT, root, kanban_root=kanban)
    assert fixed.census.coverage_for("python") == LanguageCoverage("python", 8, 0, "ast")
    assert fixed.verdict.state is GraphState.AVAILABLE
    with _store(fixed) as store:
        assert builder.read_unread(store) == ()


def test_a_python_file_the_parser_rejects_below_min_coverage_pct_makes_the_graph_unavailable(tmp_path, kanban):
    root = tmp_path / "tree"
    for name, body in {**_SEVEN_MODULES, "broken.py": _BROKEN}.items():
        _write(root, name, body)
    _project_cfg(kanban, "[codegraph]\nmin_coverage_pct = 90\n")

    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)

    assert not result.built
    assert (result.verdict.state, result.verdict.rule) == (GraphState.UNAVAILABLE, census.Rule.COVERAGE_BELOW_FLOOR)
    assert "87.5% (7 of 8 source files indexed)" in result.verdict.reason
    _assert_only_the_verdict_is_recorded(kanban, root, result)
    recorded = builder.read_verdict(builder.locate(_PROJECT, root, kanban_root=kanban))
    assert [entry.paths for entry in recorded.unread] == [("broken.py",)]
    assessed = builder.assess(_PROJECT, root, kanban_root=kanban, last_build=True)
    assert (assessed.verdict, assessed.census.coverage) == (result.verdict, result.census.coverage)


def test_a_language_with_many_rejected_files_names_three_reasons_and_counts_the_rest(tmp_path, kanban):
    root = tmp_path / "tree"
    for name, body in _SEVEN_MODULES.items():
        _write(root, name, body)
    for n in range(1, 6):
        _write(root, f"broken{n}.py", _BROKEN)
    _project_cfg(kanban, "[codegraph]\nmin_coverage_pct = 50\n")

    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)

    reason = result.census.coverage_for("python").reason
    assert [part.split(":")[0] for part in reason.split("; ")] == [
        "python_ast could not parse broken1.py",
        "python_ast could not parse broken2.py",
        "python_ast could not parse broken3.py",
        "and 2 more",
    ], reason
    with _store(result) as store:
        assert sorted(path for entry in builder.read_unread(store) for path in entry.paths) == [
            f"broken{n}.py" for n in range(1, 6)
        ]


@pytest.mark.parametrize("build", [builder.cold_build, builder.refresh, builder.rebuild], ids=lambda f: f.__name__)
def test_the_main_language_uncovered_fixture_builds_nothing(tmp_path, kanban, build):
    root = _copy_fixture(tmp_path, "main_uncovered")
    result = build(_PROJECT, root, kanban_root=kanban)
    assert not result.built
    assert (result.verdict.state, result.verdict.rule) == (
        GraphState.UNAVAILABLE,
        census.Rule.MAIN_LANGUAGE_UNCOVERED,
    )
    assert "the main language, haskell" in result.verdict.reason
    assert result.graph == "" and (result.nodes, result.edges) == (0, 0)
    assert result.files == 5
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists()
    _assert_only_the_verdict_is_recorded(kanban, root, result)
    assert result.census.size_for("haskell") is not None, "the census taken before the build stopped is recorded"


def test_enabled_false_makes_the_python_and_bash_fixture_unavailable_and_drops_its_earlier_graph(
    tmp_path, kanban, checkout
):
    other = _copy_fixture(tmp_path, "mixed")
    builder.cold_build(_PROJECT, other, kanban_root=kanban)
    first = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    assert first.built
    location = builder.locate(_PROJECT, checkout, kanban_root=kanban)

    cfg = _project_cfg(kanban, "[codegraph]\nenabled = false\n")
    result = builder.refresh(_PROJECT, checkout, kanban_root=kanban)

    assert (result.verdict.state, result.verdict.rule) == (GraphState.UNAVAILABLE, census.Rule.DISABLED)
    assert str(cfg) in result.verdict.reason
    assert not location.graph_path.exists()
    assert sorted(path.name for path in location.graph_dir.iterdir()) == ["verdict.json"]
    recorded = builder.read_verdict(location)
    assert recorded is not None and recorded.verdict == result.verdict
    assert "shapes/geometry.py" in result.removed
    assert [entry.root for entry in builder.read_index(location.index_path)] == [str(other.resolve())]
    assert builder.locate(_PROJECT, other, kanban_root=kanban).graph_path.is_file(), "another root is untouched"


def test_the_project_setting_wins_over_the_kanban_wide_one(kanban, checkout):
    (kanban / "kanban.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    assert not builder.cold_build(_PROJECT, checkout, kanban_root=kanban).built
    _project_cfg(kanban, "[codegraph]\nenabled = true\n")
    assert builder.cold_build(_PROJECT, checkout, kanban_root=kanban).built


def test_a_coverage_floor_above_the_mixed_fixture_makes_it_unavailable(tmp_path, kanban):
    root = _copy_fixture(tmp_path, "mixed")
    _project_cfg(kanban, "[codegraph]\nmin_coverage_pct = 90\n")
    result = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    assert (result.verdict.state, result.verdict.rule) == (GraphState.UNAVAILABLE, census.Rule.COVERAGE_BELOW_FLOOR)
    assert "coverage 85.7% (6 of 7 source files indexed)" in result.verdict.reason
    _assert_only_the_verdict_is_recorded(kanban, root, result)


def test_an_invalid_setting_builds_nothing_and_names_the_refusal(kanban, checkout):
    _project_cfg(kanban, "[codegraph]\nenabled = sometimes\n")
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    assert (result.verdict.state, result.verdict.rule) == (GraphState.UNAVAILABLE, census.Rule.CONFIG_INVALID)
    assert "enabled = 'sometimes'" in result.verdict.reason
    _assert_only_the_verdict_is_recorded(kanban, checkout, result)


def test_a_build_that_is_offered_again_deletes_the_recorded_verdict(kanban, checkout):
    _project_cfg(kanban, "[codegraph]\nenabled = false\n")
    builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    location = builder.locate(_PROJECT, checkout, kanban_root=kanban)
    assert builder.read_verdict(location) is not None
    _project_cfg(kanban, "[codegraph]\nenabled = true\n")
    assert builder.cold_build(_PROJECT, checkout, kanban_root=kanban).built
    assert builder.read_verdict(location) is None
    assert sorted(path.name for path in location.graph_dir.iterdir()) == ["graph.sqlite"]


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"state": "nope"}', '{"state": {"state": "lost"}}'])
def test_a_verdict_record_that_cannot_be_read_reads_as_no_record(kanban, checkout, text):
    location = builder.locate(_PROJECT, checkout, kanban_root=kanban)
    location.graph_dir.mkdir(parents=True)
    location.verdict_path.write_text(text, encoding="utf-8")
    assert builder.read_verdict(location) is None


def test_an_unwritable_cache_leaves_the_unavailable_build_a_diagnostic_not_a_failure(kanban, checkout, monkeypatch):
    _project_cfg(kanban, "[codegraph]\nenabled = false\n")

    def refuse(path, *args, **kwargs):
        raise PermissionError(f"permission denied: {path}")

    monkeypatch.setattr(builder, "atomic_write", refuse)
    result = builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    assert result.verdict.state is GraphState.UNAVAILABLE and not result.built
    assert any("could not be recorded" in note and "permission denied" in note for note in result.diagnostics)
    assert builder.read_verdict(builder.locate(_PROJECT, checkout, kanban_root=kanban)) is None


def test_assess_decides_the_state_and_writes_nothing(tmp_path, kanban, checkout):
    before = _tree_snapshot(checkout)
    assessment = builder.assess(_PROJECT, checkout, kanban_root=kanban)
    assert assessment.verdict.state is GraphState.AVAILABLE
    assert assessment.census.tests.functions == 0, "counting test nodes needs a build"
    assert assessment.census.commit == assessment.listing.commit != ""
    assert not _codegraph_dir(kanban).exists()
    assert _tree_snapshot(checkout) == before


# -- the doc pass --------------------------------------------------------------

_PYDOCS = _FIXTURES / "pydocs"
_DOC_TABLES = ("doc_files", "doc_mentions", "doc_unresolved")
_GRAPH_TABLES = ("files", "nodes", "edges")


@pytest.fixture
def pydocs(tmp_path) -> pathlib.Path:
    """The pydocs fixture (Python, bash and Markdown docs) as a git checkout with one commit."""
    root = tmp_path / "pydocs"
    shutil.copytree(_PYDOCS, root)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    return root


def _table_dump(graph: str | os.PathLike[str], tables: tuple[str, ...]) -> dict[str, list[tuple]]:
    """Every row of each of *tables*, every column and the rowid included, in rowid order."""
    conn = sqlite3.connect(graph)
    try:
        return {table: conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid").fetchall() for table in tables}
    finally:
        conn.close()


def _doc_sql(graph: str | os.PathLike[str]) -> str:
    """The SQL text of every doc-table row, as SQLite dumps it."""
    conn = sqlite3.connect(graph)
    try:
        return "\n".join(line for line in conn.iterdump() if line.startswith(('INSERT INTO "doc_',)))
    finally:
        conn.close()


def _docs_state(result: builder.BuildResult) -> builder.DocsState | None:
    with _store(result) as store:
        return builder.read_docs_state(store)


def test_a_cold_build_writes_the_doc_tables_the_doc_link_module_computes_and_records_the_figures(kanban, pydocs):
    result = builder.cold_build(_PROJECT, pydocs, kanban_root=kanban)
    with _store(result) as store:
        files = store.files()
        expected = doclinks.link_docs(pydocs, builder.list_files(pydocs).paths, files, store.nodes(), DocLinkSettings())
        assert (tuple(store.doc_files()), tuple(store.doc_mentions()), tuple(store.unresolved_mentions())) == (
            expected.docs,
            expected.mentions,
            expected.unresolved,
        )
        state = builder.read_docs_state(store)
    assert expected.docs and expected.mentions and expected.unresolved
    figures = (len(expected.docs), len(expected.skipped), len(expected.mentions), len(expected.unresolved))
    assert state == builder.DocsState(builder.DOCS_INDEXED, "", *figures)
    assert not any(record.path.endswith(".md") for record in files), "doc files are not source"
    assert result.files == len(files)


def test_two_cold_builds_of_the_same_tree_give_byte_identical_doc_tables(tmp_path, kanban, pydocs):
    first = builder.cold_build(_PROJECT, pydocs, kanban_root=kanban)
    second = builder.cold_build(_PROJECT, pydocs, kanban_root=_make_kanban(tmp_path / "other-kanban"))
    assert _doc_sql(first.graph) == _doc_sql(second.graph) != ""
    assert _table_dump(first.graph, _DOC_TABLES) == _table_dump(second.graph, _DOC_TABLES)


def _edit_doc(root: pathlib.Path) -> None:
    _write(root, "docs/guide.md", (root / "docs/guide.md").read_text() + "\nTotals come from `inventory.stock.tally`.\n")


def _edit_source(root: pathlib.Path) -> None:
    """Add a function above ``discount``, moving the definition an unchanged doc names down four lines."""
    text = (root / "inventory/pricing.py").read_text()
    head, rest = text.split("def discount", 1)
    _write(root, "inventory/pricing.py", head + "def markup(price, percent):\n    return price\n\n\ndef discount" + rest)


def _make_bare_name_ambiguous(root: pathlib.Path) -> None:
    _write(root, "inventory/orders.py", "def restock(order):\n    return order\n")


def _delete_named_file(root: pathlib.Path) -> None:
    _git(root, "rm", "-q", "tools/deploy.sh")


def _mentions_of(store: GraphStore) -> set[tuple[str, int, str, str, int]]:
    return {(m.doc, m.line, m.token, m.target_file, m.target_line) for m in store.doc_mentions()}


def _check_doc_edit(store: GraphStore) -> None:
    assert any(m.target == "inventory.stock.tally" for m in store.doc_mentions())


def _check_source_edit(store: GraphStore) -> None:
    assert ("docs/guide.md", 5, "inventory.pricing.discount", "inventory/pricing.py", 8) in _mentions_of(store)


def _check_ambiguous(store: GraphStore) -> None:
    assert not any(m.token == "restock" for m in store.doc_mentions())


def _check_deleted(store: GraphStore) -> None:
    assert not any(m.target_file == "tools/deploy.sh" for m in store.doc_mentions())
    assert ("docs/guide.md", 7, "tools/deploy.sh") in {(u.doc, u.line, u.path) for u in store.unresolved_mentions()}


_DOC_EDITS = {
    "doc": (_edit_doc, _check_doc_edit),
    "source": (_edit_source, _check_source_edit),
    "ambiguous-bare-name": (_make_bare_name_ambiguous, _check_ambiguous),
    "delete-named-file": (_delete_named_file, _check_deleted),
}


@pytest.mark.parametrize(
    "edits",
    [("doc",), ("source",), ("ambiguous-bare-name",), ("delete-named-file",), ("doc", "source"), ("source", "doc")],
    ids=lambda edits: "-then-".join(edits),
)
def test_a_refresh_gives_the_doc_tables_a_cold_build_of_the_resulting_tree_gives(tmp_path, kanban, pydocs, edits):
    before = _table_dump(builder.cold_build(_PROJECT, pydocs, kanban_root=kanban).graph, _DOC_TABLES)
    for edit in edits:
        _DOC_EDITS[edit][0](pydocs)
        refreshed = builder.refresh(_PROJECT, pydocs, kanban_root=kanban)
        assert refreshed.mode == "refresh"
    fresh = builder.cold_build(_PROJECT, pydocs, kanban_root=_make_kanban(tmp_path / "other-kanban"))

    assert _table_dump(refreshed.graph, _DOC_TABLES) == _table_dump(fresh.graph, _DOC_TABLES) != before
    assert _doc_sql(refreshed.graph) == _doc_sql(fresh.graph)
    assert _docs_state(refreshed) == _docs_state(fresh)
    with _store(refreshed) as store:
        for edit in edits:
            _DOC_EDITS[edit][1](store)


def _raise_in_link_docs(*args, **kwargs):
    raise RuntimeError("shimmed doc pass failure")


def _doc_pass_variant(variant: str, kanban: pathlib.Path, monkeypatch) -> None:
    """Set up one doc-pass configuration: doc links on or off, or a doc pass shimmed to fail one of three ways."""
    if variant == "off":
        _project_cfg(kanban, "[codegraph]\ndoc_links = false\n")
    elif variant == "link-raises":
        monkeypatch.setattr(builder, "link_docs", _raise_in_link_docs)
    elif variant == "write-raises":
        replace_docs = GraphStore.replace_docs

        def _refuse_rows(self, docs, mentions, unresolved):
            docs = list(docs)
            if docs:
                raise sqlite3.OperationalError("shimmed write failure")
            return replace_docs(self, docs, mentions, unresolved)

        monkeypatch.setattr(GraphStore, "replace_docs", _refuse_rows)
    elif variant == "unreadable-doc":

        def _open(file, *args, **kwargs):
            if os.path.basename(os.fspath(file)) == "paths.md":
                raise PermissionError(13, "Permission denied", os.fspath(file))
            return builtins.open(file, *args, **kwargs)

        monkeypatch.setattr(doclinks, "open", _open, raising=False)


_VARIANT_DOCS = {
    "on": builder.DocsState(builder.DOCS_INDEXED, "", files=5, skipped=0, mentions=8, unresolved=1),
    "off": builder.DocsState(builder.DOCS_OFF),
    "link-raises": builder.DocsState(
        builder.DOCS_NOT_INDEXED, "the doc pass failed: RuntimeError: shimmed doc pass failure"
    ),
    "write-raises": builder.DocsState(
        builder.DOCS_NOT_INDEXED, "the doc pass failed: OperationalError: shimmed write failure"
    ),
    "unreadable-doc": builder.DocsState(
        builder.DOCS_NOT_INDEXED, "doc file docs/paths.md could not be read: Permission denied"
    ),
}


@pytest.mark.parametrize("kind", ["cold_build", "refresh", "rebuild"])
@pytest.mark.parametrize("variant", list(_VARIANT_DOCS))
def test_the_doc_pass_never_changes_the_graph_rows_census_state_or_ranks(tmp_path, monkeypatch, pydocs, variant, kind):
    build = getattr(builder, kind)
    reference = _make_kanban(tmp_path / "reference")
    builder.cold_build(_PROJECT, pydocs, kanban_root=reference)
    expected = build(_PROJECT, pydocs, kanban_root=reference)
    kanban = _make_kanban(tmp_path / "variant")
    builder.cold_build(_PROJECT, pydocs, kanban_root=kanban)
    _doc_pass_variant(variant, kanban, monkeypatch)

    result = build(_PROJECT, pydocs, kanban_root=kanban)

    assert result.built and result.mode == expected.mode
    assert _table_dump(result.graph, _GRAPH_TABLES) == _table_dump(expected.graph, _GRAPH_TABLES)
    assert (result.census, result.verdict) == (expected.census, expected.verdict)
    assert (result.files, result.nodes, result.edges) == (expected.files, expected.nodes, expected.edges)
    with _store(result) as store, _store(expected) as reference_store:
        for key in (builder.META_CENSUS, builder.META_STATE):
            assert store.get_meta(key) == reference_store.get_meta(key)
        assert store.ranks() == reference_store.ranks()
        assert builder.read_docs_state(store) == _VARIANT_DOCS[variant]
        if variant != "on":
            assert store.doc_counts() == {"doc_files": 0, "doc_mentions": 0, "doc_unresolved": 0}


@pytest.mark.parametrize(("key", "value"), [("doc_paths", "docs/[guide.md"), ("doc_exclude", "CHANGELOG.md, ,")])
def test_an_invalid_doc_pattern_warns_once_per_build_and_the_default_is_used(
    tmp_path, capsys, kanban, pydocs, key, value
):
    default = builder.cold_build(_PROJECT, pydocs, kanban_root=_make_kanban(tmp_path / "default-kanban"))
    capsys.readouterr()
    _project_cfg(kanban, f"[codegraph]\n{key} = {value}\n")
    for build in (builder.cold_build, builder.refresh, builder.rebuild):
        result = build(_PROJECT, pydocs, kanban_root=kanban)
        warnings = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
        assert len(warnings) == 1 and f"codegraph_config.invalid_{key}" in warnings[0], warnings
        assert warnings[0] in result.diagnostics
        assert _table_dump(result.graph, _DOC_TABLES) == _table_dump(default.graph, _DOC_TABLES)
        assert _docs_state(result) == _docs_state(default)


def test_a_cache_of_the_previous_schema_version_gets_its_doc_tables_from_the_next_refresh(tmp_path, kanban, pydocs):
    cold = builder.cold_build(_PROJECT, pydocs, kanban_root=kanban)
    expected = _table_dump(cold.graph, _DOC_TABLES)
    conn = sqlite3.connect(cold.graph)
    conn.executescript("DROP TABLE doc_files; DROP TABLE doc_mentions; DROP TABLE doc_unresolved;")
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION - 1),))
    conn.execute("DELETE FROM meta WHERE key = ?", (builder.META_DOCS,))
    conn.commit()
    conn.close()

    refreshed = builder.refresh(_PROJECT, pydocs, kanban_root=kanban)

    assert refreshed.mode == "cold"
    assert _table_dump(refreshed.graph, _DOC_TABLES) == expected
    assert _docs_state(refreshed) == _VARIANT_DOCS["on"]


# -- removing root caches ------------------------------------------------------

_WORKTREE_LIB = _SCRIPTS / "lib" / "worktree.sh"
_TEMP_LIB = _SCRIPTS / "lib" / "temp.sh"
_CLEANUP = _SCRIPTS / "cleanup" / "cleanup.sh"
_TASK = "CODER-20260101-001-demo"


def _roots(kanban: pathlib.Path) -> pathlib.Path:
    return _codegraph_dir(kanban) / "roots"


def _cached(kanban: pathlib.Path) -> tuple[list[str], list[tuple[str, str]]]:
    """The cache directories under roots/ and the (root hash, root) of every index.tsv line."""
    roots = _roots(kanban)
    dirs = sorted(path.name for path in roots.iterdir() if path.is_dir()) if roots.is_dir() else []
    return dirs, [(entry.root_hash, entry.root) for entry in builder.read_index(roots / "index.tsv")]


def _built(kanban: pathlib.Path, *roots: pathlib.Path) -> None:
    for root in roots:
        assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built


@pytest.mark.parametrize("deleted_first", [True, False], ids=["root-deleted", "root-present"])
def test_remove_root_takes_out_its_directory_and_index_line_and_leaves_another_root_alone(
    tmp_path, kanban, checkout, deleted_first
):
    gone = _copy_fixture(tmp_path, "pybash")
    _built(kanban, checkout, gone)
    gone_hash = builder.root_hash(gone.resolve())
    if deleted_first:
        shutil.rmtree(gone)

    removals = builder.remove_root(gone, project=_PROJECT, kanban_root=kanban)

    assert [(r.root_hash, r.root, r.removed) for r in removals] == [(gone_hash, str(gone.resolve()), True)]
    keep_hash = builder.root_hash(checkout.resolve())
    assert _cached(kanban) == ([keep_hash], [(keep_hash, str(checkout.resolve()))])
    assert builder.read_index(_roots(kanban) / "index.tsv")[0].commit == _git(checkout, "rev-parse", "HEAD").strip()
    assert (_roots(kanban) / "index.tsv").read_text().splitlines()[0] == "root_hash\troot\tcommit\tbuilt_at"


def test_remove_root_with_no_project_searches_every_projects_cache(tmp_path, kanban, checkout):
    (kanban / "projects" / "other").mkdir()
    builder.cold_build("other", checkout, kanban_root=kanban)
    builder.cold_build(_PROJECT, checkout, kanban_root=kanban)
    removals = builder.remove_root(checkout, kanban_root=kanban)
    assert sorted(r.project for r in removals) == ["other", _PROJECT]
    for project in ("other", _PROJECT):
        roots = kanban / "projects" / project / "codegraph" / "roots"
        assert [p.name for p in roots.iterdir()] == ["index.tsv"] and builder.read_index(roots / "index.tsv") == []


def test_remove_root_of_a_root_with_no_cache_writes_nothing(tmp_path, kanban, checkout):
    assert builder.remove_root(checkout, project=_PROJECT, kanban_root=kanban) == ()
    assert not _codegraph_dir(kanban).exists()
    _built(kanban, checkout)
    before = (_roots(kanban) / "index.tsv").stat().st_mtime_ns
    assert builder.remove_root(tmp_path / "never-built", project=_PROJECT, kanban_root=kanban) == ()
    assert (_roots(kanban) / "index.tsv").stat().st_mtime_ns == before


def test_the_sweep_removes_only_caches_whose_recorded_root_is_gone(tmp_path, kanban, checkout):
    gone = _copy_fixture(tmp_path, "pybash")
    _built(kanban, checkout, gone)
    shutil.rmtree(gone)
    stray = _roots(kanban) / "not-a-root-hash"
    stray.mkdir()
    index = _roots(kanban) / "index.tsv"
    index.write_text(index.read_text() + "0123456789abcdef\trelative/root\t\t\n", encoding="utf-8")
    keep_hash = builder.root_hash(checkout.resolve())
    expected_after = (
        sorted([keep_hash, "not-a-root-hash"]),
        [(keep_hash, str(checkout.resolve())), ("0123456789abcdef", "relative/root")],
    )

    before = _cached(kanban)
    dry = builder.sweep_missing_roots(_PROJECT, kanban_root=kanban, dry_run=True)
    assert _cached(kanban) == before, "a dry run deletes nothing"

    swept = builder.sweep_missing_roots(_PROJECT, kanban_root=kanban)

    assert [r.root for r in dry] == [r.root for r in swept] == [str(gone.resolve())]
    assert all(r.removed for r in swept)
    assert _cached(kanban) == expected_after, "a live root, a relative root and an unnamed directory are kept"
    assert builder.sweep_missing_roots(_PROJECT, kanban_root=kanban) == ()


def test_the_sweep_removes_a_recorded_verdict_whose_root_is_gone_and_keeps_a_live_ones(tmp_path, kanban):
    _project_cfg(kanban, "[codegraph]\nenabled = false\n")
    gone, live = _copy_fixture(tmp_path, "pybash"), _copy_fixture(tmp_path, "mixed")
    for root in (gone, live):
        assert not builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    gone_hash, live_hash = builder.root_hash(gone.resolve()), builder.root_hash(live.resolve())
    shutil.rmtree(gone)
    assert _cached(kanban) == (sorted([gone_hash, live_hash]), []), "an unavailable build adds no index line"

    swept = builder.sweep_missing_roots(_PROJECT, kanban_root=kanban)

    assert [(r.root_hash, r.root, r.removed) for r in swept] == [(gone_hash, str(gone.resolve()), True)]
    assert _cached(kanban) == ([live_hash], [])


def test_a_cache_that_cannot_be_removed_keeps_its_index_line(tmp_path, kanban, checkout, monkeypatch):
    gone = _copy_fixture(tmp_path, "pybash")
    _built(kanban, checkout, gone)
    shutil.rmtree(gone)

    def refuse(path, *args, **kwargs):
        raise PermissionError(f"permission denied: {path}")

    monkeypatch.setattr(builder.shutil, "rmtree", refuse)
    (removal,) = builder.sweep_missing_roots(_PROJECT, kanban_root=kanban)
    assert not removal.removed and "permission denied" in removal.error
    assert str(gone.resolve()) in [entry.root for entry in builder.read_index(_roots(kanban) / "index.tsv")]


def test_a_malformed_project_is_refused_before_anything_is_removed(kanban, checkout):
    _built(kanban, checkout)
    before = _cached(kanban)
    for call in (
        lambda: builder.sweep_missing_roots("Bad Name", kanban_root=kanban),
        lambda: builder.remove_root(checkout, project="Bad Name", kanban_root=kanban),
    ):
        with pytest.raises(builder.BuildRefused) as refused:
            call()
        assert refused.value.error == "codegraph_build.project_invalid"
    assert _cached(kanban) == before


def _subprocess_env(tmp_path: pathlib.Path, kanban: pathlib.Path, **extra: str) -> dict[str, str]:
    """A sandboxed kanban root for a bash child: both root variables, its own temp dir, no project exports."""
    env = {
        "KANBAN_ROOT": str(kanban),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "kanban-temp"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        **extra,
    }
    return build_scrubbed_env(home_dir=tmp_path / "home", extra_env=env)


def _module_cli(tmp_path, kanban, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["python3", str(pathlib.Path(builder.__file__)), *args],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
        env=_subprocess_env(tmp_path, kanban),
    )


def test_the_command_line_sweep_prints_one_line_per_cache_and_refuses_a_bad_project(tmp_path, kanban, checkout):
    gone = _copy_fixture(tmp_path, "pybash")
    _built(kanban, checkout, gone)
    shutil.rmtree(gone)

    dry = _module_cli(tmp_path, kanban, "sweep", "--project", _PROJECT, "--dry-run")
    assert dry.returncode == 0, dry.stderr
    gone_dir = _roots(kanban) / builder.root_hash(gone.resolve())
    assert dry.stdout.splitlines() == [f"{gone_dir} (project {_PROJECT}, root {gone.resolve()})"]
    assert gone_dir.is_dir()

    refused = _module_cli(tmp_path, kanban, "sweep", "--project", "Bad Name")
    assert refused.returncode == 2 and refused.stdout == ""
    assert "error:   codegraph_build.project_invalid" in refused.stderr
    assert gone_dir.is_dir()


def test_the_command_line_locate_prints_the_cache_directory_writes_nothing_and_refuses_as_locate_does(
    tmp_path, kanban, checkout
):
    located = _module_cli(tmp_path, kanban, "locate", "--project", _PROJECT, "--root", str(checkout))
    assert located.returncode == 0, located.stderr
    assert located.stdout.splitlines() == [str(builder.locate(_PROJECT, checkout, kanban_root=kanban).graph_dir)]
    assert not (kanban / "projects" / _PROJECT / "codegraph").exists(), "locate wrote the cache"

    unconfigured = _module_cli(tmp_path, kanban, "locate", "--project", _PROJECT)
    assert unconfigured.returncode == 2 and unconfigured.stdout == ""
    assert "error:   codegraph_build.root_unconfigured" in unconfigured.stderr

    refused = _module_cli(tmp_path, kanban, "locate", "--project", "Bad Name", "--root", str(checkout))
    assert refused.returncode == 2 and refused.stdout == ""
    assert "error:   codegraph_build.project_invalid" in refused.stderr


def _dev_tree(tmp_path: pathlib.Path) -> pathlib.Path:
    dev = tmp_path / "dev"
    shutil.copytree(_FIXTURE, dev)
    _git(dev, "init", "-q", "-b", "ai_rc/v1.0.0")
    _git(dev, "add", "-A")
    _git(dev, "commit", "-q", "-m", "fixture")
    return dev


def _worktree_lib(tmp_path, kanban, base: pathlib.Path, body: str, **extra: str) -> subprocess.CompletedProcess:
    script = f"set -uo pipefail\nsource {shlex.quote(str(_TEMP_LIB))}\nsource {shlex.quote(str(_WORKTREE_LIB))}\n{body}"
    env = _subprocess_env(tmp_path, kanban, PGAI_WORKTREE_BASE=str(base), **extra)
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=120, cwd=str(tmp_path), env=env
    )


def _task_worktree(tmp_path, kanban, base: pathlib.Path, dev: pathlib.Path) -> pathlib.Path:
    created = _worktree_lib(
        tmp_path, kanban, base, f'create_task_worktree {_TASK} ai_rc/v1.0.0 ai_feature/{_TASK} "{dev}"'
    )
    assert created.returncode == 0, created.stderr
    worktree = pathlib.Path(created.stdout.strip())
    assert worktree == base / _TASK and worktree.is_dir()
    return worktree


def _teardown(tmp_path, kanban, base, dev, **extra: str) -> subprocess.CompletedProcess:
    return _worktree_lib(tmp_path, kanban, base, f'teardown_task_worktree {_TASK} "{dev}"; echo "rc=$?"', **extra)


def test_tearing_down_a_worktree_removes_its_cache_and_keeps_the_dev_trees_and_the_branch(tmp_path, kanban):
    dev, base = _dev_tree(tmp_path), tmp_path / "worktrees"
    worktree = _task_worktree(tmp_path, kanban, base, dev)
    _built(kanban, dev, worktree)
    dev_hash = builder.root_hash(dev.resolve())

    result = _teardown(tmp_path, kanban, base, dev, PP_project_name=_PROJECT)

    assert result.stdout == "rc=0\n", result.stderr
    assert not worktree.exists()
    assert _cached(kanban) == ([dev_hash], [(dev_hash, str(dev.resolve()))])
    assert f"removed code-graph cache {_roots(kanban) / builder.root_hash(worktree)}" in result.stderr
    assert _git(dev, "branch", "--list", f"ai_feature/{_TASK}").strip(), "teardown never deletes the feature branch"


@pytest.mark.parametrize("cache", ["no-codegraph-dir", "other-root-only"])
def test_teardown_without_a_cache_of_its_worktree_returns_and_prints_what_it_did_before(tmp_path, kanban, cache):
    dev, base = _dev_tree(tmp_path), tmp_path / "worktrees"
    _task_worktree(tmp_path, kanban, base, dev)
    if cache == "other-root-only":
        _built(kanban, dev)
    before = _cached(kanban)

    first = _teardown(tmp_path, kanban, base, dev, PP_project_name=_PROJECT)
    again = _teardown(tmp_path, kanban, base, dev, PP_project_name=_PROJECT)

    assert (first.stdout, first.stderr) == ("rc=0\n", "")
    assert (again.stdout, again.stderr) == ("rc=0\n", "")
    assert _cached(kanban) == before


def test_a_cache_removal_failure_never_fails_the_teardown(tmp_path, kanban):
    dev, base = _dev_tree(tmp_path), tmp_path / "worktrees"
    worktree = _task_worktree(tmp_path, kanban, base, dev)
    _built(kanban, worktree)
    roots = _roots(kanban)
    (roots / builder.root_hash(worktree)).chmod(0o500)
    roots.chmod(0o500)
    try:
        result = _teardown(tmp_path, kanban, base, dev, PP_project_name=_PROJECT)
    finally:
        roots.chmod(0o700)
        (roots / builder.root_hash(worktree)).chmod(0o700)

    assert result.stdout == "rc=0\n"
    assert not worktree.exists()
    assert "code-graph cache removal" in result.stderr and "exited 1" in result.stderr
    assert [entry.root for entry in builder.read_index(roots / "index.tsv")] == [str(worktree)]


def _cleanup(tmp_path, kanban, *flags: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(_CLEANUP), "--project", _PROJECT, *flags],
        capture_output=True,
        text=True,
        timeout=180,
        cwd=str(tmp_path),
        env=_subprocess_env(tmp_path, kanban),
    )


def test_cleanup_sweeps_a_cache_whose_root_was_deleted_and_its_dry_run_deletes_nothing(tmp_path, kanban, checkout):
    (kanban / "projects" / _PROJECT / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv1.0.0\n", encoding="utf-8"
    )
    gone = _copy_fixture(tmp_path, "pybash")
    _built(kanban, checkout, gone)
    shutil.rmtree(gone)
    gone_dir = _roots(kanban) / builder.root_hash(gone.resolve())
    before = _cached(kanban)

    dry = _cleanup(tmp_path, kanban, "--dry-run")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert _cached(kanban) == before, "a dry run deletes nothing"
    assert f"[DRY-RUN] remove code-graph root cache (root no longer exists): {gone_dir}" in dry.stdout

    real = _cleanup(tmp_path, kanban)
    assert real.returncode == 0, real.stdout + real.stderr
    keep_hash = builder.root_hash(checkout.resolve())
    assert _cached(kanban) == ([keep_hash], [(keep_hash, str(checkout.resolve()))])

    for run in (dry, real):
        counts = [
            line.split("root_caches_removed:")[1].split()[0]
            for line in run.stdout.splitlines()
            if "root_caches_removed:" in line
        ]
        assert counts == ["1"], run.stdout


# -- project plugins -----------------------------------------------------------

_PLUGIN_FIXTURE = _FIXTURES / "plugins"


def _plugin_project(kanban: pathlib.Path, *plugins: str, cfg: str = "[codegraph]\nmin_coverage_pct = 0\n") -> str:
    """A project under a generated name whose codegraph/extractors/ holds the named fixture plugins.

    Its coverage floor is 0 unless *cfg* says otherwise, so the fixture root's uncovered files never rule the
    graph out on the floor alone.
    """
    name = f"plugins-{uuid.uuid4().hex[:8]}"
    project = kanban / "projects" / name
    extractors = project / "codegraph" / "extractors"
    extractors.mkdir(parents=True)
    for plugin in plugins:
        shutil.copy(_PLUGIN_FIXTURE / "extractors" / f"{plugin}.py", extractors)
    (project / "project.cfg").write_text(cfg, encoding="utf-8")
    return name


@pytest.fixture
def plugin_root(tmp_path) -> pathlib.Path:
    """The plugin fixture's tiny root: Python, bash, .foo, .bar and one Ruby file, as a plain directory."""
    root = tmp_path / "plugin-root"
    shutil.copytree(_PLUGIN_FIXTURE / "root", root)
    return root


def _coverage(result: builder.BuildResult) -> dict[str, tuple[int, int, str]]:
    return {entry.language: (entry.covered, entry.uncovered, entry.extractor) for entry in result.census.coverage}


def _shipped_rows(graph: str, languages: tuple[str, ...] = ("python", "bash")) -> dict[str, list[tuple]]:
    """The files and nodes rows of *graph* in *languages*."""
    conn = sqlite3.connect(graph)
    try:
        marks = ",".join("?" * len(languages))
        files = conn.execute(
            f"SELECT path, extractor, confidence FROM files WHERE language IN ({marks}) ORDER BY path", languages
        ).fetchall()
        nodes = conn.execute(
            f"SELECT kind, qualified_name, file, line_start FROM nodes WHERE language IN ({marks}) ORDER BY 2, 3, 4",
            languages,
        ).fetchall()
        return {"files": files, "nodes": nodes}
    finally:
        conn.close()


def test_a_project_plugin_claiming_foo_indexes_the_roots_foo_files(kanban, plugin_root):
    project = _plugin_project(kanban, "foo_lines")
    result = builder.cold_build(project, plugin_root, kanban_root=kanban)

    assert result.built and result.plugin_failures == ()
    assert _coverage(result)["foo"] == (2, 0, "foo_lines")
    with _store(result) as store:
        area = [node for node in store.find_nodes("lib/shapes.foo::area") if node.kind is NodeKind.FUNCTION]
        assert [(node.name, node.file, node.line_start) for node in area] == [("area", "lib/shapes.foo", 1)]
        assert store.get_file("lib/report.foo").extractor == "foo_lines"
        assert json.loads(store.get_meta(builder.META_PLUGIN_FAILURES)) == []


def test_a_registry_passed_in_loads_no_plugin(kanban, plugin_root):
    project = _plugin_project(kanban, "foo_lines")
    registry = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])
    result = builder.cold_build(project, plugin_root, kanban_root=kanban, registry=registry)
    assert "foo" not in _coverage(result) and result.plugin_failures == ()


def test_each_failed_plugin_is_one_entry_per_build_its_files_uncovered_and_the_shipped_set_unaffected(
    kanban, plugin_root
):
    plain = builder.cold_build(_plugin_project(kanban), plugin_root, kanban_root=kanban)
    project = _plugin_project(kanban, "foo_lines", "broken_import", "bar_raises", "py_claimer")

    for build in (builder.cold_build, builder.refresh, builder.rebuild):
        result = build(project, plugin_root, kanban_root=kanban)
        assert result.built, build.__name__
        assert [(f.plugin, f.stage) for f in result.plugin_failures] == [
            ("bar_raises", "extract"),
            ("broken_import", "import"),
            ("py_claimer", "register"),
        ], build.__name__
        assert result.plugin_failures[0].error.endswith("(reading data/first.bar; 2 files left uncovered)")
        coverage = _coverage(result)
        assert (coverage["bar"], coverage["ruby"], coverage["foo"]) == ((0, 2, ""), (0, 1, ""), (2, 0, "foo_lines"))
        assert (coverage["python"], coverage["bash"]) == ((2, 0, "ast"), (1, 0, _coverage(plain)["bash"][2]))
        with _store(result) as store:
            assert [(r.path, r.extractor, str(r.confidence)) for r in store.files() if r.language == "bar"] == [
                ("data/first.bar", None, "unparsed"),
                ("data/second.bar", None, "unparsed"),
            ]
            recorded = json.loads(store.get_meta(builder.META_PLUGIN_FAILURES))
            assert [entry["plugin"] for entry in recorded] == ["bar_raises", "broken_import", "py_claimer"]
            assert Census.from_dict(json.loads(store.get_meta(builder.META_CENSUS))) == result.census
        assert _shipped_rows(result.graph) == _shipped_rows(plain.graph)
    assert sorted(builder.refresh(project, plugin_root, kanban_root=kanban).extracted) == [
        "data/first.bar",
        "data/second.bar",
    ], "a refresh tries the failed plugin's files again"


def test_of_two_projects_built_in_one_process_only_the_one_with_the_foo_plugin_indexes_foo(kanban, plugin_root):
    with_plugin, without = _plugin_project(kanban, "foo_lines"), _plugin_project(kanban)
    shared_before = [(what, key, holder.name) for what, key, holder in REGISTRY.claims()]

    first = builder.cold_build(with_plugin, plugin_root, kanban_root=kanban)
    other = builder.cold_build(without, plugin_root, kanban_root=kanban)
    again = builder.refresh(with_plugin, plugin_root, kanban_root=kanban)

    assert _coverage(first)["foo"] == _coverage(again)["foo"] == (2, 0, "foo_lines")
    assert "foo" not in _coverage(other)
    with _store(other) as store:
        assert not any(record.path.endswith(".foo") for record in store.files())
    assert query.where(with_plugin, "area", root=plugin_root, kanban_root=kanban)["outcome"] == "answered"
    assert query.where(without, "area", root=plugin_root, kanban_root=kanban)["outcome"] == "not_indexed"
    assert [(what, key, holder.name) for what, key, holder in REGISTRY.claims()] == shared_before
    assert REGISTRY.lookup("lib/shapes.foo") is None


def test_a_plugin_failure_that_leaves_the_main_language_uncovered_builds_nothing_and_records_why(tmp_path, kanban):
    root = tmp_path / "bar-root"
    _write(root, "data/rows.bar", "".join(f"row {n}\n" for n in range(40)))
    _write(root, "tool.py", "def run():\n    return 1\n")
    project = _plugin_project(kanban, "bar_raises")

    result = builder.cold_build(project, root, kanban_root=kanban)

    assert not result.built and result.verdict.rule == "main_language_uncovered"
    assert [(f.plugin, f.stage) for f in result.plugin_failures] == [("bar_raises", "extract")]
    location = builder.locate(project, root, kanban_root=kanban)
    assert sorted(path.name for path in location.graph_dir.iterdir()) == ["verdict.json"]
    recorded = builder.read_verdict(location)
    assert recorded is not None and recorded.plugin_failures == result.plugin_failures
    status = query.recorded_status(project, root=root, kanban_root=kanban)
    assert [entry["plugin"] for entry in status["plugin_failures"]] == ["bar_raises"]


def test_remove_root_and_the_sweep_leave_the_plugin_directory_in_place(tmp_path, kanban, plugin_root):
    project = _plugin_project(kanban, "foo_lines", "broken_import")
    extractors = kanban / "projects" / project / "codegraph" / "extractors"
    before = _tree_snapshot(extractors)
    gone = tmp_path / "gone-root"
    shutil.copytree(plugin_root, gone)
    for root in (plugin_root, gone):
        assert builder.cold_build(project, root, kanban_root=kanban).built

    assert [r.removed for r in builder.remove_root(plugin_root, project=project, kanban_root=kanban)] == [True]
    assert [r.removed for r in builder.remove_root(plugin_root, kanban_root=kanban)] == []
    shutil.rmtree(gone)
    assert [r.removed for r in builder.sweep_missing_roots(project, kanban_root=kanban)] == [True]

    assert _tree_snapshot(extractors) == before
    assert sorted(path.name for path in (kanban / "projects" / project / "codegraph").iterdir()) == [
        "extractors",
        "roots",
    ]


def test_cleanup_sweeps_a_gone_roots_cache_and_leaves_the_plugin_directory_in_place(tmp_path, kanban, plugin_root):
    project = _plugin_project(kanban, "foo_lines")
    (kanban / "projects" / project / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv1.0.0\n", encoding="utf-8"
    )
    extractors = kanban / "projects" / project / "codegraph" / "extractors"
    before = _tree_snapshot(extractors)
    gone = tmp_path / "gone-root"
    shutil.copytree(plugin_root, gone)
    assert builder.cold_build(project, gone, kanban_root=kanban).built
    gone_dir = kanban / "projects" / project / "codegraph" / "roots" / builder.root_hash(gone.resolve())
    assert gone_dir.is_dir()
    shutil.rmtree(gone)

    run = subprocess.run(
        ["bash", str(_CLEANUP), "--project", project],
        capture_output=True,
        text=True,
        timeout=180,
        cwd=str(tmp_path),
        env=_subprocess_env(tmp_path, kanban),
    )

    assert run.returncode == 0, run.stdout + run.stderr
    counts = [
        line.split("root_caches_removed:")[1].split()[0]
        for line in run.stdout.splitlines()
        if "root_caches_removed:" in line
    ]
    assert counts == ["1"], run.stdout
    assert not gone_dir.exists()
    assert _tree_snapshot(extractors) == before
