"""Tests of ``scripts/lib/provider_codex.sh``: the model check a Codex wake makes before it dispatches."""

from __future__ import annotations

import json
import os
import pathlib
import shlex
import time

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.chain_lane import Lane, PmLane
from tests.fixtures.claude_provider_stub import call_argv, call_count, set_stub_hang_seconds, set_stub_mode
from tests.fixtures.codex_provider_stub import install_codex_provider_stub
from tests.fixtures.liveness_record_cli import cli_that_keeps_its_record
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.wake_task import WakeTask
from tests.unit.shell_harness import BashResult, printed_remedy, run_bash

_FIRST = "001-first"
_SECOND = "002-second"

_ANSWERED = '{"type":"thread.started","thread_id":"t"}\n{"type":"turn.completed","usage":{}}\n'

# ---------------------------------------------------------------------------
# The check on its own
# ---------------------------------------------------------------------------


def _error_event(message: str) -> str:
    return '{"type":"thread.started","thread_id":"t"}\n' + json.dumps({"type": "error", "message": message}) + "\n"


class Preflight:
    """The model check of ``gpt-5.3-codex`` against a ``codex`` that answers as the test says."""

    def __init__(self, tmp_path: pathlib.Path, shims: RecordingShims) -> None:
        self.tmp_path = tmp_path
        self.shims = shims
        self.temp = tmp_path / "temp"
        self.log = tmp_path / "wake.log"
        self.env: dict[str, str] = {}

    def run(self, answer: str, *, exit_code: int = 0, model: str = "gpt-5.3-codex") -> str:
        """Run one check of *model* in a process of its own; "passed", or the kind of its failure."""
        self.codex = self.shims.add("codex", stdout=answer, exit_code=exit_code)
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
                "MODEL_PREFLIGHT_TTL_SECONDS": "3600",
                "AGENT": "coder",
                **self.env,
            },
        )
        script = f"""
set -euo pipefail
SCRIPT_DIR="$PWD/scripts/wake"
source scripts/lib/provider_codex.sh
if provider_model_preflight {shlex.quote(model)} {shlex.quote(str(self.log))} >/dev/null; then
  echo passed
else
  echo "$PROVIDER_PREFLIGHT_FAILURE"
  printf '%s' "$PROVIDER_PREFLIGHT_REMEDY" > {shlex.quote(str(self.tmp_path / "remedy"))}
fi
"""
        result = run_bash(self.tmp_path, script, base_env=env)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    @property
    def remedy(self) -> str:
        """The PROVIDER_PREFLIGHT_REMEDY the last failed check set."""
        return (self.tmp_path / "remedy").read_text(encoding="utf-8")

    @property
    def advice(self) -> list[str]:
        """The check's log lines after its FAIL line: what it tells the operator to do."""
        lines = self.log.read_text(encoding="utf-8").splitlines()
        fail = max(index for index, line in enumerate(lines) if "model-preflight: FAIL" in line)
        return lines[fail + 1 :]

    def age(self, seconds: int) -> None:
        """Make everything the checks so far left behind *seconds* old."""
        then = time.time() - seconds
        for path in self.temp.rglob("*"):
            os.utime(path, (then, then))


@pytest.fixture
def preflight(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Preflight:
    return Preflight(tmp_path, recording_shims)


@pytest.mark.rule("PROV-08")
@pytest.mark.parametrize(("age", "calls"), [(3000, 1), (4000, 2)], ids=["within its hour", "after its hour"])
def test_a_pass_is_remembered_for_its_time_to_live(preflight: Preflight, age: int, calls: int) -> None:
    assert preflight.run(_ANSWERED) == "passed"
    preflight.age(age)

    assert preflight.run(_ANSWERED) == "passed"
    assert len(preflight.codex.calls) == calls


@pytest.mark.rule("PROV-08")
def test_a_pass_counts_only_for_the_model_it_was_made_with(preflight: Preflight) -> None:
    refusal = _error_event("The requested model is not supported.")
    assert preflight.run(_ANSWERED, model="org/coder:7b") == "passed"

    assert preflight.run(refusal, model="org_coder_7b") == "rejected"
    assert preflight.run(refusal, model="org/coder_7b") == "rejected"
    assert preflight.run(_ANSWERED, model="org/coder:7b") == "passed"
    assert len(preflight.codex.calls) == 3

    preflight.age(7200)
    assert preflight.run(_ANSWERED, model="org/coder:7b") == "passed"
    assert len(preflight.codex.calls) == 4


@pytest.mark.rule("PROV-08")
def test_each_model_name_has_a_record_of_its_own_named_without_starting_a_command(tmp_path: pathlib.Path) -> None:
    names = ["gpt-5.3-codex", "", "a/b", "a_b", "a%2Fb", "café", "o:" * 30, "short"]
    temp = tmp_path / "temp"
    script = f"""
SCRIPT_DIR="$PWD/scripts/wake"
source scripts/lib/provider_codex.sh
pgai_temp_dir() {{ printf '%s' {shlex.quote(str(temp))}; }}
PATH="$PWD/no-such-folder"
for name in {" ".join(shlex.quote(name) for name in names)}; do
  codex_preflight_pass_memo "$name"; echo
done
"""
    result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path))

    assert result.stderr == ""
    paths = dict(zip(names, result.stdout.splitlines(), strict=True))
    assert all(path.startswith(f"{temp}/provider_codex/preflight_pass.") for path in paths.values())
    assert paths["gpt-5.3-codex"].endswith("/preflight_pass.gpt-5.3-codex")
    assert paths[""].endswith("/preflight_pass.unknown")
    assert len(set(paths.values())) == len(names)


