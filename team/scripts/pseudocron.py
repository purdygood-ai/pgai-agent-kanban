#!/usr/bin/env python3
"""pseudocron.py — Foreground cron-like scheduler for sandboxed environments.

Reads pseudocron.cfg (schedule) and pseudocron.env (environment) from the
kanban root directory, then loops forever firing jobs whose minute value
matches the current minute.

Each job runs with cwd set to the resolved kanban root so that ROOT-RELATIVE
command strings in pseudocron.cfg (e.g. "scripts/wake-batch.sh --agent=pm")
resolve correctly regardless of where pseudocron.py itself was launched from.

Usage:
    python3 pseudocron.py [--help]

    --help, -h prints this usage text and exits 0 immediately — before the
    config file is read or the signal handlers are installed — and starts
    no scheduler loop. With no arguments, the script runs the scheduler
    described below.

Environment:
    PGAI_AGENT_KANBAN_ROOT_PATH          Root directory containing
                                         pseudocron.cfg and pseudocron.env
                                         (canonical var).

Output:
    Every line the scheduler writes goes to stderr; --help alone prints to
    stdout. On stderr:
      - one heartbeat line per fired job:
            <ISO timestamp> fired (minute=<NN>): <command>
      - startup info, parse errors (prefixed with ERROR), one WARNING line
        per pseudocron.env value holding shell expansion syntax that is used
        as written, shutdown notice.

One scheduler per kanban root:
    Before it reads pseudocron.cfg or pseudocron.env, the scheduler takes
    the lock <kanban root>/locks/scheduler/pseudocron.lock (holder
    pseudocron, its pid, op pseudocron-scheduler, task none) and holds it
    for as long as it runs. A second start for the same root finds it held,
    prints a pseudocron.already_running error naming the lock and the
    holder's pid, and exits 3 having loaded and fired nothing. The flock is
    on a descriptor jobs do not inherit, so the kernel drops it when the
    scheduler ends however it ends: a lock left by a dead scheduler never
    refuses a start. Schedulers of different roots hold different locks.
    scripts/release-locks.sh lists the lock with its holder.

Exit codes:
    0  stopped by SIGINT or SIGTERM
    1  the kanban root is unresolved, the config file is missing, or the
       lock could not be taken (pseudocron.lock_unavailable)
    3  another scheduler already runs for this kanban root
       (pseudocron.already_running)

Jobs:
    Each fired job runs as ``bash -c <command>`` in a session of its own
    (as under real cron), so it is not in the scheduler's process group or
    attached to the scheduler's terminal. Closing the terminal or tmux pane
    the scheduler runs in, or pressing Ctrl-C there, reaches the scheduler
    only, never a job it started.

Stop:
    SIGINT (Ctrl-C) or SIGTERM — clean exit with status 0.
    Already-running child processes are not killed.
"""

import argparse
import os
import pathlib
import re
import signal
import subprocess
import sys
import time

# Canonical root resolver — must be importable before using resolve_kanban_root().
# The sys.path insert mirrors the pattern used by lint_changelog_freshness.py:
# scripts/ lives at team/scripts/, so team/ is one directory up.
_TEAM_DIR = str(pathlib.Path(__file__).resolve().parent.parent)
if _TEAM_DIR not in sys.path:
    sys.path.insert(0, _TEAM_DIR)


# ---------------------------------------------------------------------------
# Parsers (importable by unit tests)
# ---------------------------------------------------------------------------


