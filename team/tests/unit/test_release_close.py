"""
test_release_close.py
=====================
The post-tag close stage, team/scripts/lib/cm/release_close.sh: its runner
runs the post-tag steps in their documented order and skips the ones a
caller names, and a skip name that is not a step refuses before any step
runs. With a close marker on disk, each step that runs is on the marker's
finished list only once it has ended; a skipped step never is, and with no
marker the runner records nothing.

The step bodies are replaced after sourcing by functions that print their
own step name, one per ``_cm_release_close_run <name> <fn>`` line of the
real sequence, so these tests exercise the stage's own runner and order;
what each step does is covered end to end by the release finalize suites
(test_release_finalize_post_tag_failures.py and its siblings). The two
post-writes this file carries inline, the Auto-Resolve Event and the
Operator Override event, are called directly: run twice, each appends this
version's record once, and an earlier version's record does not stop it.

Step 12's own release-state write is run for real against a scratch
release-state.md: it raises ``## Last Released`` to the version it closes
and never lowers it, and for the same file and version it records what
ship.py's release-state reset records.

The requirements-file lookups agree: given one requirements folder holding
two files for one version, the release-close and release-notes lookups,
run for real under a UTF-8 locale, name the same file as the Python
lookups in ship.py and bundle_family.py -- the first in code-point order.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from pgai_agent_kanban.cm import ship
from pgai_agent_kanban.cm.bundle_family import find_bundle_file
from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_RELEASE_CLOSE_SH = _TEAM_DIR / "scripts" / "lib" / "cm" / "release_close.sh"
_ERROR_CONTRACT_SH = _TEAM_DIR / "scripts" / "lib" / "error_contract.sh"
_PP_RUN_OPS_SH = _TEAM_DIR / "scripts" / "lib" / "pp_run_ops.sh"
_RELEASE_NOTES_SH = _TEAM_DIR / "scripts" / "lib" / "cm" / "release_notes.sh"

_STEPS = [
    "tag-narration",
    "post-tag-hook",
    "finalization-narration",
    "rc-branch-remote-delete",
    "stale-worktree-removal",
    "rc-branch-local-delete",
    "release-state-write",
    "auto-resolve-event",
    "operator-override-event",
    "auto-ship-events",
    "campaign-spend",
    "halt-after-spend",
    "bundle-promotion",
    "shipped-state-json",
    "auto-push",
    "metrics",
    "worktree-prune",
    "fixed-in-stamp",
    "archive",
    "summary",
]


def _close(tmp_path: pathlib.Path, *skips: str):
    """Call cm_release_close with every step stubbed to print RAN:<name>."""
    script = f"""
set -euo pipefail
source {str(_ERROR_CONTRACT_SH)!r}
source {str(_RELEASE_CLOSE_SH)!r}
while read -r _run _name _fn; do
  eval "$_fn() {{ echo RAN:$_name; }}"
