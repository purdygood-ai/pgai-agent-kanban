"""
test_deep_verify_bug_filer.py
===============================
Unit tests for pgai_agent_kanban.deep_verify.bug_filer -- the DEEP-VERIFY
tier's failure-path bug filer (team/scripts/deep-verify.sh's failed-to-build
path, via team/scripts/lib/deep_verify_bug_filer.sh).

Coverage:
  - A failed-to-build run's captured output produces exactly one filed bug
    naming the engine, the flavor, the failing step, and the tree state
    (version, commit) exercised.
  - A second run against the exact same failing (engine, flavor) pair set,
    with the first bug still open, cites the existing bug instead of filing
    a duplicate.
  - A run whose failing pair set differs from an existing open bug's
    recorded set (a new pair, or a different pair entirely) files a fresh
    bug rather than treating it as the same defect.
  - A bug whose Status is no longer open/running (done, wont-do) is not
    treated as covering the pair -- a fresh bug is filed.
  - Filed bugs carry ## Status: open (bundling-eligible) and a Filed By line
    following the self-documenting label convention.
  - Captured output with no structured engine/flavor/step detail still
    files a bug (outcome=no-pairs) rather than silently dropping a real
    tree defect.
  - extract_failing_pairs() returns structured (engine, flavor, step)
    triples, the building block classify.py's own formatted detail string
    is now built from.
  - Captured output where every image built and one non-build cold test
    failed files a bug naming the failing test's file and test id (not the
    "no structured detail" text), keyed on the failing-test set: a repeat
    run cites it, the CLI reports the test on its tests= line.
  - The Reproduction step of a failing-pair, a no-pairs and a failing-test
    bug runs deep-verify.sh with ``--image all`` after a bare ``--``, the
    form it hands to the hook.
  - Captured output where no pair built, every pair was narrate-skipped and
    one non-build cold test failed files a bug naming the failing test,
    and the report does not claim the builds were recorded as built.
  - A needs-operator bug for the same failing pair is cited like an open
    one: the CLI prints its ID and nothing is filed.
  - A hand-filed open or running bug whose slug differs from the drafted
    report's only by a re-file marker is cited although no pair or
    test set matches it; closed bugs (done, wont-do, duplicate) matching
    by pair set or slug never suppress a filing.

  - Each failed hook check files one medium, open bug naming the check, its
    reason, the hook's path and source tier, the hook arguments, the commit
    and the log path (the run's log folder when the fail line gave none);
    a live bug for the same check is cited, a done one is not; two checks
    file two bugs and neither suppresses the other; a live cold-build pair
    or test-set bug is neither cited nor modified; the report carries no
    ``deep-verify.sh ... --image`` form and puts hook arguments after
    ``--``. The CLI check mode and the bash adapter print outcome, bug_id,
    bug_path and check.

Every assertion but the bash adapter's is against the pure functions
operating on a tmp_path bugs/ directory -- no container engine. tmp_path is redirected under
$PGAI_AGENT_KANBAN_TEMP_DIR by team/tests/conftest.py's pytest_configure, so
every fixture directory this file creates already satisfies the framework's
temp-file hygiene rule without any extra plumbing here.

Test names describe behaviour under test, never bug/task IDs (team/roles/TESTER.md,
Test Authoring Guidelines, anti-pattern 6).
"""

from __future__ import annotations

import pathlib
import re
import subprocess

import pytest

from pgai_agent_kanban.deep_verify.bug_filer import (
    CheckFilingResult,
    FilingResult,
    file_or_cite_bug,
    file_or_cite_check,
    main,
)
from pgai_agent_kanban.deep_verify.classify import FailingPair, extract_failing_pairs
from pgai_agent_kanban.deep_verify.hook_result import FailedCheck
from pgai_agent_kanban.lib.bug_filing import find_existing_bug
from tests.fixtures.deep_verify_lane_output import (
    ENGINE_UNAVAILABLE_FAILING_TEST_FILE,
    ENGINE_UNAVAILABLE_FAILING_TEST_ID,
    ENGINE_UNAVAILABLE_FAILING_TEST_NODEID,
    ENGINE_UNAVAILABLE_NON_BUILD_FAILURE_OUTPUT,
    NON_BUILD_TEST_FAILURE_OUTPUT,
    NON_BUILD_TEST_FILE,
    NON_BUILD_TEST_ID,
    NON_BUILD_TEST_NODEID,
)
from tests.fixtures.hand_filed_bug import CLOSED_STATUSES, LIVE_STATUSES, write_hand_filed_bug
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import PROJECT_A, build_two_project_root

