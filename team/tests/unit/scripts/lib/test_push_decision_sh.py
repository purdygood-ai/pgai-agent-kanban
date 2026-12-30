"""Tests of team/scripts/lib/push_decision.sh: may an out-of-band push site push this project."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.push_decision import NO_PUSH, NOT_A_BOOLEAN, resolve_push_decision
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

PROJECT = "project-a"
DEV_TREE = "/srv/example/dev-tree"
#: Values of push_to_remote that are neither true nor false.
REFUSED_VALUES = ["no", "False", "yes", "on", "True"]
ASK = (
    "set -euo pipefail; source scripts/lib/push_decision.sh; pp_push_decision {project}; "
    'printf "%s\\n" "$PP_PUSH_DECISION" "$PP_PUSH_DEV_TREE" "$PP_PUSH_MISSING" "$PP_PUSH_STATUS_LINE"'
)


def write_cfg(root: pathlib.Path, *lines: str, project: str = PROJECT) -> pathlib.Path:
    """Replace the project's project.cfg with a [project] section of *lines*."""
    cfg = root / "projects" / project / "project.cfg"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("[project]\n" + "".join(f"{line}\n" for line in lines), encoding="utf-8")
    return cfg


def ask(tmp_path: pathlib.Path, env: dict[str, str], project: str = PROJECT, path_dirs: tuple = ()) -> list[str]:
    """The decision, dev tree, missing piece and status line pp_push_decision sets."""
    child = build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=path_dirs, extra_env=env)
    result = run_bash(tmp_path, ASK.format(project=project), base_env=child)
    assert result.returncode == 0, result.stderr
    return result.stdout.split("\n")[:4]


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize(
    ("setting", "decision"),
    [
        pytest.param((), "push", id="absent"),
        pytest.param(("push_to_remote =",), "push", id="blank"),
        pytest.param(("push_to_remote = true",), "push", id="exactly-true"),
        pytest.param(('push_to_remote = "true"',), "push", id="quoted-true"),
        pytest.param(("push_to_remote = no",), "no-push", id="another-word"),
        pytest.param(("push_to_remote = False",), "no-push", id="another-letter-case"),
        pytest.param(("push_to_remote = false",), "no-push", id="exactly-false"),
    ],
)
def test_only_true_or_no_value_lets_a_resolved_project_push(two_project_root, tmp_path, setting, decision):
    write_cfg(two_project_root, f"dev_tree_path = {DEV_TREE}", *setting)

    answer = ask(tmp_path, {"KANBAN_ROOT": str(two_project_root)})

    assert answer == [decision, DEV_TREE, "", ""]


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize("value", REFUSED_VALUES)
def test_a_push_to_remote_neither_true_nor_false_is_refused_and_its_fix_keeps_the_project_from_pushing(
    two_project_root, tmp_path, capsys, value
):
    cfg = write_cfg(two_project_root, f"dev_tree_path = {DEV_TREE}", f"push_to_remote = {value}")
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"KANBAN_ROOT": str(two_project_root)})

    refused = run_bash(tmp_path, ASK.format(project=PROJECT) + '; printf "%s\\n" "$PP_PUSH_REFUSAL"', base_env=env)
    in_process = resolve_push_decision(two_project_root, PROJECT)

    assert refused.returncode == 0, refused.stderr
    assert refused.stdout.split("\n")[:3] == ["no-push", DEV_TREE, ""]
    contract = parse_error_contract(refused.stderr) or {}
    assert contract.get("error") == NOT_A_BOOLEAN
    assert all(part in contract["message"] for part in ("push_to_remote", f"'{value}'", str(cfg)))
    assert "To push, write push_to_remote = true instead." in contract["message"]
    assert "push_to_remote = false/" in contract["remedy"]
    assert refused.stdout.split("\n")[4] == " ".join(contract["message"].split())
    assert (in_process.decision, in_process.may_push, in_process.error) == (NO_PUSH, False, NOT_A_BOOLEAN)
    assert (parse_error_contract(capsys.readouterr().err) or {}).get("error") == NOT_A_BOOLEAN
    ran = run_bash(tmp_path, contract["remedy"])
    assert ran.returncode == 0, ran.stderr

    after = run_bash(tmp_path, ASK.format(project=PROJECT), base_env=env)

    assert after.stdout.split("\n")[:2] == ["no-push", DEV_TREE]
    assert after.stderr == ""


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize("missing", ["registration", "project-cfg", "dev-tree-path"])
def test_an_inherited_repository_never_makes_an_unresolved_project_pushable(two_project_root, tmp_path, missing):
    project = "stranger" if missing == "registration" else PROJECT
    if missing == "dev-tree-path":
        write_cfg(two_project_root, "push_to_remote = true")
    else:
        cfg = write_cfg(two_project_root, f"dev_tree_path = {DEV_TREE}", "push_to_remote = true", project=project)
        if missing == "project-cfg":
            cfg.unlink()
    inherited = {"REPO_ROOT": DEV_TREE, "PGAI_DEV_TREE_PATH": DEV_TREE}

    answer = ask(tmp_path, {"KANBAN_ROOT": str(two_project_root), **inherited}, project)

    assert answer[:3] == ["unresolved", "", missing]
    assert answer[3].startswith(f"skipped-unresolved-project: project '{project}': missing {missing}:")


