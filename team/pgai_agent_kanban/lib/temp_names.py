"""
temp_names.py -- the one list of every temp name the kanban creates.

Each entry of :data:`TEMP_NAMES` names one top-level entry the kanban's
scripts and runners make under the framework temp root
(:func:`pgai_agent_kanban.lib.temp_root.resolve_temp_root`) or under a
project subtree (``<temp root>/projects/<name>``): its pattern, the file
that creates it, its class and its age rule. The temp purge's planner
reads the class and the age rule; the name-list lint compares the
patterns with the names it derives from the code.

Classes
-------
``self``
    The creator removes it when its run ends; the purge takes what a
    killed run left.
``purge``
    Left in place by its creator for the purge to remove.
``container``
    A long-lived folder whose entries are swept, never the folder itself
    (``worktrees``, ``wakeup``, ``token_capture``, ``detached``,
    ``test-runs``). Which
    entries go is the planner's rule for each container; the age rule is
    the one that applies to the entries.
``keep``
    Never removed. Its age rule is never applied.

Age rule
--------
``age_days`` -- an entry is old once that many days have passed since the
newest modification time of the entry and everything under it.
:data:`DEFAULT_AGE_DAYS` (1) unless the entry says otherwise.

Matching
--------
A top-level name matches a pattern by an exact string match, or, when the
pattern holds ``*``, ``?`` or ``[``, by a shell glob match against the whole
name (``*`` matches any run of characters, dots included) -- bash's
``[[ name == pattern ]]``.
:func:`lookup` tries every exact match first, then the globs in table
order, so a fixed name is never answered by a broader glob.

Creators
--------
``creator`` is the repository path of the file that makes the name, or
:data:`DECLARED` when nothing in the code the name-list lint follows makes
it today -- a name an earlier release or a test harness left, one a
script writes into a folder that only defaults to the temp root, or one a
script reaches through a path it builds itself -- which stays on the list
so the purge still removes it. ``note`` says where such
a name comes from.

Variable-name sites
-------------------
:data:`VARIABLE_NAME_SITES` lists the creator call sites whose name is
built from a variable on purpose, each with the reason every name it can
make is accounted for. The name-list lint accepts such a site instead of
reporting it ``unresolved``; the site is matched by its file and its
command text, so any other variable-name call -- in the same file or not
-- is still reported. One entry accepts one call site: when its file
holds the same command more than once, the entry accepts the one on the
lowest line and each further copy is still reported.

Provider session folders (``claude-*``, ``codex-*``, ``gemini-*``,
:data:`PROVIDER_SESSION_PATTERNS`) are never listed: an unlisted name is
never removed outside a project subtree, and that absence is their fence.
Agent-made ``sandbox-*`` and ``tester*-*`` folders stay unlisted too.

This module is data and matching only: it walks no directory and removes
nothing.

Public API:
    SELF, PURGE, CONTAINER, KEEP, CLASSES, UNLISTED
    DEFAULT_AGE_DAYS, DECLARED, PROVIDER_SESSION_PATTERNS
    TempName, VariableSite
    TEMP_NAMES, VARIABLE_NAME_SITES
    pattern_matches(pattern, name) -> bool
    lookup(name) -> TempName | None
    name_class(name) -> str
"""

from __future__ import annotations

import dataclasses
import datetime
import fnmatch

__all__ = [
    "CLASSES",
    "CONTAINER",
    "DECLARED",
    "DEFAULT_AGE_DAYS",
    "KEEP",
    "PROVIDER_SESSION_PATTERNS",
    "PURGE",
    "SELF",
    "TEMP_NAMES",
    "UNLISTED",
    "VARIABLE_NAME_SITES",
    "TempName",
    "VariableSite",
    "lookup",
    "name_class",
    "pattern_matches",
]

