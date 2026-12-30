"""Tests of pgai_agent_kanban/overwatch/resolution_matrix.py: the declared-intent match and the switches it resolves."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.overwatch import resolution_matrix
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("SHIP-10")
@pytest.mark.parametrize(
    ("entry", "explains"),
    [
        pytest.param("rc/v1.0.1 leaves main on purpose, so v1.0.1 may ship.", True, id="the-same-version"),
        pytest.param("rc/v1.0.10 leaves main on purpose, so v1.0.10 may ship.", False, id="a-longer-version"),
    ],
)
def test_an_intent_entry_explains_only_the_version_it_names_whole(entry, explains):
    assert resolution_matrix.intent_entry_fully_explains(entry, ["v1.0.1", "rc/v1.0.1"]) is explains


@pytest.mark.rule("SHIP-10")
@pytest.mark.parametrize(
    "identifiers",
    [pytest.param(["v1.0.1", "BUG-0163"], id="names-only-one-of-two"), pytest.param([], id="nothing-to-name")],
)
def test_an_intent_entry_that_does_not_name_all_of_the_stop_explains_none_of_it(identifiers):
    entry = "rc/v1.0.1 leaves main on purpose, so v1.0.1 may ship."

    assert resolution_matrix.find_lane_b_declaration(identifiers, [entry]) is None


@pytest.mark.rule("SHIP-10")
@pytest.mark.parametrize(
    ("text", "names"),
    [
        pytest.param("Filed as BUG-0001-alpha.", ["BUG-0001-alpha"], id="a-bug-name-ending-the-sentence"),
        pytest.param("See docs/setup.md for v1.0.1.", ["docs/setup.md", "v1.0.1"], id="a-path-and-a-version"),
        pytest.param("The search is slow on ai_rc/v1.0.1.", ["ai_rc/v1.0.1"], id="a-branch-ending-the-sentence"),
    ],
)
def test_the_full_stop_that_ends_a_sentence_is_not_part_of_the_name_it_follows(text, names):
    found = resolution_matrix.extract_identifiers(text)

    assert found == names
    assert resolution_matrix.intent_entry_fully_explains(f"{' and '.join(names)} are intended.", found) is True


@pytest.mark.rule("SHIP-10")
def test_a_name_ending_a_sentence_is_not_explained_by_an_entry_naming_a_longer_version():
    found = resolution_matrix.extract_identifiers("The search is slow on ai_rc/v1.0.1.")

    assert resolution_matrix.intent_entry_fully_explains("The slow search on ai_rc/v1.0.10 is intended.", found) is False


def _gate(tasks: pathlib.Path, name: str, *, retired: bool) -> None:
    gate = tasks / name
    gate.mkdir(parents=True)
    readme = "# Task\n\n## Role\nHUMAN\n"
    if retired:
        readme += "\n## Retired\n2026-12-20T00:00:00Z: ai_rc/v1.0.1 was canceled\n"
    (gate / "README.md").write_text(readme, encoding="utf-8")
    (gate / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")


@pytest.mark.rule("OVW-28")
@pytest.mark.parametrize(
    ("gates", "present"),
    [
        pytest.param({}, False, id="no-gate"),
        pytest.param({"HUMAN-APPROVE-v1.0.1-905": True}, False, id="only-a-retired-gate"),
        pytest.param({"HUMAN-APPROVE-v1.0.1-905": True, "HUMAN-APPROVE-v1.0.1-910": False}, True, id="a-live-gate"),
        pytest.param({"HUMAN-APPROVE-v1.0.10-905": False}, False, id="a-gate-of-another-version"),
    ],
)
def test_only_an_approval_gate_that_is_not_retired_counts_as_present(tmp_path: pathlib.Path, gates, present):
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    for name, retired in gates.items():
        _gate(tasks, name, retired=retired)
    evidence = resolution_matrix.BlockEvidence(
        project_tasks_dir=str(tasks), target_version="v1.0.1", max_rc_retries=3, attempt=1
    )

    assert resolution_matrix.extract_facts(evidence).approval_gate_present is present


@pytest.mark.rule("OVW-28")
def test_an_approval_gate_counts_as_present_when_the_tasks_folder_is_not_known():
    evidence = resolution_matrix.BlockEvidence(target_version="v1.0.1", max_rc_retries=3, attempt=1)

    assert resolution_matrix.extract_facts(evidence).approval_gate_present is True


STRAY = "this line is not a setting\n"
RESOLVERS = {
    "block_triage": ("overwatch", "pp_block_triage", resolution_matrix.resolve_block_triage),
    "overwatch_resolve": ("release", "pp_overwatch_resolve", resolution_matrix.resolve_overwatch_resolve),
}


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize("cfg", ["projects/demo/project.cfg", "kanban.cfg"])
@pytest.mark.parametrize(("key", "value"), [("block_triage", "false"), ("overwatch_resolve", "true")])
def test_a_stray_line_leaves_a_switch_the_same_in_bash_and_python(tmp_path: pathlib.Path, cfg, key, value):
    section, accessor, resolve = RESOLVERS[key]
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "kanban.cfg").write_text("[paths]\n", encoding="utf-8")
    (tmp_path / cfg).write_text(f"[project]\n{STRAY}\n[{section}]\n{key} = {value}\n", encoding="utf-8")
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path)})

    bash = run_bash(tmp_path, f"source scripts/lib/project_paths.sh; {accessor} demo", base_env=env)

    answers = {"bash": bash.stdout.strip(), "python": str(resolve("demo", str(tmp_path))).lower()}
    assert answers == {"bash": value, "python": value}


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    ("key", "value", "again"), [("block_triage", "false", "true"), ("overwatch_resolve", "true", "false")]
)
def test_a_section_written_twice_leaves_a_switch_the_same_in_bash_and_python(tmp_path, key, value, again):
    section, accessor, resolve = RESOLVERS[key]
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "kanban.cfg").write_text("[paths]\n", encoding="utf-8")
    (tmp_path / "projects" / "demo" / "project.cfg").write_text(
        f"[{section}]\n{key} = {value}\n\n[{section}]\n{key} = {again}\n", encoding="utf-8"
    )
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path)})

    bash = run_bash(tmp_path, f"source scripts/lib/project_paths.sh; {accessor} demo", base_env=env)

    assert bash.stdout.strip() in ("true", "false")
    assert str(resolve("demo", str(tmp_path))).lower() == bash.stdout.strip()


@pytest.mark.rule("CFG-02")
def test_a_stray_line_leaves_the_retry_ceiling_the_same_in_bash_and_python(tmp_path):
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "kanban.cfg").write_text("[paths]\n", encoding="utf-8")
    (tmp_path / "projects" / "demo" / "project.cfg").write_text(
        f"[project]\n{STRAY}\n[release]\nmax_rc_retries = 5\n", encoding="utf-8"
    )
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path)})

    bash = run_bash(tmp_path, "source scripts/lib/project_paths.sh; pp_max_rc_retries demo", base_env=env)

    assert bash.stdout.strip() == "5"
    assert resolution_matrix.resolve_max_rc_retries("demo", str(tmp_path)) == 5


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    ("release_lines", "refusal"),
    [
        pytest.param("", "max_rc_retries is required but absent for project 'demo'", id="absent"),
        pytest.param("max_rc_retries = many\n", "invalid value 'many'", id="not-a-whole-number"),
    ],
)
def test_a_retry_ceiling_below_a_stray_line_that_is_absent_or_no_number_is_refused_by_name(
    tmp_path, release_lines, refusal
):
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "kanban.cfg").write_text(f"{STRAY}[release]\n{release_lines}", encoding="utf-8")

    with pytest.raises(resolution_matrix.CeilingConfigError, match=refusal):
        resolution_matrix.resolve_max_rc_retries("demo", str(tmp_path))


@pytest.mark.rule("CFG-02")
def test_a_stray_line_and_no_overwatch_resolve_in_either_file_reads_false(tmp_path):
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "kanban.cfg").write_text(f"[release]\n{STRAY}", encoding="utf-8")
    (tmp_path / "projects" / "demo" / "project.cfg").write_text(f"{STRAY}[project]\n", encoding="utf-8")

    assert resolution_matrix.resolve_overwatch_resolve("demo", str(tmp_path)) is False


RC = "ai_rc/v1.0.1"


def _merge_onto_rc(repo, branch: str, *message: str) -> None:
    """Commit on a new *branch* off the RC branch, then merge it --no-ff back with *message* (git's own when empty)."""
    repo.git("checkout", "-q", "-b", branch, RC)
    repo.commit(f"{branch.replace('/', '-')}.txt", f"{branch}\n", f"work on {branch}")
    repo.git("checkout", "-q", RC)
    paragraphs = [arg for text in message for arg in ("-m", text)] or ["--no-edit"]
    repo.git("merge", "-q", "--no-ff", *paragraphs, branch)


def _task_merges_and_a_script_commit(repo) -> None:
    _merge_onto_rc(repo, "ai_feature/CODER-20261226-1002-build")
    _merge_onto_rc(repo, "ai_feature/WRITER-20261226-003-docs")
    repo.git("commit", "-q", "--allow-empty", "-m", "Stamp the notes", "-m", "Kanban-Script-Commit: notes-status")


def _direct_commit(repo) -> None:
    repo.commit("hotfix.txt", "fix\n", "Fix the login crash")


def _merged_pull_request(repo) -> None:
    _merge_onto_rc(repo, "hotfix-login", "Merge pull request #12 from acme/hotfix-login")


def _merged_pull_request_naming_a_task_below_its_subject(repo) -> None:
    _merge_onto_rc(
        repo,
        "hotfix-login",
        "Merge pull request #12 from acme/hotfix-login",
        "Repairs what CODER-20261226-902-build broke",
    )


def _merge_of_main(repo) -> None:
    repo.git("checkout", "-q", "ai_main")
    repo.commit("main.txt", "main\n", "main moves on")
    repo.git("checkout", "-q", RC)
    repo.git("merge", "-q", "--no-ff", "--no-edit", "ai_main")


@pytest.mark.rule("OVW-20")
@pytest.mark.parametrize(
    ("history", "operator_work"),
    [
        pytest.param(_task_merges_and_a_script_commit, False, id="task-merges-and-a-script-commit"),
        pytest.param(_direct_commit, True, id="a-direct-commit"),
        pytest.param(_merged_pull_request, True, id="a-merged-pull-request"),
        pytest.param(_merged_pull_request_naming_a_task_below_its_subject, True, id="a-task-named-below-the-subject"),
        pytest.param(_merge_of_main, True, id="a-merge-of-main"),
    ],
)
def test_only_task_merges_and_script_commits_leave_an_rc_branch_free_of_operator_work(
    throwaway_repo, history, operator_work
):
    throwaway_repo.git("checkout", "-q", "-b", RC)
    _task_merges_and_a_script_commit(throwaway_repo)
    if history is not _task_merges_and_a_script_commit:
        history(throwaway_repo)

    found = resolution_matrix.operator_commit_in_rc_lineage(str(throwaway_repo.tree), RC, "ai_main")

    assert found is operator_work