_BUG_FILER_SH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib" / "deep_verify_bug_filer.sh"

_DOCKERFILE_FAILURE_OUTPUT = (
    "E       Failed: docker build of docker/claude-code/Dockerfile failed "
    "(exit 1) at step: RUN npm ci; base-image reachability was confirmed "
    "for every FROM in this Dockerfile before the build started, so this "
    "is a Dockerfile defect, not an environmental gap\n"
    "Cold-build lane FAILED (exit code: 1)\n"
)

_UNSTRUCTURED_FAILURE_OUTPUT = "Cold-build lane FAILED (exit code: 1)\n"


def _write_bug(
    bugs_dir: pathlib.Path,
    bug_id: str,
    *,
    status: str = "open",
    pairs: tuple = ("docker/claude-code",),
    slug: str = "cold-build-claude-code-failure",
) -> pathlib.Path:
    """Write a minimal well-formed bug file directly (bypassing the filer)
    so dedup tests can set up "an existing bug already covers this pair"
    without depending on file_or_cite_bug() to have created it first."""
    pairs_block = "\n".join(pairs)
    text = (
        f"# {bug_id}-{slug}\n\n"
        f"**Bug ID:** {bug_id}-{slug}\n"
        "**Filed By:** deep-verify (autonomous) — test fixture.\n"
        "**Date:** 2026-09-01\n"
        "**Severity:** critical\n\n"
        f"## Status\n{status}\n\n"
        "## Category\ndeep-verify\n\n"
        "---\n\n"
        "## Symptom\ntest fixture\n\n"
        "---\n\n"
        "## Deep-Verify Pairs\n"
        f"{pairs_block}\n"
    )
    path = bugs_dir / f"{bug_id}-{slug}.md"
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# extract_failing_pairs()
# ---------------------------------------------------------------------------


def test_extract_failing_pairs_returns_structured_engine_flavor_step() -> None:
    pairs = extract_failing_pairs(_DOCKERFILE_FAILURE_OUTPUT)
    assert pairs == [FailingPair(engine="docker", flavor="claude-code", step="RUN npm ci")]


def test_extract_failing_pairs_empty_for_unstructured_output() -> None:
    assert extract_failing_pairs(_UNSTRUCTURED_FAILURE_OUTPUT) == []


# ---------------------------------------------------------------------------
# file_or_cite_bug() -- first filing
# ---------------------------------------------------------------------------


def test_first_failure_files_exactly_one_bug_naming_engine_flavor_step_and_tree_state(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )

    assert result.outcome == "filed"
    assert result.bug_id is not None and result.bug_id.startswith("BUG-")
    filed_files = sorted(bugs_dir.glob("BUG-*.md"))
    assert len(filed_files) == 1
    content = filed_files[0].read_text(encoding="utf-8")
    assert "docker" in content
    assert "claude-code" in content
    assert "RUN npm ci" in content
    assert "v2.9.12" in content
    assert "abc1234" in content
    assert "## Status\nopen" in content
    assert "**Filed By:** deep-verify (autonomous)" in content


def test_filed_bug_severity_is_one_of_the_canonical_vocabulary(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"
    file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )
    content = next(bugs_dir.glob("BUG-*.md")).read_text(encoding="utf-8")
    assert any(f"**Severity:** {sev}" in content for sev in ("critical", "high", "medium", "low"))


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------


def test_second_run_against_same_failing_pair_cites_existing_open_bug_and_files_no_duplicate(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"
    bugs_dir.mkdir()
    _write_bug(bugs_dir, "BUG-0044", status="open", pairs=("docker/claude-code",))

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )

    assert result.outcome == "duplicate"
    assert result.bug_id == "BUG-0044"
    assert result.bug_path is None
    assert sorted(bugs_dir.glob("BUG-*.md")) == [bugs_dir / "BUG-0044-cold-build-claude-code-failure.md"]


def test_second_run_against_same_failing_pair_cites_existing_running_bug_too(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"
    bugs_dir.mkdir()
    _write_bug(bugs_dir, "BUG-0044", status="running", pairs=("docker/claude-code",))

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )

    assert result.outcome == "duplicate"
    assert result.bug_id == "BUG-0044"


