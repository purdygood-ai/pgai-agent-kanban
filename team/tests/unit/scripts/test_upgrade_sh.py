"""Tests of scripts/upgrade.sh: what it keeps, what it refuses, and when it migrates and stamps the version."""

from __future__ import annotations

import configparser
import dataclasses
import io
import os
import pathlib
import re
import shlex
import shutil
import sys
import tarfile
from collections.abc import Callable

import pytest

from tests.fixtures.installer_box import (
    CRONTAB,
    ROOT_TEMPLATES,
    InstallerBox,
    build_existing_install,
    build_source_tree,
    changed_operator_files,
    file_bytes,
    make_installer_box,
    scheduler_box_factory,  # noqa: F401 -- a fixture
    stale_seeded_templates,
    write_files,
)
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.repo_wake_lock import hold_lock, repo_lock
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, printed_remedy

_SCRIPTS = pathlib.Path(__file__).resolve().parents[3] / "scripts"

_INSTALLED = "v3.9.0"
_SHIPPED = "v4.0.0"
_MIGRATIONS_RUN = "migrations-run.txt"
# Records its own name and the VERSION it finds; fails while the root holds a file named for it.
_RECORDING_MIGRATION = f"""\
#!/usr/bin/env bash
set -euo pipefail
name="$(basename "$0" .sh)"
[[ ! -e "$PGAI_AGENT_KANBAN_ROOT_PATH/block-$name" ]] || exit 1
printf '%s at %s\\n' "$name" "$(cat "$PGAI_AGENT_KANBAN_ROOT_PATH/VERSION")" >> "$PGAI_AGENT_KANBAN_ROOT_PATH/{_MIGRATIONS_RUN}"
"""
_IN_RANGE = ["migrate_v3.9.0_to_v3.10.0", "migrate_v3.10.0_to_v4.0.0"]
_OUT_OF_RANGE = ["migrate_v3.8.0_to_v3.9.0", "migrate_v4.0.0_to_v4.0.1"]
_POSTURE_MIGRATION = "migrate_v3.5.6_to_v3.5.7.sh"


def _upgrade(box: InstallerBox, tree: pathlib.Path, *args: str) -> BashResult:
    command = ["bash", str(tree / "team/scripts/upgrade.sh"), *args, "--dev-tree", str(tree)]
    return box.run(shlex.join(command))


def _version(box: InstallerBox) -> str:
    return (box.root / "VERSION").read_text(encoding="utf-8").strip()


def _migrations_run(files: dict[str, bytes]) -> list[str]:
    return files.get(_MIGRATIONS_RUN, b"").decode().splitlines()


def _new_backups(box: InstallerBox, before: dict[str, bytes]) -> list[str]:
    """The pre-upgrade archives in the box's HOME that were not there, with these bytes, *before*."""
    now = file_bytes(box.home)
    return sorted(name for name in now if name.startswith("pgai-kanban-backup-") and before.get(name) != now[name])


def _warnings(text: str) -> list[str]:
    """The lines of *text* that carry the upgrade's WARNING label."""
    return [line for line in text.splitlines() if "WARNING:" in line]


def _backup(home: pathlib.Path, stamp: str, root_name: str) -> str:
    """Write a pre-upgrade backup archive of a root named *root_name*; the archive's file name."""
    name = f"pgai-kanban-backup-{stamp}.tar.gz"
    with tarfile.open(home / name, "w:gz") as archive:
        archive.addfile(tarfile.TarInfo(f"{root_name}/VERSION"), io.BytesIO())
    return name


