# Testing Conventions

## Why this file exists

The kanban's central promise is autonomous reliability — the system must run unattended without an operator catching its mistakes. Tests are the only thing standing between an autonomous chain and a regression that ships. Six recurring failure modes let a regression through because a test passes against a *convenient* condition rather than the *real* breaking condition. This document names those six failure modes, fixes the convention for each, and points at the reusable helper that makes the correct-fidelity test the easy one to write. The conventions close the class. Test authoring policy itself lives in `docs/test-authoring-guidelines.md` — the anti-patterns that sit alongside these failure modes (pattern-scan, environment-coupling, order-dependence, production-coupling, side-effect leakage), and the contracts binding a test that reaches outside its own process (guarded external binaries, explicit subprocess cwd, subprocess output surfaced on failure, entry-point acceptance coverage, framework temp paths, order independence). Read the rules there; do not duplicate them here.

## The six failure modes

### 1. Strict-mode bash not exercised

Tests called the Python entry point directly. Nothing sourced the wake shell under `set -euo pipefail`, so an errexit chain-killer passed CI.

Example shape of the gap:

```python
# Test invoked the module directly — never ran the shell wrapper.
subprocess.run(["python3", "-m", "team.pgai_agent_kanban.wake"])
```

**Convention.** When the production entry point is a bash script under strict mode, the test must invoke that script — not a Python shortcut around it. Run it under `bash` with `set -euo pipefail` honored. If you must inject a helper into the script, embed it as a bash fragment; do not bypass the shell.

**Helper.** None for the bash invocation itself — invoke the real script. For a faithful `log()` injection inside that script, use `make_log_stub_fragment` from `team/tests/fixtures/log_stub.py`.

### 2. Installed tree not simulated

Tests ran in the dev tree where the Python shim package `team/pgai_agent_kanban/` is always importable. The installed layout produced by `install.sh` does not contain that shim, so an import-resolution defect passed every dev-tree test.

Example shape of the gap:

```python
# Passes only because cwd is the dev tree and team/ is on sys.path.
from team.pgai_agent_kanban import wake
wake.run()
```

**Convention.** Code that runs after `install.sh` must be tested against a tree that mirrors the installed layout — no `team/` shim, real `workflows/`, empty `roles/scripts/logs/locks/projects/` skeletons. Do not rely on dev-tree side effects for imports or path discovery.

**Helper.** `build_installed_root(parent)` and the `installed_root` pytest fixture in `team/tests/fixtures/installed_root.py`.

### 3. Multi-project not fixtured

Tests built single-project fixtures only. The wake outer loop, the dashboard multi-project pane, and the discovery pipeline's per-project isolation went untested or were tested with hand-rolled inconsistent trees, so a cross-project isolation defect slipped through.

Example shape of the gap:

```python
# Single project — never exercises cross-project isolation.
root = make_project_root(tmp_path, name="only_project")
```

**Convention.** Any code that iterates projects, or that promises isolation between projects, must be tested against a root with at least two registered projects. Use the standard `project_a` / `project_b` names so failures are recognizable across the suite.

**Helper.** `build_two_project_root(parent)` and the `two_project_root` pytest fixture in `team/tests/fixtures/two_project.py`.

### 4. Mock too convenient

A test stubbed `log()` as stderr-only. The real `log()` tees to both stdout and a log file, so a command-substitution capture-contamination defect passed — the stub silently removed the very output channel that carried the bug.

Example shape of the gap:

```bash
# Stub omits the stdout path that the real log() writes through.
log() { echo "[mock]: $*" >&2; }
```

**Convention.** A stub of a shared primitive — `log()`, a path resolver, a config loader — must reproduce every production behavior the code under test could depend on, especially the ones that look incidental (which channel it writes to, whether it tees, whether it appends a newline). If you cannot articulate why a behavior was *safe* to omit from the stub, do not omit it. When in doubt, prefer the real primitive over a stub.

**Helper.** `make_log_stub_fragment(log_file)`, the `log_stub_fragment` fixture, and the `LogStubCapture` context manager in `team/tests/fixtures/log_stub.py`. All three faithfully reproduce the tee-to-stdout-plus-file behavior of the production `log()`.

### 5. Env-var resolution not faithfully tested

