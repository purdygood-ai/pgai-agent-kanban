"""
test_wake_driver_codegraph_dispatch.py
======================================
The code-graph stage of the wake's dispatch step
(team/scripts/lib/wake_driver_codegraph.sh, called from
wake_driver_prompt.sh's _wd_build_task_prompt), driven through the real
entry point: `bash scripts/wake/claude.sh --agent=<role>` against a full,
self-contained kanban root built under tmp_path, with a PATH-shadowing
`claude` stub (tests/fixtures/claude_provider_stub.py) recording the prompt
each dispatch received.

  - CODER, WRITER and TESTER dispatches of a release-workflow project whose
    dev tree is the Python-plus-bash fixture: each prompt carries the full
    graph paragraph -- state, the task's own worktree as the root, the
    code-graph.sh verb with --project and --root, the coverage line, the
    rule -- on the lines after the working-directory line, and the wake log
    carries exactly one `codegraph: <state> root=<worktree> build=<n>s` line
    per task. The caches land under projects/<name>/codegraph/roots/ and the
    dev tree's git status is unchanged. That project's project.cfg sets
    `[testing] integration_tests = full`: every role's dispatch (CM
    included) receives PGAI_INTEGRATION_TESTS=full, and the TESTER prompt
    alone carries the integration test level line naming `full` directly
    after its working-directory line, ahead of the graph paragraph.
  - A PM dispatch carries the paragraph for the project's dev tree, then the
    repo map: a heading, the map's lines and its coverage line, directly
    after the paragraph, never more lines than `map_budget_lines`, with one
    `repo map:` log line and no codegraph_queries count charged. A CM
    dispatch carries none, logs no codegraph line, and its prompt is byte for
    byte the one the same dispatch builds with no code-graph stage at all.
  - Coder, writer, tester and cm prompts, and the prompts of a PM dispatch
    whose graph is unavailable or whose `map_budget_lines` is 0, are byte for
    byte the ones the same dispatches build with the repo-map step removed.
    A PM dispatch whose map raises carries the paragraph alone, logs one
    `repo map: not added` line naming the failure, and charges no query.
  - In one wake, a project with `[codegraph] enabled = false` and one whose
    main language no extractor reads get the one sentence and no verb
    invocation; built again with no code-graph stage, each prompt differs
    only by that sentence.
  - A build that sleeps past `dispatch_build_seconds = 1`, and a build that
    fails, still dispatch the provider; the prompt and the log line say
    `unavailable` with the reason. The sleeping build's project has no
    integration_tests key, so its CODER dispatch receives
    PGAI_INTEGRATION_TESTS=standard.
  - With `{tests_for_changes}` in the project's targeted_test_command, a
    resumed CODER dispatch whose feature branch commits a change to a
    covered file carries the resolved command, the covering test in place of
    the placeholder, on the line after the graph paragraph; a fresh WRITER
    dispatch (no changes) carries it with the placeholder removed; each has
    exactly one `targeted tests:` log line, and no codegraph_queries count
    is charged to either task. A TESTER dispatch resolves nothing.
  - A CODER ticket whose `## Inputs` names two fixture files (after the
    requirements path) carries the context pack of both directly after the
    graph paragraph, never more lines than `pack_budget_lines`, with one
    `context pack:` log line and no codegraph_queries count charged. A
    CODER ticket naming only the requirements path carries none; WRITER,
    TESTER and PM tickets naming the same two files carry none and log no
    pack line. An `unavailable` project and one with `pack_budget_lines = 0`
    carry none, byte for byte the prompts built with the pack step removed.
    A pack that raises leaves the prompt as the graph text alone, logs one
    `context pack: not added` line naming the failure, and creates no
    codegraph_queries.json.
  - An RC cut from ai_main of the pydocs fixture, whose two merged tickets
    change `restock` (two docs mention it) and delete a script a doc names,
    with a main-branch commit after the RC opened: the WRITER and TESTER
    prompts carry `Docs that mention this RC's changes:` after the graph
    paragraph (WRITER's after its targeted-test line), naming both docs and
    the unresolved path and nothing from the main-branch commit, with one
    `doc list: added N lines` log line each; their seeded
    codegraph_queries.json is unchanged. A CODER ticket naming `restock`
    carries a `docs:` line in its context pack; the PM, CODER and CM
    prompts carry no doc list and log no doc-list line.
  - An RC with no change yet, `doc_list_budget_lines = 0`, `doc_links =
    false`, an unavailable graph and docs that are not indexed: the WRITER
    and TESTER prompts are byte for byte the ones built with the doc-list
    step removed, each logging its `off` or `not added` line (none for the
    unavailable graph). A doc-list call that exits non-zero leaves the
    prompt the same way, logs the failed-call line, and the provider runs.

The sleeping and failing builds replace builder.refresh in the root's own
copy of the package (appended to the copied builder.py), the failing map
replaces repomap.repo_map and the failing pack pack.pack the same way, the
unindexed docs replace builder.link_docs, the failing doc-list call raises
on importing the copied doc_list.py, "no code-graph stage" replaces the
root's copy of wake_driver_codegraph.sh with a function that adds nothing,
and "the repo-map step removed", "the pack step removed" and "the doc-list
step removed" append a step that adds nothing to that copy, so the
production files are unchanged.

Every subprocess environment is os.environ minus every name a live wake
context may export, so nothing here reads or writes the live install. All
paths are under pytest's tmp_path.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.claude_provider_stub import call_count, call_env, call_prompt, install_claude_provider_stub

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]  # team/
_FIXTURES = _TEAM_DIR / "tests" / "fixtures" / "codegraph"
_WAKE_CLAUDE_REL = pathlib.Path("scripts") / "wake" / "claude.sh"
_WAKE_TIMEOUT_SECONDS = 180
_RC_BRANCH = "ai_rc/v0.1.0"
_PYBASH_COVERAGE = "coverage: python 100% bash 100%"
_SENTENCE_END = "), so read and search the tree as usual."
_WORKING_DIR_START = "IMPORTANT: The working directory for this task is"
_LEVEL_LINE = (
    "Integration test level for this release: {level} (project.cfg [testing] integration_tests). "
    "Run the certification command for this level; report the level and the tests it left out."
)
_GRAPH_LINE_STARTS = ("Code graph:", "Root:", "Verb:", "coverage:", "Rule:")
_MAP_HEADING_START = "Repo map: "
_MAP_DEFAULT_BUDGET = 200
# A stopped build gets dispatch.KILL_GRACE_SECONDS after SIGTERM; the rest is slack for a busy host.
_BOX_MARGIN_SECONDS = 2.0 + 5.0
_LOG_LINE_RE = re.compile(r"codegraph: (?P<state>.+?) root=(?P<root>\S+) build=(?P<seconds>\d+(?:\.\d+)?)s$")

_LEAK_PREFIXES = (
    "PGAI_",
    "PP_",
    "KANBAN_ROOT",
    "TEAM_ROOT",
    "CLAUDE_",
    "AI_AGENT",
    "STOP_FILE",
    "TMPDIR",
    "MAX_TASK_SECONDS",
    "MAX_RUNTIME_SECONDS",
    "MAX_TASKS_PER_WAKE",
    "MAX_PROJECT_SECONDS",
    "KILL_GRACE_SECONDS",
    "PAUSE_BETWEEN_TASKS",
    "STOP_ON_BLOCKED",
    "AI_AUTH_MODE",
    "BASH_MAX_TIMEOUT_MS",
    "DASHBOARD_",
    "PM_MAX_TASKS",
)

_SLEEPING_BUILD = """

