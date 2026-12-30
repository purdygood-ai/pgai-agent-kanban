"""Tests of ``scripts/lib/wake_bootstrap.sh``: what a wake sets up before it works a project."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.wake_start_refusal import read_wake_start_refusal
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import printed_remedy, run_bash, run_printed_remedy


@pytest.mark.rule("WAKE-06")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param("", "exec 2> /dev/full; LOG_FILE=/dev/full", id="full-disk"),
        pytest.param("", 'mv "$TEAM_ROOT/logs/agents" "$TEAM_ROOT/logs/moved"', id="log-folder-gone"),
        pytest.param(
            'mv "$TEAM_ROOT/logs" "$TEAM_ROOT/moved"; touch "$TEAM_ROOT/logs"', "", id="log-folder-cannot-be-made"
        ),
    ],
)
def test_a_log_line_that_cannot_be_written_does_not_end_the_wake(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, before: str, after: str
) -> None:
    script = f"""
AGENT=coder SLEEP=0 _CLI_MAX_TASKS="" SCRIPT_DIR="$PWD/scripts/wake"
{before}
source scripts/lib/wake_bootstrap.sh
{after}
log "a line with nowhere to go"
echo "the wake went on"
"""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "TEAM_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, script, base_env=env)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1:] == ["the wake went on"]


def _bootstrap_env(root: pathlib.Path, tmp_path: pathlib.Path) -> dict[str, str]:
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )


_BOOTSTRAP = """
AGENT=coder SLEEP=0 _CLI_MAX_TASKS="" SCRIPT_DIR="$PWD/scripts/wake"
{before}
source scripts/lib/wake_bootstrap.sh
log "a line for the batch log"
echo "log=$LOG_FILE"
"""


@pytest.mark.rule("WAKE-06")
def test_a_log_folder_that_cannot_be_made_is_named_once_and_the_wake_logs_to_stderr(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    before = 'mv "$TEAM_ROOT/logs" "$TEAM_ROOT/moved"; touch "$TEAM_ROOT/logs"'

    result = run_bash(tmp_path, _BOOTSTRAP.format(before=before), base_env=_bootstrap_env(two_project_root, tmp_path))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1:] == ["log=/dev/null"]
    naming = [line for line in result.stderr.splitlines() if str(two_project_root / "logs/agents") in line]
    assert len(naming) == 1, result.stderr
    assert "a line for the batch log" in result.stderr


@pytest.mark.rule("WAKE-06")
def test_a_lock_folder_that_cannot_be_made_ends_the_wake(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    before = 'rm -rf "$TEAM_ROOT/locks"; touch "$TEAM_ROOT/locks"'

    result = run_bash(tmp_path, _BOOTSTRAP.format(before=before), base_env=_bootstrap_env(two_project_root, tmp_path))

    assert result.returncode != 0
    assert "log=" not in result.stdout


@pytest.mark.rule("WAKE-06")
def test_with_both_folders_present_the_line_goes_to_the_batch_log(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    result = run_bash(tmp_path, _BOOTSTRAP.format(before=""), base_env=_bootstrap_env(two_project_root, tmp_path))

    assert result.returncode == 0, result.stderr
    log_file = pathlib.Path(result.stdout.splitlines()[-1].removeprefix("log="))
    assert log_file.parent == two_project_root / "logs/agents"
    assert log_file.name.startswith("coder-batch-")
    assert "wake(coder): a line for the batch log" in log_file.read_text(encoding="utf-8")


@pytest.mark.rule("PROJ-12")
def test_no_agent_a_wake_starts_inherits_the_container_authorization(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    # Every place an operator can export it from: the shell the wake starts in, then each file the wake sources.
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    sourced = {
        "FROM_SHELL_ENV": two_project_root / "shell-env",
        "FROM_CLAUDE_ENV": two_project_root / "claude-env",
        "FROM_CREDENTIALS_FILE": two_project_root / "secrets",
        "FROM_USER_CONFIG": home / ".config/pgai-kanban.cfg",
    }
    for witness, path in sourced.items():
        path.write_text(f"export PGAI_CONTAINER_TIER=1 {witness}=1\n", encoding="utf-8")
        path.chmod(0o600)
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={
            "TEAM_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_CONTAINER_TIER": "1",
        },
    )
    script = """
