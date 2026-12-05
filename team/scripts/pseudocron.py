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
    stdout — one line per fired job:
        <ISO timestamp> fired (minute=<NN>): <command>
    stderr — startup info, parse errors (prefixed with ERROR), shutdown notice.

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


def parse_env(text, source="pseudocron.env"):
    """Parse pseudocron env text into a dict of NAME -> VALUE pairs.

    Accepts:
        export NAME=VALUE
        NAME=VALUE
        # comment lines
        blank lines

    Quoted values (single or double) have their outer quotes stripped so
    that spaces inside are preserved.  No shell expansion is performed.

    Args:
        text (str): Contents of the env file.
        source (str): Display name used in error messages (unused currently).

    Returns:
        dict: {name: value}
    """
    env = {}
    # Pattern matches optional 'export ', NAME=VALUE with optional quoting.
    pattern = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = pattern.match(line)
        if not m:
            continue
        name, value = m.group(1), m.group(2)
        # Strip matching outer quotes (single or double).
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        env[name] = value
    return env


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


def _shutdown(signum, frame):  # noqa: ARG001
    print(f"pseudocron shutting down (signal {signum})", file=sys.stderr)
    sys.exit(0)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def main():
    """Run the pseudocron scheduler in the foreground until SIGINT or SIGTERM.

    Reads ``pseudocron.cfg`` (and the optional ``pseudocron.env``) from the
    kanban root and fires each job on its schedule. ``--help``/``-h`` prints
    usage and exits 0 before anything is read. Exit codes: 0 on a clean stop
    by signal; 1 the kanban root is unresolved or the config file is missing.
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
        print(
            f"pseudocron starting: {len(extra_env)} vars loaded from {env_path}",
            file=sys.stderr,
        )
    except FileNotFoundError:
        print(
            f"pseudocron starting: env file not found ({env_path});"
            " jobs run with the scheduler's own environment and nothing laid over it",
            file=sys.stderr,
        )

    # Register signal handlers.
    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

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