# --- test fixture: a build that runs past the time box ---
def refresh(*_args, **_kwargs):
    import time as _time

    _time.sleep(60)
"""

_FAILING_BUILD = """

# --- test fixture: a build that fails ---
def refresh(*_args, **_kwargs):
    raise RuntimeError("fixture build failure")
"""

_FAILING_MAP = """

# --- test fixture: a repo map that fails ---
def repo_map(*_args, **_kwargs):
    raise RuntimeError("fixture map failure")
"""

_FAILING_PACK = """

# --- test fixture: a context pack that fails ---
def pack(*_args, **_kwargs):
    raise RuntimeError("fixture pack failure")
"""

_UNINDEXED_DOCS = """

# --- test fixture: a doc pass that fails, so the docs are not indexed ---
def link_docs(*_args, **_kwargs):
    raise RuntimeError("fixture doc pass failure")
"""

_FAILING_DOC_LIST = """

# --- test fixture: a doc-list module that cannot be imported, so the call exits non-zero ---
raise RuntimeError("fixture doc list failure")
"""


# -- the sandbox root ----------------------------------------------------------------


def _clean_base_env() -> dict[str, str]:
    """os.environ minus the live wake context: its variables, and any git-guard shim directory on PATH.

    The sandbox wake puts its own shim first on PATH; a live install's shim inherited behind it would
    route the sandbox's git calls through a second guard.
    """
    env = {k: v for k, v in os.environ.items() if not any(k == p or k.startswith(p) for p in _LEAK_PREFIXES)}
    entries = env.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(e for e in entries if e and not e.rstrip("/").endswith("/wake/git-guard"))
    return env


def _git(repo: pathlib.Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return done.stdout


def _init_dev_tree(repo: pathlib.Path, fixture: str) -> None:
    """A git dev tree holding a copy of *fixture*, with the RC branch cut from ai_main."""
    shutil.copytree(_FIXTURES / fixture, repo)
    subprocess.run(["git", "init", "--initial-branch=ai_main", str(repo)], capture_output=True, check=True)
    _git(repo, "config", "--local", "user.email", "test@pgai.local")
    _git(repo, "config", "--local", "user.name", "PGAI Test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "Initial commit")
    _git(repo, "branch", _RC_BRANCH)


def _write_task(tasks_dir: pathlib.Path, task_id: str, role: str, inputs: str | None = None) -> None:
    """A task folder; *inputs*, when given, is its ## Inputs body, with a ## Required Output after it."""
    folder = tasks_dir / task_id
    folder.mkdir(parents=True)
    named = "" if inputs is None else f"## Inputs\n{inputs}\n\n## Required Output\nThe change.\n\n"
    (folder / "README.md").write_text(
        f"# Task: {task_id}\n\n## Task ID\n{task_id}\n\n## Role\n{role}\n\n"
        f"## Workflow Type\nrelease\n\n## Source Branch\n{_RC_BRANCH}\n\n{named}## Release Version\nv0.1.0\n",
        encoding="utf-8",
    )
    (folder / "status.md").write_text(
        f"# Status\n\n## Task\n{task_id}\n\n## State\nBACKLOG\n\n## Blockers\nnone\n",
        encoding="utf-8",
    )


def _add_project(
    root: pathlib.Path,
    tmp_path: pathlib.Path,
    name: str,
    *,
    fixture: str = "pybash",
    codegraph_cfg: str = "",
    tasks: dict[str, str],
    inputs: dict[str, str] | None = None,
) -> pathlib.Path:
    """Register release-workflow project *name* with its own dev tree; *tasks* maps a task id to its role.

    *inputs* maps a task id to the ## Inputs body its README carries; a task it does not name has none.
    """
    repo = tmp_path / f"dev_tree_{name}"
    _init_dev_tree(repo, fixture)
    proj = root / "projects" / name
    proj.mkdir(parents=True)
    (proj / "project.cfg").write_text(
        f"[project]\nproject_name = {name}\ndev_tree_path = {repo}\nworkflow_type = release\n"
        "branch_prefix = ai_\npush_to_remote = false\n\n"
        "[versioning]\nmax_patch = 99\nmax_minor = 9\nmax_major = 0\n" + codegraph_cfg,
        encoding="utf-8",
    )
    (proj / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nv0.1.0\n\n## RC Opened At\n2026-01-01T00:00:00Z\n\n"
        "## RC Opened By Task\nCM-20260101-001-open-rc-0-1-0\n\n## Last Released\nnone\n",
        encoding="utf-8",
    )
    for sub in ("requirements", "bugs"):
        (proj / sub).mkdir()
    queues = proj / "tasks" / "queues"
    queues.mkdir(parents=True)
    lines: dict[str, list[str]] = {agent: [] for agent in ("pm", "po", "coder", "writer", "tester", "cm")}
    for task_id, role in tasks.items():
        _write_task(proj / "tasks", task_id, role, (inputs or {}).get(task_id))
        lines[role.lower()].append(f"- [ ] {task_id} — code-graph dispatch probe\n")
    for agent, entries in lines.items():
        (queues / f"{agent}_backlog.md").write_text(f"# {agent.upper()} Backlog\n\n" + "".join(entries), "utf-8")
    for cache in ("bug", "priority"):
        (queues / f"{cache}_backlog.md").write_text(f"# {cache} backlog\n\n", encoding="utf-8")
    with (root / "projects.cfg").open("a", encoding="utf-8") as handle:
        handle.write(f"[project:{name}]\npriority={len(list((root / 'projects').iterdir()))}\nenabled=true\n\n")
    return repo


def _build_root(
    tmp_path: pathlib.Path,
    *,
    box_seconds: int = 60,
    build_patch: str = "",
    map_patch: str = "",
    pack_patch: str = "",
    doc_list_patch: str = "",
) -> pathlib.Path:
    """A full kanban root (no projects yet); the patches end its builder.py, repomap.py, pack.py and doc_list.py."""
    root = tmp_path / "kanban_root"
    root.mkdir()
    (root / "kanban.cfg").write_text(
        f"[paths]\ntmp_root = {tmp_path / 'scratch'}\ntmp_subdir = pgai_kanban_tmp\n\n"
        "[chain]\npm_mode = automatic\n\n[wake]\nmax_tasks_per_wake = 5\n\n"
        f"[codegraph]\ndispatch_build_seconds = {box_seconds}\n",
        encoding="utf-8",
    )
    (root / "projects.cfg").write_text("", encoding="utf-8")
    # A task a dispatch leaves BLOCKED nudges a background OVERWATCH sweep, whose block triage holds a
    # repair HALT on the project while it works and would skip the test's next wake. HALT_OVERWATCH stops
    # that sweep at its pre-flight and leaves every other agent's wake as it is.
    (root / "HALT_OVERWATCH").write_text("", encoding="utf-8")
    (root / "logs").mkdir()
    (root / "locks").mkdir()
    for tree in ("scripts", "pgai_agent_kanban", "workflows", "pm-agent", "config"):
        shutil.copytree(_TEAM_DIR / tree, root / tree, ignore=shutil.ignore_patterns("__pycache__"))
    patches = (
        ("builder.py", build_patch),
        ("repomap.py", map_patch),
        ("pack.py", pack_patch),
        ("doc_list.py", doc_list_patch),
    )
    for module, patch in patches:
        if patch:
            with (root / "pgai_agent_kanban" / "codegraph" / module).open("a", encoding="utf-8") as handle:
                handle.write(patch)
    return root


