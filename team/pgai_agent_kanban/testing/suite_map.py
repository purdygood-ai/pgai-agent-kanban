#!/usr/bin/env python3
"""
suite_map.py -- map source files to their unit test files and back, and
list where the unit suite and the behavior rules do not meet.

``team/tests/rules/README.md`` fixes the layout this module implements: one
test file per source file, at a path computed from the source path (W-21),
or at the path a line of ``team/tests/rules/map-exceptions.tsv`` declares
(W-28). Beside that file, each area file (``HALT.md``, ``TASK.md``, ...)
holds one behavior rule per table row, and a test names the rules it proves
with ``@pytest.mark.rule("HALT-03")`` (W-01).

Usage:
    python3 -m pgai_agent_kanban.testing.suite_map test-for PATH [PATH ...]
    python3 -m pgai_agent_kanban.testing.suite_map source-for PATH [PATH ...]
    python3 -m pgai_agent_kanban.testing.suite_map check [--areas A,B] [--durations FILE]
    python3 team/pgai_agent_kanban/testing/suite_map.py check

Every path is relative to the repository root, whatever the working
directory; an absolute path below that root is accepted too. The repository
is the one this file sits in, or the one ``--repo DIR`` names.

Commands:
  test-for    One line per source path: the source path, a tab, its test
              file, a tab, and ``present`` or ``missing``. A line of the
              exceptions file wins over the computed path. The source file
              need not exist. A folder has a test file only when the
              exceptions file declares one; otherwise ``-`` is printed.
  source-for  One line per test file path: the test path, a tab, and the
              existing source path it is the test file of, or ``-``.
  check       The findings, one per line, then one line per area. It is a
              report: nothing it finds changes its exit code.

The findings of ``check`` read ``finding <kind>: <what>``. The kinds:
  no-source-file    a ``test_*.py`` file under a sub-folder of
                    ``team/tests/unit/`` that is the test file of no
                    existing file
  no-init-file      a folder under ``team/tests/unit/`` that holds a test
                    file, directly or further down, and no ``__init__.py``
  no-rule           a test in such a file that names no rule
  too-many-rules    a test in such a file that names more than three
  unknown-rule      a rule ID a test names that no area file has
  shared-test-file  two or more existing source files with one test file

An area line reads ``<AREA> rules=<n> without_test=<n> test_functions=<n>
files=<n>``: the area's rules, its ``M`` and ``S`` rules no test names, the
test functions that name a rule of the area (a parametrized function is one
function), and the test files that count for it. A test file counts for the
area most of its test functions name; a tie goes to the area that sorts
first. ``--areas`` prints only the named areas' lines, each followed by the
IDs behind ``without_test``, indented, one per line. ``--durations`` adds
``collected=<n> seconds=<n>``: the sums over the area's files in a run's
``lint/durations-files-unit.json``.

A test file or an exceptions line that cannot be read is named on stderr and
left out.

Exit codes: 0 printed, whatever was found; 2 a wrong argument, with the
error on stderr.

Public API:
    computed_test_file(source) -> str
    SuiteMap(repo).test_file(source) -> str | None
    SuiteMap(repo).source_file(test_path) -> str | None
    named_tests(text) -> list[NamedTest]
    read_areas(rules_dir) -> dict[str, dict[str, str]]
    check_suite(suite_map) -> CheckResult
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import pathlib
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field

# Run by file path, this module has no parent package and only its own
# directory is on sys.path: put the package root this file sits in first,
# so the imports below resolve from the same tree, never another. Imported
# as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.error_contract import format_error_contract  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402

UNIT_ROOT = "team/tests/unit"
RULES_DIR = "team/tests/rules"
EXCEPTIONS_FILE = f"{RULES_DIR}/map-exceptions.tsv"
MAX_RULES_PER_TEST = 3

_BY_PATH_COMMAND = "python3 team/pgai_agent_kanban/testing/suite_map.py"

# Folder names the test selection and three lints leave out wherever they
# occur, so a test folder never carries one of them as it stands.
_SUFFIXED_FOLDERS = frozenset({"fixtures", "artifacts", "cold"})

# Folders that hold no source file: version control, caches, environments.
_SKIPPED_FOLDERS = frozenset(
    {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".venv", "venv", "node_modules"}
)

_RULE_ID_RE = re.compile(r"[A-Z]+-\d+")
_CELL_SEPARATOR_RE = re.compile(r"(?<!\\)\|")
_TESTED_IMPORTANCES = frozenset({"M", "S"})


class SuiteMapArgumentError(ValueError):
    """A wrong argument. Its text is the error key, the message and the remedy, one line each.

    *remedy* is the rest of a command line of this module, run from the
    repository root.
    """

    def __init__(self, error: str, message: str, remedy: str) -> None:
        super().__init__(format_error_contract(error, message, f"{_BY_PATH_COMMAND} {remedy}"))


# ---------------------------------------------------------------------------
# The path map
# ---------------------------------------------------------------------------


def _identifier(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def _test_folder(name: str) -> str:
    return _identifier(name) + ("_dir" if name in _SUFFIXED_FOLDERS else "")


def computed_test_file(source: str) -> str:
    """The test file path rule W-21 gives the source file *source*.

    Both paths are relative to the repository root. The exceptions file is
    not consulted.
    """
    *folders, name = source.split("/")
    if folders and folders[0] == "team":
        test_folders = [_test_folder(folder) for folder in folders[1:]]
    else:
        test_folders = ["_repo", *(_test_folder(folder) for folder in folders)]
    test_name = f"test_{_identifier(name.removesuffix('.py'))}.py"
    return "/".join([UNIT_ROOT, *test_folders, test_name])


def _repository_files(repo: pathlib.Path) -> list[str]:
    """Every file below *repo*, sorted, relative to it; a nested repository is left out."""
    found = []
    for folder, subfolders, names in os.walk(repo):
        here = pathlib.Path(folder)
        subfolders[:] = [
            name for name in subfolders if name not in _SKIPPED_FOLDERS and not (here / name / ".git").exists()
        ]
        prefix = here.relative_to(repo).as_posix()
        prefix = "" if prefix == "." else f"{prefix}/"
        found += [prefix + name for name in names if name not in _SKIPPED_FOLDERS]
    return sorted(found)


class SuiteMap:
    """The source-to-test map of one repository.

    ``files`` lists the repository's files, ``exceptions`` the pairs
    ``(source, test file)`` of the exceptions file, and ``warnings`` a
    sentence for each line of it that is not such a pair.
    """

    def __init__(self, repo: pathlib.Path) -> None:
        self.repo = repo
        self.files = _repository_files(repo)
        self.exceptions: list[tuple[str, str]] = []
        self.warnings: list[str] = []
        self._read_exceptions()
        self._sources_by_test: dict[str, list[str]] = defaultdict(list)
        for source, test_path in self.exceptions:
            if self._exists(source):
                self._sources_by_test[test_path].append(source)
        # A source file keeps its computed path beside a declared one, so new
        # tests of a file with an older, declared test file have a home too.
        for source in self.files:
            self._sources_by_test[computed_test_file(source)].append(source)

    def _read_exceptions(self) -> None:
        path = self.repo / EXCEPTIONS_FILE
        if not path.is_file():
            return
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if not line.strip() or line.startswith("#"):
                continue
            cells = [cell.strip() for cell in line.split("\t")]
            if len(cells) != 2 or not all(cells):
                self.warnings.append(f"{EXCEPTIONS_FILE}:{number}: not a source path, a tab and a test path; left out")
                continue
            self.exceptions.append((cells[0], cells[1]))

    def _exists(self, source: str) -> bool:
        path = self.repo / source
        return path.is_dir() if source.endswith("/") else path.is_file()

    def test_file(self, source: str) -> str | None:
        """The one test file of *source*: its declared path, else its computed one.

        A folder (*source* ends in ``/``) that no line declares has none.
        """
        for declared_source, test_path in self.exceptions:
            if declared_source == source:
                return test_path
        return None if source.endswith("/") else computed_test_file(source)

    def source_file(self, test_path: str) -> str | None:
        """The existing source *test_path* is the test file of, or None."""
        sources = self._sources_by_test.get(test_path)
        return sources[0] if sources else None

    def shared_test_files(self) -> dict[str, list[str]]:
        """Each test file that two or more existing source files share, with those files."""
        by_test = defaultdict(list)
        for source in self.files:
            by_test[self.test_file(source)].append(source)
        return {test_path: sources for test_path, sources in sorted(by_test.items()) if len(sources) > 1}


# ---------------------------------------------------------------------------
# The rules tests name
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NamedTest:
    """One test function (``TestClass::test_x`` for a method) and the rule IDs it names."""

    name: str
    rules: frozenset[str]


class _TestReader:
    """Reads the tests of one parsed test module and the rules they name."""

    def __init__(self, module: ast.Module) -> None:
        self.tests: dict[str, frozenset[str]] = {}
        self._assigned: dict[str, ast.expr] = {}
        for node in module.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self._assigned[target.id] = node.value
        self._read(module.body, self._pytestmark_rules(module.body), "")

    def _read(self, body: Iterable[ast.stmt], inherited: frozenset[str], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if node.name.startswith("test") and not _is_fixture(node):
                    self.tests[prefix + node.name] = inherited | self._rules_of(node.decorator_list)
            elif isinstance(node, ast.ClassDef):
                if _is_test_class(node):
                    marked = inherited | self._rules_of(node.decorator_list) | self._pytestmark_rules(node.body)
                    self._read(node.body, marked, f"{prefix}{node.name}::")
            elif isinstance(node, ast.If | ast.Try | ast.With):
                self._read(ast.iter_child_nodes(node), inherited, prefix)

    def _pytestmark_rules(self, body: Iterable[ast.stmt]) -> frozenset[str]:
        values = []
        for node in body:
            targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
            if any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in targets):
                values.append(node.value)
        return self._rules_of(value for value in values if value is not None)

    def _rules_of(self, expressions: Iterable[ast.expr]) -> frozenset[str]:
        """The IDs of every ``rule`` marker in *expressions*, followed through module-level names."""
        rules: set[str] = set()
        pending = list(expressions)
        followed: set[str] = set()
        while pending:
            for node in ast.walk(pending.pop()):
                if isinstance(node, ast.Call) and _is_rule_marker(node.func):
                    rules.update(self._strings(node.args))
                elif isinstance(node, ast.Name) and node.id in self._assigned and node.id not in followed:
                    followed.add(node.id)
                    pending.append(self._assigned[node.id])
        return frozenset(rules)

    def _strings(self, arguments: Iterable[ast.expr]) -> Iterator[str]:
        for argument in arguments:
            value = self._assigned.get(argument.id) if isinstance(argument, ast.Name) else argument
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                yield value.value


def _is_rule_marker(function: ast.expr) -> bool:
    if not isinstance(function, ast.Attribute) or function.attr != "rule":
        return False
    owner = function.value
    return (isinstance(owner, ast.Attribute) and owner.attr == "mark") or (
        isinstance(owner, ast.Name) and owner.id == "mark"
    )


def _last_name(expression: ast.expr) -> str:
    if isinstance(expression, ast.Call):
        expression = expression.func
    return getattr(expression, "attr", None) or getattr(expression, "id", "")


def _is_fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(_last_name(decorator) == "fixture" for decorator in node.decorator_list)


def _is_test_class(node: ast.ClassDef) -> bool:
    return node.name.startswith("Test") or any(_last_name(base).endswith("TestCase") for base in node.bases)


def named_tests(text: str) -> list[NamedTest]:
    """The tests of a test module's source *text*, in file order, with the rules each names.

    A marker on the function, on a class around it or in the class's or the
    module's ``pytestmark`` counts, as does one on a ``pytest.param`` of the
    function. Raises SyntaxError or ValueError when *text* is not Python.
    """
    return [NamedTest(name, rules) for name, rules in _TestReader(ast.parse(text)).tests.items()]


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


def read_areas(rules_dir: pathlib.Path) -> dict[str, dict[str, str]]:
    """The rules of every area file in *rules_dir*: area name to rule ID to importance.

    An area file is any ``.md`` file there but ``README.md``; its rules are
    the table rows whose first cell is a rule ID, and the fourth cell is the
    rule's importance.
    """
    areas = {}
    for path in sorted(rules_dir.glob("*.md")):
        if path.name == "README.md":
            continue
        rules = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("|"):
                continue
            cells = [cell.strip() for cell in _CELL_SEPARATOR_RE.split(line)[1:]]
            if len(cells) > 3 and _RULE_ID_RE.fullmatch(cells[0]):
                rules[cells[0]] = cells[3]
        areas[path.stem] = rules
    return areas


@dataclass
class AreaSummary:
    """One area's figures: its rules, those without a test, its test functions and files."""

    name: str
    rules: int
    without_test: list[str]
    test_functions: int = 0
    files: list[str] = field(default_factory=list)