Tests set the legacy environment variable, so the canonical-var-only path and the both-unset fresh-customer path were never exercised. A root-resolution defect shipped because the developer's convenient environment hid it.

Example shape of the gap:

```python
# Sets the legacy var the dev shell happens to export — never tests the
# fresh-install case where neither var is set.
monkeypatch.setenv("LEGACY_KANBAN_ROOT", str(tmp_path))
```

**Convention.** When code resolves a value from multiple environment variables (canonical, legacy, defaulted-to-None), every reachable combination must have a test. Always include the *fresh-customer* case where no kanban env vars are set at all. Never rely on the dev shell's ambient environment to satisfy a code path — clear it explicitly with `monkeypatch.delenv(..., raising=False)`.

**Helper.** None specific — use `monkeypatch.setenv` / `monkeypatch.delenv` and the `_block_live_kanban_writes` autouse fixture in `team/tests/conftest.py` as your sandbox. When building a fresh-install root to point env vars at, use `build_installed_root` (mode 2) so the layout matches what a real fresh customer would have.

### 6. Live-install pollution from ad-hoc invocations

An agent running a state-mutating script outside the test runner can create stray fixture projects in the operator's live `projects.cfg`. Pytest is fully sandboxed (`conftest.py` redirects every root env var, `run-e2e.sh` works in a tmpdir), so this pollution never comes from the harness — it comes from running a state-mutating script — `create-project.sh`, `add-project.sh`, or a test file invoked directly outside the runner — against the live install. The harness sandbox only protects code run *through* the harness.

Example shape of the gap:

```bash
# Agent runs the real script with the LIVE root in its environment.
# Result: stray projects in the operator's live projects.cfg.
team/scripts/create-project.sh foo
```

**Convention.** Before running any script that writes under `$KANBAN_ROOT` — `create-project.sh`, `add-project.sh`, `remove-project.sh`, or a test file invoked directly rather than via `scripts/run-unit-tests.sh` or `scripts/run-integration-tests.sh` — point `PGAI_AGENT_KANBAN_ROOT_PATH` at a throwaway temp root. The harness sandbox does not extend to ad-hoc invocations; you must extend it yourself for every manual run.

```bash
PGAI_AGENT_KANBAN_ROOT_PATH="$(mktemp -d)" team/scripts/create-project.sh foo
```

**Helper.** None — this is operator discipline, not a fixture. The role-file clauses in `roles/CODER.md` and `roles/TESTER.md` encode it; the optional `is_self_build` defensive guard in `create-project.sh` is belt-and-suspenders, not a substitute. Always route through the test runners; reach for the temp-root pattern above when you cannot.

## Interface testing: test the contract, not each caller's plumbing

When production logic lives in one shared place — a library function, a module, a service — and several entry points call it (a CLI command, a scheduled job, a future web or API layer), the logic has one *interface contract* and many *adapters* over it. The contract is what every adapter depends on; the adapters are interchangeable plumbing on top of it.

The discipline: **test the shared logic at its interface, so the test is the contract every caller must satisfy — not a test of one caller's plumbing.** A test written against the shared function validates every adapter that calls it, present and future. A test written only against one adapter's surface (one command's stdout, one endpoint's response shape) validates that adapter alone and must be re-authored for every other caller of the same logic.

This applies to any project that has shared logic behind multiple callers. A project with no such structure — a single script with no shared core — has nothing to apply here; the rule is about *shared* logic, not all logic.

### Two layers, both required

1. **Interface layer (the contract — primary).** Call the shared unit directly and assert on its *return value and its raised errors*, not on text printed by a caller. This is the layer every adapter reuses.

   ```python
   # Contract: the shared function itself. Caller-agnostic.
   def test_archive_record_marks_record_inactive(tmp_store):
       result = archive_record(tmp_store, record_id="r-001")
       assert result.status == "inactive"          # typed return, not stdout scrape

   def test_archive_record_unknown_id_raises_not_found(tmp_store):
       with pytest.raises(NotFound):                # typed error, not an exit code
           archive_record(tmp_store, record_id="does-not-exist")
   ```

2. **Adapter layer (the caller — fidelity).** The existing fidelity rules still hold: exercise the real entry point under its real conditions (failure mode 1 — strict-mode bash; the installed-tree and multi-project modes as applicable) and assert exit code plus on-disk effect. But the adapter test asserts only what the *adapter* adds — argument parsing, exit-code or status mapping, help-text honesty — and trusts the interface test for the underlying behavior. Assert the behavioral contract once, at the shared unit; do not re-assert it through every caller.

