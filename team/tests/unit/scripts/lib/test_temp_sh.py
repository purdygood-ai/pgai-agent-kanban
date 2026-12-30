"""Tests of scripts/lib/temp.sh: the bash temp-root resolver and its Python twin give one answer."""

from __future__ import annotations

import base64
import os
import pathlib
import shlex
import shutil

import pytest

from pgai_agent_kanban.lib.temp_root import INSTALL_ID_FILE, PROJECT_OWNER_MARKER, project_temp_dir, resolve_temp_root
from pgai_agent_kanban.lib.temp_root import _root_hash as root_hash
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.temp_root_cases import TEMP_ROOT_CASES, set_up_case
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("CLEAN-12")

_TEAM = pathlib.Path(__file__).resolve().parents[4]
#: The documented defaults of [paths] tmp_root and tmp_subdir, joined.
# anti-pattern-allowlist: 2 (justification: the expected answer of a read-only resolver; nothing is created there)
# anti-pattern-allowlist: 3 (justification: the documented default is the value under test, for both resolvers)
_DEFAULT = "/tmp/pgai_kanban_tmp"
#: Every variable either resolver reads.
_NAMES = ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT", "PGAI_AGENT_KANBAN_TEMP_DIR", "PGAI_TEST_TEMP_PARENT")


@pytest.fixture
def bash_answers(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """Set the resolvers' variables to exactly those given, here and in bash; returns what each bash call prints."""

    def answers(calls: list[str], **env: str) -> list[str]:
        for name in _NAMES:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        # Base64, since a configured path may hold bytes that are not UTF-8.
        script = "source scripts/lib/temp.sh\n" + "\n".join(f"{call} | base64 -w0; echo" for call in calls)
        result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env=env))
        assert result.returncode == 0, result.stderr
        return [os.fsdecode(base64.b64decode(line)).removesuffix("\n") for line in result.stdout.splitlines()]

    return answers


def _root(tmp_path: pathlib.Path, paths: bytes) -> pathlib.Path:
    """A kanban root whose kanban.cfg holds these [paths] lines."""
    root = tmp_path / "root"
    root.mkdir()
    (root / "kanban.cfg").write_bytes(b"[paths]\n" + paths + b"\n")
    return root


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        pytest.param(b"tmp_root = /data\ntmp_subdir = kanban", "/data/kanban", id="both keys"),
        pytest.param(b"tmp_root = /data", "/data/pgai_kanban_tmp", id="a lone tmp_root"),
        pytest.param(b"tmp_root =\ntmp_subdir = kanban", "/tmp/kanban", id="a lone tmp_subdir"),
        pytest.param(b"", _DEFAULT, id="neither key"),
        pytest.param(b"tmp_root = ~/scratch", "{home}/scratch/pgai_kanban_tmp", id="under the home directory"),
        pytest.param(b"tmp_root = scratch", "{root}/scratch/pgai_kanban_tmp", id="relative to kanban.cfg"),
        pytest.param(b"tmp_root = /\ntmp_subdir = /", _DEFAULT, id="the filesystem root"),
        pytest.param(
            "tmp_root = /data\u00a0".encode(), "/data\u00a0/pgai_kanban_tmp", id="a non-breaking space after the value"
        ),
        pytest.param(b"tmp_root = /donn\xe9es", "/donn\udce9es/pgai_kanban_tmp", id="a path that is not UTF-8"),
        pytest.param("tmp_root = /données".encode(), "/données/pgai_kanban_tmp", id="a path of UTF-8 letters"),
        pytest.param(b"tmp_root = \t/data \t", "/data/pgai_kanban_tmp", id="blanks around the value"),
    ],
)
def test_both_resolvers_give_one_root_for_a_kanban_cfg(
    tmp_path: pathlib.Path, bash_answers, paths: bytes, expected: str | None
):
    root = _root(tmp_path, paths)

    # kanban.cfg found through the environment, then named by the caller. Both bash calls create nothing.
    answers = bash_answers(
        ["pgai_configured_temp_root", f"pgai_configured_temp_root '{root}/kanban.cfg'"],
        PGAI_AGENT_KANBAN_ROOT_PATH=str(root),
        PGAI_TEST_TEMP_PARENT="",
    )

    assert answers == [resolve_temp_root(), resolve_temp_root(root)]
    if expected is not None:
        assert set(answers) == {expected.format(home=tmp_path / "home", root=root)}