@pytest.mark.rule("PROV-08")
def test_a_failed_check_is_made_again_at_the_next_firing(preflight: Preflight) -> None:
    refusal = _error_event("The 'gpt-5.3-codex' model is not supported.")
    assert [preflight.run(refusal), preflight.run(refusal)] == ["rejected", "rejected"]
    assert len(preflight.codex.calls) == 2

    assert preflight.run(_ANSWERED) == "passed"


@pytest.mark.rule("PROV-08")
def test_a_cli_that_exits_with_an_error_and_prints_nothing_does_not_pass(preflight: Preflight) -> None:
    assert preflight.run("", exit_code=1) == "cli"


@pytest.mark.rule("PROV-08")
@pytest.mark.parametrize(
    "message",
    [
        "You've hit your usage limit. Try again in 2h.",
        "You've hit your usage limit for the gpt-5.3-codex model.",
        "exceeded retry limit, last status: 429 Too Many Requests",
    ],
    ids=["usage limit", "usage limit naming the model", "HTTP 429"],
)
def test_a_limit_is_reported_as_a_limit_not_as_a_bad_model(preflight: Preflight, message: str) -> None:
    assert preflight.run(_error_event(message), exit_code=1) == "limit"


# ---------------------------------------------------------------------------
# The advice of a failed check for a key-based setup
# ---------------------------------------------------------------------------

KEY_VARIABLE = "PROBE_KEY"
KEY_VALUE = "probe-key-value-never-shown"

# A Codex configuration file per setup: key-based, and two that are not.
_CONFIGS = {
    "key-based": (
        'model = "gpt-5.3-codex"\nmodel_provider = "probe"\n\n'
        f'[model_providers.probe]\nname = "Probe"\nbase_url = "http://127.0.0.1:9/v1"\nenv_key = "{KEY_VARIABLE}"\n'
    ),
    "no-model-provider": 'model = "gpt-5.3-codex"\n',
    "no-provider-table": 'model = "gpt-5.3-codex"\nmodel_provider = "probe"\n',
}

# The three failures that advised a codex login: the kind, what the stand-in prints and its exit status.
# Exit 124 is what timeout(1) gives a call it stopped, so no test waits for one.
_FAILURES = {
    "timeout": ("timeout", '{"type":"thread.started","thread_id":"t"}\n', 124),
    "error-naming-no-model": ("provider", _error_event("Could not resolve host: probe.invalid"), 1),
    "refused-key": ("cli", _error_event("unexpected status 401 Unauthorized: Incorrect API key provided"), 1),
}

# What a setup that is not key-based is told today, per kind.
_LOGIN_REMEDIES = {
    "timeout": "codex login status",
    "provider": "codex login status",
    "cli": "codex login  # when 'command -v codex' prints nothing, install it first: npm install -g @openai/codex",
}


def _codex_home(tmp_path: pathlib.Path, setup: str) -> dict[str, str]:
    """A CODEX_HOME holding *setup*'s configuration file (none for ``no-file``), and the key set."""
    home = tmp_path / "codex-home"
    home.mkdir(exist_ok=True)
    if setup in _CONFIGS:
        (home / "config.toml").write_text(_CONFIGS[setup], encoding="utf-8")
    return {"CODEX_HOME": str(home), KEY_VARIABLE: KEY_VALUE}


def _advises_no_login(text: str) -> bool:
    return not any(words in text for words in ("codex login", "login status", "log in"))


