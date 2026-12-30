"""
process_liveness.py
===================
Tells whether a process still runs, for a test about what is left running.

    wait_until(lambda: not is_alive(job), what="the job's end")

A process that has ended and waits for its parent to collect it (a zombie)
still has its pid, so ``os.kill(pid, 0)`` calls it alive; here it is not.
"""

from __future__ import annotations

import pathlib


def is_alive(pid: int) -> bool:
    """Whether process *pid* exists and has not ended."""
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"