# -- running a dispatch -----------------------------------------------------------------


class _Wake:
    """Runs real wakes against one root with one stub, and reads back what each dispatch saw."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path) -> None:
        self.root = root
        self.control = tmp_path / "stub-control"
        install_claude_provider_stub(tmp_path / "stub-bin", self.control)
        self.env = _clean_base_env()
        self.env["PATH"] = f"{tmp_path / 'stub-bin'}{os.pathsep}{self.env.get('PATH', '')}"
        self.env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
        self.env["HOME"] = str(tmp_path)
        self.env["MAX_TASK_SECONDS"] = "60"
        self.env["KILL_GRACE_SECONDS"] = "5"
        self.env["PAUSE_BETWEEN_TASKS"] = "0"
        self.env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)

    def run(self, agent: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.root / _WAKE_CLAUDE_REL), f"--agent={agent}"],
            cwd=str(self.root),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=_WAKE_TIMEOUT_SECONDS,
        )

    def prompts(self) -> list[str]:
        """The prompt of every dispatch the stub received, in call order: the
        prompt files its hand-over named, joined (or its -p text, key off)."""
        return [call_prompt(self.control, n) for n in range(1, call_count(self.control) + 1)]

    def log_lines(self, task_id: str) -> list[str]:
        """Every wake log line naming *task_id*'s code-graph build."""
        return self._lines(lambda line: f"task {task_id}: codegraph: " in line and " root=" in line)

    def map_log_lines(self, task_id: str) -> list[str]:
        """Every wake log line naming *task_id*'s repo map."""
        return self._lines(lambda line: f"task {task_id}: repo map: " in line)

    def pack_log_lines(self, task_id: str) -> list[str]:
        """Every wake log line naming *task_id*'s context pack."""
        return self._lines(lambda line: f"task {task_id}: context pack: " in line)

    def doc_list_log_lines(self, task_id: str) -> list[str]:
        """Every wake log line naming *task_id*'s doc list."""
        return self._lines(lambda line: f"task {task_id}: doc list: " in line)

    def _lines(self, wanted) -> list[str]:
        logs = [p for p in (self.root / "logs").rglob("*.log") if p.is_file()]
        lines = []
        for path in logs:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if wanted(line):
                    lines.append(line)
        return lines


def _scratch_and_heading(prompt: str) -> tuple[int, int | None]:
    """The index of the Scratch line, and of the repo-map heading above it (None when there is none)."""
    lines = prompt.split("\n")
    scratch = next(i for i, line in enumerate(lines) if line.startswith("Scratch/diagnostic output goes under"))
    heading = next((i for i in range(scratch) if lines[i].startswith(_MAP_HEADING_START)), None)
    return scratch, heading


def _graph_block(prompt: str) -> tuple[int, list[str]]:
    """The graph lines just above the Scratch line (or the repo map), and the index of the line before them."""
    lines = prompt.split("\n")
    scratch, heading = _scratch_and_heading(prompt)
    end = scratch if heading is None else heading
    start = end
    while start > 0 and lines[start - 1].startswith(_GRAPH_LINE_STARTS):
        start -= 1
    return start - 1, lines[start:end]


def _map_block(prompt: str) -> list[str]:
    """The repo-map lines, heading first, between the graph paragraph and the Scratch line; empty when none."""
    scratch, heading = _scratch_and_heading(prompt)
    return [] if heading is None else prompt.split("\n")[heading:scratch]


def _assert_map_after_paragraph(prompt: str, budget: int) -> list[str]:
    """The map directly after the graph paragraph's Rule line, within *budget*, ending with its coverage line."""
    lines = prompt.split("\n")
    _, heading = _scratch_and_heading(prompt)
    assert heading is not None, f"no repo map in the prompt:\n{prompt}"
    assert lines[heading - 1].startswith("Rule: ask the graph first"), "the map follows the graph paragraph"
    block = _map_block(prompt)
    assert block[0] == f"Repo map: the most-referenced definitions by rank, grouped by file, at most {budget} lines."
    assert 2 <= len(block) <= budget, f"{len(block)} map lines under a budget of {budget}:\n{prompt}"
    assert block[-1] == _PYBASH_COVERAGE, block
    return block


def _assert_no_query_charged(root: pathlib.Path, project: str, task_id: str) -> None:
    queries = root / "projects" / project / "tasks" / task_id / "artifacts" / "codegraph_queries.json"
    assert not queries.exists(), f"the wake charged a code-graph query: {queries.read_text(encoding='utf-8')}"


def _assert_beside_working_dir_line(prompt: str) -> None:
    before, block = _graph_block(prompt)
    assert block, f"no graph text above the Scratch line:\n{prompt}"
    lines = prompt.split("\n")
    if lines[before].startswith(_LEVEL_LINE.split("{level}")[0]):
        before -= 1  # a TESTER's integration test level line sits between the two
    assert lines[before].startswith(_WORKING_DIR_START), prompt


def _assert_level_line(prompt: str, role: str, level: str) -> None:
    """A TESTER prompt carries the level line directly after its working-directory line; no other role's does."""
    lines = prompt.split("\n")
    line = _LEVEL_LINE.format(level=level)
    if role == "TESTER":
        working_dir = next(i for i, text in enumerate(lines) if text.startswith(_WORKING_DIR_START))
        assert lines[working_dir + 1] == line, prompt
        assert lines.count(line) == 1, prompt
    else:
        assert "Integration test level for this release:" not in prompt, prompt


def _worktree_in(prompt: str) -> str:
    match = re.search(r"the isolated git worktree at (\S+) ", prompt)
    assert match, prompt
    return match.group(1)


def _assert_one_log_line(wake: _Wake, task_id: str, root: str, state: str) -> float:
    """Exactly one codegraph line for *task_id*, naming *root* and a state starting with *state*; its seconds."""
    lines = wake.log_lines(task_id)
    assert len(lines) == 1, f"expected one codegraph log line for {task_id}, got {lines}"
    match = _LOG_LINE_RE.search(lines[0])
    assert match, lines[0]
    assert match.group("state").startswith(state), lines[0]
    assert match.group("root") == root, lines[0]
    return float(match.group("seconds"))


def _assert_full_paragraph(prompt: str, project: str, root: str, kanban: pathlib.Path) -> None:
    _, block = _graph_block(prompt)
    assert len(block) == 5, f"expected the five-line graph paragraph:\n{prompt}"
    assert block[0].startswith("Code graph: available — "), block
    assert block[1] == f"Root: {root}", block
    assert block[2].startswith(f"Verb: {kanban / 'scripts' / 'code-graph.sh'} --project {project} --root {root} ")
    assert block[3] == _PYBASH_COVERAGE, block
    assert block[4].startswith("Rule: ask the graph first"), block


def _assert_one_sentence(prompt: str, reason_start: str) -> str:
    _, block = _graph_block(prompt)
    assert len(block) == 1, f"expected one sentence beside the working-directory line:\n{prompt}"
    assert block[0].startswith(f"Code graph: unavailable ({reason_start}"), block
    assert block[0].endswith(_SENTENCE_END), block
    assert "code-graph.sh" not in prompt and "--root" not in prompt, prompt
    return block[0]


def _requeue(root: pathlib.Path, project: str, task_id: str) -> None:
    """Put a dispatched task back in BACKLOG so the same dispatch can be built again."""
    folder = root / "projects" / project / "tasks" / task_id
    (folder / "status.md").write_text(
        f"# Status\n\n## Task\n{task_id}\n\n## State\nBACKLOG\n\n## Blockers\nnone\n", encoding="utf-8"
    )
    queue = root / "projects" / project / "tasks" / "queues" / f"{task_id.split('-')[0].lower()}_backlog.md"
    queue.write_text(queue.read_text(encoding="utf-8").replace(f"[x] {task_id}", f"[ ] {task_id}"), "utf-8")


