"""Tests of ``scripts/lib/wake_driver_invoke.sh``: how a dispatch reaches the provider CLI and what its log says.

The wake's libraries are the real ones, loaded the way a wake entry script
loads them; only the provider CLI is a stub. ``WakeTask`` runs as little of
one task's dispatch as a test needs: one provider call, the invoke stage, or
the whole of ``process_one_task``.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re

import pytest

from tests.fixtures.claude_provider_stub import call_argv, call_count, call_prompt, set_stub_mode
from tests.fixtures.status_sections import field
from tests.fixtures.throwaway_repo import BRANCH, ThrowawayRepo
from tests.fixtures.wake_task import WakeTask


@pytest.fixture
def writer(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> WakeTask:
    return WakeTask(two_project_root, tmp_path)


def _body(task: WakeTask, size: int = 0) -> str:
    """A prompt body with the parts a dispatch composes, padded to *size* bytes when it is shorter."""
    head = (
        f"You are the {task.role} agent for the kanban task at {task.dir}.\n\n"
        f"Read the status at {task.status} to see what earlier sessions left.\n\n"
        'Keep `$HOME`, "quotes", back\\slashes and é ü 漢 exactly as they are.\n\n'
        "## Repo map\n  src/shapes.py: area, perimeter\n\n## Context pack\n  def area(width, height):\n"
    )
    tail = "\n\nThe last line of the prompt, with no line end"
    line = "    a source line of the context pack that the role agent has to see unchanged\n"
    room = size - len((head + tail).encode())
    padding = (line * (room // len(line) + 1))[:room] if room > 0 else ""
    return head + padding + tail


def _lines_in_both(body: str, log: list[str]) -> list[str]:
    return [line for line in body.splitlines() if line.strip() and any(line in logged for logged in log)]


@pytest.mark.rule("DISP-12")
@pytest.mark.parametrize("installed", [False, True], ids=["missing", "installed"])
def test_a_missing_role_agent_definition_is_warned_about_by_name_and_the_dispatch_still_runs(writer, installed):
    definition = writer.work / "home/.claude/agents/writer.md"
    definition.parent.mkdir(parents=True)
    if installed:
        definition.write_text("---\nname: writer\n---\n", encoding="utf-8")

    writer.call_provider(_body(writer))

    warned = [line for line in writer.log if "WARNING" in line and str(definition) in line]
    assert len(warned) == (0 if installed else 1)
    assert call_count(writer.control) == 1
    assert writer.section("State") == "DONE"


@pytest.mark.rule("DISP-12")
@pytest.mark.parametrize(
    ("output", "captured"),
    [(None, True), ("", False), ("no usage here\n", False)],
    ids=["usage printed", "nothing printed", "output without usage"],
)
def test_only_a_dispatch_with_its_usage_captured_reports_capture_success(writer, output, captured):
    if output is not None:
        (writer.control / "success-payload.json").write_text(output, encoding="utf-8")

    writer.call_provider(_body(writer))

    reported = [line for line in writer.log if "token capture" in line and "success" in line]
    assert len(reported) == (1 if captured else 0), writer.log
    assert writer.tokens.get("captured", True) is captured


@pytest.mark.rule("DISP-12")
def test_empty_provider_output_writes_nothing_into_the_result_text(writer):
    (writer.control / "success-payload.json").write_text("", encoding="utf-8")
    (writer.work / "body").write_text(_body(writer), encoding="utf-8")

    writer.run("""
