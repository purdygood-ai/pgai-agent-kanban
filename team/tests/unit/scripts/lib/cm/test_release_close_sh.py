"""Tests of scripts/lib/cm/release_close.sh: what the steps after the release tag write, and what cannot stop them."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.release_lane import ReleaseLane
from tests.fixtures.release_lane import lane as lane  # the fixture
from tests.unit.shell_harness import BashResult

VERSION = "v1.1.0"
TAG = f"ai_{VERSION}"

# Runs the close with every step skipped but those named in RUN_STEPS; "closed" is printed when it comes to its end.
CLOSE = """
mapfile -t steps < <(cm_release_close_steps)
skip=()
for step in "${steps[@]}"; do [[ " $RUN_STEPS " == *" $step "* ]] || skip+=("$step"); done
cm_release_close origin no_hook "${skip[@]}"
echo closed
"""


# Takes the push decision as the release's preflight does, from the project's own project.cfg.
POLICY = 'pp_push_policy demo "[cm-release]"; _CM_PUSH_TO_REMOTE="$PP_PUSH_TO_REMOTE"'


def _set_push_to_remote(lane: ReleaseLane, value: str | None) -> pathlib.Path:
    """Write *value* as the lane's [project] push_to_remote (None: no key); the project.cfg path."""
    cfg = lane.project / "project.cfg"
    if value is not None:
        text = cfg.read_text(encoding="utf-8")
        cfg.write_text(text.replace("[project]\n", f"[project]\npush_to_remote = {value}\n", 1), encoding="utf-8")
    return cfg


def _write_state(lane: ReleaseLane, last_released: str) -> str:
    """Make the lane's release-state.md that of an open RC; the text written."""
    text = (
        f"# Release State\n\n## Active RC\n{VERSION}\n\n## RC Opened At\n2026-01-15T12:00:00Z\n\n"
        f"## RC Opened By Task\nCM-20260115-001-open-rc\n\n## Last Released\n{last_released}\n"
    )
    (lane.project / "release-state.md").write_text(text, encoding="utf-8")
    return text


def _run_close(lane: ReleaseLane, *steps: str, setup: str = "", push: bool = False) -> BashResult:
    return lane.run(f"{setup}\n{CLOSE}", push=push, RUN_STEPS=" ".join(steps), RELEASE_TAG=TAG)


def _close(lane: ReleaseLane, *steps: str, setup: str = "") -> BashResult:
    result = _run_close(lane, *steps, setup=setup)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "closed"
    return result


@pytest.mark.rule("REL-06")
def test_a_stop_in_the_post_tag_hook_keeps_what_the_hook_put_on_main(lane):
    before = lane.repo.git("rev-parse", "ai_main")
    release = lane.repo.commit("VERSION", f"{VERSION}\n", f"Release {VERSION}")
    lane.repo.git("tag", TAG)
    hook = 'no_hook() { git -C "$REPO_ROOT" commit -q --allow-empty -m "by the hook"; exit 9; }'

    result = _run_close(lane, "post-tag-hook", setup=f"MAIN_SHA={before}\n{hook}")

    assert result.returncode == 9, result.stderr
    assert lane.tag_commit() == release
    assert lane.repo.git("rev-parse", "ai_main^") == release


@pytest.mark.rule("REL-12")
@pytest.mark.parametrize(
    ("last_released", "want"),
    [
        pytest.param("v1.0.0", VERSION, id="raised-to-the-shipped-version"),
        pytest.param("v1.10.0", "v1.10.0", id="a-higher-one-is-kept"),
    ],
)
def test_the_close_clears_the_active_rc_and_raises_last_released(lane, last_released, want):
    _write_state(lane, last_released)

    _close(lane, "release-state-write")

    state = str(lane.project / "release-state.md")
    fields = ("Active RC", "RC Opened At", "RC Opened By Task", "Last Released")
    assert [read_state_field(state, field) for field in fields] == ["none", "none", "none", want]


