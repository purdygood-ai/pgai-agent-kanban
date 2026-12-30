"""
liveness_record_cli.py
======================
A stand-in provider CLI that copies the liveness record its own dispatch
writes, so a test can compare the recorded pid with the pid that ran.

    body = cli_that_keeps_its_record(root / "locks/task-liveness" / f"{task_id}.record", tmp_path / "seen")
    recording_shims.add("claude", at=tmp_path / "bin/claude", body=body)
"""

from __future__ import annotations

import pathlib


def cli_that_keeps_its_record(record: pathlib.Path, seen: pathlib.Path) -> str:
    """The body of a stand-in CLI: it waits for *record*, at most 5 s, and leaves its own pid and a copy in *seen*."""
    return f"""
mkfifo '{seen}.never'
exec 3<> '{seen}.never'
for (( i = 0; i < 100; i++ )); do
    ! grep -qs '^boot_id=' '{record}' || break
    read -r -t 0.05 -u 3 _
done
printf 'cli=%s\\n' "$$" > '{seen}'
cat '{record}' >> '{seen}'
"""
