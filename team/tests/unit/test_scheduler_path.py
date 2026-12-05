"""
test_scheduler_path.py
======================
Interface tests for pgai_agent_kanban.ops.scheduler_path: the PATH the
kanban's scheduled wakes run with.

Coverage:
  - crontab: the managed block's PATH= line for the root, shell-env sourced
    over it; cron's default /usr/bin:/bin when the crontab sets no PATH=;
    a job line for another root does not count.
  - bundled scheduler: a running pseudocron.py whose environment names the
    root gives its PATH, pseudocron.env's PATH laid over it; pseudocron.env
    alone when none runs; neither gives the reason.
  - neither scheduler: the reason names the missing pseudocron.cfg.
  - shell_env_remedy names the tool's folder.

The crontab is a stand-in script named by PGAI_CRONTAB_CMD and the process
table a fake /proc under tmp_path; nothing reads the host's crontab or
processes. Every kanban root is a sandbox under tmp_path.
"""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.ops import scheduler_path as sp


def _root(tmp_path: pathlib.Path, shell_env: str | None = None) -> pathlib.Path:
    root = tmp_path / "root"
    root.mkdir()
    if shell_env is not None:
        (root / "shell-env").write_text(shell_env, encoding="utf-8")
    return root


def _crontab(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    tab = tmp_path / "crontab.txt"
    tab.write_text(text, encoding="utf-8")
    stand_in = tmp_path / "crontab-stand-in"
    stand_in.write_text(f"#!/bin/bash\n[[ $1 == -l ]] && cat '{tab}'\n", encoding="utf-8")
    stand_in.chmod(0o755)
    monkeypatch.setenv("PGAI_CRONTAB_CMD", str(stand_in))


def _job(root: pathlib.Path) -> str:
    return f"*/5 * * * * {root.resolve()}/scripts/wake-batch.sh --agent=pm\n"


def _fake_proc(tmp_path: pathlib.Path, pid: int, cmdline: list[str], environ: dict[str, str]) -> pathlib.Path:
    proc = tmp_path / "proc"
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    (entry / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in cmdline) + b"\0")
    (entry / "environ").write_bytes(b"".join(f"{k}={v}\0".encode() for k, v in environ.items()))
    return proc


def test_the_crontab_path_line_with_shell_env_sourced_over_it(tmp_path, monkeypatch) -> None:
    root = _root(tmp_path, 'export PATH="/opt/extra:$PATH"\n')
    _crontab(tmp_path, monkeypatch, f"PATH=/srv/bin:/usr/bin\n{_job(root)}")

    found = sp.read_scheduler_path(root)

    assert (found.path, found.source, found.reason) == ("/opt/extra:/srv/bin:/usr/bin", sp.SOURCE_CRONTAB, "")


def test_a_crontab_with_no_path_line_gives_cron_default(tmp_path, monkeypatch) -> None:
    root = _root(tmp_path)
    _crontab(tmp_path, monkeypatch, _job(root))
    assert sp.read_scheduler_path(root).path == "/usr/bin:/bin"


def test_a_job_line_for_another_root_does_not_count(tmp_path, monkeypatch) -> None:
    root = _root(tmp_path)
    _crontab(tmp_path, monkeypatch, "PATH=/srv/bin\n*/5 * * * * /elsewhere/scripts/wake-batch.sh\n")

    found = sp.read_scheduler_path(root)

    assert found.path is None and not found.readable
    assert found.reason.startswith(f"no crontab job runs {root}/scripts/ and no bundled scheduler is configured")
    assert found.which("bash") is None


def test_a_running_bundled_scheduler_gives_its_path_under_pseudocron_env(tmp_path, monkeypatch) -> None:
    root = _root(tmp_path)
    _crontab(tmp_path, monkeypatch, "")
    (root / "pseudocron.cfg").write_text("0 scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")
    proc = _fake_proc(
        tmp_path,
        4242,
        ["python3", f"{root}/scripts/pseudocron.py"],
        {"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PATH": "/launch/bin:/usr/bin"},
    )

    found = sp.read_scheduler_path(root, proc_root=proc)
    assert (found.path, found.source) == ("/launch/bin:/usr/bin", sp.SOURCE_BUNDLED)

    (root / "pseudocron.env").write_text('export PATH="/from/env/file:/bin"\n', encoding="utf-8")
    assert sp.read_scheduler_path(root, proc_root=proc).path == "/from/env/file:/bin"


def test_a_bundled_scheduler_neither_running_nor_given_a_path_is_not_read(tmp_path, monkeypatch) -> None:
    root = _root(tmp_path)
    _crontab(tmp_path, monkeypatch, "")
    (root / "pseudocron.cfg").write_text("0 scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")
    other_root = _fake_proc(
        tmp_path, 7, ["python3", "pseudocron.py"], {"PGAI_AGENT_KANBAN_ROOT_PATH": "/other", "PATH": "/x"}
    )

    found = sp.read_scheduler_path(root, proc_root=other_root)

    assert found.path is None
    assert "the bundled scheduler is configured but not running" in found.reason


def test_which_looks_the_tool_up_on_the_read_path(tmp_path) -> None:
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "codex").write_text("#!/bin/sh\n", encoding="utf-8")
    (folder / "codex").chmod(0o755)
    found = sp.SchedulerPath(f"/nowhere:{folder}", sp.SOURCE_CRONTAB)
    assert found.which("codex") == str(folder / "codex")
    assert found.which("claude") is None


def test_shell_env_remedy_names_the_tools_folder() -> None:
    assert sp.shell_env_remedy("/opt/codex/bin/codex") == 'export PATH="/opt/codex/bin:$PATH"'
