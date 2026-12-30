# Dashboard

The dashboard is a read-only tmux session that renders the whole kanban — every registered project's queues, task states, wake logs, schedule, git state and token spend — across fourteen fixed windows plus one drill window per registered project. It reads state from disk and writes nothing back, so you can build it, kill it and rebuild it at any moment, including in the middle of a release.

If you have never seen the board, read this document in order: **Start the board** puts it on screen, **Window tour** is the map, and **The fourteen fixed windows and the per-project drill windows, one at a time** says what each window is for and when you would go there. The two windows a new operator actually lives in are window 0 (`main`) and window 1 (`operator`); the other twelve fixed windows, and the one drill window per registered project, are places you visit when you have a specific question.

Per-pane detail — which script populates each region of each window, and the exact command that reproduces that region's output outside tmux — is a separate reference, `DASHBOARD-PANES.md`, beside this file. Both that document and the window tour below are generated from the same machine-readable layout census, so neither can drift from the session the dashboard actually builds. `DASHBOARD-PANES.md` ships in the repository checkout and is not copied into an installed kanban root; read it from the checkout.

## Start the board

Nothing needs to be set, sourced, or already running. The dashboard scripts find their kanban root themselves — `--kanban-root`, an exported `PGAI_AGENT_KANBAN_ROOT_PATH` or `KANBAN_ROOT`, or else the `shell-env` of the install they live in — so running the install's own copy from its root is enough. The commands below use the variable only to name the install; type its path instead if you have not exported it.

<!-- doc-lint: skip — builds and attaches a live tmux session; requires a running tmux server and an interactive terminal the harness does not provide -->
```bash
cd "$PGAI_AGENT_KANBAN_ROOT_PATH"
scripts/dashboard/create.sh
```

Expected result: the session is built and your terminal is attached to it, showing window 0 — the header across the top, a live log tail in the middle, per-project progress below it, and a queues column down the right. Building the session takes a few seconds; panes that have no data yet render as empty tables rather than errors.

The rest of the lifecycle:

<!-- doc-lint: skip — each command acts on a live tmux session that exists only while the dashboard is running; the harness has no tmux server -->
```bash
scripts/dashboard/detach.sh     # leave it running, return to your shell
scripts/dashboard/attach.sh     # re-attach from any terminal on this host
scripts/dashboard/kill.sh       # tear the session down
```

`Ctrl-b d` detaches too — the standard tmux binding works exactly as it does in any other session. Switch windows with `Ctrl-b <number>` for windows 0 through 9, and `Ctrl-b '` then the number for windows 10 and above.

`Ctrl-b p` steps through the project drill windows. From window 0 it goes to the first drill window, from a drill window to the next one, and from the last drill window back to window 0; from any other window it goes to window 0. In a tmux session that is not a dashboard, `Ctrl-b p` keeps its tmux meaning, the previous window.

Killing the session destroys nothing. Every figure on the board is read from files under the kanban root, so a killed dashboard costs you the session and not one byte of kanban state. Kill it before an upgrade; rebuild it after.

### Two installs on one host

A dashboard belongs to the install that built it. `create.sh` stamps the session with its install's kanban root (the tmux option `@pgai_kanban_root`), and every pane, loop, hook and `Ctrl-b p` toggle runs with that install's root, `KANBAN_ROOT`, temp root and session name, whatever environment the tmux server started with. Two installs can therefore run dashboards on one tmux server, as long as their session names differ.

The session name is the first of: the script's `--session` flag, `PGAI_DASHBOARD_SESSION_NAME`, `session_name` under `[dashboard]` in the install's `kanban.cfg`, and the default `pgai-kanban-dashboard`. Two installs left on the default resolve the same name. `create.sh`, `attach.sh`, `detach.sh` and `kill.sh` each refuse a session stamped with another install's root: exit 1, error `dashboard_<script>.session_of_another_install` naming both roots, and the other dashboard is left as it is. The remedy names a session name for this install, to pass as `--session` or to set once as `session_name` in this install's `kanban.cfg`. A session with no stamp is treated as this install's.

## Window tour

Every window the tmux dashboard builds, in the order create.sh creates them, with its window id, name, pane count and variant. This table orients; it does not enumerate — for what populates each pane, see `DASHBOARD-PANES.md`.

<!-- CENSUS-GENERATED:BEGIN window-tour -->
<!-- generated by team/scripts/dashboard/generate_window_docs.py
     from team/config/dashboard_windows.census. Do not hand-edit
     between these markers; run 'python3 team/scripts/dashboard/
     generate_window_docs.py' (from the repo root) and commit the
     result instead. Per-pane detail lives in DASHBOARD-PANES.md;
     this list orients, it does not repeat that table. -->

| Window | Name | Panes | Variant |
|---|---|---|---|
| 0 | `main` | 4 | - |
| 1 | `operator` | 7 | merged |
| 1 | `operator` | 11 | split |
| 2 | `visibility` | 9 | - |
| 3 | `attention` | 1 | - |
| 4 | `schedule` | 2 | - |
| 5 | `git` | 2 | - |
| 6 | `metadata` | 1 | - |
| 7 | `rc-metrics` | 2 | - |
| 8 | `agent-metrics` | 2 | - |
| 9 | `logs` | 1 | - |
| 10 | `debug-logs` | 1 | - |
| 11 | `training-logs` | 1 | - |
| 12 | `terminal` | 2 | - |
| 13 | `human-review` | 2 | - |
| 14 | `drill-N` | 5 | release |
| 14 | `drill-N` | 2 | document |

<!-- CENSUS-GENERATED:END window-tour -->

Three things to read out of that table before moving on.

**The numbers are tmux window indices, not ordinals.** They start at 0, and they are literally what `tmux list-windows` reports — the session sets no base-index override. Window 7 is the eighth window and is reached with `Ctrl-b 7`.

**`drill-N` is a template, not a single window.** The last two rows describe one window shape with two mutually exclusive layouts, chosen per project by that project's workflow type. A real session creates one drill window per registered project, from index 14 upward: with three projects registered you get drill windows at 14, 15 and 16, each named `drill-N: <project>`. The census describes the per-window template; your install decides how many copies of it exist.

**The pane counts are exact.** A window whose pane count does not match what you see on screen is a bug worth reporting, not a layout preference — the counts here are generated from the same file the session builder reads.

## The fourteen fixed windows and the per-project drill windows, one at a time

What each window is for, in creation order. Everything here is orientation: the script behind each pane, and the standalone command that prints that pane's content without tmux, are in `DASHBOARD-PANES.md`.

