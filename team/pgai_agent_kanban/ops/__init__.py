"""
pgai_agent_kanban.ops — shared operations library for the kanban system.

Public surface
--------------
Error hierarchy:
    OpsError, NotFound, Ambiguous, Refused, IoError

Execution context:
    OpsContext

Read facade:
    list_projects, get_halt_state, get_queues, get_task_status,
    get_release_state, get_deep_verify_status, get_attention, get_metrics,
    get_next_firings, get_status, get_test_report, get_task_readme,
    list_rejected

Write / resolve facade:
    resolve_item, ResolveResult, resolve_project_name
    halt, unhalt, halt_after, halt_global, unhalt_global
    defer, undefer, CampaignChange
    set_version_ceiling, CeilingReport, set_integration_tests, IntegrationTestsReport,
    switch_provider, ProviderSwitch
    create_project, add_project, remove_project, ProjectOutcome
    list_locks, LockListing, release_lock, LockRelease, LockRefusal
    acquire_lock, repo_lock_path, HeldLock, LockContended
    resolve_verdicts, VerdictReport
    deposit_intake
    close_item, wontdo_item, delete_item
    set_needs_operator, reopen_needs_operator_item, check_needs_operator
    ride_along_item
    reset_item
    set_marker, remove_marker, CANONICAL_MARKERS
    queue_entries, append_queue_lines
    replace_marker, ensure_marker, queue_markers, bracket_marker, parse_scan_rule, scan_queue

Every name above, and every submodule (``write``, ``read``, ``locks``,
``projects``, ``verdict``, ``rc_state``, ``seeded_templates``, ``resolve``,
``errors``, ``context``), is imported on first use through the module
``__getattr__``, so importing this package loads none of them; any other
name raises AttributeError.
"""

import sys

#: The submodules ``pgai_agent_kanban.ops.NAME`` resolves to on first use.
_SUBMODULES: frozenset[str] = frozenset(
    {"context", "errors", "locks", "projects", "rc_state", "read", "resolve", "seeded_templates", "verdict", "write"}
)

#: Facade name -> the module that defines it. A name is imported from its
#: module the first time it is read and then kept in this module's namespace.
#: The four queue-scan names come from lib/queue_scan, which ops.write
#: re-exports unchanged, so reading them loads no ops verb module.
_FACADE: dict[str, str] = {
    name: module
    for module, names in {
        "pgai_agent_kanban.ops.errors": ("OpsError", "NotFound", "Ambiguous", "Refused", "IoError"),
        "pgai_agent_kanban.ops.context": ("OpsContext",),
        "pgai_agent_kanban.ops.read": (
            "list_projects",
            "get_halt_state",
            "get_queues",
            "get_task_status",
            "get_release_state",
            "get_deep_verify_status",
            "get_attention",
            "get_metrics",
            "get_next_firings",
            "get_status",
            "get_test_report",
            "get_task_readme",
            "list_rejected",
        ),
        "pgai_agent_kanban.ops.projects": ("create_project", "add_project", "remove_project", "ProjectOutcome"),
        "pgai_agent_kanban.ops.locks": (
            "list_locks",
            "LockListing",
            "release_lock",
            "LockRelease",
            "LockRefusal",
            "acquire_lock",
            "repo_lock_path",
            "HeldLock",
            "LockContended",
        ),
        "pgai_agent_kanban.ops.verdict": ("resolve_verdicts", "VerdictReport"),
        "pgai_agent_kanban.ops.resolve": ("resolve_item", "ResolveResult", "resolve_project_name"),
        "pgai_agent_kanban.ops.write": (
            "halt",
            "unhalt",
            "halt_after",
            "halt_global",
            "unhalt_global",
            "defer",
            "undefer",
            "CampaignChange",
            "set_version_ceiling",
            "CeilingReport",
            "set_integration_tests",
            "IntegrationTestsReport",
            "switch_provider",
            "ProviderSwitch",
            "deposit_intake",
            "close_item",
            "wontdo_item",
            "delete_item",
            "set_needs_operator",
            "reopen_needs_operator_item",
            "check_needs_operator",
            "ride_along_item",
            "reset_item",
            "set_marker",
            "remove_marker",
            "queue_entries",
            "append_queue_lines",
            "replace_marker",
            "ensure_marker",
            "queue_markers",
        ),
        "pgai_agent_kanban.lib.queue_scan": ("CANONICAL_MARKERS", "bracket_marker", "parse_scan_rule", "scan_queue"),
    }.items()
    for name in names
}


def __getattr__(name: str) -> object:
    """Resolve a submodule or facade name on first use; AttributeError for any other name."""
    if name in _SUBMODULES:
        module = f"{__name__}.{name}"
    else:
        module = _FACADE.get(name)
        if module is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    # __import__ rather than importlib.import_module: it is the import
    # statement's own path, so ``-X importtime`` reports the module.
    __import__(module)
    if name in _SUBMODULES:
        return sys.modules[module]
    value = getattr(sys.modules[module], name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """List the facade and submodule names alongside what is already loaded."""
    return sorted(set(globals()) | set(_FACADE) | _SUBMODULES)


__all__ = [
    # Error hierarchy
    "OpsError",
    "NotFound",
    "Ambiguous",
    "Refused",
    "IoError",
    # Execution context
    "OpsContext",
    # Read facade
    "list_projects",
    "get_halt_state",
    "get_queues",
    "get_task_status",
    "get_release_state",
    "get_deep_verify_status",
    "get_attention",
    "get_metrics",
    "get_next_firings",
    "get_status",
    "get_test_report",
    "get_task_readme",
    "list_rejected",
    # Write / resolve facade
    "resolve_item",
    "ResolveResult",
    "resolve_project_name",
    # Halt write operations
    "halt",
    "unhalt",
    "halt_after",
    "halt_global",
    "unhalt_global",
    # Deferral campaign write operations
    "defer",
    "undefer",
    "CampaignChange",
    # Configuration write operations
    "set_version_ceiling",
    "CeilingReport",
    "set_integration_tests",
    "IntegrationTestsReport",
    "switch_provider",
    "ProviderSwitch",
    # Project registry write operations
    "create_project",
    "add_project",
    "remove_project",
    "ProjectOutcome",
    # Advisory-lock listing and release
    "list_locks",
    "LockListing",
    "release_lock",
    "LockRelease",
    "LockRefusal",
    # Advisory-lock acquisition with provenance
    "acquire_lock",
    "repo_lock_path",
    "HeldLock",
    "LockContended",
    # Lane verdicts (why, verdict-report, GET /verdicts)
    "resolve_verdicts",
    "VerdictReport",
    # Intake write operation
    "deposit_intake",
    # Status write operations
    "close_item",
    "wontdo_item",
    "delete_item",
    # needs-operator: park an intake item on an inbox question, and reopen it
    "set_needs_operator",
    "reopen_needs_operator_item",
    "check_needs_operator",
    # ride-along: list a bug in a requirement RC and set it running
    "ride_along_item",
    # Reset write operation
    "reset_item",
    # Queue-marker write operations
    "set_marker",
    "remove_marker",
    "CANONICAL_MARKERS",
    # Queue-line moves between queue files (whole lines, markers unchanged)
    "queue_entries",
    "append_queue_lines",
    # Queue-line text rewrite and reads (the wake's marker writer and scans)
    "replace_marker",
    "ensure_marker",
    "queue_markers",
    "bracket_marker",
    "parse_scan_rule",
    "scan_queue",
]
