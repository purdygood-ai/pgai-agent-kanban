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

**Helper.** `run_bash` in `team/tests/unit/shell_harness.py` runs the real script, or sources a real library and calls one function. For a faithful `log()` injection inside that script, use `make_log_stub_fragment` from `team/tests/fixtures/log_stub.py`.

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

**Convention.** Before running any script that writes under `$KANBAN_ROOT` — `create-project.sh`, `add-project.sh`, `remove-project.sh`, or a test file invoked directly rather than via `scripts/run-unit-tests.sh` or `scripts/run-integration-tests.sh` — run it through `scripts/sandbox-run.sh`, which makes a throwaway root and removes every inherited live name. Repointing `PGAI_AGENT_KANBAN_ROOT_PATH` alone while a wake's live names are inherited is refused (`env.live_path_mismatch`). The harness sandbox does not extend to ad-hoc invocations; you must extend it yourself for every manual run.

```bash
S="$(scripts/sandbox-run.sh --new)"
scripts/sandbox-run.sh --root "$S" -- scripts/create-project.sh --project foo
```

**Helper.** None — this is operator discipline, not a fixture. The role-file clauses in `roles/CODER.md` and `roles/TESTER.md` encode it; the optional `is_self_build` defensive guard in `create-project.sh` is belt-and-suspenders, not a substitute. Always route through the test runners; reach for the `sandbox-run.sh` pattern above when you cannot.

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

The rows down to the stub provider are the shared fixtures rule W-23 of `team/tests/rules/README.md` names, with `run_bash` first: most tests start there. A name marked "fixture" is a test argument in every file under `team/tests/unit/`, at any depth; the others are imported, as `from tests.fixtures.<file> import <name>` (`run_bash` from `tests.unit.shell_harness`). The last column says what a helper is for, or which failure mode above it closes, and shows one use.

