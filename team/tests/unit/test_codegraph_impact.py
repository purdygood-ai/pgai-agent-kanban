"""
test_codegraph_impact.py
========================
Unit tests for pgai_agent_kanban.codegraph.impact — what a change touches,
answered from a root's cached graph:

  - On the call-chain fixture (A calls B calls C; D and E call each other; a
    test for A, a test for C, a test file importing C's module without
    calling C; one Ruby file), impact for C's file lists C as changed, B at
    depth 1, A at depth 2 and the tests for A and C, in the query module's
    result envelope with the depth used.
  - Depth 1 omits A; depth 0 lists only the changed symbols and their direct
    tests; a negative or non-integer depth raises ValueError.
  - With D's file changed the walk terminates and lists D and E at most once
    each at every depth from 0 to 5.
  - A changed file the graph does not index is listed under changed as not
    indexed and named on the coverage line; the outcome is not_indexed only
    when every changed file is.
  - A changed file given with line ranges counts only the definitions its
    ranges touch; without ranges, every definition in it.
  - A bash test (no tests edges) covers what it sources and calls; a changed
    test covers itself; a root with no graph answers not_built.
  - Every result is plain JSON data, and asking writes nothing in the
    checkout root or the cache.
  - Given no list, impact reads the changed files from git. In a sandbox
    RC (the chain fixture on a prefixed main branch, an RC branch named by
    the project's Active RC with a commit of its own, a task worktree cut
    from it with two commits) it reports exactly the two task commits'
    files against the merge base with the RC branch, and names that base.
    A given base or a given list replaces the default; an added file
    changes whole, a deleted one is listed as deleted without an error, and
    a hunk inside one function leaves the other function in its file
    unchanged. With Active RC none the base is the merge base with the
    prefixed main branch; a root that is not a git checkout and a base that
    does not resolve are refused, and the verb reports them as exit 2.
  - After files are touched, impact against HEAD leaves the modification
    time and checksum of every file under the checkout's git directories
    unchanged and still reports the edited range.

Each checkout is a copy of a fixture under team/tests/fixtures/codegraph/
under tmp_path, and each kanban root a throwaway directory under tmp_path
passed explicitly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess

import pytest

from pgai_agent_kanban.codegraph import __main__ as cli
from pgai_agent_kanban.codegraph import builder, impact

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_PROJECT = "sample"
_TESTS_OF_C = {"tests.test_c.test_step_c", "tests.test_c", "tests.test_c_module"}
_ENVELOPE_FIELDS = {"question", "subject", "depth", "project", "root", "outcome", "reason", "remedy", "state"}


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path, so a plain fixture copy is walked, not listed by git."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    return root


def _copy(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / name, root)
    return root


@pytest.fixture
def chains(tmp_path, kanban) -> pathlib.Path:
    """The call-chain fixture, built."""
    root = _copy(tmp_path, "chains")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def _impact(changed, root: pathlib.Path, kanban: pathlib.Path, **kwargs) -> dict:
    return impact.impact(_PROJECT, changed, root=root, kanban_root=kanban, **kwargs)


def _names(hits: list[dict]) -> dict[str, int]:
    """Each hit's qualified name with its depth."""
    return {hit["qualified_name"]: hit["depth"] for hit in hits}


def _snapshot(*roots: pathlib.Path) -> dict[str, str]:
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# -- the chain A -> B -> C ---------------------------------------------------------


