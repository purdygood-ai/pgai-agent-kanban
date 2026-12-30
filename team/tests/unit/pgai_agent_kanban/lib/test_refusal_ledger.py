"""Tests of the most-recent-refusal record each project keeps."""

from __future__ import annotations

import pathlib
import sys

import pytest

from pgai_agent_kanban.lib import refusal_ledger
from pgai_agent_kanban.lib.error_contract import emit_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

LEDGER = "refusal-ledger.md"
RECORD = """\
# Refusal Ledger

## Refusal: 2026-01-15T12:00:00+00:00 — project-a — release.sh:git_step
- Context: install
- Error: gate.branch
- Message: the branch is wrong
"""


@pytest.fixture
def root(two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A root with project-a and project-b, resolved by this process, no project in scope."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    monkeypatch.setenv("KANBAN_ROOT", str(two_project_root))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)
    return two_project_root


def _script_env(root: pathlib.Path, tmp_path: pathlib.Path) -> dict[str, str]:
    """The environment of a script on *root* with project-a as the ambient project."""
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
        },
    )


def _projects_with_a_refusal(root: pathlib.Path) -> list[str]:
    return sorted(path.parent.name for path in root.rglob(LEDGER))


def _read_from_the_command_line(
    ledger: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, str]:
    """What ``latest-fields`` exits with and prints on each channel."""
    monkeypatch.setattr(sys, "argv", ["refusal_ledger.py", "latest-fields", str(ledger)])
    code = refusal_ledger.main()
    printed = capsys.readouterr()
    return code, printed.out, printed.err


@pytest.mark.rule("BLOCK-09")
@pytest.mark.parametrize(
    "emitter",
    ["python", "bash", "bash-without-KANBAN_ROOT"],
)
def test_the_newest_refusal_replaces_the_projects_record(
    root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, emitter: str
) -> None:
    if emitter == "python":
        monkeypatch.setenv("PGAI_PROJECT_NAME", "project-a")
        emit_error_contract("gate.first", "first message", "run first")
        emit_error_contract("gate.second", "second message", "run second")
    else:
        run_bash(
            tmp_path,
            "source scripts/lib/error_contract.sh\n"
            "pgai_emit_error_contract gate.first 'first message' 'run first'\n"
            "pgai_emit_error_contract gate.second 'second message' 'run second'\n",
            base_env=_script_env(root, tmp_path),
            extra_env={"KANBAN_ROOT": str(root)} if emitter == "bash" else None,
        )

    ledger = root / "projects/project-a" / LEDGER
    latest = refusal_ledger.read_latest(str(ledger))
    assert latest is not None
    assert (latest["project"], latest["error"]) == ("project-a", "gate.second")
    assert (latest["message"], latest["remedy"]) == ("second message", "run second")
    assert "gate.first" not in ledger.read_text(encoding="utf-8")
    assert _projects_with_a_refusal(root) == ["project-a"]