def _stage_without_graph(root: pathlib.Path) -> None:
    """Replace the root's code-graph stage with one that adds nothing: the prompt the dispatch built before it."""
    (root / "scripts" / "lib" / "wake_driver_codegraph.sh").write_text(
        "#!/usr/bin/env bash\nwd_codegraph_paragraph() { return 0; }\n", encoding="utf-8"
    )


def _stage_without_map(root: pathlib.Path) -> None:
    """Redefine the root's repo-map step to add nothing: the prompt the stage built before it had one."""
    with (root / "scripts" / "lib" / "wake_driver_codegraph.sh").open("a", encoding="utf-8") as handle:
        handle.write("\n_wd_codegraph_repo_map() { return 0; }\n")


def _run_until(wake: _Wake, agent: str, calls: int) -> None:
    """Wake *agent* until the stub has received *calls* dispatches in all (at most *calls* wakes)."""
    for _ in range(calls):
        if call_count(wake.control) >= calls:
            break
        result = wake.run(agent)
    assert call_count(wake.control) == calls, f"expected {calls} dispatches.\n{result.stdout}\n{result.stderr}"


# -- the tests -----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _needs_git() -> None:
    require_binary("git", label="wake-driver-codegraph-dispatch")


# Runs on every release candidate (not in the slow tier): the code-graph stage wired into a
# real dispatch for every role. The slow-tier tests below stay covered at function level by
# tests/unit/test_wake_driver_codegraph.py.
def test_coder_writer_tester_and_pm_prompts_carry_the_paragraph_and_cm_is_unchanged(tmp_path):
    root = _build_root(tmp_path)
    tasks = {
        "CODER-20260101-001-graph-probe": "CODER",
        "WRITER-20260101-002-graph-probe": "WRITER",
        "TESTER-20260101-003-graph-probe": "TESTER",
        "PM-20260101-004-graph-probe": "PM",
        "CM-20260101-005-graph-probe": "CM",
    }
    level_cfg = "\n[testing]\nintegration_tests = full\n"
    repo = _add_project(root, tmp_path, "graphok", codegraph_cfg=level_cfg, tasks=tasks)
    wake = _Wake(tmp_path, root)

    for n, (task_id, role) in enumerate(tasks.items(), start=1):
        result = wake.run(role.lower())
        assert call_count(wake.control) == n, f"{task_id} was not dispatched.\n{result.stdout}\n{result.stderr}"
        prompt = wake.prompts()[-1]
        assert call_env(wake.control, n).get("PGAI_INTEGRATION_TESTS") == "full", task_id
        _assert_level_line(prompt, role, "full")
        if role in ("CODER", "WRITER", "TESTER"):
            worktree = _worktree_in(prompt)
            _assert_beside_working_dir_line(prompt)
            _assert_full_paragraph(prompt, "graphok", worktree, root)
            _assert_one_log_line(wake, task_id, worktree, "available")
            assert _map_block(prompt) == [] and wake.map_log_lines(task_id) == []
        elif role == "PM":
            _assert_full_paragraph(prompt, "graphok", str(repo), root)
            _assert_one_log_line(wake, task_id, str(repo), "available")
            block = _assert_map_after_paragraph(prompt, _MAP_DEFAULT_BUDGET)
            map_lines = wake.map_log_lines(task_id)
            added = f"repo map: added {len(block)} of {_MAP_DEFAULT_BUDGET} lines (budget from default) root={repo}"
            assert len(map_lines) == 1 and map_lines[0].endswith(added), map_lines
            _assert_no_query_charged(root, "graphok", task_id)
        else:
            assert "Code graph:" not in prompt, prompt
            assert wake.log_lines(task_id) == []

    roots_dir = root / "projects" / "graphok" / "codegraph" / "roots"
    assert roots_dir.is_dir() and any(roots_dir.iterdir()), f"no root cache under {roots_dir}"
    assert _git(repo, "status", "--porcelain=v1", "--untracked-files=all") == ""

    # The CM prompt is the one the same dispatch builds with no code-graph stage at all.
    cm_task = "CM-20260101-005-graph-probe"
    _requeue(root, "graphok", cm_task)
    _stage_without_graph(root)
    wake.run("cm")
    assert call_count(wake.control) == len(tasks) + 1
    assert wake.prompts()[-1] == wake.prompts()[len(tasks) - 1]


@pytest.mark.slow
def test_disabled_and_uncovered_projects_get_one_sentence_and_nothing_else_changes(tmp_path):
    root = _build_root(tmp_path)
    off_task, haskell_task = "CODER-20260101-011-graph-off", "CODER-20260101-012-graph-haskell"
    _add_project(root, tmp_path, "graphoff", codegraph_cfg="\n[codegraph]\nenabled = false\n", tasks={off_task: "CODER"})
    _add_project(root, tmp_path, "graphhaskell", fixture="main_uncovered", tasks={haskell_task: "CODER"})
    wake = _Wake(tmp_path, root)

    wake.run("coder")
    assert call_count(wake.control) == 2, "both tasks should be dispatched in one wake"
    with_graph = dict(zip((off_task, haskell_task), wake.prompts(), strict=True))
    sentences = {
        off_task: _assert_one_sentence(with_graph[off_task], "[codegraph] enabled = false in "),
        haskell_task: _assert_one_sentence(with_graph[haskell_task], "the main language, haskell "),
    }
    for task_id, prompt in with_graph.items():
        _assert_beside_working_dir_line(prompt)
        _assert_one_log_line(wake, task_id, _worktree_in(prompt), "unavailable (")

    # Built again with no code-graph stage, each prompt differs only by its one sentence.
    _requeue(root, "graphoff", off_task)
    _requeue(root, "graphhaskell", haskell_task)
    _stage_without_graph(root)
    wake.run("coder")
    assert call_count(wake.control) == 4
    without_graph = dict(zip((off_task, haskell_task), wake.prompts()[2:], strict=True))
    for task_id, prompt in with_graph.items():
        assert prompt.replace("\n" + sentences[task_id] + "\n", "\n", 1) == without_graph[task_id]


# Runs on every release candidate (not in the slow tier): the build time box.
def test_a_build_past_the_time_box_is_unavailable_and_the_agent_still_runs(tmp_path):
    root = _build_root(tmp_path, box_seconds=1, build_patch=_SLEEPING_BUILD)
    task_id = "CODER-20260101-021-graph-slow"
    _add_project(root, tmp_path, "graphslow", tasks={task_id: "CODER"})
    wake = _Wake(tmp_path, root)

    wake.run("coder")
    assert call_count(wake.control) == 1, "the provider was not invoked after the build was stopped"
    assert call_env(wake.control, 1).get("PGAI_INTEGRATION_TESTS") == "standard"
    prompt = wake.prompts()[0]
    _assert_one_sentence(prompt, "build exceeded 1 s)")
    seconds = _assert_one_log_line(wake, task_id, _worktree_in(prompt), "unavailable (build exceeded 1 s)")
    assert seconds < 1 + _BOX_MARGIN_SECONDS, f"the build was not stopped at the box: {seconds}s"