def test_impact_of_c_lists_c_changed_b_and_a_as_callers_and_the_tests_for_a_and_c(chains, kanban):
    result = _impact(["chain/c.py"], chains, kanban)
    assert result["outcome"] == "answered", result["reason"]
    assert _ENVELOPE_FIELDS <= set(result)
    assert result["question"] == "impact"
    assert result["project"] == _PROJECT
    assert result["root"] == str(chains)
    assert result["state"] == "partial"
    assert result["depth"] == impact.DEFAULT_DEPTH == 2
    assert result["coverage"]["line"] == "coverage: python 100% ruby 0% (1 file not indexed)"
    assert _names(result["changed"]) == {"chain.c": 0, "chain.c.step_c": 0}
    callers = _names(result["callers"])
    assert callers["chain.b.step_b"] == 1
    assert callers["chain.a.step_a"] == 2
    assert all(not name.startswith("tests.") for name in callers)
    step_b = next(hit for hit in result["callers"] if hit["qualified_name"] == "chain.b.step_b")
    assert (step_b["file"], step_b["line"], step_b["relation"], step_b["via"]) == (
        "chain/b.py",
        6,
        "calls",
        "chain.c.step_c",
    )
    tests = _names(result["tests"])
    assert tests["tests.test_a.test_step_a"] == 2
    assert tests["tests.test_c.test_step_c"] == 0
    assert _TESTS_OF_C <= set(tests)
    assert result["complete"] is False
    assert result["changed_files"] == [
        {
            "path": "chain/c.py",
            "given": "chain/c.py",
            "ranges": None,
            "indexed": True,
            "deleted": False,
            "language": "python",
            "symbols": 2,
            "reason": "",
        }
    ]


def test_a_test_file_importing_c_module_without_calling_c_covers_c(chains, kanban):
    result = _impact(["chain/c.py"], chains, kanban)
    module_test = next(hit for hit in result["tests"] if hit["qualified_name"] == "tests.test_c_module")
    assert (module_test["file"], module_test["relation"], module_test["via"]) == (
        "tests/test_c_module.py",
        "imports",
        "chain.c",
    )


def test_depth_one_omits_a(chains, kanban):
    result = _impact(["chain/c.py"], chains, kanban, depth=1)
    assert result["depth"] == 1
    assert "chain.b.step_b" in _names(result["callers"])
    assert not {"chain.a", "chain.a.step_a"} & set(_names(result["callers"]))
    assert "tests.test_a.test_step_a" not in _names(result["tests"])


def test_depth_zero_lists_only_the_changed_symbols_and_their_direct_tests(chains, kanban):
    result = _impact(["chain/c.py"], chains, kanban, depth=0)
    assert result["depth"] == 0
    assert _names(result["changed"]) == {"chain.c": 0, "chain.c.step_c": 0}
    assert result["callers"] == []
    assert set(_names(result["tests"])) == _TESTS_OF_C


def test_a_digit_string_depth_is_accepted(chains, kanban):
    assert _impact(["chain/c.py"], chains, kanban, depth=" 1 ")["depth"] == 1


@pytest.mark.parametrize("depth", [-1, "-1", 1.5, 2.0, "two", "", True, None])
def test_a_negative_or_non_integer_depth_raises(chains, kanban, depth):
    with pytest.raises(ValueError, match="depth must be a whole number of at least 0"):
        _impact(["chain/c.py"], chains, kanban, depth=depth)


# -- the cycle D <-> E -------------------------------------------------------------


@pytest.mark.parametrize("depth", range(6))
def test_the_cycle_terminates_and_lists_d_and_e_once_each(chains, kanban, depth):
    result = _impact(["chain/d.py"], chains, kanban, depth=depth)
    everything = [hit["qualified_name"] for part in ("changed", "callers", "tests") for hit in result[part]]
    for name in ("chain.d.step_d", "chain.e.step_e"):
        assert everything.count(name) <= 1
    assert _names(result["changed"]) == {"chain.d": 0, "chain.d.step_d": 0}
    assert ("chain.e.step_e" in _names(result["callers"])) is (depth >= 1)


# -- files the graph does not index --------------------------------------------------


