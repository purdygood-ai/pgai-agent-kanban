#!/usr/bin/env python3
"""
gated_suites.py -- the run plan for run-gated-suites.sh, which runs the
unit and integration gated suites (run-unit-tests.sh,
run-integration-tests.sh) from one command.

Splitting the worker budget
---------------------------
``[testing] workers`` (kanban.cfg, read by the entry point through
config_testing_workers) is the most pytest workers the two suites may have
alive between them.

    workers >= 2   concurrent: both suites start together. The unit suite
                   gets ``--workers <workers - 1>`` and the integration
                   suite ``--workers 1``. Each suite gets at least 1 and the
                   two add up to exactly ``workers``.
    workers 0, 1   sequential: the unit suite runs, then the integration
                   suite. Each gets ``--workers <workers>``, so it runs
                   single-process exactly as it does on its own. Two
                   suites cannot each have a worker without going over a
                   budget of 1, so below 2 they take turns.

A runner given ``--workers N`` runs with the smaller of N and ``[testing]
workers`` (gated_runner_lanes.py worker_budget), so neither child can go
over the budget it was handed, whatever the planner says.

Running together safely
-----------------------
In concurrent mode each child also gets:

- ``--no-scratch-sweep``. After a green run, a runner removes
  ``${PGAI_AGENT_KANBAN_TEMP_DIR}/tests``. The other suite may still be
  using that scratch, so the entry point sweeps once, after both suites
  exit 0.
- with ``--coverage``, a ``COVERAGE_FILE`` of its own under
  ``<coverage-root>/<suite>-data/``. Both runners start pytest from the
  same team/ directory, and pytest-cov combines every coverage data file
  it finds beside its own. Shared data files would mix the two suites'
  coverage. The JSON reports (``<coverage-root>/<suite>.json``) are
  unchanged.

Sequential mode passes neither: each runner runs exactly as it does when
started by hand.

Shared pre-flight lints
-----------------------
Both runners run the same quality-class pre-flight lints on the same tree
(SHARED_PREFLIGHT_LINTS names them). Whenever both suites start, in either
mode, the integration child gets ``PGAI_GATED_PREFLIGHT_SKIP`` naming those
lints, comma-separated, and skips each with one ``skipped`` line, so each
runs once, in the unit runner, whose findings file records what it finds.
The fatal pre-flight gates (breakage-class, container-engine-free) still
run in both: each runner needs them before its own pytest starts. A runner
started on its own has no such variable and runs its full list.

The integration level
---------------------
The level (``off``, ``standard`` or ``full``; the accepted set and the
default live in pgai_agent_kanban.lib.integration_level) decides which
suites start. The entry point resolves it: ``--integration``, then
``PGAI_INTEGRATION_TESTS``, then the project's ``[testing]
integration_tests``, then ``standard``.

    standard   both suites, split as above; the integration suite leaves
               out the slow tier, as it does by default
    full       both suites, split as above; the integration child also
               gets ``--full``, so the slow tier runs
    off        only the unit suite starts, alone, with ``--workers
               <workers>`` -- the whole budget, still capped by the
               runner's own worker budget -- and in sequential mode, so it
               sweeps its own scratch; the integration suite is not run

The level never changes an exit code: combine_exits combines only the
suites that ran.

At ``standard`` the integration child gets ``PGAI_SLOW_TIER_DESELECTED_FILE``
(``--deselected-file``) in its environment; each pytest session that
collects appends the number of tests it deselected for the slow tier to
that file (team/tests/conftest.py). ``report`` turns it, or the ``--count
--full`` output at ``off``, into the level record and the summary line:

    full 0          Integration tests: level full; all run.
    standard <N>    Integration tests: level standard; <N> slow-tier tests
                    not run (run-gated-suites.sh --integration full runs them).
    off <N>         Integration tests: level off; not run (<N> tests).

``<N>`` is ``unknown`` when the count cannot be taken (no session wrote the
file, or ``--count`` printed no number). The record is reporting only.

Flags common to both runners (``--coverage``, ``--verbose``,
``--reuse-if-green``) pass through to each child unchanged. Coverage is
still decided inside each runner by its own gate, and nothing here can
turn it on.

Exit codes
----------
combine_exits: 0 when every suite that ran exited 0. Otherwise the first
non-zero code in suite order (unit, then integration). A suite the level
did not start has no code and is not combined.

CLI
---
    python3 gated_suites.py plan --workers N [--integration LEVEL]
        [--deselected-file PATH] [--coverage] [--verbose]
        [--reuse-if-green] [--coverage-root DIR]
    python3 gated_suites.py combine CODE [CODE ...]
    python3 gated_suites.py level --source NAME [VALUE]
    python3 gated_suites.py report --level LEVEL [--deselected-file PATH]
        [--count-text TEXT]

``plan`` writes NUL-terminated records on stdout, read by
run-gated-suites.sh:

    mode concurrent|sequential
    say <line>                        a narration line for stdout
    dir <path>                        a directory to create before starting
    sweep-after                       sweep <temp-root>/tests after both pass
    run <suite> <runner> <envc> <NAME=value>... <argc> <arg>...
                                      one child run, in start order

``combine`` prints the combined exit code. ``level`` prints the level
VALUE reads as, from the setting NAME (``--integration``,
``PGAI_INTEGRATION_TESTS``), with one warning line on stderr when VALUE is
not an accepted level. ``report`` prints two lines: the level record, then
the summary line; ``level`` reads ``standard``, with one warning line, when
pgai_agent_kanban.lib.integration_level cannot be imported. Each exits 0, or
2 on a usage error (argparse).
"""

