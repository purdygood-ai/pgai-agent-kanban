"""
test_provider_install.py — pgai_agent_kanban.lib.provider_install, the
helpers the agent-file and skill installers share.

Coverage:
  - absolute_path makes a relative path absolute against the working
    directory and keeps a symlink unresolved.
  - providers_missing_cli names exactly the providers with no binary on the
    given PATH, in input order.
  - render_list_json prints a listing's to_dict with keys sorted, two-space
    indent and one trailing newline.
  - emit_usage prints the dual-channel block on stderr and returns 2, for
    both installers' usage-error classes.
  - oserror_refusal turns an OSError into the caller's usage error naming
    the reported path (else the fallback, made absolute) and passes a usage
    error raised inside it through unchanged.
  - The remedy oserror_refusal and unsearchable_refusal print on stderr for
    a real directory whose name holds the byte 0xff runs in bash on that
    directory (skipped where the file system refuses such a name).
  - Both installers expose the shared helpers under their old names.
"""

from __future__ import annotations

import errno
import io
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib import agents_install, provider_install, skills_install
from pgai_agent_kanban.lib.error_contract import parse_error_contract


def test_absolute_path_joins_the_working_directory_and_keeps_symlinks(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    monkeypatch.chdir(tmp_path)
    assert provider_install.absolute_path("link/x") == tmp_path / "link" / "x"
    assert provider_install.absolute_path(tmp_path / "a" / ".." / "b") == tmp_path / "b"


def test_providers_missing_cli_names_providers_without_a_binary_in_order(tmp_path: pathlib.Path) -> None:
    binary = tmp_path / "codex"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    missing = provider_install.providers_missing_cli(["claude", "codex", "gemini"], path=str(tmp_path))
    assert missing == ["claude", "gemini"]


class _Listing:
    def to_dict(self) -> dict:
        return {"zeta": [1], "alpha": {"b": 2, "a": 1}}


def test_render_list_json_sorts_keys_indents_two_and_ends_with_a_newline() -> None:
    assert provider_install.render_list_json(_Listing()) == (
        '{\n  "alpha": {\n    "a": 1,\n    "b": 2\n  },\n  "zeta": [\n    1\n  ]\n}\n'
    )


@pytest.mark.parametrize("error_class", [agents_install.AgentsUsageError, skills_install.SkillsUsageError])
def test_emit_usage_prints_the_contract_on_stderr_and_returns_2(error_class, capsys) -> None:
    exc = error_class("installer.bad_request", "the request names nothing to list.", "ls -ld /tmp")
    assert provider_install.emit_usage(exc) == provider_install.EXIT_USAGE == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    contract = parse_error_contract(captured.err)
    assert contract["error"] == "installer.bad_request"
    assert contract["message"] == "the request names nothing to list."
    assert contract["remedy"] == "ls -ld /tmp"


@pytest.mark.parametrize("error_class", [agents_install.AgentsUsageError, skills_install.SkillsUsageError])
@pytest.mark.parametrize(
    "filename,named,remedy",
    [("/srv/a b/x.md", "/srv/a b/x.md", "ls -ld '/srv/a b/x.md'"), (None, "/srv/staging", "ls -ld /srv/staging")],
    ids=["reported", "fallback"],
)
def test_oserror_refusal_converts_an_oserror_into_the_usage_error(error_class, filename, named, remedy) -> None:
    with pytest.raises(error_class) as caught:
        with provider_install.oserror_refusal(error_class, "installer.path_unreadable", "/srv/staging", "nothing"):
            raise OSError(errno.EACCES, "Permission denied", filename)
    assert caught.value.error == "installer.path_unreadable"
    assert caught.value.message == f"{named} could not be read (Permission denied), so nothing."
    assert caught.value.remedy == remedy
    assert isinstance(caught.value.__cause__, OSError)


def _non_utf8_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """A real directory under *tmp_path* whose name holds the byte 0xff,
    as Python sees it (the byte decoded to a surrogate); skips where the
    file system refuses a name that is not valid UTF-8."""
    raw = os.path.join(os.fsencode(tmp_path), b"bad\xff dir")
    try:
        os.mkdir(raw)
    except OSError as exc:
        pytest.skip(f"this file system refuses a file name that is not valid UTF-8 ({exc.strerror})")
    return pathlib.Path(os.fsdecode(raw))


def _printed_remedy(exc, monkeypatch: pytest.MonkeyPatch) -> bytes:
    """Print *exc* through emit_usage onto a stand-in for stderr that
    encodes as the real one does (``backslashreplace``), and return the
    remedy as the bytes a reader would paste."""
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="utf-8", errors="backslashreplace")
    monkeypatch.setattr(sys, "stderr", stream)
    assert provider_install.emit_usage(exc) == provider_install.EXIT_USAGE
    stream.flush()
    contract = parse_error_contract(buffer.getvalue().decode("utf-8"))
    assert contract is not None, buffer.getvalue()
    return contract["remedy"].encode("utf-8")