eval "real_$(declare -f provider_parse_output)"
provider_parse_output() {  # keep the result text the wake removes after it is logged
  local rc=0
  real_provider_parse_output "$@" || rc=$?
  cp "$2" "$WORK/result-text"
  return "$rc"
}
in_task call_provider
""")

    assert (writer.work / "result-text").read_bytes() == b""
    assert "{}" not in writer.log


@pytest.mark.rule("DISP-12")
def test_a_result_text_with_no_final_newline_keeps_its_own_line_in_the_wake_log(writer):
    usage = {"input_tokens": 1, "output_tokens": 1}
    payload = json.dumps(
        {
            "type": "result",
            "result": "first line\nthe agent's last words",
            "usage": usage,
        }
    )
    (writer.control / "success-payload.json").write_text(payload, encoding="utf-8")

    writer.call_provider(_body(writer))

    assert writer.log.count("the agent's last words") == 1, writer.log


# The kernel takes at most 131,072 bytes in one argument.
_ARGUMENT_LIMIT = 131_072


@pytest.mark.rule("DISP-13")
def test_the_role_agent_reads_the_prompt_word_for_word_and_the_log_holds_only_the_hand_over(
    writer,
):
    body = _body(writer, size=_ARGUMENT_LIMIT * 8 // 10)

    writer.call_provider(body)

    parts = sorted((writer.dir / "logs").glob("dispatch-prompt*.md"))
    first = writer.dir / "logs/dispatch-prompt.md"
    argv = call_argv(writer.control, 1)
    hand_over = argv[argv.index("-p") + 1]
    assert len(parts) > 1
    assert call_prompt(writer.control, 1) == body
    assert all(str(part) in hand_over for part in parts)
    assert _lines_in_both(body, [*argv, *writer.log]) == []
    assert sum(hand_over in line for line in writer.log) == 1
    size, digest = len(body.encode()), hashlib.sha256(body.encode()).hexdigest()
    expected = f"prompt: {first} ({size} bytes in {len(parts)} parts, sha256 {digest})"
    assert [line.partition(": ")[2] for line in writer.log if " prompt: " in line] == [expected]


@pytest.mark.rule("DISP-13")
def test_codex_receives_the_prompt_on_stdin(two_project_root, tmp_path):
    task = WakeTask(two_project_root, tmp_path, provider="codex")
    body = _body(task, size=_ARGUMENT_LIMIT * 8 // 10)

    task.call_provider(body)

    assert call_argv(task.control, 1)[-1] == "-"
    assert (task.control / "call-1-stdin.bin").read_bytes() == body.encode()
    assert _lines_in_both(body, [*call_argv(task.control, 1), *task.log]) == []


@pytest.mark.rule("DISP-13")
@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_with_prompt_files_off_the_prompt_is_one_argument_and_nothing_else_changes(
    two_project_root, tmp_path, provider
):
    task = WakeTask(two_project_root, tmp_path, provider=provider)
    task.set_kanban_cfg("[providers]\nprompt_files = false\n")

    task.run("""
