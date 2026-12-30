"""Tests of team/scripts/coder-stale-literal-check.sh: which literals a range's diff names."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

_SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "coder-stale-literal-check.sh"
_OLD = "the old refusal message"


def _check(tmp_path: pathlib.Path, repo: ThrowawayRepo, config: str) -> str:
    """What the check prints for the last commit of *repo*, with *config* as the user's git settings."""
    settings = tmp_path / "gitconfig"
    settings.write_text(config, encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "GIT_CONFIG_GLOBAL": str(settings),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(
        tmp_path,
        f"bash {shlex.quote(str(_SCRIPT))} --diff HEAD~1..HEAD --project pgai-agent-kanban",
        cwd=repo.tree,
        base_env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.rule("LINT-08")
@pytest.mark.parametrize(
    "config",
    [
        pytest.param("[color]\n\tui = always\n", id="colour"),
        pytest.param("[diff]\n\texternal = echo\n", id="external-diff-program"),
        pytest.param('[diff "up"]\n\ttextconv = tr a-z A-Z\n', id="textconv-driver"),
    ],
)
def test_the_check_names_the_same_literals_whatever_the_diff_settings(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, config: str
):
    throwaway_repo.commit(".gitattributes", "*.sh diff=up\n")
    throwaway_repo.commit("tool/run.sh", f'echo "{_OLD}"\n')
    throwaway_repo.commit("tests/test_run.py", f'def test_run(out):\n    assert "{_OLD}" in out\n')
    throwaway_repo.commit("tool/run.sh", 'echo "the new refusal message"\n')
    plain = _check(tmp_path, throwaway_repo, "")

    printed = _check(tmp_path, throwaway_repo, config)

    assert _OLD in plain
    assert printed == plain
