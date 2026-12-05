"""
test_dashboard_show_progress.py
===============================
The project progress pane, team/scripts/dashboard/show-progress.sh, run as
bash on a throwaway single-project kanban root.

Covered behaviour:

  * the "Last 5 done" list shows each done task by its whole slug -- the id
    with its role, date and sequence fields removed -- so a slug of several
    words keeps every word; an id with no slug after those three fields is
    shown whole.

The root is built under pytest's tmp_path by
tests.fixtures.dashboard_render_fixture; the run has no colour.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from tests.fixtures.dashboard_render_fixture import (  # noqa: E402
    build_dashboard_project_root,
    clean_subprocess_env,
)

_SHOW_PROGRESS_SH = _TEAM_DIR / "scripts" / "dashboard" / "show-progress.sh"


def _last_done_lines(stdout: str) -> list[str]:
    lines = stdout.splitlines()
    start = lines.index("Last 5 done:") + 1
    return lines[start : lines.index("", start)]


@pytest.mark.parametrize(
    "task_id, shown",
    [
        ("CODER-20261104-004-order-endpoint", "order-endpoint"),
        ("CM-20261126-044-open-rc-3-31-9", "open-rc-3-31-9"),
        ("WRITER-20261104-005-guide", "guide"),
        ("CODER-20261104-006", "CODER-20261104-006"),
    ],
    ids=["two-word-slug", "many-word-slug", "one-word-slug", "no-slug"],
)
def test_last_done_list_shows_the_whole_slug(tmp_path: pathlib.Path, task_id: str, shown: str) -> None:
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode="unconfigured")
    task_dir = fixture.kanban_root / "projects" / fixture.project_name / "tasks" / task_id
    task_dir.mkdir(parents=True)
    role = task_id.split("-", 1)[0]
    (task_dir / "README.md").write_text(f"# Task\n\n## Role\n{role}\n", encoding="utf-8")
    (task_dir / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    env = clean_subprocess_env(kanban_root=fixture.kanban_root)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "pgai_tmp")

    result = subprocess.run(
        [str(_SHOW_PROGRESS_SH), "--project", fixture.project_name, "--kanban-root", str(fixture.kanban_root)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert _last_done_lines(result.stdout) == [f"+ {shown:<25} ({role})"], result.stdout
