"""
tmux_sockets.py -- private tmux servers and socket files left behind by test runs.

A test that starts a private tmux server (``tmux -L <name>``) gets a socket
file at ``$TMUX_TMPDIR/tmux-<uid>/<name>`` (``/tmp`` when ``TMUX_TMPDIR`` is
unset or empty). Stopping the server does not remove that file, so every
run would leave one behind; and a test run that is killed before its
``finally:`` blocks run leaves the server itself running. This module is the
one place that knows where those servers and files live and how to tell a
leftover from one still in use:

  socket_path(name, env)          where ``tmux -L <name>`` puts its socket
  server_is_live(path)            whether a server still answers on <path>
  sweep_stale_sockets(...)        remove stale ``pgai-*`` sockets, keep the rest
  leftover_search_dirs(env, dir)  the tmux directories leftover servers are looked for in
  end_leftover_servers(dirs)      end leftover ``pgai-test-*`` servers, keep the rest

The test fixtures' shared teardown (tests/fixtures/binary_guard.py,
teardown_private_tmux) stops its own server and removes its socket; the
gated runners' post-run sweep (gated_runner_tmux_socket_sweep in
team/scripts/lib/gated_runner_lint.sh) and the manual test cleanup
(team/scripts/cleanup/test-cleanup.sh) run this module's CLI to catch
whatever a killed run still left, and so does the scheduled temp purge
(temp_purge_sweep in team/scripts/lib/temp_purge.sh, with --purge-age-rule),
which ends only leftovers older than its age rule.

Stale sockets. A socket is stale only when connecting to it is refused:
nothing is listening. Any other outcome -- a server accepts, a permission
error, a timeout -- counts as live, so the sweep never removes a socket it
cannot prove dead. Sockets younger than a minimum age (default 60 s) are
left alone, so a server that has bound its socket but is not yet listening
is not mistaken for a dead one.

Leftover servers. The test fixtures name a private server
``pgai-test-<pid>-<hex>``, where ``<pid>`` is the test process that started
it. A server on such a socket whose ``<pid>`` is no live process is a
leftover: it is ended (``tmux -S <socket> kill-server``) and its socket
removed. A server whose ``<pid>`` is a live process is never ended -- pid
reuse can only make a leftover look live, which errs towards keeping it --
and no server on a socket under any other name is ever ended. Only sockets
this user owns are considered. Leftovers are looked for in the user's tmux
directory and in each per-test tmux directory ``<root>/tmx-*/tmux-<uid>``
that the short_tmux_tmpdir fixture makes, where ``<root>`` is
``PGAI_TEST_TMUX_ROOT`` when set (a test points it at a scratch folder),
else the framework fallback temp root (``FALLBACK_TEMP_ROOT`` in
pgai_agent_kanban/lib/temp_root.py).

A leftover's age. A pass may be given a minimum age: a leftover younger
than it is kept (``kept_young``). A server's age is the age of its socket
file's modification time, which tmux sets when the server creates the
socket at start-up and does not change while it runs (attaching a client
changes only the socket's mode), so it is how long ago the server started.
The temp purge's rule is :data:`PURGE_MIN_AGE_SECONDS`, the temp name
list's default age rule (``DEFAULT_AGE_DAYS`` in
pgai_agent_kanban/lib/temp_names.py, one day).

CLI (always exits 0):

  python3 -m pgai_agent_kanban.testing.tmux_sockets sweep \\
      [--dir DIR] [--prefix pgai-] [--min-age-seconds 60]

    Ends leftover pgai-test-* servers, then removes stale sockets in DIR;
    prints one narration line with both counts.

  python3 -m pgai_agent_kanban.testing.tmux_sockets end-leftovers [--dry-run] [--dir DIR] \\
      [--min-age-seconds SECONDS | --purge-age-rule]

    Ends leftover pgai-test-* servers and prints one line naming each one
    ended (with --dry-run: each one it would end, ending none) and one line
    naming each one kept for being younger than the minimum age, or one line
    saying none was found. --min-age-seconds keeps leftovers younger than
    SECONDS (default 0: none is kept for its age); --purge-age-rule keeps
    those younger than the temp purge's age rule (PURGE_MIN_AGE_SECONDS).

``--dir`` defaults to the current user's tmux directory under
``$TMUX_TMPDIR``; the per-test tmux directories are searched as well.
"""