#: The creator removes it when its run ends; the purge takes what a killed run left.
SELF = "self"
#: Left by its creator for the purge.
PURGE = "purge"
#: A long-lived folder whose entries are swept, never the folder itself.
CONTAINER = "container"
#: Never removed.
KEEP = "keep"
#: Every class an entry may carry.
CLASSES = (SELF, PURGE, CONTAINER, KEEP)
#: What :func:`name_class` answers for a name no entry matches.
UNLISTED = "unlisted"

#: The age rule of an entry that names none.
DEFAULT_AGE_DAYS = 1
#: The ``creator`` of a name nothing in the code makes today.
DECLARED = "declared"
#: Provider CLI session folders: never on the list, so never matched.
PROVIDER_SESSION_PATTERNS = ("claude-*", "codex-*", "gemini-*")

_GLOB_CHARS = frozenset("*?[")


@dataclasses.dataclass(frozen=True)
class TempName:
    """One top-level temp name: its pattern, creator, class and age rule."""

    pattern: str
    creator: str
    temp_class: str
    age_days: int = DEFAULT_AGE_DAYS
    note: str = ""

    @property
    def is_glob(self) -> bool:
        """True when the pattern holds a glob character and matches as a glob."""
        return _is_glob(self.pattern)

    @property
    def declared(self) -> bool:
        """True when nothing in the code makes this name today."""
        return self.creator == DECLARED

    @property
    def max_age(self) -> datetime.timedelta:
        """The age rule as a duration."""
        return datetime.timedelta(days=self.age_days)


@dataclasses.dataclass(frozen=True)
class VariableSite:
    """A creator call site whose temp name comes from a variable by design.

    ``file`` is the repository path of the script or module, ``statement``
    the command the site is on (comment dropped, ``\\`` continuations
    joined; runs of whitespace compare as one space), and ``reason`` why
    every name the site can make is accounted for.
    """

    file: str
    statement: str
    reason: str


def _entry(
    pattern: str, creator: str, temp_class: str, note: str = "", *, age_days: int = DEFAULT_AGE_DAYS
) -> TempName:
    return TempName(pattern=pattern, creator=creator, temp_class=temp_class, age_days=age_days, note=note)


_GATED_UNIT = "team/scripts/run-unit-tests.sh"
_GATED_INTEGRATION = "team/scripts/run-integration-tests.sh"
_CODEGRAPH = "team/scripts/lib/wake_driver_codegraph.sh"
_EVENT_BAND = "team/scripts/dashboard/event-band.sh"
_API_OPERATIONS = "team/pgai_agent_kanban/api/routers/operations.py"
#: The note of each fixed name team/scripts/run-gated-suites.sh writes in its
#: --out-dir. That folder defaults to the temp root through a variable the
#: name-list lint does not follow, so these entries are DECLARED.
_GATED_SUITES_OUT_DIR = (
    "made by team/scripts/run-gated-suites.sh in its --out-dir, the temp root by default; "
    "left for the next run, which removes it at start"
)

