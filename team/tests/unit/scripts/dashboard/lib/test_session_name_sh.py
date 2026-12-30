"""Tests of ``scripts/dashboard/lib/session_name.sh``: the one session the four dashboard scripts act on."""

from __future__ import annotations

import dataclasses
import pathlib

import pytest

from tests.fixtures.dashboard_render_fixture import build_dashboard_project_root
from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

NAME = "pgai-kanban-dashboard"  # the documented default
LONGER_NAME = f"{NAME}-old"
#: The tmux verbs that act on a session the script did not make.
ACTING_VERBS = {"attach-session", "switch-client", "detach-client", "kill-session"}


@dataclasses.dataclass(frozen=True)
class Install:
    """One install and the test's own tmux server, which its dashboard scripts reach."""

    root: pathlib.Path
    server: PrivateTmux
    shims: RecordingShims

    def run(self, script: str) -> BashResult:
        """Run ``scripts/dashboard/<script>.sh`` as this install."""
        env = build_scrubbed_env(
            home_dir=self.root.parent,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                **self.server.env,
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.root.parent / "temp"),
            },
        )
        return run_bash(self.root.parent, f"bash scripts/dashboard/{script}.sh", base_env=env)

    def tmux(self, *args: str) -> str:
        done = self.server.run(*args, default_socket=True)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def start_session(self, name: str, *, finished: bool = True) -> None:
        """Start a dashboard session; an unfinished one lacks the mark of a complete build."""
        self.tmux("new-session", "-d", "-s", name, "exec cat")
        self.tmux("set-option", "-t", f"={name}:", "@pgai_dashboard", "1")
        if finished:
            self.tmux("set-option", "-t", f"={name}:", "@pgai_build_complete", "1")

    def sessions(self) -> list[str]:
        return self.tmux("list-sessions", "-F", "#{session_name}").split()

    def acting_calls(self) -> list[list[str]]:
        """Each tmux call of the scripts that acts on an existing session."""
        return [args for name, args in self.shims.calls if name == "tmux" and ACTING_VERBS & set(args)]

    def server_wide_state(self) -> str:
        """What one session shares with every other on the server: options, hooks, environment and keys."""
        reads = (
            ("show-options", "-s"),
            ("show-options", "-g"),
            ("show-options", "-g", "-w"),
            ("show-hooks", "-g"),
            ("show-environment", "-g"),
            ("list-keys",),
        )
        return "\n".join(self.tmux(*read) for read in reads)


@pytest.fixture
def install(tmp_path: pathlib.Path, private_tmux: PrivateTmux, recording_shims: RecordingShims) -> Install:
    # The scripts' tmux: an attach has no terminal here and a build is not wanted, so both are only recorded.
    body = f'case "$1" in attach-session) exit 0 ;; new-session) exit 1 ;; esac\nexec {private_tmux.tmux} "$@"'
    recording_shims.add("tmux", body=body)
    root = build_dashboard_project_root(tmp_path, project_name="demo", dev_tree_mode="unconfigured").kanban_root
    return Install(root, private_tmux, recording_shims)


@pytest.mark.rule("DASH-07")
@pytest.mark.parametrize("script", ["create", "attach", "detach", "kill"])
def test_a_session_whose_name_only_starts_with_the_dashboards_is_never_acted_on(install: Install, script: str):
    install.start_session(LONGER_NAME)

    done = install.run(script)

    assert install.acting_calls() == [], done.stdout + done.stderr
    assert install.sessions() == [LONGER_NAME]
    # For create.sh there is no session of its own yet, so it goes on to build one.
    built = any(name == "tmux" and args[0] == "new-session" for name, args in install.shims.calls)
    assert built == (script == "create"), done.stdout + done.stderr


@pytest.mark.rule("DASH-07")
@pytest.mark.parametrize("script", ["create", "attach", "detach", "kill"])
def test_the_session_with_the_exact_name_is_the_one_acted_on(install: Install, script: str):
    install.start_session(LONGER_NAME)
    install.start_session(NAME)

    done = install.run(script)

    assert done.returncode == 0, done.stderr
    [call] = install.acting_calls()
    expected_verb = {"create": "attach-session", "detach": "detach-client", "kill": "kill-session"}
    assert call[0] == expected_verb.get(script, "attach-session")
    assert install.sessions() == ([LONGER_NAME] if script == "kill" else [NAME, LONGER_NAME])


@pytest.mark.rule("DASH-07")
def test_killing_one_dashboard_changes_nothing_the_other_sessions_share(install: Install):
    install.start_session(LONGER_NAME)
    install.start_session(NAME)
    before = install.server_wide_state()

    done = install.run("kill")

    assert done.returncode == 0, done.stderr
    assert install.sessions() == [LONGER_NAME]
    assert install.server_wide_state() == before


@pytest.mark.rule("DASH-07")
def test_building_a_dashboard_leaves_the_terminal_type_of_other_sessions(install: Install):
    install.start_session("theirs")
    install.tmux("set-option", "-s", "default-terminal", "screen-256color")
    # The build stops at the last of its session's options, before it starts a pane or a background loop.
    body = f'[[ "$*" == *"status-format[2]"* ]] && exit 1\nexec {install.server.tmux} "$@"'
    install.shims.add("tmux", body=body)

    install.run("create")

    if install.sessions() != [NAME, "theirs"]:
        pytest.fail("create.sh made no session, so it proves nothing")
    assert install.tmux("show-options", "-s", "-v", "default-terminal").strip() == "screen-256color"


@pytest.mark.rule("DASH-07")
def test_create_does_not_attach_to_a_half_built_session(install: Install):
    install.start_session(NAME, finished=False)

    done = install.run("create")

    assert done.returncode == 1
    assert "dashboard_create.session_incomplete" in done.stderr
    assert install.acting_calls() == []
    assert install.sessions() == [NAME]


@pytest.mark.rule("DASH-07")
@pytest.mark.parametrize(
    ("flag", "environment", "configured", "expected"),
    [
        ("from-flag", "from-environment", "from-config", "from-flag"),
        ("", "from-environment", "from-config", "from-environment"),
        ("", "", "from-config", "from-config"),
        ("", "", "", NAME),
    ],
    ids=["flag", "environment", "config", "default"],
)
def test_the_dashboard_name_is_the_first_one_set(
    tmp_path: pathlib.Path, flag: str, environment: str, configured: str, expected: str
):
    (tmp_path / "kanban.cfg").write_text(f"[dashboard]\nsession_name = {configured}\n", encoding="utf-8")

    done = run_bash(
        tmp_path,
        f"source scripts/dashboard/lib/session_name.sh && dashboard_resolve_session_name '{flag}' '{tmp_path}'",
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_DASHBOARD_SESSION_NAME": environment}),
    )

    assert done.stdout.strip() == expected
