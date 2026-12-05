"""
test_deep_verify_ledger.py
============================
Unit tests for pgai_agent_kanban.deep_verify.ledger — the append-only
per-project deep-verify record: the library that writes and reads the
per-project deep-verify record, meant to be the one reader every other
consumer calls rather than re-deriving the record's shape.

Coverage:
  - latest_record() on a project with no ledger file at all returns None
    ("never run"), distinguishable from a green run without parsing prose.
  - append_record() creates the ledger with its standard header plus one
    record; a second append preserves the first record byte-for-byte and
    adds the new one (never interleaved, never overwritten).
  - latest_record() returns the MOST RECENT record after multiple appends.
  - Each of the three verdict classes round-trips through append/parse
    exactly, and a built record and a could-not-attempt record are
    distinguishable by verdict field value alone.
  - append_record() refuses an out-of-vocabulary verdict and writes
    nothing (the ledger file is untouched, or not created).
  - latest_record() raises LedgerError when the ledger file has
    non-whitespace content that does not parse into any record at all
    (malformed, distinct from "never run").
  - latest_record() raises LedgerError when the most recent record is
    missing its Verdict field or carries an out-of-vocabulary value (a
    hand-edited or corrupted ledger).
  - A record names the images its run covered (an ``- Images:`` line,
    read back as ``images``); a record without them writes no such line.
  - ledger_path_for_project() returns the documented path convention.
  - A hook-run record (verdict, hook path and source, hook arguments with
    spaces, failed check names, partial reasons, notes) reads back whole
    through latest_record() and parse_records(), and through the CLI's
    append-hook-run and latest-fields; a ledger holding an old built record
    then a new passed record parses both; latest_record() accepts either
    vocabulary and refuses a verdict in neither; a hook run refuses a
    cold-build verdict.

All tests use tmp_path; no live filesystem paths. Function names describe
behaviour under test, never bug/task IDs (roles/TESTER.md "Test Authoring
Guidelines", Anti-pattern 6).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pgai_agent_kanban.deep_verify.hook_result import classify_hook_run
from pgai_agent_kanban.deep_verify.ledger import (
    VALID_VERDICTS,
    DeepVerifyRecord,
    LedgerError,
    append_record,
    format_record,
    latest_record,
    latest_record_fields,
    ledger_path_for_project,
    parse_hook_args,
    parse_records,
)


def _make_record(**overrides) -> DeepVerifyRecord:
    defaults = dict(
        timestamp="2026-09-03T09:15:22+00:00",
        project="pgai-agent-kanban",
        version="v2.9.12",
        commit="e240ee1",
        verdict="built",
        detail="docker/claude-code: built; podman/claude-code: built",
    )
    defaults.update(overrides)
    return DeepVerifyRecord(**defaults)


# ---------------------------------------------------------------------------
# Never-run vs ran-and-was-green
# ---------------------------------------------------------------------------


def test_latest_record_on_missing_ledger_is_none(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    assert latest_record(ledger_path) is None


def test_latest_record_on_empty_ledger_file_is_none(tmp_path: Path) -> None:
    ledger_path = tmp_path / "deep-verify-ledger.md"
    ledger_path.write_text("", encoding="utf-8")
    assert latest_record(str(ledger_path)) is None


def test_never_run_and_ran_green_are_distinguishable_without_parsing_prose(
    tmp_path: Path,
) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    assert latest_record(ledger_path) is None

    append_record(ledger_path, _make_record(verdict="built"))
    record = latest_record(ledger_path)
    assert record is not None
    assert record["verdict"] == "built"


# ---------------------------------------------------------------------------
# append_record — creation, append-only, ordering
# ---------------------------------------------------------------------------


def test_append_record_creates_ledger_with_header_and_one_record(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _make_record())

    text = Path(ledger_path).read_text(encoding="utf-8")
    assert "Append-only" in text
    assert text.count("## Deep-Verify Run:") == 1


def test_second_append_preserves_first_record_and_adds_second(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _make_record(commit="aaa1111", verdict="built"))
    append_record(
        ledger_path,
        _make_record(
            timestamp="2026-09-04T09:15:22+00:00",
            commit="bbb2222",
            verdict="failed-to-build",
            detail="docker/claude-code: failed at step: RUN npm ci",
        ),
    )

    records = parse_records(ledger_path)
    assert len(records) == 2
    assert records[0]["commit"] == "aaa1111"
    assert records[0]["verdict"] == "built"
    assert records[1]["commit"] == "bbb2222"
    assert records[1]["verdict"] == "failed-to-build"


def test_latest_record_returns_most_recent_after_multiple_appends(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _make_record(commit="aaa1111", verdict="built"))
    append_record(
        ledger_path,
        _make_record(
            timestamp="2026-09-04T09:15:22+00:00",
            commit="bbb2222",
            verdict="could-not-attempt",
            detail="podman engine not found",
        ),
    )

    latest = latest_record(ledger_path)
    assert latest is not None
    assert latest["commit"] == "bbb2222"
    assert latest["verdict"] == "could-not-attempt"


# ---------------------------------------------------------------------------
# All three verdict classes round-trip and are distinguishable
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("verdict", ["built", "failed-to-build", "could-not-attempt"])
def test_each_verdict_class_round_trips_through_append_and_parse(tmp_path: Path, verdict: str) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _make_record(verdict=verdict, detail=f"detail for {verdict}"))
    record = latest_record(ledger_path)
    assert record is not None
    assert record["verdict"] == verdict
    assert record["detail"] == f"detail for {verdict}"


def test_built_and_could_not_attempt_records_distinguishable_by_field_alone(
    tmp_path: Path,
) -> None:
    built_ledger = str(tmp_path / "built.md")
    skipped_ledger = str(tmp_path / "skipped.md")
    append_record(built_ledger, _make_record(verdict="built"))
    append_record(
        skipped_ledger,
        _make_record(verdict="could-not-attempt", detail="docker engine not found"),
    )

    built_record = latest_record(built_ledger)
    skipped_record = latest_record(skipped_ledger)
    assert built_record["verdict"] != skipped_record["verdict"]
    assert built_record["verdict"] == "built"
    assert skipped_record["verdict"] == "could-not-attempt"


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_append_record_refuses_out_of_vocabulary_verdict(tmp_path: Path) -> None:
    ledger_path = tmp_path / "deep-verify-ledger.md"
    with pytest.raises(LedgerError):
        append_record(str(ledger_path), _make_record(verdict="green"))
    assert not ledger_path.exists()


def test_latest_record_raises_on_non_whitespace_unparseable_content(tmp_path: Path) -> None:
    ledger_path = tmp_path / "deep-verify-ledger.md"
    ledger_path.write_text("this is not a deep-verify ledger at all\n", encoding="utf-8")
    with pytest.raises(LedgerError):
        latest_record(str(ledger_path))


def test_latest_record_raises_when_most_recent_record_missing_verdict(tmp_path: Path) -> None:
    ledger_path = tmp_path / "deep-verify-ledger.md"
    ledger_path.write_text(
        "# Deep-Verify Ledger — demo\n\n"
        "## Deep-Verify Run: 2026-09-03T09:15:22+00:00 — demo — v2.9.12\n"
        "- Commit: e240ee1\n"
        "- Detail: no verdict line at all\n",
        encoding="utf-8",
    )
    with pytest.raises(LedgerError):
        latest_record(str(ledger_path))


def test_latest_record_raises_when_most_recent_record_has_unknown_verdict(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "deep-verify-ledger.md"
    ledger_path.write_text(
        "# Deep-Verify Ledger — demo\n\n"
        "## Deep-Verify Run: 2026-09-03T09:15:22+00:00 — demo — v2.9.12\n"
        "- Commit: e240ee1\n"
        "- Verdict: green\n"
        "- Detail: hand-edited\n",
        encoding="utf-8",
    )
    with pytest.raises(LedgerError):
        latest_record(str(ledger_path))


def test_older_malformed_record_does_not_block_a_well_formed_latest_record(
    tmp_path: Path,
) -> None:
    """Only the MOST RECENT record's shape gates latest_record() -- an
    older record hand-edited into a bad state does not poison every read
    forever once a fresh, well-formed run has landed on top of it."""
    ledger_path = tmp_path / "deep-verify-ledger.md"
    ledger_path.write_text(
        "# Deep-Verify Ledger — demo\n\n"
        "## Deep-Verify Run: 2026-09-03T09:15:22+00:00 — demo — v2.9.12\n"
        "- Commit: e240ee1\n"
        "- Verdict: green\n"
        "- Detail: hand-edited\n\n"
        "## Deep-Verify Run: 2026-09-04T09:15:22+00:00 — demo — v2.9.12\n"
        "- Commit: f351ff2\n"
        "- Verdict: built\n"
        "- Detail: docker/claude-code: built\n",
        encoding="utf-8",
    )
    record = latest_record(str(ledger_path))
    assert record is not None
    assert record["verdict"] == "built"
    assert record["commit"] == "f351ff2"


# ---------------------------------------------------------------------------
# The images a run covered
# ---------------------------------------------------------------------------


def test_record_names_the_images_the_run_covered(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _make_record(images="debian,claude-abliterated"))
    text = Path(ledger_path).read_text(encoding="utf-8")
    assert "- Images: debian,claude-abliterated\n" in text
    record = latest_record(ledger_path)
    assert record is not None
    assert record["images"] == "debian,claude-abliterated"
    assert record["detail"] == "docker/claude-code: built; podman/claude-code: built"


def test_record_without_images_writes_no_images_line_and_reads_none(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _make_record())
    assert "- Images:" not in Path(ledger_path).read_text(encoding="utf-8")
    record = latest_record(ledger_path)
    assert record is not None
    assert record["images"] is None


def test_cli_append_images_flag_reaches_latest_fields(tmp_path: Path, monkeypatch, capsys) -> None:
    import sys

    from pgai_agent_kanban.deep_verify import ledger as ledger_module

    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    argv = ["ledger.py", "append", ledger_path, "p", "v1.0.0", "abc", "built", "ok", "--images", "rocky9"]
    monkeypatch.setattr(sys, "argv", argv)
    assert ledger_module.main() == 0
    monkeypatch.setattr(sys, "argv", ["ledger.py", "latest-fields", ledger_path])
    capsys.readouterr()
    assert ledger_module.main() == 0
    assert "images=rocky9\n" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Path convention
# ---------------------------------------------------------------------------


def test_ledger_path_for_project_matches_documented_convention(tmp_path: Path) -> None:
    path = ledger_path_for_project(str(tmp_path), "pgai-agent-kanban")
    assert path == str(tmp_path / "projects" / "pgai-agent-kanban" / "deep-verify-ledger.md")


# ---------------------------------------------------------------------------
# Hook-run records
# ---------------------------------------------------------------------------


def _hook_record(**overrides) -> DeepVerifyRecord:
    defaults = dict(
        timestamp="2026-12-03T09:15:22+00:00",
        project="demo",
        version="v3.1.0",
        commit="f00dcafe",
        verdict="failed",
        hook="/kanban/projects/demo/hooks/deep-verify.sh",
        hook_source="kanban-side",
        hook_args=["one", "two words"],
        failed_checks=["alpha", "beta"],
        partial_reasons=["container tier not authorized"],
        notes=["docker/debian: built", "podman/debian: failed at step: RUN npm ci"],
    )
    defaults.update(overrides)
    return DeepVerifyRecord(**defaults)


def test_vocabulary_holds_the_hook_and_the_cold_build_verdicts() -> None:
    assert set(VALID_VERDICTS) == {
        "passed",
        "failed",
        "partial",
        "timed-out",
        "built",
        "failed-to-build",
        "could-not-attempt",
    }


def test_hook_run_record_reads_back_whole_through_latest_and_parse(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _hook_record())

    expected = {
        "timestamp": "2026-12-03T09:15:22+00:00",
        "project": "demo",
        "version": "v3.1.0",
        "commit": "f00dcafe",
        "verdict": "failed",
        "detail": None,
        "images": None,
        "hook": "/kanban/projects/demo/hooks/deep-verify.sh",
        "hook_source": "kanban-side",
        "hook_args": ["one", "two words"],
        "failed_checks": ["alpha", "beta"],
        "partial_reasons": ["container tier not authorized"],
        "notes": ["docker/debian: built", "podman/debian: failed at step: RUN npm ci"],
    }
    assert latest_record(ledger_path) == expected
    assert parse_records(ledger_path) == [expected]
    assert "- Detail:" not in Path(ledger_path).read_text(encoding="utf-8")


@pytest.mark.parametrize("verdict", ["passed", "failed", "partial", "timed-out"])
def test_each_hook_verdict_round_trips(tmp_path: Path, verdict: str) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _hook_record(verdict=verdict, hook_args=[], failed_checks=[], notes=[]))
    record = latest_record(ledger_path)
    assert record["verdict"] == verdict
    assert record["hook_args"] == []
    assert record["failed_checks"] == []


@pytest.mark.parametrize(
    "hook_args",
    [
        ["one", "two words"],
        ["--image", "all", "--operator-approved"],
        ['quote "inside"', "it's", "tab\there", "line\nbreak", ""],
    ],
)
def test_hook_arguments_survive_the_round_trip_whole(tmp_path: Path, hook_args: list) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _hook_record(hook_args=hook_args))
    assert latest_record(ledger_path)["hook_args"] == hook_args


@pytest.mark.parametrize(
    "value,expected",
    [
        ('["one", "two words"]', ["one", "two words"]),
        ("[]", []),
        ("", []),
        ("one 'two words'", ["one", "two words"]),
        ("unbalanced 'quote", ["unbalanced 'quote"]),
    ],
)
def test_hand_edited_hook_arguments_still_read(value: str, expected: list) -> None:
    assert parse_hook_args(value) == expected


def test_old_built_record_then_new_passed_record_both_parse(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _make_record(verdict="built", images="debian"))
    append_record(ledger_path, _hook_record(verdict="passed", failed_checks=[], partial_reasons=[]))

    old, new = parse_records(ledger_path)
    assert old["verdict"] == "built"
    assert old["images"] == "debian"
    assert old["detail"] == "docker/claude-code: built; podman/claude-code: built"
    assert old["hook"] is None
    assert old["hook_args"] == []
    assert new["verdict"] == "passed"
    assert new["hook_source"] == "kanban-side"
    assert latest_record(ledger_path)["verdict"] == "passed"


def test_old_record_renders_exactly_as_the_cold_build_shape(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    record = _make_record(verdict="could-not-attempt", detail="podman engine not found", images="rocky9")
    append_record(ledger_path, record)
    (parsed,) = parse_records(ledger_path)
    assert format_record(DeepVerifyRecord.from_dict(parsed)) == (
        "## Deep-Verify Run: 2026-09-03T09:15:22+00:00 — pgai-agent-kanban — v2.9.12\n"
        "- Commit: e240ee1\n"
        "- Verdict: could-not-attempt\n"
        "- Images: rocky9\n"
        "- Detail: podman engine not found"
    )


def test_parsed_hook_record_renders_back_to_the_text_written(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    record = _hook_record()
    append_record(ledger_path, record)
    (parsed,) = parse_records(ledger_path)
    assert format_record(DeepVerifyRecord.from_dict(parsed)) == format_record(record)


@pytest.mark.parametrize("verdict", ["built", "passed"])
def test_latest_record_accepts_either_vocabulary(tmp_path: Path, verdict: str) -> None:
    ledger_path = tmp_path / "deep-verify-ledger.md"
    ledger_path.write_text(
        "# Deep-Verify Ledger — demo\n\n"
        "## Deep-Verify Run: 2026-12-03T09:15:22+00:00 — demo — v3.1.0\n"
        "- Commit: e240ee1\n"
        f"- Verdict: {verdict}\n",
        encoding="utf-8",
    )
    assert latest_record(str(ledger_path))["verdict"] == verdict


def test_latest_record_refuses_a_verdict_in_neither_vocabulary_after_a_good_hook_record(tmp_path: Path) -> None:
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _hook_record(verdict="passed"))
    with open(ledger_path, "a", encoding="utf-8") as handle:
        handle.write("\n## Deep-Verify Run: 2026-12-04T09:15:22+00:00 — demo — v3.1.0\n- Commit: x\n- Verdict: green\n")
    with pytest.raises(LedgerError):
        latest_record(ledger_path)


def test_hook_run_with_a_cold_build_verdict_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    ledger_path = tmp_path / "deep-verify-ledger.md"
    with pytest.raises(LedgerError):
        append_record(str(ledger_path), _hook_record(verdict="built"))
    assert not ledger_path.exists()


def test_record_from_a_classified_hook_run_carries_its_checks_partials_and_notes(tmp_path: Path) -> None:
    result = classify_hook_run(
        exit_code=1,
        timed_out=False,
        output="DEEP-VERIFY-FAIL alpha :: boom :: /l.log\nDEEP-VERIFY-PARTIAL p\nDEEP-VERIFY-NOTE n\n",
    )
    record = DeepVerifyRecord.from_hook_result(
        result,
        timestamp="2026-12-03T09:15:22+00:00",
        project="demo",
        version="v3.1.0",
        commit="abc",
        hook="/h.sh",
        hook_source="cfg",
        hook_args=["x"],
    )
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, record)
    latest = latest_record(ledger_path)
    assert latest["verdict"] == "failed"
    assert latest["failed_checks"] == ["alpha"]
    assert latest["partial_reasons"] == ["p"]
    assert latest["notes"] == ["n"]


def test_latest_fields_prints_hook_fields_with_lists_as_json(tmp_path: Path) -> None:
    import json

    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    append_record(ledger_path, _hook_record())
    lines = latest_record_fields(ledger_path)
    fields = dict(line.split("=", 1) for line in lines)
    assert fields["found"] == "true"
    assert fields["verdict"] == "failed"
    assert fields["hook_source"] == "kanban-side"
    assert json.loads(fields["hook_args"]) == ["one", "two words"]
    assert json.loads(fields["failed_checks"]) == ["alpha", "beta"]
    assert fields["images"] == ""


def test_cli_append_hook_run_reads_the_result_json_and_keeps_dash_arguments(tmp_path: Path, capsys) -> None:
    import json

    from pgai_agent_kanban.deep_verify import ledger as ledger_module

    result_path = tmp_path / "result.json"
    result_path.write_text(
        json.dumps(
            {
                "verdict": "partial",
                "failed_checks": [],
                "partial_reasons": ["no image selected"],
                "notes": ["nothing ran"],
            }
        ),
        encoding="utf-8",
    )
    ledger_path = str(tmp_path / "deep-verify-ledger.md")
    argv = [
        "append-hook-run",
        ledger_path,
        "demo",
        "v3.1.0",
        "abc1234",
        "--hook",
        "/h.sh",
        "--hook-source",
        "in-repo",
        "--result",
        str(result_path),
        "--hook-arg=--image",
        "--hook-arg=two words",
    ]
    assert ledger_module.main(argv) == 0
    record = latest_record(ledger_path)
    assert record["verdict"] == "partial"
    assert record["hook_args"] == ["--image", "two words"]
    assert record["partial_reasons"] == ["no image selected"]
    assert record["notes"] == ["nothing ran"]


def test_cli_append_hook_run_refuses_an_unreadable_or_out_of_vocabulary_result(tmp_path: Path, capsys) -> None:
    from pgai_agent_kanban.deep_verify import ledger as ledger_module

    ledger_path = tmp_path / "deep-verify-ledger.md"
    base = ["append-hook-run", str(ledger_path), "demo", "v3.1.0", "abc", "--hook", "/h.sh", "--hook-source", "cfg"]
    assert ledger_module.main([*base, "--result", str(tmp_path / "missing.json")]) == 1
    assert "could not read the hook result" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text('{"verdict": "built"}', encoding="utf-8")
    assert ledger_module.main([*base, "--result", str(bad)]) == 1
    assert not ledger_path.exists()