#: Every temp name the kanban creates, sorted by pattern within each group.
TEMP_NAMES: tuple[TempName, ...] = (
    # --- Containers: the planner sweeps their entries, never the folder. ---
    _entry(
        "detached",
        "team/pgai_agent_kanban/lib/detached_run.py",
        CONTAINER,
        "detached/<task>/<name>/ job folders, kept while the supervisor or job group leader lives",
    ),
    _entry(
        "test-runs",
        "team/scripts/lib/gated_runner_lint.sh",
        CONTAINER,
        "unit-test scratch roots, test-runs/pgai-test-run.*, each removed once older than the age rule "
        "while its runner has ended and no process works inside it",
    ),
    _entry(
        "token_capture",
        "team/scripts/lib/wake_driver_invoke.sh",
        CONTAINER,
        "per-dispatch raw_output.* and result_text.* captures",
    ),
    _entry(
        "wakeup",
        DECLARED,
        CONTAINER,
        "the stop file's old default folder (wakeup/stop), made by the operator; its stop file is kept",
    ),
    _entry(
        "worktrees",
        "team/scripts/lib/worktree.sh",
        CONTAINER,
        "worktrees/<task>, kept while the task is WORKING, BLOCKED or TESTING",
    ),
    # --- Keep: never removed. ---
    _entry(
        ".kanban-root",
        DECLARED,
        KEEP,
        "a project subtree's owner marker, naming the install that made it (kanban root and install id); written by "
        "pgai_project_temp_dir (team/scripts/lib/temp.sh, which the name-list lint reads for joins only)",
    ),
    _entry("api", "team/scripts/api-server.sh", KEEP, "the running API server's log"),
    _entry(
        "doc",
        "team/scripts/cm/open-doc.sh",
        KEEP,
        "a project's document-release working area, open-doc.sh to finalize.sh",
    ),
    _entry(
        "projects",
        "team/scripts/lib/temp.sh",
        KEEP,
        "the parent of the project subtrees (pgai_project_temp_dir); each subtree is swept on its own",
    ),
    _entry(
        "provider_claude",
        "team/scripts/lib/provider_claude.sh",
        KEEP,
        "the claude provider's memos: the CLI version a model needs and per-task dispatch refusals",
    ),
    _entry(
        "provider_codex",
        "team/scripts/lib/provider_codex.sh",
        KEEP,
        "the codex provider's model-preflight pass memos, trusted for their TTL",
    ),
    # --- Removed by the creator at the end of its run. ---
    _entry(".leaked-listener-scan.*", "team/scripts/overwatch-sweep.sh", SELF),
    _entry("atomic_write_probe.*", "team/scripts/lib/atomic_write.sh", SELF),
    _entry("blocked_task_guard_verify.*", "team/scripts/verify-blocked-task-guard.sh", SELF),
    _entry(
        "canary-subagent-prompt-*",
        "team/pgai_agent_kanban/lib/subagent_prompt_canary.py",
        SELF,
        "the subagent-prompt canary's stack-like nonce file",
    ),
    _entry("cl_buf_*", "team/scripts/lib/cm/release_notes.sh", SELF, "the release's changelog render buffer"),
    _entry(
        "cleanup-logs-result-tally.*",
        "team/scripts/cleanup/cleanup_logs.sh",
        SELF,
        "the item counts its log bounds and temp purge add to its result line",
    ),
    _entry(
        "cleanup-result-tally.*",
        "team/scripts/cleanup/cleanup.sh",
        SELF,
        "the item counts a project-less run's per-project runs add to its result line",
    ),
    _entry("cleanup-temp-sweep.*", "team/scripts/cleanup/cleanup.sh", SELF, "a project-less run's one-sweep record"),
    _entry(
        "cleanup-unregistered-sweep.*",
        "team/scripts/cleanup/cleanup.sh",
        SELF,
        "a project-less run's record of the one unregistered-project sweep",
    ),
    _entry("cm-release-decide-only.*", "team/scripts/lib/cm/release_decide_only.sh", SELF),
    _entry(
        "cm-release-hook.*",
        "team/scripts/lib/cm_release_hooks.sh",
        SELF,
        "a release hook copied from the RC branch, used while that release runs",
    ),
    _entry(
        "cold-lane-output.*",
        "team/scripts/run-cold-build-tests.sh",
        SELF,
        "the cold-build lane's copy of pytest's output, read for its closing line",
    ),
    _entry("collect_traces*", "team/scripts/collect-reasoning-traces.sh", SELF),
    _entry("config-key-render-*", "team/scripts/lint_config_key_coverage.py", SELF),
    _entry("container-build.*", "team/scripts/container-build.sh", SELF),
    _entry("container-down.*", "team/scripts/container-down.sh", SELF),
    _entry("container-shell.*", "team/scripts/container-shell.sh", SELF),
    _entry("container-status.*", "team/scripts/container-status.sh", SELF),
    _entry("container-up.*", "team/scripts/container-up.sh", SELF),
    _entry("crontab_resolved.*", "team/scripts/install-crontab.sh", SELF),
    _entry(
        "deep_verify_ledger_read_err.*",
        "team/scripts/deep-verify.sh",
        SELF,
        "a scheduled run's error output from reading the latest deep-verify ledger record",
    ),
    _entry("deep_verify_mode_stderr.*", "team/scripts/deep-verify.sh", SELF),
    _entry(
        "deep_verify_resolution.*", "team/scripts/deep-verify.sh", SELF, "a scheduled run's held hook-resolution line"
    ),
    _entry(
        "deep_verify_scheduled_args.*",
        "team/scripts/deep-verify.sh",
        SELF,
        "a scheduled run's [hooks] deep_verify_scheduled_args, split into words",
    ),
    _entry(
        "deep_verify_scheduled_args_err.*",
        "team/scripts/deep-verify.sh",
        SELF,
        "the split's error output for [hooks] deep_verify_scheduled_args",
    ),
    _entry("defer_posture_capture.*", "team/scripts/lib/defer_posture.sh", SELF),
    _entry("defer_scope_resolve.*", "team/scripts/dashboard/lib/defer_scope.sh", SELF),
    _entry("disc_*", "team/scripts/lib/discovery_items.sh", SELF, "discovery's disc_rejected.* files"),
    _entry("done_linger_stamp.*", "team/scripts/lib/wake_done_linger.sh", SELF),
    _entry("e2e.*", "team/scripts/lib/overwatch-checks/run-e2e.sh", SELF),
    _entry("event-band-render.*", _EVENT_BAND, SELF),
    _entry("event-band-signal.*", _EVENT_BAND, SELF),
    _entry("event-band-sorted.*", _EVENT_BAND, SELF),
    _entry("event-band.*", _EVENT_BAND, SELF),
    _entry(
        "gated-output.*",
        "team/scripts/run-gated-tests.sh",
        SELF,
        "the docker-gated run's copy of pytest's output, read to count its skips",
    ),
    _entry(
        "git-index-*",
        "team/pgai_agent_kanban/codegraph/changes.py",
        SELF,
        "a change query's copy of the root's git index; made in the graph's cache folder, else the temp root",
    ),
    _entry("host_matrix.*", "team/scripts/run-three-host-matrix.sh", SELF),
    _entry(
        "install-pseudocron-merge.*",
        "team/scripts/install-pseudocron.sh",
        SELF,
        "a tier change's merged schedule, written before it replaces the live file",
    ),
    _entry(
        "listener_presuite_snapshot.*",
        _GATED_UNIT,
        SELF,
        "a gated runner's pre-suite snapshot, deleted once the post-suite checks have read it",
    ),
    _entry("log-filter-noise.*", "team/scripts/log-filter.sh", SELF),
    _entry("overwatch-bug-draft.*", "team/scripts/lib/overwatch_config.sh", SELF),
    _entry("perproject_devtree_gate_verify.*", "team/scripts/verify-perproject-devtree-gate.sh", SELF),
    _entry("perproject_devtree_verify.*", "team/scripts/verify-perproject-devtree.sh", SELF),
    _entry("pf_jsonl.*", "team/scripts/lib/provider_codex.sh", SELF),
    _entry(
        "pgai_call_ids.*",
        "team/scripts/lib/wake_driver_prompt_files.sh",
        SELF,
        "a dispatch's provider session ids, removed when the dispatch ends",
    ),
    _entry("pgai_codegraph_dispatch.*", _CODEGRAPH, SELF),
    _entry("pgai_codegraph_doc_list.*", _CODEGRAPH, SELF),
    _entry("pgai_codegraph_map.*", _CODEGRAPH, SELF),
    _entry("pgai_codegraph_pack.*", _CODEGRAPH, SELF),
    _entry("pgai_codegraph_targeted.*", _CODEGRAPH, SELF),
    _entry("pgai_invoke_exit.*", "team/scripts/lib/wake_driver_invoke.sh", SELF),
    _entry("po-agent.*", "team/scripts/po-agent.sh", SELF, "a PO session's scratch folder"),
    _entry("pre-merge-guard-*", "team/pgai_agent_kanban/testing/pre_merge.py", SELF),
    _entry("pre-merge-*", "team/pgai_agent_kanban/testing/pre_merge.py", SELF),
    _entry("projects_tmp.*", "team/scripts/lib/projects.sh", SELF),
    _entry(
        "sentinel_presuite_snapshot.*",
        _GATED_UNIT,
        SELF,
        "a gated runner's pre-suite snapshot, deleted once the post-suite checks have read it",
    ),
    _entry("smoke-stale-branches-*", "team/scripts/cleanup/test-stale-artifact-branches.sh", SELF),
    _entry(
        "summary-call.*",
        "team/scripts/lib/summary_model_call.sh",
        SELF,
        "one project-summary.sh --llm model call's scratch folder; a call ended by SIGKILL leaves it",
    ),
    _entry("targeted_lint_findings.*", "team/scripts/lib/gated_runner_lint.sh", SELF),
    _entry(
        "tests",
        DECLARED,
        SELF,
        "the test suites' scratch root, made by team/tests/conftest.py; the gated runners sweep it after a run",
    ),
    _entry(
        "tmp_cleanliness_snapshot.*",
        _GATED_UNIT,
        SELF,
        "a gated runner's pre-suite snapshot, deleted once the post-suite checks have read it",
    ),
    _entry("verify_config_loader.*", "team/scripts/verify-config-loader.sh", SELF),
    _entry("verify_install_policy", "team/scripts/verify-install-policy.sh", SELF),
    _entry("verify_order_independence.*", "team/scripts/verify-test-order-independence.sh", SELF),
    _entry("verify_quarantine_*", "team/verification/verify_quarantine_visibility.sh", SELF),
    _entry("version_resolve_clean_source.*", "team/scripts/lib/version_resolve.sh", SELF),
    _entry(
        "wake-idle-holds-*",
        "team/scripts/lib/wake_idle_stamp.sh",
        SELF,
        "a wake chain's hold-back report, wake-idle-holds-<agent>-<project>.<pid>, read and removed at chain end",
    ),
    _entry("wake_transition_status.*", "team/scripts/lib/wake_task_transition.sh", SELF),
    _entry("worktree_isolation_verify.*", "team/scripts/verify-worktree-isolation.sh", SELF),
    # --- Left for the purge. ---
    _entry(
        "*-notes-polish.patch", "team/scripts/cm/finalize-release.sh", PURGE, "<project>-<version>-notes-polish.patch"
    ),
    _entry("changelog_drift", "team/scripts/lib/overwatch-checks/check-changelog-drift.sh", PURGE),
    _entry("changelog_freshness", "team/scripts/lint_changelog_freshness.py", PURGE),
    _entry("coding-standards-audit-data.md", "team/scripts/audit_coding_standards.sh", PURGE),
    _entry("cold_build_now", _API_OPERATIONS, PURGE, "cold-build run logs started from the API"),
    _entry("coverage", "team/scripts/run-gated-suites.sh", PURGE),
    _entry(
        "crontab_seam", DECLARED, PURGE, "a fixed-name crontab seam folder; the gated runners make crontab_seam.* today"
    ),
    _entry("crontab_seam.*", _GATED_UNIT, PURGE, "the gated runners' fake-crontab seam"),
    _entry(
        "dashboard",
        DECLARED,
        PURGE,
        "the dashboard state's old folder; the dashboard keeps its state in <kanban root>/logs/dashboard",
    ),
    _entry(
        "dashboard-state",
        "team/scripts/dashboard/lib/state_dir.sh",
        SELF,
        "the dashboard state of a kanban root whose logs/ cannot be created; kill.sh removes it with the last session",
    ),
    _entry("deep_verify", _API_OPERATIONS, PURGE, "deep-verify run logs started from the API"),
    _entry(
        "deep_verify_cold_lane.*",
        "team/scripts/harness/deep-verify-hook.sh",
        PURGE,
        "the kanban hook's cold-build lane output when no run log folder is given; its path is printed",
    ),
    _entry(
        "deep_verify_setup_matrix.*",
        "team/scripts/harness/deep-verify-hook.sh",
        PURGE,
        "the kanban hook's setup-matrix output when no run log folder is given; its path is printed and cited",
    ),
    _entry("durations", _GATED_UNIT, PURGE),
    _entry("e2e", DECLARED, PURGE, "a fixed-name end-to-end scratch folder; run-e2e.sh makes e2e.* today"),
    _entry("e2e-artifacts", "team/scripts/lib/overwatch-checks/run-e2e.sh", PURGE),
    _entry("export-kanban-config", "team/scripts/export-kanban-config.sh", PURGE),
    _entry("export-project", "team/scripts/export-project.sh", PURGE),
    _entry(
        "green-ledger",
        DECLARED,
        PURGE,
        "the gated runners' per-RC green ledger in a project subtree, made by team/scripts/lib/green_ledger.sh "
        "through a path the name-list lint does not follow; losing it costs one full suite run",
    ),
    _entry("harness", "team/scripts/harness/lib/throwaway-root.sh", PURGE, "throwaway kanban roots of the harnesses"),
    _entry("harness_worktrees", "team/scripts/wake/harness.sh", PURGE),
    _entry("icd_freshness", "team/scripts/lint_icd_freshness.py", PURGE),
    _entry("import-kanban-config", "team/scripts/import-kanban-config.sh", PURGE),
    _entry("intake", _API_OPERATIONS, PURGE, "files posted to the intake route, staged for intake.sh"),
    _entry("integration.count.log", DECLARED, PURGE, _GATED_SUITES_OUT_DIR),
    _entry("integration.exit", DECLARED, PURGE, _GATED_SUITES_OUT_DIR),
    _entry("integration.level", DECLARED, PURGE, _GATED_SUITES_OUT_DIR),
    _entry("integration.log", DECLARED, PURGE, _GATED_SUITES_OUT_DIR),
    _entry("integration.slow-deselected", DECLARED, PURGE, _GATED_SUITES_OUT_DIR),
    _entry("lint", _GATED_UNIT, PURGE, "the gated runners' findings files"),
    _entry("lint_doc_command_truth", "team/scripts/lint_doc_command_truth.py", PURGE),
    _entry("measure-starts", "team/pgai_agent_kanban/reports/process_starts.py", PURGE),
    _entry(
        "pf_jsonl_*",
        "team/pgai_agent_kanban/lib/codex_provider.py",
        PURGE,
        "codex preflight captures, owned by the caller",
    ),
    _entry(
        "pgai_tmp.*",
        DECLARED,
        PURGE,
        "pgai_mktemp's default prefix (team/scripts/lib/temp.sh); no caller uses the default today",
    ),
    _entry(
        "pollution",
        "team/scripts/lib/wake_driver_finalize.sh",
        PURGE,
        "pollution/<task> quarantine; kept at any age while its operator-inbox notice is open (quarantine_notice.py)",
    ),
    _entry("pre-merge-integration.exit", _GATED_INTEGRATION, PURGE),
    _entry("pre-merge.exit", _GATED_UNIT, PURGE),
    _entry("pytest", "team/scripts/lib/gated_runner_lint.sh", PURGE),
    _entry("reset-archive", DECLARED, PURGE, "left by an earlier release; nothing makes it today"),
    _entry("scratch", DECLARED, PURGE, "left by an earlier release; nothing makes it today"),
    _entry("targeted-integration.exit", _GATED_INTEGRATION, PURGE),
    _entry("targeted-unit.exit", _GATED_UNIT, PURGE),
    _entry(
        "tasks",
        "team/scripts/lib/wake_bracket.sh",
        PURGE,
        "tasks/<task>/litter/pre_dispatch_tmp_snapshot in a project subtree",
    ),
    _entry("test_tmp", DECLARED, PURGE, "left by an earlier release; nothing makes it today"),
    _entry("tester", "team/scripts/run-gated-suites.sh", PURGE, "the --out-dir the runner's help suggests"),
    _entry("tmp.*", DECLARED, PURGE, "per-project temp dirs an earlier project.cfg temp_dir named tmp.<project>"),
    _entry("unit.exit", DECLARED, PURGE, _GATED_SUITES_OUT_DIR),
    _entry("unit.log", DECLARED, PURGE, _GATED_SUITES_OUT_DIR),
    _entry(
        "unwind-rc-*-backup-*", "team/pgai_agent_kanban/cm/unwind.py", PURGE, "unwind-rc.sh's state backup", age_days=14
    ),
    _entry(
        "verify-pane-widths",
        "team/scripts/verify-visibility-pane-widths.sh",
        PURGE,
        "the fixed report folder, emptied at the start of each run",
    ),
    _entry("verify-pane-widths.*", DECLARED, PURGE, "per-run report folders earlier releases left"),
    _entry(
        "verify_relocation.*",
        "team/scripts/verify-temp-root-relocation.sh",
        PURGE,
        "the kanban.cfg backup each verification run leaves",
    ),
    _entry(
        "wake-batch-*",
        "team/scripts/lib/wake_driver_stack_fallback.sh",
        PURGE,
        "a wake batch's own folder, wake-batch-<agent>-<start epoch>.<pid>: the stack-flag refusal memo",
    ),
    _entry(
        "wake-queue-snapshot-*.stamp",
        "team/scripts/lib/wake_queue_snapshot.sh",
        PURGE,
        "an agent's queue-snapshot stamp, wake-queue-snapshot-<agent>.stamp, rewritten before each snapshot",
    ),
    _entry("wake_now", _API_OPERATIONS, PURGE, "wake-now run logs started from the API"),
)