| Helper | File | What it is for, with an example |
| --- | --- | --- |
| `run_bash(tmp_path, script, base_env=..., extra_env=...)` | `team/tests/unit/shell_harness.py` | 1 (strict-mode bash): source a bash library and call one function, or run a script, from `team/`; returns `stdout`, `stderr` and `returncode`. When its time limit fires, every process the script started is ended before `TimeoutExpired` is raised. Example: `run_bash(tmp_path, "source scripts/lib/semver.sh && semver_gt v1.10.0 v1.9.0").returncode == 0` |
| `build_scrubbed_env(home_dir=..., extra_path_dirs=..., lang=..., extra_env=...)` | `team/tests/fixtures/scrubbed_subprocess_env.py` | environment-coupled fixtures (test-authoring-guidelines anti-pattern 2): any test that launches a subprocess and needs its environment decided by the tree, not by the invoking shell. Reach for it whenever the test asserts against what the subprocess produced — most of all when the assertion is a comparison against a committed golden, which is the pairing `lint_test_anti_patterns.py` flags as `AP7`. It builds `PATH`/`HOME`/`LANG` from an explicit set and layers case-specific values on top; it never merges `os.environ`, carrying only the test run's own scratch root `PGAI_TEST_TEMP_PARENT` when that is set. Example: `run_bash(tmp_path, script, base_env=build_scrubbed_env(home_dir=tmp_path))` |
| `build_two_project_root(parent)` / `two_project_root` fixture / `add_registered_project(root, name)` | `team/tests/fixtures/two_project.py` | 3 (multi-project): a kanban root with several projects. Example: `add_registered_project(two_project_root, "third")` |
| `build_dashboard_project_root(parent, project_name=..., dev_tree_mode=...)` | `team/tests/fixtures/dashboard_render_fixture.py` | A kanban root with one project and the installed Python package. Example: `build_dashboard_project_root(tmp_path, project_name="demo", dev_tree_mode="unconfigured").kanban_root` |
| `recording_shims` fixture | `team/tests/fixtures/recording_shims.py` | A stand-in for a command the code calls, on `PATH` or at a path of the test's tree, that records each call. Example: `gh = recording_shims.add("gh", stdout="ok")`, put `recording_shims.bin_dir` in `extra_path_dirs`, then `gh.calls == [["pr", "list"]]` |
| `private_tmux` fixture | `team/tests/fixtures/private_tmux.py` | A tmux server on the test's own socket, gone at teardown; `run` gives it a home inside the test's folder and no `HISTFILE`. Example: `private_tmux.new_session("board", width=120, height=40)`, then `private_tmux.run("list-panes", "-t", "board")` |
| `throwaway_repo` fixture | `team/tests/fixtures/throwaway_repo.py` | A git repository with a bare remote, both in `tmp_path`. Example: `throwaway_repo.commit("a.txt", "text")`, then `throwaway_repo.git("push", "origin", "ai_main")`; `throwaway_repo.post_checkout_hook(log, 1)` gives it a hook that writes a line per run and exits 1 |
| `wait_until(condition, limit=..., what=...)` | `team/tests/fixtures/deadline_wait.py` | The deadline wait, in place of every fixed sleep. Example: `wait_until(lambda: marker.exists(), what="the marker file")` |
| `process_holder` fixture | `team/tests/fixtures/process_holder.py` | A process that stays alive for the test, or a pid that is dead. Example: `owner = process_holder.start()`, then `owner.pid`; `process_holder.dead_pid()` |
| `fixed_clock` fixture | `team/tests/fixtures/fixed_clock.py` | One instant that stands still. Example: `fixed_clock.now` as the `now` argument, `fixed_clock.freeze(module)` for Python that reads the clock itself, `extra_env=fixed_clock.env` for bash |
| `install_claude_provider_stub(bin_dir, control_dir)` / `set_stub_mode` / `call_count` / `call_prompt` | `team/tests/fixtures/claude_provider_stub.py` | The stub provider, in place of the real CLI. Example: `install_claude_provider_stub(tmp_path / "bin", tmp_path / "control")`, put `tmp_path / "bin"` in `extra_path_dirs`, then `call_count(tmp_path / "control") == 1` |
| `install_codex_provider_stub(bin_dir, control_dir)` | `team/tests/fixtures/codex_provider_stub.py` | The same for the other provider, driven by the same `set_stub_mode`, `call_count` and `call_prompt`. Example: `install_codex_provider_stub(tmp_path / "bin", tmp_path / "control")` |
| `build_installed_root(parent)` / `installed_root` fixture | `team/tests/fixtures/installed_root.py` | 2 (installed tree); supports 5 (fresh-install env case) |
| `ArchiveSandbox(parent, ...)` / `build_acceptance_scenario(parent)` | `team/tests/fixtures/archive_sandbox.py` | 6 (live-install pollution) for archive tests: a sandbox root whose bugs, priorities, requirements, tasks, queue lines and training logs are written in the live on-disk shapes, plus `snapshot()` to prove a step changed nothing. Every archive test (plan, move, restore, archive-reading fallbacks) builds its before-state here and hands `sandbox.root` to the code under test explicitly |
| `make_log_stub_fragment(log_file)` / `log_stub_fragment` fixture / `LogStubCapture` | `team/tests/fixtures/log_stub.py` | 4 (faithful primitive stub); supports 1 (inject inside real strict-mode bash) |
| `monkeypatch` + `_block_live_kanban_writes` autouse fixture in `team/tests/conftest.py` | `team/tests/conftest.py` | 5 (env-var resolution); enforces in-harness sandbox for all six modes |
| `S="$(scripts/sandbox-run.sh --new)"`, then `scripts/sandbox-run.sh --root "$S" -- COMMAND` | `team/scripts/sandbox-run.sh` | 6 (live-install pollution) |
| `require_binary(name, label=...)` / `require_docker_daemon(label=...)` / `BinaryGuard.teardown()` | `team/tests/fixtures/binary_guard.py` | host portability: an external binary or container daemon the host lacks |
| `real_command(name)` / `wake_git_guard` fixture | `team/tests/fixtures/real_command.py` | The real command a stand-in hands over to, never a bare PATH lookup: for `git` it is git's own binary, past the git guard a wake puts first on PATH; any other name is the PATH lookup. `wake_git_guard` gives a test that wake PATH. Example: `recording_shims.add("git", body=f'exec {shlex.quote(real_command("git"))} "$@"')` |
| `build_synthetic_kanban_root` / `scrubbed_wake_env` / `run_wake_entrypoint` / `make_foreign_cwd` | `team/tests/integration/wake_entrypoint_acceptance_harness.py` | 1, 5 and 6 at the acceptance layer: the real entry point, foreign cwd, rebuilt environment. `scrubbed_wake_env` is the wake-specific layer built on top of `build_scrubbed_env` above. |
| `Lane(root, work)` / `PmLane(root, work)` | `team/tests/fixtures/chain_lane.py` | The real project chain with stand-in task stages, for which tasks a batch gives to an agent and what stops it. Example: `lane.add_task(TASK)`, `lane.run("run_project_chain project-a")`, then `lane.dispatched` |
| `write_tree` / `set_codegraph` / `snapshot` | `team/tests/fixtures/codegraph_checkout.py` | The files a code graph is built from, the ``[codegraph]`` section that steers the build, and a before/after picture of a checkout the graph may only read. |
| `Lane` | `team/tests/fixtures/coder_queue_lane.py` | One project's CODER queue, and bash run the way a wake's chain runs it: the wake's own libraries loaded for that project, under the wake's strict mode. |
| `configured_rc(tmp_path, repo, *cfg_lines, registered=True)` / `record_remote_contacts(shims, repo)` | `team/tests/fixtures/configured_rc.py` | A project with v1.4.0 open whose `project.cfg` holds the lines the test gives, for Python that ships, cancels or unwinds it. Example: `configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")`; after `record_remote_contacts(recording_shims, throwaway_repo)` each fetch or push is one entry of `recording_shims.calls` |
| `Host` | `team/tests/fixtures/container_host.py` | One host for the tests of the container commands: a home, a kanban root, a temp root and a fake container engine (fake_container_engine.py), with ``container-up.sh`` run on it. |
| `Host` / `build_host` / `host_fixture` fixture | `team/tests/fixtures/dashboard_host.py` | One host of a test's own for the dashboard's session scripts (create.sh, attach.sh, detach.sh, kill.sh): a private tmux server, recording shims before it on PATH, and one install with the project ``demo``. |
| `section` / `Lane` / `lane` fixture / `write_bundle` / `bundled` / `refusals` | `team/tests/fixtures/discovery_lane.py` | One idle project whose discovery steps a test runs by name. |
| `Dispatch(root, work, shims)` | `team/tests/fixtures/dispatch_root.py` | Queued tasks and the wake of one role with its real libraries, for a stage of one task's dispatch. Example: `status = dispatch.add_task(TASK, readme={"Role": ""})`, then `dispatch.run("process_one_task")` |
| `tree` | `team/tests/fixtures/file_tree.py` | Everything below a folder as one value, to show that a script changed nothing there, or exactly what it added. |
| `GitLane(root, work, shims, repo, source=...)` / `SETUP` | `team/tests/fixtures/git_lane.py` | A `Dispatch` whose project has a throwaway repository as its dev tree, for the branch and checkout a dispatch gives. Example: `lane.add_git_task(TASK)`, then `[worktree] = lane.dispatch(TASK)` and `lane.head(worktree)` |
| `make_installer_box(base)` / `build_source_tree(tree, version)` / `build_existing_install(box, version)` / `scheduler_box_factory` fixture | `team/tests/fixtures/installer_box.py` | One run of `install.sh` or `upgrade.sh` with its own root, home, temp root and crontab. Example: `box = make_installer_box(tmp_path / "box")`, `build_existing_install(box, "v1.0.0")`, then `box.run(f"bash {tree}/install.sh --force")` |
| `cli_that_keeps_its_record(record, seen)` | `team/tests/fixtures/liveness_record_cli.py` | The body of a CLI stand-in that copies the liveness record of its own dispatch. Example: `recording_shims.add("claude", at=tmp_path / "bin/claude", body=cli_that_keeps_its_record(record, seen))` |
| `LogPane` | `team/tests/fixtures/log_pane.py` | The dashboard's merged log pane (scripts/dashboard/logs.sh) running over an empty kanban root, on a terminal of the test's own, and what it has shown. |
| `OpenLane` / `lane` fixture | `team/tests/fixtures/open_lane.py` | A project "demo" with no RC open, for a test of open-rc.sh: its dev tree pushes to a bare remote, and every step of an open can be made to fail or be met by a signal. |
| `OpenRc` / `open_rc` fixture | `team/tests/fixtures/open_rc.py` | A project with a release candidate open, for a script that ends one: branch ``ai_rc/v1.1.0`` here and on the remote, the RC fields of release-state.md and the per-RC record. |
| `Ticket` / `Lane` / `lane` fixture / `work` / `release_plan` | `team/tests/fixtures/plan_lane.py` | One project of a kanban root, and the PM materializer run on it in this process: what a plan becomes on disk, read back as tickets. |
| `is_alive(pid) -> bool` | `team/tests/fixtures/process_liveness.py` | Whether a process still runs; one that has ended but is not yet collected (a zombie) does not. `wait_until(lambda: not is_alive(job), what="the job's end")` |
| `use_dev_tree` | `team/tests/fixtures/project_dev_tree.py` | Give a project of the ``two_project_root`` fixture a dev tree of its own. |
| `run_project_script` / `read_ini` / `settings` | `team/tests/fixtures/project_scripts.py` | Run one of the scripts that create, register, export, import or remove a project, and read the configuration files they write. |
| `build_read_board(parent, dev_tree)` / `get_requests(client)` | `team/tests/fixtures/read_board.py` | A root on which every GET route finds something to read, and at least one request per route. Example: `for url, query in get_requests(client): client.get(url, params=query)` |
| `sandbox` fixture / `add_fix_task(sandbox, number, item, state, version)` / `status_of(item)` / `fixed_in(bug)` / `set_fixed_in(bug, value)` | `team/tests/fixtures/release_items.py` | The bugs and priorities a release closes and stamps, in an `ArchiveSandbox`. Import `sandbox` by name. Example: `add_fix_task(sandbox, 1, bug, "DONE", "v1.4.0")`, then `status_of(bug) == "done"` |
| `lane` (fixture) -> `ReleaseLane`; `.run(script, push=False, **variables)` | `team/tests/fixtures/release_lane.py` | One stage of `scripts/lib/cm/release_*.sh` in the shell `release.sh` gives it, on a project with an open RC: `lane.run("cm_release_squash_to_main")` |
| `squashed` (fixture, import `lane` too) -> `Squashed`; `.finalize(pre_tag=, resolve=, post_tag=, stubs=, push=)` | `team/tests/fixtures/release_lane.py` | The same lane with the release commit on main and no tag: `squashed.finalize(pre_tag="exit 3")` |
| `ready_to_tag` (fixture, import `lane` too); `run_releases(lane, script, setup=":", push=False)`; `set_active_rc(lane, version)` | `team/tests/fixtures/release_reruns.py` | A release killed at a step after its tag and run again: `run_releases(ready_to_tag, "KILL_AT=auto-push; first_run; KILL_AT=; run_again")` |
| `register_lane(lane)`; `run_release(tmp_path, lane, *flags)`; `lane_files(lane)` | `team/tests/fixtures/release_script.py` | The real `release.sh` on a lane of `ship_policy_sandbox.py`, and proof that it wrote nothing: `run_release(tmp_path, lane, "--decide-only")` |
| `hold_lock(process_holder, tmp_path, lock, holder=..., op=..., task=...)` / `lock_env(tmp_path, lock)` | `team/tests/fixtures/repo_wake_lock.py` | Another live process that holds a lock, taken with the shipped library; `lock_env` is the environment of a process that takes it. Example: `owner = hold_lock(process_holder, tmp_path, repo_lock(two_project_root))` |
| `run_wake(root, tmp_path, script, **extra_env)` / `repo_lock(root, project="project-a")` | `team/tests/fixtures/repo_wake_lock.py` | Bash lines run as a wake that wants the project's repo lock, on a clock that moves only when the wake pauses. Example: `run_wake(two_project_root, tmp_path, "take project-a", LOCK_WAIT_SECONDS="30")` prints `pause=` and `taken=` lines |
| `add_task` / `snapshot` / `run_report` | `team/tests/fixtures/report_command.py` | A kanban root for the report commands (``cost-report.sh``, ``agent-timing.sh``, ``metrics-report.sh``), the run of one of them, and what it left on disk. |
| `build_runner_checkout(base, repo, suite)` / `sample_test(name, body, mark)` | `team/tests/fixtures/runner_checkout.py` | A small checkout with the real `unit` or `integration` runner, stand-in lints and its own kanban and temp roots. Example: `checkout = build_runner_checkout(tmp_path / "c", tmp_path / "c/repo", "unit")`, then `checkout.run("--files", checkout.sample("a", sample_test("a"))).returncode == 0` and `checkout.ran == {"a"}` |
| `build_certified_checkout(throwaway_repo_template, base, suite)` | `team/tests/fixtures/runner_checkout.py` | The same, committed, after one green certification run; `restore()` puts ledger and commit back, so one build serves a module. Example: `certified.checkout.run("--reuse-if-green").returncode == 0` |
| `serve(root, monkeypatch)` / `answer_for(root, monkeypatch)` | `team/tests/fixtures/served_root.py` | The operator API in this process on a kanban root of the test; `answer_for` moves an open client to another root. Example: `serve(two_project_root, monkeypatch).get("/projects")` |
| `section(path, name)` / `field(path, name, key)` / `block_record(resume)` | `team/tests/fixtures/status_sections.py` | Read one section, or one `key: value` line of it, from a status.md or README.md; the text of a Block Record to put in one. Example: `assert field(status, "Block Record", "reason_code") == "missing_readme"` |
| `snapshot(folder)` / `changes(before, after)` | `team/tests/fixtures/tree_snapshot.py` | What a run changed on disk. Example: `before = snapshot(root)`, run, then `assert changes(before, snapshot(root)) == []` |
| `firing_line` / `Firing` | `team/tests/fixtures/wake_batch_firing.py` | An idle install with one project, and firings of the real ``wake-batch.sh`` on it. The provider is the stub, and a firing that reaches it fails the test. |
| `WakeTask(root, work, role=..., provider=..., readme=...)` | `team/tests/fixtures/wake_task.py` | One queued task with the stub provider CLI, for what surrounds one provider call. Example: `task.call_provider("Do the task.\n")`, or `task.run("whole_task")`, then `task.section("State")` |

