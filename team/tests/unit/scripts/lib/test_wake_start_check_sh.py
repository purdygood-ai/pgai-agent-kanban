"""Tests of ``scripts/lib/wake_start_check.sh``: the wake's first checks, asked without starting a wake."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures import verdict_cases as board
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _root(tmp_path: pathlib.Path, cfg: str) -> pathlib.Path:
    """A kanban root registering ``alpha`` (its folder present) with *cfg* as its kanban.cfg."""
    root = tmp_path / "root"
    board.projects_cfg(root, [("alpha", 1, True)])
    (root / "projects/alpha").mkdir(parents=True)
    board.write(root / "kanban.cfg", cfg)
    return root


def _check(tmp_path: pathlib.Path, root: pathlib.Path, **extra: str) -> BashResult:
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"ROOT": str(root), **extra})
    return run_bash(tmp_path, 'bash scripts/lib/wake_start_check.sh "$ROOT"', base_env=env)


@pytest.mark.rule("BLOCK-19")
def test_a_refused_setting_exits_3_with_the_loaders_refusal_on_stdout_and_records_and_makes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    absent_temp = tmp_path / "absent-temp-root"
    root = _root(tmp_path, f"[paths]\ntmp_root = {absent_temp}\n[dashboard]\nredraw_on_change = on\n")

    result = _check(tmp_path, root, PGAI_PROJECT_NAME="alpha")

    assert result.returncode == 3, result.stderr
    refusal = parse_error_contract(result.stdout)
    assert refusal["error"] == "config_loader.dashboard.not_a_boolean"
    assert f"[dashboard] redraw_on_change in {root / 'kanban.cfg'} is 'on'" in refusal["message"]
    assert "redraw_on_change = true" in refusal["remedy"]
    assert sorted(str(path.relative_to(root)) for path in root.rglob("*")) == [
        "kanban.cfg",
        "projects",
        "projects.cfg",
        "projects/alpha",
    ]
    assert not absent_temp.exists()


@pytest.mark.rule("BLOCK-19")
def test_a_secrets_file_that_does_not_parse_exits_125_naming_its_path_and_no_text_of_it(
    tmp_path: pathlib.Path,
) -> None:
    root = _root(tmp_path, "[dashboard]\nredraw_on_change = on\n")
    secrets = board.write(root / "secrets", 'export FIRST_KEY="never-shown\n')
    secrets.chmod(0o600)

    result = _check(tmp_path, root, PGAI_PROJECT_NAME="alpha")

    assert result.returncode == 125
    refusal = parse_error_contract(result.stderr)
    assert refusal["error"] == "wake_secrets.syntax_error"
    assert f"secrets file {secrets} has a bash syntax error at line 1" in refusal["message"]
    assert result.stdout == ""
    assert "never-shown" not in result.stderr
    assert not (root / "projects/alpha/refusal-ledger.md").exists()


@pytest.mark.rule("BLOCK-19")
@pytest.mark.parametrize(
    "cfg",
    ["[dashboard]\nredraw_on_change = true\n", "[dashboard]\nredraw_on_changes = on\n[no_such_section]\nkey = 1\n"],
    ids=["valid", "unknown-keys"],
)
def test_settings_a_wake_starts_on_exit_0_with_nothing_on_stdout(tmp_path: pathlib.Path, cfg: str) -> None:
    root = _root(tmp_path, cfg)

    result = _check(tmp_path, root)

    assert (result.returncode, result.stdout) == (0, ""), result.stderr
