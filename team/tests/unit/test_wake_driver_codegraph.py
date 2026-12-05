"""
test_wake_driver_codegraph.py
=============================
Unit tests for wd_codegraph_paragraph (team/scripts/lib/wake_driver_codegraph.sh),
the dispatch step that puts the code-graph paragraph beside the prompt's
working-directory line. Each test sources the real wake_driver_invoke.sh (which
sources the stage itself) under a log() stub, sets the variables
_wd_build_task_prompt's frame holds, calls the function, and reads back
_prompt_working_dir_override and the log.

  - cm, po and overwatch dispatches: the override is unchanged byte for byte,
    nothing is logged and the graph call is never made.
  - coder, writer and tester build their worktree's graph and pm the dev tree's:
    the override becomes itself, a newline and exactly the text the
    ``python3 -m pgai_agent_kanban.codegraph.dispatch`` call prints for that
    root, and the log has exactly one ``codegraph: <state> root=<root>
    build=<n>s`` line naming the task. The cache lands under
    projects/<name>/codegraph/roots/ and the checkout's git status stays clean.
  - A dispatch with no checkout root gets the no-root sentence.
  - The graph call runs with PGAI_TASK_ID unset, even when an earlier task
    left it exported.
  - A graph call that cannot run leaves the override unchanged and logs one
    ``unavailable`` line with its exit status and last stderr line.
  - A pm dispatch with an available graph gets, after the paragraph, exactly
    the map block ``dispatch --map`` prints for the dev tree, never more lines
    than ``map_budget_lines``, and one ``repo map:`` log line; with the budget
    0, or an unavailable graph, the paragraph or sentence alone. Coder, writer
    and tester dispatches read no map. A map call that cannot run leaves the
    paragraph alone and logs one ``not added`` line; it runs with
    PGAI_TASK_ID unset.
  - With ``{tests_for_changes}`` in the project's targeted_test_command, a
    coder or writer dispatch gets, after the graph text, exactly the prompt
    line ``python3 -m pgai_agent_kanban.codegraph.targeted`` prints for its
    worktree (the covering test of a committed change in place of the
    placeholder), and the log one ``targeted tests:`` line. Tester, pm and
    cm dispatches, and a template without the placeholder, get no line and
    no log. The resolution runs with PGAI_TASK_ID unset; when it cannot
    run, the placeholder is removed and one line says so. When the graph
    call failed, or the build timed out or failed (its unavailable
    sentence), no resolution is made: the placeholder is removed with
    ``(graph unavailable)`` and one log line; a partial graph is resolved
    as an available one is.
  - A coder dispatch with an available graph whose task README names two
    fixture files gets, after the graph text (and after the targeted-test
    line when the template holds the placeholder), exactly the pack block
    ``dispatch --pack`` prints, never more lines than ``pack_budget_lines``,
    and one ``context pack:`` log line. A README naming only the
    requirements path, ``pack_budget_lines = 0`` and an unavailable graph
    leave the graph text alone; writer, tester and pm dispatches of the
    same README make no pack call. A pack call that cannot run leaves the
    prompt as it was and logs one ``not added`` line; it runs with
    PGAI_TASK_ID unset.
  - Writer and tester dispatches of an RC checkout of the pydocs fixture (two
    commits since ``ai_main``: one changing ``restock``, one deleting a
    script a doc names) get, after the graph text (and, for writer, after
    the targeted-test line), exactly the doc list ``dispatch --doc-list``
    prints, naming both docs and the unresolved path, and one ``doc list:
    added N lines`` log line. Pm, coder and cm dispatches make no doc-list
    call and log no line. An RC with no change yet,
    ``doc_list_budget_lines = 0``, ``doc_links = false`` and an unavailable
    graph leave the prompt byte for byte as the stage-free one. A doc-list
    call that cannot run leaves the prompt as it was and logs one ``not
    added`` line; it runs with PGAI_TASK_ID unset.
  - _wd_integration_level_line (wake_driver_prompt.sh), the step just before
    the stage: a tester dispatch gets, on the line after the override (the
    whole of it when that is empty), the integration test level line naming
    what pp_integration_tests reads from the sandbox project's project.cfg --
    ``full`` or ``off`` as configured, ``standard`` without the key or with an
    invalid value -- and the graph text follows it. Coder, writer, pm and cm
    dispatches get no line and read no level.

The checkouts are copies of team/tests/fixtures/codegraph/pybash (and, for the
doc list, pydocs) under tmp_path;
the kanban root is a throwaway directory under tmp_path with the repository's
scripts linked where an installed root keeps them.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_INVOKE_LIB = "scripts/lib/wake_driver_invoke.sh"
_READ_ORDER_LIB = "scripts/lib/read_order.sh"
_TEMP_LIB = "scripts/lib/temp.sh"
_FIXTURE = _TEAM_DIR / "tests" / "fixtures" / "codegraph" / "pybash"
_PROJECT = "sample"
_TASK = "CODER-20260101-001-graph-unit"
_OVERRIDE = "IMPORTANT: The working directory for this task is the isolated git worktree at WT."
_PP_LIB = "scripts/lib/project_paths.sh"
_TEMPLATE = "bash run.sh --files {tests_for_changes} {files}"


@pytest.fixture(autouse=True)
def _needs_git() -> None:
    require_binary("git", label="wake-driver-codegraph")


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    (root / "scripts").symlink_to(_TEAM_DIR / "scripts", target_is_directory=True)
    return root


def _git(repo: pathlib.Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return done.stdout


@pytest.fixture
def checkout(tmp_path) -> pathlib.Path:
    """A committed git checkout of the Python-plus-bash fixture."""
    root = tmp_path / "checkout"
    shutil.copytree(_FIXTURE, root)
    _git(root, "init", "--quiet")
    _git(root, "-c", "user.email=test@pgai.local", "-c", "user.name=PGAI Test", "add", "-A")
    _git(root, "-c", "user.email=test@pgai.local", "-c", "user.name=PGAI Test", "commit", "--quiet", "-m", "fixture")
    return root.resolve()


def _call(
    tmp_path: pathlib.Path,
    kanban: pathlib.Path,
    *,
    subagent: str,
    override: str = _OVERRIDE,
    worktree: str = "",
    dev_tree: str = "",
    task_readme: str = "",
    before_call: str = "",
    call: str = "wd_codegraph_paragraph",
) -> tuple[str, list[str]]:
    """Run *call* in a sourced invoke stage; return the override after it and the log lines."""
    log_file = tmp_path / "wake.log"
    out_file = tmp_path / "override.out"
    script = (
        make_log_stub_fragment(log_file)
        + f"\nsource {_TEMP_LIB}\nsource {_READ_ORDER_LIB}\nsource {_INVOKE_LIB}\n"
        + f"SUBAGENT={subagent}\ntask_id={_TASK}\n_CURRENT_PROJECT={_PROJECT}\nKANBAN_ROOT='{kanban}'\n"
        + f"LOG_FILE='{log_file}'\n_task_worktree_path='{worktree}'\n_canonical_dev_tree_path='{dev_tree}'\n"
        + f"task_readme='{task_readme}'\n"
        + f"_prompt_working_dir_override=$(cat <<'OVERRIDE'\n{override}\nOVERRIDE\n)\n"
        + before_call
        + f"\n{call}\nprintf '%s' \"$_prompt_working_dir_override\" > '{out_file}'\n"
    )
    result = run_bash(
        tmp_path,
        script,
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"), "GIT_CEILING_DIRECTORIES": str(tmp_path)},
        timeout=120,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    lines = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
    return out_file.read_text(encoding="utf-8"), lines


def _graph_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if f"task {_TASK}: codegraph: " in line and " root=" in line]


def _map_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if f"task {_TASK}: repo map: " in line]


def _module_text(kanban: pathlib.Path, *args: str) -> str:
    """What the graph call itself prints for *args*, run directly."""
    done = subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.codegraph.dispatch", "--project", _PROJECT, *args],
        capture_output=True,
        text=True,
        cwd=_TEAM_DIR,
        env={**os.environ, "KANBAN_ROOT": str(kanban), "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban)},
        timeout=120,
        check=True,
    )
    return done.stdout.rstrip("\n")


# A stand-in graph call that records PGAI_TASK_ID as it sees it, defined after the stage is sourced.
_RECORDING_CALL = """
pp_run_ops() {{
  echo "called task_id=${{PGAI_TASK_ID-<unset>}}" >> '{record}'
  echo "Code graph: available — stand-in."
  echo "codegraph: available root=stand-in build=0.0s" >&2
}}
"""


@pytest.mark.parametrize("subagent", ["cm", "po", "overwatch"])
@pytest.mark.parametrize("override", [_OVERRIDE, ""], ids=["override", "empty"])
def test_roles_without_a_graph_paragraph_leave_the_prompt_unchanged(tmp_path, kanban, subagent, override):
    record = tmp_path / "calls.txt"
    after, lines = _call(
        tmp_path,
        kanban,
        subagent=subagent,
        override=override,
        worktree=str(tmp_path),
        dev_tree=str(tmp_path),
        before_call=_RECORDING_CALL.format(record=record),
    )
    assert after == override
    assert _graph_lines(lines) == []
    assert not record.exists(), "the graph call ran for a role that gets no paragraph"


@pytest.mark.parametrize("subagent", ["coder", "writer", "tester"])
def test_worktree_roles_get_the_text_for_their_worktree_on_a_line_after_the_override(
    tmp_path, kanban, checkout, subagent
):
    after, lines = _call(tmp_path, kanban, subagent=subagent, worktree=str(checkout), dev_tree=str(tmp_path))

    expected = _module_text(kanban, "--root", str(checkout), "--kanban-root", str(kanban))
    assert expected.startswith("Code graph: available — "), expected
    assert after == f"{_OVERRIDE}\n{expected}"
    graph_lines = _graph_lines(lines)
    assert len(graph_lines) == 1, lines
    assert f"codegraph: available root={checkout} build=" in graph_lines[0]
    assert _map_lines(lines) == [], "only pm dispatches read the repo map"
    assert _git(checkout, "status", "--porcelain=v1", "--untracked-files=all", "--ignored") == ""
    assert (kanban / "projects" / _PROJECT / "codegraph" / "roots").is_dir()


def test_pm_gets_the_dev_tree_paragraph_then_its_repo_map_as_the_whole_override(tmp_path, kanban, checkout):
    after, lines = _call(tmp_path, kanban, subagent="pm", override="", dev_tree=str(checkout))

    paragraph = _module_text(kanban, "--root", str(checkout), "--kanban-root", str(kanban))
    repo_map = _module_text(kanban, "--map", "--root", str(checkout), "--kanban-root", str(kanban))
    assert repo_map.startswith("Repo map: ") and repo_map.endswith("\ncoverage: python 100% bash 100%"), repo_map
    assert after == f"{paragraph}\n{repo_map}"
    assert after.split("\n")[1] == f"Root: {checkout}"
    assert len(_graph_lines(lines)) == 1 and f"root={checkout} build=" in _graph_lines(lines)[0]
    map_count = len(repo_map.split("\n"))
    assert _map_lines(lines) == [
        f"[log-stub] task {_TASK}: repo map: added {map_count} of 200 lines (budget from default) root={checkout}"
    ]


@pytest.mark.parametrize("subagent", ["coder", "pm"])
def test_a_dispatch_with_no_checkout_root_gets_the_no_root_sentence(tmp_path, kanban, subagent):
    after, lines = _call(tmp_path, kanban, subagent=subagent)

    sentence = "Code graph: unavailable (this dispatch has no checkout root), so read and search the tree as usual."
    assert after == f"{_OVERRIDE}\n{sentence}"
    graph_lines = _graph_lines(lines)
    assert len(graph_lines) == 1, lines
    assert graph_lines[0].endswith("codegraph: unavailable (this dispatch has no checkout root) root=none build=0.0s")
    assert _map_lines(lines) == []


def test_the_graph_call_never_sees_an_earlier_tasks_id(tmp_path, kanban, checkout):
    record = tmp_path / "calls.txt"
    _call(
        tmp_path,
        kanban,
        subagent="coder",
        worktree=str(checkout),
        before_call="export PGAI_TASK_ID=CODER-20260101-000-earlier-task\n" + _RECORDING_CALL.format(record=record),
    )
    assert record.read_text(encoding="utf-8").splitlines() == ["called task_id=<unset>"]


def test_a_graph_call_that_cannot_run_leaves_the_prompt_unchanged_and_logs_why(tmp_path, kanban, checkout):
    failing = """
