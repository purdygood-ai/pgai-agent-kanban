"""Tests of team/scripts/lib/env_bootstrap.sh: how an entry point finds its kanban root, or refuses."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, printed_remedy, run_bash, run_printed_remedy

PRELUDE = pathlib.Path(__file__).resolve().parents[4] / "scripts/lib/env_bootstrap.sh"
# An entry script as the prelude's header shows it: strict mode, the prelude first, then the work.
ENTRY_SCRIPT = f"""set -euo pipefail
source {shlex.quote(str(PRELUDE))}
echo "$PGAI_AGENT_KANBAN_ROOT_PATH"
"""
BOTH_VARIABLES = ["PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT"]


def make_install(root: pathlib.Path, *, shell_env: str | None = None, claude_env: str | None = None) -> pathlib.Path:
    """A kanban root at *root* holding one entry script and the environment files given."""
    (root / "scripts").mkdir(parents=True)
    (root / "scripts/tool.sh").write_text(ENTRY_SCRIPT, encoding="utf-8")
    for name, text in (("shell-env", shell_env), ("claude-env", claude_env)):
        if text is not None:
            (root / name).write_text(text, encoding="utf-8")
    return root


def export_root(root: pathlib.Path) -> str:
    """The shell-env line that names *root*."""
    return f"export PGAI_AGENT_KANBAN_ROOT_PATH={shlex.quote(str(root))}\n"


def run_tool(tmp_path: pathlib.Path, install: pathlib.Path, *args: str, **variables: pathlib.Path) -> BashResult:
    """Run *install*'s entry script with *args*, the root *variables* being the only ones exported."""
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={name: str(value) for name, value in variables.items()})
    return run_bash(tmp_path, shlex.join(["bash", str(install / "scripts/tool.sh"), *args]), base_env=env)


def assert_refused_for_want_of_a_root(result: BashResult, install: pathlib.Path) -> None:
    """The script stopped before its work, and the refusal names the shell-env it tried."""
    assert result.returncode != 0
    assert result.stdout == ""
    assert "env_bootstrap.kanban_root_unset" in result.stderr
    assert str(install / "shell-env") in result.stderr


@pytest.mark.rule("CFG-10")
@pytest.mark.parametrize(
    ("args", "variables", "expected"),
    [
        pytest.param(["--kanban-root", "{by-option}"], BOTH_VARIABLES, "by-option", id="option"),
        pytest.param([], BOTH_VARIABLES, "PGAI_AGENT_KANBAN_ROOT_PATH", id="first-variable"),
        pytest.param([], ["KANBAN_ROOT"], "KANBAN_ROOT", id="second-variable"),
        pytest.param([], [], "by-shell-env", id="shell-env-of-the-install"),
    ],
)
def test_the_root_is_the_first_one_named_in_the_stated_order(tmp_path, args, variables, expected):
    install = make_install(tmp_path / "install", shell_env=export_root(tmp_path / "by-shell-env"))
    args = [str(tmp_path / "by-option") if arg == "{by-option}" else arg for arg in args]

    result = run_tool(tmp_path, install, *args, **{name: tmp_path / name for name in variables})

    assert result.returncode == 0
    assert result.stdout == f"{tmp_path / expected}\n"


@pytest.mark.rule("CFG-10")
@pytest.mark.parametrize(
    "form",
    [
        pytest.param(["--dry-run", "--kanban-root", "{root}"], id="two-words-last"),
        pytest.param(["--kanban-root={root}", "--dry-run"], id="one-word-first"),
    ],
)
def test_the_option_names_a_root_with_a_space_in_either_form_anywhere_on_the_line(tmp_path, form):
    install = make_install(tmp_path / "install")
    root = tmp_path / "my root"

    result = run_tool(tmp_path, install, *[word.replace("{root}", str(root)) for word in form])

    assert result.returncode == 0
    assert result.stdout == f"{root}\n"


