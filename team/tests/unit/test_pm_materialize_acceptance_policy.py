"""
test_pm_materialize_acceptance_policy.py
========================================
Materializer-level tests for the targeted-test acceptance policy.

When pm_materialize.py emits a CODER or WRITER ticket, full invocations of
the project's configured runners in its acceptance criteria and constraints
are rewritten to the project's targeted run, the targeted-test constraint
is appended, each rewrite is narrated on stderr and recorded in
``## Notes``, and the project's pre-merge criterion closes the acceptance
criteria. The commands come from the project's own project.cfg
``[testing]`` keys: most tests here write the kanban project's values
(``_write_runner_cfg``); a project that sets neither key gets no runner
criterion, constraint or rewrite. TESTER and CM tickets render
byte-identically to output without the policy. A ticket naming a shipped
release-notes file gets nothing about CHANGELOG.

Three layers:
  1. The real CLI entry point as a subprocess (as pm-agent.sh invokes it),
     asserting the rendered CODER README and the stderr narration.
  2. In-process ticket emission into two roots — one with the policy, one
     with it replaced by a pass-through — comparing README bytes per role.
  3. resolve_test_runner_config against its bash twins in project_paths.sh.

All temp paths use pytest's ``tmp_path`` fixture (never bare /tmp).
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

import pytest

try:
    import pm_agent.pm_materialize as pm  # installed via pm_agent package
    from pm_agent.lib import acceptance_policy as ap
except ImportError:
    sys.path.insert(0, str(pathlib.Path(__file__).parent.parent.parent / "pm-agent"))
    import pm_materialize as pm  # type: ignore[no-redef]
    from lib import acceptance_policy as ap  # type: ignore[no-redef]

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_DEV_TREE_ROOT = _TEAM_DIR.parent
_MATERIALIZE_SCRIPT = _TEAM_DIR / "pm-agent" / "pm_materialize.py"

BARE_RUNNER_CRITERION = "`bash team/scripts/run-unit-tests.sh` exits 0"

# The kanban project's own [testing] commands, as its project.cfg sets them.
KANBAN_TARGETED = (
    "bash team/scripts/run-unit-tests.sh --files {files} && "
    "bash team/scripts/run-integration-tests.sh --files {files}"
)
KANBAN_PRE_MERGE = "bash team/scripts/run-unit-tests.sh --pre-merge"
KANBAN = ap.RunnerConfig(targeted_command=KANBAN_TARGETED, pre_merge_command=KANBAN_PRE_MERGE)
TARGETED_RUN_CRITERION = KANBAN.targeted_criterion()
TARGETED_RUN_CONSTRAINT = KANBAN.targeted_constraint()
PRE_MERGE_CRITERION = KANBAN.pre_merge_criterion()


def _write_runner_cfg(project_root, targeted=KANBAN_TARGETED, pre_merge=KANBAN_PRE_MERGE):
    """Give *project_root* a project.cfg whose [testing] keys are the given commands."""
    project_root = pathlib.Path(project_root)
    project_root.mkdir(parents=True, exist_ok=True)
    (project_root / "project.cfg").write_text(
        "[project]\nworkflow_type = release\n\n[testing]\n"
        f"targeted_test_command = {targeted}\npre_merge_command = {pre_merge}\n",
        encoding="utf-8",
    )
    return project_root


def _plan_task(sequence, slug, role, acceptance, constraints=None, notes="none"):
    """A plan-JSON task entry in the shape the pm subagent emits."""
    return {
        "sequence": sequence,
        "slug": slug,
        "title": slug.replace("-", " ").title(),
        "role": role,
        "assigned_agent": role.lower(),
        "working_directory": "REPLACED_BELOW",
        "git_repo": "none",
        "source_branch": "none",
        "goal": "Do the work.",
        "inputs": [],
        "context_paths": [],
        "required_output": "Done.",
        "constraints": list(constraints or []),
        "acceptance_criteria": list(acceptance),
        "depends_on": [],
        "notes": notes,
    }


def _section(readme: str, heading: str) -> str:
    """Return the body of a ``## <heading>`` section of a README."""
    match = re.search(rf"^##\s+{re.escape(heading)}\s*\n(.*?)(?=^##\s|\Z)", readme, re.M | re.S)
    assert match, f"section '## {heading}' missing from README:\n{readme}"
    return match.group(1)