pp_run_ops() {
  echo "Traceback (most recent call last):" >&2
  echo "ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph'" >&2
  return 1
}
"""
    after, lines = _call(tmp_path, kanban, subagent="coder", worktree=str(checkout), before_call=failing)

    assert after == _OVERRIDE
    assert _graph_lines(lines) == [
        f"[log-stub] task {_TASK}: codegraph: unavailable (the graph call failed with exit status 1: "
        f"ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph') root={checkout} build=0.0s"
    ]


# -- the pm repo map -------------------------------------------------------------


def _set_map_budget(kanban: pathlib.Path, text: str) -> pathlib.Path:
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    cfg.write_text(f"[codegraph]\n{text}\n", encoding="utf-8")
    return cfg


@pytest.mark.parametrize("budget", [1, 3])
def test_the_pm_repo_map_never_has_more_lines_than_map_budget_lines(tmp_path, kanban, checkout, budget):
    _set_map_budget(kanban, f"map_budget_lines = {budget}")
    after, lines = _call(tmp_path, kanban, subagent="pm", override="", dev_tree=str(checkout))

    paragraph = _module_text(kanban, "--root", str(checkout), "--kanban-root", str(kanban))
    assert after.startswith(paragraph + "\n"), after
    added = after.removeprefix(paragraph + "\n").split("\n")
    assert len(added) == budget, added
    assert added[-1] == "coverage: python 100% bash 100%", added
    assert len(_map_lines(lines)) == 1 and f"added {budget} of {budget} lines" in _map_lines(lines)[0], lines


def test_map_budget_lines_0_gives_pm_the_paragraph_alone(tmp_path, kanban, checkout):
    cfg = _set_map_budget(kanban, "map_budget_lines = 0")
    after, lines = _call(tmp_path, kanban, subagent="pm", override="", dev_tree=str(checkout))

    assert after == _module_text(kanban, "--root", str(checkout), "--kanban-root", str(kanban))
    assert _map_lines(lines) == [
        f"[log-stub] task {_TASK}: repo map: off (map_budget_lines = 0 in {cfg}) root={checkout}"
    ]


def test_an_unavailable_graph_gives_pm_its_one_sentence_and_no_map_call(tmp_path, kanban, checkout):
    _set_map_budget(kanban, "enabled = false")
    after, lines = _call(tmp_path, kanban, subagent="pm", override="", dev_tree=str(checkout))

    assert after.startswith("Code graph: unavailable ([codegraph] enabled = false in "), after
    assert "\n" not in after and after.endswith(", so read and search the tree as usual."), after
    assert _map_lines(lines) == [], "an unavailable graph gets no map call"


def test_a_map_call_that_cannot_run_leaves_the_paragraph_alone_and_logs_why(tmp_path, kanban, checkout):
    record = tmp_path / "calls.txt"
    failing = """