@pytest.mark.slow
def test_a_failing_build_is_unavailable_with_the_reason_and_the_agent_still_runs(tmp_path):
    root = _build_root(tmp_path, build_patch=_FAILING_BUILD)
    task_id = "CODER-20260101-031-graph-fails"
    _add_project(root, tmp_path, "graphfail", tasks={task_id: "CODER"})
    wake = _Wake(tmp_path, root)

    wake.run("coder")
    assert call_count(wake.control) == 1, "the provider was not invoked after the build failed"
    prompt = wake.prompts()[0]
    _assert_one_sentence(prompt, "the build failed with exit status 1: RuntimeError: fixture build failure")
    _assert_one_log_line(wake, task_id, _worktree_in(prompt), "unavailable (the build failed with exit status 1: ")


_TARGETED = "bash team/scripts/run-unit-tests.sh --files {tests_for_changes} {files}"
_TARGETED_LINE = "Targeted test command for this task, with {tests_for_changes} "


def _targeted_log_lines(wake: _Wake, task_id: str) -> list[str]:
    lines = []
    for path in (p for p in (wake.root / "logs").rglob("*.log") if p.is_file()):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if f"task {task_id}: targeted tests: " in line:
                lines.append(line)
    return lines


@pytest.mark.slow
def test_the_placeholder_resolves_for_coder_and_writer_dispatches_and_no_query_is_charged(tmp_path):
    root = _build_root(tmp_path)
    coder, writer, tester = (
        "CODER-20260101-041-targeted-resumed",
        "WRITER-20260101-042-targeted-fresh",
        "TESTER-20260101-043-targeted-none",
    )
    repo = _add_project(
        root,
        tmp_path,
        "graphtests",
        codegraph_cfg=f"\n[testing]\ntargeted_test_command = {_TARGETED}\n",
        tasks={coder: "CODER", writer: "WRITER", tester: "TESTER"},
    )
    # The coder task resumes on a feature branch an earlier dispatch left, holding a change to a covered file.
    _git(repo, "branch", f"ai_feature/{coder}", _RC_BRANCH)
    _git(repo, "checkout", "-q", f"ai_feature/{coder}")
    geometry = repo / "shapes" / "geometry.py"
    geometry.write_text(geometry.read_text(encoding="utf-8").replace("width * height", "height * width"), "utf-8")
    _git(repo, "commit", "-qam", "earlier dispatch: swap the area factors")
    _git(repo, "checkout", "-q", "ai_main")
    tasks_dir = root / "projects" / "graphtests" / "tasks"
    status = tasks_dir / coder / "status.md"
    status.write_text(status.read_text(encoding="utf-8") + "\n## Resume Mode\nbranch\n", encoding="utf-8")
    wake = _Wake(tmp_path, root)

    for n, agent in enumerate(("coder", "writer", "tester"), start=1):
        result = wake.run(agent)
        assert call_count(wake.control) == n, f"{agent} was not dispatched.\n{result.stdout}\n{result.stderr}"
    coder_prompt, writer_prompt, tester_prompt = wake.prompts()

    for task_id, prompt, how in (
        (coder, coder_prompt, "resolved to the 1 test file covering its changes: "),
        (writer, writer_prompt, "removed (no changes): "),
    ):
        lines = prompt.split("\n")
        at = next(i for i, line in enumerate(lines) if line.startswith(_TARGETED_LINE))
        assert lines[at - 1].startswith("Rule: ask the graph first"), "the line follows the graph paragraph"
        assert lines[at + 1].startswith("Scratch/diagnostic output goes under"), prompt
        expected = _TARGETED.replace(
            "{tests_for_changes}", "tests/test_geometry.py" if task_id == coder else ""
        ).replace("  ", " ")
        assert lines[at] == f"{_TARGETED_LINE}{how}{expected}", lines[at]
        _assert_one_log_line(wake, task_id, _worktree_in(prompt), "available")
        targeted = _targeted_log_lines(wake, task_id)
        assert len(targeted) == 1, targeted
        case = "resolved {tests_for_changes} to 1" if task_id == coder else "removed {tests_for_changes}: no changes"
        assert f"targeted tests: {case}" in targeted[0], targeted[0]
        queries = tasks_dir / task_id / "artifacts" / "codegraph_queries.json"
        if queries.exists():
            counts = json.loads(queries.read_text(encoding="utf-8")).get("by_subcommand", {})
            assert counts.get("impact", 0) == 0, f"the wake charged an impact query: {counts}"

    assert _TARGETED_LINE not in tester_prompt
    assert _targeted_log_lines(wake, tester) == []


# -- the pm repo map ------------------------------------------------------------------


@pytest.mark.slow
def test_worktree_role_and_cm_prompts_are_byte_identical_without_the_repo_map_step(tmp_path):
    root = _build_root(tmp_path)
    tasks = {
        "CODER-20260101-051-map-none": "CODER",
        "WRITER-20260101-052-map-none": "WRITER",
        "TESTER-20260101-053-map-none": "TESTER",
        "CM-20260101-054-map-none": "CM",
    }
    _add_project(root, tmp_path, "mapnone", tasks=tasks)
    wake = _Wake(tmp_path, root)
    for n, role in enumerate(tasks.values(), start=1):
        _run_until(wake, role.lower(), n)
    with_step = wake.prompts()
    for task_id in tasks:
        assert wake.map_log_lines(task_id) == [], task_id

    for task_id in tasks:
        _requeue(root, "mapnone", task_id)
    _stage_without_map(root)
    for n, role in enumerate(tasks.values(), start=len(tasks) + 1):
        _run_until(wake, role.lower(), n)
    assert wake.prompts()[len(tasks) :] == with_step


def _prompt_for(prompts: list[str], task_id: str) -> str:
    return next(prompt for prompt in prompts if f"The task ID is {task_id}." in prompt)


@pytest.mark.slow
def test_pm_maps_keep_to_the_budget_and_unavailable_or_off_projects_get_none(tmp_path):
    root = _build_root(tmp_path)
    small, off, zero = "PM-20260101-061-map-small", "PM-20260101-062-map-graph-off", "PM-20260101-063-map-zero"
    projects = {small: "mapsmall", off: "mapgraphoff", zero: "mapzero"}
    small_repo = _add_project(
        root, tmp_path, "mapsmall", codegraph_cfg="\n[codegraph]\nmap_budget_lines = 6\n", tasks={small: "PM"}
    )
    _add_project(root, tmp_path, "mapgraphoff", codegraph_cfg="\n[codegraph]\nenabled = false\n", tasks={off: "PM"})
    _add_project(
        root, tmp_path, "mapzero", codegraph_cfg="\n[codegraph]\nmap_budget_lines = 0\n", tasks={zero: "PM"}
    )
    wake = _Wake(tmp_path, root)
    _run_until(wake, "pm", 3)
    by_task = {task_id: _prompt_for(wake.prompts(), task_id) for task_id in projects}

    block = _assert_map_after_paragraph(by_task[small], 6)
    assert len(block) == 6, block
    _assert_full_paragraph(by_task[small], "mapsmall", str(small_repo), root)
    assert len(wake.map_log_lines(small)) == 1 and "repo map: added 6 of 6 lines" in wake.map_log_lines(small)[0]

    _assert_one_sentence(by_task[off], "[codegraph] enabled = false in ")
    assert _map_block(by_task[off]) == [] and wake.map_log_lines(off) == []

    _, paragraph = _graph_block(by_task[zero])
    assert len(paragraph) == 5 and _map_block(by_task[zero]) == [], by_task[zero]
    zero_lines = wake.map_log_lines(zero)
    assert len(zero_lines) == 1 and "repo map: off (map_budget_lines = 0 in " in zero_lines[0], zero_lines
    for task_id, project in projects.items():
        _assert_no_query_charged(root, project, task_id)

    # Without the repo-map step, the unavailable and the off prompts are the same bytes.
    _requeue(root, "mapgraphoff", off)
    _requeue(root, "mapzero", zero)
    _stage_without_map(root)
    _run_until(wake, "pm", 5)
    again = {task_id: _prompt_for(wake.prompts()[3:], task_id) for task_id in (off, zero)}
    assert again == {off: by_task[off], zero: by_task[zero]}


