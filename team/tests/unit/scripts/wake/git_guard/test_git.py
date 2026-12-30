"""Tests of team/scripts/wake/git-guard/git: the git wrapper every role but CM runs behind."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.git_network_stub import install_git_network_stub
from tests.fixtures.real_command import real_command
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("GIT-01")

TEAM = pathlib.Path(__file__).resolve().parents[5]
GUARD = TEAM / "scripts/wake/git-guard/git"
PUSH = ["-C", "{tree}", "push", "origin", "ai_main"]
# Seconds a call through the guard may take in a proof that it ends; what it started is ended after.
ENDS_WITHIN = 5
# An operator's wrapper: it notes the call, takes its own folder off PATH and runs the next git.
WRAPPER_HEAD = """#!/bin/bash
me="$(cd "$(dirname "$0")" && pwd -P)"; echo "$*" >> "$me/calls"
PATH="$(tr ':' '\\n' <<< "$PATH" | grep -vxF "$me" | paste -sd:)" """
WRAPPER_TAILS = {"exec": 'exec git "$@"', "no-exec": 'git "$@"; exit $?'}


class GuardedTask:
    """A task's shell: its repository has one unpushed commit, its remote lies outside every temp root."""

    def __init__(self, repo: ThrowawayRepo, tmp_path: pathlib.Path) -> None:
        self.repo = repo
        self.tmp_path = tmp_path
        self.log = tmp_path / "task/logs/git-boundary-guard.jsonl"
        self.pushed = repo.git("rev-parse", "HEAD")
        self.unpushed = repo.commit("work.txt", "work\n")
        kanban = tmp_path / "kanban"
        kanban.mkdir()
        (kanban / "kanban.cfg").write_text(f"[paths]\ntmp_root = {tmp_path / 'configured-temp'}\n", encoding="utf-8")
        self.env = {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_AGENT_ROLE": "coder",
            "PGAI_TASK_ID": "CODER-1",
            "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE": str(self.log),
        }

    def words(self, args: list[str]) -> list[str]:
        """*args* with ``{tree}`` replaced by the repository's path."""
        return [arg.format(tree=self.repo.tree) for arg in args]

    def git(self, args: list[str], **env: str | None) -> BashResult:
        """Run the wrapper with *args*, *env* laid over the task's own environment; a None value unsets the name."""
        base = build_scrubbed_env(home_dir=self.tmp_path, extra_env={**self.env, **env})
        base = {name: value for name, value in base.items() if value is not None}
        return run_bash(self.tmp_path, shlex.join([str(GUARD), *self.words(args)]), base_env=base)

    def behind_network_stub(self) -> dict[str, str]:
        """Pin the wrapper's real git to the network stub; returns that setting. The stub logs what reaches it."""
        stub_bin = self.tmp_path / "stub-bin"
        install_git_network_stub(stub_bin, self.network_log)
        return {"GIT_GUARD_REAL_GIT": str(stub_bin / "git")}

    @property
    def network_log(self) -> pathlib.Path:
        """The network stub's log of every remote verb that reached it."""
        return self.tmp_path / "network-calls.log"

    @property
    def records(self) -> list[dict]:
        """The attempts in the task's own log."""
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    @property
    def remote_tip(self) -> str:
        """The commit the remote's branch is at."""
        return self.repo.remote_git("rev-parse", "ai_main")


@pytest.fixture
def task(throwaway_repo: ThrowawayRepo, tmp_path: pathlib.Path) -> GuardedTask:
    return GuardedTask(throwaway_repo, tmp_path)


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["-C", "{tree}", "fetch", "origin"], id="fetch"),
        pytest.param(["--git-dir", "{tree}/.git", "--work-tree={tree}", "pull", "origin", "ai_main"], id="pull"),
        pytest.param(["-c", "color.ui=never", "--no-pager", *PUSH], id="push"),
        pytest.param(["--config-env", "color.ui=LANG", *PUSH], id="push-after-config-env"),
        pytest.param(
            ["--config-env", "http.extraHeader=X", "-C", "{tree}", "fetch", "origin"], id="fetch-after-config-env"
        ),
        pytest.param(["--attr-source", "HEAD", *PUSH], id="push-after-attr-source"),
        pytest.param(["--no-such-option", *PUSH], id="push-after-an-unknown-option"),
        pytest.param(["-C", "{tree}", "ls-remote", "origin"], id="ls-remote"),
        pytest.param(["-C", "{tree}", "remote", "update"], id="remote-update"),
        pytest.param(["-C", "{tree}", "publish"], id="alias"),
        pytest.param(["-C", "{tree}", "publish-shell"], id="shell-alias"),
    ],
)
def test_a_remote_verb_is_refused_and_recorded_in_the_tasks_log(task: GuardedTask, args: list[str]):
    task.repo.git("config", "alias.publish", "push origin ai_main")
    task.repo.git("config", "alias.publish-shell", "!git push origin ai_main")

    result = task.git(args)

    assert (result.returncode, result.stdout) == (1, "")
    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["error", "message", "remedy"]
    assert [(record["role"], record["task"], record["argv"]) for record in task.records] == [
        ("coder", "CODER-1", ["git", *task.words(args)])
    ]
    assert task.remote_tip == task.pushed