def _run_in_bash(remedy: bytes, cwd: pathlib.Path) -> subprocess.CompletedProcess:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not on PATH, so a printed remedy cannot be run")
    return subprocess.run([bash, "-c", remedy], cwd=cwd, capture_output=True, timeout=30)


@pytest.mark.parametrize("error_class", [agents_install.AgentsUsageError, skills_install.SkillsUsageError])
def test_oserror_refusal_remedy_for_a_non_utf8_path_runs_on_the_real_path(
    error_class, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = _non_utf8_dir(tmp_path)
    with pytest.raises(error_class) as caught:
        with provider_install.oserror_refusal(error_class, "installer.path_unreadable", "/srv/staging", "nothing"):
            raise OSError(errno.EACCES, "Permission denied", str(bad))
    remedy = _printed_remedy(caught.value, monkeypatch)
    assert b"\\udcff" not in remedy
    assert remedy == b"ls -ld $'" + os.fsencode(bad).replace(b"\xff", b"\\xff") + b"'"
    ran = _run_in_bash(remedy, tmp_path)
    assert ran.returncode == 0, ran.stderr
    assert os.fsencode(bad) in ran.stdout


@pytest.mark.parametrize("error_class", [agents_install.AgentsUsageError, skills_install.SkillsUsageError])
def test_unsearchable_refusal_remedy_for_a_non_utf8_path_runs_on_the_real_path(
    error_class, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = _non_utf8_dir(tmp_path)
    refusal = provider_install.unsearchable_refusal(error_class, "installer.unsearchable", "the source", "nothing")
    exc = refusal(OSError(errno.EACCES, "Permission denied"), bad)
    remedy = _printed_remedy(exc, monkeypatch)
    assert b"\\udcff" not in remedy
    ran = _run_in_bash(remedy, tmp_path)
    assert ran.returncode == 0, ran.stderr
    assert os.fsencode(bad) in ran.stdout


@pytest.mark.parametrize("error_class", [agents_install.AgentsUsageError, skills_install.SkillsUsageError])
def test_oserror_refusal_passes_a_usage_error_through_unchanged(error_class) -> None:
    original = error_class("installer.unknown_provider", "no such provider.", "ls -ld /tmp")
    with pytest.raises(error_class) as caught:
        with provider_install.oserror_refusal(error_class, "installer.path_unreadable", "/srv/staging", "nothing"):
            raise original
    assert caught.value is original


@pytest.mark.parametrize("module", [agents_install, skills_install])
@pytest.mark.parametrize("name", ["providers_missing_cli", "render_list_json"])
def test_installers_expose_the_shared_helpers_under_their_names(module, name) -> None:
    assert getattr(module, name) is getattr(provider_install, name)
    assert name in module.__all__
    assert module.EXIT_USAGE == provider_install.EXIT_USAGE


def test_absolute_path_of_an_absolute_path_is_unchanged() -> None:
    assert provider_install.absolute_path(os.sep) == pathlib.Path(os.sep)
