"""
test_codegraph_doc_list.py
==========================
Unit tests for pgai_agent_kanban.codegraph.doc_list — the doc list a WRITER
or TESTER prompt carries, on an RC checkout of the pydocs fixture:

  - The RC checkout is a git repository whose ``ai_main`` holds the fixture
    plus a second doc mentioning ``restock`` twice and a script
    ``team/scripts/gone.sh`` (which the fixture's ``docs/paths.md`` names as
    ``scripts/gone.sh``); its RC branch adds two commits, one changing
    ``restock`` and one deleting the script. The block is the heading, one
    line per doc naming both docs (most mentions first, so not path order),
    the unresolved line for the deleted script, then the docs line.
  - A commit made on ``ai_main`` after the RC branched (changing a function
    a doc mentions) is not in the list; both RC commits still are.
  - Doc lines are ordered by mention count, then path, each place named once
    by line. A list longer than the budget drops whole doc lines from the
    end, keeps the unresolved lines and the docs line while it can, and ends
    with the cut-count line; the block never exceeds the budget. A budget of
    1 adds nothing; 0 is ``off``.
  - No change since the base, no doc mentioning the change, ``doc_links =
    false``, an unavailable graph, docs not indexed, no merge base with the
    main branch, a refused root and an error raised inside the read each add
    nothing and say why in the one ``doc list:`` log line.
  - After files are touched the block reads the same and leaves every file
    under the checkout's .git unchanged.

Each checkout is built under tmp_path into a throwaway kanban root passed
explicitly, with ``branch_prefix = ai_`` in the project's project.cfg.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import shutil
import sqlite3
import subprocess

import pytest

from pgai_agent_kanban.codegraph import builder, census, doc_list, docs_for

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_PROJECT = "sample"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")
_STOCKING_DOC = "# Stocking\n\nCall `restock` to add units.\n\nIt lives at `inventory.stock.restock`.\n"
_EXPECTED_DOC_LINES = ["docs/stocking.md: 3 restock, 5 inventory.stock.restock", "docs/guide.md: 16 restock"]
_EXPECTED_UNRESOLVED = ["unresolved docs/paths.md:3 scripts/gone.sh"]
_EXPECTED_DOCS_LINE = "docs: 6 files, 10 mentions, 1 unresolved"
_EXPECTED_BLOCK = [doc_list.HEADING, *_EXPECTED_DOC_LINES, *_EXPECTED_UNRESOLVED, _EXPECTED_DOCS_LINE]


@pytest.fixture(autouse=True)
def _sandbox(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path, and the environment from naming another kanban root."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)
    monkeypatch.delenv("PGAI_TASK_ID", raising=False)


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    _project_cfg(root)
    return root


def _project_cfg(kanban: pathlib.Path, codegraph: str = "") -> pathlib.Path:
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    cfg.write_text("[project]\nbranch_prefix = ai_\n" + (f"\n[codegraph]\n{codegraph}" if codegraph else ""), "utf-8")
    return cfg


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _commit_all(root: pathlib.Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


def _edit(path: pathlib.Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {path}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def _refresh(root: pathlib.Path, kanban: pathlib.Path) -> None:
    assert builder.refresh(_PROJECT, root, kanban_root=kanban).built


@pytest.fixture
def main_only(tmp_path, kanban) -> pathlib.Path:
    """The pydocs fixture, a second restock doc and team/scripts/gone.sh on ai_main, checked out on a fresh RC
    branch with no commit of its own yet, built."""
    root = tmp_path / "pydocs"
    shutil.copytree(_FIXTURES / "pydocs", root)
    (root / "docs" / "stocking.md").write_text(_STOCKING_DOC, encoding="utf-8")
    (root / "team" / "scripts").mkdir(parents=True)
    (root / "team" / "scripts" / "gone.sh").write_text("#!/usr/bin/env bash\necho synced\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "ai_main")
    _commit_all(root, "the pydocs fixture")
    _git(root, "checkout", "-q", "-b", "ai_rc/v0.1.0")
    _refresh(root, kanban)
    return root


@pytest.fixture
def rc(main_only, kanban) -> pathlib.Path:
    """The RC branch with two commits: one changes restock, one deletes team/scripts/gone.sh; built."""
    _edit(main_only / "inventory" / "stock.py", "+ count", "+ count * 1")
    _commit_all(main_only, "count restocked units once")
    _git(main_only, "rm", "-q", "team/scripts/gone.sh")
    _commit_all(main_only, "retire the sync script")
    _refresh(main_only, kanban)
    return main_only


def _list(root: pathlib.Path, kanban: pathlib.Path) -> doc_list.DispatchDocList:
    return doc_list.doc_list_text(_PROJECT, root, kanban_root=kanban)


# -- the block ----------------------------------------------------------------------------


def test_the_block_is_the_heading_the_doc_lines_the_unresolved_line_then_the_docs_line(rc, kanban):
    found = _list(rc, kanban)

    assert found.text.split("\n") == _EXPECTED_BLOCK, found.text
    assert (found.lines, found.cut, found.budget, found.source) == (5, 0, 60, "default")
    branch_point = _git(rc, "rev-parse", "HEAD~2")
    assert (found.branch, found.base) == ("ai_main", branch_point)
    assert found.log_line == f"doc list: added 5 lines root={rc}"
    assert found.warnings == ()


def test_the_block_after_touching_files_leaves_the_checkouts_git_unchanged_and_reads_the_same(rc, kanban):
    for path in (rc / "inventory" / "stock.py", rc / "docs" / "stocking.md"):
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        stamp = path.stat().st_mtime_ns + 5_000_000_000
        os.utime(path, ns=(stamp, stamp))
    git_dir = rc / ".git"
    before = {
        path: (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in git_dir.rglob("*")
        if path.is_file()
    }
    found = _list(rc, kanban)
    assert {
        path: (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in git_dir.rglob("*")
        if path.is_file()
    } == before
    assert found.text.split("\n") == _EXPECTED_BLOCK, found.text


def test_a_main_branch_commit_after_the_branch_point_is_not_in_the_list(rc, kanban):
    branch_point = _git(rc, "rev-parse", "HEAD~2")
    _git(rc, "checkout", "-q", "ai_main")
    _edit(rc / "inventory" / "pricing.py", "def discount", "def discount  ")
    _edit(rc / "inventory" / "stock.py", "def tally", "def tally ")
    _commit_all(rc, "a main-branch change after the RC opened")
    _git(rc, "checkout", "-q", "ai_rc/v0.1.0")
    _refresh(rc, kanban)
    as_of_main_tip = docs_for.docs_for_changes(_PROJECT, base="ai_main", root=rc, kanban_root=kanban)
    assert "inventory.pricing.discount" in {m["token"] for m in as_of_main_tip["mentions"]}, "the probe must bite"

    found = _list(rc, kanban)

    assert found.base == branch_point, "the base is the merge base, not the main branch's tip"
    assert found.text.split("\n") == _EXPECTED_BLOCK, found.text
    assert "discount" not in found.text and "pricing" not in found.text, found.text


@pytest.mark.parametrize(
    ("mentions", "expected"),
    [
        (
            [("b.md", 4, "x"), ("a.md", 9, "y"), ("c.md", 1, "x"), ("c.md", 2, "y"), ("a.md", 3, "x")],
            ["a.md: 3 x, 9 y", "c.md: 1 x, 2 y", "b.md: 4 x"],
        ),
        ([("z.md", 7, "tally"), ("z.md", 7, "tally"), ("y.md", 2, "tally")], ["y.md: 2 tally", "z.md: 7 tally"]),
        ([], []),
    ],
    ids=["most-mentions-then-path", "one-place-once", "none"],
)
def test_doc_lines_order_by_mentions_then_path_naming_each_place_once(mentions, expected):
    given = [{"doc": doc, "line": line, "token": token} for doc, line, token in mentions]
    assert doc_list.doc_lines(given) == expected


# -- the budget -----------------------------------------------------------------------------


def _docs_mentioning_restock(root: pathlib.Path, counts: dict[str, int]) -> None:
    for name, count in counts.items():
        body = "".join(f"Line {at}: `restock`.\n" for at in range(1, count + 1))
        (root / "docs" / name).write_text(body, encoding="utf-8")


@pytest.mark.parametrize("budget", [2, 3, 4, 5, 6, 7, 8, 9])
def test_a_list_over_the_budget_drops_whole_doc_lines_from_the_end_and_says_how_many(rc, kanban, budget):
    _docs_mentioning_restock(rc, {"one.md": 1, "three.md": 3, "four.md": 4})
    _commit_all(rc, "three more docs mention restock")
    _refresh(rc, kanban)
    whole = _list(rc, kanban).text.split("\n")
    doc_part = whole[1:6]
    assert doc_part == [
        "docs/four.md: 1 restock, 2 restock, 3 restock, 4 restock",
        "docs/three.md: 1 restock, 2 restock, 3 restock",
        "docs/stocking.md: 3 restock, 5 inventory.stock.restock",
        "docs/guide.md: 16 restock",
        "docs/one.md: 1 restock",
    ], whole
    assert len(whole) == 8, "the heading, five doc lines, the unresolved line and the docs line"
    cfg = _project_cfg(kanban, f"doc_list_budget_lines = {budget}\n")

    found = _list(rc, kanban)
    lines = found.text.split("\n")

    assert len(lines) == found.lines <= budget, found.text
    assert (found.budget, found.source) == (budget, str(cfg))
    assert found.log_line == f"doc list: added {len(lines)} lines root={rc}"
    if budget >= len(whole):
        assert lines == whole and found.cut == 0
        return
    assert lines[0] == doc_list.HEADING
    kept = [line for line in lines if line in doc_part]
    assert kept == doc_part[: len(kept)], "whole doc lines are dropped from the end, fewest mentions first"
    unresolved_kept = _EXPECTED_UNRESOLVED[0] in lines
    assert unresolved_kept is (budget >= 4), "room left after the heading, the docs line and the cut line"
    assert not (kept and not unresolved_kept), "the unresolved line outlives every doc line"
    cut_docs, cut_unresolved = len(doc_part) - len(kept), 0 if unresolved_kept else 1
    assert found.cut == cut_docs + cut_unresolved
    assert lines[-1] == doc_list.cut_line(cut_docs, cut_unresolved, budget, found.base), lines
    assert lines[-1].startswith(f"cut: {cut_docs} doc") and f"--base {found.base} " in lines[-1]
    docs_line = "docs: 9 files, 18 mentions, 1 unresolved"
    assert (docs_line in lines) is (budget >= 3), lines


def test_unresolved_lines_are_cut_only_once_no_doc_line_is_left(rc, kanban):
    _project_cfg(kanban, "doc_list_budget_lines = 2\n")
    found = _list(rc, kanban)

    assert found.text.split("\n") == [doc_list.HEADING, doc_list.cut_line(2, 1, 2, found.base)]
    assert found.cut == 3
    assert "cut: 2 docs and 1 unresolved mention past doc_list_budget_lines = 2; " in found.text


def test_a_budget_of_1_adds_nothing_and_0_is_off(rc, kanban):
    _project_cfg(kanban, "doc_list_budget_lines = 1\n")
    found = _list(rc, kanban)
    assert (found.text, found.lines) == ("", 0)
    reason = "doc_list_budget_lines = 1 leaves no room for the heading and the cut line"
    assert found.log_line == f"doc list: not added ({reason}) root={rc}"

    cfg = _project_cfg(kanban, "doc_list_budget_lines = 0\n")
    found = _list(rc, kanban)
    assert (found.text, found.lines, found.budget) == ("", 0, 0)
    assert found.log_line == f"doc list: off (doc_list_budget_lines = 0 in {cfg}) root={rc}"


def test_a_budget_that_is_not_a_number_warns_once_and_uses_the_default(rc, kanban):
    _project_cfg(kanban, "doc_list_budget_lines = lots\npack_budget_lines = many\n")
    found = _list(rc, kanban)

    assert found.budget == census.DOC_LIST_BUDGET_LINES_DEFAULT and found.text.split("\n") == _EXPECTED_BLOCK
    assert len(found.warnings) == 1 and "doc_list_budget_lines" in found.warnings[0], found.warnings
    assert found.warnings[0].startswith("codegraph: WARNING: "), found.warnings


# -- nothing added -----------------------------------------------------------------------------


def _raise_in_link_docs(*_args, **_kwargs):
    raise RuntimeError("shimmed doc pass failure")


def _explode(*_args, **_kwargs):
    raise sqlite3.DatabaseError("database disk image is malformed")


def test_no_change_since_the_base_adds_nothing(main_only, kanban):
    found = _list(main_only, kanban)
    since = f"the merge base {_git(main_only, 'rev-parse', 'HEAD')[:12]} of HEAD with ai_main"
    assert (found.text, found.lines) == ("", 0)
    assert found.log_line == f"doc list: not added (no file changed since {since}) root={main_only}"


def test_a_change_no_doc_mentions_adds_nothing(main_only, kanban):
    _edit(main_only / "inventory" / "stock.py", "return len(self.moves)", "return len(self.moves) + 0")
    _commit_all(main_only, "a change no doc mentions")
    _refresh(main_only, kanban)
    found = _list(main_only, kanban)

    assert found.text == ""
    assert found.log_line.startswith("doc list: not added (no doc mentions what changed since the merge base ")
    assert found.log_line.endswith(" (1 changed file)) root=" + str(main_only)), found.log_line


def test_doc_links_false_adds_nothing(rc, kanban):
    cfg = _project_cfg(kanban, "doc_links = false\n")
    _refresh(rc, kanban)
    found = _list(rc, kanban)

    assert found.text == ""
    assert found.log_line == f"doc list: not added (doc_links = false in {cfg}) root={rc}"


def test_an_unavailable_graph_adds_nothing(rc, kanban):
    _project_cfg(kanban, "enabled = false\n")
    found = _list(rc, kanban)

    assert found.text == ""
    assert found.log_line.startswith("doc list: not added ([codegraph] enabled = false in "), found.log_line


def test_a_graph_that_was_never_built_adds_nothing(tmp_path, kanban):
    root = tmp_path / "unbuilt"
    shutil.copytree(_FIXTURES / "pydocs", root)
    found = _list(root, kanban)

    assert found.text == ""
    assert found.log_line.startswith(f"doc list: not added (no code graph has been built for {root}"), found.log_line
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists(), "nothing is built"


def test_docs_not_indexed_add_nothing(rc, kanban, monkeypatch):
    monkeypatch.setattr(builder, "link_docs", _raise_in_link_docs)
    _edit(rc / "inventory" / "stock.py", "+ count * 1", "+ count * 2")
    _refresh(rc, kanban)
    found = _list(rc, kanban)

    assert found.text == ""
    reason = "the docs are not indexed (the doc pass failed: RuntimeError: shimmed doc pass failure)"
    assert found.log_line == f"doc list: not added ({reason}) root={rc}"


def test_no_merge_base_with_the_main_branch_adds_nothing(rc, kanban):
    _git(rc, "branch", "-q", "-m", "ai_main", "ai_old_main")
    found = _list(rc, kanban)

    assert (found.text, found.base) == ("", "")
    assert found.log_line.startswith(f"doc list: not added (HEAD in {rc} has no merge base with a local branch ai_main")


def test_a_refused_root_adds_nothing(tmp_path, kanban):
    missing = tmp_path / "no-such-checkout"
    found = _list(missing, kanban)

    assert found.text == ""
    assert found.log_line == f"doc list: not added (checkout root {missing} is not a directory) root={missing}"


def test_an_error_inside_the_read_adds_nothing_and_names_it(rc, kanban, monkeypatch):
    monkeypatch.setattr(docs_for, "docs_for_changes", _explode)
    found = _list(rc, kanban)

    assert (found.text, found.lines, found.cut) == ("", 0, 0)
    reason = "the doc list could not be produced: database disk image is malformed"
    assert found.log_line == f"doc list: not added ({reason}) root={rc}"
    assert found.to_dict()["log_line"] == found.log_line