#: Creator call sites the name-list lint accepts although their name comes from a variable.
VARIABLE_NAME_SITES: tuple[VariableSite, ...] = (
    VariableSite(
        "team/scripts/lib/project_paths.sh",
        # _pp_resolve_temp_dir, which pp_load_config calls to set PP_TEMP_DIR.
        "printf '%s/%s' \"$_framework_root\" \"$_td\"",
        "the project temp folder: projects/<project> by default, inside the listed 'projects' entry, "
        "or the operator's own [project] temp_dir from project.cfg, a name no fixed entry can carry",
    ),
    VariableSite(
        "team/pgai_agent_kanban/ops/projects.py",
        # _configured_temp_dir, which remove-project --force reads to find the folder it may delete.
        'return os.path.realpath(f"{temp_root}/{value}") if value else ""',
        "the same [project] temp_dir folder project_paths.sh joins, read to be deleted, never created; "
        "a name no fixed entry can carry",
    ),
)


def _is_glob(pattern: str) -> bool:
    return not _GLOB_CHARS.isdisjoint(pattern)


def pattern_matches(pattern: str, name: str) -> bool:
    """True when top-level *name* matches *pattern*: exactly, or as a glob when the pattern holds ``*?[``.

    The same answer bash's ``[[ name == pattern ]]`` gives for a glob pattern.
    """
    if name == pattern:
        return True
    return _is_glob(pattern) and fnmatch.fnmatchcase(name, pattern)


def lookup(name: str, names: tuple[TempName, ...] = TEMP_NAMES) -> TempName | None:
    """The entry of *names* that top-level *name* matches, or None when it is unlisted.

    Exact patterns are tried first, then globs in table order.
    """
    for entry in names:
        if entry.pattern == name:
            return entry
    for entry in names:
        if entry.is_glob and fnmatch.fnmatchcase(name, entry.pattern):
            return entry
    return None


def name_class(name: str, names: tuple[TempName, ...] = TEMP_NAMES) -> str:
    """The class of the entry *name* matches, or :data:`UNLISTED`."""
    entry = lookup(name, names)
    return entry.temp_class if entry is not None else UNLISTED
