"""Test of team/scripts/ship-rc.sh: the pre-squash hook of a release shipped by hand."""

from __future__ import annotations

import pytest

from tests.fixtures.configured_rc import configured_rc
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"
TAG = f"ai_{VERSION}"


@pytest.mark.rule("REL-09")
def test_the_pre_squash_hook_runs_on_the_rc_branch_and_its_commit_ships(tmp_path, throwaway_repo):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    throwaway_repo.git("checkout", "-q", "ai_main")
    hook = sandbox.project_root / "hooks" / "cm-release-pre-squash.sh"
    hook.parent.mkdir()
    hook.write_text(
        "#!/bin/bash\nset -e\ngit symbolic-ref --short HEAD > ran-on.txt\n"
        "git add ran-on.txt\ngit commit -q -m 'prepare the release'\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(sandbox.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, f"bash scripts/ship-rc.sh --project {sandbox.project} --key {VERSION}", base_env=env)

    assert result.returncode == 0, result.stderr
    assert throwaway_repo.git("show", f"{TAG}:ran-on.txt") == RC_BRANCH
    assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
