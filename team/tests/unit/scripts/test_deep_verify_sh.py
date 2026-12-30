"""Tests of scripts/deep-verify.sh: running a project's own hook, its verdict, its record and its bugs."""

from __future__ import annotations

import contextlib
import dataclasses
import os
import pathlib
import shlex
import signal

import pytest

from pgai_agent_kanban.deep_verify.ledger import parse_records
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

TEAM_DIR = pathlib.Path(__file__).resolve().parents[3]
IN_THE_WINDOW = "2026-01-15T03:15:00+00:00"  # the default off-hours window is 03:00-03:59 UTC


@dataclasses.dataclass
class DeepVerify:
    """One project with a dev tree and a place for its hook, and the command run on it."""

    tmp_path: pathlib.Path
    root: pathlib.Path
    repo: ThrowawayRepo

    @property
    def project(self) -> pathlib.Path:
        return self.root / "projects" / "project-a"

    @property
    def hook(self) -> pathlib.Path:
        return self.project / "hooks" / "deep-verify.sh"

    @property
    def ledger(self) -> pathlib.Path:
        return self.project / "deep-verify-ledger.md"

    @property
    def ran(self) -> pathlib.Path:
        """The file every hook of these tests leaves behind."""
        return self.tmp_path / "hook-ran"

    def write_hook(self, body: str, path: pathlib.Path | None = None, mode: int = 0o755) -> pathlib.Path:
        path = path or self.hook
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/bash\necho $$ > {shlex.quote(str(self.ran))}\n{body}\n", encoding="utf-8")
        path.chmod(mode)
        return path

    def set_hooks_key(self, line: str) -> None:
        with (self.project / "project.cfg").open("a", encoding="utf-8") as cfg:
            cfg.write(f"\n[hooks]\n{line}\n")

    def write_record(self, timestamp: str, verdict: str = "passed") -> str:
        text = (
            f"# Deep-Verify Ledger\n\n## Deep-Verify Run: {timestamp} — project-a — v1.0.0\n"
            f"- Commit: 0123abc\n- Verdict: {verdict}\n- Hook: /srv/hook.sh\n- Hook Source: kanban-side\n"
        )
        self.ledger.write_text(text, encoding="utf-8")
        return text

    def run(self, *args: str, extra_env: dict[str, str] | None = None) -> BashResult:
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "PGAI_DEV_TREE_PATH": str(self.repo.tree),
                **(extra_env or {}),
            },
        )
        command = shlex.join(["bash", "scripts/deep-verify.sh", "--project", "project-a", *args])
        return run_bash(self.tmp_path, command, base_env=env)

    def verdicts(self) -> list[str]:
        return [record["verdict"] for record in parse_records(str(self.ledger))]

    def bugs(self) -> dict[str, str]:
        """Every bug file of the project with the check it names."""
        texts = {path.name: path.read_text(encoding="utf-8") for path in self.project.glob("bugs/BUG-*.md")}
        return {name: text.split("## Deep-Verify Check\n", 1)[1].split("\n")[0] for name, text in texts.items()}

    def files(self) -> dict[str, bytes]:
        """Every file of the kanban root, by its path there, but a project's refusal ledger: a refusal
        under --project is recorded there, a diagnostic record and not a write of the run."""
        return {
            str(p.relative_to(self.root)): p.read_bytes()
            for p in self.root.rglob("*")
            if p.is_file() and p.name != "refusal-ledger.md"
        }


@pytest.fixture
def verify(tmp_path, two_project_root, throwaway_repo) -> DeepVerify:
    return DeepVerify(tmp_path, two_project_root, throwaway_repo)


@pytest.fixture
def left_behind(tmp_path):
    """A file for the pid of a process a hook leaves running; the process is ended at teardown."""
    pid_file = tmp_path / "left-behind.pid"
    yield pid_file
    if pid_file.exists():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


# What the image-build lane prints on a host with no container engine, where one test that needs none fails.
LANE_WITH_NO_BUILD = """\
[cold-build] SKIP — docker is not installed
FAILED tests/cold/test_doctor.py::test_answers - AssertionError: no answer
"""


