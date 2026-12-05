"""
test_path_builtins_bash.py
==========================
Behavioral unit tests for team/scripts/lib/path_builtins.sh.

Each test sources the library under bash and compares a helper's answer
with the program it stands in for, run in the same shell on the same input:

  - Sourcing prints nothing, adds no variable, defines exactly the helpers
    and is harmless to repeat.
  - path_dirname_into equals ``dirname``.
  - path_abs_dir_into equals ``$(cd "$(dirname P)" && pwd)`` for relative,
    absolute, trailing-slash and symlinked-directory paths, with and without
    CDPATH, and leaves PWD, OLDPWD and CDPATH as they were; a missing
    directory fails as the cd form does.
  - The clock helpers equal ``date -Iseconds``, ``date +%s`` and
    ``date +%Y%m%d-%H%M%S`` for the same second under UTC, a positive
    half-hour zone and a negative half-hour zone.
  - The case helpers equal ``tr '[:upper:]' '[:lower:]'`` and its twin for
    ASCII keys and enumeration values.
  - Under ``strace -f`` no helper starts a process (narrated skip without
    strace).
"""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.reports.process_starts import summarise
from tests.fixtures.binary_guard import require_binary
from tests.unit.shell_harness import BashResult, run_bash

_LIB = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib" / "path_builtins.sh"

_HELPERS = [
    "ascii_lower_into",
    "ascii_upper_into",
    "clock_compact_stamp_into",
    "clock_epoch_into",
    "clock_format_into",
    "clock_iso_seconds_into",
    "path_abs_dir_into",
    "path_dirname_into",
]


def _run(tmp_path: pathlib.Path, body: str, **env: str) -> BashResult:
    """Run *body* under ``set -euo pipefail`` after sourcing the library."""
    script = f'set -euo pipefail\nsource "$PB_LIB"\n{body}'
    return run_bash(tmp_path, script, extra_env={"PB_LIB": str(_LIB), **env}, cwd=tmp_path)


# ---------------------------------------------------------------------------
# Sourcing
# ---------------------------------------------------------------------------


def test_sourcing_prints_nothing_sets_no_variable_and_can_repeat(tmp_path: pathlib.Path) -> None:
    script = (
        "vars_before= vars_after= funcs_before= funcs_after=\n"
        "vars_before=$(compgen -v | sort)\n"
        'source "$PB_LIB" >"$OUT" 2>&1; source "$PB_LIB" >>"$OUT" 2>&1; source "$PB_LIB" >>"$OUT" 2>&1\n'
        "vars_after=$(compgen -v | sort)\n"
        'funcs_after=$(compgen -A function | sort)\n'
        'comm -3 <(printf "%s\\n" "$vars_before") <(printf "%s\\n" "$vars_after") | sed "s/^/changed-var: /"\n'
        'printf "%s\\n" "$funcs_after"\n'
    )
    result = run_bash(tmp_path, script, extra_env={"PB_LIB": str(_LIB), "OUT": str(tmp_path / "source.out")},
                      base_env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "source.out").read_text(encoding="utf-8") == "", "sourcing printed output"
    lines = result.stdout.split()
    assert [line for line in lines if line.startswith("changed-var:")] == []
    assert lines == _HELPERS


# ---------------------------------------------------------------------------
# path_dirname_into
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["a", "a/", "a/b", "a//b//", "/", "/a", ".", "", "//", "///", "//a", "//a/", "a/b/", "a///", "/a/b/c",
     "./a", "../a", "..", "-/x", "-x/y", "a b/c d", "é/ü", "*/x", "a/*", "[/]"],
)
def test_path_dirname_into_matches_dirname(tmp_path: pathlib.Path, path: str) -> None:
    result = _run(tmp_path, 'path_dirname_into got "$PB_PATH"\nprintf "%s\\n%s\\n" "$got" "$(dirname -- "$PB_PATH")"',
                  PB_PATH=path)
    assert result.returncode == 0, result.stderr
    got, expected = result.stdout.split("\n")[:2]
    assert got == expected, f"dirname {path!r}: helper {got!r}, dirname {expected!r}"


