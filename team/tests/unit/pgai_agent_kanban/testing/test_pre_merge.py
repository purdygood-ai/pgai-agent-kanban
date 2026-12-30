"""Tests of pgai_agent_kanban/testing/pre_merge.py: the tests a pre-merge run picks and what it leaves behind."""

from __future__ import annotations

import pathlib
import re
import shutil

import pytest

from pgai_agent_kanban.testing import pre_merge
from tests.fixtures.throwaway_repo import ThrowawayRepo, copy_throwaway_repo

SCRIPT = "team/scripts/dashboard/attention.sh"
TESTS = "team/tests/integration"
TEAM_LINE = 'import pathlib\n_TEAM_DIR = pathlib.Path(__file__).parents[2]\n_SCRIPTS = _TEAM_DIR / "scripts"\n'

# Each file of the toy test tree: what it holds, beside a test that leaves its own name behind when it runs.
CANDIDATES = {
    "test_names_the_script.py": 'SCRIPT = "attention.sh"\n',
    "test_names_a_changed_function.py": 'CALL = "paint_row 3"\n',
    "test_lists_the_folder.py": f'{TEAM_LINE}FOUND = list((_TEAM_DIR / "scripts" / "dashboard").glob("*.sh"))\n',
    "test_lists_a_parent_recursively.py": f'{TEAM_LINE}FOUND = list(_SCRIPTS.rglob("*.sh"))\n',
    "test_lists_a_parent_only.py": f'{TEAM_LINE}FOUND = list(_SCRIPTS.glob("*.sh"))\n',
    "test_names_another_script.py": 'SCRIPT = "pre-attention.sh"\n',
    "conftest.py": 'SCRIPT = "attention.sh"\n',
    "attention_helper.py": 'SCRIPT = "attention.sh"\n',
    "fixtures/test_sample.py": 'SCRIPT = "attention.sh"\n',
}
LEAVES_ITS_NAME = """

def test_runs():
    import os, pathlib

    pathlib.Path(os.environ["RAN_DIR"], pathlib.Path(__file__).name).touch()
"""


def _add(repo: ThrowawayRepo, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        path = repo.tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", message)


def _tests(files: dict[str, str]) -> dict[str, str]:
    return {f"{TESTS}/{name}": text + LEAVES_ITS_NAME for name, text in files.items()}


def _run(repo: ThrowawayRepo, work: pathlib.Path, *args: str) -> tuple[int, set[str]]:
    """Run the pre-merge command on *repo* with its own temp root; its exit status and the test files that ran."""
    ran = work / "ran"
    ran.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(work / "temp"))
        patch.setenv("RAN_DIR", str(ran))
        patch.delenv("PYTEST_ADDOPTS", raising=False)
        patch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")  # the toy tests need no plugin
        status = pre_merge.main(["--repo", str(repo.tree), "--base", "ai_main", *args])
    return status, {path.name for path in ran.iterdir()}


@pytest.fixture(scope="module")
def picked(throwaway_repo_template, tmp_path_factory) -> set[str]:
    """The test files one run picks after a change to one function of SCRIPT."""
    work = tmp_path_factory.mktemp("picked")
    repo = copy_throwaway_repo(throwaway_repo_template, work)
    _add(repo, {SCRIPT: "paint_row() {\n  echo one\n}\n", **_tests(CANDIDATES)}, "tree")
    repo.git("switch", "-q", "-c", "ai_feature/change")
    _add(repo, {SCRIPT: "paint_row() {\n  echo two\n}\n"}, "change")
    status, ran = _run(repo, work, "--suite", "integration")
    assert status == 0
    return ran


@pytest.mark.rule("TEST-09")
@pytest.mark.parametrize(
    ("name", "chosen"),
    [
        pytest.param("test_names_the_script.py", True, id="names-the-changed-file"),
        pytest.param("test_names_a_changed_function.py", True, id="names-a-changed-function"),
        pytest.param("test_lists_the_folder.py", True, id="lists-the-folder"),
        pytest.param("test_lists_a_parent_recursively.py", True, id="lists-a-parent-recursively"),
        pytest.param("test_lists_a_parent_only.py", False, id="lists-only-the-parent"),
        pytest.param("test_names_another_script.py", False, id="names-another-script"),
    ],
)
def test_a_test_is_picked_when_it_names_the_change_or_lists_its_folder(picked, name, chosen):
    assert (name in picked) is chosen


@pytest.mark.rule("TEST-09")
def test_a_helper_naming_the_change_is_not_run_as_a_test(picked):
    assert picked.isdisjoint({"conftest.py", "attention_helper.py", "test_sample.py"})


@pytest.mark.rule("TEST-09")
@pytest.mark.parametrize(
    ("cap", "expected"),
    [
        pytest.param("1", {"test_names_both.py"}, id="cap-keeps-the-most-referencing"),
        pytest.param("0", {"test_names_both.py", "test_a_names_one.py"}, id="zero-is-no-cap"),
    ],
)
def test_no_more_tests_are_picked_than_the_cap(throwaway_repo, tmp_path, cap, expected):
    both = {"test_names_both.py": 'A = "attention.sh paint_row"\n', "test_a_names_one.py": 'A = "attention.sh"\n'}
    _add(throwaway_repo, _tests(both), "tree")
    throwaway_repo.git("switch", "-q", "-c", "ai_feature/change")
    _add(throwaway_repo, {SCRIPT: "paint_row() {\n  echo two\n}\n"}, "change")
    assert _run(throwaway_repo, tmp_path, "--suite", "integration", "--cap", cap) == (0, expected)