**Window 0: `main`** — the overview, and where the session drops you. Framework version, clock and global HALT state across the top, followed by `STOP file: <path>` while the wake stop file exists; a live tail of the agent logs in the middle; per-project progress below it; a per-project queues column pinned to the right quarter of the window. If you look at one window while a release runs, look at this one.

**Window 1: `operator`** — the board with somewhere to type. Top left is the board: BUGS, PRIORITIES and REQUIREMENTS, then one AGENTS column listing every task in the PM, CODER, WRITER, TESTER and CM queues, grouped by project and newest first (row format in `DASHBOARD-PANES.md`, window 1). Under the board, and as wide as it, is a command-line shell that takes 15% of the window height and never fewer than three rows. On the far right is the workbench: a second, tall shell as high as the board and the command line together, for an assistant CLI or any other long-running interactive tool you want beside the board. Window 2's colour legend bar runs the full width along the bottom. Both shells open at the kanban root with the kanban environment already sourced. For a reminder of the common commands, run `scripts/dashboard/suggested-commands.sh` from the command line. This is the window to live in when your only terminal is an attach — over ssh, or inside a container.

The window opens with your cursor in the command-line pane. To move into the workbench, press `Ctrl-b` then the Right arrow: tmux's default pane-select key, and the workbench is the pane to the right of the command line. `Ctrl-b ;` takes you back to the pane you came from.

Both shells, and the shell of window 12 (`terminal`), use your normal shell history: the up arrow recalls your own earlier commands, and what you type there is saved to your history file as in any other terminal. The commands the dashboard itself types into a pane never reach your history file; each still ends with the comment `# pgai-agent-kanban-dashboard`, so you can tell it apart wherever it shows.

Three optional `[dashboard]` keys in `kanban.cfg` shape window 1, and leave window 2 untouched:

- `operator_board_agents` (default `merged`) — the board's columns. `merged` shows the one AGENTS column; `split` shows the PM, CODER, WRITER, TESTER and CM queues as five columns instead, the same eight-column board as window 2. Window 2 ignores the key.
- `operator_workbench_pct` (default `40`) — the workbench's width, a whole-number percent of the window width from 0 to 99. `0` disables the pane: the board and command line take the full width.
- `operator_workbench_min_cols` (default `160`) — the narrow-window guard. While the window is narrower than this many columns it shows no workbench, and the board keeps the full width. `0` turns the guard off. The guard has a second test that applies at any setting: there is no workbench wherever a board column would get fewer than 15 columns beside it.

An invalid value falls back to its default with one warning line naming the key. All three keys are read when `create.sh` builds the session. A running session keeps the values it was built with until you rebuild it with `kill.sh` and `create.sh`.

**Narrow windows.** The guard runs when `create.sh` builds the window, and again whenever the window changes size, for example when a client attaches from a terminal of another width or a terminal is resized. `create.sh` builds the session at 220 columns before attaching your terminal. When the guard leaves the workbench out at build time, `create.sh` prints one NOTICE line naming the width and why.

If a resize leaves the window too narrow, the workbench pane moves to a window of its own named `workbench`. Its shell keeps running there, and the board and command line take the full width. Once the window is wide enough again, the workbench moves back beside the board. A workbench that `create.sh` did not build is never added by a resize; to get one, rebuild the session at a width that fits. To work without the workbench at any width, set `operator_workbench_pct = 0` and rebuild.

**Window 2: `visibility`** — the eight-column board, BUGS, PRIORITIES and REQUIREMENTS then the PM, CODER, WRITER, TESTER and CM queues, read-only, with a colour legend along the bottom. No shell, nothing to type into. This is the display-on-a-second-monitor window: white items are pending, amber are active, red are blocked, magenta are waiting on an operator answer (needs-operator), green are settled (done, WONT-DO or duplicate), and a `↻` after an ID marks a carried item (see "Board status and WONT-DO" below). Each project keeps the colour it was given in the project registry.

**Window 3: `attention`** — a single pane listing the items that want a human, across every project. Under a `[PM:<mode>] [HALT:<state>]` line it prints, in order: tasks sitting in BLOCKED, with the reason each one recorded; tasks blocked by a transient provider error and queued for an automatic retry; WORKING tasks whose status has not changed for longer than `max_task_seconds`; quarantined intake files and files approaching quarantine; the active halt scopes, a project with a HALT and a HALT-AFTER listed under both, after one warning while a HALT-AFTER sits at the kanban root (it is ignored); requirements files whose target version is already live, which will never be picked up; bugs and priorities waiting at needs-operator; the OPERATOR INBOX block, each project's open inbox questions, newest first, with the command that lists them; pending approvals, the same gates the human-review window, the status line's `APPROVAL(N)` and `GET /approvals` show (a gate a canceled release retired is not pending); and OVERWATCH's recent sweep results: its TRANSIENT and needs-human entries, newest first and at most fifty per project, each kept until it is more than seven days older than the newest record in that project's `actions.log`. The halt, needs-operator and inbox blocks, and the list of quarantined files, print only when they have something to show. Headings with nothing under them are the healthy state, and this is the fastest question the board answers — "is anything waiting on me?" The blocks are shown one by one in `DASHBOARD-PANES.md`, window 3.

**Window 4: `schedule`** — the agents' heartbeat, in two full-width bands, each answering one question. The **list band** on top answers "what did each lane last do, and when does it fire next": one row per agent, in fixed roster order, showing when it last fired, the verdict that firing reached — `completed <N>`, `idle (no BACKLOG)`, `idle (unchanged)` (every project skipped because nothing changed since its last idle pass), `HALT skip`, `contended`, or the reason it stopped, such as `provider paused` or `stop file`; a batch that entered no project reads its own reason (`stop file`, `HALT skip`, `project disabled` or `no project run`), never the previous batch's; the cleanup row shows the result line its last completed run wrote, such as `nothing to do` or `cleaned 12` — and when it fires next. The list keeps every roster row through a live terminal resize, a first view from a client attached at another size, an explicit `resize-window` and a switch to the window. Its height is re-applied after every size or layout change to the window, except while a schedule pane is zoomed. A band border dragged by hand therefore snaps back, and a short window takes its rows from the event band instead. The **event band** below answers "what has actually happened today", merging every agent's wake log into one chronologic, agent-tagged stream of signal lines only: dispatches, task completions with their state, HALTs, queue promotions, reaped worktrees, error blocks and sweep-census skips. A signal class that declares a collapse identity — the sweep-census skip is the one that does today — is folded across the whole day into a single row per distinct identity, tagged with its occurrence count and first-seen time; a class that declares none renders every occurrence. Idle-cycle boilerplate is filtered out of that stream and repetition is folded within it; neither is discarded — the unfiltered per-agent logs stay readable in window 9 (`logs`) and one agent at a time via `cron-tail.sh <agent>`. Go here when work is not moving and you need to know whether the wake fired at all, and what happened when it did.

