"""
section_reader_starts.py
========================
Counts the section-reader Python starts a bash call makes.

``install_start_log(tmp_path)`` writes a ``python3`` first-on-PATH wrapper
that appends its argument list, one line per start, to a log file and then
execs the real ``python3``. A bash fixture puts the returned directory at
the front of ``PATH`` (``PATH=<dir>:"$PATH"``) before the call it measures;
``section_reader_starts(log)`` then counts the starts of the light section
reader, ``pgai_agent_kanban.lib.md_sections`` -- the one module
``read_md_field`` and ``read_md_fields`` (``scripts/lib/md_field.sh``) run --
leaving every other Python start the call makes out of the count.

    bin_dir, log = install_start_log(tmp_path)
    script = f'PATH="{bin_dir}:$PATH"\\n' + call
    ...
    assert section_reader_starts(log) == 1
"""

from __future__ import annotations

import pathlib
import shlex
import shutil

#: The module every md_field.sh section read starts.
SECTION_READER_MODULE = "pgai_agent_kanban.lib.md_sections"


def install_start_log(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Return (bin directory, log file) for a python3 that logs each start's arguments."""
    real = shutil.which("python3")
    assert real, "python3 must be on PATH"
    bin_dir = tmp_path / "start-log-bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "python3-starts.log"
    log.write_text("", encoding="utf-8")
    wrapper = bin_dir / "python3"
    wrapper.write_text(
        f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\nexec {shlex.quote(real)} \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return bin_dir, log


def section_reader_starts(log: pathlib.Path) -> int:
    """Return how many logged python3 starts ran the section reader module."""
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return sum(1 for line in lines if f"-m {SECTION_READER_MODULE} " in f"{line} ")
