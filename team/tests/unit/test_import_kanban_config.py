"""
test_import_kanban_config.py
============================
``import-kanban-config.sh`` restores only the names
``export-kanban-config.sh`` writes -- kanban.cfg, projects.cfg, shell-env,
claude-env, pseudocron.cfg, pseudocron.env, active-provider and secrets --
and refuses an archive whose MANIFEST lists anything else before it writes a
byte, inside the kanban root or outside it. A restored shell-env exports the
importing root, not the exporting one.

Covered, against the real scripts run as subprocesses with a sandbox kanban
root (every root variable pointed into tmp_path, environment built from an
explicit set by ``build_scrubbed_env``):

  * a MANIFEST entry that climbs out of the root through an archived
    symlink (``a/../../b`` with ``a -> x/y/z`` and ``x/b``) exits 1 with
    the dual-channel refusal naming the entry, and leaves the root and its
    parent directory exactly as they were, with and without ``--force``;
  * a nested name and a bare name outside the export set are refused the
    same way;
  * archives export-kanban-config.sh makes from a root holding all seven
    settings files, with and without ``--include-secrets``, restore every
    file byte for byte, shell-env aside: its root default is rewritten to
    the importing root, the output says so, and sourcing it with no root
    exported names the importing root (a file with no root export gets one;
    a KANBAN_ROOT alias of the canonical name is kept);
  * the clobber guard still refuses an existing file without ``--force``,
    and ``--force`` still backs it up before overwriting.
"""

from __future__ import annotations

import io
import pathlib
import subprocess
import sys
import tarfile

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_EXPORT_SH = _TEAM_DIR / "scripts" / "export-kanban-config.sh"
_IMPORT_SH = _TEAM_DIR / "scripts" / "import-kanban-config.sh"
_TIMEOUT_SECONDS = 120

_EXPORTING_ROOT = "/srv/old kanban"
_CONFIG = {
    "kanban.cfg": "[wake]\nmax_tasks_per_wake = 1\n",
    "projects.cfg": "[project:demo]\npriority = 1\n",
    "shell-env": (
        "# Kanban root\n"
        f'export PGAI_AGENT_KANBAN_ROOT_PATH="${{PGAI_AGENT_KANBAN_ROOT_PATH:-{_EXPORTING_ROOT}}}"\n'
        "export EXAMPLE_SETTING=1\n"
    ),
    "claude-env": "export BASH_MAX_TIMEOUT_MS=600000\n",
    "pseudocron.cfg": "# Tier: small\n0 scripts/wake-batch.sh --agent=pm >> logs/cron-pm.log 2>&1\n",
    "pseudocron.env": "export PATH=/usr/local/bin:/usr/bin:/bin\n",
    "active-provider": "claude\n",
}


def _shell_env_for(root: pathlib.Path) -> bytes:
    """The shell-env an import into *root* writes from ``_CONFIG``'s."""
    export = f'export PGAI_AGENT_KANBAN_ROOT_PATH="${{PGAI_AGENT_KANBAN_ROOT_PATH:-{root}}}"\n'
    return ("# Kanban root\n" + export + "export EXAMPLE_SETTING=1\n").encode("utf-8")
_SECRETS = "EXAMPLE_TOKEN=not-a-real-value\n"


@pytest.fixture(autouse=True)
def _require_tar() -> None:
    require_binary("tar", label="import-kanban-config")


def _run(tmp_path: pathlib.Path, script: pathlib.Path, root: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(scratch),
        },
    )
    return subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=_TIMEOUT_SECONDS,
        stdin=subprocess.DEVNULL,
    )


def _target_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """An empty kanban root two levels down, so a climb out of it lands in a directory the test watches."""
    root = tmp_path / "outer" / "kanban"
    root.mkdir(parents=True)
    return root


def _snapshot(directory: pathlib.Path) -> dict[str, bytes | None]:
    """Every path under *directory*: file bytes, ``None`` for a directory."""
    return {
        str(path.relative_to(directory)): (None if path.is_dir() else path.read_bytes())
        for path in sorted(directory.rglob("*"))
    }


def _add_file(archive: tarfile.TarFile, name: str, text: str) -> None:
    data = text.encode("utf-8")
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    archive.addfile(info, io.BytesIO(data))