from __future__ import annotations

import argparse
import errno
import os
import pathlib
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

# Run by file path (``python3 .../tmux_sockets.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package import below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.temp_names import DEFAULT_AGE_DAYS  # noqa: E402
from pgai_agent_kanban.lib.temp_root import FALLBACK_TEMP_ROOT  # noqa: E402

DEFAULT_PREFIX = "pgai-"
DEFAULT_MIN_AGE_SECONDS = 60.0
_PROBE_TIMEOUT_SECONDS = 1.0

LEFTOVER_PREFIX = "pgai-test-"
TEST_TMUX_ROOT_ENV = "PGAI_TEST_TMUX_ROOT"
_KILL_TIMEOUT_SECONDS = 10
# The fixtures' socket name: pgai-test-<pid>-<hex>. This name decides
# whether a server may be ended, so it is matched whole and strictly: a pid
# of 0 (which os.kill reads as "the whole process group") never matches.
_LEFTOVER_NAME = re.compile(r"pgai-test-([1-9][0-9]*)-[0-9a-f]+")
#: The temp purge's minimum leftover age: the temp name list's default age rule.
PURGE_MIN_AGE_SECONDS = DEFAULT_AGE_DAYS * 86400.0


def tmux_socket_dir(env: Mapping[str, str] | None = None) -> pathlib.Path:
    """The current user's tmux socket directory as tmux resolves it:
    ``$TMUX_TMPDIR/tmux-<uid>``, with ``/tmp`` for an unset or empty
    ``TMUX_TMPDIR``. *env* defaults to this process's environment."""
    source = os.environ if env is None else env
    base = source.get("TMUX_TMPDIR") or "/tmp"
    return pathlib.Path(base) / f"tmux-{os.getuid()}"


def socket_path(name: str, env: Mapping[str, str] | None = None) -> pathlib.Path:
    """Where ``tmux -L <name>`` started under *env* puts its socket file."""
    return tmux_socket_dir(env) / name


def server_is_live(path: os.PathLike | str) -> bool:
    """True unless a connection to the unix socket at *path* is refused.

    A refused connection means no server is listening there. Every other
    outcome (accepted, timed out, permission denied, path too long) is
    treated as live, so a caller deciding whether to remove the file errs
    towards keeping it.
    """
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(_PROBE_TIMEOUT_SECONDS)
    try:
        probe.connect(os.fspath(path))
    except OSError as exc:
        return exc.errno != errno.ECONNREFUSED
    finally:
        probe.close()
    return True


def _own_sockets(directory: pathlib.Path) -> list[tuple[pathlib.Path, os.stat_result]]:
    """Every socket directly in *directory* that this user owns, sorted by
    name, with its lstat. A missing or unreadable directory gives none."""
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return []
    uid = os.getuid()
    found = []
    for entry in entries:
        try:
            info = entry.lstat()
        except OSError:
            continue
        if stat.S_ISSOCK(info.st_mode) and info.st_uid == uid:
            found.append((entry, info))
    return found


@dataclass
class SweepResult:
    """What one sweep found in *directory*."""

    directory: pathlib.Path
    removed: list[pathlib.Path] = field(default_factory=list)
    live: list[pathlib.Path] = field(default_factory=list)
    too_young: list[pathlib.Path] = field(default_factory=list)