with_files_then_without() {
  ( wd_prompt_files_enabled() { :; }; _wd_build_task_prompt; printf '%s' "$prompt" > "$WORK/with-files" )
  wd_invoke_task
}
in_task with_files_then_without
""")

    with_files = (tmp_path / "with-files").read_text(encoding="utf-8")
    opening = f"You are the writer agent for the kanban task at {task.dir}."
    assert with_files.startswith(opening)
    body = f"Use the writer subagent to process the kanban task at {task.dir}." + with_files.removeprefix(opening)
    argv = {
        "claude": [
            "--dangerously-skip-permissions",
            "-p",
            body,
            "--output-format",
            "json",
        ],
        "codex": ["exec", "--json", "--dangerously-bypass-approvals-and-sandbox", body],
    }
    assert call_argv(task.control, 1) == argv[provider]
    assert (task.control / "call-1-stdin.txt").read_text(encoding="utf-8").strip() == "/dev/null"
    assert not list((task.dir / "logs").glob("dispatch-prompt*"))
    assert not (task.dir / "logs/dispatch-sessions.txt").exists()
    assert not [line for line in task.log if " prompt: " in line]


@pytest.mark.rule("DISP-13")
@pytest.mark.parametrize(
    ("size", "started"),
    [(119_999, True), (120_000, False)],
    ids=["under the limit", "at the limit"],
)
def test_a_prompt_whose_files_cannot_be_written_goes_in_argv_or_fails_as_a_provider_that_cannot_start(
    writer, size, started
):
    # A folder in the way of the first prompt file: no user, root included, can write the file.
    (writer.dir / "logs/dispatch-prompt.md/in-the-way").mkdir(parents=True)
    body = _body(writer, size=size)
    assert len(body.encode()) == size

    writer.call_provider(body)

    refusals = [line for line in writer.log if "error:" in line and "wake-driver-prompt-files.unwritable" in line]
    assert len(refusals) == 1
    assert call_count(writer.control) == int(started)
    if started:
        opening = f"You are the writer agent for the kanban task at {writer.dir}."
        argv_opening = f"Use the writer subagent to process the kanban task at {writer.dir}."
        delivered = argv_opening + body.removeprefix(opening)
        assert call_argv(writer.control, 1)[:3] == [
            "--dangerously-skip-permissions",
            "-p",
            delivered,
        ]
    else:
        assert (writer.work / "exit").read_text(encoding="utf-8") != "0"
        assert writer.section("State") == "WORKING"


@pytest.mark.rule("DISP-13")
def test_the_prompt_still_travels_by_file_when_the_call_s_usage_cannot_be_captured(writer):
    # A file in the way of the folder that holds the provider's output while its usage is read.
    (writer.work / "temp").mkdir()
    (writer.work / "temp/token_capture").write_text("in the way\n", encoding="utf-8")
    body = _body(writer)

    writer.call_provider(body)

    assert call_prompt(writer.control, 1) == body
    assert _lines_in_both(body, [*call_argv(writer.control, 1), *writer.log]) == []


@pytest.mark.rule("DISP-13")
def test_no_line_of_the_prompt_a_dispatch_composes_reaches_the_batch_log(writer):
    writer.run("in_task wd_invoke_task")

    prompt = call_prompt(writer.control, 1)
    assert str(writer.status) in prompt
    assert _lines_in_both(prompt, writer.log) == []


@pytest.mark.rule("DISP-06")
def test_a_session_the_watchdog_stops_at_the_full_limit_is_blocked_as_a_per_task_timeout(writer):
    writer.set_kanban_cfg("max_task_seconds = 600\n")
    set_stub_mode(writer.control, "hang")

    # The watchdog's clock passes the limit once the agent has its prompt; the stub never ends by itself.
    writer.run("whole_task", JUMP_AT=str(writer.control / "call-1-prompt.txt"))

    assert (writer.section("State"), writer.section("Needs Human")) == ("BLOCKED", "yes")
    assert field(writer.status, "Block Record", "reason_code") == "per_task_timeout"
    assert writer.queue_line == f"- [B] {writer.task_id}"


@pytest.mark.rule("DISP-09")
def test_a_new_dispatch_starts_with_no_record_that_its_task_was_finalized(writer):
    # The record tells the sweeps that a DONE has passed the completion gate; this one is the last dispatch's.
    record = writer.dir / "logs/finalize.record"
    record.write_text("final_state=BACKLOG\npid=1\nfinalized_at=2026-01-14T09:00:00Z\n", encoding="utf-8")

    writer.run("in_task wd_invoke_task")

    assert (call_count(writer.control), writer.section("State")) == (1, "DONE")
    assert not record.exists()


# The invoke stage of a task prepared with $WORKTREE (when set) as its worktree, after $MEANWHILE ran: what an
# operator did while the wake prepared it. Its return code and PGAI_DEV_TREE_PATH afterwards go to $WORK/result.
_INVOKE_AFTER = """
dispatch() {
  _task_worktree_path="${WORKTREE:-}" _canonical_dev_tree_path="${TREE:-}"
  [[ -z "${WORKTREE:-}" || "$AGENT" != tester ]] || export PGAI_DEV_TREE_PATH="$WORKTREE"
  eval "$MEANWHILE"
  wd_invoke_task
}
pp_load_config project-a
rc=0; in_task dispatch || rc=$?
printf '%s %s' "$rc" "${PGAI_DEV_TREE_PATH:-}" > "$WORK/result"
"""


def _repo_task(root: pathlib.Path, work: pathlib.Path, repo: ThrowawayRepo, role: str) -> tuple[WakeTask, pathlib.Path]:
    """A *role* task of a release project whose dev tree is *repo*, and the path its worktree gets."""
    task = WakeTask(root, work, role=role)
    (task.project / "project.cfg").write_text(
        f"[project]\nproject_name = project-a\nworkflow_type = release\ndev_tree_path = {repo.tree}\n"
        "branch_prefix = ai_\n",
        encoding="utf-8",
    )
    return task, work / "worktrees" / "project-a" / task.task_id


@pytest.mark.rule("DISP-22")
@pytest.mark.parametrize(
    ("meanwhile", "state"),
    [
        ('sed -i "s/^BACKLOG$/WONT-DO/" "$task_status"', "WONT-DO"),
        ('sed -i "s/^BACKLOG$/DONE/" "$task_status"', "DONE"),
        ('sed -i "s/^BACKLOG$/BLOCKED/" "$task_status"', "BLOCKED"),
        ('rm "$task_status"', ""),
    ],
    ids=["retired", "closed", "blocked", "deleted"],
)
def test_a_task_that_left_backlog_while_it_was_prepared_is_not_started(writer, meanwhile, state):
    # A close writes the finalize record that keeps the closed task out of the sweeps' completion gate.
    record = writer.dir / "logs/finalize.record"
    record.write_text("final_state=DONE\npid=1\nfinalized_at=2026-01-14T09:00:00Z\n", encoding="utf-8")

    writer.run(_INVOKE_AFTER, MEANWHILE=meanwhile)

    assert (writer.work / "result").read_text(encoding="utf-8").split(" ")[0] == "3"
    assert call_count(writer.control) == 0
    assert (writer.section("State") if writer.status.exists() else "") == state
    assert writer.queue_line == f"- [ ] {writer.task_id}"
    assert record.exists()


@pytest.mark.rule("DISP-22")
def test_a_task_not_started_loses_its_worktree_and_keeps_the_commits_of_its_branch(
    two_project_root, tmp_path, throwaway_repo
):
    task, worktree = _repo_task(two_project_root, tmp_path, throwaway_repo, "coder")
    feature = f"ai_feature/{task.task_id}"
    throwaway_repo.git("worktree", "add", "-q", "-b", feature, str(worktree), BRANCH)
    (worktree / "work.txt").write_text("work\n", encoding="utf-8")
    throwaway_repo.git("-C", str(worktree), "add", "work.txt")
    throwaway_repo.git("-C", str(worktree), "commit", "-q", "-m", "earlier session")
    earlier = throwaway_repo.git("rev-parse", feature)

    task.run(
        _INVOKE_AFTER,
        MEANWHILE='sed -i "s/^BACKLOG$/WONT-DO/" "$task_status"',
        WORKTREE=str(worktree),
        TREE=str(throwaway_repo.tree),
        PGAI_WORKTREE_BASE=str(tmp_path / "worktrees"),
    )

    assert (call_count(task.control), task.section("State")) == (0, "WONT-DO")
    assert not worktree.exists()
    assert throwaway_repo.git("rev-parse", feature) == earlier


@pytest.mark.rule("DISP-22")
@pytest.mark.parametrize(
    ("meanwhile", "returned"),
    [('sed -i "s/^BACKLOG$/WONT-DO/" "$task_status"', "3"), ('_CURRENT_PROJECT=""', "2")],
    ids=["retired while prepared", "project name lost"],
)
def test_a_tester_dispatch_that_stops_before_its_session_gives_back_its_worktree_and_dev_tree_path(
    two_project_root, tmp_path, throwaway_repo, meanwhile, returned
):
    task, worktree = _repo_task(two_project_root, tmp_path, throwaway_repo, "tester")
    throwaway_repo.git("worktree", "add", "-q", "--detach", str(worktree), BRANCH)

    task.run(
        _INVOKE_AFTER,
        MEANWHILE=meanwhile,
        WORKTREE=str(worktree),
        TREE=str(throwaway_repo.tree),
        PGAI_WORKTREE_BASE=str(tmp_path / "worktrees"),
    )

    assert (tmp_path / "result").read_text(encoding="utf-8") == f"{returned} {throwaway_repo.tree}"
    assert call_count(task.control) == 0
    assert not worktree.exists()


@pytest.mark.rule("TEST-22")
@pytest.mark.parametrize(
    ("role", "setting", "level"),
    [
        ("coder", "integration_tests = off", "off"),
        ("tester", "integration_tests = full", "full"),
        ("tester", "integration_tests = everything", "standard"),
        ("cm", "", "standard"),
    ],
    ids=[
        "coder at off",
        "tester at full",
        "tester at an invalid level",
        "cm with no level set",
    ],
)
def test_every_dispatch_carries_the_project_s_integration_level(two_project_root, tmp_path, role, setting, level):
    task = WakeTask(two_project_root, tmp_path, role=role)
    task.set_project_cfg(f"[testing]\n{setting}\n")

    task.run("""