def test_path_dirname_into_writes_an_array_element(tmp_path: pathlib.Path) -> None:
    result = _run(tmp_path, 'declare -A m=()\npath_dirname_into "m[dir]" /x/y/z\nprintf "%s" "${m[dir]}"')
    assert result.returncode == 0, result.stderr
    assert result.stdout == "/x/y"


# ---------------------------------------------------------------------------
# path_abs_dir_into
# ---------------------------------------------------------------------------


def _tree(tmp_path: pathlib.Path) -> pathlib.Path:
    """real/dir/sub, a symlink link -> real/dir, a directory named "-", and a
    CDPATH directory holding a decoy dir/sub of its own."""
    root = tmp_path / "root"
    (root / "real" / "dir" / "sub").mkdir(parents=True)
    (root / "real" / "-").mkdir()
    (root / "link").symlink_to(root / "real" / "dir")
    (root / "decoys" / "dir" / "sub").mkdir(parents=True)
    (root / "elsewhere").mkdir()
    return root


# Prints the helper's answer, the cd form's answer (a newline in it written
# as \n), and a state line before and after the call; the test compares them.
_ABS_BODY = r"""
cd "$PB_START"
case "$PB_OLDPWD" in unset) unset OLDPWD ;; *) OLDPWD="$PB_OLDPWD" ;; esac
case "$PB_CDPATH" in unset) unset CDPATH ;; export:*) export CDPATH="${PB_CDPATH#export:}" ;; *) CDPATH="$PB_CDPATH" ;; esac
state() { printf 'PWD=%s|' "$PWD"; declare -p OLDPWD CDPATH 2>&1 | tr '\n' '|'; printf 'cwd=%s\n' "$(pwd -P)"; }
before=$(state)
rc=0; path_abs_dir_into got "$PB_PATH" 2>"$PB_ERR" || rc=$?
after=$(state)
erc=0; expected=$(cd "$(dirname "$PB_PATH")" 2>"$PB_EERR" && pwd) || erc=$?
nl=$'\n'
printf 'got=%s\nrc=%s\nexpected=%s\nerc=%s\nbefore=%s\nafter=%s\n' "$got" "$rc" "${expected//$nl/\\n}" "$erc" "$before" "$after"
"""


def _abs(tmp_path: pathlib.Path, path: str, start: str, *, oldpwd: str = "unset", cdpath: str = "unset",
         prelude: str = "") -> dict[str, str]:
    root = _tree(tmp_path)
    result = _run(
        tmp_path,
        prelude + _ABS_BODY,
        PB_PATH=path.replace("ROOT", str(root)),
        PB_START=start.replace("ROOT", str(root)),
        PB_OLDPWD=oldpwd.replace("ROOT", str(root)),
        PB_CDPATH=cdpath.replace("ROOT", str(root)),
        PB_ERR=str(tmp_path / "helper.err"),
        PB_EERR=str(tmp_path / "cdform.err"),
    )
    assert result.returncode == 0, result.stderr
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines())
    fields["err"] = (tmp_path / "helper.err").read_text(encoding="utf-8")
    fields["eerr"] = (tmp_path / "cdform.err").read_text(encoding="utf-8")
    fields["root"] = str(root)
    return fields


_ABS_PATHS = [
    pytest.param("dir/sub/file", "ROOT/real", id="relative"),
    pytest.param("ROOT/real/dir/sub/file", "ROOT/elsewhere", id="absolute"),
    pytest.param("dir/sub/", "ROOT/real", id="trailing-slash"),
    pytest.param("dir//sub//", "ROOT/real", id="doubled-slashes"),
    pytest.param("link/sub/file", "ROOT", id="through-symlinked-dir"),
    pytest.param("ROOT/link/file", "ROOT/elsewhere", id="absolute-symlinked-dir"),
    pytest.param("../real/dir/file", "ROOT/elsewhere", id="dot-dot"),
    pytest.param("file", "ROOT/link/sub", id="no-slash-in-symlinked-cwd"),
    pytest.param("./sub/file", "ROOT/link", id="dot-relative-in-symlinked-cwd"),
    pytest.param("/file", "ROOT", id="root"),
]

