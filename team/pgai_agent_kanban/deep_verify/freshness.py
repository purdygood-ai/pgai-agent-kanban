"""
freshness.py — the pre-release promotion gate's classification: does the
project's deep-verify ledger hold a fresh green record for the exact
version about to be promoted to a public tag?

team/scripts/deep-verify-freshness-check.sh is the operator verb that reads
the project's ledger (via team/scripts/lib/deep_verify_ledger.sh) and calls
this module to decide whether promotion may proceed. This module is a pure
decision layer -- it reads no files and starts no processes, the same shape
classify.py uses for the cold-build verdict decision and schedule.py uses
for the scheduled-dispatch due-check. Its caller supplies every input as a
plain string or an already-parsed record dict; keeping the decision pure is
what makes it unit-testable against injected timestamps instead of the wall
clock.

Freshness policy (the one place it is stated; every refusal site quotes
this same policy back to the operator, and team/scripts/deep-verify-
freshness-check.sh's own header comment must describe it in the same
words):

  A deep-verify record satisfies promotion of version V when ALL of:
    1. The project has a record at all (the ledger is not empty / the
       project has never been deep-verified).
    2. The record's Verdict is "passed" (a hook run) or "built" (an older
       cold-build lane record). A hook run's "failed", "partial" and
       "timed-out" each refuse: a failed check, a run that left part of its
       checks out and a run stopped at its time limit are none of them a
       pass. An older record's "failed-to-build" and "could-not-attempt"
       both refuse (team/SOP-core.md, "Gates and Refusals" -- "Unusable
       build blocks; an unavailable build environment does not": neither
       is a trustworthy pass signal, and could-not-attempt in particular
       means nothing was learned about the tree at all).
    3. The record's Version field equals V exactly -- a green record for a
       DIFFERENT version does not speak for the tree state being promoted
       now, no matter how recently it ran.
    4. The record's Timestamp is no older than FRESHNESS_WINDOW_DAYS days
       (7 by default -- the same cadence the DEEP-VERIFY tier's own
       "weekly" scheduled mode uses, see schedule.py's WEEKLY_INTERVAL, so
       a record from the last on-time scheduled run is always fresh enough
       on its own) before the check runs.
    5. The record's Images field, when it has one, names at least one
       flavor team/config/container-images.txt declares -- a run that built
       only undeclared flavors (named explicitly, outside the declared
       set) does not speak for the images a release ships. A record with no
       Images field (every hook run, and a cold-build record from before
       the field, when only declared flavors could be built) satisfies this
       condition.

  Condition 1 failing is reported as RESULT_NEVER_RUN. Condition 2 failing
  is reported as the result named for the verdict: RESULT_FAILED,
  RESULT_PARTIAL or RESULT_TIMED_OUT for a hook run, RESULT_FAILED_TO_BUILD
  or RESULT_COULD_NOT_ATTEMPT for an older record (distinct results -- the
  operator's remedy differs: fix the failed check, give the run what it
  left out, find why the hook overran, fix the tree defect, or fix the
  verifying environment). Conditions 3, 4 and/or 5 failing (with condition
  2 satisfied) is reported as RESULT_STALE, carrying one reason string per
  failing condition so the refusal names a version mismatch, an age
  problem and an undeclared-only run together when more than one is true
  at once. Meeting all five conditions is RESULT_FRESH.

Usage (import):
    from pgai_agent_kanban.deep_verify.freshness import evaluate_freshness
    decision = evaluate_freshness(
        target_version="v1.2.3",
        record={
            "timestamp": "2026-01-01T03:15:00+00:00",
            "version": "v1.2.3",
            "commit": "0123abc",
            "verdict": "built",
            "detail": "docker/claude-code: built; podman/claude-code: built",
            "images": "debian,rocky9",
        },
        now=datetime.datetime(2026, 1, 3, 12, 0, tzinfo=datetime.timezone.utc),
        declared_images=("debian", "rocky9"),
    )
    decision.result   # "fresh"
    decision.age_str  # "2d8h"

    # record=None means "never run" (the ledger's latest_record() returned
    # None -- distinguish this from a malformed ledger, which raises
    # LedgerError before this module is ever reached; the caller refuses
    # that case on its own, without calling here).
    evaluate_freshness(target_version="v1.2.3", record=None, now=...).result
    # -> "never_run"

Usage (CLI, consumed by deep-verify-freshness-check.sh via
team/scripts/lib/pp_run_ops.sh):
    python3 -m pgai_agent_kanban.deep_verify.freshness \\
        [--images A,B --declared A,B] \\
        <target_version> <found:true|false> <timestamp> <version> <verdict> \\
        <now_iso> [<window_days>]
    Prints "result=<one of VALID_RESULTS>", then "age=<formatted elapsed or
    empty>", then zero or more "reason=<text>" lines (populated only for
    result=stale). Condition 5 is checked only when --declared is given.
"""