@pytest.mark.rule("REL-10")
def test_a_legacy_project_config_naming_the_dev_tree_counts(two_project_root, tmp_path):
    cfg = write_cfg(two_project_root)
    cfg.unlink()
    cfg.with_name("PROJECT.cfg").write_text(f"dev_tree_path = {DEV_TREE}\n", encoding="utf-8")

    assert ask(tmp_path, {"KANBAN_ROOT": str(two_project_root)})[:2] == ["push", DEV_TREE]


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize("failure", ["exits-non-zero", "unknown-answer", "no-kanban-root"])
def test_a_resolver_that_cannot_answer_means_no_push(
    two_project_root, tmp_path, recording_shims: RecordingShims, failure
):
    write_cfg(two_project_root, f"dev_tree_path = {DEV_TREE}", "push_to_remote = true")
    env = {} if failure == "no-kanban-root" else {"KANBAN_ROOT": str(two_project_root)}
    if failure == "exits-non-zero":
        recording_shims.add("python3", stdout="decision=push\n", exit_code=1)
    elif failure == "unknown-answer":
        recording_shims.add("python3", stdout=f"decision=perhaps\ndev_tree={DEV_TREE}\n")

    answer = ask(tmp_path, env, path_dirs=(recording_shims.bin_dir,))

    assert answer[:3] == ["unresolved", "", "resolver"]
    assert PROJECT in answer[3]


@pytest.mark.rule("REL-11")
@pytest.mark.parametrize(
    ("setting", "may_push"),
    [
        pytest.param(("push_to_remote = true",), True, id="exactly-true"),
        pytest.param((), False, id="absent"),
        pytest.param(("push_to_remote = yes",), False, id="another-word"),
        pytest.param(("push_to_remote = false",), False, id="false"),
        pytest.param(("push_to_remote = True",), False, id="another-letter-case"),
    ],
)
def test_the_push_lag_check_may_push_only_on_the_exact_value_true(two_project_root, tmp_path, setting, may_push):
    cfg = write_cfg(two_project_root, f"dev_tree_path = {DEV_TREE}", *setting)
    script = f"source scripts/lib/project_paths.sh; source scripts/lib/push_decision.sh; pp_push_lag_setting '{cfg}'"
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"KANBAN_ROOT": str(two_project_root)})

    result = run_bash(tmp_path, script, base_env=env)

    assert result.returncode == 0, result.stderr
    assert (result.stdout == "true\n") is may_push


def push_lag_setting(root: pathlib.Path, tmp_path: pathlib.Path, cfg: pathlib.Path):
    """Run pp_push_lag_setting on *cfg*; the finished process."""
    script = f"source scripts/lib/project_paths.sh; source scripts/lib/push_decision.sh; pp_push_lag_setting '{cfg}'"
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"KANBAN_ROOT": str(root)})
    return run_bash(tmp_path, script, base_env=env)


@pytest.mark.rule("REL-11")
@pytest.mark.parametrize("value", REFUSED_VALUES)
def test_a_push_lag_setting_neither_true_nor_false_is_refused_and_its_fix_keeps_the_check_from_pushing(
    two_project_root, tmp_path, value
):
    cfg = write_cfg(two_project_root, f"dev_tree_path = {DEV_TREE}", f"push_to_remote = {value}")

    refused = push_lag_setting(two_project_root, tmp_path, cfg)

    assert refused.returncode == 0
    assert refused.stdout == f"{value}\n"
    contract = parse_error_contract(refused.stderr) or {}
    assert contract.get("error") == NOT_A_BOOLEAN
    assert all(part in contract["message"] for part in ("push_to_remote", f"'{value}'", str(cfg)))
    assert "To push, write push_to_remote = true instead." in contract["message"]
    assert "push_to_remote = false/" in contract["remedy"]
    ran = run_bash(tmp_path, contract["remedy"])
    assert ran.returncode == 0, ran.stderr

    after = push_lag_setting(two_project_root, tmp_path, cfg)

    assert (after.stdout, after.stderr) == ("false\n", "")


@pytest.mark.rule("REL-11")
@pytest.mark.parametrize(
    ("setting", "printed"),
    [
        ((), "unset"),
        (("push_to_remote =",), "unset"),
        (("push_to_remote = false",), "false"),
        (("push_to_remote = true",), "true"),
    ],
)
def test_an_absent_blank_or_accepted_push_lag_setting_draws_no_refusal(two_project_root, tmp_path, setting, printed):
    cfg = write_cfg(two_project_root, f"dev_tree_path = {DEV_TREE}", *setting)

    result = push_lag_setting(two_project_root, tmp_path, cfg)

    assert result.returncode == 0
    assert (result.stdout, result.stderr) == (f"{printed}\n", "")
