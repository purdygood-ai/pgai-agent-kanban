"""Tests of scripts/lib/project_paths.sh: a project's ship posture, HALT, last release, push policy and deep-verify mode."""

from __future__ import annotations

import pathlib

import pytest
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[4]


def _resolve_twice(tmp_path: pathlib.Path, project_cfg: str, kanban_cfg: str) -> tuple[list[str], int]:
    """The posture two resolutions print for a project with these [release] lines, and its open inbox entries."""
    root = tmp_path / "root"
    project = root / "projects" / "demo"
    project.mkdir(parents=True)
    (root / "kanban.cfg").write_text(f"[release]\n{kanban_cfg}\n", encoding="utf-8")
    (project / "project.cfg").write_text(
        f"[project]\npush_to_remote = true\n\n[release]\n{project_cfg}\n",
        encoding="utf-8",
    )
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    script = "set -euo pipefail; source scripts/lib/project_paths.sh; pp_ship_posture demo; pp_ship_posture demo"
    result = run_bash(tmp_path, script, base_env=env)
    assert result.returncode == 0, result.stderr
    return result.stdout.split(), len(list_open(OpsContext(root), "demo"))


@pytest.mark.rule("SHIP-08")
@pytest.mark.parametrize(
    ("project_cfg", "kanban_cfg", "posture"),
    [
        ("ship_posture = matrix", "ship_posture = always", "matrix"),
        ("ship_posture =", "ship_posture = always", "always"),
        (
            "ship_posture = always\nship_posture_confirm_remote = false",
            "ship_posture = matrix",
            "always",
        ),
    ],
    ids=[
        "project.cfg first",
        "blank falls to kanban.cfg",
        "a retired key beside always",
    ],
)
def test_the_first_value_set_is_the_posture_and_asks_nothing(
    tmp_path: pathlib.Path, project_cfg: str, kanban_cfg: str, posture: str
):
    assert _resolve_twice(tmp_path, project_cfg, kanban_cfg) == ([posture, posture], 0)


@pytest.mark.rule("SHIP-08", "CFG-06", "CFG-04")
@pytest.mark.parametrize(
    ("project_cfg", "kanban_cfg"),
    [("", ""), ("ship_posture = Always", "ship_posture = always")],
    ids=["absent from both files", "unrecognized"],
)
def test_an_absent_or_bad_value_reads_matrix_and_asks_the_operator_once(
    tmp_path: pathlib.Path, project_cfg: str, kanban_cfg: str
):
    assert _resolve_twice(tmp_path, project_cfg, kanban_cfg) == (
        ["matrix", "matrix"],
        1,
    )


def _call(
    tmp_path: pathlib.Path, root: pathlib.Path, script: str, *, cwd: pathlib.Path | None = None, **env_vars: str
) -> BashResult:
    """Source the library for the kanban *root* and run *script*, with *env_vars* exported."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            **env_vars,
        },
    )
    return run_bash(tmp_path, f"source {_TEAM}/scripts/lib/project_paths.sh\n{script}", base_env=env, cwd=cwd)


@pytest.mark.rule("HALT-01")
@pytest.mark.parametrize(
    "text",
    ["", "# HALT\n# written by: the release\n"],
    ids=["empty file", "file with a header"],
)
def test_a_halt_file_halts_its_own_project_whatever_it_holds(tmp_path, two_project_root, text):
    (two_project_root / "projects/project-a/HALT").write_text(text, encoding="utf-8")

    result = _call(
        tmp_path,
        two_project_root,
        "for name in project-a project-b; do pp_project_halted $name && echo halted || echo running; done",
    )

    assert result.stdout.split() == ["halted", "running"]


class Release:
    """One project whose dev tree is a throwaway repository, and the question of its last release."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path, repo: ThrowawayRepo) -> None:
        self.repo = repo
        self._tmp_path = tmp_path
        self._root = root
        self._project = root / "projects/project-a"
        self.configure(f"dev_tree_path = {repo.tree}")

    def configure(self, *lines: str) -> None:
        """Replace the project's project.cfg with a [project] section of *lines*, its branch prefix ai_."""
        text = "\n".join(["[project]", "project_name = project-a", "branch_prefix = ai_", *lines])
        (self._project / "project.cfg").write_text(f"{text}\n", encoding="utf-8")

    def tag(self, *names: str) -> None:
        """Commit once per tag on the current branch and tag the commit."""
        for name in names:
            self.repo.commit("version.txt", f"{name}\n", name)
            self.repo.git("tag", name)

    def record_last_released(self, value: str) -> None:
        (self._project / "release-state.md").write_text(
            f"# Release State\n\n## Active RC\nnone\n\n## Last Released\n{value}\n",
            encoding="utf-8",
        )

    def ask(self, script: str = "pp_last_released_version project-a") -> str:
        result = _call(self._tmp_path, self._root, script)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()


