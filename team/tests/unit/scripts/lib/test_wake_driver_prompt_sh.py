"""Tests of scripts/lib/wake_driver_prompt.sh: what the dispatch prompt asks the role agent for."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

# The wake's own load order up to the prompt stage, then one CODER prompt written to $PROMPT_FILE.
_BUILD_PROMPT = """
AGENT=coder SLEEP=0 _CLI_MAX_TASKS="" SCRIPT_DIR="$PWD/scripts/wake"
TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH"
source scripts/lib/wake_common.sh
source scripts/lib/wake_bracket.sh
source scripts/lib/wake_driver.sh
_CURRENT_PROJECT=project-a SUBAGENT=coder role=CODER task_id=CODER-20260115-001-add-a-thing
task_dir="$TEAM_ROOT/projects/project-a/tasks/$task_id"
task_readme="$task_dir/README.md" task_status="$task_dir/status.md"
task_log_dir="$task_dir/logs" task_artifact_dir="$task_dir/artifacts"
_task_worktree_path="" _task_feature_branch="" _debug_gate=false role_reminder="" project_readme_line=""
_wd_build_task_prompt
printf '%s\\n' "$prompt" > "$PROMPT_FILE"
"""


def _coder_prompt(tmp_path: Path, root: Path, training: str, extra_env: dict[str, str] | None = None) -> str:
    """The prompt of a CODER task of project-a, whose project.cfg has the [training] body *training*."""
    cfg = root / "projects/project-a/project.cfg"
    cfg.write_text(f"{cfg.read_text(encoding='utf-8')}\n[training]\n{training}\n", encoding="utf-8")
    prompt_file = tmp_path / "prompt.txt"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PROMPT_FILE": str(prompt_file),
        },
    )
    done = run_bash(tmp_path, _BUILD_PROMPT, base_env=env, extra_env=extra_env)
    if done.returncode != 0:
        raise RuntimeError(f"the prompt was not built: {done.stderr}")
    return prompt_file.read_text(encoding="utf-8")


@pytest.mark.rule("DISP-19")
def test_the_prompt_asks_a_listed_role_for_task_notes(tmp_path: Path, two_project_root: Path) -> None:
    prompt = _coder_prompt(tmp_path, two_project_root, "reasoning_trace = true\ntraining_agents = pm, coder")
    notes = "projects/project-a/tasks/CODER-20260115-001-add-a-thing/artifacts/task-notes.md"
    assert str(two_project_root / notes) in prompt


@pytest.mark.rule("DISP-19")
@pytest.mark.parametrize(
    "training",
    [
        pytest.param("reasoning_trace = false\ntraining_agents = coder", id="switch-off"),
        pytest.param("reasoning_trace = true\ntraining_agents = pm,writer", id="role-not-listed"),
        pytest.param("reasoning_trace = true\ntraining_agents =", id="empty-list"),
    ],
)
def test_the_prompt_asks_for_no_task_notes_when_the_project_did_not_ask_that_role(
    tmp_path: Path, two_project_root: Path, training: str
) -> None:
    assert "task-notes.md" not in _coder_prompt(tmp_path, two_project_root, training)


@pytest.mark.rule("DISP-19")
def test_the_deprecated_environment_switch_asks_for_task_notes_the_project_turned_off(
    tmp_path: Path, two_project_root: Path
) -> None:
    training = "reasoning_trace = false\ntraining_agents ="
    prompt = _coder_prompt(tmp_path, two_project_root, training, extra_env={"PGAI_REASONING_TRACE": "1"})
    notes = "projects/project-a/tasks/CODER-20260115-001-add-a-thing/artifacts/task-notes.md"
    assert str(two_project_root / notes) in prompt