def test_an_empty_kanban_root_gives_the_default_root_from_both(bash_answers):
    answers = bash_answers(
        ["pgai_configured_temp_root", "pgai_configured_temp_root ''"],
        PGAI_AGENT_KANBAN_ROOT_PATH="",
        PGAI_TEST_TEMP_PARENT="",
    )

    assert answers == [resolve_temp_root(), resolve_temp_root("")] == [_DEFAULT, _DEFAULT]


def test_a_kanban_root_named_only_by_the_older_variable_gives_one_root_from_both(tmp_path: pathlib.Path, bash_answers):
    root = _root(tmp_path, b"tmp_root = /data")

    answers = bash_answers(["pgai_configured_temp_root"], KANBAN_ROOT=str(root), PGAI_TEST_TEMP_PARENT="")

    assert answers == [resolve_temp_root()] == ["/data/pgai_kanban_tmp"]


@pytest.mark.parametrize(
    ("override", "expected"),
    [("  {scratch}/own  ", "{scratch}/own"), ("/tmp/..", "{scratch}/pgai_kanban_tmp"), ("  ", "{scratch}/cfg/kanban")],
    ids=["surrounding blanks", "the filesystem root", "blank"],
)
def test_both_resolvers_treat_the_environment_override_alike(
    tmp_path: pathlib.Path, bash_answers, override: str, expected: str
):
    scratch = tmp_path / "scratch"
    root = _root(tmp_path, f"tmp_root = {scratch}/cfg\ntmp_subdir = kanban".encode())

    # pgai_temp_dir creates its answer; the test scratch parent keeps the default root inside this test.
    answers = bash_answers(
        ["pgai_temp_dir"],
        PGAI_AGENT_KANBAN_ROOT_PATH=str(root),
        PGAI_AGENT_KANBAN_TEMP_DIR=override.format(scratch=scratch),
        PGAI_TEST_TEMP_PARENT=str(scratch),
    )

    assert answers == [resolve_temp_root()] == [expected.format(scratch=scratch)]


def test_with_no_kanban_root_both_resolvers_read_the_install_they_sit_in(tmp_path: pathlib.Path):
    root = _root(tmp_path, b"tmp_root = /data")
    for name in ("scripts", "pgai_agent_kanban"):
        (root / name).symlink_to(_TEAM / name)
    script = """
    source scripts/lib/temp.sh
    pgai_configured_temp_root; echo
    python3 -B -c 'from pgai_agent_kanban.lib.temp_root import resolve_temp_root; print(resolve_temp_root())'
    """

    result = run_bash(tmp_path, script, cwd=root, base_env=build_scrubbed_env(home_dir=tmp_path))

    assert result.stdout.splitlines() == ["/data/pgai_kanban_tmp"] * 2, result.stderr


def test_a_kanban_root_under_the_home_directory_gives_one_root_from_both(tmp_path: pathlib.Path, bash_answers):
    (tmp_path / "home").mkdir()
    _root(tmp_path / "home", b"tmp_root = /data")

    answers = bash_answers(
        ["pgai_configured_temp_root"], PGAI_AGENT_KANBAN_ROOT_PATH="~/root", PGAI_TEST_TEMP_PARENT=""
    )

    assert answers == [resolve_temp_root()] == ["/data/pgai_kanban_tmp"]


@pytest.mark.rule("TEST-02")
def test_the_bash_resolver_answers_every_case_of_the_shared_table(tmp_path: pathlib.Path):
    script, expected = [], {}
    for case in TEMP_ROOT_CASES:
        sandbox = tmp_path / case.id
        setup = set_up_case(case, sandbox)
        (setup.install / "scripts").symlink_to(_TEAM / "scripts")
        env = setup.env | {"HOME": str(sandbox / "home")}
        if setup.kanban_root is not None:
            # The table's form for a resolver that is not handed a kanban root.
            env["PGAI_AGENT_KANBAN_ROOT_PATH"] = setup.kanban_root
        expected[case.id] = [setup.expected, setup.expected_ignoring_override]
        # Making the root is stubbed out: some answers are the default root, which no test may create or change.
        script.append(f"""(
            cd {shlex.quote(str(sandbox))}
            unset {" ".join(_NAMES)}
            export {" ".join(f"{name}={shlex.quote(value)}" for name, value in env.items())}
            source install/scripts/lib/temp.sh
            pgai_temp_root_ensure() {{ :; }}
            printf '%s\\t%s\\t%s\\n' {case.id} "$(pgai_temp_dir)" "$(pgai_configured_temp_root)"
        )""")

    result = run_bash(tmp_path, "\n".join(script), base_env=build_scrubbed_env(home_dir=tmp_path))

    answers = {case_id: roots for case_id, *roots in (line.split("\t") for line in result.stdout.splitlines())}
    wrong = {name: (answers.get(name), roots) for name, roots in expected.items() if answers.get(name) != roots}
    assert expected and wrong == {}, result.stderr