def test_an_unindexed_changed_file_is_listed_as_not_indexed_and_named_on_the_coverage_line(chains, kanban):
    result = _impact(["tools/chain_report.rb", "chain/c.py"], chains, kanban)
    assert result["outcome"] == "answered"
    ruby = next(hit for hit in result["changed"] if hit["file"] == "tools/chain_report.rb")
    assert (ruby["kind"], ruby["indexed"], ruby["language"], ruby["confidence"]) == ("file", False, "ruby", "unparsed")
    assert all(hit["indexed"] for hit in result["changed"] if hit is not ruby)
    assert result["coverage"]["line"].endswith("; changed but not indexed: tools/chain_report.rb")
    entry = next(entry for entry in result["changed_files"] if entry["path"] == "tools/chain_report.rb")
    assert entry["indexed"] is False and "no extractor reads" in entry["reason"]
    assert "not indexed: tools/chain_report.rb" in result["reason"]


@pytest.mark.parametrize(
    "changed",
    [["tools/chain_report.rb"], ["tools/chain_report.rb", "notes/missing.txt"]],
)
def test_the_outcome_is_not_indexed_only_when_every_changed_file_is(chains, kanban, changed):
    result = _impact(changed, chains, kanban)
    assert result["outcome"] == "not_indexed"
    assert [hit["indexed"] for hit in result["changed"]] == [False] * len(changed)
    assert result["callers"] == [] and result["tests"] == []


def test_a_path_outside_the_root_is_not_indexed_and_an_absolute_path_inside_it_reads(chains, kanban, tmp_path):
    outside = _impact([str(tmp_path / "elsewhere.py")], chains, kanban)
    assert outside["outcome"] == "not_indexed"
    assert "is not under the checkout root" in outside["changed_files"][0]["reason"]
    inside = _impact([str(chains / "chain" / "c.py")], chains, kanban)
    assert _names(inside["changed"]) == {"chain.c": 0, "chain.c.step_c": 0}


def test_no_changed_files_answers_with_empty_lists(chains, kanban):
    result = _impact([], chains, kanban)
    assert result["outcome"] == "answered"
    assert (result["changed"], result["callers"], result["tests"]) == ([], [], [])
    assert result["reason"] == "no changed files were given"


# -- line ranges ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "changed, expected",
    [
        (["chain/a.py"], {"chain.a", "chain.a.step_a", "chain.a.label_a"}),
        ([("chain/a.py", [(10, 11)])], {"chain.a", "chain.a.label_a"}),
        ([impact.ChangedFile("chain/a.py", ((7, 7),))], {"chain.a", "chain.a.step_a"}),
        ({"chain/a.py": [3]}, {"chain.a"}),
        ({"chain/a.py": [(1, 2), 11]}, {"chain.a", "chain.a.label_a"}),
        ([("chain/a.py", [10]), "chain/a.py"], {"chain.a", "chain.a.step_a", "chain.a.label_a"}),
        ([("chain/a.py", [])], set()),
    ],
)
def test_line_ranges_count_only_the_definitions_they_touch(chains, kanban, changed, expected):
    result = _impact(changed, chains, kanban)
    assert set(_names(result["changed"])) == expected
    assert result["changed_files"][0]["symbols"] == len(expected)


def test_a_change_inside_a_only_reaches_what_calls_a(chains, kanban):
    result = _impact([("chain/a.py", [(10, 11)])], chains, kanban)
    assert _names(result["callers"]) == {}
    assert "chain.b.step_b" not in _names(result["callers"])


@pytest.mark.parametrize(
    "changed",
    [[("chain/a.py", [(0, 2)])], [("chain/a.py", [(5, 3)])], [("chain/a.py", ["x"])], [" "], [("a.py", [True])]],
)
def test_a_malformed_path_or_range_raises(chains, kanban, changed):
    with pytest.raises(ValueError, match="changed"):
        _impact(changed, chains, kanban)


# -- other kinds of tests ------------------------------------------------------------


