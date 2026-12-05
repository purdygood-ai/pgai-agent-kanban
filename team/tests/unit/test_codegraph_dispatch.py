"""
test_codegraph_dispatch.py
==========================
Unit tests for pgai_agent_kanban.codegraph.dispatch — the time-boxed build of
a checkout root's code graph and the text a prompt carries about it:

  - On the Python-plus-bash fixture the call returns ``available``, a
    non-negative build seconds figure, and the full paragraph: the state, the
    root, the installed ``code-graph.sh --project <name> --root <root>``
    invocation (which answers ``where`` as printed), the verb's coverage line
    and the six subcommands the rule names. A second call refreshes. The
    mixed fixture gets the same paragraph as ``partial``. The rule and the
    verb's usage both name ``search`` first, and the rule's sentence is
    otherwise pinned whole. With docs indexed (pydocs, mixed) the verb's usage
    names ``docs-for SYMBOL or --file PATH`` once; with ``doc_links = false``
    or docs not indexed the paragraph is as it was, its usage ending
    ``tests-for SYMBOL, refresh)``.
  - ``enabled = false`` in the project's project.cfg, an invalid
    ``[codegraph]`` value, the main-language-uncovered fixture and a root the
    builder refuses, and no kanban root in the environment each return
    ``unavailable`` and one sentence naming the reason, with no verb
    invocation in it.
  - A build step that sleeps past ``dispatch_build_seconds = 1`` returns
    within the box plus a small margin as ``unavailable (build exceeded 1 s)``,
    with no process it started still running and a graph built earlier for
    the root still answering ``where``. A real refresh stopped part-way leaves
    the earlier graph's rows unchanged and no scratch file beside it.
  - A build step that raises gives ``unavailable`` with the error in the
    reason, and the ``python3 -m`` entry exits 0 with the sentence on stdout
    and the log line on stderr. ``--no-root`` builds nothing and prints the
    sentence saying the dispatch has no checkout root.
  - ``dispatch_build_seconds`` accepts a positive whole number; anything else
    uses 60 with one warning naming the key.
  - A build run with PGAI_TASK_ID and PGAI_TASKS_DIR naming a task folder
    writes no query count into it: only the agent-facing verb counts.
  - The map block for a built root is the heading, then the repo map's own
    text form, under the project's ``map_budget_lines`` (default 200): a hard
    cut on every printed line, the heading included, with the coverage line
    last; a budget of 1 drops the heading, 0 adds nothing, a value that is
    not a number warns and uses 200. A root with no graph, a disabled graph,
    a refused root and a map that raises each add nothing and say why in the
    one ``repo map:`` log line. ``--map`` prints the block and that line,
    counts no query with task variables set, prints nothing when the map is
    off, and refuses ``--no-root`` with exit 2.
  - A task README names files and symbols in its ``## Inputs`` and
    ``## Required Output`` alone: path tokens naming a file under the root
    (never a path outside it, a directory, or a symlink leaving it) and
    backticked identifiers. The pack block for a README naming two files is
    the heading, then the pack's own text form under ``pack_budget_lines``
    (default 150), a hard cut on every printed line with the coverage line
    last; only the named symbols the graph defines are asked for. A README
    naming only the requirements path, nothing the graph defines, or only an
    unindexed file, ``pack_budget_lines = 0``, a disabled or unbuilt graph, an
    unreadable README and a pack that raises each add nothing and say why in
    the one ``context pack:`` log line. A README naming a definition docs
    mention gets the pack with its ``docs:`` line, under the same budget. ``--pack`` prints the block and that
    line, counts no query with task variables set, and refuses a missing
    ``--task-readme``, ``--map`` and ``--no-root`` with exit 2.
  - ``--doc-list`` on an RC checkout of pydocs that deletes a script two docs
    name prints the doc list block and its ``doc list:`` log line, counts no
    query with task variables set, and prints every field with ``--json``.
    With no change since the base, ``doc_links = false``, an unavailable
    graph, docs not indexed and an error raised inside the read it prints
    nothing, one ``not added`` line, and exits 0; a budget of 0 prints nothing
    and one ``off`` line. It refuses ``--pack``, ``--map``, ``--no-root`` and
    ``--task-readme`` with exit 2.

Each checkout is a copy of a fixture under team/tests/fixtures/codegraph/ in
tmp_path; the kanban root is a throwaway directory under tmp_path, passed
explicitly and set through KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH, with
the repository's scripts linked where an installed root keeps them. Every
build shim is a Python script under tmp_path that sleeps or raises.
"""

from __future__ import annotations

import collections
import json
import os
import pathlib
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import textwrap
import time

import pytest

from pgai_agent_kanban.codegraph import builder, dispatch, doc_list, docs_for, pack, query, repomap, ticket_names
from pgai_agent_kanban.codegraph.model import GraphState
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPTS = _TEAM_DIR / "scripts"
_MODULE_FILE = pathlib.Path(dispatch.__file__).resolve()
_PROJECT = "sample"
_PYBASH_COVERAGE = "coverage: python 100% bash 100%"
_MIXED_COVERAGE = "coverage: python 100% bash 100% ruby 0% (1 file not indexed)"
# The box is one second; a stopped group gets KILL_GRACE_SECONDS after SIGTERM, and the rest is slack for a busy host.
_BOX_MARGIN_SECONDS = dispatch.KILL_GRACE_SECONDS + 3.0


@pytest.fixture(autouse=True)
def _sandbox(monkeypatch, tmp_path):
    """A throwaway kanban root with the scripts installed, and git kept from finding a repository above tmp_path."""
    kanban = tmp_path / "kanban"
    (kanban / "projects" / _PROJECT).mkdir(parents=True)
    (kanban / "scripts").symlink_to(_SCRIPTS, target_is_directory=True)
    monkeypatch.setenv("KANBAN_ROOT", str(kanban))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    return tmp_path / "kanban"


