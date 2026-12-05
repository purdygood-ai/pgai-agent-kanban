"""
test_agents.py — Tests for GET /agents.

Coverage:
  - A sandbox root staging the repository's agent files answers 200 with
    every staged file per provider, in manifest order, each with its state
    (new, same, changed) in that provider's agent home.
  - The body, minus ``warnings``, is the agents module's own JSON list for
    the same staging directory and homes.
  - The route writes nothing in the staging directory or any home.
  - No staging directory, or one without MANIFEST.txt: 200, every provider
    with no agents, nothing created.
  - A staging path that is a regular file, a MANIFEST.txt that is a
    directory, a kanban root beneath a regular file, a kanban root that
    cannot be searched (mode 0600), a claude agent home beneath a
    directory that cannot be searched (mode 000) with an agent staged, or an
    installed or staged agent file that cannot be read (mode 000): 422 with
    the agents module's own error, message and remedy plus warnings, never
    500, and nothing written.
  - Any OSError inside the listing, injected into the per-file comparison:
    422 agents_install.path_unreadable naming the reported path, never 500.
  - An unknown query parameter is a warning, not a failure.

Each test builds its kanban root under tmp_path and points HOME and
CLAUDE_CONFIG_DIR at temp directories, so the provider homes the route
resolves are never the real ~/.claude or ~/.codex.
"""

from __future__ import annotations

import errno
import json
import os
import pathlib
import shlex
import shutil

import pytest
from fastapi.testclient import TestClient

from pgai_agent_kanban.lib import agents_install as ai

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[3]
_REPO_ROOT = _TEAM_DIR.parent