@pytest.mark.parametrize("inside_first", [False, True], ids=["one-push-url", "second-of-two-push-urls"])
def test_a_push_url_outside_the_temp_root_is_refused_when_the_fetch_url_is_inside(
    task: GuardedTask, inside_first: bool
):
    inside = task.tmp_path / "temp/origin.git"
    task.repo.git("init", "-q", "--bare", str(inside))
    task.repo.git("remote", "set-url", "origin", str(inside))
    if inside_first:
        task.repo.git("remote", "set-url", "--push", "origin", str(inside))
        task.repo.git("remote", "set-url", "--push", "--add", "origin", str(task.repo.remote))
    else:
        task.repo.git("remote", "set-url", "--push", "origin", str(task.repo.remote))

    result = task.git(PUSH)

    assert (result.returncode, len(task.records), task.remote_tip) == (1, 1, task.pushed)


@pytest.mark.parametrize(
    ("push_inside", "args", "env"),
    [
        pytest.param(True, PUSH, {}, id="push-with-both-urls-inside"),
        pytest.param(False, ["-C", "{tree}", "fetch", "origin"], {}, id="fetch-from-the-url-inside"),
        pytest.param(False, ["-C", "{tree}", "fetch", "origin"], {"PGAI_AGENT_ROLE": None}, id="fetch-with-no-role"),
        pytest.param(False, ["-C", "{tree}", "status"], {"PGAI_AGENT_ROLE": None}, id="status-with-no-role"),
    ],
)
def test_a_remote_with_its_fetch_url_inside_the_temp_root_lets_through_what_does_not_cross(
    task: GuardedTask, push_inside: bool, args: list[str], env: dict[str, str | None]
):
    inside = task.tmp_path / "temp/origin.git"
    task.repo.git("clone", "-q", "--bare", str(task.repo.remote), str(inside))
    task.repo.git("remote", "set-url", "origin", str(inside))
    task.repo.git("remote", "set-url", "--push", "origin", str(inside if push_inside else task.repo.remote))

    result = task.git(args, **env)

    assert result.returncode == 0, result.stderr
    assert task.records == []


@pytest.mark.parametrize("root", ["PGAI_AGENT_KANBAN_TEMP_DIR", "PGAI_GIT_BOUNDARY_GUARD_FIXTURE_ROOT"])
def test_a_push_into_a_repository_under_a_scratch_root_passes_unrecorded(task: GuardedTask, root: str):
    result = task.git(PUSH, **{root: str(task.tmp_path)})

    assert result.returncode == 0, result.stderr
    assert (task.remote_tip, task.records) == (task.unpushed, [])


FETCH = ["-C", "{tree}", "fetch", "origin"]


@pytest.mark.parametrize(
    ("args", "env", "recorded_role"),
    [
        pytest.param(FETCH, {"PGAI_AGENT_ROLE": None}, "unknown", id="fetch-with-no-role"),
        pytest.param(FETCH, {"PGAI_AGENT_ROLE": ""}, "unknown", id="fetch-with-an-empty-role"),
        pytest.param(PUSH, {"PGAI_AGENT_ROLE": "cm"}, "cm", id="push-by-cm"),
        pytest.param(PUSH, {"PGAI_AGENT_ROLE": "CM"}, "cm", id="push-by-cm-in-capitals"),
    ],
)
def test_cm_and_a_call_with_no_role_are_refused_and_recorded(
    task: GuardedTask, args: list[str], env: dict[str, str | None], recorded_role: str
):
    result = task.git(args, **env, **task.behind_network_stub())

    assert (result.returncode, result.stdout) == (1, "")
    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["error", "message", "remedy"]
    assert [(record["role"], record["argv"]) for record in task.records] == [(recorded_role, ["git", *task.words(args)])]
    assert not task.network_log.exists()
    assert task.remote_tip == task.pushed


