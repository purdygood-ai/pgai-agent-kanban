"""Tests of team/pgai_agent_kanban/cm/ignored_files.py: the operator's ignored files outlast a branch switch."""

from __future__ import annotations

import pathlib
import shlex
import subprocess

import pytest

from pgai_agent_kanban.cm import ignored_files
from pgai_agent_kanban.cm.ignored_files import KEPT_FOLDER, kept, put_back, set_aside
from tests.fixtures.throwaway_repo import ThrowawayRepo

MAIN = "ai_main"
RC = "ai_rc/v1.4.0"
OWN = "host=my-own-machine\n"


def _ship_on_rc(repo: ThrowawayRepo, ignored: list[str], shipped: dict[str, str]) -> None:
    """Main ignores *ignored*; RC, cut from it, tracks *shipped* (path: text). Main stays checked out."""
    repo.commit(".gitignore", "".join(f"{name}\n" for name in ignored), "each machine keeps its own")
    repo.git("checkout", "-q", "-b", RC)
    (repo.tree / ".gitignore").write_text("", encoding="utf-8")
    for name, text in shipped.items():
        (repo.tree / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.tree / name).write_text(text, encoding="utf-8")
    repo.git("add", "-A", "-f")
    repo.git("commit", "-q", "-m", "ship defaults")
    repo.git("checkout", "-q", MAIN)


def _own(repo: ThrowawayRepo, name: str, text: str = OWN) -> pathlib.Path:
    path = repo.tree / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _kept_folder(repo: ThrowawayRepo) -> pathlib.Path:
    return repo.tree / ".git" / KEPT_FOLDER


def _named_copies(lines: list[str], repo: ThrowawayRepo) -> list[pathlib.Path]:
    """The copy each line names: the shell words after its last ': ' that lie in the kept folder."""
    named = []
    for line in lines:
        words = shlex.split(line.rsplit(": ", 1)[-1])
        named += [pathlib.Path(word) for word in words if word.startswith(str(_kept_folder(repo)))]
    return named


@pytest.mark.rule("REL-35")
@pytest.mark.parametrize("switch", ["replaced", "removed", "unchanged"])
def test_an_ignored_file_a_branch_tracks_is_put_back_kept_and_named_or_left(throwaway_repo, switch):
    _ship_on_rc(throwaway_repo, ["local.cfg"], {"local.cfg": "shipped\n"})
    path = _own(throwaway_repo, "local.cfg")
    lines: list[str] = []

    with kept(str(throwaway_repo.tree), [RC, MAIN], lines.append, lines.append):
        if switch != "unchanged":
            throwaway_repo.git("checkout", "-q", RC)
        if switch == "removed":
            throwaway_repo.git("checkout", "-q", MAIN)

    if switch == "replaced":
        assert path.read_text(encoding="utf-8") == "shipped\n"
        (copy,) = _named_copies(lines, throwaway_repo)
        assert len(lines) == 1 and copy.read_text(encoding="utf-8") == OWN
    elif switch == "removed":
        assert path.read_text(encoding="utf-8") == OWN
        assert len(lines) == 1 and "local.cfg" in lines[0]
        assert not _kept_folder(throwaway_repo).exists()
    else:
        assert path.read_text(encoding="utf-8") == OWN
        assert lines == []
        assert not _kept_folder(throwaway_repo).exists()


@pytest.mark.rule("REL-35")
def test_a_name_with_spaces_and_the_files_of_an_ignored_folder_are_kept_and_named_for_a_shell(throwaway_repo):
    _ship_on_rc(
        throwaway_repo, ["local.cfg", "conf d/"], {"local.cfg": "shipped\n", "conf d/a b.cfg": "shipped\n"}
    )
    _own(throwaway_repo, "conf d/a b.cfg", "spaced\n")
    _own(throwaway_repo, "local.cfg/in.txt", "inside\n")
    lines: list[str] = []

    with kept(str(throwaway_repo.tree), [RC], lines.append, lines.append):
        throwaway_repo.git("checkout", "-q", RC)

    copies = {copy.name: copy.read_text(encoding="utf-8") for copy in _named_copies(lines, throwaway_repo)}
    assert copies == {"a b.cfg": "spaced\n", "in.txt": "inside\n"}
    assert len(lines) == 2


@pytest.mark.rule("REL-35")
def test_an_ignored_file_where_a_branch_tracks_a_folder_is_kept(throwaway_repo):
    _ship_on_rc(throwaway_repo, ["settings"], {"settings/default.cfg": "shipped\n"})
    _own(throwaway_repo, "settings")
    lines: list[str] = []

    with kept(str(throwaway_repo.tree), [RC], lines.append, lines.append):
        throwaway_repo.git("checkout", "-q", RC)

    (copy,) = _named_copies(lines, throwaway_repo)
    assert copy.read_text(encoding="utf-8") == OWN