The rule each of those helpers exists to satisfy is in `docs/test-authoring-guidelines.md`, not here.

The three subprocess-facing helpers divide cleanly, and picking the wrong one is the common mistake. `binary_guard` decides whether the subprocess can run at all on this host. `build_scrubbed_env` decides what that subprocess can *see* once it does — it is the general builder, and the one a new test reaches for. `scrubbed_wake_env` is not an alternative to it but a caller of it: the wake-entrypoint-specific layer that adds the stub-provider PATH entry and the synthetic kanban root the real entry point needs, so reach for it only when the subprocess under test is the wake entry point. `docs/inherited-environment-exposure-survey.md` gives the commands that measure how widely the inherited-environment shape the builder replaces still appears across `team/tests/`, and why converting all of it is not the intended follow-up.

Modes 1 and 6 have no dedicated fixture: mode 1 is solved by invoking the real bash script under its real strict mode, with `run_bash` (optionally with the `log_stub.py` fragment injected), and mode 6 is solved by always routing state-mutating scripts through `sandbox-run.sh` or the test runners.

## Rules and the suite map

`team/tests/rules/` says what the product must do, one area file per area and one rule per row, and its `README.md` says how a unit test is written and where it goes. Where that README and another test doc differ, the README comes first.

The suite map ties source files, test files and rules together. Run it from `team/`, as `python3 -m pgai_agent_kanban.testing.suite_map` with one of:

- `test-for` and source paths, relative to the repository root: the test file of each, `present` or `missing`.
- `source-for` and test file paths: the source file each one tests, or `-`.
- `check`: what is out of place (a test with no rule, a test file with no source file) and one line per area. It exits 0 whatever it lists.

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
