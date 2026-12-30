"""Tests of ``scripts/dashboard/data.sh``: the facts the dashboard panes show about one project."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.dashboard_render_fixture import install_package_anchor
from tests.fixtures.git_network_stub import NETWORK_CAPABLE_VERBS
from tests.fixtures.project_dev_tree import use_dev_tree
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo, copy_throwaway_repo
from tests.unit.shell_harness import BashResult, run_bash

#: A regular file whose first read fails with an input/output error, for root too.
UNREADABLE_FILE = "/proc/self/mem"


def _run(root: pathlib.Path, project: str, **extra_env: str) -> BashResult:
    """Run data.sh for *project* of the kanban root *root*."""
    return _run_words(root, f"--project {project}", **extra_env)


def _run_words(root: pathlib.Path, words: str, **extra_env: str) -> BashResult:
    """Run data.sh with the argument *words* (shell syntax) for the kanban root *root*."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_path_dirs=[root.parent / "shim-bin"],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            # A folder that is no repository stays none, whatever holds the test's temp folder.
            "GIT_CEILING_DIRECTORIES": str(root.parent),
            **extra_env,
        },
    )
    return run_bash(root.parent, f"bash scripts/dashboard/data.sh {words}", base_env=env)


def _facts(root: pathlib.Path, project: str, **extra_env: str) -> dict[str, str]:
    """The ``KEY=value`` lines data.sh prints for *project*."""
    done = _run(root, project, **extra_env)
    assert done.returncode == 0, done.stderr
    return dict(line.split("=", 1) for line in done.stdout.splitlines())


def _shipped(facts: dict[str, str]) -> list[str]:
    """The tags of the last-shipped list, in the order shown."""
    return [facts[f"LAST_SHIPPED_{slot}"] for slot in range(1, 6) if facts[f"LAST_SHIPPED_{slot}"]]


#: release-state.md with *value* under ``## Active RC``.
RELEASE_STATE = "# Release State\n\n## Active RC\n{value}\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n"


@pytest.mark.rule("DASH-02")
def test_the_active_rc_is_shown_as_unknown_when_the_release_state_cannot_be_read(two_project_root: pathlib.Path):
    release_state = two_project_root / "projects" / "project-a" / "release-state.md"
    release_state.unlink()
    release_state.symlink_to(UNREADABLE_FILE)

    assert _facts(two_project_root, "project-a")["ACTIVE_RC"] == "unknown"
    assert _facts(two_project_root, "project-b")["ACTIVE_RC"] == "none"


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize(
    ("value", "shown"),
    [(None, "none"), ("none", "none"), ("", "none"), ("v1.2.3", "v1.2.3"), ("next week", "unknown")],
    ids=["no-file", "none", "no-value", "a-version", "not-a-version"],
)
def test_the_active_rc_is_none_only_for_no_rc_and_unknown_for_text_that_is_no_version(
    two_project_root: pathlib.Path, value: str | None, shown: str
):
    release_state = two_project_root / "projects" / "project-a" / "release-state.md"
    if value is None:
        release_state.unlink()
    else:
        release_state.write_text(RELEASE_STATE.format(value=value), encoding="utf-8")

    assert _facts(two_project_root, "project-a")["ACTIVE_RC"] == shown


@pytest.mark.rule("DASH-02")
def test_a_failed_halt_probe_is_shown_as_unknown(two_project_root: pathlib.Path):
    probe = two_project_root / "pgai_agent_kanban" / "dashboard" / "halt_state.py"
    probe.parent.mkdir(parents=True)
    probe.write_text("raise SystemExit(1)\n", encoding="utf-8")

    assert _facts(two_project_root, "project-a")["HALT_TEXT"] == "unknown"


@pytest.mark.rule("DASH-03")
def test_a_mistyped_project_name_is_refused_with_no_facts_printed(two_project_root: pathlib.Path):
    done = _run(two_project_root, "projetc-a")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "project_resolve.not_found" in done.stderr
    assert "projetc-a" in done.stderr


@pytest.mark.rule("DASH-06")
def test_the_last_shipped_list_reads_each_projects_own_dev_tree_with_its_branch_prefix(
    two_project_root: pathlib.Path, throwaway_repo_template: ThrowawayRepo, tmp_path: pathlib.Path
):
    versions = {"project-a": ["v1.10.0", "v1.9.0"], "project-b": ["v2.1.0"], "dashboard": ["v3.0.0"]}
    prefixes = {"project-a": "ai_", "project-b": "rel_", "dashboard": "ai_"}
    trees = {}
    for name, prefix in prefixes.items():
        repo = copy_throwaway_repo(throwaway_repo_template, tmp_path / name)
        for version in versions[name]:
            repo.git("tag", f"{prefix}{version}")
        # A tag the project's prefix does not cover is not the project's.
        repo.git("tag", "other_v7.0.0")
        trees[name] = repo.tree
        if name != "dashboard":
            use_dev_tree(two_project_root, name, repo.tree, prefix)

    for name in ("project-a", "project-b"):
        # PGAI_DEV_TREE_PATH is the checkout the dashboard itself was started with.
        facts = _facts(two_project_root, name, PGAI_DEV_TREE_PATH=str(trees["dashboard"]))

        assert [tag.removeprefix(prefixes[name]) for tag in _shipped(facts)] == versions[name]
        assert facts["LAST_SHIPPED_NOTE"] == ""