@pytest.mark.rule("TEST-12", "TEST-23")
@pytest.mark.parametrize(
    ("body", "verdict", "failed_checks", "status"),
    [
        pytest.param("echo all good", "passed", [], 0, id="nothing-reported"),
        pytest.param("echo 'DEEP-VERIFY-PARTIAL no engine on this host'", "partial", [], 0, id="part-left-out"),
        pytest.param("echo broken; exit 3", "failed", ["hook"], 1, id="non-zero-exit-with-no-fail-line"),
        pytest.param("exit 124", "failed", ["hook"], 1, id="exit-124-inside-the-limit"),
    ],
)
def test_a_run_records_its_verdict_and_exits_by_it(verify, body, verdict, failed_checks, status):
    verify.write_hook(body)
    done = verify.run()
    assert done.returncode == status, done.stderr
    records = parse_records(str(verify.ledger))
    assert [(r["verdict"], r["failed_checks"]) for r in records] == [(verdict, failed_checks)]


@pytest.mark.rule("TEST-12")
def test_a_lane_that_built_nothing_is_not_recorded_as_a_build_failure(verify):
    lane_log = verify.tmp_path / "lane.log"
    lane_log.write_text(LANE_WITH_NO_BUILD, encoding="utf-8")
    verify.write_hook(
        f"cd {shlex.quote(str(TEAM_DIR))} && "
        f"python3 -m pgai_agent_kanban.deep_verify.classify --result-lines 1 {shlex.quote(str(lane_log))}"
    )
    verify.run()
    [record] = parse_records(str(verify.ledger))
    assert record["partial_reasons"] != []
    assert [check for check in record["failed_checks"] if check.startswith("cold-build/")] == []


@pytest.mark.rule("TEST-23")
def test_a_run_past_its_time_limit_is_timed_out_and_files_one_bug(verify):
    verify.set_hooks_key("deep_verify_hook_timeout_seconds = 1")
    verify.write_hook("exec tail -f /dev/null")
    done = verify.run()
    assert (done.returncode, verify.verdicts()) == (1, ["timed-out"])
    assert list(verify.bugs().values()) == ["`hook`"]


@pytest.mark.rule("TEST-23")
def test_the_bug_of_a_hook_that_fails_with_no_fail_line_gives_its_exit_code_and_its_last_output_line(verify):
    verify.write_hook("echo started; echo 'libfoo: no such library' >&2; exit 3")
    done = verify.run()
    assert done.returncode == 1
    [bug] = verify.project.glob("bugs/BUG-*.md")
    [reason] = [line for line in bug.read_text(encoding="utf-8").splitlines() if line.startswith("- Reason: ")]
    assert "exited 3" in reason and "libfoo: no such library" in reason


@pytest.mark.rule("TEST-23")
def test_a_background_process_holding_the_output_does_not_time_the_hook_out(verify, left_behind):
    verify.set_hooks_key("deep_verify_hook_timeout_seconds = 8")
    verify.write_hook(f"tail -f /dev/null &\necho $! > {shlex.quote(str(left_behind))}")
    done = verify.run()
    assert (done.returncode, verify.verdicts()) == (0, ["passed"])


def _bug(number: int, check: str, status: str) -> str:
    return (
        f"# BUG-000{number}: {check} fails\n\n## ID\nBUG-000{number}\n\n## Status\n{status}\n\n"
        f"## Deep-Verify Check\n`{check}`\n"
    )


@pytest.mark.rule("TEST-23")
def test_each_failed_check_gets_one_bug_or_cites_the_live_bug_that_names_it(verify):
    bugs = verify.project / "bugs"
    bugs.mkdir()
    statuses = {"compile": "open", "lint": "running", "links": "needs-operator", "smoke": "fixed"}
    for number, (check, status) in enumerate(statuses.items(), start=1):
        (bugs / f"BUG-000{number}-{check}.md").write_text(_bug(number, check, status), encoding="utf-8")
    before = {path.name: path.read_text(encoding="utf-8") for path in bugs.iterdir()}
    # Fail lines decide the verdict whatever the exit code; "matrix/gcc" has no bug yet, "smoke" only a closed one.
    verify.write_hook("\n".join(f"echo 'DEEP-VERIFY-FAIL {c} :: went wrong :: '" for c in [*statuses, "matrix/gcc"]))

    done = verify.run()

    assert (done.returncode, verify.verdicts()) == (1, ["failed"])
    filed = [check for name, check in verify.bugs().items() if name not in before]
    assert sorted(filed) == ["`matrix/gcc`", "`smoke`"]
    assert {name: (bugs / name).read_text(encoding="utf-8") for name in before} == before
    assert [bug for bug in ("BUG-0001", "BUG-0002", "BUG-0003") if bug not in done.stdout] == []


