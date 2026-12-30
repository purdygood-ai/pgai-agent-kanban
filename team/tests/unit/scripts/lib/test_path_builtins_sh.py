"""Tests of ``scripts/lib/path_builtins.sh``: each helper answers as the program it stands in for."""

from __future__ import annotations

import pathlib
import shlex
import string

import pytest

from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

LIBRARY = pathlib.Path(__file__).resolve().parents[4] / "scripts/lib/path_builtins.sh"


def _answers(tmp_path: pathlib.Path, script: str, **env: str) -> list[str]:
    """The NUL-ended answers *script* prints, run in *tmp_path* with the library sourced."""
    result = run_bash(
        tmp_path,
        f"source {shlex.quote(str(LIBRARY))}\n{script}",
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=env),
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.split("\0")[:-1]


@pytest.mark.rule("COMMON-10")
@pytest.mark.parametrize(
    "paths",
    [
        pytest.param(["a", ".", "..", "name with space", "-n"], id="no-slash"),
        pytest.param(["a/", "a//", "a/b/", "/a/", "a//b//", "/a//b///"], id="trailing-slashes"),
        pytest.param(["/", "//", "///", "/a", "//a"], id="root"),
        pytest.param(["", "a/b", "a/./b", "a/../b", "/x y/*/z", "-d/f", "a\n/b"], id="other-forms"),
    ],
)
def test_the_directory_of_a_path_is_what_dirname_prints(tmp_path, paths):
    script = f"""
for path in {shlex.join(paths)}; do
  path_dirname_into got "$path"
  printf '%s\\n\\0' "$got"
  dirname -- "$path"; printf '\\0'
done
"""
    answers = _answers(tmp_path, script)

    assert len(answers) == 2 * len(paths)
    assert dict(zip(paths, answers[0::2], strict=True)) == dict(zip(paths, answers[1::2], strict=True))


@pytest.mark.rule("COMMON-10")
def test_the_absolute_directory_of_a_path_is_what_cd_and_pwd_print(tmp_path):
    (tmp_path / "real dir/sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to("real dir")
    paths = ["file", "real dir/file", "real dir/sub/", "link/sub/file", "link/../file", "./link/file", "/", "/file"]
    paths.append(str(tmp_path / "link/file"))
    script = f"""
for path in {shlex.join(paths)}; do
  path_abs_dir_into got "$path" || exit 1
  printf '%s\\n\\0' "$got"
  (cd "$(dirname "$path")" && pwd); printf '\\0'
done
"""
    answers = _answers(tmp_path, script)

    assert len(answers) == 2 * len(paths)
    assert dict(zip(paths, answers[0::2], strict=True)) == dict(zip(paths, answers[1::2], strict=True))


@pytest.mark.rule("COMMON-10")
def test_a_path_by_its_text_alone_is_what_realpath_m_s_prints(tmp_path):
    (tmp_path / "real dir").mkdir()
    (tmp_path / "link").symlink_to("real dir")
    paths = ["/a/./b//", "/a/b/../c", "/..", "/", "a", ".", "../x", "link/../y", "link/z", "/x y/./z/", "a\n/b", "-n"]
    script = f"""
for path in {shlex.join(paths)}; do
  path_lexical_into got "$path"
  printf '%s\\n\\0' "$got"
  realpath -m -s -- "$path"; printf '\\0'
done
"""
    answers = _answers(tmp_path, script)

    assert len(answers) == 2 * len(paths)
    assert dict(zip(paths, answers[0::2], strict=True)) == dict(zip(paths, answers[1::2], strict=True))


@pytest.mark.rule("COMMON-10")
def test_a_directory_that_does_not_exist_gives_no_answer_and_a_failure_as_cd_does(tmp_path):
    script = """
got=before; status=0
path_abs_dir_into got no-such-dir/file 2>/dev/null || status=$?
printf '%s\\0%s\\0' "$status" "$got"
"""
    assert _answers(tmp_path, script) == ["1", ""]


@pytest.mark.rule("COMMON-10")
@pytest.mark.parametrize(
    "before",
    [
        pytest.param("unset OLDPWD CDPATH", id="unset"),
        pytest.param('cd other; cd ..; CDPATH="$PWD/other"', id="set"),
        pytest.param('cd other; cd ..; export CDPATH="$PWD/other"', id="exported"),
    ],
)
def test_the_working_directory_oldpwd_and_cdpath_are_as_they_were_after_a_resolve(tmp_path, before):
    (tmp_path / "other/sub").mkdir(parents=True)
    (tmp_path / "sub").mkdir()
    script = f"""
state() {{ command pwd -P; declare -p PWD OLDPWD CDPATH 2>/dev/null; printf '\\0'; }}
{before}
state
path_abs_dir_into got sub/file
state
path_abs_dir_into got no-such-dir/file 2>/dev/null
state
"""
    first, *later = _answers(tmp_path, script)

    assert first.startswith(f"{tmp_path.resolve()}\n")
    assert later == [first, first]


@pytest.mark.rule("COMMON-10")
@pytest.mark.parametrize(
    "zone",
    [
        pytest.param("UTC0", id="utc"),
        pytest.param("EAST-5:30", id="half-hour-east"),
        pytest.param("WEST3:30WSUM,M3.2.0,M11.1.0", id="half-hour-west-with-summer-time"),
    ],
)
def test_a_log_timestamp_is_byte_identical_to_the_one_date_prints(tmp_path, zone, fixed_clock: FixedClock):
    # The fixed instant, half a year later (summer time), and the epoch itself.
    epochs = [str(fixed_clock.epoch), str(fixed_clock.epoch + 182 * 86400), "0"]
    script = f"""
for epoch in {shlex.join(epochs)}; do
  clock_iso_seconds_into got "$epoch"
  printf '%s\\n\\0' "$got"
  date -Iseconds -d "@$epoch"; printf '\\0'
done
"""
    answers = _answers(tmp_path, script, TZ=zone)

    assert len(answers) == 2 * len(epochs)
    assert answers[0::2] == answers[1::2]


@pytest.mark.rule("COMMON-10")
def test_a_log_timestamp_with_no_time_given_is_the_present_second(tmp_path):
    script = """
date +%s; printf '\\0'
clock_iso_seconds_into got
date -d "$got" +%s; printf '\\0'
date +%s; printf '\\0'
"""
    before, stamped, after = (int(answer) for answer in _answers(tmp_path, script, TZ="EAST-5:30"))

    assert before <= stamped <= after


@pytest.mark.rule("COMMON-10")
def test_a_key_changes_case_as_tr_changes_it(tmp_path):
    script = f"""
value={shlex.quote(string.printable.strip() + " x")}
ascii_lower_into got "$value"; printf '%s\\0' "$got"
printf '%s' "$value" | tr '[:upper:]' '[:lower:]'; printf '\\0'
ascii_upper_into got "$value"; printf '%s\\0' "$got"
printf '%s' "$value" | tr '[:lower:]' '[:upper:]'; printf '\\0'
"""
    lower, tr_lower, upper, tr_upper = _answers(tmp_path, script)

    assert lower == tr_lower
    assert upper == tr_upper
