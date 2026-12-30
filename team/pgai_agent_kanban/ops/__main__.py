"""
pgai_agent_kanban.ops — package-level CLI entry point.

Invoked as ``python3 -m pgai_agent_kanban.ops <verb> [args...]``.

Running the *package* __main__ avoids the runpy double-import collision that
occurs when ``python3 -m pgai_agent_kanban.ops.write`` is used: runpy executes
the submodule as ``__main__`` while ``pgai_agent_kanban.ops.write`` may already
be in sys.modules (or be imported again by a module it loads), which triggers
a RuntimeWarning.  This entry point imports the verb's module the ordinary way
and calls its CLI function, so the check never fires.

Dispatch is the fixed table :data:`VERB_MODULES`: verb -> the module that
serves it.  Only that module is imported, with what it imports itself, so
a verb never loads the other verb modules (``ops/__init__.py`` resolves its
names lazily).  The read verbs
go to ops.read._cli_main(), the project registry verbs to
ops.projects._cli_main(), the seeded-template refresh to
ops.seeded_templates._cli_main(), the project README check to
ops.project_readme._cli_main(), the lock verbs to ops.locks._cli_main(),
the verdict verb to ops.verdict._cli_main(), the RC-state check to
ops.rc_state._cli_main(), ``scan_queue`` to lib.queue_scan.ops_cli_main(),
and every other verb -- an unknown one or none included, which print the
usage -- to ops.write._cli_main().  Each module's ``CLI_VERBS`` names the
verbs it serves; a unit test (``tests/unit/test_ops_core.py``) keeps the
table equal to them.

Supported verbs (see ops/write.py _cli_main for the full list):
    halt            PROJECT_ROOT
    unhalt          PROJECT_ROOT
    halt_after      PROJECT_ROOT [TOKEN]
    halt_global     KANBAN_ROOT
    unhalt_global   KANBAN_ROOT
    defer           KANBAN_ROOT PROJECT UNTIL
    undefer         KANBAN_ROOT PROJECT
    set_version_ceiling KANBAN_ROOT PROJECT SHOW PATCH MINOR MAJOR NO_PATCH NO_MINOR NO_MAJOR DRY_RUN
    set_integration_tests KANBAN_ROOT PROJECT SHOW LEVEL DRY_RUN
    switch_provider KANBAN_ROOT PROVIDER
    deposit_intake  PROJECT_ROOT FILE_PATH
    close_item      PROJECT_ROOT KEY [STATE] [NOTE] [DRY_RUN]
    set_needs_operator PROJECT_ROOT KEY QUESTION
    wontdo_item     PROJECT_ROOT KEY [NOTE]
    delete_item     PROJECT_ROOT KEY [FORCE]
    reset_item      PROJECT_ROOT KEY [KEEP_ARTIFACTS] [FORCE] [DISCARD_BRANCH]
    set_marker      QUEUE_FILE KEY MARKER [IGNORE_CASE]
    remove_marker   QUEUE_FILE KEY [IGNORE_CASE]
    render_marker   QUEUE_FILE KEY MARKER [IGNORE_CASE]
    render_ensure_marker QUEUE_FILE KEY MARKER
    commit_marker   QUEUE_FILE KEY MARKER [IGNORE_CASE]
    commit_ensure_marker QUEUE_FILE KEY MARKER
    append_queue_lines QUEUE_FILE LINE...
    get_markers     QUEUE_FILE KEY [IGNORE_CASE]
    scan_queue      QUEUE_FILE TASKS_ROOT ID_PATTERN LIMIT RULE...
    unmerged_branch_commits DEV_TREE BRANCH
    keep_detached_commits WORKTREE BRANCH

Project registry verbs (see ops/projects.py; options, not positionals):
    create_project  --kanban-root=ROOT --project=NAME [--scripts-dir=DIR] [...]
    add_project     --kanban-root=ROOT --project=NAME [--scripts-dir=DIR]
                    [--priority=P] [--color=C] [--no-migrate] [--dry-run]
    remove_project  --kanban-root=ROOT --project=NAME [--force] [--dry-run]
    base_branch_step --project-cfg=FILE --project=NAME [--remote=TEXT]

Seeded-template refresh (see ops/seeded_templates.py; run by install.sh and
upgrade.sh):
    refresh_seeded_templates --kanban-root=ROOT [--scripts-dir=DIR] [--dry-run]

Project README check (see ops/project_readme.py; run by OVERWATCH):
    check_project_readme --kanban-root=ROOT --project=NAME [--scripts-dir=DIR] [--apply]

Advisory-lock verbs (see ops/locks.py; options, not positionals):
    list_locks      --kanban-root=ROOT
    release_lock    --kanban-root=ROOT --name=NAME [--force]

Lane-verdict verb (see ops/verdict.py; options, then project names):
    resolve_verdicts --kanban-root=ROOT --render=why|report [--details] [PROJECT...]

RC-state check (see ops/rc_state.py; the output of verify-rc-state.sh):
    verify_rc_state KANBAN_ROOT PROJECT [VERBOSE]

Read verbs (see ops/read.py _cli_main):
    get_task_status KANBAN_ROOT PROJECT KEY [status|readme]
    get_queues      KANBAN_ROOT PROJECT DATA_PROJECT DETAILS
    get_status      KANBAN_ROOT PROJECT NO_COLOR
    get_release_state      KANBAN_ROOT PROJECT
    get_deep_verify_status KANBAN_ROOT PROJECT
    get_test_report KANBAN_ROOT PROJECT KEY
    get_task_readme KANBAN_ROOT PROJECT KEY
    list_rejected   KANBAN_ROOT [PROJECT]
"""

