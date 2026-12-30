"""Tests of tests/fixtures/installer_box.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.installer_box import (
    CRONTAB,
    build_existing_install,
    build_source_tree,
    changed_operator_files,
    file_bytes,
    make_installer_box,
    stale_seeded_templates,
)

pytestmark = pytest.mark.rule("TEST-29")


def test_a_command_in_the_box_sees_the_boxes_root_home_and_crontab(tmp_path: pathlib.Path):
    box = make_installer_box(tmp_path / "box")

    result = box.run(
        'bash -c \'echo "$PGAI_AGENT_KANBAN_ROOT_PATH" "$HOME"; "$PGAI_CRONTAB_CMD" -l; crontab new.txt || true\''
    )

    assert result.stdout == f"{box.root} {box.home}\n{CRONTAB}"
    assert box.crontab.calls == [["-l"], ["new.txt"]]
    assert not box.root.exists()


def test_a_changed_operator_file_of_an_existing_install_is_named(tmp_path: pathlib.Path):
    root = build_existing_install(make_installer_box(tmp_path / "box"), "v1.2.3")
    before = file_bytes(root)
    assert before["VERSION"] == b"v1.2.3\n"
    assert changed_operator_files(before, file_bytes(root)) == []

    (root / "claude-env").write_text("rewritten\n", encoding="utf-8")
    (root / "secrets").unlink()

    assert changed_operator_files(before, file_bytes(root)) == ["claude-env", "secrets"]


def test_a_source_tree_holds_the_installers_and_the_templates_a_stale_install_lacks(tmp_path: pathlib.Path):
    tree = build_source_tree(tmp_path / "source", "v2.0.0")
    root = build_existing_install(make_installer_box(tmp_path / "box"))

    assert (tree / "VERSION").read_text(encoding="utf-8") == "v2.0.0\n"
    assert (tree / "install.sh").is_file() and (tree / "team/scripts/upgrade.sh").is_file()
    wrong = stale_seeded_templates(root, tree / "team/templates/project")
    assert len([line for line in wrong if line.endswith("is not the shipped template")]) == 4