pp_run_ops() {{
  echo "$* task_id=${{PGAI_TASK_ID-<unset>}}" >> '{record}'
  if [[ " $* " == *" --map "* ]]; then
    echo "ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.repomap'" >&2
    return 1
  fi
  echo "Code graph: available — stand-in."
  echo "codegraph: available root=stand-in build=0.0s" >&2
}}
""".format(record=record)
    after, lines = _call(
        tmp_path,
        kanban,
        subagent="pm",
        override="",
        dev_tree=str(checkout),
        before_call="export PGAI_TASK_ID=PM-20260101-000-earlier-task\n" + failing,
    )

    assert after == "Code graph: available — stand-in."
    assert _map_lines(lines) == [
        f"[log-stub] task {_TASK}: repo map: not added (the map call failed with exit status 1: "
        f"ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.repomap') root={checkout}"
    ]
    calls = record.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and " --map " in f" {calls[1]} ", calls
    assert all(call.endswith(" task_id=<unset>") for call in calls), calls


# -- the targeted test command ---------------------------------------------------


def _targeted_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if f"task {_TASK}: targeted tests: " in line]


def _configure(kanban: pathlib.Path, template: str) -> None:
    """The project's targeted test command, ai_ prefix and Active RC v0.1.0."""
    project = kanban / "projects" / _PROJECT
    (project / "project.cfg").write_text(
        f"[project]\nbranch_prefix = ai_\n\n[testing]\ntargeted_test_command = {template}\n", encoding="utf-8"
    )
    (project / "release-state.md").write_text("# Release State\n\n## Active RC\nv0.1.0\n", encoding="utf-8")