AGENT=coder SLEEP=0 _CLI_MAX_TASKS="" SCRIPT_DIR="$PWD/scripts/wake"
source scripts/lib/wake_bootstrap.sh
env
"""

    result = run_bash(tmp_path, script, base_env=env)

    assert result.returncode == 0, result.stderr
    inherited = {line.partition("=")[0] for line in result.stdout.splitlines()}
    assert set(sourced) <= inherited
    assert "PGAI_CONTAINER_TIER" not in inherited


@pytest.mark.rule("DISP-18")
@pytest.mark.parametrize(
    ("ending", "status"),
    [("kill -TERM $$", 143), ("kill -INT $$", 130), ("kill -HUP $$", 129), ("exit 3", 3)],
    ids=["TERM", "INT", "HUP", "exit"],
)
def test_every_way_a_wake_ends_runs_the_hook_that_puts_the_dev_tree_back(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, ending: str, status: int
) -> None:
    script = f"""
AGENT=coder SLEEP=0 _CLI_MAX_TASKS="" SCRIPT_DIR="$PWD/scripts/wake"
source scripts/lib/wake_bootstrap.sh
put_back() {{ echo "put back"; }}
CLEANUP_ON_EXIT_PRE_HOOK=put_back
{ending}
echo "the wake went on"
"""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "TEAM_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    # A detached start leaves SIGINT ignored, and bash cannot trap a signal ignored at its own start.
    script = shlex.join(["env", "--default-signal=TERM,INT,HUP", "bash", "-c", script])
    result = run_bash(tmp_path, f"exec {script}", base_env=env)

    assert (result.returncode, result.stdout.splitlines()) == (status, ["put back"]), result.stderr


@pytest.mark.rule("BLOCK-19")
@pytest.mark.parametrize("fault", ["refused-setting", "secrets-syntax"])
def test_the_wake_ends_with_exit_1_on_the_refusal_the_start_check_reports(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "refused-setting":
        with (two_project_root / "kanban.cfg").open("a", encoding="utf-8") as handle:
            handle.write("\n[providers]\nprompt_files = yes\n")
    else:
        secrets = two_project_root / "secrets"
        secrets.write_text('export FIRST_KEY="first-value\n', encoding="utf-8")
        secrets.chmod(0o600)
    monkeypatch.setenv("HOME", str(tmp_path))

    wake = run_bash(tmp_path, _BOOTSTRAP.format(before=""), base_env=_bootstrap_env(two_project_root, tmp_path))
    check = read_wake_start_refusal(two_project_root)

    assert (wake.returncode, wake.stdout) == (1, "")
    assert check is not None and check.error == parse_error_contract(wake.stderr)["error"]
    assert f"\nmessage: {check.message}.\nremedy:  {check.remedy}\n" in wake.stderr


@pytest.mark.rule("CFG-07")
def test_a_claude_env_bash_reports_a_line_for_at_exit_0_ends_the_wake_before_any_of_it_applies(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    # `bash -n` reports the unclosed parenthesis with its line number and still exits 0.
    claude_env = two_project_root / "claude-env"
    claude_env.write_text("export FIRST_KEY=first-value\nexport SECOND_KEY=(second-value\n", encoding="utf-8")
    script = _BOOTSTRAP.format(before="") + 'echo "first=${FIRST_KEY:-unset}"\n'

    result = run_bash(tmp_path, script, base_env=_bootstrap_env(two_project_root, tmp_path))

    assert result.returncode == 1
    assert result.stdout == ""
    assert "wake_bootstrap.claude_env_syntax_error" in result.stderr
    assert f"{claude_env} has a bash syntax error at line 2" in result.stderr
    assert "first-value" not in result.stderr
    assert "second-value" not in result.stderr


@pytest.mark.rule("CFG-07")
def test_the_wake_claude_env_remedy_opens_the_bad_line_and_its_check_prints_line_numbers_only(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    claude_env = two_project_root / "claude-env"
    claude_env.write_text("export FIRST_KEY=first-value\nexport MY_KEY=not-a-real-key(def\n", encoding="utf-8")
    refusal = run_bash(tmp_path, _BOOTSTRAP.format(before=""), base_env=_bootstrap_env(two_project_root, tmp_path))
    key = "wake_bootstrap.claude_env_syntax_error"

    check = run_printed_remedy(tmp_path, refusal.stderr, key, extra_env={"EDITOR": "true"})
    opened = run_printed_remedy(tmp_path, refusal.stderr, key, extra_env={"EDITOR": "echo"})  # the editor's arguments
    claude_env.write_text("export FIRST_KEY=first-value\n", encoding="utf-8")
    fixed = run_printed_remedy(tmp_path, refusal.stderr, key, extra_env={"EDITOR": "true"})

    assert refusal.returncode == 1
    assert "not-a-real-key" not in refusal.stderr + check.stdout + check.stderr + opened.stdout + opened.stderr
    assert check.stdout == "line 2\n"
    assert opened.stdout == f"+2 {claude_env}\nline 2\n"
    assert fixed.stdout + fixed.stderr == ""


@pytest.mark.rule("CFG-07")
def test_a_claude_env_the_wake_check_names_no_line_of_is_opened_at_its_start(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    claude_env = two_project_root / "claude-env"
    claude_env.write_text("export FIRST_KEY=first-value\0\n", encoding="utf-8")  # bash -n refuses it, naming no line

    result = run_bash(tmp_path, _BOOTSTRAP.format(before=""), base_env=_bootstrap_env(two_project_root, tmp_path))

    assert result.returncode == 1
    remedy = printed_remedy(result.stderr, "wake_bootstrap.claude_env_syntax_error")
    assert remedy.startswith(f"${{EDITOR:-vi}} {claude_env} && bash -n "), remedy


@pytest.mark.rule("CFG-07")
def test_a_good_claude_env_is_sourced_by_the_wake_under_a_locale_the_host_does_not_have(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    (two_project_root / "claude-env").write_text("export FIRST_KEY=first-value\n", encoding="utf-8")
    script = _BOOTSTRAP.format(before="") + 'echo "first=${FIRST_KEY:-unset}"\n'
    env = {**_bootstrap_env(two_project_root, tmp_path), "LC_ALL": "xx_YY.UTF-8"}

    result = run_bash(tmp_path, script, base_env=env)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1:] == ["first=first-value"]
    assert "wake_bootstrap.claude_env_syntax_error" not in result.stderr


# The gates as the wake driver calls them for one task: the debug gate at the
# task's start, the notes gate for the prompt and again at its end, each
# followed in the calling shell by the record that this batch has read it.
_ONE_TASK_PER_PROJECT = """
for project in {projects}; do
  debug="$(_resolve_debug_gate "$project" coder)"; _note_switch_read debug "$project"
  notes="$(_resolve_training_gate "$project" coder)"; _note_switch_read training "$project"
  again="$(_resolve_training_gate "$project" coder)"; _note_switch_read training "$project"
  echo "$project debug=$debug notes=$notes/$again"