from __future__ import annotations

import datetime
import pathlib
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass

# Run by file path (``python3 .../freshness.py``) or loaded from a file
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

from pgai_agent_kanban.deep_verify.classify import (  # noqa: E402
    VERDICT_BUILT,
    VERDICT_COULD_NOT_ATTEMPT,
    VERDICT_FAILED_TO_BUILD,
)
from pgai_agent_kanban.deep_verify.hook_result import (  # noqa: E402
    VERDICT_FAILED,
    VERDICT_PARTIAL,
    VERDICT_PASSED,
    VERDICT_TIMED_OUT,
)
from pgai_agent_kanban.lib.timeutil import format_days_hours, parse_iso  # noqa: E402

# ---------------------------------------------------------------------------
# Result vocabulary. Imported (never redefined) by anything that needs to
# compare against these values structurally -- the CLI, the bash caller's
# case-dispatch (via literal string matching on the printed result= line),
# and tests.
# ---------------------------------------------------------------------------
RESULT_FRESH = "fresh"
RESULT_NEVER_RUN = "never_run"
RESULT_FAILED_TO_BUILD = "failed_to_build"
RESULT_COULD_NOT_ATTEMPT = "could_not_attempt"
RESULT_STALE = "stale"
RESULT_FAILED = "failed"
RESULT_PARTIAL = "partial"
RESULT_TIMED_OUT = "timed_out"

VALID_RESULTS = (
    RESULT_FRESH,
    RESULT_NEVER_RUN,
    RESULT_FAILED_TO_BUILD,
    RESULT_COULD_NOT_ATTEMPT,
    RESULT_STALE,
    RESULT_FAILED,
    RESULT_PARTIAL,
    RESULT_TIMED_OUT,
)

#: The verdicts that can satisfy promotion: a hook run that passed, and an
#: older cold-build lane record that built.
GREEN_VERDICTS = (VERDICT_PASSED, VERDICT_BUILT)

#: Each refusing verdict and the result it is reported as.
_REFUSING_VERDICT_RESULTS = {
    VERDICT_FAILED: RESULT_FAILED,
    VERDICT_PARTIAL: RESULT_PARTIAL,
    VERDICT_TIMED_OUT: RESULT_TIMED_OUT,
    VERDICT_FAILED_TO_BUILD: RESULT_FAILED_TO_BUILD,
    VERDICT_COULD_NOT_ATTEMPT: RESULT_COULD_NOT_ATTEMPT,
}

# Default freshness window: 7 days, matching the DEEP-VERIFY tier's own
# "weekly" scheduled cadence (pgai_agent_kanban.deep_verify.schedule.
# WEEKLY_INTERVAL) -- a record from the last on-time scheduled run always
# satisfies promotion on its own, with no separate on-demand run required.
DEFAULT_FRESHNESS_WINDOW_DAYS = 7