@dataclass
class CheckResult:
    """What :func:`check_suite` found: findings, area summaries and files it could not read."""

    findings: list[str]
    areas: list[AreaSummary]
    warnings: list[str]


def _is_test_file(path: str) -> bool:
    name = path.rpartition("/")[2]
    return name.startswith("test_") and name.endswith(".py")


def _is_in_unit_subfolder(path: str) -> bool:
    return path.startswith(f"{UNIT_ROOT}/") and "/" in path.removeprefix(f"{UNIT_ROOT}/")


def _folders_without_init(test_files: Iterable[str], files: set[str]) -> list[str]:
    folders = set()
    for path in test_files:
        folder = path.rpartition("/")[0]
        while folder != UNIT_ROOT:
            folders.add(folder)
            folder = folder.rpartition("/")[0]
    return sorted(folder for folder in folders if f"{folder}/__init__.py" not in files)


def _read_named_tests(suite_map: SuiteMap, paths: Iterable[str], warnings: list[str]) -> dict[str, list[NamedTest]]:
    tests_by_file = {}
    for path in paths:
        try:
            tests_by_file[path] = named_tests((suite_map.repo / path).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError) as exc:
            warnings.append(f"{path}: cannot be read as Python ({exc.__class__.__name__}); left out")
    return tests_by_file