@pytest.fixture
def release(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
) -> Release:
    return Release(tmp_path, two_project_root, throwaway_repo)


@pytest.mark.rule("VER-04")
@pytest.mark.parametrize("ahead", ["remote", "local"])
def test_the_last_release_is_the_higher_of_the_remote_and_the_local_main(release, ahead):
    release.tag("ai_v1.9.0")
    if ahead == "remote":
        release.tag("ai_v1.10.0")
        release.repo.git("push", "-q", "--tags", "origin", "ai_main")
        release.repo.git("reset", "-q", "--hard", "HEAD~1")
    else:
        release.repo.git("push", "-q", "--tags", "origin", "ai_main")
        release.tag("ai_v1.10.0")

    assert release.ask() == "v1.10.0"


@pytest.mark.rule("VER-04")
@pytest.mark.parametrize(
    ("branch", "tag"),
    [("side", "ai_v2.0.0"), ("ai_main", "v9.0.0")],
    ids=["a tag not merged into main", "a tag without the branch prefix"],
)
def test_a_higher_tag_that_is_no_release_of_main_does_not_count(release, branch, tag):
    release.tag("ai_v1.0.0")
    release.repo.git("checkout", "-q", "-B", branch)
    release.tag(tag)

    assert release.ask() == "v1.0.0"


@pytest.mark.rule("VER-04")
def test_with_no_release_on_either_main_the_highest_local_tag_counts(release):
    release.record_last_released("v0.4.0")
    release.repo.git("checkout", "-q", "-b", "side")
    release.tag("ai_v1.10.0", "ai_v1.9.0")

    assert release.ask() == "v1.10.0"


@pytest.mark.rule("VER-04")
@pytest.mark.parametrize(
    ("recorded", "answer"),
    [("v0.4.0", "v0.4.0"), ("none", "v0.0.0"), ("0.4", "v0.0.0")],
    ids=["recorded release", "none recorded", "malformed record"],
)
def test_with_no_matching_tag_the_release_state_answers_and_then_v0_0_0(release, recorded, answer):
    release.record_last_released(recorded)
    release.tag("v9.0.0", "human_v8.0.0")

    assert release.ask() == answer


@pytest.mark.rule("VER-04")
def test_a_release_another_machine_pushed_counts(release):
    release.tag("ai_v1.9.0", "ai_v1.10.0")
    release.repo.git("push", "-q", "--tags", "origin", "ai_main")
    # Put the clone back to what it held before that release.
    release.repo.git("tag", "-d", "ai_v1.10.0")
    release.repo.git("reset", "-q", "--hard", "HEAD~1")
    release.repo.git("update-ref", "refs/remotes/origin/ai_main", "HEAD")

    assert release.ask() == "v1.10.0"


@pytest.mark.rule("VER-04")
def test_the_remote_main_is_the_one_of_the_projects_own_remote(release):
    release.repo.git("remote", "rename", "origin", "upstream")
    release.configure(f"dev_tree_path = {release.repo.tree}", "git_remote_name = upstream")
    release.tag("ai_v1.9.0", "ai_v1.10.0")
    release.repo.git("push", "-q", "--tags", "upstream", "ai_main")
    release.repo.git("reset", "-q", "--hard", "HEAD~1")

    assert release.ask() == "v1.10.0"


@pytest.mark.rule("VER-04")
def test_a_project_with_no_dev_tree_has_the_last_release_its_release_state_records(release):
    release.configure("workflow_type = document")
    release.record_last_released("v0.4.0")

    assert release.ask() == "v0.4.0"