@pytest.fixture(scope="module")
def source_tree(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """The module's one source tree, at v4.0.0, with four recording migrations and a shipped one."""
    tree = build_source_tree(tmp_path_factory.mktemp("upgrade") / "source", _SHIPPED)
    migrations = tree / "team/scripts/migrations"
    write_files(migrations, {f"{name}.sh": _RECORDING_MIGRATION for name in [*_IN_RANGE, *_OUT_OF_RANGE]})
    shutil.copy2(_SCRIPTS / "migrations" / _POSTURE_MIGRATION, migrations)
    return tree


@pytest.fixture
def box(tmp_path: pathlib.Path) -> InstallerBox:
    """The surroundings of one upgrade run, with no root yet."""
    return make_installer_box(tmp_path / "box")


@dataclasses.dataclass(frozen=True)
class UpgradeRun:
    """One upgrade run, and the root's files before and after it."""

    box: InstallerBox
    result: BashResult
    before: dict[str, bytes]
    after: dict[str, bytes]


@pytest.fixture(scope="module")
def forced_upgrade(
    source_tree: pathlib.Path,
    scheduler_box_factory: Callable[[], InstallerBox],  # noqa: F811
) -> UpgradeRun:
    """One `upgrade.sh --force`, with no terminal, over an install whose shipped files all differ."""
    box = scheduler_box_factory()
    root = build_existing_install(box, _INSTALLED)
    installed_only = "scripts/migrations/migrate_v3.9.0_to_v3.11.0.sh"
    write_files(root, {"roles/CODER.md": "edited\n", installed_only: _RECORDING_MIGRATION, ".install-id": "0123abcd\n"})
    for stamp in ("20250101-000000", "20250102-000000", "20250103-000000", "20250104-000000"):
        _backup(box.home, stamp, root.name)
    _backup(box.home, "20240101-000000", "another-root")
    (box.home / "pgai-kanban-backup-20250101-000000.keep.tar.gz").write_bytes(b"renamed by hand")
    # A wake lock its holder left behind when it ended, and one a wake let go: neither is a running wake.
    dead = ProcessHolder().dead_pid()
    write_files(root, {"locks/repo-wake-project-a.lock": f"holder=coder\npid={dead}\nop=wake-chain:project-a\ntask=T-1\n"})
    write_files(root, {"locks/repo-wake-project-b.lock": ""})
    before = file_bytes(root)
    result = _upgrade(box, source_tree, "--force")
    return UpgradeRun(box, result, before, file_bytes(root))


@pytest.fixture(scope="module")
def partial_upgrade(source_tree: pathlib.Path, tmp_path_factory: pytest.TempPathFactory) -> UpgradeRun:
    """One upgrade without --force and with no terminal, over an install whose role file was edited."""
    box = make_installer_box(tmp_path_factory.mktemp("partial") / "box")
    root = build_existing_install(box, _INSTALLED)
    write_files(root, {"roles/CODER.md": "edited\n"})
    before = file_bytes(root)
    result = _upgrade(box, source_tree, "--no-backup")
    return UpgradeRun(box, result, before, file_bytes(root))


@pytest.mark.rule("PROJ-05")
def test_a_forced_upgrade_keeps_every_operator_owned_file(forced_upgrade):
    assert forced_upgrade.after["roles/CODER.md"] != forced_upgrade.before["roles/CODER.md"]
    assert changed_operator_files(forced_upgrade.before, forced_upgrade.after) == []


@pytest.mark.rule("PROJ-05")
def test_a_forced_upgrade_keeps_the_install_id_that_names_the_install_in_its_temp_folders(forced_upgrade):
    assert forced_upgrade.after.get(".install-id") == forced_upgrade.before[".install-id"] == b"0123abcd\n"


@pytest.mark.rule("PROJ-05")
def test_an_upgrade_refreshes_the_template_beside_each_operator_file(source_tree, forced_upgrade):
    stale = [
        name
        for name, source in ROOT_TEMPLATES.items()
        if forced_upgrade.after[name] != (source_tree / source).read_bytes()
    ]
    assert stale == []


@pytest.mark.rule("PROJ-05")
def test_an_upgrade_refreshes_a_projects_seeded_templates_and_keeps_a_copy(source_tree, forced_upgrade):
    assert stale_seeded_templates(forced_upgrade.box.root, source_tree / "team/templates/project") == []


@pytest.mark.rule("PROJ-06")
def test_an_upgrade_refuses_a_dry_run_and_writes_nothing(source_tree, box):
    root = build_existing_install(box, _INSTALLED)
    before = file_bytes(root), file_bytes(box.home)

    result = _upgrade(box, source_tree, "--dry-run")

    assert result.returncode != 0
    assert "--dry-run" in result.stderr
    assert (file_bytes(root), file_bytes(box.home)) == before


@pytest.mark.rule("PROJ-07")
@pytest.mark.parametrize("files", [{}, {"notes.txt": "not an install\n"}], ids=["no-folder", "another-folder"])
def test_an_upgrade_refuses_a_target_that_is_no_install(source_tree, box, files):
    write_files(box.root, files)
    before = file_bytes(box.root), file_bytes(box.home), box.root.exists()

    result = _upgrade(box, source_tree)

    assert result.returncode != 0
    assert "install.sh" in result.stderr
    assert str(box.root) in result.stderr
    assert (file_bytes(box.root), file_bytes(box.home), box.root.exists()) == before


@pytest.mark.rule("PROJ-07")
def test_an_upgrade_without_a_version_refuses_an_older_tree_before_it_writes(source_tree, box):
    root = build_existing_install(box, "v10.0.0")
    before = file_bytes(root), file_bytes(box.home)

    result = _upgrade(box, source_tree, "--force")

    assert result.returncode != 0
    assert "upgrade.dev-tree-older-than-installed" in result.stderr
    assert _SHIPPED in result.stderr
    assert "v10.0.0" in result.stderr
    assert (file_bytes(root), file_bytes(box.home)) == before


@pytest.mark.rule("PROJ-07")
@pytest.mark.parametrize(
    "installed",
    ["v10.0.0", "ai_v10.0.0"],
)
def test_an_older_tree_known_by_its_prefixed_tag_is_refused(throwaway_repo, box, installed):
    build_source_tree(throwaway_repo.tree, _SHIPPED)
    (throwaway_repo.tree / "VERSION").unlink()
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "release")
    throwaway_repo.git("tag", "ai_v4.0.0")
    root = build_existing_install(box, installed)
    before = file_bytes(root)

    result = _upgrade(box, throwaway_repo.tree, "--force", "--no-backup")

    assert result.returncode != 0
    assert "upgrade.dev-tree-older-than-installed" in result.stderr, result.stderr
    assert "v4.0.0" in result.stderr and "v10.0.0" in result.stderr
    assert file_bytes(root) == before
    assert _version(box) == installed