@pytest.mark.rule("BLOCK-09")
def test_a_refusal_with_no_project_in_scope_is_printed_and_recorded_nowhere(
    root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    emit_error_contract("gate.rootless", "no project here", "name a project")

    printed = capsys.readouterr().err.splitlines()
    assert [line.split(":", 1)[0] for line in printed] == ["error", "message", "remedy"]
    assert _projects_with_a_refusal(root) == []


@pytest.mark.rule("BLOCK-09")
@pytest.mark.parametrize(
    ("script", "expected_error"),
    [
        pytest.param("task-status.sh --project project-b --key CODER-20260115-001-gone --state DONE", None, id="task"),
        pytest.param("defer.sh --project project-b --until not-a-version", "defer.until_malformed", id="defer"),
        pytest.param(
            "defer.sh --project=project-b --until not-a-version", "defer.until_malformed", id="defer-equals-form"
        ),
        pytest.param(
            "set-version-ceiling.sh --project project-b --minor not-a-number",
            "set_version_ceiling.invalid_ceiling",
            id="version-ceiling",
        ),
        pytest.param("why.sh --project project-b --details", "defer_posture.campaign_unparseable", id="why-details"),
    ],
)
def test_a_refusal_under_the_project_flag_is_recorded_for_that_project(
    root: pathlib.Path, tmp_path: pathlib.Path, script: str, expected_error: str | None
) -> None:
    # The campaign file only why.sh reads: no until= line, which it refuses.
    (root / "projects/project-b/DEFER-LOW-BUGS").write_text("no target\n", encoding="utf-8")

    result = run_bash(tmp_path, f"bash scripts/{script}", base_env=_script_env(root, tmp_path))

    assert result.returncode != 0
    assert expected_error is None or expected_error in result.stderr
    assert _projects_with_a_refusal(root) == ["project-b"]


@pytest.mark.rule("BLOCK-09")
@pytest.mark.parametrize(
    ("script", "ambient", "recorded"),
    [
        pytest.param(
            "set-version-ceiling.sh --minor not-a-number", "project-a", ["project-a"], id="no-flag-takes-the-environment"
        ),
        pytest.param("set-version-ceiling.sh --minor not-a-number", None, [], id="neither-is-recorded-nowhere"),
        pytest.param("defer.sh --project no-such-app --until v1.2.3", "project-a", [], id="unregistered-project"),
        pytest.param("undefer.sh --project project", "project-a", [], id="ambiguous-project"),
    ],
)
def test_a_refusal_without_a_registered_project_flag_is_recorded_as_the_environment_says(
    root: pathlib.Path, tmp_path: pathlib.Path, script: str, ambient: str | None, recorded: list[str]
) -> None:
    env = _script_env(root, tmp_path)
    if ambient is None:
        env.pop("PGAI_PROJECT_NAME")

    result = run_bash(tmp_path, f"bash scripts/{script}", base_env=env)

    assert result.returncode != 0
    assert _projects_with_a_refusal(root) == recorded
    assert not (root / "projects/no-such-app").exists()
    assert "refusal_ledger:" not in result.stderr


@pytest.mark.rule("BLOCK-09")
@pytest.mark.parametrize("emitter", ["python", "bash"])
@pytest.mark.parametrize(
    ("name", "recorded"),
    [
        pytest.param("solo-app", ["solo-app"], id="registered-name"),
        pytest.param("solo", ["solo-app"], id="the-start-of-one-name-up-to-a-hyphen"),
        pytest.param("project", [], id="the-start-of-two-names"),
        pytest.param("sol", [], id="not-up-to-a-hyphen"),
    ],
)
def test_a_name_is_recorded_for_the_one_registered_project_it_starts(
    root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, emitter: str, name: str, recorded
) -> None:
    with (root / "projects.cfg").open("a", encoding="utf-8") as registry:
        registry.write("\n[project:solo-app]\npriority=3\nenabled=true\n")

    if emitter == "python":
        monkeypatch.setenv("PGAI_PROJECT_NAME", name)
        emit_error_contract("gate.named", "named message", "run named", file=sys.stderr)
    else:
        env = _script_env(root, tmp_path) | {"PGAI_PROJECT_NAME": name}
        run_bash(tmp_path, "source scripts/lib/error_contract.sh\npgai_emit_error_contract gate.named m r\n", base_env=env)

    assert _projects_with_a_refusal(root) == recorded
    assert not (root / "projects" / name).exists() or name in recorded
    if recorded:
        latest = refusal_ledger.read_latest(str(root / "projects" / recorded[0] / LEDGER))
        assert latest is not None and latest["project"] == recorded[0]


@pytest.mark.rule("BLOCK-09")
@pytest.mark.parametrize("emitter", ["python", "bash", "script"])
@pytest.mark.parametrize(
    ("name", "recorded"),
    [
        pytest.param("project-b", ["project-b"], id="a-project-folder-that-exists"),
        pytest.param("no-such-app", [], id="a-project-folder-that-does-not"),
    ],
)
def test_a_root_with_no_registry_records_only_for_a_project_folder_it_has(
    root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, emitter: str, name: str, recorded
) -> None:
    (root / "projects.cfg").unlink()

    if emitter == "python":
        monkeypatch.setenv("PGAI_PROJECT_NAME", name)
        emit_error_contract("gate.named", "named message", "run named", file=sys.stderr)
    elif emitter == "bash":
        env = _script_env(root, tmp_path) | {"PGAI_PROJECT_NAME": name}
        run_bash(tmp_path, "source scripts/lib/error_contract.sh\npgai_emit_error_contract gate.named m r\n", base_env=env)
    else:
        result = run_bash(
            tmp_path, f"bash scripts/defer.sh --project {name} --until not-a-version", base_env=_script_env(root, tmp_path)
        )
        assert result.returncode != 0

    assert _projects_with_a_refusal(root) == recorded
    assert (root / "projects" / name).is_dir() == bool(recorded)


@pytest.mark.rule("BLOCK-09")
def test_a_project_that_never_refused_reads_as_no_refusal(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _err = _read_from_the_command_line(root / "projects/project-a" / LEDGER, monkeypatch, capsys)

    assert (code, out) == (0, "found=false\n")


@pytest.mark.rule("BLOCK-09")
@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"these words are no record\n", id="no-record-header"),
        pytest.param(RECORD.encode(), id="record-without-a-remedy"),
        pytest.param(RECORD.encode() + b"- Remedy: \xff\xfe\n", id="bytes-that-are-not-text"),
    ],
)
def test_a_garbled_ledger_is_reported_as_unreadable_not_as_no_refusal(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    ledger = root / "projects/project-a" / LEDGER
    ledger.write_bytes(content)

    code, out, err = _read_from_the_command_line(ledger, monkeypatch, capsys)

    assert (code, out) == (1, "")
    assert str(ledger) in err
    assert err.count("\n") == 1 and "Traceback" not in err


@pytest.mark.rule("BLOCK-09")
def test_a_record_with_letters_beyond_ascii_is_read(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = root / "projects/project-a" / LEDGER
    ledger.write_text(RECORD.replace("the branch is wrong", "the branch is wrong — é") + "- Remedy: fix it\n", "utf-8")

    code, out, _err = _read_from_the_command_line(ledger, monkeypatch, capsys)

    assert code == 0
    assert "message=the branch is wrong — é\n" in out


@pytest.mark.rule("BLOCK-09")
def test_the_next_refusal_replaces_a_ledger_that_is_not_text(root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = root / "projects/project-a" / LEDGER
    ledger.write_bytes(RECORD.encode() + b"- Remedy: \xff\xfe\n")
    monkeypatch.setenv("PGAI_PROJECT_NAME", "project-a")

    emit_error_contract("gate.after", "after message", "run after", file=sys.stderr)

    latest = refusal_ledger.read_latest(str(ledger))
    assert latest is not None and latest["error"] == "gate.after"
