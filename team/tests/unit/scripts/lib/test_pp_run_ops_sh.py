"""Tests of ``scripts/lib/pp_run_ops.sh``: scripts and modules run the same wherever they are started from."""

from __future__ import annotations

import concurrent.futures
import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

TEAM = pathlib.Path(__file__).resolve().parents[4]
SCRIPTS = TEAM / "scripts"
HELPER = SCRIPTS / "lib/pp_run_ops.sh"
READ_STATE = "read --value --section=State -- status.md"
# Each has a case of its own below: each finds its libraries through a lookup that follows the link first.
FOLLOWS_THE_LINK = {
    "revert": ["overwatch-revert.sh"],
    "board-column": ["dashboard/column-render.sh"],
    "smoke-tests": ["cleanup/test-stale-artifact-branches.sh"],
    "wake": ["wake/claude.sh", "wake/codex.sh", "wake/harness.sh"],
}


@pytest.fixture
def elsewhere(tmp_path) -> pathlib.Path:
    """A working directory that holds a file to read and another pgai_agent_kanban package, which must not run."""
    decoy = tmp_path / "elsewhere/pgai_agent_kanban/lib"
    decoy.mkdir(parents=True)
    for path in (decoy.parent / "__init__.py", decoy / "__init__.py", decoy / "md_sections.py"):
        path.write_text('raise SystemExit("the package of the working directory ran")\n', encoding="utf-8")
    (tmp_path / "elsewhere/status.md").write_text("## State\nDONE\n", encoding="utf-8")
    return tmp_path / "elsewhere"


def _run(tmp_path: pathlib.Path, script: str, cwd: pathlib.Path, **env: str) -> BashResult:
    return run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=env), cwd=cwd)


def _broken_through_a_symlink(tmp_path: pathlib.Path, names: list[str]) -> dict[str, str]:
    """The scripts of *names* that do not print their help when started through a symlink in another directory."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "work").mkdir()

    def start(name: str) -> tuple[str, BashResult]:
        link = tmp_path / "bin" / name.replace("/", "-")
        link.symlink_to(SCRIPTS / name)
        return name, _run(tmp_path, f"bash ../bin/{shlex.quote(link.name)} --help", tmp_path / "work")

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(pool.map(start, names))
    return {name: r.stderr for name, r in results.items() if r.returncode or not r.stdout + r.stderr}


@pytest.mark.rule("COMMON-08")
@pytest.mark.parametrize("folder", [".", "cm", "dashboard", "cleanup", "migrations", "migrate", "harness"])
def test_the_entry_scripts_of_a_folder_start_through_a_symlink(tmp_path, folder):
    known = {name for names in FOLLOWS_THE_LINK.values() for name in names}
    names = {str(path.relative_to(SCRIPTS)) for path in (SCRIPTS / folder).glob("*.sh")} - known

    assert names
    assert _broken_through_a_symlink(tmp_path, sorted(names)) == {}


@pytest.mark.rule("COMMON-08")
@pytest.mark.parametrize("names", FOLLOWS_THE_LINK.values(), ids=FOLLOWS_THE_LINK.keys())
def test_these_entry_scripts_start_through_a_symlink(tmp_path, names):
    assert _broken_through_a_symlink(tmp_path, names) == {}


@pytest.mark.rule("COMMON-08")
def test_a_command_does_its_work_when_started_through_a_symlink_on_path(tmp_path, elsewhere, two_project_root):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/stop-all").symlink_to(SCRIPTS / "halt-global.sh")

    result = _run(
        tmp_path, 'PATH="$PWD/../bin:$PATH" stop-all', elsewhere, PGAI_AGENT_KANBAN_ROOT_PATH=str(two_project_root)
    )

    assert result.returncode == 0, result.stderr
    assert (two_project_root / "HALT").exists()


@pytest.mark.rule("COMMON-08")
@pytest.mark.parametrize(
    "script",
    [
        pytest.param(
            f"cd {shlex.quote(str(SCRIPTS))} && source lib/pp_run_ops.sh && cd - >/dev/null"
            f" && pp_run_ops pgai_agent_kanban.lib.md_sections {READ_STATE}",
            id="sourced-by-a-relative-path-before-a-cd",
        ),
        pytest.param(
            f"ln -s {shlex.quote(str(HELPER))} ../run-module"
            f" && bash ../run-module pgai_agent_kanban.lib.md_sections {READ_STATE}",
            id="run-through-a-symlink",
        ),
        pytest.param(
            f"python3 {shlex.quote(str(TEAM / 'pgai_agent_kanban/lib/md_sections.py'))} {READ_STATE}",
            id="module-run-by-path",
        ),
    ],
)
def test_a_module_runs_from_its_own_tree_whatever_the_working_directory_holds(tmp_path, elsewhere, script):
    result = _run(tmp_path, script, elsewhere)

    assert (result.returncode, result.stdout) == (0, "DONE\n"), result.stderr