from __future__ import annotations

import argparse
import pathlib
import sys
from dataclasses import dataclass, field
from collections.abc import Sequence

# (suite, runner basename) in start order. The runners sit beside
# run-gated-suites.sh in the same scripts/ directory.
SUITES: tuple[tuple[str, str], ...] = (
    ("unit", "run-unit-tests.sh"),
    ("integration", "run-integration-tests.sh"),
)

CONCURRENT = "concurrent"
SEQUENTIAL = "sequential"

# The smallest budget that gives each suite a worker of its own.
MIN_CONCURRENT_WORKERS = len(SUITES)

# The integration levels (pgai_agent_kanban.lib.integration_level LEVELS
# classifies a raw value; these name the three the plan branches on).
LEVEL_OFF = "off"
LEVEL_STANDARD = "standard"
LEVEL_FULL = "full"
PLAN_LEVELS: tuple[str, ...] = (LEVEL_OFF, LEVEL_STANDARD, LEVEL_FULL)

# The environment variable naming the file each integration pytest session
# appends its slow-tier deselection count to (team/tests/conftest.py).
DESELECTED_FILE_ENV = "PGAI_SLOW_TIER_DESELECTED_FILE"

# The not-run count when it cannot be taken.
UNKNOWN_COUNT = "unknown"

# The environment variable naming, comma-separated, the quality-class
# pre-flight lints a runner skips because another runner of the same gated
# run runs them (team/scripts/lib/gated_runner_lint.sh,
# gated_runner_take_preflight_skip_list).
PREFLIGHT_SKIP_ENV = "PGAI_GATED_PREFLIGHT_SKIP"

# The quality-class pre-flight lints run-unit-tests.sh and
# run-integration-tests.sh both run, by the name each passes to
# gated_runner_run_quality_lint, in the integration runner's order. The
# integration child of a two-suite plan skips them.
SHARED_PREFLIGHT_LINTS: tuple[str, ...] = (
    "test_anti_patterns",
    "skip_cites_real_bug",
    "icd_freshness",
    "icd_compat",
    "operator_verb_docs_freshness",
    "engine_size_dupe",
    "env_bootstrap",
    "help_presence",
    "temp_names",
    "hygiene",
    "dashboard_network_git_gate",
    "dual_channel_pair",
    "inline_python",
    "section_parsers",
    "docker_helper_path",
    "python_duplicates",
    "api_route_impl",
    "echo_pipe_grep_q",
    "governance_byte_budget",
)


@dataclass(frozen=True)
class SuiteRun:
    """One child runner invocation: its suite, runner, flags and extra env."""

    suite: str
    runner: str
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class SuitesPlan:
    """How the two suites run, in start order, plus what to narrate."""

    mode: str
    runs: list[SuiteRun]
    say: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    sweep_after: bool = False


def split_workers(workers: int) -> dict[str, int] | None:
    """Each suite's share of *workers* when the suites can run together.

    Returns None when *workers* is below MIN_CONCURRENT_WORKERS, where the
    suites run one after the other instead. Otherwise the integration suite
    gets 1 and the unit suite the rest, so the shares sum to *workers*.
    """
    if workers < MIN_CONCURRENT_WORKERS:
        return None
    return {"unit": workers - 1, "integration": 1}


def _passthrough(coverage: bool, verbose: bool, reuse_if_green: bool) -> list[str]:
    flags: list[str] = []
    if coverage:
        flags.append("--coverage")
    if verbose:
        flags.append("--verbose")
    if reuse_if_green:
        flags.append("--reuse-if-green")
    return flags


