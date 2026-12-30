"""Tests of team/scripts/import-project.sh: what an import restores, and what it leaves alone."""

from __future__ import annotations

import io
import json
import pathlib
import re
import shlex
import tarfile

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.file_tree import tree
from tests.fixtures.plan_lane import pm_materialize
from tests.fixtures.project_scripts import run_project_script, settings
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project, build_two_project_root
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("PROJ-04")

REGISTRATION = "[project:demo]\npriority=3\nenabled=true\n"
PM_TASK = "tasks/PM-20260115-001-decompose-demo"
BUNDLE = "requirements/v0.1.0-bugfix-bundle.md"


@pytest.fixture
def source_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """The kanban root the project demo is exported from; a space in its path makes a ticket quote it."""
    root = build_two_project_root(tmp_path, "old kanban")
    add_registered_project(root, "demo")
    archived = root / "archive" / "demo"
    (archived / "bugs").mkdir(parents=True)
    (archived / "bugs" / "BUG-0001-crash.md").write_text("# crash\n", encoding="utf-8")
    (archived / "ARCHIVE-LEDGER.tsv").write_text("bug\tBUG-0001\n", encoding="utf-8")
    return root


@pytest.fixture
def demo(source_root: pathlib.Path) -> pathlib.Path:
    return source_root / "projects" / "demo"


def _add_file(tar: tarfile.TarFile, name: str, content: str) -> None:
    member = tarfile.TarInfo(name)
    member.size = len(content.encode("utf-8"))
    tar.addfile(member, io.BytesIO(content.encode("utf-8")))


def _exported(tmp_path: pathlib.Path, project: pathlib.Path, registration: str = REGISTRATION) -> pathlib.Path:
    """An archive of *project* and its archive tree, in the layout docs/operator-commands.md gives an export."""
    archive = tmp_path / "demo.tar.gz"
    manifest = f"kanban_version: unknown\nproject_name: demo\nproject_root: {project}\n\n## registration\n"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(project, arcname="demo")
        _add_file(tar, "demo/MANIFEST", manifest + registration)
        tar.add(project.parents[1] / "archive" / "demo", arcname="demo/ARCHIVE")
    return archive


def _import(tmp_path: pathlib.Path, root: pathlib.Path, archive: pathlib.Path, *arguments: str) -> None:
    """Import *archive* into *root*, which must succeed."""
    result = run_project_script(tmp_path, root, "import-project.sh", "--archive", str(archive), *arguments)
    assert result.returncode == 0, result.stderr