@pytest.mark.parametrize("role", [None, "coder"], ids=["no-role", "coder"])
def test_with_no_log_set_a_remote_verb_is_refused_says_so_and_records_nothing(task: GuardedTask, role: str | None):
    result = task.git(FETCH, PGAI_AGENT_ROLE=role, PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE=None, **task.behind_network_stub())

    assert (result.returncode, result.stdout) == (1, "")
    first, *contract = result.stderr.splitlines()
    assert "no record written" in first and "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE" in first
    assert [line.split(":")[0] for line in contract] == ["error", "message", "remedy"]
    assert not task.network_log.exists()
    assert list(task.tmp_path.rglob("*.jsonl")) == []


def test_two_guard_copies_on_path_reach_the_real_git(task: GuardedTask):
    guard_dirs = []
    for name in ("one", "two"):
        guard_dir = task.tmp_path / name / "scripts/wake/git-guard"
        guard_dir.mkdir(parents=True)
        shutil.copy2(GUARD, guard_dir / "git")
        (task.tmp_path / name / "scripts/lib").symlink_to(TEAM / "scripts/lib")
        guard_dirs.append(guard_dir)
    env = build_scrubbed_env(home_dir=task.tmp_path, extra_path_dirs=guard_dirs, extra_env=task.env)

    result = run_bash(task.tmp_path, "git rev-parse HEAD", base_env=env, cwd=task.repo.tree, timeout=8)

    assert (result.returncode, result.stdout.strip()) == (0, task.unpushed), result.stderr


def _wrapper(folder: pathlib.Path, tail: str = "exec") -> pathlib.Path:
    """An operator's wrapper `git` in *folder*, ending in *tail* (a WRAPPER_TAILS key); returns its path."""
    folder.mkdir(parents=True)
    wrapper = folder / "git"
    wrapper.write_text(WRAPPER_HEAD + WRAPPER_TAILS[tail] + "\n", encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _calls(wrapper: pathlib.Path) -> int:
    """How many calls *wrapper* noted."""
    calls = wrapper.parent / "calls"
    return len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0


def _wake_env(task: GuardedTask, path_dirs: list[pathlib.Path], **env: str) -> dict[str, str]:
    """A wake's environment: the guard's folder first on PATH, then *path_dirs*, *env* laid over the task's."""
    return build_scrubbed_env(
        home_dir=task.tmp_path, extra_path_dirs=[GUARD.parent, *path_dirs], extra_env={**task.env, **env}
    )


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "not-pinned"])
@pytest.mark.parametrize("tail", list(WRAPPER_TAILS))
def test_a_wrapper_git_that_runs_the_next_git_runs_once_and_the_call_ends_with_the_real_answer(
    task: GuardedTask, tail: str, pinned: bool
):
    wrapper = _wrapper(task.tmp_path / "wrapper", tail)
    env = _wake_env(task, [wrapper.parent], **({"GIT_GUARD_REAL_GIT": str(wrapper)} if pinned else {}))

    result = run_bash(task.tmp_path, "git rev-parse HEAD", base_env=env, cwd=task.repo.tree, timeout=ENDS_WITHIN)

    assert (result.returncode, result.stdout.strip(), result.stderr) == (0, task.unpushed, "")
    assert _calls(wrapper) == 1


def test_two_wrappers_that_both_lead_back_to_the_guard_reach_the_real_git(task: GuardedTask):
    wrappers = [_wrapper(task.tmp_path / name) for name in ("one", "two")]
    env = _wake_env(task, [wrapper.parent for wrapper in wrappers], GIT_GUARD_REAL_GIT=str(wrappers[0]))

    result = run_bash(task.tmp_path, "git rev-parse HEAD", base_env=env, cwd=task.repo.tree, timeout=ENDS_WITHIN)

    assert (result.returncode, result.stdout.strip()) == (0, task.unpushed), result.stderr
    assert [_calls(wrapper) for wrapper in wrappers] == [1, 1]