@pytest.fixture
def task_worktree(checkout) -> pathlib.Path:
    """The checkout on ai_main with ai_rc/v0.1.0 cut from it, and a task commit touching a covered file."""
    _git(checkout, "branch", "-M", "ai_main")
    _git(checkout, "branch", "ai_rc/v0.1.0")
    geometry = checkout / "shapes" / "geometry.py"
    geometry.write_text(geometry.read_text().replace("width * height", "height * width"), encoding="utf-8")
    _git(checkout, "-c", "user.email=test@pgai.local", "-c", "user.name=PGAI Test", "commit", "-qam", "task")
    return checkout


def _targeted_text(kanban: pathlib.Path, root: pathlib.Path, template: str) -> str:
    """What the resolution call itself prints for *root*, run directly."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pgai_agent_kanban.codegraph.targeted",
            *("--project", _PROJECT, "--template", template, "--root", str(root), "--kanban-root", str(kanban)),
        ],
        capture_output=True,
        text=True,
        cwd=_TEAM_DIR,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)},
        timeout=120,
        check=True,
    )
    return done.stdout.rstrip("\n")


@pytest.mark.parametrize("subagent", ["coder", "writer"])
def test_coder_and_writer_get_the_resolved_command_after_the_graph_text(tmp_path, kanban, task_worktree, subagent):
    _configure(kanban, _TEMPLATE)
    after, lines = _call(
        tmp_path, kanban, subagent=subagent, worktree=str(task_worktree), before_call=f"source {_PP_LIB}\n"
    )

    graph = _module_text(kanban, "--root", str(task_worktree), "--kanban-root", str(kanban))
    resolved = _targeted_text(kanban, task_worktree, _TEMPLATE)
    assert resolved.endswith(": bash run.sh --files tests/test_geometry.py {files}"), resolved
    assert after == f"{_OVERRIDE}\n{graph}\n{resolved}"
    assert _targeted_lines(lines) == [
        f"[log-stub] task {_TASK}: targeted tests: resolved {{tests_for_changes}} to 1 covering test file: "
        f"tests/test_geometry.py root={task_worktree}"
    ]
    assert len(_graph_lines(lines)) == 1, lines


@pytest.mark.parametrize("subagent", ["tester", "pm", "cm"])
def test_other_roles_never_resolve_the_placeholder(tmp_path, kanban, subagent):
    _configure(kanban, _TEMPLATE)
    record = tmp_path / "calls.txt"
    _, lines = _call(
        tmp_path,
        kanban,
        subagent=subagent,
        worktree=str(tmp_path),
        dev_tree=str(tmp_path),
        before_call=f"source {_PP_LIB}\n" + _RECORDING_CALL.format(record=record),
    )
    assert _targeted_lines(lines) == []
    calls = record.read_text(encoding="utf-8").splitlines() if record.exists() else []
    # The graph call, then pm's map call or tester's doc-list call after the stand-in's available paragraph.
    allowed = 2 if subagent in ("pm", "tester") else 1
    assert len(calls) <= allowed, f"only the graph call (and pm's map or tester's doc list) may run: {calls}"


@pytest.mark.parametrize("template", ["bash run.sh --files {files}", ""], ids=["no-placeholder", "empty"])
def test_a_template_without_the_placeholder_leaves_the_prompt_as_it_was(tmp_path, kanban, checkout, template):
    without, _ = _call(tmp_path, kanban, subagent="coder", worktree=str(checkout))
    _configure(kanban, template)
    after, lines = _call(tmp_path, kanban, subagent="coder", worktree=str(checkout), before_call=f"source {_PP_LIB}\n")
    assert after == without
    assert _targeted_lines(lines) == []


def test_the_resolution_never_sees_an_earlier_tasks_id(tmp_path, kanban):
    _configure(kanban, _TEMPLATE)
    record = tmp_path / "calls.txt"
    stub = """
pp_run_ops() {{
  echo "$1 task_id=${{PGAI_TASK_ID-<unset>}}" >> '{record}'
  echo "stand-in line"
  echo "stand-in log line" >&2
}}
""".format(record=record)
    _call(
        tmp_path,
        kanban,
        subagent="coder",
        worktree=str(tmp_path),
        before_call=f"source {_PP_LIB}\nexport PGAI_TASK_ID=CODER-20260101-000-earlier-task\n" + stub,
    )
    assert record.read_text(encoding="utf-8").splitlines() == [
        "pgai_agent_kanban.codegraph.dispatch task_id=<unset>",
        "pgai_agent_kanban.codegraph.targeted task_id=<unset>",
    ]


def test_a_resolution_that_cannot_run_removes_the_placeholder_and_logs_why(tmp_path, kanban, checkout):
    _configure(kanban, "bash run.sh --files {tests_for_changes} && bash other.sh {tests_for_changes}")
    failing = """
