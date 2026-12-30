"""Tests of scripts/lint_gate_census_compliance.py, run over small trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_gate_census_compliance as census_lint

GATE = "team/scripts/wake-batch.sh"  # a script the census covers
CLASS_COMMENT = "# BLOCK-WORTHY: going on would corrupt the queue.\n"
CONTRACT = 'pgai_emit_error_contract "wake.queue_broken" "The queue is broken." "bash team/scripts/show.sh"\n'


@pytest.fixture
def lint(tmp_path: Path, monkeypatch):
    """Run the lint as the script of a tree holding *files* and a census whose Locator Index is *index*."""
    monkeypatch.setattr(census_lint, "__file__", str(tmp_path / "team/scripts/lint_gate_census_compliance.py"))

    def run(files: dict[str, str], index: str = "") -> list[dict]:
        census = f"<!-- CENSUS-LOCATOR-INDEX-BEGIN -->\n```\n{index}\n```\n<!-- CENSUS-LOCATOR-INDEX-END -->\n"
        for name, text in {**files, "docs/blocking-site-census.md": census}.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        findings = tmp_path / "out/census.json"
        assert census_lint.main(["--findings-file", str(findings)]) == 0
        return json.loads(findings.read_text(encoding="utf-8"))

    return run


def _named(findings: list[dict]) -> list[tuple[str, str]]:
    return [(finding["kind"], finding["file"]) for finding in findings]


@pytest.mark.rule("LINT-03")
@pytest.mark.parametrize(
    ("site", "missing"),
    [
        pytest.param("exit 1\n", {"census_classification", "dual_channel_contract"}, id="neither"),
        pytest.param(CONTRACT + "exit 1\n", {"census_classification"}, id="no-class-comment"),
        pytest.param(CLASS_COMMENT + "exit 1\n", {"dual_channel_contract"}, id="no-error-contract"),
    ],
)
def test_an_unindexed_refusal_that_lacks_a_signal_is_reported(lint, site, missing):
    findings = lint({GATE: site})
    assert _named(findings) == [("missing_signal", GATE)]
    assert set(findings[0]["missing_signals"]) == missing


@pytest.mark.rule("LINT-03")
@pytest.mark.parametrize(
    ("site", "index"),
    [
        pytest.param(CLASS_COMMENT + CONTRACT + "exit 1\n", "", id="both-signals"),
        pytest.param(CONTRACT + "exit 1\n", f"{GATE}:wake.queue_broken BLOCK-WORTHY", id="indexed-by-error-key"),
        pytest.param("# CENSUS-ANCHOR: wake-01\nexit 1\n", f"{GATE}:wake-01 BLOCK-WORTHY", id="indexed-by-anchor"),
    ],
)
def test_an_inventoried_or_complete_refusal_gives_an_empty_findings_file(lint, site, index):
    assert lint({GATE: site}, index) == []


@pytest.mark.rule("LINT-03")
def test_every_covered_folder_is_scanned_and_other_scripts_are_not(lint):
    covered = {
        GATE: "exit 1\n",
        "team/verification/new-check.sh": "exit 1\n",
        "team/scripts/cleanup/new-sweep.sh": "exit 1\n",
        "team/scripts/lint_orphan_tests.py": "import sys\n\nsys.exit(1)\n",
    }
    findings = lint({**covered, "team/scripts/show.sh": "exit 1\n"})
    assert sorted(_named(findings)) == sorted(("missing_signal", name) for name in covered)


@pytest.mark.rule("LINT-03")
@pytest.mark.parametrize(
    ("site", "index", "kind"),
    [
        pytest.param(
            f"# CENSUS-ANCHOR: wake-01\n{CLASS_COMMENT}{CONTRACT}exit 1\n",
            "",
            "unindexed_anchor",
            id="anchor-not-in-the-index",
        ),
        pytest.param(
            f"# CENSUS-ANCHOR: wake-01\n{CLASS_COMMENT}exit 1\n",
            f"{GATE}:wake-01 CONVERT",
            "anchor_class_mismatch",
            id="classes-differ",
        ),
        pytest.param("true\n", f"{GATE}:wake-01 BLOCK-WORTHY", "unresolved_locator", id="entry-names-nothing"),
        pytest.param(
            "true\n", "team/scripts/lib/cm/gone.sh:gone-01 CONVERT", "unresolved_locator", id="entry-of-a-gone-file"
        ),
    ],
)
def test_an_anchor_and_an_index_entry_that_do_not_agree_are_reported(lint, site, index, kind):
    findings = lint({GATE: site}, index)
    assert _named(findings) == [(kind, index.partition(":")[0] or GATE)]
    assert findings[0]["token"] in ("wake-01", "gone-01")


@pytest.mark.rule("LINT-03")
@pytest.mark.parametrize(
    "site",
    [
        pytest.param(
            'echo "the provider usage limit is reached" >&2\nexit 1\n',
            id="message-says-usage-limit",
        ),
        pytest.param(
            "[[ $# -gt 0 ]] || exit 1\n",
            id="argument-count-on-the-line",
        ),
        pytest.param(
            "(( ${#tasks[@]} > 0 )) || exit 1\n",
            id="array-length-on-the-line",
        ),
        pytest.param('echo "disk usage is too high" >&2\nexit 1\n', id="message-says-disk-usage"),
        pytest.param("x=${y#v}; exit 1\n", id="prefix-removal-on-the-line"),
    ],
)
def test_a_refusal_is_reported_whatever_its_message_or_condition(lint, site):
    assert _named(lint({GATE: site})) == [("missing_signal", GATE)]


@pytest.mark.rule("LINT-03")
@pytest.mark.parametrize(
    "site",
    [
        pytest.param('echo "Usage: job.sh NAME" >&2; exit 1\n', id="usage-banner"),
        pytest.param("_job_usage >&2\nexit 2\n", id="usage-helper-call"),
        pytest.param('echo "Run with --help for usage." >&2\nexit 2\n', id="help-pointer"),
        pytest.param("true  # then exit 1\n", id="exit-in-a-comment"),
    ],
)
def test_an_argument_refusal_or_a_commented_exit_is_not_reported(lint, site):
    assert lint({GATE: site}) == []


@pytest.mark.rule("LINT-01")
def test_comments_and_printed_examples_are_not_read_as_refusals(lint):
    assert lint({GATE: "# then exit 1\ncat <<'TEXT'\nA red gate makes the run\nexit 1\nTEXT\n"}) == []


@pytest.mark.rule("LINT-01")
def test_a_comment_in_a_python_file_is_not_read_as_a_refusal(lint):
    assert lint({"team/scripts/lint_orphan_tests.py": "status = 0  # never sys.exit(1)\n"}) == []