### Rules for interface-layer tests

- **Assert on typed results and typed errors, never on a caller's exit code or printed strings.** The shared logic raises a typed error; each adapter maps that error to its own surface (a CLI maps it to an exit code, an API maps it to a status code). A test asserting an exit code is testing the adapter; a test asserting the typed error is testing the contract that all adapters share.
- **The shared unit owns the invariants; assert them at the shared unit.** A refusal guard, a terminal-state check, an atomic write, an input-validation rule — if the shared logic enforces it, every adapter inherits it and none may bypass it. A new caller (a button, an endpoint) must not be able to reach a state the existing caller refuses, so the test that proves the guard must sit at the shared unit, not at one caller.
- **Build the test context against the same layout the callers run in** (e.g. the installed layout, not a dev-only tree — failure mode 2). A future adapter will run against the real layout, so the contract test should too.
- **Cover multi-subject isolation where the shared logic iterates or isolates** (failure mode 3) — isolation guarantees are part of the contract every adapter exposes.
- **Name by behavior, not by caller or provenance** (see `roles/TESTER.md` "Test Authoring Guidelines", Anti-pattern 6): `test_archive_record_refuses_active_record`, not `test_archive_cli_exit_2` and not `test_bug1234_fix`.

### Why this matters before the next caller exists

Every interface-layer test written now is a test the next adapter — a web layer, an API, a scheduled job — does not have to re-author, because it is already the contract. Conversely, every behavioral assertion buried in a single caller's surface test is a contract the next adapter must re-discover and re-test. Writing at the interface captures the contract once, at the boundary all callers share.

## When to reach for which helper

| Helper | File | Closes failure modes |
| --- | --- | --- |
| `build_installed_root(parent)` / `installed_root` fixture | `team/tests/fixtures/installed_root.py` | 2 (installed tree); supports 5 (fresh-install env case) |
| `build_two_project_root(parent)` / `two_project_root` fixture | `team/tests/fixtures/two_project.py` | 3 (multi-project) |
| `ArchiveSandbox(parent, ...)` / `build_acceptance_scenario(parent)` | `team/tests/fixtures/archive_sandbox.py` | 6 (live-install pollution) for archive tests: a sandbox root whose bugs, priorities, requirements, tasks, queue lines and training logs are written in the live on-disk shapes, plus `snapshot()` to prove a step changed nothing. Every archive test (plan, move, restore, archive-reading fallbacks) builds its before-state here and hands `sandbox.root` to the code under test explicitly |
| `make_log_stub_fragment(log_file)` / `log_stub_fragment` fixture / `LogStubCapture` | `team/tests/fixtures/log_stub.py` | 4 (faithful primitive stub); supports 1 (inject inside real strict-mode bash) |
| `monkeypatch` + `_block_live_kanban_writes` autouse fixture in `team/tests/conftest.py` | `team/tests/conftest.py` | 5 (env-var resolution); enforces in-harness sandbox for all six modes |
| Temp-root discipline: `PGAI_AGENT_KANBAN_ROOT_PATH="$(mktemp -d)"` | operator practice (see role files) | 6 (live-install pollution) |
| `require_binary(name, label=...)` / `require_docker_daemon(label=...)` / `BinaryGuard.teardown()` | `team/tests/fixtures/binary_guard.py` | host portability: an external binary or container daemon the host lacks |
| `build_scrubbed_env(home_dir=..., extra_path_dirs=..., lang=..., extra_env=...)` | `team/tests/fixtures/scrubbed_subprocess_env.py` | environment-coupled fixtures (test-authoring-guidelines anti-pattern 2): any test that launches a subprocess and needs its environment decided by the tree, not by the invoking shell. Reach for it whenever the test asserts against what the subprocess produced — most of all when the assertion is a comparison against a committed golden, which is the pairing `lint_test_anti_patterns.py` flags as `AP7`. It builds `PATH`/`HOME`/`LANG` from an explicit set and layers case-specific values on top; it never merges `os.environ`, carrying only the test run's own scratch root `PGAI_TEST_TEMP_PARENT` when that is set |
| `build_synthetic_kanban_root` / `scrubbed_wake_env` / `run_wake_entrypoint` / `make_foreign_cwd` | `team/tests/integration/wake_entrypoint_acceptance_harness.py` | 1, 5 and 6 at the acceptance layer: the real entry point, foreign cwd, rebuilt environment. `scrubbed_wake_env` is the wake-specific layer built on top of `build_scrubbed_env` above. |