@pytest.mark.rule("TEST-23")
def test_filing_during_an_open_release_writes_only_the_bugs_folder(verify):
    state = verify.project / "release-state.md"
    state.write_text(state.read_text().replace("## Active RC\nnone", "## Active RC\nai_rc/v1.1.0"), encoding="utf-8")
    verify.write_hook("echo 'DEEP-VERIFY-FAIL compile :: went wrong :: '")
    before = verify.files()

    verify.run()

    after = verify.files()
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    # Beside the bug, a run writes its own record (and that file's lock) and its own log folder.
    own = ("projects/project-a/deep-verify-ledger.md", "projects/project-a/.deep-verify-ledger.md.lock")
    others = {n for n in changed if n not in own and not n.startswith("projects/project-a/logs/deep-verify/")}
    assert others != set()
    assert {str(pathlib.PurePath(name).parent) for name in others} == {"projects/project-a/bugs"}


@pytest.mark.rule("TEST-23")
def test_a_result_that_cannot_be_read_exits_1_with_no_record_and_no_bug(verify):
    verify.write_hook('rm "$PGAI_DEEP_VERIFY_LOG_DIR/output.log"')
    done = verify.run()
    assert done.returncode == 1
    assert not verify.ledger.exists()
    assert list(verify.project.glob("bugs/BUG-*")) == []


@pytest.mark.rule("TEST-12")
def test_a_run_whose_record_cannot_be_written_exits_1(verify):
    verify.ledger.mkdir()
    verify.write_hook("exit 0")
    done = verify.run()
    assert verify.ran.exists()
    assert done.returncode == 1
    assert str(verify.ledger) in done.stderr


@pytest.mark.rule("TEST-12")
def test_a_hand_edited_record_with_a_misspelled_verdict_does_not_stop_the_next_scheduled_record(verify):
    hand_edited = verify.write_record("2026-01-14T03:15:00+00:00", verdict="pased")
    verify.write_hook("exit 0")
    done = verify.run("--scheduled", extra_env={"PGAI_DEEP_VERIFY_NOW": IN_THE_WINDOW})
    assert done.returncode == 0, done.stderr
    assert verify.verdicts() == ["pased", "passed"]
    assert verify.ledger.read_text(encoding="utf-8").startswith(hand_edited)
    assert str(verify.ledger) in done.stdout


@pytest.mark.rule("TEST-12", "TEST-24")
def test_a_project_with_no_hook_runs_records_and_files_nothing(verify):
    before = verify.files()
    done = verify.run()
    assert (done.returncode, verify.files()) == (0, before)
    assert done.stdout.splitlines() == ["deep-verify hook: none configured"]


@pytest.mark.rule("TEST-12", "TEST-24")
@pytest.mark.parametrize("missing", [False, True], ids=["not-executable", "missing"])
def test_a_hook_that_cannot_run_is_skipped_with_a_warning(verify, missing):
    if missing:
        hook = verify.tmp_path / "gone.sh"
        verify.set_hooks_key(f"deep_verify_hook = {hook}")
    else:
        hook = verify.write_hook("exit 1", mode=0o644)
    before = verify.files()
    done = verify.run()
    assert done.returncode == 0
    assert (verify.ran.exists(), verify.files()) == (False, before)
    warning = [line for line in (done.stdout + done.stderr).splitlines() if line.startswith("[deep-verify]")]
    assert len(warning) == 1 and str(hook) in warning[0]


@pytest.mark.rule("TEST-12", "TEST-24")
def test_a_dry_run_prints_the_hook_and_its_command_and_writes_nothing(verify):
    verify.write_hook("exit 0")
    before = verify.files()
    done = verify.run("--dry-run", "--", "--quick", "two words")
    assert done.returncode == 0, done.stderr
    assert (verify.ran.exists(), verify.files()) == (False, before)
    resolution, command = done.stdout.splitlines()
    assert resolution == f"deep-verify hook: {verify.hook} (source: kanban-side)"
    assert f"{verify.hook} --quick two\\ words " in command


@pytest.mark.rule("TEST-24")
def test_a_repository_hook_that_is_not_executable_is_refused(verify):
    verify.set_hooks_key("allow_in_repo_hooks = true")
    hook = verify.write_hook("exit 0", verify.repo.tree / ".pgai/hooks/deep-verify.sh", mode=0o644)
    before = verify.files()
    done = verify.run()
    assert (done.returncode, verify.ran.exists(), verify.files()) == (1, False, before)
    assert f"chmod +x {hook}" in done.stderr