pp_run_ops() {
  if [[ "$1" == *targeted ]]; then
    echo "ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.targeted'" >&2
    return 1
  fi
  echo "Code graph: available — stand-in."
}
"""
    after, lines = _call(
        tmp_path, kanban, subagent="coder", worktree=str(checkout), before_call=f"source {_PP_LIB}\n" + failing
    )
    assert after == (
        f"{_OVERRIDE}\nCode graph: available — stand-in.\nTargeted test command for this task, with "
        "{tests_for_changes} removed (the resolution call failed): bash run.sh --files && bash other.sh"
    )
    assert _targeted_lines(lines) == [
        f"[log-stub] task {_TASK}: targeted tests: removed {{tests_for_changes}}: the resolution call failed with "
        f"exit status 1 (ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.targeted') root={checkout}"
    ]


_UNUSABLE_GRAPH_LINE = (
    "Targeted test command for this task, with {tests_for_changes} removed (graph unavailable): "
    "bash run.sh --files {files}"
)
# A stand-in graph call answering with GRAPH (or failing when GRAPH is empty), and a stand-in resolution.
_GRAPH_THEN_RESOLUTION = """
pp_run_ops() {{
  echo "$1" >> '{record}'
  if [[ "$1" == *targeted ]]; then
    echo "Targeted test command for this task, with {{tests_for_changes}} resolved to the 1 test file: stand-in"
    echo "targeted tests: resolved {{tests_for_changes}} to 1 covering test file: stand-in root=stand-in" >&2
    return 0
  fi
  [[ -n '{graph}' ]] || {{ echo "boom" >&2; return 1; }}
  echo '{graph}'
}}
"""


@pytest.mark.parametrize(
    "graph",
    [
        "Code graph: unavailable (build exceeded 60 s), so read and search the tree as usual.",
        "Code graph: unavailable (the build failed with exit status 1: boom), so read and search the tree as usual.",
        "",
    ],
    ids=["timed-out", "build-failed", "graph-call-failed"],
)
def test_a_dispatch_whose_build_gave_no_usable_graph_gets_no_targeted_test_list(tmp_path, kanban, checkout, graph):
    _configure(kanban, _TEMPLATE)
    record = tmp_path / "calls.txt"
    after, lines = _call(
        tmp_path,
        kanban,
        subagent="coder",
        worktree=str(checkout),
        before_call=f"source {_PP_LIB}\n" + _GRAPH_THEN_RESOLUTION.format(record=record, graph=graph),
    )
    assert after == "\n".join(line for line in (_OVERRIDE, graph, _UNUSABLE_GRAPH_LINE) if line)
    assert record.read_text(encoding="utf-8").splitlines() == ["pgai_agent_kanban.codegraph.dispatch"]
    assert _targeted_lines(lines) == [
        f"[log-stub] task {_TASK}: targeted tests: removed {{tests_for_changes}}: graph unavailable (this "
        f"dispatch's code-graph build gave no available or partial graph) root={checkout}"
    ]


def test_a_dispatch_with_a_partial_graph_still_gets_the_resolved_command(tmp_path, kanban, checkout):
    _configure(kanban, _TEMPLATE)
    record = tmp_path / "calls.txt"
    graph = "Code graph: partial — stand-in."
    after, lines = _call(
        tmp_path,
        kanban,
        subagent="coder",
        worktree=str(checkout),
        before_call=f"source {_PP_LIB}\n" + _GRAPH_THEN_RESOLUTION.format(record=record, graph=graph),
    )
    resolved = "Targeted test command for this task, with {tests_for_changes} resolved to the 1 test file: stand-in"
    assert after == f"{_OVERRIDE}\n{graph}\n{resolved}"
    assert "pgai_agent_kanban.codegraph.targeted" in record.read_text(encoding="utf-8").splitlines()
    assert len(_targeted_lines(lines)) == 1, lines


# -- the coder context pack --------------------------------------------------------

_REQUIREMENTS_PATH = "/kanban/projects/sample/requirements/v0.1.0-demo.md"
_TWO_FILES = "- shapes/geometry.py (edit)\n- lib/common.sh (read)"


def _pack_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if f"task {_TASK}: context pack: " in line]


def _ticket(tmp_path: pathlib.Path, inputs: str) -> pathlib.Path:
    """A task README under tmp_path whose ## Inputs is the requirements path, then *inputs*."""
    readme = tmp_path / "task" / "README.md"
    readme.parent.mkdir(parents=True, exist_ok=True)
    readme.write_text(
        f"# Task: demo\n\n## Inputs\n- {_REQUIREMENTS_PATH}\n{inputs}\n\n## Required Output\nThe change.\n",
        encoding="utf-8",
    )
    return readme


def _pack_text(kanban: pathlib.Path, root: pathlib.Path, readme: pathlib.Path) -> str:
    """What the pack call itself prints for *readme* and *root*, run directly."""
    return _module_text(
        kanban, "--pack", "--task-readme", str(readme), "--root", str(root), "--kanban-root", str(kanban)
    )


def test_a_coder_ticket_naming_two_files_gets_their_pack_after_the_graph_text(tmp_path, kanban, checkout):
    readme = _ticket(tmp_path, _TWO_FILES)
    after, lines = _call(tmp_path, kanban, subagent="coder", worktree=str(checkout), task_readme=str(readme))

    graph = _module_text(kanban, "--root", str(checkout), "--kanban-root", str(kanban))
    block = _pack_text(kanban, checkout, readme)
    assert block.startswith("Context pack: ") and block.endswith("\ncoverage: python 100% bash 100%"), block
    assert "shapes/geometry.py:4" in block and "lib/common.sh::greet lib/common.sh:8" in block, block
    assert after == f"{_OVERRIDE}\n{graph}\n{block}"
    count = len(block.split("\n"))
    assert count <= 150
    assert _pack_lines(lines) == [
        f"[log-stub] task {_TASK}: context pack: added {count} of 150 lines for 2 files and 0 symbols "
        f"(budget from default) root={checkout}"
    ]
    assert _map_lines(lines) == [] and len(_graph_lines(lines)) == 1, lines


