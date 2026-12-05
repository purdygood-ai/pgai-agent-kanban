"""
test_codegraph_docs_for.py
==========================
Unit tests for pgai_agent_kanban.codegraph.docs_for — which docs mention a
definition, a file or a change, and which paths docs name that no file has,
answered from the doc tables on the pydocs fixture:

  - The symbol form lists each mention of every definition the name or
    qualified name matches, in the doc tables' order, each with its doc path,
    line, token as written and the definition as a hit (kind, qualified name,
    file, line). An unknown name answers not_indexed with suggestions; a
    known name with no mention answers answered with zero mentions.
  - The file form lists mentions of the file's own node and of every
    definition in it, for a path relative to the root or absolute inside it;
    a doc, a missing file and a path outside the root answer not_indexed.
  - The change form reads the change as impact does: from git against a
    given base, or from a given list. Mentions of changed symbols and changed
    files are listed; after a script a doc names is deleted (or renamed away)
    and the graph refreshed, the docs' unresolved mentions of the old path are
    listed, by equality or by directory-boundary suffix, and no other
    unresolved mention is. A given path gone from graph and root counts as
    deleted.
  - When git cannot give the change (a root that is not a checkout, a base
    that names no commit) the change form refuses with the codegraph_changes
    key, a message that does not say impact, and a remedy that reruns
    docs-for --for-changes with a --changed file or a --base that answers.
  - The unresolved form lists every unresolved mention in the root.
  - Every result carries the docs object (state, reason, files, skipped,
    mentions, unresolved) and the coverage. A root with no graph answers
    not_built, an unavailable graph unavailable; docs off and docs not indexed
    answer unavailable with a reason naming the docs state.
  - docs_for answers exactly one form and refuses none, two, or changed/base
    without for_changes; every result is JSON data and asking writes nothing.
  - The change form after files are touched leaves every file under the
    checkout's .git unchanged and answers as before.

Each checkout is a copy of team/tests/fixtures/codegraph/pydocs (or
main_uncovered) under tmp_path, built into a throwaway kanban root under
tmp_path passed explicitly.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shlex
import shutil
import subprocess

import pytest

from pgai_agent_kanban.codegraph import builder, docs_for

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_PROJECT = "sample"
_ENVELOPE = ["question", "subject", "depth", "project", "root", "outcome", "reason", "remedy", "state"]
_ENVELOPE += ["state_reason", "rule", "coverage", "sizes"]
_FIELDS = ["form", "matches", "mentions", "unresolved", "changed_files", "base", "suggestions", "docs"]
_DOCS = {"state": "indexed", "reason": "", "files": 5, "skipped": 0, "mentions": 8, "unresolved": 1}
_COVERAGE = "coverage: python 100% bash 100%"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path, so a plain fixture copy is walked, not listed by git."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    return root


def _copy(tmp_path: pathlib.Path, name: str = "pydocs") -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / name, root)
    return root


@pytest.fixture
def pydocs(tmp_path, kanban) -> pathlib.Path:
    """The pydocs fixture, built."""
    root = _copy(tmp_path)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def _ask(root: pathlib.Path, kanban: pathlib.Path, **form) -> dict:
    return docs_for.docs_for(_PROJECT, root=root, kanban_root=kanban, **form)


def _mentions(result: dict) -> list[tuple[str, int, str, str, str, str, int]]:
    """Each mention as (doc, line, token, kind, qualified name, file, line)."""
    return [
        (
            m["doc"],
            m["line"],
            m["token"],
            m["target"]["kind"],
            m["target"]["qualified_name"],
            m["target"]["file"],
            m["target"]["line"],
        )
        for m in result["mentions"]
    ]


def _unresolved(result: dict) -> list[tuple[str, int, str]]:
    return [(u["doc"], u["line"], u["path"]) for u in result["unresolved"]]


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _commit_all(root: pathlib.Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path, kanban) -> pathlib.Path:
    """The pydocs fixture plus team/scripts/gone.sh, committed in a git repository, built."""
    root = _copy(tmp_path)
    (root / "team" / "scripts").mkdir(parents=True)
    (root / "team" / "scripts" / "gone.sh").write_text("#!/usr/bin/env bash\necho synced\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "ai_main")
    _commit_all(root, "the pydocs fixture")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def _refresh(root: pathlib.Path, kanban: pathlib.Path) -> None:
    assert builder.refresh(_PROJECT, root, kanban_root=kanban).built


# -- the symbol form -------------------------------------------------------------------


def test_the_symbol_form_lists_each_mention_with_its_doc_line_token_and_definition(pydocs, kanban):
    result = _ask(pydocs, kanban, symbol="restock")
    assert list(result) == _ENVELOPE + _FIELDS
    assert (result["question"], result["subject"], result["depth"], result["form"]) == (
        "docs-for",
        "restock",
        None,
        "symbol",
    )
    assert (result["outcome"], result["reason"]) == ("answered", "1 mention of restock in 1 doc")
    assert _mentions(result) == [
        ("docs/guide.md", 16, "restock", "function", "inventory.stock.restock", "inventory/stock.py", 4)
    ]
    assert [hit["qualified_name"] for hit in result["matches"]] == ["inventory.stock.restock"]
    assert result["docs"] == _DOCS
    assert result["coverage"]["line"] == _COVERAGE
    assert (result["unresolved"], result["changed_files"], result["base"]) == ([], [], None)


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        (
            "inventory.pricing.discount",
            [("docs/guide.md", 5, "inventory.pricing.discount", "function", "inventory.pricing.discount")],
        ),
        ("ship_release", []),
        ("tax", []),
    ],
)
def test_a_symbol_by_qualified_or_bare_name_lists_its_mentions_and_none_answers_with_zero(
    pydocs, kanban, symbol, expected
):
    result = _ask(pydocs, kanban, symbol=symbol)
    assert result["outcome"] == "answered"
    assert [row[:5] for row in _mentions(result)] == expected
    if not expected:
        assert result["reason"] == f"no doc mentions {symbol}"
    assert result["docs"] == _DOCS


def test_a_name_two_definitions_bear_lists_the_mentions_of_both_in_a_stable_order(pydocs, kanban):
    (pydocs / "docs" / "tally.md").write_text(
        "# Tallies\n\n`inventory.stock.Ledger.tally` counts moves.\n\n`inventory.stock.tally` counts units.\n",
        encoding="utf-8",
    )
    _refresh(pydocs, kanban)
    result = _ask(pydocs, kanban, symbol="tally")
    assert [hit["qualified_name"] for hit in result["matches"]] == [
        "inventory.stock.tally",
        "inventory.stock.Ledger.tally",
    ]
    assert _mentions(result) == [
        (
            "docs/tally.md",
            3,
            "inventory.stock.Ledger.tally",
            "method",
            "inventory.stock.Ledger.tally",
            "inventory/stock.py",
            21,
        ),
        ("docs/tally.md", 5, "inventory.stock.tally", "function", "inventory.stock.tally", "inventory/stock.py", 10),
    ]
    assert result["reason"] == "2 mentions of tally in 1 doc"
    assert result == _ask(pydocs, kanban, symbol="tally"), "the same graph gives the same answer"


def test_an_unknown_symbol_answers_not_indexed_with_suggestions_and_the_docs_counts(pydocs, kanban):
    result = _ask(pydocs, kanban, symbol="restoc")
    assert result["outcome"] == "not_indexed"
    assert result["reason"] == "restoc is not defined in any indexed file"
    assert "inventory.stock.restock" in result["suggestions"]
    assert (result["mentions"], result["matches"]) == ([], [])
    assert result["docs"] == _DOCS
    assert result["coverage"]["line"] == _COVERAGE


# -- the file form ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (
            "tools/deploy.sh",
            [
                ("docs/edge-cases.md", 19, "tools/deploy.sh", "script"),
                ("docs/guide.md", 7, "tools/deploy.sh", "script"),
            ],
        ),
        (
            "ops/backup.sh",
            [("docs/edge-cases.md", 20, "ops/backup.sh", "script"), ("docs/guide.md", 11, "backup.sh", "script")],
        ),
        ("inventory/pricing.py", [("docs/guide.md", 5, "inventory.pricing.discount", "function")]),
        ("lib/helpers.sh", [("README.md", 5, "lib/helpers.sh", "script")]),
        ("inventory/__init__.py", []),
    ],
)
def test_the_file_form_lists_mentions_of_the_file_and_of_every_definition_in_it(pydocs, kanban, path, expected):
    result = _ask(pydocs, kanban, file=path)
    assert (result["outcome"], result["form"], result["subject"]) == ("answered", "file", path)
    assert [row[:4] for row in _mentions(result)] == expected
    assert all(row[5] == path for row in _mentions(result))
    assert result["docs"] == _DOCS
    if not expected:
        assert result["reason"] == f"no doc mentions {path} or a definition in it"


def test_the_file_form_reads_an_absolute_path_inside_the_root_as_its_relative_path(pydocs, kanban):
    absolute = _ask(pydocs, kanban, file=str(pydocs / "tools" / "deploy.sh"))
    relative = _ask(pydocs, kanban, file="tools/deploy.sh")
    assert absolute["mentions"] == relative["mentions"] and len(relative["mentions"]) == 2


@pytest.mark.parametrize("path", ["docs/guide.md", "tools/missing.sh", "/elsewhere/tools/deploy.sh"])
def test_a_file_the_graph_does_not_read_answers_not_indexed(pydocs, kanban, path):
    result = _ask(pydocs, kanban, file=path)
    assert (result["outcome"], result["mentions"]) == ("not_indexed", [])
    assert result["reason"]
    assert result["docs"] == _DOCS


# -- the unresolved form ---------------------------------------------------------------


def test_the_unresolved_form_lists_every_unresolved_mention_in_the_root(pydocs, kanban):
    result = _ask(pydocs, kanban, unresolved=True)
    assert (result["outcome"], result["form"], result["subject"]) == ("answered", "unresolved", "")
    assert _unresolved(result) == [("docs/paths.md", 3, "scripts/gone.sh")]
    assert (result["mentions"], result["matches"]) == ([], [])
    assert result["reason"] == "1 unresolved mention in 1 doc"
    assert result["docs"] == _DOCS


# -- the change form -------------------------------------------------------------------


def test_after_a_named_script_is_deleted_the_change_form_lists_the_docs_unresolved_mentions_of_it(repo, kanban):
    before = _ask(repo, kanban, unresolved=True)
    assert _unresolved(before) == [], "team/scripts/gone.sh ends with the docs' scripts/gone.sh"
    _git(repo, "rm", "-q", "tools/deploy.sh", "team/scripts/gone.sh")
    _commit_all(repo, "delete two scripts the docs name")
    _refresh(repo, kanban)
    result = _ask(repo, kanban, for_changes=True, base="HEAD~1")
    assert (result["outcome"], result["form"]) == ("answered", "for-changes")
    assert result["subject"] == "team/scripts/gone.sh, tools/deploy.sh"
    assert _unresolved(result) == [
        ("docs/edge-cases.md", 19, "tools/deploy.sh"),
        ("docs/guide.md", 7, "tools/deploy.sh"),
        ("docs/paths.md", 3, "scripts/gone.sh"),
    ]
    assert result["mentions"] == []
    assert [(e["path"], e["deleted"]) for e in result["changed_files"]] == [
        ("team/scripts/gone.sh", True),
        ("tools/deploy.sh", True),
    ]
    assert result["base"] == {"ref": "HEAD~1", "commit": _git(repo, "rev-parse", "HEAD~1"), "source": "given"}
    assert result["reason"].startswith("0 mentions of 0 changed definitions in 0 docs; ")
    assert "3 unresolved mentions of 2 deleted paths in 3 docs; changed since HEAD~1 (" in result["reason"]
    assert result["docs"]["unresolved"] == 3


def test_an_unresolved_mention_of_a_path_the_change_did_not_delete_is_not_listed(repo, kanban):
    _git(repo, "rm", "-q", "team/scripts/gone.sh")
    _commit_all(repo, "delete the sync script")
    (repo / "docs" / "other.md").write_text("`scripts/elsewhere/gone.sh` and `vendor/gone.sh`\n", encoding="utf-8")
    _refresh(repo, kanban)
    everything = _ask(repo, kanban, unresolved=True)
    assert ("docs/other.md", 1, "vendor/gone.sh") in _unresolved(everything)
    result = _ask(repo, kanban, for_changes=True, base="HEAD~1")
    assert _unresolved(result) == [("docs/paths.md", 3, "scripts/gone.sh")]


def test_a_rename_treats_the_old_path_as_deleted(repo, kanban):
    _git(repo, "mv", "tools/deploy.sh", "tools/ship.sh")
    _commit_all(repo, "rename the deploy script")
    _refresh(repo, kanban)
    result = _ask(repo, kanban, for_changes=True, base="HEAD~1")
    assert {(e["path"], e["deleted"]) for e in result["changed_files"]} == {
        ("tools/deploy.sh", True),
        ("tools/ship.sh", False),
    }
    assert _unresolved(result) == [
        ("docs/edge-cases.md", 19, "tools/deploy.sh"),
        ("docs/guide.md", 7, "tools/deploy.sh"),
    ]
    assert "tools/ship.sh" in [hit["qualified_name"] for hit in result["matches"]]


def test_the_change_form_lists_mentions_of_the_changed_symbols_only(repo, kanban):
    stock = repo / "inventory" / "stock.py"
    stock.write_text(stock.read_text(encoding="utf-8").replace("+ count", "+ count * 1"), encoding="utf-8")
    result = _ask(repo, kanban, for_changes=True, base="HEAD")
    assert [(e["path"], e["ranges"]) for e in result["changed_files"]] == [("inventory/stock.py", [[6, 6]])]
    assert _mentions(result) == [
        ("docs/guide.md", 16, "restock", "function", "inventory.stock.restock", "inventory/stock.py", 4)
    ]
    names = {hit["qualified_name"] for hit in result["matches"]}
    assert {"inventory.stock", "inventory.stock.restock"} <= names
    assert "inventory.stock.tally" not in names, "tally's lines did not change"
    assert result["unresolved"] == []
    assert result["reason"].startswith("1 mention of 2 changed definitions in 1 doc; changed since HEAD (")


def _git_dir_files(root: pathlib.Path) -> dict[str, tuple[int, str]]:
    """The modification time and sha256 of every file under *root*'s .git."""
    return {
        str(path): (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted((root / ".git").rglob("*"))
        if path.is_file()
    }


def test_the_change_form_after_touching_files_leaves_the_checkouts_git_unchanged(repo, kanban):
    stock = repo / "inventory" / "stock.py"
    stock.write_text(stock.read_text(encoding="utf-8").replace("+ count", "+ count * 1"), encoding="utf-8")
    for path in (stock, repo / "docs" / "guide.md"):
        stamp = path.stat().st_mtime_ns + 5_000_000_000
        os.utime(path, ns=(stamp, stamp))
    before = _git_dir_files(repo)
    result = _ask(repo, kanban, for_changes=True, base="HEAD")
    assert _git_dir_files(repo) == before
    assert [(e["path"], e["ranges"]) for e in result["changed_files"]] == [("inventory/stock.py", [[6, 6]])]
    assert _mentions(result) == [
        ("docs/guide.md", 16, "restock", "function", "inventory.stock.restock", "inventory/stock.py", 4)
    ]


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (["tools/deploy.sh"], [("docs/edge-cases.md", 19, "tools/deploy.sh"), ("docs/guide.md", 7, "tools/deploy.sh")]),
        ([("inventory/stock.py", [(10, 12)])], []),
        ([("inventory/stock.py", [(4, 4)])], [("docs/guide.md", 16, "restock")]),
        (["docs/guide.md"], []),
    ],
)
def test_a_given_list_replaces_git_and_its_ranges_pick_the_changed_symbols(pydocs, kanban, changed, expected):
    result = _ask(pydocs, kanban, for_changes=True, changed=changed, base="no-such-ref")
    assert result["outcome"] == "answered"
    assert [row[:3] for row in _mentions(result)] == expected
    assert result["base"] is None, "a given list reads no base"


