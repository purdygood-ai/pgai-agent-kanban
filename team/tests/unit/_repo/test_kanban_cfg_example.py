"""Tests of kanban.cfg_example: where a wake that runs on it looks for the operator stop file."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_EXAMPLE = pathlib.Path(__file__).resolve().parents[4] / "kanban.cfg_example"

# A wake script's own start, then one line per stop file: its name, and what the wake says with only it in place.
_LOOK_FOR_EACH = """
set -euo pipefail
SCRIPT_DIR="$PWD/scripts/wake" TEAM_ROOT="$KANBAN_ROOT" AGENT=coder
source scripts/lib/wake_common.sh
look() {
    if wake_stop_file_present; then echo "seen: $1: $WAKE_STOP_FILE_SEEN"; else echo "clear: $1"; fi
}
look nothing
for file in "${FILES[@]}"; do
    mkdir -p "$(dirname "$file")"; touch "$file"
    look "$file"
    rm "$file"
done
"""


@pytest.fixture
def places(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> dict[str, pathlib.Path]:
    """The three places a stop file may be: the default, the old default and one of the operator's own."""
    return {
        "default": two_project_root / "STOP",
        "old": tmp_path / "temp" / "wakeup" / "stop",
        "own": tmp_path / "elsewhere" / "pause-the-shop",
    }


def _what_stops(
    tmp_path: pathlib.Path,
    root: pathlib.Path,
    places: dict[str, pathlib.Path],
    *,
    key: pathlib.Path | None = None,
    variable: pathlib.Path | None = None,
) -> dict[str, str]:
    """The places whose file stops a wake on the shipped configuration, each with the words the wake has for it."""
    text = _EXAMPLE.read_text(encoding="utf-8")
    if key is not None:
        commented = "\n# stop_file =\n"
        assert text.count(commented) == 1
        text = text.replace(commented, f"\nstop_file = {key}\n")
    (root / "kanban.cfg").write_text(text, encoding="utf-8")
    extra_env = {
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
    }
    if variable is not None:
        extra_env["STOP_FILE"] = str(variable)
    files = " ".join(shlex.quote(str(path)) for path in places.values())
    result = run_bash(
        tmp_path,
        f"FILES=({files})\n{_LOOK_FOR_EACH}",
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=extra_env),
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "clear: nothing" in lines
    seen = {}
    for name, path in places.items():
        prefix = f"seen: {path}: "
        seen.update({name: line.removeprefix(prefix) for line in lines if line.startswith(prefix)})
    return seen


@pytest.mark.rule("HALT-13")
def test_with_no_stop_file_set_the_root_and_the_old_place_both_stop(tmp_path, two_project_root, places):
    seen = _what_stops(tmp_path, two_project_root, places)

    assert set(seen) == {"default", "old"}
    assert seen["default"] == str(places["default"])
    # The old place is named with where its file should go.
    assert str(places["old"]) in seen["old"]
    assert str(places["default"]) in seen["old"]


@pytest.mark.rule("HALT-13")
@pytest.mark.parametrize("setting", ["key", "variable"])
def test_an_explicit_stop_file_is_the_only_one_read(tmp_path, two_project_root, places, setting):
    seen = _what_stops(tmp_path, two_project_root, places, **{setting: places["own"]})

    assert seen == {"own": str(places["own"])}
