"""Tests of how a lock is taken, recorded, re-checked and let go."""

from __future__ import annotations

import datetime
import os
import pathlib
import shlex

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.repo_wake_lock import hold_lock, lock_env
from tests.unit.shell_harness import BashResult, run_bash

RECORD_FIELDS = ("holder", "pid", "op", "task", "acquired_at")

_LIBRARY = """
set -euo pipefail
source scripts/lib/lock_provenance.sh
"""


def read_record(text: str) -> dict[str, str]:
    """The ``key=value`` lines of a lock's record."""
    return dict(line.split("=", 1) for line in text.splitlines() if line)


@pytest.fixture
def lock(tmp_path: pathlib.Path) -> pathlib.Path:
    """The path of a lock nobody holds yet."""
    return tmp_path / "locks/repo-wake-project-a.lock"


def _run(tmp_path: pathlib.Path, lock: pathlib.Path, script: str, **extra_env: str) -> BashResult:
    return run_bash(tmp_path, _LIBRARY + script, base_env=lock_env(tmp_path, lock), extra_env=extra_env)


@pytest.mark.rule("LOCK-02")
def test_a_taken_lock_names_its_holder_pid_operation_task_and_time(tmp_path: pathlib.Path, lock: pathlib.Path) -> None:
    before = datetime.datetime.now(datetime.UTC).replace(microsecond=0)

    result = _run(
        tmp_path,
        lock,
        'fd=""; pgai_lock_acquire "$LOCK" coder "$$" wake-chain:project-a CODER-20260110-001-step fd; echo "$$"; cat "$LOCK"',
    )

    assert result.returncode == 0, result.stderr
    pid, _, text = result.stdout.partition("\n")
    record = read_record(text)
    assert [record[field] for field in RECORD_FIELDS[:4]] == [
        "coder",
        pid,
        "wake-chain:project-a",
        "CODER-20260110-001-step",
    ]
    taken = datetime.datetime.strptime(record["acquired_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
    assert before <= taken <= datetime.datetime.now(datetime.UTC)


@pytest.mark.rule("LOCK-02")
def test_a_lock_is_not_granted_while_any_part_of_its_record_is_blank(
    tmp_path: pathlib.Path, lock: pathlib.Path
) -> None:
    result = _run(
        tmp_path,
        lock,
        """
take() { local fd="" rc=0; pgai_lock_acquire "$LOCK" "$@" fd || rc=$?; [[ $rc -ne 0 && ! -e "$LOCK" ]] || echo "granted: $*"; }
take "" "$$" op task
take holder "" op task
take holder "$$" "" task
take holder "$$" op ""
""",
    )

    assert (result.returncode, result.stdout) == (0, ""), result.stderr


@pytest.mark.rule("LOCK-02")
def test_a_reader_sees_no_record_or_a_complete_one_at_every_step(
    tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
) -> None:
    lock.parent.mkdir()
    lock.write_text(
        f"holder=pm\npid={process_holder.dead_pid()}\nop=old\ntask=PM-1\nacquired_at=2026-01-10T00:00:00Z\n",
        encoding="utf-8",
    )
    seen_file = tmp_path / "seen"

    # The reader looks at the lock before every command the library runs, and notes each change.
    result = _run(
        tmp_path,
        lock,
        r"""
last_seen=""
look() {
  local now_seen="(no lock)"
  if [[ -e "$LOCK" ]]; then now_seen="$(cat "$LOCK")"; fi
  if [[ "$now_seen" != "$last_seen" ]]; then printf '%s\x1e' "$now_seen" >> "$SEEN"; last_seen="$now_seen"; fi
}
fd=""
set -o functrace
trap look DEBUG
pgai_lock_acquire "$LOCK" coder "$$" op-one a-task-with-a-long-name fd
pgai_lock_set_task "$LOCK" "$fd" short
pgai_lock_release "$LOCK" "$fd"
pgai_lock_acquire "$LOCK" tester "$$" op-two none fd
pgai_lock_release "$LOCK" "$fd"
trap - DEBUG
""",
        SEEN=str(seen_file),
    )

    assert result.returncode == 0, result.stderr
    seen = [text if text == "(no lock)" else read_record(text) for text in seen_file.read_text().split("\x1e")[:-1]]
    incomplete = [item for item in seen if item != "(no lock)" and not all(item.get(f) for f in RECORD_FIELDS)]
    assert incomplete == []
    assert [item if item == "(no lock)" else (item["holder"], item["op"], item["task"]) for item in seen] == [
        ("pm", "old", "PM-1"),
        ("coder", "op-one", "a-task-with-a-long-name"),
        ("coder", "op-one", "short"),
        "(no lock)",
        ("tester", "op-two", "none"),
        "(no lock)",
    ]


@pytest.mark.rule("LOCK-02")
def test_a_lock_whose_record_cannot_be_written_is_not_granted(tmp_path: pathlib.Path, lock: pathlib.Path) -> None:
    # A file size limit of 0 fails every write as a full disk does.
    result = _run(
        tmp_path,
        lock,
        """
trap '' XFSZ; ulimit -f 0
fd=""; rc=0; pgai_lock_acquire "$LOCK" coder "$$" op task fd || rc=$?
echo "rc=$rc fd=$fd"
""",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith(" fd=\n") and result.stdout != "rc=0 fd=\n"
    assert not lock.exists()


@pytest.mark.rule("LOCK-02")
def test_a_record_that_cannot_be_updated_stays_complete(tmp_path: pathlib.Path, lock: pathlib.Path) -> None:
    result = _run(
        tmp_path,
        lock,
        """
fd=""; pgai_lock_acquire "$LOCK" coder "$$" op first-task fd
cat "$LOCK"; echo "==="
trap '' XFSZ; ulimit -f 0
pgai_lock_set_task "$LOCK" "$fd" second-task || true
cat "$LOCK"
""",
    )

    assert result.returncode == 0, result.stderr
    before, after = (read_record(text) for text in result.stdout.split("===\n"))
    assert before["task"] == "first-task"
    assert after == before


@pytest.mark.rule("LOCK-03")
@pytest.mark.parametrize("pid_now", ["gone", "another-process"])
def test_a_dead_holders_lock_goes_to_the_next_taker(
    tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder, pid_now: str
) -> None:
    owner = hold_lock(process_holder, tmp_path, lock)
    owner.kill()
    owner.wait()
    if pid_now == "another-process":
        text = lock.read_text(encoding="utf-8")
        lock.write_text(text.replace(f"pid={owner.pid}\n", f"pid={process_holder.start().pid}\n"), encoding="utf-8")
    assert read_record(lock.read_text(encoding="utf-8"))["holder"] == "tester"

    result = _run(tmp_path, lock, 'fd=""; pgai_lock_acquire "$LOCK" coder "$$" op task fd; cat "$LOCK"')

    assert result.returncode == 0, result.stderr
    assert read_record(result.stdout)["holder"] == "coder"


@pytest.mark.rule("LOCK-03")
def test_a_live_holders_lock_is_never_taken_however_old_it_is(
    tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
) -> None:
    owner = hold_lock(process_holder, tmp_path, lock)
    text = lock.read_text(encoding="utf-8").replace("acquired_at=2", "acquired_at=1")
    lock.write_text(text, encoding="utf-8")
    os.utime(lock, (0, 0))
    inode = lock.stat().st_ino

    result = _run(tmp_path, lock, 'fd=""; pgai_lock_acquire "$LOCK" coder "$$" op task fd')

    assert result.returncode == 1, result.stderr
    assert (lock.stat().st_ino, lock.read_text(encoding="utf-8")) == (inode, text)
    assert owner.poll() is None


@pytest.mark.rule("LOCK-10")
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of mode 000")
def test_the_held_wake_locks_of_an_install_are_listed_without_touching_one(
    tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    locks = tmp_path / "kanban/locks"
    wake = hold_lock(process_holder, tmp_path, locks / "repo-wake-project-a.lock", op="wake-chain:project-a", task="T-1")
    batch = hold_lock(process_holder, tmp_path, locks / "wake-batch-coder-project-a.lock", op="wake-batch-guard:coder")
    hold_lock(process_holder, tmp_path, locks / "coder.lock", op="not-a-wake-lock")
    (locks / "repo-wake-gone.lock").write_text(
        f"holder=coder\npid={process_holder.dead_pid()}\nop=wake-chain:gone\ntask=T-2\n", encoding="utf-8"
    )
    (locks / "repo-wake-idle.lock").write_text("", encoding="utf-8")
    sealed = locks / "repo-wake-sealed.lock"
    sealed.write_text("holder=coder\npid=1\nop=wake-chain:sealed\ntask=T-3\n", encoding="utf-8")
    sealed.chmod(0)
    before = {path.name: (path.stat().st_ino, path.stat().st_mtime_ns) for path in locks.iterdir()}
    try:
        result = _run(tmp_path, locks / "unused.lock", 'pgai_lock_held_wake_locks "$PGAI_AGENT_KANBAN_ROOT_PATH"')
        after = {path.name: (path.stat().st_ino, path.stat().st_mtime_ns) for path in locks.iterdir()}
    finally:
        sealed.chmod(0o644)

    assert result.returncode == 0, result.stderr
    rows = sorted(line.split("\t")[:5] for line in result.stdout.splitlines())
    assert rows == [
        ["held", "repo-wake-project-a.lock", str(wake.pid), "wake-chain:project-a", "T-1"],
        ["held", "wake-batch-coder-project-a.lock", str(batch.pid), "wake-batch-guard:coder", "none"],
        ["unreadable", "repo-wake-sealed.lock", "-", "-", "-"],
    ]
    assert after == before


@pytest.mark.rule("LOCK-04")
def test_a_chain_that_still_owns_the_lock_passes_its_re_check(tmp_path: pathlib.Path, lock: pathlib.Path) -> None:
    result = _run(
        tmp_path,
        lock,
        """
fd=""; pgai_lock_acquire "$LOCK" coder "$$" wake-chain:project-a none fd
pgai_lock_reverify_or_narrate "$LOCK" "$$" "queue write" wake-chain:project-a none
echo "goes on"
""",
    )

    assert (result.returncode, result.stdout) == (0, "goes on\n"), result.stderr


@pytest.mark.rule("LOCK-04")
@pytest.mark.parametrize("loss", ["taken-over", "deleted"])
def test_a_chain_that_lost_the_lock_is_stopped_and_leaves_the_path_alone(
    tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder, loss: str
) -> None:
    new_owner = process_holder.start()
    new_record = (
        f"holder=tester\npid={new_owner.pid}\nop=wake-chain:project-a\ntask=none\nacquired_at=2026-01-10T00:00:00Z\n"
    )

    # The chain exits holding its old descriptor, so its exit clean-up runs too.
    result = _run(
        tmp_path,
        lock,
        """
fd=""; pgai_lock_acquire "$LOCK" coder "$$" wake-chain:project-a none fd
rm "$LOCK"
[[ -z "$NEW_RECORD" ]] || printf '%s' "$NEW_RECORD" > "$LOCK"
pgai_lock_reverify_or_narrate "$LOCK" "$$" "queue write" wake-chain:project-a none || { echo stopped; exit 0; }
""",
        NEW_RECORD=new_record if loss == "taken-over" else "",
    )

    assert (result.returncode, result.stdout) == (0, "stopped\n"), result.stderr
    refusal = parse_error_contract(result.stderr)
    assert refusal and all(refusal[part] for part in ("error", "message", "remedy")), result.stderr
    if loss == "taken-over":
        assert f"pid={new_owner.pid}" in refusal["message"]
        assert lock.read_text(encoding="utf-8") == new_record
    else:
        assert not lock.exists()


@pytest.mark.rule("COMMON-01")
def test_the_remedy_of_a_refusal_names_a_script_of_the_install(tmp_path: pathlib.Path, lock: pathlib.Path) -> None:
    install = tmp_path / "the install"
    install.mkdir()
    (install / "scripts").symlink_to(pathlib.Path(__file__).resolve().parents[4] / "scripts")

    result = _run(
        tmp_path,
        lock,
        'pgai_lock_reverify_or_narrate "$LOCK" "$$" "queue write" || true',
        KANBAN_ROOT=str(install),
        PGAI_AGENT_KANBAN_ROOT_PATH=str(install),
    )

    refusal = parse_error_contract(result.stderr)
    assert refusal, result.stderr
    [script] = [pathlib.Path(word) for word in shlex.split(refusal["remedy"]) if word.endswith(".sh")]
    assert script.is_relative_to(install)
    assert os.access(script, os.X_OK)
