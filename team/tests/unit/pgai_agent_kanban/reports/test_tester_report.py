"""Tests of pgai_agent_kanban/reports/tester_report.py, the one parser of a TESTER report."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.reports.tester_report import parse_report_text

REPORT = """\
# Verification Report: rc/v1.2.3

## Summary

All checks ran.

## Recommendation

SHIP-WITH-CONCERNS

## Systemic Risk

high

## Findings

### Finding 1: Lock is never released

**Category:** gap
**Severity:** medium
**Fix Effort:** small (1-2 CODER tasks)
**Systemic Risk:** low
**Regression:** no
**Integrity:** none
**Filed As:** BUG-0042 (Path C)

Detail and steps.
"""

# Report text that would change every field, were it read.
OTHER_VALUES = """\
## Recommendation

PASS

## Systemic Risk

low

### Finding 9: an example

**Systemic Risk:** medium
"""


def _verdict(text: str) -> tuple[str | None, str | None, list[str]]:
    report = parse_report_text(text)
    return report.recommendation, report.systemic_risk, [finding.title for finding in report.findings]


AS_WRITTEN = ("ship-with-concerns", "high", ["Lock is never released"])


@pytest.mark.rule("TEST-11")
def test_a_finding_is_read_with_each_of_its_fields():
    [finding] = parse_report_text(REPORT).findings
    assert (finding.number, finding.title) == (1, "Lock is never released")
    assert {
        "category": finding.category,
        "severity": finding.severity,
        "fix_effort": finding.fix_effort,
        "systemic_risk": finding.systemic_risk,
        "regression": finding.regression,
        "integrity": finding.integrity,
        "filed_as": finding.filed_as,
    } == {
        "category": "gap",
        "severity": "medium",
        "fix_effort": "small",
        "systemic_risk": "low",
        "regression": "no",
        "integrity": "none",
        "filed_as": "BUG-0042",
    }


@pytest.mark.rule("TEST-11")
@pytest.mark.parametrize(
    "written",
    [
        pytest.param("## Recommendation\n\nSHIP-WITH-CONCERNS\n\n## Caveats\n\nPASS\n", id="section"),
        pytest.param("## Notes\n\n- **Recommendation:** SHIP-WITH-CONCERNS\n", id="field-line"),
        pytest.param("## Notes\n\n**Recommendation**\n\nSHIP-WITH-CONCERNS\n", id="name-then-value-line"),
    ],
)
def test_the_recommendation_is_read_from_its_section_or_a_field_line(written):
    assert parse_report_text(f"# Verification Report\n\n{written}").recommendation == "ship-with-concerns"


@pytest.mark.rule("TEST-11")
@pytest.mark.parametrize(
    "hidden",
    [
        pytest.param(f"```markdown\n{OTHER_VALUES}```\n", id="fenced"),
        pytest.param(f"<!--\n{OTHER_VALUES}-->\n", id="commented"),
    ],
)
def test_fenced_and_commented_text_is_not_read(hidden):
    assert _verdict(f"{hidden}\n{REPORT}\n{hidden}") == AS_WRITTEN


@pytest.mark.rule("TEST-11")
@pytest.mark.parametrize(
    ("above", "below"),
    [
        pytest.param("```text\n", "", id="fence-never-closed"),
        pytest.param("<!-- notes\n", "", id="comment-never-closed"),
        pytest.param("<!--\n```\n-->\n", "```\n$ make test\n```\n", id="fence-line-inside-a-comment"),
        pytest.param("<!--\n~~~\n-->\n", "~~~\n$ make test\n~~~\n", id="tilde-fence-line-inside-a-comment"),
        pytest.param("```html\n<!-- a sample opener\n```\n", "", id="comment-opener-inside-a-fence"),
        pytest.param("Notes <!-- an aside\n```\n-->\n```\n", "", id="fence-below-a-mid-line-opener"),
    ],
)
def test_a_stray_opener_hides_nothing_below_it(above, below):
    assert _verdict(f"{above}\n{REPORT}\n{below}") == AS_WRITTEN


@pytest.mark.rule("TEST-11")
@pytest.mark.parametrize(
    "written",
    [
        pytest.param("## Recommendation\n\nSHIP IT\n\n## Notes\n\nRecommendation: PASS\n", id="not-one-of-the-values"),
        pytest.param("## Recommendation\n\nPASS | SHIP-WITH-CONCERNS\n", id="template-placeholder"),
        pytest.param("Recommendation: PASS\n\nRecommendation: SHIP-WITH-CONCERNS\n", id="two-different-values"),
    ],
)
def test_an_unclear_recommendation_reads_as_no_value(written):
    assert parse_report_text(f"# Verification Report\n\n{written}").recommendation is None


@pytest.mark.rule("TEST-11")
def test_a_finding_without_a_readable_risk_has_none_and_lends_none_to_the_report():
    report = parse_report_text(
        "# Verification Report\n\n## Recommendation\n\nPASS\n\n"
        "### Finding 1: unclear\n\n**Systemic Risk:** low / medium / high\n**Fix Effort:** small-to-medium\n\n"
        "### Finding 2: clear\n\n**Systemic Risk:** high\n"
    )
    assert [(f.systemic_risk, f.fix_effort) for f in report.findings] == [(None, None), ("high", None)]
    assert report.systemic_risk is None


@pytest.mark.rule("TEST-11")
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("standard; 69 not run", {"level": "standard", "not_run": 69}, id="level-and-count"),
        pytest.param("<level>; <N|unknown> not run", None, id="template-placeholder"),
    ],
)
def test_the_integration_tests_field_is_read_as_level_and_not_run_count(line, expected):
    assert parse_report_text(f"{REPORT}\n## Integration Tests\n\n{line}\n").integration_tests == expected


@pytest.mark.rule("TEST-11")
def test_a_finding_takes_no_field_from_a_finding_nested_in_it():
    [outer] = parse_report_text(
        "# Verification Report\n\n### Finding 1: outer\n\n**Category:** gap\n\n"
        "#### Finding 2: nested\n\n**Severity:** critical\n**Systemic Risk:** high\n"
    ).findings
    assert (outer.category, outer.severity, outer.systemic_risk) == ("gap", None, None)
    assert [(nested.title, nested.severity, nested.systemic_risk) for nested in outer.sub_findings] == [
        ("nested", "critical", "high")
    ]


@pytest.mark.rule("TEST-11")
def test_the_first_field_line_with_a_value_decides_a_finding_field():
    [finding] = parse_report_text(
        "# Verification Report\n\n### Finding 1: twice\n\n"
        "**Systemic Risk:**\n**Systemic Risk:** high\n\n**Systemic Risk:** low\n"
    ).findings
    assert finding.systemic_risk == "high"


@pytest.mark.rule("TEST-11")
def test_a_not_run_count_written_as_unknown_is_no_number():
    report = parse_report_text(f"{REPORT}\n## Integration Tests\n\nstandard; unknown not run\n")
    assert report.integration_tests == {"level": "standard", "not_run": None}