@pytest.mark.rule("TEST-24")
@pytest.mark.parametrize("option", [["--image", "all"], ["--image=all"], ["--operator-approved"]], ids=" ".join)
def test_a_hook_option_before_the_separator_is_refused_before_anything_runs(verify, option):
    verify.write_hook("exit 0")
    before = verify.files()
    done = verify.run(*option)
    assert (done.returncode, verify.ran.exists(), verify.files()) == (1, False, before)
    # The remedy is the same command with the option after a bare --.
    assert f"--project project-a -- {' '.join(option)}" in done.stderr


@pytest.mark.rule("TEST-24")
def test_the_hook_gets_the_commit_its_arguments_and_its_variables(verify):
    commit = verify.repo.commit("VERSION", "v1.2.3\n")
    seen = verify.tmp_path / "seen"
    verify.write_hook(
        f'{{ printf \'arg=%s\\n\' "$@"; echo "cwd=$PWD"; env | grep ^PGAI_; '
        f"echo \"group=$(ps -o pgid= -p $$ | tr -d ' ')\"; "
        f'[[ -d "$PGAI_DEEP_VERIFY_LOG_DIR" ]] && echo log-folder; }} > {shlex.quote(str(seen))}'
    )
    done = verify.run("--", "--quick", "two words", "", "--image", "*", "--", "--dry-run")
    assert done.returncode == 0, done.stderr
    lines = seen.read_text(encoding="utf-8").splitlines()
    given = [line.removeprefix("arg=") for line in lines if line.startswith("arg=")]
    assert given == ["--quick", "two words", "", "--image", "*", "--", "--dry-run"]
    assert {
        f"cwd={verify.repo.tree}",
        "PGAI_PROJECT_NAME=project-a",
        f"PGAI_DEV_TREE_PATH={verify.repo.tree}",
        f"PGAI_KANBAN_ROOT={verify.root}",
        "PGAI_DEEP_VERIFY_VERSION=v1.2.3",
        f"group={verify.ran.read_text().strip()}",
        "log-folder",
    } - set(lines) == set()
    variables = dict(line.split("=", 1) for line in lines if line.startswith("PGAI_"))
    assert pathlib.Path(variables["PGAI_PROJECT_ROOT"]) == verify.project
    assert len(variables["PGAI_DEEP_VERIFY_COMMIT"]) >= 7 and commit.startswith(variables["PGAI_DEEP_VERIFY_COMMIT"])


@pytest.mark.rule("TEST-24")
def test_two_runs_in_one_second_have_log_folders_of_their_own(verify, fixed_clock):
    seen = verify.tmp_path / "seen"
    earlier = verify.project / "logs/deep-verify/20260115T120000Z"
    earlier.mkdir(parents=True)
    verify.write_hook(f'echo "$PGAI_DEEP_VERIFY_LOG_DIR" > {shlex.quote(str(seen))}')
    verify.run(extra_env=fixed_clock.env)
    given = pathlib.Path(seen.read_text().strip())
    assert given.parent == earlier.parent and given != earlier and given.name.startswith(earlier.name)
    assert list(earlier.iterdir()) == []


@pytest.mark.rule("TEST-24")
@pytest.mark.parametrize("value", ["0", "10m"])
def test_a_time_limit_that_is_not_a_positive_whole_number_warns_and_takes_the_default(verify, value):
    verify.set_hooks_key(f"deep_verify_hook_timeout_seconds = {value}")
    verify.write_hook("exit 0")
    done = verify.run("--dry-run")
    assert "deep_verify_hook_timeout_seconds" in done.stderr
    assert " 3600s " in done.stdout


@pytest.mark.rule("TEST-12", "TEST-25")
@pytest.mark.parametrize(
    ("last_run", "now"),
    [
        pytest.param("2026-01-09T03:15:00+00:00", IN_THE_WINDOW, id="ran-six-days-ago"),
        pytest.param("2025-12-01T03:15:00+00:00", "2026-01-15T12:00:00+00:00", id="outside-the-window"),
    ],
)
def test_a_scheduled_run_that_is_not_due_prints_one_line_and_starts_and_writes_nothing(verify, last_run, now):
    verify.write_record(last_run)
    verify.write_hook("exit 0")
    before = verify.files()
    done = verify.run("--scheduled", extra_env={"PGAI_DEEP_VERIFY_NOW": now})
    assert done.returncode == 0, done.stderr
    assert (verify.ran.exists(), verify.files()) == (False, before)
    [line] = (done.stdout + done.stderr).splitlines()
    assert "project-a" in line