def test_a_bash_test_covers_what_it_sources_and_calls(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    result = _impact([("lib/common.sh", [(4, 6)])], root, kanban, depth=1)
    assert set(_names(result["changed"])) == {"lib/common.sh", "lib/common.sh::log_info"}
    assert _names(result["callers"])["lib/common.sh::greet"] == 1
    covering = {hit["file"] for hit in result["tests"]}
    assert "tests/test_common.sh" in covering


def test_a_changed_test_covers_itself(chains, kanban):
    result = _impact(["tests/test_a.py"], chains, kanban, depth=0)
    tests = {hit["qualified_name"]: hit["relation"] for hit in result["tests"]}
    assert tests["tests.test_a.test_step_a"] == "changed"
    assert tests["tests.test_a"] == "changed"


def test_a_root_with_no_graph_answers_not_built_with_the_build_command(tmp_path, kanban):
    root = _copy(tmp_path, "chains")
    result = _impact(["chain/c.py"], root, kanban)
    assert result["outcome"] == "not_built"
    assert result["remedy"].endswith("refresh")
    assert (result["changed"], result["callers"], result["tests"], result["changed_files"]) == ([], [], [], [])
    assert not {"matches", "hits", "suggestions"} & set(result)


# -- reading, never writing ----------------------------------------------------------


def test_impact_is_json_data_and_writes_nothing(chains, kanban):
    before = _snapshot(chains, kanban)
    result = _impact(["chain/c.py", "tools/chain_report.rb", ("chain/a.py", [(6, 7)])], chains, kanban, depth=3)
    assert json.loads(json.dumps(result)) == result
    assert _snapshot(chains, kanban) == before


# -- changed files read from git -------------------------------------------------------

_RC = "v1.0.0"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _edit(root: pathlib.Path, path: str, old: str, new: str) -> None:
    target = root / path
    text = target.read_text(encoding="utf-8")
    assert old in text, f"{path} no longer holds {old!r}"
    target.write_text(text.replace(old, new), encoding="utf-8")


def _commit_all(root: pathlib.Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _release_state(kanban: pathlib.Path, active_rc: str) -> None:
    project = kanban / "projects" / _PROJECT
    (project / "release-state.md").write_text(f"# Release State\n\n## Active RC\n{active_rc}\n", encoding="utf-8")


_F_PY = 'from chain.a import step_a\n\n\ndef step_f():\n    return step_a()\n\n\ndef label_f():\n    return "f"\n'


@pytest.fixture
def rc_sandbox(tmp_path, kanban) -> dict:
    """The chain fixture on ai_main; ai_rc/v1.0.0 (the Active RC) editing chain/d.py; a task worktree cut from
    the RC whose first commit edits label_a and step_b's bodies and whose second adds chain/f.py; built."""
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[project]\nbranch_prefix = ai_\n", encoding="utf-8")
    _release_state(kanban, _RC)
    dev = _copy(tmp_path, "chains")
    _git(dev, "init", "-q", "-b", "ai_main")
    main_tip = _commit_all(dev, "the chain fixture")
    _git(dev, "checkout", "-q", "-b", f"ai_rc/{_RC}")
    _edit(dev, "chain/d.py", "else 0", "else -1")
    rc_tip = _commit_all(dev, "the RC's own commit")
    worktree = tmp_path / "worktree"
    _git(dev, "worktree", "add", "-q", "-b", "ai_feature/task", str(worktree), f"ai_rc/{_RC}")
    _edit(worktree, "chain/a.py", 'return "a"', 'return "A"')
    _edit(worktree, "chain/b.py", "step_c() * 2", "step_c() * 4")
    _commit_all(worktree, "task: edit label_a and step_b")
    (worktree / "chain" / "f.py").write_text(_F_PY, encoding="utf-8")
    _commit_all(worktree, "task: add chain/f.py")
    assert builder.cold_build(_PROJECT, worktree, kanban_root=kanban).built
    return {"dev": dev, "worktree": worktree, "main_tip": main_tip, "rc_tip": rc_tip}


def _paths(result: dict) -> list[str]:
    return [entry["path"] for entry in result["changed_files"]]


def test_with_no_list_impact_reads_the_task_commits_against_the_merge_base_with_the_rc_branch(rc_sandbox, kanban):
    result = impact.impact(_PROJECT, root=rc_sandbox["worktree"], kanban_root=kanban)
    assert result["outcome"] == "answered", result["reason"]
    assert result["base"] == {"ref": f"ai_rc/{_RC}", "commit": rc_sandbox["rc_tip"], "source": "rc_merge_base"}
    assert _paths(result) == ["chain/a.py", "chain/b.py", "chain/f.py"], "both task commits, not HEAD~1 alone"
    assert "chain/d.py" not in _paths(result), "the RC's own commit is not the task's change"
    assert result["subject"] == "chain/a.py, chain/b.py, chain/f.py"
    assert f"; changed since ai_rc/{_RC} (merge base {rc_sandbox['rc_tip'][:12]})" in result["reason"]


def test_a_hunk_inside_one_function_marks_it_and_not_the_other_function_in_its_file(rc_sandbox, kanban):
    result = impact.impact(_PROJECT, root=rc_sandbox["worktree"], kanban_root=kanban)
    ranges = {entry["path"]: entry["ranges"] for entry in result["changed_files"]}
    assert ranges["chain/a.py"] == [[11, 11]] and ranges["chain/b.py"] == [[7, 7]]
    changed = set(_names(result["changed"]))
    assert {"chain.a.label_a", "chain.b.step_b"} <= changed
    assert "chain.a.step_a" not in changed, "step_a's lines did not change"
    assert _names(result["callers"])["chain.a.step_a"] == 1, "step_a is reached as step_b's caller"


def test_an_added_file_contributes_every_definition_as_changed(rc_sandbox, kanban):
    result = impact.impact(_PROJECT, root=rc_sandbox["worktree"], kanban_root=kanban)
    entry = next(entry for entry in result["changed_files"] if entry["path"] == "chain/f.py")
    assert (entry["ranges"], entry["indexed"], entry["deleted"], entry["symbols"]) == (None, True, False, 3)
    assert {"chain.f", "chain.f.step_f", "chain.f.label_f"} <= set(_names(result["changed"]))


def _git_files(root: pathlib.Path) -> dict[pathlib.Path, tuple[int, str]]:
    """The modification time and sha256 of every file under *root*'s git directory and its common directory."""
    directories = {
        pathlib.Path(_git(root, "rev-parse", "--absolute-git-dir")),
        (root / _git(root, "rev-parse", "--git-common-dir")).resolve(),
    }
    return {
        path: (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for directory in directories
        for path in directory.rglob("*")
        if path.is_file()
    }


def test_impact_against_head_after_touching_files_leaves_every_file_under_git_unchanged(rc_sandbox, kanban):
    worktree = rc_sandbox["worktree"]
    _edit(worktree, "chain/a.py", 'return "A"', 'return "AA"')
    for name in ("chain/a.py", "chain/c.py"):
        stamp = (worktree / name).stat().st_mtime_ns + 5_000_000_000
        os.utime(worktree / name, ns=(stamp, stamp))
    before = _git_files(worktree)
    result = impact.impact(_PROJECT, base="HEAD", root=worktree, kanban_root=kanban)
    assert _git_files(worktree) == before
    assert [(entry["path"], entry["ranges"]) for entry in result["changed_files"]] == [("chain/a.py", [[11, 11]])]
    assert "chain.a.label_a" in _names(result["changed"])


def test_a_given_base_replaces_the_default_and_a_given_list_replaces_git(rc_sandbox, kanban):
    worktree = rc_sandbox["worktree"]
    result = impact.impact(_PROJECT, base="HEAD~1", root=worktree, kanban_root=kanban)
    assert _paths(result) == ["chain/f.py"]
    assert result["base"] == {"ref": "HEAD~1", "commit": _git(worktree, "rev-parse", "HEAD~1"), "source": "given"}
    listed = impact.impact(_PROJECT, ["chain/c.py"], base="no-such-ref", root=worktree, kanban_root=kanban)
    assert _paths(listed) == ["chain/c.py"]
    assert listed["base"] is None, "a given list reads no base"


def test_with_no_active_rc_the_base_is_the_merge_base_with_the_prefixed_main_branch(rc_sandbox, kanban):
    _release_state(kanban, "none")
    result = impact.impact(_PROJECT, root=rc_sandbox["worktree"], kanban_root=kanban)
    assert result["base"] == {"ref": "ai_main", "commit": rc_sandbox["main_tip"], "source": "main_merge_base"}
    assert _paths(result) == ["chain/a.py", "chain/b.py", "chain/d.py", "chain/f.py"]


def test_a_deleted_file_is_listed_under_changed_as_deleted_without_an_error(rc_sandbox, kanban):
    worktree = rc_sandbox["worktree"]
    _git(worktree, "rm", "-q", "chain/e.py")
    _commit_all(worktree, "task: delete chain/e.py")
    assert builder.refresh(_PROJECT, worktree, kanban_root=kanban).built
    result = impact.impact(_PROJECT, root=worktree, kanban_root=kanban)
    assert result["outcome"] == "answered"
    gone = next(hit for hit in result["changed"] if hit["file"] == "chain/e.py")
    assert (gone["kind"], gone["indexed"], gone["deleted"]) == ("file", False, True)
    entry = next(entry for entry in result["changed_files"] if entry["path"] == "chain/e.py")
    assert (entry["deleted"], entry["indexed"], entry["ranges"]) == (True, False, None)
    assert "changed but not indexed" not in result["coverage"]["line"]
    assert "1 changed file is deleted: chain/e.py" in result["reason"]
    alone = impact.impact(_PROJECT, base="HEAD~1", root=worktree, kanban_root=kanban)
    assert alone["outcome"] == "answered", "a deleted file alone is not 'not indexed'"
    assert [hit["deleted"] for hit in alone["changed"]] == [True]


def test_a_clean_worktree_at_its_base_reports_no_change_naming_the_base(rc_sandbox, kanban):
    result = impact.impact(_PROJECT, base="HEAD", root=rc_sandbox["worktree"], kanban_root=kanban)
    assert (result["outcome"], result["changed"], result["changed_files"]) == ("answered", [], [])
    assert result["reason"].startswith("no file changed since HEAD (")


def _verb_exit(capsys, **kwargs) -> tuple[int, str]:
    """impact behind the verb's refusal handling: its exit code and the error contract it prints."""
    code = cli._refused(lambda _args: impact.impact(_PROJECT, **kwargs) and cli.EXIT_ANSWERED)(argparse.Namespace())
    return code, capsys.readouterr().err


def test_a_root_that_is_not_a_git_checkout_is_refused_as_a_usage_error(chains, kanban, capsys):
    with pytest.raises(builder.BuildRefused) as caught:
        impact.impact(_PROJECT, root=chains, kanban_root=kanban)
    assert caught.value.error == "codegraph_changes.not_a_checkout"
    code, err = _verb_exit(capsys, root=chains, kanban_root=kanban)
    assert code == cli.EXIT_USAGE == 2
    assert err.startswith("error:   codegraph_changes.not_a_checkout\nmessage: ")
    assert "impact --changed" in err and "<" not in err


def test_a_base_that_does_not_resolve_is_refused_as_a_usage_error(rc_sandbox, kanban, capsys):
    worktree = rc_sandbox["worktree"]
    with pytest.raises(builder.BuildRefused) as caught:
        impact.impact(_PROJECT, base="no-such-ref", root=worktree, kanban_root=kanban)
    assert caught.value.error == "codegraph_changes.base_unresolved"
    assert caught.value.remedy.endswith(f"impact --base {rc_sandbox['main_tip']}")
    code, err = _verb_exit(capsys, base="no-such-ref", root=worktree, kanban_root=kanban)
    assert code == cli.EXIT_USAGE
    assert "remedy:  " in err and "<" not in err