def _add_entry(archive: tarfile.TarFile, name: str, kind: bytes, linkname: str = "") -> None:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    info.mode = 0o755
    archive.addfile(info)


def _hand_made_archive(tmp_path: pathlib.Path, entries: list[str], climb: bool = False) -> pathlib.Path:
    """An archive whose MANIFEST lists *entries*; *climb* adds the symlink and file ``a/../../b`` resolves through."""
    path = tmp_path / "hand-made.tar.gz"
    manifest = "kanban_version: v0.0.0\nINCLUDED_FILES:\n" + "".join(f"  {name}\n" for name in entries)
    with tarfile.open(path, "w:gz") as archive:
        _add_file(archive, "MANIFEST", manifest)
        _add_file(archive, "kanban.cfg", _CONFIG["kanban.cfg"])
        if climb:
            _add_entry(archive, "x", tarfile.DIRTYPE)
            _add_entry(archive, "x/y", tarfile.DIRTYPE)
            _add_entry(archive, "x/y/z", tarfile.DIRTYPE)
            _add_file(archive, "x/b", "planted\n")
            _add_entry(archive, "a", tarfile.SYMTYPE, "x/y/z")
        for name in entries:
            if name not in ("kanban.cfg", "a/../../b"):
                _add_file(archive, name, "planted\n")
    return path


def _export(tmp_path: pathlib.Path, *args: str) -> pathlib.Path:
    source = tmp_path / "source"
    source.mkdir()
    for name, text in _CONFIG.items():
        (source / name).write_text(text, encoding="utf-8")
    (source / "secrets").write_text(_SECRETS, encoding="utf-8")
    (source / "secrets").chmod(0o600)
    archive = tmp_path / "export.tar.gz"
    result = _run(tmp_path, _EXPORT_SH, source, "--file", str(archive), *args)
    assert result.returncode == 0, result.stderr
    return archive


# ---------------------------------------------------------------------------
# 1. Refusals: nothing written, inside or outside the root
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("force", [False, True], ids=["no-force", "force"])
def test_an_entry_climbing_out_through_an_archived_symlink_is_refused_and_writes_nothing(
    tmp_path: pathlib.Path, force: bool
) -> None:
    root = _target_root(tmp_path)
    archive = _hand_made_archive(tmp_path, ["kanban.cfg", "a/../../b"], climb=True)
    before = _snapshot(root.parent)

    result = _run(tmp_path, _IMPORT_SH, root, "--file", str(archive), *(["--force"] if force else []))

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == ""
    assert result.stderr == (
        "error:   import-kanban-config.entry-not-exported\n"
        "message: import-kanban-config.sh: MANIFEST entry 'a/../../b' is not a file export-kanban-config.sh "
        "writes (kanban.cfg projects.cfg shell-env claude-env pseudocron.cfg pseudocron.env active-provider "
        "secrets); nothing was restored.\n"
        f"remedy:  tar -xzOf '{archive}' MANIFEST\n"
    )
    assert _snapshot(root.parent) == before


@pytest.mark.parametrize("entry", ["scripts/lib/x.sh", "./kanban.cfg", "VERSION"])
def test_an_entry_outside_the_export_names_is_refused_naming_it(tmp_path: pathlib.Path, entry: str) -> None:
    root = _target_root(tmp_path)
    archive = _hand_made_archive(tmp_path, ["kanban.cfg", entry])
    before = _snapshot(root.parent)

    result = _run(tmp_path, _IMPORT_SH, root, "--file", str(archive), "--force")

    assert result.returncode == 1
    assert result.stderr.startswith("error:   import-kanban-config.entry-not-exported\n")
    assert f"MANIFEST entry '{entry}' is not a file" in result.stderr
    assert _snapshot(root.parent) == before


