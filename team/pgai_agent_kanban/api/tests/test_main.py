"""
test_main.py — the API entrypoint's bind-address resolution and start-up checks.

``pgai_agent_kanban.api.main.main`` reads kanban.cfg ``[api]`` and hands
uvicorn the address to bind.  Every test here replaces ``uvicorn.run`` with a
recorder, so no socket is opened and no server is started: the resolved
address is checked in process.

Covers:
  - the default config binds the configured loopback host and prints nothing;
  - a non-loopback host is refused while localhost_only is true, naming the
    host and the key that widens the bind;
  - localhost_only = false binds 0.0.0.0 when host is a loopback address, the
    configured host when it is not, and prints the no-authentication warning;
  - an unrecognised localhost_only value keeps the loopback bind.
"""

from __future__ import annotations

import pathlib

import pytest


def _write_api_cfg(root: pathlib.Path, body: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "kanban.cfg").write_text(f"[api]\n{body}", encoding="utf-8")


@pytest.fixture
def run_main(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """Return a callable that runs main() against an [api] body and returns uvicorn.run's kwargs.

    The kanban root is a throwaway directory; ``uvicorn.run`` is replaced so
    nothing listens.  Returns None when main() exited before reaching it.
    """
    from pgai_agent_kanban.api import main as main_module

    root = tmp_path / "kanban_root"
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.delenv("PGAI_API_PORT", raising=False)
    monkeypatch.chdir(tmp_path)
    calls: list[dict] = []
    monkeypatch.setattr(main_module.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))

    def _run(api_body: str) -> dict | None:
        _write_api_cfg(root, api_body)
        main_module.main()
        return calls[-1] if calls else None

    return _run


def test_default_config_binds_loopback_and_warns_nothing(run_main, capsys: pytest.CaptureFixture[str]) -> None:
    kwargs = run_main("host = 127.0.0.1\nport = 8300\n")
    assert kwargs is not None
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8300
    assert "WARNING" not in capsys.readouterr().err


def test_empty_api_section_binds_the_default_loopback_host(run_main) -> None:
    kwargs = run_main("")
    assert kwargs is not None and kwargs["host"] == "127.0.0.1"


def test_non_loopback_host_refused_while_localhost_only(run_main, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        run_main("host = 0.0.0.0\n")
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Refusing to start" in err and "'0.0.0.0'" in err
    assert "localhost_only = false" in err


@pytest.mark.parametrize(
    ("host", "expected_bind"),
    [("127.0.0.1", "0.0.0.0"), ("localhost", "0.0.0.0"), ("192.168.1.20", "192.168.1.20")],
)
def test_localhost_only_false_binds_beyond_loopback_and_warns(
    run_main, capsys: pytest.CaptureFixture[str], host: str, expected_bind: str
) -> None:
    kwargs = run_main(f"host = {host}\nport = 8311\nlocalhost_only = false\n")
    assert kwargs is not None
    assert kwargs["host"] == expected_bind
    err = capsys.readouterr().err
    warnings = [line for line in err.splitlines() if line.startswith("WARNING")]
    assert len(warnings) == 1, err
    assert f"{expected_bind}:8311" in warnings[0]
    assert "no authentication" in warnings[0]


def test_unrecognised_localhost_only_keeps_loopback(run_main, capsys: pytest.CaptureFixture[str]) -> None:
    kwargs = run_main("localhost_only = maybe\n")
    assert kwargs is not None and kwargs["host"] == "127.0.0.1"
    err = capsys.readouterr().err
    assert "localhost_only = 'maybe'" in err
    assert "no authentication" not in err