@pytest.mark.rule("CFG-10")
def test_an_install_whose_path_holds_a_space_finds_its_own_root(tmp_path):
    install = tmp_path / "my install"
    make_install(install, shell_env=export_root(install))

    result = run_tool(tmp_path, install)

    assert result.returncode == 0
    assert result.stdout == f"{install}\n"


@pytest.mark.rule("CFG-10")
def test_a_script_in_a_folder_below_scripts_finds_the_root_of_its_install(tmp_path):
    install = make_install(tmp_path / "install", shell_env=export_root(tmp_path / "by-shell-env"))
    folders = ("cm", "dashboard", "cleanup", "migrations", "migrate")
    answers = {}
    for folder in folders:
        script = install / "scripts" / folder / "tool.sh"
        script.parent.mkdir()
        script.write_text(ENTRY_SCRIPT, encoding="utf-8")
        result = run_bash(tmp_path, shlex.join(["bash", str(script)]), base_env=build_scrubbed_env(home_dir=tmp_path))
        answers[folder] = result.stdout

    assert answers == dict.fromkeys(folders, f"{tmp_path / 'by-shell-env'}\n")


@pytest.mark.rule("CFG-10")
def test_a_root_option_after_a_bare_double_dash_names_no_root(tmp_path):
    install = make_install(tmp_path / "install")
    used, ignored = tmp_path / "used", tmp_path / "ignored"

    result = run_tool(tmp_path, install, "--", "--kanban-root", str(ignored), PGAI_AGENT_KANBAN_ROOT_PATH=used)

    assert result.returncode == 0
    assert result.stdout == f"{used}\n"


@pytest.mark.rule("CFG-10")
def test_the_script_gets_its_arguments_back_without_the_root_option(tmp_path):
    install = make_install(tmp_path / "install")
    with (install / "scripts/tool.sh").open("a", encoding="utf-8") as script:
        script.write("printf '%s\\n' \"$@\"\n")
    root = str(tmp_path / "root")

    result = run_tool(
        tmp_path,
        install,
        "--dry-run",
        "--kanban-root",
        root,
        "a word",
        f"--kanban-root={root}",
        "--",
        "--kanban-root",
        "x",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [root, "--dry-run", "a word", "--", "--kanban-root", "x"]


@pytest.mark.rule("CFG-10")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--kanban-root", "--dry-run"], id="followed-by-an-option"),
        pytest.param(["--dry-run", "--kanban-root"], id="last-word"),
        pytest.param(["--kanban-root="], id="nothing-after-the-equals-sign"),
    ],
)
def test_a_root_option_with_no_directory_is_refused_though_a_variable_names_a_root(tmp_path, args):
    install = make_install(tmp_path / "install")

    result = run_tool(tmp_path, install, *args, PGAI_AGENT_KANBAN_ROOT_PATH=tmp_path / "other")

    assert result.returncode != 0
    assert result.stdout == ""
    assert "kanban_root.needs_directory" in result.stderr


@pytest.mark.rule("CFG-10")
def test_two_root_variables_that_differ_give_one_line_naming_both(tmp_path):
    install = make_install(tmp_path / "install")
    first, second = tmp_path / "first", tmp_path / "second"

    result = run_tool(tmp_path, install, PGAI_AGENT_KANBAN_ROOT_PATH=first, KANBAN_ROOT=second)

    assert result.returncode == 0
    assert result.stdout == f"{first}\n"
    [line] = result.stderr.splitlines()
    assert str(first) in line
    assert str(second) in line