def parse_config(text, source="pseudocron.cfg"):
    """Parse pseudocron config text into a list of (minute, command) tuples.

    Skips blank lines and lines whose first non-whitespace character is '#'.
    Logs parse errors to stderr and skips the offending line; does not raise.

    Args:
        text (str): Contents of the config file.
        source (str): Display name used in error messages.

    Returns:
        list of (int, str): Valid (minute, command) pairs.
    """
    jobs = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        # Split on whitespace: first token is minute, rest is command.
        parts = re.split(r"\s+", line, maxsplit=1)
        minute_str = parts[0]
        command = parts[1].strip() if len(parts) > 1 else ""

        # Validate minute field.
        try:
            minute = int(minute_str)
        except ValueError:
            print(
                f"ERROR {_ts()} parse error {source} line {lineno}:" f' invalid minute "{minute_str}"',
                file=sys.stderr,
            )
            continue
        if not 0 <= minute <= 59:
            print(
                f"ERROR {_ts()} parse error {source} line {lineno}:" f" minute {minute} out of range 0-59",
                file=sys.stderr,
            )
            continue

        # Validate command field.
        if not command:
            print(
                f"ERROR {_ts()} parse error {source} line {lineno}: empty command",
                file=sys.stderr,
            )
            continue

        jobs.append((minute, command))
    return jobs


def crontab_text(jobs: list[tuple[int, str]], root: str) -> str:
    """Render parsed jobs as crontab lines that fire on the same schedule.

    pseudocron fires a job every hour at its minute, and a command listed at
    several minutes is listed once per minute; each distinct command becomes
    one ``<minutes> * * * * <command>`` line, its minutes comma-joined in
    ascending order, in the order the commands first appear. A job runs with
    the kanban root as its working directory, so a command whose first word
    is a root-relative path (``scripts/wake-batch.sh ...``) is written with
    that path anchored at *root*, the form a crontab line carries; any other
    command is copied as written. The dashboard's schedule readers parse
    this to show a pseudocron host's schedule.

    Args:
        jobs: ``(minute, command)`` pairs, as ``parse_config`` returns them.
        root: The kanban root the jobs run in.

    Returns:
        One crontab line per distinct command, newline-terminated; "" for no
        jobs.
    """
    minutes: dict[str, set[int]] = {}
    for minute, command in jobs:
        first = command.split(maxsplit=1)[0]
        if "/" in first and not first.startswith(("/", "~", "$")):
            command = f"{root.rstrip('/')}/{command}"
        minutes.setdefault(command, set()).add(minute)
    return "".join(
        f"{','.join(str(m) for m in sorted(mins))} * * * * {command}\n" for command, mins in minutes.items()
    )


# One env-file assignment: optional 'export ', then NAME=VALUE.
_ENV_ASSIGNMENT = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")

# The shell forms the start-time check flags, as the WARNING text names them.
_SHELL_FORMS = "$NAME, $1, $$, ${...}, $(...), a backquote or a leading ~/"

# A character after '$' that makes a shell expand it: a name, a digit, '$', '{' or '('.
_EXPANDING_AFTER_DOLLAR = re.compile(r"[A-Za-z0-9_${(]")


def _shell_would_expand(value):
    """Return True when a shell would expand something in ``NAME=value``.

    Read as a shell reads an assignment's value: a ``$`` followed by a name,
    a digit, ``$``, ``{`` or ``(``; a backquote; or a leading ``~`` followed
    by ``/`` or the end of the value. A single-quoted span is literal (a
    ``'`` inside double quotes is an ordinary character, and an unclosed
    single quote runs to the end of the value), and a backslash outside
    single quotes keeps the character after it literal, so ``a\\$b`` is
    not flagged.
    """
    if value == "~" or value.startswith("~/"):
        return True
    quote = ""
    escaped = False
    for index, char in enumerate(value):
        if quote == "'":
            if char == "'":
                quote = ""
            continue
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
        elif char == "'" and not quote:
            quote = "'"
        elif char == '"':
            quote = "" if quote == '"' else '"'
        elif char == "`":
            return True
        elif char == "$" and _EXPANDING_AFTER_DOLLAR.match(value, index + 1):
            return True
    return False


def _env_assignments(text):
    """Yield ``(lineno, name, raw_value)`` for each assignment line in env text.

    Blank lines, comment lines and lines of any other shape are skipped.
    *raw_value* is everything after the ``=``, quotes included.
    """
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_ASSIGNMENT.match(line)
        if m:
            yield lineno, m.group(1), m.group(2)


