"""Tests of scripts/harness/setup-matrix-check.sh, run in a small checkout whose install.sh installs stand-ins."""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
STUBBED_TOOLS = ("claude", "codex", "docker", "podman", "crontab")

# Every script of the stand-in install: notes its call, then answers as the probe list expects of that script.
_INSTALLED = """#!/bin/bash
name="${0#"$PGAI_AGENT_KANBAN_ROOT_PATH"/scripts/}"
printf '%s|%s\\n' "$PGAI_AGENT_KANBAN_ROOT_PATH" "$name $*" >> CALLS
halt="$PGAI_AGENT_KANBAN_ROOT_PATH/HALT"
case "$name" in
  wake.sh) claude -p prompt ;;
  halt.sh) touch "$halt" ;;
  unhalt.sh) rm "$halt" ;;
  why.sh) if [[ -e "$halt" ]]; then echo "demo: HALTED"; exit 5; fi; echo "demo: IDLE"; exit 2 ;;
esac
"""
_INSTALL = """#!/bin/bash
printf '%s|%s\\n' "$PGAI_AGENT_KANBAN_ROOT_PATH" install.sh >> CALLS
scripts="$PGAI_AGENT_KANBAN_ROOT_PATH/scripts"
mkdir -p "$scripts/cleanup" "$scripts/dashboard"
for name in create-project init-project-git-repo intake wake why kanban-status provider-status install-agents \\
  install-skills code-graph cost-report overwatch-sweep cleanup/cleanup halt unhalt dashboard/create dashboard/kill; do
  cp "${0%/*}/installed-script" "$scripts/$name.sh"
done
"""
# A second row that installs as the plain one does, and rows of one command each.
_CELLS = """
second() { setup_matrix_probe_install; }
tools() {
  setup_matrix_probe tools 0 bash -c 'claude -p hi; codex exec hi; docker ps; podman ps; crontab -l; true'
}
environment() { setup_matrix_probe environment 0 env; }
broken() { setup_matrix_probe broken 0 false; }
setup_matrix_register_cell second second "a second row"
setup_matrix_register_cell tools tools "calls each stubbed tool"
setup_matrix_register_cell environment environment "prints its environment"
setup_matrix_register_cell broken broken "fails"
"""
# Every real row, run with stand-ins for the framework's calls: each probe is noted and passes, and an
# install-crontab writes the crontab the row reads next. The last line notes the probe list by itself.
_REAL_ROWS = """
set -euo pipefail
harness="$SETUP_MATRIX_REPO_ROOT/team/scripts/harness"
source "$harness/lib/setup-matrix-cell.sh"
source "$harness/lib/setup-matrix-probes.sh"
for lib in "$harness"/lib/setup-matrix-cells-*.sh; do source "$lib"; done
exec 3>&1
setup_matrix_probe() {
  printf '%s|%s\n' "$SETUP_MATRIX_CELL_NAME" "$1" >&3
  [[ "$1" == install-crontab* ]] || return 0
  local script="$SETUP_MATRIX_CELL_ROOT/scripts/wake.sh"
  mkdir -p "${script%/*}"
  install -m 755 /dev/null "$script"
  printf '* * * * * "%s"\n' "$script" | tee "$SETUP_MATRIX_CRONTAB_TABLE" > "${script%/*}/cron-suggested.txt"
}
setup_matrix_assert() { return 0; }
setup_matrix_cell_exec() { return 0; }
_SETUP_MATRIX_PUBLIC_TAG=v1.0.0  # what the search for the public tag, an assertion, would find
run_row() (
  printf '%s|\n' "$1" >&3
  setup_matrix_cell_begin "$1" "$CELLS/$1" "$CELLS/$1.log"
  "$2" >&2
)
for name in $(setup_matrix_cell_names); do
  run_row "$name" "$(setup_matrix_cell_function "$name")" || true
done
run_row the-probe-list setup_matrix_probe_list
"""


@dataclasses.dataclass(frozen=True)
class Matrix:
    """The real harness and cell framework in a checkout of their own, and the caller's home, root and temp root."""

    base: Path
    outer_tools: RecordingShims

    @property
    def harness(self) -> Path:
        return self.base / "checkout/team/scripts/harness"

    @property
    def temp(self) -> Path:
        return self.base / "temp"

    @property
    def cells(self) -> list[Path]:
        """The scratch folder of each cell still on disk."""
        return sorted(self.temp.glob("harness/setup-matrix-check/run.*/cells/*"))

    @property
    def calls(self) -> list[tuple[str, str]]:
        """Each call of install.sh or an installed script: the root it ran for, and the script with its arguments."""
        log = self.base / "calls"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [(line.split("|", 1)[0], line.split("|", 1)[1]) for line in lines]

    def outside(self) -> dict[Path, bytes | None]:
        """Every path outside the temp root, with the content of each file, the call logs left out."""
        logs = {self.base / "calls", self.outer_tools.bin_dir / ".calls"}
        return {
            path: path.read_bytes() if path.is_file() else None
            for path in self.base.rglob("*")
            if self.temp not in (path, *path.parents) and path not in logs
        }

    def run(self, *args: str) -> BashResult:
        env = build_scrubbed_env(
            home_dir=self.base / "home",
            extra_path_dirs=[self.outer_tools.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.base / "live-root"),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
                "PGAI_PROJECT_NAME": "live-project",
                "PGAI_TASKS_DIR": str(self.base / "live-root/tasks"),
            },
        )
        return run_bash(self.base, f'bash "{self.harness}/setup-matrix-check.sh" {" ".join(args)}', base_env=env)