@pytest.mark.rule("CFG-10")
@pytest.mark.parametrize("by_option", [True, False], ids=["option", "first-variable"])
def test_after_the_prelude_both_root_variables_name_the_root_that_won(tmp_path, by_option):
    install = make_install(tmp_path / "install")
    won, first, second = tmp_path / "option", tmp_path / "first", tmp_path / "second"
    with (install / "scripts/tool.sh").open("a", encoding="utf-8") as script:
        script.write("printenv PGAI_AGENT_KANBAN_ROOT_PATH KANBAN_ROOT\n")

    args = ["--kanban-root", str(won)] if by_option else []
    result = run_tool(tmp_path, install, *args, PGAI_AGENT_KANBAN_ROOT_PATH=first, KANBAN_ROOT=second)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(won if by_option else first)] * 3


@pytest.mark.rule("CFG-10")
@pytest.mark.parametrize("by_option", [pytest.param(True, id="option"), pytest.param(False, id="variable")])
def test_a_root_the_caller_names_wins_over_the_one_its_shell_env_exports(tmp_path, by_option):
    named = make_install(tmp_path / "named", shell_env=export_root(tmp_path / "exported"))

    if by_option:
        result = run_tool(tmp_path, named, "--kanban-root", str(named))
    else:
        result = run_tool(tmp_path, named, PGAI_AGENT_KANBAN_ROOT_PATH=named)

    assert result.returncode == 0
    assert result.stdout == f"{named}\n"


@pytest.mark.rule("CFG-07", "CFG-10")
def test_no_root_anywhere_is_refused_naming_the_shell_env_and_never_guessed(tmp_path):
    install = make_install(tmp_path / "install")
    # The default install location exists under HOME, and is still not taken.
    make_install(tmp_path / "pgai_agent_kanban", shell_env=export_root(tmp_path / "pgai_agent_kanban"))

    assert_refused_for_want_of_a_root(run_tool(tmp_path, install), install)


@pytest.mark.rule("CFG-07")
@pytest.mark.parametrize(
    "shell_env",
    [
        pytest.param("export UNRELATED=1\n", id="exports-no-root"),
        pytest.param("if then\nexport PGAI_AGENT_KANBAN_ROOT_PATH=/never/reached\n", id="syntax-error"),
    ],
)
def test_a_shell_env_that_gives_no_root_is_refused_by_name(tmp_path, shell_env):
    install = make_install(tmp_path / "install", shell_env=shell_env)

    assert_refused_for_want_of_a_root(run_tool(tmp_path, install), install)


@pytest.mark.rule("CFG-07")
@pytest.mark.parametrize("named_by", ["option", "variable", "shell-env"])
def test_a_claude_env_with_a_syntax_error_is_not_sourced_and_stops_the_script(tmp_path, named_by):
    install = tmp_path / "install"
    sourced = tmp_path / "sourced"
    # The first line is valid, so sourcing the file would leave the marker.
    make_install(
        install,
        shell_env=export_root(install) if named_by == "shell-env" else None,
        claude_env=f": > {shlex.quote(str(sourced))}\nif then\n",
    )

    result = run_tool(
        tmp_path,
        install,
        *(["--kanban-root", str(install)] if named_by == "option" else []),
        **({"PGAI_AGENT_KANBAN_ROOT_PATH": install} if named_by == "variable" else {}),
    )

    assert not sourced.exists()
    assert result.returncode != 0
    assert result.stdout == ""
    assert str(install / "claude-env") in result.stderr


def _report_first_key(install: pathlib.Path) -> None:
    """Make *install*'s entry script print the key a claude-env's first line sets."""
    with (install / "scripts/tool.sh").open("a", encoding="utf-8") as script:
        script.write('echo "first=${FIRST_KEY:-unset}"\n')