The rule each of those helpers exists to satisfy is in `docs/test-authoring-guidelines.md`, not here.

The three subprocess-facing helpers divide cleanly, and picking the wrong one is the common mistake. `binary_guard` decides whether the subprocess can run at all on this host. `build_scrubbed_env` decides what that subprocess can *see* once it does — it is the general builder, and the one a new test reaches for. `scrubbed_wake_env` is not an alternative to it but a caller of it: the wake-entrypoint-specific layer that adds the stub-provider PATH entry and the synthetic kanban root the real entry point needs, so reach for it only when the subprocess under test is the wake entry point. `docs/inherited-environment-exposure-survey.md` records how widely the inherited-environment shape the builder replaces still appears across `team/tests/`, and why converting all of it is not the intended follow-up.

Modes 1 and 6 have no dedicated Python fixture: mode 1 is solved by invoking the real bash script under its real strict mode (optionally with the `log_stub.py` fragment injected), and mode 6 is solved by always routing state-mutating scripts through a throwaway temp root or the test runners.

## Which check answers "did agent behaviour change"

`team/scripts/harness/helloworld-flow-check.sh`.

**The question it answers.** Does the shipped `team/demos/helloworld-demo` flow — decompose, CODER, verify, ship — still produce the same outcomes it produced before this change?

**How to run it.** One command from the repo root. No `projects.cfg` edit, no registered `pgai-helloworld` project, nothing read or written under the live install:

```bash
bash team/scripts/harness/helloworld-flow-check.sh --compare "$(mktemp -d)"
```

Exit 0 means the run matched the golden; exit 1 means it diverged and the printed diff names the outcome file; exit 2 is an invocation error or a flow that failed before any outcome existed. A bare invocation with no flags runs the same flow and prints a per-stage pass/fail summary without writing captures. Every run builds its own throwaway kanban root under `$PGAI_AGENT_KANBAN_TEMP_DIR`, so consecutive runs never collide and need no cleanup.

**Where the golden lives.** `team/tests/fixtures/helloworld-flow/` — `decompose.txt`, `verify.txt`, `ship.txt`. `team/tests/integration/test_helloworld_flow_harness.py` runs the compare inside the integration suite, so a divergence fails the suite as well as the ad-hoc command.

**What it covers, and what it does not.** It covers what the pipeline *produces*: the count, role, and slug of the tickets `pm_materialize.py` materializes; the verdict of the intake doc's own acceptance commands; the release tag `cm/release.sh` cuts. The CM legs are real production scripts, not simulations.

It invokes no model. The harness performs the CODER and TESTER legs itself — writing the `hello.py` / `test_hello.py` content the intake doc already fixes, and running the intake's acceptance commands directly — rather than dispatching through a role prompt, because a live model on a suite path would be slow and non-deterministic. That bounds the claim. A green run says the engine still turns the crank the same way; it does not say a role file still tells its agent everything that agent needed. **A rewritten role file that quietly drops a procedure is not caught here.**

**It is not `engine-behavior-baseline.sh`.** That harness is kept, not superseded, and answers a narrower question: did three operator-facing *render* surfaces — the dashboard queue render, wake-log line shapes, the CM ship-summary text — change byte-for-byte, captured from synthetic single-step fixtures. `helloworld-flow-check.sh` exercises none of those three surfaces, and `engine-behavior-baseline.sh` runs no end-to-end flow. Both scripts' headers state this resolution. If a successor ever captures the render surfaces too, retire `engine-behavior-baseline.sh` at that point rather than letting the overlap re-open.

## Which check answers "does the kanban still install and run in every setup"

`team/scripts/harness/setup-matrix-check.sh`.

