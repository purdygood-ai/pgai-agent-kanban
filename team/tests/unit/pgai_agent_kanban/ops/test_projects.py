"""pgai_agent_kanban/ops/projects.py: what removing a project leaves behind, the next steps a new project gets, and the
registry lines adding and removing a project keep."""

from __future__ import annotations

import pathlib
import shlex
import subprocess

import pytest

from pgai_agent_kanban.lib.push_decision import push_to_remote_decision
from pgai_agent_kanban.ops import projects
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import IoError
from tests.fixtures.project_scripts import settings


def _guard_record(root: pathlib.Path, agent: str, project: str) -> pathlib.Path:
    """Write the guard record a batch of *agent* for *project* leaves when it ends."""
    record = root / "locks" / f"wake-batch-{agent}-{project}.record"
    record.write_text(
        f"holder=wake-batch\npid=1\nop=wake-batch:{agent}:{project}\ntask=none\n",
        encoding="utf-8",
    )
    return record


@pytest.mark.rule("WAKE-04")
def test_only_a_forced_removal_deletes_a_removed_projects_guard_records(two_project_root):
    ctx = OpsContext(kanban_root=two_project_root)
    own = [_guard_record(two_project_root, agent, "project-a") for agent in ("coder", "cm")]
    other = _guard_record(two_project_root, "coder", "project-b")

    projects.remove_project(ctx, "project-a")
    assert [record for record in own if not record.exists()] == []

    projects.remove_project(ctx, "project-a", force=True)
    assert [record for record in own if record.exists()] == []
    assert other.exists()


@pytest.fixture
def temp_root(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """The temp root of the test's install, holding a folder of each kind ``temp_dir`` can name."""
    path = tmp_path / "temp"
    for folder in ("app_work/doc", "team a/scratch/doc", "shared/x", "projects/project-a/work", "projects/web"):
        (path / folder).mkdir(parents=True)
        (path / folder / "notes.txt").write_text("notes\n", encoding="utf-8")
    (path / "pollution" / "CODER-20260101-001-x").mkdir(parents=True)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "notes.txt").write_text("notes\n", encoding="utf-8")
    (path / "outlink").symlink_to(tmp_path / "out")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(path))
    return path


def _set_temp_dir(root: pathlib.Path, project: str, value: str) -> None:
    cfg = root / "projects" / project / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("[project]\n", f"[project]\ntemp_dir = {value}\n", 1))


def _files(parent: pathlib.Path) -> set[str]:
    return {str(path.relative_to(parent)) for path in parent.rglob("*") if path.is_file()}


@pytest.mark.rule("PROJ-03")
@pytest.mark.parametrize("folder", ["app_work", "team a/scratch"])
def test_a_forced_removal_deletes_and_names_the_folder_the_projects_temp_dir_names(
    two_project_root, temp_root, capsys, folder
):
    ctx = OpsContext(kanban_root=two_project_root)
    _set_temp_dir(two_project_root, "project-a", folder)

    projects.remove_project(ctx, "project-a")
    assert (temp_root / folder / "doc").is_dir()

    capsys.readouterr()
    projects.remove_project(ctx, "project-a", force=True)
    assert not (temp_root / folder).exists()
    assert (temp_root / folder).parent.is_dir()
    assert f"deleted: {temp_root / folder}" in capsys.readouterr().out


@pytest.mark.rule("PROJ-03")
@pytest.mark.parametrize(("own", "other"), [("shared", "shared"), ("app_work", "."), ("shared/x", "shared")])
def test_a_temp_dir_folder_another_project_shares_stays_until_that_project_is_removed(
    two_project_root, temp_root, own, other
):
    ctx = OpsContext(kanban_root=two_project_root)
    _set_temp_dir(two_project_root, "project-a", own)
    _set_temp_dir(two_project_root, "project-b", other)

    projects.remove_project(ctx, "project-a", force=True)
    assert _files(temp_root / own)

    projects.remove_project(ctx, "project-b", force=True)
    assert (temp_root / own).exists() == (other == ".")


@pytest.mark.rule("PROJ-03")
@pytest.mark.parametrize(
    "folder",
    [None, ".", "projects", "projects/web", "../out", "outlink", "nothere", "pollution"],
    ids=["no temp_dir", "temp root", "projects", "under projects", "outside", "link out", "missing", "kanban name"],
)
def test_a_temp_dir_that_is_not_the_projects_alone_deletes_nothing_beside_the_default_subtree(
    two_project_root, temp_root, folder
):
    if folder is not None:
        _set_temp_dir(two_project_root, "project-a", folder)
    before = _files(temp_root.parent)

    projects.remove_project(OpsContext(kanban_root=two_project_root), "project-a", force=True)
    gone = before - _files(temp_root.parent)
    assert {path.split("/")[0] for path in gone} == {"kanban_two_project", "temp"}
    assert {path for path in gone if path.startswith("temp/")} == {"temp/projects/project-a/work/notes.txt"}
    assert (temp_root / "pollution").is_dir()


TEAM = pathlib.Path(__file__).resolve().parents[4]


