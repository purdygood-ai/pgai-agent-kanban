"""
test_agents_install.py — pgai_agent_kanban.lib.agents_install, the listing and
post-deploy check behind install-agents.sh and GET /agents.

Coverage:
  - read_manifest_names applies the deploy_read_names rule.
  - list_agents: manifest order, only names whose file is staged, states
    new / same / changed, home overrides, excluded providers, a missing
    staging directory or manifest, a staging path that is not a directory,
    one beneath a regular file or a directory that cannot be searched, a
    manifest that is a directory or not UTF-8, a provider agent home that
    cannot be searched (refused through the module, list and check), any
    other OSError inside the listing -- injected, or a staged or installed
    agent file that cannot be read -- refused as
    agents_install.path_unreadable naming the reported path (the staging
    path when none is reported), an unknown provider.
  - check: exit 0 when current, 3 for a changed file left without --force
    (with --dry-run too), 1 for a file the deploy should have written, and
    the rendered outcome and plan words.
  - The module runs by file path.

Every test works in tmp_path with explicit homes; nothing reads or writes
the real ~/.claude or ~/.codex.
"""

from __future__ import annotations

import errno
import os
import pathlib
import shlex
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib import agents_install as ai
from pgai_agent_kanban.lib.error_contract import parse_error_contract

_MODULE_FILE = pathlib.Path(ai.__file__).resolve()