@pytest.mark.parametrize("budget", [1, 3])
def test_the_coder_pack_never_has_more_lines_than_pack_budget_lines(tmp_path, kanban, checkout, budget):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(
        f"[codegraph]\npack_budget_lines = {budget}\n", encoding="utf-8"
    )
    readme = _ticket(tmp_path, _TWO_FILES)
    after, lines = _call(tmp_path, kanban, subagent="coder", worktree=str(checkout), task_readme=str(readme))

    graph = _module_text(kanban, "--root", str(checkout), "--kanban-root", str(kanban))
    assert after.startswith(f"{_OVERRIDE}\n{graph}\n"), after
    added = after.removeprefix(f"{_OVERRIDE}\n{graph}\n").split("\n")
    assert 1 <= len(added) <= budget and added[-1] == "coverage: python 100% bash 100%", added
    assert len(_pack_lines(lines)) == 1 and f"of {budget} lines" in _pack_lines(lines)[0], lines


@pytest.mark.parametrize(
    ("case", "logged"),
    [
        ("requirements-path-only", "not added (the ticket names no file under the root and no symbol the graph"),
        ("budget-0", "off (pack_budget_lines = 0 in "),
        ("graph-unavailable", None),
    ],
)
def test_a_coder_ticket_with_nothing_to_pack_keeps_the_graph_text_alone(tmp_path, kanban, checkout, case, logged):
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    if case == "budget-0":
        cfg.write_text("[codegraph]\npack_budget_lines = 0\n", encoding="utf-8")
    elif case == "graph-unavailable":
        cfg.write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    without, _ = _call(tmp_path, kanban, subagent="coder", worktree=str(checkout))
    readme = _ticket(tmp_path, "" if case == "requirements-path-only" else _TWO_FILES)
    after, lines = _call(tmp_path, kanban, subagent="coder", worktree=str(checkout), task_readme=str(readme))

    assert after == without and "Context pack:" not in after, after
    packs = _pack_lines(lines)
    if logged is None:
        assert packs == [], "an unavailable graph gets no pack call"
    else:
        assert len(packs) == 1 and f"context pack: {logged}" in packs[0], lines


@pytest.mark.parametrize("subagent", ["writer", "tester", "pm"])
def test_other_roles_never_get_a_pack_for_the_same_ticket(tmp_path, kanban, checkout, subagent):
    readme = _ticket(tmp_path, _TWO_FILES)
    after, lines = _call(
        tmp_path, kanban, subagent=subagent, worktree=str(checkout), dev_tree=str(checkout), task_readme=str(readme)
    )
    assert after.startswith(("Code graph: available — ", f"{_OVERRIDE}\nCode graph: available — ")), after
    assert "Context pack:" not in after, after
    assert _pack_lines(lines) == []


def test_a_pack_call_that_cannot_run_leaves_the_prompt_as_it_was_and_logs_why(tmp_path, kanban, checkout):
    record = tmp_path / "calls.txt"
    failing = """
pp_run_ops() {{
  echo "$* task_id=${{PGAI_TASK_ID-<unset>}}" >> '{record}'
  if [[ " $* " == *" --pack "* ]]; then
    echo "ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.ticket_names'" >&2
    return 1
  fi
  echo "Code graph: available — stand-in."
  echo "codegraph: available root=stand-in build=0.0s" >&2
}}
""".format(record=record)
    readme = _ticket(tmp_path, _TWO_FILES)
    after, lines = _call(
        tmp_path,
        kanban,
        subagent="coder",
        worktree=str(checkout),
        task_readme=str(readme),
        before_call="export PGAI_TASK_ID=CODER-20260101-000-earlier-task\n" + failing,
    )

    assert after == f"{_OVERRIDE}\nCode graph: available — stand-in."
    assert _pack_lines(lines) == [
        f"[log-stub] task {_TASK}: context pack: not added (the pack call failed with exit status 1: "
        f"ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.ticket_names') root={checkout}"
    ]
    calls = record.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and f" --task-readme {readme} " in f" {calls[1]} ", calls
    assert all(call.endswith(" task_id=<unset>") for call in calls), calls


def test_the_targeted_test_line_keeps_its_place_before_the_coder_pack(tmp_path, kanban, task_worktree):
    _configure(kanban, _TEMPLATE)
    readme = _ticket(tmp_path, _TWO_FILES)
    after, lines = _call(
        tmp_path,
        kanban,
        subagent="coder",
        worktree=str(task_worktree),
        task_readme=str(readme),
        before_call=f"source {_PP_LIB}\n",
    )

    graph = _module_text(kanban, "--root", str(task_worktree), "--kanban-root", str(kanban))
    resolved = _targeted_text(kanban, task_worktree, _TEMPLATE)
    block = _pack_text(kanban, task_worktree, readme)
    assert after == f"{_OVERRIDE}\n{graph}\n{resolved}\n{block}"
    assert len(_targeted_lines(lines)) == 1 and len(_pack_lines(lines)) == 1, lines


# -- the writer and tester doc list ---------------------------------------------------

_DOCS_FIXTURE = _TEAM_DIR / "tests" / "fixtures" / "codegraph" / "pydocs"
_DOC_LIST_HEADING = "Docs that mention this RC's changes:"
_UNRESOLVED_GONE = "unresolved docs/paths.md:3 scripts/gone.sh"
# Defined after the stage is sourced: the prompt the dispatch builds with no doc-list step.
_WITHOUT_DOC_LIST = "\n_wd_codegraph_doc_list() { return 0; }\n"


def _doc_list_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if f"task {_TASK}: doc list: " in line]