@dataclass(frozen=True)
class FreshnessDecision:
    """One freshness classification outcome.

    result    -- one of VALID_RESULTS.
    reasons   -- human-readable reasons the record failed to satisfy
                 promotion; non-empty only for RESULT_STALE (one entry per
                 failing condition among version mismatch, age and an
                 undeclared-only run).
    age_str   -- the record's elapsed age relative to *now*, formatted as
                 "<days>d<hours>h" (or "<hours>h" when under a day).
                 Populated whenever a record exists (RESULT_FRESH and
                 RESULT_STALE with a parseable timestamp); empty for
                 RESULT_NEVER_RUN and for every refusing verdict (age is
                 irrelevant to those -- the verdict itself refuses,
                 regardless of how recently it ran).
    """

    result: str
    reasons: tuple[str, ...] = ()
    age_str: str = ""


def evaluate_freshness(
    *,
    target_version: str,
    record: dict | None,
    now: datetime.datetime,
    window_days: int = DEFAULT_FRESHNESS_WINDOW_DAYS,
    declared_images: Sequence[str] | None = None,
) -> FreshnessDecision:
    """Classify *record* (or its absence) against promotion of
    *target_version*. See the module docstring for the full policy.

    *declared_images* is the manifest's flavor list; when given, a record
    whose "images" value (comma- or space-separated) names none of them is
    stale (condition 5). None skips that condition, as does a record with
    no "images" value.

    *record* is None for "never run" (the ledger's latest_record() returned
    None). Otherwise a dict with at least "timestamp", "version", and
    "verdict" keys, as produced by pgai_agent_kanban.deep_verify.ledger.
    latest_record() -- that function already guarantees verdict is one of
    the ledger's VALID_VERDICTS (the four hook-run verdicts and the three
    cold-build lane verdicts) and raises LedgerError for anything else; a
    malformed ledger never reaches this function at all (the caller refuses
    on the LedgerError before calling here). A verdict that is neither green
    nor a known refusing verdict is reported as RESULT_STALE naming it,
    never as fresh.

    Never raises: an unparseable timestamp is reported as a RESULT_STALE
    reason (conservative -- refuse rather than silently treating an
    unparseable timestamp as either fresh or expired) rather than
    propagating an exception the bash caller would have to catch.
    """
    if record is None:
        return FreshnessDecision(RESULT_NEVER_RUN)

    verdict = record.get("verdict")
    if verdict in _REFUSING_VERDICT_RESULTS:
        return FreshnessDecision(_REFUSING_VERDICT_RESULTS[verdict])

    record_version = record.get("version") or ""
    record_timestamp = record.get("timestamp") or ""

    reasons: list[str] = []
    age_str = ""

    if verdict not in GREEN_VERDICTS:
        reasons.append(f"record verdict {verdict!r} is not one that can satisfy promotion")

    if record_version != target_version:
        reasons.append(f"record is for version {record_version!r}, promotion target is " f"{target_version!r}")

    try:
        record_time = parse_iso(record_timestamp)
    except ValueError:
        reasons.append(f"record timestamp {record_timestamp!r} could not be parsed")
    else:
        elapsed = now - record_time
        age_str = format_days_hours(elapsed)
        window = datetime.timedelta(days=window_days)
        if elapsed > window:
            reasons.append(f"record is {age_str} old, older than the {window_days}-day " "freshness window")

    record_images = split_images(record.get("images") or "")
    if declared_images is not None and record_images and not set(record_images) & set(declared_images):
        declared_list = ", ".join(declared_images) if declared_images else "(none declared)"
        reasons.append(
            f"record covered only {', '.join(record_images)}, none of the declared images " f"({declared_list})"
        )

    if reasons:
        return FreshnessDecision(RESULT_STALE, tuple(reasons), age_str)

    return FreshnessDecision(RESULT_FRESH, (), age_str)