**What it covers.** Every other check runs in one setup: one install, no space in any path, a terminal, the shell and cron seeing the same `PATH`, a current `python3`. The setup matrix installs the kanban from the checkout into twelve throwaway setups ("cells") — `plain`, `space-in-root`, `two-installs`, `root-option`, `foreign-cwd`, `no-terminal`, `cron-path`, `old-python`, `commented-settings`, `project-variants`, `container-commands`, `upgrade-from-public` — and runs the same probe list of real commands in each: create a project, intake, one PM wake up to the provider call, the read verbs, cleanup, halt and unhalt, the dashboard. Each cell adds its own assertions. Provider tools, container engines and `crontab` are stubs inside the cell, so it calls no model, makes no network call, starts no container, and writes nothing outside its scratch folder. The kanban's own deep-verify hook runs it on every run.

**How to run it.** From a checkout's root, never from inside the live kanban root:

```bash
bash team/scripts/harness/setup-matrix-check.sh                              # every cell
bash team/scripts/harness/setup-matrix-check.sh --cell space-in-root --keep  # one cell, scratch folder kept
```

It prints `PASS`, `FAIL` (with the first failing probe and the cell's log) or `SKIPPED` per cell, then a summary. A full run installs the kanban at least once per cell, so start it through `run-detached.sh`. Flags, output and exit codes: `docs/operator-commands.md`, "setup-matrix-check".

**How to add a cell.** Define one function per cell in a cell-group file, `team/scripts/harness/lib/setup-matrix-cells-<group>.sh`: it adjusts the cell before its install (the variables `lib/setup-matrix-cell.sh` says "A cell may change"), runs `setup_matrix_probe_install` and `setup_matrix_probe_list`, then adds its own assertions. Register it with `setup_matrix_register_cell <name> <function> "<setup>"`. The plain cell's file, `setup-matrix-cells-plain.sh`, is the pattern. A new group file goes into `SETUP_MATRIX_CELL_LIBS` in the harness, and every new cell is listed under "Cells" in its `--help`. `team/tests/integration/test_setup_matrix_check.py` is the harness's own test.

## The slow tier and the integration level

**The `slow` marker.** `@pytest.mark.slow`, registered in `team/pyproject.toml`, marks a test too costly for every release candidate's gated run. Both gated runners deselect it by default (`-m "not quarantine and not slow"`, `--files` runs included). Each file that holds slow tests keeps representative cases in the default run and says beside them which cases stay and what they cover (`tests/integration/test_rc_lifecycle.py`, `tests/integration/test_wake_driver_codegraph_dispatch.py`).

**The integration runner's two flags.**

```bash
bash team/scripts/run-integration-tests.sh --full     # certification run, slow tier included (-m "not quarantine")
bash team/scripts/run-integration-tests.sh --count    # collection only: prints how many tests the selection holds
```

`--files <path> --full` runs a named file's slow tests too, and `--count --full` counts the whole suite. `--full --quarantined` is a usage error. A `--full` result and a default result never reuse each other's green-ledger record.

**The three levels.** `[testing] integration_tests` in a project's `project.cfg` decides what `run-gated-suites.sh` runs:

| Level | What runs |
|---|---|
| `off` | Unit tests only, with the whole worker budget; the integration suite is not run. |
| `standard` | The default: both suites, integration without the slow tier. |
| `full` | Both suites, integration with `--full` — the level for the verification before a public release. |

`--integration off|standard|full` on the command line outranks `PGAI_INTEGRATION_TESTS`, which outranks the project's key. A value outside the three reads `standard` with one warning. No level changes an exit code.

**The level record.** Each `run-gated-suites.sh` run writes `<level> <not-run count>` to `integration.level` in its output directory (and, when `PGAI_TASKS_DIR` and `PGAI_TASK_ID` name an existing task folder, to its `artifacts/integration-level.txt`), and prints `Integration tests: level ...` before its `Gated suites: ...` line. `cm/release.sh` copies it into the per-RC JSON as `integration_tests` and prints `Verification: integration tests at level <level>, <N> not run.` in its closing summary. It is a record, never a gate; `docs/cm-release-reference.md`, "The integration test level in full", has the details.

## Verification

When TESTER verifies an RC, it cross-references whether the tests under review actually exercise the breaking condition rather than a mocked-away proxy. The fidelity checklist lives in `roles/TESTER.md` — see that file for the verification questions TESTER applies. If a test in this repository violates a convention above without a documented exception, TESTER should flag it as a gap. Authors of new tests: reach for the helper before reaching for a custom mock.
