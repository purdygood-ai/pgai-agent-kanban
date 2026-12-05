"""
hook_result.py — read a deep-verify hook run into one of four verdicts.

A project's deep-verify hook reports what it found through result lines on
its standard output. A result line counts only when its marker starts at the
line's first character:

  DEEP-VERIFY-FAIL <check name> :: <reason> :: <log path>
      One failed check. The check name holds no ``::``; the reason may; the
      log path is the text after the last ``::`` and may be empty. A fail
      line missing its separators still counts as one failed check: its
      first word is the check name and the rest is the reason. A fail line
      with no check name at all names the check ``unnamed``.
  DEEP-VERIFY-PARTIAL <reason>
      The run left part of the hook's checks out (an option or an
      authorization it needs was not given, say).
  DEEP-VERIFY-NOTE <text>
      One line of detail to keep in the ledger record.

The four verdicts (HOOK_VERDICTS), decided in this order:

  timed-out  the time limit passed. Counts as one failed check named
             ``hook``; any fail lines printed before the limit are not kept
             as checks, because the run never finished.
  failed     one or more fail lines, whatever the exit code; or a non-zero
             exit with no fail line, which counts as one failed check named
             ``hook`` whose reason carries the exit code and the last
             non-empty output line.
  partial    no failed check and at least one partial line.
  passed     exit 0, no fail line, no partial line.

Partial reasons and note lines are kept, in output order, whatever the
verdict.

This module runs nothing and writes nothing but the optional ``--json``
file its CLI is asked for: it classifies text its caller captured.

Usage (CLI, reached from bash through pp_run_ops):
    python3 hook_result.py --exit-code N [--timed-out] [--timeout-seconds S]
                           [--json RESULT_JSON] OUTPUT_FILE

Prints ``verdict=<verdict>`` first, then one ``failed_check=<name>\\t<reason>
\\t<log path>`` line per failed check, one ``partial=<reason>`` line per
partial reason and one ``note=<text>`` line per note, in that order; a tab or
newline inside a value prints as a space. ``--json`` also writes the whole
result as JSON (HookResult.to_dict), the form the ledger's
``append-hook-run --result`` reads. Exit codes: 0 classified; 2 usage error
or an unreadable output file.

Usage (import):
    from pgai_agent_kanban.deep_verify.hook_result import classify_hook_run
    result = classify_hook_run(exit_code=1, timed_out=False, output=text)
    result.verdict          # "failed"
    result.failed_checks    # [FailedCheck(name="alpha", reason=..., log_path=...)]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field

# ---------------------------------------------------------------------------
# The four hook-run verdicts. Any code that writes or reads a hook-run
# verdict uses these literals; pgai_agent_kanban.deep_verify.ledger imports
# HOOK_VERDICTS rather than repeating them.
# ---------------------------------------------------------------------------
VERDICT_PASSED = "passed"
VERDICT_FAILED = "failed"
VERDICT_PARTIAL = "partial"
VERDICT_TIMED_OUT = "timed-out"

HOOK_VERDICTS = (VERDICT_PASSED, VERDICT_FAILED, VERDICT_PARTIAL, VERDICT_TIMED_OUT)

#: The check name a run's own outcome is filed under: a non-zero exit with
#: no fail line, or a run stopped at its time limit.
HOOK_CHECK_NAME = "hook"

#: The check name a fail line that names no check is filed under.
UNNAMED_CHECK_NAME = "unnamed"

FAIL_MARKER = "DEEP-VERIFY-FAIL"
PARTIAL_MARKER = "DEEP-VERIFY-PARTIAL"
NOTE_MARKER = "DEEP-VERIFY-NOTE"

# A marker counts only at the line's first character, followed by
# whitespace or the end of the line (``DEEP-VERIFY-FAILURE`` is not a fail
# line). The captured text after the marker is kept whole.
_RESULT_LINE_RE = re.compile(
    rf"^(?P<marker>{FAIL_MARKER}|{PARTIAL_MARKER}|{NOTE_MARKER})(?:[ \t]+(?P<text>.*?))?[ \t]*$"
)
_SEPARATOR = "::"


@dataclass
class FailedCheck:
    """One failed check: its name, why it failed, and the log that shows it
    (empty when the hook named none)."""

    name: str
    reason: str = ""
    log_path: str = ""


@dataclass
class HookResult:
    """A classified hook run: its verdict (one of HOOK_VERDICTS), its failed
    checks, and the partial reasons and note lines it printed, in order."""

    verdict: str
    failed_checks: list[FailedCheck] = field(default_factory=list)
    partial_reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Return the result as plain JSON-ready data; each failed check is a
        dict with ``name``, ``reason`` and ``log_path``."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> HookResult:
        """Build a result from to_dict()'s shape; missing lists read empty."""
        checks = [
            FailedCheck(
                name=str(item.get("name") or UNNAMED_CHECK_NAME),
                reason=str(item.get("reason") or ""),
                log_path=str(item.get("log_path") or ""),
            )
            for item in data.get("failed_checks") or []
        ]
        return cls(
            verdict=str(data.get("verdict") or ""),
            failed_checks=checks,
            partial_reasons=[str(r) for r in data.get("partial_reasons") or []],
            notes=[str(n) for n in data.get("notes") or []],
        )

    @property
    def failed_check_names(self) -> list[str]:
        """The failed checks' names, in output order."""
        return [check.name for check in self.failed_checks]


# ---------------------------------------------------------------------------
# Result lines
# ---------------------------------------------------------------------------