@pytest.mark.rule("CFG-07")
def test_a_claude_env_bash_reports_a_line_for_at_exit_0_is_refused_and_none_of_it_applied(tmp_path):
    # `bash -n` reports the unclosed parenthesis with its line number and still exits 0.
    claude_env = "export FIRST_KEY=first-value\nexport SECOND_KEY=(second-value\n"
    install = make_install(tmp_path / "install", claude_env=claude_env)
    _report_first_key(install)

    result = run_tool(tmp_path, install, PGAI_AGENT_KANBAN_ROOT_PATH=install)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "env_bootstrap.claude_env_syntax_error" in result.stderr
    assert f"{install / 'claude-env'} has a bash syntax error at line 2" in result.stderr
    assert "first-value" not in result.stderr
    assert "second-value" not in result.stderr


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
def test_a_good_claude_env_is_sourced_when_bash_prints_only_a_warning(tmp_path, body, env):
    install = make_install(tmp_path / "install", claude_env=body)
    _report_first_key(install)
    base_env = build_scrubbed_env(
        home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(install), **env}
    )

    result = run_bash(tmp_path, shlex.join(["bash", str(install / "scripts/tool.sh")]), base_env=base_env)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{install}\nfirst=first-value\n"
    assert "env_bootstrap.claude_env_syntax_error" not in result.stderr


@pytest.mark.rule("CFG-07")
def test_the_claude_env_refusal_prints_no_value_from_the_file(tmp_path):
    # One value on a good line, one on the line bash itself would quote.
    claude_env = "export TUNING=first-value\nexport OTHER=second-value )\n"
    install = make_install(tmp_path / "install", claude_env=claude_env)

    result = run_tool(tmp_path, install, PGAI_AGENT_KANBAN_ROOT_PATH=install)

    assert result.returncode != 0
    assert "env_bootstrap.claude_env_syntax_error" in result.stderr
    assert "first-value" not in result.stderr
    assert "second-value" not in result.stderr


@pytest.mark.rule("CFG-07")
def test_the_claude_env_remedy_opens_the_bad_line_and_its_check_prints_line_numbers_only(tmp_path):
    claude_env = "export TUNING=first-value\nexport OTHER=not-a-real-key(def\n"
    install = make_install(tmp_path / "install", claude_env=claude_env)
    refusal = run_tool(tmp_path, install, PGAI_AGENT_KANBAN_ROOT_PATH=install).stderr
    key = "env_bootstrap.claude_env_syntax_error"

    check = run_printed_remedy(tmp_path, refusal, key, extra_env={"EDITOR": "true"})
    opened = run_printed_remedy(tmp_path, refusal, key, extra_env={"EDITOR": "echo"})  # the editor's arguments
    (install / "claude-env").write_text("export TUNING=first-value\n", encoding="utf-8")
    fixed = run_printed_remedy(tmp_path, refusal, key, extra_env={"EDITOR": "true"})

    assert check.stdout == "line 2\n"
    assert "not-a-real-key" not in check.stdout + check.stderr + opened.stdout + opened.stderr
    assert opened.stdout == f"+2 {install / 'claude-env'}\nline 2\n"
    assert fixed.stdout + fixed.stderr == ""


@pytest.mark.rule("CFG-07")
def test_a_claude_env_the_check_names_no_line_of_is_opened_at_its_start(tmp_path):
    # A NUL byte: bash -n refuses the file as binary, naming no line.
    install = make_install(tmp_path / "install", claude_env="export TUNING=first-value\0\n")

    result = run_tool(tmp_path, install, PGAI_AGENT_KANBAN_ROOT_PATH=install)

    assert result.returncode != 0
    remedy = printed_remedy(result.stderr, "env_bootstrap.claude_env_syntax_error")
    assert remedy.startswith(f"${{EDITOR:-vi}} {install / 'claude-env'} && bash -n "), remedy


@pytest.mark.rule("CFG-07")
def test_an_absent_claude_env_changes_nothing_and_says_nothing(tmp_path):
    install = tmp_path / "install"
    make_install(install, shell_env=export_root(install))

    result = run_tool(tmp_path, install)

    assert result.returncode == 0
    assert result.stdout == f"{install}\n"
    assert result.stderr == ""


