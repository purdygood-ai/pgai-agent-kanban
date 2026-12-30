"""Tests of ``scripts/lib/crontab_python_path.sh``: which crontab line it reads a root's job ``PATH`` for."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from pgai_agent_kanban.container.lifecycle import crontab_job_lines
from pgai_agent_kanban.lib.cron_parser_loader import load_cron_parser
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TEAM = pathlib.Path(__file__).resolve().parents[4]
LIB = TEAM / "scripts" / "lib" / "crontab_python_path.sh"
CRON_PARSER = TEAM / "pm-agent" / "lib" / "cron_parser.py"
TEMPLATES = TEAM / "templates" / "install"
JOB_PATH = "/table/bin:/usr/bin"
WAKE = "wake-batch.sh --agent=coder"

# Each command once per way of writing the root: ROOT is the root as the line spells it.
ROOT_FORMS = (
    ("whole-path-quoted", '"ROOT/scripts/wake-batch.sh" --agent=coder'),
    ("cd-root", f"cd ROOT && bash scripts/{WAKE}"),
    ("root-quoted", f'"ROOT"/scripts/{WAKE}'),
)
# The root written out (None), through $HOME and through a variable the crontab sets above the line.
ROOT_SPELLINGS = (None, "$HOME/kanban", "${KANBAN}")


def _table(root: pathlib.Path, other: pathlib.Path) -> list[tuple[str, str, bool]]:
    """(id, command, counts) for each line of the table every reader answers the same on."""
    seen = []
    for spelling in ROOT_SPELLINGS:
        for name, form in ROOT_FORMS:
            seen.append((f"{name}:{spelling or 'written-out'}", form.replace("ROOT", spelling or str(root)), True))
    seen += [
        ("tilde-path", f"~/kanban/scripts/{WAKE}", True),
        ("cd-tilde", f"cd ~/kanban && bash scripts/{WAKE}", True),
        ("cd-root-then-dot-slash", f"cd {root}; ./scripts/{WAKE}", True),
    ]
    return seen + [
        ("comment", f'# */12 * * * * "{root}/scripts/wake-batch.sh" --agent=coder', False),
        ("another-root", f'"{other}/scripts/wake-batch.sh" --agent=coder', False),
        ("cd-another-root", f"cd {other} && bash scripts/{WAKE}", False),
        ("relative-without-cd", f"scripts/{WAKE}", False),
        ("names-root-runs-no-job", f"ls {root}/scripts", False),
    ]


def _crontab(home: pathlib.Path, root: pathlib.Path, command: str) -> str:
    """A crontab whose fourth line is *command*, scheduled unless it is a comment, below HOME, KANBAN and PATH."""
    job = command if command.startswith("#") else f"*/12 * * * * {command}"
    return f"HOME={home}\nKANBAN={root}\nPATH={JOB_PATH}\n{job}\n"


def _job_paths(tmp_path: pathlib.Path, root: pathlib.Path, crontabs: list[str], shims_dir=None) -> list[str]:
    """What ``crontab_kanban_job_path <root>`` prints for each crontab text, ``missed`` when it returns 1."""
    for number, text in enumerate(crontabs):
        (tmp_path / f"crontab-{number}").write_text(text, encoding="utf-8")
    env = build_scrubbed_env(home_dir=tmp_path / "caller-home", extra_path_dirs=[shims_dir] if shims_dir else [])
    script = (
        f"source {shlex.quote(str(LIB))}\n"
        f"for (( i = 0; i < {len(crontabs)}; i++ )); do\n"
        f'  crontab_kanban_job_path "$ROOT" < "crontab-$i" || echo missed\n'
        "done\n"
    )
    done = run_bash(tmp_path, script, base_env=env, extra_env={"ROOT": str(root)}, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


@pytest.mark.rule("WAKE-15")
def test_one_table_of_crontab_lines_gets_the_same_answer_from_every_reader(tmp_path: pathlib.Path) -> None:
    home = tmp_path / "home"
    root = home / "kanban"
    other = tmp_path / "other-install"
    for folder in (root / "scripts", other / "scripts"):
        folder.mkdir(parents=True)
    table = _table(root, other)
    crontabs = [_crontab(home, root, command) for _, command, _ in table]
    cron_parser = load_cron_parser(CRON_PARSER)

    shell = _job_paths(tmp_path, root, crontabs)

    answers = {
        case: {
            "crontab_kanban_job_path": shell_line != "missed",
            "crontab_job_lines": bool(crontab_job_lines(text, root)),
            "lines_for_root": bool(cron_parser.next_firings(cron_parser.lines_for_root(text, root))),
        }
        for (case, _, _), text, shell_line in zip(table, crontabs, shell, strict=True)
    }
    wrong = {
        case: answer
        for (case, _, counts), answer in zip(table, answers.values(), strict=True)
        if set(answer.values()) != {counts}
    }
    assert wrong == {}
    seen = [line for (_, _, counts), line in zip(table, shell, strict=True) if counts]
    assert set(seen) == {f"3\t0\t{JOB_PATH}"}


def _shipped_crontabs(root: pathlib.Path) -> list[tuple[str, str, str]]:
    """(name, crontab text, expected output) for each shipped example, bare and inside the root's managed block.

    The expected output is the PATH= line above the first scheduled line: its number, the block mark and its value.
    """
    cases = []
    for template in sorted(TEMPLATES.glob("crontab*.example")):
        text = template.read_text(encoding="utf-8")
        for placeholder, value in (
            ("__KANBAN_ROOT__", str(root)),
            ("__PYTHON_PATH__", "/py"),
            ("__CLAUDE_PATH__", "/cl"),
        ):
            text = text.replace(placeholder, value)
        lines = text.splitlines()
        first_job = next(i for i, line in enumerate(lines) if line[:1].isdigit() or line[:1] in ("*", "@"))
        path_at = max(i for i, line in enumerate(lines[:first_job]) if line.startswith("PATH="))
        value = lines[path_at].removeprefix("PATH=")
        block = (
            f"# BEGIN pgai-agent-kanban managed block: {root}\n{text}# END pgai-agent-kanban managed block: {root}\n"
        )
        cases.append((template.name, text, f"{path_at + 1}\t0\t{value}"))
        cases.append((f"{template.name} in block", block, f"{path_at + 2}\t1\t{value}"))
    return cases


@pytest.mark.rule("WAKE-15")
def test_every_shipped_crontab_example_reads_the_path_line_above_its_first_job(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "my kanban"
    (root / "scripts").mkdir(parents=True)
    cases = _shipped_crontabs(root)
    assert len(cases) >= 2

    printed = _job_paths(tmp_path, root, [text for _, text, _ in cases])

    assert dict(zip([name for name, _, _ in cases], printed, strict=True)) == {name: out for name, _, out in cases}


@pytest.mark.rule("WAKE-15")
def test_without_a_python_able_to_run_the_rule_the_line_naming_the_root_scripts_folder_is_read(
    tmp_path: pathlib.Path, recording_shims: RecordingShims
) -> None:
    home = tmp_path / "home"
    root = home / "kanban"
    (root / "scripts").mkdir(parents=True)
    recording_shims.add("python3", exit_code=1)
    shipped = _crontab(home, root, f'"{root}/scripts/wake-batch.sh" --agent=coder')
    comment_only = _crontab(home, root, f'# */12 * * * * "{root}/scripts/wake-batch.sh" --agent=coder')

    printed = _job_paths(tmp_path, root, [shipped, comment_only], recording_shims.bin_dir)

    assert printed == [f"3\t0\t{JOB_PATH}", "missed"]
    assert recording_shims.calls, "the rule was not asked before the fallback"


@pytest.mark.rule("WAKE-15")
def test_every_job_line_of_the_root_is_numbered_in_file_order(tmp_path: pathlib.Path) -> None:
    home = tmp_path / "home"
    root = home / "kanban"
    other = tmp_path / "other-install"
    for folder in (root / "scripts", other / "scripts"):
        folder.mkdir(parents=True)
    lines = [
        f"KANBAN={root}",
        f'*/5 * * * * "{root}/scripts/wake-batch.sh" --agent=pm',
        f'*/5 * * * * "{other}/scripts/wake-batch.sh" --agent=pm',
        "30 * * * * $KANBAN/scripts/overwatch-sweep.sh",
        f"0 4 * * * tar -czf /backup/kanban.tgz {root}/projects",
    ]
    (tmp_path / "crontab").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    (tmp_path / "no-jobs").write_text(f"{lines[2]}\n{lines[4]}\n", encoding="utf-8")
    script = (
        f"source {shlex.quote(str(LIB))}\n"
        'crontab_kanban_job_lines "$ROOT" < crontab; echo "status $?"\n'
        'crontab_kanban_job_lines "$ROOT" < no-jobs; echo "status $?"\n'
    )

    done = run_bash(
        tmp_path, script, base_env=build_scrubbed_env(home_dir=home), extra_env={"ROOT": str(root)}, cwd=tmp_path
    )

    assert done.stdout.splitlines() == ["2", "4", "status 0", "status 3"]
