"""
test_halt_after_rc_gate.py
===========================
Direct unit coverage for pgai_agent_kanban.halt_after.rc_gate -- the
RC-close gate that decides whether a satisfied drain condition
(halt_after.drain.check_drain) may act (promote) right now, or must be
latched and deferred until the project's Active RC reads "none".

End-to-end behavioral coverage of the same invariant, driven through the
`python3 -m halt_after` CLI and through a real cm-release.sh ship, lives in
team/tests/integration/test_halt_after_rc_close_gate.py. This file covers
the module's own function-level contract: what rc_is_open reports, what
evaluate() returns for each combination of (drained, RC open, latch
present), and the exact latch-file behavior that makes "deferring a
satisfied drain must not lose it" hold.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pgai_agent_kanban.halt_after.rc_gate import RcGateOutcome, evaluate, rc_is_open


def _write_release_state(root: Path, active_rc: str = "none", last_released: str = "none") -> None:
    lines = ["# Release State\n\n", "## Active RC\n", f"{active_rc}\n"]
    if last_released and last_released != "none":
        lines.append(f"\n## Last Released\n{last_released}\n")
    (root / "release-state.md").write_text("".join(lines), encoding="utf-8")


def _project_root(tmp_path: Path, active_rc: str = "none") -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "tasks").mkdir()
    _write_release_state(root, active_rc=active_rc)
    return root


# ---------------------------------------------------------------------------
# rc_is_open
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "active_rc, expected",
    [
        ("none", False),
        ("None", False),  # case-insensitive
        ("  none  ", False),  # whitespace-tolerant
        ("v1.0.0", True),
        ("rc/v1.0.0", True),
    ],
)
def test_rc_is_open(tmp_path: Path, active_rc: str, expected: bool) -> None:
    root = _project_root(tmp_path, active_rc=active_rc)
    assert rc_is_open(root) is expected


def test_rc_is_open_treats_missing_release_state_as_closed(tmp_path: Path) -> None:
    """No release-state.md at all reads as RC-closed (conservative default)."""
    root = tmp_path / "project"
    root.mkdir()
    assert rc_is_open(root) is False


# ---------------------------------------------------------------------------
# evaluate() -- no latch present yet
# ---------------------------------------------------------------------------


def test_evaluate_not_drained_when_condition_unsatisfied(tmp_path: Path) -> None:
    """NOT_DRAINED when check_drain itself is False -- RC state is irrelevant."""
    root = _project_root(tmp_path, active_rc="v1.0.0")
    (root / "tasks" / "CODER-001").mkdir()
    (root / "tasks" / "CODER-001" / "status.md").write_text("## State\nWORKING\n\n## Role\nCODER\n", encoding="utf-8")
    result = evaluate(root, root, "coder")
    assert result.outcome is RcGateOutcome.NOT_DRAINED
    assert result.event == "coder"
    assert not (root / "HALT").exists()
    assert not (root / "HALT-AFTER.rc-gate").exists()


def test_evaluate_promotes_immediately_when_drained_and_rc_closed(tmp_path: Path) -> None:
    """PROMOTED, no latch needed, when the drain condition is satisfied and RC is already closed."""
    root = _project_root(tmp_path, active_rc="none")
    (root / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    result = evaluate(root, root, "coder")
    assert result.outcome is RcGateOutcome.PROMOTED
    assert result.event == "coder"
    assert (root / "HALT").exists()
    assert not (root / "HALT-AFTER").exists()
    assert not (root / "HALT-AFTER.rc-gate").exists()


def test_evaluate_defers_and_latches_when_drained_but_rc_open(tmp_path: Path) -> None:
    """DEFERRED + a latch file when the drain condition is satisfied but Active RC is open."""
    root = _project_root(tmp_path, active_rc="v2.0.0")
    (root / "HALT-AFTER").write_text("writer\n", encoding="utf-8")
    result = evaluate(root, root, "writer")
    assert result.outcome is RcGateOutcome.DEFERRED
    assert result.event == "writer"
    assert not (root / "HALT").exists()
    latch = root / "HALT-AFTER.rc-gate"
    assert latch.exists()
    assert latch.read_text(encoding="utf-8").strip() == "writer"


def test_evaluate_propagates_value_error_for_unsupported_token_when_no_latch(tmp_path: Path) -> None:
    root = _project_root(tmp_path, active_rc="none")
    with pytest.raises(ValueError, match="unsupported event token"):
        evaluate(root, root, "deploy")


# ---------------------------------------------------------------------------
# evaluate() -- a latch already exists from an earlier evaluation
# ---------------------------------------------------------------------------


def test_evaluate_stays_deferred_while_latched_and_rc_still_open(tmp_path: Path) -> None:
    """A latch present + RC still open -> DEFERRED again, without re-deriving check_drain."""
    root = _project_root(tmp_path, active_rc="v3.0.0")
    (root / "HALT-AFTER").write_text("tester\n", encoding="utf-8")
    (root / "HALT-AFTER.rc-gate").write_text("tester\n", encoding="utf-8")
    result = evaluate(root, root, "tester")
    assert result.outcome is RcGateOutcome.DEFERRED
    assert result.event == "tester"
    assert not (root / "HALT").exists()
    assert (root / "HALT-AFTER.rc-gate").exists(), "latch must survive an RC-still-open re-check"


def test_evaluate_promotes_the_latched_event_once_rc_closes_ignoring_current_token_arg(
    tmp_path: Path,
) -> None:
    """Once latched, the LATCHED token wins on promotion -- not whatever *event* is passed.

    This is the concrete proof that 'deferring a satisfied drain must not
    lose it, even if the condition would no longer evaluate true at that
    moment' holds: the caller passes a token that would raise if
    re-derived (an unsupported token), and evaluate() still promotes using
    the latched value without ever calling check_drain again.
    """
    root = _project_root(tmp_path, active_rc="v3.0.0")
    (root / "HALT-AFTER").write_text("cm\n", encoding="utf-8")
    (root / "HALT-AFTER.rc-gate").write_text("cm\n", encoding="utf-8")

    # RC closes.
    _write_release_state(root, active_rc="none")

    # Pass a bogus/unsupported token — proves the latch is authoritative,
    # not a re-derivation of the current HALT-AFTER file's own token.
    result = evaluate(root, root, "not-a-real-token")
    assert result.outcome is RcGateOutcome.PROMOTED
    assert result.event == "cm", "the LATCHED token must be the one that promotes"
    assert (root / "HALT").exists()
    assert not (root / "HALT-AFTER.rc-gate").exists()

    release_state_text = (root / "release-state.md").read_text(encoding="utf-8")
    assert "Trigger: HALT-AFTER cm auto-promotion" in release_state_text


def test_evaluate_latch_survives_a_later_unsatisfied_condition(tmp_path: Path) -> None:
    """A latch written while 'coder' was drained is not undone by a later WORKING coder task."""
    root = _project_root(tmp_path, active_rc="v1.5.0")
    (root / "HALT-AFTER").write_text("coder\n", encoding="utf-8")

    # First evaluation: no CODER tasks at all — drained, RC open — defers + latches.
    result_1 = evaluate(root, root, "coder")
    assert result_1.outcome is RcGateOutcome.DEFERRED

    # A new CODER task starts WORKING before the RC closes. If evaluate()
    # re-derived the condition on this call, it would find check_drain
    # False and (incorrectly) report NOT_DRAINED, silently dropping the
    # promotion that was already earned.
    (root / "tasks" / "CODER-999").mkdir()
    (root / "tasks" / "CODER-999" / "status.md").write_text("## State\nWORKING\n\n## Role\nCODER\n", encoding="utf-8")
    result_2 = evaluate(root, root, "coder")
    assert result_2.outcome is RcGateOutcome.DEFERRED, "the latch, not a fresh check_drain, must decide"

    # RC closes while the new task is still WORKING.
    _write_release_state(root, active_rc="none")
    result_3 = evaluate(root, root, "coder")
    assert result_3.outcome is RcGateOutcome.PROMOTED
    assert (root / "HALT").exists()


# ---------------------------------------------------------------------------
# A latch is honoured only while the sentinel still names its token
# ---------------------------------------------------------------------------


def _working_task(root: Path, role: str) -> None:
    task = root / "tasks" / f"{role}-777"
    task.mkdir(parents=True)
    (task / "status.md").write_text(f"## State\nWORKING\n\n## Role\n{role}\n", encoding="utf-8")


def test_latch_from_an_earlier_arm_does_not_promote_after_a_hand_re_arm(tmp_path: Path) -> None:
    """Latched 'coder', then HALT-AFTER re-armed with another token by hand: the
    RC closing does not promote on 'coder', and the stale latch is removed."""
    root = _project_root(tmp_path, active_rc="v1.5.0")
    (root / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    assert evaluate(root, root, "coder").outcome is RcGateOutcome.DEFERRED
    assert (root / "HALT-AFTER.rc-gate").exists()

    (root / "HALT-AFTER").write_text("writer\n", encoding="utf-8")
    _working_task(root, "WRITER")  # the new token's drain is not satisfied
    _write_release_state(root, active_rc="none")

    result = evaluate(root, root, "writer")

    assert result.outcome is RcGateOutcome.NOT_DRAINED
    assert result.event == "writer"
    assert not (root / "HALT").exists(), "the stale 'coder' latch must not promote"
    assert not (root / "HALT-AFTER.rc-gate").exists()
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "writer\n"


def test_re_arm_through_the_operator_verb_clears_the_latch(tmp_path: Path) -> None:
    from pgai_agent_kanban.ops.context import OpsContext
    from pgai_agent_kanban.ops.write import halt_after

    kanban_root = tmp_path / "kanban"
    root = kanban_root / "projects" / "demo"
    (root / "tasks").mkdir(parents=True)
    _write_release_state(root, active_rc="v1.5.0")
    ctx = OpsContext(kanban_root=kanban_root)

    halt_after(ctx, "demo", "coder")
    assert evaluate(root, root, "coder").outcome is RcGateOutcome.DEFERRED
    assert (root / "HALT-AFTER.rc-gate").exists()

    halt_after(ctx, "demo", "coder")  # same token: the latch still belongs to this arm
    assert (root / "HALT-AFTER.rc-gate").exists()

    halt_after(ctx, "demo", "rc:v9.9.9")
    assert not (root / "HALT-AFTER.rc-gate").exists()
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "rc:v9.9.9\n"

    # A latch whose sentinel was removed by hand does not carry over to a
    # later arm through the verb, even of the token it was latched for.
    halt_after(ctx, "demo", "coder")
    assert evaluate(root, root, "coder").outcome is RcGateOutcome.DEFERRED
    (root / "HALT-AFTER").unlink()
    halt_after(ctx, "demo", "coder")
    assert not (root / "HALT-AFTER.rc-gate").exists()
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "coder\n"


def _run_cli(root: Path):
    import subprocess
    import sys

    return subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.halt_after", str(root)],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[2],
        timeout=60,
    )


def test_cli_removes_a_latch_whose_sentinel_was_removed(tmp_path: Path) -> None:
    root = _project_root(tmp_path, active_rc="none")
    (root / "HALT-AFTER.rc-gate").write_text("coder\n", encoding="utf-8")

    result = _run_cli(root)

    assert result.returncode == 3, result.stderr
    assert not (root / "HALT-AFTER.rc-gate").exists(), result.stderr
    assert not (root / "HALT").exists()

    # A later arm does not inherit the removed latch: 'rc' with an open RC defers on its own terms.
    _write_release_state(root, active_rc="v2.0.0")
    (root / "HALT-AFTER").write_text("tester\n", encoding="utf-8")
    _working_task(root, "TESTER")
    assert _run_cli(root).returncode == 1
    assert not (root / "HALT").exists()


def test_cli_removes_a_latch_beside_an_invalid_sentinel(tmp_path: Path) -> None:
    root = _project_root(tmp_path, active_rc="none")
    (root / "HALT-AFTER").write_text("deploy\n", encoding="utf-8")
    (root / "HALT-AFTER.rc-gate").write_text("coder\n", encoding="utf-8")

    result = _run_cli(root)

    assert result.returncode == 2, result.stderr
    assert not (root / "HALT-AFTER.rc-gate").exists()
    assert not (root / "HALT").exists()


def test_latch_with_unchanged_sentinel_promotes_when_the_rc_closes(tmp_path: Path) -> None:
    root = _project_root(tmp_path, active_rc="v1.5.0")
    (root / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    assert _run_cli(root).returncode == 5
    assert (root / "HALT-AFTER.rc-gate").exists()

    _working_task(root, "CODER")  # the drain flips back; the latch still decides
    _write_release_state(root, active_rc="none")
    result = _run_cli(root)

    assert result.returncode == 0, result.stderr
    assert (root / "HALT").exists()
    assert not (root / "HALT-AFTER.rc-gate").exists()


def test_cli_keeps_halt_after_when_a_halt_is_already_in_place(tmp_path: Path) -> None:
    root = _project_root(tmp_path, active_rc="none")
    (root / "HALT-AFTER").write_text("pm\n", encoding="utf-8")
    (root / "HALT").write_text(_CM_HALT_BODY, encoding="utf-8")

    result = _run_cli(root)

    assert result.returncode == 6, result.stderr
    assert "HALT-AFTER kept" in result.stderr
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "pm\n"
    assert (root / "HALT").read_text(encoding="utf-8") == _CM_HALT_BODY


# ---------------------------------------------------------------------------
# A HALT already in place keeps HALT-AFTER for after it is cleared
# ---------------------------------------------------------------------------

_CM_HALT_BODY = (
    "# HALT created by CM at 2026-11-14T00:00:00+00:00: squash conflict\n"
    "# halt-writer: cm-release\n"
    "# halt-reason: squash conflict\n"
)


def test_existing_halt_keeps_halt_after_until_it_is_cleared(tmp_path: Path) -> None:
    root = _project_root(tmp_path, active_rc="none")
    (root / "HALT-AFTER").write_text("pm\n", encoding="utf-8")
    (root / "HALT").write_text(_CM_HALT_BODY, encoding="utf-8")

    result = evaluate(root, root, "pm")

    assert result.outcome is RcGateOutcome.HALT_PRESENT
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "pm\n"
    assert (root / "HALT").read_text(encoding="utf-8") == _CM_HALT_BODY
    assert "## HALT Event" not in (root / "release-state.md").read_text(encoding="utf-8")

    (root / "HALT").unlink()
    result = evaluate(root, root, "pm")

    assert result.outcome is RcGateOutcome.PROMOTED
    assert not (root / "HALT-AFTER").exists()
    assert (root / "HALT").read_text(encoding="utf-8").startswith("# HALT created by HALT-AFTER promotion at ")
    assert (root / "release-state.md").read_text(encoding="utf-8").count("## HALT Event") == 1


def test_latched_drain_keeps_its_latch_while_a_halt_is_in_place(tmp_path: Path) -> None:
    root = _project_root(tmp_path, active_rc="none")
    (root / "HALT-AFTER").write_text("cm\n", encoding="utf-8")
    (root / "HALT-AFTER.rc-gate").write_text("cm\n", encoding="utf-8")
    (root / "HALT").write_text(_CM_HALT_BODY, encoding="utf-8")

    assert evaluate(root, root, "cm").outcome is RcGateOutcome.HALT_PRESENT
    assert (root / "HALT-AFTER.rc-gate").exists()
    assert (root / "HALT-AFTER").exists()

    (root / "HALT").unlink()
    _working_task(root, "CM")  # the latch decides, not the re-derived drain
    assert evaluate(root, root, "cm").outcome is RcGateOutcome.PROMOTED
    assert not (root / "HALT-AFTER.rc-gate").exists()


def test_concurrent_evaluations_of_one_satisfied_drain_promote_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Both evaluations see the drain satisfied at the same moment (check_drain
    held on a two-party barrier); one promotes, the other finds its HALT."""
    import threading

    from pgai_agent_kanban.halt_after import rc_gate

    root = _project_root(tmp_path, active_rc="none")
    (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
    barrier = threading.Barrier(2, timeout=30)

    def _drained_together(event, project_root, release_state_root=None):
        barrier.wait()
        return True

    monkeypatch.setattr(rc_gate, "check_drain", _drained_together)
    outcomes: list[RcGateOutcome] = []
    errors: list[BaseException] = []

    def _evaluate() -> None:
        try:
            outcomes.append(evaluate(root, root, "rc").outcome)
        except BaseException as exc:  # surfaced by the assertion below
            errors.append(exc)

    caplog.set_level("INFO")
    threads = [threading.Thread(target=_evaluate) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not errors, errors
    assert sorted(o.value for o in outcomes) == ["halt-present", "promoted"]
    assert (root / "release-state.md").read_text(encoding="utf-8").count("## HALT Event") == 1
    assert "HALT-AFTER not found" not in caplog.text
    assert not (root / "HALT-AFTER").exists()


# ---------------------------------------------------------------------------
# A root sentinel is judged on every enabled project
# ---------------------------------------------------------------------------


def _fleet(tmp_path: Path, projects: dict[str, str], disabled: tuple[str, ...] = ()) -> Path:
    """A kanban root registering *projects* (name -> Active RC), each with tasks/."""
    root = tmp_path / "kanban"
    cfg = []
    for index, (name, active_rc) in enumerate(projects.items(), start=1):
        project = root / "projects" / name
        (project / "tasks").mkdir(parents=True)
        _write_release_state(project, active_rc=active_rc, last_released="v3.0.0" if name == "alpha" else "none")
        cfg.append(f"[project:{name}]\npriority={index}\n" + ("enabled=false\n" if name in disabled else ""))
    (root / "projects.cfg").write_text("\n".join(cfg), encoding="utf-8")
    return root


def test_root_rc_sentinel_waits_for_every_project_rc_to_close(tmp_path: Path) -> None:
    root = _fleet(tmp_path, {"alpha": "none", "beta": "v0.9.0"})
    alpha, beta = root / "projects" / "alpha", root / "projects" / "beta"
    (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")

    result = evaluate(root, alpha, "rc")

    assert result.outcome is RcGateOutcome.NOT_DRAINED
    assert not (root / "HALT").exists()
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "rc\n", "a root sentinel captures no version"
    assert evaluate(root, beta, "rc").outcome is RcGateOutcome.NOT_DRAINED
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "rc\n"

    _write_release_state(beta, active_rc="none")
    result = evaluate(root, alpha, "rc")

    assert result.outcome is RcGateOutcome.PROMOTED
    assert (root / "HALT").is_file()
    assert not (root / "HALT-AFTER").exists()
    assert not (alpha / "HALT").exists() and not (beta / "HALT").exists()


def test_root_version_pinned_sentinel_waits_for_every_project_to_reach_the_version(tmp_path: Path) -> None:
    """A root rc:v0.9.0 is judged per project: alpha's v3.0.0 satisfies it, and
    beta satisfies it only once its RC has closed with v0.9.0 released."""
    root = _fleet(tmp_path, {"alpha": "none", "beta": "v0.9.0"})
    (root / "HALT-AFTER").write_text("rc:v0.9.0\n", encoding="utf-8")

    assert evaluate(root, root / "projects" / "alpha", "rc:v0.9.0").outcome is RcGateOutcome.NOT_DRAINED
    assert not (root / "HALT").exists()

    _write_release_state(root / "projects" / "beta", active_rc="none")
    assert evaluate(root, root / "projects" / "alpha", "rc:v0.9.0").outcome is RcGateOutcome.NOT_DRAINED
    assert not (root / "HALT").exists()

    _write_release_state(root / "projects" / "beta", active_rc="none", last_released="v0.9.0")
    assert evaluate(root, root / "projects" / "alpha", "rc:v0.9.0").outcome is RcGateOutcome.PROMOTED


def test_root_role_sentinel_waits_for_that_role_in_every_project(tmp_path: Path) -> None:
    root = _fleet(tmp_path, {"alpha": "none", "beta": "none"})
    alpha, beta = root / "projects" / "alpha", root / "projects" / "beta"
    (root / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    _working_task(beta, "CODER")

    assert evaluate(root, alpha, "coder").outcome is RcGateOutcome.NOT_DRAINED
    assert not (root / "HALT").exists()

    (beta / "tasks" / "CODER-777" / "status.md").write_text("## State\nDONE\n\n## Role\nCODER\n", encoding="utf-8")
    assert evaluate(root, alpha, "coder").outcome is RcGateOutcome.PROMOTED
    halt = (root / "HALT").read_text(encoding="utf-8")

    # Promoted once: a later evaluation finds that HALT and changes nothing.
    assert evaluate(root, beta, "coder").outcome is RcGateOutcome.HALT_PRESENT
    assert (root / "HALT").read_text(encoding="utf-8") == halt


def test_root_role_drain_with_an_rc_open_anywhere_is_latched_at_the_root(tmp_path: Path) -> None:
    root = _fleet(tmp_path, {"alpha": "none", "beta": "v0.9.0"})
    (root / "HALT-AFTER").write_text("writer\n", encoding="utf-8")

    assert evaluate(root, root / "projects" / "alpha", "writer").outcome is RcGateOutcome.DEFERRED
    assert (root / "HALT-AFTER.rc-gate").read_text(encoding="utf-8") == "writer\n"

    _write_release_state(root / "projects" / "beta", active_rc="none")
    assert evaluate(root, root / "projects" / "alpha", "writer").outcome is RcGateOutcome.PROMOTED
    assert (root / "HALT").is_file()


def test_root_sentinel_ignores_a_disabled_project(tmp_path: Path) -> None:
    root = _fleet(tmp_path, {"alpha": "none", "gamma": "v0.2.0"}, disabled=("gamma",))
    (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")

    assert evaluate(root, root / "projects" / "alpha", "rc").outcome is RcGateOutcome.PROMOTED


def test_root_sentinel_is_not_judged_when_projects_cfg_is_unreadable(tmp_path: Path) -> None:
    root = _fleet(tmp_path, {"alpha": "none"})
    (root / "projects.cfg").write_text("text before any section\n[project:alpha]\n", encoding="utf-8")
    (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")

    assert evaluate(root, root / "projects" / "alpha", "rc").outcome is RcGateOutcome.NOT_DRAINED
    assert not (root / "HALT").exists()
