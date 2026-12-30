# Test rules

These rules say how a unit test is written so the suite stays lean. In the repository they are `team/tests/rules/README.md`, and the area files beside it (`TASK.md`, `WAKE.md` and so on) hold the behavior rules. Each rule has an ID so a ticket or a review can cite it. "Process" means any program the test starts: a bash script, `git`, `tmux`, a `python3` subprocess, a shim. `docs/test-authoring-guidelines.md` holds the general guidelines (live-install safety, the anti-patterns, skips); where the two differ, this file comes first.

### B0. How the rules are used

| ID | Rule |
|---|---|
| U-01 | An area file lists what the product must do: one row per rule, with its ID, the rule, the source that states or implements it, its importance (`M` must never break, `S` should not break, `N` nice) and its regression cases. Its `Covers:` line names the code the area's tests reach. Code paths are relative to `team/`, doc paths to the repository root. |
| U-02 | The rule says what must happen. The expected result of an assertion comes from the rule's sentence, its regression cases, or the doc section its source names. The code is read to learn how to call it (names, arguments, files), never to learn what it should return. No test is written by running the code and copying what it printed. |
| U-03 | When the code does not do what the rule says, the test stays as the rule says and is marked `@pytest.mark.xfail(strict=True, reason="<rule ID>: <what the code does instead>")`. The ticket lists it in its status summary as a rule disagreement. A ticket that writes tests changes neither the product code nor the rule. The fix that later makes the code obey the rule removes the marker. |
| U-04 | A change that adds or changes a behavior adds or edits that behavior's rule row in the same commit as its test. A new rule takes the next free number at the end of its area. An ID is never reused for a different rule. |
| U-05 | Four test files are older than these rules and keep their paths because other code runs or names them: three directly in `team/tests/unit/` (`test_package_modules_run_by_path.py`, `test_entrypoint_shipped_image.py`, `test_wake_bootstrap_bg_ceiling.py`) and `team/pgai_agent_kanban/api/tests/test_codegraph.py`. They are not examples. |
| U-06 | A clause that carries a `[HOLD: ...]` mark waits for a decision on which side is right, the documents or the code. No test is written for the held clause; the rest of the row is tested as usual. The ticket lists the rule under `Held clauses` in its status summary. The change that settles it removes the mark and brings the clause's test (U-04). |

### B1. What a test is for

| ID | Rule |
|---|---|
| W-01 | Every test proves one behavior rule of an area file and names it: `@pytest.mark.rule("HALT-03")`. A test may name at most three rules; one that needs more is two tests. |
| W-02 | A rule is proven at the lowest level that can prove it. A Python decision is tested by calling the Python function. A bash script that only parses arguments and calls a Python module gets its behavior tests at the module, plus one thin end-to-end check per script (it starts, passes its arguments through, and its exit code and output channel come out right). |
| W-03 | One behavior, one test, in one place. When a behavior is reached from several scripts, it is tested once, where it is implemented. A caller gets a test only for what the caller itself adds (its own argument, its own exit path). |
| W-04 | A regression case for a fixed defect goes inside the test of the rule it broke, as one more case. It never gets a file of its own, and it names the rule, not the bug. The only test text that may name a bug ID is a `skip` that defers a known open bug. |
| W-05 | A behavior no rule names gets no test until a rule is added for it (U-04). A test written only to raise line coverage still names the rule whose code it runs. |
| W-06 | Each test asserts an outcome the operator could observe: a file's content or absence, an exit status, a field in the output, a queue marker, a process that did or did not start. "Ran without raising" is not an outcome. A test with no assertion, or only `is not None` / `assert True`, does not count for its rule. |

### B2. What a test must not do

| ID | Rule |
|---|---|
| W-07 | No test reads the source code of the kanban, its docs, its role files or its SOP to assert that some text is there. Wiring ("the runner calls lint X") is proven by running the caller with a stub in place of the callee and seeing the stub called. Generated docs are proven by their generator's `--check`, which the lints already run. |
| W-08 | No test pins prose. A message is checked by its stable parts: the channel (stdout or stderr), the exit status, the error code or key, a named path or value. A dual-channel error is checked for having its three parts, not for their words. |
| W-09 | Parameters only where each case is a distinct behavior or a distinct regression case. Not: one case per release, per version, per file in a directory or per config key of a list that grows. A check over such a list is one test that loops over the list the code owns and reports every failing item. |
| W-10 | No sleeping to wait. A test waits with the shared deadline helper (poll a condition, fail at a stated limit of a few seconds). A fixed `time.sleep` or a bash `sleep` used as a clock is not allowed; a process that must stay alive for the test is held by the shared holder fixture, not by `sleep 60`. |
| W-11 | No network: no remote host, no real provider, no real `gh`, no port other than an ephemeral loopback port the fixture chose. A remote is a local bare repository under the test's own root. |
| W-12 | No live install. A test never reads or writes the operator's kanban root, its temp root, its crontab, its tmux server or `$HOME` files. Every test runs under its own temp root (the session's scratch root) and its own `HOME`; the autouse guards already enforce the root and crontab parts and must stay on. |
| W-13 | A tmux test uses its own socket (`tmux -L` with a name from the shared fixture) and kills its server at teardown. A git test uses a repository the fixture made, never the dev tree it runs from. |
| W-14 | No test depends on another test, on test order, on the wall clock (a fixed clock is passed in), on the locale, or on what the operator has exported (environments are built from an explicit set by the shared builder). |
| W-15 | No copy of the live code in a test (no pasted function, no heredoc of a production script). A test runs the real file. |
| W-26 | No test runs a lint over the real tree, and no test asserts that the real tree is clean. The runners' pre-flight does that on every run. A lint's own test runs the lint on a small tree the test made. |

