"""Tests of ``scripts/lib/active_provider.sh``: which provider a kanban.cfg names."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _read(root: pathlib.Path, cfg: str | None, **extra_env: str) -> BashResult:
    """Read the active provider of *root* the way a strict-mode caller does; None leaves kanban.cfg out."""
    if cfg is not None:
        (root / "kanban.cfg").write_text(cfg, encoding="utf-8")
    script = f"set -euo pipefail; source scripts/lib/active_provider.sh; read_active_provider '{root}'"
    result = run_bash(root, script, base_env=build_scrubbed_env(home_dir=root, extra_env=extra_env))
    assert result.returncode == 0, result.stderr
    return result


@pytest.mark.rule("PROV-01")
@pytest.mark.parametrize(
    "cfg",
    [
        pytest.param("[providers]\nactive = codex\n", id="plain"),
        pytest.param("[providers]\nactive =   CODEX \t\n", id="upper case and spaces"),
        pytest.param(
            "[providers]\nactive = codex\n\n[wake]\nmax_tasks_per_wake = 5\n\n[providers]\nllm_effort = high\n",
            id="section header repeated after the key",
        ),
        pytest.param(
            "[providers]\nllm_effort = high\n\n[wake]\nmax_tasks_per_wake = 5\n\n[providers]\nactive = codex\n",
            id="section header repeated before the key",
        ),
    ],
)
def test_the_key_picks_the_provider_whatever_its_case_and_spacing(tmp_path: pathlib.Path, cfg: str) -> None:
    assert _read(tmp_path, cfg).stdout == "codex\n"


@pytest.mark.rule("PROV-01")
@pytest.mark.parametrize(
    ("cfg", "named"),
    [
        pytest.param("[providers]\nllm_effort = high\n", "[providers] active", id="unset"),
        pytest.param("[providers]\nactive =   \n", "[providers] active", id="blank"),
        pytest.param("[providers]\nactive = gpt\n", "gpt", id="unknown"),
        pytest.param(None, "kanban.cfg", id="no kanban.cfg"),
    ],
)
def test_a_missing_or_unknown_value_reads_as_claude_with_a_warning(
    tmp_path: pathlib.Path, cfg: str | None, named: str
) -> None:
    result = _read(tmp_path, cfg)

    assert result.stdout == "claude\n"
    assert named in result.stderr


@pytest.mark.rule("PROV-01")
def test_nothing_but_the_providers_key_picks_the_provider(tmp_path: pathlib.Path) -> None:
    (tmp_path / "active-provider").write_text("codex\n", encoding="utf-8")
    cfg = "[wake]\nactive = codex\n\n[providers]\n# active = codex\nactive = claude\n\n[models]\nactive = codex\n"

    result = _read(tmp_path, cfg, ACTIVE_PROVIDER="codex", PGAI_ACTIVE_PROVIDER="codex")

    assert result.stdout == "claude\n"