done < <(declare -f _cm_release_close_sequence | grep -oE '_cm_release_close_run [a-z-]+ [a-z_]+')
trap 'echo "VERIFICATION_COMPLETE=${{_CM_VERIFICATION_COMPLETE:-unset}}"' EXIT
RELEASE_TAG=v1.4.0 MAIN_BRANCH=main _CM_PUSH_TO_REMOTE=false
cm_release_close origin _noop_hook_step {" ".join(skips)}
"""
    return run_bash(tmp_path, script)


def _ran(stdout: str) -> list[str]:
    return [line[len("RAN:") :] for line in stdout.splitlines() if line.startswith("RAN:")]


def test_steps_are_listed_in_run_order(tmp_path: pathlib.Path) -> None:
    result = run_bash(
        tmp_path, f"set -euo pipefail\nsource {str(_RELEASE_CLOSE_SH)!r}\ncm_release_close_steps\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == _STEPS


def test_a_call_with_no_skip_runs_every_step_in_order(tmp_path: pathlib.Path) -> None:
    result = _close(tmp_path)
    assert result.returncode == 0, result.stderr
    assert _ran(result.stdout) == _STEPS
    assert "VERIFICATION_COMPLETE=1" in result.stdout


def test_named_steps_are_skipped_and_the_rest_run_in_order(tmp_path: pathlib.Path) -> None:
    skipped = {"tag-narration", "release-state-write", "auto-push", "summary"}
    result = _close(tmp_path, *sorted(skipped))
    assert result.returncode == 0, result.stderr
    assert _ran(result.stdout) == [step for step in _STEPS if step not in skipped]


def test_an_unknown_skip_name_refuses_before_any_step_runs(tmp_path: pathlib.Path) -> None:
    result = _close(tmp_path, "auto-push", "metrix")
    assert result.returncode == 1, result.stdout + result.stderr
    assert _ran(result.stdout) == []
    assert "error:   cm-release.close-unknown-step" in result.stderr, result.stderr
    assert "'metrix'" in result.stderr, result.stderr
    # The tag exists when the stage runs, so even a refusal leaves verification
    # marked complete and main is never rolled back from under the tag.
    assert "VERIFICATION_COMPLETE=1" in result.stdout
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    listed = subprocess.run(
        ["bash", "-c", remedy[len("remedy:") :].strip()], capture_output=True, text=True, check=True
    ).stdout.split()
    assert [word for word in listed if word != "_cm_release_close_run"] == _STEPS


def test_each_step_is_on_the_close_marker_only_once_it_has_ended(tmp_path: pathlib.Path) -> None:
    """Every stub prints the marker's finished list as it starts running."""
    marker = tmp_path / "project" / "release-state" / "v1.4.0.closing"
    skipped = {"post-tag-hook", "auto-push"}
    script = f"""
set -euo pipefail
source {str(_ERROR_CONTRACT_SH)!r}
source {str(_PP_RUN_OPS_SH)!r}
source {str(_RELEASE_CLOSE_SH)!r}
M={str(marker)!r}
while read -r _run _name _fn; do
  eval "$_fn() {{ echo AT:$_name:\\$(pp_run_ops pgai_agent_kanban.cm.close_marker finished-steps \\"\\$M\\" | paste -sd, -); }}"
done < <(declare -f _cm_release_close_sequence | grep -oE '_cm_release_close_run [a-z-]+ [a-z_]+')
RELEASE_TAG=v1.4.0 MAIN_BRANCH=main _CM_PUSH_TO_REMOTE=false ACTIVE_RC=v1.4.0 PROJECT_NAME=sample-lane
_CM_PROJECT_ROOT={str(tmp_path / "project")!r}
pp_run_ops pgai_agent_kanban.cm.close_marker write "$M" --project sample-lane --version v1.4.0 --tag=v1.4.0
cm_release_close origin _noop_hook_step {" ".join(sorted(skipped))}
echo "END:$(pp_run_ops pgai_agent_kanban.cm.close_marker finished-steps "$M" | paste -sd, -)"
"""
    result = run_bash(tmp_path, script, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    ran = [step for step in _STEPS if step not in skipped]
    seen = {}
    for line in result.stdout.splitlines():
        if line.startswith("AT:"):
            name, _, finished = line[len("AT:") :].partition(":")
            seen[name] = [step for step in finished.split(",") if step]
    assert list(seen) == ran, result.stdout
    for index, name in enumerate(ran):
        assert seen[name] == ran[:index], (name, seen[name])
    end = next(line for line in result.stdout.splitlines() if line.startswith("END:"))
    assert end[len("END:") :].split(",") == ran, end


def test_with_no_close_marker_the_runner_records_nothing(tmp_path: pathlib.Path) -> None:
    result = _close(tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stderr == "", result.stderr
    assert not list(tmp_path.rglob("*.closing"))


_EARLIER_RECORDS = (
    "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv1.5.0\n\n"
    "## Auto-Resolve Event\nTimestamp: 2026-01-01T00:00:00Z\nCM Task: scripts/cm/release.sh (automated)\n"
    "Action: Auto-resolved modify/delete (UD/DU) conflicts by taking ai_rc/v1.4.0's side.\nResolved Paths:\n"
    "--- ai_rc/v1.4.0 into ai_main ---\n  - gone.txt (took ai_rc/v1.4.0's deletion)\n\n"
    "## Operator Override\nTimestamp: 2026-01-01T00:00:00Z\nVersion: v1.4.0\n"
    "Stop Overridden: cm-release.trigger-2.systemic-risk-high\nReason: earlier release\n"
)


def test_step_12_post_writes_run_twice_append_this_versions_records_once(tmp_path: pathlib.Path) -> None:
    """A re-run after a kill finds the Auto-Resolve and Operator Override records
    already there and appends nothing; an earlier version's records count for nothing."""
    state = tmp_path / "release-state.md"
    state.write_text(_EARLIER_RECORDS, encoding="utf-8")
    script = f"""
set -euo pipefail
source {str(_ERROR_CONTRACT_SH)!r}
source {str(_RELEASE_CLOSE_SH)!r}
RELEASE_STATE={str(state)!r} ACTIVE_RC=v1.5.0 RC_BRANCH=ai_rc/v1.5.0
_CM_AUTORESOLVE_LOG=$'--- ai_rc/v1.5.0 into ai_main ---\\n  - kept.txt (took ai_rc/v1.5.0\\'s version)'
_CM_OPERATOR_OVERRIDE_LOG=$'\\n## Operator Override\\nTimestamp: 2026-02-01T00:00:00Z\\nVersion: v1.5.0'
_CM_OPERATOR_OVERRIDE_LOG+=$'\\nStop Overridden: cm-release.trigger-2.systemic-risk-high\\nReason: fixture'
for call in 1 2; do
  echo "CALL:$call"
  _cm_release_close_auto_resolve_event
  _cm_release_close_operator_override_event
  cp "$RELEASE_STATE" "$RELEASE_STATE.after-$call"
done
"""
    result = run_bash(tmp_path, script, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == "", result.stderr

    first, second = result.stdout.split("CALL:2\n")
    # The first write prints and appends what it always has.
    assert first.splitlines() == ["CALL:1", "[cm-release] Auto-resolve audit trail appended to release-state.md."]
    after_first = (tmp_path / "release-state.md.after-1").read_text(encoding="utf-8")
    assert after_first.startswith(_EARLIER_RECORDS)
    assert after_first.count("## Auto-Resolve Event") == 2, after_first
    assert after_first.count("--- ai_rc/v1.5.0 into ai_main ---") == 1, after_first
    # The event names the side the squash kept: the RC branch.
    assert after_first.count("conflicts by taking ai_rc/v1.5.0's side.") == 1, after_first
    assert after_first.count("## Operator Override") == 2, after_first
    assert after_first.count("Version: v1.5.0") == 1, after_first

    # The second call appends nothing and says so, once per record.
    assert (tmp_path / "release-state.md.after-2").read_text(encoding="utf-8") == after_first
    assert second.count("not appended again") == 2, second
    assert "## Auto-Resolve Event" in second and "## Operator Override" in second, second


def _state_with_last_released(last_released: str | None) -> str:
    """An open-RC release-state.md; *last_released* None leaves the heading out."""
    text = "# Release State\n\n## Active RC\nv1.5.0\n\n## RC Opened At\n2026-01-01T00:00:00Z\n\n"
    text += "## RC Opened By Task\nCM-example-open-rc\n"
    if last_released is not None:
        text += f"\n## Last Released\n{last_released}\n"
    return text


def _step_12(tmp_path: pathlib.Path, state: pathlib.Path, version: str):
    """Run Step 12's release-state write on *state*, closing *version*, with the real writer."""
    script = f"""
set -euo pipefail
source {str(_ERROR_CONTRACT_SH)!r}
source {str(_RELEASE_CLOSE_SH)!r}
cm_release_close_active_rc_guard() {{ :; }}
cm_release_close_marker_path() {{ :; }}
KANBAN_ROOT={str(_TEAM_DIR)!r} RELEASE_STATE={str(state)!r} ACTIVE_RC={version} RELEASE_TAG=ai_{version}
PROJECT_NAME=sample-lane
_cm_release_close_release_state_write
"""
    return run_bash(tmp_path, script, timeout=60)


@pytest.mark.parametrize(
    ("recorded", "version", "expected"),
    [
        pytest.param("v2.0.0", "v1.5.0", "v2.0.0", id="higher-recorded-is-kept"),
        pytest.param("v1.5.0", "v1.5.0", "v1.5.0", id="same-version-is-kept"),
        pytest.param("v1.4.9", "v1.5.0", "v1.5.0", id="lower-recorded-is-raised"),
        pytest.param("v1.10.0", "v1.9.0", "v1.10.0", id="compared-as-semver-not-text"),
        pytest.param("none", "v1.5.0", "v1.5.0", id="nothing-released-yet"),
        pytest.param(None, "v1.5.0", "v1.5.0", id="heading-absent"),
    ],
)
def test_step_12_never_lowers_last_released_and_records_what_ship_records(
    tmp_path: pathlib.Path, recorded: str | None, version: str, expected: str
) -> None:
    bash_state = tmp_path / "bash" / "release-state.md"
    ship_state = tmp_path / "ship" / "release-state.md"
    for state in (bash_state, ship_state):
        state.parent.mkdir()
        state.write_text(_state_with_last_released(recorded), encoding="utf-8")

    result = _step_12(tmp_path, bash_state, version)
    ship._reset_release_state(ship_state, version, lambda *_: None, lambda _text: None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert read_state_field(str(bash_state), "Last Released") == expected, bash_state.read_text(encoding="utf-8")
    assert read_state_field(str(bash_state), "Active RC") == "none"
    assert bash_state.read_text(encoding="utf-8") == ship_state.read_text(encoding="utf-8")
    if expected == version:
        assert f"Last Released -> {version}" in result.stdout, result.stdout
    else:
        assert f"Last Released kept at {expected} (not lowered to {version})" in result.stdout, result.stdout


# Each bash lookup runs inside its own step, with only what surrounds the lookup stubbed: the project root, the
# snapshot the close takes before promoting, the promote script (absent), and the release notes' git and generator.
# Each step prints the file it chose as "Requirements file: <path>".
_BASH_LOOKUPS = {
    "release-close": f"""
source {str(_ERROR_CONTRACT_SH)!r}
source {str(_RELEASE_CLOSE_SH)!r}
pp_project_root() {{ echo "$ROOT/project"; }}
_CM_RUNNING_BUGS_OK=1 _CM_RELEASE_CLOSE_SCRIPTS_ROOT="$ROOT/no-scripts"
_cm_release_close_bundle_promotion
""",
    "release-notes": f"""
source {str(_ERROR_CONTRACT_SH)!r}
source {str(_RELEASE_NOTES_SH)!r}
pp_project_root() {{ echo "$ROOT/project"; }}
git() {{ return 1; }}
pp_run_ops() {{ echo "  Requirements file: $2"; exit 0; }}
REPO_ROOT="$ROOT/repo" MAIN_BRANCH=ai_main RC_BRANCH="ai_rc/$ACTIVE_RC"
cm_release_generate_notes
""",
}


@pytest.mark.parametrize("lookup", sorted(_BASH_LOOKUPS))
def test_bash_and_python_requirements_lookups_name_the_same_file_under_a_utf8_locale(
    tmp_path: pathlib.Path, lookup: str
) -> None:
    requirements = tmp_path / "project" / "requirements"
    requirements.mkdir(parents=True)
    for name in ("v3.31.0-Zeta.md", "v3.31.0-alpha.md"):
        (requirements / name).write_text(f"# {name}\n", encoding="utf-8")
    # A UTF-8 collation sorts "alpha" before "Zeta"; code-point order puts "Zeta" first.
    script = f"""
unset LC_ALL LC_COLLATE
export LANG=en_US.UTF-8
ROOT={str(tmp_path)!r} ACTIVE_RC=v3.31.0 PROJECT_NAME=sample-lane KANBAN_ROOT={str(tmp_path)!r}
{_BASH_LOOKUPS[lookup]}"""

    result = run_bash(tmp_path, script, timeout=60)

    chosen = [line.split(":", 1)[1].strip() for line in result.stdout.splitlines() if "Requirements file:" in line]
    python_choices = {
        find_bundle_file(str(requirements), "v3.31.0"),
        str(ship._release_bundle_file(requirements, "v3.31.0")),
    }
    assert python_choices == {str(requirements / "v3.31.0-Zeta.md")}
    assert chosen == [str(requirements / "v3.31.0-Zeta.md")], result.stdout + result.stderr