def plan_suites(
    workers: int,
    *,
    integration: str = LEVEL_STANDARD,
    deselected_file: str = "",
    coverage: bool = False,
    verbose: bool = False,
    reuse_if_green: bool = False,
    coverage_root: str = "",
) -> SuitesPlan:
    """Build the run plan for one run-gated-suites.sh invocation.

    *workers* is ``[testing] workers``. *integration* is the resolved
    integration level (see "The integration level" in the module
    docstring). *deselected_file*, at ``standard``, is the file the
    integration child's pytest sessions append their slow-tier deselection
    count to. *coverage_root* is the directory the runners write their
    coverage JSON into; concurrent coverage runs keep their data files in
    a subdirectory of it per suite.
    """
    if workers < 0:
        raise ValueError(f"workers must be a non-negative whole number, got {workers}")
    if integration not in PLAN_LEVELS:
        raise ValueError(f"integration must be one of {', '.join(PLAN_LEVELS)}, got {integration!r}")
    passthrough = _passthrough(coverage, verbose, reuse_if_green)

    if integration == LEVEL_OFF:
        unit_suite, unit_runner = SUITES[0]
        plan = SuitesPlan(mode=SEQUENTIAL, runs=[])
        plan.say.append(
            f"Gated suites: integration level off; running {unit_suite} alone with --workers {workers}, the whole "
            f"[testing] workers budget; the integration suite is not run at this level."
        )
        plan.runs.append(
            SuiteRun(suite=unit_suite, runner=unit_runner, argv=["--workers", str(workers), *passthrough])
        )
        return plan

    integration_extra = ["--full"] if integration == LEVEL_FULL else []
    integration_env: dict[str, str] = {PREFLIGHT_SKIP_ENV: ",".join(SHARED_PREFLIGHT_LINTS)}
    if integration == LEVEL_STANDARD and deselected_file:
        integration_env[DESELECTED_FILE_ENV] = deselected_file
    shares = split_workers(workers)

    if shares is None:
        plan = SuitesPlan(mode=SEQUENTIAL, runs=[])
        plan.say.append(
            f"Gated suites: [testing] workers = {workers} is below {MIN_CONCURRENT_WORKERS}, too few to give "
            f"each suite a worker of its own; running "
            + ", then ".join(suite for suite, _ in SUITES)
            + ", one after the other."
        )
        for suite, runner in SUITES:
            extra = integration_extra if suite == "integration" else []
            env = dict(integration_env) if suite == "integration" else {}
            plan.runs.append(
                SuiteRun(suite=suite, runner=runner, argv=["--workers", str(workers), *extra, *passthrough], env=env)
            )
        plan.say.append(_level_narration(integration))
        plan.say.append(_shared_preflight_narration())
        return plan

    plan = SuitesPlan(mode=CONCURRENT, runs=[], sweep_after=True)
    plan.say.append(
        f"Gated suites: [testing] workers = {workers}; running "
        + " and ".join(f"{suite} (--workers {shares[suite]})" for suite, _ in SUITES)
        + f" at the same time -- {sum(shares.values())} workers in total."
    )
    for suite, runner in SUITES:
        env: dict[str, str] = dict(integration_env) if suite == "integration" else {}
        if coverage and coverage_root:
            data_dir = f"{coverage_root.rstrip('/')}/{suite}-data"
            plan.dirs.append(data_dir)
            env["COVERAGE_FILE"] = f"{data_dir}/.coverage"
        extra = integration_extra if suite == "integration" else []
        plan.runs.append(
            SuiteRun(
                suite=suite,
                runner=runner,
                argv=["--workers", str(shares[suite]), "--no-scratch-sweep", *extra, *passthrough],
                env=env,
            )
        )
    plan.say.append(_level_narration(integration))
    plan.say.append(_shared_preflight_narration())
    return plan


def _shared_preflight_narration() -> str:
    """The plan line saying which runner runs the shared pre-flight lints."""
    return (
        f"Gated suites: unit runs the {len(SHARED_PREFLIGHT_LINTS)} quality-class pre-flight lints both runners "
        f"carry and integration skips them ({PREFLIGHT_SKIP_ENV}), so each runs once."
    )


def _level_narration(integration: str) -> str:
    """The plan line naming what the integration child runs at *integration*
    (``standard`` or ``full``)."""
    if integration == LEVEL_FULL:
        return "Gated suites: integration level full; the integration suite runs with --full, slow tier included."
    return (
        "Gated suites: integration level standard; the integration suite leaves out the slow tier "
        "(run-gated-suites.sh --integration full runs it)."
    )