@pytest.mark.rule("VER-04")
def test_reading_the_last_release_leaves_the_caller_in_its_directory(release, tmp_path):
    release.tag("ai_v1.0.0")
    here = tmp_path / "here"
    here.mkdir()

    # Called in this shell, not in a command substitution, which would hide a cd.
    answer = release.ask(f"cd {here} && pp_last_released_version project-a && pwd")

    assert answer.split() == ["v1.0.0", str(here)]


def _push_policy(
    tmp_path: pathlib.Path,
    root: pathlib.Path,
    name: str,
    config: str,
    **inherited: str,
) -> list[str]:
    """What pp_push_policy answers and then prints for the project *name* with this [project] section."""
    cfg = root / "projects" / name / "project.cfg"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f"[project]\n{config}\n", encoding="utf-8")
    exports = "".join(f"export {key}={value}\n" for key, value in {"KANBAN_ROOT": str(root), **inherited}.items())
    # Its variables live in this shell, so what it prints goes to a file first.
    printed = tmp_path / "printed"
    result = _call(
        tmp_path,
        root,
        f'{exports}pp_push_policy {name} "[site]" > {printed}; echo "$PP_PUSH_TO_REMOTE"; cat {printed}',
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize(
    ("setting", "answer"),
    [pytest.param("", "true", id="push"), pytest.param("push_to_remote = false", "false", id="opted-out")],
)
def test_a_resolved_project_pushes_or_not_as_the_push_decision_says(tmp_path, two_project_root, setting, answer):
    config = f"dev_tree_path = /srv/example/dev-tree\n{setting}"

    assert _push_policy(tmp_path, two_project_root, "project-a", config) == [answer]


@pytest.mark.rule("REL-10")
def test_an_inherited_repository_never_makes_a_project_pushable(tmp_path, two_project_root):
    inherited = {"REPO_ROOT": "/srv/example/dev-tree", "PGAI_DEV_TREE_PATH": "/srv/example/dev-tree"}

    answer, *lines = _push_policy(tmp_path, two_project_root, "project-a", "push_to_remote = true", **inherited)

    assert answer == "false"
    assert len(lines) == 1
    assert lines[0].startswith("[site] skipped-unresolved-project: project 'project-a': missing dev-tree-path:")


@pytest.mark.rule("CFG-03")
@pytest.mark.parametrize(
    ("in_file", "exported", "mode"),
    [
        pytest.param("deep_verify = off\n", "weekly", "off", id="key-in-the-file"),
        pytest.param("", "off", "weekly", id="key-absent"),
    ],
)
def test_no_variable_changes_the_deep_verify_mode(tmp_path, two_project_root, in_file, exported, mode):
    (two_project_root / "kanban.cfg").write_text(f"[release]\n{in_file}", encoding="utf-8")

    result = _call(tmp_path, two_project_root, f"export PGAI_DEEP_VERIFY={exported}; pp_deep_verify_mode project-a")

    assert (result.returncode, result.stdout) == (0, f"{mode}\n"), result.stderr


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize(
    ("config", "answer"),
    [
        pytest.param("dev_tree_path = /srv/example/dev-tree", "true", id="resolved"),
        pytest.param("dev_tree_path = /srv/example/dev-tree\npush_to_remote = false", "false", id="opted-out"),
        pytest.param("push_to_remote = true", "false", id="no-dev-tree-of-its-own"),
    ],
)
def test_the_yes_or_no_push_question_has_the_answer_of_the_push_decision(tmp_path, two_project_root, config, answer):
    (two_project_root / "projects/project-a/project.cfg").write_text(f"[project]\n{config}\n", encoding="utf-8")

    result = _call(
        tmp_path, two_project_root, "pp_push_to_remote project-a", PGAI_DEV_TREE_PATH="/srv/example/dev-tree"
    )

    assert (result.returncode, result.stdout) == (0, f"{answer}\n"), result.stderr


@pytest.mark.rule("REL-10")
def test_a_missing_push_decision_library_means_no_push(tmp_path, two_project_root):
    no_library = {"_PP_LIB_DIR": str(tmp_path / "no-library")}

    answer, *lines = _push_policy(
        tmp_path, two_project_root, "project-a", "dev_tree_path = /srv/example/dev-tree", **no_library
    )

    assert answer == "false"
    assert len(lines) == 1
    assert lines[0].startswith("[site] skipped-unresolved-project: project 'project-a': missing resolver:")


@pytest.mark.rule("GIT-02")
@pytest.mark.parametrize(
    ("project_cfg", "variable", "kanban_cfg", "expected"),
    [
        pytest.param("dev_tree_path = /srv/own", "/srv/variable", "/srv/global", "/srv/own", id="the-projects-own"),
        pytest.param("dev_tree_path =", "/srv/variable", "/srv/global", "/srv/variable", id="blank-takes-the-variable"),
        pytest.param("", "", "/srv/global", "/srv/global", id="absent-takes-kanban-cfg"),
        pytest.param("workflow_type = document", "", "", "", id="a-document-project-with-none"),
    ],
)
def test_the_projects_own_dev_tree_comes_before_the_global_setting(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    project_cfg: str,
    variable: str,
    kanban_cfg: str,
    expected: str,
):
    project = two_project_root / "projects/project-a"
    (project / "project.cfg").write_text(f"[project]\n{project_cfg}\n", encoding="utf-8")
    (two_project_root / "kanban.cfg").write_text(f"[paths]\ndev_tree_path = {kanban_cfg}\n", encoding="utf-8")

    # Asked from inside a repository, which must not be taken for the answer.
    result = _call(
        tmp_path,
        two_project_root,
        "set -euo pipefail; pp_resolve_dev_tree project-a",
        cwd=throwaway_repo.tree,
        PGAI_DEV_TREE_PATH=variable,
    )

    assert (result.returncode, result.stdout.strip()) == (0, expected), result.stderr


@pytest.mark.rule("SHIP-08")
def test_the_posture_is_matrix_when_the_operator_cannot_be_asked(tmp_path, two_project_root):
    (two_project_root / "kanban.cfg").write_text("[release]\n", encoding="utf-8")

    result = _call(
        tmp_path, two_project_root, "set -euo pipefail; pp_run_ops() { return 1; }; pp_ship_posture project-a"
    )

    assert (result.returncode, result.stdout) == (0, "matrix\n"), result.stderr


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize(
    ("section", "key", "question", "default"),
    [
        ("release", "ship_posture", "pp_ship_posture", "matrix"),
        ("testing", "integration_tests", "pp_integration_tests", "standard"),
    ],
    ids=["ship_posture", "integration_tests"],
)
def test_a_bad_value_of_a_key_with_a_safe_default_is_warned_about_once(
    tmp_path, two_project_root, section, key, question, default
):
    cfg = two_project_root / "projects/project-a/project.cfg"
    cfg.write_text(f"[{section}]\n{key} = sometimes\n", encoding="utf-8")

    result = _call(tmp_path, two_project_root, f"{question} project-a")

    assert (result.returncode, result.stdout) == (0, f"{default}\n"), result.stderr
    [warning] = result.stderr.splitlines()
    assert key in warning and "sometimes" in warning and str(cfg) in warning


@pytest.mark.rule("CFG-04")
def test_a_bad_deep_verify_value_is_refused_and_never_read_as_a_mode(tmp_path, two_project_root):
    cfg = two_project_root / "projects/project-a/project.cfg"
    cfg.write_text("[release]\ndeep_verify = sometimes\n", encoding="utf-8")
    (two_project_root / "kanban.cfg").write_text("[release]\ndeep_verify = weekly\n", encoding="utf-8")

    result = _call(tmp_path, two_project_root, "pp_deep_verify_mode project-a")

    assert result.returncode != 0
    assert result.stdout == ""
    assert "deep_verify" in result.stderr and "sometimes" in result.stderr and str(cfg) in result.stderr


def _verify_project(tmp_path: pathlib.Path, root: pathlib.Path) -> BashResult:
    result = _call(tmp_path, root, "pp_verify_project project-a")
    assert result.returncode == 0, result.stderr
    return result


@pytest.mark.rule("OVW-19")
@pytest.mark.parametrize(
    ("config", "flag"),
    [
        pytest.param("[project]\nverify_project = true\n", "true", id="true"),
        pytest.param("[project]\nverify_project = false\n", "false", id="false"),
        pytest.param("[project]\n", "true", id="absent"),
        pytest.param("[project]\nverify_project =\n", "true", id="blank"),
    ],
)
def test_true_false_absent_or_blank_verify_project_reads_as_written_and_refuses_nothing(
    tmp_path, two_project_root, config, flag
):
    (two_project_root / "projects/project-a/project.cfg").write_text(config, encoding="utf-8")

    result = _verify_project(tmp_path, two_project_root)

    assert (result.stdout, result.stderr) == (f"{flag}\n", "")


@pytest.mark.rule("OVW-19")
@pytest.mark.parametrize(
    ("file_name", "line"),
    [
        ("project.cfg", "[project]\nverify_project = on"),
        ("project.cfg", "[project]\nverify_project = yes"),
        ("project.cfg", "[project]\nverify_project = True"),
        ("PROJECT.cfg", "verify_project=on"),
    ],
)
def test_another_verify_project_spelling_is_refused_reads_true_and_the_remedy_clears_it(
    tmp_path, two_project_root, file_name, line
):
    folder = two_project_root / "projects/project-a"
    for existing in folder.glob("*.cfg"):
        existing.unlink()
    cfg = folder / file_name
    cfg.write_text(f"{line}\n", encoding="utf-8")
    value = line.rsplit("=", 1)[1].strip()

    refused = _verify_project(tmp_path, two_project_root)

    assert refused.stdout == "true\n"
    lines = refused.stderr.splitlines()
    assert lines[0].split() == ["error:", "project_paths.verify_project.not_a_boolean"]
    assert f"'{value}'" in lines[1] and str(cfg) in lines[1]
    remedy = lines[2].removeprefix("remedy:").strip()
    assert run_bash(tmp_path, remedy).returncode == 0
    assert _verify_project(tmp_path, two_project_root).stdout == "true\n"
    assert _verify_project(tmp_path, two_project_root).stderr == ""


@pytest.mark.rule("REL-20")
@pytest.mark.parametrize(
    ("line", "required", "refused"),
    [
        pytest.param("cm_release_pre_tag_hook_required = true", "true", False, id="true"),
        pytest.param("cm_release_pre_tag_hook_required = True", "true", True, id="True"),
        pytest.param("cm_release_pre_tag_hook_required = yes", "true", True, id="yes"),
        pytest.param("cm_release_pre_tag_hook_required = on", "true", True, id="on"),
        pytest.param("cm_release_pre_tag_hook_required = false", "false", False, id="false"),
        pytest.param("cm_release_pre_tag_hook_required =", "false", False, id="blank"),
        pytest.param("", "false", False, id="absent"),
    ],
)
def test_the_required_hook_question_has_the_answer_the_release_enforces(
    tmp_path, two_project_root, line, required, refused
):
    cfg = two_project_root / "projects/project-a/project.cfg"
    cfg.write_text(f"[project]\nproject_name = project-a\n\n[hooks]\n{line}\n", encoding="utf-8")
    # The release's reading: with no hook anywhere, a required phase reaches cm_halt.
    enforced = (
        f"source {_TEAM}/scripts/lib/cm_release_hooks.sh\n"
        "cm_halt() { echo halted; }\n"
        f'said="$(cm_resolve_and_enforce_hook project-a pre-tag "{tmp_path}/no-hooks" "{tmp_path}/no-tree")"\n'
        '[[ "$said" == *halted* ]] && echo true || echo false'
    )

    result = _call(tmp_path, two_project_root, f"pp_hook_required project-a pre-tag\n{enforced}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [required, required]
    errors = [text for text in result.stderr.splitlines() if text.startswith("error:")]
    assert errors == (["error:   project_paths.hook_flag.not_a_boolean"] * 2 if refused else [])


@pytest.mark.rule("COMMON-11")
@pytest.mark.parametrize(
    ("registered", "given", "remedies", "note"),
    [
        pytest.param(
            [],
            "",
            ["{root}/scripts/create-project.sh --help"] * 2,
            "",
            id="none registered",
        ),
        pytest.param(
            ["my-app"],
            "",
            ["/i/inbox.sh --project my-app list", "/i/defer.sh --project my-app --until v1.2.3"],
            "",
            id="one registered",
        ),
        pytest.param(
            ["alpha", "beta"],
            "",
            ["/i/inbox.sh --project alpha list", "/i/defer.sh --help"],
            "Registered projects: alpha, beta.",
            id="several registered",
        ),
        pytest.param(
            ["alpha", "beta"],
            "my app",
            ["/i/inbox.sh --project 'my app' list", "/i/defer.sh --project 'my app' --until v1.2.3"],
            "",
            id="the project given",
        ),
    ],
)
def test_the_remedy_for_a_missing_project_names_a_project_this_install_has(tmp_path, registered, given, remedies, note):
    root = tmp_path / "root"
    root.mkdir()
    sections = "".join(f"[project:{name}]\npriority={n}\nenabled=true\n\n" for n, name in enumerate(registered, 1))
    (root / "projects.cfg").write_text(sections, encoding="utf-8")
    script = (
        f"pp_remedy_project reads '{given}' /i/inbox.sh --project '{{project}}' list\n"
        f"pp_remedy_project writes '{given}' /i/defer.sh --project '{{project}}' --until v1.2.3\n"
        f"echo \"note=$(pp_registered_projects_note '{given}')\""
    )

    result = _call(tmp_path, root, script)

    assert result.returncode == 0, result.stderr
    *printed, said = result.stdout.splitlines()
    assert printed == [remedy.format(root=root) for remedy in remedies]
    assert said.removeprefix("note=").strip() == note


_SWITCHES = [
    pytest.param("pp_verbose_mode", "debug", "verbose_mode", id="verbose_mode"),
    pytest.param("pp_reasoning_trace", "training", "reasoning_trace", id="reasoning_trace"),
]


@pytest.mark.rule("CFG-11")
@pytest.mark.parametrize(("reader", "section", "key"), _SWITCHES)
def test_a_switch_word_that_is_neither_true_nor_false_is_refused_and_reads_false(
    tmp_path, two_project_root, reader, section, key
):
    cfg = two_project_root / "projects/project-a/project.cfg"
    words = ["True", "yes", "on", "False"]
    script = "".join(
        f"printf '[{section}]\\n{key} = {word}\\n' > {cfg}\n"
        f'{reader} project-a 2> {tmp_path}/err-{word}; echo "rc=$?"\n'
        for word in words
    )

    result = _call(tmp_path, two_project_root, script)

    assert result.stdout.splitlines() == ["false", "rc=0"] * len(words), result.stderr
    remedy = ""
    for word in words:
        error, message, remedy = (tmp_path / f"err-{word}").read_text(encoding="utf-8").splitlines()
        assert error.split() == ["error:", "project_paths.switch_flag.not_a_boolean"]
        assert f"[{section}] {key}" in message and f"'{word}'" in message and str(cfg) in message
        assert f"{key} = false" in remedy

    # The remedy of the last refusal, run as printed, leaves a value the next read accepts silently.
    again = _call(tmp_path, two_project_root, f"{remedy.removeprefix('remedy:').strip()}\n{reader} project-a")

    assert (again.returncode, again.stdout, again.stderr) == (0, "false\n", "")
    assert f"{key} = false" in cfg.read_text(encoding="utf-8")


@pytest.mark.rule("CFG-11")
@pytest.mark.parametrize(("reader", "section", "key"), _SWITCHES)
def test_a_true_false_blank_or_absent_switch_reads_as_written_and_refuses_nothing(
    tmp_path, two_project_root, reader, section, key
):
    cfg = two_project_root / "projects/project-a/project.cfg"
    lines = [f"{key} = true", f"{key} = false", f"{key} =", "# absent"]
    script = "".join(f"printf '[{section}]\\n{line}\\n' > {cfg}\n{reader} project-a\n" for line in lines)

    result = _call(tmp_path, two_project_root, script)

    assert (result.returncode, result.stdout.split(), result.stderr) == (0, ["true", "false", "false", "false"], "")