def test_a_given_path_gone_from_the_graph_and_the_root_counts_as_deleted(pydocs, kanban):
    (pydocs / "tools" / "deploy.sh").unlink()
    _refresh(pydocs, kanban)
    result = _ask(pydocs, kanban, for_changes=True, changed=["tools/deploy.sh"])
    assert _unresolved(result) == [
        ("docs/edge-cases.md", 19, "tools/deploy.sh"),
        ("docs/guide.md", 7, "tools/deploy.sh"),
    ]
    present = _ask(pydocs, kanban, for_changes=True, changed=["docs/guide.md"])
    assert present["unresolved"] == [], "a file still in the root was not deleted"


def test_no_changed_files_answer_with_nothing_found(pydocs, kanban):
    result = _ask(pydocs, kanban, for_changes=True, changed=[])
    assert (result["outcome"], result["reason"], result["subject"]) == ("answered", "no changed files were given", "")
    assert (result["mentions"], result["unresolved"], result["changed_files"]) == ([], [], [])
    assert result["docs"] == _DOCS


@pytest.mark.parametrize(
    ("checkout", "base", "error"),
    [
        ("pydocs", None, "codegraph_changes.not_a_checkout"),
        ("repo", "no-such-ref", "codegraph_changes.base_unresolved"),
    ],
    ids=["not a checkout", "base names no commit"],
)
def test_a_change_git_cannot_give_is_refused_for_docs_for_with_a_docs_for_rerun_that_answers(
    request, kanban, checkout, base, error
):
    root = request.getfixturevalue(checkout)
    with pytest.raises(builder.BuildRefused) as caught:
        _ask(root, kanban, for_changes=True, base=base)
    refusal = caught.value
    assert refusal.error == error
    assert "impact" not in refusal.message.replace(str(root), ""), refusal.message
    words = shlex.split(refusal.remedy)
    verb = str(kanban / "scripts" / "code-graph.sh")
    assert words[:7] == [verb, "--project", _PROJECT, "--root", str(root), "docs-for", "--for-changes"], words
    assert "impact" not in words and "<" not in refusal.remedy
    flag, value = words[7:]
    if base is None:
        assert "so docs-for cannot read what changed" in refusal.message
        assert flag == "--changed" and (root / value).is_file()
        rerun = _ask(root, kanban, for_changes=True, changed=[value])
    else:
        assert (flag, value) == ("--base", _git(root, "rev-parse", "ai_main"))
        rerun = _ask(root, kanban, for_changes=True, base=value)
    assert rerun["outcome"] == "answered", "the remedy's change resolves"