def _install(path: pathlib.Path) -> pathlib.Path:
    """An install's kanban root at *path*: a kanban.cfg and nothing else (no install id yet)."""
    path.mkdir(parents=True)
    (path / "kanban.cfg").write_text("[paths]\n", encoding="utf-8")
    return path


def _bash_folder(tmp_path: pathlib.Path, root: pathlib.Path, temp: pathlib.Path, *, use: bool = True) -> list[str]:
    """What pgai_project_temp_path_into gives the install at *root* for project app, then again after *use*.

    *use* runs pgai_project_temp_dir app first, as a task of the install does (it creates the folder and
    marks it). Without *use* the list has the one answer.
    """
    script = """
    source scripts/lib/temp.sh
    pgai_project_temp_path_into folder "$PGAI_AGENT_KANBAN_TEMP_DIR" app; printf '%s\\n' "$folder"
    """
    if use:
        script += """
    pgai_project_temp_dir app > /dev/null
    pgai_project_temp_path_into folder "$PGAI_AGENT_KANBAN_TEMP_DIR" app; printf '%s\\n' "$folder"
    """
    env = {"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp)}
    result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env=env))
    assert result.returncode == 0 and result.stderr == "", result.stderr
    return result.stdout.splitlines()


def _marker(folder: str | pathlib.Path) -> list[str]:
    return pathlib.Path(folder, PROJECT_OWNER_MARKER).read_text(encoding="utf-8").splitlines()


def _install_id(root: pathlib.Path) -> str:
    return (root / INSTALL_ID_FILE).read_text(encoding="utf-8").strip()


@pytest.mark.rule("CLEAN-17")
@pytest.mark.rule("CLEAN-12")
def test_each_of_three_installs_keeps_one_folder_of_its_own_through_two_moves_and_a_copy(tmp_path: pathlib.Path):
    temp = tmp_path / "temp"
    first, other = _install(tmp_path / "first"), _install(tmp_path / "other")
    answers: dict[str, set[str]] = {}

    def use(name: str, root: pathlib.Path) -> None:
        # Python is asked first, on the state bash then finds; bash answers before and after the use.
        python = project_temp_dir(temp, "app", root)
        answers.setdefault(name, set()).update([python, *_bash_folder(tmp_path, root, temp)])

    use("first", first)
    use("other", other)
    first.rename(tmp_path / "first-moved")
    use("first", tmp_path / "first-moved")
    shutil.copytree(tmp_path / "first-moved", tmp_path / "copy", symlinks=True)  # cp -a
    use("copy", tmp_path / "copy")
    (tmp_path / "first-moved").rename(tmp_path / "first-moved-again")
    use("first", tmp_path / "first-moved-again")
    use("copy", tmp_path / "copy")
    use("other", other)

    assert {name: len(folders) for name, folders in answers.items()} == {"first": 1, "other": 1, "copy": 1}
    assert len(set.union(*answers.values())) == 3
    assert answers["first"] == {str(temp / "projects/app")}


@pytest.mark.rule("CLEAN-17")
@pytest.mark.parametrize("named_by", ["the older variable", "a root under the home folder"])
def test_an_install_the_environment_names_gets_one_folder_from_both(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, named_by: str
):
    temp = tmp_path / "temp"
    _bash_folder(tmp_path, _install(tmp_path / "other"), temp)  # another install takes the plain folder
    own = _install(tmp_path / "home" / "own")
    env = {"KANBAN_ROOT": str(own)} if named_by == "the older variable" else {"PGAI_AGENT_KANBAN_ROOT_PATH": "~/own"}
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    script = 'source scripts/lib/temp.sh\npgai_project_temp_path_into folder "$TEMP" app; printf "%s\\n" "$folder"'

    result = run_bash(
        tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env={**env, "TEMP": str(temp)})
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [project_temp_dir(temp, "app")]
    assert result.stdout.strip() != str(temp / "projects/app")