@pytest.mark.rule("CFG-03")
@pytest.mark.parametrize("variable", BOTH_VARIABLES)
def test_an_exported_root_wins_over_its_shell_env_whose_other_settings_still_apply(tmp_path, variable):
    install = make_install(tmp_path / "install", shell_env=export_root(tmp_path / "by-install"))
    other = tmp_path / "by-shell-env"
    shell_env = f"{export_root(other)}export KANBAN_ROOT={shlex.quote(str(other))}\nexport TUNING=applied\n"
    exported = make_install(tmp_path / "exported", shell_env=shell_env)
    with (install / "scripts/tool.sh").open("a", encoding="utf-8") as script:
        script.write('echo "${KANBAN_ROOT:-$PGAI_AGENT_KANBAN_ROOT_PATH}"\necho "$TUNING"\n')

    result = run_tool(tmp_path, install, **{variable: exported})

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(exported), str(exported), "applied"]


@pytest.mark.rule("CFG-03")
@pytest.mark.parametrize("named_by", ["variable", "shell-env"])
def test_sourcing_the_prelude_twice_gives_the_same_root_and_reads_shell_env_once(tmp_path, named_by):
    install = tmp_path / "install"
    exports = tmp_path / "exported" if named_by == "variable" else install
    make_install(install, shell_env=f"echo read\n{export_root(exports)}")
    (install / "scripts/tool.sh").write_text(ENTRY_SCRIPT + ENTRY_SCRIPT, encoding="utf-8")

    result = run_tool(tmp_path, install, **({"PGAI_AGENT_KANBAN_ROOT_PATH": install} if named_by == "variable" else {}))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["read", str(install), str(install)]
    assert result.stderr == ""


# --- Live paths: an inherited live path must agree with the settled root ---

# The directory names that must lie inside the settled root.
ROOT_DIR_NAMES = ["PGAI_PROJECT_ROOT", "PGAI_TASKS_DIR", "PGAI_QUEUE_DIR", "PGAI_RELEASE_STATE_PATH", "PGAI_REQUIREMENTS_DIR"]
SANDBOX_RUN = PRELUDE.parents[1] / "sandbox-run.sh"


def run_in_root(tmp_path: pathlib.Path, root: pathlib.Path, **names: str | pathlib.Path) -> BashResult:
    """Run *root*'s entry script with both root names and a temp root of its own set, plus *names*."""
    variables = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        **{name: str(value) for name, value in names.items()},
    }
    env = build_scrubbed_env(home_dir=tmp_path, extra_env=variables)
    return run_bash(tmp_path, shlex.join(["bash", str(root / "scripts/tool.sh")]), base_env=env)


def files_under(folder: pathlib.Path) -> dict[str, float]:
    """Every path under *folder* with its modification time."""
    return {str(path): path.lstat().st_mtime for path in folder.rglob("*")}


def assert_live_path_refused(result: BashResult, name: str, value: str, root: pathlib.Path) -> None:
    """The script stopped before its work with the three-part refusal naming *name*, *value* and *root*."""
    assert result.returncode != 0
    assert result.stdout == ""
    assert "error:   env.live_path_mismatch" in result.stderr
    [message] = [line for line in result.stderr.splitlines() if line.startswith("message:")]
    assert name in message and value in message and str(root) in message
    assert str(SANDBOX_RUN) in printed_remedy(result.stderr, "env.live_path_mismatch")


@pytest.mark.rule("CFG-12")
@pytest.mark.parametrize("name", [*ROOT_DIR_NAMES, "PP_TEMP_DIR", "STOP_FILE"])
def test_a_live_path_outside_the_settled_root_stops_the_script_and_writes_nothing(tmp_path, name):
    root = make_install(tmp_path / "root")
    (root / "projects/demo").mkdir(parents=True)
    outside = tmp_path / "other-install" / name
    before = files_under(tmp_path)

    # A project name in scope would let a refusal be recorded in its ledger.
    result = run_in_root(tmp_path, root, PGAI_PROJECT_NAME="demo", **{name: outside})

    assert_live_path_refused(result, name, str(outside), root)
    assert files_under(tmp_path) == before


