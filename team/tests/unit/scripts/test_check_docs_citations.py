"""Tests of scripts/check_docs_citations.py, run over small trees the test makes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import check_docs_citations

MANIFEST = "team/config/docs-manifest.txt"


def _run(tree: Path, capsys: pytest.CaptureFixture[str], files: dict[str, str], *options: str) -> tuple[int, str, str]:
    """Run the check on a tree of *files*; its exit code and what it printed on each channel."""
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    code = check_docs_citations.main(["--repo-root", str(tree), "--team-dir", str(tree / "team"), *options])
    printed = capsys.readouterr()
    return code, printed.out, printed.err


def _citations(report: str) -> list[tuple[str, int, str]]:
    """(citing file, line, cited path) of each finding in the printed *report*, in name order."""
    found = re.findall(r"^\s+- (\S+?):(\d+) cites '([^']+)'", report, re.MULTILINE)
    return sorted((source, int(line), cited) for source, line, cited in found)


# ---------------------------------------------------------------------------
# docs/ citations against the manifest
# ---------------------------------------------------------------------------


@pytest.mark.rule("LINT-01")
def test_every_page_the_governance_files_reach_and_the_manifest_does_not_name_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        MANIFEST: "# docs/ pages to install\nguide.md\napi/routes.md  # nested\n",
        # A finding in the first file, on two lines, hides none of the later ones.
        "team/README.md": "See docs/gone-1.md.\n" + "\n" * 2000 + "And docs/gone-2.md.\n",
        "team/SOP-core.md": "See docs/guide.md.\n",
        "team/roles/CM.md": "Read docs/gone-3.md.\n",
        "team/roles/PM.md": "Read docs/gone-3.md and docs/gone-4.md.\n",
        # Reached through the pages the governance files cite.
        "docs/guide.md": "See docs/api/routes.md.\n",
        "docs/api/routes.md": "\nSee docs/gone-5.md.\n",
        # Reached by nothing, so it dangles on no install.
        "docs/unread.md": "See docs/gone-6.md.\n",
    }

    code, report, _err = _run(tmp_path, capsys, files)

    assert code == 1
    assert _citations(report) == [
        ("docs/api/routes.md", 2, "docs/gone-5.md"),
        ("team/README.md", 1, "docs/gone-1.md"),
        ("team/README.md", 2002, "docs/gone-2.md"),
        ("team/roles/CM.md", 1, "docs/gone-3.md"),
        ("team/roles/PM.md", 1, "docs/gone-3.md"),
        ("team/roles/PM.md", 1, "docs/gone-4.md"),
    ]


@pytest.mark.rule("LINT-01")
def test_a_page_cited_from_inside_docs_counts_however_it_is_spelled(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        MANIFEST: "guide.md\n",
        "team/README.md": "See docs/guide.md, and `sibling.md` in the task folder.\n",
        "docs/guide.md": "See `sibling.md`.\nSee [the linked page](api/linked.md).\nThe task's `status.md` says so.\n",
        "docs/sibling.md": "text\n",
        "docs/api/linked.md": "text\n",
    }

    code, report, _err = _run(tmp_path, capsys, files)

    assert code == 1
    # status.md is no page of docs/, and a bare name outside docs/ is no citation.
    assert _citations(report) == [("docs/guide.md", 1, "docs/sibling.md"), ("docs/guide.md", 2, "docs/api/linked.md")]


@pytest.mark.rule("LINT-01")
def test_a_recorded_exclusion_may_be_named_by_its_bare_name_but_not_with_the_docs_prefix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        MANIFEST: "# EXCLUDED-CITATION-TARGETS: census.md\nguide.md\n",
        "team/README.md": "See docs/guide.md.\n",
        "docs/guide.md": "`census.md` is in the repository checkout only.\n",
        "docs/census.md": "See docs/gone.md.\n",
    }

    code, report, _err = _run(tmp_path, capsys, files)
    assert (code, _citations(report)) == (0, [])

    code, report, _err = _run(tmp_path, capsys, {"docs/guide.md": "`census.md`\nSee docs/census.md.\n"})
    assert (code, _citations(report)) == (1, [("docs/guide.md", 2, "docs/census.md")])


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    "files",
    [
        pytest.param({"team/README.md": "See docs/guide.md.\n"}, id="no-manifest"),
        pytest.param({MANIFEST: "# nothing\n", "team/README.md": "See docs/guide.md.\n"}, id="empty-manifest"),
        pytest.param({MANIFEST: "guide.md\n"}, id="no-governance-file"),
        pytest.param({MANIFEST: "guide.md\n", "team/README.md": "text\n"}, id="no-citation-anywhere"),
    ],
)
def test_a_check_that_had_nothing_to_compare_is_an_error_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], files: dict[str, str]
) -> None:
    code, _report, err = _run(tmp_path, capsys, files)

    assert code == 2
    assert "ERROR" in err


# ---------------------------------------------------------------------------
# team/ paths the docs name
# ---------------------------------------------------------------------------


@pytest.mark.rule("LINT-01")
def test_every_team_path_that_names_nothing_is_listed_and_the_run_still_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "team/scripts/real.sh": "true\n",
        "docs/guide.md": "Run team/scripts/real.sh, then team/scripts/gone.sh.\n",
        "docs/api/routes.md": "\nSee `team/lib/gone.py`.\n",
        "HOW_TO.md": "Open team/gone/.\n",
    }

    code, report, _err = _run(tmp_path, capsys, files, "--team-paths")

    assert code == 0
    assert _citations(report) == [
        ("HOW_TO.md", 1, "team/gone/"),
        ("docs/api/routes.md", 2, "team/lib/gone.py"),
        ("docs/guide.md", 1, "team/scripts/gone.sh"),
    ]


@pytest.mark.rule("LINT-01")
def test_a_declared_example_path_and_a_placeholder_are_not_reported_as_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "docs/guide.md": (
            "<!-- team-paths: example team/workflows/my-type/ - the walkthrough's placeholder -->\n"
            "Create team/workflows/my-type/pipeline.yaml.\n"
            "Every type lives in team/workflows/<type>/, its scripts in team/scripts/*.sh.\n"
        ),
        # The declaration covers its own document only.
        "docs/other.md": "Create team/workflows/my-type/pipeline.yaml.\n",
    }

    code, report, _err = _run(tmp_path, capsys, files, "--team-paths")

    assert code == 0
    assert _citations(report) == [("docs/other.md", 1, "team/workflows/my-type/pipeline.yaml")]
