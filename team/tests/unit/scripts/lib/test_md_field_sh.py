"""Tests of ``scripts/lib/md_field.sh``: bash reads a ``## Heading`` section as Python does."""

from __future__ import annotations

import dataclasses
import shlex

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.lib import md_sections
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

FENCED_EXAMPLE_FIRST = "# T\n\n```\n## Goal\nexample\n```\n\n## Goal\nreal\n\n## Next\nmore\n"
HEADING_INSIDE_THE_BODY = "## Goal\nbefore\n~~~\n## Next\n~~~\nafter\n\n## Next\nmore\n"


@dataclasses.dataclass(frozen=True)
class Case:
    """A file, how its ``## Goal`` is read, and the body the reading rules give: None for no such section."""

    text: str
    body: str | None
    flags: tuple[str, ...] = ()

    @property
    def status(self) -> int:
        """The exit status of the bash reader: 3 says the heading is absent."""
        return 3 if self.body is None else 0


CASES = {
    "missing": Case("## Goals\nother\n\n### Goal\ndeeper\n", None),
    "empty-before-the-next-heading": Case("## Goal\n\n\n## Next\nmore\n", ""),
    "empty-on-the-last-line": Case("## Next\nmore\n\n## Goal", ""),
    "crlf": Case("## Goal\r\n\r\none\r\ntwo\r\n\r\n## Next\r\nmore\r\n", "one\ntwo"),
    "heading-in-a-fence-is-read-without-the-flag": Case(FENCED_EXAMPLE_FIRST, "example\n```"),
    "heading-in-a-closed-fence-is-not-read-with-it": Case(FENCED_EXAMPLE_FIRST, "real", ("closed_fences",)),
    "the-same-with-crlf": Case(FENCED_EXAMPLE_FIRST.replace("\n", "\r\n"), "real", ("closed_fences",)),
    "a-closed-fence-does-not-end-the-section": Case(
        HEADING_INSIDE_THE_BODY, "before\n~~~\n## Next\n~~~\nafter", ("closed_fences",)
    ),
    "a-fence-never-closed-hides-nothing": Case("```\ntext\n\n## Goal\nreal\n", "real", ("closed_fences",)),
    "heading-in-a-comment-is-not-read": Case(
        "<!-- Example:\n## Goal\nexample\n-->\n\n## Goal\nreal\n", "real", ("comments",)
    ),
}


def _flags(case: Case) -> list[str]:
    return [f"--{flag.replace('_', '-')}" for flag in case.flags]


@pytest.mark.rule("COMMON-07")
@pytest.mark.parametrize("case", [pytest.param(case, id=name) for name, case in CASES.items()])
def test_bash_and_python_read_the_same_body(tmp_path, case):
    path = tmp_path / "file.md"
    path.write_bytes(case.text.encode())
    command = shlex.join(["read_md_field", *_flags(case), "--", str(path), "Goal"])

    result = run_bash(
        tmp_path, f"source scripts/lib/md_field.sh && {command}", base_env=build_scrubbed_env(home_dir=tmp_path)
    )

    assert (result.returncode, result.stdout) == (case.status, "" if case.body is None else f"{case.body}\n")
    reading = dict.fromkeys(case.flags, True)
    assert md_sections.read_section(case.text, "Goal", **reading) == case.body
    assert task_status.read_section(case.text, "Goal", **reading) == case.body


@pytest.mark.rule("COMMON-07")
def test_the_bash_reader_of_many_sections_gives_each_the_same_status_and_body(tmp_path):
    script = "source scripts/lib/md_field.sh\n"
    for number, case in enumerate(CASES.values()):
        path = tmp_path / f"{number}.md"
        path.write_bytes(case.text.encode())
        script += shlex.join(["read_md_fields", "fields", "--section=Goal", *_flags(case), "--", str(path)])
        script += " || exit 1\nprintf '%s\\0' \"${fields[@]}\"\n"

    result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path))

    assert result.returncode == 0, result.stderr
    answers = result.stdout.split("\0")[:-1]
    read = dict(zip(CASES, zip(answers[0::2], answers[1::2], strict=True), strict=True))
    assert read == {name: (str(case.status), case.body or "") for name, case in CASES.items()}


@pytest.mark.rule("COMMON-07")
def test_bash_and_python_take_the_same_value_past_the_guidance_comment(tmp_path):
    text = "## State\n\n<!-- One of:\nBACKLOG | DONE -->\n<!-- one line -->\nWORKING\n\n## Summary\n<!-- none yet -->\n"
    path = tmp_path / "status.md"
    path.write_text(text, encoding="utf-8")
    script = f"""source scripts/lib/md_field.sh
read_md_field --value {shlex.quote(str(path))} State Summary; echo "status $?"
read_md_field --value {shlex.quote(str(path))} State Absent; echo "status $?"
"""
    result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path))

    # An empty line for the section with no value and for the absent one; the status tells them apart.
    assert result.stdout == "WORKING\n\nstatus 0\nWORKING\n\nstatus 3\n"
    assert task_status.read_state(path) == "WORKING"
    assert [task_status.section_value(text, name) for name in ("State", "Summary", "Absent")] == ["WORKING", "", ""]