@pytest.mark.rule("PROJ-07")
@pytest.mark.parametrize(
    ("installed", "narrated"),
    [("unknown-dev", "cannot order"), (f"ai_{_SHIPPED}", "")],
    ids=["no-version-in-the-file", "same-version-prefixed"],
)
def test_an_upgrade_without_a_version_goes_on_over_an_unordered_or_equal_install(
    source_tree, box, installed, narrated
):
    build_existing_install(box, installed)

    result = _upgrade(box, source_tree, "--force", "--no-backup")

    assert result.returncode == 0, result.stderr
    assert narrated in result.stdout + result.stderr
    assert _version(box) == _SHIPPED


@pytest.mark.rule("PROJ-07")
@pytest.mark.parametrize(("requested", "upgrades"), [("v2.2.0", False), ("v2.10.0", True)])
def test_a_named_version_is_ordered_against_a_prefixed_installed_version(throwaway_repo, box, requested, upgrades):
    build_source_tree(throwaway_repo.tree, "v2.2.0")
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "release")
    throwaway_repo.git("tag", "ai_v2.2.0")
    throwaway_repo.commit("VERSION", "v2.10.0\n")
    throwaway_repo.git("tag", "ai_v2.10.0")
    root = build_existing_install(box, "team_v2.3.0")
    shutil.copytree(throwaway_repo.tree / "team/scripts", root / "scripts", dirs_exist_ok=True)
    project_cfg = root / "projects/project-a/project.cfg"
    text = project_cfg.read_text(encoding="utf-8")
    project_cfg.write_text(text.replace("[project]\n", "[project]\nbranch_prefix = ai_\n"), encoding="utf-8")

    result = _upgrade(box, throwaway_repo.tree, requested, "--force", "--no-backup")

    if upgrades:
        assert result.returncode == 0, result.stderr
        assert _version(box) == "v2.10.0"
    else:
        assert result.returncode != 0
        assert "OLDER than the installed version 'v2.3.0'" in result.stderr, result.stderr
        assert _version(box) == "team_v2.3.0"