def requested_workers(run: SuiteRun) -> int:
    """The ``--workers`` value in *run*'s argv (the last one wins, as in the
    runners' own parse loop). Raises ValueError when there is none."""
    argv = run.argv
    for index in range(len(argv) - 2, -1, -1):
        if argv[index] == "--workers":
            return int(argv[index + 1])
    raise ValueError(f"{run.runner} argv carries no --workers: {argv}")


def peak_workers(plan: SuitesPlan) -> int:
    """The most workers the plan can have alive at once: the sum of the
    children's ``--workers`` when they run together, the largest single
    one when they take turns."""
    counts = [requested_workers(run) for run in plan.runs]
    if plan.mode == CONCURRENT:
        return sum(counts)
    return max(counts, default=0)


def combine_exits(codes: Sequence[int]) -> int:
    """The entry point's exit code: 0 when every suite that ran exited 0,
    otherwise the first non-zero code in suite order.

    *codes* holds one code per suite that ran, in suite order; a suite the
    integration level did not start has none, so the level never changes
    the result for the suites that did run.
    """
    for code in codes:
        if code != 0:
            return code
    return 0


def read_deselected_count(path: str | pathlib.Path | None) -> int | None:
    """The slow-tier deselection count the integration sessions wrote to
    *path*: the sum of its one-number lines (one per pytest session that
    collected). None when there is no file, no line, or a line that is not
    a non-negative whole number -- a count that cannot be taken."""
    if not path:
        return None
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not all(line.isdigit() for line in lines):
        return None
    return sum(int(line) for line in lines)