_CDPATHS = [
    pytest.param("unset", id="cdpath-unset"),
    pytest.param("ROOT/elsewhere", id="cdpath-set"),
    pytest.param("export:ROOT/elsewhere:", id="cdpath-exported"),
    pytest.param("", id="cdpath-empty"),
]


@pytest.mark.parametrize("cdpath", _CDPATHS)
@pytest.mark.parametrize("oldpwd", ["unset", "ROOT/elsewhere"])
@pytest.mark.parametrize("path, start", _ABS_PATHS)
def test_path_abs_dir_into_matches_cd_pwd_and_restores_state(
    tmp_path: pathlib.Path, path: str, start: str, oldpwd: str, cdpath: str
) -> None:
    fields = _abs(tmp_path, path, start, oldpwd=oldpwd, cdpath=cdpath)
    assert fields["rc"] == "0" and fields["erc"] == "0", fields
    assert fields["got"] == fields["expected"], fields
    assert fields["got"].startswith("/")
    assert fields["err"] == ""
    assert fields["after"] == fields["before"], "PWD, OLDPWD, CDPATH or the directory changed"


def test_path_abs_dir_into_keeps_the_callers_pwd_under_set_physical(tmp_path: pathlib.Path) -> None:
    # Under set -P the cd form answers with the physical directory, and so
    # does the helper; the caller's PWD stays the logical one it had.
    tree = _tree(tmp_path)
    result = _run(
        tmp_path,
        'cd -L "$START"; set -o physical; before=$PWD\n'
        'path_abs_dir_into got sub/file\nexpected=$(cd sub && pwd)\n'
        'printf "%s\\n%s\\n%s\\n%s\\n" "$got" "$expected" "$before" "$PWD"',
        START=str(tree / "link"),
    )
    assert result.returncode == 0, result.stderr
    got, expected, before, after = result.stdout.splitlines()
    assert got == expected == str(tree / "real" / "dir" / "sub")
    assert after == before == str(tree / "link")


def test_path_abs_dir_into_ignores_a_cdpath_that_would_redirect_cd(tmp_path: pathlib.Path) -> None:
    # CDPATH names a decoy dir/sub; the helper resolves against the current
    # directory, which is what the cd form gives with CDPATH cleared.
    fields = _abs(tmp_path, "dir/sub/file", "ROOT/real", oldpwd="ROOT", cdpath="ROOT/decoys")
    assert fields["rc"] == "0", fields
    assert fields["got"] == f"{fields['root']}/real/dir/sub"
    decoy = f"{fields['root']}/decoys/dir/sub"
    assert fields["expected"] == f"{decoy}\\n{decoy}", "the cd form follows CDPATH and prints the directory twice"
    assert fields["after"] == fields["before"]


def test_path_abs_dir_into_reads_a_dash_directory_as_a_directory(tmp_path: pathlib.Path) -> None:
    fields = _abs(tmp_path, "-/file", "ROOT/real", oldpwd="ROOT/elsewhere")
    assert fields["rc"] == "0", fields
    assert fields["got"] == f"{fields['root']}/real/-"
    assert fields["after"] == fields["before"]


