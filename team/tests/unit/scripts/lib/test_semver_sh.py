"""Tests of team/scripts/lib/semver.sh: how versions compare, in bash and against the Python twin."""

from __future__ import annotations

import itertools
import pathlib

import pytest
from pgai_agent_kanban.lib import semver
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("VER-01")


def _bash(tmp_path: pathlib.Path, script: str, stdin: str = "") -> list[str]:
    """The lines *script* prints with the library sourced in a strict shell."""
    result = run_bash(
        tmp_path,
        f"set -euo pipefail; source scripts/lib/semver.sh; {script}",
        base_env=build_scrubbed_env(home_dir=tmp_path),
        stdin=stdin,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


@pytest.mark.parametrize(
    ("lower", "higher"),
    [
        ("v0.9.7", "v0.17.1"),
        ("v1.99.99", "v2.0.0"),
        ("1.2.9", "v1.2.10"),
        ("v0.08.1", "v0.9.0"),
    ],
    ids=[
        "minor",
        "major-outranks-the-rest",
        "patch-with-and-without-v",
        "leading-zero",
    ],
)
def test_versions_order_by_their_components_as_numbers(tmp_path, lower, higher):
    script = f"semver_compare {lower} {higher}; semver_compare {higher} {lower}"

    assert _bash(tmp_path, script) == ["-1", "1"]


@pytest.mark.parametrize(
    ("one", "other"),
    [("v1.02.3", "v1.2.3"), ("1.2.3", "v1.2.3"), ("v1.0.0", "v01.00.000")],
    ids=["leading-zero", "without-the-v", "all-zero-components"],
)
def test_two_spellings_of_one_version_are_equal(tmp_path, one, other):
    assert _bash(tmp_path, f"semver_compare {one} {other}") == ["0"]


def test_each_yes_or_no_comparison_answers_by_the_same_order(tmp_path):
    script = """
    for pair in "v0.9.7 v0.17.1" "v1.02.3 1.2.3" "v0.17.1 v0.9.7"; do
        answers=""
        for name in lt lte eq gte gt; do
            if semver_$name $pair; then answers+="$name "; fi
        done
        echo "$answers"
    done
    """

    assert [line.split() for line in _bash(tmp_path, script)] == [
        ["lt", "lte"],
        ["lte", "eq", "gte"],
        ["gte", "gt"],
    ]


def test_bash_and_python_give_the_same_answer_for_every_pair(tmp_path):
    versions = [
        "v0.0.0",
        "0.9.10",
        "v0.10.9",
        "v0.010.9",
        "v1.2.3",
        "1.02.03",
        "v1.2.30",
        "V1.12.3",
        "v10.0.0",
        "v9.21.13",
    ]
    pairs = list(itertools.product(versions, repeat=2))

    answers = _bash(
        tmp_path,
        'while read -r a b; do semver_compare "$a" "$b"; done',
        stdin="".join(f"{a} {b}\n" for a, b in pairs),
    )

    in_bash = dict(zip(pairs, map(int, answers), strict=True))
    assert in_bash == {(a, b): semver.compare(a, b) for a, b in pairs}