def _run_materialize(plan: dict, team_root: pathlib.Path, tmp_path: pathlib.Path):
    """Invoke the real pm_materialize.py entry point against a throwaway root.

    The workflow definitions resolve from this dev tree, and --team-root
    alone decides where tickets land. The child environment is built from
    an explicit minimal set (PATH, a scratch HOME, LANG, and the one root
    this test is about) rather than inherited, so no PGAI_* path override
    or other variable exported by the invoking shell can reach the
    materializer and change the README bytes the golden comparison reads.
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    for task in plan.get("tasks", []):
        task["working_directory"] = str(workspace)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(_DEV_TREE_ROOT)},
    )

    return subprocess.run(
        [
            sys.executable,
            str(_MATERIALIZE_SCRIPT),
            str(plan_path),
            "--team-root",
            str(team_root),
            "--owner",
            "CLAUDE",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def _only_folder(tasks_root: pathlib.Path, role: str) -> pathlib.Path:
    folders = [d for d in tasks_root.iterdir() if d.is_dir() and d.name.startswith(f"{role}-")]
    assert len(folders) == 1, f"expected one {role} folder, got {[f.name for f in folders]}"
    return folders[0]


# ---------------------------------------------------------------------------
# Layer 1 — real entry point
# ---------------------------------------------------------------------------


def test_real_entry_point_rewrites_bare_runner_acceptance_on_coder_ticket(
    tmp_path: pathlib.Path,
) -> None:
    team_root = _write_runner_cfg(tmp_path / "team_root")
    plan = {
        "workflow_type": "release",
        "target_version": "v1.0.0",
        "test_required": "true",
        "human_approval_required": "auto",
        "project_name": "acceptance-policy-fixture",
        "tasks": [
            _plan_task(
                1, "implement-thing", "CODER", ["The thing works.", BARE_RUNNER_CRITERION], constraints=["Be careful."]
            ),
        ],
    }

    result = _run_materialize(plan, team_root, tmp_path)
    assert result.returncode == 0, f"STDOUT: {result.stdout}\nSTDERR: {result.stderr}"

    coder_dir = _only_folder(team_root / "tasks", "CODER")
    readme = (coder_dir / "README.md").read_text()

    acceptance = _section(readme, "Acceptance Criteria")
    assert "--files" in acceptance
    assert f"- [ ] {TARGETED_RUN_CRITERION}" in acceptance
    assert f"- [ ] {BARE_RUNNER_CRITERION}\n" not in acceptance
    assert "- [ ] The thing works." in acceptance

    constraints = _section(readme, "Constraints")
    assert f"- {TARGETED_RUN_CONSTRAINT}" in constraints
    assert constraints.count(TARGETED_RUN_CONSTRAINT) == 1
    assert "- Be careful." in constraints

    notes = _section(readme, "Notes")
    assert "Targeted-test policy:" in notes
    assert BARE_RUNNER_CRITERION in notes

    narration = [line for line in result.stderr.splitlines() if "acceptance-policy:" in line and coder_dir.name in line]
    assert len(narration) == 1, result.stderr
    assert "rewrote full-runner acceptance criterion" in narration[0]
    assert "run-unit-tests.sh" in narration[0]

    # The injected TESTER ticket carries neither the rewrite nor the constraint.
    tester_readme = (_only_folder(team_root / "tasks", "TESTER") / "README.md").read_text()
    assert TARGETED_RUN_CONSTRAINT not in tester_readme
    assert "Targeted-test policy:" not in tester_readme


def test_real_entry_point_keeps_runner_prohibitions_in_constraints_as_written(
    tmp_path: pathlib.Path,
) -> None:
    team_root = _write_runner_cfg(tmp_path / "team_root")
    prohibitions = [
        "Do not run `run-unit-tests.sh` (the full suite) on this ticket.",
        "Do not modify `team/scripts/run-integration-tests.sh`.",
        "Never run run-integration-tests.sh on this ticket: it needs Docker.",
    ]
    full_run_constraint = "Before merging, run bash team/scripts/run-unit-tests.sh --coverage"
    plan = {
        "workflow_type": "release",
        "target_version": "v1.0.0",
        "test_required": "true",
        "human_approval_required": "auto",
        "project_name": "acceptance-policy-fixture",
        "tasks": [
            _plan_task(1, "keep-prohibitions", "CODER", ["The thing works."], constraints=prohibitions),
            _plan_task(2, "rewrite-request", "WRITER", ["The guide explains it."], constraints=[full_run_constraint]),
        ],
    }

    result = _run_materialize(plan, team_root, tmp_path)
    assert result.returncode == 0, f"STDOUT: {result.stdout}\nSTDERR: {result.stderr}"

    coder_dir = _only_folder(team_root / "tasks", "CODER")
    readme = (coder_dir / "README.md").read_text()
    bullets = [line[2:] for line in _section(readme, "Constraints").splitlines() if line.startswith("- ")]
    # The plan's three constraints, as written and in order, followed only by
    # the targeted-run constraint every CODER and WRITER ticket carries.
    assert bullets == prohibitions + [TARGETED_RUN_CONSTRAINT], readme
    assert TARGETED_RUN_CRITERION not in _section(readme, "Constraints")
    assert "Targeted-test policy:" not in _section(readme, "Notes")
    assert not [line for line in result.stderr.splitlines() if "acceptance-policy:" in line and coder_dir.name in line]

    # A constraint that asks for a full run becomes the targeted-run
    # constraint, never the acceptance criterion.
    writer_dir = _only_folder(team_root / "tasks", "WRITER")
    writer_readme = (writer_dir / "README.md").read_text()
    writer_constraints = _section(writer_readme, "Constraints")
    assert [line[2:] for line in writer_constraints.splitlines() if line.startswith("- ")] == [TARGETED_RUN_CONSTRAINT]
    assert TARGETED_RUN_CRITERION not in writer_constraints
    assert full_run_constraint in _section(writer_readme, "Notes")


def test_real_entry_point_closes_coder_and_writer_criteria_with_pre_merge(
    tmp_path: pathlib.Path,
) -> None:
    team_root = _write_runner_cfg(tmp_path / "team_root")
    plan = {
        "workflow_type": "release",
        "target_version": "v1.0.0",
        "test_required": "true",
        "human_approval_required": "auto",
        "project_name": "acceptance-policy-fixture",
        "tasks": [
            _plan_task(1, "implement-thing", "CODER", ["The thing works.", BARE_RUNNER_CRITERION]),
            # The plan already wrote the fixed text, mid-list: it still
            # renders once, last.
            _plan_task(2, "document-thing", "WRITER", [PRE_MERGE_CRITERION, "The guide explains the thing."]),
        ],
    }

    result = _run_materialize(plan, team_root, tmp_path)
    assert result.returncode == 0, f"STDOUT: {result.stdout}\nSTDERR: {result.stderr}"

    expected_line = f"- [ ] {PRE_MERGE_CRITERION}"
    for role in ("CODER", "WRITER"):
        readme = (_only_folder(team_root / "tasks", role) / "README.md").read_text()
        bullets = [line for line in _section(readme, "Acceptance Criteria").splitlines() if line.startswith("- [ ]")]
        assert bullets[-1] == expected_line, f"{role} README:\n{readme}"
        assert bullets.count(expected_line) == 1, f"{role} README:\n{readme}"

    # Placing the criterion is not a rewrite: the WRITER ticket, which names
    # no other runner, gets no policy note and no narration.
    writer_dir = _only_folder(team_root / "tasks", "WRITER")
    writer_readme = (writer_dir / "README.md").read_text()
    assert "Targeted-test policy:" not in _section(writer_readme, "Notes")
    assert not [
        line for line in result.stderr.splitlines() if "acceptance-policy:" in line and writer_dir.name in line
    ], result.stderr

    for folder in (team_root / "tasks").iterdir():
        if folder.is_dir() and folder.name.split("-", 1)[0] in ("TESTER", "CM"):
            assert PRE_MERGE_CRITERION not in (folder / "README.md").read_text(), folder.name


# ---------------------------------------------------------------------------
# Layer 2 — byte identity against output without the policy
# ---------------------------------------------------------------------------


def _emit_plan(tasks_root: pathlib.Path, team_root: pathlib.Path, tasks=None) -> dict:
    """Emit a release plan into *tasks_root*; return {task_id: README text}.

    By default the plan holds a CODER ticket and a plan-authored TESTER
    ticket that both name a bare runner; *tasks* replaces those plan-authored
    entries. The injected CM/TESTER bookends are always added.
    """
    if tasks is None:
        tasks = [
            _plan_task(1, "implement-thing", "CODER", [BARE_RUNNER_CRITERION], constraints=["Be careful."]),
            _plan_task(
                2,
                "verify-thing-by-hand",
                "TESTER",
                [BARE_RUNNER_CRITERION],
                constraints=["bash team/scripts/run-integration-tests.sh exits 0"],
            ),
        ]
    for i, task in enumerate(tasks, start=1):
        task["working_directory"] = str(_workspace(team_root))
        task["task_id"] = f"{task['role']}-20260101-{i:03d}-{task['slug']}"
        task["prerequisite_ids"] = []
    pm.inject_cm_bookends(tasks, "v1.0.0", "20260101", 10, "CLAUDE")

    tasks_root.mkdir(parents=True)
    rendered = {}
    for task in tasks:
        task_id = pm.create_task_folder(
            task,
            str(team_root),
            release_version="v1.0.0",
            workflow_type="release",
            tasks_root=str(tasks_root),
        )
        assert task_id, f"emission refused for {task['task_id']}"
        rendered[task_id] = (tasks_root / task_id / "README.md").read_bytes()
    return rendered


def _workspace(team_root: pathlib.Path) -> pathlib.Path:
    path = team_root / "workspace"
    path.mkdir(exist_ok=True)
    return path


def test_tester_and_cm_readmes_are_byte_identical_to_output_without_policy(
    tmp_path: pathlib.Path,
    monkeypatch,
) -> None:
    team_root = _write_runner_cfg(tmp_path / "team_root")

    with_policy = _emit_plan(tmp_path / "with_policy", team_root)

    def _no_policy(role, acceptance_criteria, constraints, **_kwargs):
        return ap.PolicyResult(
            acceptance_criteria=list(acceptance_criteria or []),
            constraints=list(constraints or []),
        )

    monkeypatch.setattr(pm, "apply_acceptance_policy", _no_policy)
    golden = _emit_plan(tmp_path / "golden", team_root)

    assert set(with_policy) == set(golden)
    roles_seen = set()
    for task_id, golden_bytes in golden.items():
        role = task_id.split("-", 1)[0]
        roles_seen.add(role)
        if role == "CODER":
            # The pass-through really disabled the policy: CODER output differs.
            assert with_policy[task_id] != golden_bytes
        else:
            assert with_policy[task_id] == golden_bytes, f"{task_id} README changed under the acceptance policy"
    assert {"CODER", "TESTER", "CM"} <= roles_seen


def test_pre_merge_criterion_changes_only_coder_and_writer_readmes(
    tmp_path: pathlib.Path,
    monkeypatch,
) -> None:
    """Against output without the pre-merge criterion, CODER and WRITER
    READMEs differ by exactly that one criterion line and the TESTER and CM
    READMEs (plan-authored and injected bookends) are byte-identical."""
    team_root = _write_runner_cfg(tmp_path / "team_root")

    def _plan():
        return [
            _plan_task(
                1, "implement-thing", "CODER", [BARE_RUNNER_CRITERION, "It works."], constraints=["Be careful."]
            ),
            _plan_task(2, "document-thing", "WRITER", ["The guide explains it."]),
            _plan_task(3, "verify-thing-by-hand", "TESTER", [BARE_RUNNER_CRITERION]),
        ]

    with_criterion = _emit_plan(tmp_path / "with_criterion", team_root, _plan())

    real_policy = pm.apply_acceptance_policy

    def _policy_without_pre_merge(role, acceptance_criteria, constraints, **kwargs):
        result = real_policy(role, acceptance_criteria, constraints, **kwargs)
        return ap.PolicyResult(
            acceptance_criteria=[c for c in result.acceptance_criteria if c != PRE_MERGE_CRITERION],
            constraints=result.constraints,
            rewrites=result.rewrites,
            constraint_added=result.constraint_added,
        )

    monkeypatch.setattr(pm, "apply_acceptance_policy", _policy_without_pre_merge)
    golden = _emit_plan(tmp_path / "golden", team_root, _plan())

    assert set(with_criterion) == set(golden)
    criterion_line = f"- [ ] {PRE_MERGE_CRITERION}\n".encode()
    roles_seen = set()
    for task_id, golden_bytes in golden.items():
        role = task_id.split("-", 1)[0]
        roles_seen.add(role)
        if role in ("CODER", "WRITER"):
            assert with_criterion[task_id].count(criterion_line) == 1, task_id
            assert (
                with_criterion[task_id].replace(criterion_line, b"", 1) == golden_bytes
            ), f"{task_id} README differs by more than the pre-merge criterion"
        else:
            assert with_criterion[task_id] == golden_bytes, f"{task_id} README changed under the pre-merge criterion"
    assert {"CODER", "WRITER", "TESTER", "CM"} <= roles_seen


# ---------------------------------------------------------------------------
# Tickets naming shipped release notes get nothing about CHANGELOG
# ---------------------------------------------------------------------------


def _folder_by_slug(tasks_root: pathlib.Path, slug: str) -> pathlib.Path:
    folders = [d for d in tasks_root.iterdir() if d.is_dir() and d.name.endswith(f"-{slug}")]
    assert len(folders) == 1, f"expected one folder for {slug}, got {[f.name for f in folders]}"
    return folders[0]


def _prerequisites(folder: pathlib.Path) -> list:
    body = _section((folder / "README.md").read_text(), "Prerequisites")
    return [line[2:].strip() for line in body.splitlines() if line.startswith("- ")]


def test_tickets_naming_shipped_release_notes_get_no_changelog_step_or_prerequisite(
    tmp_path: pathlib.Path,
) -> None:
    """CODER and WRITER tickets whose Required Output and criteria name a
    release-notes file older than the plan's target_version render exactly
    as any other worker ticket: no CHANGELOG criterion, constraint, note or
    narration, and no prerequisite beyond the RC-open bookend and their own
    depends_on."""
    team_root = _write_runner_cfg(tmp_path / "team_root")

    coder = _plan_task(
        1,
        "fix-shipped-notes-bullet",
        "CODER",
        ["`release-notes/v2.41.0.md` names the right bug."],
        constraints=["Be careful."],
    )
    coder["required_output"] = "release-notes/v2.41.0.md with the corrected Fixed bullet."
    writer = _plan_task(2, "correct-older-notes", "WRITER", ["The v2.40.0 notes read correctly."])
    writer["required_output"] = "release-notes/v2.40.0.md with the corrected bullet."
    follow_up = _plan_task(3, "correct-later-notes", "WRITER", ["The v2.41.3 notes read correctly."])
    follow_up["required_output"] = "release-notes/v2.41.3.md with the corrected bullet."
    follow_up["depends_on"] = [1]
    tickets = [coder, writer, follow_up]
    plan = {
        "workflow_type": "release",
        "target_version": "v2.41.5",
        "test_required": "true",
        "human_approval_required": "auto",
        "project_name": "acceptance-policy-fixture",
        "tasks": tickets,
    }

    result = _run_materialize(plan, team_root, tmp_path)
    assert result.returncode == 0, f"STDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "changelog" not in result.stderr.lower(), result.stderr

    tasks_root = team_root / "tasks"
    cm_open = [d.name for d in tasks_root.iterdir() if d.is_dir() and d.name.startswith("CM-") and "open-rc" in d.name]
    assert len(cm_open) == 1, cm_open
    dirs = {t["sequence"]: _folder_by_slug(tasks_root, t["slug"]) for t in tickets}

    for task in tickets:
        folder = dirs[task["sequence"]]
        readme = (folder / "README.md").read_text()
        for heading in ("Acceptance Criteria", "Constraints", "Notes"):
            assert "changelog" not in _section(readme, heading).lower(), f"{folder.name} ## {heading}:\n{readme}"
        bullets = [
            line[len("- [ ] ") :]
            for line in _section(readme, "Acceptance Criteria").splitlines()
            if line.startswith("- [ ] ")
        ]
        assert bullets == task["acceptance_criteria"] + [PRE_MERGE_CRITERION], readme
        own_depends = [dirs[seq].name for seq in task["depends_on"]]
        assert sorted(_prerequisites(folder)) == sorted(cm_open + own_depends), folder.name

    # Materializing writes no bug ledger.
    assert not (team_root / "bugs").exists()


# ---------------------------------------------------------------------------
# The runner commands come from the plan's project's own project.cfg
# ---------------------------------------------------------------------------


def _single_coder_plan(acceptance, constraints=None):
    return {
        "workflow_type": "release",
        "target_version": "v1.0.0",
        "test_required": "true",
        "human_approval_required": "auto",
        "project_name": "acceptance-policy-fixture",
        "tasks": [_plan_task(1, "implement-thing", "CODER", acceptance, constraints=constraints)],
    }


@pytest.mark.parametrize(
    "cfg_text",
    [
        None,
        "[project]\nworkflow_type = release\n",
        "[project]\nworkflow_type = release\n\n[testing]\ntargeted_test_command =\npre_merge_command =\n",
    ],
    ids=["no-project-cfg", "no-testing-section", "blank-keys"],
)
def test_project_without_runner_commands_gets_no_runner_criterion_or_constraint(
    tmp_path: pathlib.Path,
    cfg_text,
) -> None:
    team_root = tmp_path / "team_root"
    team_root.mkdir()
    if cfg_text is not None:
        (team_root / "project.cfg").write_text(cfg_text, encoding="utf-8")

    result = _run_materialize(
        _single_coder_plan(["The thing works.", BARE_RUNNER_CRITERION], ["Be careful."]),
        team_root,
        tmp_path,
    )
    assert result.returncode == 0, f"STDOUT: {result.stdout}\nSTDERR: {result.stderr}"

    readme = (_only_folder(team_root / "tasks", "CODER") / "README.md").read_text()
    bullets = [line for line in _section(readme, "Acceptance Criteria").splitlines() if line.startswith("- [ ]")]
    # The plan's own criteria, a bare runner included, are left as written.
    assert bullets == ["- [ ] The thing works.", f"- [ ] {BARE_RUNNER_CRITERION}"], readme
    constraints = _section(readme, "Constraints")
    assert "- Be careful." in constraints
    assert "Run only the tests" not in constraints
    assert "Targeted-test policy:" not in _section(readme, "Notes")
    assert "acceptance-policy:" not in result.stderr
    assert "team/scripts/run-unit-tests.sh --" not in readme


def test_project_with_its_own_runner_commands_gets_exactly_those_criteria(
    tmp_path: pathlib.Path,
) -> None:
    team_root = _write_runner_cfg(
        tmp_path / "team_root",
        targeted="scripts/test.sh --only {files}",
        pre_merge="scripts/test.sh --quick",
    )
    result = _run_materialize(
        _single_coder_plan(["The thing works.", "`scripts/test.sh` exits 0", BARE_RUNNER_CRITERION]),
        team_root,
        tmp_path,
    )
    assert result.returncode == 0, f"STDOUT: {result.stdout}\nSTDERR: {result.stderr}"

    readme = (_only_folder(team_root / "tasks", "CODER") / "README.md").read_text()
    bullets = [line for line in _section(readme, "Acceptance Criteria").splitlines() if line.startswith("- [ ]")]
    assert bullets == [
        "- [ ] The thing works.",
        "- [ ] `scripts/test.sh --only <the test files this ticket adds or changes>` exits 0.",
        # The kanban's runner is not this project's: left as written.
        f"- [ ] {BARE_RUNNER_CRITERION}",
        "- [ ] `scripts/test.sh --quick` exits 0 before merging.",
    ], readme
    constraints = _section(readme, "Constraints")
    assert (
        "- Run only the tests for the files you changed using `--only`. "
        "The full gated suites run once per RC in the TESTER task."
    ) in constraints
    assert PRE_MERGE_CRITERION not in readme
    assert TARGETED_RUN_CRITERION not in readme
    narration = [line for line in result.stderr.splitlines() if "acceptance-policy:" in line]
    assert len(narration) == 1 and "`scripts/test.sh` exits 0" in narration[0], result.stderr


# ---------------------------------------------------------------------------
# Layer 3 — the Python resolver answers what the bash accessors answer
# ---------------------------------------------------------------------------


_PROJECT_PATHS = _TEAM_DIR / "scripts" / "lib" / "project_paths.sh"


def _bash_accessors(kanban_root: pathlib.Path, project: str, tmp_path: pathlib.Path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={
            "KANBAN_ROOT": str(kanban_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
        },
    )
    script = (
        'source "$1"; printf "%s\\n" "$(pp_targeted_test_command "$2")"; '
        'printf "%s\\n" "$(pp_pre_merge_command "$2")"'
    )
    done = subprocess.run(
        ["bash", "-c", script, "bash", str(_PROJECT_PATHS), project],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.split("\n")[:2]


@pytest.mark.parametrize(
    "cfg_name, cfg_text, expected",
    [
        (
            "project.cfg",
            "[testing]\ntargeted_test_command = "
            + KANBAN_TARGETED
            + "\npre_merge_command = "
            + KANBAN_PRE_MERGE
            + "\n",
            (KANBAN_TARGETED, KANBAN_PRE_MERGE),
        ),
        ("project.cfg", "[testing]\ntargeted_test_command = x.sh -f {files}  # note\n", ("x.sh -f {files}", "")),
        ("project.cfg", "[testing]\ntargeted_test_command =\npre_merge_command =\n", ("", "")),
        ("project.cfg", "[release]\npre_merge_command = elsewhere\n", ("", "")),
        ("PROJECT.cfg", "pre_merge_command = make check\n", ("", "make check")),
        (None, None, ("", "")),
    ],
    ids=["kanban", "inline-comment", "blank", "wrong-section", "legacy", "no-cfg"],
)
def test_resolver_matches_the_project_paths_accessors(
    tmp_path: pathlib.Path,
    cfg_name,
    cfg_text,
    expected,
) -> None:
    kanban_root = tmp_path / "kanban"
    project_root = kanban_root / "projects" / "demo"
    project_root.mkdir(parents=True)
    if cfg_name:
        (project_root / cfg_name).write_text(cfg_text, encoding="utf-8")

    config = pm.resolve_test_runner_config(str(project_root))
    assert (config.targeted_command, config.pre_merge_command) == expected
    assert _bash_accessors(kanban_root, "demo", tmp_path) == list(expected)
