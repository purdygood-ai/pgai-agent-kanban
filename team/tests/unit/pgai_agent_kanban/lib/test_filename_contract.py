"""Tests of team/pgai_agent_kanban/lib/filename_contract.py."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.bundle_family import find_bundle_file
from pgai_agent_kanban.cm.unwind import unwind_rc
from pgai_agent_kanban.lib import filename_contract
from pgai_agent_kanban.lib.filename_contract import name_for_version, requirements_target
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.write import reset_item
from pgai_agent_kanban.task_status import read_section
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.throwaway_repo import ThrowawayRepo

NAME = "v0.3.0-big-feature.md"


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    "section",
    [
        pytest.param("", id="absent-or-empty"),
        pytest.param("vX.Y.Z", id="template-placeholder"),
        pytest.param("next", id="part-of-a-literal"),
        pytest.param("automatic", id="word-starting-with-a-literal"),
        pytest.param("the next one", id="plain-words"),
    ],
)
def test_a_section_that_names_no_version_takes_the_file_names_version(section: str) -> None:
    target = requirements_target(NAME, section)

    assert (target.kind, target.version) == (filename_contract.TARGET_FROM_NAME, "v0.3.0")


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    ("name", "section", "planned"),
    [
        pytest.param(NAME, "v0.3.0", "v0.3.0", id="repeats-the-name"),
        pytest.param(NAME, "0.3.0", "v0.3.0", id="repeats-the-name-without-the-v"),
        pytest.param(NAME, "v0.3.0 (moved)", "v0.3.0", id="repeats-the-name-with-a-remark"),
        pytest.param("BUG-0042-login-fails.md", "v0.4.0", "v0.4.0", id="name-without-a-version"),
    ],
)
def test_a_dotted_section_the_name_does_not_contradict_is_the_planned_version(
    name: str, section: str, planned: str
) -> None:
    target = requirements_target(name, section)

    assert (target.kind, target.version) == (filename_contract.TARGET_EXPLICIT, planned)


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize("section", ["auto", "next-patch"])
def test_the_literals_ask_for_the_next_free_patch_whatever_the_name_carries(section: str) -> None:
    target = requirements_target(NAME, section)

    assert (target.kind, target.version) == (filename_contract.TARGET_NEXT_PATCH, "")


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    "section",
    [
        pytest.param("v0.4.0", id="three-parts"),
        pytest.param("0.4.0", id="three-parts-without-the-v"),
        pytest.param("v0.4.0 (moved from v0.3.0)", id="three-parts-with-a-remark"),
        pytest.param("v0.4", id="two-parts"),
        pytest.param("1.2.3.4", id="four-parts"),
        pytest.param("v0.3", id="the-names-version-cut-short"),
    ],
)
def test_a_section_naming_another_version_than_the_name_is_a_mismatch(section: str) -> None:
    assert requirements_target(NAME, section).kind == filename_contract.TARGET_MISMATCH


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    ("name", "fix"), [(NAME, "v0.3.0"), ("BUG-0042-login-fails.md", "auto")], ids=["name-version", "no-name-version"]
)
def test_a_section_without_three_numbers_is_refused_as_written_and_its_reason_asks_for_the_section_to_be_set(
    capsys: pytest.CaptureFixture[str], name: str, fix: str
) -> None:
    status = filename_contract.main(["target", name, "V0.4 (soon)"])

    kind, section_version, _name_version, reason = capsys.readouterr().out.splitlines()
    assert (status, kind, section_version) == (0, filename_contract.TARGET_MISMATCH, "V0.4")
    assert "V0.4" in reason and "rename" not in reason
    assert filename_contract.target_fix(requirements_target(name, "v0.4").name_version) == fix


@pytest.mark.rule("INTAKE-08")
def test_the_refusal_key_and_the_reason_printed_for_bash_callers_name_both_versions(
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = filename_contract.main(["target", NAME, "v0.4.0"])

    kind, section_version, name_version, reason = capsys.readouterr().out.splitlines()
    assert status == 0
    assert filename_contract.TARGET_VERSION_MISMATCH == "requirements.target_version_mismatch"
    assert (kind, section_version, name_version) == (filename_contract.TARGET_MISMATCH, "v0.4.0", "v0.3.0")
    assert "v0.4.0" in reason and "v0.3.0" in reason


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    ("name", "version", "renamed"),
    [
        pytest.param(NAME, "v0.2.1", "v0.2.1-big-feature.md", id="another-version-is-swapped"),
        pytest.param(NAME, "v0.3.0", NAME, id="the-same-version-keeps-the-name"),
        pytest.param(
            "BUG-0042-Login-Fails.md", "v0.2.1", "v0.2.1-bug-0042-login-fails.md", id="no-version-gets-one-in-front"
        ),
    ],
)
def test_a_resolved_file_takes_its_version_into_its_name(name: str, version: str, renamed: str) -> None:
    result = name_for_version(name, version)

    assert result == renamed
    assert requirements_target(result, version).kind == filename_contract.TARGET_EXPLICIT


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize("name", [NAME, "BUG-0042-Login-Fails.md"], ids=["swapped-version", "version-in-front"])
def test_a_renamed_file_is_still_found_by_release_reset_and_cancel(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv("PGAI_AGENT_ROLE", raising=False)
    version = "v0.2.1"
    sandbox = ArchiveSandbox(tmp_path, active_rc=version, last_released="v0.2.0")
    (sandbox.project_root / "project.cfg").write_text(
        f"[project]\nbranch_prefix = ai_\ndev_tree_path = {throwaway_repo.tree}\npush_to_remote = false\n",
        encoding="utf-8",
    )
    (sandbox.project_root / "HALT").write_text("halted\n", encoding="utf-8")
    ctx = OpsContext(sandbox.root)
    renamed = sandbox.project_root / "requirements" / name_for_version(name, version)
    renamed.write_text("# A feature\n\n## Status\nrunning\n\n## Target Version\nauto\n", encoding="utf-8")

    assert find_bundle_file(str(renamed.parent), version) == str(renamed)

    reset_item(ctx, sandbox.project, version)
    assert read_section(renamed.read_text(encoding="utf-8"), "Status") == "open"

    unwind_rc(
        ctx, sandbox.project, version, confirm=True, temp_root=str(tmp_path / "backups"), out=[].append, err=[].append
    )
    assert not renamed.exists()  # the cancelled release's file is set aside under another name
