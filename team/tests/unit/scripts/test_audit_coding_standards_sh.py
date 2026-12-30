"""Tests of scripts/audit_coding_standards.sh, run over small trees the test makes."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

# The lints the audit runs. Each is a stub of what a quality-class lint does: it prints what it found, writes it to
# --findings-file when given one, and exits 0 either way.
LINTS = {
    "D01": "lint_lib_function_dedupe.py",
    "D05": "lint_env_bootstrap.py",
    "D06": "lint_help_presence.py",
    "D08": "lint_hygiene.py",
}
LINT_STUB = """import json
import pathlib
import sys

FOUND = {found!r}
print(*[found["cause"] for found in FOUND] or ["ok"], sep="\\n")
if "--findings-file" in sys.argv:
    pathlib.Path(sys.argv[sys.argv.index("--findings-file") + 1]).write_text(json.dumps(FOUND), encoding="utf-8")
"""
FOUND = [{"lint": "stub", "severity": "quality", "cause": "team/scripts/job.sh:7 breaks the rule", "remedy": "fix it"}]



def _write(tree: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A repository no automated check of the audit has anything against."""
    repo = tmp_path / "repo"
    _write(
        repo,
        {
            **dict.fromkeys(("kanban.cfg_example", "project.cfg_example", "projects.cfg_example"), "[paths]\n"),
            **dict.fromkeys(("docker/debian/Dockerfile", "docker/rocky9/Dockerfile"), "FROM scratch\n"),
            "docker/entrypoint.sh": "set -e\n[[ -d /kanban ]] || exit 1\n",
            "docs/guide.md": "# Guide\n",
            "team/pgai_agent_kanban/api/app.py": '"""GET /docs serves the contract."""\n',
            "team/pgai_agent_kanban/api/ICD_VERSION": "1.0.0\n",
            "team/scripts/container-shell.sh": "true\n",
            "team/scripts/lib/tools.sh": "tool() { true; }\n",
            **{f"team/scripts/{lint}": LINT_STUB.format(found=[]) for lint in LINTS.values()},
        },
    )
    return repo


def _audit(tmp_path: Path, folder: str = "repo") -> tuple[list[dict], dict[str, str]]:
    """Audit *folder* of tmp_path; the findings file's entries, and each directive's section of the results file.

    The folder is given relative to the working directory: the audit leaves out every path with ``/tests/`` in it,
    and the folder pytest makes for a test has one above the repository.
    """
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"), "WORK": str(tmp_path), "FOLDER": folder},
    )
    script = (
        'audit="$PWD/scripts/audit_coding_standards.sh"; cd "$WORK";'
        ' bash "$audit" --repo-root "$FOLDER" --output-file out/results.md --findings-file out/findings.json'
    )
    done = run_bash(tmp_path, script, base_env=env)
    assert done.returncode == 0, done.stderr
    results = tmp_path / "out/results.md"
    text = results.read_text(encoding="utf-8") if results.is_file() else ""
    sections = {section[:3]: section for section in re.split(r"^## (?=D\d\d)", text, flags=re.MULTILINE)[1:]}
    return json.loads((tmp_path / "out/findings.json").read_text(encoding="utf-8")), sections


def _broken(findings: list[dict]) -> set[str]:
    return {found["directive"] for found in findings if found["verdict"] == "FINDINGS"}


@pytest.mark.rule("LINT-01")
def test_every_directive_gets_a_verdict_and_each_one_that_did_not_pass_is_in_the_findings_file(
    tmp_path: Path, tree: Path
) -> None:
    findings, sections = _audit(tmp_path)

    verdicts = {tag: re.search(r"^Verdict: (\S+)$", text, re.MULTILINE)[1] for tag, text in sections.items()}
    assert sorted(verdicts) == [f"D{number:02d}" for number in range(1, 12)]
    assert set(verdicts.values()) == {"PASS", "MANUAL-REVIEW-REQUIRED"}
    assert {found["directive"]: found["verdict"] for found in findings} == {
        tag: verdict for tag, verdict in verdicts.items() if verdict != "PASS"
    }


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    "directive",
    [
        pytest.param("D01", id="lib-function-dedupe"),
        pytest.param("D05", id="env-bootstrap"),
        pytest.param("D06", id="help-presence"),
        pytest.param("D08", id="hygiene"),
    ],
)
def test_what_a_lint_the_audit_runs_found_is_a_finding_of_its_directive(
    tmp_path: Path, tree: Path, directive: str
) -> None:
    _write(tree, {f"team/scripts/{LINTS[directive]}": LINT_STUB.format(found=FOUND)})

    findings, sections = _audit(tmp_path)

    assert _broken(findings) == {directive}
    assert FOUND[0]["cause"] in sections[directive]


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize("directive", sorted(LINTS))
def test_a_lint_that_ends_with_a_traceback_is_a_finding_of_its_directive(
    tmp_path: Path, tree: Path, directive: str
) -> None:
    _write(tree, {f"team/scripts/{LINTS[directive]}": "raise SystemExit('the lint broke')\n"})

    findings, sections = _audit(tmp_path)

    assert _broken(findings) == {directive}
    assert "the lint broke" in sections[directive]


@pytest.mark.rule("LINT-01")
def test_what_the_audits_own_checks_found_is_a_finding_and_the_run_still_exits_0(tmp_path: Path, tree: Path) -> None:
    for name in ("project.cfg_example", "docker/rocky9/Dockerfile", "team/scripts/lib/tools.sh"):
        (tree / name).unlink()
    _write(
        tree,
        {"team/pgai_agent_kanban/api/app.py": "app = FastAPI(docs_url=None)\n", "team/scripts/page.js": "run()\n"},
    )

    findings, sections = _audit(tmp_path)

    assert _broken(findings) == {"D03", "D05", "D07", "D09", "D10", "D11"}
    assert "project.cfg_example" in sections["D05"]
    assert "page.js" in sections["D10"]
    assert "docker/rocky9/Dockerfile" in sections["D11"]


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    ("directive", "suffix", "text"),
    [
        pytest.param("D05", "sh", "cd /home/alice/kanban\n", id="hardcoded-paths"),
        pytest.param("D10", "js", "run()\n", id="files-in-another-language"),
    ],
)
def test_every_offending_file_is_listed_however_many_there_are(
    tmp_path: Path, tree: Path, directive: str, suffix: str, text: str
) -> None:
    names = {f"job-{number:02d}.{suffix}" for number in range(45)}
    _write(tree, {f"team/scripts/lib/{name}": text for name in names})

    _findings, sections = _audit(tmp_path)

    assert set(re.findall(r"job-\d\d\.\w+", sections[directive])) == names


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(("folder", "kind"), [("nowhere", "repo-root-missing"), ("empty", "scripts-dir-missing")])
def test_an_audit_with_nothing_to_read_says_so_in_its_findings_file(tmp_path: Path, folder: str, kind: str) -> None:
    (tmp_path / "empty").mkdir()

    findings, sections = _audit(tmp_path, folder)

    assert [found["kind"] for found in findings] == [kind]
    assert sections == {}