@pytest.mark.rule("PROJ-07")
@pytest.mark.parametrize("requested", ["v4.0.0", "ai_v4.0.0"])
def test_an_upgrade_to_a_named_version_takes_the_tag_with_or_without_its_prefix(throwaway_repo, box, requested):
    build_source_tree(throwaway_repo.tree, _SHIPPED)
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "release")
    throwaway_repo.git("tag", "ai_v4.0.0")
    throwaway_repo.commit("VERSION", "v5.0.0\n")
    root = build_existing_install(box, _INSTALLED)
    shutil.copytree(throwaway_repo.tree / "team/scripts", root / "scripts")
    project_cfg = root / "projects/project-a/project.cfg"
    text = project_cfg.read_text(encoding="utf-8")
    project_cfg.write_text(text.replace("[project]\n", "[project]\nbranch_prefix = ai_\n"), encoding="utf-8")

    result = _upgrade(box, throwaway_repo.tree, requested, "--force", "--no-backup")

    assert result.returncode == 0, result.stderr
    assert _version(box) == "v4.0.0"


@pytest.mark.rule("PROJ-08")
def test_a_partial_deposit_stops_before_the_migrations_and_the_version_stamp(partial_upgrade):
    assert partial_upgrade.result.returncode != 0
    assert partial_upgrade.after["roles/CODER.md"] == b"edited\n"
    assert partial_upgrade.after["VERSION"].decode() == f"{_INSTALLED}\n"
    assert _migrations_run(partial_upgrade.after) == []
    assert "team/roles" in partial_upgrade.result.stderr


@pytest.mark.rule("PROJ-08")
def test_the_command_a_partial_deposit_names_finishes_the_upgrade(partial_upgrade):
    remedy = printed_remedy(partial_upgrade.result.stderr, "upgrade.partial-deposit")

    result = partial_upgrade.box.run(f"bash -c {shlex.quote(remedy)}")

    assert result.returncode == 0, result.stderr
    assert _version(partial_upgrade.box) == _SHIPPED
    assert _migrations_run(file_bytes(partial_upgrade.box.root)) == [f"{name} at {_INSTALLED}" for name in _IN_RANGE]


@pytest.mark.rule("PROJ-08")
def test_the_command_a_partial_deposit_of_a_named_version_names_asks_for_that_version(throwaway_repo, box):
    build_source_tree(throwaway_repo.tree, _SHIPPED)
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "release")
    throwaway_repo.git("tag", _SHIPPED)
    throwaway_repo.commit("VERSION", "v5.0.0\n")
    root = build_existing_install(box, _INSTALLED)
    write_files(root, {"roles/CODER.md": "edited\n"})

    result = _upgrade(box, throwaway_repo.tree, _SHIPPED, "--no-backup")

    assert result.returncode != 0
    assert _version(box) == _INSTALLED
    # Without the version the command would lay down the newer tree the checkout is at.
    assert _SHIPPED in shlex.split(printed_remedy(result.stderr, "upgrade.partial-deposit"))


