"""Tests of team/pgai_agent_kanban/cm/release_lock.py: who goes on, who waits and who is refused."""

from __future__ import annotations

import os
import pathlib
import sys
import threading

import pytest

from pgai_agent_kanban.cm import release_lock
from pgai_agent_kanban.cm.release_lock import held_release_lock, release_lock_path
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import CliRefusal
from pgai_agent_kanban.ops.locks import read_provenance
from tests.fixtures.repo_wake_lock import hold_lock, lock_env
from tests.unit.shell_harness import run_bash

PROJECT = "demo"
TEAM_DIR = pathlib.Path(__file__).resolve().parents[4]


@pytest.fixture
def ctx(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> OpsContext:
    """A kanban root of the test's own, with no lock wait configured and no task in the environment."""
    monkeypatch.delenv("LOCK_WAIT_SECONDS", raising=False)
    monkeypatch.delenv("PGAI_TASK_ID", raising=False)
    root = tmp_path / "kanban"
    root.mkdir()
    return OpsContext(root)


def _hold(ctx: OpsContext, said: list[str], **options):
    """The release lock of PROJECT, as cancel-rc takes it."""
    return held_release_lock(
        ctx,
        PROJECT,
        command="cm/cancel-rc",
        verb="cancel_rc",
        rerun="cancel-rc.sh --project demo --key v1.0.0 --yes",
        refusal=CliRefusal,
        say=said.append,
        **options,
    )


def _fields(path: pathlib.Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in read_provenance(path).splitlines() if "=" in line)


@pytest.mark.rule("REL-24", "LOCK-02")
def test_a_free_release_lock_is_taken_with_its_record_and_let_go_however_the_block_ends(ctx):
    path = release_lock_path(ctx.kanban_root, PROJECT)
    seen = {}

    with pytest.raises(RuntimeError), _hold(ctx, []):
        seen.update(_fields(path))
        raise RuntimeError("the command stopped")

    recorded = (seen["holder"], seen["pid"], seen["op"], seen["task"])
    assert recorded == ("cm", str(os.getpid()), "cm/cancel-rc:demo", "none")
    assert path == ctx.kanban_root / "locks" / "release-demo.lock"
    assert not path.exists()


@pytest.mark.rule("REL-24")
def test_a_release_lock_another_process_still_holds_after_the_wait_refuses_naming_the_holder(
    ctx, tmp_path, process_holder, monkeypatch
):
    monkeypatch.setenv("LOCK_WAIT_SECONDS", "0")
    path = release_lock_path(ctx.kanban_root, PROJECT)
    owner = hold_lock(process_holder, tmp_path, path, holder="cm", op="release:demo", task="CM-1")
    entered = []

    with pytest.raises(CliRefusal) as refusal, _hold(ctx, []):
        entered.append(True)

    block = parse_error_contract(refusal.value.text)
    assert (refusal.value.error, block["error"]) == ("cancel_rc.release_lock_busy",) * 2
    for part in ("holder=cm", f"pid={owner.pid}", "op=release:demo", "task=CM-1"):
        assert part in block["message"]
    assert block["remedy"] == "LOCK_WAIT_SECONDS=600 cancel-rc.sh --project demo --key v1.0.0 --yes"
    assert entered == []
    assert _fields(path)["pid"] == str(owner.pid)


@pytest.mark.rule("REL-24", "LOCK-03")
def test_a_release_lock_whose_holder_is_dead_is_taken_at_once(ctx, process_holder, monkeypatch):
    monkeypatch.setenv("LOCK_WAIT_SECONDS", "0")
    path = release_lock_path(ctx.kanban_root, PROJECT)
    path.parent.mkdir()
    path.write_text(f"holder=cm\npid={process_holder.dead_pid()}\nop=release:demo\ntask=none\n", encoding="utf-8")
    said: list[str] = []

    with _hold(ctx, said):
        taken = _fields(path)["pid"]

    assert taken == str(os.getpid())
    assert said == []


@pytest.mark.rule("REL-24")
def test_a_command_run_by_the_holder_of_the_release_lock_goes_on_under_its_hold(ctx, tmp_path):
    path = release_lock_path(ctx.kanban_root, PROJECT)
    child = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from pgai_agent_kanban.cm.release_lock import held_release_lock\n"
        "from pgai_agent_kanban.ops.context import OpsContext; from pgai_agent_kanban.ops.errors import CliRefusal\n"
        "with held_release_lock(OpsContext(sys.argv[2]), 'demo', command='cm/cancel-rc', verb='cancel_rc', "
        "rerun='cancel-rc.sh', refusal=CliRefusal, say=print): print('entered')"
    )
    script = (
        'source scripts/lib/lock_provenance.sh; fd=""; pgai_lock_acquire "$LOCK" cm "$$" release:demo none fd\n'
        '"$PYTHON" -c "$CHILD" "$PWD" "$KANBAN_ROOT"; grep "^pid=" "$LOCK"; echo "shell=$$"'
    )
    env = lock_env(tmp_path, path) | {"KANBAN_ROOT": str(ctx.kanban_root), "LOCK_WAIT_SECONDS": "0"}

    result = run_bash(tmp_path, script, base_env=env, extra_env={"CHILD": child, "PYTHON": sys.executable})

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "entered" in lines
    shell = next(line for line in lines if line.startswith("shell="))
    assert f"pid={shell.removeprefix('shell=')}" in lines


@pytest.mark.rule("REL-24")
def test_two_holders_in_one_process_take_turns(ctx, monkeypatch):
    first_inside = threading.Event()
    first_may_end = threading.Event()
    second_waiting = threading.Event()
    order: list[str] = []
    monkeypatch.setattr(release_lock, "_pause", lambda seconds: first_may_end.wait(5))

    def first() -> None:
        with _hold(ctx, []):
            order.append("first in")
            first_inside.set()
            first_may_end.wait(5)
            order.append("first out")

    def second_said(line: str) -> None:
        if "waiting up to" in line:
            second_waiting.set()

    def second() -> None:
        with held_release_lock(
            ctx, PROJECT, command="cm/cancel-rc", verb="cancel_rc", rerun="x", refusal=CliRefusal, say=second_said
        ):
            order.append("second in")

    one = threading.Thread(target=first)
    one.start()
    assert first_inside.wait(5)
    two = threading.Thread(target=second)
    two.start()
    assert second_waiting.wait(5)
    first_may_end.set()
    one.join(5)
    two.join(5)

    assert order == ["first in", "first out", "second in"]


@pytest.mark.rule("REL-24")
def test_a_release_lock_that_cannot_be_taken_refuses_with_nothing_entered(ctx):
    (ctx.kanban_root / "locks").write_text("not a folder\n", encoding="utf-8")
    entered = []

    with pytest.raises(CliRefusal) as refusal, _hold(ctx, []):
        entered.append(True)

    block = parse_error_contract(refusal.value.text)
    assert (refusal.value.error, block["error"]) == ("cancel_rc.release_lock_unavailable",) * 2
    assert block["remedy"].startswith("mkdir -p ")
    assert entered == []