def sweep_stale_sockets(
    directory: os.PathLike | str | None = None,
    *,
    prefix: str = DEFAULT_PREFIX,
    min_age_seconds: float = DEFAULT_MIN_AGE_SECONDS,
    now: float | None = None,
) -> SweepResult:
    """Remove every socket in *directory* whose name starts with *prefix*,
    that this user owns, that is at least *min_age_seconds* old and that has
    no live server. Everything else is left in place; no server is signalled.

    *directory* defaults to tmux_socket_dir(). A missing directory is an
    empty sweep, never an error.
    """
    target = pathlib.Path(directory) if directory is not None else tmux_socket_dir()
    result = SweepResult(directory=target)
    clock = time.time() if now is None else now
    for entry, info in _own_sockets(target):
        if not entry.name.startswith(prefix):
            continue
        if clock - info.st_mtime < min_age_seconds:
            result.too_young.append(entry)
            continue
        if server_is_live(entry):
            result.live.append(entry)
            continue
        try:
            entry.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            result.live.append(entry)
            continue
        result.removed.append(entry)
    return result


def leftover_owner_pid(name: str) -> int | None:
    """The test process id a ``pgai-test-<pid>-<hex>`` socket name embeds,
    or None for any other name."""
    match = _LEFTOVER_NAME.fullmatch(name)
    return int(match.group(1)) if match else None


def pid_is_live(pid: int) -> bool:
    """True unless no process *pid* exists. A process this user may not
    signal still exists, so it counts as live; so does any unexpected error,
    so a caller deciding whether to end a server errs towards keeping it."""
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def per_test_tmux_dirs(env: Mapping[str, str] | None = None) -> list[pathlib.Path]:
    """Each per-test tmux socket directory ``<root>/tmx-*/tmux-<uid>`` that
    exists, sorted; ``<root>`` is ``$PGAI_TEST_TMUX_ROOT`` when set and
    non-empty in *env* (default: this process's environment), else
    FALLBACK_TEMP_ROOT, where the short_tmux_tmpdir fixture makes them."""
    source = os.environ if env is None else env
    root = pathlib.Path(source.get(TEST_TMUX_ROOT_ENV) or FALLBACK_TEMP_ROOT)
    try:
        return sorted(path for path in root.glob(f"tmx-*/tmux-{os.getuid()}") if path.is_dir())
    except OSError:
        return []


def leftover_search_dirs(
    env: Mapping[str, str] | None = None, directory: os.PathLike | str | None = None
) -> list[pathlib.Path]:
    """The tmux directories leftover servers are looked for in: *directory*
    (default: the user's tmux directory, tmux_socket_dir(env)) first, then
    every per-test tmux directory (per_test_tmux_dirs(env)), each named once."""
    first = pathlib.Path(directory) if directory is not None else tmux_socket_dir(env)
    dirs: list[pathlib.Path] = []
    seen: set[str] = set()
    for candidate in [first, *per_test_tmux_dirs(env)]:
        key = os.path.realpath(candidate)
        if key not in seen:
            seen.add(key)
            dirs.append(candidate)
    return dirs


@dataclass
class LeftoverServer:
    """A server on a ``pgai-test-<pid>-<hex>`` socket, the pid its name
    embeds, and its age in seconds (its socket file's modification time)."""

    socket: pathlib.Path
    pid: int
    age_seconds: float = 0.0


@dataclass
class LeftoverResult:
    """What one leftover-server pass found across *dirs*."""

    dirs: list[pathlib.Path]
    dry_run: bool = False
    min_age_seconds: float = 0.0
    ended: list[LeftoverServer] = field(default_factory=list)
    kept_live: list[LeftoverServer] = field(default_factory=list)
    kept_young: list[LeftoverServer] = field(default_factory=list)
    failed: list[tuple[LeftoverServer, str]] = field(default_factory=list)