def test_existing_bug_for_a_different_pair_does_not_suppress_a_fresh_filing(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"
    bugs_dir.mkdir()
    _write_bug(bugs_dir, "BUG-0044", status="open", pairs=("podman/codex",))

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )

    assert result.outcome == "filed"
    assert result.bug_id != "BUG-0044"


def test_existing_closed_bug_for_the_same_pair_does_not_suppress_a_fresh_filing(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"
    bugs_dir.mkdir()
    _write_bug(bugs_dir, "BUG-0044", status="done", pairs=("docker/claude-code",))

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )

    assert result.outcome == "filed"
    assert result.bug_id != "BUG-0044"


def test_pair_lookup_returns_none_when_bugs_dir_absent(
    tmp_path: pathlib.Path,
) -> None:
    missing_dir = tmp_path / "bugs"
    assert find_existing_bug(str(missing_dir), "Deep-Verify Pairs", {"docker/claude-code"}) is None


# ---------------------------------------------------------------------------
# No structured pairs (still files -- never silently drops a real defect)
# ---------------------------------------------------------------------------


def test_unstructured_failure_still_files_a_bug(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=_UNSTRUCTURED_FAILURE_OUTPUT,
    )

    assert result.outcome == "no-pairs"
    assert result.bug_id is not None
    assert result.pairs == ()
    assert len(list(bugs_dir.glob("BUG-*.md"))) == 1


# ---------------------------------------------------------------------------
# Two failing pairs in one run
# ---------------------------------------------------------------------------


def test_two_failing_pairs_in_one_run_produce_one_bug_naming_both(
    tmp_path: pathlib.Path,
) -> None:
    output = (
        "E       Failed: docker build of docker/claude-code/Dockerfile failed "
        "(exit 1) at step: RUN npm ci; base-image reachability was confirmed\n"
        "E       Failed: podman build of docker/codex/Dockerfile failed "
        "(exit 1) at step: COPY entrypoint.sh; base-image reachability was confirmed\n"
    )

    result = file_or_cite_bug(
        str(tmp_path / "bugs"),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=output,
    )

    assert result.outcome == "filed"
    assert set(result.pairs) == {"docker/claude-code", "podman/codex"}
    content = next((tmp_path / "bugs").glob("BUG-*.md")).read_text(encoding="utf-8")
    assert "docker/claude-code" in content
    assert "podman/codex" in content


def test_filing_result_is_a_dataclass_with_the_documented_fields() -> None:
    result = FilingResult(outcome="filed", bug_id="BUG-0001", bug_path="/x", pairs=("a/b",))
    assert result.outcome == "filed"
    assert result.bug_id == "BUG-0001"
    assert result.bug_path == "/x"
    assert result.pairs == ("a/b",)


# ---------------------------------------------------------------------------
# The reproduction step gives a command deep-verify.sh accepts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "output_text",
    [_DOCKERFILE_FAILURE_OUTPUT, _UNSTRUCTURED_FAILURE_OUTPUT, NON_BUILD_TEST_FAILURE_OUTPUT],
    ids=["failing-pair", "no-pairs", "failing-test"],
)
def test_reproduction_puts_the_hook_image_option_after_a_bare_separator(
    tmp_path: pathlib.Path, output_text: str
) -> None:
    bugs_dir = tmp_path / "bugs"
    file_or_cite_bug(str(bugs_dir), project="demo", version="v2.9.12", commit="abc1234", output_text=output_text)

    content = next(bugs_dir.glob("BUG-*.md")).read_text(encoding="utf-8")
    reproduction = re.search(r"^## Reproduction\s*\n(.*?)(?=^## |\Z)", content, re.M | re.S)
    assert reproduction, f"the filed bug has a Reproduction section:\n{content}"
    text = reproduction.group(1)
    assert "`PGAI_CONTAINER_TIER=1 team/scripts/deep-verify.sh --project demo -- --image all`" in text
    assert "--project demo --image all" not in content


# ---------------------------------------------------------------------------
# A non-build cold test failing while every image built
# ---------------------------------------------------------------------------


