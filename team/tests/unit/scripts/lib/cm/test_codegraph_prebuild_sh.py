"""Tests of team/scripts/lib/cm/codegraph_prebuild.sh: a code-graph call that fails never fails the RC open."""

from __future__ import annotations

import re
import sys

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("CG-07")
@pytest.mark.parametrize(
    "failure",
    [
        "printf 'Traceback (most recent call last):\\n  a frame\\n\\nImportError: no such module\\n' >&2; exit 3",
        "exit 3",
        "kill -KILL $$",
    ],
    ids=["with-a-traceback", "silently", "killed"],
)
def test_a_graph_module_that_fails_is_one_unavailable_line_and_status_0(
    tmp_path, two_project_root, throwaway_repo, recording_shims, failure
):
    # Only the graph module fails: any other use of python3, a version check say, is the real one.
    python = recording_shims.add(
        "python3",
        body=f'[[ " $* " != *" pgai_agent_kanban.codegraph."* ]] && exec "{sys.executable}" "$@"\n{failure}',
    )
    env = build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=[recording_shims.bin_dir])
    call = f"cm_prebuild_codegraph {throwaway_repo.tree} project-a {two_project_root}"

    result = run_bash(
        tmp_path,
        f"set -euo pipefail; source scripts/lib/cm/codegraph_prebuild.sh; {call}; echo went on",
        base_env=env,
    )

    assert any("pgai_agent_kanban.codegraph.dispatch" in call for call in python.calls), "the module never ran"
    assert result.returncode == 0, result.stderr
    line, after = result.stdout.splitlines()
    assert re.fullmatch(
        rf"\[cm-open-rc\] codegraph: unavailable .*root={re.escape(str(throwaway_repo.tree))} build=[0-9.]+s", line
    )
    assert after == "went on"
