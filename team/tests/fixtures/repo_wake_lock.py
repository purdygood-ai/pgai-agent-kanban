"""
repo_wake_lock.py
=================
A project's repo lock as another process holds it, and a wake that wants it.

    def test_a_contended_wake_defers(two_project_root, tmp_path, process_holder):
        hold_lock(process_holder, tmp_path, repo_lock(two_project_root))
        result = run_wake(two_project_root, tmp_path, "take project-a 1", LOCK_WAIT_SECONDS="30")
        assert "taken=1" in result.stdout.splitlines()

``hold_lock`` takes a lock with the shipped library in a process of its own,
which ``process_holder`` ends at teardown. ``run_wake`` sources the shipped
lock libraries in the wake's order and adds these to them for the script:

``take <project> [others]``  try for the project's lock once; prints ``taken=<status>`` and, when it has the
                             lock, ``holder=<holder>``, then lets it go
``starved``                  prints ``first=<role> <task>`` of the role that goes before PM discovery, or
                             ``first=nobody``
``after_pause``              does nothing; redefine it to act while the wake waits

The wake's clock (``$NOW``) moves only when the wake pauses, and each pause
prints ``pause=<seconds>``, so no test waits. ``$STOP_FILE`` is the stop
file's path, and the log goes to ``tmp_path / "wake.log"``.
"""

from __future__ import annotations

import pathlib
import subprocess

from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]

_HOLDER = """
set -euo pipefail
source scripts/lib/lock_provenance.sh
fd=""
pgai_lock_acquire "$1" "$2" "$$" "$3" "$4" fd
echo held
read -r _
"""

# The wake's own load order for these libraries, and a clock that moves only when the wake pauses.
_WAKE_LIBRARIES = """
set -euo pipefail
for lib in project_paths discovery_guards pp_run_ops lock_provenance wake_lock_wait; do
  source "scripts/lib/${lib}.sh"
done
wake_stop_file_present() { WAKE_STOP_FILE_SEEN="$STOP_FILE"; [[ -e "$STOP_FILE" ]]; }
NOW=1000000
pgai_lock_wait_now() { printf '%s\\n' "$NOW"; }
pgai_lock_wait_pause() { NOW=$(( NOW + $1 )); echo "pause=$1"; after_pause; }
after_pause() { :; }
take() {
  local fd="" rc=0 lock
  lock="$(pp_repo_lock_path "$1")"
  wlw_acquire_chain_lock "$1" "$lock" fd "${2:-0}" || rc=$?
  echo "taken=${rc}"
  if [[ $rc -eq 0 ]]; then echo "holder=$(pgai_lock_field "$(cat "$lock")" holder)"; pgai_lock_release "$lock" "$fd"; fi
}
starved() {
  if wlw_starved_role_ready project-a; then echo "first=${WLW_STARVED_ROLE} ${WLW_STARVED_TASK}"; else echo "first=nobody"; fi
}
"""


def repo_lock(root: pathlib.Path, project: str = "project-a") -> pathlib.Path:
    """The path of *project*'s repo lock on the kanban *root*."""
    return root / "locks" / f"repo-wake-{project}.lock"


def run_wake(root: pathlib.Path, tmp_path: pathlib.Path, script: str, **extra_env: str) -> BashResult:
    """Run *script* as a wake of the cm role on *root*, its log going to ``wake.log``."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "STOP_FILE": str(tmp_path / "STOP"),
            "AGENT": "cm",
        },
    )
    text = _WAKE_LIBRARIES + make_log_stub_fragment(tmp_path / "wake.log") + script
    result = run_bash(tmp_path, text, base_env=env, extra_env=extra_env)
    assert result.returncode == 0, result.stderr
    return result


def lock_env(tmp_path: pathlib.Path, lock: pathlib.Path) -> dict[str, str]:
    """The environment of a process that takes *lock*, on a kanban root of its own."""
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "kanban"),
            "KANBAN_ROOT": str(tmp_path / "kanban"),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "LOCK": str(lock),
        },
    )


def hold_lock(
    process_holder: ProcessHolder,
    tmp_path: pathlib.Path,
    lock: pathlib.Path,
    *,
    holder: str = "tester",
    op: str = "wake-chain:project-a",
    task: str = "none",
) -> subprocess.Popen:
    """Start another process that takes *lock* and keeps it; returns once it holds it."""
    owner = process_holder.start(
        ["bash", "-c", _HOLDER, "lock-holder", str(lock), holder, op, task],
        cwd=TEAM_DIR,
        env=lock_env(tmp_path, lock),
        stdout=subprocess.PIPE,
        text=True,
    )
    assert owner.stdout.readline() == "held\n"
    return owner