def parse_env(text, source="pseudocron.env"):
    """Parse pseudocron env text into a dict of NAME -> VALUE pairs.

    Accepts:
        export NAME=VALUE
        NAME=VALUE
        # comment lines
        blank lines

    Quoted values (single or double) have their outer quotes stripped so
    that spaces inside are preserved.  No shell expansion is performed: a
    value holding ``$NAME`` or ``$(...)`` is returned as written.
    ``unexpanded_values`` names the variables where that differs from
    what a shell would do.

    Args:
        text (str): Contents of the env file.
        source (str): Display name used in error messages (unused currently).

    Returns:
        dict: {name: value}
    """
    env = {}
    for _lineno, name, value in _env_assignments(text):
        # Strip matching outer quotes (single or double).
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        env[name] = value
    return env


def unexpanded_values(text):
    """List the env assignments whose value a shell would expand but pseudocron does not.

    A value is listed when, outside any single-quoted span, it holds a
    ``$`` followed by a name, a digit, ``$``, ``{`` or ``(`` (``$NAME``,
    ``$1``, ``$$``, ``${...}``, ``$(...)``) or a backquote, or when it
    begins with ``~`` followed by ``/`` or the end of the value. A
    single-quoted span is literal in a shell too, so ``'$literal'`` is not
    listed, and neither is a ``$`` or backquote behind a backslash
    (``a\\$b``). Nothing is changed: ``parse_env`` still returns these
    values as written.

    Args:
        text (str): Contents of the env file.

    Returns:
        list of (int, str): ``(line number, variable name)`` pairs, in file order.
    """
    return [
        (lineno, name)
        for lineno, name, value in _env_assignments(text)
        if _shell_would_expand(value)
    ]


def unexpanded_value_warning(source, lineno, name):
    """The stderr line naming one env value that is used as written, not expanded."""
    return (
        f"WARNING {_ts()} {source} line {lineno}: {name} holds shell expansion syntax"
        f" ({_SHELL_FORMS}); pseudocron does not expand it, so every job"
        f" gets the value as written. Remedy: write the literal value on line {lineno} of {source}"
        f" (expand it once in a shell and paste the result)."
    )


# ---------------------------------------------------------------------------
# Argument parsing (importable by unit tests)
# ---------------------------------------------------------------------------


def _parse_args(argv=None):
    """Parse command-line arguments.

    The scheduler takes no positional or optional arguments beyond the
    standard --help/-h. Building the parser this way gives --help/-h an
    argparse-generated usage banner and, critically, lets it be checked
    (via main() calling this function first) before the config file is
    read or the signal handlers are installed.

    Args:
        argv (list of str, optional): Argument vector to parse. Defaults
            to sys.argv[1:] when None (argparse's own default).

    Returns:
        argparse.Namespace: Empty namespace — parsing succeeds for a bare
        invocation and exits the process for --help/-h or an unrecognized
        argument (argparse's standard behavior).
    """
    parser = argparse.ArgumentParser(
        prog="pseudocron.py",
        description=(
            "Foreground cron-like scheduler for sandboxed environments. "
            "Reads pseudocron.cfg (schedule) and pseudocron.env "
            "(environment) from the kanban root named by "
            "PGAI_AGENT_KANBAN_ROOT_PATH, then loops forever firing jobs "
            "whose minute value matches the current minute. Stop with "
            "SIGINT (Ctrl-C) or SIGTERM."
        ),
    )
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _ts():
    """Return current UTC time as an ISO 8601 string (seconds precision)."""
    t = time.gmtime()
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", t)


def spawn_job(command, env, cwd):
    """Start one job as ``bash -c command`` in a new session; do not wait.

    ``start_new_session=True`` makes the job a session (and process group)
    leader of its own, as cron does: a SIGHUP from the scheduler's terminal
    or tmux pane closing, or a SIGINT typed there, reaches the scheduler's
    group only, so a wake driver started here runs to completion whatever
    happens to the scheduler.

    Args:
        command (str): The job's shell command line.
        env (dict): The job's environment.
        cwd (str): The directory the job runs in (the kanban root).

    Returns:
        subprocess.Popen: The started job.
    """
    return subprocess.Popen(
        ["bash", "-c", command],
        env=env,
        cwd=cwd,
        start_new_session=True,
    )