done
"""


def _misspell_both_switches(root: pathlib.Path, *projects: str) -> None:
    for project in projects:
        (root / "projects" / project / "project.cfg").write_text(
            "[debug]\nverbose_mode = True\nverbose_agents = coder\n\n"
            "[training]\nreasoning_trace = yes\ntraining_agents = coder\n",
            encoding="utf-8",
        )


@pytest.mark.rule("CFG-11")
def test_a_wake_batch_prints_a_refused_switch_once_per_project_and_goes_on_with_it_off(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    _misspell_both_switches(two_project_root, "project-a", "project-b")
    tasks = _ONE_TASK_PER_PROJECT.format(projects="project-a project-a project-a project-b")

    result = run_bash(tmp_path, _BOOTSTRAP.format(before="") + tasks, base_env=_bootstrap_env(two_project_root, tmp_path))

    assert result.returncode == 0, result.stderr
    log_line, *answers = result.stdout.splitlines()[-5:]
    assert answers == [f"{p} debug=false notes=false/false" for p in ("project-a",) * 3 + ("project-b",)]
    batch_log = pathlib.Path(log_line.removeprefix("log=")).read_text(encoding="utf-8")
    for project in ("project-a", "project-b"):
        cfg = two_project_root / "projects" / project / "project.cfg"
        for switch in ("[debug] verbose_mode", "[training] reasoning_trace"):
            refusal = f"message: {switch} in {cfg} "
            assert batch_log.count(refusal) == 1, batch_log
            assert result.stderr.count(refusal) == 1, result.stderr
    assert batch_log.count("error:   project_paths.switch_flag.not_a_boolean") == 4


@pytest.mark.rule("CFG-11")
def test_the_environment_switches_open_both_gates_without_reading_a_refused_key(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    _misspell_both_switches(two_project_root, "project-a")
    before = "export PGAI_VERBOSE_MODE=1 PGAI_REASONING_TRACE=1"
    tasks = _ONE_TASK_PER_PROJECT.format(projects="project-a")

    result = run_bash(tmp_path, _BOOTSTRAP.format(before=before) + tasks, base_env=_bootstrap_env(two_project_root, tmp_path))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1:] == ["project-a debug=true notes=true/true"]
    assert "project_paths.switch_flag.not_a_boolean" not in result.stderr
