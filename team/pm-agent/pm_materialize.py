#!/usr/bin/env python3
"""
pm_materialize.py — Take a task plan JSON from the pm subagent
and create the actual task folders, README.md files, status.md files,
and backlog queue entries.

Usage:
    python3 pm_materialize.py task_plan.json [--team-root /path/to/kanban] [--dry-run]

This is invoked by scripts/pm-agent.sh after the pm subagent
produces the plan JSON. You can also run it directly if you have an
existing plan file you want to re-materialize.

Plan JSON schema (per task):
    sequence            int
    slug                str (kebab-case, < 30 chars)
    title               str
    role                "CODER" or "WRITER"
    assigned_agent      str (optional) — e.g. "coder", "writer". Overrides role-based routing.
    working_directory   str — absolute path, "local-development-only", or "none".
                              A task the wake runs in an isolated worktree
                              (CODER/WRITER/TESTER in a git workflow) renders
                              "(assigned at dispatch — isolated worktree)"
                              in its README instead.
    git_repo            str — repo URL or "none". In a git workflow the README
                              renders the project.cfg git_repo_url when
                              the push decision pushes for its push_to_remote
                              (absent, blank or true), else
                              "local (no remote in use)" — never "none".
    source_branch       str — typically "main" or "rc/<version>", or "none" if no git
    goal                str
    inputs              list[str]
    context_paths       list[str]
    required_output     str
    constraints         list[str]
    acceptance_criteria list[str]
    depends_on          list[int] — sequence numbers of prerequisite tasks. Before any
                                  folder is written the assembled graph is checked: a
                                  self-reference, a dependency cycle, or an entry naming
                                  no task's sequence exits 1 naming the tasks involved.
                                  An entry waits for every task carrying that sequence.
    notes               str

    Before anything reads them, a single value in a list field becomes a list of
    one (blank text or "none" an empty list), a list in a text field becomes
    bullets, and a blank, null or "none" role or assigned_agent reads as absent.

Top-level plan fields:
    workflow_type           str — requirement's ## Workflow Type first word, lower case, else plan's; else "release"
    source_branch           str — plan's value other than "none", else requirement's; feature: else active RC, or stop
    test_required           bool|str — requirement's ## Test Required first word, else plan's; false/0/no: no; else yes
    parent_branch           str — requirement's ## Parent Branch first word, else plan's; feature only; else "main"
    target_version          str — requirement's first word if it states one, else plan's; then explicit-version check
    human_approval_required str — "required" on either side wins, an unknown value reads "required"; else "auto"
    requirements_path       str — absolute path of the requirements doc (optional)
    sections                list[str] — plan's non-empty list, else requirement's ## Sections list; else short pipeline
    artifact_name           str — plan's value, else requirement's if a single word; else made from its file name;
                                  a "/" in it becomes "-"
    source_documents        list[str] — plan's list only (requirement not read); else none, WRITER starts fresh
    needs_operator          list[obj] — items the plan leaves out of every ticket because a
                                        human must answer first: {"item": KEY, "question": TEXT}.
                                        Each is set needs-operator with its question in the
                                        operator inbox (ops.write.set_needs_operator). An item
                                        whose file already carries an ## Operator Answers
                                        section (the operator answered an earlier question)
                                        is refused (materialize.needs_operator_answered):
                                        ticket it with that answer instead.
    ride_along              list[str] — deferred bugs ticketed inside this requirement RC.
                                        Checked by lib/ride_along_lint.py (bundle_mixing must be
                                        ride-along, at most ride_along_max, none high or critical,
                                        none naming a file the requirement's ## Deliverables
                                        names); each accepted bug is listed in the requirement's
                                        ## Bundled Items and set running
                                        (ops.write.ride_along_item).
                            Both fields are checked before anything is written (a failed
                            check exits 1, nothing written) and recorded after every other
                            check, before the first task folder.
                            Bundled-item coverage: when the requirement carries
                            ## Bundled Items, every item listed there must be named by at
                            least one ticket that is written (its ID, BUG-NNNN or PRIORITY-NNNN, appears
                            in any of the ticket's text fields), listed under needs_operator, or an
                            accepted ride_along bug; a ticket repeating an earlier role and slug but
                            naming a further item gets its plan position appended to its slug.
                            Otherwise the plan is refused before anything is written: exit 1, error key
                            materialize.bundled_item_unassigned, naming every uncovered
                            item. A requirement without ## Bundled Items is not checked.
                            A document plan's pipeline WRITER tasks list every bundled
                            item under ## Inputs and so cover them all.
                            Question-only plan: an empty tasks list whose needs_operator
                            entries cover every bundled item records the questions,
                            closes the requirement wont-do with a close note, creates
                            no task and exits 0, for every workflow type.

The materializer:
- Assigns final task IDs (AGENT-YYYYMMDD-SEQ-slug), the slug normalized to
  lower case letters, digits and single hyphens (task-<n> when none is left,
  <n> the ticket's place in the plan, so a run of the same plan again gives
  it the same name)
- Resolves depends_on sequence numbers to full task IDs
- Generates feature_branch as "feature/<task-id>"
- Writes the README and status files; prose fields (Goal, Required Output,
  Constraints, Acceptance Criteria, Notes) name RC branches in the project's
  prefixed form (a bare "rc/vX.Y.Z" becomes "<branch_prefix>rc/vX.Y.Z"),
  and a line of them that begins with "## " is indented by one space so it
  is never read as a ticket field; each file is replaced in one step
- Applies the targeted-test acceptance policy (lib/acceptance_policy.py) to
  plan-authored CODER and WRITER tickets, with the runner commands the
  project's own project.cfg [testing] section names (targeted_test_command,
  pre_merge_command); a project that names neither gets no runner criterion
- Appends task IDs to per-agent queue files based on assigned_agent or role:
    CODER -> tasks/queues/coder_backlog.md
    WRITER -> tasks/queues/writer_backlog.md
    HUMAN -> tasks/queues/human_backlog.md (gate tasks visible in dashboard)

workflow_type controls the decomposition mode — how PM assembles the task pipeline for a
plan.  Each mode is resolved as a plugin directory (workflows/<type>/).  A plugin may carry
a pipeline.yaml for rich multi-step decomposition; a plugin without pipeline.yaml uses the
simple wf_agents path (single-track decomposition, no pipeline steps).

Note on terminology: "work tasks" below means the operator-authored tasks in the submitted
plan JSON (the CODER/WRITER tasks PM decomposes).  These are distinct from the
"shared-branch decomposition mode" (workflow_type="feature"), which is an assembly-mode
concept, not a description of what tasks contain.

  workflow_type = 'document':
    Unified document pipeline with CM open-doc / finalize bookends. Dispatches to
    inject_document_workflow_tasks() using the workflow definition loaded from
    team/workflows/document/pipeline.yaml (resolved via the type string). Sections
    come from the plan-level 'sections' field (list of section names) or the
    requirement's ## Sections; one section-draft WRITER ticket is emitted per section.

    Section strategy: operator-defined sections (fallback from runtime-foreach).
    A non-empty plan-level 'sections' list wins; when it is absent or empty the
    entries under the requirement's own ## Sections are used. When neither lists
    an entry, the short pipeline (outline, draft, polish) is emitted. Runtime-foreach
    (where section names are derived from a previous step's deliverable at
    materialize time of subsequent tasks) is deferred to a later iteration.

    Pipeline order:
        CM-open-doc        — first task, role CM, cm_operation=open_doc, no prereqs
        WRITER-outline     — depends on CM-open-doc
        WRITER-section-draft (one per section) — each depends on WRITER-outline
        WRITER-integrate   — depends on all section-draft tickets
        WRITER-polish      — depends on WRITER-integrate
        TESTER-review      — depends on WRITER-polish
        CM-finalize        — last task, role CM, cm_operation=finalize, depends on TESTER-review

  workflow_type = 'release' (default, or any type whose workflow.cfg declares
                              git_mode=rw and finalize=tag/publish):
    CM bookend injection is conditional on the plugin's declared capabilities.
    When the plugin manifest declares git_mode=rw AND finalize in {tag, publish}
    (the release-lifecycle shape), CM-open-rc is prepended at position 1 and
    CM-release is appended at the final position.  The target version is the
    requirements document's ## Target Version, else the plan's target_version.
    When neither side states an explicit version, a plan that gets these
    bookends is refused before any task folder is written.  Only the literal
    value 'none' gets the version label 'unversioned' for the bookend task IDs,
    and a WARNING is emitted.  A HUMAN-APPROVE gate is injected when either the
    requirements document's ## Human Approval Required or the plan's
    human_approval_required field reads 'required'; with no readable
    requirements document the plan's field alone decides, and when the two
    disagree one stderr line names both values and the one applied.  For
    workflow types whose manifest declares git_mode != rw or finalize not in
    {tag, publish} (e.g. testing-only with finalize=report), no CM bookends are
    injected.

        human approval 'required' (document or plan):
            CM-open       — first task, role CM, no prereqs
            (work tasks, each depends_on CM-open)
            TESTER        — verify task, role TESTER, prereqs = all work task IDs
            HUMAN-APPROVE — gate task, role HUMAN, prereqs = all work task IDs + TESTER ID
            CM-release    — last task, role CM, prereqs = all work IDs + TESTER + HUMAN-APPROVE

        human approval 'auto' on both sides (default / missing):
            CM-open       — first task, role CM, no prereqs
            (work tasks, each depends_on CM-open)
            TESTER        — verify task, role TESTER, prereqs = all work task IDs
            CM-release    — last task, role CM, prereqs = all work task IDs + TESTER ID

    An invalid human-approval value in the document or the plan logs a WARNING
    to stderr and reads as 'auto'.

  workflow_type = 'feature' [shared-branch decomposition mode]:
    NOTE: "feature" here is a DECOMPOSITION MODE name, not a description of task content.
    It means: a shared development branch is created first and all work tasks branch from
    it.  Do not confuse with the term "work tasks" (the operator-submitted tasks in any
    workflow type).

    No CM bookends. Instead a CODER create-shared-branch ticket is prepended as
    ticket 1. A TESTER task is appended when test_required=True.

        test_required = 'true' (default):
            CODER(create-shared-branch) — first task
            (work tasks, each depends_on create-shared-branch)
            TESTER — verify task, prereqs = all work task IDs

        test_required = 'false':
            CODER(create-shared-branch) — first task
            (work tasks, each depends_on create-shared-branch)

    If source_branch is not set and no Active RC is found in release-state.md,
    the materializer exits with an error (exit code 1).

Run by a python3 older than 3.12, it stops before its other imports with the
dual-channel refusal ``python_version_guard.too_old`` (exit 1), whose remedy
runs the same command under a 3.12+ interpreter.
"""

import sys
from pathlib import Path

# The Python version check comes before every other import: an older
# interpreter lacks names imported below (datetime.UTC, for one). The
# pgai_agent_kanban package lives one level up from pm-agent/'s real location
# (under team/); resolving the path finds it when pm-agent/ is a symlink too.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pgai_agent_kanban.lib.python_floor import require_python

require_python("pm_materialize.py")

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, UTC

# lib.config provides get_config() for config-driven directory defaults.
# Insert the pm-agent directory onto sys.path so the import works regardless
# of the caller's working directory.
sys.path.insert(0, str(Path(__file__).parent))
from lib.config import get_config
from lib.workflow_loader import load_workflow, WorkflowError

# pgai_agent_kanban package lives one level up from pm-agent/ (i.e. under team/).
# Insert team/ onto sys.path so the import works from any caller working directory.
sys.path.insert(0, str(Path(__file__).parent.parent))
from lib.acceptance_policy import RunnerConfig, apply_acceptance_policy, format_policy_notes
from lib import requirement_settings as _settings
from lib.ride_along_lint import error_key as _lint_error_key, lint_ride_along
from pgai_agent_kanban.env import resolve_kanban_root_or_default as _resolve_kanban_root
from pgai_agent_kanban.lib import dev_tree as _dev_tree
from pgai_agent_kanban.lib import ini as _ini
from pgai_agent_kanban.lib import project_cfg as _project_cfg
from pgai_agent_kanban.lib.push_decision import push_to_remote_decision as _push_to_remote_decision
from pgai_agent_kanban.lib.branch_prefix import (
    InvalidBranchPrefixError as _InvalidBranchPrefixError,
    bare_branch_prefix_from_cfg as _bare_branch_prefix_from_cfg,
)
from pgai_agent_kanban.lib.git_remote import (
    DEFAULT_REMOTE_NAME as _DEFAULT_REMOTE_NAME,
    InvalidRemoteName as _InvalidRemoteName,
    resolve_git_remote_name as _resolve_git_remote_name_for,
)
from pgai_agent_kanban.cm.read_state_field import (
    read_release_state_field as _read_release_state_field,
)
from pgai_agent_kanban.archive.lookup import classify_item_id as _classify_item_id
from pgai_agent_kanban.archive.layout import archive_layout_for_tasks_dir
from pgai_agent_kanban.cm.approval_gate import (
    CREATED_AT_SECTION as _GATE_CREATED_AT_SECTION,
    GATE_ID_RE as _GATE_ID_RE,
    OPEN_TASK_SECTION as _GATE_OPEN_TASK_SECTION,
    gate_retired as _gate_retired,
    retire_gates as _retire_gates,
)
from pgai_agent_kanban.lib.bundle_items import parse_bundled_item_paths as _parse_bundled_item_paths
from pgai_agent_kanban.lib.terminal_states import is_terminal as _bundle_is_terminal
from pgai_agent_kanban.lib.error_contract import emit_error_contract as _emit_error_contract
from pgai_agent_kanban.lib.atomic_write import atomic_write as _atomic_write
from pgai_agent_kanban.lib.task_id_shape import TASK_SEQUENCE_FIELD, TASK_SEQUENCE_MAX
from pgai_agent_kanban.ops.context import OpsContext as _OpsContext
from pgai_agent_kanban.ops.errors import ContractError as _ContractError, OpsError as _OpsError
from pgai_agent_kanban.ops.projects import ProjectRefusal as _ProjectRefusal, _check_workflow
from pgai_agent_kanban.ops.write import (
    _clear_directory_contents,
    check_needs_operator as _check_needs_operator,
    close_item as _close_item,
    commit_queue_text as _commit_queue_text,
    _new_file_mode as _plain_write_mode,
    queue_update as _queue_update,
    recorded_operator_answers as _recorded_operator_answers,
    ride_along_item as _ride_along_item,
    set_needs_operator as _set_needs_operator,
    wontdo_item as _wontdo_item,
)

#: The program name the materializer's queue writes record in the queue lock.
_QUEUE_LOCK_HOLDER = "pm_materialize"
from pgai_agent_kanban.task_status import (
    first_value_line as _first_value_line,
    read_section as _read_section,
    section_value as _section_value,
)

# ---------------------------------------------------------------------------
# Dev tree path resolution
# ---------------------------------------------------------------------------


def _resolve_dev_tree_path(team_root: str) -> str:
    """Resolve the dev tree path: project config, environment, kanban.cfg, else fail.

    Resolution order (first non-empty value wins):

      1. ``dev_tree_path`` key in ``project.cfg`` (or ``PROJECT.cfg``) found
         directly under *team_root* — the project's own repository always
         wins, so a materialization never reads another project's tree.
      2. ``PGAI_DEV_TREE_PATH`` environment variable. The wake and
         ``pm-agent.sh`` export it globally as the framework's own dev tree,
         so it is only a fallback for a project that names no tree of its own.
      3. ``dev_tree_path`` key under the ``[paths]`` section of ``kanban.cfg`` found
         directly under *team_root* (single-project layout) or under the directory
         named by the ``PGAI_AGENT_KANBAN_ROOT_PATH`` environment variable (multi-project
         layout where *team_root* is a per-project subdirectory).
      4. **Fail loudly** with a clear error message and ``sys.exit(1)``.  No silent
         hardcoded path guess is used.

    Parameters
    ----------
    team_root:
        Absolute path to the project root (i.e. the directory that contains
        ``requirements/``, ``tasks/``, and ``project.cfg``).

    Returns
    -------
    str
        The resolved dev tree path (guaranteed non-empty when returned; the function
        never returns an empty string).

    Raises
    ------
    SystemExit(1)
        When the path cannot be resolved from any source.
    """

    # --- 1-3. The shared resolver (pgai_agent_kanban.lib.dev_tree) ------------
    # The project's own value, then PGAI_DEV_TREE_PATH, then kanban.cfg
    # [paths] dev_tree_path under team_root (single-project layout) or under
    # PGAI_AGENT_KANBAN_ROOT_PATH (multi-project layout).
    root = Path(team_root)
    value = _dev_tree.project_dev_tree(root) or _dev_tree.global_dev_tree(root)
    _kanban_root_env = (os.environ.get("PGAI_AGENT_KANBAN_ROOT_PATH") or "").strip()
    if not value and _kanban_root_env:
        value = _dev_tree.global_dev_tree(Path(_kanban_root_env))
    if value:
        return value

    # --- 4. Fail loudly -------------------------------------------------------
    print(
        "ERROR: dev tree path could not be resolved — configure dev_tree_path "
        "in project.cfg ([project] section), set PGAI_DEV_TREE_PATH, or "
        "configure dev_tree_path in kanban.cfg ([paths] section).",
        file=sys.stderr,
    )
    sys.exit(1)


# ---------------------------------------------------------------------------
# Auto-version sentinel constants and helpers
# ---------------------------------------------------------------------------

# Target Version field values that ask for "the next available patch slot".
# Discovery resolves them, under the repo lock, and writes the explicit version
# into the requirements file before PM runs; the materializer never resolves a
# version itself and refuses a plan that still carries one of these (see
# refuse_non_explicit_target_version).  Comparison is done case-insensitively
# after stripping whitespace.
_AUTO_VERSION_SENTINELS = frozenset({"auto", "next-patch", ""})


def _is_auto_sentinel(declared: str) -> bool:
    """Return True if *declared* is an auto-sentinel version value.

    Sentinels: 'auto', 'next-patch', empty string, or missing (None).

    Parameters
    ----------
    declared:
        The raw value of the ``## Target Version`` field, or empty/None when
        the field is absent from the requirements document.
    """
    if declared is None:
        return True
    return declared.strip().lower() in _AUTO_VERSION_SENTINELS


def refuse_non_explicit_target_version(
    raw: str, release_shaped: bool, plan_path: str, team_root: str, requirements_path: str = "none"
) -> str:
    """Return the plan's effective target version, or refuse a non-explicit one.

    The version is resolved once, by discovery, which writes it into the
    requirements file's ``## Target Version`` before PM runs; a plan reaching
    the materializer with a sentinel means that write was skipped or PM did
    not copy the value. Resolving it again here would read a different view
    of the tags than discovery did, so the materializer refuses instead.

      - ``none`` (any case) is returned as ``"none"`` unchanged.
      - An explicit value is returned stripped.
      - ``auto`` / ``next-patch`` are refused on every workflow.
      - Empty or absent is refused on a release-shaped workflow (one that
        injects CM bookends, which name the RC after the version) and reads
        as ``"none"`` everywhere else.

    The refusal is dual-channel on stderr and exits 1 before any task folder
    is written.

    Parameters
    ----------
    raw:
        The resolved ``target_version`` setting (``""`` when neither side states one).
    release_shaped:
        Whether this materialization injects CM release-lifecycle bookends.
    plan_path, team_root, requirements_path:
        Interpolated into the remedy so it can be run as printed.
    """
    value = ("" if raw is None else str(raw)).strip()
    if value.lower() == "none":
        return "none"
    if not _is_auto_sentinel(value):
        return value
    if not value and not release_shaped:
        print(
            "[pm-materialize] Target version: none (plan carries no target_version; "
            "workflow injects no release bookends)",
            file=sys.stderr,
        )
        return "none"

    shown = value if value else "(absent)"
    script = Path(__file__).resolve()
    rerun = f"python3 {script} {plan_path} --team-root {team_root}"
    if requirements_path and requirements_path.lower() != "none":
        remedy = (
            f"Write an explicit version, for example v1.0.1, as the value under ## Target Version in "
            f"{requirements_path}, then re-run: {rerun} --requirements-path {requirements_path}"
        )
    else:
        remedy = (
            f"Set target_version in {plan_path} to an explicit version, for " f"example v1.0.1, then re-run: {rerun}"
        )
    # BLOCK-WORTHY: a release plan without an explicit version would write an
    # RC whose bookends name a version open-rc refuses, so the chain could
    # never open or close it; nothing has been written when this fires.
    _emit_error_contract(
        "materialize.target-version-not-explicit",
        f"pm_materialize refused {plan_path}: target_version {shown} is not an "
        f"explicit version (expected vX.Y.Z). The materializer never resolves "
        f"a version itself; discovery writes the resolved one into the "
        f"requirements file's ## Target Version before PM runs. No task folder "
        f"was written.",
        remedy,
    )
    # CENSUS-ANCHOR: pm-materialize-01
    sys.exit(1)


def _derive_artifact_name(requirements_path_str: str) -> str:
    """Derive the artifact name from the requirements filename when none is declared.

    Strips the leading version prefix (``vX.Y.Z-``) and the trailing ``.md``
    extension from the filename, leaving the descriptor slug.

    For example, ``v0.44.0-unified-document-workflow-20260602.md`` produces
    ``unified-document-workflow-20260602``.

    Parameters
    ----------
    requirements_path_str:
        Absolute path (or basename) of the requirements file.  When ``"none"``
        or empty, the fallback ``"document"`` is returned.

    Returns
    -------
    str
        A non-empty slug usable as the artifact name.
    """
    if not requirements_path_str or requirements_path_str.lower() == "none":
        return "document"
    stem = Path(requirements_path_str).stem  # filename without .md
    # Strip leading vX.Y.Z- prefix if present.
    stripped = re.sub(r"^v\d+\.\d+\.\d+-?", "", stem)
    return stripped if stripped else stem


def _resolve_source_documents(source_slugs: list, artifacts_dir: "Path | None", project_name: str = "") -> tuple:
    """Resolve a list of artifact slugs to absolute file paths.

    Each slug is matched against files in *artifacts_dir* using a glob
    ``<slug>.*``.  If exactly one match is found, that path is used.  If
    multiple files match (e.g. ``foo.md`` and ``foo.txt``), the first
    alphabetically is used and a warning is emitted.  If no file matches,
    the slug is added to the unresolved list.

    Parameters
    ----------
    source_slugs:
        List of artifact slug strings (e.g. ``["v0.1.3-slide-deck"]``).
    artifacts_dir:
        Absolute ``Path`` to the ``projects/<proj>/artifacts/`` directory.
        When ``None`` or non-existent, every slug is treated as unresolved.
    project_name:
        Optional project name for error message context.

    Returns
    -------
    tuple[list[str], list[str]]
        ``(resolved_paths, unresolved_slugs)`` — the caller handles
        unresolved slugs (typically by aborting with a clear error message).
    """
    resolved: list = []
    unresolved: list = []

    if not source_slugs:
        return resolved, unresolved

    for slug in source_slugs:
        slug = slug.strip()
        if not slug:
            continue

        if artifacts_dir is None or not artifacts_dir.is_dir():
            unresolved.append(slug)
            continue

        matches = sorted(artifacts_dir.glob(f"{slug}.*"))
        # Also check for slug-only (no extension) for extensionless artifacts.
        exact_match = artifacts_dir / slug
        if exact_match.is_file() and exact_match not in matches:
            matches = [exact_match] + matches

        if not matches:
            unresolved.append(slug)
        else:
            if len(matches) > 1:
                print(
                    f"[pm-materialize] WARNING: source slug '{slug}' matched "
                    f"{len(matches)} files in artifacts/; using first: {matches[0].name}",
                    file=sys.stderr,
                )
            resolved.append(str(matches[0]))

    return resolved, unresolved


# ---------------------------------------------------------------------------
# Shared Path C language constants for generated TESTER task README fields
# ---------------------------------------------------------------------------
# These constants ensure that every generated TESTER/verify README uses the
# same Path C model language as roles/TESTER.md — gaps found do NOT trigger
# BLOCKED; they trigger Path C filings + SHIP-WITH-CONCERNS/SERIOUS-CONCERNS.
# BLOCKED is reserved for genuine infrastructure failure only.
#
# DO NOT change the wording here without also updating roles/TESTER.md.
# These are the single source of truth for generated TESTER task text.

_TESTER_PATH_C_REQUIRED_OUTPUT = (
    "artifacts/report.md with verification findings. "
    "Task DONE on clean pass. If gaps or bugs are found, file them via "
    "Path C as bugs (BUG-NNNN drafts deposited with scripts/intake.sh) and "
    "recommend SHIP-WITH-CONCERNS or SHIP-WITH-SERIOUS-CONCERNS in "
    "artifacts/report.md. BLOCKED is for infrastructure failure only "
    "(e.g. test runner unavailable, dev tree unreachable)."
)

_TESTER_PATH_C_ACCEPTANCE_CRITERIA = [
    "Verification report exists at artifacts/report.md.",
    "Task DONE on clean pass or after filing gaps via Path C. "
    "BLOCKED is reserved for infrastructure failure only, not for found gaps.",
]

_TESTER_PATH_C_NOTES_SUFFIX = (
    "Path C model: gaps/bugs found → file via Path C (bugs only) and "
    "recommend SHIP-WITH-CONCERNS or SHIP-WITH-SERIOUS-CONCERNS. "
    "BLOCKED is for infrastructure failure only, never for found gaps."
)

# Document-workflow TESTER review variant (Path C framing)
_TESTER_DOC_REVIEW_PATH_C_ACCEPTANCE_CRITERIA = [
    "review-report.md exists.",
    "Task DONE when review is complete. If gaps are found, note them in "
    "review-report.md and recommend revisions. "
    "BLOCKED is for infrastructure failure only, not for found gaps.",
]


TASK_README_TEMPLATE = """# Task: {title}

## Task ID
{task_id}

## Owner
{owner}

## Role
{role}

## Assigned Agent
{assigned_agent}

## Working Directory
{working_directory}

## Git Repo
{git_repo}

## Source Branch
{source_branch}

## Feature Branch
{feature_branch}

## Workflow Type
{workflow_type}
{model_override_section}
## Goal
{goal}

## Inputs
{inputs}

## Context Paths
{context_paths}

## Required Output
{required_output}

## Constraints
{constraints}

## Acceptance Criteria
{acceptance_criteria}

## Prerequisites
{prerequisites}

## Release Version
{release_version}

## Notes
{notes}
{artifact_name_section}{source_documents_section}"""

STATUS_TEMPLATE = """# Status

## Task
{task_id}

## Participant
{participant}

## Role
{role}

## State
{initial_state}

## Summary
Task created by PM Agent. Waiting for {participant} to pull from backlog and begin work.

## Artifacts
none

## Blockers
none

## Needs Human
no

## Next Recommended Step
{participant} should read task README.md and begin work. Move to WORKING when starting.

## Instruction Conflicts
none
"""

HUMAN_APPROVE_README_TEMPLATE = """# Task: Human Approval Gate — {version}

## Task ID
{task_id}

## Owner
Human

## Role
HUMAN

## Assigned Agent
HUMAN

## Working Directory
none

## Git Repo
none

## Source Branch
none

## Feature Branch
none

## Goal
Review all feature tasks for release {version} and approve or reject proceeding to the CM-release step.

This is a human gate. No automated agent will process this task.

## Inputs
{feature_task_list}

## Context Paths
none

## Required Output
A decision: approve (close.sh, which sets State to DONE) or reject (wontdo.sh, which sets State to WONT-DO).

## Constraints
- Only a human should update this task.
- Automated agents must not mark this task DONE.

## Acceptance Criteria
- [ ] All feature tasks listed under ## Inputs have been reviewed.
- [ ] Human has approved with close.sh (State DONE) or rejected with wontdo.sh (State WONT-DO).

## Prerequisites
{prerequisites}

## Release Version
{version}

## RC Open Task
{open_task_id}

## Created At
{created_at}

## Notes
### How to approve
Run, from the kanban root:
    scripts/close.sh --project {project} --key {task_id}

This sets State to DONE and releases the CM-release task ({cm_release_id}), which is waiting on this gate.

### How to reject
Run, from the kanban root, with the reason in place of <reason>:
    scripts/wontdo.sh --project {project} --key {task_id} --note '<reason>'

This sets State to WONT-DO and records the reason in this gate's status.md under ## Close Note. A rejected gate is never a met prerequisite, so the CM-release task stays WAITING and the release does not proceed.

### What this gate controls
The CM-release task ({cm_release_id}) has this task as a prerequisite.
The wake script will not dispatch CM-release until this task reaches DONE state; any other state, WONT-DO and BLOCKED included, holds it.

This gate belongs to the cut opened by {open_task_id}: a later cut of {version} gets a gate of its own, and this one never releases or holds it.
"""


def format_list(items, prefix="- "):
    """Format a list as markdown bullet points."""
    if not items:
        return "none"
    return "\n".join(f"{prefix}{item}" for item in items)


def format_checklist(items):
    """Format a list as markdown checkboxes."""
    if not items:
        return "- [ ] Task completes successfully"
    return "\n".join(f"- [ ] {item}" for item in items)


def get_next_sequence(tasks_root, owner, date_str):
    """Find the next available sequence number for a given date.

    Scans all task folder names matching the task-ID format
    (ROLE-DATE-NNN-slug) and returns max_found + 1.

    The ``owner`` parameter is accepted and ignored: task folder names
    carry no owner prefix.
    """
    tasks_path = Path(tasks_root)
    if not tasks_path.is_dir():
        return 1

    existing = []

    for d in tasks_path.iterdir():
        if not d.is_dir():
            continue
        name = d.name
        parts = name.split("-")
        if len(parts) < 4:
            continue

        # New format: ROLE-DATE-NNN-slug (parts[1] is 8-digit date)
        date_candidate = parts[1]
        seq_candidate = parts[2]

        if date_candidate != date_str:
            continue
        if not (len(seq_candidate) >= 1 and seq_candidate.isdigit()):
            continue
        try:
            existing.append(int(seq_candidate))
        except ValueError:
            pass

    return max(existing, default=0) + 1


#: Plan ticket fields documented as lists, and as text.
_PLAN_LIST_FIELDS = ("inputs", "context_paths", "constraints", "acceptance_criteria", "depends_on")
_PLAN_TEXT_FIELDS = ("goal", "required_output", "notes")


def normalize_plan_task_fields(tasks) -> None:
    """Give each plan ticket's fields their documented shape, in place.

    A list field holding a single value becomes a list of one, and blank
    text or ``none`` an empty list; a list in a text field becomes bullets,
    one entry a line. ``role`` and ``assigned_agent`` lose surrounding
    spaces, and a blank, ``null`` or ``none`` value is removed, so it reads
    as an absent field. Every other value is left exactly as the plan gave it.
    """
    for task in tasks if isinstance(tasks, list) else ():
        if not isinstance(task, dict):
            continue
        for field in _PLAN_LIST_FIELDS:
            value = task.get(field)
            if field in task and not isinstance(value, list):
                blank = value is None or str(value).strip().lower() in ("", "none")
                task[field] = [] if blank else [value]
        for field in _PLAN_TEXT_FIELDS:
            if isinstance(task.get(field), list):
                task[field] = format_list(task[field])
        for field in ("role", "assigned_agent"):
            if field in task:
                value = "" if task[field] is None else str(task[field]).strip()
                if value.lower() in ("", "none", "null"):
                    del task[field]
                else:
                    task[field] = value


def assign_task_ids(tasks, owner, tasks_root):
    """Generate task_id and feature_branch for each task in the plan.

    Task ID format: {ROLE}-{date_str}-{seq:03d}-{slug}
    e.g. CODER-20260518-001-my-task; past 999 the sequence grows to four to
    six digits (e.g. CODER-20260518-1000-my-task), which the canonical shape
    accepts up to 999999 (see sequence_overflow_ids).

    The ``owner`` parameter is passed by ``main()`` and used in status template
    participant resolution; it is not embedded in the task ID.

    The plan's slug is normalized to the shape the task ID requires (lower
    case, every run of other characters one hyphen, no hyphen at either end)
    and written back to the task; when nothing is left, or the plan gives no
    slug, the task's slug is empty and the ID ends in ``task-<n>``, ``<n>``
    the ticket's place in the plan (1 for the first). The place, not the
    sequence number taken from the board nor the plan's ``sequence``, so a
    stopped run of the same plan and its re-run give the ticket one name.

    Skips tasks that already have a task_id set (synthetic CM/HUMAN tasks
    injected by inject_cm_bookends).

    Returns the (date_str, start_seq) tuple used so callers can avoid
    sequence number conflicts when generating additional synthetic IDs.
    """
    date_str = datetime.now(UTC).strftime("%Y%m%d")
    start_seq = get_next_sequence(tasks_root, owner, date_str)

    seq_offset = 0
    for task in tasks:
        # Skip synthetic tasks that already have a task_id
        if task.get("task_id"):
            continue

        seq_num = start_seq + seq_offset
        seq_offset += 1
        # The slug is brought to the task-ID shape (lower case, single hyphens)
        # and written back, so the duplicate and collision rules compare the
        # slug on disk. An empty result stays empty in the task and the ID
        # ends in task-<n>, n the ticket's place in the plan.
        raw_slug = task.get("slug")
        slug = _normalize_dedup_key(raw_slug)
        if raw_slug and slug != raw_slug:
            print(f"[pm-materialize] slug {raw_slug!r} normalized to {slug!r}", file=sys.stderr)
        task["slug"] = slug
        role = (task.get("role") or "CODER").upper()
        task_id = f"{role}-{date_str}-{seq_num:03d}-{slug or f'task-{seq_offset}'}"
        task["task_id"] = task_id
        task["owner"] = owner

        # Generate feature branch from task ID, but only if git repo is set
        git_repo = (task.get("git_repo") or "none").strip()
        if git_repo and git_repo.lower() != "none":
            task["feature_branch"] = f"feature/{task_id}"
        else:
            task["feature_branch"] = "none"

    return date_str, start_seq


# The date-stamped sequence of a minted task ID, read for the overflow check.
_MINTED_SEQUENCE_RE = re.compile(r"^[A-Z]+-[0-9]{8}-([0-9]+)-")


def sequence_overflow_ids(tasks) -> list:
    """Return the task IDs in *tasks* whose sequence passes TASK_SEQUENCE_MAX.

    The canonical task-ID shape holds a sequence of at most six digits
    (999999 on one UTC day); an ID past it would be queued and never
    dispatched. ``main`` refuses the plan before any folder is written when
    this returns anything.
    """
    found = []
    for task in tasks:
        m = _MINTED_SEQUENCE_RE.match(task.get("task_id") or "")
        if m and int(m.group(1)) > TASK_SEQUENCE_MAX:
            found.append(task["task_id"])
    return found


def _sequence_key(value):
    """Return a comparable key for a plan ``sequence`` / ``depends_on`` entry.

    PM emits integers, but a quoted ``"2"`` or ``" 2 "`` means the same task,
    so anything that reads as a whole number compares as that int; any other
    value compares as its stripped string.
    """
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return value
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        return text


def resolve_prerequisites(tasks):
    """Convert each task's depends_on (sequence numbers) to a list of full task IDs.

    Merges newly resolved IDs with any existing entries already in
    prerequisite_ids (e.g. CM-open injected by inject_cm_bookends), so that
    bookend dependencies are preserved after resolution.

    A ``depends_on`` entry naming a sequence no task in *tasks* carries is not
    dropped silently: it is returned, so the caller can refuse the plan
    (``validate_task_graph``) rather than let the dependent task run early.

    A sequence several tasks carry resolves to every one of them, in task
    order, leaving out the dependent task itself; only a task that depends
    on its own number alone keeps itself, for ``validate_task_graph`` to
    refuse. One line on stderr names each repeated sequence and its tasks.

    Returns
    -------
    list[tuple[str, object]]
        ``(task_id, depends_on_entry)`` for every unresolvable entry, in task
        order; empty when every entry resolved.
    """
    seq_to_ids: dict = {}
    for t in tasks:
        if t.get("sequence") is not None and t.get("task_id"):
            seq_to_ids.setdefault(_sequence_key(t.get("sequence")), []).append(t["task_id"])
    for seq, ids in seq_to_ids.items():
        if len(ids) > 1:
            print(
                f"[pm-materialize] sequence {seq!r} is carried by {len(ids)} tasks ({', '.join(ids)}); "
                "a task that depends on it waits for all of them",
                file=sys.stderr,
            )
    unresolved = []

    for task in tasks:
        deps = task.get("depends_on", []) or []
        resolved = []
        for dep_seq in deps:
            ids = seq_to_ids.get(_sequence_key(dep_seq), [])
            others = [tid for tid in ids if tid != task.get("task_id")]
            if ids:
                resolved.extend(others or ids)
            else:
                unresolved.append((task.get("task_id") or f"seq={task.get('sequence')}", dep_seq))

        # Merge: keep existing prereqs already set (e.g. CM-open from inject),
        # then append any newly resolved ones not already present.
        existing = task.get("prerequisite_ids", []) or []
        merged = list(existing)
        for tid in resolved:
            if tid not in merged:
                merged.append(tid)
        task["prerequisite_ids"] = merged

    return unresolved


