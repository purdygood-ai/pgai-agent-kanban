"""Tests of team/scripts/overwatch-sweep.sh: the HALT flags, the firing lock and the error count."""

from __future__ import annotations

import pathlib
import re
import shutil

import pytest

from pgai_agent_kanban.overwatch.halt_provenance import provenance_lines
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

SCRIPTS = pathlib.Path(__file__).resolve().parents[3] / "scripts"


def _sweep(
    tmp_path: pathlib.Path, root: pathlib.Path, only: str, extra_path_dirs: tuple[pathlib.Path, ...] = ()
) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=extra_path_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash scripts/overwatch-sweep.sh --only {only}", base_env=env)


def _sweep_with_checks(tmp_path: pathlib.Path, root: pathlib.Path, **checks: str) -> BashResult:
    """Sweep *root* with *checks* (slug and module text) as the only check modules there are."""
    scripts = tmp_path / "tree/scripts"
    modules = scripts / "lib/overwatch-checks"
    modules.mkdir(parents=True)
    for name in ("config", "pgai_agent_kanban"):
        (tmp_path / "tree" / name).symlink_to(SCRIPTS.parent / name)
    for entry in (SCRIPTS / "lib").iterdir():
        if entry.name != modules.name:
            (scripts / "lib" / entry.name).symlink_to(entry)
    for slug, text in checks.items():
        (modules / f"check-{slug}.sh").write_text(text, encoding="utf-8")
    launcher = shutil.copy(SCRIPTS / "overwatch-sweep.sh", scripts)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash '{launcher}'", base_env=env)


def _files(root: pathlib.Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _rows(root: pathlib.Path, project: str) -> list[list[str]]:
    """The project's OVERWATCH action log, one list of fields per row."""
    log = root / "projects" / project / "overwatch" / "actions.log"
    return [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()]


def _use_dev_tree(root: pathlib.Path, project: str, tree: pathlib.Path) -> None:
    config = root / "projects" / project / "project.cfg"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("dev_tree_path = /dev/null", f"dev_tree_path = {tree}"), encoding="utf-8")


def _swept_and_errors(result: BashResult) -> tuple[int, int]:
    """The two counts of the sweep's last line: projects swept, errors."""
    swept, errors = re.findall(r"\d+", result.stderr.splitlines()[-1])
    return int(swept), int(errors)


# ---------------------------------------------------------------------------
# HALT flags
# ---------------------------------------------------------------------------


@pytest.mark.rule("OVW-01")
@pytest.mark.parametrize("flag", ["HALT", "HALT_OVERWATCH"])
def test_a_flag_in_the_kanban_root_stops_the_sweep_before_any_project_is_touched(tmp_path, two_project_root, flag):
    (two_project_root / flag).touch()
    before = _files(two_project_root)

    result = _sweep(tmp_path, two_project_root, "blocked-tasks")

    assert result.returncode == 0, result.stderr
    assert _files(two_project_root) == before


@pytest.mark.rule("OVW-01")
@pytest.mark.parametrize("halted", [True, False], ids=["under-a-project-halt", "with-no-halt"])
def test_a_project_halt_defers_the_repair_and_still_files_the_bug(tmp_path, two_project_root, throwaway_repo, halted):
    repo, project = throwaway_repo, two_project_root / "projects" / "project-a"
    _use_dev_tree(two_project_root, "project-a", repo.tree)
    (project / "bugs").mkdir()
    # A shipped release: its branch is a repair, deleting it.
    repo.git("branch", "rc/v0.2.0")
    repo.git("tag", "v0.2.0")
    repo.git("tag", "v0.1.0")
    # A branch whose work its tag does not hold: nothing to repair, a bug to file.
    repo.git("switch", "-q", "-c", "rc/v0.1.0")
    repo.commit("unreleased.txt", "work\n")
    repo.git("switch", "-q", "ai_main")
    if halted:
        (project / "HALT").touch()

    result = _sweep(tmp_path, two_project_root, "orphan-rc-branches")

    assert result.returncode == 0, result.stderr
    branches = repo.git("branch", "--list", "rc/*", "--format=%(refname:short)").splitlines()
    assert branches == (["rc/v0.1.0", "rc/v0.2.0"] if halted else ["rc/v0.1.0"])
    (bug,) = (project / "bugs").glob("BUG-*.md")
    assert "rc/v0.1.0" in bug.read_text(encoding="utf-8")
    assert (project / "HALT").exists() is halted


@pytest.mark.rule("OVW-01")
def test_a_decision_about_the_project_halt_itself_is_carried_out_under_that_halt(tmp_path, two_project_root):
    project = add_registered_project(two_project_root, "demo")
    with (project / "project.cfg").open("a", encoding="utf-8") as config:
        config.write("\n[overwatch]\nhalt_after_auto_resume = true\n")
    lines = provenance_lines("halt-after-promotion", "HALT-AFTER rc:v0.1.0 auto-promotion: drained")
    (project / "HALT").write_text("\n".join(["# HALT created by HALT-AFTER promotion", *lines, ""]), encoding="utf-8")

    result = _sweep(tmp_path, two_project_root, "block-triage")

    assert result.returncode == 0, result.stderr
    assert not (project / "HALT").exists()


