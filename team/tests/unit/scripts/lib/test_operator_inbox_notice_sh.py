"""Tests of the failure notice a script leaves in the operator inbox while it carries on."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

# A step as the library's header shows it: strict mode, the notice inside an `if`, then the rest of the work.
_STEP = """
set -euo pipefail
source scripts/lib/operator_inbox_notice.sh
leave_notice() {
  local entry
  if entry="$(operator_inbox_notice "$ROOT" "$PROJECT" "rc:v1.2.3" "The push failed. Push it?" "$1" "Run git push.")"; then
    echo "written=${entry}"
  else
    echo "not-written=${entry}"
  fi
}
"""


def _run_step(
    tmp_path: pathlib.Path, root: pathlib.Path, project: str, calls: str, path_dirs: list[pathlib.Path] | None = None
) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs or [],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "ROOT": str(root),
            "PROJECT": project,
        },
    )
    return run_bash(tmp_path, f"{_STEP}\n{calls}", base_env=env)


@pytest.mark.rule("INBOX-04")
def test_a_step_that_fails_twice_the_same_way_leaves_one_open_entry(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    result = _run_step(tmp_path, two_project_root, "project-a", 'leave_notice "First run."; leave_notice "Second run."')

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["written=INBOX-0001", "written=INBOX-0001"]
    text = (two_project_root / "projects/project-a/operator-inbox.md").read_text(encoding="utf-8")
    assert text.count("### INBOX-") == 1


@pytest.mark.rule("INBOX-04")
@pytest.mark.parametrize("cause", ["no-project", "unknown-project", "unreadable-inbox", "broken-python"])
def test_a_notice_that_cannot_be_written_lets_the_step_carry_on(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims, cause: str
) -> None:
    project = {"no-project": "", "unknown-project": "no-such-project"}.get(cause, "project-a")
    inbox_file = two_project_root / "projects/project-a/operator-inbox.md"
    if cause == "unreadable-inbox":
        inbox_file.mkdir()
    if cause == "broken-python":
        recording_shims.add("python3", exit_code=1)

    result = _run_step(
        tmp_path,
        two_project_root,
        project,
        'leave_notice "Carried on."; echo "the step finished"',
        path_dirs=[recording_shims.bin_dir],
    )

    assert result.returncode == 0, result.stderr
    reason, finished = result.stdout.splitlines()
    assert reason.startswith("not-written=") and reason != "not-written="
    assert finished == "the step finished"
    assert not inbox_file.is_file()
