"""
test_wake_bootstrap.py
======================
Behaviour of the wake bootstrap (team/scripts/lib/wake_bootstrap.sh) seen
from a real batch.

Covers the secrets-file mode check: a batch whose install ``secrets`` file
has any group or other permission bit logs exactly one warning naming the
file's absolute path and the ``chmod 600`` that corrects it, and still runs
to its normal exit; a 0600 file logs nothing; the file's contents never reach
the batch log or the batch's output. A secrets symlink is judged by the
mode of the file it points to, and a dangling one reads as no secrets file.
A batch that sources the operator's ~/.config/pgai-kanban.cfg names that
file in its log; one without it logs no such line.

Each case runs one halted batch (tests/fixtures/startup_batch_sandbox.py) in
a throwaway kanban root under tmp_path, so no live install is touched and no
agent is dispatched.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.startup_batch_sandbox import build_startup_sandbox, run_batch

_CANARY = "pgai-secrets-canary-7f3c1e"


def _batch_with_secrets(tmp_path: pathlib.Path, mode: int):
    box = build_startup_sandbox(tmp_path / "box", "halted")
    secrets = box.root / "secrets"
    secrets.write_text(f'export PGAI_TEST_SECRETS_CANARY="{_CANARY}"\n', encoding="utf-8")
    secrets.chmod(mode)
    return secrets, run_batch(box)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_secrets_open_to_group_or_others_logs_one_warning(tmp_path: pathlib.Path, mode: int) -> None:
    secrets, record = _batch_with_secrets(tmp_path, mode)

    warnings = [line for line in record.log_lines if "secrets file" in line]
    assert len(warnings) == 1, record.log_lines
    assert str(secrets) in warnings[0]
    assert f"mode {mode:04o}" in warnings[0]
    assert warnings[0].endswith(f"chmod 600 {secrets}")
    assert record.exit_status == 0, record.output_lines
    # The bootstrap carried on past the warning: the line it logs next is there, and the batch exited as usual.
    assert any("background-wait ceiling" in line for line in record.log_lines), record.log_lines
    assert not any(_CANARY in line for line in (*record.log_lines, *record.output_lines))


def test_owner_only_secrets_logs_nothing(tmp_path: pathlib.Path) -> None:
    _secrets, record = _batch_with_secrets(tmp_path, 0o600)

    assert not any("secrets file" in line for line in record.log_lines), record.log_lines
    assert record.exit_status == 0, record.output_lines
    assert not any(_CANARY in line for line in (*record.log_lines, *record.output_lines))


@pytest.mark.parametrize(("mode", "warns"), [(0o600, False), (0o644, True)])
def test_a_secrets_symlink_is_checked_by_the_mode_of_the_file_it_points_to(
    tmp_path: pathlib.Path, mode: int, warns: bool
) -> None:
    box = build_startup_sandbox(tmp_path / "box", "halted")
    target = tmp_path / "vault" / "kanban-secrets"
    target.parent.mkdir()
    target.write_text(f'export PGAI_TEST_SECRETS_CANARY="{_CANARY}"\n', encoding="utf-8")
    target.chmod(mode)
    link = box.root / "secrets"
    link.symlink_to(target)

    record = run_batch(box)

    warnings = [line for line in record.log_lines if "secrets file" in line]
    if warns:
        assert len(warnings) == 1, record.log_lines
        assert f"mode {mode:04o}" in warnings[0]
        assert warnings[0].endswith(f"chmod 600 {link}")
    else:
        assert warnings == [], record.log_lines
    assert record.exit_status == 0, record.output_lines
    assert not any(_CANARY in line for line in (*record.log_lines, *record.output_lines))


def test_a_dangling_secrets_symlink_reads_as_no_secrets_file(tmp_path: pathlib.Path) -> None:
    missing = run_batch(build_startup_sandbox(tmp_path / "missing", "halted"))
    box = build_startup_sandbox(tmp_path / "dangling", "halted")
    (box.root / "secrets").symlink_to(tmp_path / "no-such-secrets")

    dangling = run_batch(box)

    assert not any("secrets file" in line for line in dangling.log_lines), dangling.log_lines
    assert dangling.exit_status == missing.exit_status == 0, dangling.output_lines
    assert len(dangling.log_lines) == len(missing.log_lines), (dangling.log_lines, missing.log_lines)


def test_a_sourced_user_config_is_named_in_the_batch_log(tmp_path: pathlib.Path) -> None:
    box = build_startup_sandbox(tmp_path / "box", "halted")
    user_cfg = box.home / ".config" / "pgai-kanban.cfg"
    user_cfg.parent.mkdir(parents=True, exist_ok=True)
    user_cfg.write_text("PGAI_KANBAN_PM_MODE=manual\n", encoding="utf-8")

    record = run_batch(box)

    named = [line for line in record.log_lines if f"sourced the user config {user_cfg}" in line]
    assert len(named) == 1, record.log_lines
    assert record.exit_status == 0, record.output_lines


def test_no_user_config_logs_no_such_line(tmp_path: pathlib.Path) -> None:
    record = run_batch(build_startup_sandbox(tmp_path / "box", "halted"))

    assert not any("sourced the user config" in line for line in record.log_lines), record.log_lines

