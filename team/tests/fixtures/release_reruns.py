"""
release_reruns.py
=================
Kill a release after its tag at a chosen step and run it again, on a lane of
release_lane.py.

    from tests.fixtures.release_lane import lane as lane  # a fixture "ready_to_tag" builds on
    from tests.fixtures.release_reruns import ready_to_tag as ready_to_tag  # the fixture
    from tests.fixtures.release_reruns import run_releases

    def test_a_killed_release_is_finished(ready_to_tag):
        result = run_releases(ready_to_tag, "KILL_AT=release-state-write; first_run; KILL_AT=; run_again")
        assert result.stdout.splitlines() == ["exit 137", "exit 0"]
"""

from __future__ import annotations

import pytest

from tests.fixtures.release_lane import ReleaseLane
from tests.unit.shell_harness import BashResult

_VERSION = "v1.1.0"
_RC_BRANCH = f"ai_rc/{_VERSION}"

# The stages release.sh loads and ReleaseLane.run does not.
_STAGES = (
    "projects halt_after_invoke cm/release_known_issue cm/release_operator_override cm/release_ship_posture "
    "cm/release_ship_policy cm/release_notes cm/release_campaign_spend cm/release_halt_after_spend "
    "cm/release_origin_summary cm/release_integration_level"
)

# `first_run` and `run_again` are two runs of the release, each in a process of its own: the first from the tag on,
# a later one from its preflight, which finds the tagged release. KILL_AT=<step> kills a run once that step is
# recorded as finished, KILL_UNRECORDED=<step> once it is done but not yet recorded. Each step that runs adds its
# name to STEP_LOG. The steps are the real ones but for the metrics and the archive, which other rules cover.
_RUNS = f"""
for lib in {_STAGES}; do source scripts/lib/$lib.sh; done
sleep() {{ :; }}  # the pause before a push is tried again
copy_function() {{ eval "$2() $(declare -f "$1" | tail -n +2)"; }}
copy_function cm_release_close_marker_step_done record_step
cm_release_close_marker_step_done() {{
  [[ "${{KILL_UNRECORDED:-}}" != "$1" ]] || kill -KILL $BASHPID
  record_step "$1"
  [[ "${{KILL_AT:-}}" != "$1" ]] || kill -KILL $BASHPID
}}
copy_function _cm_release_close_run run_step
_cm_release_close_run() {{
  if [[ "${{_CM_RELEASE_CLOSE_LISTING:-0}}" != 1 && " ${{_CM_RELEASE_CLOSE_SKIP:-}} " != *" $1 "* ]]; then
    echo "$1" >> "$STEP_LOG"
  fi
  run_step "$@"
}}
_cm_release_close_metrics() {{ :; }}
_cm_release_close_archive() {{ :; }}
no_hook() {{ :; }}
report() {{ echo "exit $1" >&3; }}
exec 3>&1 >&2
set +e
first_run() {{ ( set -e; {{setup}}; cm_release_finalize no_hook no_hook ); report $?; }}
run_again() {{ ( set -e; PROJECT_ARG=demo; cm_release_preflight; exit 9 ); report $?; }}
"""


@pytest.fixture
def ready_to_tag(lane: ReleaseLane) -> ReleaseLane:
    """The lane at the point where main holds the squashed RC and only the tag and the close are left."""
    lane.repo.git("checkout", "-q", _RC_BRANCH)
    lane.repo.commit("VERSION", f"{_VERSION}\n", "set the version")
    lane.repo.git("checkout", "-q", "ai_main")
    lane.repo.git("merge", "-q", "--squash", _RC_BRANCH)
    lane.repo.git("commit", "-q", "-m", f"Release {_VERSION}")
    set_active_rc(lane, _VERSION)
    return lane


def set_active_rc(lane: ReleaseLane, version: str) -> None:
    """Make the lane's release-state.md that of an RC of *version*, open since noon, after v1.0.0."""
    (lane.project / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{version}\n\n## RC Opened At\n2026-01-15T12:00:00Z\n\n"
        "## RC Opened By Task\nCM-20260115-001-open-rc\n\n## Last Released\nv1.0.0\n",
        encoding="utf-8",
    )


def run_releases(lane: ReleaseLane, script: str, *, setup: str = ":", push: bool = False) -> BashResult:
    """Run *script*, made of ``first_run``, ``run_again`` and ``KILL_AT=<step>``.

    Stdout is one "exit <status>" line per run (137 for a killed one); what the runs print is on stderr.
    *setup* is bash the first run starts with. The steps that ran are listed in ``<lane.base>/steps.log``.
    """
    return lane.run(
        _RUNS.replace("{setup}", setup) + script,
        push=push,
        MAIN_SHA=lane.repo.git("rev-parse", "ai_main^"),
        _CLEAN_RELEASE_VERSION=_VERSION,
        STEP_LOG=str(lane.base / "steps.log"),
    )