#: Exit status of a start refused because another scheduler holds this root's lock.
EXIT_ALREADY_RUNNING = 3


def take_scheduler_lock(root):
    """Take this kanban root's scheduler lock, or refuse the start and exit.

    The lock is ``<root>/locks/scheduler/pseudocron.lock``
    (``ops.locks.scheduler_lock_path``), taken without waiting through
    ``ops.locks.acquire_lock``: the record names holder ``pseudocron``, this
    process's pid, op ``pseudocron-scheduler`` and task ``none``, and the
    flock lives on a descriptor child processes do not inherit, so it ends
    with this process. A dead scheduler's flock is already gone, so its
    leftover record never refuses a start.

    Args:
        root (str): The resolved kanban root.

    Returns:
        HeldLock: The held lock; keep it for the scheduler's whole life.

    Exits:
        3 when another process holds the lock, 1 when the lock cannot be
        taken at all; each prints a dual-channel error to stderr first.
    """
    from pgai_agent_kanban.lib.error_contract import emit_error_contract, shell_quote
    from pgai_agent_kanban.ops.errors import IoError
    from pgai_agent_kanban.ops.locks import LockContended, acquire_lock, lock_file_verdict, scheduler_lock_path
    from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command

    lock = scheduler_lock_path(root)
    try:
        return acquire_lock(lock, holder="pseudocron", pid=os.getpid(), op="pseudocron-scheduler", task="none")
    except LockContended as exc:
        pid = exc.pid or "unknown"
        listing = installed_script_command(root, "release-locks.sh")
        message = (
            f"pseudocron.py refused to start: another scheduler already runs for kanban root {root}; "
            f"its lock {lock} is held by pid {pid} ({exc.describe()}). One scheduler runs per kanban root, "
            "so this start loaded no schedule and fired no job."
        )
        if pid.isdigit() and lock_file_verdict(lock, exc.record) == "held":
            remedy = (
                f"Leave the running scheduler (pid {pid}) in place, or stop it first with: kill {pid} "
                f"-- then start pseudocron.py again. List the lock and its holder with: {listing}"
            )
        else:
            remedy = (
                f"The holder is not a process this host can see (another pid namespace, such as the kanban "
                f"container). List the lock and its holder with: {listing}"
            )
        # BLOCK-WORTHY (docs/blocking-site-census.md): a second scheduler for
        # one kanban root fires every job twice -- two wakes per agent each
        # minute -- so the start is refused before anything is loaded.
        # CENSUS-ANCHOR: pseudocron-already-running-01
        emit_error_contract("pseudocron.already_running", message, remedy)
        sys.exit(EXIT_ALREADY_RUNNING)
    except IoError as exc:
        message = (
            f"pseudocron.py refused to start: it could not take its single-instance lock {lock} ({exc}). "
            "Without the lock a second scheduler for this root could not be refused, so this start loaded "
            "no schedule and fired no job."
        )
        remedy = (
            f"ls -ld {shell_quote(str(lock.parent.parent))} {shell_quote(str(lock.parent))} -- make the lock "
            "folder writable by the user that runs pseudocron.py (id -un names it), then start pseudocron.py again."
        )
        # BLOCK-WORTHY (docs/blocking-site-census.md): without the lock the
        # one-scheduler rule cannot be kept, and jobs could fire twice.
        # CENSUS-ANCHOR: pseudocron-lock-unavailable-01
        emit_error_contract("pseudocron.lock_unavailable", message, remedy)
        sys.exit(1)