### B3. Cost

| ID | Rule |
|---|---|
| W-16 | A test starts a process only when the rule is about a script's own behavior: its arguments, its exit status, its output channel, the files it writes. No unit test is marked `slow`: that marker leaves a test out of the release run. |
| W-17 | Time budget per test (setup, call and teardown together): 0.5 s for a test that starts no process, 10 s for one that does. A test over 30 s is a finding whatever it does. |
| W-18 | A test that starts a process starts the fewest that prove the rule: one entry script, not a chain. A behavior that can only be proven by several entry scripts in a row (a wake firing that dispatches, finalizes and releases) belongs to the integration suite. |
| W-19 | No repeat loops to catch flakes (a test that runs the same thing many times). A flaky test is fixed or quarantined with `quarantine(reason=...)`, never repeated. |
| W-20 | Expensive set-up is shared at the widest scope that stays independent: a fixture kanban root, a git repository with a bare remote, a built code-graph cache are built once per module or session and copied per test, not rebuilt per test. |
| W-27 | Every test is safe beside tests in other worker processes: its own temp directory, its own ephemeral port, its own tmux socket, no file outside its temp directory. The `serial` marker is the exception, and its use states why in a comment on the same line. |

### B4. Layout

| ID | Rule |
|---|---|
| W-21 | One test file per source file, at a fixed path. The test file of `team/<folder>/<name>` is `team/tests/unit/<folder>/test_<name>.py`. In `<name>`, a trailing `.py` is dropped; in `<name>` and in each folder name, every other character that is not a letter, a digit or an underscore becomes an underscore. So `team/pgai_agent_kanban/lib/semver.py` is proved in `team/tests/unit/pgai_agent_kanban/lib/test_semver.py`, `team/scripts/lib/semver.sh` in `team/tests/unit/scripts/lib/test_semver_sh.py`, and `team/scripts/run-unit-tests.sh` in `team/tests/unit/scripts/test_run_unit_tests_sh.py`. A source file outside `team/` uses the folder `_repo/` in place of `team/`: `install.sh` is proved in `team/tests/unit/_repo/test_install_sh.py`. A folder named `fixtures`, `artifacts` or `cold` gets `_dir` added, because the test selection and three lints leave out every test file below a folder of those names: `team/tests/fixtures/halt_header.py` is proved in `team/tests/unit/tests/fixtures_dir/test_halt_header.py`. Every folder under `team/tests/unit/` holds an `__init__.py`. |
| W-28 | A rule's test goes in the test file of the source file that implements the behavior, whatever area the rule is in. A test file may hold tests of several areas. A test that can only be written over a whole folder, or that must keep another path, is declared in `team/tests/rules/map-exceptions.tsv`: one line per pair, the source path (a folder ends in `/`), a tab, the test path. |
| W-22 | Fixtures are shared, not copied. A helper two test files need lives in `team/tests/fixtures/`; a helper one folder needs lives in that folder's `conftest.py`. A test file defines no helper another file already has. `team/TESTING.md` ("When to reach for which helper") lists the shared fixtures. |
| W-23 | The shared fixtures are: fixture kanban root and projects (one or several), recording shims on `PATH`, the scrubbed environment builder, the own-socket tmux server, the throwaway git repository with a bare remote, the deadline wait, the process holder, the fixed clock, the stub provider. A new shared fixture is a new file there, with its own test and its line in that list. |
| W-24 | A test's name says the behavior in words (`test_a_global_halt_starts_no_batch`), not the function or the bug. |
| W-25 | The integration suite is not part of this layout. An integration test proves a behavior across several entry scripts and is named for that behavior. |

### B5. What is checked

`python3 -m pgai_agent_kanban.testing.suite_map check` lists, without changing any run's exit status: a test file under a sub-folder of `team/tests/unit/` whose source file does not exist and that no exception line declares (W-21, W-28); a test in such a file that names no rule, or more than three (W-01); a rule ID a test names that no area file has; two source files with the same test file; and, for the areas it is given, each `M` or `S` rule no test names. The other rules are review rules: the author follows them and the verification samples them.