@pytest.mark.rule("PROJ-08")
def test_an_upgrade_runs_each_migration_in_range_once_and_only_then_stamps_the_version(forced_upgrade):
    assert _migrations_run(forced_upgrade.after) == [f"{name} at {_INSTALLED}" for name in _IN_RANGE]
    assert forced_upgrade.after["VERSION"].decode() == f"{_SHIPPED}\n"


@pytest.mark.rule("PROJ-08")
def test_a_failed_migration_keeps_the_old_version_and_runs_again_on_the_next_upgrade(source_tree, box):
    root = build_existing_install(box, _INSTALLED)
    block = root / f"block-{_IN_RANGE[1]}"
    block.touch()

    failed = _upgrade(box, source_tree, "--force", "--no-backup")

    assert failed.returncode != 0
    assert _version(box) == _INSTALLED
    assert _migrations_run(file_bytes(root)) == [f"{_IN_RANGE[0]} at {_INSTALLED}"]

    block.unlink()
    again = _upgrade(box, source_tree, "--force", "--no-backup")

    assert again.returncode == 0, again.stderr
    assert _migrations_run(file_bytes(root))[-1] == f"{_IN_RANGE[1]} at {_INSTALLED}"
    assert _version(box) == _SHIPPED


@pytest.mark.rule("PROJ-08")
def test_an_upgrade_keeps_each_projects_ship_posture(source_tree, box):
    root = build_existing_install(box, "v3.5.6")
    add_registered_project(root, "confirmed")
    # What each ran under before: always by default, but matrix where the project pushes and never confirmed it.
    posture_before = {"project-a": "matrix", "project-b": "always", "confirmed": "always"}
    project_b = root / "projects/project-b/project.cfg"
    text = project_b.read_text(encoding="utf-8")
    project_b.write_text(text.replace("[project]\n", "[project]\npush_to_remote = false\n"), encoding="utf-8")
    with (root / "projects/confirmed/project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[release]\nship_posture_confirm_remote = true\n")

    result = _upgrade(box, source_tree, "--force", "--no-backup")

    assert result.returncode == 0, result.stderr
    posture_after = {}
    for project in posture_before:
        settings = configparser.ConfigParser(interpolation=None)
        settings.read([root / "kanban.cfg", root / "projects" / project / "project.cfg"], encoding="utf-8")
        posture_after[project] = settings.get("release", "ship_posture", fallback="matrix")
    assert posture_after == posture_before


@pytest.mark.rule("PROJ-08")
def test_a_forced_upgrade_with_no_terminal_finishes_without_a_shell_error(forced_upgrade):
    assert forced_upgrade.result.returncode == 0, forced_upgrade.result.stderr
    assert "/dev/tty" not in forced_upgrade.result.stderr


@pytest.mark.rule("PROJ-08")
def test_an_upgrade_prunes_this_roots_older_backups_to_the_newest_three(forced_upgrade):
    kept = {path.name for path in forced_upgrade.box.home.glob("pgai-kanban-backup-*")}
    others = {
        "pgai-kanban-backup-20250103-000000.tar.gz",
        "pgai-kanban-backup-20250104-000000.tar.gz",
        "pgai-kanban-backup-20240101-000000.tar.gz",
        "pgai-kanban-backup-20250101-000000.keep.tar.gz",
    }
    assert others <= kept
    assert [re.sub(r"\d{8}-\d{6}", "NEW", name) for name in kept - others] == ["pgai-kanban-backup-NEW.tar.gz"]


@pytest.mark.rule("PROJ-25")
def test_the_summary_of_a_finished_upgrade_points_to_the_strict_settings_note(forced_upgrade):
    (line,) = [line for line in forced_upgrade.result.stdout.splitlines() if "Settings are read more strictly" in line]
    named = [pathlib.Path(word.rstrip(".")) for word in line.split() if word.rstrip(".").endswith("HOW_TO.md")]
    assert len(named) == 1 and named[0].is_file(), line


# --- a running wake ------------------------------------------------------------


