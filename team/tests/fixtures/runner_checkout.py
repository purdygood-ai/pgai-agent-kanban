"""
runner_checkout.py
==================
A small checkout that holds one of the two gated test runners, for a test of
that runner: its lints are stand-ins that pass, its suite is real pytest on
sample tests or a line of bash, and its kanban root and temp root are the
test's own.

    def test_a_failed_test_fails_the_run(tmp_path):
        checkout = build_runner_checkout(tmp_path / "c", tmp_path / "c/repo", "unit")
        name = checkout.sample("a", sample_test("a", "assert 0"))
        assert checkout.run("--files", name).returncode == 1
        assert checkout.ran == {"a"}

``run(SUITE="exit 1")`` runs that bash in place of pytest. ``GATE_FAILS``
and ``GATE_FINDS`` are bash patterns: the lints whose name matches exit 1,
or write one finding. ``build_certified_checkout`` gives a committed
checkout after one green certification run, for a test of what a later run
may reuse.
"""

from __future__ import annotations

import dataclasses
import json
import shlex
import sys
from pathlib import Path

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo, copy_throwaway_repo
from tests.unit.shell_harness import BashResult, run_bash

_TEAM = Path(__file__).resolve().parents[2]

# A lint's stand-in: one finding in its findings file when $GATE_FINDS names it, exit 1 when $GATE_FAILS does.
# Both are bash patterns.
_GATE = """
for ((i = 1; i < $#; i++)); do
  next=$((i + 1))
  if [[ "${!i}" == --findings-file && "$name" == $GATE_FINDS ]]; then echo '[{}]' > "${!next}"; fi
done
if [[ "$name" == $GATE_FAILS ]]; then echo "$name failed"; exit 1; fi
exit 0
"""
# python3 for the runner: every lint script is a stand-in, the suite is $SUITE when set, all else is the real one.
RUNNER_PYTHON = f"""
name="${{1##*/}}"
case "${{1:-}}" in
  scripts/lib/* | */scripts/lib/*) ;;
  scripts/*.py | */scripts/*.py) {_GATE} ;;
esac
if [[ -n "$SUITE" && "${{1:-}} ${{2:-}}" == "-m pytest" && "${{3:-}}" != --version ]]; then eval "$SUITE"; exit; fi
exec {shlex.quote(sys.executable)} "$@"
"""


@dataclasses.dataclass(frozen=True)
class RunnerCheckout:
    """A repository holding one real runner and its libraries, a kanban root and a live temp root."""

    base: Path
    repo: Path
    shims: RecordingShims
    suite: str

    @property
    def root(self) -> Path:
        """The live kanban root of a run."""
        return self.base / "root"

    @property
    def live_temp(self) -> Path:
        """The live temp root of a run."""
        return self.base / "temp"

    @property
    def out(self) -> Path:
        """Where the sample tests write; ``ran`` reads it."""
        return self.base / "out"

    def sample(self, name: str, *tests: str) -> str:
        """Write test_<name>.py of the runner's suite and return its path as ``--files`` takes it."""
        head = 'import os, pathlib, subprocess, pytest\nOUT = pathlib.Path(os.environ["SAMPLE_OUT"])\n'
        path = f"tests/{self.suite}/test_{name}.py"
        (self.repo / "team" / path).write_text(head + "\n".join(tests), encoding="utf-8")
        return path

    def run(self, *args: str, testing: str = "workers = 1", **env: str) -> BashResult:
        """Run the runner with *testing* as the lines of kanban.cfg [testing] and *env* on top of its variables.

        No signal is ignored by the runner, whatever started the tests: a detached start leaves SIGINT ignored.
        """
        (self.root / "kanban.cfg").write_text(f"[testing]\n{testing}\n", encoding="utf-8")
        extra = {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.live_temp),
            "PGAI_TEST_TEMP_PARENT": "",
            "TMUX_TMPDIR": str(self.base),
            "PGAI_TEST_TMUX_ROOT": str(self.base),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTEST_ADDOPTS": "-p no:cacheprovider",
            "SAMPLE_OUT": str(self.out),
            "LIVE_TEMP": str(self.live_temp),
            "LIVE_ROOT": str(self.root),
            "GATE_FAILS": "",
            "GATE_FINDS": "",
            "SUITE": "",
            **env,
        }
        scrubbed = build_scrubbed_env(home_dir=self.base, extra_path_dirs=[self.shims.bin_dir], extra_env=extra)
        script = self.repo / f"team/scripts/run-{self.suite}-tests.sh"
        argv = ["env", "--default-signal=TERM,INT,HUP", "bash", str(script), *args]
        return run_bash(self.base, shlex.join(argv), base_env=scrubbed, timeout=60)

    @property
    def findings(self) -> list[dict]:
        """The findings the last certification run wrote."""
        text = (self.live_temp / f"lint/findings-{self.suite}.json").read_text(encoding="utf-8")
        return json.loads(text)["findings"]

    @property
    def ran(self) -> set[str]:
        """The names the sample tests left."""
        return {path.name for path in self.out.iterdir()}

    @property
    def suite_calls(self) -> list[list[str]]:
        """The arguments of each pytest run the runner started, in order."""
        calls = [args[2:] for _, args in self.shims.calls if args[:2] == ["-m", "pytest"]]
        return [args for args in calls if args != ["--version"]]

    @property
    def gates_run(self) -> list[str]:
        """The lint and gate scripts the runner started, in order."""
        started = [args[0] if name == "python3" and args else name for name, args in self.shims.calls]
        return [Path(path).name for path in started if path.startswith("lint_") or _is_gate(path)]


