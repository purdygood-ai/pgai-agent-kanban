"""Test of team/scripts/restamp-fixed-in.sh: its arguments, exit status and output channels."""

from __future__ import annotations

import pytest

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.release_items import fixed_in, set_fixed_in
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

SHIPPED = "v1.4.0"


@pytest.mark.rule("REL-14")
@pytest.mark.parametrize(
    ("recorded", "status", "after"),
    [pytest.param("v1.5.0", 0, SHIPPED, id="exact-match"), pytest.param("v1.3.0", 2, "v1.3.0", id="another-value")],
)
def test_the_script_replaces_a_recorded_release_only_on_an_exact_match(tmp_path, recorded, status, after):
    sandbox = ArchiveSandbox(tmp_path)
    (sandbox.root / "projects.cfg").write_text(f"[project:{sandbox.project}]\npriority=1\n", encoding="utf-8")
    bug = sandbox.add_bug(1, "done")
    set_fixed_in(bug, recorded)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(sandbox.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(
        tmp_path,
        f"bash scripts/restamp-fixed-in.sh --project {sandbox.project} "
        f"--version {SHIPPED} --replace-from v1.5.0 BUG-0001",
        base_env=env,
    )

    assert result.returncode == status, result.stderr
    assert fixed_in(bug) == after
    named_on, silent = (result.stdout, result.stderr) if status == 0 else (result.stderr, result.stdout)
    assert bug.name in named_on
    assert silent == ""