@pytest.mark.rule("OVW-01")
@pytest.mark.parametrize("flag", ["HALT", "HALT_OVERWATCH"])
def test_a_flag_set_while_a_sweep_runs_lets_no_further_check_start(tmp_path, two_project_root, flag):
    ran = tmp_path / "ran"
    first = f"overwatch_check_first() {{ echo first >> '{ran}'; touch \"$KANBAN_ROOT/{flag}\"; }}\n"
    second = f"overwatch_check_second() {{ echo second >> '{ran}'; }}\n"

    result = _sweep_with_checks(tmp_path, two_project_root, first=first, second=second)

    assert result.returncode == 0, result.stderr
    # Not the second check of this project, nor any check of the next one.
    assert ran.read_text(encoding="utf-8").splitlines() == ["first"]


# ---------------------------------------------------------------------------
# One firing per project
# ---------------------------------------------------------------------------


@pytest.mark.rule("OVW-03")
def test_a_sweep_skips_the_project_another_firing_holds_and_sweeps_the_others(
    tmp_path, two_project_root, process_holder
):
    lock = two_project_root / "locks" / "overwatch-project-a.lock"
    held = tmp_path / "held"
    process_holder.start(["flock", str(lock), "bash", "-c", 'touch "$1"; read -r _', "firing", str(held)])
    wait_until(held.exists, what="the other firing's lock")

    result = _sweep(tmp_path, two_project_root, "blocked-tasks")

    assert result.returncode == 0, result.stderr
    assert [row[3] for row in _rows(two_project_root, "project-a")] == ["firing-skipped:lock-held"]
    assert "sweep-end" in [row[3] for row in _rows(two_project_root, "project-b")]


# ---------------------------------------------------------------------------
# The error count
# ---------------------------------------------------------------------------


def _remove_the_project_folder(project: pathlib.Path) -> None:
    project.rename(project.parent.parent / "moved-away")


def _leave_no_room_for_the_overwatch_folder(project: pathlib.Path) -> None:
    """A plain file where the folder belongs: every check that needs its state fails."""
    (project / "overwatch").rename(project / "overwatch-moved-away")
    (project / "overwatch").write_text("", encoding="utf-8")


@pytest.mark.rule("OVW-17")
@pytest.mark.parametrize(
    ("damage", "errors"),
    [
        pytest.param(None, 0, id="every-check-ok"),
        pytest.param(_remove_the_project_folder, 1, id="failed-sweep"),
        pytest.param(_leave_no_room_for_the_overwatch_folder, 1, id="failed-check"),
    ],
)
def test_the_last_line_counts_each_project_that_failed_as_an_error(tmp_path, two_project_root, damage, errors):
    if damage:
        damage(two_project_root / "projects" / "project-a")

    result = _sweep(tmp_path, two_project_root, "readme-bundled")

    assert _swept_and_errors(result) == (2, errors), result.stderr


@pytest.mark.rule("OVW-17")
@pytest.mark.parametrize(
    "module",
    [
        pytest.param("overwatch_check_broken() {\n", id="module-that-does-not-parse"),
        pytest.param("true\n", id="module-without-its-check"),
    ],
)
def test_a_check_that_could_not_run_makes_its_project_an_error(tmp_path, two_project_root, module):
    result = _sweep_with_checks(tmp_path, two_project_root, broken=module, sound="overwatch_check_sound() { :; }\n")

    assert _swept_and_errors(result) == (2, 2), result.stderr


@pytest.mark.rule("OVW-17")
def test_a_kanban_only_check_counts_only_for_the_kanbans_own_project(tmp_path, two_project_root):
    source = tmp_path / "kanban-source"
    for name in ("install.sh", "team/pgai_agent_kanban/__init__.py"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).touch()
    _use_dev_tree(two_project_root, "project-b", source)

    result = _sweep(tmp_path, two_project_root, "version-divergence")

    counted = {}
    for project in ("project-a", "project-b"):
        rows = {row[3]: row[5] for row in _rows(two_project_root, project)}
        ok, error = re.findall(r"\d+", rows["sweep-end"])[:2]
        counted[project] = (int(ok) + int(error), "version-divergence" in rows.get("check-not-applicable", ""))
    assert counted == {"project-a": (0, True), "project-b": (1, False)}
    assert _swept_and_errors(result) == (2, 0), result.stderr


@pytest.mark.rule("OVW-17")
def test_a_python_too_old_for_the_checks_is_never_reported_as_a_sweep_without_errors(
    tmp_path, two_project_root, recording_shims
):
    recording_shims.add("python3", stdout="Python 3.9.21\n")

    result = _sweep(tmp_path, two_project_root, "blocked-tasks", extra_path_dirs=(recording_shims.bin_dir,))

    assert result.returncode == 1, result.stderr
    assert "3.9.21" in result.stderr
    assert not re.search(r"\b0 error", result.stderr)
    assert not (two_project_root / "projects" / "project-a" / "logs" / "overwatch" / "sweep.log").exists()


# ---------------------------------------------------------------------------
# Disabled projects
# ---------------------------------------------------------------------------


@pytest.mark.rule("CFG-08")
def test_a_sweep_leaves_a_disabled_project_untouched_and_sweeps_the_others(tmp_path, two_project_root):
    registry = two_project_root / "projects.cfg"
    text = registry.read_text(encoding="utf-8")
    registry.write_text(text.replace("enabled=true", "enabled = false", 1), encoding="utf-8")
    before = _files(two_project_root / "projects" / "project-a")

    result = _sweep(tmp_path, two_project_root, "blocked-tasks")

    assert result.returncode == 0, result.stderr
    assert _files(two_project_root / "projects" / "project-a") == before
    assert not (two_project_root / "locks" / "overwatch-project-a.lock").exists()
    assert "sweep-end" in [row[3] for row in _rows(two_project_root, "project-b")]
