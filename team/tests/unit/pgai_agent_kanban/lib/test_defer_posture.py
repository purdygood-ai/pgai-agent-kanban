"""Tests of pgai_agent_kanban/lib/defer_posture.py: which deferral posture is in force and which bugs wait under it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pgai_agent_kanban.lib import defer_posture
from pgai_agent_kanban.lib.defer_posture import DeferPostureError, resolve_defer_posture, severity_defer_decision

PROJECT = "project-a"


def _release(folder: Path, name: str, **keys: str) -> Path:
    """Write the cfg file *name* in *folder* with *keys* in its [release] section."""
    path = folder / name
    path.write_text("[release]\n" + "".join(f"{key} = {value}\n" for key, value in keys.items()), encoding="utf-8")
    return path


def _campaign(folder: Path, text: str = "until=v2.14.0\n") -> Path:
    path = folder / "DEFER-LOW-BUGS"
    path.write_text(text, encoding="utf-8")
    return path


def _assert_refused(root: Path, *named: str) -> None:
    """Resolving refuses on both channels, and the text holds every word of *named*."""
    with pytest.raises(DeferPostureError) as refusal:
        resolve_defer_posture(root, PROJECT)
    text = str(refusal.value)
    assert re.findall(r"^(error|message|remedy):", text, re.MULTILINE) == ["error", "message", "remedy"]
    assert [word for word in named if not re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text)] == []


@pytest.mark.rule("HALT-15")
def test_the_highest_tier_that_holds_a_value_decides_the_posture(two_project_root):
    project_root = two_project_root / "projects" / PROJECT

    def in_force() -> list[tuple[str, str]]:
        posture = resolve_defer_posture(two_project_root, PROJECT)
        return [(field.value, field.tier) for field in (posture.deferred_bugs, posture.deferred_bug_level)]

    campaign = _campaign(project_root)
    project_cfg = _release(project_root, "project.cfg", deferred_bugs="false", deferred_bug_level="high")
    kanban_cfg = _release(two_project_root, "kanban.cfg", deferred_bugs="true", deferred_bug_level="medium")

    assert in_force() == [("true", "campaign file"), ("low", "campaign file")]
    campaign.unlink()
    assert in_force() == [("false", "project.cfg"), ("high", "project.cfg")]
    project_cfg.unlink()
    assert in_force() == [("true", "kanban.cfg"), ("medium", "kanban.cfg")]
    kanban_cfg.unlink()
    assert in_force() == [("false", "default"), ("low", "default")]


@pytest.mark.rule("HALT-15")
def test_a_root_campaign_holds_for_a_project_until_the_project_has_its_own(two_project_root):
    project_root = two_project_root / "projects" / PROJECT
    _release(project_root, "project.cfg", deferred_bugs="false", deferred_bug_level="high")
    root_campaign = _campaign(two_project_root, "until=v3.0.0\n")

    def in_force() -> tuple[str, str, str, str]:
        posture = resolve_defer_posture(two_project_root, PROJECT)
        fields = (posture.deferred_bugs, posture.deferred_bug_level, posture.until, posture.campaign_file)
        return tuple(field.value for field in fields)

    assert in_force() == ("true", "low", "v3.0.0", str(root_campaign))
    own_campaign = _campaign(project_root, "until=v2.14.0\n")
    assert in_force() == ("true", "low", "v2.14.0", str(own_campaign))


@pytest.mark.rule("HALT-15")
def test_a_campaign_leaves_piggyback_to_the_config_tiers(two_project_root):
    _campaign(two_project_root / "projects" / PROJECT)
    kanban_cfg = _release(two_project_root, "kanban.cfg", defer_piggyback="false")

    piggyback = resolve_defer_posture(two_project_root, PROJECT).defer_piggyback
    assert (piggyback.value, piggyback.tier) == ("false", "kanban.cfg")

    kanban_cfg.unlink()
    piggyback = resolve_defer_posture(two_project_root, PROJECT).defer_piggyback
    assert (piggyback.value, piggyback.tier) == ("true", "default")


@pytest.mark.rule("HALT-15")
@pytest.mark.parametrize("key", ["deferred_bugs", "defer_piggyback"])
@pytest.mark.parametrize("written", ["on", "off"])
def test_a_boolean_other_than_true_or_false_is_refused_naming_the_accepted_set(two_project_root, key, written):
    cfg = _release(two_project_root / "projects" / PROJECT, "project.cfg", **{key: written})

    _assert_refused(two_project_root, str(cfg), key, "true", "false")


@pytest.mark.rule("HALT-15")
def test_critical_is_refused_as_a_deferral_level(two_project_root):
    cfg = _release(two_project_root, "kanban.cfg", deferred_bugs="true", deferred_bug_level="critical")

    _assert_refused(two_project_root, str(cfg), "deferred_bug_level", "low", "medium", "high")


@pytest.mark.rule("HALT-15")
@pytest.mark.parametrize(
    "body",
    ["armed by hand\n", "until=2.14.0\n", "until=v2.14\n", "until=v2.14.0-rc1\n"],
    ids=["until-missing", "until-without-the-v", "until-partial", "until-with-a-suffix"],
)
def test_a_campaign_with_no_well_formed_until_is_refused_naming_its_file(two_project_root, body):
    campaign = _campaign(two_project_root / "projects" / PROJECT, body)

    _assert_refused(two_project_root, str(campaign))


@pytest.mark.rule("HALT-15")
def test_a_bad_value_is_read_only_when_the_walk_reaches_its_tier(two_project_root):
    project_root = two_project_root / "projects" / PROJECT
    bad = _release(two_project_root, "kanban.cfg", deferred_bugs="on", deferred_bug_level="critical")

    project_cfg = _release(project_root, "project.cfg", deferred_bugs="true", deferred_bug_level="medium")
    posture = resolve_defer_posture(two_project_root, PROJECT)
    assert (posture.deferred_bugs.value, posture.deferred_bug_level.value) == ("true", "medium")

    project_cfg.unlink()
    campaign = _campaign(project_root)
    posture = resolve_defer_posture(two_project_root, PROJECT)
    assert (posture.deferred_bugs.value, posture.deferred_bug_level.value) == ("true", "low")

    campaign.unlink()
    _assert_refused(two_project_root, str(bad))


@pytest.mark.rule("HALT-15")
@pytest.mark.parametrize(
    ("severity", "waits_at"),
    [("Low.", ["low", "medium", "high"]), ("  high ", ["high"])],
    ids=["trailing-period", "surrounding-spaces"],
)
def test_a_loosely_written_severity_is_ranked_against_the_level(severity, waits_at):
    levels = ["low", "medium", "high"]
    assert [level for level in levels if severity_defer_decision(severity, level) == "deferred"] == waits_at


@pytest.mark.rule("HALT-15")
def test_a_critical_bug_and_an_unreadable_severity_wait_at_no_level():
    decisions = {
        (severity, level): severity_defer_decision(severity, level)
        for severity in ("critical", "", "lowish")
        for level in defer_posture.ACCEPTED_LEVELS
    }
    assert [case for case, decision in decisions.items() if decision == "deferred"] == []
    assert {decision for (severity, _), decision in decisions.items() if severity != "critical"} == {"unparseable"}