@pytest.mark.slow
def test_a_failing_map_leaves_the_pm_paragraph_alone_and_logs_one_line(tmp_path):
    root = _build_root(tmp_path, map_patch=_FAILING_MAP)
    task_id = "PM-20260101-071-map-fails"
    repo = _add_project(root, tmp_path, "mapfails", tasks={task_id: "PM"})
    wake = _Wake(tmp_path, root)

    _run_until(wake, "pm", 1)
    prompt = wake.prompts()[0]
    _assert_full_paragraph(prompt, "mapfails", str(repo), root)
    assert _map_block(prompt) == [], prompt
    assert len(wake.map_log_lines(task_id)) == 1, wake.map_log_lines(task_id)
    assert wake.map_log_lines(task_id)[0].endswith(
        f"task {task_id}: repo map: not added (the map could not be produced: fixture map failure) root={repo}"
    ), wake.map_log_lines(task_id)
    _assert_no_query_charged(root, "mapfails", task_id)

    _requeue(root, "mapfails", task_id)
    _stage_without_map(root)
    _run_until(wake, "pm", 2)
    assert wake.prompts()[1] == prompt


# -- the coder context pack ---------------------------------------------------------

_PACK_HEADING_START = "Context pack: "
_PACK_DEFAULT_BUDGET = 150
_TWO_FILES = "- shapes/geometry.py (edit)\n- lib/common.sh (read)"


def _requirement(root: pathlib.Path, project: str) -> pathlib.Path:
    """The requirements file a materialized README's ## Inputs starts with: outside every task worktree."""
    return root / "projects" / project / "requirements" / "v0.1.0-demo.md"


def _ticket_inputs(root: pathlib.Path, project: str, named: str) -> str:
    """An ## Inputs body as the materializer writes one: the requirements path first, then *named*."""
    return f"- {_requirement(root, project)}\n{named}".rstrip("\n")


def _write_requirement(root: pathlib.Path, project: str) -> None:
    """Create the requirements file once *project* is registered, so the path the README names exists."""
    _requirement(root, project).write_text("# v0.1.0-demo\n", encoding="utf-8")


def _pack_block(prompt: str) -> list[str]:
    """The context-pack lines, heading first, up to the Scratch line; empty when there are none."""
    lines = prompt.split("\n")
    scratch, _ = _scratch_and_heading(prompt)
    heading = next((i for i in range(scratch) if lines[i].startswith(_PACK_HEADING_START)), None)
    return [] if heading is None else lines[heading:scratch]


def _assert_pack_after_paragraph(prompt: str, budget: int) -> list[str]:
    """The pack directly after the graph paragraph's Rule line, within *budget*, ending with its coverage line."""
    lines = prompt.split("\n")
    block = _pack_block(prompt)
    assert block, f"no context pack in the prompt:\n{prompt}"
    at = lines.index(block[0])
    assert lines[at - 1].startswith("Rule: ask the graph first"), "the pack follows the graph paragraph"
    assert block[0] == (
        "Context pack: the definitions this ticket names, with their callers, callees and tests, "
        f"at most {budget} lines."
    )
    assert 2 <= len(block) <= budget, f"{len(block)} pack lines under a budget of {budget}:\n{prompt}"
    assert block[-1] == _PYBASH_COVERAGE, block
    return block


def _entry_files(block: list[str]) -> set[str]:
    """The files the pack's entry header lines name (``kind name file:line ...``)."""
    headers = (line.split(" ") for line in block[1:-1] if not line.startswith(" "))
    return {fields[2].rsplit(":", 1)[0] for fields in headers if len(fields) >= 3}


def _stage_without_pack(root: pathlib.Path) -> None:
    """Redefine the root's context-pack step to add nothing: the prompt the stage built before it had one."""
    with (root / "scripts" / "lib" / "wake_driver_codegraph.sh").open("a", encoding="utf-8") as handle:
        handle.write("\n_wd_codegraph_context_pack() { return 0; }\n")


@pytest.mark.slow
def test_a_coder_ticket_naming_two_files_carries_their_pack_and_other_roles_carry_none(tmp_path):
    root = _build_root(tmp_path)
    coder, bare, writer, tester, pm = (
        "CODER-20260101-081-pack-two-files",
        "CODER-20260101-082-pack-requirement-only",
        "WRITER-20260101-083-pack-none",
        "TESTER-20260101-084-pack-none",
        "PM-20260101-085-pack-none",
    )
    roles = {coder: "CODER", bare: "CODER", writer: "WRITER", tester: "TESTER", pm: "PM"}
    two_files = _ticket_inputs(root, "packok", _TWO_FILES)
    inputs = {task_id: two_files for task_id in roles}
    inputs[bare] = _ticket_inputs(root, "packok", "")
    _add_project(root, tmp_path, "packok", tasks=roles, inputs=inputs)
    _write_requirement(root, "packok")
    wake = _Wake(tmp_path, root)
    # One coder wake dispatches both CODER tickets; each other role has one.
    for agent, calls in (("coder", 2), ("writer", 3), ("tester", 4), ("pm", 5)):
        _run_until(wake, agent, calls)
    by_task = {task_id: _prompt_for(wake.prompts(), task_id) for task_id in roles}

    block = _assert_pack_after_paragraph(by_task[coder], _PACK_DEFAULT_BUDGET)
    assert _entry_files(block) == {"shapes/geometry.py", "lib/common.sh"}, block
    worktree = _worktree_in(by_task[coder])
    added = (
        f"context pack: added {len(block)} of {_PACK_DEFAULT_BUDGET} lines for 2 files and 0 symbols "
        f"(budget from default) root={worktree}"
    )
    assert len(wake.pack_log_lines(coder)) == 1 and wake.pack_log_lines(coder)[0].endswith(added), wake.pack_log_lines(
        coder
    )
    _assert_one_log_line(wake, coder, worktree, "available")

    assert _pack_block(by_task[bare]) == [], by_task[bare]
    _assert_full_paragraph(by_task[bare], "packok", _worktree_in(by_task[bare]), root)
    bare_lines = wake.pack_log_lines(bare)
    assert len(bare_lines) == 1 and "context pack: not added (the ticket names no file under the root" in bare_lines[0]

    for task_id in (writer, tester, pm):
        assert _PACK_HEADING_START not in by_task[task_id], by_task[task_id]
        assert wake.pack_log_lines(task_id) == [], task_id
    for task_id in roles:
        _assert_no_query_charged(root, "packok", task_id)