@pytest.fixture
def matrix(tmp_path: Path, recording_shims: RecordingShims) -> Matrix:
    found = Matrix(tmp_path, recording_shims)
    libs = found.harness / "lib"
    libs.mkdir(parents=True)
    shutil.copy(SCRIPTS / "harness/setup-matrix-check.sh", found.harness)
    (found.harness.parent / "lib").symlink_to(SCRIPTS / "lib")
    for real in (SCRIPTS / "harness/lib").iterdir():
        if real.name.startswith("setup-matrix-cells-") and real.name != "setup-matrix-cells-plain.sh":
            (libs / real.name).touch()  # the other rows: none, but for the ones below
        else:
            (libs / real.name).symlink_to(real)
    (libs / "setup-matrix-cells-roots.sh").write_text(_CELLS, encoding="utf-8")
    calls = str(tmp_path / "calls")
    checkout = tmp_path / "checkout"
    (checkout / "install.sh").write_text(_INSTALL.replace("CALLS", f"'{calls}'"), encoding="utf-8")
    (checkout / "installed-script").write_text(_INSTALLED.replace("CALLS", f"'{calls}'"), encoding="utf-8")
    (checkout / "installed-script").chmod(0o755)
    for folder in ("home", "live-root", "temp"):
        (tmp_path / folder).mkdir()
    (tmp_path / "live-root/kanban.cfg").write_text("[project]\n", encoding="utf-8")
    for tool in STUBBED_TOOLS:
        recording_shims.add(tool)
    return found


@pytest.mark.rule("TEST-26")
def test_each_cell_gets_its_own_install_and_nothing_outside_the_scratch_folder_changes(matrix):
    before = matrix.outside()
    done = matrix.run("--cell", "plain", "--cell", "second")
    assert done.returncode == 0, done.stdout
    installs = [Path(root) for root, call in matrix.calls if call == "install.sh"]
    assert [root.parents[1].name for root in installs] == ["plain", "second"]
    assert all(root.is_relative_to(matrix.temp) for root in installs)
    assert (str(installs[0]), "wake.sh --agent=pm") in matrix.calls
    assert matrix.outside() == before
    assert matrix.outer_tools.calls == []


@pytest.mark.rule("TEST-26")
def test_every_row_of_the_matrix_runs_the_same_probe_list(tmp_path):
    checkout = tmp_path / "checkout"
    (checkout / "release-notes").mkdir(parents=True)
    (checkout / "release-notes/PUBLISHED").write_text("v1.0.0\n", encoding="utf-8")
    (checkout / "VERSION").write_text("v1.1.0\n", encoding="utf-8")
    (checkout / "team").symlink_to(SCRIPTS.parent)
    extra_env = {"SETUP_MATRIX_REPO_ROOT": str(checkout), "CELLS": str(tmp_path / "cells")}

    done = run_bash(tmp_path, _REAL_ROWS, base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=extra_env))

    assert done.returncode == 0, done.stderr
    probes: dict[str, list[str]] = {}
    for row, _, probe in (line.partition("|") for line in done.stdout.splitlines()):
        probes.setdefault(row, []).extend([probe] if probe else [])
    listed = probes.pop("the-probe-list")
    assert {"create-project", "intake", "wake-pm", "halt", "dashboard-create"} <= set(listed)
    assert len(probes) > 1
    without = {
        row for row, ran in probes.items() if not any(ran[at : at + len(listed)] == listed for at in range(len(ran)))
    }
    # As the harness documents its rows: under the old python3 every later command must refuse to run.
    assert without == {"old-python"}, done.stderr


@pytest.mark.rule("TEST-26")
def test_provider_container_and_crontab_calls_of_a_cell_reach_its_stubs_only(matrix):
    done = matrix.run("--cell", "tools", "--keep")
    assert done.returncode == 0, done.stdout
    (cell,) = matrix.cells
    assert {log.stem for log in (cell / "stub-logs").iterdir()} == set(STUBBED_TOOLS)
    assert matrix.outer_tools.calls == []


@pytest.mark.rule("TEST-26")
def test_a_cell_sees_none_of_the_callers_kanban_settings(matrix):
    done = matrix.run("--cell", "environment", "--keep")
    assert done.returncode == 0, done.stdout
    (seen,) = (matrix.cells[0] / "probes").iterdir()
    environment = dict(line.split("=", 1) for line in seen.read_text(encoding="utf-8").splitlines() if "=" in line)
    assert {name for name, value in environment.items() if "live-" in value} == set()
    for name in ("HOME", "PGAI_AGENT_KANBAN_ROOT_PATH", "PGAI_AGENT_KANBAN_TEMP_DIR"):
        assert Path(environment[name]).is_relative_to(matrix.cells[0])


@pytest.mark.rule("TEST-26")
def test_an_unknown_cell_name_is_refused_before_anything_runs(matrix):
    done = matrix.run("--cell", "plain", "--cell", "nosuch")
    assert done.returncode == 2
    assert "nosuch" in done.stderr
    assert done.stdout == ""
    assert matrix.calls == []
    assert list(matrix.temp.iterdir()) == []


@pytest.mark.rule("TEST-26")
@pytest.mark.parametrize(
    ("args", "exit_code", "kept"),
    [(["environment"], 0, []), (["broken"], 1, []), (["environment", "--keep"], 0, ["environment"])],
    ids=["after a pass", "after a failure", "with --keep"],
)
def test_scratch_folders_are_removed_unless_told_to_keep_them(matrix, args, exit_code, kept):
    done = matrix.run("--cell", *args)
    assert done.returncode == exit_code
    assert [cell.name for cell in matrix.cells] == kept
    for cell in matrix.cells:
        assert str(cell) in done.stdout