@pytest.mark.rule("CFG-12")
@pytest.mark.parametrize("sandbox", [True, False], ids=["sandbox root", "other root"])
def test_the_refusal_remedy_run_as_printed_runs_the_same_command_in_a_sandbox(tmp_path, sandbox):
    temp = tmp_path / "temp"
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(temp)})
    if sandbox:
        made = run_bash(tmp_path, shlex.join(["bash", str(SANDBOX_RUN), "--new"]), base_env=env)
        assert made.returncode == 0, made.stderr
        root = make_install(pathlib.Path(made.stdout.strip()))
    else:
        root = make_install(tmp_path / "root")
    outside = str(tmp_path / "other-install/tasks")
    refused_env = env | {"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_TASKS_DIR": outside}

    refused = run_bash(tmp_path, shlex.join(["bash", str(root / "scripts/tool.sh"), "--flag"]), base_env=refused_env)
    remedy = printed_remedy(refused.stderr, "env.live_path_mismatch")
    rerun = run_bash(tmp_path, remedy, base_env=refused_env, cwd=tmp_path)

    assert_live_path_refused(refused, "PGAI_TASKS_DIR", outside, root)
    assert rerun.returncode == 0, rerun.stderr
    [ran_in] = rerun.stdout.splitlines()
    if sandbox:
        assert ran_in == str(root)
    else:
        assert pathlib.Path(ran_in).is_relative_to(temp)
        assert (pathlib.Path(ran_in) / ".pgai-sandbox-root").is_file()


def _register_demo(root: pathlib.Path, temp_dir: str) -> None:
    """Register project demo under *root* with [project] temp_dir = *temp_dir*."""
    (root / "projects.cfg").write_text("[project:demo]\npriority=1\n", encoding="utf-8")
    (root / "projects/demo").mkdir(parents=True)
    (root / "projects/demo/project.cfg").write_text(f"[project]\ntemp_dir = {temp_dir}\n", encoding="utf-8")


def _names_that_agree(case: str, root: pathlib.Path, tmp_path: pathlib.Path) -> dict[str, str]:
    """The live names of one no-refusal *case*, with the files under *root* it needs."""
    if case == "unset":
        return {}
    if case == "empty":
        return dict.fromkeys([*ROOT_DIR_NAMES, "PP_TEMP_DIR", "STOP_FILE"], "")
    if case in ROOT_DIR_NAMES:
        return {case: str(root / "projects/demo" / case.lower())}
    if case == "dot-dot":
        return {"PGAI_TASKS_DIR": f"{root}/projects/../tasks/"}
    if case == "symlink":
        (tmp_path / "link").symlink_to(root)
        return {"PGAI_TASKS_DIR": str(tmp_path / "link/projects/demo/tasks"), "STOP_FILE": str(tmp_path / "link/STOP")}
    if case == "temp-override":
        return {"PP_TEMP_DIR": str(root / "tmp/projects/demo")}
    if case == "temp-from-kanban-cfg":
        (root / "kanban.cfg").write_text(f"[paths]\ntmp_root = {tmp_path}/configured\ntmp_subdir = t\n", encoding="utf-8")
        return {"PGAI_AGENT_KANBAN_TEMP_DIR": "", "PP_TEMP_DIR": str(tmp_path / "configured/t/projects/demo")}
    if case == "registered-temp-dir":
        _register_demo(root, "../demo-scratch")
        return {"PP_TEMP_DIR": str(root / "tmp/../demo-scratch")}
    if case == "registered-absolute-temp-dir":
        _register_demo(root, str(tmp_path / "demo-scratch"))
        return {"PP_TEMP_DIR": str(tmp_path / "demo-scratch")}
    if case == "stop-default":
        return {"STOP_FILE": str(root / "STOP"), "STOP_FILE_SOURCE": "default"}
    if case == "stop-default-no-source":
        return {"STOP_FILE": str(root / "STOP")}
    if case == "stop-key":
        (root / "kanban.cfg").write_text(f"[wake]\nstop_file = {tmp_path}/stop-here\n", encoding="utf-8")
        return {"STOP_FILE": str(tmp_path / "stop-here"), "STOP_FILE_SOURCE": "key"}
    if case == "unchecked-names":
        return {"STOP_FILE_SOURCE": str(tmp_path / "elsewhere"), "PGAI_DEV_TREE_PATH": str(tmp_path / "elsewhere")}
    raise AssertionError(case)