@pytest.mark.slow
def test_unavailable_and_zero_budget_projects_carry_no_pack_and_a_small_budget_holds(tmp_path):
    root = _build_root(tmp_path)
    off, zero, small = (
        "CODER-20260101-091-pack-graph-off",
        "CODER-20260101-092-pack-zero",
        "CODER-20260101-093-pack-small",
    )
    projects = {off: "packgraphoff", zero: "packzero", small: "packsmall"}
    settings = {off: "enabled = false", zero: "pack_budget_lines = 0", small: "pack_budget_lines = 8"}
    for task_id, project in projects.items():
        _add_project(
            root,
            tmp_path,
            project,
            codegraph_cfg=f"\n[codegraph]\n{settings[task_id]}\n",
            tasks={task_id: "CODER"},
            inputs={task_id: _ticket_inputs(root, project, _TWO_FILES)},
        )
        _write_requirement(root, project)
    wake = _Wake(tmp_path, root)
    _run_until(wake, "coder", 3)
    by_task = {task_id: _prompt_for(wake.prompts(), task_id) for task_id in projects}

    _assert_one_sentence(by_task[off], "[codegraph] enabled = false in ")
    assert _pack_block(by_task[off]) == [] and wake.pack_log_lines(off) == []
    assert _pack_block(by_task[zero]) == [], by_task[zero]
    zero_lines = wake.pack_log_lines(zero)
    assert len(zero_lines) == 1 and "context pack: off (pack_budget_lines = 0 in " in zero_lines[0], zero_lines
    block = _assert_pack_after_paragraph(by_task[small], 8)
    assert len(wake.pack_log_lines(small)) == 1 and " of 8 lines " in wake.pack_log_lines(small)[0]
    assert len(block) <= 8
    for task_id, project in projects.items():
        _assert_no_query_charged(root, project, task_id)

    # Without the pack step, the unavailable and the off prompts are the same bytes.
    _requeue(root, "packgraphoff", off)
    _requeue(root, "packzero", zero)
    _stage_without_pack(root)
    _run_until(wake, "coder", 5)
    again = {task_id: _prompt_for(wake.prompts()[3:], task_id) for task_id in (off, zero)}
    assert again == {off: by_task[off], zero: by_task[zero]}


@pytest.mark.slow
def test_a_failing_pack_leaves_the_coder_prompt_as_the_graph_text_and_logs_one_line(tmp_path):
    root = _build_root(tmp_path, pack_patch=_FAILING_PACK)
    task_id = "CODER-20260101-101-pack-fails"
    _add_project(
        root,
        tmp_path,
        "packfails",
        tasks={task_id: "CODER"},
        inputs={task_id: _ticket_inputs(root, "packfails", _TWO_FILES)},
    )
    _write_requirement(root, "packfails")
    wake = _Wake(tmp_path, root)

    _run_until(wake, "coder", 1)
    prompt = wake.prompts()[0]
    worktree = _worktree_in(prompt)
    _assert_full_paragraph(prompt, "packfails", worktree, root)
    assert _pack_block(prompt) == [], prompt
    lines = wake.pack_log_lines(task_id)
    assert len(lines) == 1 and lines[0].endswith(
        f"task {task_id}: context pack: not added (the pack could not be produced: fixture pack failure) "
        f"root={worktree}"
    ), lines
    _assert_no_query_charged(root, "packfails", task_id)

    _requeue(root, "packfails", task_id)
    _stage_without_pack(root)
    _run_until(wake, "coder", 2)
    assert wake.prompts()[1].replace(_worktree_in(wake.prompts()[1]), worktree) == prompt


# -- the writer and tester doc list ---------------------------------------------------

_DOC_LIST_HEADING = "Docs that mention this RC's changes:"
_UNRESOLVED_GONE = "unresolved docs/paths.md:3 scripts/gone.sh"
_SEEDED_QUERIES = '{\n  "by_subcommand": {\n    "where": 2\n  }\n}\n'