def _next_steps(capsys: pytest.CaptureFixture[str]) -> str:
    """The "Next steps" create_project printed to stdout, from that heading on."""
    out = capsys.readouterr().out
    assert "Next steps:\n" in out, out
    return out.split("Next steps:\n", 1)[1]


def _create(root: pathlib.Path, **values: str) -> pathlib.Path:
    """Create project ``demo`` under *root* with *values*; its project.cfg."""
    projects.create_project(OpsContext(kanban_root=root), "demo", scripts_dir=TEAM / "scripts", **values)
    return root / "projects" / "demo" / "project.cfg"


@pytest.mark.rule("PROJ-22")
def test_a_project_created_with_a_dev_tree_and_no_remote_is_told_both_ways_to_its_base_branch(
    two_project_root, throwaway_repo, capsys
):
    # The dev tree's work branch is not the chain's base branch, so the printed command can make it.
    throwaway_repo.git("branch", "-m", "work")
    cfg = _create(two_project_root, dev_tree=str(throwaway_repo.tree))

    steps = _next_steps(capsys)
    local = f"git -C {throwaway_repo.tree} branch ai_main"
    assert "init-project-git-repo.sh --project demo" in steps
    assert "push_to_remote = false" in steps
    assert local in [line.strip() for line in steps.splitlines()]
    assert steps.index("init-project-git-repo.sh") < steps.index("push_to_remote = false") < steps.index(local)
    assert settings(cfg.parent)["push_to_remote"] == "true"

    # Carried out, the local way leaves the base branch in the dev tree and a project that never pushes.
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("push_to_remote = true", "push_to_remote = false"))
    subprocess.run(shlex.split(local), check=True, capture_output=True)
    assert throwaway_repo.git("branch", "--list", "ai_main") != ""
    assert not push_to_remote_decision(cfg, "demo", report=False).may_push


@pytest.mark.rule("PROJ-22")
def test_a_project_created_with_neither_location_is_told_to_branch_in_the_dev_tree_of_step_one(
    two_project_root, capsys
):
    cfg = _create(two_project_root)

    steps = _next_steps(capsys)
    assert steps.startswith("  1. Edit project.cfg to set dev_tree_path and git_repo_url:")
    assert "init-project-git-repo.sh --project demo" in steps
    assert "push_to_remote = false" in steps
    assert "dev_tree_path set in step 1, then: git branch ai_main" in steps
    assert settings(cfg.parent)["push_to_remote"] == "true"


@pytest.mark.rule("PROJ-22")
def test_a_project_created_with_a_remote_is_told_only_to_push_its_base_branch(two_project_root, capsys):
    cfg = _create(two_project_root, git_repo="git@example.com:org/demo.git")

    steps = _next_steps(capsys)
    assert steps.splitlines()[:5] == [
        "  1. Edit project.cfg to set dev_tree_path:",
        f"     $EDITOR {cfg}",
        "  2. Fill in the project README -- this project's test runners, lints, coding",
        "     standard and contracts, which every agent reads after its role file:",
        f"     $EDITOR {cfg.parent / 'README.md'}",
    ]
    assert steps.splitlines()[6:8] == [
        "  3. Push the chain's base branches to origin (run once, before first release):",
        "     init-project-git-repo.sh --project demo",
    ]
    assert "push_to_remote" not in steps
    assert "git branch" not in steps and "git -C" not in steps
    assert settings(cfg.parent)["push_to_remote"] == "true"


@pytest.mark.rule("PROJ-26")
@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(b"# Two-project", b"# caf\xe9 -- two-project", id="comment-above-the-first-section"),
        pytest.param(b"(A)", b"caf\xe9", id="description"),
        pytest.param(b"(A)", b"caf\xc3\xa9", id="valid-utf8"),
    ],
)
def test_adding_and_removing_a_project_keeps_every_other_registry_line_byte_for_byte(two_project_root, old, new):
    cfg = two_project_root / "projects.cfg"
    cfg.write_bytes(cfg.read_bytes().replace(old, new, 1))
    before = cfg.read_bytes()

    _create(two_project_root)
    added = cfg.read_bytes()
    projects.remove_project(OpsContext(kanban_root=two_project_root), "demo", force=True)
    after = cfg.read_bytes()

    assert added.startswith(before) and b"[project:demo]" in added
    assert after.rstrip(b"\n") == before.rstrip(b"\n")
    assert projects.registered_project_names(two_project_root) == ["project-a", "project-b"]


@pytest.mark.rule("PROJ-26")
def test_a_registry_that_cannot_be_opened_is_refused_naming_it_and_nothing_is_created(two_project_root):
    cfg = two_project_root / "projects.cfg"
    cfg.chmod(0)
    try:
        with pytest.raises(IoError) as refused:
            _create(two_project_root)
    finally:
        cfg.chmod(0o644)

    assert "cannot read" in str(refused.value) and str(cfg) in str(refused.value)
    assert projects.projects_exit_code(refused.value) == 1
    assert not (two_project_root / "projects" / "demo").exists()
