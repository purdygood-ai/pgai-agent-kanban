"""
test_overwatch_sweep_interpreter_and_error_count.py
===================================================
``scripts/overwatch-sweep.sh`` with PGAI_AGENT_KANBAN_ROOT_PATH preset, as
cron runs it:

  1. When the python3 on PATH is older than 3.12 it says so in one FATAL
     line and exits non-zero without running a check.
  2. A project whose check returned non-zero counts as an error in the
     sweep's last line, so it never reports 0 errors after a check failed.
  3. With no projects.cfg, or one holding only comments and blank lines, it
     exits 0 with one line naming scripts/create-project.sh; a projects.cfg
     that cannot be read, or from whose content no project can be read,
     still fails loudly, with a remedy that runs as printed under a kanban
     root whose path holds a space.

Every fixture is a throwaway kanban root under pytest's tmp_path with a fake
python3; nothing reads or writes the live install.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.unit.shell_harness import printed_remedy, run_bash, run_printed_remedy

_SWEEP = "scripts/overwatch-sweep.sh"


def _root(tmp_path: pathlib.Path, python_version: str) -> tuple[pathlib.Path, pathlib.Path]:
    """A one-project kanban root and a fake python3 that reports *python_version* and fails every other call."""
    root = tmp_path / "kanban"
    for sub in ("locks", "logs", "tmp", "projects/demo/overwatch/backups", "projects/demo/bugs"):
        (root / sub).mkdir(parents=True)
    (root / "projects/demo/overwatch/actions.log").write_text("", encoding="utf-8")
    (root / "kanban.cfg").write_text("[wake]\n", encoding="utf-8")
    (root / "projects.cfg").write_text("[project:demo]\npriority = 1\n", encoding="utf-8")
    (root / "projects/demo/project.cfg").write_text(
        "[project]\nproject_name = demo\npush_to_remote = false\n", encoding="utf-8"
    )
    (root / "projects/demo/release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nnone\n", encoding="utf-8"
    )
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    python3 = fake_bin / "python3"
    python3.write_text(
        "#!/usr/bin/env bash\n"
        f'[[ "${{1:-}}" == "--version" ]] && {{ echo "Python {python_version}"; exit 0; }}\n'
        "echo \"ModuleNotFoundError: No module named 'pgai_agent_kanban'\" >&2\nexit 1\n",
        encoding="utf-8",
    )
    python3.chmod(0o755)
    return root, fake_bin


def _env(root: pathlib.Path) -> dict[str, str]:
    return {
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        "HALT_OVERWATCH": "",
    }


def test_a_too_old_python_on_path_stops_the_sweep_before_any_check(tmp_path):
    root, fake_bin = _root(tmp_path, "3.9.7")

    result = run_bash(tmp_path, f'PATH="{fake_bin}:$PATH" bash {_SWEEP}', extra_env=_env(root), timeout=120)

    assert result.returncode != 0, result.stderr
    fatal = [line for line in result.stderr.splitlines() if line.startswith("FATAL:")]
    assert fatal == ["FATAL: pgai-agent-kanban requires Python 3.12+. Found: 3.9.7."], result.stderr
    assert "firing at" not in result.stderr and "running " not in result.stderr, result.stderr


def test_a_check_that_returns_non_zero_is_counted_in_the_last_line(tmp_path):
    root, fake_bin = _root(tmp_path, "3.12.9")

    result = run_bash(
        tmp_path,
        f'PATH="{fake_bin}:$PATH" bash {_SWEEP} --only block-triage',
        extra_env=_env(root),
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "[demo] check block-triage returned" in result.stderr, result.stderr
    assert "complete — 1 project(s) swept, 1 error(s)" in result.stderr, result.stderr


@pytest.mark.parametrize(
    "registry",
    [None, "", "# Format: INI-style\n\n# no project yet\n"],
    ids=["missing", "empty", "comments-only"],
)
def test_an_install_with_no_project_registered_has_nothing_to_sweep(tmp_path, registry):
    root, fake_bin = _root(tmp_path, "3.12.9")
    cfg = root / "projects.cfg"
    if registry is None:
        cfg.unlink()
    else:
        cfg.write_text(registry, encoding="utf-8")

    result = run_bash(tmp_path, f'PATH="{fake_bin}:$PATH" bash {_SWEEP}', extra_env=_env(root), timeout=120)

    assert result.returncode == 0, result.stderr
    lines = result.stderr.strip().splitlines()
    assert lines == [
        f"overwatch-sweep: no project registered in {cfg}; nothing to sweep"
        " (register one with scripts/create-project.sh)."
    ], result.stderr
    assert "fatal" not in result.stderr


@pytest.mark.parametrize(
    "registry, problem",
    [
        ("[project:Bad.Name]\npriority = 1\n", "has content but no project can be read from it"),
        ("just some words\n", "has content but no project can be read from it"),
        (None, "is not a readable file"),
    ],
    ids=["rejected-section-name", "unparseable-text", "unreadable"],
)
def test_a_projects_cfg_that_cannot_be_parsed_still_fails_loudly(tmp_path, registry, problem):
    root, fake_bin = _root(tmp_path, "3.12.9")
    cfg = root / "projects.cfg"
    if registry is None:
        if os.geteuid() == 0:
            pytest.skip("root reads a mode-000 file; the unreadable case needs an unprivileged user")
        cfg.chmod(0)
    else:
        cfg.write_text(registry, encoding="utf-8")

    try:
        result = run_bash(tmp_path, f'PATH="{fake_bin}:$PATH" bash {_SWEEP}', extra_env=_env(root), timeout=120)
    finally:
        cfg.chmod(0o644)

    assert result.returncode == 1, result.stderr
    assert "error:   overwatch_sweep.registry_unparseable" in result.stderr, result.stderr
    assert f"overwatch-sweep: fatal: {cfg} {problem}" in result.stderr, result.stderr
    assert "firing at" not in result.stderr, result.stderr


@pytest.mark.parametrize("root_dir", ["plain", "sp ace/k 3"])
def test_the_unparseable_registry_remedy_runs_as_printed_whatever_the_root_path_holds(tmp_path, root_dir):
    base = tmp_path / root_dir
    base.mkdir(parents=True)
    root, fake_bin = _root(base, "3.12.9")
    cfg = root / "projects.cfg"
    cfg.write_text("just some words\n", encoding="utf-8")

    result = run_bash(tmp_path, f'PATH="{fake_bin}:$PATH" bash {_SWEEP}', extra_env=_env(root), timeout=120)

    assert result.returncode == 1, result.stderr
    if " " not in root_dir:
        assert printed_remedy(result.stderr, "overwatch_sweep.registry_unparseable") == f"cat {cfg}"
    ran = run_printed_remedy(tmp_path, result.stderr, "overwatch_sweep.registry_unparseable")
    assert ran.returncode == 0 and "No such file or directory" not in ran.stderr, ran.stderr
    assert ran.stdout == "just some words\n"