@pytest.mark.rule("CFG-12")
@pytest.mark.parametrize(
    "case",
    [
        "unset",
        "empty",
        *ROOT_DIR_NAMES,
        "dot-dot",
        "symlink",
        "temp-override",
        "temp-from-kanban-cfg",
        "registered-temp-dir",
        "registered-absolute-temp-dir",
        "stop-default",
        "stop-default-no-source",
        "stop-key",
        "unchecked-names",
    ],
)
def test_a_live_path_that_agrees_with_the_settled_root_is_not_refused(tmp_path, case):
    root = make_install(tmp_path / "root")

    result = run_in_root(tmp_path, root, **_names_that_agree(case, root, tmp_path))

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{root}\n"
    assert result.stderr == ""


@pytest.mark.rule("CFG-12")
def test_the_root_stop_file_is_refused_when_the_roots_key_names_another(tmp_path):
    root = make_install(tmp_path / "root")
    (root / "kanban.cfg").write_text(f"[wake]\nstop_file = {tmp_path}/stop-here\n", encoding="utf-8")

    result = run_in_root(tmp_path, root, STOP_FILE=root / "STOP")

    assert_live_path_refused(result, "STOP_FILE", str(root / "STOP"), root)
    assert f"{tmp_path}/stop-here" in result.stderr


@pytest.mark.rule("CFG-12")
def test_the_environment_a_wake_builds_for_its_own_install_is_not_refused(tmp_path):
    root = make_install(tmp_path / "root")
    project, temp = root / "projects/demo", tmp_path / "temp"
    wake = {
        "PGAI_AGENT_KANBAN_TEMP_DIR": temp,
        "PGAI_PROJECT_ROOT": project,
        "PGAI_TASKS_DIR": project / "tasks",
        "PGAI_QUEUE_DIR": project / "tasks/queues",
        "PGAI_RELEASE_STATE_PATH": project / "release-state.md",
        "PGAI_REQUIREMENTS_DIR": project / "requirements",
        "PP_TEMP_DIR": temp / "projects/demo",
        "STOP_FILE": root / "STOP",
        "STOP_FILE_SOURCE": "default",
        "PGAI_DEV_TREE_PATH": tmp_path / "checkout",
    }

    result = run_in_root(tmp_path, root, **wake)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{root}\n"
    assert result.stderr == ""


@pytest.mark.rule("CFG-12")
def test_a_script_run_through_sandbox_run_is_not_refused_for_the_live_names_its_caller_exports(tmp_path):
    outside = tmp_path / "live"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(outside),
            "KANBAN_ROOT": str(outside),
            **{name: str(outside / name) for name in [*ROOT_DIR_NAMES, "PP_TEMP_DIR", "STOP_FILE"]},
        },
    )
    made = run_bash(tmp_path, shlex.join(["bash", str(SANDBOX_RUN), "--new"]), base_env=env)
    assert made.returncode == 0, made.stderr
    sandbox = make_install(pathlib.Path(made.stdout.strip()))

    ran = run_bash(
        tmp_path,
        shlex.join(["bash", str(SANDBOX_RUN), "--root", str(sandbox), "--", "bash", str(sandbox / "scripts/tool.sh")]),
        base_env=env,
    )

    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == f"{sandbox}\n"
    assert not outside.exists()
