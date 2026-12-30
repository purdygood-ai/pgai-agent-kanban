"""Tests of install.sh: what it writes on a fresh root, and what it keeps and moves over an existing install."""

from __future__ import annotations

import dataclasses
import pathlib
import re
import shlex
from collections.abc import Callable

import pytest

from tests.fixtures.installer_box import (
    CRONTAB,
    OPERATOR_FILES,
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
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


@pytest.fixture(scope="module")
def source_tree(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """The module's one source tree, at v2.0.0. Read, never changed, by the tests."""
    return build_source_tree(tmp_path_factory.mktemp("installer") / "source", "v2.0.0")


@pytest.fixture
def box(tmp_path: pathlib.Path) -> InstallerBox:
    """The surroundings of one installer run, with no root yet."""
    return make_installer_box(tmp_path / "box")


# Files of no release this tree ships, by where they lie.
_ORPHANS = {
    "scripts/operator-tool.sh": "#!/bin/sh\necho mine\n",
    "scripts/lib/dropped_helper.sh": "# shipped by another release\n",
    "docs/dropped-guide.md": "# shipped by another release\n",
    "subagents/dropped-agent.md": "# shipped by another release\n",
    "SOP.md": "# shipped by another release\n",
}


# The operator's own files outside every list the installer keeps.
_OPERATOR_KEPT = {
    "my-notes.md": "# the operator's notes\n",
    "skills/claude/my-own-skill/SKILL.md": "---\nname: my-own-skill\ndescription: mine\n---\n",
}


# One file no release ships in each other folder the installer lays down.
_FOLDER_ORPHANS = {
    f"{folder}/dropped-file.md": f"# {folder}: shipped by another release\n"
    for folder in ("roles", "workflows/release", "pgai_agent_kanban", "templates", "config")
}


@dataclasses.dataclass(frozen=True)
class ForcedInstall:
    """One `install.sh --force` over an existing install, and the root's files before and after it."""

    box: InstallerBox
    result: BashResult
    before: dict[str, bytes]
    after: dict[str, bytes]
    decoy_marker: pathlib.Path


@pytest.fixture(scope="module")
def forced_install(
    source_tree: pathlib.Path,
    scheduler_box_factory: Callable[[], InstallerBox],  # noqa: F811
) -> ForcedInstall:
    """Install over an existing root once, from a folder that holds another pgai_agent_kanban package."""
    box = scheduler_box_factory()
    root = build_existing_install(box)
    write_files(root, _ORPHANS | _FOLDER_ORPHANS | _OPERATOR_KEPT)
    marker = box.base / "decoy-package-ran"
    decoy = box.base / "decoy"
    write_files(decoy, {"pgai_agent_kanban/__init__.py": f"open({str(marker)!r}, 'w').close()\n"})
    before = file_bytes(root)
    result = box.run(f"bash {source_tree}/install.sh --force", cwd=decoy)
    assert result.returncode == 0, result.stderr
    return ForcedInstall(box, result, before, file_bytes(root), marker)


@pytest.mark.rule("PROJ-05")
def test_a_forced_install_keeps_every_operator_owned_file(forced_install):
    assert changed_operator_files(forced_install.before, forced_install.after) == []


@pytest.mark.rule("PROJ-05")
def test_a_forced_install_refreshes_the_template_beside_each_operator_file(source_tree, forced_install):
    stale = [
        name
        for name, source in ROOT_TEMPLATES.items()
        if forced_install.after[name] != (source_tree / source).read_bytes()
    ]
    assert stale == []


@pytest.mark.rule("PROJ-05")
def test_a_forced_install_refreshes_a_projects_seeded_templates_and_keeps_a_copy(source_tree, forced_install):
    assert stale_seeded_templates(forced_install.box.root, source_tree / "team/templates/project") == []


@pytest.mark.rule("PROJ-05", "PROJ-14")
def test_a_forced_install_with_a_wake_tier_rewrites_the_schedule_and_keeps_a_copy(
    source_tree,
    scheduler_box_factory,  # noqa: F811
):
    box = scheduler_box_factory()
    root = build_existing_install(box)

    result = box.run(f"bash {source_tree}/install.sh --force --wake-tier medium")

    assert result.returncode == 0, result.stderr
    assert "# Tier: medium" in (root / "pseudocron.cfg").read_text(encoding="utf-8").splitlines()
    copies = [path.read_text(encoding="utf-8") for path in box.home.glob(".pseudocron.cfg.before-install-*.bak")]
    assert copies == [OPERATOR_FILES["pseudocron.cfg"]]
    crontab = (box.home / "crontab.txt").read_text(encoding="utf-8")
    assert CRONTAB in crontab
    assert f"{root}/scripts/wake" in crontab


@pytest.mark.rule("PROJ-06")
@pytest.mark.parametrize("over_an_install", [False, True], ids=["fresh-root", "forced-over-an-install"])
def test_a_dry_run_prints_what_it_would_install_and_writes_nothing(source_tree, box, over_an_install):
    box.shims.add("claude")
    if over_an_install:
        build_existing_install(box)
        write_files(box.root, _ORPHANS)
    before = file_bytes(box.root), file_bytes(box.home), box.root.exists()

    force = "--force" if over_an_install else ""
    result = box.run(
        f"bash {source_tree}/install.sh {force} --dry-run --wake-tier medium --add-claude-agents --add-claude-skills"
    )

    assert result.returncode == 0, result.stderr
    planned = "\n".join(line for line in (result.stdout + result.stderr).splitlines() if "[dry-run]" in line)
    for item in ("team/scripts", "team/roles", "docs/OPERATIONS.md", "kanban.cfg_example", "crontab", "pseudocron"):
        assert item in planned
    assert (file_bytes(box.root), file_bytes(box.home), box.root.exists()) == before
    assert not (box.home / ".claude").exists()
    assert [args for args in box.crontab.calls if args != ["-l"]] == []


def _naming(lines: list[str], name: str) -> list[str]:
    """The lines of *lines* that name the file *name* as a whole word."""
    return [line for line in lines if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", line)]


@pytest.mark.rule("PROJ-06")
def test_a_dry_run_names_the_config_files_a_fresh_install_writes(source_tree, box):
    before = file_bytes(box.home), box.root.exists()

    result = box.run(f"bash {source_tree}/install.sh --dry-run")

    assert result.returncode == 0, result.stderr
    output = (result.stdout + result.stderr).splitlines()
    planned = [line for line in output if "[dry-run]" in line or "(dry run)" in line]
    assert [name for name in ("shell-env", "kanban.cfg", "claude-env") if not _naming(planned, name)] == []
    dry_run_lines = [line for line in output if "[dry-run]" in line]
    assert [len(_naming(dry_run_lines, name)) for name in ("kanban.cfg", "claude-env")] == [1, 1]
    assert (file_bytes(box.home), box.root.exists()) == before


@pytest.mark.rule("PROJ-06")
def test_a_forced_dry_run_over_an_install_says_it_keeps_its_config_files(source_tree, box):
    root = build_existing_install(box)
    write_files(root, {"kanban.cfg": "# the operator's kanban.cfg\n"})
    before = file_bytes(root)

    result = box.run(f"bash {source_tree}/install.sh --force --dry-run")

    assert result.returncode == 0, result.stderr
    dry_run_lines = [line for line in (result.stdout + result.stderr).splitlines() if "[dry-run]" in line]
    for name in ("kanban.cfg", "claude-env"):
        assert [line for line in _naming(dry_run_lines, name) if "keep" in line], dry_run_lines
    assert file_bytes(root) == before


@pytest.mark.rule("PROJ-06")
def test_a_fresh_install_creates_its_config_files_from_their_examples(source_tree, box):
    result = box.run(f"bash {source_tree}/install.sh")

    assert result.returncode == 0, result.stderr
    for name in ("kanban.cfg", "claude-env"):
        assert (box.root / name).read_bytes() == (source_tree / f"{name}_example").read_bytes()


@pytest.mark.rule("PROJ-13")
def test_a_fresh_install_writes_a_shell_env_naming_the_installed_root(source_tree, box):
    box = dataclasses.replace(box, root=box.base / "kanban root")

    result = box.run(f"bash {source_tree}/install.sh")

    assert result.returncode == 0, result.stderr
    sourced = run_bash(
        box.base,
        f"source {shlex.quote(str(box.root / 'shell-env'))} && printenv PGAI_AGENT_KANBAN_ROOT_PATH",
        base_env=build_scrubbed_env(home_dir=box.home),
    )
    assert sourced.stdout == f"{box.root}\n"


@pytest.mark.rule("PROJ-13")
def test_a_fresh_install_never_rewrites_a_shell_env_already_there(source_tree, box):
    write_files(box.root, {"shell-env": OPERATOR_FILES["shell-env"]})

    result = box.run(f"bash {source_tree}/install.sh")

    assert result.returncode == 0, result.stderr
    assert (box.root / "scripts/upgrade.sh").is_file()
    assert (box.root / "shell-env").read_text(encoding="utf-8") == OPERATOR_FILES["shell-env"]


@pytest.mark.rule("PROJ-13")
def test_a_forced_install_never_rewrites_the_existing_shell_env(forced_install):
    assert forced_install.after["shell-env"].decode() == OPERATOR_FILES["shell-env"]


@pytest.mark.rule("PROJ-14")
def test_an_install_over_an_existing_one_refuses_and_names_the_upgrade(source_tree, box):
    root = build_existing_install(box)
    before = file_bytes(root)

    result = box.run(f"bash {source_tree}/install.sh")

    assert result.returncode != 0
    assert "upgrade.sh" in result.stderr
    assert str(root) in result.stderr
    assert file_bytes(root) == before


@pytest.mark.rule("WAKE-08")
def test_a_fresh_install_without_a_wake_tier_sets_the_small_schedule_beside_the_operators_jobs(
    source_tree,
    scheduler_box_factory,  # noqa: F811
):
    box = scheduler_box_factory()

    result = box.run(f"bash {source_tree}/install.sh")

    assert result.returncode == 0, result.stderr
    crontab = (box.home / "crontab.txt").read_text(encoding="utf-8")
    assert CRONTAB in crontab
    assert f"{box.root}/scripts/wake" in crontab
    for schedule in (crontab, (box.root / "pseudocron.cfg").read_text(encoding="utf-8")):
        assert re.findall(r"(?m)^# Tier: (\w+)", schedule) == ["small"]


@pytest.mark.rule("PROJ-14", "WAKE-08")
def test_a_forced_install_without_a_wake_tier_keeps_the_installed_schedule(forced_install):
    assert forced_install.after["pseudocron.cfg"].decode() == OPERATOR_FILES["pseudocron.cfg"]
    assert (forced_install.box.home / "crontab.txt").read_text(encoding="utf-8") == CRONTAB
    assert [args for args in forced_install.box.crontab.calls if args != ["-l"]] == []


@pytest.mark.rule("PROJ-14")
@pytest.mark.parametrize(
    "orphan",
    [
        "scripts/operator-tool.sh",
        "scripts/lib/dropped_helper.sh",
        "docs/dropped-guide.md",
        "subagents/dropped-agent.md",
        "SOP.md",
    ],
)
def test_a_forced_install_moves_a_file_the_tree_does_not_ship_into_retired(forced_install, orphan):
    assert orphan not in forced_install.after
    kept = [
        path for path in forced_install.after if re.fullmatch(rf"retired/\d{{8}}T\d{{6}}Z/{re.escape(orphan)}", path)
    ]
    assert [forced_install.after[path].decode() for path in kept] == [_ORPHANS[orphan]]
    output = forced_install.result.stdout + forced_install.result.stderr
    assert len([line for line in output.splitlines() if f"moved aside: {orphan} ->" in line]) == 1


@pytest.mark.rule("PROJ-14")
def test_a_forced_install_leaves_the_operators_own_root_file_and_skills_and_every_shipped_agent(
    source_tree, forced_install
):
    assert {path: forced_install.after.get(path) for path in _OPERATOR_KEPT} == {
        path: text.encode() for path, text in _OPERATOR_KEPT.items()
    }
    shipped = {f"subagents/{path.name}" for path in (source_tree / "subagents").iterdir()}
    assert sorted(shipped - set(forced_install.after)) == []


@pytest.mark.rule("PROJ-14")
def test_two_forced_installs_in_a_row_never_move_a_file_over_another(source_tree, box):
    root = build_existing_install(box)
    names = ("SOP.md", "subagents/dropped-agent.md")
    write_files(root, {name: "first\n" for name in names})
    first = box.run(f"bash {source_tree}/install.sh --force")
    write_files(root, {name: "second\n" for name in names})
    second = box.run(f"bash {source_tree}/install.sh --force")

    assert (first.returncode, second.returncode) == (0, 0), first.stderr + second.stderr
    after = file_bytes(root)
    for name in names:
        copies = [path for path in after if re.fullmatch(rf"(retired/\d{{8}}T\d{{6}}Z/)?{re.escape(name)}", path)]
        assert sorted(after[path].decode() for path in copies) == ["first\n", "second\n"], copies
        assert len(set(copies)) == 2


@pytest.mark.rule("PROJ-14")
def test_a_forced_install_retires_unshipped_files_from_every_folder_it_lays_down(forced_install):
    retired = {
        re.sub(r"^retired/\d{8}T\d{6}Z/", "", path): text.decode()
        for path, text in forced_install.after.items()
        if path.startswith("retired/")
    }
    assert [path for path in _FOLDER_ORPHANS if path in forced_install.after] == []
    assert {path: retired.get(path) for path in _FOLDER_ORPHANS} == _FOLDER_ORPHANS


@pytest.mark.rule("PROJ-14")
def test_a_forced_install_deletes_no_file_the_tree_does_not_ship(source_tree, forced_install):
    left = set(forced_install.after.values())
    lost = [
        path
        for path, text in forced_install.before.items()
        if text not in left
        and path not in ROOT_TEMPLATES
        and not (source_tree / "team" / path).exists()
        and not (source_tree / path).exists()
    ]
    assert lost == []


@pytest.mark.rule("PROJ-14")
def test_a_package_in_the_folder_the_install_starts_from_never_runs(source_tree, forced_install):
    assert not forced_install.decoy_marker.exists()
    package = "pgai_agent_kanban/__init__.py"
    assert forced_install.after[package] == (source_tree / "team" / package).read_bytes()


@pytest.mark.rule("PROJ-14")
def test_an_old_python_first_on_path_stops_a_forced_install_before_it_writes(source_tree, box):
    old_python = box.shims.add("python3", stdout="Python 3.9.18\n")
    root = build_existing_install(box)
    before = file_bytes(root)

    result = box.run(f"bash {source_tree}/install.sh --force")

    assert result.returncode != 0
    assert "python_version_guard.too_old" in result.stderr
    assert str(old_python.path) in result.stderr
    assert file_bytes(root) == before


@pytest.mark.rule("PROJ-09")
def test_an_install_that_leaves_a_differing_file_in_place_stamps_no_version(source_tree, box):
    write_files(box.root, {"roles/CODER.md": "the operator's own\n"})

    result = box.run(f"bash {source_tree}/install.sh")

    assert result.returncode == 1, result.stderr
    refusal = parse_error_contract(result.stderr)
    assert refusal is not None and refusal["error"] == "install.files-left-in-place", result.stderr
    assert "team/roles" in refusal["message"]
    assert refusal["remedy"].endswith(" --force")
    assert (box.root / "roles/CODER.md").read_text(encoding="utf-8") == "the operator's own\n"
    assert not (box.root / "VERSION").exists()
    assert not (box.root / "VERSION_DETAIL").exists()

    finished = box.run(f"bash -c {shlex.quote(refusal['remedy'])}")

    assert finished.returncode == 0, finished.stderr
    assert (box.root / "VERSION").read_text(encoding="utf-8").strip() == "v2.0.0"
    assert (box.root / "roles/CODER.md").read_bytes() == (source_tree / "team/roles/CODER.md").read_bytes()


@pytest.mark.rule("PROJ-09")
@pytest.mark.parametrize("identical_file", [False, True], ids=["empty-folder", "identical-shipped-file"])
def test_an_install_without_a_terminal_that_skipped_nothing_stamps_its_version(source_tree, box, identical_file):
    if identical_file:
        write_files(box.root, {"docs/OPERATIONS.md": (source_tree / "docs/OPERATIONS.md").read_text(encoding="utf-8")})

    result = box.run(f"bash {source_tree}/install.sh")

    assert result.returncode == 0, result.stderr
    assert (box.root / "VERSION").read_text(encoding="utf-8").strip() == "v2.0.0"
