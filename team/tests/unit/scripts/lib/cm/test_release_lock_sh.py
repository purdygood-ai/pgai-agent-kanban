"""Tests of team/scripts/lib/cm/release_lock.sh: when a release takes the release lock, goes on, waits or stops."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.repo_wake_lock import hold_lock
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

PROJECT = "demo"

# The libraries release.sh has loaded before its preflight, then this stage. The EXIT trap comes first, as
# there, and the lock library is loaded ahead of the stage's own first take so a test can pass its clock in.
_PRELUDE = """
for lib in error_contract config_loader cm/release_lock; do source "scripts/lib/${lib}.sh"; done
set -euo pipefail
trap 'echo "exit=$?"' EXIT
source scripts/lib/lock_provenance.sh
NOW=1000000
"""


def _lock(root: pathlib.Path) -> pathlib.Path:
    return root / "locks" / f"release-{PROJECT}.lock"


def _run(tmp_path: pathlib.Path, script: str, **extra_env: str) -> BashResult:
    """Run *script* after the prelude, as the release of PROJECT on a kanban root of its own."""
    root = tmp_path / "kanban"
    (root / "locks").mkdir(parents=True, exist_ok=True)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PROJECT_NAME": PROJECT,
        },
    )
    return run_bash(tmp_path, _PRELUDE + script, base_env=env, extra_env=extra_env)


@pytest.mark.rule("REL-24", "LOCK-02")
def test_a_release_takes_a_free_release_lock_with_its_record_and_gives_it_back(tmp_path):
    result = _run(
        tmp_path,
        'cm_release_take_lock; cat "$CM_RELEASE_LOCK_FILE"; echo "shell=$$"; cm_release_give_back_lock\n'
        '[[ -e "$CM_RELEASE_LOCK_FILE" ]] || echo "given back"',
    )

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    shell = next(line for line in lines if line.startswith("shell=")).removeprefix("shell=")
    assert {"holder=cm", f"pid={shell}", f"op=release:{PROJECT}", "task=none", "given back"} <= set(lines)


@pytest.mark.rule("REL-24")
@pytest.mark.parametrize("budget", ["0", "30"], ids=["no-wait", "waits-then-stops"])
def test_a_release_lock_another_process_still_holds_stops_the_release_naming_the_holder(
    tmp_path, process_holder, budget
):
    owner = hold_lock(process_holder, tmp_path, _lock(tmp_path / "kanban"), holder="cm", op="cm/cancel-rc:demo")
    script = 'pgai_lock_wait_now() { echo "$NOW"; }; pgai_lock_wait_pause() { NOW=$(( NOW + $1 )); }\n'
    result = _run(tmp_path, script + "cm_release_take_lock; echo went-on", LOCK_WAIT_SECONDS=budget)

    assert result.stdout.splitlines()[-1] == "exit=1"
    assert "went-on" not in result.stdout
    assert ("waiting up to 30s" in result.stdout) == (budget == "30")
    block = parse_error_contract(result.stderr)
    assert block["error"] == "cm-release.release-lock-busy"
    assert f"pid={owner.pid}" in block["message"] and "op=cm/cancel-rc:demo" in block["message"]
    assert block["remedy"].startswith("LOCK_WAIT_SECONDS=600 ") and block["remedy"].endswith(f"--project {PROJECT}")


@pytest.mark.rule("REL-24")
def test_a_release_takes_the_lock_once_the_holder_it_waits_for_has_ended(tmp_path, process_holder):
    owner = hold_lock(process_holder, tmp_path, _lock(tmp_path / "kanban"), op="ship-rc:demo")
    script = (
        'pgai_lock_wait_now() { echo "$NOW"; }\n'
        'pgai_lock_wait_pause() { NOW=$(( NOW + $1 )); kill "$OWNER"; flock -w 5 "$CM_RELEASE_LOCK_FILE" true; }\n'
        'cm_release_take_lock; grep "^op=" "$CM_RELEASE_LOCK_FILE"'
    )

    result = _run(tmp_path, script, LOCK_WAIT_SECONDS="30", OWNER=str(owner.pid))

    assert result.returncode == 0, result.stderr
    assert "release lock taken after waiting." in result.stdout
    assert f"op=release:{PROJECT}" in result.stdout.splitlines()


@pytest.mark.rule("REL-24", "LOCK-03")
def test_a_release_takes_over_at_once_a_release_lock_whose_holder_is_dead(tmp_path, process_holder):
    lock = _lock(tmp_path / "kanban")
    lock.parent.mkdir(parents=True)
    lock.write_text(f"holder=cm\npid={process_holder.dead_pid()}\nop=ship-rc:demo\ntask=none\n", encoding="utf-8")

    result = _run(tmp_path, 'cm_release_take_lock; grep "^op=" "$CM_RELEASE_LOCK_FILE"', LOCK_WAIT_SECONDS="0")

    assert result.returncode == 0, result.stderr
    assert f"op=release:{PROJECT}" in result.stdout.splitlines()


@pytest.mark.rule("REL-24")
def test_a_release_run_by_the_holder_of_the_release_lock_goes_on_and_leaves_its_record(tmp_path):
    script = (
        'fd=""; pgai_lock_acquire "$CM_LOCK" cm "$$" cm/cancel-rc:demo none fd\n'
        'bash -c \'source scripts/lib/error_contract.sh; source scripts/lib/config_loader.sh\n'
        'source scripts/lib/cm/release_lock.sh; set -euo pipefail; cm_release_take_lock; echo went-on\'\n'
        'grep "^op=" "$CM_LOCK"'
    )

    result = _run(tmp_path, script, CM_LOCK=str(_lock(tmp_path / "kanban")), LOCK_WAIT_SECONDS="0")

    assert result.returncode == 0, result.stderr
    assert {"went-on", "op=cm/cancel-rc:demo"} <= set(result.stdout.splitlines())


@pytest.mark.rule("REL-24")
def test_a_decide_only_release_takes_no_lock_beside_a_held_one(tmp_path, process_holder):
    owner = hold_lock(process_holder, tmp_path, _lock(tmp_path / "kanban"), op="release:demo")

    result = _run(tmp_path, "cm_release_take_lock; echo went-on", LOCK_WAIT_SECONDS="0", _CM_DECIDE_ONLY="true")

    assert result.returncode == 0, result.stderr
    assert "went-on" in result.stdout
    assert f"pid={owner.pid}" in _lock(tmp_path / "kanban").read_text(encoding="utf-8")
