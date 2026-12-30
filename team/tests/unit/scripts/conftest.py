"""Shared helpers of the tests of scripts/*.sh."""

from __future__ import annotations

import dataclasses
import pathlib

import pytest

from tests.fixtures.claude_provider_stub import install_claude_provider_stub


@dataclasses.dataclass(frozen=True)
class WakeEnvFiles:
    """A kanban root's ``secrets`` and ``claude-env``, each exporting one probe variable.

    The values are distinctive, so a search of a command's output for them finds only a leak.
    """

    values: tuple[tuple[str, str], ...] = (
        ("PROBE_FROM_SECRETS", "probe-value-set-in-secrets"),
        ("PROBE_FROM_CLAUDE_ENV", "probe-value-set-in-claude-env"),
    )

    def write(self, root: pathlib.Path, *, broken: str = "") -> None:
        """Write both files under *root*; *broken* (``secrets`` or ``claude-env``) gets a bash syntax error too."""
        (secrets_name, secrets_value), (claude_env_name, claude_env_value) = self.values
        files = {
            "secrets": f"export {secrets_name}={secrets_value}\n",
            "claude-env": f"export {claude_env_name}={claude_env_value}\n",
        }
        if broken:
            files[broken] += "if then fi (\n"
        for name, text in files.items():
            (root / name).write_text(text, encoding="utf-8")
            (root / name).chmod(0o600)

    def leaked(self, *texts: str, folders: tuple[pathlib.Path, ...] = ()) -> list[str]:
        """The probe values that appear in any of *texts* or in any file below *folders*."""
        everything = list(texts)
        for folder in folders:
            if folder.is_dir():
                everything += [p.read_text(encoding="utf-8", errors="replace") for p in folder.rglob("*") if p.is_file()]
        return [value for _name, value in self.values if any(value in text for text in everything)]

    def received(self, env: dict[str, str]) -> dict[str, str]:
        """The probe variables, and their values, in a CLI's recorded environment *env*."""
        return {name: env[name] for name, _value in self.values if name in env}

    @property
    def expected(self) -> dict[str, str]:
        """Every probe variable with the value its file sets."""
        return dict(self.values)


@pytest.fixture
def wake_env_files() -> WakeEnvFiles:
    """The probe ``secrets`` and ``claude-env`` a test writes into its kanban root."""
    return WakeEnvFiles()


@dataclasses.dataclass(frozen=True)
class StandInClaude:
    """A stand-in ``claude`` (tests/fixtures/claude_provider_stub.py): its PATH folder and its call records."""

    bin_dir: pathlib.Path
    control_dir: pathlib.Path


@pytest.fixture
def stand_in_claude(tmp_path: pathlib.Path) -> StandInClaude:
    """A stand-in ``claude`` that records each model call's environment, under ``tmp_path``."""
    bin_dir, control_dir = tmp_path / "stand-in-bin", tmp_path / "stand-in-control"
    install_claude_provider_stub(bin_dir, control_dir)
    return StandInClaude(bin_dir, control_dir)