@pytest.mark.rule("REL-35")
def test_an_ignored_file_no_branch_tracks_prints_nothing_and_makes_no_folder(throwaway_repo):
    _ship_on_rc(throwaway_repo, ["local.cfg", "mine.cfg"], {"local.cfg": "shipped\n"})
    path = _own(throwaway_repo, "mine.cfg")
    git_dir_before = sorted(p.name for p in (throwaway_repo.tree / ".git").iterdir())
    lines: list[str] = []

    with kept(str(throwaway_repo.tree), [RC, MAIN, "no-such-branch"], lines.append, lines.append):
        throwaway_repo.git("checkout", "-q", RC)

    assert lines == []
    assert path.read_text(encoding="utf-8") == OWN
    assert sorted(p.name for p in (throwaway_repo.tree / ".git").iterdir()) == git_dir_before


@pytest.mark.rule("REL-35")
@pytest.mark.parametrize("after_the_kill", ["replaced", "removed", "edited-then-replaced"])
def test_a_copy_a_killed_run_left_is_put_back_or_kept_and_named_by_the_next_command(throwaway_repo, after_the_kill):
    _ship_on_rc(throwaway_repo, ["local.cfg"], {"local.cfg": "shipped\n"})
    path = _own(throwaway_repo, "local.cfg")
    set_aside(str(throwaway_repo.tree), [RC], print)
    throwaway_repo.git("checkout", "-q", RC)  # killed here: no put-back
    if after_the_kill != "replaced":
        throwaway_repo.git("checkout", "-q", MAIN)
    if after_the_kill == "edited-then-replaced":
        _own(throwaway_repo, "local.cfg", "edited since\n")
    lines: list[str] = []

    with kept(str(throwaway_repo.tree), [RC, MAIN], lines.append, lines.append):
        if after_the_kill == "edited-then-replaced":
            throwaway_repo.git("checkout", "-q", RC)

    if after_the_kill == "removed":
        assert path.read_text(encoding="utf-8") == OWN
        assert len(lines) == 1
    else:
        expected = [OWN] if after_the_kill == "replaced" else [OWN, "edited since\n"]
        copies = _named_copies(lines, throwaway_repo)
        assert sorted(copy.read_text(encoding="utf-8") for copy in copies) == sorted(expected)
        assert len(lines) == len(expected)
    assert not (_kept_folder(throwaway_repo) / "set-aside").exists()


@pytest.mark.rule("REL-35")
def test_a_copy_that_cannot_be_made_is_one_warning_and_nothing_stops(throwaway_repo):
    _ship_on_rc(throwaway_repo, ["local.cfg"], {"local.cfg": "shipped\n"})
    _own(throwaway_repo, "local.cfg")
    _kept_folder(throwaway_repo).write_text("not a folder\n", encoding="utf-8")
    said: list[str] = []
    warned: list[str] = []

    with kept(str(throwaway_repo.tree), [RC], said.append, warned.append):
        throwaway_repo.git("checkout", "-q", RC)

    assert said == []
    assert len(warned) == 1 and warned[0].startswith("WARNING:") and "local.cfg" in warned[0]


@pytest.mark.rule("REL-35")
def test_the_files_are_found_with_one_ls_tree_per_ref_and_one_check_ignore(throwaway_repo, monkeypatch):
    _ship_on_rc(throwaway_repo, [f"f{n}.cfg" for n in range(5)], {f"f{n}.cfg": "shipped\n" for n in range(5)})
    for n in range(5):
        _own(throwaway_repo, f"f{n}.cfg")
    real, verbs = subprocess.run, []

    def recording(argv, *args, **kwargs):
        verbs.append(argv[3])
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(ignored_files.subprocess, "run", recording)

    copied = set_aside(str(throwaway_repo.tree), [RC, MAIN], print)

    assert copied == 5
    assert sorted(verbs) == ["check-ignore", "ls-files", "ls-tree", "ls-tree", "rev-parse"]


@pytest.mark.rule("REL-35")
@pytest.mark.parametrize("argv", [["set-aside", "--repo"], ["no-such-command"], ["put-back", "--repo", "/no/such/dir"]])
def test_the_command_line_always_exits_0(argv, capsys):
    assert ignored_files.main(argv) == 0


@pytest.mark.rule("REL-35")
def test_the_command_line_puts_its_label_before_each_line_on_stdout(throwaway_repo, capsys):
    _ship_on_rc(throwaway_repo, ["local.cfg"], {"local.cfg": "shipped\n"})
    _own(throwaway_repo, "local.cfg")
    repo = str(throwaway_repo.tree)

    assert ignored_files.main(["set-aside", "--repo", repo, "--label", "[cm-release]", RC]) == 0
    throwaway_repo.git("checkout", "-q", RC)
    assert ignored_files.main(["put-back", "--repo", repo, "--label", "[cm-release]"]) == 0

    out, err = capsys.readouterr()
    assert err == ""
    (line,) = out.splitlines()
    assert line.startswith("[cm-release] ")
    (copy,) = _named_copies([line], throwaway_repo)
    assert copy.read_text(encoding="utf-8") == OWN