def test_non_build_test_failure_files_a_bug_naming_the_test_file_and_test_id(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=NON_BUILD_TEST_FAILURE_OUTPUT,
    )

    assert result.outcome == "filed"
    assert result.pairs == ()
    assert result.tests == (NON_BUILD_TEST_NODEID,)
    filed_files = sorted(bugs_dir.glob("BUG-*.md"))
    assert len(filed_files) == 1
    content = filed_files[0].read_text(encoding="utf-8")
    assert f"file `team/{NON_BUILD_TEST_FILE}`" in content
    assert f"test `{NON_BUILD_TEST_ID}`" in content
    assert f"## Deep-Verify Tests\n{NON_BUILD_TEST_NODEID}\n" in content
    assert "no structured engine/flavor/step detail" not in content
    assert "## Status\nopen" in content
    assert "**Filed By:** deep-verify (autonomous)" in content
    assert "v2.9.12" in content and "abc1234" in content


def test_repeat_non_build_test_failure_cites_the_open_bug_instead_of_duplicating(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"
    first = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=NON_BUILD_TEST_FAILURE_OUTPUT,
    )

    second = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=NON_BUILD_TEST_FAILURE_OUTPUT,
    )

    assert second.outcome == "duplicate"
    assert second.bug_id == first.bug_id
    assert len(list(bugs_dir.glob("BUG-*.md"))) == 1


def test_bug_filer_cli_reports_the_failing_test_on_its_tests_line(tmp_path: pathlib.Path, capsys) -> None:
    output_file = tmp_path / "lane-output.txt"
    output_file.write_text(NON_BUILD_TEST_FAILURE_OUTPUT, encoding="utf-8")

    exit_code = main([str(tmp_path / "bugs"), "demo", "v2.9.12", "abc1234", str(output_file)])

    assert exit_code == 0
    lines = capsys.readouterr().out.splitlines()
    assert "outcome=filed" in lines
    assert "pairs=" in lines
    assert f"tests={NON_BUILD_TEST_NODEID}" in lines


# ---------------------------------------------------------------------------
# A non-build cold test failing while no pair could be built
# ---------------------------------------------------------------------------


def test_engine_unavailable_non_build_failure_files_a_bug_without_claiming_the_builds_built(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=ENGINE_UNAVAILABLE_NON_BUILD_FAILURE_OUTPUT,
    )

    assert result.outcome == "filed"
    assert result.pairs == ()
    assert result.tests == (ENGINE_UNAVAILABLE_FAILING_TEST_NODEID,)
    filed_files = sorted(bugs_dir.glob("BUG-*.md"))
    assert len(filed_files) == 1
    content = filed_files[0].read_text(encoding="utf-8")
    assert f"file `team/{ENGINE_UNAVAILABLE_FAILING_TEST_FILE}`" in content
    assert f"test `{ENGINE_UNAVAILABLE_FAILING_TEST_ID}`" in content
    assert f"## Deep-Verify Tests\n{ENGINE_UNAVAILABLE_FAILING_TEST_NODEID}\n" in content
    assert "records the builds as `built`" not in content
    assert "`could-not-attempt`" in content


def test_non_build_failure_with_build_evidence_still_notes_the_builds_are_recorded_built(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"

    file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.12",
        commit="abc1234",
        output_text=NON_BUILD_TEST_FAILURE_OUTPUT,
    )

    content = next(bugs_dir.glob("BUG-*.md")).read_text(encoding="utf-8")
    assert "records the builds as `built`" in content


# ---------------------------------------------------------------------------
# Live statuses and the shared same-defect rule
# ---------------------------------------------------------------------------


def test_needs_operator_bug_for_the_same_failing_pair_is_cited_and_nothing_is_filed(
    tmp_path: pathlib.Path, capsys
) -> None:
    bugs_dir = tmp_path / "bugs"
    bugs_dir.mkdir()
    existing = _write_bug(bugs_dir, "BUG-9301", status="needs-operator", pairs=("docker/claude-code",))
    output_file = tmp_path / "lane-output.txt"
    output_file.write_text(_DOCKERFILE_FAILURE_OUTPUT, encoding="utf-8")

    exit_code = main([str(bugs_dir), "demo", "v2.9.13", "def5678", str(output_file)])

    assert exit_code == 0
    lines = capsys.readouterr().out.splitlines()
    assert "outcome=duplicate" in lines
    assert "bug_id=BUG-9301" in lines
    assert "bug_path=" in lines
    assert sorted(bugs_dir.glob("BUG-*.md")) == [existing]


