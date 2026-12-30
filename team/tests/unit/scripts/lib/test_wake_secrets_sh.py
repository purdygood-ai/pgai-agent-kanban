"""Tests of ``scripts/lib/wake_secrets.sh``: how a wake loads the credentials file of its kanban root."""

from __future__ import annotations

import re

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import printed_remedy, run_bash, run_printed_remedy

_LOAD = """
for lib in ini_parser path_builtins wake_secrets; do source "scripts/lib/$lib.sh"; done
wake_secrets_source "$ROOT"
echo "status=$? first=${FIRST_KEY-unset}"
"""


@pytest.mark.rule("CFG-07")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param("export SECOND_KEY=second-value )", id="stray parenthesis"),
        pytest.param('export SECOND_KEY="second-value', id="open quote"),
        pytest.param("export SECOND_KEY=(second-value", id="open parenthesis"),
    ],
)
def test_a_secrets_file_with_a_syntax_error_is_refused_and_no_value_of_it_is_printed(tmp_path, bad_line):
    root = tmp_path / "root"
    root.mkdir()
    secrets = root / "secrets"
    # The first line is valid, so sourcing the file would set its key.
    secrets.write_text(f"export FIRST_KEY=first-value\n{bad_line}\nexport THIRD_KEY=third-value\n", encoding="utf-8")
    secrets.chmod(0o600)

    result = run_bash(tmp_path, _LOAD, base_env=build_scrubbed_env(home_dir=tmp_path, extra_env={"ROOT": str(root)}))

    assert result.stdout == "status=1 first=unset\n"
    refusal = parse_error_contract(result.stderr)
    assert refusal and all(refusal.values()), result.stderr
    assert refusal["error"] == "wake_secrets.syntax_error"
    assert str(secrets) in refusal["message"]
    assert "line 2" in refusal["message"]
    assert [value for value in ("first-value", "second-value", "third-value") if value in result.stderr] == []

    key = "wake_secrets.syntax_error"
    check = run_printed_remedy(tmp_path, result.stderr, key, extra_env={"EDITOR": "true"})
    opened = run_printed_remedy(tmp_path, result.stderr, key, extra_env={"EDITOR": "echo"})  # the editor's arguments
    secrets.write_text("export FIRST_KEY=first-value\n", encoding="utf-8")
    fixed = run_printed_remedy(tmp_path, result.stderr, key, extra_env={"EDITOR": "true"})

    numbers = check.stdout.splitlines()
    assert numbers[0] == "line 2" and all(re.fullmatch(r"line \d+", number) for number in numbers), check.stdout
    seen = check.stdout + check.stderr + opened.stdout + opened.stderr
    assert [value for value in ("first-value", "second-value", "third-value") if value in seen] == []
    assert opened.stdout.startswith(f"+2 {secrets}\n")
    assert fixed.stdout + fixed.stderr == ""


@pytest.mark.rule("CFG-07")
def test_a_secrets_file_the_check_names_no_line_of_is_opened_at_its_start(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    secrets = root / "secrets"
    secrets.write_text("export FIRST_KEY=first-value\0\n", encoding="utf-8")  # bash -n refuses it, naming no line
    secrets.chmod(0o600)

    result = run_bash(tmp_path, _LOAD, base_env=build_scrubbed_env(home_dir=tmp_path, extra_env={"ROOT": str(root)}))

    assert result.stdout == "status=1 first=unset\n"
    remedy = printed_remedy(result.stderr, "wake_secrets.syntax_error")
    assert remedy.startswith(f"${{EDITOR:-vi}} {secrets} && bash -n {secrets} 2>&1 |"), remedy


@pytest.mark.rule("CFG-07")
@pytest.mark.parametrize(
    ("body", "env"),
    [
        pytest.param("export FIRST_KEY=first-value\n", {"LC_ALL": "xx_YY.UTF-8"}, id="unknown locale"),
        pytest.param(
            "export FIRST_KEY=first-value\ncat <<END >/dev/null\nunclosed\n", {}, id="here-document warning"
        ),
    ],
)
def test_a_good_secrets_file_is_loaded_when_bash_prints_only_a_warning(tmp_path, body, env):
    root = tmp_path / "root"
    root.mkdir()
    (root / "secrets").write_text(body, encoding="utf-8")
    (root / "secrets").chmod(0o600)

    base_env = build_scrubbed_env(home_dir=tmp_path, extra_env={"ROOT": str(root), **env})
    result = run_bash(tmp_path, _LOAD, base_env=base_env)

    assert result.stdout == "status=0 first=first-value\n", result.stderr
    assert "wake_secrets.syntax_error" not in result.stderr


@pytest.mark.rule("CFG-07")
def test_a_good_secrets_file_open_to_others_is_loaded_with_a_warning_about_its_mode(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    secrets = root / "secrets"
    secrets.write_text("export FIRST_KEY=first-value\n", encoding="utf-8")
    secrets.chmod(0o644)
    script = _LOAD + 'echo "warning=${WAKE_SECRETS_MODE_WARNING}"\n'

    result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path, extra_env={"ROOT": str(root)}))

    first, warning = result.stdout.splitlines()
    assert first == "status=0 first=first-value"
    assert "open to group or others (mode 0644)" in warning
    assert f"chmod 600 {secrets}" in warning
