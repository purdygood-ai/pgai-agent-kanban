"""Tests of scripts/lint_echo_pipe_grep_q.py, run over small trees the test makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import lint_echo_pipe_grep_q
from tests.fixtures.lint_findings import run_main

ALLOWLIST = "team/config/echo-pipe-grep-q-allowlist.txt"
SITE = 'echo "$text" | grep -q word\n'


def _findings(tree: Path, files: dict[str, str], allowlist: str | None = "") -> list[tuple[str, str, int]]:
    """Run the lint on a tree of *files*; the kind, file and line of each finding. No list file when *allowlist* is None."""
    if allowlist is not None:
        files = files | {ALLOWLIST: allowlist}
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    code, findings = run_main(lint_echo_pipe_grep_q.main, ["--root", str(tree)], tree / "out/echo_pipe_grep_q.json")
    assert code == 0
    return [(found["kind"], found["file"], found["line"]) for found in findings]


# ---------------------------------------------------------------------------
# The recorded baseline
# ---------------------------------------------------------------------------


@pytest.mark.rule("LINT-02")
def test_every_site_of_a_file_beyond_its_recorded_count_is_reported(tmp_path: Path) -> None:
    files = {"team/scripts/grown.sh": SITE + "true\n" + SITE, "install.sh": "true\n" + SITE}

    assert _findings(tmp_path, files, "# counts\n\nteam/scripts/grown.sh\t1\n") == [
        ("unlisted", "install.sh", 2),
        ("above", "team/scripts/grown.sh", 1),
        ("above", "team/scripts/grown.sh", 3),
    ]


@pytest.mark.rule("LINT-02")
def test_a_count_the_baseline_covers_exactly_is_not_reported(tmp_path: Path) -> None:
    assert _findings(tmp_path, {"team/scripts/old.sh": SITE * 2}, "team/scripts/old.sh\t2\n") == []


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    "files",
    [
        pytest.param({"team/scripts/old.sh": SITE}, id="fewer-sites"),
        pytest.param({"team/scripts/old.sh": "true\n"}, id="no-site-left"),
        pytest.param({"team/scripts/other.sh": "true\n"}, id="file-gone"),
    ],
)
def test_a_baseline_entry_the_tree_no_longer_needs_is_reported(tmp_path: Path, files: dict[str, str]) -> None:
    assert _findings(tmp_path, files, "team/scripts/old.sh\t2\n") == [("below", "team/scripts/old.sh", 0)]


@pytest.mark.rule("LINT-02")
def test_a_baseline_that_cannot_be_read_covers_nothing_and_is_a_finding_itself(tmp_path: Path) -> None:
    files = {"team/scripts/old.sh": SITE}
    site = ("unlisted", "team/scripts/old.sh", 1)

    assert _findings(tmp_path, files, allowlist=None) == [("allowlist-missing", ALLOWLIST, 0), site]
    assert _findings(tmp_path, files, "team/scripts/old.sh one\n") == [("allowlist-malformed", ALLOWLIST, 1), site]


# ---------------------------------------------------------------------------
# What counts as a site
# ---------------------------------------------------------------------------


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param('if printf "%s" "$x" | grep -Eiq word; then true; fi\n', id="printf-and-a-cluster-of-options"),
        pytest.param("echo x | grep --quiet word\n", id="long-quiet"),
        pytest.param("echo x | grep word --silent\n", id="silent-after-the-pattern"),
        pytest.param("echo x | tr a b | grep -q word\n", id="a-stage-in-between"),
        pytest.param("echo x |\n  grep -q word\n", id="pipe-at-the-end-of-the-line"),
        pytest.param("echo x \\\n  | grep -q word\n", id="continued-line"),
        pytest.param('found="$(echo x | grep -q word && echo yes)"\n', id="inside-a-quoted-substitution"),
    ],
)
def test_a_quiet_grep_fed_by_echo_or_printf_is_a_site(tmp_path: Path, text: str) -> None:
    assert _findings(tmp_path, {"team/scripts/job.sh": text}) == [("unlisted", "team/scripts/job.sh", 1)]


@pytest.mark.rule("LINT-02")
def test_a_bash_file_with_no_extension_is_scanned(tmp_path: Path) -> None:
    files = {"team/scripts/tool": f"#!/usr/bin/env bash\n{SITE}", "team/scripts/notes": f"Notes\n{SITE}"}

    assert _findings(tmp_path, files) == [("unlisted", "team/scripts/tool", 2)]


@pytest.mark.rule("LINT-01", "LINT-02")
def test_text_that_only_looks_like_a_site_and_test_files_are_not_reported(tmp_path: Path) -> None:
    harmless = {
        "here-string": 'grep -q word <<< "$text"',
        "not-quiet": "echo x | grep word > /dev/null",
        "q-is-the-pattern": "echo x | grep -eq",
        "or": "echo x || grep -q word file",
        "file-is-the-producer": "cat file | grep -q word",
        "comment": f"# {SITE.strip()}",
        "quoted": f"usage='{SITE.strip()}'",
        "heredoc": f"cat <<'EOF'\n{SITE}EOF",
    }
    files = {f"team/scripts/{name}.sh": f"{text}\n" for name, text in harmless.items()}
    files |= dict.fromkeys(
        ("team/tests/job.sh", "team/scripts/tests/job.sh", "team/scripts/test-job.sh", "team/scripts/test_job.sh"), SITE
    )

    assert _findings(tmp_path, files) == []