def _kill_server(tmux: str, sock: pathlib.Path) -> str:
    """Run ``tmux -S <sock> kill-server``; return "" on success, else why not."""
    try:
        done = subprocess.run(
            [tmux, "-S", str(sock), "kill-server"],
            capture_output=True,
            text=True,
            timeout=_KILL_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if done.returncode != 0:
        return (done.stderr or done.stdout).strip() or f"tmux kill-server exited {done.returncode}"
    return ""


def end_leftover_servers(
    dirs: Sequence[os.PathLike | str],
    *,
    dry_run: bool = False,
    min_age_seconds: float = 0.0,
    now: float | None = None,
    tmux: str | None = None,
    kill: Callable[[str, pathlib.Path], str] | None = None,
) -> LeftoverResult:
    """End every leftover tmux server in *dirs* and remove its socket.

    A leftover is a server still answering on a socket this user owns whose
    name is ``pgai-test-<pid>-<hex>`` and whose ``<pid>`` is no live process.
    A server whose ``<pid>`` is live is kept (``kept_live``); a socket under
    any other name, or one with no server answering, is not looked at.

    A leftover whose socket file was modified less than *min_age_seconds*
    before *now* (default: the current time) is kept (``kept_young``): the
    socket's modification time is when the server started. The default 0
    keeps none for its age.

    With *dry_run* nothing is ended: each leftover is listed in ``ended`` as
    the one a real pass would end. *tmux* is the tmux binary (default: the
    one on PATH); *kill* replaces ``tmux -S <socket> kill-server`` and
    returns "" on success or the reason it failed. A server that could not
    be ended keeps its socket and is listed in ``failed`` with the reason.
    """
    result = LeftoverResult(dirs=[pathlib.Path(d) for d in dirs], dry_run=dry_run, min_age_seconds=min_age_seconds)
    stop = kill or _kill_server
    clock = time.time() if now is None else now
    for directory in result.dirs:
        for entry, info in _own_sockets(directory):
            pid = leftover_owner_pid(entry.name)
            if pid is None or not server_is_live(entry):
                continue
            server = LeftoverServer(socket=entry, pid=pid, age_seconds=max(0.0, clock - info.st_mtime))
            if pid_is_live(pid):
                result.kept_live.append(server)
                continue
            if server.age_seconds < min_age_seconds:
                result.kept_young.append(server)
                continue
            if dry_run:
                result.ended.append(server)
                continue
            binary = tmux or shutil.which("tmux")
            if binary is None:
                result.failed.append((server, "tmux is not on PATH"))
                continue
            reason = stop(binary, entry)
            if reason and server_is_live(entry):
                result.failed.append((server, reason))
                continue
            entry.unlink(missing_ok=True)
            result.ended.append(server)
    return result


def _narrate(result: SweepResult, prefix: str, leftovers: LeftoverResult | None = None) -> str:
    """The sweep's one narration line, with the leftover-server count."""
    ended = len(leftovers.ended) if leftovers else 0
    servers = f"ended {ended} leftover {LEFTOVER_PREFIX}* server(s)"
    if leftovers and leftovers.failed:
        servers += f", could not end {len(leftovers.failed)}"
    if result.removed or ended or (leftovers and leftovers.failed):
        return (
            f"tmux_socket_sweep: removed {len(result.removed)} stale {prefix}* "
            f"socket(s) from {result.directory}; kept {len(result.live)} with a live server; {servers}"
        )
    return f"tmux_socket_sweep: OK (no stale {prefix}* sockets in {result.directory}; {servers})"


def _duration(seconds: float) -> str:
    """*seconds* as a short whole duration: ``45s``, ``12m``, ``5h``, ``3d``."""
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return f"{int(seconds)}s"


def leftover_lines(result: LeftoverResult) -> list[str]:
    """One line per leftover server ended (or, on a dry run, that would be
    ended), that could not be ended, or that was kept for being younger than
    the pass's minimum age; one line saying none was found when there are
    none. A pass with a minimum age gives each server's age in its line."""
    verb = "Would end" if result.dry_run else "Ended"

    def started(server: LeftoverServer) -> str:
        return f", started {_duration(server.age_seconds)} ago" if result.min_age_seconds > 0 else ""

    lines = [
        f"{verb} leftover tmux server {server.socket} (test process {server.pid} is not running{started(server)})."
        for server in result.ended
    ]
    lines += [
        f"Could not end leftover tmux server {server.socket} (test process {server.pid} is not running"
        f"{started(server)}): {reason}."
        for server, reason in result.failed
    ]
    lines += [
        f"Kept leftover tmux server {server.socket} (test process {server.pid} is not running{started(server)}): "
        f"younger than the minimum age of {_duration(result.min_age_seconds)}."
        for server in result.kept_young
    ]
    if not lines:
        where = ", ".join(str(d) for d in result.dirs)
        lines.append(f"No leftover {LEFTOVER_PREFIX}* tmux servers found in {where}.")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point.

    ``sweep`` ends leftover pgai-test-* servers (end_leftover_servers over
    leftover_search_dirs) and then runs sweep_stale_sockets() with its
    --dir, --prefix and --min-age-seconds, printing one narration line with
    both counts. ``end-leftovers`` ends leftover servers only (or, with
    --dry-run, lists them), keeping those younger than --min-age-seconds or,
    with --purge-age-rule, PURGE_MIN_AGE_SECONDS, and prints one line per
    server.

    Always returns 0, so a cleanup step never fails its caller: a step that
    raises prints one "skipped" line naming the error instead.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.testing.tmux_sockets",
        description=(
            "End private tmux servers a killed test run left behind and remove stale private tmux "
            "sockets. A server on a pgai-test-<pid>-<hex> socket is ended only when <pid> is no "
            "live process; no other server is ever ended. Always exits 0."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    dir_help = (
        "the user's tmux socket directory (default: tmux-<uid> under $TMUX_TMPDIR, /tmp when unset); "
        f"per-test tmux directories (tmx-*/tmux-<uid> under ${TEST_TMUX_ROOT_ENV}, "
        f"default {FALLBACK_TEMP_ROOT}) are searched for leftover servers as well"
    )
    sweep = sub.add_parser("sweep", help="end leftover pgai-test-* servers, then remove stale sockets; always exits 0")
    sweep.add_argument("--dir", default=None, help=dir_help)
    sweep.add_argument("--prefix", default=DEFAULT_PREFIX, help=f"stale socket name prefix (default: {DEFAULT_PREFIX})")
    sweep.add_argument(
        "--min-age-seconds",
        type=float,
        default=DEFAULT_MIN_AGE_SECONDS,
        help=f"keep stale sockets younger than this (default: {DEFAULT_MIN_AGE_SECONDS:g})",
    )
    leftovers = sub.add_parser(
        "end-leftovers", help="end leftover pgai-test-* servers, one line per server; always exits 0"
    )
    leftovers.add_argument("--dir", default=None, help=dir_help)
    leftovers.add_argument("--dry-run", action="store_true", help="name each server that would be ended; end none")
    age = leftovers.add_mutually_exclusive_group()
    age.add_argument(
        "--min-age-seconds",
        type=float,
        default=0.0,
        help="keep leftover servers younger than this, a server's age being its socket file's modification "
        "time, set when the server started (default: 0, none is kept for its age)",
    )
    age.add_argument(
        "--purge-age-rule",
        action="store_true",
        help=f"keep leftover servers younger than the temp purge's age rule ({PURGE_MIN_AGE_SECONDS:g} seconds, "
        "the temp name list's default age rule)",
    )
    args = parser.parse_args(argv)

    min_age = 0.0
    if args.command == "end-leftovers":
        min_age = PURGE_MIN_AGE_SECONDS if args.purge_age_rule else args.min_age_seconds
    found: LeftoverResult | None = None
    skipped = ""
    try:
        found = end_leftover_servers(
            leftover_search_dirs(directory=args.dir),
            dry_run=getattr(args, "dry_run", False),
            min_age_seconds=min_age,
        )
    except Exception as exc:  # noqa: BLE001 - a cleanup step must never fail its caller
        skipped = str(exc)
    if args.command == "end-leftovers":
        print(f"Leftover tmux servers: skipped ({skipped})." if found is None else "\n".join(leftover_lines(found)))
        return 0
    try:
        result = sweep_stale_sockets(args.dir, prefix=args.prefix, min_age_seconds=args.min_age_seconds)
    except Exception as exc:  # noqa: BLE001 - a cleanup step must never fail its caller
        print(f"tmux_socket_sweep: skipped ({exc})")
        return 0
    line = _narrate(result, args.prefix, found)
    print(f"{line}; leftover servers skipped ({skipped})" if skipped else line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
