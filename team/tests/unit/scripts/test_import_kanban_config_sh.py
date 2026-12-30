"""Tests of ``scripts/import-kanban-config.sh``: a configuration archive restored into a kanban root."""

from __future__ import annotations

import io
import os
import pathlib
import stat
import tarfile

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("CFG-13")

_OLD_ROOT = "/srv/old-kanban"


def _archive(tmp_path: pathlib.Path, files: dict[str, tuple[str, int]]) -> pathlib.Path:
    """An archive in the export's layout holding *files*: name to text and file mode."""
    path = tmp_path / "config.tar.gz"
    names = [*files, "MANIFEST"]
    manifest = "kanban_version: unknown\n\nINCLUDED_FILES:\n" + "".join(f"  {name}\n" for name in names)
    with tarfile.open(path, "w:gz") as tar:
        for name, (text, mode) in {**files, "MANIFEST": (manifest, 0o644)}.items():
            data = text.encode("utf-8")
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = mode
            tar.addfile(member, io.BytesIO(data))
    return path


def _import(tmp_path: pathlib.Path, root: pathlib.Path, archive: pathlib.Path, *args: str) -> tuple[BashResult, str]:
    """Import *archive* into *root* under umask 022; the result and the root the restored shell-env exports."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    exported = tmp_path / "exported-root"
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "ARCHIVE": str(archive),
            "EXPORTED": str(exported),
        },
    )
    script = (
        f'umask 022; bash scripts/import-kanban-config.sh --file "$ARCHIVE" {" ".join(args)}; rc=$?\n'
        '( r="$PGAI_AGENT_KANBAN_ROOT_PATH"; unset PGAI_AGENT_KANBAN_ROOT_PATH\n'
        '  source "$r/shell-env"; printf "%s" "$PGAI_AGENT_KANBAN_ROOT_PATH" > "$EXPORTED" )\n'
        'exit "$rc"\n'
    )
    result = run_bash(tmp_path, script, base_env=env)
    return result, exported.read_text(encoding="utf-8")


def _mode(path: pathlib.Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644], ids=["600", "640", "644"])
def test_a_restored_shell_env_keeps_its_archive_mode_and_exports_the_importing_root(tmp_path, mode):
    root = tmp_path / "kanban"
    root.mkdir()
    shell_env = f'export PGAI_AGENT_KANBAN_ROOT_PATH="${{PGAI_AGENT_KANBAN_ROOT_PATH:-{_OLD_ROOT}}}"\n'
    archive = _archive(tmp_path, {"shell-env": (shell_env, mode), "claude-env": ("export X=1\n", 0o600)})

    result, exported = _import(tmp_path, root, archive)

    assert result.returncode == 0, result.stderr
    assert _mode(root / "shell-env") == mode
    assert _mode(root / "claude-env") == 0o600
    assert exported == str(root.resolve())
    assert str(root.resolve()) in result.stdout
    assert _OLD_ROOT in result.stdout


def test_a_forced_import_keeps_the_mode_of_the_shell_env_it_replaces_and_of_its_backup(tmp_path):
    root = tmp_path / "kanban"
    root.mkdir()
    existing = root / "shell-env"
    existing.write_text("export MY_VALUE=kept-in-backup\n", encoding="utf-8")
    existing.chmod(0o640)
    archive = _archive(tmp_path, {"shell-env": ("export MY_VALUE=imported\n", 0o600)})

    result, exported = _import(tmp_path, root, archive, "--force")

    assert result.returncode == 0, result.stderr
    backups = list(root.glob("shell-env.bak-*"))
    assert [path.read_text(encoding="utf-8") for path in backups] == ["export MY_VALUE=kept-in-backup\n"]
    assert _mode(existing) == 0o640
    assert _mode(backups[0]) == 0o640
    assert exported == str(root.resolve())