def _write(folder: pathlib.Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(("arguments", "name"), [((), "demo"), (("--name", "copy"), "copy")])
def test_an_import_restores_the_project_and_its_archive_under_the_chosen_name(
    tmp_path, two_project_root, source_root, demo, arguments, name
):
    _import(tmp_path, two_project_root, _exported(tmp_path, demo), *arguments)

    imported = two_project_root / "projects" / name
    restored, original = tree(imported), tree(demo)
    assert restored.pop("MANIFEST")
    assert restored.pop("project.cfg") and original.pop("project.cfg")
    assert restored == original
    # The recorded dev tree is no checkout on this host, so both of its fields are blanked.
    assert settings(imported) == settings(demo) | {
        "project_name": name,
        "dev_tree_path": "",
        "git_repo_url": "",
    }
    assert tree(two_project_root / "archive") == {
        name: None,
        **{f"{name}/{path}": content for path, content in tree(source_root / "archive" / "demo").items()},
    }


def test_a_forced_import_under_a_new_name_leaves_the_original_and_all_else_as_it_was(tmp_path, source_root, demo):
    archive = _exported(tmp_path, demo)
    before = tree(source_root)

    _import(tmp_path, source_root, archive, "--name", "copy", "--force")

    after = tree(source_root)
    assert {"projects/copy", "archive/copy"} <= after.keys()
    imported = re.compile(r"(projects|archive)/copy(/|$)")
    assert {path: content for path, content in after.items() if not imported.match(path)} == before


def test_an_import_onto_a_project_already_there_is_refused_with_nothing_changed(tmp_path, two_project_root, demo):
    _write(two_project_root / "projects/demo", {"kept.md": "of the project already here\n"})
    before = tree(two_project_root)

    archive = _exported(tmp_path, demo)
    result = run_project_script(tmp_path, two_project_root, "import-project.sh", "--archive", str(archive))

    assert result.returncode == 4
    contract = parse_error_contract(result.stderr)
    assert contract and contract["error"] == "import.destination_exists"
    assert contract["message"] and contract["remedy"]
    assert tree(two_project_root) == before


def test_an_import_onto_an_archive_already_there_is_refused_with_nothing_changed(tmp_path, two_project_root, demo):
    _write(two_project_root / "archive/demo", {"ARCHIVE-LEDGER.tsv": "bug\tBUG-0009\n"})
    before = tree(two_project_root)

    archive = _exported(tmp_path, demo)
    result = run_project_script(tmp_path, two_project_root, "import-project.sh", "--archive", str(archive))

    assert result.returncode == 4
    assert tree(two_project_root) == before


def test_a_forced_import_sets_the_project_and_the_archive_already_there_aside_whole(tmp_path, two_project_root, demo):
    already_there = {"projects": {"kept.md": "of the old project\n"}, "archive": {"ARCHIVE-LEDGER.tsv": "bug\tBUG-9\n"}}
    for folder, files in already_there.items():
        _write(two_project_root / folder / "demo", files)

    _import(tmp_path, two_project_root, _exported(tmp_path, demo), "--force")

    for folder, files in already_there.items():
        [set_aside] = (two_project_root / folder).glob("demo.bak-*")
        assert tree(set_aside) == {name: text.encode("utf-8") for name, text in files.items()}
    assert not (two_project_root / "projects/demo/kept.md").exists()
    assert (two_project_root / "archive/demo/ARCHIVE-LEDGER.tsv").read_text(encoding="utf-8") == "bug\tBUG-0001\n"


def _unextractable(tmp_path: pathlib.Path, _demo: pathlib.Path) -> pathlib.Path:
    """An archive that lists well and fails half-way through: one of its folders is also a file."""
    archive = tmp_path / "demo.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name in ("demo/project.cfg", "demo/bugs", "demo/bugs/BUG-0001.md"):
            _add_file(tar, name, "text\n")
    return archive


def _without_a_folder(tmp_path: pathlib.Path, _demo: pathlib.Path) -> pathlib.Path:
    archive = tmp_path / "demo.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        _add_file(tar, "demo", "text\n")
    return archive


def _without_a_registration(tmp_path: pathlib.Path, demo: pathlib.Path) -> pathlib.Path:
    return _exported(tmp_path, demo, registration="")


@pytest.mark.parametrize("make_archive", [_unextractable, _without_a_folder, _without_a_registration])
def test_a_failed_import_leaves_no_staging_folder(tmp_path, two_project_root, demo, make_archive):
    archive = make_archive(tmp_path, demo)
    result = run_project_script(
        tmp_path,
        two_project_root,
        "import-project.sh",
        "--archive",
        str(archive),
        "--register",
    )

    # 5 is the exit status of a step after the staging folder is made.
    assert result.returncode == 5, result.stderr
    # A project that only could not be registered stays in place.
    placed = {"demo"} if make_archive is _without_a_registration else set()
    assert {path.name for path in (two_project_root / "projects").iterdir()} == {
        "project-a",
        "project-b",
    } | placed


def test_a_forced_import_that_fails_leaves_the_project_already_there_as_it_was(tmp_path, two_project_root, demo):
    _write(two_project_root / "projects/demo", {"kept.md": "of the project already here\n"})
    before = tree(two_project_root)

    archive = _unextractable(tmp_path, demo)
    result = run_project_script(tmp_path, two_project_root, "import-project.sh", "--archive", str(archive), "--force")

    assert result.returncode == 5, result.stderr
    assert tree(two_project_root) == before


def test_a_stopped_import_leaves_no_staging_folder(tmp_path, two_project_root, demo, recording_shims):
    archive = _exported(tmp_path, demo)
    before = tree(two_project_root)
    # The signal arrives while the archive is being extracted, with a file already there.
    extract = 'touch "${@: -1}/half-extracted"; kill -TERM "$PPID"; exit 0'
    tar = recording_shims.add("tar", body=f'[[ "$1" == tzf ]] && {{ echo demo/; exit 0; }}\n{extract}')
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(
        tmp_path,
        f"bash scripts/import-project.sh --archive {shlex.quote(str(archive))}",
        base_env=env,
    )

    assert result.returncode != 0
    staging = pathlib.Path(tar.calls[-1][-1])
    assert staging.parent == two_project_root / "projects"
    assert tree(two_project_root) == before


def _work_files(project: pathlib.Path) -> dict[str, str]:
    """A bundle and the PM ticket queued for it, as they name the folder of their project."""
    escaped = str(project).replace(" ", "\\ ")  # the backslash-quoted form of a ticket's command
    return {
        BUNDLE: f"# Bundle\n\n## Bundled Items\n- BUG-0002 (`{project}/bugs/BUG-0002-hang.md`)\n",
        f"{PM_TASK}/README.md": (
            f"## Inputs\n- {project}/{BUNDLE}\n\n## Required Output\n"
            f"  python3 pm_materialize.py --team-root {escaped} --requirements-path {escaped}/{BUNDLE} plan.json\n"
        ),
        f"{PM_TASK}/status.md": f"## State\nBACKLOG\n\n## Artifacts\n{project}/{PM_TASK}/artifacts\n",
    }


def test_a_project_imported_under_a_new_name_names_only_its_own_folders(tmp_path, source_root, demo):
    _write(demo, _work_files(demo))
    with (demo / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"\n[hooks]\ndeep_verify_hook = {demo}/hooks/deep-verify.sh\n")

    _import(tmp_path, source_root, _exported(tmp_path, demo), "--name", "copy")

    copy = source_root / "projects" / "copy"
    expected = _work_files(copy)
    assert {name: (copy / name).read_text(encoding="utf-8") for name in expected} == expected
    assert settings(copy)["deep_verify_hook"] == f"{copy}/hooks/deep-verify.sh"


def test_a_requirements_file_with_a_byte_that_is_not_utf_8_is_imported_byte_for_byte(tmp_path, source_root, demo):
    def requirement(project: pathlib.Path) -> bytes:
        return b"# Caf\xe9\r\n\n- " + str(project / "bugs").encode("utf-8") + b"\n"

    (demo / "requirements").mkdir()
    (demo / "requirements" / "v0.2.0.md").write_bytes(requirement(demo))

    _import(tmp_path, source_root, _exported(tmp_path, demo), "--name", "copy")

    copy = source_root / "projects" / "copy"
    assert (copy / "requirements" / "v0.2.0.md").read_bytes() == requirement(copy)


def test_a_plan_whose_tasks_were_not_all_created_resumes_in_the_imported_project(tmp_path, source_root, demo):
    def plan(project: pathlib.Path) -> dict[str, object]:
        tasks = [{"slug": slug, "inputs": [f"{project}/{BUNDLE}"]} for slug in ("parser", "report")]
        return {"project_name": project.name, "tasks": tasks}

    text = json.dumps(plan(demo), indent=2)
    _write(demo, {f"{PM_TASK}/artifacts/plan.json": text})
    created = ["CODER-20260115-001-parser"]
    plan_hash = pm_materialize.compute_plan_hash(text)
    pm_materialize.write_materialization_journal(demo / PM_TASK / "artifacts", plan_hash, created)

    _import(tmp_path, source_root, _exported(tmp_path, demo), "--name", "copy")

    copy = source_root / "projects" / "copy"
    artifacts = copy / PM_TASK / "artifacts"
    imported = (artifacts / "plan.json").read_text(encoding="utf-8")
    assert json.loads(imported) == plan(copy)
    # The materializer finds what the unfinished run recorded by the hash of the plan it is given.
    plan_hash = pm_materialize.compute_plan_hash(imported)
    assert pm_materialize.read_materialization_journal(artifacts, plan_hash) == created


def _set_project_keys(project: pathlib.Path, values: dict[str, str]) -> None:
    """Put each ``key = value`` of *values* in the [project] section of *project*'s project.cfg."""
    cfg = project / "project.cfg"
    kept = [line for line in cfg.read_text(encoding="utf-8").splitlines() if line.split("=")[0].strip() not in values]
    at = kept.index("[project]") + 1
    kept[at:at] = [f"{key} = {value}" for key, value in values.items()]
    cfg.write_text("\n".join(kept) + "\n", encoding="utf-8")


def _step_two(output: str) -> str:
    """Step 2 of the "Suggested next steps" an import prints, up to step 3."""
    found = re.search(r"^    2\. .*?(?=^    3\. )", output, re.MULTILINE | re.DOTALL)
    assert found, output
    return found.group(0)


def _push_step(remote: str) -> str:
    return (
        f"    2. Push the chain's base branches to {remote} (run once, before first release):\n"
        "       init-project-git-repo.sh --project copy\n"
    )


def _local_step(branch: str) -> str:
    return (
        f"    2. Create the chain's base branch {branch} in the dev tree (run once, before first\n"
        "       release; push_to_remote = false, so nothing is pushed):\n"
        f"       cd into the dev_tree_path set in step 1, then: git branch {branch}\n"
    )


def _refused_value_step(value: str) -> str:
    return (
        "    2. Create the chain's base branch main in the dev tree (run once, before first\n"
        f"       release; push_to_remote = {value} is not true or false, so nothing is pushed until it is set to one):\n"
        "       cd into the dev_tree_path set in step 1, then: git branch main\n"
    )


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"push_to_remote": "false"}, _local_step("main")),
        ({"push_to_remote": '"false"', "branch_prefix": "team_"}, _local_step("team_main")),
        ({"push_to_remote": "true"}, _push_step("origin")),
        ({}, _push_step("origin")),
        ({"git_remote_name": "upstream"}, _push_step("upstream")),
        (
            {"git_remote_name": '"bad name"'},
            _push_step("the configured remote once git_remote_name in project.cfg holds a valid remote name"),
        ),
        ({"push_to_remote": "on"}, _refused_value_step("on")),
        ({"push_to_remote": "yes"}, _refused_value_step("yes")),
        ({"push_to_remote": "True"}, _refused_value_step("True")),
    ],
    ids=[
        "local-only",
        "local-only-quoted-with-prefix",
        "pushes",
        "push-key-absent",
        "own-remote",
        "invalid-remote",
        "refused-on",
        "refused-yes",
        "refused-capital-true",
    ],
)
def test_the_base_branch_step_an_import_suggests_follows_push_to_remote(
    tmp_path, two_project_root, demo, values, expected
):
    # The recorded dev tree is no checkout on this host, so the import prints its next steps.
    _set_project_keys(demo, values)
    archive = _exported(tmp_path, demo)

    result = run_project_script(
        tmp_path, two_project_root, "import-project.sh", "--archive", str(archive), "--name", "copy"
    )

    assert result.returncode == 0, result.stderr
    assert _step_two(result.stdout) == expected