# -- graphs and docs that cannot answer ----------------------------------------------------

_FORMS = [
    {"symbol": "restock"},
    {"file": "tools/deploy.sh"},
    {"for_changes": True, "changed": ["tools/deploy.sh"]},
    {"unresolved": True},
]


@pytest.mark.parametrize("form", _FORMS)
def test_a_root_with_no_graph_answers_not_built_naming_the_build_and_writes_nothing(tmp_path, kanban, form):
    root = _copy(tmp_path)
    result = _ask(root, kanban, **form)
    assert result["outcome"] == "not_built"
    assert result["remedy"].endswith(" refresh")
    assert list(result) == _ENVELOPE + _FIELDS
    assert result["docs"]["state"] == "not indexed" and result["docs"]["mentions"] == 0
    assert (result["mentions"], result["unresolved"]) == ([], [])
    assert not (kanban / "projects" / _PROJECT / "codegraph").exists()


@pytest.mark.parametrize("form", _FORMS)
def test_an_unavailable_graph_answers_unavailable_with_its_reason(tmp_path, kanban, form):
    root = _copy(tmp_path, "main_uncovered")
    assert not builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    result = _ask(root, kanban, **form)
    assert (result["outcome"], result["state"]) == ("unavailable", "unavailable")
    assert "the main language, haskell" in result["reason"]
    assert result["docs"] == {
        "state": "not indexed",
        "reason": "the code graph is unavailable",
        "files": 0,
        "skipped": 0,
        "mentions": 0,
        "unresolved": 0,
    }