@pytest.mark.rule("HALT-12")
def test_a_halt_after_pinned_to_the_release_is_spent_by_its_own_close(lane):
    """The token is met only by the release-state the close has just written: Last Released was v1.0.0."""
    _write_state(lane, "v1.0.0")
    pending = lane.project / "HALT-AFTER"
    pending.write_text(f"rc:{VERSION}\n", encoding="utf-8")

    _close(
        lane,
        "release-state-write",
        "halt-after-spend",
        setup="for lib in halt_after_invoke cm/release_halt_after_spend; do source scripts/lib/$lib.sh; done",
    )

    assert lane.halt_file.exists()
    assert not pending.exists()


@pytest.mark.rule("HALT-14")
def test_a_campaign_until_the_release_is_removed_by_its_own_close(lane):
    _write_state(lane, "v1.0.0")
    campaign = lane.project / "DEFER-LOW-BUGS"
    campaign.write_text(f"until={VERSION}\n", encoding="utf-8")

    _close(lane, "release-state-write", "campaign-spend", setup="source scripts/lib/cm/release_campaign_spend.sh")

    assert not campaign.exists()


@pytest.mark.rule("SHIP-08")
def test_the_auto_ship_event_is_recorded_after_the_release_state_update(lane):
    _write_state(lane, "v1.0.0")
    state = lane.project / "release-state.md"
    seen = lane.base / "state-before-the-event"
    # The real append, with a copy of the file it finds.
    setup = f"""
source scripts/lib/cm/release_ship_posture.sh
eval "real_$(declare -f cm_release_append_auto_ship_events)"
cm_release_append_auto_ship_events() {{ cp "$RELEASE_STATE" '{seen}'; real_cm_release_append_auto_ship_events; }}
_CM_AUTO_SHIP_EVENTS=($'2026-01-15T12:00:00Z\\t2\\tcm-release.trigger-2.systemic-risk-high\\t')"""

    _close(lane, "release-state-write", "auto-ship-events", setup=setup)

    assert [read_state_field(str(seen), field) for field in ("Active RC", "Last Released")] == ["none", VERSION]
    assert "## Auto-Ship Event\n" not in seen.read_text(encoding="utf-8")
    assert state.read_text(encoding="utf-8").count("## Auto-Ship Event\n") == 1


@pytest.mark.rule("REL-11")
def test_a_push_the_remote_refuses_ships_locally_with_exit_0_and_a_push_lag_event(lane):
    before = _write_state(lane, "v1.0.0")
    release = lane.repo.commit("VERSION", f"{VERSION}\n", f"Release {VERSION}")
    lane.repo.git("tag", TAG)
    refuse = lane.repo.remote / "hooks" / "pre-receive"
    refuse.parent.mkdir(exist_ok=True)
    refuse.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refuse.chmod(0o755)
    on_the_remote = lane.repo.remote_git("for-each-ref")
    _set_push_to_remote(lane, "true")
    # The summary ends the release. The pause before a push is tried again is left out.
    setup = f"""
source scripts/lib/cm/release_origin_summary.sh
_CM_FIXED_IN_OUTCOME="not run"
sleep() {{ :; }}
{POLICY}"""

    result = _run_close(lane, "auto-push", "summary", setup=setup, push=True)

    assert result.returncode == 0, result.stderr
    assert (lane.repo.git("rev-parse", "ai_main"), lane.tag_commit()) == (release, release)
    assert lane.repo.remote_git("for-each-ref") == on_the_remote
    assert not lane.halt_file.exists()
    event = (lane.project / "release-state.md").read_text(encoding="utf-8").removeprefix(before)
    assert event.count("## Push Lag Event\n") == 1
    assert f"Version: {VERSION}\n" in event
    assert "ai_main" in event and f"refs/tags/{TAG}" in event
    assert lane.inbox() == ()