@pytest.mark.rule("PROJ-23")
def test_an_upgrade_with_no_running_wake_warns_of_none(forced_upgrade):
    assert forced_upgrade.result.returncode == 0, forced_upgrade.result.stderr
    assert _warnings(forced_upgrade.result.stdout + forced_upgrade.result.stderr) == []
    assert "halt-global.sh" not in forced_upgrade.result.stdout + forced_upgrade.result.stderr


@pytest.mark.rule("PROJ-23")
def test_an_upgrade_names_a_running_wake_once_and_goes_on(source_tree, box, process_holder, tmp_path):
    root = build_existing_install(box, _INSTALLED)
    task = "CODER-001-add-login"
    wake = hold_lock(process_holder, tmp_path, repo_lock(root), holder="coder", op="wake-chain:project-a", task=task)
    batch = root / "locks/wake-batch-coder-project-a.lock"
    hold_lock(process_holder, tmp_path, batch, holder="wake-batch", op="wake-batch-guard:coder:project-a")
    # An archive run holds project-b's lock: only a wake chain counts.
    archive = hold_lock(process_holder, tmp_path, repo_lock(root, "project-b"), holder="archive", op="archive:project-b")
    locks_before = file_bytes(root / "locks")

    result = _upgrade(box, source_tree, "--force", "--no-backup")

    assert result.returncode == 0, result.stderr
    warned = _warnings(result.stderr)
    assert _warnings(result.stdout) == []
    assert sum(line.count("project-a") for line in warned) == 1, warned
    assert task in warned[0] and str(wake.pid) in warned[0], warned
    assert "project-b" not in "\n".join(warned)
    assert any("halt-global.sh" in line for line in warned), warned
    assert file_bytes(root / "locks") == locks_before
    assert wake.poll() is None and archive.poll() is None
    assert _version(box) == _SHIPPED
    assert _migrations_run(file_bytes(root)) == [f"{name} at {_INSTALLED}" for name in _IN_RANGE]


@pytest.mark.rule("PROJ-23")
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of mode 000")
def test_a_wake_lock_with_no_task_or_no_readable_record_names_its_project_before_the_deposit(
    source_tree, box, process_holder, tmp_path
):
    root = build_existing_install(box, _INSTALLED)
    wake = hold_lock(process_holder, tmp_path, repo_lock(root), holder="coder", op="wake-chain:project-a", task="none")
    unreadable = repo_lock(root, "project-b")
    unreadable.write_text("holder=coder\npid=1\nop=wake-chain:project-b\ntask=T-2\n", encoding="utf-8")
    unreadable.chmod(0)
    try:
        result = box.run(shlex.join(["bash", str(source_tree / "team/scripts/upgrade.sh"), "--force", "--no-backup",
                                     "--dev-tree", str(source_tree)]) + " 2>&1")
    finally:
        unreadable.chmod(0o644)

    assert result.returncode == 0, result.stdout
    lines = result.stdout.splitlines()
    warned = [index for index, line in enumerate(lines) if "WARNING:" in line]
    replaced = [index for index, line in enumerate(lines) if "Upgraded:" in line]
    assert warned and replaced and max(warned) < min(replaced), result.stdout
    named = lines[warned[0]]
    assert "project-a" in named and str(wake.pid) in named and "project-b" in named, named
    assert "none" not in named and "T-2" not in named, named
    assert _version(box) == _SHIPPED


# --- the pre-upgrade backup ----------------------------------------------------


def _tagged_tree(throwaway_repo, version: str) -> pathlib.Path:
    """The throwaway repository holding a source tree at *version*, committed and tagged with it."""
    build_source_tree(throwaway_repo.tree, version)
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "release")
    throwaway_repo.git("tag", version)
    return throwaway_repo.tree