@pytest.mark.rule("PROV-16")
@pytest.mark.parametrize("failure", list(_FAILURES))
def test_a_key_based_setup_is_told_its_key_variable_not_a_codex_login(preflight: Preflight, failure: str) -> None:
    kind, answer, exit_code = _FAILURES[failure]
    preflight.env = _codex_home(preflight.tmp_path, "key-based")

    assert preflight.run(answer, exit_code=exit_code) == kind

    advice = "\n".join(preflight.advice)
    assert KEY_VARIABLE in advice and KEY_VARIABLE in preflight.remedy
    assert "provider-status.sh" in preflight.remedy
    assert _advises_no_login(advice) and _advises_no_login(preflight.remedy)
    assert KEY_VALUE not in preflight.log.read_text(encoding="utf-8") + preflight.remedy


@pytest.mark.rule("PROV-16")
def test_a_key_based_setup_whose_cli_is_missing_is_still_told_to_install_it(preflight: Preflight) -> None:
    preflight.env = _codex_home(preflight.tmp_path, "key-based")

    assert preflight.run("", exit_code=127) == "cli"

    assert "npm install -g @openai/codex" in preflight.remedy
    assert "npm install -g @openai/codex" in "\n".join(preflight.advice)


@pytest.mark.rule("PROV-16")
@pytest.mark.parametrize("setup", ["no-file", "no-model-provider", "no-provider-table"])
@pytest.mark.parametrize("failure", list(_FAILURES))
def test_a_setup_that_is_not_key_based_keeps_the_codex_login_advice(
    preflight: Preflight, setup: str, failure: str
) -> None:
    kind, answer, exit_code = _FAILURES[failure]
    preflight.env = _codex_home(preflight.tmp_path, setup)

    assert preflight.run(answer, exit_code=exit_code) == kind

    assert preflight.remedy == _LOGIN_REMEDIES[kind]
    assert "codex login" in "\n".join(preflight.advice)
    assert KEY_VARIABLE not in preflight.log.read_text(encoding="utf-8")


# One wake process on project-a: the Codex check, then the wake's refusal when it fails.
_WAKE = """
set -euo pipefail
SCRIPT_DIR="$PWD/scripts/wake" AGENT=coder ACTIVE_PROVIDER=codex LOG_FILE="$BATCH_LOG"
for lib in project_paths pp_run_ops provider_codex wake_dispatch_gates; do
    source "scripts/lib/${lib}.sh"
done
wd_model_preflight_or_refuse project-a gpt-5.3-codex || true
"""


@pytest.mark.rule("PROV-16")
@pytest.mark.parametrize("failure", list(_FAILURES))
def test_the_wake_refuses_a_key_based_setup_naming_its_key_variable_not_a_codex_login(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims, failure: str
) -> None:
    _kind, answer, exit_code = _FAILURES[failure]
    recording_shims.add("codex", stdout=answer, exit_code=exit_code)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "KANBAN_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "MODEL_PREFLIGHT_TTL_SECONDS": "0",
            "BATCH_LOG": str(tmp_path / "batch.log"),
            **_codex_home(tmp_path, "key-based"),
        },
    )
    wake_log = tmp_path / "wake.log"

    result = run_bash(tmp_path, make_log_stub_fragment(wake_log) + _WAKE, base_env=env)

    assert result.returncode == 0, result.stderr
    (entry,) = inbox.list_open(OpsContext(kanban_root=two_project_root), "project-a")
    failed = [line for line in wake_log.read_text(encoding="utf-8").splitlines() if "model-preflight FAILED" in line]
    (message,) = [line for line in result.stderr.splitlines() if line.startswith("message:")]
    remedy = printed_remedy(result.stderr, "wake.model_preflight_failed")
    assert len(failed) == 1
    for seen in (*failed, message, remedy, f"{entry.question} {entry.meanwhile} {entry.how_to_answer}"):
        assert KEY_VARIABLE in seen and _advises_no_login(seen), seen
    everything = result.stdout + result.stderr + wake_log.read_text(encoding="utf-8") + entry.how_to_answer
    assert KEY_VALUE not in everything


# ---------------------------------------------------------------------------
# The check in a project chain
# ---------------------------------------------------------------------------

# The chain Lane loads stands in for the provider; this puts the Codex one back.
# No pass is remembered here, so every check is a call of the CLI.
_CODEX = """
PATH="$WORK/bin:$PATH" ACTIVE_PROVIDER=codex MODEL_PREFLIGHT_TTL_SECONDS=0
source scripts/lib/provider_codex.sh
"""


