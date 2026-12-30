"""Tests of scripts/lib/wake_driver_codegraph.sh: the targeted test command a dispatch resolves, and a call that fails.

Each test runs the wake's code-graph stage as its caller does, under strict mode, and reads the prompt text it leaves.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import shlex
import shutil

import pytest

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.__main__ import main
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.codegraph_checkout import write_tree
from tests.unit.shell_harness import run_bash

PROJECT = "project-a"
TASK = "CODER-20260110-001-add-shapes"
WORKDIR_LINE = "The working directory line."
COMMAND = "run-tests {tests_for_changes} {files}"
REMOVED = "run-tests {files}"
AVAILABLE = "Code graph: available — every source language is indexed: python."

TREE = {
    "shapes.py": "def area(w, h):\n    return w * h\n",
    "words.py": "def shout(text):\n    return text.upper()\n",
    "tests/test_shapes.py": "from shapes import area\n\n\ndef test_area():\n    assert area(1, 2) == 2\n",
    "tests/test_other.py": "def test_nothing():\n    assert 1 + 1 == 2\n",
}


@dataclasses.dataclass(frozen=True)
class Stage:
    """The code-graph stage of one dispatch: its kanban root, its task worktree and what stands in for python3."""

    kanban_root: pathlib.Path
    worktree: pathlib.Path
    shims: RecordingShims
    tmp_path: pathlib.Path

    @property
    def tasks(self) -> pathlib.Path:
        return self.kanban_root / "projects" / PROJECT / "tasks"

    def configure(self, section: str, **values: str) -> None:
        """Append *section* with *values* to the project's config file."""
        lines = "".join(f"{key} = {value}\n" for key, value in values.items())
        with (self.kanban_root / "projects" / PROJECT / "project.cfg").open("a", encoding="utf-8") as cfg:
            cfg.write(f"\n[{section}]\n{lines}")

    def python(self, *cases: str) -> None:
        """Answer the python3 calls the bash *cases* match over the arguments; every other call runs python3."""
        real = shlex.quote(shutil.which("python3") or "")
        body = 'case "$*" in\n' + "".join(f"  {case} ;;\n" for case in cases) + f'esac\nexec {real} "$@"'
        self.shims.add("python3", body=body)

    def prompt(self, role: str) -> str:
        """The prompt text a dispatch of *role* carries after the stage."""
        self.shims.bin_dir.mkdir(exist_ok=True)
        roots = {name: str(self.kanban_root) for name in ("KANBAN_ROOT", "PGAI_AGENT_KANBAN_ROOT_PATH")}
        extra = {
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
            "PGAI_TASK_ID": TASK,
            "PGAI_TASKS_DIR": str(self.tasks),
        }
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env=roots | extra,
        )
        given = {
            "SUBAGENT": role,
            "task_id": TASK,
            "task_readme": str(self.tasks / TASK / "README.md"),
            "_task_worktree_path": str(self.worktree),
            "_canonical_dev_tree_path": str(self.worktree),
            "_CURRENT_PROJECT": PROJECT,
            "_prompt_working_dir_override": WORKDIR_LINE,
        }
        assignments = "\n".join(f"  local {name}={shlex.quote(value)}" for name, value in given.items())
        script = f"""
set -euo pipefail
for lib in temp project_paths pp_run_ops wake_driver_codegraph; do source "scripts/lib/$lib.sh"; done
log() {{ printf '%s\\n' "$*" >&2; }}
dispatch() {{
{assignments}
  wd_codegraph_paragraph
  printf '%s' "$_prompt_working_dir_override"
}}
dispatch
"""
        result = run_bash(self.tmp_path, script, base_env=env)
        assert result.returncode == 0, result.stderr
        return result.stdout


@pytest.fixture
def stage(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
    tmp_path: pathlib.Path,
) -> Stage:
    """A dispatch whose worktree is a feature branch with no change yet since the main branch."""
    cfg = two_project_root / "projects" / PROJECT / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(
        text.replace("[project]\n", "[project]\nbranch_prefix = ai_\n"),
        encoding="utf-8",
    )
    write_tree(throwaway_repo.tree, TREE)
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "tree")
    throwaway_repo.git("checkout", "-q", "-b", "ai_feature/task")
    (tmp_path / "temp").mkdir()
    found = Stage(two_project_root, throwaway_repo.tree, recording_shims, tmp_path)
    write_tree(found.tasks / TASK, {"README.md": "# Task\n\n## Inputs\n- shapes.py\n"})
    return found


def targeted_lines(prompt: str) -> list[str]:
    """The lines of *prompt* that carry the project's test command."""
    return [line for line in prompt.splitlines() if "run-tests" in line]


# -- the targeted test command ---------------------------------------------------


@pytest.mark.rule("CG-10")
@pytest.mark.parametrize("role", ["coder", "writer"])
def test_a_dispatch_names_the_test_files_that_cover_the_tasks_changes(stage: Stage, role: str) -> None:
    stage.configure("testing", targeted_test_command=COMMAND)
    write_tree(stage.worktree, {"shapes.py": "def area(w, h):\n    return h * w\n"})

    lines = targeted_lines(stage.prompt(role))

    assert len(lines) == 1
    assert lines[0].endswith(": run-tests tests/test_shapes.py {files}")


