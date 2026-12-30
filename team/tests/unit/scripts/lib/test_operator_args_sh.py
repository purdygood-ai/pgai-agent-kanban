"""Tests of team/scripts/lib/operator_args.sh: the argument layer the operator scripts share."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

LOAD = "set -euo pipefail; source scripts/lib/operator_args.sh\n"
# The documented use: parse, refuse what is not declared, resolve the project, then do the work.
OPERATOR_SCRIPT = (
    LOAD
    + """OPERATOR_VALID_FLAGS=(project key dry-run help)
operator_args_parse "$@"
operator_args_validate_known tool.sh OPERATOR_VALID_FLAGS || exit 1
operator_args_project > "$WRITTEN"
"""
)


def run(tmp_path: pathlib.Path, script: str, *args: str, ambient: str | None = None) -> BashResult:
    """Run *script* with *args*; ``$WRITTEN`` is the file it writes, *ambient* the PGAI_PROJECT_NAME it inherits."""
    tool = tmp_path / "tool.sh"
    tool.write_text(script, encoding="utf-8")
    env = {"TOOL": str(tool), "WRITTEN": str(tmp_path / "written")}
    if ambient is not None:
        env["PGAI_PROJECT_NAME"] = ambient
    words = " ".join(args)
    return run_bash(tmp_path, f'bash "$TOOL" {words}', base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=env))


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--bogus",), id="alone"),
        pytest.param(("--project", "demo", "--bogus=1", "--dry-run"), id="with-a-value-among-known-flags"),
    ],
)
def test_an_unknown_flag_is_refused_before_anything_is_written(tmp_path, args):
    result = run(tmp_path, OPERATOR_SCRIPT, *args, ambient="ambient")

    assert result.returncode != 0
    assert "--bogus" in result.stderr
    assert result.stdout == ""
    assert not (tmp_path / "written").exists()


@pytest.mark.rule("COMMON-01")
def test_an_unknown_flag_is_a_usage_error_of_one_line_that_names_it_and_points_to_help(tmp_path):
    result = run(tmp_path, OPERATOR_SCRIPT, "--bogus")

    (line,) = result.stderr.splitlines()
    assert "--bogus" in line
    assert "--help" in line


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--project",), id="project-as-the-last-word"),
        pytest.param(("--project", "--dry-run"), id="project-before-a-flag"),
        pytest.param(("--key",), id="key-as-the-last-word"),
        pytest.param(("--key", "--dry-run"), id="key-before-a-flag"),
    ],
)
def test_a_flag_missing_its_value_is_refused_before_anything_is_written(tmp_path, args):
    result = run(tmp_path, OPERATOR_SCRIPT, *args, ambient="ambient")

    assert not (tmp_path / "written").exists()
    assert result.returncode != 0
    assert result.stderr == f"tool.sh: {args[0]} needs a value (see tool.sh --help)\n"


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--project", '""'), id="empty-word"),
        pytest.param(("--project=",), id="empty-equals-form"),
        pytest.param(("--key", "k", "--project", '""'), id="empty-after-another-flag"),
    ],
)
def test_an_empty_project_is_refused_as_a_missing_value_before_anything_is_written(tmp_path, args):
    result = run(tmp_path, OPERATOR_SCRIPT, *args, ambient="ambient")

    assert result.returncode == 1
    assert result.stderr == "tool.sh: --project needs a value (see tool.sh --help)\n"
    assert not (tmp_path / "written").exists()


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize("args", [pytest.param(("--key", '""'), id="empty-word"), pytest.param(("--key=",), id="equals")])
def test_an_empty_value_of_a_flag_other_than_project_is_still_a_value(tmp_path, args):
    script = OPERATOR_SCRIPT + 'printf "[%s]" "$(operator_args_get key)" >> "$WRITTEN"\n'

    result = run(tmp_path, script, *args, ambient="ambient")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "written").read_text(encoding="utf-8") == "ambient[]"


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--bogus",), id="unknown-flag"),
        pytest.param(("--bogus", "--project"), id="unknown-flag-and-a-flag-missing-its-value"),
    ],
)
def test_each_refused_flag_is_one_line_that_names_it_and_points_to_help(tmp_path, args):
    result = run(tmp_path, OPERATOR_SCRIPT, *args)

    assert result.returncode == 1
    lines = result.stderr.splitlines()
    assert lines[0] == "tool.sh: unknown argument: --bogus (see tool.sh --help)"
    assert lines[1:] == [f"tool.sh: {flag} needs a value (see tool.sh --help)" for flag in args[1:]]


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    ("parser", "args", "exported"),
    [
        pytest.param("operator_args_parse", ("--project", "named"), "named", id="parse-flag"),
        pytest.param("operator_args_parse", ("--project=named",), "named", id="parse-equals-form"),
        pytest.param("operator_args_parse", (), "ambient", id="parse-no-flag-keeps-the-environment"),
        pytest.param("operator_args_parse", ("--project=",), "ambient", id="parse-empty-value-keeps-the-environment"),
        pytest.param(
            'operator_args_argparse --value-flags "project" --', ("--project", "named"), "named", id="argparse-flag"
        ),
        pytest.param(
            'operator_args_argparse --value-flags "out" --', ("--project=named",), "ambient", id="argparse-not-a-value-flag"
        ),
    ],
)
def test_a_project_flag_with_a_value_becomes_the_project_of_the_environment(tmp_path, parser, args, exported):
    script = f'{LOAD}{parser} "$@"\nbash -c \'printf %s "$PGAI_PROJECT_NAME"\' > "$WRITTEN"\n'

    result = run(tmp_path, script, *args, ambient="ambient")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "written").read_text(encoding="utf-8") == exported


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    ("args", "ambient", "project"),
    [
        pytest.param((), "ambient", "ambient", id="no-flag-takes-the-environment"),
        pytest.param(("--project", "named"), "ambient", "named", id="the-flag-wins"),
        pytest.param(("--project=named",), None, "named", id="equals-form"),
        pytest.param((), None, "", id="neither"),
    ],
)
def test_the_project_is_the_flag_or_else_the_environment(tmp_path, args, ambient, project):
    result = run(tmp_path, OPERATOR_SCRIPT, *args, ambient=ambient)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "written").read_text(encoding="utf-8") == project


@pytest.mark.rule("COMMON-02")
@pytest.mark.parametrize("parser", ["operator_args_parse", 'operator_args_argparse --value-flags "out" --'])
def test_the_short_help_flag_is_read_as_help(tmp_path, parser):
    result = run(tmp_path, f'{LOAD}{parser} "$@"\nargparse_has help && echo help', "-h")

    assert (result.returncode, result.stdout) == (0, "help\n")


@pytest.mark.rule("COMMON-02")
def test_the_help_lists_every_flag_the_script_accepts(tmp_path):
    flags = ["project", "until", "dry-run", "described-by-the-script", "described-nowhere", "help"]
    script = LOAD + (
        f"OPERATOR_VALID_FLAGS=({' '.join(flags)} h)\n"
        "operator_args_render_help_for_flags tool.sh 'Does a thing.' OPERATOR_VALID_FLAGS"
        " '  --described-by-the-script X   Its own line'\n"
    )

    result = run(tmp_path, script)

    assert result.returncode == 0, result.stderr
    listed = [line.split()[0].rstrip(",") for line in result.stdout.splitlines() if line.startswith("  -")]
    assert sorted(listed) == sorted(f"--{flag}" for flag in flags)
