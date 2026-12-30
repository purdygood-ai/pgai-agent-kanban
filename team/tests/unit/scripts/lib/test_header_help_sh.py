"""Tests of team/scripts/lib/header_help.sh, and of the help every entry script answers with."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from scripts import lint_help_presence
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TEAM = pathlib.Path(__file__).resolve().parents[4]
LIBRARY = TEAM / "scripts/lib/header_help.sh"
PRELUDE = 'header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"'
CASE_ARM = 'case "${1:-}" in -h|--help) header_help_print "${BASH_SOURCE[0]}"; exit 0 ;; esac'


def write_tool(folder: pathlib.Path, help_lines: list[str], answer: str = PRELUDE) -> pathlib.Path:
    """A strict-mode script whose header is *help_lines*, and which writes ``worked`` when it gets to its work."""
    header = "".join(f"# {line}\n" if line else "#\n" for line in help_lines)
    tool = folder / "tool.sh"
    tool.write_text(
        f"#!/usr/bin/env bash\n{header}set -euo pipefail\n# not help\nsource '{LIBRARY}'\n{answer}\n"
        f"touch '{folder}/worked'\n",
        encoding="utf-8",
    )
    return tool


@pytest.mark.rule("COMMON-02")
@pytest.mark.parametrize("answer", [pytest.param(PRELUDE, id="prelude"), pytest.param(CASE_ARM, id="case-arm")])
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_is_the_whole_header_and_exits_0_before_any_work(tmp_path, answer, flag):
    lines = ["tool.sh - does a thing", "", "Usage: tool.sh [--help]", "    indented $NAME `text`"]
    lines += [f"line {number}" for number in range(200)] + ["the last line"]
    tool = write_tool(tmp_path, lines, answer)

    result = run_bash(tmp_path, f"bash '{tool}' {flag}", base_env=build_scrubbed_env(home_dir=tmp_path))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == lines
    assert not (tmp_path / "worked").exists()


@pytest.mark.rule("COMMON-02")
def test_help_asked_for_after_another_flag_is_still_help(tmp_path):
    tool = write_tool(tmp_path, ["the help"])

    result = run_bash(tmp_path, f"bash '{tool}' --project --help", base_env=build_scrubbed_env(home_dir=tmp_path))

    assert (result.returncode, result.stdout) == (0, "the help\n")
    assert not (tmp_path / "worked").exists()


@pytest.mark.rule("COMMON-02")
@pytest.mark.parametrize("answer", [pytest.param(PRELUDE, id="prelude"), pytest.param(CASE_ARM, id="case-arm")])
def test_help_through_a_pipe_whose_reader_stops_early_exits_0(tmp_path, answer):
    # More text than a pipe holds, so the script is still writing when the reader is gone.
    tool = write_tool(tmp_path, ["the first line"] + ["x" * 100] * 5000, answer)

    result = run_bash(
        tmp_path,
        f"bash '{tool}' --help | head -n 1; echo \"status ${{PIPESTATUS[0]}}\"",
        base_env=build_scrubbed_env(home_dir=tmp_path),
    )

    assert result.stdout.splitlines() == ["the first line", "status 0"]


@pytest.fixture(scope="module")
def bare_checkout(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """A copy of the product with no kanban root, no config and no shell-env beside it."""
    checkout = tmp_path_factory.mktemp("bare") / "checkout"
    shutil.copytree(TEAM, checkout / "team", ignore=shutil.ignore_patterns("__pycache__", "tests", "shell-env"))
    return checkout


def _entry_points(checkout: pathlib.Path) -> list[pathlib.Path]:
    """The entry points the help lint lists for *checkout*, less those it exempts."""
    listed, _, _ = lint_help_presence._tree_scan_set(checkout)
    exempt = lint_help_presence._load_exempt_list(checkout / "team/scripts/help_presence_exempt.txt")
    return [path for label, path in listed if not lint_help_presence._is_listed_exempt(label, exempt)]


@pytest.mark.rule("COMMON-02")
@pytest.mark.parametrize("python", [pytest.param(False, id="shell"), pytest.param(True, id="python")])
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_every_entry_point_answers_help_from_a_checkout_with_no_root(tmp_path, bare_checkout, flag, python):
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_CRONTAB_CMD": "false"})

    def problem(path: pathlib.Path) -> str | None:
        interpreter = [] if os.access(path, os.X_OK) else ["python3" if path.suffix == ".py" else "bash"]
        result = subprocess.run(
            [*interpreter, str(path), flag],
            env=env,
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
        text = result.stdout + result.stderr
        if result.returncode == 0 and (path.stem in text or "usage" in text.lower()):
            return None
        return f"{path.relative_to(bare_checkout)}: exit {result.returncode}, stderr {result.stderr[:200]!r}"

    entry_points = [path for path in _entry_points(bare_checkout) if (path.suffix == ".py") == python]
    with ThreadPoolExecutor(max_workers=8) as pool:
        problems = [found for found in pool.map(problem, entry_points) if found]

    assert entry_points
    assert not problems, "\n".join(problems)
