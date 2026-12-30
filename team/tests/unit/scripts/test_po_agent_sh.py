"""scripts/po-agent.sh: what a draft run (--output) leaves behind, the path a full run names, and its session's environment."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from pgai_agent_kanban.lib.filename_contract import is_semver_filename
from tests.fixtures.claude_provider_stub import call_count, call_env
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

BRIEF = "# Faster boot\n\n## Target Version\nv0.4.0\n\n## Summary\nThe boot takes a minute.\n"
DRAFT = "the draft of this run\n"

# What the session's stand-in writes: the draft, to every markdown file its prompt names, except the brief.
_WRITE_DRAFTS = """\
grep -oE '/[^[:space:]]+\\.md' <<< "$*" | sort -u | grep -vxF "$BRIEF" | while read -r path; do
  printf 'the draft of this run\\n' > "$path"
done
"""
# The provider's answer at the end of a session.
_ANSWER = """echo '{"type": "result", "result": "done", "usage": {}}'\n"""
# The session's stand-in.
_SESSION = _WRITE_DRAFTS + _ANSWER


@pytest.fixture
def provider(recording_shims: RecordingShims) -> Shim:
    return recording_shims.add("claude", body=_SESSION)


def _po_agent(tmp_path: pathlib.Path, root: pathlib.Path, bin_dir: pathlib.Path, args: str) -> BashResult:
    """Run po-agent.sh on a brief for v0.4.0 named ``faster-boot.md`` with *args*, *bin_dir* first on PATH.

    ``$DRAFTS`` in *args* is ``tmp_path/drafts``.
    """
    brief = tmp_path / "faster-boot.md"
    brief.write_text(BRIEF, encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
            "BRIEF": str(brief),
            "DRAFTS": str(tmp_path / "drafts"),
        },
    )
    return run_bash(tmp_path, f'bash scripts/po-agent.sh "$BRIEF" {args}', base_env=env)


def _draft(tmp_path: pathlib.Path, root: pathlib.Path, provider: Shim) -> BashResult:
    """Run po-agent.sh on a brief for v0.4.0 named ``faster-boot.md``, with ``tmp_path/drafts`` as its folder."""
    return _po_agent(tmp_path, root, provider.path.parent, '--output "$DRAFTS"')


def _files(folder: pathlib.Path) -> dict[str, str]:
    """Every file below *folder*, by its path there, with its text."""
    return {
        str(path.relative_to(folder)): path.read_text(encoding="utf-8") for path in folder.rglob("*") if path.is_file()
    }


@pytest.mark.rule("INTAKE-03")
def test_a_draft_run_writes_one_document_to_the_named_folder_and_nothing_under_projects(
    tmp_path, two_project_root, provider
):
    projects = _files(two_project_root / "projects")

    result = _draft(tmp_path, two_project_root, provider)

    assert result.returncode == 0, result.stderr
    assert len(provider.calls) == 1
    assert _files(tmp_path / "drafts") == {"v0.4.0-faster-boot.md": DRAFT}
    assert result.stdout.splitlines()[-1] == f"DRAFT: {tmp_path}/drafts/v0.4.0-faster-boot.md"
    assert _files(two_project_root / "projects") == projects


@pytest.mark.rule("INTAKE-03")
@pytest.mark.parametrize(
    ("existing", "written"),
    [
        pytest.param(["v0.4.0-faster-boot.md"], "v0.4.0-faster-boot-2.md", id="one draft there"),
        pytest.param(
            ["v0.4.0-faster-boot.md", "v0.4.0-faster-boot-2.md"], "v0.4.0-faster-boot-3.md", id="two drafts there"
        ),
    ],
)
def test_a_name_clash_keeps_every_existing_draft_and_numbers_the_new_one(
    tmp_path, two_project_root, provider, existing, written
):
    (tmp_path / "drafts").mkdir()
    kept = {name: f"an earlier draft, {name}\n" for name in existing}
    for name, text in kept.items():
        (tmp_path / "drafts" / name).write_text(text, encoding="utf-8")

    result = _draft(tmp_path, two_project_root, provider)

    assert result.returncode == 0, result.stderr
    assert _files(tmp_path / "drafts") == kept | {written: DRAFT}
    assert result.stdout.splitlines()[-1] == f"DRAFT: {tmp_path}/drafts/{written}"


@pytest.mark.rule("INTAKE-03")
def test_a_draft_run_whose_session_wrote_no_draft_fails_and_names_the_missing_path(
    tmp_path, two_project_root, recording_shims
):
    session = recording_shims.add("claude", body=_ANSWER)

    result = _po_agent(tmp_path, two_project_root, session.path.parent, '--output "$DRAFTS"')

    assert result.returncode == 1
    assert not any(line.startswith("DRAFT:") for line in result.stdout.splitlines())
    assert "po_agent.draft_missing" in result.stderr
    assert f"{tmp_path}/drafts/v0.4.0-faster-boot.md" in result.stderr
    assert _files(tmp_path / "drafts") == {}


@pytest.mark.rule("INTAKE-12")
def test_the_full_mode_session_is_given_the_whole_path_of_the_requirements_document(
    tmp_path, two_project_root, provider
):
    requirements = two_project_root / "projects" / "project-a" / "requirements"

    result = _po_agent(tmp_path, two_project_root, provider.path.parent, "--project project-a")

    assert result.returncode == 0, result.stderr
    assert len(provider.calls) == 1
    words = " ".join(provider.calls[0]).split()
    named = sorted({word.rstrip(".,") for word in words if word.startswith(f"{requirements}/")})
    assert named == [f"{requirements}/v0.4.0-faster-boot.md"]
    assert is_semver_filename("v0.4.0-faster-boot.md")


@pytest.mark.rule("INTAKE-12")
def test_the_dry_run_preview_shows_the_requirements_path_the_session_would_get(
    tmp_path, two_project_root, provider
):
    result = _po_agent(tmp_path, two_project_root, provider.path.parent, "--project project-a --dry-run")

    assert result.returncode == 0, result.stderr
    assert f"{two_project_root}/projects/project-a/requirements/v0.4.0-faster-boot.md" in result.stdout
    assert provider.calls == []


@pytest.mark.rule("INTAKE-11")
def test_the_session_cli_gets_what_secrets_and_claude_env_set_and_no_output_shows_it(
    tmp_path, two_project_root, stand_in_claude, wake_env_files, recording_shims
):
    wake_env_files.write(two_project_root)
    # The session writes the draft its prompt names, then the stand-in records the call.
    stand_in = shlex.quote(str(stand_in_claude.bin_dir / "claude"))
    session = recording_shims.add("claude", body=f'{_WRITE_DRAFTS}exec {stand_in} "$@"\n')

    result = _po_agent(tmp_path, two_project_root, session.path.parent, '--output "$DRAFTS"')

    assert result.returncode == 0, result.stderr
    assert call_count(stand_in_claude.control_dir) == 1
    assert wake_env_files.received(call_env(stand_in_claude.control_dir, 1)) == wake_env_files.expected
    outputs = (two_project_root / "logs", two_project_root / "projects", tmp_path / "temp", tmp_path / "drafts")
    assert wake_env_files.leaked(result.stdout, result.stderr, folders=outputs) == []


@pytest.mark.rule("INTAKE-11")
@pytest.mark.parametrize(
    ("broken", "error"),
    [
        pytest.param("secrets", "wake_secrets.syntax_error", id="secrets"),
        pytest.param("claude-env", "env_bootstrap.claude_env_syntax_error", id="claude-env"),
    ],
)
def test_a_file_with_a_syntax_error_is_refused_before_any_cli_starts(
    tmp_path, two_project_root, stand_in_claude, wake_env_files, broken, error
):
    wake_env_files.write(two_project_root, broken=broken)

    result = _po_agent(tmp_path, two_project_root, stand_in_claude.bin_dir, '--output "$DRAFTS"')

    assert result.returncode == 1
    assert error in result.stderr
    assert call_count(stand_in_claude.control_dir) == 0
    assert not (tmp_path / "drafts").exists()


@pytest.mark.rule("INTAKE-11")
def test_help_loads_no_secrets_so_a_broken_file_does_not_stop_it(
    tmp_path, two_project_root, stand_in_claude, wake_env_files
):
    wake_env_files.write(two_project_root, broken="secrets")

    result = _po_agent(tmp_path, two_project_root, stand_in_claude.bin_dir, "--help")

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("Usage: po-agent.sh")
    assert "wake_secrets.syntax_error" not in result.stderr