@pytest.mark.parametrize("form", _FORMS)
def test_docs_off_answer_unavailable_with_a_reason_naming_doc_links(tmp_path, kanban, form):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\ndoc_links = false\n", encoding="utf-8")
    root = _copy(tmp_path)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    result = _ask(root, kanban, **form)
    assert (result["outcome"], result["state"]) == ("unavailable", "available")
    assert result["reason"].startswith("the docs are off: doc_links = false under [codegraph]")
    assert result["remedy"] == ""
    assert result["docs"] == {"state": "off", "reason": "", "files": 0, "skipped": 0, "mentions": 0, "unresolved": 0}
    assert (result["mentions"], result["unresolved"]) == ([], [])


def _raise_in_link_docs(*args, **kwargs):
    raise RuntimeError("shimmed doc pass failure")


@pytest.mark.parametrize("form", _FORMS)
def test_docs_not_indexed_answer_unavailable_with_the_reason_and_the_refresh(tmp_path, kanban, monkeypatch, form):
    monkeypatch.setattr(builder, "link_docs", _raise_in_link_docs)
    root = _copy(tmp_path)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    result = _ask(root, kanban, **form)
    assert result["outcome"] == "unavailable"
    reason = "the doc pass failed: RuntimeError: shimmed doc pass failure"
    assert result["reason"] == f"the docs are not indexed ({reason})"
    assert result["remedy"].endswith(" refresh")
    assert (result["docs"]["state"], result["docs"]["reason"]) == ("not indexed", reason)