def _snapshot(root: pathlib.Path) -> dict:
    """Every path under *root* with its bytes and mtime."""
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None, p.lstat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture
def homes(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Point the server's environment at temp provider homes."""
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return {
        "claude": tmp_path / "claude-config" / "agents",
        "codex": user_home / ".codex" / "agents",
    }


@pytest.fixture
def locked_dirs():
    """Directories a test locks with chmod; each is made searchable again at
    teardown so tmp_path can be removed."""
    locked: list[pathlib.Path] = []
    yield locked
    for path in locked:
        path.chmod(0o700)


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root with no staging directory."""
    kanban_root = tmp_path / "kanban"
    kanban_root.mkdir()
    return kanban_root


def _get(root: pathlib.Path, url: str = "/agents"):
    from pgai_agent_kanban.api.app import create_app
    from pgai_agent_kanban.api.config import ApiConfig

    with TestClient(create_app(ApiConfig(host="127.0.0.1", port=0, kanban_root=root))) as client:
        return client.get(url)


def test_lists_each_staged_file_with_its_state_per_provider(root: pathlib.Path, homes: dict) -> None:
    staging = root / ai.STAGING_DIR
    shutil.copytree(_REPO_ROOT / "subagents", staging)
    names = ai.read_manifest_names(staging / ai.MANIFEST_FILE)
    homes["claude"].mkdir(parents=True)
    homes["codex"].mkdir(parents=True)
    shutil.copyfile(staging / f"{names[0]}.md", homes["claude"] / f"{names[0]}.md")
    (homes["codex"] / f"{names[1]}.md").write_text("an operator edit\n", encoding="utf-8")
    before = _snapshot(root.parent)

    resp = _get(root)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["warnings"] == []
    assert body["source"] == str(staging)
    assert [(p["provider"], p["home"]) for p in body["providers"]] == [
        ("claude", str(homes["claude"])),
        ("codex", str(homes["codex"])),
    ]
    states = {p["provider"]: [(a["name"], a["state"]) for a in p["agents"]] for p in body["providers"]}
    assert states["claude"] == [(n, "same" if n == names[0] else "new") for n in names]
    assert states["codex"] == [(n, "changed" if n == names[1] else "new") for n in names]

    expected = json.loads(ai.render_list_json(ai.list_agents(staging)))
    assert {k: v for k, v in body.items() if k != "warnings"} == expected
    assert _snapshot(root.parent) == before, "GET /agents wrote something"


def test_no_staging_directory_lists_every_provider_with_no_agents(root: pathlib.Path, homes: dict) -> None:
    resp = _get(root)
    assert resp.status_code == 200, resp.text
    assert [(p["provider"], p["agents"]) for p in resp.json()["providers"]] == [("claude", []), ("codex", [])]
    assert not (root / ai.STAGING_DIR).exists()
    assert not homes["claude"].exists() and not homes["codex"].exists()


def test_staging_path_that_is_a_file_is_refused_with_the_module_triple(root: pathlib.Path, homes: dict) -> None:
    staging = root / ai.STAGING_DIR
    staging.write_text("not a directory\n", encoding="utf-8")
    before = _snapshot(root.parent)

    resp = _get(root)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert set(body) == {"error", "message", "remedy", "warnings"}
    with pytest.raises(ai.AgentsUsageError) as raised:
        ai.list_agents(staging)
    assert (body["error"], body["message"], body["remedy"]) == (
        raised.value.error,
        raised.value.message,
        raised.value.remedy,
    )
    assert body["error"] == "agents_install.source_not_directory"
    assert body["warnings"] == []
    assert _snapshot(root.parent) == before, "GET /agents wrote something"


def test_staging_directory_without_a_manifest_lists_every_provider_with_no_agents(
    root: pathlib.Path, homes: dict
) -> None:
    (root / ai.STAGING_DIR).mkdir()
    resp = _get(root)
    assert resp.status_code == 200, resp.text
    assert [(p["provider"], p["agents"]) for p in resp.json()["providers"]] == [("claude", []), ("codex", [])]
    assert not homes["claude"].exists() and not homes["codex"].exists()


@pytest.mark.parametrize(
    "shape,key",
    [
        ("manifest-is-directory", "agents_install.manifest_unreadable"),
        ("beneath-file", "agents_install.source_beneath_file"),
        pytest.param(
            "unsearchable-root",
            "agents_install.source_unsearchable",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root searches a mode-0600 directory"),
        ),
        pytest.param(
            "unsearchable-home",
            "agents_install.home_unsearchable",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root searches a mode-000 directory"),
        ),
        pytest.param(
            "unreadable-installed-file",
            "agents_install.path_unreadable",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file"),
        ),
        pytest.param(
            "unreadable-staged-file",
            "agents_install.path_unreadable",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file"),
        ),
    ],
)
def test_unreadable_manifest_is_refused_with_the_module_triple_never_500(
    tmp_path: pathlib.Path,
    homes: dict,
    locked_dirs: list[pathlib.Path],
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    key: str,
) -> None:
    home_lock = tmp_path / "locked-home"
    if shape == "unsearchable-home":
        kanban_root = tmp_path / "kanban"
        staging = kanban_root / ai.STAGING_DIR
        staging.mkdir(parents=True)
        (staging / ai.MANIFEST_FILE).write_text("tester\n", encoding="utf-8")
        (staging / "tester.md").write_text("# tester\n", encoding="utf-8")
        (home_lock / "home").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home_lock / "home"))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home_lock / "home" / ".claude"))
    elif shape in ("unreadable-installed-file", "unreadable-staged-file"):
        kanban_root = tmp_path / "kanban"
        staging = kanban_root / ai.STAGING_DIR
        staging.mkdir(parents=True)
        (staging / ai.MANIFEST_FILE).write_text("tester\n", encoding="utf-8")
        (staging / "tester.md").write_text("# tester\n", encoding="utf-8")
        homes["claude"].mkdir(parents=True)
        (homes["claude"] / "tester.md").write_text("an operator edit\n", encoding="utf-8")
    elif shape == "unsearchable-root":
        kanban_root = tmp_path / "kanban"
        (kanban_root / ai.STAGING_DIR).mkdir(parents=True)
    elif shape == "beneath-file":
        blocker = tmp_path / "kanban-file"
        blocker.write_text("a regular file\n", encoding="utf-8")
        kanban_root = blocker / "kanban"
    else:
        kanban_root = tmp_path / "kanban"
        (kanban_root / ai.STAGING_DIR / ai.MANIFEST_FILE).mkdir(parents=True)
    staging = kanban_root / ai.STAGING_DIR
    before = _snapshot(tmp_path)
    if shape == "unsearchable-root":
        # Readable but not searchable: the snapshot above is taken first,
        # since nothing beneath the root can be stat'ed until it is unlocked.
        locked_dirs.append(kanban_root)
        kanban_root.chmod(0o600)
    elif shape == "unsearchable-home":
        locked_dirs.append(home_lock)
        home_lock.chmod(0)
    elif shape in ("unreadable-installed-file", "unreadable-staged-file"):
        # Locked after the snapshot, which reads every file's bytes.
        unreadable = (homes["claude"] if shape == "unreadable-installed-file" else staging) / "tester.md"
        locked_dirs.append(unreadable)
        unreadable.chmod(0)

    from pgai_agent_kanban.api.app import create_app
    from pgai_agent_kanban.api.config import ApiConfig

    app = create_app(ApiConfig(host="127.0.0.1", port=0, kanban_root=kanban_root))
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/agents")
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert set(body) == {"error", "message", "remedy", "warnings"}
    with pytest.raises(ai.AgentsUsageError) as raised:
        ai.list_agents(staging)
    assert (body["error"], body["message"], body["remedy"]) == (
        raised.value.error,
        raised.value.message,
        raised.value.remedy,
    )
    assert body["error"] == key
    assert body["warnings"] == []
    for path in locked_dirs:
        path.chmod(0o700)
    assert _snapshot(tmp_path) == before, "GET /agents wrote something"


def test_any_oserror_inside_the_listing_answers_422_path_unreadable_never_500(
    root: pathlib.Path, homes: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging = root / ai.STAGING_DIR
    staging.mkdir()
    (staging / ai.MANIFEST_FILE).write_text("tester\n", encoding="utf-8")
    (staging / "tester.md").write_text("# tester\n", encoding="utf-8")
    failing = homes["claude"] / "tester.md"

    def compare_raising(source, installed):
        raise OSError(errno.EIO, "Input/output error", str(failing))

    monkeypatch.setattr(ai, "compare_agent_file", compare_raising)

    from pgai_agent_kanban.api.app import create_app
    from pgai_agent_kanban.api.config import ApiConfig

    app = create_app(ApiConfig(host="127.0.0.1", port=0, kanban_root=root))
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/agents")
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert set(body) == {"error", "message", "remedy", "warnings"}
    assert body["error"] == "agents_install.path_unreadable"
    assert str(failing) in body["message"] and "Input/output error" in body["message"]
    assert body["remedy"] == f"ls -ld {shlex.quote(str(failing))}"
    assert body["warnings"] == []


def test_unknown_query_parameter_is_a_warning(root: pathlib.Path, homes: dict) -> None:
    resp = _get(root, "/agents?bogus=1")
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["warnings"]) == 1 and "bogus" in resp.json()["warnings"][0]