def _shutdown(signum, frame):  # noqa: ARG001
    print(f"pseudocron shutting down (signal {signum})", file=sys.stderr)
    sys.exit(0)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def main():
    """Run the pseudocron scheduler in the foreground until SIGINT or SIGTERM.

    Takes the kanban root's scheduler lock (:func:`take_scheduler_lock`),
    then reads ``pseudocron.cfg`` (and the optional ``pseudocron.env``) from
    the kanban root and fires each job on its schedule. ``--help``/``-h``
    prints usage and exits 0 before anything is read. Exit codes: 0 on a
    clean stop by signal; 1 the kanban root is unresolved, the config file is
    missing or the lock cannot be taken; 3 another scheduler holds the lock.
    """
    # Argument parsing runs before anything else: --help/-h must exit 0
    # without loading the config file or installing signal handlers, so an
    # operator asking for usage never triggers a live scheduler run.
    _parse_args()

    # Resolve root directory through the canonical resolver — fails loud when
    # PGAI_AGENT_KANBAN_ROOT_PATH is unset or empty (source-then-fail-loud contract).
    try:
        from pgai_agent_kanban.env import resolve_kanban_root

        root = str(resolve_kanban_root())
    except RuntimeError as exc:
        print(f"ERROR pseudocron: {exc}", file=sys.stderr)
        sys.exit(1)

    # One scheduler per kanban root: the lock is taken before the schedule
    # or the environment is read, so a refused second start loads nothing
    # and fires nothing. It is released on every exit path below; a kill
    # that skips them still drops the flock with the process.
    scheduler_lock = take_scheduler_lock(root)
    try:
        # The stop handlers go in before the first "pseudocron starting" line,
        # so a SIGINT or SIGTERM sent once that line is seen always takes the
        # clean exit that releases the lock and removes its file.
        signal.signal(signal.SIGINT, _shutdown)
        signal.signal(signal.SIGTERM, _shutdown)
        _run_scheduler(root)
    finally:
        scheduler_lock.release()


def _run_scheduler(root):
    """Load the schedule and environment of *root* and fire jobs until a signal stops it.

    The SIGINT/SIGTERM handlers (:func:`_shutdown`) are installed by :func:`main` before this runs.
    """
    cfg_path = os.path.join(root, "pseudocron.cfg")
    env_path = os.path.join(root, "pseudocron.env")

    # Load config (required).
    try:
        with open(cfg_path) as fh:
            cfg_text = fh.read()
    except FileNotFoundError:
        print(
            f"ERROR pseudocron: config file not found: {cfg_path}",
            file=sys.stderr,
        )
        sys.exit(1)

    jobs = parse_config(cfg_text, source=cfg_path)
    print(
        f"pseudocron starting: {len(jobs)} jobs loaded from {cfg_path}",
        file=sys.stderr,
    )

    # Load env (optional).
    child_env = os.environ.copy()
    try:
        with open(env_path) as fh:
            env_text = fh.read()
        extra_env = parse_env(env_text, source=env_path)
        child_env.update(extra_env)
        flagged = unexpanded_values(env_text)
        print(
            f"pseudocron starting: {len(extra_env)} vars loaded from {env_path},"
            f" {len(flagged)} flagged as not expanded",
            file=sys.stderr,
        )
        # One line per flagged variable; the values are still passed unchanged.
        for lineno, name in flagged:
            print(unexpanded_value_warning(env_path, lineno, name), file=sys.stderr)
    except FileNotFoundError:
        print(
            f"pseudocron starting: env file not found ({env_path});"
            " jobs run with the scheduler's own environment and nothing laid over it",
            file=sys.stderr,
        )

    # Main loop.
    while True:
        now = time.time()
        target = (int(now / 60) + 1) * 60
        sleep_seconds = target - now + 0.89
        # Positive-sleep guard: never pass a non-positive value to sleep().
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

        current_minute = time.localtime().tm_min
        ts = _ts()

        for minute, command in jobs:
            if minute != current_minute:
                continue
            print(f"{ts} fired (minute={minute:02d}): {command}", file=sys.stderr)
            sys.stdout.flush()
            try:
                spawn_job(command, env=child_env, cwd=root)
            except Exception as exc:  # noqa: BLE001
                print(
                    f"ERROR {ts} spawn failed (minute={minute:02d}):" f" {command} ({type(exc).__name__}: {exc})",
                    file=sys.stderr,
                )


if __name__ == "__main__":
    main()