@pytest.mark.rule("CG-10")
@pytest.mark.parametrize("case", ["no such test", "no change", "no usable graph"])
def test_the_placeholder_is_removed_when_there_is_nothing_to_put_in_its_place(stage: Stage, case: str) -> None:
    stage.configure("testing", targeted_test_command=COMMAND)
    if case == "no such test":
        write_tree(stage.worktree, {"words.py": "def shout(text):\n    return text\n"})
    elif case == "no usable graph":
        write_tree(stage.worktree, {"shapes.py": "def area(w, h):\n    return h * w\n"})
        stage.configure("codegraph", enabled="false")

    lines = targeted_lines(stage.prompt("coder"))

    assert len(lines) == 1
    assert lines[0].endswith(f": {REMOVED}")


@pytest.mark.rule("CG-10")
@pytest.mark.parametrize(
    ("role", "command"),
    [
        pytest.param("coder", "run-tests {files}", id="no placeholder"),
        pytest.param("tester", COMMAND, id="tester"),
        pytest.param("pm", COMMAND, id="pm"),
        pytest.param("cm", COMMAND, id="cm"),
    ],
)
def test_a_command_without_the_placeholder_or_another_role_leaves_the_prompt_as_it_was(
    stage: Stage, role: str, command: str
) -> None:
    stage.python(f"*codegraph.dispatch*) echo '{AVAILABLE}'; exit 0")
    before = stage.prompt(role)
    stage.configure("testing", targeted_test_command=command)

    assert stage.prompt(role) == before


@pytest.mark.rule("CG-10")
@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param("exit 1", id="the call failed"),
        pytest.param(
            "echo 'Code graph: unavailable (build exceeded 1 s), so read the tree.'; exit 0",
            id="no graph",
        ),
    ],
)
def test_an_earlier_graph_is_not_used_when_this_dispatchs_build_failed(stage: Stage, outcome: str) -> None:
    stage.configure("testing", targeted_test_command=COMMAND)
    write_tree(stage.worktree, {"shapes.py": "def area(w, h):\n    return h * w\n"})
    assert builder.cold_build(PROJECT, stage.worktree, kanban_root=stage.kanban_root).built
    stage.python(f"*codegraph.dispatch*) {outcome}")

    lines = targeted_lines(stage.prompt("coder"))

    assert len(lines) == 1
    assert lines[0].endswith(f": {REMOVED}")


@pytest.mark.rule("CG-10")
def test_the_placeholder_is_removed_when_the_resolution_call_fails(
    stage: Stage,
) -> None:
    stage.configure("testing", targeted_test_command=COMMAND)
    stage.python(
        f"*codegraph.dispatch*) echo '{AVAILABLE}'; exit 0",
        "*codegraph.targeted*) exit 1",
    )

    lines = targeted_lines(stage.prompt("coder"))

    assert len(lines) == 1
    assert lines[0].endswith(f": {REMOVED}")


@pytest.mark.rule("CG-10")
def test_the_resolution_is_not_charged_to_the_tasks_query_count(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage.configure("testing", targeted_test_command=COMMAND)
    write_tree(stage.worktree, {"shapes.py": "def area(w, h):\n    return h * w\n"})
    counts = stage.tasks / TASK / "artifacts" / "codegraph_queries.json"

    assert "tests/test_shapes.py" in stage.prompt("coder")

    assert not counts.exists()
    # The same task's own question is counted there.
    for name, value in {
        "KANBAN_ROOT": str(stage.kanban_root),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(stage.kanban_root),
        "PGAI_TASKS_DIR": str(stage.tasks),
        "PGAI_TASK_ID": TASK,
    }.items():
        monkeypatch.setenv(name, value)
    assert (
        main(
            [
                "--project",
                PROJECT,
                "--root",
                str(stage.worktree),
                "impact",
                "--tests-only",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out.splitlines() == ["tests/test_shapes.py"]
    assert json.loads(counts.read_text(encoding="utf-8"))


# -- a call that cannot run ------------------------------------------------------


@pytest.mark.rule("CG-07")
def test_a_graph_module_that_cannot_run_leaves_the_prompt_unchanged(
    stage: Stage,
) -> None:
    stage.python("*pgai_agent_kanban.codegraph*) echo 'no module' >&2; exit 1")

    assert {role: stage.prompt(role) for role in ("coder", "writer", "tester", "pm")} == dict.fromkeys(
        ("coder", "writer", "tester", "pm"), WORKDIR_LINE
    )


@pytest.mark.rule("CG-07")
def test_a_block_that_cannot_be_read_leaves_the_graph_paragraph_alone(
    stage: Stage,
) -> None:
    stage.python(
        "*codegraph.dispatch*' --map '*|*codegraph.dispatch*' --pack '*|*codegraph.dispatch*' --doc-list '*) exit 1",
        f"*codegraph.dispatch*) echo '{AVAILABLE}'; exit 0",
    )
    roles = ("pm", "coder", "writer", "tester")

    prompts = {role: stage.prompt(role) for role in roles}

    assert prompts == dict.fromkeys(roles, f"{WORKDIR_LINE}\n{AVAILABLE}")
    # Each role's own block was asked for, and its failure is what left it out.
    asked = [flag for _name, args in stage.shims.calls for flag in args if flag in ("--map", "--pack", "--doc-list")]
    assert asked == ["--map", "--pack", "--doc-list", "--doc-list"]


@pytest.mark.rule("CG-07")
def test_a_stage_that_can_make_no_temporary_file_still_gives_the_graph_paragraph(stage: Stage) -> None:
    stage.python(f"*codegraph.dispatch*) echo '{AVAILABLE}'; exit 0")
    temp = stage.tmp_path / "temp"
    temp.rmdir()
    # A plain file where the folder belongs: unusable for any user, root included.
    temp.write_text("not a folder", encoding="utf-8")

    assert stage.prompt("coder").splitlines()[:2] == [WORKDIR_LINE, AVAILABLE]
