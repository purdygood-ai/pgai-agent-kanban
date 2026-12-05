# Hello World demo — the smallest release workflow run

The smallest proof the pipeline works: drop in a one-goal requirements doc, let
the chain run, then find a tagged `v0.1.0` in your local repo and a
`hello.py` that prints exactly `Hello, World!`. No game engine, no dependencies,
no ceremony — just the pipeline's release workflow running end-to-end on the
smallest imaginable Python program.

Experienced engineers: you'll understand every step before you finish reading.
Want the full tour with bugs, priorities, and multi-release arcs? See
[team/demos/chomp-man-demo/README.md](../chomp-man-demo/README.md).

---

## Just checking the flow still works?

If you don't want the hands-on tour — you only want to know whether the pipeline
still produces what it produced before — one command runs this same demo end to
end against a throwaway, self-registering project root. No scratch repo, no
`create-project.sh`, no `projects.cfg` edit, and nothing read or written under
your live kanban root:

<!-- doc-lint: skip — team/ is a relative path requiring the repo root as cwd; harness runs from an ephemeral tempdir where team/ does not exist -->
```bash
bash team/scripts/harness/helloworld-flow-check.sh
```

It prints a pass/fail line for each of the decompose, verify, and ship stages.
Add `--compare "$(mktemp -d)"` to diff the run against the committed golden
outcomes under `team/tests/fixtures/helloworld-flow/` instead. What that check
covers — and what it deliberately does not — is in
[team/TESTING.md](../../TESTING.md).

Everything below is the real hands-on demo: your own scratch repo, your own
registered project, the chain running on cron. The command above is a fast
regression check, not a substitute for running it yourself.

---

## Setup (once)

**Prerequisite: pytest.** The demo's tests, and its Verify step below, run
`python3 -m pytest`. Install it for the `python3` the wakes run (the one
`shell-env` puts first on `PATH`), then check that it answers:

<!-- doc-lint: skip — installs a package into the operator's Python; the harness must not change the host -->
```bash
python3 -m pip install 'pytest>=7' --break-system-packages   # drop the flag inside a venv
python3 -m pytest --version
```

Run every command below from the kanban root. Nothing needs exporting first:
`install.sh` wrote a `shell-env` in the root, and each script under `scripts/`
reads the root from it. Open a shell and change into the root:

<!-- doc-lint: skip — changes into the live kanban root, which the harness tempdir does not provide -->
```bash
cd "${PGAI_AGENT_KANBAN_ROOT_PATH:-$HOME/pgai_agent_kanban}"
```

That is `install.sh`'s default root, `~/pgai_agent_kanban`, unless you exported
another one. In a new shell, run it again before you continue.

### 1. Make a local scratch repo

The chain needs a git repo to build `hello.py` into. The block below refuses
rather than acts when `~/pgai-helloworld-src` is already inside a git
repository, and binds every git command to that path with `git -C` instead of
relying on your current directory — so the empty first commit can only ever
land in a scratch repo this block created itself, never in whatever checkout
you were standing in. `git rev-parse --git-dir` succeeds whether a directory
*is* a repo or merely sits inside one, so the one check covers both shapes.

<!-- doc-lint: skip — multi-line `if` guard; the harness executes fenced commands one line at a time in separate subshells, which would split the refusal check from the commit it protects -->
```bash
mkdir -p ~/pgai-helloworld-src
if git -C ~/pgai-helloworld-src rev-parse --git-dir >/dev/null 2>&1; then
  echo "refusing: ~/pgai-helloworld-src is already inside a git repository"
  echo "pick a fresh, empty directory for the scratch repo instead"
else
  git -C ~/pgai-helloworld-src init
  git -C ~/pgai-helloworld-src commit --allow-empty -m "initial empty commit"
  git -C ~/pgai-helloworld-src branch ai_main
fi
```

The last line creates `ai_main`, the branch the first release is cut from
(step 3 sets `branch_prefix = ai_`). A project that does not push has nothing
else that creates it.

If it refuses, no repo was created — choose another path, change every
`~/pgai-helloworld-src` in the block to match, and run it again.