_wd_run_provider_with_telemetry_safeguard_retry() { env > "$WORK/agent.env"; }  # in place of the provider call
in_task wd_invoke_task
""")

    assert f"PGAI_INTEGRATION_TESTS={level}" in (tmp_path / "agent.env").read_text(encoding="utf-8").splitlines()


_BUILD_AT_EACH_LEVEL = """
for level in $LEVELS; do
  sed -i "s/^integration_tests = .*/integration_tests = $level/" "$PGAI_PROJECT_ROOT/project.cfg"
  for AGENT in $ROLES; do
    build() { _wd_build_task_prompt; printf '%s' "$prompt" > "$WORK/$AGENT-$level"; }
    in_task build
  done
done
"""


@pytest.mark.rule("TEST-22")
def test_a_tester_s_prompt_has_one_line_naming_the_level(two_project_root, tmp_path):
    task = WakeTask(two_project_root, tmp_path, role="tester")
    task.set_project_cfg("[testing]\nintegration_tests = off\n")

    named = {
        "off": "off",
        "standard": "standard",
        "full": "full",
        "everything": "standard",
    }
    task.run(_BUILD_AT_EACH_LEVEL, ROLES="tester", LEVELS=" ".join(named))

    for setting, level in named.items():
        prompt = (tmp_path / f"tester-{setting}").read_text(encoding="utf-8")
        naming = [line for line in prompt.splitlines() if "integration_tests" in line]
        assert len(naming) == 1, setting
        assert re.search(rf"level[^.]*: {level}\b", naming[0]), naming[0]


@pytest.mark.rule("TEST-22")
def test_no_other_role_s_prompt_changes_with_the_level(writer):
    roles = ["pm", "coder", "writer", "cm", "po"]
    writer.set_project_cfg("[testing]\nintegration_tests = off\n")

    writer.run(_BUILD_AT_EACH_LEVEL, ROLES=" ".join(roles), LEVELS="off full")

    for role in roles:
        prompts = {(writer.work / f"{role}-{level}").read_text(encoding="utf-8") for level in ("off", "full")}
        assert len(prompts) == 1, role
        assert "integration" not in prompts.pop().lower(), role
