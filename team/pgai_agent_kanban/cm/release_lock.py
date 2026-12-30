"""
release_lock.py — the per-project release lock: the commands that move a
project's main, RC branch and tag take turns.

``cm/release.sh`` (through ``team/scripts/lib/cm/release_lock.sh``),
:func:`pgai_agent_kanban.cm.ship.ship_rc`,
:func:`pgai_agent_kanban.cm.cancel.cancel_rc` and
:func:`pgai_agent_kanban.cm.unwind.unwind_rc` each hold
``<kanban root>/locks/release-<project>.lock`` from before their first git
step until they end. The functions take it themselves, so the scripts and
the REST routes, which call them in the server's process, are kept apart
alike. The record is ``pgai_lock_acquire``'s (:func:`ops.locks.acquire_lock`):
holder ``cm``, the caller's pid, op ``<command>:<project>`` and task
``PGAI_TASK_ID`` when it is one word, else the literal ``none``.

Whose lock it is decides what the caller does:

- free, or its holder is dead: the lock is taken, and let go when the
  ``with`` block ends, however it ends;
- held by an ancestor process of this one (a release whose squash conflict
  runs ``cancel-rc.sh`` as its child): the caller goes on under that hold
  and leaves the record alone. This very process is not its own ancestor
  here, so two calls in one server take turns;
- held by anyone else: one line names the holder and the caller waits, with
  backoff, up to ``[wake] lock_wait_seconds`` (``LOCK_WAIT_SECONDS`` when
  exported, else ``kanban.cfg``, else 120; 0 is one attempt). Still held,
  the command's own error is raised (``<verb>.release_lock_busy``, exit 1,
  nothing changed) naming the holder's four fields and the command that
  runs it again with a longer wait.

This is not the project's repo lock (``locks/repo-wake-<project>.lock``),
which a wake chain holds for its whole run: a release from a shell beside
such a chain starts at once.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import re
import shlex
import threading
import time
from collections.abc import Callable, Iterator

from pgai_agent_kanban.lib.error_contract import format_error_contract
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import CliRefusal, IoError
from pgai_agent_kanban.ops.locks import LockContended, acquire_lock, pid_in_own_ancestry, wake_cfg_seconds

__all__ = ["DEFAULT_WAIT_SECONDS", "held_release_lock", "release_lock_path"]

#: ``[wake] lock_wait_seconds`` when neither the environment nor kanban.cfg sets it.
DEFAULT_WAIT_SECONDS = 120

#: The first pause between attempts; it doubles up to :data:`_MAX_PAUSE_SECONDS`
#: (``lock_provenance.sh``'s wait backoff).
_FIRST_PAUSE_SECONDS = 1.0
_MAX_PAUSE_SECONDS = 8.0

_TAG = "[release-lock]"
_ONE_WORD_RE = re.compile(r"^\S+$")

# The pause between attempts (a seam: a test passes the time instead).
_pause = time.sleep

# Serialises the staging step of acquire_lock within this process: its
# staging file is named for the pid, so two threads must not stage at once.
_STAGING_GUARD = threading.Lock()

Say = Callable[[str], None]
Refusal = Callable[[str, str], CliRefusal]


def release_lock_path(kanban_root: os.PathLike | str, project: str) -> pathlib.Path:
    """``<kanban_root>/locks/release-<project>.lock``, the file ``release_lock.sh`` takes too."""
    return pathlib.Path(kanban_root) / "locks" / f"release-{project}.lock"


def _task_field() -> str:
    """``PGAI_TASK_ID`` when it is one word, else ``none``."""
    task = os.environ.get("PGAI_TASK_ID", "").strip()
    return task if _ONE_WORD_RE.match(task) else "none"


def _held_by_an_ancestor(busy: LockContended) -> bool:
    """True when the recorded holder is a parent, grandparent, ... of this process (never itself)."""
    pid = busy.pid.strip()
    return pid != str(os.getpid()) and pid_in_own_ancestry(pid)


@contextlib.contextmanager
def held_release_lock(
    ctx: OpsContext,
    project: str,
    *,
    command: str,
    verb: str,
    rerun: str,
    refusal: Refusal,
    say: Say,
) -> Iterator[None]:
    """Hold *project*'s release lock for the ``with`` block (see the module docstring).

    Args:
        ctx:     Kanban root.
        project: The resolved project name.
        command: The command, recorded as the op ``<command>:<project>``
                 (``ship-rc``, ``cm/cancel-rc``, ``unwind-rc``).
        verb:    The machine-key prefix of the refusals (``cancel_rc``).
        rerun:   The command line that runs the operation again, runnable
                 as printed; the busy refusal's remedy prefixes it with a
                 longer ``LOCK_WAIT_SECONDS``.
        refusal: Builds the command's own error from a key and its text.
        say:     Receives each narration line (no newline).

    Raises:
        CliRefusal: from *refusal*: ``<verb>.release_lock_busy`` when another
            process still holds the lock after the wait, or
            ``<verb>.release_lock_unavailable`` when the lock cannot be taken
            at all. Nothing was changed.
    """
    path = release_lock_path(ctx.kanban_root, project)
    wait = wake_cfg_seconds(ctx, "LOCK_WAIT_SECONDS", "lock_wait_seconds", DEFAULT_WAIT_SECONDS)
    deadline = time.monotonic() + wait
    pause = _FIRST_PAUSE_SECONDS
    waited = False
    held = None
    while True:
        try:
            with _STAGING_GUARD:
                held = acquire_lock(path, holder="cm", pid=os.getpid(), op=f"{command}:{project}", task=_task_field())
            break
        except LockContended as busy:
            if _held_by_an_ancestor(busy):
                say(
                    f"{_TAG} {path} is held by the command this run belongs to ({busy.describe()}); "
                    "going on under that hold."
                )
                break
            left = deadline - time.monotonic()
            if left <= 0:
                # BLOCK-WORTHY (docs/blocking-site-census.md): another command
                # is moving this project's main, RC branch or tag; going on
                # beside it publishes a tag without the RC's work or one that
                # is not on main. Nothing has been read or changed yet.
                # CENSUS-ANCHOR: release-lock-busy-01
                raise refusal(
                    f"{verb}.release_lock_busy",
                    format_error_contract(
                        f"{verb}.release_lock_busy",
                        f"the release lock of project '{project}' ({path}) is held by {busy.describe()} and was not "
                        f"let go within {wait}s (lock_wait_seconds), so nothing was changed.",
                        f"LOCK_WAIT_SECONDS=600 {rerun}",
                    )
                    + "\n",
                ) from busy
            if not waited:
                waited = True
                say(
                    f"{_TAG} waiting up to {wait}s (lock_wait_seconds) for the release lock {path}, "
                    f"held by {busy.describe()}"
                )
            _pause(min(pause, left))
            pause = min(pause * 2, _MAX_PAUSE_SECONDS)
        except IoError as exc:
            # BLOCK-WORTHY (docs/blocking-site-census.md): a lock that cannot
            # be taken cannot keep the release commands apart; nothing has
            # been read or changed yet.
            # CENSUS-ANCHOR: release-lock-unavailable-01
            raise refusal(
                f"{verb}.release_lock_unavailable",
                format_error_contract(
                    f"{verb}.release_lock_unavailable",
                    f"the release lock of project '{project}' ({path}) could not be taken ({exc}), so nothing was "
                    "changed.",
                    f"mkdir -p {shlex.quote(str(path.parent))} && ls -ld {shlex.quote(str(path.parent))}",
                )
                + "\n",
            ) from exc
    if held is not None and waited:
        say(f"{_TAG} release lock taken after waiting.")
    try:
        yield
    finally:
        if held is not None:
            held.release()