def parse_fail_text(text: str) -> FailedCheck:
    """Split the text after a DEEP-VERIFY-FAIL marker into a FailedCheck.

    ``name :: reason :: log`` is the full form. The name ends at the first
    ``::`` and the log path starts after the last one, so a reason may hold
    ``::`` itself. With one separator the log path is empty. With none, the
    first word is the name and the rest is the reason.
    """
    text = text.strip()
    if _SEPARATOR not in text:
        name, _, reason = text.partition(" ")
        return FailedCheck(name=name.strip() or UNNAMED_CHECK_NAME, reason=reason.strip())
    name, rest = (part.strip() for part in text.split(_SEPARATOR, 1))
    if _SEPARATOR in rest:
        reason, log_path = (part.strip() for part in rest.rsplit(_SEPARATOR, 1))
    else:
        reason, log_path = rest, ""
    return FailedCheck(name=name or UNNAMED_CHECK_NAME, reason=reason, log_path=log_path)


def parse_result_lines(output: str) -> tuple[list[FailedCheck], list[str], list[str]]:
    """Return the (failed checks, partial reasons, notes) *output*'s result
    lines carry, each list in output order. A line whose marker does not
    start at its first character is ordinary output."""
    failed: list[FailedCheck] = []
    partials: list[str] = []
    notes: list[str] = []
    for raw_line in output.splitlines():
        match = _RESULT_LINE_RE.match(raw_line.rstrip("\r"))
        if not match:
            continue
        marker = match.group("marker")
        text = match.group("text") or ""
        if marker == FAIL_MARKER:
            failed.append(parse_fail_text(text))
        elif marker == PARTIAL_MARKER:
            partials.append(text.strip())
        else:
            notes.append(text.strip())
    return failed, partials, notes


def last_output_line(output: str) -> str:
    """The last non-empty line of *output*, stripped; empty when there is none."""
    for line in reversed(output.splitlines()):
        if line.strip():
            return line.strip()
    return ""


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------


def _hook_exit_reason(exit_code: int, output: str) -> str:
    last_line = last_output_line(output)
    tail = f"last output line: {last_line}" if last_line else "it printed no output"
    return f"the hook exited {exit_code} with no DEEP-VERIFY-FAIL line; {tail}"


def _hook_timeout_reason(timeout_seconds: int | None, output: str) -> str:
    limit = f"its {timeout_seconds}-second time limit" if timeout_seconds else "its time limit"
    last_line = last_output_line(output)
    tail = f"; last output line: {last_line}" if last_line else ""
    return f"the hook ran past {limit} and was stopped{tail}"


def classify_hook_run(
    *,
    exit_code: int,
    timed_out: bool,
    output: str,
    timeout_seconds: int | None = None,
) -> HookResult:
    """Classify one hook run into a HookResult. See the module docstring for
    the order the four verdicts are decided in."""
    failed, partials, notes = parse_result_lines(output)
    if timed_out:
        check = FailedCheck(HOOK_CHECK_NAME, _hook_timeout_reason(timeout_seconds, output))
        return HookResult(VERDICT_TIMED_OUT, [check], partials, notes)
    if failed:
        return HookResult(VERDICT_FAILED, failed, partials, notes)
    if exit_code != 0:
        check = FailedCheck(HOOK_CHECK_NAME, _hook_exit_reason(exit_code, output))
        return HookResult(VERDICT_FAILED, [check], partials, notes)
    if partials:
        return HookResult(VERDICT_PARTIAL, [], partials, notes)
    return HookResult(VERDICT_PASSED, [], partials, notes)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _one_line(value: str) -> str:
    return value.replace("\t", " ").replace("\r", " ").replace("\n", " ")


def result_lines(result: HookResult) -> list[str]:
    """The CLI's ``key=value`` lines for *result* (see the module docstring)."""
    lines = [f"verdict={result.verdict}"]
    lines.extend(
        f"failed_check={_one_line(c.name)}\t{_one_line(c.reason)}\t{_one_line(c.log_path)}"
        for c in result.failed_checks
    )
    lines.extend(f"partial={_one_line(reason)}" for reason in result.partial_reasons)
    lines.extend(f"note={_one_line(note)}" for note in result.notes)
    return lines


def main(argv: list | None = None) -> int:
    """Classify a captured hook run and print its result lines.

    Exit codes: 0 classified; 2 a usage error or an output file that cannot
    be read (named on stderr).
    """
    parser = argparse.ArgumentParser(
        prog="hook_result.py",
        description=(
            "Classify a deep-verify hook run from its exit code and captured standard output into "
            "passed, failed, partial or timed-out, printing verdict=, failed_check=, partial= and note= lines."
        ),
    )
    parser.add_argument("output_file", help="file holding the hook's captured standard output")
    parser.add_argument("--exit-code", type=int, required=True, help="the hook's exit code")
    parser.add_argument("--timed-out", action="store_true", help="the hook was stopped at its time limit")
    parser.add_argument(
        "--timeout-seconds", type=int, default=None, help="the time limit the run had, named in a timed-out reason"
    )
    parser.add_argument("--json", dest="json_path", default=None, help="also write the whole result as JSON here")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    try:
        with open(args.output_file, encoding="utf-8", errors="replace") as handle:
            output = handle.read()
    except OSError as exc:
        print(f"hook_result.py: could not read the hook output {args.output_file}: {exc}", file=sys.stderr)
        return 2

    result = classify_hook_run(
        exit_code=args.exit_code, timed_out=args.timed_out, output=output, timeout_seconds=args.timeout_seconds
    )
    if args.json_path:
        try:
            with open(args.json_path, "w", encoding="utf-8") as handle:
                json.dump(result.to_dict(), handle, indent=2, sort_keys=True)
                handle.write("\n")
        except OSError as exc:
            print(f"hook_result.py: could not write the result JSON {args.json_path}: {exc}", file=sys.stderr)
            return 2
    sys.stdout.write("".join(f"{line}\n" for line in result_lines(result)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