@pytest.mark.parametrize("oldpwd", ["unset", "ROOT/elsewhere"])
@pytest.mark.parametrize("path", ["missing/file", "ROOT/real/missing/x/file", "ROOT/real/dir/sub/f/file"])
def test_path_abs_dir_into_fails_as_the_cd_form_does_for_a_missing_directory(
    tmp_path: pathlib.Path, path: str, oldpwd: str
) -> None:
    fields = _abs(tmp_path, path, "ROOT/real", oldpwd=oldpwd, cdpath="ROOT/elsewhere")
    assert fields["rc"] == fields["erc"] == "1", fields
    assert fields["got"] == fields["expected"] == ""
    assert "cd:" in fields["err"] and "No such file or directory" in fields["err"]
    assert fields["err"].split("cd:", 1)[1] == fields["eerr"].split("cd:", 1)[1]
    assert fields["after"] == fields["before"]


# ---------------------------------------------------------------------------
# Clock helpers
# ---------------------------------------------------------------------------

_ZONES = ["UTC", "Asia/Kolkata", "America/St_Johns", "America/Los_Angeles"]

# A winter and a summer instant, so a zone with daylight saving is read at both offsets.
_EPOCHS = ["1767225600", "1783000800", "0"]


@pytest.mark.parametrize("zone", _ZONES)
@pytest.mark.parametrize("epoch", _EPOCHS)
def test_clock_helpers_format_a_given_second_as_date_does(tmp_path: pathlib.Path, zone: str, epoch: str) -> None:
    body = (
        'clock_iso_seconds_into a "$E"; printf "%s\\n%s\\n" "$a" "$(date -d "@$E" -Iseconds)"\n'
        'clock_compact_stamp_into b "$E"; printf "%s\\n%s\\n" "$b" "$(date -d "@$E" +%Y%m%d-%H%M%S)"\n'
        'clock_format_into c "%Y%m%dT%H%M%S %a %j" "$E"; printf "%s\\n%s\\n" "$c" "$(date -d "@$E" "+%Y%m%dT%H%M%S %a %j")"\n'
    )
    result = _run(tmp_path, body, TZ=zone, E=epoch, LC_ALL="C")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    for got, expected in zip(lines[::2], lines[1::2], strict=True):
        assert got == expected, f"TZ={zone} epoch {epoch}: helper {got!r}, date {expected!r}"
    assert lines[0][-6] in "+-" and lines[0][-3] == ":", lines[0]


# Reads the clock through the helpers and through date until both reads fall
# in one second (at most five tries), then prints both.
_NOW_BODY = r"""
for _ in 1 2 3 4 5; do
  s1=$EPOCHSECONDS
  clock_epoch_into e; clock_iso_seconds_into i; clock_compact_stamp_into c
  de=$(date +%s); di=$(date -Iseconds); dc=$(date +%Y%m%d-%H%M%S)
  [[ $s1 == "$EPOCHSECONDS" ]] && break
done
printf '%s\n%s\n%s\n%s\n%s\n%s\n' "$e" "$de" "$i" "$di" "$c" "$dc"
"""


@pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata", "America/St_Johns"])
def test_clock_helpers_read_now_as_date_does(tmp_path: pathlib.Path, zone: str) -> None:
    result = _run(tmp_path, _NOW_BODY, TZ=zone)
    assert result.returncode == 0, result.stderr
    e, de, i, di, c, dc = result.stdout.splitlines()
    assert (e, i, c) == (de, di, dc), f"TZ={zone}"
    if zone == "Asia/Kolkata":
        assert i.endswith("+05:30")
    if zone == "UTC":
        assert i.endswith("+00:00")


def test_clock_epoch_into_reads_the_clock_without_epochseconds(tmp_path: pathlib.Path) -> None:
    # Unsetting EPOCHSECONDS drops its special meaning, as on a bash older than 5.
    body = 'unset EPOCHSECONDS\nclock_epoch_into e\nprintf "%s\\n%s\\n" "$e" "$(date +%s)"'
    result = _run(tmp_path, body)
    assert result.returncode == 0, result.stderr
    got, expected = (int(v) for v in result.stdout.split())
    assert 0 <= expected - got <= 1