# ---------------------------------------------------------------------------
# 2. Archives the export makes restore as before
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("include_secrets", [False, True], ids=["plain", "include-secrets"])
def test_an_export_archive_restores_every_file_it_carries(tmp_path: pathlib.Path, include_secrets: bool) -> None:
    archive = _export(tmp_path, *(["--include-secrets"] if include_secrets else []))
    root = _target_root(tmp_path)

    result = _run(tmp_path, _IMPORT_SH, root, "--file", str(archive))

    assert result.returncode == 0, result.stderr
    expected = {name: text.encode("utf-8") for name, text in _CONFIG.items()}
    expected["shell-env"] = _shell_env_for(root)
    if include_secrets:
        expected["secrets"] = _SECRETS.encode("utf-8")
    assert _snapshot(root) == expected
    assert "MANIFEST" not in _snapshot(root)


def test_the_clobber_guard_and_force_backups_are_unchanged(tmp_path: pathlib.Path) -> None:
    archive = _export(tmp_path)
    root = _target_root(tmp_path)
    (root / "kanban.cfg").write_text("[wake]\nold = 1\n", encoding="utf-8")

    refused = _run(tmp_path, _IMPORT_SH, root, "--file", str(archive))
    assert refused.returncode == 1
    assert "already exist" in refused.stderr and "  kanban.cfg\n" in refused.stderr
    assert sorted(p.name for p in root.iterdir()) == ["kanban.cfg"]

    forced = _run(tmp_path, _IMPORT_SH, root, "--file", str(archive), "--force")
    assert forced.returncode == 0, forced.stderr
    backups = sorted(root.glob("kanban.cfg.bak-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "[wake]\nold = 1\n"
    assert (root / "kanban.cfg").read_text(encoding="utf-8") == _CONFIG["kanban.cfg"]


# ---------------------------------------------------------------------------
# 3. The restored shell-env exports the importing root
# ---------------------------------------------------------------------------


def _sourced_root(tmp_path: pathlib.Path, root: pathlib.Path) -> str:
    """PGAI_AGENT_KANBAN_ROOT_PATH after sourcing *root*/shell-env in a shell that exports no root."""
    env = build_scrubbed_env(home_dir=tmp_path / "home")
    for name in ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT"):
        env.pop(name, None)
    script = 'source "$1" && printf "%s|%s" "$PGAI_AGENT_KANBAN_ROOT_PATH" "${KANBAN_ROOT:-}"'
    result = subprocess.run(
        ["bash", "-c", script, "x", str(root / "shell-env")],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_the_restored_shell_env_names_the_importing_root_and_the_output_says_so(tmp_path: pathlib.Path) -> None:
    archive = _export(tmp_path)
    root = _target_root(tmp_path)

    result = _run(tmp_path, _IMPORT_SH, root, "--file", str(archive))

    assert result.returncode == 0, result.stderr
    assert _sourced_root(tmp_path, root) == f"{root}|"
    assert (
        f"    PGAI_AGENT_KANBAN_ROOT_PATH now defaults to {root} (archive line: "
        f'export PGAI_AGENT_KANBAN_ROOT_PATH="${{PGAI_AGENT_KANBAN_ROOT_PATH:-{_EXPORTING_ROOT}}}")'
    ) in result.stdout, result.stdout
    assert _EXPORTING_ROOT not in (root / "shell-env").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "shell_env, expected_kanban_root",
    [
        ("export EXAMPLE_SETTING=1\n", ""),
        ('PGAI_AGENT_KANBAN_ROOT_PATH=/srv/old\nexport KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH"\n', "{root}"),
        ("export KANBAN_ROOT=/srv/old\n", "{root}"),
    ],
    ids=["no-export", "alias-kept", "legacy-name"],
)
def test_every_root_assignment_in_shell_env_names_the_importing_root(
    tmp_path: pathlib.Path, shell_env: str, expected_kanban_root: str
) -> None:
    root = _target_root(tmp_path)
    archive = tmp_path / "shell-env-only.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        _add_file(tar, "MANIFEST", "kanban_version: v0.0.0\nINCLUDED_FILES:\n  shell-env\n  MANIFEST\n")
        _add_file(tar, "shell-env", shell_env)

    result = _run(tmp_path, _IMPORT_SH, root, "--file", str(archive))

    assert result.returncode == 0, result.stderr
    assert _sourced_root(tmp_path, root) == f"{root}|" + expected_kanban_root.format(root=root)
    assert "/srv/old" not in (root / "shell-env").read_text(encoding="utf-8")