@pytest.mark.rule("PROJ-24")
@pytest.mark.parametrize(
    ("installed", "requested", "refusal", "flags"),
    [
        (_SHIPPED, _SHIPPED, "upgrade.same-version-relay", ()),
        ("v5.0.0", _SHIPPED, "OLDER than the installed version", ()),
        (_INSTALLED, "v9.9.9", "v9.9.9", ()),
        (_SHIPPED, _SHIPPED, "upgrade.same-version-relay", ("--no-backup",)),
    ],
    ids=["installed-version", "older-version", "no-such-tag", "no-backup"],
)
def test_an_upgrade_refused_before_the_deposit_removes_its_own_backup(
    throwaway_repo, box, installed, requested, refusal, flags
):
    tree = _tagged_tree(throwaway_repo, _SHIPPED)
    root = build_existing_install(box, installed)
    earlier = _backup(box.home, "20250101-000000", root.name)
    home_before = file_bytes(box.home)
    root_before = file_bytes(root)

    result = _upgrade(box, tree, requested, *flags)

    assert result.returncode == 1, result.stderr
    assert refusal in result.stderr
    assert "Restore with:" not in result.stderr
    assert _new_backups(box, home_before) == []
    assert (box.home / earlier).read_bytes() == home_before[earlier]
    assert file_bytes(root) == root_before
    after_refusal = result.stderr.split(refusal, 1)[1]
    if flags:
        assert "pgai-kanban-backup-" not in after_refusal
    else:
        assert len([line for line in after_refusal.splitlines() if "pgai-kanban-backup-" in line]) == 1


@pytest.mark.rule("PROJ-24")
def test_a_backup_that_tar_fails_to_write_is_not_left_behind(source_tree, box):
    build_existing_install(box, _INSTALLED)
    box.shims.add("tar", exit_code=2, stderr="tar: write error\n")
    home_before = file_bytes(box.home)

    result = _upgrade(box, source_tree, "--force")

    assert result.returncode == 2, result.stderr
    assert "Restore with:" not in result.stderr
    assert _new_backups(box, home_before) == []


@pytest.mark.rule("PROJ-24")
@pytest.mark.parametrize("stop", ["failed-migration", "partial-deposit"])
def test_an_upgrade_stopped_after_the_deposit_started_keeps_its_backup(source_tree, box, stop):
    root = build_existing_install(box, _INSTALLED)
    if stop == "failed-migration":
        (root / f"block-{_IN_RANGE[1]}").touch()
        flags = ("--force",)
    else:
        write_files(root, {"roles/CODER.md": "edited\n"})
        flags = ()
    home_before = file_bytes(box.home)

    result = _upgrade(box, source_tree, *flags)

    assert result.returncode != 0
    (kept,) = _new_backups(box, home_before)
    assert str(box.home / kept) in result.stderr
    assert "Restore with:" in result.stderr
    assert _version(box) == _INSTALLED


# --- the retired-files list ----------------------------------------------------


def _tree_retiring(source_tree: pathlib.Path, copy: pathlib.Path, *entries: str) -> pathlib.Path:
    """A copy of *source_tree* whose retired-files list holds *entries*."""
    shutil.copytree(source_tree, copy)
    write_files(copy, {"team/templates/retired-files.txt": "".join(f"{entry}\n" for entry in entries)})
    return copy


@pytest.mark.rule("CLEAN-13")
def test_an_upgrade_stops_on_a_bad_entry_of_the_retired_files_list(source_tree, tmp_path, box):
    tree = _tree_retiring(source_tree, tmp_path / "source", "../neighbor.txt", "GUIDE.md")
    root = build_existing_install(box, _INSTALLED)
    write_files(box.base, {"neighbor.txt": "outside the root\n"})
    write_files(root, {"GUIDE.md": "shipped once\n"})

    result = _upgrade(box, tree, "--force", "--no-backup")

    assert result.returncode != 0
    assert "../neighbor.txt" in result.stderr
    assert (box.base / "neighbor.txt").read_text(encoding="utf-8") == "outside the root\n"
    assert (root / "GUIDE.md").read_text(encoding="utf-8") == "shipped once\n"