def _commit_all(root: pathlib.Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=test@pgai.local", "-c", "user.name=PGAI Test", "commit", "--quiet", "-m", message)


def _set_codegraph(kanban: pathlib.Path, text: str = "") -> pathlib.Path:
    """The project's project.cfg: the ai_ prefix, then *text* under [codegraph] when given."""
    cfg = kanban / "projects" / _PROJECT / "project.cfg"
    cfg.write_text("[project]\nbranch_prefix = ai_\n" + (f"\n[codegraph]\n{text}\n" if text else ""), "utf-8")
    return cfg


@pytest.fixture
def rc_opened(tmp_path, kanban) -> pathlib.Path:
    """The pydocs fixture, a second doc naming restock and team/scripts/gone.sh on ai_main, checked out on a fresh
    ai_rc/v0.1.0 with no commit of its own yet."""
    root = tmp_path / "rc"
    shutil.copytree(_DOCS_FIXTURE, root)
    (root / "docs" / "stocking.md").write_text("# Stocking\n\nCall `restock` to add units.\n", encoding="utf-8")
    (root / "team" / "scripts").mkdir(parents=True)
    (root / "team" / "scripts" / "gone.sh").write_text("#!/usr/bin/env bash\necho synced\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=ai_main")
    _commit_all(root, "fixture")
    _git(root, "checkout", "--quiet", "-b", "ai_rc/v0.1.0")
    _set_codegraph(kanban)
    return root.resolve()


@pytest.fixture
def rc_checkout(rc_opened) -> pathlib.Path:
    """The RC with two commits: one changes restock, one deletes team/scripts/gone.sh."""
    stock = rc_opened / "inventory" / "stock.py"
    stock.write_text(stock.read_text(encoding="utf-8").replace("+ count", "+ count * 1"), encoding="utf-8")
    _commit_all(rc_opened, "count restocked units once")
    _git(rc_opened, "rm", "--quiet", "team/scripts/gone.sh")
    _commit_all(rc_opened, "retire the sync script")
    return rc_opened


def _doc_list_text(kanban: pathlib.Path, root: pathlib.Path) -> str:
    """What the doc-list call itself prints for *root*, run directly."""
    return _module_text(kanban, "--doc-list", "--root", str(root), "--kanban-root", str(kanban))


@pytest.mark.parametrize("subagent", ["writer", "tester"])
def test_writer_and_tester_get_the_rc_doc_list_after_the_graph_text(tmp_path, kanban, rc_checkout, subagent):
    after, lines = _call(tmp_path, kanban, subagent=subagent, worktree=str(rc_checkout))

    graph = _module_text(kanban, "--root", str(rc_checkout), "--kanban-root", str(kanban))
    block = _doc_list_text(kanban, rc_checkout)
    assert graph.startswith("Code graph: available — "), graph
    assert block.startswith(f"{_DOC_LIST_HEADING}\n"), block
    assert "\ndocs/stocking.md: 3 restock" in block and "\ndocs/guide.md: 16 restock" in block, block
    assert f"\n{_UNRESOLVED_GONE}\n" in block, block
    assert after == f"{_OVERRIDE}\n{graph}\n{block}"
    count = len(block.split("\n"))
    assert _doc_list_lines(lines) == [f"[log-stub] task {_TASK}: doc list: added {count} lines root={rc_checkout}"]
    assert len(_graph_lines(lines)) == 1 and _pack_lines(lines) == [] and _map_lines(lines) == [], lines


def test_the_writer_doc_list_follows_its_targeted_test_line(tmp_path, kanban, rc_checkout):
    _configure(kanban, _TEMPLATE)
    after, lines = _call(
        tmp_path, kanban, subagent="writer", worktree=str(rc_checkout), before_call=f"source {_PP_LIB}\n"
    )

    graph = _module_text(kanban, "--root", str(rc_checkout), "--kanban-root", str(kanban))
    resolved = _targeted_text(kanban, rc_checkout, _TEMPLATE)
    block = _doc_list_text(kanban, rc_checkout)
    assert resolved.startswith("Targeted test command for this task, with ") and block.startswith(_DOC_LIST_HEADING)
    assert after == f"{_OVERRIDE}\n{graph}\n{resolved}\n{block}"
    assert len(_targeted_lines(lines)) == 1 and len(_doc_list_lines(lines)) == 1, lines


@pytest.mark.parametrize("subagent", ["pm", "coder", "cm"])
def test_other_roles_make_no_doc_list_call_and_keep_the_prompt(tmp_path, kanban, rc_checkout, subagent):
    readme = _ticket(tmp_path, "- inventory/stock.py (edit)")
    args = {"subagent": subagent, "worktree": str(rc_checkout), "dev_tree": str(rc_checkout)}
    without, _ = _call(tmp_path, kanban, task_readme=str(readme), before_call=_WITHOUT_DOC_LIST, **args)
    after, lines = _call(tmp_path, kanban, task_readme=str(readme), **args)

    assert after == without and _DOC_LIST_HEADING not in after, after
    assert _doc_list_lines(lines) == []

    record = tmp_path / "calls.txt"
    stand_in = """
pp_run_ops() {{
  echo "$*" >> '{record}'
  echo "Code graph: available — stand-in."
}}
""".format(record=record)
    _call(tmp_path, kanban, task_readme=str(readme), before_call=stand_in, **args)
    calls = record.read_text(encoding="utf-8").splitlines() if record.exists() else []
    assert not any(" --doc-list " in f" {call} " for call in calls), calls


@pytest.mark.parametrize(
    ("case", "logged"),
    [
        ("no-change-yet", "not added (no file changed since the merge base "),
        ("budget-0", "off (doc_list_budget_lines = 0 in "),
        ("doc-links-false", "not added (doc_links = false in "),
        ("graph-unavailable", None),
    ],
)
@pytest.mark.parametrize("subagent", ["writer", "tester"])
def test_a_dispatch_with_no_doc_list_to_add_keeps_the_stage_free_prompt(
    tmp_path, kanban, rc_opened, subagent, case, logged
):
    if case != "no-change-yet":
        stock = rc_opened / "inventory" / "stock.py"
        stock.write_text(stock.read_text(encoding="utf-8").replace("+ count", "+ count * 1"), encoding="utf-8")
        _commit_all(rc_opened, "count restocked units once")
    setting = {"budget-0": "doc_list_budget_lines = 0", "doc-links-false": "doc_links = false"}
    setting["graph-unavailable"] = "enabled = false"
    _set_codegraph(kanban, setting.get(case, ""))
    without, _ = _call(tmp_path, kanban, subagent=subagent, worktree=str(rc_opened), before_call=_WITHOUT_DOC_LIST)
    after, lines = _call(tmp_path, kanban, subagent=subagent, worktree=str(rc_opened))

    assert after == without and _DOC_LIST_HEADING not in after, after
    found = _doc_list_lines(lines)
    if logged is None:
        assert found == [], "an unavailable graph gets no doc-list call"
    else:
        assert len(found) == 1 and f"doc list: {logged}" in found[0] and found[0].endswith(f" root={rc_opened}"), lines


@pytest.mark.parametrize("subagent", ["writer", "tester"])
def test_a_doc_list_call_that_cannot_run_leaves_the_prompt_as_it_was_and_logs_why(tmp_path, kanban, subagent):
    record = tmp_path / "calls.txt"
    failing = """
pp_run_ops() {{
  echo "$* task_id=${{PGAI_TASK_ID-<unset>}}" >> '{record}'
  if [[ " $* " == *" --doc-list "* ]]; then
    echo "ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.doc_list'" >&2
    return 3
  fi
  echo "Code graph: available — stand-in."
  echo "codegraph: available root=stand-in build=0.0s" >&2
}}
""".format(record=record)
    after, lines = _call(
        tmp_path,
        kanban,
        subagent=subagent,
        worktree=str(tmp_path),
        before_call="export PGAI_TASK_ID=WRITER-20260101-000-earlier-task\n" + failing,
    )

    assert after == f"{_OVERRIDE}\nCode graph: available — stand-in."
    assert _doc_list_lines(lines) == [
        f"[log-stub] task {_TASK}: doc list: not added (the doc list call failed with exit status 3: "
        f"ModuleNotFoundError: No module named 'pgai_agent_kanban.codegraph.doc_list') root={tmp_path}"
    ]
    calls = record.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and f" --doc-list --project {_PROJECT} --root {tmp_path} " in f" {calls[1]} ", calls
    assert all(call.endswith(" task_id=<unset>") for call in calls), calls


# -- the tester's integration test level line ----------------------------------------------

_LEVEL_LINE = (
    "Integration test level for this release: {level} (project.cfg [testing] integration_tests). "
    "Run the certification command for this level; report the level and the tests it left out."
)


def _write_level(kanban: pathlib.Path, value: str | None) -> None:
    """The sandbox project's project.cfg, with [testing] integration_tests = *value* (no key for None)."""
    testing = "" if value is None else f"\n[testing]\nintegration_tests = {value}\n"
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(f"[project]\nbranch_prefix = ai_\n{testing}", "utf-8")


@pytest.mark.parametrize(
    ("value", "level"),
    [("full", "full"), ("off", "off"), (None, "standard"), ("fast", "standard")],
    ids=["full", "off", "no-key", "invalid"],
)
def test_a_tester_dispatch_gets_the_level_line_on_the_line_after_the_override(tmp_path, kanban, value, level):
    _write_level(kanban, value)
    after, _ = _call(
        tmp_path, kanban, subagent="tester", call="_wd_integration_level_line", before_call=f"source {_PP_LIB}\n"
    )
    assert after == f"{_OVERRIDE}\n{_LEVEL_LINE.format(level=level)}"


def test_a_tester_dispatch_with_no_override_gets_the_level_line_as_the_whole_of_it(tmp_path, kanban):
    _write_level(kanban, "full")
    after, _ = _call(
        tmp_path,
        kanban,
        subagent="tester",
        override="",
        call="_wd_integration_level_line",
        before_call=f"source {_PP_LIB}\n",
    )
    assert after == _LEVEL_LINE.format(level="full")


def test_the_tester_graph_text_follows_the_level_line(tmp_path, kanban, checkout):
    _write_level(kanban, "full")
    after, lines = _call(
        tmp_path,
        kanban,
        subagent="tester",
        worktree=str(checkout),
        call="_wd_integration_level_line\nwd_codegraph_paragraph",
        before_call=f"source {_PP_LIB}\n",
    )
    expected = _module_text(kanban, "--root", str(checkout), "--kanban-root", str(kanban))
    assert expected.startswith("Code graph: available — "), expected
    assert after == f"{_OVERRIDE}\n{_LEVEL_LINE.format(level='full')}\n{expected}"
    assert len(_graph_lines(lines)) == 1, lines


@pytest.mark.parametrize("subagent", ["coder", "writer", "pm", "cm"])
def test_other_roles_get_no_level_line_and_read_no_level(tmp_path, kanban, subagent):
    _write_level(kanban, "full")
    record = tmp_path / "level-reads.txt"
    after, _ = _call(
        tmp_path,
        kanban,
        subagent=subagent,
        call="_wd_integration_level_line",
        before_call=f"source {_PP_LIB}\npp_integration_tests() {{ echo called >> '{record}'; echo full; }}\n",
    )
    assert after == _OVERRIDE
    assert not record.exists(), "a role other than tester read the integration test level"