def _is_gate(path: str) -> bool:
    return "scripts/" in path and "scripts/lib/" not in path


def sample_test(name: str, body: str = "pass", mark: str = "") -> str:
    """The text of a sample test that leaves *name* behind, then runs *body*."""
    return f'{mark}\ndef test_{name}():\n    (OUT / "{name}").touch()\n    {body}\n'


def build_runner_checkout(base: Path, repo: Path, suite: str) -> RunnerCheckout:
    """Build in *repo* a checkout with the *suite* (``unit`` or ``integration``) runner; its roots go in *base*."""
    team = repo / "team"
    package = team / "pgai_agent_kanban"
    folders = {team / "scripts", team / "tests/unit", team / "tests" / suite, package / "api/tests"}
    for folder in (*folders, base / "root", base / "out"):
        folder.mkdir(parents=True)
    # The runner finds its repository from its own real path, so it is a copy; what it loads is linked.
    runner = f"scripts/run-{suite}-tests.sh"
    (team / runner).write_bytes((_TEAM / runner).read_bytes())
    (team / "scripts/lib").symlink_to(_TEAM / "scripts/lib")
    (team / "pyproject.toml").symlink_to(_TEAM / "pyproject.toml")
    for folder in (package, package / "api"):  # all but the real api/tests, which a full run would collect
        for entry in (_TEAM / folder.relative_to(team)).iterdir():
            if not (folder / entry.name).exists():
                (folder / entry.name).symlink_to(entry)
    shims = RecordingShims(base / "shims")
    shims.add("python3", body=RUNNER_PYTHON)
    for name in ("lint_skip_bug_gate.sh", "lint_governance_byte_budgets.sh"):
        shims.add(name, at=team / "scripts" / name, body=f"name={name}\n{_GATE}")
    return RunnerCheckout(base=base, repo=repo, shims=shims, suite=suite)


@dataclasses.dataclass(frozen=True)
class CertifiedCheckout:
    """A committed checkout after one green certification run, and what ``restore`` puts back."""

    checkout: RunnerCheckout
    repo: ThrowawayRepo
    ledger: Path
    records: str
    commit: str

    def restore(self) -> None:
        """Put the ledger and the repository back as the one green run left them."""
        self.ledger.write_text(self.records, encoding="utf-8")
        self.repo.git("reset", "-q", "--hard", self.commit)


def build_certified_checkout(template: ThrowawayRepo, base: Path, suite: str) -> CertifiedCheckout:
    """Commit a checkout in a copy of *template* and run its *suite* runner once, green."""
    repo = copy_throwaway_repo(template, base / "git")
    checkout = build_runner_checkout(base / "c", repo.tree, suite)
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "checkout")
    done = checkout.run(SUITE="exit 0")
    assert done.returncode == 0, done.stderr
    (ledger,) = checkout.live_temp.rglob("ledger.jsonl")
    records = ledger.read_text(encoding="utf-8")
    return CertifiedCheckout(checkout, repo, ledger, records, repo.git("rev-parse", "HEAD"))
