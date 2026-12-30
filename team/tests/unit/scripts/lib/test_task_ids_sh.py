"""Tests of scripts/lib/task_ids.sh: the task ids the kanban makes."""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

DAY = "20260115"

# Three tasks made one after the other, each with the same role, day and slug.
MAKE_THREE_TASKS = f"""
set -euo pipefail
source scripts/lib/task_ids.sh
for _ in 1 2 3; do
    task_id="$(kanban_task_id "$TASKS" CODER {DAY} add-login)"
    mkdir "$TASKS/$task_id"
    printf '%s\\n' "$task_id"
done
"""


@pytest.mark.rule("TASK-08")
@pytest.mark.parametrize(
    "taken",
    [
        pytest.param([], id="first-task-of-the-day"),
        pytest.param(["001", "003"], id="next-number-by-count-already-in-use"),
        pytest.param(["007", "008"], id="numbers-that-are-not-octal"),
        pytest.param(["998"], id="past-three-digits"),
        pytest.param(["999", "1000"], id="four-digit-number-in-use"),
    ],
)
def test_every_new_task_takes_a_sequence_number_no_task_of_its_role_and_day_has(
    tmp_path: pathlib.Path, taken: list[str]
):
    tasks = tmp_path / "tasks"
    for name in [f"CODER-{DAY}-{number}-add-login" for number in taken] + [f"PM-{DAY}-050-plan", "queues"]:
        (tasks / name).mkdir(parents=True)
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"TASKS": str(tasks)})

    result = run_bash(tmp_path, MAKE_THREE_TASKS, base_env=env)

    assert result.returncode == 0, result.stderr
    made = [re.fullmatch(rf"CODER-{DAY}-([0-9]{{3,}})-add-login", line) for line in result.stdout.splitlines()]
    assert len(made) == 3 and all(made), result.stdout
    numbers = [int(match[1]) for match in made] + [int(number) for number in taken]
    assert len(set(numbers)) == len(numbers), result.stdout


@pytest.mark.rule("TASK-08")
def test_only_an_id_that_is_a_whole_well_formed_task_id_is_accepted(tmp_path: pathlib.Path):
    well_formed = [f"CODER-{DAY}-001-add-login", f"PM-{DAY}-1000-plan"]
    malformed = [
        "..",
        "../x",
        "a.b",
        "",
        f"../CODER-{DAY}-001-add-login",
        f"CODER-{DAY}-001-add-login/../x",
        f"CODER-{DAY}-001-add.login",
        f"CODER-{DAY}-001-",
    ]
    script = """
    set -euo pipefail
    source scripts/lib/task_ids.sh
    while IFS= read -r id; do
        ! kanban_task_id_is_canonical "$id" || printf '%s\\n' "$id"
    done
    """

    result = run_bash(
        tmp_path,
        script,
        base_env=build_scrubbed_env(home_dir=tmp_path),
        stdin="".join(f"{task_id}\n" for task_id in [*malformed, *well_formed]),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == well_formed