def normalize_workspace_value(value):
    """Normalize a working_directory or git_repo field to a clean string."""
    if value is None:
        return "none"
    s = str(value).strip()
    if not s:
        return "none"
    return s


# ---------------------------------------------------------------------------
# README field rendering — Working Directory, Git Repo and branch prose.
#
# The rendered README must agree with what the wake dispatch does with the
# task.  These helpers decide the README *text* only; the internal plan
# fields (task["working_directory"], task["git_repo"]) keep their plan
# values, because feature-branch generation and the source-ref guard read
# them.
# ---------------------------------------------------------------------------

#: ``## Working Directory`` for a task the wake runs in an isolated worktree.
#: The worktree path is created at dispatch and named in the dispatch prompt,
#: so no truthful path exists at materialize time.
WORKTREE_WORKING_DIRECTORY = "(assigned at dispatch — isolated worktree)"

#: ``## Git Repo`` for a git-workflow task in a project that uses no remote:
#: ``git_repo_url`` is empty or the push decision does not push for its
#: ``push_to_remote`` (``false``, or a refused value such as ``on``).  The
#: local repository and the branch-and-merge law still apply.
LOCAL_GIT_REPO = "local (no remote in use)"

#: Dispatch agents the wake runs in an isolated worktree when the workflow's
#: git_mode is not "none": CODER/WRITER on a feature-branch worktree, TESTER
#: on a detached one (wd_setup_task_worktree, wake_driver_worktree.sh).
_WORKTREE_DISPATCH_AGENTS = frozenset({"CODER", "WRITER", "TESTER"})

#: git_mode values that make a workflow a git workflow.  The wake's plugin
#: loader accepts exactly none|ro|rw; anything else never dispatches.
_GIT_WORKFLOW_MODES = frozenset({"rw", "ro"})

#: A bare RC branch in prose: "rc/v" not glued to a preceding branch-name
#: character (so "ai_rc/v1.2.3", "x-rc/v1" and "src/v..." never match, and a
#: prefixed branch is never prefixed twice) and not the start of an ordinary
#: word ("rc/version", "rc/vendor").  Matches "rc/v1.2.3", "rc/vX.Y.Z",
#: "rc/v<version>", "rc/v{version}" and "refs/heads/rc/v1.2.3".
_BARE_RC_BRANCH_RE = re.compile(r"(?<![A-Za-z0-9_-])rc/v(?![a-z]{2})")


def _dispatch_agent(task):
    """Return the agent the wake dispatches *task* to, upper-cased.

    Mirrors wake_driver_prep.sh: ``## Assigned Agent`` when set, else
    ``## Role``.
    """
    return (task.get("assigned_agent") or task.get("role") or "CODER").strip().upper()


def _workflow_uses_git(wf_caps):
    """Return True when the workflow capabilities declare git_mode rw or ro.

    ``None`` or an empty dict (manifest not found) is not a git workflow for
    rendering purposes: the wake refuses to dispatch a task whose plugin
    does not load, so the materializer keeps the plan's own values there.
    """
    if not wf_caps:
        return False
    return (wf_caps.get("git_mode") or "").strip().lower() in _GIT_WORKFLOW_MODES


def is_worktree_dispatched(task, wf_caps):
    """Return True when the wake runs *task* in an isolated git worktree.

    That is a CODER, WRITER or TESTER dispatch agent in a workflow whose
    git_mode is rw or ro.  CM, PM, PO and HUMAN tasks never get one.
    """
    return _dispatch_agent(task) in _WORKTREE_DISPATCH_AGENTS and _workflow_uses_git(wf_caps)


def render_git_repo_field(team_root):
    """Return the ``## Git Repo`` text for a git-workflow task in *team_root*.

    The configured ``[project] git_repo_url`` when it is set and the push
    decision pushes for ``push_to_remote``; otherwise ``LOCAL_GIT_REPO``.
    Never ``"none"``: a git workflow always has the local repository.

    ``push_to_remote`` is answered by the push decision's own rule
    (``pgai_agent_kanban.lib.push_decision.push_to_remote_decision``), one
    surrounding double quote stripped: absent, blank or ``true`` pushes;
    ``false`` and any other value (``on``, ``yes``, ``True``, which the
    push decision refuses) do not.  The refusal is not printed here: the
    plan is written whatever the value.  ``project.cfg`` is preferred over
    a legacy ``PROJECT.cfg``; with neither, the project has no remote
    configured.
    """
    cfg_file = _project_cfg.project_cfg_file(Path(team_root))
    if cfg_file is None:
        return LOCAL_GIT_REPO
    url = _project_cfg.strip_one_quote_each_side(
        _project_cfg.read_cfg_key(cfg_file, "project", "git_repo_url").strip(), "\"'"
    ).strip()
    if url and _push_to_remote_decision(cfg_file, report=False).may_push:
        return url
    return LOCAL_GIT_REPO


def prefix_bare_rc_branches(text, branch_prefix):
    """Rewrite every bare ``rc/v...`` RC branch in *text* to the prefixed form.

    ``rc/v1.2.3`` becomes ``<branch_prefix>rc/v1.2.3``.  An already-prefixed
    branch is left alone, so the rewrite never doubles a prefix.  With an
    empty *branch_prefix* (or non-string *text*) the input is returned
    unchanged.
    """
    if not branch_prefix or not isinstance(text, str):
        return text
    replacement = f"{branch_prefix}rc/v"
    return _BARE_RC_BRANCH_RE.sub(lambda _m: replacement, text)


#: A line of plan text that a heading reader would take for a ticket field:
#: "##" then a space or a tab, at the start of the line.
_PLAN_TEXT_FIELD_HEADING_RE = re.compile(r"^(?=##[ \t])", re.MULTILINE)


def indent_plan_text_headings(text):
    """Return *text* with one space in front of every line that begins with ``## `` or ``##`` and a tab.

    Plan text (goal, required output, constraints, acceptance criteria,
    notes) is placed in a README whose fields are ``## `` headings at the
    start of a line, and the readers that decide what a ticket does take the
    first such heading. Indented by one space, the line still shows as the
    same heading but is never read as the ticket's own field. This applies in
    and outside code blocks. Text without such a line (or non-string *text*)
    is returned unchanged.
    """
    if not isinstance(text, str):
        return text
    return _PLAN_TEXT_FIELD_HEADING_RE.sub(" ", text)


_RECOGNIZED_MODEL_ALIASES = {"opus", "sonnet", "haiku"}
_RECOGNIZED_MODEL_PREFIXES = ("claude-opus-", "claude-sonnet-", "claude-haiku-")


def validate_model_override(value):
    """Validate a model_override value and warn if unrecognized.

    Recognized values:
      - Aliases: opus, sonnet, haiku
      - Patterns: claude-opus-*, claude-sonnet-*, claude-haiku-*
      - Empty string, None, or 'none' — treated as no override (valid).

    Unrecognized values produce a WARNING on stderr but are still accepted
    (warn-don't-block policy — the active provider's CLI reports an unknown model at runtime).

    Returns the normalized value as a string (stripped). Returns 'none' when
    value is None, empty, or the literal string 'none'.
    """
    if not value:
        return "none"
    s = str(value).strip()
    if not s or s.lower() == "none":
        return "none"
    lower = s.lower()
    if lower in _RECOGNIZED_MODEL_ALIASES:
        return s
    if any(lower.startswith(prefix) for prefix in _RECOGNIZED_MODEL_PREFIXES):
        return s
    print(
        f"[pm-materialize] WARNING: model_override value '{s}' is not a Claude model name. "
        f"Writing to README anyway. The active provider's CLI reports an unknown model at runtime.",
        file=sys.stderr,
    )
    return s


def get_active_rc(team_root):
    """Return the active RC version (e.g. 'v0.4.0') or None.

    Reads <team_root>/release-state.md through the one release-state reader
    (``cm.read_state_field.read_release_state_field``). A missing file reads
    as no active RC. A present field the schema refuses -- missing heading,
    empty value, anything but ``none`` or vX.Y.Z -- raises
    ``ReleaseStateValidationError`` rather than naming a branch from a value
    that is not a version.
    """
    active = _read_release_state_field(str(Path(team_root) / "release-state.md"), "Active RC")
    return None if active == "none" else active


def _resolve_branch_prefix(team_root):
    """Return the configured branch_prefix for the project, or '' when absent.

    Reads ``<team_root>/project.cfg`` ``[project] branch_prefix`` through
    ``lib/branch_prefix.py`` (``bare_branch_prefix_from_cfg``), which answers
    exactly what ``pp_branch_prefix`` prints for the file: an inline comment
    stripped, a key outside ``[project]`` ignored, ``branch_prefix = ""``
    read as empty. A value ``pp_branch_prefix`` refuses (characters outside
    ``[A-Za-z0-9_-]``, a single-quoted ``'ai_'``) is reported on stderr and
    read as no prefix, so a misconfigured install degrades to no-prefix
    behavior rather than breaking materialisation.

    Empty return value means "no prefix" — callers produce ``rc/<version>``
    which is today's behavior for self-build and other pure-AI projects.
    """
    cfg_path = Path(team_root) / "project.cfg"
    try:
        return _bare_branch_prefix_from_cfg(cfg_path)
    except _InvalidBranchPrefixError as exc:
        print(
            f"pm_materialize: _resolve_branch_prefix: invalid branch_prefix "
            f"{exc.value!r} in project.cfg — characters outside [A-Za-z0-9_-] are "
            f"not permitted; falling back to no prefix.",
            file=sys.stderr,
        )
        return ""


def _resolve_git_remote_name(team_root):
    """Return the project's git remote name, for the ticket text that names it.

    ``[project] git_remote_name`` from ``<team_root>``'s project.cfg (else
    PROJECT.cfg) through ``lib/git_remote.py``, the resolver every push,
    fetch and ``ls-remote`` the release machinery builds uses; ``origin``
    when the key is absent or blank. A value that resolver refuses is
    reported on stderr and read as the default, so a misconfigured install
    still materialises (the CM verbs refuse the value themselves).
    """
    try:
        return _resolve_git_remote_name_for(team_root, Path(team_root).name)
    except _InvalidRemoteName as exc:
        print(
            f"pm_materialize: _resolve_git_remote_name: {exc.message} "
            f"Ticket text names '{_DEFAULT_REMOTE_NAME}' instead.",
            file=sys.stderr,
        )
        return _DEFAULT_REMOTE_NAME


# ---------------------------------------------------------------------------
# Branch normalization — model-composed branch string trust-boundary guard.
#
# PM's plan JSON carries model-composed branch strings (per-task
# 'source_branch' for release/testing-only work tasks; the plan-level
# 'parent_branch' for feature-mode). The prompt context legitimately shows
# the configured prefix on two namespaces at once — branches
# (<prefix>rc/<version>, <prefix>main) and internal version tags
# (<prefix>v<version>) — and a reduced-capability model can conflate them,
# emitting a doubled-prefix corruption such as "ai_rc/ai_v1.2.3" instead of
# "ai_rc/v1.2.3". The materializer already knows the canonical branch (it
# computes it from project.cfg's branch_prefix, the same pp_prefix_branch
# semantics the release flow uses) so it treats the plan-supplied string as
# advisory: known-safe spellings normalize (silently when byte-identical to
# canonical, narrated once when not), and anything else fails loud —
# BEFORE any task folder is written — naming given vs expected.
# ---------------------------------------------------------------------------


def _normalize_rc_branch_value(given, prefix, target_version):
    """Normalize *given* against the canonical release RC branch.

    canonical = "<prefix>rc/<vX.Y.Z>" — computed exactly the way
    determine_source_branch() computes it (same prefix, same "rc/<version>"
    shape), so a value that passes this guard and a value computed later by
    determine_source_branch() can never disagree.

    Accepted spellings that normalize to canonical:
      - the canonical form itself (byte-identical — not a "change")
      - the unprefixed form "rc/<version>"
      - the bare version "<version>" (e.g. "v9.9.9")
      - the known model-authored corruption class
        "<prefix>rc/<prefix><version>" — the branch-namespace prefix bleeding
        into the tag-shaped version segment (inner prefix stripped to normalize)

    Returns (canonical, changed): changed is False only when given == canonical
    byte-for-byte (the golden path — zero narration). Returns (None, None)
    when *given* matches none of the accepted spellings — an irreconcilable
    value the caller must fail loud on.
    """
    given = (given or "").strip()
    if not given or given.lower() == "none":
        return None, None
    tv = (target_version or "").strip()
    v = tv if tv.startswith("v") else f"v{tv}"
    canonical = f"{prefix}rc/{v}"
    if given == canonical:
        return canonical, False
    accepted = {f"rc/{v}", v}
    if prefix:
        accepted.add(f"{prefix}rc/{prefix}{v}")
    if given in accepted:
        return canonical, True
    return None, None


def _normalize_mainline_branch_value(given, prefix):
    """Normalize *given* against the canonical mainline branch.

    canonical = "<prefix>main" — computed with the same prefix helper the
    release flow uses (pp_prefix_branch "main").

    Accepted spellings that normalize to canonical:
      - the canonical form itself (byte-identical — not a "change")
      - the unprefixed form "main"
      - the doubled-prefix corruption "<prefix><prefix>main"

    Returns (canonical, changed) on success (changed False only when given ==
    canonical byte-for-byte); returns (None, None) when *given* is
    irreconcilable with the canonical mainline.
    """
    given = (given or "").strip()
    if not given or given.lower() == "none":
        return None, None
    canonical = f"{prefix}main"
    if given == canonical:
        return canonical, False
    accepted = {"main"}
    if prefix:
        accepted.add(f"{prefix}{prefix}main")
    if given in accepted:
        return canonical, True
    return None, None


def _validate_and_normalize_release_source_branches(tasks, team_root, target_version):
    """Fail-closed guard: verify and normalize release-mode 'source_branch'.

    For every task carrying an explicit, non-empty, non-'none' source_branch
    (the PM-model-composed value), normalize it against the canonical RC
    branch computed from project.cfg's branch_prefix and *target_version*
    (see _normalize_rc_branch_value). Known-safe spellings normalize with a
    one-line narration printed to stderr when the value actually changed; the
    canonical spelling itself narrates nothing (golden path — flagship-lane
    plans that already emit the correct name produce zero narration).

    A value that does not normalize to the canonical RC branch is
    irreconcilable: the guard collects every offending task, prints given vs
    expected for each, and calls sys.exit(1) BEFORE any task folder is
    written — no partial materialization.

    Called BEFORE inject_cm_bookends() in main(), so *tasks* here is exactly
    the PM-authored work-task list; no CM/TESTER/HUMAN-APPROVE bookend is
    present yet to worry about (they are injected afterward with
    source_branch='none', which determine_source_branch() resolves on its
    own later regardless of this guard).

    No-op when target_version is 'none'/empty — there is no RC branch to
    validate against yet. This mirrors determine_source_branch()'s own
    fallback to "main" for that same edge case (a release plan materialized
    without a target_version).
    """
    tv = (target_version or "").strip()
    if not tv or tv.lower() == "none":
        return
    prefix = _resolve_branch_prefix(team_root)
    v = tv if tv.startswith("v") else f"v{tv}"
    canonical = f"{prefix}rc/{v}"

    errors = []
    narrations = []
    for task in tasks:
        # Defense in depth: CM-open is excluded from the RC-branch override in
        # determine_source_branch() (it creates the RC, so it sources from main)
        # — excluded here for the same reason, in case this guard is ever called
        # after bookend injection instead of before.
        cm_op = (task.get("cm_operation") or "").strip().lower()
        if cm_op == "open-rc":
            continue
        given = (task.get("source_branch") or "").strip()
        if not given or given.lower() == "none":
            continue
        resolved, changed = _normalize_rc_branch_value(given, prefix, tv)
        task_label = task.get("task_id") or task.get("slug") or "<unknown>"
        if resolved is None:
            errors.append(
                f"  task {task_label!r}: source_branch does not resolve to the "
                f"release RC branch — given: {given!r}, expected: {canonical!r}"
            )
        elif changed:
            narrations.append(f"task {task_label!r}: normalized source_branch {given!r} -> {resolved!r}")

    for line in narrations:
        print(f"[pm-materialize] BRANCH NORMALIZATION: {line}", file=sys.stderr)

    if errors:
        print(
            "[pm-materialize] ERROR: fail-closed branch guard triggered — one or "
            "more task(s) carry a source_branch that does not resolve to the "
            f"canonical release RC branch {canonical!r} for target_version {tv!r}:\n" + "\n".join(errors) + "\n"
            "No task folders have been written.",
            file=sys.stderr,
        )
        sys.exit(1)


def _validate_and_normalize_parent_branch(parent_branch, team_root):
    """Fail-closed guard: verify and normalize feature-mode 'parent_branch'.

    Normalizes *parent_branch* (the plan-level, potentially model-composed
    value the feature workflow's create-shared-branch task sources from)
    against the canonical mainline branch computed from project.cfg's
    branch_prefix (see _normalize_mainline_branch_value). Mirrors
    _validate_and_normalize_release_source_branches: known-safe spellings
    normalize (narrated only when the value actually changed); an
    irreconcilable value fails loud with sys.exit(1) BEFORE any task folder
    is written.

    Returns the normalized (canonical) branch string on success. Never
    returns on failure — the process exits.
    """
    prefix = _resolve_branch_prefix(team_root)
    resolved, changed = _normalize_mainline_branch_value(parent_branch, prefix)
    canonical = f"{prefix}main"
    if resolved is None:
        print(
            "[pm-materialize] ERROR: fail-closed branch guard triggered — "
            f"feature workflow parent_branch does not resolve to the configured "
            f"mainline — given: {parent_branch!r}, expected: {canonical!r}. "
            "No task folders have been written.",
            file=sys.stderr,
        )
        sys.exit(1)
    if changed:
        print(
            f"[pm-materialize] BRANCH NORMALIZATION: normalized parent_branch " f"{parent_branch!r} -> {resolved!r}",
            file=sys.stderr,
        )
    return resolved


def determine_source_branch(task, team_root, workflow_type=None, target_version=None):
    """Determine source branch with this precedence.

    For release workflows:
      1. <branch_prefix>rc/<target_version> from the plan — ALWAYS overrides
         per-task source_branch for tasks that should target the RC (CODER,
         WRITER, TESTER, CM-release).  ``branch_prefix`` is read from
         ``project.cfg [project] branch_prefix`` (default empty).
         The CM-open bookend is a special case: it branches from the
         prefixed mainline because the RC branch is what it CREATES.
      2. Default to the prefixed mainline ``<branch_prefix>main`` if no
         target_version (defensive fallback).

    For non-release workflows (feature, etc.):
      1. Explicit task["source_branch"] from PM (highest priority)
      2. Active RC from release-state.md — returned as
         ``<branch_prefix>rc/<active>`` so the README matches the real branch
         name created by the prefix-aware shell layer.
      3. Default to the prefixed mainline ``<branch_prefix>main``.

    Every value returned is a real branch name: the mainline is
    ``<branch_prefix>main`` — ``ai_main`` under ``branch_prefix = ai_``, plain
    ``main`` when the prefix is empty — the same canonical spelling
    _validate_and_normalize_parent_branch accepts and the shell layer's
    pp_prefix_branch produces. Readers of ``## Source Branch`` still tolerate
    a bare ``main`` on tickets written before the prefix was applied here.

    For release workflows, the RC branch ALWAYS wins for
    work tasks. PM populates per-task source_branch as its
    standard schema for git-enabled tasks, but during a release the work must
    land on the RC branch. Honoring per-task source_branch in release mode
    caused CODER tasks to merge into the wrong branch instead of rc/<target_version>,
    leaving the RC empty at ship time.

    The CM-open task is identified by cm_operation == "open-rc" and is excluded
    from the RC override — it branches from the prefixed mainline because that
    is the single base branch from which all RCs are created, so branch_prefix
    applies to its source exactly as it does to every other branch.
    """
    # Resolve branch_prefix once; empty string means "no prefix" (default).
    prefix = _resolve_branch_prefix(team_root)
    mainline = f"{prefix}main"

    # For release workflow: <prefix>rc/<target_version> wins for work tasks.
    if (workflow_type or "").strip().lower() == "release":
        # CM-open is the bookend that CREATES the RC branch — it must source
        # from the prefixed mainline.
        cm_op = (task.get("cm_operation") or "").strip().lower()
        is_cm_open = cm_op == "open-rc"

        if not is_cm_open:
            tv = (target_version or "").strip()
            if tv and tv.lower() != "none":
                # target_version is canonical "v0.17.10"; tolerate missing leading "v"
                base = f"rc/{tv}" if tv.startswith("v") else f"rc/v{tv}"
                return f"{prefix}{base}"

        # CM-open task or no target_version: source from the prefixed mainline.
        return mainline

    # Non-release workflows: honor explicit per-task source_branch first.
    sb = (task.get("source_branch") or "").strip()
    if sb and sb.lower() != "none":
        return sb
    active = get_active_rc(team_root)
    if active:
        return f"{prefix}rc/{active}"
    return mainline


# Roles that require an isolated git worktree at dispatch time.
# The wake script's TESTER path (claude.sh) unconditionally checks for
# ## Source Branch when the workflow's git_mode is not "none".  Any role
# listed here triggers the fail-closed source-ref guard at materialize time.
_WORKTREE_REQUIRING_ROLES = frozenset({"TESTER"})


def _propagate_plan_source_branch(tasks: list, plan_source_branch: str) -> int:
    """Default-fill *plan_source_branch* onto every task that lacks an explicit value.

    "Lacks an explicit value" means the task's ``source_branch`` key is absent,
    empty, or the string ``"none"`` (case-insensitive).  Tasks that already
    carry a real source-branch value are **not** touched — this is strictly a
    default-fill, not an overwrite.

    Returns the number of tasks that were updated (for logging).

    Parameters
    ----------
    tasks:
        The fully assembled list of task dicts (work tasks + synthetics).
        Mutated in-place.
    plan_source_branch:
        The plan-level source ref to fill in.  When empty, the function is a
        no-op (returns 0) — callers may pass the resolved ``source_branch``
        setting (``requirement_settings.resolve_settings``) directly.
    """
    if not plan_source_branch:
        return 0
    updated = 0
    for task in tasks:
        existing = (task.get("source_branch") or "").strip()
        if not existing or existing.lower() == "none":
            task["source_branch"] = plan_source_branch
            updated += 1
    return updated


def _validate_source_ref_for_worktree_roles(tasks: list, wf_caps: dict, workflow_type: str) -> None:
    """Fail-closed guard: refuse to continue when a worktree-requiring task lacks a source ref.

    In a workflow whose ``git_mode`` is not ``none``, every task whose role is
    in ``_WORKTREE_REQUIRING_ROLES`` (currently ``TESTER``) MUST carry a
    non-empty, non-``"none"`` ``source_branch``: the wake makes its worktree
    from the local repository whether or not the project has a remote URL.
    If one does not, the materializer prints a diagnostic to stderr naming the
    offending task ID and the missing field, then calls ``sys.exit(1)``.

    This guard fires **before** any task folders are created, so a failure
    leaves no half-materialized output — consistent with the fail-closed,
    all-or-nothing receipt-rule inheritance the materializer applies
    elsewhere.

    The guard is bypassed for a plan that gets the CM bookends
    (``_plan_gets_cm_bookends``): ``create_task_folder`` always resolves
    ``rc/<target_version>`` for its work tasks, so per-task source_branch is
    irrelevant there.

    Parameters
    ----------
    tasks:
        The fully assembled, propagated list of task dicts.
    wf_caps:
        The workflow capabilities dict from ``load_workflow_capabilities()``.
        Used to check whether the workflow's ``git_mode`` requires a worktree.
    workflow_type:
        The normalised workflow-type string (e.g. ``"testing-only"``).
        A plan that gets the CM bookends skips this guard entirely.
    """
    # A plan wrapped in open-rc and release tickets: its tickets get rc/<version>.
    if _plan_gets_cm_bookends(workflow_type, wf_caps):
        return

    # Only enforce when the workflow plugin's git_mode requires a worktree.
    # A workflow with git_mode="none" (or unknown/missing caps) does not need
    # Source Branch for TESTER dispatch.
    wf_git_mode = (wf_caps.get("git_mode") or "").strip().lower()
    if wf_git_mode == "none":
        return
    # When caps are absent (empty dict), we cannot determine git_mode — skip
    # the guard rather than false-positive on custom plugins that predate the
    # manifest contract.
    if not wf_caps:
        return

    errors = []
    for task in tasks:
        role = (task.get("role") or "").upper()
        if role not in _WORKTREE_REQUIRING_ROLES:
            continue
        sb = (task.get("source_branch") or "").strip()
        if not sb or sb.lower() == "none":
            task_id = task.get("task_id") or task.get("slug") or "<unknown>"
            errors.append(f"  task {task_id!r} (role={role!r}): " f"'## Source Branch' is absent or 'none'")

    if errors:
        print(
            "[pm-materialize] ERROR: fail-closed source-ref guard triggered.\n"
            "The following task(s) require a source branch for worktree dispatch "
            "but none is resolvable (neither the plan nor the ticket carries one):\n" + "\n".join(errors) + "\n"
            "Ensure the plan JSON or the requirements document carries a "
            "'source_branch' / '## Source Branch' value.  "
            "No task folders have been written.",
            file=sys.stderr,
        )
        sys.exit(1)


def is_human_task(task):
    """Return True if a task is a HUMAN-role task (gate task, operator-facing)."""
    role = (task.get("role") or "").upper()
    assigned = (task.get("assigned_agent") or "").upper()
    return role == "HUMAN" or assigned == "HUMAN"


def get_queue_path(task, team_root):
    """Return the queue file path for a task based on assigned_agent or role.

    Routing rule (flat queue layout):
        agent_lower = task.get('assigned_agent', task.get('role', 'CODER')).lower()
        queue_path  = f'{team_root}/tasks/queues/{agent_lower}_backlog.md'

    Tasks without an assigned_agent field fall back to the role field
    (CODER->coder, WRITER->writer, HUMAN->human).

    HUMAN-role tasks route to tasks/queues/human_backlog.md so the dashboard's
    queue-marker check can track their state without a 'no queue entry' warning.
    """
    agent_lower = task.get("assigned_agent", task.get("role", "CODER")).lower()
    return Path(team_root) / "tasks" / "queues" / f"{agent_lower}_backlog.md"


def compute_plan_hash(plan_content: str) -> str:
    """Return the SHA-256 hex digest of the plan file content.

    The hash is computed over the raw plan file bytes (as a string here, encoded
    to UTF-8). This gives a stable fingerprint for a given plan JSON regardless
    of which sequence numbers end up being assigned to tasks.

    Marker file naming convention:
        <plan-dir>/.materialized.<sha256-hash>

    The marker file contains:
        - timestamp: ISO-8601 UTC timestamp of when materialization completed
        - task_ids: newline-separated list of task IDs that were created

    Example marker file contents:
        timestamp: 2026-04-28T12:34:56Z
        task_ids:
          CODER-YYYYMMDD-001-my-task
          CODER-YYYYMMDD-002-other-task
    """
    return hashlib.sha256(plan_content.encode("utf-8")).hexdigest()


def find_existing_marker(plan_dir: Path, plan_hash: str):
    """Check if a materialization marker file already exists for this plan hash.

    Approach A: Plan-content hash idempotency guard.

    Returns the marker file Path if it exists, or None if this plan has not
    been materialized before (or the marker was deleted).

    Marker file path: <plan_dir>/.materialized.<sha256-hash>
    """
    marker_path = plan_dir / f".materialized.{plan_hash}"
    if marker_path.is_file():
        return marker_path
    return None


def write_marker_file(plan_dir: Path, plan_hash: str, task_ids: list) -> Path:
    """Write a marker file recording successful materialization of a plan.

    Approach A: Plan-content hash idempotency guard.

    Marker file format:
        timestamp: <ISO-8601 UTC>
        task_ids:
          <task-id-1>
          <task-id-2>
          ...

    Returns the Path of the written marker file.
    """
    marker_path = plan_dir / f".materialized.{plan_hash}"
    timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"timestamp: {timestamp}", "task_ids:"]
    for tid in task_ids:
        lines.append(f"  {tid}")
    _write_contract_file(marker_path, "\n".join(lines) + "\n")
    return marker_path


def read_marker_task_ids(marker_path: Path) -> list:
    """Return the task IDs a ``.materialized.<hash>`` receipt lists, in order.

    The IDs are the indented lines below ``task_ids:`` (:func:`write_marker_file`'s
    format); surrounding whitespace is stripped and blank lines are skipped.
    An unreadable receipt reads as listing nothing.
    """
    try:
        text = marker_path.read_text(encoding="utf-8")
    except OSError:
        return []
    ids = []
    in_ids = False
    for line in text.splitlines():
        if re.match(r"^\s*task_ids\s*:", line):
            in_ids = True
            continue
        if not in_ids or not line.strip():
            continue
        if not line[:1].isspace():
            break
        ids.append(line.strip())
    return ids


def is_task_artifacts_dir(plan_dir: Path) -> bool:
    """True when *plan_dir* is the ``artifacts/`` folder of a task folder.

    A task folder is recognised by the ``status.md`` beside its ``artifacts/``.
    A plan there belongs to that one task; any other folder (``tasks/queues/plans/``,
    a scratch directory) may hold the plans of several versions.
    """
    return plan_dir.name == "artifacts" and (plan_dir.parent / "status.md").is_file()


def receipt_tickets_in_use(marker_path: Path, tasks_root: Path) -> bool:
    """True when the tickets *marker_path* lists are still in use.

    Only listed tickets that have a folder under *tasks_root* count. They are in
    use when at least one is in a state other than DONE or WONT-DO, or when every
    one is DONE (the release they made shipped). They are not in use when none
    has a folder, or when none is open and at least one is WONT-DO (the release
    was cancelled).
    """
    states = []
    for task_id in read_marker_task_ids(marker_path):
        folder = tasks_root / task_id
        if folder.is_dir():
            states.append(get_task_state(folder).upper())
    if not states:
        return False
    if any(state not in ("DONE", "WONT-DO") for state in states):
        return True
    return all(state == "DONE" for state in states)


def find_other_receipt_in_use(plan_dir: Path, plan_hash: str, tasks_root: Path):
    """Return the receipt of another plan in this task's folder whose tickets are in use, or ``None``.

    One PM task produces one set of tickets: when *plan_dir* is a task's own
    ``artifacts/`` folder and it holds a ``.materialized.<hash>`` receipt of a plan
    other than *plan_hash* whose tickets :func:`receipt_tickets_in_use` reads as
    in use, that receipt is returned and the new plan must not be used. A plan in
    any other folder always reads ``None``.
    """
    if not is_task_artifacts_dir(plan_dir):
        return None
    own_name = f".materialized.{plan_hash}"
    for marker in sorted(plan_dir.glob(".materialized.*")):
        if marker.name == own_name or not marker.is_file():
            continue
        if receipt_tickets_in_use(marker, tasks_root):
            return marker
    return None


def journal_path(plan_dir: Path, plan_hash: str) -> Path:
    """Return the path of the in-progress journal for the plan with *plan_hash*.

    ``<plan_dir>/.materializing.<sha256-hash>`` lists, one per line, every task
    ID a materialization of this plan writes. It is written before the first
    task folder and removed once the ``.materialized`` marker is written, so
    it exists only while a run of this plan is unfinished -- interrupted, or
    stopped because a cancelled folder could not be taken over. Its IDs are
    the tasks that belong to this plan.
    """
    return plan_dir / f".materializing.{plan_hash}"


def read_materialization_journal(plan_dir: Path, plan_hash: str) -> list:
    """Return the task IDs an unfinished run of this plan recorded, or ``[]``.

    Blank lines and ``#`` comments are ignored; surrounding whitespace is
    stripped. An absent or unreadable journal reads as empty.
    """
    try:
        text = journal_path(plan_dir, plan_hash).read_text(encoding="utf-8")
    except OSError:
        return []
    ids = []
    for line in text.splitlines():
        value = line.strip()
        if value and not value.startswith("#"):
            ids.append(value)
    return ids


def write_materialization_journal(plan_dir: Path, plan_hash: str, task_ids: list) -> Path:
    """Record *task_ids* as the tasks of this plan's materialization; return the journal path.

    Written whole through a temporary file and a rename, so a run killed
    mid-write leaves either the previous journal or the new one, never half.
    """
    path = journal_path(plan_dir, plan_hash)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text("".join(f"{tid}\n" for tid in task_ids), encoding="utf-8")
    os.replace(tmp, path)
    return path


_DATED_TASK_ID_RE = re.compile(r"^(?P<role>[A-Za-z]+)-(?P<date>\d{8})-(?P<seq>\d{1,6})-(?P<slug>.+)$")


def task_identity(task_id: str) -> tuple:
    """Return what names *task_id*'s task apart from its date and sequence.

    ``ROLE-YYYYMMDD-NNN-slug`` -> ``(ROLE, slug)``; a HUMAN-APPROVE gate
    ``HUMAN-APPROVE-vX.Y.Z-NNN`` -> ``("HUMAN-APPROVE", "vX.Y.Z")``; any other
    shape is its own identity, ``(task_id,)``. Two runs of one plan give the
    same task the same identity whatever sequence numbers they assign.
    """
    gate = _GATE_ID_RE.match(task_id)
    if gate is not None:
        return ("HUMAN-APPROVE", task_id[: gate.start("seq")].rstrip("-")[len("HUMAN-APPROVE-") :])
    dated = _DATED_TASK_ID_RE.match(task_id)
    if dated is not None:
        return (dated.group("role").upper(), dated.group("slug"))
    return (task_id,)


def _replace_task_ids(value, pattern, renames):
    """Return *value* with every whole task ID *pattern* matches replaced through *renames*."""
    if isinstance(value, str):
        return pattern.sub(lambda m: renames[m.group(0)], value)
    if isinstance(value, list):
        return [_replace_task_ids(item, pattern, renames) for item in value]
    if isinstance(value, dict):
        return {key: _replace_task_ids(item, pattern, renames) for key, item in value.items()}
    return value


def adopt_journal_task_ids(tasks: list, journal_ids: list) -> dict:
    """Give each task in *tasks* the ID an unfinished run of the same plan recorded for it.

    A task whose :func:`task_identity` matches a journal entry takes that
    entry's ID, and every reference to its fresh ID in any task (prerequisite
    lists, inputs, feature branch, the gate's open and release task) is
    rewritten to match. The re-run then writes the same folders and queue
    lines as the interrupted run: a folder that run already wrote is adopted,
    a missing one is created under the recorded name. Tasks the journal does
    not list keep their fresh IDs. Returns ``{fresh id: journal id}``.
    """
    recorded = {}
    for jid in journal_ids:
        recorded.setdefault(task_identity(jid), jid)
    renames = {}
    claimed = set()
    for task in tasks:
        fresh = task.get("task_id") or ""
        jid = recorded.get(task_identity(fresh)) if fresh else None
        if jid and jid != fresh and jid not in claimed:
            renames[fresh] = jid
        if jid:
            claimed.add(jid)
    if not renames:
        return renames
    alternatives = "|".join(re.escape(fresh) for fresh in sorted(renames, key=len, reverse=True))
    pattern = re.compile(rf"(?<![A-Za-z0-9._-])({alternatives})(?![A-Za-z0-9._-])")
    for index, task in enumerate(tasks):
        tasks[index].update(_replace_task_ids(dict(task), pattern, renames))
    return renames


#: The states of a ticket nobody has started: an unfinished run whose tickets
#: all read one of these (or have no folder) is replaced by a new plan.
_UNSTARTED_STATES = frozenset({"", "BACKLOG", "WAITING", "WONT-DO"})


def _same_release_version(left: str, right: str) -> bool:
    """True when two ``## Release Version`` values name one version (``v`` and letter case aside)."""
    return left.strip().lower().removeprefix("v") == right.strip().lower().removeprefix("v")