@pytest.mark.parametrize("status", ["open", "running"])
def test_live_bug_with_an_ordinal_variant_slug_is_cited_and_nothing_is_filed(
    tmp_path: pathlib.Path, status: str
) -> None:
    bugs_dir = tmp_path / "bugs"
    hand_filed = write_hand_filed_bug(bugs_dir, "BUG-9302", "cold-build-claude-code-failure-again", status=status)
    assert find_existing_bug(str(bugs_dir), "Deep-Verify Pairs", {"docker/claude-code"}) is None

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )

    assert result.outcome == "duplicate"
    assert result.bug_id == "BUG-9302"
    assert result.bug_path is None
    assert result.pairs == ("docker/claude-code",)
    assert sorted(bugs_dir.glob("BUG-*.md")) == [hand_filed]


def test_live_bug_with_an_ordinal_variant_of_a_test_failure_slug_is_cited(
    tmp_path: pathlib.Path,
) -> None:
    bugs_dir = tmp_path / "bugs"
    module = NON_BUILD_TEST_FILE.rsplit("/", 1)[-1][len("test_") : -len(".py")].replace("_", "-")
    write_hand_filed_bug(bugs_dir, "BUG-9303", f"second-cold-test-{module}-failure")

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=NON_BUILD_TEST_FAILURE_OUTPUT,
    )

    assert result.outcome == "duplicate"
    assert result.bug_id == "BUG-9303"
    assert result.tests == (NON_BUILD_TEST_NODEID,)
    assert len(list(bugs_dir.glob("BUG-*.md"))) == 1


@pytest.mark.parametrize("status", CLOSED_STATUSES)
def test_closed_bugs_matching_by_pair_or_slug_do_not_suppress_a_fresh_filing(
    tmp_path: pathlib.Path, status: str
) -> None:
    bugs_dir = tmp_path / "bugs"
    bugs_dir.mkdir()
    _write_bug(bugs_dir, "BUG-9304", status=status, pairs=("docker/claude-code",))
    write_hand_filed_bug(bugs_dir, "BUG-9305", "cold-build-claude-code-failure-again", status=status)

    result = file_or_cite_bug(
        str(bugs_dir),
        project="demo",
        version="v2.9.13",
        commit="def5678",
        output_text=_DOCKERFILE_FAILURE_OUTPUT,
    )

    assert result.outcome == "filed"
    assert result.bug_id not in ("BUG-9304", "BUG-9305")
    assert len(list(bugs_dir.glob("BUG-*.md"))) == 3


# ---------------------------------------------------------------------------
# file_or_cite_check() -- one bug per failed hook check
# ---------------------------------------------------------------------------

_HOOK = "/srv/kanban/projects/demo/hooks/deep-verify.sh"
_LOG_DIR = "/srv/kanban/projects/demo/logs/deep-verify-20261203T120000Z"


def _file_check(bugs_dir: pathlib.Path, name: str, **overrides) -> CheckFilingResult:
    kwargs = dict(
        project="demo",
        version="v3.1.0",
        commit="abc1234",
        check=FailedCheck(name=name, reason=f"{name} printed the wrong output", log_path=""),
        hook=_HOOK,
        hook_source="kanban-side",
        hook_args=["--image", "all", "two words"],
        log_dir=_LOG_DIR,
    )
    kwargs.update(overrides)
    return file_or_cite_check(str(bugs_dir), **kwargs)


def _set_status(path: pathlib.Path, status: str) -> None:
    text = path.read_text(encoding="utf-8")
    path.write_text(re.sub(r"## Status\n\S+", f"## Status\n{status}", text, count=1), encoding="utf-8")