def _copy(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / name, root)
    return root.resolve()


def _set_kanban_cfg(kanban: pathlib.Path, text: str) -> None:
    (kanban / "kanban.cfg").write_text(text, encoding="utf-8")


def _shim(tmp_path: pathlib.Path, name: str, body: str) -> list[str]:
    """A build step: a Python script under tmp_path, run with the arguments the call appends."""
    script = tmp_path / f"{name}.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return [sys.executable, str(script)]


def _verb(kanban: pathlib.Path, root: pathlib.Path) -> str:
    return f"{kanban / 'scripts' / 'code-graph.sh'} --project {_PROJECT} --root {root}"


def _assert_one_sentence(result: dispatch.DispatchGraph) -> None:
    text = result.text
    assert "\n" not in text, text
    assert text.startswith(f"Code graph: unavailable ({result.reason})"), text
    assert text.endswith(".") and text.count(". ") == 0, f"one sentence expected: {text}"
    assert "code-graph.sh" not in text and "--project" not in text, f"no verb invocation expected: {text}"


def _rows(graph: pathlib.Path) -> dict[str, collections.Counter]:
    conn = sqlite3.connect(graph)
    try:
        return {
            table: collections.Counter(conn.execute(f"SELECT * FROM {table}"))  # noqa: S608 -- fixed table names
            for table in ("files", "nodes", "edges", "meta")
        }
    finally:
        conn.close()


def _process_gone(pid: int, *, within: float = 3.0) -> bool:
    """True once *pid* no longer runs (gone, or a zombie waiting for its reaper)."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            state = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            return True
        if state == "Z":
            return True
        time.sleep(0.05)
    return False


# -- available and partial ----------------------------------------------------------


def test_pybash_root_is_available_with_the_full_paragraph(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)

    assert result.state is GraphState.AVAILABLE, result.text
    assert result.seconds >= 0 and result.box_seconds == dispatch.DISPATCH_BUILD_SECONDS_DEFAULT
    assert result.root == str(root) and result.mode == "cold"
    lines = result.text.splitlines()
    assert lines[0].startswith("Code graph: available — "), lines
    assert f"Root: {root}" in lines
    assert _verb(kanban, root) in result.text
    assert _PYBASH_COVERAGE in lines
    for name in ("where", "callers", "callees", "file", "tests-for", "refresh"):
        assert f"`{name}`" in result.text, name
    assert f"Rule: {dispatch.RULE}" in lines
    assert result.log_line == f"codegraph: available root={root} build={result.seconds:.1f}s"
    assert result.warnings == ()

    again = dispatch.prepare(_PROJECT, root, kanban_root=kanban)
    assert again.state is GraphState.AVAILABLE and again.mode == "refresh", again.text


def _decoy_folder(tmp_path: pathlib.Path) -> pathlib.Path:
    """A folder holding a pgai_agent_kanban package that raises on import, as a checkout's team/ folder would shadow."""
    folder = tmp_path / "decoy"
    (folder / "pgai_agent_kanban").mkdir(parents=True)
    (folder / "pgai_agent_kanban" / "__init__.py").write_text(
        'raise ImportError("decoy pgai_agent_kanban imported from the working directory")\n', encoding="utf-8"
    )
    return folder


def test_a_build_started_from_a_folder_holding_a_decoy_package_imports_the_install(tmp_path, kanban, monkeypatch):
    root = _copy(tmp_path, "pybash")
    monkeypatch.chdir(_decoy_folder(tmp_path))

    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)

    assert result.state is GraphState.AVAILABLE, result.text
    assert "decoy" not in result.text and result.mode == "cold"


def test_the_printed_verb_invocation_answers_where(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    verb_line = next(line for line in result.text.splitlines() if line.startswith("Verb: "))
    invocation = shlex.split(verb_line.removeprefix("Verb: ").split(" SUBCOMMAND", 1)[0])
    done = subprocess.run(
        [*invocation, "where", "area"], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=60
    )
    assert done.returncode == 0, f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"
    assert "shapes/geometry.py:4" in done.stdout, done.stdout


def test_mixed_root_is_partial_with_the_full_paragraph(tmp_path, kanban):
    root = _copy(tmp_path, "mixed")
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)

    assert result.state is GraphState.PARTIAL, result.text
    assert result.text.startswith("Code graph: partial — not indexed: ruby"), result.text
    assert _verb(kanban, root) in result.text
    assert _MIXED_COVERAGE in result.text.splitlines()
    assert result.log_line.startswith("codegraph: partial root=")


# The verb's usage as the paragraph prints it without docs, and with them.
_USAGE = "SUBCOMMAND (search TEXT, where SYMBOL, callers SYMBOL, callees SYMBOL, file PATH, tests-for SYMBOL, refresh)"
_USAGE_WITH_DOCS = (
    "SUBCOMMAND (search TEXT, where SYMBOL, callers SYMBOL, callees SYMBOL, file PATH, tests-for SYMBOL, "
    "docs-for SYMBOL or --file PATH, refresh)"
)
# The rule line every available or partial paragraph ends with.
_RULE_LINE = (
    "Rule: ask the graph first (`search`, `where`, `callers`, `callees`, `file`, `tests-for`); "
    "scan the tree only when this paragraph says `unavailable`, an answer says `not indexed`, or an answer for a bash function or a file path is empty, "
    "and say so in `## Summary`; run `refresh` after your own edits before relying on an answer."
)


def _verb_line(result: dispatch.DispatchGraph) -> str:
    return next(line for line in result.text.splitlines() if line.startswith("Verb: "))


def test_the_rule_names_search_first_in_the_existing_order():
    assert dispatch.RULE_SUBCOMMANDS == ("search", "where", "callers", "callees", "file", "tests-for")
    assert f"Rule: {dispatch.RULE}" == _RULE_LINE


