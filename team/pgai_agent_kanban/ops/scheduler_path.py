"""
scheduler_path.py -- the PATH the kanban's scheduled wakes run with, so a
provider tool found on the operator's own PATH can be checked against the
PATH a scheduled wake actually gets.

    found = read_scheduler_path(kanban_root)
    found.path      # "dir:dir:..." or None when it could not be read
    found.source    # "crontab" | "bundled scheduler" | ""
    found.reason    # why it could not be read ("" when it was)
    found.which("codex")          # the tool on that PATH, or None
    shell_env_remedy("/opt/codex/bin/codex")
    # 'export PATH="/opt/codex/bin:$PATH"' -- the line to add to shell-env

Where the PATH comes from, first match wins:

crontab            A crontab job line that runs a script under the root's
                   ``scripts/``: the ``PATH=`` assignment in force for it
                   (cron's default ``/usr/bin:/bin`` when there is none),
                   with the root's ``shell-env`` sourced over it. Read by
                   ``scripts/lib/scheduler_job_path.sh --crontab``, which
                   uses ``scripts/lib/crontab_python_path.sh`` -- the same
                   computation the upgrade's crontab Python check makes.
                   ``$PGAI_CRONTAB_CMD`` names the crontab command when set.
bundled scheduler  The root has ``pseudocron.cfg``: the environment of the
                   running ``pseudocron.py`` for this root (its
                   ``PGAI_AGENT_KANBAN_ROOT_PATH`` names the root) with
                   ``pseudocron.env``'s ``PATH`` laid over it, as the
                   scheduler lays it over its jobs' environment; with no
                   such process, ``pseudocron.env``'s ``PATH`` alone. Then
                   ``shell-env`` is sourced over it
                   (``scheduler_job_path.sh --base``).

Neither: the PATH is not read (``path`` None) and ``reason`` says why; a
caller then judges on its own PATH alone. Nothing is written and no tool is
run: a tool is looked up on the PATH by file, never started.

Public API:
    SchedulerPath
    read_scheduler_path(kanban_root, *, script=None, proc_root="/proc") -> SchedulerPath
    shell_env_remedy(tool_path) -> str
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import shutil
import subprocess

from pgai_agent_kanban.dashboard.schedule_text import PSEUDOCRON_CFG_NAME, _load_pseudocron, pseudocron_script_path
from pgai_agent_kanban.lib.detached_run import _parse_env_snapshot

__all__ = [
    "SOURCE_BUNDLED",
    "SOURCE_CRONTAB",
    "SchedulerPath",
    "read_scheduler_path",
    "shell_env_remedy",
]

SOURCE_CRONTAB = "crontab"
SOURCE_BUNDLED = "bundled scheduler"

#: Seconds the crontab read and the shell-env step may take together.
_READ_TIMEOUT_SECONDS = 30

_SCRIPT = pathlib.PurePosixPath("scripts") / "lib" / "scheduler_job_path.sh"
_PSEUDOCRON_ENV_NAME = "pseudocron.env"
_ROOT_VAR = "PGAI_AGENT_KANBAN_ROOT_PATH"


@dataclasses.dataclass(frozen=True)
class SchedulerPath:
    """The scheduled jobs' PATH, where it was read from, or why it was not."""

    path: str | None
    source: str = ""
    reason: str = ""

    @property
    def readable(self) -> bool:
        """True when the PATH was read."""
        return self.path is not None

    def which(self, tool: str) -> str | None:
        """*tool* found on this PATH, or None (also None when the PATH was not read)."""
        if self.path is None:
            return None
        return shutil.which(tool, path=self.path)


def shell_env_remedy(tool_path: str) -> str:
    """The ``shell-env`` line that puts *tool_path*'s folder on every scheduled job's PATH."""
    return f'export PATH="{os.path.dirname(tool_path)}:$PATH"'


def _run_script(script: str, *args: str) -> str | None:
    """The PATH ``scheduler_job_path.sh`` prints, or None when it prints none."""
    try:
        done = subprocess.run(
            ["bash", script, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_READ_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = done.stdout.splitlines()
    if done.returncode != 0 or not lines or not lines[-1].strip():
        return None
    return lines[-1].strip()


def _same_dir(left: str, right: pathlib.Path) -> bool:
    try:
        return pathlib.Path(left).resolve() == right.resolve()
    except (OSError, RuntimeError):
        return False


def _running_scheduler_path(root: pathlib.Path, proc_root: pathlib.Path) -> str | None:
    """``PATH`` of a running ``pseudocron.py`` whose environment names *root*, or None."""
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            cmdline = pathlib.Path(entry.path, "cmdline").read_bytes()
            if b"pseudocron.py" not in cmdline:
                continue
            environment = _parse_env_snapshot(pathlib.Path(entry.path, "environ").read_bytes())
        except OSError:
            continue
        if _same_dir(environment.get(_ROOT_VAR, ""), root) and environment.get("PATH"):
            return environment["PATH"]
    return None


def _pseudocron_env_path(root: pathlib.Path) -> str | None:
    """``PATH`` set in ``<root>/pseudocron.env``, read by the scheduler's own parser, or None."""
    env_file = root / _PSEUDOCRON_ENV_NAME
    if not env_file.is_file():
        return None
    try:
        pseudocron = _load_pseudocron(pseudocron_script_path())
        values = pseudocron.parse_env(env_file.read_text(encoding="utf-8", errors="replace"), source=str(env_file))
    except Exception:  # noqa: BLE001 -- an unreadable file reads as no PATH set
        return None
    return values.get("PATH") or None


def read_scheduler_path(
    kanban_root: os.PathLike | str,
    *,
    script: os.PathLike | str | None = None,
    proc_root: os.PathLike | str = "/proc",
) -> SchedulerPath:
    """Read the PATH the scheduled wakes on *kanban_root* run with.

    Args:
        kanban_root: The kanban root (its crontab job lines, ``shell-env``,
            ``pseudocron.cfg`` and ``pseudocron.env`` are read).
        script: ``scheduler_job_path.sh``; default the copy in this
            package's own tree.
        proc_root: The process table a running bundled scheduler is looked
            for in.

    Returns:
        The :class:`SchedulerPath`. Never raises: a PATH that cannot be read
        comes back with ``path`` None and the reason.
    """
    root = pathlib.Path(kanban_root)
    own_tree = pathlib.Path(__file__).resolve().parents[2]
    script_path = str(script) if script is not None else str(own_tree / _SCRIPT)

    from_crontab = _run_script(script_path, "--crontab", str(root))
    if from_crontab is not None:
        return SchedulerPath(from_crontab, SOURCE_CRONTAB)

    if not (root / PSEUDOCRON_CFG_NAME).is_file():
        return SchedulerPath(
            None,
            reason=f"no crontab job runs {root}/scripts/ and no bundled scheduler is configured "
            f"({root / PSEUDOCRON_CFG_NAME} is absent)",
        )
    base = _pseudocron_env_path(root) or _running_scheduler_path(root, pathlib.Path(proc_root))
    if base is None:
        return SchedulerPath(
            None,
            reason=f"the bundled scheduler is configured but not running for {root}, "
            f"and {root / _PSEUDOCRON_ENV_NAME} sets no PATH",
        )
    from_scheduler = _run_script(script_path, "--base", str(root), base)
    if from_scheduler is None:
        return SchedulerPath(None, reason=f"{root}/shell-env could not be applied to the bundled scheduler's PATH")
    return SchedulerPath(from_scheduler, SOURCE_BUNDLED)