def journal_folders_of_version(plan_dir: Path, tasks_root: Path) -> list:
    """Return the ``artifacts/`` folders whose run journals a plan in *plan_dir* reads, its own first.

    The record of a stopped run belongs to the PM task that ran it, while its
    tickets belong to the project: after that task is reset, deleted into the
    archive, or another PM task plans the version, the journal is still the
    only list of what the run wrote. So beside *plan_dir* itself, the
    ``artifacts/`` folder of every other ``PM-*`` task under *tasks_root* and
    under the project's archive (``archive/<project>/tasks/``) is returned when
    it holds a ``.materializing.*`` journal and that task's ``## Release
    Version`` names the same version as the README beside *plan_dir*. Folders
    are compared by path, since a PM task created after a delete takes the
    deleted one's ID. A task without a release version reads its own folder
    only. Reads only.
    """
    own = plan_dir.resolve()
    folders = [plan_dir]
    version = get_task_readme_release_version(plan_dir.parent)
    if not version:
        return folders
    archive = archive_layout_for_tasks_dir(tasks_root)
    for root in (tasks_root, None if archive is None else archive.tasks):
        if root is None or not Path(root).is_dir():
            continue
        for task_dir in sorted(Path(root).glob("PM-*")):
            artifacts = task_dir / "artifacts"
            if not artifacts.is_dir() or artifacts.resolve() == own:
                continue
            if not any(artifacts.glob(".materializing.*")):
                continue
            if _same_release_version(get_task_readme_release_version(task_dir), version):
                folders.append(artifacts)
    return folders


def unfinished_runs_of_other_plans(plan_dir: Path, plan_hash: str, tasks_root: Path) -> list:
    """Return ``(journal, ticket IDs to retire)`` for each unstarted, unfinished run of another plan of this version.

    When *plan_dir* is a task's own ``artifacts/`` folder, every
    ``.materializing.<hash>`` journal in the folders
    :func:`journal_folders_of_version` names is read: this task's own, and those
    of every other PM task of the same release version, live or archived. The
    journal of this plan in *plan_dir* is this run's own and is skipped; a
    journal that lies beside the receipt of its own plan
    (``.materialized.<same hash>``) belongs to a run that finished and is
    skipped too. A run none of whose listed tickets has started -- each is
    BACKLOG, WAITING or WONT-DO, has no ``status.md`` yet, or has no folder --
    is returned with every ticket that has a folder, a WONT-DO one included: a
    retirement stopped between its state write and its queue-line write leaves
    a WONT-DO ticket with an open line, which the next retirement closes. A
    HUMAN-APPROVE gate is never among them: only a person sets a gate's
    State; :func:`retire_unfinished_runs` retires the gate of a replaced run
    with a ``## Retired`` section instead. A
    run with a started ticket is left out, and so is every journal of a folder
    that is not a task's ``artifacts/``. Reads only.
    """
    if not is_task_artifacts_dir(plan_dir):
        return []
    own = journal_path(plan_dir, plan_hash).resolve()
    prefix = ".materializing."
    runs = []
    for folder in journal_folders_of_version(plan_dir, tasks_root):
        for journal in sorted(folder.glob(f"{prefix}*")):
            run_hash = journal.name[len(prefix) :]
            if journal.resolve() == own or journal.name.endswith(".tmp") or not journal.is_file():
                continue
            if find_existing_marker(folder, run_hash) is not None:
                continue
            states = {}
            for task_id in read_materialization_journal(folder, run_hash):
                if (tasks_root / task_id).is_dir():
                    states[task_id] = get_task_state(tasks_root / task_id).upper()
            if any(state not in _UNSTARTED_STATES for state in states.values()):
                continue
            retire = [task_id for task_id in states if task_identity(task_id)[0] != "HUMAN-APPROVE"]
            runs.append((journal, retire))
    return runs


def journal_gate_ids(journal: Path) -> list:
    """Return the approval-gate IDs (``HUMAN-APPROVE-vX.Y.Z-NNN``) *journal* lists, in order."""
    plan_hash = journal.name.removeprefix(".materializing.")
    listed = read_materialization_journal(journal.parent, plan_hash)
    return [task_id for task_id in listed if _GATE_ID_RE.match(task_id)]


def retire_unfinished_runs(runs: list, team_root: str, tasks_root: Path, note: str) -> list:
    """Retire the tickets of each run in *runs* and remove its journal; return the IDs retired.

    *runs* is :func:`unfinished_runs_of_other_plans`' answer. Each ticket goes
    through ``ops.write.wontdo_item`` (WONT-DO with *note* as its close note,
    queue line closed); a ticket that already reads WONT-DO (canceled by the
    operator, or retired by a run stopped before it closed the queue line)
    goes through it with no note, which closes its line and keeps the note it
    has. A folder an interrupted run left without ``status.md`` gets one
    first, since that verb needs it. Then the version of each approval gate
    the journal lists is passed to ``cm.approval_gate.retire_gates``, the call
    ``cancel-rc.sh`` makes: the gate's README gains ``## Retired`` and its
    State is left alone, so it is listed as pending no more and holds no
    release, while nobody is recorded as approving or rejecting it. A run's
    journal is removed only once all its tickets and gates are retired, so a
    run stopped part way here is found again by the next one. The take-over
    of WONT-DO folders in :func:`create_task_folder` then gives the folders to
    the new plan.

    Raises:
        OpsError: *team_root* is not ``KANBAN_ROOT/projects/NAME``, or a ticket
            or an approval gate could not be retired.
    """
    located = _plan_intake_project(team_root)
    if located is None and any(ids for _journal, ids in runs):
        raise _OpsError(
            f"tickets are retired through the ops verbs, which need a project root of the form "
            f"KANBAN_ROOT/projects/NAME; {team_root} is not one"
        )
    retired = []
    for journal, task_ids in runs:
        for task_id in task_ids:
            folder = tasks_root / task_id
            if not (folder / "status.md").is_file():
                role = task_identity(task_id)[0]
                _write_contract_file(
                    folder / "status.md",
                    STATUS_TEMPLATE.format(task_id=task_id, participant="CLAUDE", role=role, initial_state="BACKLOG"),
                )
            already = get_task_state(folder).upper() == "WONT-DO"
            _wontdo_item(_OpsContext(kanban_root=located[0]), located[1], task_id, note="" if already else note)
            retired.append(task_id)
        versions = {_GATE_ID_RE.match(gate_id).group("version") for gate_id in journal_gate_ids(journal)}
        for version in sorted(versions):
            _gates, failures = _retire_gates(
                str(tasks_root), f"v{version}", f"the unfinished plan run of {journal.parent.parent.name}"
            )
            if failures:
                raise _OpsError("; ".join(failures))
        journal.unlink(missing_ok=True)
    return retired


def role_slug_collisions(tasks: list, tasks_root: Path, retiring=frozenset()) -> list:
    """Return ``(task ID, colliding folder, its state)`` for each ticket an unfinished task holds back.

    The whole-plan form of :func:`create_task_folder`'s collision rule, run
    before the first write so a plan is written whole or not at all: a ticket
    collides with a task folder of the same role and slug
    (:func:`find_collision_folder`) whose state is neither DONE nor WONT-DO; a
    folder without ``status.md`` reads as state unknown and collides. Not
    checked: the HUMAN-APPROVE gate (its ID has its own rule,
    :func:`claim_human_approve_ids`), a ticket without a slug, a ticket whose
    own folder exists (a resumed run adopts it), and a colliding folder named
    in *retiring* (a ticket of an unfinished run this run retires). Reads only.
    """
    collisions = []
    for task in tasks:
        task_id = task.get("task_id") or ""
        slug = task.get("slug", "")
        if task.get("_human_approve") or not slug or (task_id and (tasks_root / task_id).is_dir()):
            continue
        folder = find_collision_folder(tasks_root, task.get("role", "CODER"), slug)
        if folder is None or folder.name in retiring:
            continue
        state = get_task_state(folder)
        if state not in ("DONE", "WONT-DO"):
            collisions.append((task_id, folder.name, state or "unknown"))
    return collisions


def collect_existing_role_slugs(tasks_root: Path) -> set:
    """Scan existing task folders and return a set of (role, slug) pairs.

    Approach B: Role+slug duplicate detection regardless of sequence numbers.
    Accepts the current format (ROLE-YYYYMMDD-NNN-slug).

    Examples:
        CODER-YYYYMMDD-001-my-task     -> ("CODER", "my-task")
        WRITER-YYYYMMDD-002-doc-update -> ("WRITER", "doc-update")
        CM-YYYYMMDD-003-open-rc-0-26-0 -> ("CM", "open-rc-0-26-0")

    Returns a set of (role_upper, slug) tuples for all parseable task folders.
    Only folders matching the expected format are included; malformed names are
    silently skipped.
    """
    existing = set()
    if not tasks_root.is_dir():
        return existing

    for d in tasks_root.iterdir():
        if not d.is_dir():
            continue
        parts = d.name.split("-")

        # Current format: ROLE-YYYYMMDD-NNN-slug (minimum 4 parts)
        if len(parts) < 4:
            continue
        role = parts[0].upper()
        date_candidate = parts[1]
        seq_candidate = parts[2]
        slug = "-".join(parts[3:])

        # date part must be 8 digits
        if not (len(date_candidate) == 8 and date_candidate.isdigit()):
            continue
        # seq part must be numeric (1-6 digits)
        if not (1 <= len(seq_candidate) <= 6 and seq_candidate.isdigit()):
            continue

        existing.add((role, slug))

    return existing


def check_role_slug_duplicate(role: str, slug: str, existing_role_slugs: set) -> bool:
    """Return True if (role, slug) already exists among existing tasks.

    Approach B: Role+slug duplicate detection.

    Used before creating each task to detect if a task with the same logical
    identity (role + slug) already exists, even if the sequence number differs.
    """
    return (role.upper(), slug) in existing_role_slugs


# ---------------------------------------------------------------------------
# Collision recycling helpers
# ---------------------------------------------------------------------------


def find_collision_folder(tasks_root: Path, role: str, slug: str):
    """Return the Path of an existing task folder matching (role, slug), or None.

    Scans *tasks_root* for every task folder whose parsed (role, slug) matches
    the given pair. When several match, an unfinished one (any state but DONE
    and WONT-DO, an unreadable one included) is chosen over a finished one,
    and among those equal in that the newest date and sequence win, so the
    answer never depends on the order the file system lists folders in.
    ``status.md`` is read for matching folders only.

    Accepts the current format (ROLE-YYYYMMDD-NNN-slug).
    """
    role_upper = role.upper()
    if not tasks_root.is_dir():
        return None
    matches = []
    for d in tasks_root.iterdir():
        if not d.is_dir():
            continue
        parts = d.name.split("-")
        if len(parts) < 4:
            continue
        d_role = parts[0].upper()
        date_candidate = parts[1]
        seq_candidate = parts[2]
        d_slug = "-".join(parts[3:])
        if not (len(date_candidate) == 8 and date_candidate.isdigit()):
            continue
        if not (1 <= len(seq_candidate) <= 6 and seq_candidate.isdigit()):
            continue
        if d_role == role_upper and d_slug == slug:
            matches.append((date_candidate, int(seq_candidate), d))
    if not matches:
        return None
    return max(matches, key=lambda m: (get_task_state(m[2]) not in ("DONE", "WONT-DO"), m[0], m[1]))[2]


def get_task_state(task_dir: Path) -> str:
    """Return the ## State value from a task folder's status.md, or '' if unreadable.

    Reads the section through ``task_status.read_section`` with its exact
    heading reading (the line reads ``## State`` once stripped; the next line
    starting ``##`` ends it) and returns the first non-blank, non-comment
    line of the body (``task_status.first_value_line``).
    Returns the stripped state string (e.g. 'WONT-DO', 'DONE', 'BACKLOG'),
    or an empty string when the file is absent or the section is missing.
    """
    status_path = task_dir / "status.md"
    if not status_path.is_file():
        return ""
    try:
        text = status_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return _first_value_line(_read_section(text, "State", exact_heading=True) or "")


def get_task_readme_release_version(task_dir: Path) -> str:
    """Return the ## Release Version value from a task folder's README.md, or '' if unreadable.

    Reads the section as :func:`get_task_state` reads ``## State`` and takes
    the first non-blank, non-comment line of the body.
    Returns the stripped version string (e.g. 'v0.1.0', 'v0.42.7'),
    or an empty string when the file is absent, the section is missing, or the
    value is 'none'.

    Determines whether a colliding DONE/WONT-DO folder belongs to a strictly
    older release than the plan being materialized.
    """
    readme_path = task_dir / "README.md"
    if not readme_path.is_file():
        return ""
    try:
        text = readme_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    value = _first_value_line(_read_section(text, "Release Version", exact_heading=True) or "")
    return "" if value.lower() == "none" else value


def _parse_semver_tuple(version: str):
    """Parse a semver string like 'v0.1.0' or '0.42.8' into a comparable tuple.

    Returns a tuple of integers (major, minor, patch) on success, or None if
    the string cannot be parsed as a three-part semver version.

    Compares the colliding folder's release version against the current
    plan's target_version to determine staleness.
    """
    v = version.strip().lstrip("v")
    parts = v.split(".")
    if len(parts) != 3:
        return None
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return None


def _is_strictly_older_version(candidate: str, current: str) -> bool:
    """Return True if *candidate* semver is strictly older than *current*.

    Both strings are expected to be in 'vX.Y.Z' or 'X.Y.Z' format.
    Returns False when either string cannot be parsed (safe default: do not
    treat unparseable versions as older, so the caller falls through to the
    normal blocking path).
    """
    c_tuple = _parse_semver_tuple(candidate)
    cur_tuple = _parse_semver_tuple(current)
    if c_tuple is None or cur_tuple is None:
        return False
    return c_tuple < cur_tuple


def _apply_rename_map_to_prerequisites(text: str, rename_map: dict, known_old_ids: set = None) -> str:
    """Rewrite task-ID references in prerequisite-style sections of *text*.

    Scans each line.  When inside a ## Prerequisites, ## Blocked By Task, or
    ## Depends On section, each line that looks like a task-ID reference is
    rewritten according to *rename_map* ({old_id: new_id}).

    Rename behaviour:
      - Lines whose candidate ID is in *rename_map* keys are replaced with the
        mapped new ID.
      - Lines whose candidate ID is already a *rename_map* value are kept as-is
        (idempotent re-application).

    Dropped-task behaviour (only when *known_old_ids* is provided):
      - A candidate ID that is in *known_old_ids* but NOT in *rename_map* keys
        is considered a "dropped" task — removed from the section with a log
        line.  This handles the case where a prior-plan task was not included
        in the new plan (and therefore has no rename entry).
      - When *known_old_ids* is None (default), no lines are removed; all IDs
        not in the rename map are passed through verbatim.

    Dedup: when two old IDs map to the same new ID, only the first occurrence
    of the new ID is kept; subsequent duplicates are silently dropped.

    Sections NOT in the target list are passed through verbatim.

    Parameters
    ----------
    text:
        Full text of the file (README.md or status.md) to rewrite.
    rename_map:
        Mapping of old task IDs to new task IDs.
    known_old_ids:
        Optional set of task IDs that were part of the cancelled plan.  When
        an ID in this set is found in a prerequisite section and is NOT in
        *rename_map*, it is treated as dropped and removed.
    """
    _PREREQ_HEADERS = {"## Prerequisites", "## Blocked By Task", "## Depends On"}
    lines = text.splitlines(keepends=True)
    out = []
    in_prereq_section = False
    seen_ids: set = set()

    for line in lines:
        stripped = line.strip()

        # Section header detection
        if stripped.startswith("##"):
            in_prereq_section = stripped in _PREREQ_HEADERS
            seen_ids = set()
            out.append(line)
            continue

        if not in_prereq_section:
            out.append(line)
            continue

        # Inside a prerequisite section: handle task-ID lines.
        # A task-ID line looks like "- ROLE-DATE-NNN-slug" or the literal "none".
        candidate = stripped.lstrip("- ").strip()
        if not candidate or candidate == "none":
            out.append(line)
            continue

        # Check if the candidate is an old ID that needs renaming
        if candidate in rename_map:
            new_id = rename_map[candidate]
            if new_id in seen_ids:
                # Dedup: already emitted this new ID, drop this line
                print(
                    f"[pm-materialize] INFO: deduplicated prerequisite: {candidate} -> {new_id} "
                    f"(already present after rename)",
                    file=sys.stderr,
                )
                continue
            seen_ids.add(new_id)
            # Preserve the leading "- " prefix
            prefix = "- " if stripped.startswith("-") else ""
            out.append(f"{prefix}{new_id}\n")
        elif candidate in rename_map.values():
            # Already a new ID (possibly from a different rename); keep it
            if candidate in seen_ids:
                print(
                    f"[pm-materialize] INFO: deduplicated prerequisite: {candidate} (already present)",
                    file=sys.stderr,
                )
                continue
            seen_ids.add(candidate)
            out.append(line)
        elif known_old_ids is not None and candidate in known_old_ids:
            # ID is from the cancelled plan but NOT being renamed → dropped task
            print(
                f"[pm-materialize] INFO: removed dropped prerequisite reference: {candidate} "
                f"(was in cancelled plan but not in new plan's rename map)",
                file=sys.stderr,
            )
            # do not append — line is removed
        else:
            # Not in rename map and not a known-dropped task — pass through verbatim
            out.append(line)

    return "".join(out)


def recycle_cancelled_folder(
    old_dir: Path,
    new_task_id: str,
    old_task_id: str,
    readme_content: str,
    status_content: str,
) -> Path:
    """Rename a cancelled (WONT-DO) task folder and write fresh contract files.

    Recycling preserves history (logs/ is retained in place; it moves with the
    folder rename) but replaces the contract files with fresh-rendered content
    from the current task dict.  A recycled folder's README.md and status.md
    are byte-equivalent to what a freshly-created folder would produce for the
    same task dict.

    Steps:
    1. Rename the folder from OLD path to NEW path (sibling of old_dir).
    2. Remove stale artifact files from artifacts/ (leave the directory).
    3. Write readme_content to README.md — fully rendered from the current task
       dict via TASK_README_TEMPLATE; not a surgical edit of the prior corpse.
    4. Write status_content to status.md, last — fresh-task shape (State=BACKLOG)
       rendered via STATUS_TEMPLATE; not a surgical edit of the prior corpse.
    5. Leave logs/ untouched — prior-life log evidence is preserved in place.

    Each file is replaced in one step (``_write_contract_file``). Until step 4
    the folder's status.md still names the cancelled ticket, so a run stopped
    part way leaves a takeover ``_complete_task_folder`` finishes on the re-run.

    Args:
        old_dir:        Path to the existing WONT-DO task folder.
        new_task_id:    New task ID (the folder will be renamed to this).
        old_task_id:    Old task ID (used only for the log message).
        readme_content: Fully-rendered README.md text from the current task dict.
        status_content: Fresh-task status.md text from the current task dict.

    Returns the new folder Path.

    Raises OSError if the rename fails.
    """
    new_dir = old_dir.parent / new_task_id
    old_dir.rename(new_dir)
    print(
        f"[pm-materialize] INFO: recycled cancelled folder {old_dir.name} -> {new_task_id}",
        file=sys.stderr,
    )

    _finish_takeover(new_dir, readme_content, status_content)
    return new_dir


def _finish_takeover(task_dir: Path, readme_content: str, status_content: str) -> None:
    """Make the folder *task_dir* took over from a cancelled ticket the new ticket's.

    artifacts/ is cleared so the incoming agent starts from a clean slate (a
    link in it is removed, never followed; an entry that cannot be removed is
    one warning); logs/ is left untouched — the prior-life log evidence moves with the
    folder rename and is preserved for audit purposes. Then README.md and
    status.md are overwritten with current-generation content, status.md
    last: what lands on disk is identical to what a fresh folder creation
    would produce for the same task dict.
    """
    artifacts_dir = task_dir / "artifacts"
    if artifacts_dir.is_dir():
        _clear_directory_contents(artifacts_dir)
    else:
        artifacts_dir.mkdir()
    _write_contract_file(task_dir / "README.md", readme_content)
    _write_contract_file(task_dir / "status.md", status_content)


def apply_rename_map_globally(tasks_root: Path, rename_map: dict, known_old_ids: set = None) -> None:
    """Apply a full rename map to prerequisite references across ALL task folders.

    For each task folder in *tasks_root*, rewrites ## Prerequisites, ## Blocked By
    Task, and ## Depends On sections in both README.md and status.md:

    - OLD task IDs (keys in rename_map) are replaced with NEW task IDs (values).
    - Duplicate entries that result from two old IDs mapping to the same new ID
      are collapsed to a single entry.

    When *known_old_ids* is provided, any ID in that set that is NOT in
    rename_map.keys() is treated as a dropped task reference and removed from
    prerequisite sections (with a log line).

    This function is called once after all individual folder operations complete,
    so it sees the full rename map and can apply it atomically across all folders.

    Parameters
    ----------
    tasks_root:
        Directory containing all task folders.
    rename_map:
        Mapping of old task IDs to new task IDs ({old: new}).
    known_old_ids:
        Optional set of all task IDs from the cancelled plan (including dropped
        ones).  When provided, IDs in this set that have no rename entry are
        removed from prerequisite sections.
    """
    if not rename_map:
        return
    if not tasks_root.is_dir():
        return

    for task_dir in tasks_root.iterdir():
        if not task_dir.is_dir():
            continue
        for fname in ("README.md", "status.md"):
            fpath = task_dir / fname
            if not fpath.is_file():
                continue
            try:
                original = fpath.read_text(encoding="utf-8")
                rewritten = _apply_rename_map_to_prerequisites(original, rename_map, known_old_ids=known_old_ids)
                if rewritten != original:
                    _write_contract_file(fpath, rewritten)
                    print(
                        f"[pm-materialize] INFO: updated cross-task references in " f"{task_dir.name}/{fname}",
                        file=sys.stderr,
                    )
            except OSError as exc:
                print(
                    f"[pm-materialize] WARNING: could not rewrite {fpath}: {exc}",
                    file=sys.stderr,
                )


def validate_team_root(team_root_path):
    """Validate that team_root is not inside a task directory.

    Checks path segments for task folder name patterns that indicate the path
    points inside an existing task folder.  Matches the current format:

    - ROLE-YYYYMMDD-NNN-slug  (e.g. CODER-20260518-001-x)

    Returns True if valid, False if it appears to be inside a task directory.
    """
    parts = Path(team_root_path).resolve().parts
    # Current format: ROLE-YYYYMMDD-NNN- (NNN: the task-ID sequence field)
    _task_dir_pattern = re.compile(rf"^[A-Z]+-\d{{8}}-{TASK_SEQUENCE_FIELD}-")
    for part in parts:
        if _task_dir_pattern.match(part):
            return False
    return True


def resolve_test_runner_config(team_root):
    """The plan's project's runner commands, as a ``RunnerConfig``.

    Reads ``[testing] targeted_test_command`` and ``[testing]
    pre_merge_command`` from the project config under *team_root*
    (``project.cfg``, else a legacy ``PROJECT.cfg``) by the
    ``_pp_read_cfg_key`` rules, the same answer ``pp_targeted_test_command``
    and ``pp_pre_merge_command`` in team/scripts/lib/project_paths.sh give
    for the same file. A missing file, section or key, or a blank value,
    reads as empty: that criterion is not added. Nothing falls back to
    kanban.cfg or to another project's commands.
    """
    cfg_file = _project_cfg.project_cfg_file(Path(team_root))
    if cfg_file is None:
        return RunnerConfig()
    return RunnerConfig(
        targeted_command=_project_cfg.read_cfg_key(cfg_file, "testing", "targeted_test_command").strip(),
        pre_merge_command=_project_cfg.read_cfg_key(cfg_file, "testing", "pre_merge_command").strip(),
    )


def apply_targeted_test_policy(task, task_id, role, acceptance_criteria, constraints, notes, runner_config=None):
    """Apply the targeted-test acceptance policy to one ticket being emitted.

    Returns ``(acceptance_criteria, constraints, notes)`` to render.
    *runner_config* is the project's ``RunnerConfig``
    (``resolve_test_runner_config``); ``None`` means none configured. CODER
    and WRITER tickets have every criterion or constraint that asks for a
    full run of a configured runner rewritten to the project's targeted run
    (a constraint to the targeted-test constraint; a prohibition or a
    sentence about the runner's file is left as written), carry the
    targeted-test constraint, and end their acceptance criteria with the project's
    pre-merge criterion — each only when the project configures the command
    it comes from (see lib/acceptance_policy.py). Each rewrite is narrated
    on stderr and recorded in the returned notes; placing the pre-merge
    criterion is not a rewrite and is neither narrated nor noted.

    Materializer-injected tickets (``_synthetic``: CM bookends, TESTER verify,
    the feature-workflow branch setup, document-pipeline steps) are returned
    unchanged, as are TESTER, CM and HUMAN tickets, so their READMEs render
    byte-identically to output without the policy.
    """
    if task.get("_synthetic"):
        return acceptance_criteria, constraints, notes

    result = apply_acceptance_policy(
        role,
        acceptance_criteria,
        constraints,
        runner_config=runner_config,
    )
    for rw in result.rewrites:
        action = "dropped a duplicate full-runner" if rw.merged else "rewrote full-runner"
        print(
            f"[pm-materialize] acceptance-policy: {task_id}: {action} {rw.field} "
            f"to the targeted run: {rw.original!r}",
            file=sys.stderr,
        )

    policy_notes = format_policy_notes(result)
    if policy_notes:
        existing = (notes or "").strip()
        if existing and existing.lower() != "none":
            notes = f"{existing}\n\n{policy_notes}"
        else:
            notes = policy_notes

    return result.acceptance_criteria, result.constraints, notes


#: Name prefix of the scratch file ``_write_contract_file`` renames into place.
_CONTRACT_TMP_PREFIX = ".pm_materialize_tmp_"


def _write_contract_file(path: Path, content: str) -> None:
    """Replace *path* with *content* in one step, so the file is either absent or whole.

    Written through ``atomic_write``: an existing file keeps its mode, and a
    new one gets the mode a plain write gives it (0644 under umask 022)
    rather than the scratch file's 0600.
    """
    path = Path(path)
    is_new = not path.exists()
    _atomic_write(path, content, prefix=_CONTRACT_TMP_PREFIX, preserve_mode=True)
    if is_new:
        os.chmod(path, _plain_write_mode())