@pytest.mark.parametrize(("fixture", "state"), [("pydocs", GraphState.AVAILABLE), ("mixed", GraphState.PARTIAL)])
def test_the_paragraph_names_search_first_in_its_rule_and_usage(tmp_path, kanban, fixture, state):
    """The usage without docs is pinned by the doc-links-false and docs-not-indexed cases below."""
    root = _copy(tmp_path, fixture)
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)
    lines = result.text.splitlines()

    assert result.state is state, result.text
    assert len(lines) == 5, result.text
    assert lines[2] == f"Verb: {_verb(kanban, root)} {_USAGE_WITH_DOCS}", result.text
    assert lines[4] == _RULE_LINE, result.text


def test_the_no_root_sentence_names_no_subcommand():
    assert dispatch.no_root(_PROJECT).text == (
        "Code graph: unavailable (this dispatch has no checkout root), so read and search the tree as usual."
    )


@pytest.mark.parametrize(("fixture", "state"), [("pydocs", GraphState.AVAILABLE), ("mixed", GraphState.PARTIAL)])
def test_the_verb_usage_names_docs_for_when_docs_are_indexed(tmp_path, kanban, fixture, state):
    root = _copy(tmp_path, fixture)
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)

    assert result.state is state, result.text
    assert _verb_line(result) == f"Verb: {_verb(kanban, root)} {_USAGE_WITH_DOCS}", result.text
    assert result.text.count("docs-for") == 1, result.text


@pytest.mark.parametrize("case", ["doc-links-false", "docs-not-indexed"])
def test_without_docs_the_paragraph_is_as_it_was(tmp_path, kanban, monkeypatch, case):
    root = _copy(tmp_path, "pydocs")
    with_docs = dispatch.prepare(_PROJECT, root, kanban_root=kanban)
    if case == "doc-links-false":
        (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\ndoc_links = false\n", "utf-8")
    else:
        # The build runs in a child process; the paragraph reads the docs state in this one.
        monkeypatch.setattr(builder, "read_docs_state", lambda _store: None)
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)

    assert result.state is GraphState.AVAILABLE, result.text
    assert _verb_line(result) == f"Verb: {_verb(kanban, root)} {_USAGE}", result.text
    assert "docs-for" not in result.text
    assert result.text == with_docs.text.replace(_USAGE_WITH_DOCS, _USAGE), "only the usage differs"


# -- unavailable ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fixture", "project_cfg", "reason_start"),
    [
        ("pybash", "[codegraph]\nenabled = false\n", "[codegraph] enabled = false in "),
        ("pybash", "[codegraph]\nenabled = sometimes\n", "[codegraph] enabled = 'sometimes' in "),
        ("main_uncovered", "", "the main language, haskell "),
    ],
    ids=["disabled", "config-invalid", "main-language-uncovered"],
)
def test_unavailable_roots_get_one_sentence_naming_the_reason(tmp_path, kanban, fixture, project_cfg, reason_start):
    root = _copy(tmp_path, fixture)
    if project_cfg:
        (kanban / "projects" / _PROJECT / "project.cfg").write_text(project_cfg, encoding="utf-8")
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)

    assert result.state is GraphState.UNAVAILABLE, result.text
    assert result.reason.startswith(reason_start), result.reason
    assert "Remedy" not in result.reason, "the agent's sentence carries the refusal's message, not its remedy"
    _assert_one_sentence(result)
    assert result.log_line.startswith(f"codegraph: unavailable ({result.reason}) root={root} build=")
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists()


def test_a_root_the_builder_refuses_is_unavailable_without_a_build(tmp_path, kanban):
    missing = tmp_path / "no-such-checkout"
    result = dispatch.prepare(_PROJECT, missing, kanban_root=kanban)

    assert result.state is GraphState.UNAVAILABLE
    assert result.reason == f"checkout root {missing} is not a directory"
    assert result.seconds == 0
    _assert_one_sentence(result)


def test_no_kanban_root_in_the_environment_is_unavailable(tmp_path, monkeypatch):
    root = _copy(tmp_path, "pybash")
    monkeypatch.delenv("KANBAN_ROOT")
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH")
    result = dispatch.prepare(_PROJECT, root)

    assert result.state is GraphState.UNAVAILABLE
    assert result.reason.startswith("the graph could not be prepared: "), result.reason
    _assert_one_sentence(result)


def test_the_module_entry_with_no_root_builds_nothing_and_prints_the_sentence(tmp_path, kanban):
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    done = _run_module(["--project", _PROJECT, "--no-root"], env, tmp_path)
    diagnostic = f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"

    assert done.returncode == 0, diagnostic
    result = dispatch.no_root(_PROJECT)
    assert result.reason == dispatch.NO_ROOT_REASON and result.seconds == 0
    _assert_one_sentence(result)
    assert done.stdout.strip() == result.text, diagnostic
    assert done.stderr.strip() == f"codegraph: unavailable ({dispatch.NO_ROOT_REASON}) root=none build=0.0s"
    assert not (kanban / "projects" / _PROJECT / "codegraph").exists(), "a no-root call must build nothing"


# -- the time box --------------------------------------------------------------------