@pytest.fixture
def staged(tmp_path: pathlib.Path) -> pathlib.Path:
    """A staging directory with three listed agents, one not staged."""
    staging = tmp_path / "subagents"
    staging.mkdir()
    (staging / ai.MANIFEST_FILE).write_text("# agents\n  beta  \n\nalpha # trailing\nghost\n", encoding="utf-8")
    for name in ("alpha", "beta"):
        (staging / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    return staging


def _homes(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    return {"claude": tmp_path / "claude-home", "codex": tmp_path / "codex-home"}


def _home_args(tmp_path: pathlib.Path) -> list[str]:
    h = _homes(tmp_path)
    return ["--claude-home", str(h["claude"]), "--codex-home", str(h["codex"])]


def test_read_manifest_names_strips_comments_and_blanks(staged: pathlib.Path, tmp_path: pathlib.Path) -> None:
    assert ai.read_manifest_names(staged / ai.MANIFEST_FILE) == ["beta", "alpha", "ghost"]
    assert ai.read_manifest_names(tmp_path / "absent.txt") == []


def test_list_agents_reports_each_staged_file_per_provider(staged: pathlib.Path, tmp_path: pathlib.Path) -> None:
    homes = _homes(tmp_path)
    homes["claude"].mkdir()
    (homes["claude"] / "beta.md").write_bytes((staged / "beta.md").read_bytes())
    (homes["claude"] / "alpha.md").write_text("edited\n", encoding="utf-8")

    listing = ai.list_agents(staged, homes=homes)
    assert listing.to_dict() == {
        "providers": [
            {
                "agents": [{"name": "beta", "state": "same"}, {"name": "alpha", "state": "changed"}],
                "home": str(homes["claude"]),
                "provider": "claude",
            },
            {
                "agents": [{"name": "beta", "state": "new"}, {"name": "alpha", "state": "new"}],
                "home": str(homes["codex"]),
                "provider": "codex",
            },
        ],
        "source": str(staged),
    }
    assert [p.provider for p in ai.list_agents(staged, homes=homes, exclude=["claude"]).providers] == ["codex"]
    assert [p.provider for p in ai.list_agents(staged, provider="codex", homes=homes).providers] == ["codex"]


def test_default_homes_follow_the_provider_home_rule(staged: pathlib.Path, tmp_path: pathlib.Path) -> None:
    env = {"HOME": str(tmp_path / "h"), "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}
    homes = {p.provider: p.home for p in ai.list_agents(staged, env=env).providers}
    assert homes == {"claude": tmp_path / "cfg" / "agents", "codex": tmp_path / "h" / ".codex" / "agents"}


def test_missing_staging_directory_lists_no_agents(tmp_path: pathlib.Path) -> None:
    listing = ai.list_agents(tmp_path / "absent", homes=_homes(tmp_path))
    assert [(p.provider, p.entries) for p in listing.providers] == [("claude", ()), ("codex", ())]
    assert ai.render_list_text(listing)[1] == f"  (no agents staged in {tmp_path / 'absent'})"


def test_staging_path_that_is_a_regular_file_is_a_usage_error(tmp_path: pathlib.Path) -> None:
    staging = tmp_path / "subagents"
    staging.write_text("not a directory\n", encoding="utf-8")
    with pytest.raises(ai.AgentsUsageError) as exc:
        ai.list_agents(staging, homes=_homes(tmp_path))
    assert exc.value.error == "agents_install.source_not_directory"
    assert str(staging) in exc.value.message
    assert exc.value.remedy == f"ls -ld {staging}"


@pytest.mark.parametrize("verb", ["list", "check"])
def test_list_of_a_regular_file_refuses_with_the_contract_and_no_traceback(tmp_path: pathlib.Path, verb: str) -> None:
    staging = tmp_path / "subagents"
    staging.write_text("not a directory\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(_MODULE_FILE), verb, "--dir", str(staging), *_home_args(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == ai.EXIT_USAGE
    assert "Traceback" not in result.stderr
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "agents_install.source_not_directory"
    assert str(staging) in contract["message"]
    assert result.stdout == ""


def test_staging_directory_without_a_manifest_lists_no_agents(tmp_path: pathlib.Path) -> None:
    staging = tmp_path / "subagents"
    staging.mkdir()
    (staging / "alpha.md").write_text("# alpha\n", encoding="utf-8")
    listing = ai.list_agents(staging, homes=_homes(tmp_path))
    assert [(p.provider, p.entries) for p in listing.providers] == [("claude", ()), ("codex", ())]
    for verb in ("list", "check"):
        assert ai.main([verb, "--dir", str(staging), *_home_args(tmp_path)]) == ai.EXIT_OK


@pytest.fixture
def locked_dirs():
    """Directories a test locks with chmod; each is made searchable again at
    teardown so tmp_path can be removed."""
    locked: list[pathlib.Path] = []
    yield locked
    for path in locked:
        path.chmod(0o700)


def _unreadable_staging(
    tmp_path: pathlib.Path, shape: str, locked: list[pathlib.Path]
) -> tuple[pathlib.Path, str, pathlib.Path]:
    """Build a staging path whose manifest, or whose staged agent's copy in
    the claude home of :func:`_homes`, cannot be read in *shape*; return it,
    the refusal's error key and the path its message and remedy name. A
    directory the shape locks is appended to *locked*."""
    if shape == "unsearchable-home":
        staging = tmp_path / "subagents"
        staging.mkdir()
        (staging / ai.MANIFEST_FILE).write_text("alpha\n", encoding="utf-8")
        (staging / "alpha.md").write_text("# alpha\n", encoding="utf-8")
        blocker = _homes(tmp_path)["claude"]
        blocker.mkdir()
        locked.append(blocker)
        blocker.chmod(0)
        return staging, "agents_install.home_unsearchable", blocker
    if shape == "unsearchable-ancestor":
        blocker = tmp_path / "locked"
        (blocker / "inner").mkdir(parents=True)
        locked.append(blocker)
        blocker.chmod(0)
        return blocker / "inner", "agents_install.source_unsearchable", blocker
    if shape == "beneath-file":
        blocker = tmp_path / "notadir"
        blocker.write_text("a regular file\n", encoding="utf-8")
        return blocker / "sub", "agents_install.source_beneath_file", blocker
    staging = tmp_path / "subagents"
    staging.mkdir()
    manifest = staging / ai.MANIFEST_FILE
    if shape == "manifest-is-directory":
        manifest.mkdir()
    else:
        manifest.write_bytes(b"\xff\xfe not utf-8\n")
    return staging, "agents_install.manifest_unreadable", manifest


_UNREADABLE_SHAPES = [
    "manifest-is-directory",
    "beneath-file",
    "manifest-not-utf8",
    pytest.param(
        "unsearchable-ancestor",
        marks=pytest.mark.skipif(os.geteuid() == 0, reason="root searches a mode-000 directory"),
    ),
    pytest.param(
        "unsearchable-home",
        marks=pytest.mark.skipif(os.geteuid() == 0, reason="root searches a mode-000 directory"),
    ),
]


@pytest.mark.parametrize("shape", _UNREADABLE_SHAPES)
def test_unreadable_manifest_is_a_usage_error(
    tmp_path: pathlib.Path, locked_dirs: list[pathlib.Path], shape: str
) -> None:
    staging, key, named = _unreadable_staging(tmp_path, shape, locked_dirs)
    with pytest.raises(ai.AgentsUsageError) as exc:
        ai.list_agents(staging, homes=_homes(tmp_path))
    assert exc.value.error == key
    assert str(named) in exc.value.message
    assert exc.value.remedy == f"ls -ld {named}"
    assert str(staging) in exc.value.message


@pytest.mark.parametrize("shape", _UNREADABLE_SHAPES)
@pytest.mark.parametrize("verb", ["list", "check"])
def test_list_of_an_unreadable_manifest_refuses_with_the_contract_and_no_traceback(
    tmp_path: pathlib.Path, locked_dirs: list[pathlib.Path], verb: str, shape: str
) -> None:
    staging, key, named = _unreadable_staging(tmp_path, shape, locked_dirs)
    result = subprocess.run(
        [sys.executable, str(_MODULE_FILE), verb, "--dir", str(staging), *_home_args(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == ai.EXIT_USAGE
    assert "Traceback" not in result.stderr
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == key
    assert str(named) in contract["message"]
    assert contract["remedy"] == f"ls -ld {named}"
    assert str(staging) in contract["message"]
    assert result.stdout == ""


@pytest.mark.parametrize("reported", ["path", "none"])
def test_any_oserror_inside_the_listing_is_the_path_unreadable_refusal(
    staged: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, reported: str
) -> None:
    failing = tmp_path / "home copy's" / "alpha.md"

    def compare_raising(source, installed):
        if reported == "none":
            raise OSError(errno.EIO, "Input/output error")
        raise OSError(errno.EIO, "Input/output error", str(failing))

    monkeypatch.setattr(ai, "compare_agent_file", compare_raising)
    named = failing if reported == "path" else staged
    with pytest.raises(ai.AgentsUsageError) as exc:
        ai.list_agents(staged, homes=_homes(tmp_path))
    assert exc.value.error == "agents_install.path_unreadable"
    assert str(named) in exc.value.message and "Input/output error" in exc.value.message
    assert exc.value.remedy == f"ls -ld {shlex.quote(str(named))}"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
@pytest.mark.parametrize("locked", ["installed", "staged"])
@pytest.mark.parametrize("verb", ["list", "check"])
def test_list_of_an_agent_file_that_cannot_be_read_refuses_with_the_contract_and_no_traceback(
    staged: pathlib.Path, tmp_path: pathlib.Path, locked_dirs: list[pathlib.Path], verb: str, locked: str
) -> None:
    home = _homes(tmp_path)["claude"]
    home.mkdir()
    (home / "alpha.md").write_text("edited\n", encoding="utf-8")
    named = home / "alpha.md" if locked == "installed" else staged / "alpha.md"
    locked_dirs.append(named)
    named.chmod(0)
    result = subprocess.run(
        [sys.executable, str(_MODULE_FILE), verb, "--dir", str(staged), *_home_args(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == ai.EXIT_USAGE, result.stderr
    assert "Traceback" not in result.stderr
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "agents_install.path_unreadable"
    assert str(named) in contract["message"]
    assert contract["remedy"] == f"ls -ld {shlex.quote(str(named))}"
    assert result.stdout == ""


def test_unknown_provider_is_a_usage_error(staged: pathlib.Path, tmp_path: pathlib.Path) -> None:
    with pytest.raises(ai.AgentsUsageError) as exc:
        ai.list_agents(staged, provider="gemini")
    assert exc.value.error == "agents_install.unknown_provider"


@pytest.mark.parametrize(
    "state_setup,flags,code,word",
    [
        ("current", [], ai.EXIT_OK, "beta: current"),
        ("edited", [], ai.EXIT_CHANGED_LEFT, "alpha: changed, left as is"),
        ("edited", ["--dry-run"], ai.EXIT_CHANGED_LEFT, "alpha: changed, would leave as is"),
        ("edited", ["--dry-run", "--force"], ai.EXIT_OK, "alpha: would overwrite"),
        ("edited", ["--force"], ai.EXIT_NOT_WRITTEN, "alpha: not written"),
        ("empty", ["--dry-run"], ai.EXIT_OK, "alpha: would install"),
        ("empty", [], ai.EXIT_NOT_WRITTEN, "alpha: not written"),
    ],
    ids=["current", "changed-left", "dry-run-predicts-left", "dry-run-force", "force-not-written", "plan", "missing"],
)
def test_check_reports_the_outcome_and_exits_by_what_was_left(
    staged: pathlib.Path,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    state_setup: str,
    flags: list[str],
    code: int,
    word: str,
) -> None:
    home = _homes(tmp_path)["claude"]
    if state_setup != "empty":
        home.mkdir()
        for name in ("alpha", "beta"):
            (home / f"{name}.md").write_bytes((staged / f"{name}.md").read_bytes())
    if state_setup == "edited":
        (home / "alpha.md").write_text("edited\n", encoding="utf-8")

    argv = ["check", "--dir", str(staged), "--provider", "claude", *_home_args(tmp_path), *flags]
    assert ai.main([*argv, "--rerun-command", "redeploy"]) == code
    out = capsys.readouterr()
    assert f"  {word}" in out.out.splitlines()
    contract = parse_error_contract(out.err)
    if code == ai.EXIT_CHANGED_LEFT:
        assert contract is not None and contract["error"] == "agents_install.changed_left"
        assert contract["remedy"] == "redeploy --force"
    elif code == ai.EXIT_NOT_WRITTEN:
        assert contract is not None and contract["error"] == "agents_install.not_written"
    else:
        assert contract is None


def test_module_runs_by_file_path(staged: pathlib.Path, tmp_path: pathlib.Path) -> None:
    result = subprocess.run(
        [sys.executable, str(_MODULE_FILE), "list", "--json", "--dir", str(staged), *_home_args(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert '"name": "beta"' in result.stdout