def test_a_failed_check_files_one_medium_open_bug_naming_everything_about_the_run(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"

    result = _file_check(bugs_dir, "alpha")

    assert result.outcome == "filed"
    assert result.check == "alpha"
    assert sorted(bugs_dir.glob("BUG-*.md")) == [pathlib.Path(result.bug_path)]
    content = pathlib.Path(result.bug_path).read_text(encoding="utf-8")
    assert "**Severity:** medium" in content
    assert "## Status\nopen\n" in content
    assert "**Filed By:** deep-verify (autonomous)" in content
    assert "## Deep-Verify Check\n`alpha`\n" in content
    assert "alpha printed the wrong output" in content
    assert f"- Hook: {_HOOK}\n- Hook Source: kanban-side" in content
    assert "--image all 'two words'" in content
    assert "abc1234" in content and "v3.1.0" in content
    assert f"- Log: {_LOG_DIR}" in content


def test_a_fail_line_log_path_is_named_instead_of_the_run_log_folder(tmp_path: pathlib.Path) -> None:
    check = FailedCheck(name="alpha", reason="boom", log_path="/srv/logs/alpha.log")

    result = _file_check(tmp_path / "bugs", "alpha", check=check)

    content = pathlib.Path(result.bug_path).read_text(encoding="utf-8")
    assert "- Log: /srv/logs/alpha.log" in content
    assert _LOG_DIR not in content


@pytest.mark.parametrize("status", LIVE_STATUSES)
def test_a_live_bug_for_the_same_check_is_cited_and_nothing_is_filed(tmp_path: pathlib.Path, status: str) -> None:
    bugs_dir = tmp_path / "bugs"
    first = _file_check(bugs_dir, "alpha")
    _set_status(pathlib.Path(first.bug_path), status)
    before = pathlib.Path(first.bug_path).read_text(encoding="utf-8")

    second = _file_check(bugs_dir, "alpha", commit="def5678", version="v3.1.1")

    assert second.outcome == "duplicate"
    assert second.bug_id == first.bug_id
    assert second.bug_path is None
    assert len(list(bugs_dir.glob("BUG-*.md"))) == 1
    assert pathlib.Path(first.bug_path).read_text(encoding="utf-8") == before


def test_a_done_bug_for_the_same_check_does_not_suppress_a_new_filing(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"
    first = _file_check(bugs_dir, "alpha")
    _set_status(pathlib.Path(first.bug_path), "done")

    second = _file_check(bugs_dir, "alpha", commit="def5678")

    assert second.outcome == "filed"
    assert second.bug_id != first.bug_id
    assert len(list(bugs_dir.glob("BUG-*.md"))) == 2


def test_two_failed_checks_file_two_bugs_and_neither_suppresses_the_other(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"

    beta = _file_check(bugs_dir, "beta")
    alpha = _file_check(bugs_dir, "alpha")

    assert (alpha.outcome, beta.outcome) == ("filed", "filed")
    assert alpha.bug_id != beta.bug_id
    assert "## Deep-Verify Check\n`alpha`" in pathlib.Path(alpha.bug_path).read_text(encoding="utf-8")
    assert "## Deep-Verify Check\n`beta`" in pathlib.Path(beta.bug_path).read_text(encoding="utf-8")


@pytest.mark.parametrize("live, filed", [("alpha", "alpha-2"), ("alpha-2", "alpha"), ("alpha", "alpha-again")])
def test_check_names_differing_by_a_trailing_counter_or_refile_word_are_different_checks(
    tmp_path: pathlib.Path, live: str, filed: str
) -> None:
    bugs_dir = tmp_path / "bugs"
    _file_check(bugs_dir, live)

    assert _file_check(bugs_dir, filed).outcome == "filed"


def test_a_check_name_the_section_reader_would_unwrap_still_dedups(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"
    first = _file_check(bugs_dir, "__init__")

    second = _file_check(bugs_dir, "__init__")

    assert (first.outcome, second.outcome) == ("filed", "duplicate")
    assert second.bug_id == first.bug_id


def test_live_cold_build_pair_and_test_set_bugs_are_neither_cited_nor_modified(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"
    bugs_dir.mkdir()
    pair_bug = _write_bug(bugs_dir, "BUG-9401", pairs=("docker/claude-code",))
    tests_bug = bugs_dir / "BUG-9402-cold-test-image-smoke-failure.md"
    tests_bug.write_text(
        pair_bug.read_text(encoding="utf-8")
        .replace("BUG-9401-cold-build-claude-code-failure", "BUG-9402-cold-test-image-smoke-failure")
        .replace("## Deep-Verify Pairs\ndocker/claude-code", f"## Deep-Verify Tests\n{NON_BUILD_TEST_NODEID}"),
        encoding="utf-8",
    )
    before = {path: path.read_text(encoding="utf-8") for path in (pair_bug, tests_bug)}

    results = [
        _file_check(bugs_dir, "cold-build/docker/claude-code"),
        _file_check(bugs_dir, f"cold-test/{NON_BUILD_TEST_NODEID}"),
        _file_check(bugs_dir, "docker/claude-code"),
    ]

    assert [r.outcome for r in results] == ["filed", "filed", "filed"]
    assert not {r.bug_id for r in results} & {"BUG-9401", "BUG-9402"}
    assert {path: path.read_text(encoding="utf-8") for path in before} == before


def test_a_check_bug_does_not_suppress_a_cold_build_pair_filing(tmp_path: pathlib.Path) -> None:
    bugs_dir = tmp_path / "bugs"
    _file_check(bugs_dir, "cold-build/docker/claude-code")

    result = file_or_cite_bug(
        str(bugs_dir), project="demo", version="v3.1.0", commit="abc1234", output_text=_DOCKERFILE_FAILURE_OUTPUT
    )

    assert result.outcome == "filed"


def test_the_filed_check_bug_puts_hook_arguments_after_a_bare_double_dash(tmp_path: pathlib.Path) -> None:
    result = _file_check(tmp_path / "bugs", "alpha")

    content = pathlib.Path(result.bug_path).read_text(encoding="utf-8")
    command_lines = [line for line in content.splitlines() if "deep-verify.sh" in line and "hooks/" not in line]
    assert command_lines, "the report prints a reproduction command"
    for line in command_lines:
        assert not re.search(r"deep-verify\.sh(?:(?! -- ).)*--image", line), line
        assert "scripts/deep-verify.sh --project demo -- --image all 'two words'" in line


def test_a_check_with_no_hook_arguments_prints_the_command_without_a_double_dash(tmp_path: pathlib.Path) -> None:
    result = _file_check(tmp_path / "bugs", "alpha", hook_args=[])

    content = pathlib.Path(result.bug_path).read_text(encoding="utf-8")
    assert "`scripts/deep-verify.sh --project demo` against commit" in content


def test_check_cli_files_then_cites_and_prints_four_key_value_lines(tmp_path: pathlib.Path, capsys) -> None:
    bugs_dir = tmp_path / "bugs"
    argv = [
        "check",
        str(bugs_dir),
        "demo",
        "v3.1.0",
        "abc1234",
        "--check=alpha",
        "--reason=-1 is not a version",
        "--log-path=",
        f"--log-dir={_LOG_DIR}",
        f"--hook={_HOOK}",
        "--hook-source=cfg",
        "--hook-arg=--image",
        "--hook-arg=all",
    ]

    assert main(argv) == 0
    first = capsys.readouterr().out.splitlines()
    assert main(argv) == 0
    second = capsys.readouterr().out.splitlines()

    bug = next(bugs_dir.glob("BUG-*.md"))
    assert first == ["outcome=filed", f"bug_id={bug.name[:8]}", f"bug_path={bug}", "check=alpha"]
    assert second == ["outcome=duplicate", f"bug_id={bug.name[:8]}", "bug_path=", "check=alpha"]
    content = bug.read_text(encoding="utf-8")
    assert "-1 is not a version" in content
    assert "- Hook Source: cfg" in content
    assert "-- --image all" in content


def test_bash_adapter_files_a_check_into_the_project_bugs_folder(tmp_path: pathlib.Path) -> None:
    root = build_two_project_root(tmp_path)
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root)})
    script = (
        'source "$1"; shift; deep_verify_bug_filer_file_check "$@"'
    )
    args = [PROJECT_A, "v3.1.0", "abc1234", _HOOK, "in-repo", _LOG_DIR, "alpha", "boom", "", "one", "two words"]

    run = subprocess.run(
        ["bash", "-c", script, "adapter", str(_BUG_FILER_SH), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    assert run.returncode == 0, run.stderr
    fields = dict(line.split("=", 1) for line in run.stdout.splitlines())
    assert fields["outcome"] == "filed"
    assert fields["check"] == "alpha"
    bug = pathlib.Path(fields["bug_path"])
    assert bug.parent == root / "projects" / PROJECT_A / "bugs"
    assert fields["bug_id"] == bug.name[:8]
    content = bug.read_text(encoding="utf-8")
    assert "-- one 'two words'" in content
    assert "- Hook Source: in-repo" in content