def _edit(path: pathlib.Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {path}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def _merge_ticket(repo: pathlib.Path, ticket: str, change) -> None:
    """Make *change* on a feature branch cut from the RC, commit it and merge it --no-ff into the RC."""
    branch = f"ai_feature/{ticket}"
    _git(repo, "checkout", "-q", "-b", branch, _RC_BRANCH)
    change()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", ticket)
    _git(repo, "checkout", "-q", _RC_BRANCH)
    _git(repo, "merge", "-q", "--no-ff", "-m", f"Merge {branch} into {_RC_BRANCH}", branch)
    _git(repo, "branch", "-q", "-d", branch)


def _add_docs_project(
    root: pathlib.Path,
    tmp_path: pathlib.Path,
    name: str,
    *,
    rc_change: bool = True,
    codegraph_cfg: str = "",
    tasks: dict[str, str],
    inputs: dict[str, str] | None = None,
) -> pathlib.Path:
    """A pydocs project whose ai_main also holds a second doc naming restock and team/scripts/gone.sh, the RC cut
    there. With *rc_change*, two tickets merged into the RC change restock and delete the script, and ai_main gets a
    commit after the RC opened that changes a function a doc mentions. The dev tree is left on ai_main."""
    repo = _add_project(
        root, tmp_path, name, fixture="pydocs", codegraph_cfg=codegraph_cfg, tasks=tasks, inputs=inputs
    )
    (repo / "docs" / "stocking.md").write_text("# Stocking\n\nCall `restock` to add units.\n", encoding="utf-8")
    (repo / "team" / "scripts").mkdir(parents=True)
    (repo / "team" / "scripts" / "gone.sh").write_text("#!/usr/bin/env bash\necho synced\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a second doc naming restock, and the sync script")
    _git(repo, "branch", "-f", _RC_BRANCH, "ai_main")
    if rc_change:
        stock = repo / "inventory" / "stock.py"
        _merge_ticket(repo, "CODER-20260101-901-restock-once", lambda: _edit(stock, "+ count", "+ count * 1"))
        _merge_ticket(repo, "CODER-20260101-902-retire-sync", lambda: _git(repo, "rm", "-q", "team/scripts/gone.sh"))
        _git(repo, "checkout", "-q", "ai_main")
        _edit(repo / "inventory" / "pricing.py", "def discount", "def discount  ")
        _git(repo, "commit", "-qam", "a main-branch change after the RC opened")
    _git(repo, "checkout", "-q", "ai_main")
    return repo


def _seed_queries(root: pathlib.Path, project: str, task_id: str) -> pathlib.Path:
    """A codegraph_queries.json an earlier session of *task_id* left."""
    queries = root / "projects" / project / "tasks" / task_id / "artifacts" / "codegraph_queries.json"
    queries.parent.mkdir(parents=True, exist_ok=True)
    queries.write_text(_SEEDED_QUERIES, encoding="utf-8")
    return queries


def _doc_list_block(prompt: str) -> tuple[int, list[str]]:
    """The index of the doc-list heading and the lines from it to the Scratch line; (-1, []) when there is none."""
    lines = prompt.split("\n")
    scratch, _ = _scratch_and_heading(prompt)
    heading = next((i for i in range(scratch) if lines[i] == _DOC_LIST_HEADING), None)
    return (-1, []) if heading is None else (heading, lines[heading:scratch])


def _stage_without_doc_list(root: pathlib.Path) -> None:
    """Redefine the root's doc-list step to add nothing: the prompt the stage built before it had one."""
    with (root / "scripts" / "lib" / "wake_driver_codegraph.sh").open("a", encoding="utf-8") as handle:
        handle.write("\n_wd_codegraph_doc_list() { return 0; }\n")


def _assert_stage_free_prompts_match(wake: _Wake, root: pathlib.Path, tasks: dict[str, str]) -> None:
    """Build each of *tasks* (task id to project) again with the doc-list step removed: the same bytes."""
    before = {task_id: _prompt_for(wake.prompts(), task_id) for task_id in tasks}
    start = done = call_count(wake.control)
    for task_id, project in tasks.items():
        _requeue(root, project, task_id)
    _stage_without_doc_list(root)
    for agent in ("writer", "tester"):
        _run_until(wake, agent, done + sum(1 for task_id in tasks if task_id.lower().startswith(agent)))
        done = call_count(wake.control)
    again = {task_id: _prompt_for(wake.prompts()[start:], task_id) for task_id in tasks}
    assert again == before


@pytest.mark.slow
def test_writer_and_tester_prompts_carry_the_rc_doc_list_and_pm_coder_cm_carry_none(tmp_path):
    root = _build_root(tmp_path)
    coder, writer, tester, pm, cm = (
        "CODER-20260101-111-doc-list-pack",
        "WRITER-20260101-112-doc-list",
        "TESTER-20260101-113-doc-list",
        "PM-20260101-114-doc-list-none",
        "CM-20260101-115-doc-list-none",
    )
    roles = {coder: "CODER", writer: "WRITER", tester: "TESTER", pm: "PM", cm: "CM"}
    _add_docs_project(
        root,
        tmp_path,
        "doclist",
        codegraph_cfg=f"\n[testing]\ntargeted_test_command = {_TARGETED}\n",
        tasks=roles,
        inputs={coder: _ticket_inputs(root, "doclist", "- inventory/stock.py (edit: `restock`)")},
    )
    _write_requirement(root, "doclist")
    seeded = {task_id: _seed_queries(root, "doclist", task_id) for task_id in (writer, tester)}
    wake = _Wake(tmp_path, root)
    for agent, calls in (("coder", 1), ("writer", 2), ("tester", 3), ("pm", 4), ("cm", 5)):
        _run_until(wake, agent, calls)
    by_task = {task_id: _prompt_for(wake.prompts(), task_id) for task_id in roles}

    for task_id in (writer, tester):
        prompt = by_task[task_id]
        at, block = _doc_list_block(prompt)
        assert block, f"no doc list in the {task_id} prompt:\n{prompt}"
        lines = prompt.split("\n")
        # WRITER's targeted-test line sits between the graph paragraph and the doc list.
        rule_at = at - 2 if task_id == writer else at - 1
        if task_id == writer:
            assert lines[at - 1].startswith(_TARGETED_LINE), lines[at - 1]
        assert lines[rule_at].startswith("Rule: ask the graph first"), "the doc list follows the graph paragraph"
        assert {"docs/guide.md: 16 restock", "docs/stocking.md: 3 restock", _UNRESOLVED_GONE} <= set(block), block
        assert block[-1].startswith("docs: ") and len(block) <= 60, block
        assert "discount" not in "\n".join(block), "a main-branch commit after the RC opened is not in the list"
        logged = wake.doc_list_log_lines(task_id)
        assert len(logged) == 1, logged
        assert logged[0].endswith(f"doc list: added {len(block)} lines root={_worktree_in(prompt)}"), logged
        assert seeded[task_id].read_text(encoding="utf-8") == _SEEDED_QUERIES, "the stage charged a query"

    pack = _pack_block(by_task[coder])
    assert any(line.startswith("  docs: ") and "docs/stocking.md:3" in line for line in pack), pack
    for task_id in (coder, pm, cm):
        assert _DOC_LIST_HEADING not in by_task[task_id], by_task[task_id]
        assert wake.doc_list_log_lines(task_id) == [], task_id


@pytest.mark.slow
def test_writer_and_tester_prompts_with_no_doc_list_to_add_match_the_stage_free_prompts(tmp_path):
    root = _build_root(tmp_path)
    cases = {
        "dlnochange": ("", False, "not added (no file changed since the merge base "),
        "dlzero": ("\n[codegraph]\ndoc_list_budget_lines = 0\n", True, "off (doc_list_budget_lines = 0 in "),
        "dllinksoff": ("\n[codegraph]\ndoc_links = false\n", True, "not added (doc_links = false in "),
        "dlgraphoff": ("\n[codegraph]\nenabled = false\n", True, None),
    }
    tasks: dict[str, str] = {}
    logged: dict[str, str | None] = {}
    for n, (project, (cfg, change, note)) in enumerate(cases.items()):
        pair = {
            f"WRITER-20260101-{121 + 2 * n}-{project}": "WRITER",
            f"TESTER-20260101-{122 + 2 * n}-{project}": "TESTER",
        }
        _add_docs_project(root, tmp_path, project, rc_change=change, codegraph_cfg=cfg, tasks=pair)
        tasks.update(dict.fromkeys(pair, project))
        logged.update(dict.fromkeys(pair, note))
    wake = _Wake(tmp_path, root)
    _run_until(wake, "writer", 4)
    _run_until(wake, "tester", 8)

    for task_id, note in logged.items():
        prompt = _prompt_for(wake.prompts(), task_id)
        assert _DOC_LIST_HEADING not in prompt, prompt
        lines = wake.doc_list_log_lines(task_id)
        if note is None:
            assert lines == [], "an unavailable graph gets no doc-list call"
        else:
            assert len(lines) == 1 and f"doc list: {note}" in lines[0], lines
            assert lines[0].endswith(f" root={_worktree_in(prompt)}"), lines
    _assert_stage_free_prompts_match(wake, root, tasks)


@pytest.mark.slow
def test_docs_that_are_not_indexed_keep_the_stage_free_prompts(tmp_path):
    root = _build_root(tmp_path, build_patch=_UNINDEXED_DOCS)
    writer, tester = "WRITER-20260101-131-doc-list-unindexed", "TESTER-20260101-132-doc-list-unindexed"
    _add_docs_project(root, tmp_path, "dlunindexed", tasks={writer: "WRITER", tester: "TESTER"})
    wake = _Wake(tmp_path, root)
    _run_until(wake, "writer", 1)
    _run_until(wake, "tester", 2)

    reason = "the docs are not indexed (the doc pass failed: RuntimeError: fixture doc pass failure)"
    for task_id in (writer, tester):
        prompt = _prompt_for(wake.prompts(), task_id)
        assert _DOC_LIST_HEADING not in prompt, prompt
        lines = wake.doc_list_log_lines(task_id)
        assert len(lines) == 1, lines
        assert lines[0].endswith(f"doc list: not added ({reason}) root={_worktree_in(prompt)}"), lines
    _assert_stage_free_prompts_match(wake, root, {writer: "dlunindexed", tester: "dlunindexed"})


@pytest.mark.slow
def test_a_doc_list_call_that_exits_non_zero_leaves_the_prompt_and_the_dispatch_runs(tmp_path):
    root = _build_root(tmp_path, doc_list_patch=_FAILING_DOC_LIST)
    writer, tester = "WRITER-20260101-141-doc-list-fails", "TESTER-20260101-142-doc-list-fails"
    _add_docs_project(root, tmp_path, "dlfails", tasks={writer: "WRITER", tester: "TESTER"})
    wake = _Wake(tmp_path, root)
    _run_until(wake, "writer", 1)
    _run_until(wake, "tester", 2)

    for task_id in (writer, tester):
        prompt = _prompt_for(wake.prompts(), task_id)
        assert _DOC_LIST_HEADING not in prompt, prompt
        _assert_one_log_line(wake, task_id, _worktree_in(prompt), "available")
        lines = wake.doc_list_log_lines(task_id)
        assert len(lines) == 1, lines
        assert lines[0].endswith(
            "doc list: not added (the doc list call failed with exit status 1: RuntimeError: fixture doc list "
            f"failure) root={_worktree_in(prompt)}"
        ), lines
    _assert_stage_free_prompts_match(wake, root, {writer: "dlfails", tester: "dlfails"})
