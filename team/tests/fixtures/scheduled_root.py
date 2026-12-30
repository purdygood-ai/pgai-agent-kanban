"""
scheduled_root.py
=================
A stand-in crontab that sets up a scheduler for a fixture kanban root, for
the tests of the lane verdict's queued-work remedy (``why.sh``,
``verdict-report.sh``, ``GET /verdicts``).

That remedy reads which scheduler drives the root
(``pgai_agent_kanban.ops.scheduler_path.read_scheduler_path``, which runs
``$PGAI_CRONTAB_CMD -l``) and whether the active provider's tool is on the
PATH its wakes run with. A test that points ``PGAI_CRONTAB_CMD`` at
:func:`scheduled_crontab` gets a root whose one crontab job runs its wake
with a PATH holding stand-in ``claude`` and ``codex`` tools, whatever the
host's own crontab and PATH hold, so queued work reads as the next scheduled
firing picks it up. With ``changes_folder=True`` the job is written the way
an owner writes it by hand, ``cd <root> && bash scripts/wake.sh``, instead
of the whole path.
"""

from __future__ import annotations

import os
import pathlib


def scheduled_crontab(kanban_root: pathlib.Path, *, changes_folder: bool = False) -> pathlib.Path:
    """Write the stand-in crontab beside *kanban_root* and return it (idempotent for one form)."""
    stubs = kanban_root.parent / f"{kanban_root.name}-scheduler"
    stubs.mkdir(parents=True, exist_ok=True)
    for tool in ("claude", "codex"):
        (stubs / tool).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (stubs / tool).chmod(0o755)
    crontab = stubs / "crontab"
    root = os.path.realpath(kanban_root)
    command = f"cd {root} && bash scripts/wake.sh" if changes_folder else f"{root}/scripts/wake.sh"
    jobs = f"PATH={stubs}\n*/2 * * * * {command}\n"
    crontab.write_text(f"#!/bin/sh\ncat <<'EOF'\n{jobs}EOF\n", encoding="utf-8")
    crontab.chmod(0o755)
    return crontab
