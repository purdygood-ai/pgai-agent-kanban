"""Tests of team/scripts/cm/promote_bundled_items.py: which bundled items a release closes."""

from __future__ import annotations

import importlib.util
import pathlib
import types

import pytest

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.release_items import add_fix_task, status_of
from tests.fixtures.release_items import sandbox as sandbox  # the fixture

SHIPPED = "v1.4.0"
SCRIPT = pathlib.Path(__file__).resolve().parents[4] / "scripts" / "cm" / "promote_bundled_items.py"


@pytest.fixture(scope="module")
def promoter() -> types.ModuleType:
    """The script, loaded as a module: scripts/ is no package."""
    spec = importlib.util.spec_from_file_location("promote_bundled_items", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def promote(promoter: types.ModuleType, sandbox: ArchiveSandbox, bundle: pathlib.Path) -> dict:
    project = sandbox.project_root
    return promoter.promote_bundle(bundle, SHIPPED, tasks_dir=project / "tasks", bugs_dir=project / "bugs")


@pytest.mark.rule("REL-13")
@pytest.mark.parametrize("kind", ["bug", "priority"])
def test_an_item_a_done_task_of_the_shipped_version_names_is_closed(promoter, sandbox, kind):
    item = getattr(sandbox, f"add_{kind}")(1, "running")
    add_fix_task(sandbox, 1, item, "DONE", SHIPPED)
    bundle = sandbox.add_requirement(SHIPPED, "running", bundled=[item])

    result = promote(promoter, sandbox, bundle)

    assert (status_of(item), status_of(bundle)) == ("done", "done")
    assert result["carried_items"] == []


@pytest.mark.rule("REL-13")
@pytest.mark.parametrize(
    ("state", "version"),
    [
        pytest.param(None, None, id="no-task-names-it"),
        pytest.param("WONT-DO", SHIPPED, id="its-task-was-withdrawn"),
        pytest.param("BACKLOG", SHIPPED, id="its-task-is-unfinished"),
        pytest.param("DONE", "v1.3.0", id="its-done-task-is-another-releases"),
    ],
)
def test_an_item_without_a_done_task_of_the_shipped_version_is_carried(
    promoter, sandbox, capsys: pytest.CaptureFixture, state, version
):
    item = sandbox.add_bug(1, "running")
    if state:
        add_fix_task(sandbox, 1, item, state, version)
    bundle = sandbox.add_requirement(SHIPPED, "running", bundled=[item])

    result = promote(promoter, sandbox, bundle)

    assert status_of(item) == "running"
    assert result["carried_items"] == [item.name]
    assert item.name in capsys.readouterr().out
    assert status_of(bundle) == "done"


@pytest.mark.rule("REL-13")
def test_a_missing_item_file_is_reported_and_the_rest_of_the_bundle_still_closes(
    promoter, sandbox, capsys: pytest.CaptureFixture
):
    missing, item = sandbox.add_bug(1, "running"), sandbox.add_bug(2, "running")
    add_fix_task(sandbox, 1, item, "DONE", SHIPPED)
    bundle = sandbox.add_requirement(SHIPPED, "running", bundled=[missing, item])
    missing.unlink()

    promote(promoter, sandbox, bundle)

    assert str(missing) in capsys.readouterr().out
    assert not missing.exists()
    assert (status_of(item), status_of(bundle)) == ("done", "done")


@pytest.mark.rule("REL-13")
def test_a_status_heading_in_a_code_block_is_never_the_one_rewritten(promoter, sandbox):
    item = sandbox.add_bug(1, "running")
    sample = "```markdown\n## Status\nrunning\n```\n\n"
    own = item.read_text(encoding="utf-8")
    item.write_text(sample + own, encoding="utf-8")
    add_fix_task(sandbox, 1, item, "DONE", SHIPPED)
    bundle = sandbox.add_requirement(SHIPPED, "running", bundled=[item])

    promote(promoter, sandbox, bundle)

    assert item.read_text(encoding="utf-8") == sample + own.replace("## Status\nrunning\n", "## Status\ndone\n")


@pytest.mark.rule("REL-13")
def test_a_running_bug_outside_the_bundle_closes_only_when_a_done_task_of_the_release_names_it(promoter, sandbox):
    fixed, unfixed = sandbox.add_bug(1, "running"), sandbox.add_bug(2, "running")
    add_fix_task(sandbox, 1, fixed, "DONE", SHIPPED)
    bundle = sandbox.add_requirement(SHIPPED, "running", bundled=[])

    promote(promoter, sandbox, bundle)

    assert (status_of(fixed), status_of(unfixed)) == ("done", "running")


@pytest.mark.rule("REL-13")
def test_the_script_closes_the_items_the_task_folder_it_is_given_proves_fixed(
    promoter, sandbox, monkeypatch: pytest.MonkeyPatch
):
    fixed, unfixed = sandbox.add_priority(1, "running"), sandbox.add_priority(2, "running")
    add_fix_task(sandbox, 1, fixed, "DONE", SHIPPED)
    bundle = sandbox.add_requirement(SHIPPED, "running", bundled=[fixed, unfixed])
    folders = [str(sandbox.project_root / name) for name in ("tasks", "bugs")]
    monkeypatch.setattr("sys.argv", [str(SCRIPT), str(bundle), SHIPPED, *folders])

    assert promoter.main() == 0

    assert (status_of(fixed), status_of(unfixed), status_of(bundle)) == ("done", "running", "done")