@pytest.mark.rule("TEST-09")
@pytest.mark.parametrize(
    ("finding", "status"),
    [pytest.param("", 0, id="checks-pass"), pytest.param('{"summary": "x"}', 1, id="a-check-fails")],
)
def test_a_run_leaves_no_certification_evidence(throwaway_repo, tmp_path, finding, status):
    # A stand-in for every lint and guard: it writes the findings file it is told to, and passes.
    check = f"import sys\nif '--findings-file' in sys.argv:\n    open(sys.argv[-1], 'w').write('[{finding}]')\n"
    checks = [lint.script for lint in pre_merge.RATCHET_LINTS] + [g.script for g in pre_merge.WHOLE_TREE_GUARDS]
    files = {f"team/{script}": check for script in checks}
    files[f"team/{pre_merge.BY_PATH_TEST}"] = LEAVES_ITS_NAME
    files["team/tests/unit/test_names_it.py"] = f'SCRIPT = "attention.sh"\n{LEAVES_ITS_NAME}'
    _add(throwaway_repo, files, "tree")
    throwaway_repo.git("switch", "-q", "-c", "ai_feature/change")
    _add(throwaway_repo, {SCRIPT: "echo two\n"}, "change")
    evidence = {
        "lint/findings-unit.json": "[]",
        "projects/pgai-agent-kanban/green-ledger/no-active-rc/ledger.jsonl": "{}\n",
        "targeted-unit.exit": "0\n",
    }
    for name, text in evidence.items():
        path = tmp_path / "temp" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    done, ran = _run(throwaway_repo, tmp_path)

    assert (done, "test_names_it.py" in ran) == (status, True)
    left = [path for path in (tmp_path / "temp").rglob("*") if path.is_file()]
    assert {str(path.relative_to(tmp_path / "temp")): path.read_text(encoding="utf-8") for path in left} == evidence


INLINE_PYTHON_LINT = "scripts/lint_inline_python.py"
INLINE_PYTHON = "python3 - <<'PY'\nimport os\nprint(os.name)\nPY\n"


def _passing_checks() -> dict[str, str]:
    """Every file a unit run starts, by path: stand-ins that find nothing, and a by-path test that passes."""
    clean = "import sys\nif '--findings-file' in sys.argv:\n    open(sys.argv[-1], 'w').write('[]')\n"
    checks = [lint.script for lint in pre_merge.RATCHET_LINTS] + [g.script for g in pre_merge.WHOLE_TREE_GUARDS]
    return {f"team/{script}": clean for script in checks} | {f"team/{pre_merge.BY_PATH_TEST}": LEAVES_ITS_NAME}


@pytest.mark.rule("LINT-02", "LINT-01")
@pytest.mark.parametrize(
    ("script", "baseline", "status"),
    [
        pytest.param(INLINE_PYTHON, f"{SCRIPT} 1 2\n", 0, id="covered-by-the-baseline"),
        pytest.param(INLINE_PYTHON, "", 1, id="beyond-the-baseline"),
        pytest.param("true\n", f"{SCRIPT} 1 2\n", 1, id="entry-no-longer-needed"),
    ],
)
def test_a_ratchet_finding_in_either_direction_fails_the_run(throwaway_repo, tmp_path, script, baseline, status):
    # The real inline-Python lint, beside stand-ins for every other check.
    files = _passing_checks() | {SCRIPT: script, "team/config/inline-python-allowlist.txt": baseline}
    _add(throwaway_repo, files, "tree")
    own_team = pathlib.Path(pre_merge.__file__).resolve().parents[2]
    shutil.copy(own_team / INLINE_PYTHON_LINT, throwaway_repo.tree / "team" / INLINE_PYTHON_LINT)
    assert _run(throwaway_repo, tmp_path)[0] == status


def _engine_size_lint_finding(kind: str) -> dict[str, str]:
    """A stand-in engine-size lint that reports one finding of *kind*."""
    finding = f'[{{"kind": "{kind}", "summary": "x"}}]'
    return {"team/scripts/lint_engine_size_dupe.py": f"import sys\nopen(sys.argv[-1], 'w').write('{finding}')\n"}


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize("kind", [pytest.param("engine-size", id="engine-file-over-the-ceiling")])
def test_any_finding_of_the_engine_size_lint_fails_the_run(throwaway_repo, tmp_path, kind):
    _add(throwaway_repo, _passing_checks() | _engine_size_lint_finding(kind), "tree")
    assert _run(throwaway_repo, tmp_path)[0] == 1


@pytest.mark.rule("LINT-01")
def test_a_copied_python_function_the_engine_size_lint_reports_is_counted_and_passes_the_run(
    throwaway_repo, tmp_path, capsys
):
    _add(throwaway_repo, _passing_checks() | _engine_size_lint_finding("duplicate-python-def"), "tree")

    status = _run(throwaway_repo, tmp_path)[0]

    printed = capsys.readouterr()
    counted = [
        line
        for line in (printed.out + printed.err).splitlines()
        if "engine-size" in line and "duplicate-python-def" in line and re.search(r"\b1\b", line)
    ]
    assert status == 0
    assert counted, printed.out + printed.err


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    ("script", "text"),
    [
        pytest.param(
            "scripts/lint_env_bootstrap.py",
            "import sys\nopen(sys.argv[-1], 'w').write('[{\"summary\": \"x\"}]')\n",
            id="finding-in-a-guards-file",
        ),
        pytest.param("scripts/check_docs_citations.py", "raise SystemExit(1)\n", id="guard-that-exits-1"),
        pytest.param("scripts/lint_section_parsers.py", "", id="lint-that-writes-no-findings-file"),
    ],
)
def test_one_check_that_does_not_come_back_clean_fails_the_run(throwaway_repo, tmp_path, script, text):
    _add(throwaway_repo, _passing_checks() | {f"team/{script}": text}, "tree")
    assert _run(throwaway_repo, tmp_path)[0] == 1