def test_a_build_past_the_box_is_stopped_and_the_earlier_graph_still_answers(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    _set_kanban_cfg(kanban, "[codegraph]\ndispatch_build_seconds = 1\n")
    pid_file = tmp_path / "helper.pid"
    sleeper = _shim(
        tmp_path,
        "sleeping_build",
        f"""
        import pathlib, subprocess, sys, time
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        pathlib.Path({str(pid_file)!r}).write_text(str(helper.pid))
        time.sleep(60)
        """,
    )

    started = time.monotonic()
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban, build_command=sleeper)
    elapsed = time.monotonic() - started

    assert elapsed < 1 + _BOX_MARGIN_SECONDS, f"the call took {elapsed:.1f} s against a 1 s box"
    assert result.state is GraphState.UNAVAILABLE and result.reason == "build exceeded 1 s"
    assert result.state_text == "unavailable (build exceeded 1 s)"
    assert result.box_seconds == 1
    _assert_one_sentence(result)
    assert _process_gone(int(pid_file.read_text())), "a process the build started outlived the call"
    answer = query.where(_PROJECT, "area", root=root, kanban_root=kanban)
    assert answer["outcome"] == query.Outcome.ANSWERED.value and answer["hits"], answer


def test_a_refresh_stopped_part_way_leaves_the_earlier_graph_whole(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    graph = builder.cold_build(_PROJECT, root, kanban_root=kanban).graph
    before = _rows(pathlib.Path(graph))
    (root / "shapes" / "extra.py").write_text("def extra():\n    return 1\n", encoding="utf-8")
    _set_kanban_cfg(kanban, "[codegraph]\ndispatch_build_seconds = 1\n")
    # The real build step, with the graph update emptying the store it works on and then hanging.
    hanging = _shim(
        tmp_path,
        "hanging_refresh",
        """
        import sys, time
        from pgai_agent_kanban.codegraph import builder, dispatch

        def emptying_update(store, listing, sources, *_plugins):
            for record in store.files():
                store.remove_file(record.path)
            time.sleep(60)

        builder._update = emptying_update
        sys.exit(dispatch.main(["--build-step", *sys.argv[1:]]))
        """,
    )

    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban, build_command=hanging)

    assert result.reason == "build exceeded 1 s", result.text
    assert _rows(pathlib.Path(graph)) == before, "the stopped refresh changed the earlier graph"
    leftovers = sorted(path.name for path in pathlib.Path(graph).parent.iterdir())
    assert leftovers == [builder.GRAPH_FILE], leftovers


# -- a failing build -----------------------------------------------------------------


def test_a_build_that_raises_is_unavailable_with_the_error(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    raising = _shim(tmp_path, "raising_build", "raise RuntimeError('extractor exploded')\n")
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban, build_command=raising)

    assert result.state is GraphState.UNAVAILABLE
    assert result.reason == "the build failed with exit status 1: RuntimeError: extractor exploded"
    _assert_one_sentence(result)


