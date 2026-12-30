"""Tests of tests/fixtures/dashboard_host.py."""

from __future__ import annotations

import pytest

from tests.fixtures.dashboard_host import DEFAULT_SESSION, ROOT_STAMP, Host, host_fixture  # noqa: F401

pytestmark = pytest.mark.rule("TEST-29")


def test_the_dashboard_scripts_reach_the_hosts_own_server_and_install(host: Host):
    host.session_of(str(host.root))
    assert host.sessions() == [DEFAULT_SESSION]
    assert host.tmux("show-options", "-qv", "-t", f"={DEFAULT_SESSION}:", ROOT_STAMP).strip() == str(host.root)

    done = host.dashboard("kill.sh")

    assert done.returncode == 0, done.stderr
    assert host.sessions() == []
    assert "kill-session" in host.tmux_verbs()


def test_an_attach_is_recorded_and_answered_without_a_terminal(host: Host):
    host.session_of(None, "board")

    done = host.dashboard("attach.sh --session board")

    assert done.returncode == 0, done.stderr
    assert "attach-session" in host.tmux_verbs()