import sys

_WRITE = "pgai_agent_kanban.ops.write"

#: Verb -> the module whose CLI function serves it (see the module docstring).
VERB_MODULES: dict[str, str] = {
    **dict.fromkeys(
        (
            "get_task_status",
            "get_queues",
            "get_status",
            "get_release_state",
            "get_deep_verify_status",
            "get_test_report",
            "get_task_readme",
            "list_rejected",
        ),
        "pgai_agent_kanban.ops.read",
    ),
    **dict.fromkeys(
        ("create_project", "add_project", "remove_project", "base_branch_step"), "pgai_agent_kanban.ops.projects"
    ),
    "refresh_seeded_templates": "pgai_agent_kanban.ops.seeded_templates",
    "check_project_readme": "pgai_agent_kanban.ops.project_readme",
    **dict.fromkeys(("list_locks", "release_lock"), "pgai_agent_kanban.ops.locks"),
    "resolve_verdicts": "pgai_agent_kanban.ops.verdict",
    "verify_rc_state": "pgai_agent_kanban.ops.rc_state",
    **dict.fromkeys(
        (
            "halt",
            "unhalt",
            "halt_after",
            "halt_global",
            "unhalt_global",
            "defer",
            "undefer",
            "set_version_ceiling",
            "set_integration_tests",
            "switch_provider",
            "deposit_intake",
            "close_item",
            "set_needs_operator",
            "wontdo_item",
            "delete_item",
            "reset_item",
            "set_marker",
            "remove_marker",
            "render_marker",
            "render_ensure_marker",
            "commit_marker",
            "commit_ensure_marker",
            "append_queue_lines",
            "get_markers",
            "unmerged_branch_commits",
            "keep_detached_commits",
        ),
        _WRITE,
    ),
    "scan_queue": "pgai_agent_kanban.lib.queue_scan",
}

#: The CLI function each table module exposes; every other module's is ``_cli_main``.
_ENTRY_POINTS: dict[str, str] = {"pgai_agent_kanban.lib.queue_scan": "ops_cli_main"}


def main() -> int:
    """Import the module :data:`VERB_MODULES` names for ``sys.argv[1]`` and run its CLI function."""
    verb = sys.argv[1] if len(sys.argv) > 1 else ""
    module_name = VERB_MODULES.get(verb, _WRITE)
    # __import__ rather than importlib.import_module: it is the import
    # statement's own path, so ``-X importtime`` reports the module.
    __import__(module_name)
    return getattr(sys.modules[module_name], _ENTRY_POINTS.get(module_name, "_cli_main"))()


if __name__ == "__main__":
    sys.exit(main())