**Window 5: `git`** — per-project repository status on the left, recent tags on the right, for every registered project's dev tree. The standalone commands for this window's panes need `PGAI_DEV_TREE_PATH` set in addition to the kanban root; the panes inside tmux inherit it from the session.

**Window 6: `metadata`** — a single pane of project and configuration introspection: what the kanban thinks is registered, configured and resolved. The window you use to answer "is this install seeing the config I think it is?" Each project block ends with three small size tables read from the project's code-graph cache: `code` (code lines, files and graph coverage, one row per language), `tests` (test lines, files and functions) and `graph` (state, nodes and edges, files indexed over seen and refresh age). A project with no cache yet prints `size: not built`. The layouts are in `DASHBOARD-PANES.md`.

**Window 7: `rc-metrics`** — the cost window: today's spend and the in-flight RC on the left, the running history of shipped RCs on the right. It has its own section below, because it is the one window whose columns need explaining.

**Window 8: `agent-metrics`** — per-agent, per-project averages and totals, in two side-by-side panes. Where window 7 asks what this RC cost, this one asks what a WRITER task typically costs on this project. The left pane is the live table over the newest 10 shipped RCs, and it is the window's default view. The right pane is the full-history report over every shipped RC. That split pane is the form that shipped: you don't need to run the report yourself to see it. Each block shows three averages to one decimal (`2.0`, not `2`), then `Total Tokens` and `Total Tasks` columns. A footer such as `window: 10 shipped RCs (2 cancelled excluded)` (example values) states how many shipped RCs the figures rest on and how many cancelled ones were left out. Cancelled RCs never count toward an average. For any other span, run `scripts/dashboard/agent-metrics.sh --all [--project <proj>]` from window 1's shell pane, and narrow it with `--since vX.Y.Z` or `--last N`. That command is also listed by `scripts/dashboard/suggested-commands.sh`, which you run from the same shell. Each pane ends with a `CODE GRAPH` block covering every registered project. A project with a graph (`available` or `partial`) prints its name and labelled rows: `graph` (state, nodes, edges, files indexed over seen, refresh age), `coverage`, `health`, `docs` (the docs the graph indexed, `off` when the project's last build ran with `doc_links = false`, or `not indexed`) and `queries` (the span's `codegraph_queries` total, then its queries by role). `health` is the last health check of the project's dev-tree graph, which OVERWATCH's hourly sweep runs: `healthy, checked <age> ago`, `repaired, checked <age> ago`, `degraded (<reason>)`, `n/a` or `not checked`; nothing is required of you, and what each means is in [OPERATIONS.md](OPERATIONS.md), "Code graph" → "Health". A project with no graph prints one line, its name and its state, `unavailable (<reason>)` or `not built`. Row meanings are in `DASHBOARD-PANES.md`.

**Window 9: `logs`** — a single pane of the wake logs from every agent, interleaved in time order. The plain "what is the system doing right now" window.

**Window 10: `debug-logs`** — per-project debug-gate output, one pane. Quieter than the wake logs and more specific: this is where the verbose per-agent diagnostic lines land when debug output is turned on for a project.

**Window 11: `training-logs`** — task-notes activity, one pane. It is empty unless task notes are enabled, and an empty pane here means exactly that.

**Window 12: `terminal`** — a live log stream on the left, an interactive shell at the kanban root on the right. The same shell window 1 has, but with logs beside it instead of the board above it: use it when you are running commands and want to watch their effect land in the logs.

**Window 13: `human-review`** — approvals waiting on a human on the left, auto-resolutions the system applied on its own on the right. The two halves of "what did this system decide without me, and what is it asking me to decide."

**Window 14: `drill-N`** — one window per registered project, from index 14 upward, scoped to that project alone. Release and feature projects get five panes: a project header, its logs, its queues, its progress, and its next cron firings. Document-workflow projects get two: the artifact version library and document-pipeline progress on top, the shared log stream below. Use a drill window when one project is misbehaving and the all-projects views are too crowded to see it.

## Board status and WONT-DO

**WONT-DO renders as one token, `wont-do`, on both the operator API's `GET /board` and the dashboard's board columns.** It is never folded into `done`. A task whose `## State` is `WONT-DO`, and an intake file whose `## Status` is `wont-do`, both classify as `wont-do`.

The closed states are `done`, `wont-do` and `duplicate`, and `close.sh` accepts no others. A `duplicate` bug or priority was closed in favour of the item its `## Close Note` names. An older file may still carry the retired status `superseded`. It is not rewritten, but the board reads it as `wont-do`: it classifies as `wont-do` and is drawn in the closed green, never in the open white.

The board columns in windows 1 and 2 and `GET /board` classify every item through the same classifier, the `pgai_agent_kanban.board` package, so the two surfaces cannot disagree about an item. `GET /board` returns `"status": "wont-do"` for such an item (the full status vocabulary is in the `/board` row of [operator-api.md](operator-api.md), "Structured reads"). The columns draw `wont-do` and `duplicate` in the same green as a done item, because all three are settled and need no action.

Two board states are for bugs and priorities waiting on you:

| Status | Means | Drawn as |
|---|---|---|
| `needs-operator` | Waiting on an operator answer in the project's inbox | Magenta, the palette's `status_needs_operator` key. With colour off, ` [needs-op]` follows the ID |
| `carried` | Still `running`, but every bundle that lists it is closed: the release shipped without fixing it. The next discovery pass converts it to `needs-operator` | The open white, with ` ↻` after the ID (` [carried]` with colour off) |

Markers follow the ID, so every ID still starts in the same column. How an item reaches each state and how to answer one is in [OPERATIONS.md](OPERATIONS.md), "The bug lifecycle".

The colour legend reads `open  running  done  wont-do  blocked  needs-operator  ↻ carried` (`[carried]` with colour off), each word in its own colour. It has no separate `duplicate` entry: the green covers done, wont-do and duplicate. To tell them apart, read the item's status through `GET /board`, or open the item with `scripts/show.sh --project <name> --key <key>`.

## Refresh cadence

A pane renders only while someone can see it. Every pane in the dashboard (the panes listed above and every window the "Window tour" above covers, except the interactive shells) uses this visibility-aware refresh cadence, not a single flat interval.

A pane is **visible** when its window is the session's active window **and** at least one client is attached to the session. Anything else is **hidden**: another window is active, or nobody is attached. A detached dashboard shows nobody anything, so while it is detached every pane in it is hidden and renders nothing.

- **Arrival render**: every pane renders once when it starts, so it always has content to show, visible or not.
- **Visible**: a pane wakes every `PGAI_DASHBOARD_REFRESH_SECONDS` (default 5 seconds), or at its own fixed interval where it has one, and renders on that tick when its redraw class says a render is due (below).
- **Hidden**: a pane renders nothing after its arrival render. It only re-checks whether it has become visible — one tmux query, no render — every `PGAI_DASHBOARD_HIDDEN_MULTIPLIER` times its visible interval (50 seconds at the default 5-second interval).
- **Refresh on activate**: the activation hook wakes a window's panes the moment that window becomes visible — when you switch to it, and when a client attaches. They repaint immediately, so you never wait out the hidden re-check interval; that re-check is only a safety net behind the hook.
- **Stream panes pause**: the log panes follow their logs continuously instead of re-rendering on an interval. While a log pane is hidden its stream is paused; when the pane becomes visible again the stream resumes and catches up on the lines it missed.
- **Stagger jitter**: panes started together (e.g. the eight columns in the Visibility window) apply a small, bounded, per-pane offset before their first render, so a dozen-plus panes do not all redraw on the same wall-clock beat.

This applies uniformly to every pane running under `cadence-loop.sh` (`$KANBAN_ROOT/scripts/dashboard/cadence-loop.sh`) — every rendering pane, with the log panes running under its `--stream` mode. The hidden re-check multiplier and the jitter bound are named constants in `team/scripts/lib/dashboard_constants.sh` (`PGAI_DASHBOARD_HIDDEN_MULTIPLIER`, `PGAI_DASHBOARD_JITTER_MAX_SECONDS`), not per-pane magic numbers.

**A visible pane renders only when what it shows has changed.** Each refresh pane runs under one redraw class, passed as `cadence-loop.sh --redraw`. The Redraw column of the pane tables in `DASHBOARD-PANES.md` names each pane's class.

| Class | A visible tick renders when | Used for |
|---|---|---|
| `change` | something in the pane's input sets changed since its last render | panes that show only file state: the board columns and legend, recent tags, training logs |
| `change+slow` | as `change`, or the slow tick is due | panes that also print time-driven text, such as a countdown or an elapsed figure: headers, queues, progress, attention, schedule, metadata, the metrics windows, human-review, the drill windows |
| `periodic` | on every tick | panes whose inputs cannot be watched by modification time, such as git status |

A tick with no render due writes nothing: the pane keeps the frame its last render painted. Deciding takes shell builtins only, so an idle tick starts no Python and no git.

**Input sets.** A pane's sets are the files it reads plus the folders that hold them, so a removal, or a file moved in with an old modification time, also counts. A member has changed when its modification time is not older than the start of the pane's last render, an equal time included, or when it has appeared or gone since then. The sets are expanded once when the loop starts, and again whenever `projects.cfg` changes, so a newly registered project is watched. A pane that watches Tags or Graph also expands them again when `kanban.cfg` or a project's `project.cfg` changes, and when a project's dev tree or its `.git` appears or goes (a `.git` file also when it changes), so a dev tree that arrives after the loop starts, or that a `project.cfg` edit points elsewhere, is watched. For a dev tree that holds no git dir, its `HEAD` or `refs/` appearing counts too.

| Set | What it watches |
|---|---|
| Control | At the kanban root: `HALT`, `HALT_OVERWATCH`, `HALT-AFTER`, `DEFER-LOW-BUGS`, `kanban.cfg`, `projects.cfg`, `VERSION`, `provider-pause/` and the default palette. Per project: `HALT`, `HALT-AFTER`, `DEFER-LOW-BUGS`, `project.cfg`, `release-state.md` and `operator-inbox.md`. Every pane watches this set. |
| Work | Per project: the queue files, every task folder with its `status.md` and `README.md`, and the `requirements/`, `bugs/` and `priority/` entries. |
| Attention | Per project: `auto-resolutions.md`, the `rejected/` quarantine folders, `rejected-counts.tsv`, and OVERWATCH's `actions.log` and `resolving.md`. |
| Tags | Per dev tree: the git dir's `HEAD`, `packed-refs`, `refs/tags/`, `refs/heads/`, `refs/remotes/` and the other files a git read opens. Only their modification times are read; no git runs. |
| Graph | Per dev tree: the code-graph cache. |
| Logs, Metrics | The log or `metrics/` files the pane reads. |

Which sets each pane watches, and every member of each set, are declared once in `scripts/dashboard/lib/pane_inputs.sh`.

**The slow tick.** A `change+slow` pane also renders once `slow_refresh_seconds` (default 30) have passed since its last render, so its countdowns and elapsed figures still move, every 30 seconds by default. Set `slow_refresh_seconds = 5` to restore the 5-second pace, where they move on every default refresh interval.

**A pane's printed time is the time of its last render.** Nothing repaints a pane between renders. A clock, a countdown or an "N ago" age in a pane reads as of the render that printed it.

**Safety nets.** A skipped render must never leave a pane looking current when it is not, so a visible pane also renders:

- **Full repaint**: a `change` or `change+slow` pane renders once `full_repaint_seconds` (default 60) have passed since its last render, whatever changed.
- **Activation and resize**: every pane renders at once when its window becomes visible (the activation hook above) and when the pane is resized.
- **After a failure**: a pane whose render failed renders again on the next tick.

**The failure footer.** A render fails when its renderer exits non-zero or prints nothing. The pane then keeps its last good frame, with that frame's last line replaced by one footer line cut to the pane width, for example `render failed (exit 1) at 14:02:07; log: <path>`; when the frame fills the pane, the footer takes the pane's last row. The log is the pane's debug log (see "Where pane narration goes" below). The pane retries on the next tick, and the next successful render removes the footer.

**Settings.** All three keys sit under `[dashboard]` in `kanban.cfg`. An environment variable, when set, wins over the key. A loop reads them when it starts, so restart the dashboard after changing one.

| Key | Default | Environment override | Effect |
|---|---|---|---|
| `redraw_on_change` | `true` | `PGAI_DASHBOARD_REDRAW_ON_CHANGE` | `false` turns the redraw classes off, and restores the periodic status bar and per-pane main-window gathering (below) |
| `slow_refresh_seconds` | `30` | `PGAI_DASHBOARD_SLOW_REFRESH_SECONDS` | The slow tick of `change+slow` panes |
| `full_repaint_seconds` | `60` | `PGAI_DASHBOARD_FULL_REPAINT_SECONDS` | The full repaint of `change` and `change+slow` panes |

A seconds value that is not a whole number of at least 1 falls back to its default. A `redraw_on_change` value other than `true` or `false` reads as `true`. Each fallback is noted in the pane's debug log.

**Turning it off.** With `redraw_on_change = false`, every pane renders on every visible tick whatever its class, and each render is painted line by line as the renderer prints it. There is no change test, slow tick, full repaint, resize render or failure footer. Visibility, the activation hook and the stagger jitter work as described above. The switch also restores the previous status bar and main-window gathering: the bottom status line is re-rendered and set on every interval with the clock in its text (next section), and each of the main window's header, queues and progress panes gathers its own data ("Shared render snapshots" below). Restart the dashboard after changing it: `create.sh` chooses the status bar's form when it builds the session.

**The tmux status line is the one always-on surface.** It runs outside the pane loops and appears on every window. While a client is attached, its bottom line stays current whichever window you are looking at. So the HALT state, pending approvals, active deferrals and the clock stay current even while every pane outside the active window is paused. How that line is produced is the next section.

## The bottom status line

**One background loop renders it; tmux only reads the result.** `create.sh` starts `status-bottom-loop.sh` in the background when it builds the session. The loop runs `status-bottom.sh` and stores the line it prints in the session's tmux user option `@pgai_status_bottom`. tmux expands that option without starting any process, however many terminals are attached and however often the panes redraw.

**tmux draws the clock.** When the session's tmux supports the `T:` format modifier, the status format's bottom row is `#{T:@pgai_status_bottom}`. The loop runs `status-bottom.sh --tmux-format`, which writes the clock as its strftime form and escapes every `%` and `#` that comes from text, so no text on the bar can become a `#()` job, a `#{}` format or a style. tmux fills in the date and time each time it draws the bar, so **the bar shows the tmux server's local time**, not the time zone of the shell that rendered the line. `create.sh` probes for `T:` once, when it builds the session.

In that form the loop renders on change, testing every `PGAI_DASHBOARD_REFRESH_SECONDS` (default 5) while a client is attached. A tick renders only when:

- a file in its input sets changed since the last render: Control, Work and Tags of every registered project (the sets are described under "Refresh cadence" above);
- the slow tick is due (`slow_refresh_seconds`, default 30);
- a full repaint is due (`full_repaint_seconds`, default 60);
- the activation signal arrived: the activation hook wakes the loop on every client attach and window switch;
- the last render failed.

A render runs `tmux set-option` only when its line differs from the line the loop last set. An idle tick starts no render and sets nothing.

**Without `T:`, or under `redraw_on_change = false`,** the bottom row is `#{@pgai_status_bottom}` and the loop is periodic: every `PGAI_DASHBOARD_REFRESH_SECONDS` while a client is attached it runs `status-bottom.sh` once and, if the script printed a line, stores it, whatever the script's exit status. The clock is part of that text.

Both forms follow the same visibility rule as the panes:

- **On start.** The loop renders once, so the line is there the moment you attach.
- **While no client is attached.** It renders nothing and only checks again every interval. Just after an attach, the periodic bar can show the line from before the detach for up to one interval; the on-change bar is woken by the attach.
- **When the session ends.** The loop exits within one interval, so killing the dashboard leaves nothing running.

The loop handles the renderer's output and errors like this:

- **Empty renders.** A render that prints nothing, because the renderer had nothing to print, failed before printing or was killed, stores nothing. The bar keeps showing the previous line until the next render that prints one, and the log named in the next bullet gets one note naming the renderer's exit status.
- **Renderer errors.** `status-bottom.sh`'s stderr goes to `logs/status-bottom.log` in the dashboard state folder ("Where dashboard state lives" below), never onto the bar.

**No dashboard tmux option runs a `#()` job.** tmux re-runs a `#(command)` in a status format, window-status format, pane-border format or title string as a shell job. It does so whenever it redraws that text and the last run is more than a second old. With dozens of panes refreshing, that means nearly every redraw, once per attached client.

`team/scripts/dashboard/lint_tmux_format_jobs.py` holds the line against that. It reads every shell script under `team/scripts/dashboard/` and reports any `tmux set-option`, `set`, `set-window-option`, `setw` or `select-pane -T` line containing `#(`. It also reports a `#{T:` or `#{E:` of any option other than `@pgai_status_bottom`: those modifiers expand the option's value a second time, which is safe only for text an escaping renderer wrote. `run-unit-tests.sh` runs it on every certification run. It is a quality-class check: it records a finding and never fails the run. A new status segment or title belongs in the render behind the loop, or in a loop of its own that writes a user option.

**What the bottom line shows.** On every window the line reads, left to right:

- the install version
- the PM mode
- the kanban-wide HALT first, then each project's HALT and HALT-AFTER, projects alphabetically; a project with both shows both, and one whose stops cannot be read shows `HALT <project>: unknown`. A HALT-AFTER at the kanban root is ignored and shows nowhere
- pending approvals
- the deferral segments
- the clock: the tmux server's local time when tmux draws it, otherwise the time of the last render

The deferral segments work like this:

- **Kanban-wide deferral.** A deferral set in `kanban.cfg` or a root campaign file reads `DEFER GLOBAL …`. It comes first and counts every project that inherits it.
- **Project deferral.** A project can defer its bugs through its own settings: its own `DEFER-LOW-BUGS` campaign file, or its `project.cfg`. Each such project gets a segment reading `DEFER <project> <=<level>[ until vX.Y.Z] (<n> waiting)`. Projects follow alphabetically.
- **Always visible.** A segment shows even at `(0 waiting)`, so a deferral that is on but holding nothing back is still visible.
- **Unreadable posture.** A posture that cannot be read shows `DEFER CONFIG UNREADABLE: <path>` instead.

The full segment reference, with the rich-mode glyphs and the `NO_COLOR` forms, is the "tmux status bar" section of `DASHBOARD-PANES.md`.

## Shared render snapshots

Several regions of the board render the same underlying data more than once. The operator window's board columns and the visibility window's per-column panes run the same column render; a drill window's queues and progress panes re-scan the project the overview window has already scanned. Those twins share one snapshot instead of each paying for its own scan, which also stops them disagreeing when two independent scans land on either side of a state change.

**The cache is cooperative, and there is no producer.** No snapshot daemon exists, none is started when the session is built, and none is expected — `ps` will never show one, and that absence is the design rather than a missing piece. Every pane is both reader and writer: the first pane to need a region's content computes it, prints it, and writes the result to the cache for its twins, and every twin that renders while the snapshot is current prints those exact cached bytes. Twin parity is by construction, not two scans coincidentally agreeing.

**A snapshot is printed only while it is current:** younger than the staleness bound, built after the rendering pane's previous render started, and with nothing in its input set changed since its build started. Any other snapshot is treated exactly like a missing one: it is never printed, and the pane renders from source instead. **The staleness bound is 30 seconds by default.** It resolves in this order, highest precedence first:

1. `PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS` in the environment — the per-invocation override, for a test or a one-off session.
2. `snapshot_ttl_seconds` under `[dashboard]` in `kanban.cfg` — the persistent setting for this install.
3. 30 seconds.

A value that is not a positive integer falls back to 30 rather than disabling the cache.

**A miss is the normal case, not a symptom.** A change to a snapshot's inputs makes it not current, and a hidden pane does not render at all, so nothing keeps a snapshot warm for a window you are not looking at; the first pane to render after a change routinely finds nothing current and renders directly. A board column that finds another column building the board snapshot waits for that build, at most one staleness bound, instead of building it again. A missing, expired, or unreadable snapshot costs that one direct render and nothing else: it never blanks a pane, and it never reaches the pane's display.

**The cache is disposable.** Snapshots live in `<kanban root>/logs/dashboard/snapshots/` ("Where dashboard state lives" below). Each one is written to a temporary file and renamed into place, so a reader always sees a complete snapshot, old or new, never half of one. Delete that folder in the middle of a session and nothing breaks: the next tick misses, renders directly, and recreates it. Killing the last dashboard session removes the whole state folder, snapshots included.

**The main window gathers once.** Window 0's header, queues and progress panes all run `show-multi.sh`, in its three modes, and share one `main_window` snapshot. The first of the three to find no current snapshot builds it: one `python3 -m pgai_agent_kanban.dashboard.main_window build` start gathers, for every registered project, everything the three modes print. The other two read it while it is current, and each pane prints its own slice exactly as its own gather would. The three modes declare one input set, so a change any of them shows makes the snapshot not current for all three.

- **The schedule stays with the header.** The header reads the schedule and the next firings itself, as it reads its clock; the build does not gather them. The schedule is the crontab, or `pseudocron.cfg` when the crontab schedules no kanban wake and that file exists.
- **One registered project.** `show-multi.sh` still hands over to the drill renderers (`show-header.sh`, `show-queues.sh`, `show-progress.sh`), and no main-window snapshot is built.
- **Fallback.** A build that fails, or a snapshot that does not list exactly the projects registered now, sends that pane back to gathering its own data, with a note in its debug log. So does any `show-multi.sh` argument other than `--kanban-root`, and `redraw_on_change = false`.

The build reads only: it writes no kanban state, takes no lock, and runs only local git reads in each project's dev tree.

## Where pane narration goes

A pane's display carries rendered columns and nothing else. Everything a renderer has to say about *how* the render went — a snapshot miss, a cache write that failed, an activation-hook skip — is written to a per-pane debug log instead of being printed.

The split has to be enforced deliberately, because a tmux pane has exactly one display surface: stderr paints the pane just as stdout does. The refresh loop therefore redirects each render's stderr into that pane's log file, and the activation-hook sender writes its narration to the same file rather than printing it onto whichever pane the operator happened to switch to.

One file per pane, in the dashboard state folder:

```
<kanban root>/logs/dashboard/logs/<window-name>.<pane-index>.log
```

So the fourth pane of the visibility window narrates into `visibility.3.log`. Characters a filename cannot carry become underscores, which is why a per-project drill window's log is named after its window with those substitutions; a renderer running outside tmux, where no pane identity resolves, writes `unknown-pane.log`.

To read them:

<!-- doc-lint: skip — reads a directory that exists only while a dashboard session is running -->
```bash
state="$PGAI_AGENT_KANBAN_ROOT_PATH/logs/dashboard"

ls "$state/logs/"
grep -h 'dashboard-snapshot' "$state/logs/"*.log | tail -n 20
```

What you will find there:

| Line | What it means |
|---|---|
| `[dashboard-snapshot-debug] <label>: snapshot older than <N>s -- rendering directly (routine expiry)` | The cached snapshot for that region had aged past the bound. The design's normal case, kept at debug volume so it does not bury everything else. |
| `[dashboard-snapshot] <label>: no fresh snapshot (missing or unreadable) -- rendering directly` | No snapshot file at all, or one that could not be read. Expected on a session's first ticks; persistent means the cache is not being kept. |
| `[dashboard-snapshot] <label>: failed to write snapshot for twin readers` | The render succeeded but the cache could not be refreshed, so the twins will miss again next tick. Check that the dashboard state folder is writable. |
| `activation-hook-sender: skipping pane <pane> (<id>): not armed yet, signal trap not confirmed installed` | A window switch reached a pane before its repaint-on-activate handler was installed, so that pane was not signalled and repaints at its next hidden-pane visibility re-check instead. |

Three things to know before you go looking.

**A pane that cannot write its log still renders.** If the target cannot be created — an unwritable state folder, a read-only filesystem — the loop drops the narration rather than failing the render. You lose the log lines for that pane, never the columns.

**The logs are capped and live with the sessions.** Each file is created when its pane's refresh loop starts. At most once a minute, and when the loop starts, the loop checks its log's size: a log over `[dashboard] pane_debug_log_max_bytes` in `kanban.cfg` (default `1048576`, 1 MiB; `PGAI_DASHBOARD_PANE_DEBUG_LOG_MAX_BYTES` wins) is copied to `<name>.log.1`, replacing an older copy, and truncated in place, so a renderer holding it open goes on writing to it. `status-bottom.log` is capped the same way. A value that is not a whole number of at least 1 takes the default, with a note in the log. The logs are removed with the state folder when the install's last dashboard session is killed, so they are a live diagnostic rather than a history to go back through.

**These are not the agent debug logs.** Window 10 streams the per-agent debug output each project keeps under `$KANBAN_ROOT/projects/<name>/logs/debug/`, which is about what the agents are doing. The pane logs are about what the board's own rendering is doing, and the two never mix.

## Where dashboard state lives

The dashboard keeps the state it needs while it runs in one folder, `<kanban root>/logs/dashboard/` (`<kanban root>` is `PGAI_AGENT_KANBAN_ROOT_PATH`, or the `--kanban-root` the session was created with):

| Path | Holds |
|---|---|
| `armed/<session>/` | each pane's readiness marker |
| `loops/` | the cadence-loop registry and its gather stamps |
| `logs/` | the pane debug logs and `status-bottom.log` ("Where pane narration goes" above) |
| `snapshots/` | the render snapshots and the board snapshot's lock files ("Shared render snapshots" above) |
| `board-reflow/` | the board windows' reflow locks |
| `logs-*`, `debug-logs-*` | the log panes' working files |

It is outside the framework temp root on purpose: the operating system's `/tmp` aging and the temp purge ([disk-hygiene.md](disk-hygiene.md), "The temp purge") never reach it, and removing the whole temp root under a live session changes no pane. A missing subfolder is recreated when a pane next needs it.

`kill.sh` removes its own session's `armed/` folder and loop entries, so another dashboard session keeps working, and removes the whole folder when the last dashboard session of this install goes. It restores tmux's own `Ctrl-b p` only when no dashboard of any install remains.

**After upgrading, restart the dashboard** (`scripts/dashboard/kill.sh`, then `scripts/dashboard/create.sh`) so its panes use this folder. A session started before the upgrade keeps its state in `<temp root>/dashboard/`, which the temp purge removes once nothing in it has changed for a day.

## rc-metrics window

Window 7: `rc-metrics` is reached with `Ctrl-b 7` and is split into two vertical panes that together cover both the in-flight and historical views of RC cost data.

| Pane | Script | What it shows |
|------|--------|---------------|
| Left | `$KANBAN_ROOT/scripts/dashboard/metrics.sh` | Four stacked sections: **Today** (per project for the UTC day: RCs shipped that day, RCs touched by the day's tasks, the day's summed task wall time, `(unknown)` when no task of the day carried one, tokens with cache hit %, task count), **Current RC** (tasks done, elapsed wall time, blocked minutes, tokens so far), **Reliability** (each project's Hands-off and Clean streaks) and **Bugs** (each project's bug count split open / deferred / needs-operator; see `DASHBOARD-PANES.md`, "Window 7 — rc-metrics"). Computes Today for the UTC day from the tasks' `tokens.json` (writing no file) and reads `metrics/rc/<v>.json`, `metrics/reliability.json` and `bugs/`. |
| Right | `$KANBAN_ROOT/scripts/dashboard/show-metrics.sh` | Historical RC metrics from `metrics/history.csv`: the last N release candidates with wall and blocked minutes, input, output, cache-read and cache-write token totals, and task counts. |

The per-agent-per-project averages live one window over, in window 8, and are not repeated here.

Both panes are `change+slow`: while the rc-metrics window is the one you're looking at, they render when the data they read changes and at least every `slow_refresh_seconds` (default 30). Refresh cadence is visibility-aware: switch to another window, or detach from the session, and both panes stop rendering until the window is visible again, at which point they repaint immediately. See "Refresh cadence" above for the full behavior.

The rc-metrics window is a dedicated view so operators can scan recent-release economics without leaving the dashboard.

### Reliability (left pane)

The left pane's third section answers "how long has the chain run without a block?" with two streaks per project:

- **Hands-off**: releases shipped and hours elapsed since the last block a human had to clear.
- **Clean**: the same, measured from the last block of any kind, including the ones the system cleared itself. Clean is never longer than Hands-off.

Example, taken from the pane's test fixture:

```
=== Reliability ===

  alpha
    Hands-off: 8 RCs / 248h   since 2026-10-08 03:31 (CM release HALT)
    Clean:     0 RCs /  16h   since 2026-10-17 19:55 (BLOCKED)
```

Each line reads `<rcs> RCs / <hours>h   since <when the block was resolved, UTC> (<what the block was>)`. `rcs` counts releases shipped after the resolution and leaves out the block's own RC. `hours` is whole hours, rounded down, from that time to the moment the line is rendered, so it keeps growing between rewrites of `reliability.json`. Lines are at most 70 columns wide, so a long cause is shortened.

Other things the pane can show:

| Line | Meaning |
|------|---------|
| `0 RCs / 0h   open since <start> (...)` | The last block is still open. |
| `since <date> (no block on record)` | No qualifying block yet. The streak counts from the project's first ledger record. |
| `(no reliability data yet)` | `metrics/reliability.json` does not exist yet. |
| `(reliability.json unreadable)` | The file does not parse, or a field the line needs is missing. |

**What counts as a block.** Anything that stops a task or the chain and was not an operator's decision:

- a task written `BLOCKED` by any role, the per-task timeout kill included, or flagged `Needs Human: yes` while it is not DONE or WONT-DO;
- a HALT the chain raised, such as a CM release trigger, an OVERWATCH runaway halt, the zero-progress cap or the substrate.

**What does not count.** An operator-raised HALT: one written by `halt.sh`, one promoted from an operator's `HALT-AFTER`, and the fleet-scoped HALT at the kanban root, which only operators write. The sentinel-writes log decides who wrote a project HALT. With no operator record, it counts as the chain's. Nor does the HALT OVERWATCH holds on a project while one of its repairs runs. Both still add to the `Blocked` minutes below; they are only left out of the streaks. DEFER campaigns, version ceilings and HUMAN-APPROVE gates are not recorded as blocks.

**Which blocks a human had to clear.** A block counts against Hands-off in three cases: block triage escalated it, an operator released the task with `reset.sh`, or `unhalt.sh` removed a chain HALT. Any other block counts against Clean only. That covers a block triage requeued to its owner, a task that reached DONE or WONT-DO (`close.sh` and `wontdo.sh` included) or left `BLOCKED`, and a HALT that OVERWATCH or CM removed. Clean counts every block, so a block a human cleared resets both streaks.

The pane reads only `metrics/reliability.json`. For the ledger it is computed from, the file's schema and the `metrics-report.sh --reliability` command that prints these lines without the dashboard, see "Metrics" in [OPERATIONS.md](OPERATIONS.md).

### Historical view (right pane)

The right pane runs `show-metrics.sh`, which reads `projects/<name>/metrics/history.csv` and renders the last N completed RCs as a single tabular view. The default is the last 10 RCs.

Columns:

| Column | Source field | Meaning |
|--------|--------------|---------|
| `RC` | `rc` | Release-candidate version string (e.g. `v0.29.15`). |
| `Wall` | `wall_time_minutes` | RC duration in minutes, measured from `opened_at` to `closed_at`. Renders `--` for any RC whose `wall_time_minutes` field is absent (see below). |
| `Blocked` | `blocked_minutes` | Minutes inside that duration the RC could not proceed — parked under a HALT, or stalled on one of its own blocked tasks (see "Blocked" below). Renders `0` for an RC that was never blocked and `-` for a row carrying no value (see below). |
| `Input` | `input_tokens` | Total input tokens consumed by every agent invocation for the RC. Comma-separated for readability. |
| `Output` | `output_tokens` | Total output tokens produced across the RC. |
| `Cache Read` | `cache_read_tokens` | Tokens served from the prompt cache rather than re-billed at the input rate. Higher is cheaper. |
| `Cache Write` | `cache_write_tokens` | Tokens written into the prompt cache across the RC. |
| `Tasks` | `tasks_total` | Total task folders produced for the RC across all agents. |

Numeric columns are formatted with comma separators (for example, `5,644,879`). Empty cells render as `--` rather than `0` so missing data is visually distinct from a real zero.

### Per-agent sub-view

Pass `--per-agent` to switch the view from history (the default) to a per-agent token breakdown for the **most recent** RC. The script locates the highest-version `metrics/rc/v*.json` file and renders the `tokens.by_agent` block as a table.

Columns:

| Column | Source field | Meaning |
|--------|--------------|---------|
| `Agent` | object key | Agent role (`pm`, `coder`, `writer`, `tester`, `cm`, etc.). |
| `Input` | `input` | Input tokens that agent consumed during the RC. |
| `Output` | `output` | Output tokens that agent produced during the RC. |
| `Cache Read` | `cache_read` | Cache-read tokens for that agent. |
| `Cache Write` | `cache_write` | Cache-write tokens for that agent. |
| `Invocations` | `invocations` | Number of times the agent was woken during the RC. |

Agents are sorted alphabetically. The header reads `RC Metrics: <project> — per-agent (<version>)` so the RC under inspection is unambiguous.

### Wall time

The `Wall` column reads `wall_time_minutes` from `history.csv`. The metrics pipeline records `opened_at` when CM opens an RC and `closed_at` when CM finalizes it, and the aggregator computes `wall_time_minutes` from the two timestamps for the row the dashboard reads.

A row renders `Wall` as `--` only when the `wall_time_minutes` field is absent for that RC — for example, an RC that has not yet closed, or an older history row written before both timestamps were captured. A `--` is not a signal that the RC failed or was abandoned; it means only that no wall-time value exists for that row.

### Blocked

The `Blocked` column reads `blocked_minutes` from `history.csv`. It counts the minutes inside the RC's own open-to-ship window during which the release could not move at all, and it has exactly two interval sources: a HALT flag covering the project — the fleet-scoped file at the kanban root, or the project's own under `projects/<name>/`, whoever wrote it — and any task of that RC that is blocked, as "What counts as a block" above defines it. Each source opens and closes its own interval, so a HALT and a blocked task in flight at the same time do not interfere with each other's boundaries.

Overlapping intervals are counted once. Every interval is first clamped to the RC's `opened_at`/`closed_at` window — a boundary outside the window is cut to the window's own edge, and an interval falling entirely outside it contributes nothing — and then overlapping or touching spans are merged before the total is summed. A HALT and a blocked task covering the same wall-clock minutes therefore contribute those minutes a single time. An interval still open when the RC ships is treated as running to `closed_at`.

**Wall is unchanged.** `Wall` remains honest open-to-ship elapsed time; `Blocked` is a second number printed beside it, never a correction applied to it. Real execution time is Wall minus Blocked, and the subtraction is the reader's to do — which is what lets an RC that straddled an operator ceremony still report the elapsed time it genuinely occupied.

An RC that was never blocked reads a real `0`, never a blank: no blocking observed is a measured result. A row whose `blocked_minutes` cell is empty renders a single `-` — deliberately not wall time's `--` — and when at least one rendered row is missing a value the table prints one footer line below the last row, `Blocked untracked for <K> RC(s)`, where `<K>` is the number of rendered rows that print `-`. The left pane's current-RC block prints the same figure beside its elapsed time, reading `0` until the in-flight RC has a ledger reading of its own.

A row with no `blocked_minutes` value is an RC that closed before blocked time was recorded; it renders the dash with that footer note, and no value is reconstructed from logs after the fact. An honest absence is worth more than a derived guess, and a number back-filled from evidence that was never collected for this purpose would read exactly like a measured one.

### Invoking show-metrics.sh manually

The right pane runs `show-metrics.sh` under `cadence-loop.sh` (see "Refresh cadence" above), but the script is also a standalone operator tool. Run it any time you want a one-shot historical view outside the tmux dashboard.

```bash
# Default: last 10 RCs across all registered projects
$KANBAN_ROOT/scripts/dashboard/show-metrics.sh

# Show the last 25 RCs instead of the default 10
$KANBAN_ROOT/scripts/dashboard/show-metrics.sh --last 25

# Scope to a specific project (when the kanban hosts more than one)
$KANBAN_ROOT/scripts/dashboard/show-metrics.sh --project my-project

# Combine the two
$KANBAN_ROOT/scripts/dashboard/show-metrics.sh --project my-project --last 50

# Per-agent token breakdown for the most recent RC
$KANBAN_ROOT/scripts/dashboard/show-metrics.sh --per-agent

# Per-agent breakdown scoped to a project
$KANBAN_ROOT/scripts/dashboard/show-metrics.sh --project my-project --per-agent
```

Useful flags at a glance:

| Flag | Default | Effect |
|------|---------|--------|
| `--project <name>` | all registered projects (iterate-all) | Project whose metrics directory to read: a registered name or an unambiguous prefix of one. The default view covers every registered project when it is omitted; `--per-agent` and `--history-csv` need a project (`--project` or `PGAI_PROJECT_NAME`). |
| `--last <N>` | `10` | Show the last N rows of `history.csv`. Ignored when `--per-agent` is set. |
| `--per-agent` | off | Switch to the per-agent token breakdown for the most recent RC. |
| `--history-csv <path>` | derived from project | Override the CSV path (primarily for testing). |
| `--kanban-root <path>` | `$PGAI_AGENT_KANBAN_ROOT_PATH` | Point the script at a different kanban root. |
| `--no-color` | off | Disable ANSI color output. Also disabled when `NO_COLOR` is set or `TERM=dumb`. |
| `-h`, `--help` | — | Print the inline help banner and exit. |

A project with no shipped RC prints "(no releases yet)" in both views and exits 0. The script exits 1 with a message on stderr when `--history-csv` names a file that does not exist, a file it reads cannot be parsed, `--project` names no registered project (`project_resolve.not_found`), or `--per-agent` or `--history-csv` has no project (`show_metrics.project_required`).

## Where to go next

- [OPERATIONS.md](OPERATIONS.md) — running the kanban day to day. Installed alongside this document, so the link works from an installed root as well as from a checkout.
- `DASHBOARD-PANES.md` — the per-pane reference: every window's panes, the script behind each one, and the standalone command that prints that pane's content outside tmux. Generated from the same census as the tour above. Repository checkout only.
- `pseudocron.md` — the scheduler that makes the numbers on this board move. Repository checkout only.
- `docker.md` — bringing the board up inside a container, where window 1 is the only terminal you get. Repository checkout only.