def _rule_findings(tests_by_file: dict[str, list[NamedTest]], known_rules: Iterable[str]) -> list[str]:
    no_rule, too_many, unknown = [], [], []
    known = set(known_rules)
    for path, tests in tests_by_file.items():
        for test in tests:
            node_id = f"{path}::{test.name}"
            if _is_in_unit_subfolder(path):
                if not test.rules:
                    no_rule.append(f"finding no-rule: {node_id}")
                elif len(test.rules) > MAX_RULES_PER_TEST:
                    too_many.append(f"finding too-many-rules: {node_id} names {', '.join(sorted(test.rules))}")
            unknown += [f"finding unknown-rule: {rule} in {node_id}" for rule in sorted(test.rules - known)]
    return no_rule + too_many + unknown


def _area_summaries(areas: dict[str, dict[str, str]], tests_by_file: dict[str, list[NamedTest]]) -> list[AreaSummary]:
    named = {rule for tests in tests_by_file.values() for test in tests for rule in test.rules}
    area_of = {rule: area for area, rules in areas.items() for rule in rules}
    summaries = {
        area: AreaSummary(
            name=area,
            rules=len(rules),
            without_test=[
                rule for rule, importance in rules.items() if importance in _TESTED_IMPORTANCES and rule not in named
            ],
        )
        for area, rules in sorted(areas.items())
    }
    for path, tests in tests_by_file.items():
        functions_by_area = Counter(
            area for test in tests for area in {area_of[rule] for rule in test.rules if rule in area_of}
        )
        for area, count in functions_by_area.items():
            summaries[area].test_functions += count
        if functions_by_area:
            file_area = min(functions_by_area, key=lambda area: (-functions_by_area[area], area))
            summaries[file_area].files.append(path)
    return list(summaries.values())