def _run_module(argv: list[str], env: dict[str, str], cwd: pathlib.Path) -> subprocess.CompletedProcess[str]:
    """Run the module by file path in its own process group; a hang kills the group and still fails."""
    proc = subprocess.Popen(
        [sys.executable, str(_MODULE_FILE), *argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=cwd,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def test_the_module_entry_exits_0_when_the_build_raises(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    raising = _shim(tmp_path, "raising_build", "raise RuntimeError('extractor exploded')\n")
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    done = _run_module(
        ["--project", _PROJECT, "--root", str(root), "--build-command", shlex.join(raising)], env, tmp_path
    )
    diagnostic = f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"

    assert done.returncode == 0, diagnostic
    reason = "the build failed with exit status 1: RuntimeError: extractor exploded"
    assert (
        done.stdout.strip() == f"Code graph: unavailable ({reason}), so read and search the tree as usual."
    ), diagnostic
    assert done.stderr.strip().splitlines()[-1].startswith(f"codegraph: unavailable ({reason}) root={root}"), diagnostic


def test_the_module_entry_prints_every_field_as_json(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    done = _run_module(["--project", _PROJECT, "--root", str(root), "--json"], env, tmp_path)
    diagnostic = f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"

    assert done.returncode == 0, diagnostic
    data = json.loads(done.stdout)
    assert data["state"] == "available" and data["root"] == str(root), diagnostic
    assert _verb(kanban, root) in data["text"]
    assert done.stderr.strip() == data["log_line"], diagnostic


def test_a_build_with_task_variables_in_its_environment_counts_no_query(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    tasks = kanban / "projects" / _PROJECT / "tasks"
    task = tasks / "CM-20260101-001-earlier-task"
    (task / "artifacts").mkdir(parents=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_TASK_ID": task.name,
            "PGAI_TASKS_DIR": str(tasks),
        },
    )
    done = _run_module(["--project", _PROJECT, "--root", str(root)], env, tmp_path)
    diagnostic = f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"

    assert done.returncode == 0, diagnostic
    assert done.stderr.strip().startswith(f"codegraph: available root={root}"), diagnostic
    assert list((task / "artifacts").iterdir()) == [], "the dispatch build must not count an agent query"


# -- the time-box setting ------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "seconds", "warns"),
    [(None, 60, False), ("", 60, False), ("5", 5, False), (" 90 ", 90, False)]
    + [(bad, 60, True) for bad in ("0", "-3", "1.5", "10s", "soon")],
)
def test_dispatch_build_seconds_takes_a_positive_whole_number_else_the_default(kanban, value, seconds, warns):
    if value is not None:
        _set_kanban_cfg(kanban, f"[codegraph]\ndispatch_build_seconds = {value}\n")
    resolved, warning = dispatch.resolve_build_seconds(kanban)

    assert resolved == seconds
    if warns:
        assert warning is not None and "[codegraph] dispatch_build_seconds" in warning, warning
        assert "\n" not in warning
    else:
        assert warning is None


def test_an_unusable_box_warns_once_and_the_build_still_runs(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    _set_kanban_cfg(kanban, "[codegraph]\ndispatch_build_seconds = soon\n")
    result = dispatch.prepare(_PROJECT, root, kanban_root=kanban)

    assert result.state is GraphState.AVAILABLE and result.box_seconds == 60, result.text
    assert len(result.warnings) == 1 and "dispatch_build_seconds" in result.warnings[0], result.warnings


# -- the repo map --------------------------------------------------------------------


def _built(tmp_path: pathlib.Path, kanban: pathlib.Path, fixture: str = "pybash") -> pathlib.Path:
    """A copy of *fixture* whose graph the dispatch build has made."""
    root = _copy(tmp_path, fixture)
    assert dispatch.prepare(_PROJECT, root, kanban_root=kanban).state is not GraphState.UNAVAILABLE
    return root


def _set_map_budget(kanban: pathlib.Path, value: str) -> pathlib.Path:
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    cfg.write_text(f"[codegraph]\nmap_budget_lines = {value}\n", encoding="utf-8")
    return cfg


@pytest.mark.parametrize("fixture", ["pybash", "mixed"])
def test_the_map_block_is_the_heading_then_the_repo_map_under_the_default_budget(tmp_path, kanban, fixture):
    root = _built(tmp_path, kanban, fixture)
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    expected = repomap.map_lines(repomap.repo_map(_PROJECT, budget_lines=199, root=root, kanban_root=kanban))
    lines = found.text.split("\n")
    assert lines == [dispatch.MAP_HEADING.format(budget=200), *expected], found.text
    assert lines[-1].startswith("coverage: "), lines
    assert found.lines == len(lines) <= found.budget == 200
    assert (found.source, found.warnings) == ("default", ())
    assert found.log_line == f"repo map: added {len(lines)} of 200 lines (budget from default) root={root}"


@pytest.mark.parametrize("budget", [1, 2, 4])
def test_map_budget_lines_is_a_hard_cut_on_the_whole_block(tmp_path, kanban, budget):
    root = _built(tmp_path, kanban)
    cfg = _set_map_budget(kanban, str(budget))
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    lines = found.text.split("\n")
    assert len(lines) == found.lines == budget, found.text
    assert lines[-1] == _PYBASH_COVERAGE, lines
    assert (lines[0] == dispatch.MAP_HEADING.format(budget=budget)) is (budget > 1), lines
    assert found.source == str(cfg)
    assert found.log_line == f"repo map: added {budget} of {budget} lines (budget from {cfg}) root={root}"


def test_the_cut_counts_printed_lines_even_when_an_entry_spans_two(tmp_path, kanban, monkeypatch):
    root = _built(tmp_path, kanban)
    _set_map_budget(kanban, "3")
    monkeypatch.setattr(repomap, "map_lines", lambda _result: ["function a a.py:1 def a(\n  x)", "coverage: x"])
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    assert found.text.split("\n") == [dispatch.MAP_HEADING.format(budget=3), "function a a.py:1 def a(", "  x)"]
    assert found.lines == 3


def test_map_budget_lines_0_adds_no_map(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    cfg = _set_map_budget(kanban, "0")
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    assert (found.text, found.lines, found.budget) == ("", 0, 0)
    assert found.log_line == f"repo map: off (map_budget_lines = 0 in {cfg}) root={root}"


def test_a_map_budget_that_is_not_a_number_warns_and_uses_the_default(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    _set_map_budget(kanban, "lots")
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    assert found.budget == 200 and found.text.startswith(dispatch.MAP_HEADING.format(budget=200))
    assert len(found.warnings) == 1 and "map_budget_lines" in found.warnings[0], found.warnings
    assert found.warnings[0].startswith("codegraph: WARNING: "), found.warnings


def test_a_root_with_no_graph_gets_no_map_and_nothing_is_built(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    assert found.text == "" and found.lines == 0
    assert found.log_line.startswith(f"repo map: not added (no code graph has been built for {root}"), found.log_line
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists()


def test_a_disabled_graph_gets_no_map(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    assert found.text == ""
    assert found.log_line.startswith("repo map: not added ([codegraph] enabled = false in "), found.log_line


def test_a_refused_root_gets_no_map(tmp_path, kanban):
    missing = tmp_path / "no-such-checkout"
    found = dispatch.map_text(_PROJECT, missing, kanban_root=kanban)

    assert found.text == ""
    assert found.log_line == f"repo map: not added (checkout root {missing} is not a directory) root={missing}"


def test_a_map_that_raises_gets_no_map_and_a_note_naming_the_error(tmp_path, kanban, monkeypatch):
    root = _built(tmp_path, kanban)

    def _explode(*_args, **_kwargs):
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(repomap, "repo_map", _explode)
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)

    assert found.text == ""
    reason = "the map could not be produced: database disk image is malformed"
    assert found.log_line == f"repo map: not added ({reason}) root={root}"


def test_the_module_entry_prints_the_map_and_its_log_line_and_counts_no_query(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    tasks = kanban / "projects" / _PROJECT / "tasks"
    task = tasks / "PM-20260101-001-earlier-task"
    (task / "artifacts").mkdir(parents=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_TASK_ID": task.name,
            "PGAI_TASKS_DIR": str(tasks),
        },
    )
    done = _run_module(["--map", "--project", _PROJECT, "--root", str(root)], env, tmp_path)
    diagnostic = f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"

    assert done.returncode == 0, diagnostic
    found = dispatch.map_text(_PROJECT, root, kanban_root=kanban)
    assert done.stdout == found.text + "\n", diagnostic
    assert done.stderr.strip() == found.log_line, diagnostic
    assert list((task / "artifacts").iterdir()) == [], "the dispatched map must not count an agent query"

    as_json = _run_module(["--map", "--json", "--project", _PROJECT, "--root", str(root)], env, tmp_path)
    as_json = json.loads(as_json.stdout)
    assert as_json["text"] == found.text and as_json["log_line"] == found.log_line


def test_the_module_entry_prints_nothing_when_the_map_is_off(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    _set_map_budget(kanban, "0")
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    done = _run_module(["--map", "--project", _PROJECT, "--root", str(root)], env, tmp_path)

    assert done.returncode == 0 and done.stdout == "", done.stdout
    assert done.stderr.strip().startswith("repo map: off (map_budget_lines = 0 in "), done.stderr


def test_the_module_entry_refuses_map_with_no_root(tmp_path, kanban):
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    done = _run_module(["--map", "--no-root", "--project", _PROJECT], env, tmp_path)

    assert done.returncode == 2 and done.stdout == ""
    assert "--map reads a root's graph" in done.stderr, done.stderr


# -- the context pack ------------------------------------------------------------------

_REQUIREMENTS_PATH = "/kanban/projects/sample/requirements/v0.1.0-demo.md"


def _readme(tmp_path: pathlib.Path, inputs: str, required_output: str = "The change.", **sections: str) -> pathlib.Path:
    """A task README under tmp_path with *inputs* and *required_output*, plus any other *sections*."""
    others = "".join(f"## {heading.replace('_', ' ')}\n{body}\n\n" for heading, body in sections.items())
    path = tmp_path / "task" / "README.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# Task: demo\n\n## Goal\nThe goal.\n\n{others}## Inputs\n{inputs}\n\n"
        f"## Required Output\n{required_output}\n\n## Notes\nnone\n",
        encoding="utf-8",
    )
    return path


def _set_pack_budget(kanban: pathlib.Path, value: str) -> pathlib.Path:
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    cfg.write_text(f"[codegraph]\npack_budget_lines = {value}\n", encoding="utf-8")
    return cfg


def test_ticket_names_are_files_under_the_root_and_backticked_identifiers_in_two_sections(tmp_path):
    root = _copy(tmp_path, "pybash")
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    (root / "escape.py").symlink_to(outside)
    text = _readme(tmp_path, "x", Goal_Detail="shapes/report.py and `describe` are not read here").read_text()
    text = text.replace(
        "## Inputs\nx\n",
        f"## Inputs\n- {_REQUIREMENTS_PATH}\n- {outside}, ../outside.py, escape.py, shapes/, no/such/file.py\n"
        f"- shapes/geometry.py (edit: `area`, `Rectangle.area()`, `## Inputs`, `a b`)\n"
        f"- {root / 'lib' / 'common.sh'}:8 and `lib/common.sh::greet`\n",
    ).replace("## Required Output\nThe change.\n", "## Required Output\n[the report](bin/run_report.sh).\n")

    names = ticket_names.ticket_names(text, root)

    assert names.files == ("bin/run_report.sh", "lib/common.sh", "shapes/geometry.py"), names
    assert names.symbols == ("Rectangle.area", "area", "lib/common.sh::greet"), names
    assert not ticket_names.ticket_names("# Task\n\n## Goal\n`area` in shapes/geometry.py\n", root)


def test_the_pack_block_is_the_heading_then_the_pack_of_two_named_files(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    readme = _readme(tmp_path, f"- {_REQUIREMENTS_PATH}\n- shapes/geometry.py (edit)\n- lib/common.sh (read)")
    found = dispatch.pack_text(_PROJECT, readme, root, kanban_root=kanban)

    expected = pack.pack_lines(
        pack.pack(
            _PROJECT, files=["lib/common.sh", "shapes/geometry.py"], budget_lines=149, root=root, kanban_root=kanban
        )
    )
    lines = found.text.split("\n")
    assert lines == [dispatch.PACK_HEADING.format(budget=150), *expected], found.text
    assert "function shapes.geometry.area shapes/geometry.py:4 def area(width, height)" in lines, lines
    assert lines[-1] == _PYBASH_COVERAGE, lines
    assert any(line.startswith("function lib/common.sh::greet lib/common.sh:8") for line in lines), lines
    assert (found.files, found.symbols) == (("lib/common.sh", "shapes/geometry.py"), ())
    assert found.lines == len(lines) <= found.budget == 150
    assert found.log_line == (
        f"context pack: added {len(lines)} of 150 lines for 2 files and 0 symbols (budget from default) root={root}"
    )


def test_only_the_backticked_symbols_the_graph_defines_are_asked_for(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    readme = _readme(tmp_path, "- see `greet()` and `no_such_symbol`", required_output="`perimeter`")
    found = dispatch.pack_text(_PROJECT, readme, root, kanban_root=kanban)

    assert (found.files, found.symbols) == ((), ("greet", "perimeter"))
    assert "no_such_symbol" not in found.text and "not indexed" not in found.text, found.text
    assert "function lib/common.sh::greet lib/common.sh:8" in found.text, found.text


def test_a_readme_naming_a_definition_docs_mention_gets_its_docs_line_under_the_same_budget(tmp_path, kanban):
    root = _built(tmp_path, kanban, "pydocs")
    readme = _readme(tmp_path, "- inventory/stock.py (read: `restock`)")
    found = dispatch.pack_text(_PROJECT, readme, root, kanban_root=kanban)

    expected = pack.pack_lines(
        pack.pack(
            _PROJECT,
            symbols=["restock"],
            files=["inventory/stock.py"],
            budget_lines=149,
            root=root,
            kanban_root=kanban,
        )
    )
    lines = found.text.split("\n")
    assert lines == [dispatch.PACK_HEADING.format(budget=150), *expected], found.text
    assert "  docs: docs/guide.md:16" in lines, lines
    entry = pack.pack(_PROJECT, symbols=["restock"], root=root, kanban_root=kanban)["entries"][0]
    whole = 1 + len(pack._entry_lines(entry)) + 1  # the heading, the entry with its docs: line, the coverage line
    for budget, has_docs in ((whole, True), (whole - 1, False)):
        _set_pack_budget(kanban, str(budget))
        cut = dispatch.pack_text(_PROJECT, _readme(tmp_path, "- `restock`"), root, kanban_root=kanban)
        cut_lines = cut.text.split("\n")
        assert len(cut_lines) == cut.lines <= budget and cut_lines[-1] == _PYBASH_COVERAGE, cut.text
        assert ("  docs: docs/guide.md:16" in cut_lines) is has_docs, cut.text


@pytest.mark.parametrize("budget", [1, 2, 5, 12])
def test_pack_budget_lines_is_a_hard_cut_on_the_whole_block(tmp_path, kanban, budget):
    root = _built(tmp_path, kanban)
    cfg = _set_pack_budget(kanban, str(budget))
    readme = _readme(tmp_path, "- shapes/geometry.py\n- lib/common.sh")
    found = dispatch.pack_text(_PROJECT, readme, root, kanban_root=kanban)

    lines = found.text.split("\n")
    assert len(lines) == found.lines <= budget, found.text
    assert lines[-1] == _PYBASH_COVERAGE, lines
    assert (lines[0] == dispatch.PACK_HEADING.format(budget=budget)) is (budget > 1), lines
    assert found.source == str(cfg) and f"of {budget} lines" in found.log_line, found.log_line


@pytest.mark.parametrize(
    ("inputs", "reason"),
    [
        (f"- {_REQUIREMENTS_PATH}", dispatch.NOTHING_NAMED_REASON),
        ("- `no_such_symbol` and no/such/file.py", dispatch.NOTHING_NAMED_REASON),
        ("- notes.txt", "no name asked for is indexed: "),
    ],
    ids=["requirements-path-only", "nothing-defined", "nothing-indexed"],
)
def test_a_readme_naming_nothing_the_graph_indexes_gets_no_pack(tmp_path, kanban, inputs, reason):
    root = _built(tmp_path, kanban)
    found = dispatch.pack_text(_PROJECT, _readme(tmp_path, inputs), root, kanban_root=kanban)

    assert (found.text, found.lines) == ("", 0)
    assert found.log_line.startswith(f"context pack: not added ({reason}"), found.log_line
    assert found.log_line.endswith(f") root={root}"), found.log_line


def test_pack_budget_lines_0_adds_no_pack(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    cfg = _set_pack_budget(kanban, "0")
    found = dispatch.pack_text(_PROJECT, _readme(tmp_path, "- shapes/geometry.py"), root, kanban_root=kanban)

    assert (found.text, found.lines, found.budget) == ("", 0, 0)
    assert found.log_line == f"context pack: off (pack_budget_lines = 0 in {cfg}) root={root}"


def test_a_pack_budget_that_is_not_a_number_warns_once_and_uses_the_default(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(
        "[codegraph]\npack_budget_lines = lots\nmap_budget_lines = many\n", encoding="utf-8"
    )
    found = dispatch.pack_text(_PROJECT, _readme(tmp_path, "- shapes/geometry.py"), root, kanban_root=kanban)

    assert found.budget == 150 and found.text.startswith(dispatch.PACK_HEADING.format(budget=150))
    assert len(found.warnings) == 1 and "pack_budget_lines" in found.warnings[0], found.warnings


@pytest.mark.parametrize("case", ["disabled", "not-built"])
def test_an_unavailable_or_unbuilt_graph_gets_no_pack(tmp_path, kanban, case):
    if case == "disabled":
        root = _built(tmp_path, kanban)
        (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", "utf-8")
        start = "context pack: not added ([codegraph] enabled = false in "
    else:
        root = _copy(tmp_path, "pybash")
        start = f"context pack: not added (no code graph has been built for {root}"
    found = dispatch.pack_text(_PROJECT, _readme(tmp_path, "- shapes/geometry.py"), root, kanban_root=kanban)

    assert found.text == ""
    assert found.log_line.startswith(start), found.log_line


def test_a_pack_that_raises_or_an_unreadable_readme_gets_no_pack_and_a_note(tmp_path, kanban, monkeypatch):
    root = _built(tmp_path, kanban)
    missing = tmp_path / "no-such-task" / "README.md"
    found = dispatch.pack_text(_PROJECT, missing, root, kanban_root=kanban)
    assert found.text == "" and found.log_line.startswith("context pack: not added (the pack could not be produced: ")

    def _explode(*_args, **_kwargs):
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(pack, "pack", _explode)
    found = dispatch.pack_text(_PROJECT, _readme(tmp_path, "- shapes/geometry.py"), root, kanban_root=kanban)
    reason = "the pack could not be produced: database disk image is malformed"
    assert found.text == "" and found.log_line == f"context pack: not added ({reason}) root={root}"


def test_the_module_entry_prints_the_pack_and_its_log_line_and_counts_no_query(tmp_path, kanban):
    root = _built(tmp_path, kanban)
    readme = _readme(tmp_path, "- shapes/geometry.py\n- lib/common.sh")
    tasks = kanban / "projects" / _PROJECT / "tasks"
    task = tasks / "CODER-20260101-001-earlier-task"
    (task / "artifacts").mkdir(parents=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_TASK_ID": task.name,
            "PGAI_TASKS_DIR": str(tasks),
        },
    )
    argv = ["--pack", "--task-readme", str(readme), "--project", _PROJECT, "--root", str(root)]
    done = _run_module(argv, env, tmp_path)
    diagnostic = f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"

    assert done.returncode == 0, diagnostic
    found = dispatch.pack_text(_PROJECT, readme, root, kanban_root=kanban)
    assert done.stdout == found.text + "\n", diagnostic
    assert done.stderr.strip() == found.log_line, diagnostic
    assert list((task / "artifacts").iterdir()) == [], "the dispatched pack must not count an agent query"

    as_json = json.loads(_run_module([*argv, "--json"], env, tmp_path).stdout)
    assert as_json["text"] == found.text and as_json["files"] == list(found.files)


@pytest.mark.parametrize("extra", [[], ["--map"], ["--no-root"]], ids=["no-readme", "with-map", "no-root"])
def test_the_module_entry_refuses_pack_without_a_readme_or_with_map_or_no_root(tmp_path, kanban, extra):
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    readme = [] if not extra else ["--task-readme", str(_readme(tmp_path, "- shapes/geometry.py"))]
    done = _run_module(["--pack", *readme, *extra, "--project", _PROJECT], env, tmp_path)

    assert done.returncode == 2 and done.stdout == ""
    assert "--pack reads the names in a task README" in done.stderr, done.stderr


# -- the doc list ----------------------------------------------------------------------

_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")


def _git(root: pathlib.Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _rc_checkout(tmp_path: pathlib.Path, kanban: pathlib.Path, *, commit_on_rc: bool = True) -> pathlib.Path:
    """The pydocs fixture on ai_main, checked out on an RC branch that deletes tools/deploy.sh; built."""
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[project]\nbranch_prefix = ai_\n", "utf-8")
    root = _copy(tmp_path, "pydocs")
    _git(root, "init", "-q", "-b", "ai_main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "the pydocs fixture")
    _git(root, "checkout", "-q", "-b", "ai_rc/v0.1.0")
    if commit_on_rc:
        _git(root, "rm", "-q", "tools/deploy.sh")
        _git(root, "commit", "-q", "-m", "retire the deploy script")
    assert builder.refresh(_PROJECT, root, kanban_root=kanban).built
    return root


def test_the_module_entry_prints_the_doc_list_and_its_log_line_and_counts_no_query(tmp_path, kanban):
    root = _rc_checkout(tmp_path, kanban)
    tasks = kanban / "projects" / _PROJECT / "tasks"
    task = tasks / "WRITER-20260101-001-earlier-task"
    (task / "artifacts").mkdir(parents=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_TASK_ID": task.name,
            "PGAI_TASKS_DIR": str(tasks),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
    )
    argv = ["--doc-list", "--project", _PROJECT, "--root", str(root)]
    done = _run_module(argv, env, tmp_path)
    diagnostic = f"--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"

    assert done.returncode == 0, diagnostic
    assert done.stdout.split("\n") == [
        doc_list.HEADING,
        "unresolved docs/edge-cases.md:19 tools/deploy.sh",
        "unresolved docs/guide.md:7 tools/deploy.sh",
        "docs: 5 files, 6 mentions, 3 unresolved",
        "",
    ], diagnostic
    assert done.stderr.strip() == f"doc list: added 4 lines root={root}", diagnostic
    assert list((task / "artifacts").iterdir()) == [], "the dispatched doc list must not count an agent query"

    as_json = json.loads(_run_module([*argv, "--json"], env, tmp_path).stdout)
    assert as_json["text"] == done.stdout.rstrip("\n") and as_json["log_line"] == done.stderr.strip()
    assert as_json["base"] == _git(root, "rev-parse", "HEAD~1") and as_json["branch"] == "ai_main"


def _explode_on_read(*_args, **_kwargs):
    raise sqlite3.DatabaseError("database disk image is malformed")


@pytest.mark.parametrize(
    ("case", "reason_start"),
    [
        ("no-change", "no file changed since the merge base "),
        ("doc-links-false", "doc_links = false in "),
        ("unavailable", "[codegraph] enabled = false in "),
        ("docs-not-indexed", "the docs are not indexed ("),
        ("error", "the doc list could not be produced: database disk image is malformed"),
    ],
)
def test_the_module_entry_adds_no_doc_list_and_exits_0_when_none_is_added(
    tmp_path, kanban, monkeypatch, capsys, case, reason_start
):
    root = _rc_checkout(tmp_path, kanban, commit_on_rc=case != "no-change")
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    if case == "doc-links-false":
        cfg.write_text(cfg.read_text("utf-8") + "\n[codegraph]\ndoc_links = false\n", "utf-8")
    elif case == "unavailable":
        cfg.write_text(cfg.read_text("utf-8") + "\n[codegraph]\nenabled = false\n", "utf-8")
    elif case == "docs-not-indexed":
        monkeypatch.setattr(builder, "read_docs_state", lambda _store: None)
    elif case == "error":
        monkeypatch.setattr(docs_for, "docs_for_changes", _explode_on_read)
    capsys.readouterr()

    code = dispatch.main(["--doc-list", "--project", _PROJECT, "--root", str(root), "--kanban-root", str(kanban)])
    out, err = capsys.readouterr()

    assert (code, out) == (0, ""), err
    assert err.startswith(f"doc list: not added ({reason_start}"), err
    assert err.rstrip("\n").endswith(f") root={root}") and err.count("\n") == 1, err


def test_the_module_entry_prints_nothing_when_the_doc_list_is_off(tmp_path, kanban, capsys):
    root = _rc_checkout(tmp_path, kanban)
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    cfg.write_text(cfg.read_text("utf-8") + "\n[codegraph]\ndoc_list_budget_lines = 0\n", "utf-8")
    capsys.readouterr()

    code = dispatch.main(["--doc-list", "--project", _PROJECT, "--root", str(root), "--kanban-root", str(kanban)])
    out, err = capsys.readouterr()

    assert (code, out) == (0, "")
    assert err == f"doc list: off (doc_list_budget_lines = 0 in {cfg}) root={root}\n"


@pytest.mark.parametrize(
    "extra",
    [["--pack"], ["--map"], ["--no-root"], ["--task-readme", "README.md"]],
    ids=["with-pack", "with-map", "no-root", "with-readme"],
)
def test_the_module_entry_refuses_doc_list_with_another_mode_or_no_root(tmp_path, kanban, extra):
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
    )
    done = _run_module(["--doc-list", *extra, "--project", _PROJECT], env, tmp_path)

    assert done.returncode == 2 and done.stdout == ""
    assert "--doc-list reads a root's graph and git history" in done.stderr, done.stderr