@pytest.mark.parametrize("helper", ["clock_iso_seconds_into", "clock_compact_stamp_into", "clock_format_into"])
def test_clock_helpers_refuse_an_epoch_that_is_not_a_number(tmp_path: pathlib.Path, helper: str) -> None:
    args = "%H soon" if helper == "clock_format_into" else "soon"
    result = _run(tmp_path, f'v=kept; rc=0; {helper} v {args} || rc=$?; printf "%s %s" "$rc" "$v"')
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1 kept"
    assert "soon" in result.stderr


# ---------------------------------------------------------------------------
# Case helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("locale", ["C", "C.UTF-8", "en_US.UTF-8"])
@pytest.mark.parametrize(
    "value",
    ["coder", "CODER", "Tester", "max_task_seconds", "PGAI_VERBOSE_MODE", "ship-posture", "Mixed.Case.Key", "Needs Human",
     "a1B2_c3-D4.e5", "", "[release]", "ALWAYS"],
)
def test_case_helpers_match_tr(tmp_path: pathlib.Path, value: str, locale: str) -> None:
    body = (
        'ascii_lower_into lo "$V"; ascii_upper_into up "$V"\n'
        "printf '%s\\n%s\\n%s\\n%s\\n' \"$lo\" \"$(printf '%s' \"$V\" | tr '[:upper:]' '[:lower:]')\" "
        "\"$up\" \"$(printf '%s' \"$V\" | tr '[:lower:]' '[:upper:]')\""
    )
    result = _run(tmp_path, body, V=value, LC_ALL=locale)
    assert result.returncode == 0, result.stderr
    lo, tr_lo, up, tr_up = result.stdout.split("\n")[:4]
    assert (lo, up) == (tr_lo, tr_up), f"{value!r} under {locale}"


# ---------------------------------------------------------------------------
# No process
# ---------------------------------------------------------------------------

# One call of every helper, failure paths included, after the library is sourced.
_EVERY_HELPER = r"""
source "$PB_LIB"
path_dirname_into a x/y
path_abs_dir_into b "$PB_DIR/file"
path_abs_dir_into c missing/file 2>/dev/null || true
clock_epoch_into d
clock_iso_seconds_into e
clock_iso_seconds_into e "$d"
clock_compact_stamp_into f "$d"
clock_format_into g %H "$d"
clock_iso_seconds_into h soon 2>/dev/null || true
ascii_lower_into i ABC
ascii_upper_into j abc
printf '%s|' "$a" "$b" "$c" "$d" "$e" "$f" "$g" "$i" "$j"
"""


def _trace(tmp_path: pathlib.Path, body: str) -> tuple[BashResult, str]:
    strace = require_binary("strace", label="path-builtins")
    out = tmp_path / "trace.txt"
    command = f'"{strace.path}" -f -e trace=process -o "{out}" bash -c "$PB_BODY"'
    result = run_bash(tmp_path, command, extra_env={"PB_LIB": str(_LIB), "PB_DIR": str(tmp_path),
                                                    "PB_BODY": body}, cwd=tmp_path)
    if not out.exists() and "ptrace" in result.stderr:
        print(f"\n[path-builtins] SKIP — strace cannot trace on this host: {result.stderr.strip()}", flush=True)
        pytest.skip("strace cannot trace on this host")
    return result, out.read_text(encoding="utf-8")


def test_no_helper_starts_a_process_under_strace(tmp_path: pathlib.Path) -> None:
    result, trace = _trace(tmp_path, _EVERY_HELPER)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("|")[:3] == ["x", str(tmp_path), ""]
    report = summarise(trace)
    assert report.process_starts == 0, trace
    assert dict(report.programs) == {"bash": 1}, trace


def test_the_strace_check_sees_a_command_substitution(tmp_path: pathlib.Path) -> None:
    # The same trace of a helper called the wrong way, through $( ), counts the fork.
    result, trace = _trace(tmp_path, 'source "$PB_LIB"\nx=$(path_dirname_into y a/b; printf "%s" "$y")')
    assert result.returncode == 0, result.stderr
    assert summarise(trace).process_starts >= 1, trace