@pytest.mark.rule("TEST-25")
def test_an_unrecognized_schedule_value_is_refused_before_the_hook_runs(verify):
    with (verify.project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[release]\ndeep_verify = weeky\n")
    verify.write_hook("exit 0")
    before = verify.files()
    done = verify.run("--scheduled", extra_env={"PGAI_DEEP_VERIFY_NOW": IN_THE_WINDOW})
    assert (done.returncode, verify.ran.exists(), verify.files()) == (1, False, before)
    assert "weeky" in done.stderr and str(verify.project / "project.cfg") in done.stderr


@pytest.mark.rule("TEST-25")
def test_a_ledger_that_cannot_be_read_gets_one_line_and_counts_as_never_verified(verify):
    verify.ledger.write_text("# Deep-Verify Ledger\n\npassed last week, all good\n", encoding="utf-8")
    verify.write_hook("exit 0")
    done = verify.run("--scheduled", extra_env={"PGAI_DEEP_VERIFY_NOW": IN_THE_WINDOW})
    assert done.returncode == 0, done.stderr
    about_the_ledger = [line for line in (done.stdout + done.stderr).splitlines() if str(verify.ledger) in line]
    assert len(about_the_ledger) == 1
    assert verify.ran.exists()
    assert verify.verdicts() == ["passed"]


@pytest.mark.rule("TEST-25")
def test_scheduled_arguments_reach_the_hook_ahead_of_the_words_after_the_separator(verify):
    seen = verify.tmp_path / "seen"
    verify.set_hooks_key("deep_verify_scheduled_args = --image all 'two words'")
    verify.write_hook(f"printf '%s\\n' \"$@\" > {shlex.quote(str(seen))}")
    done = verify.run("--scheduled", "--", "--quick", "last one", extra_env={"PGAI_DEEP_VERIFY_NOW": IN_THE_WINDOW})
    assert done.returncode == 0, done.stderr
    assert seen.read_text(encoding="utf-8").splitlines() == ["--image", "all", "two words", "--quick", "last one"]


@pytest.mark.rule("TEST-25")
def test_scheduled_arguments_that_are_not_shell_words_are_refused_before_the_hook_runs(verify):
    verify.set_hooks_key("deep_verify_scheduled_args = --image 'all")
    verify.write_hook("exit 0")
    before = verify.files()
    done = verify.run("--scheduled", extra_env={"PGAI_DEEP_VERIFY_NOW": IN_THE_WINDOW})
    assert (done.returncode, verify.ran.exists(), verify.files()) == (1, False, before)
    assert "deep_verify_scheduled_args" in done.stderr and str(verify.project / "project.cfg") in done.stderr


def _run_every_project(verify: DeepVerify) -> BashResult:
    """The scheduled command with no --project, inside the window."""
    env = build_scrubbed_env(
        home_dir=verify.tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(verify.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(verify.tmp_path / "temp"),
            "PGAI_DEV_TREE_PATH": str(verify.repo.tree),
            "PGAI_DEEP_VERIFY_NOW": IN_THE_WINDOW,
        },
    )
    return run_bash(verify.tmp_path, "bash scripts/deep-verify.sh --scheduled", base_env=env)


@pytest.mark.rule("TEST-25")
@pytest.mark.parametrize(
    ("failing", "status"),
    [
        pytest.param(None, 0, id="none-fails"),
        pytest.param("project-a", 1, id="one-fails"),
    ],
)
def test_a_scheduled_run_of_no_named_project_runs_each_active_project_once(verify, failing, status):
    runs = verify.tmp_path / "runs"
    (add_registered_project(verify.root, "project-c") / "HALT").touch()  # a halted project is not active
    for name in ("project-a", "project-b", "project-c"):
        verify.write_hook(
            f'echo "$PGAI_PROJECT_NAME" >> {shlex.quote(str(runs))}\nexit {3 if name == failing else 0}',
            verify.root / "projects" / name / "hooks" / "deep-verify.sh",
        )

    done = _run_every_project(verify)

    assert done.returncode == status, done.stderr
    assert sorted(runs.read_text(encoding="utf-8").splitlines()) == ["project-a", "project-b"]
