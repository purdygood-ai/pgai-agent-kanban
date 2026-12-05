"""
test_wake_chain_task_boundary_stops.py
======================================
Sandbox wakes for run_project_chain's between-tasks stops
(team/scripts/lib/wake_driver.sh): real ``bash scripts/wake/claude.sh
--agent=<agent>`` firings against the throwaway kanban root
test_dispatch_hold_systemic_blocks.py builds, with a ``claude`` wrapper in
front of the PATH-shadowing stub that runs a test hook during the first
dispatch and then hands over to the stub.

Behaviours:
  - a project HALT written while a CODER batch runs stops that batch
    before its next task, with its own log line and stop reason; the
    queued second task is never dispatched;
  - an OVERWATCH firing on a halted project still enters its chain and
    runs the resolution stage;
  - a chain that loses its repo lock during a dispatch runs none of the
    after-loop WAITING/BLOCKED re-checks or the intake census: a WAITING
    task whose prerequisite the dispatch finished stays WAITING for the
    lock's new holder.
"""

from __future__ import annotations

import pathlib
import stat

from tests.fixtures.claude_provider_stub import call_count, install_claude_provider_stub
from tests.unit.test_dispatch_hold_systemic_blocks import _PROJECT, _output, _Sandbox

_FIRST = "CODER-20260101-011-boundary-first"
_SECOND = "CODER-20260101-012-boundary-second"


def _install_hook(box: _Sandbox, hook: str) -> None:
    """Put a ``claude`` wrapper in front of the stub: on the first dispatch
    (never on ``--version``) it runs *hook* with bash, then execs the stub."""
    inner = box.tmp_path / "stub-inner"
    install_claude_provider_stub(inner, box.control_dir)
    marker = box.tmp_path / "hook-ran"
    wrapper = box.bin_dir / "claude"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'for _a in "$@"; do [[ "$_a" == "--version" ]] && exec ' + f'"{inner}/claude" "$@"; done\n'
        f'if [[ ! -e "{marker}" ]]; then : > "{marker}"; bash -c {hook!r}; fi\n'
        f'exec "{inner}/claude" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)


def _halt_file(box: _Sandbox) -> pathlib.Path:
    return box.project / "HALT"


def test_project_halt_written_mid_batch_stops_before_the_next_task(tmp_path):
    box = _Sandbox(tmp_path)
    box.add_task(_FIRST, state="BACKLOG")
    box.add_task(_SECOND, state="BACKLOG")
    halt = _halt_file(box)
    _install_hook(box, f"echo 'operator halt' > '{halt}'")

    result = box.wake("coder")

    out = _output(result)
    assert result.returncode == 0, out
    assert call_count(box.control_dir) == 1, out
    assert box.state(_FIRST) == "DONE", out
    assert box.state(_SECOND) == "BACKLOG", out
    assert halt.read_text(encoding="utf-8") == "operator halt\n"
    assert f"project {_PROJECT}: per-project HALT flag detected at {halt} — stopping batch loop cleanly" in out, out
    assert f'reason="per-project HALT flag detected at {halt}"' in out, out


def test_overwatch_still_enters_its_chain_under_a_project_halt(tmp_path):
    box = _Sandbox(tmp_path)
    _halt_file(box).write_text("operator halt\n", encoding="utf-8")

    result = box.wake("overwatch")

    out = _output(result)
    assert result.returncode == 0, out
    assert f"project {_PROJECT}: per-project HALT present, resolution stage evaluated, skipping task processing" in out
    assert "per-project HALT flag detected" not in out, out


def test_chain_that_lost_its_repo_lock_skips_the_after_loop_rechecks(tmp_path):
    box = _Sandbox(tmp_path)
    box.add_task(_FIRST, state="BACKLOG")
    box.add_task(_SECOND, state="WAITING", prerequisites=f"- {_FIRST}")
    lock = box.root / "locks" / f"repo-wake-{_PROJECT}.lock"
    # Another process takes the lock over while the first task is dispatched.
    _install_hook(box, f"sed -i 's/^pid=.*/pid=1/' '{lock}'")

    result = box.wake("coder")

    out = _output(result)
    assert result.returncode == 0, out
    assert call_count(box.control_dir) == 1, out
    lost = f"task {_FIRST}: chain stopping before finalize/merge-verification"
    assert lost in out, out
    after = out.split(lost, 1)[1]
    assert "re-checking WAITING tasks" not in after, out
    assert "re-checking BLOCKED tasks" not in after, out
    assert box.state(_SECOND) == "WAITING", out
    assert f"- [W] {_SECOND}" in (box.queues / "coder_backlog.md").read_text(encoding="utf-8")