def test_with_no_git_left_but_the_wrapper_the_guard_stops_naming_it_and_the_setting(task: GuardedTask):
    wrapper = _wrapper(task.tmp_path / "wrapper")
    tools = task.tmp_path / "tools"
    tools.mkdir()
    for name in ("bash", "env", "dirname", "tr", "grep", "paste"):
        (tools / name).symlink_to(require_binary(name, label="git-guard-test").path)
    # /usr/bin/git stands for a wrapper an earlier guard in the chain handed over to, as on a host whose
    # /usr/bin/git leads back to the guard; the guard then has no git left to take.
    handed_to = "/usr/bin/git" if os.access("/usr/bin/git", os.X_OK) else ""
    env = {
        **task.env,
        "HOME": str(task.tmp_path),
        "PATH": os.pathsep.join(map(str, (GUARD.parent, wrapper.parent, tools))),
        "GIT_GUARD_REAL_GIT": str(wrapper),
        "PGAI_GIT_GUARD_HANDED_TO": handed_to,
    }

    result = run_bash(task.tmp_path, "git --version", base_env=env, cwd=task.repo.tree, timeout=ENDS_WITHIN)

    assert result.returncode == 127, result.stderr
    assert str(wrapper) in result.stderr and "GIT_GUARD_REAL_GIT" in result.stderr
    assert _calls(wrapper) == 1


def test_a_push_through_a_wrapper_git_is_refused_and_recorded_once(task: GuardedTask):
    wrapper = _wrapper(task.tmp_path / "wrapper")
    env = _wake_env(task, [wrapper.parent], GIT_GUARD_REAL_GIT=str(wrapper))

    result = run_bash(task.tmp_path, f"git {shlex.join(task.words(PUSH))}", base_env=env, timeout=ENDS_WITHIN)

    assert (result.returncode, result.stdout) == (1, "")
    assert (len(task.records), task.remote_tip) == (1, task.pushed)


def test_a_hook_of_the_real_git_that_runs_git_through_the_guard_still_reaches_it(task: GuardedTask):
    hook = task.repo.tree / ".git/hooks/pre-commit"
    hook.write_text(f'#!/bin/bash\nPATH={shlex.quote(str(GUARD.parent))}:"$PATH" git status\n', encoding="utf-8")
    hook.chmod(0o755)
    real = "/usr/bin/git" if os.access("/usr/bin/git", os.X_OK) else real_command("git")

    result = task.git(["-C", "{tree}", "commit", "-q", "--allow-empty", "-m", "hooked"], GIT_GUARD_REAL_GIT=real)

    assert result.returncode == 0, result.stderr
    assert task.repo.git("log", "-1", "--format=%s") == "hooked"


def _process_count(task: GuardedTask, env: dict[str, str]) -> int:
    """How many processes one `git --version` through the guard runs under *env*, counted by strace."""
    strace = require_binary("strace", label="git-guard-test").path
    trace = task.tmp_path / "strace.txt"
    command = shlex.join([strace, "-f", "-qq", "-e", "trace=process", "-o", str(trace), str(GUARD), "--version"])
    result = run_bash(task.tmp_path, command, base_env=env, timeout=ENDS_WITHIN * 4)
    assert result.returncode == 0, result.stderr
    return len({match.group(1) for match in re.finditer(r"^(\d+)\s", trace.read_text(encoding="utf-8"), re.M)})


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "not-pinned"])
def test_a_script_target_and_a_hand_over_list_start_no_process_of_their_own(task: GuardedTask, pinned: bool):
    real = real_command("git")
    script = task.tmp_path / "script" / "git"
    script.parent.mkdir()
    script.write_text(f'#!/bin/bash\nexec {shlex.quote(real)} "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    elsewhere = task.tmp_path / "elsewhere" / "git"
    elsewhere.parent.mkdir()
    elsewhere.write_text("#!/bin/bash\n", encoding="utf-8")
    plain = _wake_env(task, [pathlib.Path(real).parent], **({"GIT_GUARD_REAL_GIT": real} if pinned else {}))
    listed = _wake_env(
        task,
        [script.parent],
        PGAI_GIT_GUARD_HANDED_TO=str(elsewhere),
        **({"GIT_GUARD_REAL_GIT": str(script)} if pinned else {}),
    )

    assert _process_count(task, listed) == _process_count(task, plain)