def split_images(value: str) -> list[str]:
    """Return the image names a comma- or space-separated *value* lists, in order."""
    return [name for name in re.split(r"[\s,]+", value) if name]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


_CLI_HELP = """\
usage: freshness.py [--images A,B --declared A,B] <target_version> <found:true|false> <timestamp> <version> <verdict> <now_iso> [<window_days>]

Decide whether the project's latest deep-verify ledger record is a fresh,
green record for the version about to be promoted.

Positional arguments:
  target_version  the version about to be promoted, e.g. v1.2.3
  found           "true" when the ledger holds a record, "false" when it is
                  empty; with "false" the next three values are ignored
                  (pass empty strings)
  timestamp       the record's Timestamp field (ISO-8601)
  version         the record's Version field
  verdict         the record's Verdict field: passed, failed, partial or
                  timed-out (a hook run); built, failed-to-build or
                  could-not-attempt (an older cold-build record)
  now_iso         the current time (ISO-8601) the record's age is measured at
  window_days     optional: the freshness window in whole days (default %d)

Options:
  --images A,B    the record's Images field (comma-separated); empty or
                  absent for a record that does not name its images
  --declared A,B  the declared flavors (team/config/container-images.txt);
                  given, a record whose images include none of them is stale
  -h, --help      print this help and exit 0

Prints result=<value>, then age=<value>, then zero or more reason=<value>
lines.

Exit codes: 0 decided (the result line carries the verdict); 1 now_iso
does not parse; 2 wrong argument list or a non-integer window_days.
"""


def main(argv: list | None = None) -> int:
    """CLI: freshness.py [--images A,B --declared A,B] <target_version>
    <found:true|false> <timestamp> <version> <verdict> <now_iso> [<window_days>]

    When <found> is "false" the remaining record fields are ignored (the
    caller passes empty strings for them). <window_days> is optional and
    defaults to DEFAULT_FRESHNESS_WINDOW_DAYS.

    Prints "result=<value>", then "age=<value>", then zero or more
    "reason=<value>" lines to stdout.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print(_CLI_HELP % DEFAULT_FRESHNESS_WINDOW_DAYS, end="")
        return 0
    options = {"--images": None, "--declared": None}
    positional: list[str] = []
    while argv:
        arg = argv.pop(0)
        flag, sep, inline = arg.partition("=")
        if flag in options:
            if sep:
                options[flag] = inline
            elif argv:
                options[flag] = argv.pop(0)
            else:
                print(f"freshness.py: {flag} needs a value", file=sys.stderr)
                return 2
            continue
        positional.append(arg)
    argv = positional
    if len(argv) not in (6, 7):
        print(
            "usage: freshness.py [--images A,B --declared A,B] <target_version> <found:true|false> "
            "<timestamp> <version> <verdict> <now_iso> [<window_days>]",
            file=sys.stderr,
        )
        return 2

    target_version, found_raw, timestamp, version, verdict, now_iso = argv[:6]
    window_days = DEFAULT_FRESHNESS_WINDOW_DAYS
    if len(argv) == 7 and argv[6]:
        try:
            window_days = int(argv[6])
        except ValueError:
            print(
                f"freshness.py: window_days must be an integer, got {argv[6]!r}",
                file=sys.stderr,
            )
            return 2

    found = found_raw.strip().lower() == "true"

    try:
        now = parse_iso(now_iso)
    except ValueError as exc:
        print(f"freshness.py: could not parse now={now_iso!r}: {exc}", file=sys.stderr)
        return 1

    record = None
    if found:
        record = {"timestamp": timestamp, "version": version, "verdict": verdict, "images": options["--images"] or ""}

    declared = split_images(options["--declared"]) if options["--declared"] is not None else None
    decision = evaluate_freshness(
        target_version=target_version, record=record, now=now, window_days=window_days, declared_images=declared
    )

    print(f"result={decision.result}")
    print(f"age={decision.age_str}")
    for reason in decision.reasons:
        print(f"reason={reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