class CodexLane(PmLane):
    """A chain whose provider is Codex, with the stub CLI on its PATH."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path) -> None:
        super().__init__(root, work)
        self.control = work / "codex-control"
        install_codex_provider_stub(work / "bin", self.control)

    def run(self, script: str) -> BashResult:
        return super().run(_CODEX + script)

    @property
    def checks(self) -> int:
        """How often the CLI was called: only the check calls it, the task stages are stand-ins."""
        return call_count(self.control)


@pytest.fixture
def codex_lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> CodexLane:
    return CodexLane(two_project_root, tmp_path)


@pytest.mark.rule("PROV-08")
def test_a_chain_checks_the_model_once_however_many_tasks_it_dispatches(codex_lane: Lane) -> None:
    for name in (_FIRST, _SECOND):
        codex_lane.add_task(f"WRITER-20260115-{name}")

    codex_lane.run("run_project_chain project-a")

    assert len(codex_lane.dispatched) == 2
    assert codex_lane.checks == 1


@pytest.mark.rule("PROV-08")
def test_a_chain_with_no_dispatchable_task_does_not_check_the_model(codex_lane: Lane) -> None:
    codex_lane.add_task(f"PM-20260115-{_FIRST}", role="pm", state="WORKING")
    codex_lane.add_task(f"WRITER-20260115-{_FIRST}", state="WAITING", needs=f"PM-20260115-{_FIRST}")

    codex_lane.run("run_project_chain project-a")

    assert codex_lane.checks == 0


@pytest.mark.rule("PROV-08")
def test_a_chain_that_skipped_the_check_makes_it_once_before_the_task_discovery_queued(codex_lane: PmLane) -> None:
    codex_lane.add_task(f"PM-20260115-{_FIRST}", role="pm")

    codex_lane.run_discovering(
        meanwhile='agent_turn() { cp "$WORK/codex-control/call_count" "$WORK/checks-at-dispatch"; }'
    )

    assert len(codex_lane.dispatched) == 1
    assert (codex_lane.work / "checks-at-dispatch").read_text(encoding="utf-8") == "1\n"
    assert codex_lane.checks == 1


@pytest.mark.rule("PROV-08")
def test_a_cli_that_hangs_is_stopped_so_the_chain_ends_and_lets_the_lock_go(codex_lane: Lane) -> None:
    codex_lane.add_task(f"WRITER-20260115-{_FIRST}")
    set_stub_mode(codex_lane.control, "hang")
    # Longer than run_bash waits: a chain that waits for the CLI to end by itself fails there.
    set_stub_hang_seconds(codex_lane.control, 60)

    result = codex_lane.run("""
MODEL_PREFLIGHT_TIMEOUT_SECONDS=1
run_project_chain project-a
flock -n "$(pp_repo_lock_path project-a)" echo lock-free
""")

    assert codex_lane.checks == 1
    assert codex_lane.dispatched == []
    assert "lock-free" in result.stdout.splitlines()


# ---------------------------------------------------------------------------
# The effort a dispatch asks for
# ---------------------------------------------------------------------------


@pytest.mark.rule("PROV-06")
def test_the_cli_gets_an_effort_only_when_an_effort_is_configured(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    task = WakeTask(two_project_root, tmp_path, provider="codex")
    script = """
effort="$(resolve_role_effort writer)"
provider_dispatch "Do the task." "" test "${effort%%|*}" "${effort#*|}" "$TASK" "$LOG_FILE" writer ""
"""
    task.run(script)
    task.set_kanban_cfg("[providers]\nllm_effort = high\n")
    task.run(script)

    without, configured = call_argv(task.control, 1), call_argv(task.control, 2)
    assert [argument for argument in without if "effort" in argument] == []
    assert configured[configured.index("-c") + 1] == "model_reasoning_effort=high"


# ---------------------------------------------------------------------------
# The record of the agent a dispatch starts
# ---------------------------------------------------------------------------


@pytest.mark.rule("LOCK-09")
@pytest.mark.parametrize("prompt_files", ["true", "false"], ids=["prompt-on-standard-input", "prompt-in-the-arguments"])
def test_a_dispatch_records_the_pid_of_the_cli_it_started_while_that_cli_runs(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims, prompt_files: str
) -> None:
    task = WakeTask(two_project_root, tmp_path, provider="codex")
    task.set_kanban_cfg(f"[providers]\nprompt_files = {prompt_files}\n")
    seen = tmp_path / "seen"
    record = two_project_root / "locks/task-liveness" / f"{task.task_id}.record"
    body = f"{cli_that_keeps_its_record(record, seen)}\nprintf '%s' {shlex.quote(_ANSWERED)}"
    recording_shims.add("codex", at=tmp_path / "bin/codex", body=body)

    task.call_provider("Do the task.\n")

    fields = dict(line.split("=", 1) for line in seen.read_text(encoding="utf-8").splitlines())
    assert (fields.get("task"), fields.get("pid")) == (task.task_id, fields["cli"])