def parse_count_text(text: str | None) -> int | None:
    """The number ``run-integration-tests.sh --count`` printed: its last
    non-blank stdout line as a non-negative whole number, else None."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines or not lines[-1].isdigit():
        return None
    return int(lines[-1])


@dataclass(frozen=True)
class LevelReport:
    """The level record (``<level> <not-run count>``) and the summary line."""

    record: str
    line: str


def level_report(level: str, not_run: int | None) -> LevelReport:
    """The record and summary line for *level* with *not_run* tests left out
    (None: unknown). At ``full`` the count is always 0."""
    if level not in PLAN_LEVELS:
        raise ValueError(f"level must be one of {', '.join(PLAN_LEVELS)}, got {level!r}")
    if level == LEVEL_FULL:
        return LevelReport(record=f"{LEVEL_FULL} 0", line="Integration tests: level full; all run.")
    count = UNKNOWN_COUNT if not_run is None else str(not_run)
    record = f"{level} {count}"
    if level == LEVEL_OFF:
        detail = "count unknown" if not_run is None else f"{not_run} tests"
        return LevelReport(record=record, line=f"Integration tests: level off; not run ({detail}).")
    how = "run-gated-suites.sh --integration full runs them"
    if not_run is None:
        line = f"Integration tests: level standard; slow-tier tests not run, count unknown ({how})."
    else:
        line = f"Integration tests: level standard; {not_run} slow-tier tests not run ({how})."
    return LevelReport(record=record, line=line)


def classify_setting(value: str, source: str) -> tuple[str, str]:
    """Classify one level setting *value* given through *source* (the flag or
    variable name) with pgai_agent_kanban.lib.integration_level.

    Returns ``(level, warning)``: the level it reads as, and one warning line
    when *value* is not an accepted level (``""`` otherwise). Raises
    ImportError when the package is not beside this file's tree.
    """
    _put_own_package_root_on_path()
    from pgai_agent_kanban.lib import integration_level  # noqa: PLC0415 -- only the level subcommand needs it

    resolved = integration_level.classify(value)
    warning = ""
    if resolved.form == integration_level.FORM_INVALID:
        warning = (
            f"[gated-suites] integration test level: {source} = '{resolved.raw}' is not one of "
            f"{', '.join(integration_level.LEVELS)}; reading {resolved.level}"
        )
    return resolved.level, warning


def _put_own_package_root_on_path() -> None:
    """Put the directory holding this tree's pgai_agent_kanban/ package --
    scripts/lib/../.. (team/ in a repository, the kanban root in an install)
    -- at the front of sys.path, so the import resolves from this tree."""
    root = str(pathlib.Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)


def encode_plan(plan: SuitesPlan) -> str:
    """Render *plan* as the NUL-terminated record stream the shell reads."""
    tokens: list[str] = ["mode", plan.mode]
    for line in plan.say:
        tokens += ["say", line]
    for path in plan.dirs:
        tokens += ["dir", path]
    if plan.sweep_after:
        tokens.append("sweep-after")
    for run in plan.runs:
        env_pairs = [f"{name}={value}" for name, value in run.env.items()]
        tokens += ["run", run.suite, run.runner, str(len(env_pairs)), *env_pairs, str(len(run.argv)), *run.argv]
    return "".join(f"{token}\0" for token in tokens)


def _non_negative_int(text: str) -> int:
    try:
        value = int(text, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a non-negative whole number, got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"expected a non-negative whole number, got {text!r}")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gated_suites.py",
        description="Plan how run-gated-suites.sh runs the unit and integration gated suites.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser(
        "plan",
        help="print the run plan as NUL-terminated records",
        description=(
            "Print the run plan as NUL-terminated records (mode, say, dir, sweep-after, run): "
            "concurrent with the worker budget split when workers >= 2, sequential below."
        ),
    )
    plan.add_argument("--workers", type=_non_negative_int, required=True, help="[testing] workers")
    plan.add_argument("--coverage", action="store_true", help="pass --coverage to both runners")
    plan.add_argument("--verbose", action="store_true", help="pass --verbose to both runners")
    plan.add_argument("--reuse-if-green", action="store_true", help="pass --reuse-if-green to both runners")
    plan.add_argument(
        "--coverage-root",
        default="",
        help="the runners' coverage directory; concurrent coverage runs keep per-suite data files under it",
    )
    plan.add_argument(
        "--integration",
        choices=PLAN_LEVELS,
        default=LEVEL_STANDARD,
        help="the resolved integration level: off starts only unit, full passes --full to integration",
    )
    plan.add_argument(
        "--deselected-file",
        default="",
        help=f"at standard, the file the integration child's sessions append their slow-tier "
        f"deselection count to ({DESELECTED_FILE_ENV})",
    )
    combine = sub.add_parser(
        "combine", help="print the combined exit code of the suites that ran, in suite order"
    )
    combine.add_argument(
        "codes", nargs="+", type=_non_negative_int, help="each suite's exit code, in suite order; only suites that ran"
    )
    level = sub.add_parser(
        "level",
        help="print the integration level a setting's value reads as",
        description=(
            "Print the integration level VALUE reads as (off, standard or full); an absent or blank VALUE "
            "reads standard silently, any other value standard with one warning line on stderr."
        ),
    )
    level.add_argument("--source", required=True, help="the setting VALUE came from, named in the warning")
    level.add_argument("value", nargs="?", default="", help="the value as given")
    report = sub.add_parser(
        "report",
        help="print the level record and the summary line",
        description="Print the level record '<level> <not-run count>', then the 'Integration tests:' summary line.",
    )
    report.add_argument("--level", required=True, choices=PLAN_LEVELS, help="the level the run used")
    report.add_argument(
        "--deselected-file", default="", help="at standard, the file the integration sessions wrote their counts to"
    )
    report.add_argument(
        "--count-text", default=None, help="at off, the stdout of run-integration-tests.sh --count --full"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the suites planner CLI.

    ``plan --workers N [...]`` writes the plan (both suites, or unit alone
    at level off) to stdout as the record stream the entry point reads;
    ``combine CODE...`` prints the combined exit code (0 when every suite
    that ran exited 0, else the first non-zero in suite order); ``level``
    and ``report`` are described in the module docstring. Exits 0; 2 on a
    usage error (argparse).
    """
    args = _build_parser().parse_args(argv)
    if args.command == "combine":
        print(combine_exits(args.codes))
        return 0
    if args.command == "level":
        try:
            level, warning = classify_setting(args.value, args.source)
        except ImportError as exc:
            # The one warning line for this setting; the level reads standard.
            print(
                f"[gated-suites] integration test level: cannot classify {args.source} = '{args.value}': "
                f"pgai_agent_kanban.lib.integration_level is not importable beside "
                f"{pathlib.Path(__file__).resolve()} ({exc}); reading {LEVEL_STANDARD}",
                file=sys.stderr,
            )
            print(LEVEL_STANDARD)
            return 0
        if warning:
            print(warning, file=sys.stderr)
        print(level)
        return 0
    if args.command == "report":
        if args.level == LEVEL_OFF:
            not_run = parse_count_text(args.count_text)
        elif args.level == LEVEL_STANDARD:
            not_run = read_deselected_count(args.deselected_file)
        else:
            not_run = 0
        result = level_report(args.level, not_run)
        print(result.record)
        print(result.line)
        return 0
    plan = plan_suites(
        args.workers,
        integration=args.integration,
        deselected_file=args.deselected_file,
        coverage=args.coverage,
        verbose=args.verbose,
        reuse_if_green=args.reuse_if_green,
        coverage_root=args.coverage_root,
    )
    sys.stdout.write(encode_plan(plan))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
