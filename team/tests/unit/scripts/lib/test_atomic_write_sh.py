"""Tests of team/scripts/lib/atomic_write.sh: a file is replaced whole, never rewritten in place."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

OLD = "old first\nold last\n"
NEW = "new first\nnew last\n"


@pytest.fixture
def target(tmp_path: pathlib.Path) -> pathlib.Path:
    """A status file with old content, alone in its folder."""
    path = tmp_path / "task" / "status.md"
    path.parent.mkdir()
    path.write_text(OLD, encoding="utf-8")
    return path


def run(tmp_path: pathlib.Path, target: pathlib.Path, script: str, path_dirs: tuple = ()) -> BashResult:
    """Run *script* in strict mode with the library loaded; ``$TARGET`` is the file, ``$SEEN`` a scratch note."""
    env = {
        "TARGET": str(target),
        "SEEN": str(tmp_path / "seen"),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp-root"),
    }
    return run_bash(
        tmp_path,
        f"set -euo pipefail; source scripts/lib/atomic_write.sh\n{script}",
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=path_dirs, extra_env=env),
    )


@pytest.mark.rule("COMMON-03")
@pytest.mark.parametrize(
    ("exists", "seen"),
    [pytest.param(True, OLD, id="existing-file"), pytest.param(False, "absent\n", id="new-file")],
)
def test_a_reader_during_the_write_sees_no_part_of_the_new_content(tmp_path, target, exists, seen):
    if not exists:
        target.unlink()

    result = run(
        tmp_path,
        target,
        """produce() {
            echo 'new first'
            if [[ -e "$TARGET" ]]; then cat "$TARGET"; else echo absent; fi > "$SEEN"
            echo 'new last'
        }
        pgai_atomic_write "$TARGET" produce""",
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "seen").read_text(encoding="utf-8") == seen
    assert target.read_text(encoding="utf-8") == NEW


@pytest.mark.rule("COMMON-03")
def test_a_reader_that_opened_the_file_before_the_write_reads_the_whole_old_content(tmp_path, target):
    result = run(
        tmp_path,
        target,
        r"""exec 3< "$TARGET"
        pgai_atomic_write "$TARGET" printf 'new first\nnew last\n'
        cat <&3""",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == OLD
    assert target.read_text(encoding="utf-8") == NEW


@pytest.mark.rule("COMMON-03")
def test_the_renamed_temp_file_was_made_beside_the_target(tmp_path, target, recording_shims):
    mv = recording_shims.add("mv", passthrough=True)

    result = run(
        tmp_path,
        target,
        r"""pgai_atomic_write "$TARGET" printf 'new first\nnew last\n'""",
        path_dirs=(recording_shims.bin_dir,),
    )

    assert result.returncode == 0, result.stderr
    renames = [[pathlib.Path(name) for name in call[-2:]] for call in mv.calls]
    assert [(source.parent, destination) for source, destination in renames] == [(target.parent, target)]
    assert target.read_text(encoding="utf-8") == NEW


@pytest.mark.rule("COMMON-03")
@pytest.mark.parametrize("exists", [pytest.param(True, id="existing-file"), pytest.param(False, id="new-file")])
def test_a_writer_that_fails_half_way_leaves_the_folder_as_it_was(tmp_path, target, exists):
    if not exists:
        target.unlink()

    result = run(
        tmp_path,
        target,
        """produce() { echo 'new first'; return 7; }
        pgai_atomic_write "$TARGET" produce""",
    )

    assert result.returncode == 7
    left = {path.name: path.read_text(encoding="utf-8") for path in target.parent.iterdir()}
    assert left == ({"status.md": OLD} if exists else {})