def check_suite(suite_map: SuiteMap) -> CheckResult:
    """Compare the unit test tree of *suite_map* with its sources and the area files."""
    files = set(suite_map.files)
    unit_files = [path for path in suite_map.files if path.startswith(f"{UNIT_ROOT}/") and _is_test_file(path)]
    mapped_files = [path for path in unit_files if _is_in_unit_subfolder(path)]
    declared_files = {test_path for _, test_path in suite_map.exceptions if test_path in files}
    areas = read_areas(suite_map.repo / RULES_DIR)

    warnings = list(suite_map.warnings)
    tests_by_file = _read_named_tests(suite_map, sorted({*unit_files, *declared_files}), warnings)
    findings = [f"finding no-source-file: {path}" for path in mapped_files if suite_map.source_file(path) is None]
    findings += [f"finding no-init-file: {folder}" for folder in _folders_without_init(mapped_files, files)]
    findings += _rule_findings(tests_by_file, (rule for rules in areas.values() for rule in rules))
    findings += [
        f"finding shared-test-file: {test_path} is the test file of {', '.join(sources)}"
        for test_path, sources in suite_map.shared_test_files().items()
    ]
    return CheckResult(findings, _area_summaries(areas, tests_by_file), warnings)


def _read_durations(path: str) -> dict[str, tuple[int, float]]:
    """``{test file: (tests, seconds)}`` of a per-file durations record, paths from the repository root."""
    try:
        record = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        return {f"team/{entry['file']}": (int(entry["tests"]), float(entry["seconds"])) for entry in record["files"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SuiteMapArgumentError(
            "suite_map.bad_durations",
            f"--durations {path} cannot be read as a per-file durations record ({exc.__class__.__name__}: {exc})",
            'check --durations "$PGAI_AGENT_KANBAN_TEMP_DIR/lint/durations-files-unit.json"',
        ) from exc


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _open_map(args: argparse.Namespace) -> SuiteMap:
    repo = pathlib.Path(args.repo).resolve()
    if not (repo / RULES_DIR).is_dir():
        raise SuiteMapArgumentError(
            "suite_map.no_repository",
            f"{repo} holds no {RULES_DIR}/ folder, so it is not a repository with a unit suite map",
            "check --repo <repository root>",
        )
    return SuiteMap(repo)


def _repository_path(repo: pathlib.Path, path: str) -> str:
    """*path* relative to *repo*, in one spelling; a folder ends in ``/``."""
    relative = os.path.relpath(os.path.normpath(repo / path), repo)
    if relative == "." or relative.split("/")[0] == "..":
        raise SuiteMapArgumentError(
            "suite_map.path_outside_repository",
            f"{path} does not name a file below the repository {repo}; paths are relative to its root",
            "test-for team/scripts/run-unit-tests.sh",
        )
    return f"{relative}/" if path.endswith("/") or (repo / relative).is_dir() else relative


def _print_warnings(warnings: Iterable[str]) -> None:
    for warning in warnings:
        print(f"suite_map: warning: {warning}", file=sys.stderr)


def _cmd_test_for(args: argparse.Namespace) -> int:
    suite_map = _open_map(args)
    sources = [_repository_path(suite_map.repo, path) for path in args.paths]
    _print_warnings(suite_map.warnings)
    for source in sources:
        test_path = suite_map.test_file(source)
        present = test_path is not None and (suite_map.repo / test_path).is_file()
        print(f"{source}\t{test_path or '-'}\t{'present' if present else 'missing'}")
    return 0


def _cmd_source_for(args: argparse.Namespace) -> int:
    suite_map = _open_map(args)
    test_paths = [_repository_path(suite_map.repo, path) for path in args.paths]
    _print_warnings(suite_map.warnings)
    for test_path in test_paths:
        print(f"{test_path}\t{suite_map.source_file(test_path) or '-'}")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    durations = None if args.durations is None else _read_durations(args.durations)
    result = check_suite(_open_map(args))
    wanted = None if args.areas is None else {name.strip() for name in args.areas.split(",")}
    unknown = (wanted or set()) - {area.name for area in result.areas}
    if unknown:
        raise SuiteMapArgumentError(
            "suite_map.unknown_area",
            f"--areas names no area file of {RULES_DIR}/: {', '.join(repr(name) for name in sorted(unknown))}; "
            f"the areas are {', '.join(area.name for area in result.areas)}",
            "check --areas HALT,TASK",
        )
    _print_warnings(result.warnings)
    for finding in result.findings:
        print(finding)
    for area in result.areas:
        if wanted is not None and area.name not in wanted:
            continue
        line = (
            f"{area.name} rules={area.rules} without_test={len(area.without_test)} "
            f"test_functions={area.test_functions} files={len(area.files)}"
        )
        if durations is not None:
            timed = [durations[path] for path in area.files if path in durations]
            line += f" collected={sum(tests for tests, _ in timed)} seconds={sum(secs for _, secs in timed):.3f}"
        print(line)
        if wanted is not None:
            for rule in area.without_test:
                print(f"  {rule}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.testing.suite_map",
        description=(
            "Map source files to their unit test files and back, and list where the unit suite and the "
            f"behavior rules in {RULES_DIR}/ do not meet. Paths are relative to the repository root."
        ),
        epilog=(
            "Examples:\n"
            "  python3 -m pgai_agent_kanban.testing.suite_map test-for team/scripts/run-unit-tests.sh\n"
            "  python3 team/pgai_agent_kanban/testing/suite_map.py check --areas HALT,TASK\n"
            "\n"
            "Exit codes: 0 printed, whatever was found; 2 a wrong argument."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--repo",
        metavar="DIR",
        default=str(pathlib.Path(__file__).resolve().parents[3]),
        help="repository root to map (default: the repository this file sits in)",
    )
    verbs = parser.add_subparsers(dest="verb", metavar="COMMAND", required=True)

    test_for = verbs.add_parser(
        "test-for",
        parents=[common],
        help="Print the test file of each source path.",
        description="Print '<source>\\t<test file>\\t<present|missing>' for each source path.",
    )
    test_for.add_argument("paths", metavar="PATH", nargs="+", help="a source path, e.g. team/scripts/lib/semver.sh")
    test_for.set_defaults(func=_cmd_test_for)

    source_for = verbs.add_parser(
        "source-for",
        parents=[common],
        help="Print the source file of each test file path.",
        description="Print '<test file>\\t<source>' for each test file path; '-' when it is the test file of none.",
    )
    source_for.add_argument(
        "paths", metavar="PATH", nargs="+", help="a test file path, e.g. team/tests/unit/scripts/lib/test_semver_sh.py"
    )
    source_for.set_defaults(func=_cmd_source_for)

    check = verbs.add_parser(
        "check",
        parents=[common],
        help="List findings and one line of figures per area.",
        description="Print the suite map's findings, then one line per area. Exit 0 whatever is found.",
    )
    check.add_argument(
        "--areas",
        metavar="A,B",
        help="print only these areas' lines, each followed by its M and S rules without a test",
    )
    check.add_argument(
        "--durations",
        metavar="FILE",
        help="a run's lint/durations-files-unit.json: add each area's collected tests and seconds",
    )
    check.set_defaults(func=_cmd_check)
    return parser


_dispatch = subcommand_main(_build_parser)


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point; returns the process exit code."""
    try:
        return _dispatch(argv)
    except SuiteMapArgumentError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
