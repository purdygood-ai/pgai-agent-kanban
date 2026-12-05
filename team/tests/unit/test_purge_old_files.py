"""purge-old-files.sh: the Python version guard, what each mode prints, and the remedies it prints when run
through a symlink.

Each test builds a throwaway kanban root with one 45-day-old DONE task folder
and one 45-day-old ``done`` bug, and runs the dev-tree script against it
with --kanban-root and no root variable exported.
"""

from __future__ import annotations

import os
import pathlib
import shlex
import time

import pytest

from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "cleanup" / "purge-old-files.sh"
_AGED = time.time() - 45 * 86400
_NO_ROOT_ENV = {"PGAI_AGENT_KANBAN_ROOT_PATH": "", "KANBAN_ROOT": "", "PGAI_CRONTAB_CMD": "false"}


def _root(tmp_path: pathlib.Path) -> tuple[pathlib.Path, list[pathlib.Path]]:
    """A kanban root holding one aged DONE task folder and one aged done bug."""
    root = tmp_path / "root"
    task = root / "projects" / "p" / "tasks" / "CODER-20260101-001-old-task"
    task.mkdir(parents=True)
    (task / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    bug = root / "projects" / "p" / "bugs" / "BUG-0001-old-bug.md"
    bug.parent.mkdir(parents=True)
    bug.write_text("# BUG-0001\n\n## Status\ndone\n", encoding="utf-8")
    for path in (task / "status.md", task, bug):
        os.utime(path, (_AGED, _AGED))
    return root, [task, bug]


def _purge(
    tmp_path: pathlib.Path, root: pathlib.Path, *args: str, path_prefix: str = "", script: pathlib.Path = _SCRIPT
):
    path = f"{path_prefix}:{os.environ['PATH']}" if path_prefix else os.environ["PATH"]
    return run_bash(
        tmp_path,
        f"bash '{script}' --kanban-root '{root}' {' '.join(args)}",
        extra_env={**_NO_ROOT_ENV, "PATH": path},
        cwd=tmp_path,
        timeout=120,
    )


def _log_lines(root: pathlib.Path, tag: str) -> list[str]:
    logs = sorted((root / "logs").glob("purge-*.log"))
    assert logs, "the run wrote no purge log"
    return [line for line in logs[-1].read_text(encoding="utf-8").splitlines() if line.startswith(tag)]


def test_an_older_python3_is_refused_before_anything_is_listed(tmp_path: pathlib.Path) -> None:
    root, items = _root(tmp_path)
    old_python = tmp_path / "oldpy"
    old_python.mkdir()
    fake = old_python / "python3"
    fake.write_text('#!/usr/bin/env bash\n[[ "$1" == "--version" ]] && echo "Python 3.9.18" && exit 0\nexit 1\n')
    fake.chmod(0o755)

    result = _purge(tmp_path, root, "--apply", path_prefix=str(old_python))

    assert result.returncode != 0
    assert "python_version_guard.too_old" in result.stderr
    assert "PURGE" not in result.stdout + result.stderr
    assert not (root / "logs").exists(), "nothing is logged before the guard"
    assert all(item.exists() for item in items)


def test_dry_run_prints_one_would_purge_line_per_item_on_stdout_and_in_the_log(tmp_path: pathlib.Path) -> None:
    root, items = _root(tmp_path)

    result = _purge(tmp_path, root)

    assert result.returncode == 0, result.stderr
    shown = [line for line in result.stdout.splitlines() if line.startswith("[WOULD PURGE]")]
    assert shown == _log_lines(root, "[WOULD PURGE]")
    assert len(shown) == 2
    assert all(any(str(item) in line for line in shown) for item in items)
    assert all(item.exists() for item in items)


def test_quiet_dry_run_prints_totals_only(tmp_path: pathlib.Path) -> None:
    root, _ = _root(tmp_path)

    result = _purge(tmp_path, root, "--quiet")

    assert result.returncode == 0, result.stderr
    assert "[WOULD PURGE]" not in result.stdout
    assert "TOTAL: 2 items" in result.stdout
    assert len(_log_lines(root, "[WOULD PURGE]")) == 2


def test_apply_names_each_item_it_removes(tmp_path: pathlib.Path) -> None:
    root, items = _root(tmp_path)

    result = _purge(tmp_path, root, "--apply")

    assert result.returncode == 0, result.stderr
    purged = [line for line in result.stdout.splitlines() if line.startswith("[PURGED]")]
    assert len(purged) == 2
    assert all(any(str(item) in line for line in purged) for item in items)
    assert not any(item.exists() for item in items)


def _link(link: pathlib.Path, target: pathlib.Path) -> pathlib.Path:
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    return link


def _remedy(stderr: str) -> list[str]:
    """The printed remedy, split into the words a shell would run."""
    line = next(line for line in stderr.splitlines() if line.startswith("remedy:"))
    return shlex.split(line.removeprefix("remedy:"))


def _kanban_root_named(words: list[str]) -> pathlib.Path:
    return pathlib.Path(words[words.index("--kanban-root") + 1])


def test_through_a_bin_symlink_the_projects_dir_remedy_names_the_root_the_script_resolves_to(
    tmp_path: pathlib.Path,
) -> None:
    link = _link(tmp_path / "home" / "u" / "bin" / "purge-old-files.sh", _SCRIPT)
    bare_root = tmp_path / "rootnp"
    bare_root.mkdir()

    result = _purge(tmp_path, bare_root, script=link)

    assert result.returncode == 1, result.stderr
    assert f"ERROR: projects directory not found: {bare_root}/projects" in result.stderr
    assert "error:   purge_old_files.projects_dir_missing" in result.stderr
    words = _remedy(result.stderr)
    assert words[0] == str(link)
    assert _kanban_root_named(words) == _TEAM_DIR
    assert _kanban_root_named(words) != tmp_path / "home"


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ((), "purge_old_files.projects_dir_missing"),
        (("--verbose", "--quiet"), "purge_old_files.verbose_with_quiet"),
        (("--kanban-root", "MISSING"), "purge_old_files.kanban_root_missing"),
    ],
    ids=["projects-dir-missing", "verbose-with-quiet", "kanban-root-missing"],
)
def test_through_a_differently_named_symlink_every_remedy_names_a_script_that_exists(
    tmp_path: pathlib.Path, args: tuple[str, ...], error: str
) -> None:
    link = _link(tmp_path / "bin" / "a" / "b" / "purge", _SCRIPT)
    bare_root = tmp_path / "rootnp"
    bare_root.mkdir()
    args = tuple(str(tmp_path / "missing") if arg == "MISSING" else arg for arg in args)

    result = _purge(tmp_path, bare_root, *args, script=link)

    assert result.returncode == 1, result.stderr
    assert f"error:   {error}" in result.stderr, result.stderr
    words = _remedy(result.stderr)
    assert words[0] == str(link)
    assert pathlib.Path(words[0]).is_file()
    assert _kanban_root_named(words).is_dir()


def test_through_a_symlink_into_an_install_the_remedy_names_that_install(tmp_path: pathlib.Path) -> None:
    """An install whose scripts/ directory links into this checkout, reached through ~/bin/purge: the remedy names
    the install (it holds kanban.cfg and VERSION), not the checkout the script file finally resolves to."""
    install = tmp_path / "install"
    install.mkdir()
    (install / "scripts").symlink_to(_TEAM_DIR / "scripts", target_is_directory=True)
    (install / "kanban.cfg").write_text("", encoding="utf-8")
    (install / "VERSION").write_text("v0.0.1\n", encoding="utf-8")
    link = _link(tmp_path / "home" / "u" / "bin" / "purge", install / "scripts" / "cleanup" / "purge-old-files.sh")
    bare_root = tmp_path / "rootnp"
    bare_root.mkdir()

    result = _purge(tmp_path, bare_root, script=link)

    assert result.returncode == 1, result.stderr
    assert "error:   purge_old_files.projects_dir_missing" in result.stderr
    words = _remedy(result.stderr)
    assert words[0] == str(link)
    assert _kanban_root_named(words) == install
