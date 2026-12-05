r"""
test_self_header_help_pipe_safety.py
=====================================
Coverage for the operator-script convention where a `--help` branch builds
its usage text by reading the script's own leading comment block and
truncating it to a fixed line count: `grep '^#' "$0" | sed 's/^# \{0,1\}//'`
feeding a line-count limiter.

Background: when that extraction fed a `head -N` pipe stage directly, and
the file's own count of lines starting with `#` exceeded `N`, `head`
stopped reading once it had its `N` lines while `grep`/`sed` upstream were
still writing further-down lines. Under `set -o pipefail` (every affected
script sets it) the still-writing stage's SIGPIPE (128+13 = 141) became the
pipeline's own exit status, and `set -e` then terminated the script before
its trailing `exit 0` ran. Whether it fired was a scheduling race between
`head` closing its read end and the upstream stage's next `write()`, which
is why the failure was intermittent rather than constant, and why a single
by-hand invocation reads as "not reproducible."

The fix drains the extraction through `mapfile` via process substitution
-- which always reads its producer to EOF rather than closing early -- and
slices the resulting array to the line-count limit locally with `printf`,
so the upstream `grep`/`sed` always finish writing and no reader can close
their pipe out from under them. Scripts now print their header through
`header_help_print` (team/scripts/lib/header_help.sh), where awk is the
only writer and no internal pipe exists; the sweep covers those callers
too, so the same exit-0 and no-shebang properties stay pinned.

Test groups
-----------
Group 1 -- Repaired-script sweep: a deterministic static check that no
covered script pipes the extraction directly into `head -N` (the race
condition itself, catchable on inspection with no timing involved), paired
with one plain invocation of every covered script's --help, output
redirected to a file, never a pipe a reader could close early. The static
check is the regression lock for the race; the invocation pins the exit
status and the printed text, which the repaired extraction makes
deterministic, so one run of each script proves them.

Group 2 -- Negative proof: a synthetic script reproducing the PRE-repair
three-stage pipeline (extraction piped straight into `head -N`) is driven
once against a header several times larger than a pipe's buffer, so the
upstream stage is still writing when `head` exits whatever the scheduling,
and must exit 141 -- confirming the shape the static check rejects is the
one that fails.

Group 3 -- Repair-shape proof: the same synthetic long header, extracted
through the mapfile-and-printf shape this repair uses instead of a raw
`head -N` pipe stage, must exit 0 -- confirming the shape generalizes to
header sizes larger than any single shipped script carries today, not
merely to the twenty specific line counts this repair covers.

No tmux and no docker are required -- every `--help` branch covered here
returns before its script reaches any tmux or container invocation.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

import pytest

# ---------------------------------------------------------------------------
# Path resolution -- anchored to this file's location, matching every other
# script-invoking test module in this tree.
# ---------------------------------------------------------------------------
_THIS_FILE = pathlib.Path(__file__).resolve()
_TEAM_DIR = _THIS_FILE.parent.parent.parent  # team/tests/unit/ -> team/
_SCRIPTS_DIR = _TEAM_DIR / "scripts"

# The literal extraction call every covered script's --help branch performs
# on its own source. Matching on this construct rather than on a script
# name or a fixed enumeration means a future script adopting the same
# convention is covered automatically, and a script that stops using the
# convention drops out of the sweep on its own. A script that performs
# this same extraction with no line-count limit downstream at all has no
# reader that could close early, so it is never racy and is intentionally
# left out of the sweep by the second half of the filter below.
#
# The extraction may drop the shebang between the two stages
# (`grep -v '^#!'`), so --help never opens on `!/usr/bin/env bash`.
_SHEBANG_FILTER = r"""(?:grep -v '\^#!' \| )?"""
_SELF_HEADER_EXTRACTION = re.compile(r"""grep '\^#' "\$0" \| """ + _SHEBANG_FILTER + r"""sed 's/\^# \\\{0,1\\\}//'""")

# A line-count limit applied to the extraction above, in either its
# pre-repair shape (feeding a `head -N` pipe stage directly -- the shape
# that can close early and race the writers) or its repaired shape (drained
# through `mapfile` via process substitution first, then sliced). Matching
# EITHER shape, not only the repaired one, is what lets the sweep still
# find and test a script that regresses back to the pre-repair shape --
# matching only the repaired marker would make a regressed script silently
# drop out of its own regression test instead of failing it.
_OLD_HEAD_LIMIT = re.compile(
    r"""grep '\^#' "\$0" \| """ + _SHEBANG_FILTER + r"""sed 's/\^# \\\{0,1\\\}//' \| head -\d+"""
)
_NEW_MAPFILE_LIMIT = re.compile(r"mapfile -t __help_lines <")

# A call to the shared header printer (header_help_print, or the
# header_help_exit_if_requested prelude) on a non-comment line. Its callers print
# the same leading comment block, so they owe the same exit-0 and
# no-shebang properties the sweep checks.
_HEADER_HELP_PRINT_CALL = re.compile(r"^(?![ \t]*#)[^\n]*\bheader_help_(?:print|exit_if_requested)\b", re.MULTILINE)

# The synthetic header (Groups 2 and 3): this many lines of about 35 bytes is
# several times a Linux pipe's default 64 KiB buffer, so the extraction
# cannot have written all of it into the pipe before `head -1` exits.
_SYNTHETIC_HEADER_LINES = 20000


def _discover_self_header_help_scripts() -> list[pathlib.Path]:
    """Every *.sh under team/scripts/ whose --help path extracts its own
    leading comment block via the shared convention AND applies a
    line-count limit to it, in either the pre-repair or repaired shape,
    plus every script that prints it through ``header_help_print`` or
    ``header_help_exit_if_requested``.
    Discovered by the construct rather than by a hardcoded path list, per
    the grep-zero sweep convention: a script adopting, repairing, or
    regressing the convention moves in, stays in, or is still caught by
    this sweep without the test needing an edit."""
    found = []
    for path in sorted(_SCRIPTS_DIR.rglob("*.sh")):
        text = path.read_text()
        if _SELF_HEADER_EXTRACTION.search(text) and (_OLD_HEAD_LIMIT.search(text) or _NEW_MAPFILE_LIMIT.search(text)):
            found.append(path)
        elif _HEADER_HELP_PRINT_CALL.search(text):
            found.append(path)
    return found


_COVERED_SCRIPTS = _discover_self_header_help_scripts()


def _run_env() -> dict[str, str]:
    """Environment for a covered script's --help subprocess.

    --help returns before any of the covered scripts touch live kanban
    content, so PGAI_AGENT_KANBAN_ROOT_PATH only needs to resolve to *some*
    absolute directory for env_bootstrap.sh's idempotency guard to accept
    it -- pointed at this repository's own root rather than any operator
    install, so the verdict never depends on what happens to be installed
    on the host running the suite.
    """
    env = os.environ.copy()
    env.setdefault("PGAI_AGENT_KANBAN_ROOT_PATH", str(_TEAM_DIR.parent))
    return env


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


# ---------------------------------------------------------------------------
# Group 1 -- Repaired-script sweep
# ---------------------------------------------------------------------------
def test_covered_scripts_sweep_finds_every_repaired_script() -> None:
    """Sanity check on the discovery mechanism itself: the sweep below is
    only meaningful if it actually found scripts to test. A change that
    silently narrows the regex to match nothing would otherwise leave
    Group 1 vacuously green."""
    assert len(_COVERED_SCRIPTS) >= 20, (
        f"expected the self-header-extraction sweep to find at least 20 "
        f"scripts under {_SCRIPTS_DIR}, found {len(_COVERED_SCRIPTS)}: "
        f"{[str(p) for p in _COVERED_SCRIPTS]}"
    )


def test_no_covered_script_pipes_extraction_directly_into_head() -> None:
    """Deterministic companion to the behavioral sweep below. The race this
    module guards against fires on roughly one invocation in a hundred (the
    field measurement that motivated the repair), so a bounded repeat count
    catches a real regression only probabilistically -- this static check
    catches it every time, on the first run, with no race to win. It
    targets the exact construct that can race (the extraction piped
    straight into a `head -N` stage), not a name or an enumerated path
    list, so a *new* script that copies the pre-repair shape is caught
    here too, not only the twenty this repair covers today."""
    violations = [str(path) for path in sorted(_SCRIPTS_DIR.rglob("*.sh")) if _OLD_HEAD_LIMIT.search(path.read_text())]
    assert not violations, (
        f"these scripts pipe their self-header extraction directly into "
        f"`head -N`, which can close its read end before the extraction "
        f"finishes writing and SIGPIPE it under pipefail: {violations}. "
        f"Drain the extraction through `mapfile` via process substitution "
        f"first, then slice to the line limit locally instead of piping "
        f"into `head -N`."
    )


@pytest.fixture(scope="module")
def help_runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[int, str]]:
    """Runs every covered script's --help once, output to a file, never a
    pipe a reader could close early, isolating the INTERNAL
    extraction-and-limit assembly from any external reader effect.

    Maps each script's path to its exit code and its printed text (stdout
    and stderr together)."""
    sink_dir = tmp_path_factory.mktemp("help_runs")
    runs: dict[str, tuple[int, str]] = {}
    for script in _COVERED_SCRIPTS:
        sink_path = sink_dir / f"{script.parent.name}.{script.name}.out"
        with open(sink_path, "wb") as sink:
            result = subprocess.run(
                ["bash", str(script), "--help"],
                stdout=sink,
                stderr=subprocess.STDOUT,
                env=_run_env(),
                cwd=str(sink_dir),
                timeout=20,
            )
        runs[str(script)] = (result.returncode, sink_path.read_text(encoding="utf-8", errors="replace"))
    return runs


def test_covered_scripts_help_exits_zero(help_runs: dict[str, tuple[int, str]]) -> None:
    """Every script whose --help branch extracts its own header exits 0."""
    failures = {script: rc for script, (rc, _text) in help_runs.items() if rc != 0}

    assert not failures, f"--help exited non-zero for these scripts (exit 141 is SIGPIPE, 128+13): {failures}"


def test_covered_scripts_help_omits_the_shebang(help_runs: dict[str, tuple[int, str]]) -> None:
    """The header extraction reads every '#' line, the shebang included;
    --help must still never print `!/usr/bin/env bash` as a help line."""
    printed_shebang = [
        script for script, (_rc, text) in help_runs.items() if any(line.startswith("!/") for line in text.splitlines())
    ]

    assert not printed_shebang, (
        f"--help prints the shebang as a help line for: {printed_shebang}. "
        f"Drop it in the extraction (grep '^#' \"$0\" | grep -v '^#!' | sed ...)."
    )


# ---------------------------------------------------------------------------
# Synthetic fixture shared by Groups 2 and 3
# ---------------------------------------------------------------------------
def _write_synthetic_header_script(
    path: pathlib.Path, *, extraction_body: str, header_line_count: int = _SYNTHETIC_HEADER_LINES
) -> None:
    """Writes a standalone script whose --help branch is built from
    `extraction_body`, preceded by a `header_line_count`-line comment
    block. The header is made deliberately far longer than any real
    script's own header so the line-count limit inside `extraction_body`
    is always exceeded, whatever limit that body uses, and so the upstream
    stages still hold unwritten output when a `head -N` reader exits --
    this is what makes Group 2's failure certain rather than the ~1% rate
    observed on the shipped scripts."""
    header_lines = [f"# synthetic header padding line {i}" for i in range(header_line_count)]
    script = "\n".join(
        [
            "#!/usr/bin/env bash",
            *header_lines,
            "set -euo pipefail",
            'case "${1:-}" in',
            "  -h|--help)",
            extraction_body,
            "    exit 0",
            "    ;;",
            "esac",
            "",
        ]
    )
    path.write_text(script)
    path.chmod(0o755)


# ---------------------------------------------------------------------------
# Group 2 -- Negative proof: the pre-repair shape still fails
# ---------------------------------------------------------------------------
def test_pre_repair_extraction_shape_exits_on_sigpipe(tmp_path: pathlib.Path) -> None:
    """Reproduces the PRE-repair shape directly -- the self-header
    extraction piped straight into `head -N` -- against a header several
    times a pipe's buffer, so `grep`/`sed` are still writing when `head`
    exits. The run must exit 141, proving the shape the static check
    rejects is the one that fails, so the static check guards a real
    defect."""
    script = tmp_path / "pre_repair_help.sh"
    _write_synthetic_header_script(
        script,
        extraction_body="    grep '^#' \"$0\" | sed 's/^# \\{0,1\\}//' | head -1",
    )
    result = subprocess.run(
        ["bash", str(script), "--help"],
        capture_output=True,
        env=_run_env(),
        cwd=str(tmp_path),
        timeout=20,
        text=True,
    )

    assert result.returncode == 141, (
        f"expected the pre-repair grep|sed|head shape to exit 141 (SIGPIPE, 128+13) against a header far "
        f"longer than a pipe's buffer; it exited {result.returncode}, so this harness could not catch the "
        f"defect it exists to guard against\n{_diagnostic(result)}"
    )


# ---------------------------------------------------------------------------
# Group 3 -- Repair-shape proof: the fix generalizes past the shipped sizes
# ---------------------------------------------------------------------------
def test_repaired_extraction_shape_exits_zero(tmp_path: pathlib.Path) -> None:
    """The same oversized header as Group 2, this time extracted through
    the mapfile-and-printf shape the repair uses in place of a raw
    `head -N` pipe stage, must exit 0 and print exactly the first line --
    proving the safety is a property of the extraction shape itself, not an
    artifact of the twenty shipped scripts' particular header lengths
    staying within some margin."""
    script = tmp_path / "repaired_help.sh"
    _write_synthetic_header_script(
        script,
        extraction_body=(
            "    mapfile -t __help_lines < <(grep '^#' \"$0\" | sed 's/^# \\{0,1\\}//')\n"
            "    printf '%s\\n' \"${__help_lines[@]:0:1}\""
        ),
    )
    result = subprocess.run(
        ["bash", str(script), "--help"],
        capture_output=True,
        env=_run_env(),
        cwd=str(tmp_path),
        timeout=20,
        text=True,
    )

    assert result.returncode == 0, (
        f"repaired extraction shape exited {result.returncode} against an oversized header\n{_diagnostic(result)}"
    )
    assert result.stdout == "!/usr/bin/env bash\n", _diagnostic(result)


if __name__ == "__main__":  # pragma: no cover - manual debug entry point
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-v", str(_THIS_FILE)]))
