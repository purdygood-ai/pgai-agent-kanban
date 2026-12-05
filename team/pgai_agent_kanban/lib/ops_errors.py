"""
ops_errors.py — the base of the ops error hierarchy, importable without the ops package.

:class:`OpsError`, :class:`IoError` and :data:`NO_CLOBBER_MARKER` are
defined here and re-exported by :mod:`pgai_agent_kanban.ops.errors`, which
derives the rest of the family from them. Importing
``pgai_agent_kanban.ops.errors`` loads ``lib.error_contract`` (and with it
``inspect``); a light reader that raises
ops errors (``lib.queue_scan``) imports this module instead, and
``except pgai_agent_kanban.ops.IoError`` still catches what it raises: the
classes are one and the same.

Both classes report :mod:`pgai_agent_kanban.ops.errors` as their module, the
name every caller imports them by, so a traceback or ``repr`` reads as it
did when they were defined there.

The module imports nothing.
"""


class OpsError(Exception):
    """Base class for all pgai_agent_kanban.ops errors.

    Raise a subclass rather than this class directly so callers can
    distinguish the failure mode.
    """


class IoError(OpsError):
    """Raised when an underlying I/O operation fails.

    Wraps OSError and related exceptions that arise while reading kanban
    files so callers can catch ops I/O failures separately from general
    Python I/O errors.  The original exception is available as
    ``__cause__`` (use ``raise IoError(...) from original_exc``).
    """


# Text an OpsError carries when deposit_intake refuses to overwrite an
# existing target; the one OpsError message that selects its own exit code
# (``ops.errors.cli_exit_code``, re-exported there).
NO_CLOBBER_MARKER = "already exists (no clobber)"


OpsError.__module__ = "pgai_agent_kanban.ops.errors"
IoError.__module__ = "pgai_agent_kanban.ops.errors"