@pytest.mark.rule("CLEAN-13")
def test_an_upgrade_moves_only_the_listed_files_into_retired_and_deletes_none(source_tree, tmp_path, box):
    listed = {"GUIDE.md": "shipped once\n", "guides/first.md": "shipped once\n"}
    # None lies in a folder the upgrade deposits into: a forced run moves files it does not ship out of those.
    unlisted = {"GUIDE.md.mine": "mine\n", "NOTES.md": "mine\n", "guides/first.md.mine": "mine\n"}
    tree = _tree_retiring(source_tree, tmp_path / "source", "# a comment", "", *listed, "never-installed.md")
    root = build_existing_install(box, _INSTALLED)
    write_files(root, listed | unlisted)

    result = _upgrade(box, tree, "--force", "--no-backup")

    assert result.returncode == 0, result.stderr
    after = {path: content.decode() for path, content in file_bytes(root).items() if path in listed | unlisted}
    assert after == unlisted
    (stamped,) = (root / "retired").iterdir()
    assert {path: content.decode() for path, content in file_bytes(stamped).items()} == listed


# --- the version stamp and the crontab -----------------------------------------


@pytest.mark.rule("PROJ-09")
def test_an_upgrade_that_skips_part_of_the_deposit_leaves_both_version_files_as_they_were(source_tree, box):
    root = build_existing_install(box, _INSTALLED)
    detail = f"{_INSTALLED}  deposit-sha=0123abc\n"
    write_files(root, {"roles/CODER.md": "edited\n", "VERSION_DETAIL": detail})

    result = _upgrade(box, source_tree, "--no-backup")

    assert result.returncode != 0
    assert (root / "roles/CODER.md").read_text(encoding="utf-8") == "edited\n"
    assert _version(box) == _INSTALLED
    assert (root / "VERSION_DETAIL").read_text(encoding="utf-8") == detail


@pytest.mark.rule("WAKE-08")
def test_an_upgrade_without_a_wake_tier_leaves_the_crontab_alone(forced_upgrade):
    assert (forced_upgrade.box.home / "crontab.txt").read_text(encoding="utf-8") == CRONTAB
    assert [args for args in forced_upgrade.box.crontab.calls if args != ["-l"]] == []


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize("tier", [None, "medium"], ids=["no-tier", "a-named-tier"])
def test_an_installed_schedule_changes_only_when_a_wake_tier_is_named(
    source_tree,
    scheduler_box_factory,  # noqa: F811
    tier,
):
    box = scheduler_box_factory()
    root = build_existing_install(box, _INSTALLED)
    marker = f"pgai-agent-kanban managed block: {root}"
    small = [
        f"# BEGIN {marker}",
        "# Tier: small",
        # The interpreter of this test run is new enough: the upgrade has no reason to repair this line.
        f"PATH={pathlib.Path(sys.executable).parent}:/usr/bin:/bin",
        f'*/5 * * * * "{root}/scripts/wake-batch.sh" --agent=pm --sleep=0 >> "{root}/logs/cron-pm.log" 2>&1',
        f"# END {marker}",
    ]
    crontab = box.home / "crontab.txt"
    crontab.write_text(CRONTAB + "\n".join(small) + "\n", encoding="utf-8")
    before = crontab.read_text(encoding="utf-8")

    result = _upgrade(box, source_tree, "--force", "--no-backup", *(["--wake-tier", tier] if tier else []))

    assert result.returncode == 0, result.stderr
    after = crontab.read_text(encoding="utf-8")
    assert CRONTAB in after
    pm_runs = [" ".join(line.split()[:5]) for line in after.splitlines() if "--agent=pm " in line]
    assert (after == before, pm_runs) == ((True, ["*/5 * * * *"]) if tier is None else (False, ["*/2 * * * *"]))