@pytest.mark.rule("REL-32")
def test_a_refused_push_to_remote_ships_locally_and_leaves_one_inbox_entry_naming_it(lane):
    cfg = _set_push_to_remote(lane, "on")
    _write_state(lane, "v1.0.0")
    release = lane.repo.commit("VERSION", f"{VERSION}\n", f"Release {VERSION}")
    lane.repo.git("tag", TAG)
    on_the_remote = lane.repo.remote_git("for-each-ref")

    first = _close(lane, "auto-push", setup=POLICY)
    # A second run, as the one that finishes an interrupted close of the same release.
    second = _close(lane, "auto-push", setup=POLICY)

    assert (lane.repo.git("rev-parse", "ai_main"), lane.tag_commit()) == (release, release)
    assert lane.repo.remote_git("for-each-ref") == on_the_remote
    assert "push_decision.push_to_remote.not_a_boolean" in first.stderr
    assert "push_decision.push_to_remote.not_a_boolean" in second.stderr
    [entry] = lane.inbox()
    assert entry.source == f"rc:{VERSION}"
    text = " ".join((entry.question, entry.meanwhile, entry.how_to_answer))
    assert "'on'" in entry.question and str(cfg) in entry.question
    assert "neither ai_main nor the tag was pushed" in entry.question
    assert "push_to_remote = true to push" in entry.how_to_answer
    assert "push_to_remote = false to keep them local" in entry.how_to_answer
    assert "push-lag check pushes ai_main and the tag" in text
    assert entry.entry_id in first.stdout and entry.entry_id in second.stdout


@pytest.mark.rule("REL-32")
@pytest.mark.parametrize(
    ("value", "registered"),
    [
        pytest.param("false", True, id="false"),
        pytest.param(None, True, id="absent"),
        pytest.param("on", False, id="not-registered"),
    ],
)
def test_no_inbox_entry_is_written_unless_the_skipped_push_was_a_refused_value(lane, value, registered):
    _set_push_to_remote(lane, value)
    if not registered:
        registry = lane.root / "projects.cfg"
        text = registry.read_text(encoding="utf-8")
        registry.write_text(text.replace("[project:demo]", "[project:retired-demo]"), encoding="utf-8")
    lane.repo.commit("VERSION", f"{VERSION}\n", f"Release {VERSION}")
    lane.repo.git("tag", TAG)

    _close(lane, "auto-push", setup=POLICY)

    assert lane.inbox() == ()


@pytest.mark.rule("SHIP-10")
def test_the_close_appends_the_override_event_to_the_release_state(lane):
    before = _write_state(lane, "v1.0.0")
    stop, reason = "cm-release.trigger-2.systemic-risk-high", "The failing lane is an outage upstream."

    _close(lane, "operator-override-event", setup=f"_cm_record_operator_override_event {VERSION} {stop} '{reason}'")

    after = (lane.project / "release-state.md").read_text(encoding="utf-8")
    assert after.startswith(before)
    heading, timestamp, *rest = after.removeprefix(before).split("\n", 1)[1].splitlines()
    assert heading == "## Operator Override"
    assert timestamp.startswith("Timestamp: ")
    assert rest == [f"Version: {VERSION}", f"Stop Overridden: {stop}", f"Reason: {reason}"]


@pytest.mark.rule("BLOCK-14")
@pytest.mark.parametrize("ledger", ["readable", "malformed"])
def test_the_close_rewrites_the_streaks_and_goes_on_when_that_fails(lane, ledger):
    streaks = lane.project / "metrics" / "reliability.json"
    streaks.write_text("the previous file\n", encoding="utf-8")
    if ledger == "malformed":
        (streaks.parent / "blocked-intervals.jsonl").write_text("not a record\n", encoding="utf-8")

    result = _close(lane, "metrics", "worktree-prune")

    kept = streaks.read_text(encoding="utf-8") == "the previous file\n"
    assert kept == (ledger == "malformed")
    assert ("metrics/reliability.json" in result.stderr) == kept