@pytest.mark.rule("DASH-06")
@pytest.mark.parametrize("is_folder", [False, True], ids=["missing", "not-a-repository"])
def test_the_last_shipped_list_names_a_dev_tree_that_cannot_be_read(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, is_folder: bool
):
    unreadable = tmp_path / "gone-tree"
    if is_folder:
        unreadable.mkdir()
    use_dev_tree(two_project_root, "project-a", unreadable, "ai_")

    facts = _facts(two_project_root, "project-a")

    assert str(unreadable) in facts["LAST_SHIPPED_NOTE"]
    assert _shipped(facts) == []


@pytest.mark.rule("DASH-02", "DASH-06")
def test_the_last_shipped_list_names_a_repository_whose_tags_cannot_be_read(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    throwaway_repo.git("tag", "ai_v1.0.0")
    (throwaway_repo.tree / ".git" / "packed-refs").write_text("not a ref line\n", encoding="utf-8")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

    assert str(throwaway_repo.tree) in _facts(two_project_root, "project-a")["LAST_SHIPPED_NOTE"]


@pytest.mark.rule("DASH-06")
def test_the_last_shipped_list_of_a_repository_with_no_matching_tag_is_empty_with_no_note(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

    facts = _facts(two_project_root, "project-a")

    assert (_shipped(facts), facts["LAST_SHIPPED_NOTE"]) == ([], "")


@pytest.mark.rule("DASH-06")
def test_gathering_the_facts_runs_no_network_git(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims
):
    throwaway_repo.git("tag", "ai_v1.0.0")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    git = recording_shims.add("git", passthrough=True)

    facts = _facts(two_project_root, "project-a")

    assert _shipped(facts)
    assert git.calls
    assert [call for call in git.calls if not set(NETWORK_CAPABLE_VERBS).isdisjoint(call)] == []


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize(
    ("files", "flag", "said"),
    [
        pytest.param({"HALT": ""}, "yes", ["HALT"], id="global-halt"),
        pytest.param({"projects/project-a/HALT-AFTER": "coder\n"}, "no", ["HALT-AFTER coder"], id="project-drain"),
        pytest.param(
            {"HALT": "", "projects/project-a/HALT-AFTER": "coder\n"},
            "yes",
            ["HALT", "HALT-AFTER coder"],
            id="project-drain-under-a-global-halt",
        ),
    ],
)
def test_the_halt_flag_and_text_report_a_global_halt_and_a_drain(
    two_project_root: pathlib.Path, files: dict[str, str], flag: str, said: list[str]
):
    install_package_anchor(two_project_root)
    for name, text in files.items():
        (two_project_root / name).write_text(text, encoding="utf-8")

    facts = _facts(two_project_root, "project-a")

    assert (facts["HALT_FLAG"], facts["HALT_TEXT"].split(", ")) == (flag, said)


@pytest.mark.rule("DASH-03")
def test_the_halt_scopes_are_the_global_halt_and_each_registered_projects_halt(two_project_root: pathlib.Path):
    (two_project_root / "projects/unlisted").mkdir()
    for folder in (".", "projects/project-b", "projects/unlisted"):
        (two_project_root / folder / "HALT").touch()

    facts = _facts(two_project_root, "project-a")

    assert (facts["HALT_SUMMARY"], facts["HALT_SCOPES"].split(":")) == ("GLOBAL", ["GLOBAL", "project-b"])


@pytest.mark.rule("DASH-06")
def test_the_last_shipped_list_of_a_project_without_a_dev_tree_borrows_no_other_checkout(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    throwaway_repo.git("tag", "v3.0.0")
    cfg = two_project_root / "projects/project-a/project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("dev_tree_path = /dev/null\n", ""), encoding="utf-8")

    facts = _facts(two_project_root, "project-a", PGAI_DEV_TREE_PATH=str(throwaway_repo.tree))

    assert _shipped(facts) == []
    assert "project-a" in facts["LAST_SHIPPED_NOTE"]


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "words",
    [
        pytest.param('--project ""', id="empty"),
        pytest.param("--project", id="last-word"),
        pytest.param("--project=", id="equals-sign-and-nothing-after-it"),
    ],
)
def test_a_project_flag_without_a_value_is_refused_before_the_project_is_read(two_project_root: pathlib.Path, words):
    done = _run_words(two_project_root, words, PGAI_PROJECT_NAME="project-a")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "data.sh: --project needs a value (see data.sh --help)" in done.stderr


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "words", [pytest.param("--project project-b", id="two-words"), pytest.param("--project=project-b", id="one-word")]
)
def test_the_project_named_on_the_command_line_wins_over_the_environment_in_either_spelling(
    two_project_root: pathlib.Path, words: str
):
    done = _run_words(two_project_root, words, PGAI_PROJECT_NAME="project-a")

    assert done.returncode == 0, done.stderr
    assert "PROJECT_NAME=project-b" in done.stdout.splitlines()