def _takeover_unfinished(task_dir: Path) -> bool:
    """Whether *task_dir*'s status.md still names the cancelled ticket the folder was renamed from.

    That is a task ID under ``## Task`` with the folder's role and slug and
    another date or sequence: ``recycle_cancelled_folder`` writes status.md
    last, so a run stopped part way leaves the old ID there. Any other text
    under ``## Task`` (a worked ticket may hold free text there) is not a
    takeover.
    """
    try:
        text = (task_dir / "status.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    named = _first_value_line(_read_section(text, "Task") or "").strip()
    return (
        named != task_dir.name
        and _DATED_TASK_ID_RE.match(named) is not None
        and task_identity(named) == task_identity(task_dir.name)
    )


def _complete_task_folder(task_dir: Path, readme_content: str, status_content: str) -> list:
    """Write whatever of a task folder's layout is missing; return the file names written.

    An existing README.md or status.md is never touched: the task may have
    been worked since the folder was written. The one exception is a
    takeover of a cancelled ticket's folder that a stopped run left
    unfinished (``_takeover_unfinished``): it is finished as
    ``recycle_cancelled_folder`` would have, artifacts cleared and both
    files written. A scratch file a stopped write left behind is removed.
    """
    for sub in ("artifacts", "logs"):
        (task_dir / sub).mkdir(exist_ok=True)
    for leftover in task_dir.glob(f"{_CONTRACT_TMP_PREFIX}*"):
        leftover.unlink(missing_ok=True)
    if _takeover_unfinished(task_dir):
        _finish_takeover(task_dir, readme_content, status_content)
        return ["README.md", "status.md"]
    written = []
    for name, content in (("README.md", readme_content), ("status.md", status_content)):
        path = task_dir / name
        if not path.is_file():
            _write_contract_file(path, content)
            written.append(name)
    return written


def create_task_folder(
    task,
    team_root,
    dry_run=False,
    release_version="none",
    requirements_path="none",
    existing_role_slugs=None,
    workflow_type="release",
    tasks_root=None,
    recycle_map=None,
    wf_caps=None,
):
    """Create a single task folder with README.md and status.md.

    requirements_path: absolute path of the plan's requirements doc. When set
    (not 'none'), it is prepended to the task's ## Inputs section so every
    materialized task can trace context back to the source requirements.

    workflow_type: the decomposition mode / plugin name (e.g. 'release', 'feature',
    'document', or any registered plugin) to include in the generated README.md
    ## Workflow Type field.  Passed through verbatim; not validated here.

    tasks_root: explicit Path (or str) for the tasks directory. Task folders are
    created at tasks_root/task_id. Must be provided — passing None raises ValueError.
    No environment variable fallback is used; pass tasks_root explicitly.

    recycle_map: optional mutable dict {old_task_id: new_task_id} to accumulate
    rename decisions for cross-task reference rewriting.  When provided,
    any Option A recycle decision is recorded here.  Callers should pass
    apply_rename_map_globally(tasks_root, recycle_map) after all create_task_folder
    calls to propagate renames across prerequisite references.

    wf_caps: the workflow plugin's capabilities dict
    (``load_workflow_capabilities(workflow_type)``).  It decides how the
    README's ``## Working Directory`` and ``## Git Repo`` render:

      - git workflow (git_mode rw or ro): ``## Git Repo`` is
        ``render_git_repo_field(team_root)`` — the configured URL, or
        ``LOCAL_GIT_REPO``; and a task the wake runs in an isolated worktree
        (``is_worktree_dispatched``) gets ``WORKTREE_WORKING_DIRECTORY``.
      - ``None``, an empty dict, or git_mode none: both fields render the
        plan's own values, as before.

    Whatever wf_caps says, the prose fields (Goal, Required Output,
    Constraints, Acceptance Criteria, Notes) have bare ``rc/v...`` branches
    rewritten to the project's prefixed form (``prefix_bare_rc_branches``)
    and every line that begins with ``## `` indented by one space
    (``indent_plan_text_headings``), so plan text never stands for a field;
    ``## Source Branch`` is resolved by ``determine_source_branch`` alone.
    """
    # tasks_root is required — no environment variable fallback is used.
    if tasks_root is None:
        raise ValueError(
            "tasks_root must be explicitly provided (no env var fallback). " "Pass tasks_root=<path> explicitly."
        )
    task_id = task["task_id"]
    owner = task.get("owner", "CLAUDE")
    role = task.get("role", "CODER")
    assigned_agent = task.get("assigned_agent", "")
    title = task.get("title", "Untitled Task")
    goal = task.get("goal", "No goal specified.")
    inputs = list(task.get("inputs", []) or [])
    context_paths = task.get("context_paths", [])
    required_output = task.get("required_output", "See acceptance criteria.")
    constraints = task.get("constraints", [])
    acceptance_criteria = task.get("acceptance_criteria", [])
    notes = task.get("notes", "none")

    acceptance_criteria, constraints, notes = apply_targeted_test_policy(
        task,
        task_id,
        role,
        acceptance_criteria,
        constraints,
        notes,
        runner_config=resolve_test_runner_config(team_root),
    )

    # Prose names RC branches the way the repository does: a bare
    # "rc/vX.Y.Z" contradicts a prefixed ## Source Branch. A "## " line in
    # the prose is indented so it is never read as one of the ticket's fields.
    _branch_prefix = _resolve_branch_prefix(team_root)

    def _plan_prose(text):
        return indent_plan_text_headings(prefix_bare_rc_branches(text, _branch_prefix))

    goal = _plan_prose(goal)
    required_output = _plan_prose(required_output)
    constraints = [_plan_prose(c) for c in (constraints or [])]
    acceptance_criteria = [_plan_prose(c) for c in (acceptance_criteria or [])]
    notes = _plan_prose(notes)

    # Prepend requirements_path to inputs when provided, so every task knows
    # which requirements doc it derives from.
    if requirements_path and requirements_path.lower() != "none":
        if requirements_path not in inputs:
            inputs = [requirements_path] + inputs

    working_directory = normalize_workspace_value(task.get("working_directory"))
    git_repo = normalize_workspace_value(task.get("git_repo"))
    feature_branch = normalize_workspace_value(task.get("feature_branch"))
    worktree_dispatched = is_worktree_dispatched(task, wf_caps)

    # Defense in depth: if a worker task's working_directory resolves to the
    # live install (KANBAN_ROOT), this is a self-build with no dev tree
    # specified. Workers will edit the live install instead of git-tracked
    # source. Override to the dev tree path and warn.
    #
    # Skip this check for non-worker roles (PM, TESTER), for tasks with no
    # git_repo (which are file-workflow tasks that legitimately operate in the
    # task artifacts directory), and for worktree-dispatched tasks, whose
    # README names no path at all.
    if (
        not worktree_dispatched
        and role.upper() in ("CODER", "WRITER")
        and git_repo.lower() != "none"
        and working_directory.lower() not in ("none", "local-development-only", "")
    ):
        try:
            wd_resolved = str(Path(working_directory).resolve())
            kanban_resolved = str(Path(team_root).resolve())
            if wd_resolved == kanban_resolved:
                # Worker task pointing at the live install — corrupt by design.
                # Override to dev tree.
                dev_tree = _resolve_dev_tree_path(team_root)
                print(
                    f"[pm-materialize] DUPLICATE-TASK GUARD: task {task_id} "
                    f"working_directory '{working_directory}' resolves to the live "
                    f"install ({kanban_resolved}). Overriding to dev tree '{dev_tree}' "
                    f"to prevent agents editing the deployed copy.",
                    file=sys.stderr,
                )
                working_directory = dev_tree
        except (OSError, RuntimeError):
            # Path resolution failed — leave working_directory alone and let
            # the normal flow handle whatever the path is.
            pass

    model_override = validate_model_override(task.get("model_override"))
    # Only emit the Model Override section when there is a real, non-empty value.
    # Do not inject an empty/none Model Override field at all.
    if model_override and model_override.lower() != "none":
        model_override_section = f"## Model Override\n{model_override}\n"
    else:
        model_override_section = ""

    # Optional document-workflow fields: Artifact Name and Source Documents.
    # These are set by inject_document_workflow_tasks() on WRITER tasks in a
    # document pipeline when the plan declares them.  Non-document tasks
    # leave these fields absent (empty string → no section rendered).
    _artifact_name = (task.get("artifact_name") or "").strip()
    if _artifact_name:
        artifact_name_section = f"\n## Artifact Name\n{_artifact_name}\n"
    else:
        artifact_name_section = ""

    _source_doc_paths = task.get("source_document_paths") or []
    if _source_doc_paths:
        _sdp_formatted = format_list(list(_source_doc_paths))
        source_documents_section = f"\n## Source Documents\n{_sdp_formatted}\n"
    else:
        source_documents_section = ""

    # Determine source branch using RC-aware three-tier precedence:
    # (1) explicit task source_branch, (2) active RC from release-state.md, (3) main
    # For a plan wrapped in open-rc and release tickets, rc/<target_version>
    # always wins for work tasks, whatever the workflow is named.
    # The CM-open task is excluded from the override — it sources main because it creates the RC.
    #
    # Always exercise determine_source_branch for such a plan and for a git
    # workflow (git_mode rw or ro), with or without a remote URL: the wake
    # makes the worktree from the local repository.  Other workflows fall back
    # to normalize_workspace_value when git_repo is "none".
    _gets_rc = _plan_gets_cm_bookends(workflow_type, wf_caps)
    if _gets_rc or _workflow_uses_git(wf_caps) or git_repo.lower() != "none":
        source_branch = determine_source_branch(
            task,
            team_root,
            workflow_type="release" if _gets_rc else workflow_type,
            target_version=release_version,
        )
    else:
        source_branch = normalize_workspace_value(task.get("source_branch"))

    prereq_ids = task.get("prerequisite_ids", [])
    if prereq_ids:
        prereq_text = format_list(prereq_ids)
    else:
        prereq_text = "none"

    participant_map = {"CLAUDE": "Claude", "HUMAN": "Human"}
    participant = participant_map.get(owner, owner)

    # README text for the two workspace fields (the plan values above stay
    # untouched for everything else that reads them).
    if worktree_dispatched:
        working_directory = WORKTREE_WORKING_DIRECTORY
    git_repo_field = render_git_repo_field(team_root) if _workflow_uses_git(wf_caps) else git_repo

    readme_content = TASK_README_TEMPLATE.format(
        title=title,
        task_id=task_id,
        owner=participant,
        role=role,
        assigned_agent=assigned_agent if assigned_agent else "none",
        working_directory=working_directory,
        git_repo=git_repo_field,
        source_branch=source_branch,
        feature_branch=feature_branch,
        workflow_type=workflow_type if workflow_type else "release",
        model_override_section=model_override_section,
        goal=goal,
        inputs=format_list(inputs) if inputs else "See context paths.",
        context_paths=format_list(context_paths) if context_paths else "none",
        required_output=required_output,
        constraints=format_list(constraints) if constraints else "none",
        acceptance_criteria=format_checklist(acceptance_criteria),
        prerequisites=prereq_text,
        release_version=release_version if release_version else "none",
        notes=notes if notes else "none",
        artifact_name_section=artifact_name_section,
        source_documents_section=source_documents_section,
    )

    # Set initial state to WAITING when the task has prerequisites,
    # BACKLOG when it has none. This lets the wake script dispatch correctly
    # without requiring a separate normalization pass.
    initial_state = "WAITING" if prereq_ids else "BACKLOG"

    status_content = STATUS_TEMPLATE.format(
        task_id=task_id,
        participant=participant,
        role=role,
        initial_state=initial_state,
    )

    # tasks_root is required (ValueError raised above if None).
    _effective_tasks_root = Path(tasks_root)
    task_dir = _effective_tasks_root / task_id
    readme_path = task_dir / "README.md"
    status_path = task_dir / "status.md"
    artifacts_dir = task_dir / "artifacts"
    logs_dir = task_dir / "logs"

    if dry_run:
        if task_dir.is_dir():
            print(f"[dry-run] Skipping existing task folder: {task_dir}/")
        else:
            # (dry-run): check role+slug duplicate with collision state awareness
            task_slug_dr = task.get("slug", "")
            if (
                task_slug_dr
                and existing_role_slugs
                and check_role_slug_duplicate(role, task_slug_dr, existing_role_slugs)
            ):
                _dtr = Path(tasks_root)
                _cf = find_collision_folder(_dtr, role, task_slug_dr)
                _cs = get_task_state(_cf) if _cf else ""
                if _cf and _cs == "WONT-DO":
                    print(
                        f"[dry-run] Would recycle (rename) cancelled folder {_cf.name} -> {task_id} "
                        f"(Option A: state WONT-DO → BACKLOG)"
                    )
                elif _cf and _cs == "DONE":
                    # Terminal-state exemption: DONE prior task never blocks.
                    _cv = get_task_readme_release_version(_cf)
                    print(
                        f"[dry-run] Would create fresh folder {task_id} "
                        f"(Option C: terminal-state exemption — DONE collision {_cf.name} "
                        f"at version {_cv or 'unknown'}; prior folder left intact)"
                    )
                else:
                    # Option B: NON-terminal prior task blocks materialization.
                    print(
                        f"[dry-run] COLLISION BLOCK: ({role}, {task_slug_dr}) exists at "
                        f"{_cf.name if _cf else '(unknown)'} (state: {_cs or 'unknown'}). "
                        f"Option B: would block materialization. "
                        f"Resolution: wait for {_cf.name if _cf else '(unknown)'} to reach "
                        f"a terminal state (DONE or WONT-DO) before re-materializing."
                    )
            else:
                print(f"[dry-run] Would create: {task_dir}/")
                print(f"[dry-run]   README.md ({len(readme_content)} chars)")
                print(f"[dry-run]   status.md ({len(status_content)} chars) [initial_state={initial_state}]")
                print(f"[dry-run]   artifacts/")
                print(f"[dry-run]   logs/")
        return task_id

    # Idempotency guard: a folder already named for this task ID is adopted,
    # not rewritten.  Only a re-run of the same plan reaches here (the ID
    # carries this plan's date and sequence, or the one its journal recorded),
    # so a README or status.md an interrupted run never wrote is filled in and
    # nothing that exists is touched.
    if task_dir.is_dir():
        _completed = _complete_task_folder(task_dir, readme_content, status_content)
        _note = f" (wrote missing {', '.join(_completed)})" if _completed else ""
        print(f"[pm-materialize] Skipping existing task: {task_id}{_note}", file=sys.stderr)
        return task_id

    # Role+slug duplicate detection.
    # When a (role, slug) collision is detected, determine which path to take:
    #
    # Terminal-state exemption: prior tasks in a terminal state (DONE or WONT-DO)
    # never block new materialization.  Re-verification of the same target on a
    # label/testing-only workflow is a normal lifecycle — the same slug legitimately
    # appears across sequential runs.  Blocking on a completed prior task would make
    # label-semantics re-runs impossible without manual intervention.
    #
    # Option A (recycle): colliding folder is WONT-DO → rename + reset to BACKLOG.
    # Option C (skip):    colliding folder is in terminal state DONE → do NOT touch
    #                     the prior folder; create the new task in a fresh folder.
    # Option B (block):   colliding folder is NON-terminal (WORKING/WAITING/BACKLOG
    #                     or state unknown) → return None so the caller skips both
    #                     folder creation AND queue entry.
    #
    # Never silently skip: every collision must produce either consistent state
    # (Option A / Option C) or a clean caller-visible error (Option B / None return).
    # An empty slug names nothing, so it never collides with another task.
    task_slug = task.get("slug", "")
    if task_slug and existing_role_slugs and check_role_slug_duplicate(role, task_slug, existing_role_slugs):
        _effective_tasks_root_for_collision = Path(tasks_root)
        collision_folder = find_collision_folder(_effective_tasks_root_for_collision, role, task_slug)
        collision_state = get_task_state(collision_folder) if collision_folder else ""
        old_collision_id = collision_folder.name if collision_folder else "(unknown)"

        if collision_folder and collision_state == "WONT-DO":
            # Option A: recycle the cancelled folder.
            print(
                f"[pm-materialize] INFO: (role, slug) collision detected: "
                f"({role}, {task_slug}) — colliding folder {old_collision_id} is WONT-DO. "
                f"Option A: renaming to {task_id} and resetting state to BACKLOG.",
                file=sys.stderr,
            )
            try:
                recycle_cancelled_folder(
                    collision_folder,
                    task_id,
                    old_collision_id,
                    readme_content,
                    status_content,
                )
            except OSError as exc:
                print(
                    f"[pm-materialize] ERROR: Option A recycle failed for {old_collision_id} -> {task_id}: {exc}. "
                    f"Falling back to Option B (no writes).",
                    file=sys.stderr,
                )
                return None
            # Record the rename for cross-reference rewriting
            if recycle_map is not None:
                recycle_map[old_collision_id] = task_id
            # Update existing_role_slugs so subsequent tasks in the same run
            # don't collide with the newly-renamed folder.
            if existing_role_slugs is not None:
                existing_role_slugs.discard((role.upper(), task_slug))
                existing_role_slugs.add((role.upper(), task_slug))
            return task_id
        elif collision_folder and collision_state == "DONE":
            # Option C: terminal-state exemption — prior DONE task never blocks new work.
            # A completed task is finished; the same slug on a new run is a fresh unit of
            # work (different task ID, different date/seq).  This is normal on label/
            # testing-only workflows where the same verification target is re-run across
            # releases.  The prior DONE folder is left completely untouched.
            collision_version = get_task_readme_release_version(collision_folder)
            plan_version = (release_version or "").strip()
            print(
                f"[pm-materialize] INFO: (role, slug) collision detected: "
                f"({role}, {task_slug}) — colliding folder {old_collision_id} is DONE "
                f"(version {collision_version or 'unknown'}). "
                f"Terminal-state exemption: prior DONE folder left intact; "
                f"creating fresh folder for {task_id}.",
                file=sys.stderr,
            )
            # Remove the stale (role, slug) entry so the fresh folder can be
            # registered after creation below.
            if existing_role_slugs is not None:
                existing_role_slugs.discard((role.upper(), task_slug))
            # Fall through to the normal folder-creation path below.
        else:
            # Option B: colliding folder is NON-terminal (active or state unknown).
            # A task in WORKING, WAITING, or BACKLOG state is still in flight — creating
            # a duplicate would produce two concurrent tasks with the same identity.
            # Emit a structured error naming the blocking task and return None so the
            # caller skips both folder creation and queue entry.
            print(
                f"[pm-materialize] ERROR: (role, slug) collision — BLOCKING MATERIALIZATION: "
                f"({role}, {task_slug}) already exists at {old_collision_id} "
                f"(state: {collision_state or 'unknown'}). "
                f"New task ID would have been: {task_id}. "
                f"Resolution: wait for {old_collision_id} to reach a terminal state "
                f"(DONE or WONT-DO), or cancel it manually, before re-materializing.",
                file=sys.stderr,
            )
            return None

    task_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir.mkdir(exist_ok=True)
    logs_dir.mkdir(exist_ok=True)
    _write_contract_file(readme_path, readme_content)
    _write_contract_file(status_path, status_content)

    # Register newly created task in existing_role_slugs so subsequent tasks
    # in the same materialization run don't create the same (role, slug).
    if existing_role_slugs is not None:
        existing_role_slugs.add((role.upper(), task_slug))

    print(f"[pm-materialize] Created task: {task_id}", file=sys.stderr)
    return task_id


def validate_and_normalize_queue(queue_path, *, lock_held=False):
    """Re-read a queue file and rewrite any non-canonical marker lines in place.

    Canonical format is exactly:
        - [marker] TASK_ID

    where marker is one of: space, x, X, or any single character (the wake script
    uses '[ ]' for pending and '[x]' for done), and TASK_ID is the first token on
    the line (no trailing description, no missing leading dash).

    Non-canonical lines are those that:
      - Are missing the leading '- ' prefix (e.g. '[ ] TASK-123')
      - Have trailing text after the TASK_ID (e.g. '- [ ] TASK-123 — some desc')

    Any rewritten line produces a WARNING on stderr.  Lines that are blank or
    do not look like marker lines at all are passed through unchanged.

    The read and the rewrite are made holding the queue lock
    (``ops.write.queue_update``), so a marker another writer sets meanwhile
    is kept.

    Args:
        queue_path: pathlib.Path pointing to the queue file.
        lock_held:  The caller already holds the queue lock for *queue_path*
                    (:func:`update_backlog`); the lock is not re-entrant, so
                    it is not taken again.

    Returns:
        int: number of lines that were rewritten.
    """
    if not queue_path.is_file():
        return 0
    if lock_held:
        return _normalize_queue_lines(queue_path)
    with _queue_update(queue_path, holder=_QUEUE_LOCK_HOLDER, op="validate_and_normalize_queue"):
        return _normalize_queue_lines(queue_path)


def _normalize_queue_lines(queue_path):
    """The rewrite :func:`validate_and_normalize_queue` makes, holding the queue lock.

    Returns:
        int: number of lines that were rewritten; 0 when the file is absent.
    """
    if not queue_path.is_file():
        return 0

    # Pattern that captures the checkbox marker and the task ID from a line
    # that may or may not have a leading '- '.
    # Matches both canonical ('- [ ] TASK-ID') and non-canonical ('[ ] TASK-ID')
    # forms, with an optional trailing description after whitespace.
    _MARKER_RE = re.compile(
        r"^(?P<dash>-\s+)?"  # optional leading dash + whitespace
        r"\[(?P<marker>[^\]]*)\]"  # [marker] — captures anything inside brackets
        r"\s+"  # whitespace after marker
        r"(?P<task_id>\S+)"  # task ID — first non-whitespace token
        r"(?P<trail>.*)?$"  # optional trailing text
    )

    text = queue_path.read_text()
    lines = text.splitlines()
    rewritten = 0
    normalized = []

    for line in lines:
        m = _MARKER_RE.match(line)
        if m is None:
            # Not a marker line — pass through unchanged
            normalized.append(line)
            continue

        # The marker is kept as it is: [B] is the one the wake writes for a
        # BLOCKED task, and every other marker is the wake's to set.
        marker = m.group("marker")
        task_id = m.group("task_id")

        canonical = f"- [{marker}] {task_id}"

        if line != canonical:
            # Line deviates from canonical — rewrite and warn
            print(
                f"[pm-materialize] WARNING: non-canonical queue line rewritten in {queue_path.name}: "
                f"{line!r} -> {canonical!r}",
                file=sys.stderr,
            )
            normalized.append(canonical)
            rewritten += 1
        else:
            normalized.append(line)

    if rewritten:
        _commit_queue_text(queue_path, text, "\n".join(normalized) + "\n", "validate_and_normalize_queue")

    return rewritten


def queue_marker_for_task(task):
    """Return the correct queue marker character for a task.

    Tasks with non-empty prerequisite_ids are WAITING when first created;
    their queue marker must be 'W' so the wake script re-check pass can find
    and promote them once prereqs are satisfied.
    Tasks with no prerequisites start as BACKLOG and get the ' ' (space) marker.

    The materializer must NEVER write [B] markers. Only [W] and [ ] are valid.
    The BLOCKED state is a runtime state managed by the wake script, not an initial
    state assigned during materialization. Writing [B] here would cause the wake
    script's promotion pass to ignore those tasks, leaving them permanently stuck.

    Returns:
        'W'  — task has one or more prerequisites (initial state: WAITING)
        ' '  — task has no prerequisites (initial state: BACKLOG)
    """
    prereq_ids = task.get("prerequisite_ids") or []
    marker = "W" if prereq_ids else " "
    # Assertion guard: 'B' must never be returned from this function.
    assert marker != "B", (
        f"MARKER GUARD: queue_marker_for_task returned 'B' for task {task.get('task_id')!r} — "
        "materializer must only produce 'W' or ' ' markers"
    )
    return marker


def update_backlog(tasks, team_root, dry_run=False):
    """Append new tasks to per-agent queue files.

    Each task is routed to the queue file determined by get_queue_path():
        assigned_agent (if set) -> tasks/queues/<assigned_agent>_backlog.md
        role (fallback)         -> tasks/queues/<role_lower>_backlog.md

    Queue marker selection:
        Tasks with non-empty prerequisite_ids -> [W] (WAITING, needs re-check)
        Tasks with empty prerequisite_ids     -> [ ] (BACKLOG, ready to process)

    Tasks are grouped by their target queue so each file is written once.
    HUMAN-role gate tasks route to tasks/queues/human_backlog.md.

    Each queue's read, append and normalization pass are made holding one
    queue lock (``ops.write.queue_update``), so a marker another writer sets
    at the same moment is kept and no line is lost.
    """
    # Group (task_id, marker) pairs by their target queue path
    queue_map: dict = {}
    for task in tasks:
        queue_path = get_queue_path(task, team_root)
        marker = queue_marker_for_task(task)
        # Defensive guard — refuse to write [B] markers under any circumstance.
        # queue_marker_for_task() should never return 'B', but if something upstream
        # mutates the task dict between assignment and this point, catch it here.
        if marker == "B":
            print(
                f"[pm-materialize] BUG GUARD: refusing [B] marker for {task['task_id']}, using [W] instead",
                file=sys.stderr,
            )
            marker = "W"
        queue_map.setdefault(queue_path, []).append((task["task_id"], marker))

    for queue_path, task_entries in queue_map.items():
        if dry_run:
            # In dry-run mode, show which entries would be added (skipping already-present ones)
            existing_content = queue_path.read_text() if queue_path.is_file() else ""
            new_entries_list = [(tid, m) for tid, m in task_entries if tid not in existing_content]
            skipped = len(task_entries) - len(new_entries_list)
            if new_entries_list:
                new_entries = "\n".join(f"- [{m}] {tid}" for tid, m in new_entries_list)
                print(f"\n[dry-run] Would append to {queue_path}:")
                print(new_entries)
            if skipped:
                print(f"[dry-run] Skipping {skipped} already-present task ID(s) in {queue_path.name}")
            continue

        queue_path.parent.mkdir(parents=True, exist_ok=True)
        with _queue_update(queue_path, holder=_QUEUE_LOCK_HOLDER, op="update_backlog"):
            _append_backlog_entries(queue_path, task_entries)


def _append_backlog_entries(queue_path, task_entries):
    """Append the ``(task_id, marker)`` entries not yet in *queue_path*, then normalize it.

    The body of :func:`update_backlog` for one queue file; the caller holds
    the queue lock across the whole call.
    """
    existing = None
    if queue_path.is_file():
        existing = queue_path.read_text()

    # Idempotency guard: only append task IDs not already present in the queue.
    new_entries_list = [(tid, m) for tid, m in task_entries if tid not in (existing or "")]
    skipped = len(task_entries) - len(new_entries_list)
    if skipped:
        print(
            f"[pm-materialize] Skipping {skipped} already-present task ID(s) in {queue_path.name}",
            file=sys.stderr,
        )

    if not new_entries_list:
        return

    new_entries = "\n".join(f"- [{m}] {tid}" for tid, m in new_entries_list)
    separator = "\n" if existing and not existing.endswith("\n") else ""
    new_text = (existing or "") + separator + new_entries + "\n"
    _commit_queue_text(queue_path, existing, new_text, "update_backlog")

    print(f"[pm-materialize] Added {len(new_entries_list)} tasks to backlog: {queue_path}", file=sys.stderr)

    # Post-write validation pass — normalize any non-canonical marker lines.
    rewritten = validate_and_normalize_queue(queue_path, lock_held=True)
    if rewritten:
        print(
            f"[pm-materialize] Normalized {rewritten} non-canonical line(s) in {queue_path}",
            file=sys.stderr,
        )


def topological_order(tasks):
    """Order tasks so dependencies are respected.

    Tasks left over because of a cycle or a ``depends_on`` naming no task are
    appended in plan order after a narration line; ``validate_task_graph``
    then refuses the plan before any folder is written, so the leftovers are
    never materialized.
    """
    ordered = []
    remaining = list(tasks)
    resolved = set()

    max_iterations = len(remaining) * 2
    iteration = 0
    while remaining and iteration < max_iterations:
        iteration += 1
        for task in list(remaining):
            deps = {_sequence_key(d) for d in (task.get("depends_on", []) or [])}
            if deps.issubset(resolved):
                ordered.append(task)
                seq = task.get("sequence")
                if seq is not None:
                    resolved.add(_sequence_key(seq))
                remaining.remove(task)

    if remaining:
        print(f"[pm-materialize] WARNING: {len(remaining)} tasks have unresolvable dependencies:", file=sys.stderr)
        for t in remaining:
            print(
                f"  - seq={t.get('sequence')} slug={t.get('slug', '?')} depends_on={t.get('depends_on', [])}",
                file=sys.stderr,
            )
        ordered.extend(remaining)

    return ordered


def _dependency_cycles(tasks):
    """Return every dependency cycle among *tasks* as a list of task-ID lists.

    Edges are ``prerequisite_ids`` entries that name another task in *tasks*
    (an ID outside the batch is not part of this graph). Each strongly
    connected component with more than one member is a cycle; a task listing
    itself is reported by ``validate_task_graph`` as a self-reference instead.
    Members are listed in *tasks* order, cycles in order of their first member.
    """
    ids = [t.get("task_id") for t in tasks if t.get("task_id")]
    known = set(ids)
    edges = {
        t["task_id"]: [p for p in (t.get("prerequisite_ids") or []) if p in known and p != t["task_id"]]
        for t in tasks
        if t.get("task_id")
    }
    position = {tid: i for i, tid in enumerate(ids)}

    # Tarjan's algorithm, iterative so a long chain cannot hit the recursion limit.
    index_of, low, on_stack, stack, components = {}, {}, set(), [], []
    counter = 0
    for root in ids:
        if root in index_of:
            continue
        work = [(root, iter(edges[root]))]
        index_of[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index_of:
                    index_of[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(edges[child])))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index_of[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1:
                    components.append(sorted(component, key=position.get))
    components.sort(key=lambda c: position[c[0]])
    return components


def validate_task_graph(tasks, unresolved_depends_on=()):
    """Return one plain-language line per defect in the assembled task graph.

    Checked on the final task list, after dedupe and before any folder is
    written:

      - self-reference: a task whose ``prerequisite_ids`` lists its own ID —
        the prerequisite gate could never promote it;
      - cycle: tasks that wait on each other, so none of them can start;
      - unresolved ``depends_on``: an entry naming a sequence no task carries
        (``resolve_prerequisites`` returns these), which would let the task
        run before the work it meant to wait for.

    An empty list means the graph is sound.
    """
    problems = []
    for task in tasks:
        tid = task.get("task_id")
        if tid and tid in (task.get("prerequisite_ids") or []):
            problems.append(f"self-reference: {tid} lists itself as a prerequisite")
    for cycle in _dependency_cycles(tasks):
        problems.append("cycle: " + ", ".join(cycle) + " wait on each other, so none can start")
    for tid, dep in unresolved_depends_on:
        problems.append(
            f"unresolved depends_on: {tid} depends on sequence {dep!r}, " f"which no task in the plan carries"
        )
    return problems


def version_slug(version):
    """Return *version* as it appears in a task slug and folder name: ``v0.4.0`` -> ``0-4-0``.

    A leading ``v`` is dropped and the rest takes the task-ID shape: lower
    case, every run of characters outside ``a-z0-9`` one hyphen, no hyphen at
    either end (``Field_Check-1`` -> ``field-check-1``). The synthetic
    open-rc, verify and release tasks carry this form in both their ``slug``
    and their task ID, so the (role, slug) read back from a task folder name
    matches the slug the materializer built.
    """
    return _normalize_dedup_key(version.lstrip("v"))


def build_cm_task_ids(version, start_seq, date_str):
    """Build CM/HUMAN/TESTER task IDs for a given version and starting sequence.

    Returns a dict with keys: cm_open_id, tester_id, human_approve_id, cm_release_id.

    ID formats:
        CM-open:       CM-<date>-<seq>-open-rc-<version>
        TESTER:        TESTER-<date>-<seq+1>-verify-<version>
        HUMAN-APPROVE: HUMAN-APPROVE-<version>-<seq+2>   (HUMAN is not an agent)
        CM-release:    CM-<date>-<seq+3>-release-<version>
    """
    # Kebab-case version (v0.4.0 -> 0-4-0) so IDs match the canonical shape
    # ^(CLAUDE-)?[A-Z]+-[0-9]{8}-([0-9]{3}|[1-9][0-9]{3,5})-[a-z0-9-]+$ (the
    # sequence is three digits, or four to six past 999).
    ver_clean = version_slug(version)
    cm_open_id = f"CM-{date_str}-{start_seq:03d}-open-rc-{ver_clean}"
    tester_id = f"TESTER-{date_str}-{start_seq + 1:03d}-verify-{ver_clean}"
    human_approve_id = f"HUMAN-APPROVE-{version}-{start_seq + 2:03d}"
    cm_release_id = f"CM-{date_str}-{start_seq + 3:03d}-release-{ver_clean}"
    return {
        "cm_open_id": cm_open_id,
        "tester_id": tester_id,
        "human_approve_id": human_approve_id,
        "cm_release_id": cm_release_id,
    }


def inject_feature_workflow_tasks(
    tasks,
    source_branch,
    test_required,
    parent_branch,
    date_str,
    base_seq,
    owner,
    git_repo="none",
    git_remote=_DEFAULT_REMOTE_NAME,
    branch_prefix="",
):
    """Inject a CODER create-shared-branch ticket as ticket 1 for the shared-branch
    decomposition mode (workflow_type="feature").

    "feature" here is the NAME of the decomposition mode — it means a shared development
    branch is created first and all work tasks branch from it.  The word "feature" in this
    function name refers to that mode, not to "feature tasks" as a generic PM term for
    operator-submitted work tasks.

    Must be called AFTER assign_task_ids() so that work tasks already have their task_ids
    set.

    For the shared-branch decomposition mode there are no CM bookends and no release
    version.  The assembly is:
        test_required=True:  CODER(create-shared-branch) -> work tasks -> TESTER
        test_required=False: CODER(create-shared-branch) -> work tasks

    Mutates `tasks` in-place:
    - Prepends a CODER create-shared-branch task (no prereqs).
    - Adds the create-shared-branch task ID as a dependency for all work tasks.
    - Appends a TESTER task (prereqs = all work task IDs) when test_required=True.

    *git_remote* is the project's remote (``_resolve_git_remote_name``) and
    *branch_prefix* its branch prefix; the create-shared-branch ticket names
    both rather than ``origin`` and a bare ``main``.

    Returns the list of synthetic tasks added.
    """
    # Build the create-shared-branch task ID — new format: ROLE-DATE-NNN-slug (no owner prefix)
    create_branch_id = f"CODER-{date_str}-{base_seq:03d}-create-shared-branch"

    feature_task_ids = [t["task_id"] for t in tasks]

    # Strip leading 'v' is not relevant here, but keep source_branch as-is
    create_branch_task = {
        "task_id": create_branch_id,
        "owner": owner,
        "title": f"CODER: Create Shared Feature Branch — {source_branch}",
        "role": "CODER",
        "assigned_agent": "CODER",
        "working_directory": "none",
        "git_repo": git_repo if git_repo else "none",
        "source_branch": parent_branch if parent_branch else "main",
        "feature_branch": "none",
        "goal": (
            f"Create the shared feature branch '{source_branch}' from '{parent_branch}' "
            f"and push it to {git_remote}. All feature tasks in this workflow will branch from "
            f"and merge back into '{source_branch}'."
        ),
        "inputs": [],
        "context_paths": [],
        "required_output": (
            f"Branch '{source_branch}' exists on {git_remote} and is up to date with " f"'{parent_branch}'."
        ),
        "constraints": [
            f"Branch from '{parent_branch}', not from {branch_prefix}main.",
            f"Push '{source_branch}' to {git_remote} after creating it.",
            "Do not create any other branches. Do not modify any files.",
        ],
        "acceptance_criteria": [
            f"git ls-remote {git_remote} {source_branch} returns a commit SHA.",
            f"Branch '{source_branch}' is at the same commit as '{parent_branch}'.",
        ],
        "depends_on": [],
        "prerequisite_ids": [],
        "notes": (
            f"Automated feature-workflow setup task. "
            f"workflow_type=feature source_branch={source_branch} parent_branch={parent_branch}"
        ),
        "_synthetic": True,
        "_create_shared_branch": True,
    }

    # Build TESTER synthetic task for the shared-branch decomposition mode (if test_required)
    synthetic_added = [create_branch_task]
    tester_task = None
    if test_required:
        # New format: TESTER-DATE-NNN-slug (no owner prefix)
        tester_id = f"TESTER-{date_str}-{base_seq + 1:03d}-verify-feature"
        tester_task = {
            "task_id": tester_id,
            "owner": owner,
            "title": "Verify Feature Tasks",
            "role": "TESTER",
            "assigned_agent": "TESTER",
            "working_directory": "none",
            "git_repo": git_repo if git_repo else "none",
            "source_branch": "none",
            "feature_branch": "none",
            "goal": (
                "Verify the feature tasks for this workflow against their requirements document. "
                "Produce a verification report."
            ),
            "inputs": list(feature_task_ids),
            "context_paths": [],
            "required_output": _TESTER_PATH_C_REQUIRED_OUTPUT,
            "constraints": [
                "tester_operation: verify-feature",
            ],
            "acceptance_criteria": list(_TESTER_PATH_C_ACCEPTANCE_CRITERIA),
            "depends_on": [],
            "prerequisite_ids": list(feature_task_ids),
            "notes": ("Automated TESTER task for feature workflow. " + _TESTER_PATH_C_NOTES_SUFFIX),
            "_synthetic": True,
            "_tester": True,
        }
        synthetic_added.append(tester_task)

    # Add create-shared-branch task ID as dependency for all existing work tasks
    for task in tasks:
        prereq_ids = task.setdefault("prerequisite_ids", [])
        if create_branch_id not in prereq_ids:
            prereq_ids.insert(0, create_branch_id)

    # Prepend create-shared-branch, append TESTER if test_required
    tasks.insert(0, create_branch_task)
    if tester_task is not None:
        tasks.append(tester_task)

    return synthetic_added


def inject_cm_bookends(
    tasks,
    target_version,
    date_str,
    base_seq,
    owner,
    git_repo="none",
    human_approval_required="auto",
    test_required=True,
    git_remote=_DEFAULT_REMOTE_NAME,
):
    """Inject CM-open, optional TESTER, optional HUMAN-APPROVE, and CM-release tasks.

    Must be called AFTER assign_task_ids() so that work tasks already have
    their task_ids set. Pass date_str and base_seq from the assign_task_ids
    return value to avoid sequence number conflicts.

    base_seq should be start_seq + len(work_tasks) so CM seq numbers do not
    collide with the work task seq numbers assigned by assign_task_ids().

    human_approval_required controls whether a HUMAN-APPROVE gate is injected.
    main() passes the value requirement_settings.resolve_settings() combined from the
    requirements document and the plan:
        'required' — inject HUMAN-APPROVE between TESTER and CM-release.
        'auto'     — skip HUMAN-APPROVE; CM-release depends only on TESTER.
        missing    — treated as 'auto'.
        any other  — WARNING logged to stderr, treated as 'auto'.

    test_required controls whether a TESTER task is injected:
        True  (default) — inject TESTER between work tasks and CM-release.
        False           — skip TESTER; CM-release depends only on work tasks.

    git_remote is the project's remote (``_resolve_git_remote_name``), which
    the CM-release criterion names.

    Mutates `tasks` in-place:
    - Prepends a CM-open synthetic task (no prereqs).
    - Appends a TESTER synthetic task when test_required=True
      (prereqs = all work task IDs).
    - Appends a HUMAN-APPROVE synthetic task when human_approval_required='required'
      (prereqs = all work task IDs + TESTER ID if test_required).
    - Appends a CM-release synthetic task
      (prereqs = all work IDs [+ TESTER ID when test_required]
       [+ HUMAN-APPROVE ID when required]).
    - Adds CM-open task ID as a dependency for all original work tasks.

    Returns the list of synthetic tasks added (for informational use), or an
    empty list if target_version is falsy or 'none'.

    Dependency graph (required, test_required=True):
        CM-open (no prereqs)
          -> work tasks (depend on CM-open)
          -> TESTER (depends on all work tasks)
          -> HUMAN-APPROVE (depends on TESTER + all work tasks)
          -> CM-release (depends on TESTER + HUMAN-APPROVE + all work tasks)

    Dependency graph (auto, test_required=True):
        CM-open (no prereqs)
          -> work tasks (depend on CM-open)
          -> TESTER (depends on all work tasks)
          -> CM-release (depends on TESTER + all work tasks)

    Dependency graph (auto, test_required=False):
        CM-open (no prereqs)
          -> work tasks (depend on CM-open)
          -> CM-release (depends on all work tasks)
    """
    # The caller (main()) is responsible for converting target_version="none"
    # to a fallback label (e.g. "unversioned") before calling this function for
    # release workflows. If this guard fires it means the invariant enforcement in
    # main() has a bug — emit an error rather than silently returning empty.
    if not target_version or target_version.lower() == "none":
        print(
            "[pm-materialize] ERROR: inject_cm_bookends called with target_version='none'. "
            "The caller must supply a non-'none' version (or 'unversioned' as fallback). "
            "This is a materializer bug — bookend injection was not guarded correctly.",
            file=sys.stderr,
        )
        return []

    # Normalise and validate human_approval_required
    _valid_approval_values = {"required", "auto"}
    har = (human_approval_required or "auto").strip().lower()
    if har not in _valid_approval_values:
        print(
            f"[pm-materialize] WARNING: invalid human_approval_required value "
            f"'{human_approval_required}'; defaulting to 'auto'",
            file=sys.stderr,
        )
        har = "auto"
    inject_human_approve = har == "required"
    inject_tester = bool(test_required)

    ids = build_cm_task_ids(target_version, base_seq, date_str)
    cm_open_id = ids["cm_open_id"]
    tester_id = ids["tester_id"]
    human_approve_id = ids["human_approve_id"]
    cm_release_id = ids["cm_release_id"]

    # Collect all work task IDs (the operator-submitted tasks already in the list).
    # These are available because inject_cm_bookends is called AFTER assign_task_ids().
    feature_task_ids = [t["task_id"] for t in tasks]

    # Slug values for synthetic tasks — must be distinct so role+slug dedup
    # (Approach B) does not collapse CM-open and CM-release into one task, and
    # must carry the version the way the task ID does (build_cm_task_ids), so
    # the (role, slug) read back from the folder name matches the task's slug.
    ver_clean = version_slug(target_version)
    cm_open_slug = f"open-rc-{ver_clean}"
    tester_slug = f"verify-{ver_clean}"
    cm_release_slug = f"release-{ver_clean}"

    # Build CM-open synthetic task dict
    cm_open = {
        "task_id": cm_open_id,
        "slug": cm_open_slug,
        "owner": owner,
        "title": f"CM Open RC — {target_version}",
        "role": "CM",
        "assigned_agent": "CM",
        "working_directory": "none",
        "git_repo": git_repo if git_repo else "none",
        "source_branch": "none",
        "feature_branch": "none",
        "goal": f"Open the release candidate branch for {target_version}.",
        "inputs": [],
        "context_paths": [],
        "required_output": f"RC branch open for {target_version}.",
        "constraints": ["cm_operation: open-rc"],
        "acceptance_criteria": [f"RC branch for {target_version} is open and ready for feature merges."],
        "depends_on": [],
        "prerequisite_ids": [],
        "notes": f"Automated CM task. cm_operation=open-rc target_version={target_version}",
        "cm_operation": "open-rc",
        "target_version": target_version,
        "_synthetic": True,
    }

    # Build TESTER synthetic task dict (sits between features and HUMAN-APPROVE)
    # Only built when inject_tester=True (test_required=True).
    if inject_tester:
        tester_task = {
            "task_id": tester_id,
            "slug": tester_slug,
            "owner": owner,
            "title": f"Verify RC — {target_version}",
            "role": "TESTER",
            "assigned_agent": "TESTER",
            "working_directory": "none",
            "git_repo": git_repo if git_repo else "none",
            "source_branch": "none",
            "feature_branch": "none",
            "goal": f"Verify the release candidate {target_version} against its requirements document "
            f"and write the verification report; file any gaps or bugs found via Path C.",
            "inputs": list(feature_task_ids),
            "context_paths": [],
            "required_output": (
                f"artifacts/report.md with verification findings for {target_version}. "
                "Task DONE on clean pass. If gaps or bugs are found, file them via "
                "Path C as bugs (BUG-NNNN drafts deposited with scripts/intake.sh) and "
                "recommend SHIP-WITH-CONCERNS or SHIP-WITH-SERIOUS-CONCERNS in "
                "artifacts/report.md. BLOCKED is for infrastructure failure only "
                "(e.g. test runner unavailable, dev tree unreachable)."
            ),
            "constraints": [
                f"tester_operation: verify-rc",
                f"target_version: {target_version}",
            ],
            "acceptance_criteria": list(_TESTER_PATH_C_ACCEPTANCE_CRITERIA),
            "depends_on": [],
            "prerequisite_ids": list(feature_task_ids),
            "notes": (
                f"Automated TESTER task. Verifies RC {target_version} against its requirements doc. "
                + _TESTER_PATH_C_NOTES_SUFFIX
            ),
            "target_version": target_version,
            "_synthetic": True,
            "_tester": True,
        }
    else:
        tester_task = None

    # Build HUMAN-APPROVE task dict
    # Human gate prereqs: all work task IDs + TESTER (if injected)
    human_approve = {
        "task_id": human_approve_id,
        "owner": "HUMAN",
        "title": f"Human Approval Gate — {target_version}",
        "role": "HUMAN",
        "assigned_agent": "HUMAN",
        "working_directory": "none",
        "git_repo": "none",
        "source_branch": "none",
        "feature_branch": "none",
        "goal": f"Review all feature tasks and TESTER verification for release {target_version} and approve or reject proceeding to the CM-release step.",
        "inputs": feature_task_ids,
        "context_paths": [],
        "required_output": "Human approves with close.sh (State DONE) or rejects with wontdo.sh (State WONT-DO).",
        "constraints": ["Only a human should update this task."],
        "acceptance_criteria": [
            "Human has reviewed all feature tasks and the TESTER verification report.",
            "Human has approved with close.sh (State DONE) or rejected with wontdo.sh (State WONT-DO).",
        ],
        "depends_on": [],
        "prerequisite_ids": list(feature_task_ids) + ([tester_id] if inject_tester else []),
        "notes": (
            f"Human gate for release {target_version}. Approve with scripts/close.sh (State DONE); "
            "reject with scripts/wontdo.sh (State WONT-DO). Only DONE releases the CM-release task."
        ),
        "target_version": target_version,
        "_synthetic": True,
        "_human_approve": True,
        "_cm_open_id": cm_open_id,
        "_cm_release_id": cm_release_id,
    }

    # Build CM-release task dict.
    # CM-release prereqs depend on whether TESTER and HUMAN-APPROVE are injected:
    #   test_required=True, required:  all work tasks + TESTER + HUMAN-APPROVE
    #   test_required=True, auto:      all work tasks + TESTER
    #   test_required=False, auto:     all work tasks
    cm_release_prereqs = list(feature_task_ids)
    if inject_tester:
        cm_release_prereqs.append(tester_id)
    if inject_human_approve:
        cm_release_prereqs.append(human_approve_id)

    cm_release = {
        "task_id": cm_release_id,
        "slug": cm_release_slug,
        "owner": owner,
        "title": f"CM Release — {target_version}",
        "role": "CM",
        "assigned_agent": "CM",
        "working_directory": "none",
        "git_repo": git_repo if git_repo else "none",
        "source_branch": "none",
        "feature_branch": "none",
        "goal": f"Finalize and release {target_version}.",
        "inputs": [],
        "context_paths": [],
        "required_output": f"Release {target_version} published.",
        "constraints": ["cm_operation: release"],
        "acceptance_criteria": [
            f"Release {target_version} has been tagged on the prefixed main branch, and pushed to {git_remote} when the project's push_to_remote is true."
        ],
        "depends_on": [],
        "prerequisite_ids": cm_release_prereqs,
        "notes": f"Automated CM task. cm_operation=release target_version={target_version}",
        "cm_operation": "release",
        "target_version": target_version,
        "_synthetic": True,
    }

    # Add CM-open as a dependency for all existing work tasks
    for task in tasks:
        prereq_ids = task.setdefault("prerequisite_ids", [])
        if cm_open_id not in prereq_ids:
            prereq_ids.insert(0, cm_open_id)

    # Prepend CM-open, conditionally append TESTER, conditionally append HUMAN-APPROVE,
    # append CM-release
    tasks.insert(0, cm_open)
    synthetic_added = [cm_open]
    if inject_tester and tester_task is not None:
        tasks.append(tester_task)
        synthetic_added.append(tester_task)
    if inject_human_approve:
        tasks.append(human_approve)
        synthetic_added.append(human_approve)
    tasks.append(cm_release)
    synthetic_added.append(cm_release)

    return synthetic_added


def inject_document_workflow_tasks(tasks, sections, date_str, base_seq, owner, git_repo="none", target_version="none"):
    """Inject the document pipeline tasks around any PM-supplied tasks.

    Section strategy (operator-defined sections fallback):
    -------------------------------------------------------
    The plan JSON provides a 'sections' list at the top level. Each entry
    becomes one WRITER section-draft ticket, emitted at materialize time.
    Runtime-foreach (where section names are derived from the outline
    deliverable at run time) is deferred to a future iteration; this approach
    was chosen because it is self-contained and requires no wake-script changes.

    Pipeline order emitted:
        CM-open-doc         — cm_operation=open_doc, no prereqs
        WRITER-outline      — depends on CM-open-doc
        WRITER-section-draft-<N> (one per section) — each depends on WRITER-outline
        WRITER-integrate    — depends on all section-draft tickets
        WRITER-polish       — depends on WRITER-integrate
        TESTER-review       — depends on WRITER-polish
        CM-finalize         — cm_operation=finalize, depends on TESTER-review

    Any tasks supplied in `tasks` (PM-authored tasks) are appended after the
    outline step and before integrate, as additional WRITER steps; they are not
    normally present for the document workflow but are accepted for forward
    compatibility.

    Mutates `tasks` in-place (replaces contents with the full assembled pipeline).
    Returns the list of all synthetic tasks added.

    Parameters
    ----------
    tasks:
        The original PM-supplied tasks list. For a pure document workflow this
        is typically empty; the pipeline is fully synthetic.
    sections:
        List of section name strings from the plan-level 'sections' field.
        When empty, a single placeholder section 'section-1' is used.
    date_str:
        Date string in YYYYMMDD format from assign_task_ids().
    base_seq:
        Starting sequence number for synthetic task IDs (must not collide with
        work task IDs already assigned by assign_task_ids()).
    owner:
        Task owner prefix string, e.g. 'CLAUDE'.
    git_repo:
        Git repo URL or 'none'. Passed through but not used for branching —
        document workflows are file-based (no git branch lifecycle). Synthetic
        tasks in this function always set git_repo='none' so that no git-branch
        fields are emitted in their READMEs.
    target_version:
        Version label (e.g. 'v0.22.0') or 'none'. Included in task notes.
    """
    # Normalize sections: use a placeholder when empty.
    if not sections:
        sections = ["section-1"]

    # Document workflow is file-based (no git branch lifecycle). Override any
    # caller-supplied git_repo to "none" for all synthetic tasks so that no
    # git-branch fields are emitted and no branching is attempted.
    _ = git_repo  # consumed above in caller for context; unused in synthetics
    _task_git_repo = "none"

    seq = base_seq

    # --- CM open-doc --- (new format: ROLE-DATE-NNN-slug, no owner prefix)
    cm_open_doc_id = f"CM-{date_str}-{seq:03d}-open-doc"
    seq += 1
    cm_open_doc = {
        "task_id": cm_open_doc_id,
        "slug": "open-doc",
        "owner": owner,
        "title": "CM Open Doc",
        "role": "CM",
        "assigned_agent": "CM",
        "working_directory": "none",
        "git_repo": _task_git_repo,
        "source_branch": "none",
        "feature_branch": "none",
        "goal": "Open the document workspace and prepare it for WRITER tasks.",
        "inputs": [],
        "context_paths": [],
        "required_output": "Document workspace open and ready for WRITER tasks.",
        "constraints": ["cm_operation: open_doc"],
        "acceptance_criteria": ["Document workspace is initialized."],
        "depends_on": [],
        "prerequisite_ids": [],
        "notes": f"Automated CM task. cm_operation=open_doc target_version={target_version}",
        "cm_operation": "open_doc",
        "target_version": target_version,
        "_synthetic": True,
        "_doc_open": True,
    }

    # --- WRITER outline --- (new format: no owner prefix)
    outline_id = f"WRITER-{date_str}-{seq:03d}-outline"
    seq += 1
    outline_task = {
        "task_id": outline_id,
        "slug": "outline",
        "owner": owner,
        "title": "WRITER: Outline",
        "role": "WRITER",
        "assigned_agent": "WRITER",
        "working_directory": "none",
        "git_repo": _task_git_repo,
        "source_branch": "none",
        "feature_branch": "none",
        "goal": "Produce an outline (outline.md) for the document.",
        "inputs": [],
        "context_paths": [],
        "required_output": "outline.md",
        "constraints": [],
        "acceptance_criteria": ["outline.md exists with document structure."],
        "depends_on": [],
        "prerequisite_ids": [cm_open_doc_id],
        "notes": f"Automated WRITER outline task. target_version={target_version}",
        "target_version": target_version,
        "_synthetic": True,
        "_doc_outline": True,
    }

    # --- WRITER section-draft tasks (one per section) ---
    # Section strategy: operator-defined sections (plan-level 'sections' list).
    # Each section name from the plan becomes one WRITER ticket. This is the
    # operator-defined-sections path; sections are never derived from
    # outline.md at materialize time.
    section_draft_ids = []
    section_draft_tasks = []
    for section_name, slug_section in zip(sections, section_slugs(sections)):
        # New format: WRITER-DATE-NNN-slug (no owner prefix)
        section_id = f"WRITER-{date_str}-{seq:03d}-section-draft-{slug_section}"
        seq += 1
        section_task = {
            "task_id": section_id,
            "slug": f"section-draft-{slug_section}",
            "owner": owner,
            "title": f"WRITER: Section Draft — {section_name}",
            "role": "WRITER",
            "assigned_agent": "WRITER",
            "working_directory": "none",
            "git_repo": _task_git_repo,
            "source_branch": "none",
            "feature_branch": "none",
            "goal": f"Write a draft for the '{section_name}' section of the document.",
            "inputs": ["outline.md"],
            "context_paths": [],
            "required_output": f"section-{slug_section}.md",
            "constraints": [],
            "acceptance_criteria": [f"section-{slug_section}.md exists with written draft."],
            "depends_on": [],
            "prerequisite_ids": [outline_id],
            "notes": (
                f"Automated WRITER section-draft task for section '{section_name}'. " f"target_version={target_version}"
            ),
            "target_version": target_version,
            "_synthetic": True,
            "_doc_section_draft": True,
        }
        section_draft_ids.append(section_id)
        section_draft_tasks.append(section_task)

    # --- WRITER integrate --- (new format: no owner prefix)
    integrate_id = f"WRITER-{date_str}-{seq:03d}-integrate"
    seq += 1
    # Inputs: all section deliverables
    section_deliverables = [f"section-{slug}.md" for slug in section_slugs(sections)]
    integrate_task = {
        "task_id": integrate_id,
        "slug": "integrate",
        "owner": owner,
        "title": "WRITER: Integrate Sections",
        "role": "WRITER",
        "assigned_agent": "WRITER",
        "working_directory": "none",
        "git_repo": _task_git_repo,
        "source_branch": "none",
        "feature_branch": "none",
        "goal": "Integrate all section drafts and the outline into a single coherent document (integrated.md).",
        "inputs": ["outline.md"] + section_deliverables,
        "context_paths": [],
        "required_output": "integrated.md",
        "constraints": [],
        "acceptance_criteria": ["integrated.md exists combining all sections."],
        "depends_on": [],
        "prerequisite_ids": list(section_draft_ids),
        "notes": f"Automated WRITER integrate task. target_version={target_version}",
        "target_version": target_version,
        "_synthetic": True,
        "_doc_integrate": True,
    }

    # --- WRITER polish --- (new format: no owner prefix)
    polish_id = f"WRITER-{date_str}-{seq:03d}-polish"
    seq += 1
    polish_task = {
        "task_id": polish_id,
        "slug": "polish",
        "owner": owner,
        "title": "WRITER: Polish",
        "role": "WRITER",
        "assigned_agent": "WRITER",
        "working_directory": "none",
        "git_repo": _task_git_repo,
        "source_branch": "none",
        "feature_branch": "none",
        "goal": "Polish the integrated document into final form (polished.md).",
        "inputs": ["integrated.md"],
        "context_paths": [],
        "required_output": "polished.md",
        "constraints": [],
        "acceptance_criteria": ["polished.md exists with final polished content."],
        "depends_on": [],
        "prerequisite_ids": [integrate_id],
        "notes": f"Automated WRITER polish task. target_version={target_version}",
        "target_version": target_version,
        "_synthetic": True,
        "_doc_polish": True,
    }

    # --- TESTER review --- (new format: no owner prefix)
    review_id = f"TESTER-{date_str}-{seq:03d}-review"
    seq += 1
    review_task = {
        "task_id": review_id,
        "slug": "review",
        "owner": owner,
        "title": "TESTER: Review",
        "role": "TESTER",
        "assigned_agent": "TESTER",
        "working_directory": "none",
        "git_repo": _task_git_repo,
        "source_branch": "none",
        "feature_branch": "none",
        "goal": "Review polished.md against the original brief and produce a review report.",
        "inputs": ["polished.md"],
        "context_paths": [],
        "required_output": "review-report.md",
        "constraints": ["autonomous_criterion: required"],
        "acceptance_criteria": list(_TESTER_DOC_REVIEW_PATH_C_ACCEPTANCE_CRITERIA),
        "depends_on": [],
        "prerequisite_ids": [polish_id],
        "notes": (f"Automated TESTER review task for document workflow. " f"target_version={target_version}"),
        "target_version": target_version,
        "_synthetic": True,
        "_doc_review": True,
        "_tester": True,
    }

    # --- CM finalize --- (new format: no owner prefix)
    cm_finalize_id = f"CM-{date_str}-{seq:03d}-finalize"
    cm_finalize = {
        "task_id": cm_finalize_id,
        "slug": "finalize",
        "owner": owner,
        "title": "CM Finalize",
        "role": "CM",
        "assigned_agent": "CM",
        "working_directory": "none",
        "git_repo": _task_git_repo,
        "source_branch": "none",
        "feature_branch": "none",
        "goal": "Finalize the document and close the document workspace.",
        "inputs": ["polished.md", "review-report.md"],
        "context_paths": [],
        "required_output": "Document finalized and workspace closed.",
        "constraints": ["cm_operation: finalize"],
        "acceptance_criteria": ["Document workspace is finalized and closed."],
        "depends_on": [],
        "prerequisite_ids": [review_id],
        "notes": f"Automated CM task. cm_operation=finalize target_version={target_version}",
        "cm_operation": "finalize",
        "target_version": target_version,
        "_synthetic": True,
        "_doc_finalize": True,
    }

    # Add CM-open-doc as a dependency for all PM-supplied tasks (if any), and
    # add them before the integrate step.
    for task in tasks:
        prereq_ids = task.setdefault("prerequisite_ids", [])
        if cm_open_doc_id not in prereq_ids:
            prereq_ids.insert(0, cm_open_doc_id)
        # Also depend on outline so PM tasks don't run before the structure is set.
        if outline_id not in prereq_ids:
            prereq_ids.append(outline_id)
        # Their deliverables feed into integrate.
        if task["task_id"] not in integrate_task["prerequisite_ids"]:
            integrate_task["prerequisite_ids"].append(task["task_id"])

    # Assemble all synthetic tasks in pipeline order.
    all_synthetic = (
        [cm_open_doc, outline_task]
        + section_draft_tasks
        + list(tasks)  # PM-supplied tasks (typically empty)
        + [integrate_task, polish_task, review_task, cm_finalize]
    )

    # Replace tasks list content with the fully assembled pipeline so the
    # caller's ordered_tasks assembly has the right sequence.
    tasks.clear()
    tasks.extend(all_synthetic)

    return all_synthetic


def refuse_unusable_workflow_type(workflow_type: str, plan_path: Path, requirements_path: str, team_root: str) -> None:
    """Refuse the plan dual-channel and exit 1 unless *workflow_type* names an installed, ready workflow.

    The check is ``create-project.sh``'s (:func:`pgai_agent_kanban.ops.projects._check_workflow`):
    an unknown type, a ``status = scaffold`` type and a broken one are each
    refused with their own message, which names the type (and, for an
    unknown one, the ready types). The workflows are looked up under the
    kanban root's ``workflows/``, else beside this script's own tree. Called
    before anything is written, so the refusal leaves no task folder.
    """
    own_tree = Path(__file__).resolve().parent.parent
    try:
        kanban_root = str(_resolve_kanban_root())
    except RuntimeError:
        kanban_root = str(own_tree)
    try:
        _check_workflow(kanban_root, str(own_tree / "scripts"), workflow_type)
        return
    except _ProjectRefusal as refusal:
        reason = str(refusal).removeprefix("ERROR: ")
    print(f"[pm-materialize] ERROR: {reason}", file=sys.stderr)
    _plan_abs = plan_path.resolve()
    rerun = f"python3 {Path(__file__).resolve()} {_plan_abs} --team-root {team_root}"
    if requirements_path and requirements_path.lower() != "none":
        remedy = (
            f"Write an installed workflow type, for example release, under ## Workflow Type in "
            f"{requirements_path}, then re-run: {rerun} --requirements-path {requirements_path}"
        )
    else:
        remedy = f"Set workflow_type in {_plan_abs} to an installed type, for example release, then re-run: {rerun}"
    # BLOCK-WORTHY: every ticket of a plan whose workflow cannot be loaded is
    # refused at dispatch, after its release candidate is open, so nothing of
    # it could ever run; nothing has been written when this fires.
    _emit_error_contract(
        "materialize.workflow-type-unusable",
        f"pm_materialize refused {_plan_abs}: {reason}. No task folder was written.",
        remedy,
    )
    # CENSUS-ANCHOR: pm-materialize-10
    sys.exit(1)


def load_workflow_capabilities(workflow_type: str, kanban_root=None) -> dict:
    """Read the [capabilities] section of a workflow plugin's workflow.cfg manifest.

    Search order for the ``workflow.cfg`` file (first match wins — mirrors the
    search order used by ``workflow_loader._find_workflow_file`` for pipeline.yaml):

    1. ``$KANBAN_ROOT/workflows/<type>/workflow.cfg``
       Project-local flat override: the live install layout copies the plugin
       directories to ``$KANBAN_ROOT/workflows/`` (no ``team/`` prefix).
    2. ``$KANBAN_ROOT/team/workflows/<type>/workflow.cfg``
       Canonical plugin-directory path for development checkouts and CI.

    Returns a dict with the following keys (all lowercase strings):

        git_mode          — "rw", "ro", or "none" (empty string when absent)
        finalize          — "tag", "publish", "report", or "" (empty when absent)
        agents            — comma-separated agent list string, e.g. "pm,tester"
        version_semantics — "semver", "label", or "" (empty when absent)

    When the plugin directory or manifest file is not found in either location,
    returns an empty dict so callers can distinguish "plugin present, field
    absent" from "plugin not found."  ``main`` never plans a type with no
    installed, ready workflow: :func:`refuse_unusable_workflow_type` refuses
    it before this is called, so an empty dict there means a manifest whose
    ``[capabilities]`` sets none of those keys.

    Parameters
    ----------
    workflow_type:
        The workflow type string, e.g. ``'release'``, ``'testing-only'``.
    kanban_root:
        Override for the kanban root directory.  Defaults to the
        ``PGAI_AGENT_KANBAN_ROOT_PATH`` env var; there is no fixed fallback
        root.  With neither, no manifest can be located: one line naming the
        unset variable goes to stderr and the empty dict is returned, the
        same answer as a root holding no such plugin.

    Returns
    -------
    dict
        Capabilities dict (keys: git_mode, finalize, agents, version_semantics).
        Empty dict when the manifest has no ``[capabilities]`` section or
        sets none of those keys there. Each key is read line by line
        (``ini.get_value``): a line that is not a setting is skipped with one
        notice on stderr, the first value of a key counts.
    """
    if kanban_root is None:
        try:
            kanban_root = _resolve_kanban_root()
        except RuntimeError as exc:
            print(
                f"[pm-materialize] WARNING: workflow capabilities for '{workflow_type}' not read: {exc}",
                file=sys.stderr,
            )
            return {}
    root = Path(kanban_root)
    # Search order mirrors workflow_loader._find_workflow_file:
    #   1. flat install layout:  $KANBAN_ROOT/workflows/<type>/workflow.cfg
    #   2. canonical dev layout: $KANBAN_ROOT/team/workflows/<type>/workflow.cfg
    _candidates = [
        root / "workflows" / workflow_type / "workflow.cfg",
        root / "team" / "workflows" / workflow_type / "workflow.cfg",
    ]
    cfg_path = next((p for p in _candidates if p.is_file()), None)
    if cfg_path is None:
        return {}

    # Each key is read line by line, as the bash scripts read the manifest:
    # a line that is not a setting is skipped, the first value of a key counts.
    caps = {
        key: _ini.get_value(cfg_path, "capabilities", key)
        for key in ("git_mode", "finalize", "agents", "version_semantics")
    }
    if not any(caps.values()):
        # No [capabilities] section, or none of its keys set: pre-schema.
        return {}
    return caps


def _workflow_requires_cm_bookends(caps: dict) -> bool:
    """Return True when a workflow's capabilities call for CM bookend injection.

    The predicate: the plugin declares ``git_mode = rw`` AND ``finalize``
    is one of the release-lifecycle values (``tag`` or ``publish``).
    Both conditions must hold; a read-only or no-git plugin never needs
    CM-open-rc / CM-release tasks.

    When *caps* is empty the function answers True. An unknown workflow
    type never reaches it: ``main`` refuses such a plan first
    (:func:`refuse_unusable_workflow_type`), so empty *caps* come from a
    manifest whose ``[capabilities]`` sets none of its keys.

    Parameters
    ----------
    caps:
        Capabilities dict from :func:`load_workflow_capabilities`.
        Empty dict means the capabilities are unknown — answered
        True (emit bookends).

    Returns
    -------
    bool
        True  — the workflow requires CM bookend tasks (open-rc + release).
        False — the workflow does not require CM bookend tasks.
    """
    if not caps:
        # Capabilities not readable — emit bookends.
        return True
    git_mode = caps.get("git_mode", "").strip().lower()
    finalize = caps.get("finalize", "").strip().lower()
    return git_mode == "rw" and finalize in {"tag", "publish"}


def _plan_gets_cm_bookends(workflow_type, caps) -> bool:
    """Return True when a plan of *workflow_type* is wrapped in open-rc and release tickets.

    ``release`` always is, whatever its manifest says; ``document`` and
    ``feature`` never are; any other type is when its capabilities call for
    the bookends (:func:`_workflow_requires_cm_bookends`); a type with no
    installed workflow is refused before this is asked
    (:func:`refuse_unusable_workflow_type`). Such a plan's work lands on the release
    candidate's branch, so its tickets get that branch whatever the type is named.
    """
    wt = (workflow_type or "").strip().lower()
    if wt == "release":
        return True
    if wt in ("document", "feature"):
        return False
    return _workflow_requires_cm_bookends(caps or {})


def _parse_manifest_roster(caps: dict) -> list:
    """Parse the agents roster from workflow capabilities into an uppercase list.

    The ``agents`` field in ``workflow.cfg [capabilities]`` is a
    comma-separated string of agent names (lowercase), e.g. ``pm,tester``.
    This function normalises each entry to uppercase and returns a list.

    When the ``agents`` field is absent or empty, returns an empty list.
    Callers that need to enforce a non-empty roster should handle the empty
    list explicitly.

    Parameters
    ----------
    caps:
        Capabilities dict from :func:`load_workflow_capabilities`.

    Returns
    -------
    list[str]
        Roster of agent names in uppercase, e.g. ``['PM', 'TESTER']``.
    """
    raw = caps.get("agents", "").strip()
    if not raw:
        return []
    return [a.strip().upper() for a in raw.split(",") if a.strip()]


def _check_plan_roster_against_manifest(tasks: list, manifest_roster: list, workflow_type: str) -> None:
    """Fail loudly when a plan task requests an agent outside the plugin roster.

    Iterates over the plan tasks and checks each task's ``role`` and
    ``assigned_agent`` (the field that decides the queue a ticket lands in)
    against the ``manifest_roster`` list.  When either names an agent outside
    the roster, prints an actionable error to stderr naming the field, the
    value and the full roster, and calls ``sys.exit(1)`` before anything is
    written.  An absent ``assigned_agent`` (``normalize_plan_task_fields``
    removes a blank, ``null`` or ``none`` one) is not checked.

    Synthetic tasks (``_synthetic=True``) are skipped — they are materializer-
    injected and not subject to PM's roster.

    When ``manifest_roster`` is empty (the manifest's capabilities could not
    be read), the check is skipped with a warning.  An unknown workflow type
    never gets here: ``main`` refuses it first
    (:func:`refuse_unusable_workflow_type`).

    Parameters
    ----------
    tasks:
        The list of plan task dicts (before ID assignment and bookend injection).
    manifest_roster:
        The uppercase agent roster from the plugin manifest, e.g.
        ``['PM', 'TESTER']``.  Empty list disables the check.
    workflow_type:
        The workflow type string, used in the error message for context.
    """
    if not manifest_roster:
        print(
            f"[pm-materialize] ROSTER GUARD: manifest roster for workflow_type "
            f"'{workflow_type}' is empty or unreadable — skipping roster check.",
            file=sys.stderr,
        )
        return

    roster_display = ", ".join(manifest_roster)
    for task in tasks:
        # Skip materializer-injected synthetic tasks.
        if task.get("_synthetic"):
            continue
        for field in ("role", "assigned_agent"):
            agent = str(task.get(field) or "").strip().upper()
            if agent and agent not in manifest_roster:
                print(
                    f"[pm-materialize] ERROR: ROSTER GUARD — plan requests {field} '{agent}' "
                    f"but workflow_type '{workflow_type}' plugin roster is: {roster_display}. "
                    f"Remove the out-of-roster task (slug={task.get('slug', '?')!r}) or "
                    f"switch to a workflow type whose roster includes '{agent}'.",
                    file=sys.stderr,
                )
                sys.exit(1)


def inject_simple_tester_task(
    tasks: list,
    date_str: str,
    base_seq: int,
    owner: str,
    git_repo: str = "none",
    target_version: str = "none",
    finalize_mode: str = "report",
) -> list:
    """Inject a standalone TESTER task for workflows without CM bookends.

    Used by non-CM workflow types (e.g. testing-only) where the workflow
    plugin declares ``finalize=report``.  The injected TESTER task carries
    the finalize responsibility: its goal and notes make explicit that the
    TESTER must write the report artifact at the finalize location.

    Must be called AFTER ``assign_task_ids()`` so that work tasks already
    have their ``task_id`` set.

    Mutates *tasks* in-place: appends the TESTER task at the end.

    Parameters
    ----------
    tasks:
        The list of plan task dicts (with task_ids already assigned).
    date_str:
        Date string in YYYYMMDD format (from ``assign_task_ids`` return).
    base_seq:
        Starting sequence number for the TESTER task ID.
    owner:
        Task owner string, e.g. ``'CLAUDE'``.
    git_repo:
        Git repo URL or ``'none'``.  Passed through to the task dict.
    target_version:
        Version label or semver string from the plan.  Used in task text.
    finalize_mode:
        Declared ``finalize`` capability of the plugin.  Controls the
        goal/notes language.  Defaults to ``'report'``.

    Returns
    -------
    list
        The list containing only the injected TESTER task (for logging).
    """
    work_task_ids = [t["task_id"] for t in tasks]
    tester_id = f"TESTER-{date_str}-{base_seq:03d}-verify-and-report"

    version_label = target_version if target_version and target_version.lower() != "none" else ""
    version_ctx = f" for {version_label}" if version_label else ""

    tester_task = {
        "task_id": tester_id,
        "slug": "verify-and-report",
        "owner": owner,
        "title": f"Verify and Report{' — ' + version_label if version_label else ''}",
        "role": "TESTER",
        "assigned_agent": "TESTER",
        "working_directory": "none",
        "git_repo": git_repo,
        "source_branch": "none",
        "feature_branch": "none",
        "goal": (
            f"Verify the work tasks{version_ctx} and produce the finalize artifact "
            f"(finalize={finalize_mode}). "
            "Write the test report to the finalize location declared by the workflow plugin. "
            "No git release lifecycle applies — this workflow finalizes by report, not by tag."
        ),
        "inputs": list(work_task_ids),
        "context_paths": [],
        "required_output": _TESTER_PATH_C_REQUIRED_OUTPUT,
        "constraints": [
            f"tester_operation: verify-and-report",
            f"finalize_mode: {finalize_mode}",
        ],
        "acceptance_criteria": list(_TESTER_PATH_C_ACCEPTANCE_CRITERIA),
        "depends_on": [],
        "prerequisite_ids": list(work_task_ids),
        "notes": (
            f"Standalone TESTER task for a non-CM workflow (finalize={finalize_mode}). "
            "Write the report artifact to the finalize location (projects/<project>/artifacts/). "
            "No CM release task follows — this task IS the final step in the pipeline. " + _TESTER_PATH_C_NOTES_SUFFIX
        ),
        "_synthetic": True,
        "_tester": True,
        "_finalize_report": True,
    }

    tasks.append(tester_task)
    return [tester_task]


def load_project_git_repo_url(team_root):
    """Return the git_repo_url from project.cfg [project] section, or '' if absent.

    Reads ``<team_root>/project.cfg`` via ``pgai_agent_kanban.lib.ini``.  Returns the
    stripped ``git_repo_url`` value when found, or an empty string when:

    - the file does not exist
    - the ``[project]`` section is missing
    - the ``git_repo_url`` key is missing or empty

    No exception is raised for any of the above conditions.  Callers should
    treat an empty return value as "no override" and leave PM-emitted values
    unchanged.

    Parameters
    ----------
    team_root:
        Absolute path to the project root directory (the directory that
        contains ``project.cfg`` alongside ``requirements/``, ``tasks/``, etc.).

    Returns
    -------
    str
        The ``git_repo_url`` value, stripped; empty string when absent.
    """
    return _ini.get_value(Path(team_root) / "project.cfg", "project", "git_repo_url")


def apply_git_repo_override(tasks, canonical_url, dry_run=False):
    """Override git_repo for every PM-emitted task in *tasks* with *canonical_url*.

    PM occasionally hallucinates or omits the git_repo_url when building the
    plan JSON.  This function replaces every task's ``git_repo`` field with the
    value read from ``project.cfg [project] git_repo_url`` so that the
    feature-branch and source-ref decisions that read ``git_repo`` are always
    made against the real repository, regardless of what PM emitted.  (In a
    git workflow the README's ## Git Repo text comes from
    ``render_git_repo_field``; outside one it is this field's value.)

    Rules:
    - Only fires when ``canonical_url`` is non-empty.
    - Processes only tasks that are NOT already marked as synthetic bookends
      or injected TESTER/HUMAN tasks (``_synthetic``, ``_tester``,
      ``_human_approve``, ``_create_shared_branch``).  In practice this
      function is called BEFORE bookend injection so all tasks in *tasks* at
      that point are PM-emitted work tasks.
    - Emits one stderr warning per overridden task when the original value
      differs from ``canonical_url``.
    - Does NOT override tasks whose ``git_repo`` already matches the
      canonical URL (no spurious warnings on clean plans).

    Parameters
    ----------
    tasks:
        The list of task dicts to process in-place.
    canonical_url:
        The authoritative git repo URL from ``project.cfg``.  Callers must
        pass a non-empty string; empty strings are a no-op by convention.
    dry_run:
        When True, emit the same warnings but do not modify task dicts.

    Returns
    -------
    int
        Number of tasks whose ``git_repo`` field was overridden (or would be
        overridden in dry-run mode).
    """
    if not canonical_url:
        return 0

    overridden = 0
    _SYNTHETIC_MARKERS = (
        "_synthetic",
        "_tester",
        "_human_approve",
        "_create_shared_branch",
        "_doc_open",
        "_doc_finalize",
        "_prose_open_doc",
        "_prose_finalize",
        "_doc_review",
    )
    for task in tasks:
        # Skip tasks that have synthetic-injection markers
        if any(task.get(m) for m in _SYNTHETIC_MARKERS):
            continue

        original = normalize_workspace_value(task.get("git_repo"))
        if original == canonical_url:
            continue  # already correct, no warning

        task_id = task.get("task_id") or task.get("slug") or "(unknown)"
        print(
            f"[pm-materialize] GIT-REPO-URL GUARD: task {task_id} "
            f"git_repo overridden: '{original}' -> '{canonical_url}' "
            f"(canonical value from project.cfg [project] git_repo_url)",
            file=sys.stderr,
        )
        if not dry_run:
            task["git_repo"] = canonical_url
            # Re-generate feature_branch when git_repo was previously 'none'
            # (PM declined to set a repo) but canonical is now real.
            if original.lower() == "none" and canonical_url.lower() != "none":
                tid = task.get("task_id")
                if tid:
                    task["feature_branch"] = f"feature/{tid}"
        overridden += 1

    return overridden


def evaluate_when_predicate(predicate, foreach_produced_items, workflow_agents, project_cfg_path=None):
    """Evaluate a when: predicate against runtime pipeline state.

    Parameters
    ----------
    predicate:
        The predicate name string from the step's ``when:`` field, e.g.
        ``'foreach_was_used'`` or ``'review_agent_configured'``.  When
        ``None`` or empty the function returns True (no gate — always run).
    foreach_produced_items:
        Bool — True when at least one foreach step earlier in the same
        pipeline generated one or more items (section-draft tickets).
        Used to evaluate ``foreach_was_used``.
    workflow_agents:
        Dict mapping agent purpose labels to role strings from the
        workflow YAML ``agents:`` block (e.g. ``{'primary': 'WRITER',
        'manage': 'CM'}``).  Not consulted for
        ``review_agent_configured``; accepted for callers that pass it.
    project_cfg_path:
        Optional path to the project's ``project.cfg`` file.  When
        provided, the ``review_agent_configured`` predicate reads the
        ``review_agent`` field from this file.  When absent (``None``),
        the predicate returns False (opt-in is off by default).

    Returns
    -------
    bool
        True  — the step should be materialized.
        False — the step should be skipped.

    Raises
    ------
    ValueError
        If *predicate* is a non-empty string that is not a recognised
        predicate name.  Callers should guard against this with
        ``VALID_WHEN_PREDICATES`` from workflow_loader before calling this
        function (the workflow loader validates at load time, so this should
        never fire in normal operation).
    """
    if not predicate:
        return True  # no when: gate — always run

    if predicate == "foreach_was_used":
        return bool(foreach_produced_items)

    if predicate == "review_agent_configured":
        # True when the project's project.cfg declares a non-empty 'review_agent'
        # field.  The workflow YAML agents block is not the authority for this
        # predicate — project.cfg is the single source of truth.
        return bool(_project_cfg.read_first_assignment(project_cfg_path, "review_agent").strip())

    raise ValueError(
        f"Unknown when predicate '{predicate}'. " f"Valid predicates: foreach_was_used, review_agent_configured"
    )


# ---------------------------------------------------------------------------
# D2 helpers: accumulated-input computation for document pipeline steps
# ---------------------------------------------------------------------------

# D2 chain: for each step, the list of prior deliverable step names whose
# outputs must be included in that step's ## Inputs so WRITER always has the
# full context (requirement + source + all work so far).
#
# Reading order (requirement + source injected by create_task_folder prepend):
#   outline      ← (no prior deliverables; requirement + source are injected by
#                   the create_task_folder prepend and source-paths mechanism)
#   draft        ← outline.md
#   section-draft ← outline.md
#   integrate    ← outline.md + all section-draft deliverables
#   polish       ← outline.md + draft.md  (short-form)
#                  outline.md + integrated.md  (long-form)
#
# The mapping below lists which step names' deliverables precede each step.
# Steps not in the map get no accumulated-deliverable injection (e.g. CM steps).
_D2_PRIOR_STEPS: dict = {
    "draft": ["outline"],
    "section-draft": ["outline"],
    "integrate": ["outline", "section-draft"],  # all section-draft files
    "polish": ["outline", "draft", "integrate"],  # draft XOR integrate depending on path
}


def _d2_accumulated_inputs(step_name: str, step_deliverables: dict) -> list:
    """Return the list of accumulated prior deliverable filenames for a step.

    Implements the D2 chain: each WRITER step receives the output files of all
    prior content steps so it has the full context of what has been produced.

    Parameters
    ----------
    step_name:
        Name of the current step (e.g. 'draft', 'polish', 'integrate').
    step_deliverables:
        Dict mapping step_name -> list[filename] collected as steps are
        processed.  Only steps processed BEFORE the current step will be
        present (the caller updates this dict AFTER calling this function).

    Returns
    -------
    list[str]
        Filenames to prepend to the step's base inputs, in dependency order.
        Empty list when no prior deliverables apply.
    """
    prior_step_names = _D2_PRIOR_STEPS.get(step_name, [])
    accumulated: list = []
    for prior in prior_step_names:
        files = step_deliverables.get(prior, [])
        for f in files:
            if f not in accumulated:
                accumulated.append(f)
    return accumulated


def _merge_inputs(new_items: list, existing: list) -> list:
    """Prepend new_items to existing, skipping items already present.

    Preserves order: new_items first (in their given order), then existing
    items that are not already in new_items.

    Parameters
    ----------
    new_items:
        Items to prepend (earlier in the inputs list = higher reading priority).
    existing:
        The step's existing input list (from YAML or default).

    Returns
    -------
    list[str]
        Merged list with no duplicates.
    """
    if not new_items:
        return list(existing)
    result = list(new_items)
    for item in existing:
        if item not in result:
            result.append(item)
    return result


def _resolve_step_input_templates(inputs: list, step_deliverables: dict) -> list:
    """Resolve YAML template strings in step inputs to actual filenames.

    The workflow YAML may contain template strings like
    ``"section-{section_name}.md"`` in a step's inputs list.  These cannot be
    rendered literally — instead, replace any input that contains
    ``{section_name}`` with the full set of section-draft deliverables already
    collected in *step_deliverables*.

    Any input that does not contain ``{section_name}`` is passed through unchanged.

    Parameters
    ----------
    inputs:
        Raw inputs list from the workflow YAML (``step.inputs``).
    step_deliverables:
        Dict mapping step_name -> list[filename] collected so far.

    Returns
    -------
    list[str]
        Resolved inputs with template strings replaced by actual filenames.
    """
    resolved: list = []
    for item in inputs:
        if "{section_name}" in item:
            # Replace with the actual section-draft deliverable filenames.
            section_files = step_deliverables.get("section-draft", [])
            for sf in section_files:
                if sf not in resolved:
                    resolved.append(sf)
        else:
            if item not in resolved:
                resolved.append(item)
    return resolved


def section_slugs(sections) -> list:
    """Return one slug per name in *sections*, telling differently named sections apart.

    A section's slug is its name lower-cased with every run of characters
    outside ``a-z0-9`` made one hyphen, cut to 25 characters, with no hyphen
    at either end (a cut that ends in one drops it, so the slug is compared
    with the earlier ones in the form the dedupe step reads). When that is
    empty, or an earlier section with a different name already has it, the
    section's position in the list (counted from 1) is appended after a
    hyphen, or used alone when the slug is empty, and appended again while
    the result is still taken. A name listed twice word for word gets the
    same slug both times, so the dedupe step still plans it as one task.
    """
    owners: dict = {}  # slug -> the section name that holds it
    by_name: dict = {}  # section name -> its slug
    slugs = []
    for position, name in enumerate(sections, start=1):
        if name in by_name:
            slugs.append(by_name[name])
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:25].strip("-")
        if not slug:
            slug = str(position)
        while slug in owners:
            slug = f"{slug}-{position}"
        owners[slug] = name
        by_name[name] = slug
        slugs.append(slug)
    return slugs


def inject_document_workflow_tasks(
    tasks,
    workflow_def,
    sections,
    date_str,
    base_seq,
    owner,
    git_repo="none",
    target_version="none",
    project_cfg_path=None,
    artifact_name="",
    resolved_source_paths=None,
    bundled_item_paths=None,
):
    """Inject the document pipeline tasks, evaluating when: predicates.

    This function drives the ``document`` workflow YAML pipeline through the
    materializer, emitting one ticket per step (or one per section for foreach
    steps), while skipping steps whose ``when:`` predicate evaluates to False.

    The two supported predicates are:
      - ``foreach_was_used``       — True when the plan's *sections* list is
                                     non-empty (i.e. the outline foreach step
                                     produced at least one item).
      - ``review_agent_configured`` — True when the project's ``project.cfg``
                                      declares a non-empty ``review_agent``
                                      field (read via *project_cfg_path*).

    Pipeline rules:
      - Steps without ``when:`` always run.
      - Steps with ``foreach: outline.sections`` that ARE NOT skipped generate
        one ticket per section name in *sections*.  When *sections* is empty
        they generate zero tickets, so ``foreach_was_used`` evaluates to False.
      - Steps with ``foreach: outline.sections`` that ARE skipped (because
        ``when: foreach_was_used`` is False and sections is empty) are omitted.
      - The ``draft`` step (short-form only, no foreach, no when) is skipped
        when ``foreach_was_used`` is True so the two paths are mutually
        exclusive.

    Short-form vs long-form:
      - Short-form (sections is empty/absent):  draft is included, section-draft
        and integrate are skipped, review is evaluated against project.cfg.
      - Long-form (sections is non-empty):       section-draft and integrate are
        included, draft is skipped, review is evaluated against project.cfg.

    Mutates *tasks* in-place (replaces contents with the fully assembled
    pipeline).  Returns the list of all synthetic tasks added.

    Parameters
    ----------
    tasks:
        PM-supplied tasks (typically empty for document workflows; accepted for
        forward compatibility).
    workflow_def:
        A ``WorkflowDefinition`` object loaded from the document plugin's
        ``pipeline.yaml`` (``team/workflows/document/pipeline.yaml``).
    sections:
        List of section name strings from the plan-level ``sections`` field.
        When empty or absent the short-form path is used.
    date_str:
        Date string in ``YYYYMMDD`` format from ``assign_task_ids()``.
    base_seq:
        Starting sequence number for synthetic task IDs.
    owner:
        Task owner prefix string, e.g. ``'CLAUDE'``.
    git_repo:
        Git repo URL or ``'none'``.  Document workflows are file-based; synthetic
        tasks always set ``git_repo='none'``.
    target_version:
        Version label (e.g. ``'v0.24.0'``) or ``'none'``.  Propagated to
        task notes.
    project_cfg_path:
        Optional path to the project's ``project.cfg`` file.  Passed through
        to ``evaluate_when_predicate`` for the ``review_agent_configured``
        predicate.  When ``None`` the review step is skipped (opt-in is off
        by default — a project must declare ``review_agent`` in project.cfg
        to enable the review step).
    artifact_name:
        Optional output artifact name slug (e.g. ``"whitepaper"``).  When
        non-empty it is stored on WRITER tasks so ``create_task_folder`` can
        render a ``## Artifact Name`` section in the task README.  Empty
        string is the default (no section rendered).
    resolved_source_paths:
        Optional list of absolute file path strings for pre-resolved source
        document artifacts.  When non-empty, the paths are added to the
        ``inputs`` of WRITER content-creation steps (outline, draft,
        section-draft) and stored on the task dict so ``create_task_folder``
        can render a ``## Source Documents`` section in the task README.
        ``None`` or empty list means no source documents (start-fresh path).
    bundled_item_paths:
        Optional list of the item files the requirement lists under
        ``## Bundled Items`` (the bugs or priority items a bundle carries).
        They head the ``inputs`` of every WRITER task the pipeline creates,
        so those tasks name, and so cover, each bundled item. ``None`` or an
        empty list adds nothing.
    """
    # Normalise sections: empty list → short-form path.
    if not sections:
        sections = []

    # Normalise optional document-workflow params.
    artifact_name = (artifact_name or "").strip()
    resolved_source_paths = list(resolved_source_paths or [])
    bundled_item_paths = list(bundled_item_paths or [])

    def _with_bundled_items(role: str, inputs: list) -> list:
        """*inputs* headed by the bundled item paths when *role* is WRITER."""
        if (role or "").strip().upper() != "WRITER":
            return inputs
        return _merge_inputs(bundled_item_paths, inputs)

    # Content-creation steps that receive source document paths as inputs.
    # These are the steps that WRITER reads to understand what to transform.
    _SOURCE_STEPS = {"outline", "draft", "section-draft", "integrate", "polish"}

    # foreach_was_used is True when sections is non-empty — i.e. the outline
    # step's foreach reference would produce at least one item.
    foreach_produced = len(sections) > 0

    # Document workflows are file-based (no git branch lifecycle).
    _task_git_repo = "none"

    seq = base_seq

    # Collect IDs of tasks from previous pipeline steps so we can wire prereqs.
    # Maps step name → list of task_ids emitted by that step (list because
    # foreach steps can emit multiple).
    step_ids: dict = {}  # step_name -> list[task_id]

    # Track the task_id of the most recently materialised non-bookend step
    # so each step can declare the previous step as its prerequisite.
    prev_task_ids: list = []  # IDs of the last step (or last foreach batch)

    # D2: track output file names for each step so later steps can include
    # accumulated prior deliverables in their ## Inputs (D2 chain).
    # Maps step_name → list of deliverable filenames produced by that step.
    step_deliverables: dict = {}  # step_name -> list[str]

    all_synthetic = []

    for step in workflow_def.pipeline:
        step_name = step.name

        # --- Evaluate when: predicate ---
        when_result = evaluate_when_predicate(
            step.when,
            foreach_produced_items=foreach_produced,
            workflow_agents=workflow_def.agents,
            project_cfg_path=project_cfg_path,
        )
        if not when_result:
            # Predicate is False — skip this step entirely.
            continue

        # --- Special mutual-exclusion rule for 'draft' vs long-form path ---
        # The 'draft' step is the short-form single-document draft.  It must
        # be skipped when section-draft / integrate are in play (i.e. when
        # foreach produced items), even though it has no explicit when: gate.
        if step_name == "draft" and foreach_produced:
            continue

        # --- foreach step → one ticket per section ---
        if step.foreach:
            if not sections:
                # foreach with empty sections — zero tickets; foreach_was_used
                # stays False (already computed before the loop).
                step_ids[step_name] = []
                prev_task_ids = []
                continue

            batch_ids = []
            batch_deliverables = []
            for section_name, slug_section in zip(sections, section_slugs(sections)):
                section_deliverable = f"section-{slug_section}.md"
                # New format: WRITER-DATE-NNN-slug (no owner prefix)
                task_id = f"WRITER-{date_str}-{seq:03d}-{step_name}-{slug_section}"
                seq += 1
                # Build inputs (D2 chain): section-draft receives the outline
                # as accumulated prior deliverable plus source docs.
                # Base: step.inputs from YAML, or ["outline.md"] as fallback so
                # WRITER always has the outline available.
                _base_inputs = list(step.inputs) if step.inputs else ["outline.md"]
                # D2: prepend accumulated prior deliverables (outline.md).
                _accumulated = _d2_accumulated_inputs(step_name, step_deliverables)
                _base_inputs = _merge_inputs(_accumulated, _base_inputs)
                if step_name in _SOURCE_STEPS and resolved_source_paths:
                    _section_inputs = resolved_source_paths + _base_inputs
                else:
                    _section_inputs = _base_inputs
                section_task = {
                    "task_id": task_id,
                    "slug": f"{step_name}-{slug_section}",
                    "owner": owner,
                    "title": f"WRITER: {step_name.replace('-', ' ').title()} — {section_name}",
                    "role": step.role,
                    "assigned_agent": step.role,
                    "working_directory": "none",
                    "git_repo": _task_git_repo,
                    "source_branch": "none",
                    "feature_branch": "none",
                    "goal": f"Write a draft for the '{section_name}' section.",
                    "inputs": _with_bundled_items(step.role, _section_inputs),
                    "context_paths": [],
                    "required_output": section_deliverable,
                    "constraints": [],
                    "acceptance_criteria": [f"{section_deliverable} exists with written draft."],
                    "depends_on": [],
                    "prerequisite_ids": list(prev_task_ids),
                    "notes": (
                        f"Document pipeline step '{step_name}' (foreach) for section "
                        f"'{section_name}'. target_version={target_version}"
                    ),
                    "target_version": target_version,
                    "_synthetic": True,
                    "_prose_step": step_name,
                    "_prose_section": section_name,
                }
                # Inject document-workflow fields when present.
                if artifact_name:
                    section_task["artifact_name"] = artifact_name
                if step_name in _SOURCE_STEPS and resolved_source_paths:
                    section_task["source_document_paths"] = resolved_source_paths
                all_synthetic.append(section_task)
                batch_ids.append(task_id)
                batch_deliverables.append(section_deliverable)

            step_ids[step_name] = batch_ids
            # D2: record all section-draft deliverables so integrate can list them.
            step_deliverables[step_name] = batch_deliverables
            prev_task_ids = list(batch_ids)
            continue

        # --- Normal (non-foreach) step ---
        # Determine role from workflow step definition.
        role = step.role
        assigned = step.role  # use role as the assigned_agent for document steps

        # Determine autonomous_criterion constraint if set.
        extra_constraints = []
        if step.autonomous_criterion:
            extra_constraints.append(f"autonomous_criterion: {step.autonomous_criterion}")

        # Handle special operations (open_doc, finalize).
        cm_operation = None
        step_marker = {}
        if step.operation == "open_doc":
            cm_operation = "open_doc"
            step_marker["_prose_open_doc"] = True
            step_marker["_doc_open"] = True  # alias used by doc-workflow tests
        elif step.operation == "finalize":
            cm_operation = "finalize"
            step_marker["_prose_finalize"] = True
            step_marker["_doc_finalize"] = True  # alias used by doc-workflow tests

        # CM bookend steps: add cm_operation to constraints so the rendered README
        # ## Constraints field carries a machine-readable operation marker.  This
        # matches the convention used by inject_document_workflow_tasks() and
        # inject_cm_bookends(), and lets the CM agent identify the task type
        # without relying on literal step names in ## Notes.
        if cm_operation:
            extra_constraints.append(f"cm_operation: {cm_operation}")

        # New format: ROLE-DATE-NNN-slug (no owner prefix)
        task_id = f"{role}-{date_str}-{seq:03d}-{step_name}"
        seq += 1

        # Build prereq list: all IDs from the previous step.
        prereq_ids = list(prev_task_ids)

        # Build inputs (D2 chain): prepend accumulated prior deliverables, then
        # resolve any template strings from the workflow YAML, then prepend
        # source document paths for WRITER content steps.
        _base_step_inputs = list(step.inputs) if step.inputs else []
        # D2: resolve template strings from YAML (e.g. "section-{section_name}.md")
        # into the actual section-draft deliverable filenames collected earlier.
        _base_step_inputs = _resolve_step_input_templates(_base_step_inputs, step_deliverables)
        # D2: prepend accumulated prior deliverables for WRITER content steps.
        _accumulated = _d2_accumulated_inputs(step_name, step_deliverables)
        _base_step_inputs = _merge_inputs(_accumulated, _base_step_inputs)
        if step_name in _SOURCE_STEPS and resolved_source_paths:
            _step_inputs = resolved_source_paths + _base_step_inputs
        else:
            _step_inputs = _base_step_inputs

        # D2: record this step's deliverable so later steps can include it
        # in their accumulated prior inputs.
        _step_deliverable = step.deliverable if step.deliverable else f"{step_name}.md"
        if step_name not in ("open-doc", "finalize") and not cm_operation:
            step_deliverables[step_name] = [_step_deliverable]

        task_dict = {
            "task_id": task_id,
            "slug": step_name,
            "owner": owner,
            "title": f"{role}: {step_name.replace('-', ' ').title()}",
            "role": role,
            "assigned_agent": assigned,
            "working_directory": "none",
            "git_repo": _task_git_repo,
            "source_branch": "none",
            "feature_branch": "none",
            "goal": f"Execute the '{step_name}' step of the document pipeline.",
            "inputs": _step_inputs if cm_operation else _with_bundled_items(role, _step_inputs),
            "context_paths": [],
            "required_output": step.deliverable if step.deliverable else f"{step_name}.md",
            "constraints": extra_constraints,
            "acceptance_criteria": [f"{step.deliverable if step.deliverable else step_name + '.md'} exists."],
            "depends_on": [],
            "prerequisite_ids": prereq_ids,
            "notes": (f"Document pipeline step '{step_name}'. target_version={target_version}"),
            "target_version": target_version,
            "_synthetic": True,
            "_prose_step": step_name,
        }
        if cm_operation:
            task_dict["cm_operation"] = cm_operation
        task_dict.update(step_marker)
        # Inject document-workflow fields when present (non-CM steps only).
        if artifact_name and not cm_operation:
            task_dict["artifact_name"] = artifact_name
        if step_name in _SOURCE_STEPS and resolved_source_paths:
            task_dict["source_document_paths"] = resolved_source_paths

        all_synthetic.append(task_dict)
        step_ids[step_name] = [task_id]
        prev_task_ids = [task_id]

    # Wire together integrate's prerequisites: all section-draft IDs.
    # The integrate step's prereq_ids were set to prev_task_ids at the time
    # integrate was added (which is the last batch of section-draft IDs).
    # That is already correct because we set prev_task_ids = batch_ids after
    # each foreach step. No additional wiring needed.

    # Add any PM-supplied tasks (typically none for document workflows) before integrate.
    # For now, the document pipeline is fully synthetic — PM tasks are not expected.
    _ = tasks  # accepted but not used; log if any arrive
    if tasks:
        print(
            f"[pm-materialize] WARNING: {len(tasks)} PM-supplied task(s) passed to "
            f"inject_document_workflow_tasks — these are not inserted into the pipeline "
            f"(document pipeline is fully synthetic).",
            file=sys.stderr,
        )

    # Replace tasks list content with the fully assembled pipeline.
    tasks.clear()
    tasks.extend(all_synthetic)

    return all_synthetic


def _gate_folder_is_for_plan(task_dir, task):
    """Whether the existing gate folder *task_dir* was written for *task*'s cut.

    A gate names the open task of its plan under ``## RC Open Task``; it is
    *task*'s when that is *task*'s ``_cm_open_id``. A gate written before
    gates named their open task (or a *task* with no open id) is *task*'s
    when its ``## Prerequisites`` list one of *task*'s prerequisite ids --
    those ids carry the plan's date and sequences, which no other cut shares.
    A gate retired by a cancel is no cut's: its RC is gone. A gate folder with
    no README is one a stopped run left part written; it belongs to no other
    cut, so it is *task*'s, and the re-run completes it.
    """
    if _gate_retired(task_dir):
        return False
    readme = Path(task_dir) / "README.md"
    if not readme.is_file():
        return True
    try:
        text = readme.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    recorded = _first_value_line(_read_section(text, _GATE_OPEN_TASK_SECTION) or "").strip()
    open_id = (task.get("_cm_open_id") or "").strip()
    if recorded and recorded.lower() != "none" and open_id:
        return recorded == open_id
    listed = set(re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", _read_section(text, "Prerequisites") or ""))
    return any(prereq in listed for prereq in task.get("prerequisite_ids") or [])


def claim_human_approve_id(task, tasks_root):
    """Return ``(gate id, folder exists)`` for *task*'s HUMAN-APPROVE gate under *tasks_root*.

    The natural id is the version and the open task's sequence plus two
    (``build_cm_task_ids``). A folder of that name written for another cut
    of the version -- one a cancel left behind -- is never reused: the next
    free sequence above it is taken instead, keeping the
    ``HUMAN-APPROVE-vX.Y.Z-NNN`` shape every reader matches. A folder
    written for *task*'s own cut is returned with ``True``, so a re-run
    reuses it. An id without the gate shape is returned unchanged.
    """
    task_id = task["task_id"]
    match = _GATE_ID_RE.match(task_id)
    if match is None:
        return task_id, (Path(tasks_root) / task_id).is_dir()
    stem = task_id[: match.start("seq")]
    seq = int(match.group("seq"))
    while True:
        candidate = f"{stem}{seq:03d}"
        folder = Path(tasks_root) / candidate
        if not folder.exists():
            return candidate, False
        if folder.is_dir() and _gate_folder_is_for_plan(folder, task):
            return candidate, True
        print(
            f"[pm-materialize] HUMAN-APPROVE task {candidate} belongs to another cut of "
            f"{task.get('target_version', 'this version')}; it is left as it is and not reused",
            file=sys.stderr,
        )
        seq += 1


def claim_human_approve_ids(tasks, tasks_root):
    """Give every HUMAN-APPROVE task in *tasks* the id :func:`claim_human_approve_id` claims.

    A gate whose natural id belongs to another cut takes a new id, and every
    task in *tasks* that lists the old id as a prerequisite (the CM-release
    task) is rewritten to name the new one. Runs before any folder is
    written; reads *tasks_root* only. Returns ``{old id: new id}``.
    """
    renames = {}
    for task in tasks:
        if not task.get("_human_approve"):
            continue
        old_id = task["task_id"]
        new_id, _exists = claim_human_approve_id(task, tasks_root)
        if new_id != old_id:
            task["task_id"] = new_id
            renames[old_id] = new_id
            print(f"[pm-materialize] HUMAN-APPROVE task for this cut: {new_id} (in place of {old_id})", file=sys.stderr)
    if renames:
        for task in tasks:
            prereqs = task.get("prerequisite_ids")
            if prereqs:
                task["prerequisite_ids"] = [renames.get(prereq, prereq) for prereq in prereqs]
    return renames


def create_human_approve_folder(task, team_root, dry_run=False, tasks_root=None):
    """Create the task folder for the HUMAN-APPROVE gate task with a custom README.

    The gate's id is the one :func:`claim_human_approve_id` claims (written
    back to ``task["task_id"]`` and returned): a folder another cut left
    under the natural id is never reused, and a folder this cut already
    wrote is skipped. The README names the cut's open task and the moment it
    was written, which ``pgai_agent_kanban.cm.approval_gate`` reads to count
    only the current cut's gate.

    tasks_root: explicit Path (or str) for the tasks directory. Task folders are
    created at tasks_root/task_id. Must be provided — passing None raises ValueError.
    No environment variable fallback is used; pass tasks_root explicitly.
    """
    # tasks_root is required — no environment variable fallback is used.
    if tasks_root is None:
        raise ValueError(
            "tasks_root must be explicitly provided (no env var fallback). " "Pass tasks_root=<path> explicitly."
        )
    task_id, this_cut_exists = claim_human_approve_id(task, tasks_root)
    task["task_id"] = task_id
    target_version = task.get("target_version", "unknown")
    cm_release_id = task.get("_cm_release_id", "unknown")
    feature_task_ids = task.get("inputs", [])
    prereq_ids = task.get("prerequisite_ids", [])

    feature_task_list = format_list(feature_task_ids)
    prerequisites = format_list(prereq_ids) if prereq_ids else "none"

    # The project is the directory tasks_root sits in (<root>/projects/<name>/tasks),
    # so the approve and reject commands the README prints name it as given.
    readme_content = HUMAN_APPROVE_README_TEMPLATE.format(
        task_id=task_id,
        project=Path(tasks_root).parent.name,
        version=target_version,
        feature_task_list=feature_task_list,
        prerequisites=prerequisites,
        cm_release_id=cm_release_id,
        open_task_id=task.get("_cm_open_id") or "none",
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )

    # HUMAN-APPROVE tasks have prerequisites (work tasks + TESTER); use WAITING.
    human_initial_state = "WAITING" if prereq_ids else "BACKLOG"
    status_content = STATUS_TEMPLATE.format(
        task_id=task_id,
        participant="Human",
        role="HUMAN",
        initial_state=human_initial_state,
    )

    # tasks_root is required (ValueError raised above if None).
    _effective_tasks_root = Path(tasks_root)
    task_dir = _effective_tasks_root / task_id
    artifacts_dir = task_dir / "artifacts"
    logs_dir = task_dir / "logs"

    if dry_run:
        if this_cut_exists:
            print(f"[dry-run] Skipping existing task folder: {task_dir}/")
        else:
            print(f"[dry-run] Would create: {task_dir}/")
            print(f"[dry-run]   README.md ({len(readme_content)} chars) [HUMAN-APPROVE gate]")
            print(f"[dry-run]   status.md ({len(status_content)} chars)")
            print(f"[dry-run]   artifacts/")
            print(f"[dry-run]   logs/")
        return task_id

    # Idempotency guard: a re-run of this cut skips the gate it already wrote,
    # filling in only a file an interrupted run never wrote.
    if this_cut_exists:
        _completed = _complete_task_folder(task_dir, readme_content, status_content)
        _note = f" (wrote missing {', '.join(_completed)})" if _completed else ""
        print(
            f"[pm-materialize] Skipping existing HUMAN-APPROVE task of this cut: {task_id}{_note}", file=sys.stderr
        )
        return task_id

    task_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir.mkdir(exist_ok=True)
    logs_dir.mkdir(exist_ok=True)
    _write_contract_file(task_dir / "README.md", readme_content)
    _write_contract_file(task_dir / "status.md", status_content)

    print(f"[pm-materialize] Created HUMAN-APPROVE task: {task_id}", file=sys.stderr)
    return task_id


# Files only the kanban's own source tree carries, relative to its root.
# A dev tree holding all of them is the kanban building itself.
KANBAN_SOURCE_TREE_MARKERS = (
    "install.sh",
    "team/SOP-core.md",
    "team/pm-agent/pm_materialize.py",
)


def is_kanban_source_tree(dev_tree_path) -> bool:
    """Return True when *dev_tree_path* is a checkout of the kanban's own source.

    Decided by the tree's contents (every path in
    ``KANBAN_SOURCE_TREE_MARKERS`` is a file in it), never by project name.
    """
    root = Path(dev_tree_path)
    return all((root / marker).is_file() for marker in KANBAN_SOURCE_TREE_MARKERS)


def default_workspace_label(dev_tree_path) -> str:
    """The narration label for a default workspace that is the project's dev tree.

    ``self-build`` only when the dev tree is the kanban's own source tree;
    every other project's git checkout is ``project dev tree``.
    """
    if is_kanban_source_tree(dev_tree_path):
        return "self-build"
    return "project dev tree"


def ensure_default_workspace(team_root, project_name, tasks):
    """If no tasks specify a working directory, create a default workspace and assign it.

    When the project's resolved dev tree is a git checkout, the default
    workspace is that dev tree, NOT a subdirectory of the live install, and
    the narration labels it with ``default_workspace_label``: ``self-build``
    for the kanban's own source tree, ``project dev tree`` for any other
    project. Otherwise, fall back to team_root/workspaces/projects/<project_name>.
    """
    needs_default = False
    for task in tasks:
        wd = normalize_workspace_value(task.get("working_directory"))
        if wd.lower() in ("none", ""):
            needs_default = True
            break

    if not needs_default:
        return

    # Prefer the project's dev tree when it is a git checkout.
    dev_tree = _resolve_dev_tree_path(team_root)
    dev_tree_path = Path(dev_tree)
    use_dev_tree = dev_tree_path.is_dir() and (dev_tree_path / ".git").exists()

    if use_dev_tree:
        default_workspace = dev_tree_path
        print(
            f"[pm-materialize] Default workspace " f"({default_workspace_label(dev_tree_path)}): {default_workspace}",
            file=sys.stderr,
        )
    else:
        # A project with no git dev tree gets a workspace under the project root.
        default_workspace = Path(team_root) / "workspaces" / "projects" / (project_name or "unnamed")
        default_workspace.mkdir(parents=True, exist_ok=True)
        print(f"[pm-materialize] Default workspace: {default_workspace}", file=sys.stderr)

    for task in tasks:
        wd = normalize_workspace_value(task.get("working_directory"))
        if wd.lower() in ("none", ""):
            task["working_directory"] = str(default_workspace)


# ---------------------------------------------------------------------------
# Intra-materialization dedupe guard
# ---------------------------------------------------------------------------
#
# A context-degraded or wobbling model can re-emit tasks it already produced
# within the SAME plan JSON (continuation after a near-cutoff, degraded
# instruction-following, tool-state amnesia).  The duplicates receive fresh
# sequential task IDs from assign_task_ids() and, without this guard, would
# be written as live sibling tasks alongside the originals — most visibly as
# a second TESTER-verify task or a second CM-open-rc/CM-release pair, since
# those are the tail of the standard emission order and the highest-frequency
# patterns in the prompt.
#
# This pass runs on the fully-assembled `ordered_tasks` list (synthetic
# bookends + work tasks, after topological ordering and prerequisite
# resolution) BEFORE any task folder is written.  It is scoped to a SINGLE
# materialization: it only compares tasks against each other within this one
# call, never against tasks on disk from a prior decompose (that remains
# Approach B's job via `existing_role_slugs` / `collect_existing_role_slugs`).


def _normalize_dedup_key(value: str) -> str:
    """Normalize a slug/title into a comparable dedupe key.

    Lowercases, then collapses any run of non-alphanumeric characters
    (whitespace, punctuation, mixed hyphen/underscore usage) into a single
    hyphen and strips leading/trailing hyphens. This makes trivial
    formatting differences — extra whitespace, underscores instead of
    hyphens, mixed case — collapse to the same key, so a near-duplicate
    slug/title is still recognized as a duplicate.

    Parameters
    ----------
    value:
        The raw slug or title string. ``None`` or empty produces ``""``.
    """
    if not value:
        return ""
    normalized = re.sub(r"[^a-z0-9]+", "-", str(value).strip().lower())
    return normalized.strip("-")


def _closer_purpose_key(task: dict, emit_cm_bookends: bool = True):
    """Return the chain-closer purpose bucket for *task*, or ``None``.

    The three release-lifecycle chain closers — TESTER-verify, CM open-rc,
    CM release — each have at most one legitimate instance per
    materialization, regardless of the slug the emitting task happens to
    carry. A task falls into a purpose bucket by role, plus (for CM tasks)
    ``cm_operation`` when present or a slug/title keyword match as a
    fallback.

    ``cm_operation`` is a materializer-internal field set only by the
    synthetic bookend injectors (`inject_cm_bookends`); it is not part of
    the documented plan-JSON task schema, so a model-emitted duplicate CM
    task will not carry it. The slug/title keyword fallback is what lets
    this guard catch that case: a CM-role task whose normalized slug/title
    contains both "open" and "rc" tokens is treated as an open-rc duplicate;
    one containing a "release" token is treated as a release duplicate.
    Other CM-role tasks (e.g. a document workflow's ``open_doc``/``finalize``
    steps) do not match either pattern and fall through to the generic
    worker-dedup path instead, so this purpose bucket does not produce false
    positives against non-release CM operations.

    The TESTER-verify bucket only applies to workflows shaped by CM
    release-lifecycle bookends (``emit_cm_bookends=True`` — release, and any
    custom plugin declaring ``git_mode=rw`` + ``finalize`` in
    ``{tag, publish}``). Those workflows have exactly one legitimate
    TESTER-verify closer, so any additional TESTER task — regardless of its
    slug — is presumptively a wobble-duplicate from the same context-degraded
    re-emission this guard targets. Workflows without
    CM bookends (testing-only, feature, document) do not have a single
    TESTER-closer concept: they may legitimately emit more than one
    distinct-purpose TESTER task in the same materialization (a plan
    work-ticket plus an injected ``verify-and-report`` companion, or several
    independent verification-phase tickets). For those workflows a TESTER
    task is not treated as a chain-closer purpose at all — it falls through
    to the generic ``_worker_dedup_key`` path below, so two TESTER tasks with
    genuinely distinct (slug-normalized) identity both survive while a
    same-slug re-emission still collapses.

    Parameters
    ----------
    task:
        A task dict from ``ordered_tasks``. Expected to already carry
        ``role`` and (for synthetic tasks) ``cm_operation``.
    emit_cm_bookends:
        Whether this materialization's workflow shape emits CM
        release-lifecycle bookends (see ``_workflow_requires_cm_bookends``).
        Defaults to ``True`` for backward compatibility with callers that
        do not carry workflow-shape context (e.g. isolated unit tests
        against a release-shaped fixture).

    Returns
    -------
    str or None
        One of ``"tester-verify"``, ``"cm-open-rc"``, ``"cm-release"``, or
        ``None`` when the task is not a recognized chain-closer purpose.
    """
    role = (task.get("role") or "").strip().upper()

    if role == "TESTER" and not task.get("_doc_review"):
        return "tester-verify" if emit_cm_bookends else None

    if role == "CM":
        cm_op = (task.get("cm_operation") or "").strip().lower()
        if cm_op == "open-rc":
            return "cm-open-rc"
        if cm_op == "release":
            return "cm-release"

        normalized = _normalize_dedup_key(task.get("slug") or task.get("title") or "")
        tokens = set(normalized.split("-")) if normalized else set()
        if "release" in tokens:
            return "cm-release"
        if "open" in tokens and "rc" in tokens:
            return "cm-open-rc"

    return None


def _worker_dedup_key(task: dict) -> tuple:
    """Return the (role, normalized-identity) dedupe key for a non-closer task.

    Identity is the task's normalized slug; when the slug is empty, the
    normalized title is used as a fallback so a duplicate with a missing
    slug but an identical title is still caught.

    Parameters
    ----------
    task:
        A task dict from ``ordered_tasks``.
    """
    role = (task.get("role") or "").strip().upper()
    identity = _normalize_dedup_key(task.get("slug") or "")
    if not identity:
        identity = _normalize_dedup_key(task.get("title") or "")
    return (role, identity)


def dedupe_materialization_tasks(tasks: list, emit_cm_bookends: bool = True) -> tuple:
    """Fail-closed dedupe pass: drop duplicate tasks before any folder is written.

    Groups *tasks* (the fully-assembled, ordered task list for THIS
    materialization only) by identity, using two identity schemes:

      1. Chain-closer purpose (see ``_closer_purpose_key``): at most one
         TESTER-verify, one CM open-rc, and one CM release task survive.
         Within a purpose group, the materializer-injected synthetic bookend
         (``_synthetic=True``) always wins when one is present — a
         model-emitted task claiming the same purpose is presumptively the
         wobble-duplicate regardless of where it happens to fall in emission
         order (synthetic bookends are assembled at fixed positions —
         CM-open first, CM-release last — while a model-emitted look-alike
         can land anywhere among the ordered work tasks). When no synthetic
         entry exists in the group (a workflow with no bookend for that
         purpose, or bookend injection disabled), the first-emitted task
         wins. The TESTER-verify purpose bucket only exists when
         *emit_cm_bookends* is True (see ``_closer_purpose_key``); otherwise
         TESTER tasks fall through to the generic worker identity scheme
         below so distinct-purpose TESTER tasks (e.g. a testing-only
         workflow's plan ticket plus its injected ``verify-and-report``
         companion) both survive.
      2. Generic worker identity (see ``_worker_dedup_key``): two tasks with
         the same role and the same (or slug-normalized-identical) slug/title
         are near-duplicates; the first-emitted one wins.

    Every task NOT selected as its group's winner is skipped and narrated;
    every winner is kept. Kept tasks are returned in their original relative
    order from *tasks*.

    Tasks that are skipped may have been depended on by other (kept) tasks
    via ``prerequisite_ids`` (populated earlier by ``resolve_prerequisites``
    or by the synthetic-task injectors). A kept task's references to a
    skipped task are rewritten so the dependency graph stays consistent
    after duplicates are removed:

      - A work task's reference is pointed at the surviving task with the
        same identity.
      - A synthetic task's reference to a skipped chain-closer duplicate is
        dropped, not redirected. The injected closers list every plan task
        (a PM-emitted TESTER or CM-release among them), and their order
        among themselves is fixed by injection, so redirecting would make
        the injected TESTER wait on itself or on CM-release. The same holds
        for the IDs in a synthetic task's ``inputs``.
      - No redirect ever leaves a task listing itself (a self-reference the
        plan itself carried is left for ``validate_task_graph`` to refuse).

    Duplicate prerequisite IDs introduced by this rewrite are collapsed
    while preserving order.

    On the golden path (no duplicate emissions) every group has exactly one
    member, every task is kept, no rewrite occurs, and the returned list is
    identical to the input list — this guard is a strict no-op when the
    model behaves.

    Parameters
    ----------
    tasks:
        The fully assembled ``ordered_tasks`` list (synthetic bookends and
        work tasks), each already carrying a ``task_id``.
    emit_cm_bookends:
        Whether this materialization's workflow shape emits CM
        release-lifecycle bookends. Passed straight through to
        ``_closer_purpose_key`` for every task. Defaults to ``True`` for
        backward compatibility with callers that predate purpose-bucket
        deduplication (release-shaped fixtures where a single TESTER-verify
        closer is always correct).

    Returns
    -------
    tuple[list, list, int]
        ``(kept_tasks, narration_lines, dedup_count)`` — the surviving task
        list in original order, one narration string per skipped task in the
        format ``"dedupe: skipped duplicate <key-slug> (matches
        <existing-key>)"``, and the total count of skipped tasks.
    """
    closer_groups: dict = {}  # purpose_key -> [task, ...] in emission order
    worker_groups: dict = {}  # (role, identity) -> [task, ...] in emission order

    for task in tasks:
        purpose_key = _closer_purpose_key(task, emit_cm_bookends)
        if purpose_key is not None:
            closer_groups.setdefault(purpose_key, []).append(task)
        else:
            worker_groups.setdefault(_worker_dedup_key(task), []).append(task)

    skip_ids = set()  # id(task) for python-object-identity skip lookup
    id_remap: dict = {}  # skipped task_id -> surviving (winner) task_id
    closer_dup_ids = set()  # skipped task_ids that duplicated a chain closer
    narrations: list = []

    def _record_group(group: list, winner, closer: bool = False) -> None:
        for task in group:
            if task is winner:
                continue
            dup_slug = task.get("slug") or task.get("task_id") or "?"
            existing_key = winner.get("task_id") or winner.get("slug") or "?"
            narrations.append(f"dedupe: skipped duplicate {dup_slug} (matches {existing_key})")
            skip_ids.add(id(task))
            dup_id = task.get("task_id")
            if dup_id:
                id_remap[dup_id] = winner.get("task_id")
                if closer:
                    closer_dup_ids.add(dup_id)

    for group in closer_groups.values():
        if len(group) == 1:
            continue
        synthetic_entries = [t for t in group if t.get("_synthetic")]
        winner = synthetic_entries[0] if synthetic_entries else group[0]
        _record_group(group, winner, closer=True)

    for group in worker_groups.values():
        if len(group) == 1:
            continue
        winner = group[0]
        _record_group(group, winner)

    kept_tasks = [task for task in tasks if id(task) not in skip_ids]

    def _rewrite(task: dict, pid):
        """Return what *pid* becomes in *task* after dedupe, or None to drop it."""
        if task.get("_synthetic") and pid in closer_dup_ids:
            return None
        mapped = id_remap.get(pid, pid)
        # Drop only a self-reference the remap created; one the plan already
        # carried is left for validate_task_graph to refuse.
        return None if (mapped != pid and mapped == task.get("task_id")) else mapped

    for task in kept_tasks:
        prereqs = task.get("prerequisite_ids") or []
        if prereqs and id_remap:
            rewritten: list = []
            for pid in prereqs:
                mapped = _rewrite(task, pid)
                if mapped is not None and mapped not in rewritten:
                    rewritten.append(mapped)
            task["prerequisite_ids"] = rewritten
        inputs = task.get("inputs")
        if id_remap and task.get("_synthetic") and isinstance(inputs, list):
            new_inputs: list = []
            for item in inputs:
                if item in id_remap:
                    item = _rewrite(task, item)
                    if item is None or item in new_inputs:
                        continue
                new_inputs.append(item)
            task["inputs"] = new_inputs

    return kept_tasks, narrations, len(narrations)


# ---------------------------------------------------------------------------
# Plan intake fields: needs_operator and ride_along
# ---------------------------------------------------------------------------

#: Keys a needs_operator entry may carry its item under, first match wins.
_NEEDS_OPERATOR_ITEM_KEYS = ("item", "key", "bug")


class PlanIntakeRefused(Exception):
    """The plan's needs_operator or ride_along fields failed a check.

    Attributes:
        error:    Stable machine key of the first problem.
        problems: Every problem, one plain-language line each.
    """

    def __init__(self, error: str, problems: list) -> None:
        super().__init__("; ".join(problems))
        self.error = error
        self.problems = problems


class PlanIntake:
    """The checked needs_operator and ride_along fields of one plan.

    Attributes:
        ctx:            OpsContext for the kanban root the project sits under.
        project:        The project name.
        needs_operator: ``(item, question)`` pairs, in plan order.
        ride_along:     The accepted ride-along bugs (ride_along_lint.RideAlongBug).
        requirement:    The requirement file the ride-alongs are listed in.
        parked:         The item file each needs_operator entry resolved to,
                        in plan order.
    """

    def __init__(self, ctx, project, needs_operator, ride_along, requirement, parked=()):
        self.ctx = ctx
        self.project = project
        self.needs_operator = needs_operator
        self.ride_along = ride_along
        self.requirement = requirement
        self.parked = tuple(parked)


def _plan_intake_project(team_root: str):
    """``(kanban_root, project)`` for a project root ``<kanban_root>/projects/<project>``.

    ``None`` for any other layout: the ops verbs that record both fields
    address an item by kanban root and project name.
    """
    root = Path(team_root).resolve()
    if root.parent.name != "projects":
        return None
    return root.parent.parent, root.name


def _needs_operator_entries(raw) -> tuple:
    """``(entries, problems)`` for a plan's needs_operator value.

    Each entry is an object naming the item (``item``; ``key`` or ``bug``
    read the same way) and the operator ``question``.
    """
    if not isinstance(raw, list):
        return [], [f'needs_operator must be a list of {{"item", "question"}} objects, ' f"not {type(raw).__name__}"]
    entries, problems = [], []
    for entry in raw:
        item = ""
        question = ""
        if isinstance(entry, dict):
            item = next(
                (
                    entry[k].strip()
                    for k in _NEEDS_OPERATOR_ITEM_KEYS
                    if isinstance(entry.get(k), str) and entry[k].strip()
                ),
                "",
            )
            question = entry.get("question") if isinstance(entry.get("question"), str) else ""
        if not item or not question.strip():
            problems.append(f"needs_operator entry {entry!r} must name an item and a non-empty question")
            continue
        entries.append((item, question.strip()))
    return entries, problems


def check_plan_intake_fields(plan: dict, team_root: str, requirements_path: str):
    """Check a plan's needs_operator and ride_along fields; write nothing.

    Returns ``None`` when the plan carries neither field (nothing to record;
    :func:`uncovered_bundled_items` still checks that every bundled item is
    ticketed). Otherwise
    every needs_operator entry is checked as the ops verb checks it
    (``ops.write.check_needs_operator``), an entry naming an item that
    already carries an operator answer (``## Operator Answers``,
    ``ops.write.recorded_operator_answers``) is refused so the plan tickets
    it with that answer instead, and the ride_along list is run through the
    plan lint (``lib/ride_along_lint.py``).

    Returns:
        A :class:`PlanIntake`.

    Raises:
        PlanIntakeRefused: naming every problem found.
    """
    if "needs_operator" not in plan and "ride_along" not in plan:
        return None
    raw_needs = plan.get("needs_operator")
    raw_ride = plan.get("ride_along")
    if raw_needs in (None, []) and raw_ride in (None, []):
        return None

    located = _plan_intake_project(team_root)
    if located is None:
        raise PlanIntakeRefused(
            "materialize.plan_intake_layout",
            [
                f"needs_operator and ride_along are recorded through the ops verbs, which need a "
                f"project root of the form KANBAN_ROOT/projects/NAME; {team_root} is not one",
            ],
        )
    kanban_root, project = located
    ctx = _OpsContext(kanban_root=kanban_root)

    keyed = []  # (error key, problem)
    needs_entries = []
    parked = []
    if raw_needs not in (None, []):
        needs_entries, shape_problems = _needs_operator_entries(raw_needs)
        keyed += [("materialize.needs_operator_malformed", p) for p in shape_problems]
        for item, question in needs_entries:
            try:
                item_path = _check_needs_operator(ctx, project, item, question).resolve()
            except _ContractError as exc:
                keyed.append((exc.error, f"needs_operator {item}: {exc.message}"))
                continue
            except _OpsError as exc:
                keyed.append(("materialize.needs_operator_unreadable", f"needs_operator {item}: {exc}"))
                continue
            # An item the operator already answered is planned with that
            # answer, never asked again: re-asking parks it on the same
            # question bundle after bundle.
            answers = _recorded_operator_answers(item_path)
            if answers:
                keyed.append(
                    (
                        "materialize.needs_operator_answered",
                        f"needs_operator {item}: the operator already answered it (latest: "
                        f"{answers[-1].lstrip('- ')}) in the ## Operator Answers section of "
                        f"{item_path}; ticket the item using that answer instead of asking again",
                    )
                )
                continue
            parked.append(item_path)

    lint = lint_ride_along(
        raw_ride,
        kanban_root=kanban_root,
        project=project,
        requirements_path=requirements_path,
    )
    keyed += [(_lint_error_key(lint.findings), f"ride_along {f.describe()}") for f in lint.findings]

    parked_paths = set(parked)
    for bug in lint.accepted:
        if bug.path.resolve() in parked_paths:
            keyed.append(
                (
                    "materialize.plan_intake_conflict",
                    f"{bug.path.name} is in both needs_operator and ride_along; an item is "
                    f"either parked on an operator question or ticketed, never both",
                )
            )

    if keyed:
        raise PlanIntakeRefused(keyed[0][0], [problem for _, problem in keyed])
    requirement = Path(requirements_path) if lint.accepted else None
    return PlanIntake(ctx, project, needs_entries, list(lint.accepted), requirement, parked)


def apply_plan_intake_fields(intake: "PlanIntake") -> list:
    """Record a checked plan's needs_operator and ride_along entries.

    Each needs_operator item is set ``needs-operator`` with its question in
    the operator inbox (``ops.write.set_needs_operator``); each ride-along
    bug is listed in the requirement's ``## Bundled Items`` and set
    ``running`` (``ops.write.ride_along_item``). Both verbs are idempotent,
    so a re-run after a failure repeats nothing already written.

    Returns:
        One narration line per write.

    Raises:
        OpsError: the first write that failed; the ones before it stand.
    """
    lines = []
    for item, question in intake.needs_operator:
        entry = _set_needs_operator(intake.ctx, intake.project, item, question)
        lines.append(f"needs-operator: {entry.source} parked on inbox entry {entry.entry_id}")
    for bug in intake.ride_along:
        path = _ride_along_item(intake.ctx, intake.project, bug.key, intake.requirement)
        lines.append(f"ride-along: {path.name} listed in {intake.requirement.name} and set running")
    return lines


#: The close note a bundle gets when every item it carries waits on an operator question.
QUESTION_ONLY_CLOSE_NOTE = (
    "Every bundled item waits for an operator answer (needs-operator); no task was planned. "
    "An answered item returns to open and the next discovery pass bundles it again."
)


def is_question_only_plan(plan: dict, requirements_path: str, intake) -> bool:
    """True when *plan* tickets nothing and its questions park every bundled item.

    The plan's ``tasks`` list is empty, it carries at least one checked
    ``needs_operator`` entry, the requirement lists at least one item under
    ``## Bundled Items``, and every listed item resolved to a
    ``needs_operator`` entry (or an accepted ride-along). Reads only.
    """
    if plan.get("tasks") or intake is None or not intake.needs_operator:
        return False
    if not listed_bundled_item_paths(requirements_path):
        return False
    return not uncovered_bundled_items({"tasks": []}, requirements_path, intake)


def record_question_only_plan(intake: "PlanIntake", requirements_path: str, dry_run: bool = False) -> list:
    """Park every item of a plan that only asks questions and, when it bundles items, close its bundle ``wont-do``.

    Each ``needs_operator`` item is set ``needs-operator`` with its question
    in the operator inbox (``ops.write.set_needs_operator``, which adds no
    second entry for the same question). A requirement that lists items
    under ``## Bundled Items`` is then closed ``wont-do`` with
    :data:`QUESTION_ONLY_CLOSE_NOTE` (``ops.write.close_item``); one that
    lists none keeps its status, since closing it would drop its own work.
    Ride-along entries are not recorded: no ticket would carry them.

    Returns:
        One narration line per write (or, with *dry_run*, per intended write).

    Raises:
        OpsError: the first write that failed; the ones before it stand.
    """
    requirement = Path(requirements_path)
    lines = []
    for item, question in intake.needs_operator:
        if dry_run:
            lines.append(f"needs-operator (dry-run): would park {item} on the question {question!r}")
            continue
        entry = _set_needs_operator(intake.ctx, intake.project, item, question)
        lines.append(f"needs-operator: {entry.source} parked on inbox entry {entry.entry_id}")
    if intake.ride_along:
        lines.append(
            f"ride-along: {len(intake.ride_along)} entry(ies) not recorded; the plan has no ticket to carry them"
        )
    if not listed_bundled_item_paths(requirements_path):
        lines.append(f"keep: {requirement.name} bundles no item and keeps its status")
        return lines
    if dry_run:
        lines.append(f"close (dry-run): would close {requirement.name} wont-do")
        return lines
    _close_item(intake.ctx, intake.project, requirement.stem, state="wont-do", note=QUESTION_ONLY_CLOSE_NOTE)
    lines.append(f"close: {requirement.name} closed wont-do; every bundled item waits for the operator")
    return lines


# ---------------------------------------------------------------------------
# Bundled-item coverage: every bundled item is ticketed or asked about
# ---------------------------------------------------------------------------


def _ticket_text(value) -> str:
    """Every string in a plan task value (nested lists and objects included),
    one per line; numbers and other scalars contribute nothing."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_ticket_text(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return "\n".join(_ticket_text(v) for v in value)
    return ""


def bundled_item_id(name: str) -> str:
    """The ID a ticket cites the item file *name* by.

    ``BUG-NNNN`` / ``PRIORITY-NNNN`` for a numbered bug or priority
    (``archive.lookup.classify_item_id``'s canonical form), else the file
    stem.
    """
    stem = name[:-3] if name.lower().endswith(".md") else name
    parsed = _classify_item_id(stem)
    if parsed is not None and parsed.number is not None:
        return parsed.canonical
    return stem


def _item_citation_re(name: str):
    """A pattern matching a citation of the item file *name* in ticket text.

    A numbered item is cited by its ID in any spelling ``classify_item_id``
    reads -- any case, a ``-``, ``_``, space or nothing after the prefix,
    leading zeros or none -- not preceded by a letter or digit and never
    followed by another digit, so a number is never matched inside a longer
    one. Any other item is cited by its whole file stem.
    """
    stem = name[:-3] if name.lower().endswith(".md") else name
    parsed = _classify_item_id(stem)
    if parsed is not None and parsed.number is not None:
        prefix = parsed.canonical.split("-", 1)[0]
        return re.compile(rf"(?<![A-Za-z0-9]){prefix}[-_ ]?0*{parsed.number}(?![0-9])", re.IGNORECASE)
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(stem)}(?![A-Za-z0-9])", re.IGNORECASE)


def listed_bundled_item_paths(requirements_path: str) -> list:
    """The item paths the requirement lists under ``## Bundled Items``.

    Read by ``lib.bundle_items.parse_bundled_item_paths``, in listed order,
    one path per item file name (a repeat of a name is dropped). Empty when
    the requirement is ``none`` or unreadable, or lists no item.
    """
    if not requirements_path or requirements_path.strip().lower() == "none":
        return []
    try:
        text = Path(requirements_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    paths, names = [], set()
    for item_path in _parse_bundled_item_paths(text):
        name = Path(item_path).name
        if name and name not in names:
            names.add(name)
            paths.append(str(item_path))
    return paths


def uncovered_bundled_items(plan: dict, requirements_path: str, intake=None) -> list:
    """The requirement's ``## Bundled Items`` the plan leaves unassigned.

    An item is covered when at least one plan ticket names it (its ID, see
    :func:`bundled_item_id`, appears in any of the ticket's text fields),
    when a ``needs_operator`` entry resolved to its file, or when it is an
    accepted ``ride_along`` bug (the materializer lists those in
    ``## Bundled Items`` itself). The list is read by
    ``lib.bundle_items.parse_bundled_item_paths``, and items are matched by
    file name as that module matches them, so a bundle written on another
    install root still names the same item. Reads only; writes nothing.

    Args:
        plan:              The plan JSON.
        requirements_path: The requirement file being decomposed, or ``none``.
        intake:            The checked :class:`PlanIntake`, or ``None`` when
                           the plan carries neither intake field.

    Returns:
        The uncovered item file names in listed order, repeats dropped. Empty
        when the requirement is ``none`` or unreadable, or lists no item.
    """
    listed = [Path(item_path).name for item_path in listed_bundled_item_paths(requirements_path)]
    if not listed:
        return []
    covered = set()
    if intake is not None:
        covered.update(path.name for path in intake.parked)
        covered.update(bug.path.name for bug in intake.ride_along)
    tickets = [_ticket_text(task) for task in plan.get("tasks") or [] if isinstance(task, dict)]
    return [
        name
        for name in listed
        if name not in covered and not any(_item_citation_re(name).search(ticket) for ticket in tickets)
    ]


def distinguish_repeated_tickets(tasks: list, requirements_path: str) -> list:
    """Give a new slug to each ticket that repeats an earlier one but names a further bundled item.

    Two plan tickets with the same role and slug (the identity
    :func:`_worker_dedup_key` reads, which the dedupe step drops a repeat
    by) that name different ``## Bundled Items`` entries are different work.
    A ticket that names an item no earlier ticket of that identity names
    gets its position in *tasks* (counted from 1) appended to its slug, and
    appended again while the result is still taken. A ticket that names no
    further item keeps its slug, so the dedupe step still drops a repeat.
    Changes ``slug`` in place.

    Returns one narration line per renamed ticket; empty when the
    requirement lists no bundled item.
    """
    names = [Path(item_path).name for item_path in listed_bundled_item_paths(requirements_path)]
    if not names:
        return []
    taken = {_worker_dedup_key(task) for task in tasks}
    named_by_key: dict = {}  # (role, identity) -> the item names its tickets name
    lines = []
    for position, task in enumerate(tasks, start=1):
        key = _worker_dedup_key(task)
        text = _ticket_text(task)
        cited = {name for name in names if _item_citation_re(name).search(text)}
        further = cited - named_by_key.get(key, cited)
        if not further:
            named_by_key.setdefault(key, set()).update(cited)
            continue
        role, slug = key
        while (role, slug) in taken:
            slug = f"{slug}-{position}" if slug else str(position)
        taken.add((role, slug))
        named_by_key[(role, slug)] = cited
        task["slug"] = slug
        further_ids = ", ".join(sorted(map(bundled_item_id, further)))
        lines.append(
            f"ticket {position} repeats the slug {key[1]!r} but names {further_ids}, "
            f"which no earlier ticket with that slug names; its slug is now {slug!r}"
        )
    return lines


def refuse_uncovered_bundled_items(uncovered: list, plan_path: Path, requirements_path: str, team_root: str) -> None:
    """Refuse the plan dual-channel, naming the *uncovered* bundled items, and exit 1.

    Called before anything is written, so the refusal leaves no task folder.
    """
    _plan_abs = plan_path.resolve()
    _example_id = bundled_item_id(uncovered[0])
    # BLOCK-WORTHY: an invariant by design -- a bundled item no ticket
    # names and no question parks would go running with the RC and
    # reach the operator only as a generic carried item, with no PM
    # question; nothing has been written when this fires.
    _emit_error_contract(
        "materialize.bundled_item_unassigned",
        f"pm_materialize refused {_plan_abs}: {len(uncovered)} item(s) listed under "
        f"## Bundled Items in {requirements_path} are named by no ticket and not listed "
        f"under needs_operator — {', '.join(uncovered)}. Every bundled item is either "
        f"named (by its ID) in at least one ticket that is created or parked on an operator "
        f"question. No task folder was written.",
        f"Name {_example_id} in a ticket of {_plan_abs}, or add "
        f'{{"item": "{_example_id}", "question": "What should the fix for {_example_id} do?"}} '
        f"under needs_operator, and the same for every other item named above, then re-run: "
        f"python3 {Path(__file__).resolve()} {_plan_abs} --team-root {team_root} "
        f"--requirements-path {requirements_path}",
    )
    # CENSUS-ANCHOR: pm-materialize-05
    sys.exit(1)


def main():
    """Run the materializer CLI: turn a PM plan JSON into task folders and queue lines.

    ``PLAN_FILE [--team-root ROOT] [--owner NAME] [--dry-run]
    [--requirements-path PATH]``. Exit codes: 0 materialized, or nothing to do
    (an empty plan, a question-only plan whose bundle it closed, or a
    requirements bundle already in a terminal state);
    1 a materialization failure (missing plan file, invalid plan, unresolvable
    source branch, a ticket colliding with an unfinished task of the same role
    and slug, ...), named on stderr; every check that refuses the plan runs
    before the first write, so a refused plan writes nothing; 2 the plan was already materialized
    (an idempotent no-op the wake logs as INFO), the plan was left unused
    because its task's ``artifacts/`` folder already holds the receipt of
    another plan whose tickets are still in use (:func:`find_other_receipt_in_use`;
    the receipt is named on stderr and nothing is written), or argparse
    rejected the arguments.

    A run of the same plan after an interrupted one resumes it: the tasks
    take the IDs that run recorded in ``<plan-dir>/.materializing.<hash>``,
    folders it wrote are adopted, and only what is missing (folders, files,
    queue lines, the marker) is written. A run of a different plan, or of this
    plan in another PM task of the same release version (live, reset or
    archived), replaces an unfinished run none of whose tickets has started
    (:func:`unfinished_runs_of_other_plans`): its tickets are retired and their
    folders taken over.
    """
    parser = argparse.ArgumentParser(description="Materialize a task plan into kanban folders")
    parser.add_argument("plan_file", help="Path to plan JSON from pm subagent")
    parser.add_argument("--team-root", default=None, help="Override kanban root path")
    parser.add_argument("--owner", default="CLAUDE", help="Task owner (default: CLAUDE)")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing")
    parser.add_argument(
        "--requirements-path",
        default=None,
        metavar="PATH",
        help=(
            "Absolute path of the requirements doc being decomposed. "
            "Takes precedence over the plan JSON requirements_path field so the "
            "path cannot be lost when PM omits it from the plan. "
            "When absent the plan field is used; when neither is set, 'none' is used."
        ),
    )
    args = parser.parse_args()

    plan_path = Path(args.plan_file)
    if not plan_path.is_file():
        print(f"ERROR: Plan file not found: {args.plan_file}", file=sys.stderr)
        sys.exit(1)

    plan_content = plan_path.read_text()
    plan = json.loads(plan_content)

    # Resolve kanban root: CLI arg wins, then fall back to config-driven default.
    cli_root = args.team_root or None
    cfg = get_config(kanban_root=cli_root)
    team_root = cfg["KANBAN_ROOT"]

    # PGAI_PROJECT_ROOT takes priority over PGAI_AGENT_KANBAN_ROOT_PATH
    # for per-project path resolution (tasks, queues, release-state, bugs).
    _pgai_project_root = os.environ.get("PGAI_PROJECT_ROOT")
    if _pgai_project_root and not cli_root:
        team_root = _pgai_project_root

    # Always resolve team_root to an absolute canonical path so relative
    # paths from the CLI do not produce incorrect sub-directory computations.
    team_root = str(Path(team_root).resolve())

    # Validate that team_root is not inside a task directory. This catches
    # the case where --team-root was passed pointing to a PM task's artifacts dir.
    if not validate_team_root(team_root):
        print(
            f"[pm-materialize] WARNING: --team-root '{team_root}' appears to be inside a task directory. "
            f"Falling back to PGAI_PROJECT_ROOT when it is set, else the kanban root, "
            f"to prevent nesting tasks inside task folders.",
            file=sys.stderr,
        )
        # Re-derive from config WITHOUT the CLI override: one root for tickets,
        # queue lines and project.cfg, the one a run without --team-root uses.
        cfg_fallback = get_config(kanban_root=None)
        team_root = str(Path((_pgai_project_root or "").strip() or cfg_fallback["KANBAN_ROOT"]).resolve())
        tasks_root = Path(cfg_fallback["PGAI_TASKS_DIR"]).resolve()
    else:
        tasks_root = Path(cfg["PGAI_TASKS_DIR"]).resolve()

    tasks = plan.get("tasks", [])
    # Every reader of a ticket field comes after this pass, so each one sees
    # the documented shape: lists as lists, text as text, a blank agent absent.
    normalize_plan_task_fields(tasks)

    # Read requirements_path using three-tier precedence:
    #   1. --requirements-path CLI value (authoritative when provided), else
    #   2. the plan JSON's requirements_path field, else
    #   3. "none".
    # The CLI value makes the path available independent of the plan JSON so it
    # cannot be silently lost when PM omits the field (document workflows need
    # this to avoid WRITER running without context).
    _cli_req_path = (getattr(args, "requirements_path", None) or "").strip()
    _plan_req_path = (plan.get("requirements_path") or "").strip()
    if _cli_req_path:
        requirements_path = _cli_req_path
        print(
            f"[pm-materialize] Requirements path (from --requirements-path CLI): {requirements_path}",
            file=sys.stderr,
        )
    elif _plan_req_path and _plan_req_path.lower() != "none":
        requirements_path = _plan_req_path
        print(
            f"[pm-materialize] Requirements path (from plan JSON): {requirements_path}",
            file=sys.stderr,
        )
    else:
        requirements_path = "none"
        print("[pm-materialize] Requirements path: none (not provided via CLI or plan JSON)", file=sys.stderr)

    # The requirement is read once, here, before any setting is used; its text
    # stays None when there is no readable requirement, which the resolver
    # takes as "the plan alone decides". Every run setting then comes from one
    # table (lib/requirement_settings.py): the requirement decides target
    # version, workflow type, test required and parent branch, and a plan
    # value that differs is named in one difference line, printed here,
    # before any of the values is used.
    _req_path = Path(requirements_path) if requirements_path.lower() != "none" else None
    _req_text = None
    if _req_path is not None and _req_path.is_file():
        _req_text = _req_path.read_text(encoding="utf-8", errors="replace")
    _resolved = _settings.resolve_settings(plan, _req_text)
    workflow_type = _resolved["workflow_type"].value

    # The resolved workflow type decides whether an empty tasks list is valid.
    # For document workflows, the pipeline is fully synthetic — PM produces
    # no tasks of its own, so an empty tasks list is expected and must not exit early.
    # A plan with no tasks but needs_operator entries is read on: when its
    # questions park every bundled item, it records them and closes the
    # bundle (Step 0c below).
    _fully_synthetic_workflows = {"document"}
    if not tasks and workflow_type not in _fully_synthetic_workflows and not plan.get("needs_operator"):
        print("[pm-materialize] No tasks in plan. Nothing to do.", file=sys.stderr)
        sys.exit(0)
    elif not tasks and workflow_type not in _fully_synthetic_workflows:
        print(
            "[pm-materialize] No tasks in plan; reading its needs_operator entries before deciding.",
            file=sys.stderr,
        )
    elif not tasks and workflow_type in _fully_synthetic_workflows:
        print(
            f"[pm-materialize] No PM tasks in plan (expected for {workflow_type} workflow — "
            "pipeline is fully synthetic). Proceeding.",
            file=sys.stderr,
        )

    project_name = plan.get("project_name", "unnamed-project")

    # Approach A: Plan-content hash idempotency guard.
    #
    # Compute SHA-256 of the plan file content. If a marker file
    # <plan-dir>/.materialized.<sha256-hash> already exists, this plan has
    # been materialized before — log a warning and exit cleanly.
    #
    # The marker file is written after successful materialization and records
    # the timestamp and the list of task IDs that were created.
    plan_hash = compute_plan_hash(plan_content)
    plan_dir = plan_path.parent
    print(f"[pm-materialize] Plan hash: {plan_hash[:16]}...", file=sys.stderr)

    if not args.dry_run:
        existing_marker = find_existing_marker(plan_dir, plan_hash)
        if existing_marker is not None:
            print(
                f"[pm-materialize] Plan already materialized (idempotent no-op). "
                f"Marker file exists: {existing_marker}. "
                f"Skipping materialization to prevent duplicate ticket sets.",
                file=sys.stderr,
            )
            print(f"[pm-materialize] Remove {existing_marker} to force re-materialization.", file=sys.stderr)
            # Exit 2 signals the wake script that this is an idempotent no-op
            # (hash-marker already present), not a genuine failure.  The wake
            # script maps exit 2 to INFO rather than WARNING.  Exit 1 is reserved
            # for genuine materialization failures.
            sys.exit(2)
    else:
        existing_marker = find_existing_marker(plan_dir, plan_hash)
        if existing_marker is not None:
            print(f"[dry-run] Plan already materialized (marker: {existing_marker}). Would skip.")
        else:
            print(f"[dry-run] No existing marker — would proceed with materialization.")

    # One PM task produces one set of tickets. A different plan written into a
    # task's artifacts/ beside the receipt of a plan whose tickets are still in
    # use (a session that ended after materializing, then reworded its plan) is
    # left unused, with the same exit 2 as a plan already materialized, so the
    # wake leaves the PM task DONE instead of queueing a second ticket set.
    other_receipt = find_other_receipt_in_use(plan_dir, plan_hash, tasks_root)
    if other_receipt is not None:
        _verb = "Would leave" if args.dry_run else "Left"
        print(
            f"[pm-materialize] {_verb} this plan unused: this task already materialized another plan, "
            f"whose tickets are still in use (receipt: {other_receipt}). "
            f"One PM task produces one set of tickets; {plan_path} creates nothing.",
            file=sys.stderr,
        )
        if args.dry_run:
            print(f"[dry-run] Another plan's receipt is in use ({other_receipt}). Would skip.")
        else:
            sys.exit(2)

    # Terminal-state guard: refuse to (re-)materialize an intake item whose
    # ## Status is a terminal state (done or wont-do).  A terminal item is
    # definitively resolved; mutating its state would clobber the operator's
    # explicit close decision and re-arm the bug this guard protects against.
    #
    # Fail-loud: emit the skip line and exit non-zero.  Never silently proceed.
    if _req_text is not None:
        # First whitespace-delimited token of the ## Status value.
        _status_tokens = _section_value(_req_text, "Status", closed_fences=True).split()
        if _status_tokens:
            _req_status_raw = _status_tokens[0]
            if _bundle_is_terminal(_req_status_raw):
                print(
                    f"[pm-materialize] skipping {_req_path.name}: " f"terminal state '{_req_status_raw.lower()}'",
                    file=sys.stderr,
                )
                sys.exit(0)

    # Human approval: the requirements document's ## Human Approval Required
    # and the plan's human_approval_required field combine, and 'required' on
    # either side injects the HUMAN-APPROVE gate.  Absent values read as 'auto';
    # unrecognised ones are warned and read as 'required'.  With no readable
    # document the plan's value alone decides.
    human_approval_required = _resolved["human_approval_required"].value
    print(f"[pm-materialize] human_approval_required: {human_approval_required}", file=sys.stderr)

    # The resolved workflow_type controls which workflow pipeline is executed.
    print(f"[pm-materialize] Workflow type: {workflow_type}", file=sys.stderr)
    # Only an installed, ready workflow is planned: an unknown, scaffold or
    # broken type is refused here, before anything reads its manifest.
    refuse_unusable_workflow_type(workflow_type, plan_path, requirements_path, team_root)
    # Load the pipeline definition from workflows/<type>/pipeline.yaml, constructed
    # from the type string.  The path is resolved generically by load_workflow —
    # no per-type path constants, no enumeration of type names here.
    #
    # Two outcomes:
    #   pipeline found  → _workflow_def is a WorkflowDefinition; pipeline-driven
    #                     dispatch (e.g. inject_document_workflow_tasks) applies.
    #   not found       → _workflow_def is None; simple wf_agents path applies.
    #                     This is the documented default for types without a
    #                     pipeline.yaml (e.g. testing-only).
    #
    # A file that IS found but is malformed or invalid still exits with an error
    # so the operator can fix it.
    #
    # Do NOT pass team_root as kanban_root. The workflows/ directory is shared
    # infrastructure that lives at the kanban root, not under any project subdir.
    # team_root may equal the project subdir (when invoked with
    # --team-root $PGAI_PROJECT_ROOT for multi-project layout), in which
    # case passing it would make load_workflow look in projects/<name>/workflows/
    # and fail. Letting load_workflow default to PGAI_AGENT_KANBAN_ROOT_PATH
    # is correct: workflows live at kanban root regardless of which project this
    # materializer call belongs to.
    try:
        _workflow_def = load_workflow(workflow_type)
        print(
            f"[pm-materialize] Loaded workflow definition: {_workflow_def.name} "
            f"({len(_workflow_def.pipeline)} pipeline steps)",
            file=sys.stderr,
        )
    except WorkflowError as _wf_err:
        _wf_err_str = str(_wf_err)
        if "not found" in _wf_err_str:
            # No pipeline.yaml for this type — use the simple wf_agents path.
            _workflow_def = None
            print(
                f"[pm-materialize] No pipeline.yaml for workflow_type '{workflow_type}'; "
                "using simple wf_agents decomposition path.",
                file=sys.stderr,
            )
        else:
            # Pipeline file exists but is malformed or invalid — hard error.
            print(
                f"[pm-materialize] ERROR: invalid pipeline for workflow_type " f"'{workflow_type}': {_wf_err}",
                file=sys.stderr,
            )
            sys.exit(1)

    # Read the workflow plugin manifest (workflow.cfg [capabilities]) so the graph
    # assembly below can derive bookend emission and roster validation from the
    # plugin's declared capabilities — not from a hardcoded type switch.
    #
    # This implements the engine-queries-capabilities invariant (B39→B42→B45→B47→B51):
    # the materializer must ask the plugin whether it needs CM bookends before
    # injecting them, just as discovery asks the plugin about version_semantics
    # and the wake script asks about git_mode before setting up worktrees.
    #
    # Note: do NOT pass team_root here — workflows/ lives at kanban root, not
    # at the project subdirectory.  load_workflow_capabilities defaults to
    # PGAI_AGENT_KANBAN_ROOT_PATH, which is correct for all project layouts.
    _wf_caps = load_workflow_capabilities(workflow_type)
    if _wf_caps:
        print(
            f"[pm-materialize] Workflow capabilities for '{workflow_type}': "
            f"git_mode={_wf_caps.get('git_mode', '?')!r} "
            f"finalize={_wf_caps.get('finalize', '?')!r} "
            f"agents={_wf_caps.get('agents', '?')!r}",
            file=sys.stderr,
        )

    # The resolved target_version: the requirement's ## Target Version, where
    # discovery has already written the explicit version, else the plan's.
    # refuse_non_explicit_target_version refuses a sentinel or an absent one
    # before anything is written. Release-shaped means the bookend branch
    # below will inject CM-open/CM-release, which are named after the version.
    _release_shaped = _plan_gets_cm_bookends(workflow_type, _wf_caps)
    target_version = refuse_non_explicit_target_version(
        _resolved["target_version"].value,
        release_shaped=_release_shaped,
        plan_path=str(plan_path.resolve()),
        team_root=team_root,
        requirements_path=requirements_path,
    )
    print(f"[pm-materialize] Target version: {target_version}", file=sys.stderr)

    # The resolved source branch (the plan's, else the requirement's) is a
    # feature plan's shared branch and every ticket's default (Step 4a). A
    # feature plan where neither side states one falls back to the active RC.
    feature_source_branch = _resolved["source_branch"].value
    if workflow_type == "feature" and not feature_source_branch:
        _active_rc = get_active_rc(team_root)
        if _active_rc:
            feature_source_branch = f"{_resolve_branch_prefix(team_root)}rc/{_active_rc}"
            print(
                f"[pm-materialize] source_branch not set; using active RC as fallback: {feature_source_branch}",
                file=sys.stderr,
            )
        else:
            print(
                "[pm-materialize] ERROR: workflow_type=feature but source_branch is not set "
                "and no Active RC found in release-state.md. Cannot determine shared branch.",
                file=sys.stderr,
            )
            sys.exit(1)

    # The resolved test_required controls whether a TESTER task is appended:
    # false, "no" and "0" leave it out; anything else, or neither side
    # stating one, keeps it.
    test_required = _resolved["test_required"].value
    print(f"[pm-materialize] test_required: {test_required}", file=sys.stderr)

    # The resolved parent_branch (used by feature workflow create-shared-branch
    # ticket); 'main' when neither side states one.
    parent_branch = _resolved["parent_branch"].value
    print(f"[pm-materialize] parent_branch: {parent_branch}", file=sys.stderr)

    # Step 0: the plan's needs_operator and ride_along fields. Checked here,
    # before the first directory or file is written, so a refusal leaves no
    # task folder, no queue line and no status change. A plan carrying
    # neither field skips this step entirely.
    try:
        _plan_intake = check_plan_intake_fields(plan, team_root, requirements_path)
    except PlanIntakeRefused as _intake_refusal:
        _plan_abs = plan_path.resolve()
        # BLOCK-WORTHY: materializing past a failed check would ticket a bug
        # the operator's bundle_mixing keeps out of requirement RCs, let a
        # high-severity or deliverable-overlapping bug ride along, or park an
        # item the needs-operator verb refuses; nothing has been written when
        # this fires.
        _emit_error_contract(
            _intake_refusal.error,
            f"pm_materialize refused {_plan_abs}: the plan's needs_operator / ride_along "
            f"fields failed {len(_intake_refusal.problems)} check(s) — "
            + "; ".join(_intake_refusal.problems)
            + ". No task folder was written.",
            f"Correct needs_operator and ride_along in {_plan_abs} so every check passes, "
            f"then re-run: python3 {Path(__file__).resolve()} {_plan_abs} --team-root {team_root}",
        )
        # CENSUS-ANCHOR: pm-materialize-03
        sys.exit(1)
    if _plan_intake is not None:
        print(
            f"[pm-materialize] Plan intake fields checked: "
            f"{len(_plan_intake.needs_operator)} needs_operator, "
            f"{len(_plan_intake.ride_along)} ride_along.",
            file=sys.stderr,
        )

    # Step 0b: every item the requirement lists under ## Bundled Items is
    # named by a ticket, parked under needs_operator, or a ride-along.
    # Checked before anything is written, like Step 0; a requirement without
    # ## Bundled Items passes untouched. A document plan's pipeline WRITER
    # tasks list every bundled item under ## Inputs, so they cover them all,
    # unless the plan only asks questions (Step 0c).
    _question_only = is_question_only_plan(plan, requirements_path, _plan_intake)
    if workflow_type in _fully_synthetic_workflows and not _question_only:
        _uncovered = []
    else:
        _uncovered = uncovered_bundled_items(plan, requirements_path, _plan_intake)
    if _uncovered:
        refuse_uncovered_bundled_items(_uncovered, plan_path, requirements_path, team_root)

    # Step 0c: a plan that tickets nothing and parks every bundled item on an
    # operator question records the questions, closes the bundle wont-do and
    # creates no task, whatever its workflow type. No plan marker is written:
    # a re-run finds the bundle closed and exits 0 at the terminal-state guard.
    # A plan that tickets nothing for a requirement bundling no item (not a
    # document plan, whose pipeline makes its tasks) records its questions
    # the same way and leaves the requirement as it is; a re-run records
    # nothing twice.
    _asks_only = (
        not tasks
        and workflow_type not in _fully_synthetic_workflows
        and _plan_intake is not None
        and bool(_plan_intake.needs_operator)
    )
    if _question_only or _asks_only:
        try:
            for _line in record_question_only_plan(_plan_intake, requirements_path, dry_run=args.dry_run):
                print(f"[pm-materialize] {_line}", file=sys.stderr)
        except _OpsError as _q_err:
            _plan_abs = plan_path.resolve()
            # BLOCK-WORTHY: a question-only plan whose questions or bundle
            # close could not be written leaves the bundle running with no
            # task and no question; the writes are idempotent, so a re-run
            # repeats nothing already done.
            _emit_error_contract(
                "materialize.question_only_record_failed",
                f"pm_materialize could not record the question-only plan {_plan_abs}: {_q_err}. "
                f"No task folder was written.",
                f"Fix the cause above, then re-run: python3 {Path(__file__).resolve()} {_plan_abs} "
                f"--team-root {team_root} --requirements-path {requirements_path}",
            )
            # CENSUS-ANCHOR: pm-materialize-07
            sys.exit(1)
        if _question_only:
            print(
                "[pm-materialize] Every bundled item waits for an operator answer; no task created.",
                file=sys.stderr,
            )
        else:
            print(
                f"[pm-materialize] No tasks in plan; its operator questions "
                f"{'would be' if args.dry_run else 'were'} recorded and {Path(requirements_path).name} stays as it is.",
                file=sys.stderr,
            )
        sys.exit(0)
    if not tasks and workflow_type not in _fully_synthetic_workflows:
        print("[pm-materialize] No tasks in plan, and no operator question. Nothing to do.", file=sys.stderr)
        sys.exit(0)

    # Step 1a: roster guard — verify every plan task's role is in the plugin's
    # declared agents roster.  This is the fail-closed mirror to capability-gated
    # bookend emission: if PM emitted an agent outside the roster, refuse loudly
    # now rather than silently creating a task that the wake script would never
    # dispatch (no queue, wrong role).  The guard fires BEFORE ID assignment so
    # the error names the slug and role rather than a task ID the caller has never
    # seen.  Synthetic tasks are not in the plan list at this point.
    _manifest_roster = _parse_manifest_roster(_wf_caps)
    _check_plan_roster_against_manifest(tasks, _manifest_roster, workflow_type)

    # A document plan is assembled whole from its pipeline: tasks the plan
    # carries are left out here, before a workspace is looked up for them,
    # so a document project needs no dev tree.
    if workflow_type in _fully_synthetic_workflows and tasks:
        print(
            f"[pm-materialize] WARNING: {len(tasks)} PM-supplied task(s) left out — they are not part of "
            f"the {workflow_type} pipeline, which is assembled whole from its pipeline.yaml.",
            file=sys.stderr,
        )
        tasks.clear()

    # Step 1: assign default workspace if needed (before assigning IDs).
    # Synthetic CM/HUMAN tasks have working_directory="none" intentionally;
    # they are not yet in the list at this point so no filtering needed.
    if not args.dry_run:
        ensure_default_workspace(team_root, project_name, tasks)
    else:
        # In dry-run, simulate the same dev-tree-vs-workspaces decision that
        # ensure_default_workspace() uses, without creating directories: the
        # dev tree is looked up only when a ticket needs the default directory.
        _dry_needs_default = [
            task for task in tasks if normalize_workspace_value(task.get("working_directory")).lower() in ("none", "")
        ]
        if _dry_needs_default:
            _dry_dev_tree_path = Path(_resolve_dev_tree_path(team_root))
            _dry_use_dev_tree = _dry_dev_tree_path.is_dir() and (_dry_dev_tree_path / ".git").exists()
            _dry_default = (
                _dry_dev_tree_path if _dry_use_dev_tree else Path(team_root) / "workspaces" / "projects" / project_name
            )
            for task in _dry_needs_default:
                task["working_directory"] = str(_dry_default)

    # A ticket repeating an earlier role and slug but naming a further bundled
    # item is different work: it gets a slug of its own here, before the slug
    # becomes part of its task ID, so the dedupe step below keeps it.
    for _line in distinguish_repeated_tickets(tasks, requirements_path):
        print(f"[pm-materialize] {_line}", file=sys.stderr)

    # Step 2: assign task IDs and feature branches to the original work tasks.
    # Returns (date_str, start_seq) so we can compute non-colliding CM seq numbers.
    date_str, start_seq = assign_task_ids(tasks, args.owner, tasks_root)

    # Step 2b: override git_repo for every PM-emitted task with the canonical
    # URL from project.cfg [project] git_repo_url.  PM's emitted value is
    # treated as advisory only.  When project.cfg is absent or has no
    # git_repo_url, fall through unchanged.
    # This override runs BEFORE bookend/TESTER injection so that synthetic tasks
    # (CM bookends, TESTER) created with git_repo='none' are never affected.
    _canonical_git_repo = load_project_git_repo_url(team_root)
    if _canonical_git_repo:
        _n_overridden = apply_git_repo_override(tasks, _canonical_git_repo, dry_run=args.dry_run)
        if _n_overridden:
            print(
                f"[pm-materialize] GIT-REPO-URL GUARD: applied git_repo override to "
                f"{_n_overridden} task(s) from project.cfg git_repo_url "
                f"'{_canonical_git_repo}'",
                file=sys.stderr,
            )

    # Step 2c: branch normalization / verification guard.
    # PM's per-task source_branch (release workflow) and plan-level
    # parent_branch (feature workflow) are model-composed strings — treat them
    # as advisory, normalize known-safe spellings against the canonical branch
    # the materializer itself computes, and fail loud on anything else.
    # Runs BEFORE bookend/create-shared-branch injection and BEFORE any task
    # folder is written, so a rejection leaves no partial materialization.
    if workflow_type == "release":
        _validate_and_normalize_release_source_branches(tasks, team_root, target_version)
    elif workflow_type == "feature":
        parent_branch = _validate_and_normalize_parent_branch(parent_branch, team_root)

    # Step 3: inject bookend / prefix tasks based on workflow_type.
    #
    # release workflow: CM bookend injection is UNCONDITIONAL — every release
    #   plan gets CM-open-rc at position 1 and CM-release at the final position
    #   regardless of whether target_version is set in the plan JSON. Bookend
    #   injection must not be conditioned on target_version; use an unconditional
    #   else branch so PM cannot omit target_version and silently skip bookends.
    #
    # feature workflow (shared-branch decomposition mode): CODER create-shared-branch
    #                   as ticket 1; TESTER appended when test_required=True;
    #                   NO CM bookends regardless of target_version.
    #
    # document workflow:
    #   Dispatches to inject_document_workflow_tasks() using the workflow
    #   definition loaded from workflows/document/pipeline.yaml (the superset
    #   pipeline with when: gating for short-form vs long-form).
    #
    # _emit_cm_bookends default: document and feature workflows never emit
    # CM bookends (see comments above), so the default False is correct for
    # both without any further computation. Only the release-shaped else
    # branch below recomputes it from the plugin's declared capabilities.
    # Threaded into dedupe_materialization_tasks() below so the TESTER
    # closer-bucket collapse (at most one TESTER-verify per materialization)
    # applies only to workflows with a single legitimate TESTER closer;
    # workflows without CM bookends (testing-only, feature, document) may
    # legitimately emit more than one distinct-purpose TESTER task.
    _emit_cm_bookends = False
    if workflow_type == "document":
        # The resolved sections: the plan's non-empty list, else the requirement's
        # own ## Sections. Empty → short-form, non-empty → long-form.
        _doc_sections, _doc_sections_source = _resolved["sections"].value, _resolved["sections"].source
        if not _doc_sections:
            print(
                "[pm-materialize] Sections: none (the plan has no sections and the requirement lists "
                "no ## Sections entry); short pipeline: outline, draft, polish.",
                file=sys.stderr,
            )
        else:
            print(
                f"[pm-materialize] Sections ({len(_doc_sections)}, from the {_doc_sections_source}): "
                + ", ".join(str(s) for s in _doc_sections),
                file=sys.stderr,
            )

        # --- ## Artifact Name ---
        # The resolved name (the plan's, else the requirement's single word), else
        # the name made from the requirement's file name; the line names the source.
        # A "/" becomes "-": the name is published as one file name.
        _artifact = _resolved["artifact_name"]
        _doc_artifact_name = (_artifact.value or _derive_artifact_name(requirements_path)).replace("/", "-")
        _artifact_from = _artifact.source if _artifact.value else "file name"
        print(f"[pm-materialize] Artifact name (from the {_artifact_from}): {_doc_artifact_name}", file=sys.stderr)

        # --- ## Source Documents ---
        # The plan's list only; each slug resolves to an absolute path under
        # projects/<proj>/artifacts/.  Empty = start-fresh, no resolution.
        _raw_source_docs = _resolved["source_documents"].value

        _doc_resolved_sources: list = []
        if _raw_source_docs:
            # The artifacts directory is at <team_root>/artifacts/ in single-project
            # layout or at the project root level.  In multi-project layout (the
            # project is under projects/<name>/), the artifacts dir is at the same
            # level as tasks/ and requirements/ inside team_root.
            _artifacts_dir = Path(team_root) / "artifacts"
            _unresolved: list = []
            _doc_resolved_sources, _unresolved = _resolve_source_documents(
                _raw_source_docs, _artifacts_dir, project_name
            )
            if _unresolved:
                # Missing source files are a hard error: a clear, named failure
                # is required, not a silent skip.
                _missing_msg = ", ".join(repr(s) for s in _unresolved)
                _artifacts_path_str = str(_artifacts_dir)
                print(
                    f"[pm-materialize] ERROR: source_documents resolution failed — "
                    f"the following slugs could not be found in "
                    f"'{_artifacts_path_str}': {_missing_msg}. "
                    f"Ensure each named artifact exists in the artifacts/ directory "
                    f"before materializing this plan.",
                    file=sys.stderr,
                )
                sys.exit(1)
            print(
                f"[pm-materialize] Source documents resolved "
                f"({len(_doc_resolved_sources)}): " + ", ".join(_doc_resolved_sources),
                file=sys.stderr,
            )
        else:
            print(
                "[pm-materialize] Source documents: none (start-fresh path)",
                file=sys.stderr,
            )

        _doc_base_seq = start_seq + len(tasks)
        # Resolve project.cfg path for the review_agent_configured predicate.
        # Prefer project.cfg (lowercase); fall back to PROJECT.cfg if absent.
        # The predicate is True iff the project declares review_agent in project.cfg.
        _tr = Path(team_root)
        _doc_cfg_path = (_tr / "project.cfg") if (_tr / "project.cfg").is_file() else (_tr / "PROJECT.cfg")
        synthetic = inject_document_workflow_tasks(
            tasks,
            workflow_def=_workflow_def,
            sections=_doc_sections,
            date_str=date_str,
            base_seq=_doc_base_seq,
            owner=args.owner,
            target_version=target_version,
            project_cfg_path=_doc_cfg_path,
            artifact_name=_doc_artifact_name,
            resolved_source_paths=_doc_resolved_sources,
            bundled_item_paths=listed_bundled_item_paths(requirements_path),
        )
        if synthetic:
            _labels = [t["task_id"] for t in synthetic]
            print(
                f"[pm-materialize] Injected {len(synthetic)} {workflow_type} workflow tasks: " f"{', '.join(_labels)}",
                file=sys.stderr,
            )

        # Invariant assertion: document workflow must have open-doc and finalize bookends.
        _doc_open_present = any(t.get("_prose_open_doc") for t in tasks)
        _doc_finalize_present = any(t.get("_prose_finalize") for t in tasks)
        if not _doc_open_present or not _doc_finalize_present:
            print(
                f"[pm-materialize] ERROR: {workflow_type} workflow bookend invariant violated — "
                "open-doc and/or finalize missing after injection. "
                f"open_doc_present={_doc_open_present} finalize_present={_doc_finalize_present}",
                file=sys.stderr,
            )
            sys.exit(1)

    elif workflow_type == "feature":
        # Determine git_repo from the first task that has one (or "none")
        plan_git_repo = "none"
        for t in tasks:
            gr = normalize_workspace_value(t.get("git_repo"))
            if gr.lower() != "none":
                plan_git_repo = gr
                break

        feature_base_seq = start_seq + len(tasks)
        synthetic = inject_feature_workflow_tasks(
            tasks,
            source_branch=feature_source_branch,
            test_required=test_required,
            parent_branch=parent_branch,
            date_str=date_str,
            base_seq=feature_base_seq,
            owner=args.owner,
            git_repo=plan_git_repo,
            git_remote=_resolve_git_remote_name(team_root),
            branch_prefix=_resolve_branch_prefix(team_root),
        )
        if synthetic:
            _labels = [t["task_id"] for t in synthetic]
            print(
                f"[pm-materialize] Injected {len(synthetic)} feature workflow tasks: " f"{', '.join(_labels)}",
                file=sys.stderr,
            )
    else:
        # All other workflow types (e.g. release, testing-only, custom plugins).
        #
        # Derive graph shape from the plugin's declared capabilities rather than
        # hardcoding the release-shaped bookend pattern unconditionally.  This is
        # the engine-queries-capabilities invariant (B39→B42→B45→B47→B51).
        #
        # Gate: emit CM bookends only when the plugin declares:
        #   git_mode = rw   AND   finalize in {tag, publish}
        # This matches exactly the release-lifecycle shape.  Plugins that declare
        # git_mode=ro (testing-only) or finalize=report never need CM bookends.
        #
        # When the manifest is not found (empty _wf_caps), _workflow_requires_cm_bookends
        # returns True — the conservative fallback preserves the previous behavior
        # for custom plugins that predate the manifest contract.
        _emit_cm_bookends = _workflow_requires_cm_bookends(_wf_caps)
        print(
            f"[pm-materialize] Capability check: emit_cm_bookends={_emit_cm_bookends} "
            f"(git_mode={_wf_caps.get('git_mode', '?')!r} "
            f"finalize={_wf_caps.get('finalize', '?')!r})",
            file=sys.stderr,
        )

        # Determine the git_repo from the first task that has one (or "none")
        plan_git_repo = "none"
        for t in tasks:
            gr = normalize_workspace_value(t.get("git_repo"))
            if gr.lower() != "none":
                plan_git_repo = gr
                break

        if _emit_cm_bookends:
            # Release-lifecycle shape: CM-open-rc at position 1 and CM-release at
            # the final position.  When target_version is "none" (PM omitted it),
            # use "unversioned" as a fallback label so bookends are still created
            # and the invariant holds.  A warning is emitted so the operator knows
            # the plan is missing a version tag.
            if target_version.lower() == "none":
                print(
                    "[pm-materialize] WARNING: release-lifecycle workflow has "
                    "target_version='none'. CM bookends will still be injected "
                    "using 'unversioned' as the version label. PM should include "
                    "target_version in the plan JSON for a properly named release.",
                    file=sys.stderr,
                )
                effective_version = "unversioned"
            else:
                effective_version = target_version

            cm_base_seq = start_seq + len(tasks)
            synthetic = inject_cm_bookends(
                tasks,
                target_version=effective_version,
                date_str=date_str,
                base_seq=cm_base_seq,
                owner=args.owner,
                git_repo=plan_git_repo,
                human_approval_required=human_approval_required,
                test_required=test_required,
                git_remote=_resolve_git_remote_name(team_root),
            )
            if synthetic:
                _har_norm = (human_approval_required or "auto").strip().lower()
                if not test_required:
                    _bookend_label = "CM-open, CM-release"
                elif _har_norm == "required":
                    _bookend_label = "CM-open, TESTER, HUMAN-APPROVE, CM-release"
                else:
                    _bookend_label = "CM-open, TESTER, CM-release"
                print(
                    f"[pm-materialize] Injected {len(synthetic)} bookend tasks" f" ({_bookend_label})",
                    file=sys.stderr,
                )

            # Invariant assertion: verify bookends were actually injected.
            # This catches any future regression where inject_cm_bookends silently
            # returns without adding the required tasks.
            _cm_open_present = any(t.get("_synthetic") and t.get("cm_operation") == "open-rc" for t in tasks)
            _cm_release_present = any(t.get("_synthetic") and t.get("cm_operation") == "release" for t in tasks)
            if not _cm_open_present or not _cm_release_present:
                print(
                    "[pm-materialize] ERROR: release-lifecycle bookend invariant violated — "
                    "CM-open-rc and/or CM-release missing after injection. "
                    f"cm_open_present={_cm_open_present} "
                    f"cm_release_present={_cm_release_present}",
                    file=sys.stderr,
                )
                sys.exit(1)
        else:
            # Non-CM workflow (e.g. testing-only with finalize=report): no CM bookends.
            # Inject a standalone TESTER task when test_required=True so verification
            # still runs and the terminal task carries the finalize responsibility.
            _finalize_mode = _wf_caps.get("finalize", "report")
            if test_required:
                simple_tester_base_seq = start_seq + len(tasks)
                synthetic = inject_simple_tester_task(
                    tasks,
                    date_str=date_str,
                    base_seq=simple_tester_base_seq,
                    owner=args.owner,
                    git_repo=plan_git_repo,
                    target_version=target_version,
                    finalize_mode=_finalize_mode,
                )
                if synthetic:
                    print(
                        f"[pm-materialize] Injected {len(synthetic)} simple tester task(s) "
                        f"(finalize_mode={_finalize_mode!r}, no CM bookends)",
                        file=sys.stderr,
                    )
            else:
                print(
                    f"[pm-materialize] Non-CM workflow with test_required=False: "
                    "no TESTER and no CM bookends injected.",
                    file=sys.stderr,
                )

    # Step 4: separate synthetic bookend tasks from work tasks, order work tasks,
    # then re-assemble in the correct bookend order.
    #
    # release-lifecycle (emit_cm_bookends=True):
    #   [CM-open] + [ordered work tasks] + [TESTER] + [HUMAN-APPROVE] + [CM-release]
    # non-CM workflow (emit_cm_bookends=False, e.g. testing-only with finalize=report):
    #   [ordered work tasks] + [TESTER (if test_required)]
    # feature workflow (shared-branch decomposition mode):
    #   [create-shared-branch] + [ordered work tasks] + [TESTER (if test_required)]
    # document workflow:
    #   tasks list is already fully assembled in pipeline order by
    #   inject_document_workflow_tasks() — use it directly without re-ordering.
    #
    # Synthetic tasks already have prerequisite_ids set; work tasks need
    # their sequence-number deps resolved after topological ordering.
    cm_open_tasks = [t for t in tasks if t.get("_synthetic") and t.get("cm_operation") == "open-rc"]
    tester_tasks = [t for t in tasks if t.get("_tester") and not t.get("_doc_review")]
    human_approve_tasks = [t for t in tasks if t.get("_human_approve")]
    cm_release_tasks = [t for t in tasks if t.get("_synthetic") and t.get("cm_operation") == "release"]
    create_branch_tasks = [t for t in tasks if t.get("_create_shared_branch")]
    feature_tasks = [t for t in tasks if not t.get("_synthetic")]

    ordered_features = topological_order(feature_tasks)

    # Step 5: resolve prerequisite sequence numbers to task IDs for work tasks.
    # Unresolvable depends_on entries are kept for the graph check below.
    _unresolved_depends_on = resolve_prerequisites(ordered_features)

    # Final ordered list depends on workflow type.
    if workflow_type == "document":
        # document: fully assembled by inject_document_workflow_tasks() — use as-is.
        ordered_tasks = list(tasks)
    elif workflow_type == "feature":
        # shared-branch decomposition mode: create-shared-branch, work tasks, TESTER (if injected)
        ordered_tasks = create_branch_tasks + ordered_features + tester_tasks
    else:
        # release: CM-open, work tasks, TESTER, HUMAN-APPROVE, CM-release
        ordered_tasks = cm_open_tasks + ordered_features + tester_tasks + human_approve_tasks + cm_release_tasks

    # Step 3b: fail-closed dedupe pass — runs BEFORE any task folder is written,
    # scoped to THIS single materialization (one project + target_version, since
    # a single materializer invocation never spans more than one of either).
    # Catches a wobbling/context-degraded PM subagent that re-emits tasks it
    # already produced in the same plan JSON: a second TESTER-verify
    # task, a second CM open-rc or CM release task, or a near-duplicate worker
    # task with the same role and (slug-normalized) identity as one already
    # kept. Cross-decompose collision detection (Approach B, existing_role_slugs
    # further below) is unaffected — this pass only compares tasks against each
    # other within ordered_tasks, never against tasks already on disk.
    #
    # emit_cm_bookends is threaded through so the TESTER-verify chain-closer
    # bucket (at most one TESTER task per materialization) only applies to
    # workflows with a single legitimate TESTER closer (release-shaped, CM
    # bookends). Workflows without CM bookends (testing-only, feature,
    # document) route TESTER tasks through the generic (role, slug)
    # worker-dedup path instead, so distinct-purpose TESTER tasks survive
    # while same-slug re-emissions still collapse.
    _pre_dedupe_count = len(ordered_tasks)
    ordered_tasks, _dedupe_narrations, _dedupe_count = dedupe_materialization_tasks(
        ordered_tasks, emit_cm_bookends=_emit_cm_bookends
    )
    for _dedupe_line in _dedupe_narrations:
        print(f"[pm-materialize] {_dedupe_line}", file=sys.stderr)
    print(
        f"[pm-materialize] Dedupe: {_dedupe_count} duplicate task(s) skipped "
        f"({_pre_dedupe_count} emitted -> {len(ordered_tasks)} kept) in this materialization.",
        file=sys.stderr,
    )
    # Step 0b asked about the plan as PM wrote it; ask again about the plan's
    # own tickets that are written, since the dedupe step may have dropped the
    # only ticket naming an item. The tickets the workflow adds itself are left
    # out, and a document plan covers its items through its writer tickets.
    if workflow_type not in _fully_synthetic_workflows:
        _kept_plan_tickets = [_task for _task in ordered_tasks if not _task.get("_synthetic")]
        _uncovered = uncovered_bundled_items({"tasks": _kept_plan_tickets}, requirements_path, _plan_intake)
        if _uncovered:
            refuse_uncovered_bundled_items(_uncovered, plan_path, requirements_path, team_root)

    # Step 3c: fail-closed graph check on the final task list, before any
    # folder is written. A self-reference or a cycle can never be promoted
    # out of WAITING, and an unresolved depends_on lets a task run before the
    # work it waits for; either way the RC could never close cleanly.
    _graph_problems = validate_task_graph(ordered_tasks, _unresolved_depends_on)
    if _graph_problems:
        _plan_abs = plan_path.resolve()
        # BLOCK-WORTHY: writing this graph would leave tasks that can never
        # leave WAITING (or that run out of order) and an RC that can never
        # close; nothing has been written when this fires.
        _emit_error_contract(
            "materialize.task-graph-invalid",
            f"pm_materialize refused {_plan_abs}: the task graph has "
            f"{len(_graph_problems)} defect(s) — " + "; ".join(_graph_problems) + ". No task folder was written.",
            f"Fix depends_on in {_plan_abs} so every entry names another task's "
            f"sequence and no tasks wait on each other, then re-run: python3 "
            f"{Path(__file__).resolve()} {_plan_abs} --team-root {team_root}",
        )
        # CENSUS-ANCHOR: pm-materialize-02
        sys.exit(1)

    # Step 3d: every minted ID keeps a sequence the canonical shape accepts.
    _overflow_ids = sequence_overflow_ids(ordered_tasks)
    if _overflow_ids:
        _plan_abs = plan_path.resolve()
        # BLOCK-WORTHY: an invariant by design -- an ID past sequence 999999
        # fails the canonical task-ID shape, so its task would be queued and
        # never dispatched; nothing has been written when this fires.
        _emit_error_contract(
            "materialize.task-sequence-exhausted",
            f"pm_materialize refused {_plan_abs}: {len(_overflow_ids)} task ID(s) would carry a "
            f"sequence above {TASK_SEQUENCE_MAX}, the highest the canonical task-ID shape accepts "
            f"on one UTC day — {', '.join(_overflow_ids[:3])}. No task folder was written.",
            f"Re-run after 00:00 UTC, when the sequence starts again at 001: python3 "
            f"{Path(__file__).resolve()} {_plan_abs} --team-root {team_root}",
        )
        # CENSUS-ANCHOR: pm-materialize-06
        sys.exit(1)

    # Step 4a: default-fill plan-level source_branch onto every ticket that lacks one.
    # This ensures tickets emitted by PM without an explicit source_branch (including
    # synthetic TESTER tasks created with "source_branch": "none") inherit the plan's
    # shared source ref.  Per-ticket explicit values are never overwritten.  A
    # feature plan's default is its shared branch, the active RC included when
    # neither the plan nor the requirement names one.
    _effective_plan_sb = feature_source_branch
    if _effective_plan_sb:
        _sb_updated = _propagate_plan_source_branch(ordered_tasks, _effective_plan_sb)
        print(
            f"[pm-materialize] SOURCE-REF PROPAGATION: filled plan source_branch "
            f"'{_effective_plan_sb}' onto {_sb_updated} ticket(s) that lacked an explicit value.",
            file=sys.stderr,
        )
    else:
        print(
            "[pm-materialize] SOURCE-REF PROPAGATION: no plan-level source_branch resolved; "
            "per-ticket values used as-is.",
            file=sys.stderr,
        )

    # Step 4b: fail-closed guard — refuse to write any task folders when a
    # worktree-requiring role (e.g. TESTER) still has no resolvable source ref.
    # This fires BEFORE create_task_folder so no partial output is written.
    _validate_source_ref_for_worktree_roles(ordered_tasks, _wf_caps, workflow_type)

    # Post-guard invariant: snapshot the task count after all injection (Step 3)
    # and source-ref transformations (Step 4a/4b) have completed.  The count is
    # verified immediately before folder creation to ensure no ticket-synthesis
    # mutation occurs between the guard and create_task_folder.  Any code path
    # that appends, removes, or replaces tasks in ordered_tasks after this point
    # bypasses the source-ref propagation and guard, and will be caught here.
    _guard_task_count = len(ordered_tasks)

    print(f"[pm-materialize] Materializing {len(ordered_tasks)} tasks into {team_root}/tasks/", file=sys.stderr)
    print(f"[pm-materialize] Owner: {args.owner}", file=sys.stderr)
    print(f"[pm-materialize] Project: {project_name}", file=sys.stderr)

    # Approach B: collect existing (role, slug) pairs before materializing any tasks.
    # This set is passed to create_task_folder and updated as new tasks are created,
    # so the dedup check works both for pre-existing tasks and tasks created earlier
    # in the same materialization run.
    existing_role_slugs = collect_existing_role_slugs(tasks_root)
    print(
        f"[pm-materialize] Found {len(existing_role_slugs)} existing (role, slug) pairs for dedup check.",
        file=sys.stderr,
    )

    # recycle_map accumulates {old_task_id -> new_task_id} for every Option A
    # (rename) decision so apply_rename_map_globally can fix cross-task
    # prerequisite references after all folder operations complete.
    recycle_map: dict = {}
    # option_b_blocked tracks whether any task triggered Option B (active collision).
    # When True, the materializer exits non-zero after writing all possible tasks,
    # so the PM task itself can go BLOCKED.
    option_b_blocked = False

    # Enforce the post-guard invariant: ordered_tasks must not have been mutated
    # since the snapshot taken immediately after Step 4b.  A mismatch means a
    # ticket was added or removed after source-ref propagation and the guard ran,
    # which would allow an uninspected ticket to reach create_task_folder.
    if len(ordered_tasks) != _guard_task_count:
        print(
            f"[pm-materialize] ERROR: post-guard invariant violated — ordered_tasks "
            f"length changed from {_guard_task_count} (after Step 4b) to "
            f"{len(ordered_tasks)} (before folder creation). "
            "No ticket-synthesis mutation is permitted between Step 4b and "
            "create_task_folder. Check for injectors or list mutations added "
            "after the source-ref guard.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Step 4d: resume an unfinished run of this same plan.  Its journal lists
    # the task IDs that run wrote (or was about to write); each task takes the
    # recorded ID of the same role and slug, so its folder -- whatever state it
    # has reached since -- is adopted rather than duplicated or collided with,
    # and a folder the run never reached is created under the recorded name.
    # A task of the same role and slug from any other plan is not in the
    # journal and goes through the collision rules below as before.
    # A canceled run is not resumed: when every ticket of the journal that has
    # a folder reads WONT-DO, the plan is written anew under fresh IDs and the
    # take-over of WONT-DO folders in create_task_folder gives those folders
    # to it. A journal none of whose tickets has a folder is resumed.
    _journal_ids = read_materialization_journal(plan_dir, plan_hash)
    _journal_states = [get_task_state(tasks_root / tid).upper() for tid in _journal_ids if (tasks_root / tid).is_dir()]
    if _journal_states and all(state == "WONT-DO" for state in _journal_states):
        print(
            f"[pm-materialize] Not resuming the unfinished materialization of this plan "
            f"({journal_path(plan_dir, plan_hash).name}): every ticket it wrote is WONT-DO; "
            f"the plan is written anew.",
            file=sys.stderr,
        )
        _journal_ids = []
    if _journal_ids:
        _adopted = adopt_journal_task_ids(ordered_tasks, _journal_ids)
        print(
            f"[pm-materialize] Resuming an unfinished materialization of this plan "
            f"({journal_path(plan_dir, plan_hash).name}, {len(_journal_ids)} task ID(s)): "
            f"{len(_adopted)} task(s) take their recorded ID.",
            file=sys.stderr,
        )

    # Step 4e: an unfinished run of another plan of this version (a session
    # stopped half way, then wrote its plan anew; a PM task reset or deleted
    # after such a stop; another PM task of the version) is replaced by this
    # plan when none of its tickets has started. Only found here; its tickets
    # are retired after the collision check below, so a refused plan leaves
    # them as they are.
    _replaced_runs = unfinished_runs_of_other_plans(plan_dir, plan_hash, tasks_root)
    _replaced_ids = [task_id for _journal, ids in _replaced_runs for task_id in ids]
    for _journal, _ids in _replaced_runs:
        print(
            f"[pm-materialize] {'Would replace' if args.dry_run else 'Replacing'} an unfinished run of another "
            f"plan of this version ({_journal.parent.parent.name}/{_journal.parent.name}/{_journal.name}); "
            f"no ticket of it has started. "
            f"Ticket(s) to retire: {', '.join(_ids) or 'none'}.",
            file=sys.stderr,
        )

    # Step 4f: a plan is written whole or not at all. Every ticket that collides
    # with an unfinished task of the same role and slug is named here, before
    # the first write; --dry-run gives the same answer.
    _collisions = role_slug_collisions(ordered_tasks, tasks_root, retiring=frozenset(_replaced_ids))
    if _collisions:
        _plan_abs = plan_path.resolve()
        _req_arg = f" --requirements-path {requirements_path}" if requirements_path.lower() != "none" else ""
        # BLOCK-WORTHY: writing the rest of the plan would queue a release
        # missing a ticket, with tasks waiting for one that is never created;
        # nothing has been written when this fires.
        _emit_error_contract(
            "materialize.role-slug-collision",
            f"pm_materialize refused {_plan_abs}: {len(_collisions)} ticket(s) collide with an unfinished "
            f"task of the same role and slug — "
            + "; ".join(f"{new} with {old} (state: {state})" for new, old, state in _collisions)
            + ". No task folder was written.",
            f"Wait until {_collisions[0][1]} and every other task named above is DONE or WONT-DO, then re-run: "
            f"python3 {Path(__file__).resolve()} {_plan_abs} --team-root {team_root}{_req_arg}",
        )
        # CENSUS-ANCHOR: pm-materialize-08
        sys.exit(1)
    if args.dry_run:
        for _task_id in _replaced_ids:
            print(f"[dry-run] Would retire {_task_id} (WONT-DO): this plan replaces the unfinished run it belongs to")
        for _journal, _ids in _replaced_runs:
            for _gate_id in journal_gate_ids(_journal):
                print(f"[dry-run] Would retire approval gate {_gate_id} (## Retired, State kept) with its run")
        existing_role_slugs -= {task_identity(_task_id) for _task_id in _replaced_ids}
    elif _replaced_runs:
        try:
            _retired = retire_unfinished_runs(
                _replaced_runs,
                team_root,
                tasks_root,
                note=f"Replaced by a new plan of {plan_dir.parent.name}; the run that created it never finished.",
            )
        except _OpsError as _retire_error:
            _plan_abs = plan_path.resolve()
            # BLOCK-WORTHY: taking over a ticket of the unfinished run that
            # could not be retired would collide with it part way through the
            # plan; no task folder has been written when this fires, and the
            # run's journal stays, so a re-run retries.
            _emit_error_contract(
                getattr(_retire_error, "error", "materialize.unfinished-run-retire-failed"),
                f"pm_materialize stopped before writing any task folder for {_plan_abs}: retiring the "
                f"tickets of an unfinished run of another plan failed: "
                f"{getattr(_retire_error, 'message', _retire_error)}",
                f"Fix the cause, then re-run (tickets already retired stay retired): "
                f"python3 {Path(__file__).resolve()} {_plan_abs} --team-root {team_root}",
            )
            # CENSUS-ANCHOR: pm-materialize-09
            sys.exit(1)
        print(f"[pm-materialize] Retired {len(_retired)} ticket(s) of the replaced run(s).", file=sys.stderr)

    # Step 4g: record the plan's needs_operator and ride_along entries, after
    # every fail-closed check above and before the first task folder. Both
    # ops verbs are idempotent, so a re-run after a failure here repeats
    # nothing already written.
    if _plan_intake is not None and args.dry_run:
        for _item, _question in _plan_intake.needs_operator:
            print(f"[dry-run] Would set {_item} needs-operator: {_question}")
        for _bug in _plan_intake.ride_along:
            print(f"[dry-run] Would list {_bug.path.name} as a ride-along and set it running")
    elif _plan_intake is not None:
        try:
            for _line in apply_plan_intake_fields(_plan_intake):
                print(f"[pm-materialize] {_line}", file=sys.stderr)
        except _OpsError as _intake_error:
            _plan_abs = plan_path.resolve()
            # BLOCK-WORTHY: writing the tickets without the exclusions and
            # ride-alongs recorded would leave an excluded item with no
            # question and a ride-along that no requirement lists; no task
            # folder has been written when this fires.
            _emit_error_contract(
                getattr(_intake_error, "error", "materialize.plan_intake_write_failed"),
                f"pm_materialize stopped before writing any task folder for {_plan_abs}: "
                f"recording its needs_operator / ride_along entries failed: "
                f"{getattr(_intake_error, 'message', _intake_error)}",
                f"Fix the cause, then re-run (entries already recorded are left as they are): "
                f"python3 {Path(__file__).resolve()} {_plan_abs} --team-root {team_root}",
            )
            # CENSUS-ANCHOR: pm-materialize-04
            sys.exit(1)

    # A HUMAN-APPROVE gate belongs to one cut: claim this cut's gate id (a
    # fresh one when an earlier cut's gate holds the natural name) and point
    # the CM-release task at it before any folder is written.
    claim_human_approve_ids(ordered_tasks, tasks_root)

    # Record this plan's task IDs before the first folder is written, so a run
    # killed anywhere between here and the marker resumes under the same IDs.
    if not args.dry_run:
        write_materialization_journal(plan_dir, plan_hash, [t["task_id"] for t in ordered_tasks])

    created_tasks = []
    for task in ordered_tasks:
        # HUMAN-APPROVE tasks get a specialized README explaining the gate mechanism
        if task.get("_human_approve"):
            task_id = create_human_approve_folder(task, team_root, dry_run=args.dry_run, tasks_root=str(tasks_root))
            created_tasks.append(task)
        else:
            task_id = create_task_folder(
                task,
                team_root,
                dry_run=args.dry_run,
                release_version=target_version,
                requirements_path=requirements_path,
                existing_role_slugs=existing_role_slugs,
                workflow_type=workflow_type,
                tasks_root=str(tasks_root),
                recycle_map=recycle_map,
                wf_caps=_wf_caps,
            )
            if task_id is None:
                # Option B: collision blocked this task — no folder, no queue entry.
                option_b_blocked = True
                print(
                    f"[pm-materialize] WARNING: task {task.get('task_id', '?')} skipped "
                    f"(Option B collision block) — no folder created, no queue entry written.",
                    file=sys.stderr,
                )
            else:
                # Task was created or recycled successfully — add to queue.
                created_tasks.append(task)

    # Apply the full rename map globally to fix cross-task prerequisite
    # references that still point at old (pre-recycle) task IDs.
    if recycle_map and not args.dry_run:
        print(
            f"[pm-materialize] INFO: applying rename map to cross-task prerequisite references "
            f"({len(recycle_map)} rename(s)): {list(recycle_map.items())}",
            file=sys.stderr,
        )
        apply_rename_map_globally(tasks_root, recycle_map)

    update_backlog(created_tasks, team_root, dry_run=args.dry_run)

    print(f"\n[pm-materialize] === DONE ===", file=sys.stderr)
    print(f"[pm-materialize] Tasks created: {len(created_tasks)}", file=sys.stderr)
    print(f"[pm-materialize] Duplicate tasks skipped (dedupe): {_dedupe_count}", file=sys.stderr)
    for i, task in enumerate(created_tasks, 1):
        print(f"[pm-materialize]   {i}. {task['task_id']}", file=sys.stderr)

    if option_b_blocked:
        # FATAL: a cancelled folder could not be taken over (every other
        # collision is refused whole before the first write, Step 4f).
        # The journal stays, so the re-run after the cause is fixed
        # adopts every folder this run wrote.  The marker is NOT written — it is a success receipt; a run with blocked
        # tasks is not a successful materialization.  Leaving the marker absent
        # ensures the operator can fix the collision and re-materialize without
        # first manually removing a stale marker.
        print(
            "\n[pm-materialize] FATAL: one or more tasks were blocked by active (role, slug) "
            "collisions (Option B). Materialization is incomplete. "
            "Resolve the active colliding tasks (bring them to DONE or WONT-DO) "
            "and re-materialize.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Approach A: write marker file only after a fully-successful materialization
    # so subsequent invocations with the same plan content are detected and skipped.
    # The marker is a success receipt — written here, after all task folders, queue
    # entries, and rename-map rewrites have landed, and only when no Option B block
    # occurred.  Every FATAL exit path above returns before reaching this point,
    # ensuring no partial marker is left behind.
    if not args.dry_run:
        materialized_ids = [t["task_id"] for t in created_tasks]
        marker = write_marker_file(plan_dir, plan_hash, materialized_ids)
        print(f"[pm-materialize] Marker file written: {marker}", file=sys.stderr)
        # The journal is only needed while the run is unfinished.
        journal_path(plan_dir, plan_hash).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