### 2. Create the project

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/create-project.sh --project pgai-helloworld --workflow-type release
```

### 3. Wire the project to your scratch repo (edit project.cfg)

<!-- doc-lint: skip — interactive editor invocation ($EDITOR) in a non-TTY environment; harness cannot open an interactive editing session -->
```bash
$EDITOR projects/pgai-helloworld/project.cfg
#   set:  push_to_remote = false                            (local-only — never push)
#   set:  branch_prefix = ai_                               (isolate the AI's branches)
#   set:  dev_tree_path = /home/<you>/pgai-helloworld-src   (your scratch repo)
#   set:  git_repo_url =                                    (leave empty — local only)
```

`branch_prefix = ai_` keeps the chain's branches and tags in their own lane.
`push_to_remote = false` keeps everything local — real commits, real tags, no remote.

### 4. Fill in the project README

`create-project.sh` wrote `projects/pgai-helloworld/README.md` with `<...>`
placeholders. Every agent reads that file on every task, and OVERWATCH writes
an operator-inbox entry while a placeholder is left in it. Replace it with
this project's facts:

<!-- doc-lint: skip — multi-line heredoc; the harness executes fenced commands one line at a time, and the target is a live project directory -->
```bash
cat > projects/pgai-helloworld/README.md <<'EOF'
# Project: pgai-helloworld

The hello-world demo project. Agents read this after their role file and before the task README.

## Identity

| Setting | Value |
|---|---|
| Dev tree | `~/pgai-helloworld-src` (tasks run in isolated worktrees of it) |
| Branch prefix | `ai_` — `ai_main`, `ai_rc/vX.Y.Z`, tags `ai_vX.Y.Z` |
| Remote | none — `push_to_remote = false`; every release stays local |
| Workflow | `release` |
| Orientation | none — the repository holds only `hello.py` and `test_hello.py` |

## Tests

- **Targeted run (CODER/WRITER):** `python3 -m pytest test_hello.py -v`
- **Certification (TESTER):** `python3 -m pytest -v` — one command covers every test at every integration level.
- **Never:** install packages, reach the network, or write outside the repository.

## Coding standard and checks

- **Coding standard:** Python 3.12, standard library only; match the existing code.
- **Pre-merge checks:** `python3 -m py_compile hello.py test_hello.py`; a failure blocks the merge.
- **Contracts:** none.

## Release notes

CM writes `release-notes/vX.Y.Z.md` in the repository at release time; feature tickets do not edit it.
EOF
```

---

## Run it

Deposit the intake doc once and let the chain do the rest:

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-helloworld \
  --file demos/helloworld-demo/intake/v0.1.0-helloworld.md
```

Then watch the dashboard (or `scripts/kanban-status.sh`). PM decomposes, CODER
builds on an `ai_rc/v0.1.0` branch, TESTER verifies, CM tags the release.

---

## Expected Outcome

When the chain has finished, it will have tagged `ai_v0.1.0` in your
scratch repo and written a `hello.py` that prints exactly `Hello, World!`.

---

## Verify

Three commands confirm everything shipped correctly:

<!-- doc-lint: skip — python3 hello.py requires the file to exist in cwd; the file is built by the demo chain in the scratch repo, not in the harness tempdir -->
```bash
cd ~/pgai-helloworld-src
python3 hello.py
python3 -m pytest test_hello.py -v
git tag | grep ai_v0.1.0
```

Expected output: `Hello, World!` on the first command, all tests passing on the
second, and `ai_v0.1.0` on the third.

---

## Cleanup

Verify left you in the scratch repo, so change back into the kanban root first:

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
cd "${PGAI_AGENT_KANBAN_ROOT_PATH:-$HOME/pgai_agent_kanban}"
scripts/remove-project.sh --project pgai-helloworld
```

Then delete the scratch repo:

<!-- doc-lint: skip — rm -rf targets a user home directory path that does not exist in the harness tempdir; skip to avoid accidental deletion in a harness run -->
```bash
rm -rf ~/pgai-helloworld-src
```

---

For the full release workflow — multiple features, bugs, priorities, and a
multi-release arc — see
[team/demos/chomp-man-demo/README.md](../chomp-man-demo/README.md).
