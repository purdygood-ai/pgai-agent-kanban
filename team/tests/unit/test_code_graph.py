"""
test_code_graph.py — the operator verb ``team/scripts/code-graph.sh``.

Coverage:
  - ``--help`` (and ``-h``) exits 0 and lists exactly the flags --project,
    --root, --json, --depth, --changed, --base, --tests-only, --budget-lines,
    --symbol, --file, --for-changes, --unresolved, --no-repair, --kind, --limit
    and --help, and the subcommands search, where, callers, callees, file,
    tests-for, impact, map, pack, docs-for, status, extractors, refresh,
    rebuild and health; it names
    docs-for's four forms and gives docs-for its exit 3 and 4 wording.
  - An unknown flag gets the shared parser's uniform message and exit 2,
    wherever it sits on the command line.
  - The code-graph module's exit codes pass through: 0 answered, 2 usage
    (a bad subcommand, a flag with no value, no subcommand, a ghost
    project), 3 unavailable, 4 not indexed; flags work before or after the
    subcommand; --project falls back to $PGAI_PROJECT_NAME.
  - impact on the call-chain fixture prints the changed, callers (depth 2)
    and tests sections and the coverage line; --changed takes several paths
    after one flag, --tests-only prints only the test file paths, --json the
    impact module's result; --depth 0 is accepted for impact alone; exit 4
    only when every changed file is not indexed, exit 3 for an unavailable
    project; a repeated --changed is refused with exit 2 and the error
    contract. Run inside a task, each impact run adds one to impact's count.
  - map prints the golden repo map of the Python-plus-bash fixture;
    --budget-lines reaches the module before or after the subcommand and caps
    the printed lines; 0, a non-number or no value exits 2; --json carries
    the text's entries in order; run inside a task it adds one to map's count.
  - pack --symbol area prints the golden pack; every repeated --symbol and
    --file, before or after the subcommand and in the --flag=value form,
    reaches the module; a flag with no value exits 2; no name exits 2 with
    the error contract; --json carries the text's entries; run inside a task
    it adds one to pack's count.
  - docs-for SYMBOL, --file PATH, --for-changes --changed A B, --for-changes
    --base REF and --unresolved, and their refusals, give the stdout and exit
    code the code-graph module gives the same arguments; a repeated --changed
    after docs-for is refused with exit 2 and the error contract, and its
    remedy, run as printed, answers docs-for --for-changes with every path.
  - search rect prints the golden hits and exits 0, --limit 3 three hits,
    ``more: 2 not shown`` and the coverage line; every --kind given, before
    or after the subcommand and in the --kind=value form, reaches the module;
    a quoted text of several words reaches it as one argument; --json is the
    search module's result; no match exits 4 with where's stdout; a blank
    text, an unknown kind, a limit of 0 or 201 exit 2 with the error contract;
    an unavailable project exits 3; --kind and --limit after another
    subcommand exit 2; run inside a task it adds one to search's count.
  - extractors exits 0 and lists the extractors and the uncovered languages,
    even on a root whose graph is unavailable; --json is the listing
    function's result; run inside a task it adds one to extractors' count.
  - health on the project's dev tree exits 0 healthy with --json carrying
    the bytes health.json holds; --no-repair on a removed cache exits 3
    degraded and builds nothing; --root and an unknown flag exit 2; status
    then prints the record's health line, all through the module.
  - The script is committed mode 0755.

The script runs as a real subprocess, in its own process group, from a
directory outside the repository, under an environment built from an
explicit set; its kanban root and the fixture checkouts are under tmp_path.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess

import pytest

from pgai_agent_kanban.codegraph import builder, extractor_listing, impact, search
from pgai_agent_kanban.metrics import codegraph_queries
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "code-graph.sh"
_MODULE = _TEAM_DIR / "pgai_agent_kanban" / "codegraph" / "__main__.py"
_FIXTURES = _TEAM_DIR / "tests" / "fixtures" / "codegraph"
_PROJECT = "sample"
_FLAGS = (
    "--project",
    "--root",
    "--json",
    "--depth",
    "--changed",
    "--base",
    "--tests-only",
    "--budget-lines",
    "--symbol",
    "--file",
    "--for-changes",
    "--unresolved",
    "--no-repair",
    "--kind",
    "--limit",
    "--kanban-root",
    "--help",
)
_SUBCOMMANDS = (
    "search",
    "where",
    "callers",
    "callees",
    "file",
    "tests-for",
    "impact",
    "map",
    "pack",
    "docs-for",
    "status",
    "extractors",
    "refresh",
    "rebuild",
    "health",
)
_CHAINS_COVERAGE = "coverage: python 100% ruby 0% (1 file not indexed)"


@pytest.fixture
def kanban(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    return root


def _checkout(tmp_path: pathlib.Path, fixture: str) -> pathlib.Path:
    root = tmp_path / fixture
    shutil.copytree(_FIXTURES / fixture, root)
    return root


def _run(
    tmp_path: pathlib.Path,
    kanban: pathlib.Path,
    *argv: str,
    extra_env: dict | None = None,
    program: tuple[str, ...] = ("bash", str(_SCRIPT)),
):
    """Run *program* (default the script) with *argv*; returns the CompletedProcess."""
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "scratch").mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
            **(extra_env or {}),
        },
    )
    args = [*program, *argv]
    proc = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(tmp_path),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"exit {result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def test_the_script_is_committed_executable():
    assert os.access(_SCRIPT, os.X_OK), f"{_SCRIPT} is not executable"


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_lists_exactly_its_flags_and_every_subcommand(tmp_path, kanban, flag):
    result = _run(tmp_path, kanban, flag)

    assert result.returncode == 0, _diagnostic(result)
    listed = set(re.findall(r"(?<![\w-])--[a-z][\w-]*", result.stdout))
    assert listed == set(_FLAGS), _diagnostic(result)
    subcommands = re.findall(r"^  ([a-z][\w-]*) ", result.stdout.partition("Subcommands:")[2], re.MULTILINE)
    assert tuple(subcommands) == _SUBCOMMANDS, _diagnostic(result)


def test_help_names_the_docs_for_forms_and_its_exit_codes(tmp_path, kanban):
    result = _run(tmp_path, kanban, "--help")

    assert result.returncode == 0, _diagnostic(result)
    flat = " ".join(result.stdout.split())
    for form in (
        "docs-for SYMBOL",
        "docs-for --file PATH",
        "docs-for --for-changes [--changed PATH...] [--base REF]",
        "docs-for --unresolved",
    ):
        assert form in flat, _diagnostic(result)
    exits = flat.partition("Exit codes:")[2]
    assert "health: degraded; docs-for: also the docs are off or not indexed 4" in exits, _diagnostic(result)
    assert exits.endswith("docs-for: the SYMBOL or --file is not)"), _diagnostic(result)


@pytest.mark.parametrize(
    "argv",
    [
        ["--colour"],
        ["--project", _PROJECT, "status", "--colour"],
        ["where", "area", "--colour=blue"],
        ["docs-for", "--unresolved", "--colour"],
    ],
)
def test_an_unknown_flag_gets_the_uniform_message_and_exit_2(tmp_path, kanban, argv):
    result = _run(tmp_path, kanban, *argv)

    assert result.returncode == 2, _diagnostic(result)
    assert "code-graph.sh: unknown argument: --colour" in result.stderr, _diagnostic(result)
    assert result.stdout == ""


def test_the_module_exit_codes_pass_through(tmp_path, kanban):
    pybash = _checkout(tmp_path, "pybash")
    mixed = _checkout(tmp_path, "mixed")
    uncovered = _checkout(tmp_path, "main_uncovered")
    assert builder.cold_build(_PROJECT, mixed, kanban_root=kanban).built
    cases = [
        (["--project", _PROJECT, "--root", str(pybash), "where", "area"], 0),
        (["where", "area", "--root", str(pybash), "--project", _PROJECT, "--depth", "2"], 0),
        (["--project", _PROJECT, "--root", str(mixed), "where", "audit_levels"], 4),
        (["--project", _PROJECT, "--root", str(uncovered), "status"], 3),
        (["--project", _PROJECT, "--root", str(uncovered), "extractors"], 0),
        (["extractors", "--project", _PROJECT, "--root", str(mixed), "bogus"], 2),
        (["--project", _PROJECT, "--root", str(pybash), "bogus"], 2),
        (["--project", _PROJECT, "--root"], 2),
        (["--project", _PROJECT], 2),
        (["--project", "ghost-project", "status"], 2),
    ]
    for argv, code in cases:
        result = _run(tmp_path, kanban, *argv)
        assert result.returncode == code, f"{argv}\n{_diagnostic(result)}"


def test_project_falls_back_to_the_project_name_variable(tmp_path, kanban):
    pybash = _checkout(tmp_path, "pybash")

    result = _run(tmp_path, kanban, "--root", str(pybash), "where", "area", extra_env={"PGAI_PROJECT_NAME": _PROJECT})

    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines()[-1] == "coverage: python 100% bash 100%"


# -- impact ------------------------------------------------------------------------


@pytest.fixture
def chains(tmp_path: pathlib.Path, kanban: pathlib.Path) -> pathlib.Path:
    """The call-chain fixture (A calls B calls C, D and E call each other, one Ruby file), built."""
    root = _checkout(tmp_path, "chains")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def test_impact_prints_the_three_sections_then_the_coverage_line_and_exits_0(tmp_path, kanban, chains):
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(chains), "impact", "--changed", "chain/c.py")

    assert result.returncode == 0, _diagnostic(result)
    lines = result.stdout.splitlines()
    assert lines[:9] == [
        "changed:",
        "module c chain/c.py:1 [clean]",
        "function step_c chain/c.py:6 [clean]",
        "callers (depth 2):",
        "module b chain/b.py:1 [clean]",
        "function step_b chain/b.py:6 [clean]",
        "module a chain/a.py:1 [clean]",
        "function step_a chain/a.py:6 [clean]",
        "tests:",
    ], _diagnostic(result)
    assert "test test_step_a tests/test_a.py:4 [clean]" in lines
    assert lines[-1] == _CHAINS_COVERAGE


def test_changed_takes_several_paths_after_one_flag_and_json_is_the_impact_result(tmp_path, kanban, chains):
    result = _run(
        tmp_path,
        kanban,
        *("impact", "--changed", "chain/c.py", "tools/chain_report.rb", "--depth", "0", "--json"),
        *("--project", _PROJECT, "--root", str(chains)),
    )

    assert result.returncode == 0, _diagnostic(result)
    expected = impact.impact(
        _PROJECT, ["chain/c.py", "tools/chain_report.rb"], depth=0, root=chains, kanban_root=kanban
    )
    assert json.loads(result.stdout) == expected
    assert [entry["path"] for entry in expected["changed_files"]] == ["chain/c.py", "tools/chain_report.rb"]


@pytest.mark.parametrize(
    "changed, expected",
    [
        (["chain/c.py"], "tests/test_c.py\ntests/test_c_module.py\ntests/test_a.py\n"),
        (["chain/e.py"], ""),
    ],
)
def test_tests_only_prints_only_the_test_file_paths(tmp_path, kanban, chains, changed, expected):
    result = _run(
        tmp_path, kanban, "--project", _PROJECT, "--root", str(chains), "impact", "--tests-only", "--changed", *changed
    )

    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == expected


def test_impact_exit_codes(tmp_path, kanban, chains):
    uncovered = _checkout(tmp_path, "main_uncovered")
    flags = ["--project", _PROJECT, "--root", str(chains)]
    cases = [
        ([*flags, "impact", "--changed", "chain/c.py", "--depth", "0"], 0),
        ([*flags, "impact", "--changed", "chain/c.py", "tools/chain_report.rb"], 0),
        ([*flags, "impact", "--changed", "tools/chain_report.rb"], 4),
        (["--project", _PROJECT, "--root", str(uncovered), "impact", "--changed", "server/Main.hs"], 3),
        ([*flags, "where", "step_c", "--depth", "0"], 2),
        ([*flags, "callers", "step_c", "--depth", "0"], 2),
        ([*flags, "callees", "step_c", "--depth", "0"], 2),
        ([*flags, "tests-for", "step_c", "--depth", "0"], 2),
        ([*flags, "impact", "--changed", "chain/c.py", "--depth", "-1"], 2),
        ([*flags, "impact", "chain/c.py"], 2),
        ([*flags, "where", "step_c", "--changed", "chain/c.py"], 2),
        ([*flags, "impact", "--changed", "chain/c.py", "--json", "--tests-only"], 2),
    ]
    for argv, code in cases:
        result = _run(tmp_path, kanban, *argv)
        assert result.returncode == code, f"{argv}\n{_diagnostic(result)}"


@pytest.mark.parametrize(
    "changed",
    [
        ["--changed", "chain/c.py", "--changed", "chain/d.py"],
        ["--changed=chain/c.py", "--changed", "chain/d.py"],
    ],
)
def test_a_repeated_changed_is_refused_naming_every_path_in_one_flag(tmp_path, kanban, chains, changed):
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(chains), "impact", *changed)

    assert result.returncode == 2, _diagnostic(result)
    assert result.stdout == ""
    assert "error:   codegraph_cli.changed_repeated" in result.stderr
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    verb = kanban / "scripts" / "code-graph.sh"
    assert remedy.removeprefix("remedy:").strip() == (
        f"{verb} --project {_PROJECT} --root {chains} impact --changed chain/c.py chain/d.py"
    )


def test_each_impact_run_inside_a_task_adds_one_to_its_count(tmp_path, kanban, chains):
    tasks = kanban / "projects" / _PROJECT / "tasks"
    folder = tasks / "CODER-20260101-001-sample-task"
    (folder / "artifacts").mkdir(parents=True)
    task_env = {"PGAI_TASK_ID": folder.name, "PGAI_TASKS_DIR": str(tasks)}
    flags = ["--project", _PROJECT, "--root", str(chains)]
    for argv in (
        ["impact", "--changed", "chain/c.py"],
        ["impact", "--changed", "chain/c.py", "--tests-only"],
        ["where", "step_c"],
    ):
        result = _run(tmp_path, kanban, *flags, *argv, extra_env=task_env)
        assert result.returncode == 0, _diagnostic(result)

    assert codegraph_queries.load_query_counts(folder) == {"impact": 2, "where": 1}


# -- map ---------------------------------------------------------------------------


def test_map_prints_the_golden_and_budget_lines_reaches_the_module_and_counts_inside_a_task(tmp_path, kanban):
    pybash = _checkout(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, pybash, kanban_root=kanban).built
    tasks = kanban / "projects" / _PROJECT / "tasks"
    folder = tasks / "CODER-20260101-001-sample-task"
    (folder / "artifacts").mkdir(parents=True)
    task_env = {"PGAI_TASK_ID": folder.name, "PGAI_TASKS_DIR": str(tasks)}
    flags = ["--project", _PROJECT, "--root", str(pybash)]

    result = _run(tmp_path, kanban, *flags, "map", extra_env=task_env)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == (_FIXTURES / "golden" / "pybash-map.txt").read_text(encoding="utf-8")
    assert codegraph_queries.load_query_counts(folder) == {"map": 1}

    for argv in (["map", "--budget-lines", "3"], ["--budget-lines", "3", *flags[:2], "map", *flags[2:]]):
        result = _run(tmp_path, kanban, *flags, *argv) if argv[0] == "map" else _run(tmp_path, kanban, *argv)
        assert result.returncode == 0, _diagnostic(result)
        assert len(result.stdout.splitlines()) == 3, _diagnostic(result)
        assert result.stdout.splitlines()[-1] == "coverage: python 100% bash 100%"

    result = _run(tmp_path, kanban, *flags, "map", "--json", "--budget-lines", "4")
    assert result.returncode == 0, _diagnostic(result)
    entries = json.loads(result.stdout)["entries"]
    text = _run(tmp_path, kanban, *flags, "map", "--budget-lines", "4").stdout.splitlines()
    assert [line.split(" ")[1] for line in text[:-1]] == [entry["qualified_name"] for entry in entries]


@pytest.mark.parametrize("budget", [["--budget-lines", "0"], ["--budget-lines", "ten"], ["--budget-lines"]])
def test_map_budget_lines_that_is_not_a_whole_number_of_at_least_1_exits_2(tmp_path, kanban, budget):
    pybash = _checkout(tmp_path, "pybash")
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(pybash), "map", *budget)
    assert result.returncode == 2, _diagnostic(result)
    assert "--budget-lines" in result.stderr, _diagnostic(result)
    assert result.stdout == ""


# -- pack --------------------------------------------------------------------------


def test_pack_prints_the_golden_and_counts_one_run_inside_a_task(tmp_path, kanban):
    pybash = _checkout(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, pybash, kanban_root=kanban).built
    tasks = kanban / "projects" / _PROJECT / "tasks"
    folder = tasks / "CODER-20260101-001-sample-task"
    (folder / "artifacts").mkdir(parents=True)
    task_env = {"PGAI_TASK_ID": folder.name, "PGAI_TASKS_DIR": str(tasks)}

    result = _run(
        tmp_path, kanban, "--project", _PROJECT, "--root", str(pybash), "pack", "--symbol", "area", extra_env=task_env
    )
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == (_FIXTURES / "golden" / "pybash-pack-area.txt").read_text(encoding="utf-8")
    assert codegraph_queries.load_query_counts(folder) == {"pack": 1}


@pytest.mark.parametrize(
    "where",
    ["after", "before", "equals"],
)
def test_every_repeated_symbol_and_file_reaches_the_module(tmp_path, kanban, where):
    pybash = _checkout(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, pybash, kanban_root=kanban).built
    flags = ["--project", _PROJECT, "--root", str(pybash)]
    pairs = [("--symbol", "greet"), ("--symbol", "describe"), ("--file", "lib/colors.sh"), ("--file", "notes.txt")]
    names = [f"{flag}={value}" for flag, value in pairs] if where == "equals" else [w for pair in pairs for w in pair]
    argv = [*names, *flags, "pack", "--json"] if where == "before" else [*flags, "pack", *names, "--json"]

    result = _run(tmp_path, kanban, *argv)
    assert result.returncode == 0, _diagnostic(result)
    data = json.loads(result.stdout)
    assert [(item["kind"], item["name"]) for item in data["names"]] == [
        ("symbol", "describe"),
        ("symbol", "greet"),
        ("file", "lib/colors.sh"),
        ("file", "notes.txt"),
    ]
    assert [item["name"] for item in data["not_indexed"]] == ["notes.txt"]
    text = _run(tmp_path, kanban, *[word for word in argv if word != "--json"])
    headers = [line.split(" ")[1] for line in text.stdout.splitlines() if not line.startswith((" ", "not ", "cov"))]
    assert headers == [entry["qualified_name"] for entry in data["entries"]], _diagnostic(text)


@pytest.mark.parametrize("argv", [["pack"], ["pack", "--budget-lines", "5"]])
def test_pack_with_no_name_exits_2_with_the_error_contract(tmp_path, kanban, argv):
    pybash = _checkout(tmp_path, "pybash")
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(pybash), *argv)
    assert result.returncode == 2, _diagnostic(result)
    assert result.stdout == ""
    assert "codegraph_cli.pack_names_missing" in result.stderr
    assert re.search(r"^remedy: .*code-graph\.sh --project sample --root \S+ pack --symbol main$", result.stderr, re.M)


@pytest.mark.parametrize(
    "argv", [["pack", "--symbol"], ["pack", "--file", "--json"], ["pack", "--symbol", "a", "--file"]]
)
def test_a_symbol_or_file_with_no_value_exits_2(tmp_path, kanban, argv):
    pybash = _checkout(tmp_path, "pybash")
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(pybash), *argv)
    assert result.returncode == 2, _diagnostic(result)
    assert "expected one argument" in result.stderr, _diagnostic(result)
    assert result.stdout == ""


# -- docs-for ----------------------------------------------------------------------


@pytest.fixture
def pydocs(tmp_path: pathlib.Path, kanban: pathlib.Path) -> pathlib.Path:
    """The Python-plus-bash fixture with docs, as a git checkout whose last commit deletes a script two docs
    name, built."""
    root = _checkout(tmp_path, "pydocs")
    identity = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (
        ["init", "-q", "-b", "ai_main"],
        ["add", "-A"],
        ["commit", "-q", "-m", "the pydocs fixture"],
        ["rm", "-q", "tools/deploy.sh"],
        ["commit", "-q", "-m", "delete a script the docs name"],
    ):
        subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


@pytest.mark.parametrize(
    "argv, code",
    [
        (["docs-for", "restock"], 0),
        (["docs-for", "--file", "inventory/stock.py"], 0),
        (["docs-for", "--for-changes", "--changed", "inventory/stock.py", "tools/deploy.sh"], 0),
        (["docs-for", "--changed", "inventory/stock.py", "tools/deploy.sh", "--for-changes", "--json"], 0),
        (["docs-for", "--for-changes", "--base", "HEAD~1"], 0),
        (["docs-for", "--unresolved"], 0),
        (["docs-for", "restoc"], 4),
        (["docs-for"], 2),
        (["docs-for", "restock", "--changed", "inventory/stock.py", "tools/deploy.sh"], 2),
        (["docs-for", "--unresolved", "--base", "HEAD~1"], 2),
    ],
)
def test_docs_for_gives_the_stdout_and_exit_code_of_the_module_run_with_the_same_arguments(
    tmp_path, kanban, pydocs, argv, code
):
    flags = ["--project", _PROJECT, "--root", str(pydocs)]

    script = _run(tmp_path, kanban, *flags, *argv)
    module = _run(tmp_path, kanban, *flags, *argv, program=("python3", str(_MODULE)))

    assert script.returncode == code, _diagnostic(script)
    assert (script.returncode, script.stdout) == (module.returncode, module.stdout), _diagnostic(script)
    errors = [line for line in script.stderr.splitlines() if line.startswith("error:")]
    assert errors == [line for line in module.stderr.splitlines() if line.startswith("error:")]
    if code == 0 and "--json" not in argv:
        assert script.stdout.splitlines()[-2].startswith("docs: "), _diagnostic(script)


def test_a_repeated_changed_after_docs_for_is_refused_with_a_remedy_runnable_as_printed(tmp_path, kanban, pydocs):
    flags = ["--project", _PROJECT, "--root", str(pydocs)]
    changed = ["--changed", "inventory/stock.py", "--changed", "tools/deploy.sh"]

    result = _run(tmp_path, kanban, *flags, "docs-for", "--for-changes", *changed)

    assert result.returncode == 2, _diagnostic(result)
    assert result.stdout == ""
    assert "error:   codegraph_cli.changed_repeated" in result.stderr
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    verb = kanban / "scripts" / "code-graph.sh"
    assert remedy.removeprefix("remedy:").strip() == (
        f"{verb} --project {_PROJECT} --root {pydocs} docs-for --for-changes --changed inventory/stock.py "
        "tools/deploy.sh"
    )
    verb.parent.mkdir(parents=True)
    verb.symlink_to(_SCRIPT)
    rerun = _run(tmp_path, kanban, *shlex.split(remedy.removeprefix("remedy:")), program=())
    direct = _run(tmp_path, kanban, *flags, "docs-for", "--for-changes", "--changed", *changed[1::2])
    assert rerun.returncode == 0, _diagnostic(rerun)
    assert rerun.stdout == direct.stdout
    assert "unresolved docs/guide.md:7 tools/deploy.sh" in rerun.stdout.splitlines(), _diagnostic(rerun)


# -- search ------------------------------------------------------------------------


@pytest.fixture
def pybash(tmp_path: pathlib.Path, kanban: pathlib.Path) -> pathlib.Path:
    """The Python-plus-bash fixture, built."""
    root = _checkout(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


@pytest.mark.parametrize(
    "argv, golden", [(["rect"], "pybash-search-rect.txt"), (["rect", "--limit", "3"], "pybash-search-rect-limit-3.txt")]
)
def test_search_prints_the_golden_lines_and_counts_one_run_inside_a_task(tmp_path, kanban, pybash, argv, golden):
    tasks = kanban / "projects" / _PROJECT / "tasks"
    folder = tasks / "CODER-20260101-001-sample-task"
    (folder / "artifacts").mkdir(parents=True)
    task_env = {"PGAI_TASK_ID": folder.name, "PGAI_TASKS_DIR": str(tasks)}

    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(pybash), "search", *argv, extra_env=task_env)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == (_FIXTURES / "golden" / golden).read_text(encoding="utf-8")
    assert codegraph_queries.load_query_counts(folder) == {"search": 1}


@pytest.mark.parametrize(
    "argv, kwargs",
    [
        (["search", "rect", "--json"], {}),
        (["search", "rect area", "--json"], {}),
        (["search", "geometry", "--kind", "class", "--kind", "function", "--json"], {"kinds": ["class", "function"]}),
        (["--kind", "class", "search", "geometry", "--json", "--kind", "function"], {"kinds": ["class", "function"]}),
        (
            ["search", "geometry", "--kind=class", "--kind=function", "--limit=2", "--json"],
            {"kinds": ["class", "function"], "limit": 2},
        ),
        (["--limit", "3", "search", "rect", "--json"], {"limit": 3}),
    ],
)
def test_search_json_is_the_search_result_with_every_kind_and_the_limit_handed_on(
    tmp_path, kanban, pybash, argv, kwargs
):
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(pybash), *argv)
    assert result.returncode == 0, _diagnostic(result)
    text = argv[argv.index("search") + 1]
    assert json.loads(result.stdout) == search.search(_PROJECT, text, root=pybash, kanban_root=kanban, **kwargs)


def test_search_lists_both_kinds_given_and_neither_is_dropped(tmp_path, kanban, pybash):
    flags = ["--project", _PROJECT, "--root", str(pybash)]
    result = _run(tmp_path, kanban, *flags, "search", "geometry", "--kind", "class", "--kind", "function")
    assert result.returncode == 0, _diagnostic(result)
    kinds = [line.split(" ")[0] for line in result.stdout.splitlines()[:-1]]
    assert set(kinds) == {"class", "function"}, _diagnostic(result)
    assert result.stdout.splitlines()[-1] == "coverage: python 100% bash 100%"


@pytest.mark.parametrize(
    "argv, code",
    [
        (["search", "rect"], 0),
        (["search", "rect area"], 0),
        (["search", "zzz_no_such_name"], 4),
        (["search", ""], 2),
        (["search", "rect", "--kind", "nonsense"], 2),
        (["search", "rect", "--limit", "0"], 2),
        (["search", "rect", "--limit", "201"], 2),
        (["search", "rect", "--kind"], 2),
        (["search"], 2),
        (["where", "area", "--kind", "class"], 2),
        (["map", "--limit", "3"], 2),
    ],
)
def test_search_gives_the_stdout_and_exit_code_of_the_module_run_with_the_same_arguments(
    tmp_path, kanban, pybash, argv, code
):
    flags = ["--project", _PROJECT, "--root", str(pybash)]

    script = _run(tmp_path, kanban, *flags, *argv)
    module = _run(tmp_path, kanban, *flags, *argv, program=("python3", str(_MODULE)))

    assert script.returncode == code, _diagnostic(script)
    assert (script.returncode, script.stdout) == (module.returncode, module.stdout), _diagnostic(script)
    assert script.stderr == module.stderr, _diagnostic(script)


def test_a_search_with_no_match_prints_what_where_prints(tmp_path, kanban, pybash):
    flags = ["--project", _PROJECT, "--root", str(pybash)]
    found = _run(tmp_path, kanban, *flags, "search", "zzz_no_such_name")
    where = _run(tmp_path, kanban, *flags, "where", "zzz_no_such_name")
    assert found.returncode == where.returncode == 4, _diagnostic(found)
    assert found.stdout == where.stdout


@pytest.mark.parametrize(
    "argv", [[""], ["rect", "--kind", "nonsense"], ["rect", "--limit", "0"], ["rect", "--limit", "201"]]
)
def test_a_bad_search_exits_2_with_error_message_and_remedy_lines(tmp_path, kanban, pybash, argv):
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(pybash), "search", *argv)
    assert result.returncode == 2, _diagnostic(result)
    assert result.stdout == ""
    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["error", "message", "remedy"]
    assert "error:   codegraph_cli.argument_invalid" in result.stderr
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    verb = kanban / "scripts" / "code-graph.sh"
    assert remedy.removeprefix("remedy:").strip() == f"{verb} --help"
    verb.parent.mkdir(parents=True)
    verb.symlink_to(_SCRIPT)
    rerun = _run(tmp_path, kanban, *shlex.split(remedy.removeprefix("remedy:")), program=())
    assert rerun.returncode == 0 and "--kind KIND" in rerun.stdout, _diagnostic(rerun)


def test_search_on_an_unavailable_project_exits_3(tmp_path, kanban):
    uncovered = _checkout(tmp_path, "main_uncovered")
    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(uncovered), "search", "main")
    assert result.returncode == 3, _diagnostic(result)
    assert result.stdout.startswith("unavailable: "), _diagnostic(result)


# -- extractors --------------------------------------------------------------------


def test_extractors_lists_the_registry_and_counts_one_run_inside_a_task(tmp_path, kanban):
    mixed = _checkout(tmp_path, "mixed")
    tasks = kanban / "projects" / _PROJECT / "tasks"
    folder = tasks / "CODER-20260101-001-sample-task"
    (folder / "artifacts").mkdir(parents=True)
    task_env = {"PGAI_TASK_ID": folder.name, "PGAI_TASKS_DIR": str(tasks)}

    result = _run(tmp_path, kanban, "--project", _PROJECT, "--root", str(mixed), "extractors", extra_env=task_env)
    assert result.returncode == 0, _diagnostic(result)
    lines = result.stdout.splitlines()
    assert lines[0].startswith("extractor: python_ast (python): shipped, extensions .py .pyi"), _diagnostic(result)
    assert "uncovered: ruby, no extractor, 1 file" in lines, _diagnostic(result)
    assert codegraph_queries.load_query_counts(folder) == {"extractors": 1}

    result = _run(tmp_path, kanban, "extractors", "--json", "--project", _PROJECT, "--root", str(mixed))
    assert result.returncode == 0, _diagnostic(result)
    assert json.loads(result.stdout) == extractor_listing.list_extractors(_PROJECT, root=mixed, kanban_root=kanban)
    assert not (kanban / "projects" / _PROJECT / "codegraph" / "roots").exists()


# -- health ------------------------------------------------------------------------


def test_health_routes_to_the_module_and_its_exit_codes_pass_through(tmp_path, kanban):
    dev = _checkout(tmp_path, "pybash").resolve()
    identity = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "fixture"]):
        subprocess.run(["git", "-C", str(dev), *identity, *args], check=True, capture_output=True)
    cfg = f"[project]\ndev_tree_path = {dev}\n"
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(cfg, encoding="utf-8")
    assert builder.cold_build(_PROJECT, kanban_root=kanban).built
    record_file = kanban / "projects" / _PROJECT / "codegraph" / "health.json"

    result = _run(tmp_path, kanban, "--project", _PROJECT, "health")
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.splitlines()[0].startswith("health: healthy, checked "), _diagnostic(result)
    result = _run(tmp_path, kanban, "health", "--json", "--project", _PROJECT)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == record_file.read_text(encoding="utf-8")

    location = builder.locate(_PROJECT, kanban_root=kanban)
    location.graph_path.unlink()
    result = _run(tmp_path, kanban, "--project", _PROJECT, "health", "--no-repair")
    assert result.returncode == 3, _diagnostic(result)
    assert result.stdout.startswith("health: degraded (built: "), _diagnostic(result)
    assert not location.graph_path.exists() and not list(location.graph_dir.glob("graph.sqlite.building-*"))
    status = _run(tmp_path, kanban, "--project", _PROJECT, "status")
    stored = json.loads(record_file.read_text(encoding="utf-8"))
    assert f"health: degraded ({stored['reason']}), checked {stored['checked_at']}" in status.stdout.splitlines()

    for argv, message in (
        (["--project", _PROJECT, "--root", str(dev), "health"], "codegraph_cli.health_root_given"),
        (["--project", _PROJECT, "health", "--colour"], "code-graph.sh: unknown argument: --colour"),
    ):
        result = _run(tmp_path, kanban, *argv)
        assert result.returncode == 2, _diagnostic(result)
        assert message in result.stderr, _diagnostic(result)