# -- choosing a form, and reading only ---------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        {},
        {"symbol": "restock", "file": "tools/deploy.sh"},
        {"for_changes": True, "unresolved": True},
        {"symbol": "restock", "changed": ["tools/deploy.sh"]},
        {"unresolved": True, "base": "HEAD"},
    ],
)
def test_docs_for_refuses_no_form_two_forms_or_changes_arguments_without_for_changes(pydocs, kanban, form):
    with pytest.raises(ValueError, match="for_changes"):
        _ask(pydocs, kanban, **form)


@pytest.mark.parametrize("form", [{"symbol": "  "}, {"file": ""}])
def test_a_blank_symbol_or_file_is_refused(pydocs, kanban, form):
    with pytest.raises(ValueError, match="blank"):
        _ask(pydocs, kanban, **form)


@pytest.mark.parametrize(
    ("form", "answer"),
    [
        (
            {"symbol": "restock"},
            lambda root, kanban: docs_for.docs_for_symbol(_PROJECT, "restock", root=root, kanban_root=kanban),
        ),
        (
            {"file": "ops/backup.sh"},
            lambda root, kanban: docs_for.docs_for_file(_PROJECT, "ops/backup.sh", root=root, kanban_root=kanban),
        ),
        (
            {"unresolved": True},
            lambda root, kanban: docs_for.docs_for_unresolved(_PROJECT, root=root, kanban_root=kanban),
        ),
    ],
)
def test_docs_for_gives_what_the_form_function_gives(pydocs, kanban, form, answer):
    assert _ask(pydocs, kanban, **form) == answer(pydocs, kanban)


def _snapshot(*roots: pathlib.Path) -> dict[str, str]:
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_every_form_is_json_data_and_asking_writes_nothing(pydocs, kanban):
    before = _snapshot(pydocs, kanban)
    for form in _FORMS:
        result = _ask(pydocs, kanban, **form)
        assert json.loads(json.dumps(result)) == result
    assert _snapshot(pydocs, kanban) == before