def test_a_moved_install_keeps_its_folder_and_a_new_install_at_the_old_path_gets_its_own(tmp_path: pathlib.Path):
    temp = tmp_path / "temp"
    plain = str(temp / "projects/app")
    old = _install(tmp_path / "kanban")
    assert _bash_folder(tmp_path, old, temp) == [plain, plain]

    old.rename(tmp_path / "kanban-old")
    new = _install(tmp_path / "kanban")
    from_new = _bash_folder(tmp_path, new, temp)
    from_moved = _bash_folder(tmp_path, tmp_path / "kanban-old", temp)

    assert from_moved == [plain, plain]
    assert from_new == [f"{plain}@{root_hash(_install_id(new))}"] * 2
    # The moved install's marker now names where it is.
    assert _marker(plain) == [str((tmp_path / "kanban-old").resolve()), _install_id(tmp_path / "kanban-old")]


@pytest.mark.rule("CLEAN-17")
@pytest.mark.parametrize(
    ("folder", "marker"),
    [("plain", "the-path-line"), ("hash-of-the-root", "the-path-line"), ("hash-of-the-root", "none")],
)
def test_a_folder_marked_before_markers_held_an_id_is_used_where_it_is_and_gets_the_id(
    tmp_path: pathlib.Path, folder: str, marker: str
):
    temp = tmp_path / "temp"
    root = _install(tmp_path / "kanban").resolve()
    plain = temp / "projects/app"
    if folder == "plain":
        made = plain
    else:
        other = _install(tmp_path / "other").resolve()
        plain.mkdir(parents=True)
        (plain / PROJECT_OWNER_MARKER).write_text(f"{other}\n", encoding="utf-8")
        made = temp / f"projects/app@{root_hash(str(root))}"
    made.mkdir(parents=True, exist_ok=True)
    if marker == "the-path-line":
        (made / PROJECT_OWNER_MARKER).write_text(f"{root}\n", encoding="utf-8")

    python = project_temp_dir(temp, "app", root)

    assert [python, *_bash_folder(tmp_path, root, temp)] == [str(made)] * 3
    assert _marker(made) == [str(root), _install_id(root)]


@pytest.mark.rule("CLEAN-17")
def test_finding_the_folder_of_a_moved_install_or_naming_a_new_one_starts_no_program(tmp_path: pathlib.Path):
    temp = tmp_path / "temp"
    owner, second = _install(tmp_path / "owner"), _install(tmp_path / "second")
    _bash_folder(tmp_path, owner, temp)
    _bash_folder(tmp_path, second, temp)
    second.rename(tmp_path / "second-moved")
    third = _install(tmp_path / "third")
    empty = tmp_path / "no-programs"
    empty.mkdir()
    script = """
    source scripts/lib/temp.sh
    PATH="$EMPTY"; hash -r
    for root in "$SECOND" "$THIRD"; do
        PGAI_AGENT_KANBAN_ROOT_PATH="$root"
        pgai_project_temp_path_into folder "$PGAI_AGENT_KANBAN_TEMP_DIR" app; printf '%s\\n' "$folder"
    done
    """
    env = {
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp),
        "EMPTY": str(empty),
        "SECOND": str(tmp_path / "second-moved"),
        "THIRD": str(third),
    }

    result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env=env))

    assert result.stderr == ""
    assert result.stdout.splitlines() == [
        project_temp_dir(temp, "app", tmp_path / "second-moved"),
        f"{temp}/projects/app@{root_hash(_install_id(third))}",
    ]


@pytest.mark.rule("CLEAN-17")
def test_the_owner_lookup_of_test_cleanup_counts_a_moved_install_as_itself_and_a_new_one_at_its_path_as_another(
    tmp_path: pathlib.Path,
):
    temp = tmp_path / "temp"
    old = _install(tmp_path / "kanban")
    folder = pathlib.Path(_bash_folder(tmp_path, old, temp)[0])
    (folder / "tmp.leftover").mkdir()
    moved_id = _install_id(old)
    old.rename(tmp_path / "kanban-old")
    new = _install(tmp_path / "kanban")
    script = """
    source scripts/lib/temp.sh
    for root in "$MOVED" "$NEW"; do
        PGAI_AGENT_KANBAN_ROOT_PATH="$root"
        if line="$(pgai_temp_foreign_owner "$LEFTOVER")"; then printf 'foreign %s\\n' "$line"; else echo own; fi
    done
    """
    env = {"MOVED": str(tmp_path / "kanban-old"), "NEW": str(new), "LEFTOVER": str(folder / "tmp.leftover")}

    result = run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env=env))

    assert result.stdout.splitlines() == ["own", f"foreign {folder}\t{new.resolve()} (install id {moved_id})"]
