#!/usr/bin/env bash
# team/scripts/lib/config_loader.sh
#
# Single source of truth for every kanban.cfg key consumed by the wake chain.
#
# Usage
# -----
#   source "$(dirname "${BASH_SOURCE[0]}")/config_loader.sh"
#   config_startup_prelude "$KANBAN_ROOT"    # entry-point startup: source
#                                            # ~/.config/pgai-kanban.cfg, then
#                                            # export PGAI_KANBAN_PM_MODE
#                                            # (see the function's comment)
#   load_config /path/to/kanban.cfg          # validate and export
#   config_get paths dev_tree_path           # optional explicit accessor
#   unset "${CONFIG_LOADER_WAKE_ENV_NAMES[@]}"  # drop inherited [wake] exports
#                                               # (see that array's comment)
#
# Safety invariants
# -----------------
#   - No top-level side effects when sourced — only function definitions.
#   - load_config reads the file once, validates, then exports env vars:
#     its reads, and config_startup_prelude's and config_export_tunables',
#     answer from one ini_parser.sh load scope open for that call alone.
#   - config_get performs a single read_ini call against the already-validated
#     config path (set by load_config), or against an explicit path argument.
#   - Failure messages name the missing key AND the config file path.
#   - This module depends on ini_parser.sh (read_ini, read_ini_into and the
#     load scope) being sourced already, OR it sources ini_parser.sh from the
#     same directory if needed. It sources path_builtins.sh from there too.
#
# Key Registry
# ------------
# Every kanban.cfg key known to the wake chain is listed here — not only the
# keys load_config() itself reads via read_ini below, but every kanban.cfg
# key any file in the wake chain reads via read_ini or config_get, so this
# block is the accepted set for the WHOLE key, not just this function's own
# reads. load_config() checks every section and key in the file against
# this set (its machine-readable twin is _CONFIG_LOADER_KNOWN_KEYS below)
# and WARNS, naming the nearest known name, on anything outside it — a
# misspelled key would otherwise fall back to its default without a trace.
# A key an earlier kanban.cfg_example seeded but nothing reads any more is
# not listed here: it lives in _CONFIG_LOADER_RETIRED_KEYS below and draws
# a one-line NOTE naming deletion as the remedy instead of that warning.
# A warning never refuses: a typo must not stop a wake. Add a new key to
# BOTH the comment block and the array in the same change; the unit test
# for this module fails when they disagree. (project.cfg carries a distinct
# key set — [project], [versioning],
# [hooks], [debug], [training] — documented in project_paths.sh's own Key
# Registry instead; a [release] key is the one section genuinely shared by
# both files, per that section's own header note below.)
# Status: REQUIRED = fail loud + non-zero if absent or empty.
#         OPTIONAL = apply default if absent; never fails.
# Default shown is the canonical single default for that key.
#
# [paths]
#   dev_tree_path           OPTIONAL  ""  (install-time convenience and fallback
#                                          for projects whose project.cfg omits
#                                          dev_tree_path; an install may leave
#                                          this empty)
#   tmp_root                OPTIONAL  /tmp
#   tmp_subdir              OPTIONAL  pgai_kanban_tmp
#   cleanup_retention_days  OPTIONAL  30  (DEPRECATED spelling of [cleanup]
#                                          retention_days below, read by
#                                          config_cleanup_tunables for
#                                          team/scripts/cleanup/cleanup.sh only
#                                          when that key is absent or blank;
#                                          whenever it is present it draws one
#                                          deprecation WARNING per run)
#   worktree_base           OPTIONAL  ""  (read by team/scripts/lib/worktree.sh
#                                          via read_ini; absolute parent
#                                          directory for task worktrees, one
#                                          <project> folder each. Empty =
#                                          <temp root>/projects/<project>/worktrees)
#
# [providers]
#   ai_auth_mode            OPTIONAL  oauth
#   active                  OPTIONAL  claude
#   available               OPTIONAL  claude codex
#   llm_thinking_enabled    OPTIONAL  true  (true|false; absent or empty
#                                            reads as true. load_config
#                                            refuses any other value. Read by
#                                            team/scripts/lib/provider_claude.sh
#                                            and provider_codex.sh through
#                                            config_llm_thinking_enabled;
#                                            controls the provider's
#                                            extended-thinking options)
#   prompt_files            OPTIONAL  true  (true|false; absent or empty
#                                            reads as true. load_config
#                                            refuses any other value. Read
#                                            through config_prompt_files_enabled;
#                                            true delivers the dispatch prompt
#                                            as files the role agent reads,
#                                            false delivers it in argv)
#   stack_in_system_prompt  OPTIONAL  false (true|false; absent or empty
#                                            reads as false. load_config
#                                            refuses any other value. Read
#                                            through
#                                            config_stack_in_system_prompt_enabled;
#                                            true puts the role's governance
#                                            stack in the role agent's system
#                                            prompt (Claude provider only;
#                                            the Codex provider logs that it
#                                            ignores the key))
#   llm_effort            OPTIONAL  ""  (global reasoning-effort level; resolved
#                                          per role into PGAI_<ROLE>_EFFORT using
#                                          the same precedence tier and narration-
#                                          source discipline as PGAI_<ROLE>_MODEL —
#                                          see resolve_role_effort() below. Valid
#                                          values are the active provider's own
#                                          list (PROVIDER_EFFORT_VALUES in its
#                                          provider_<name>.sh); a provider that
#                                          declares no list passes any value
#                                          through unvalidated, narrated on
#                                          stderr. Absent
#                                          everywhere = no effort resolved, nothing
#                                          exported, byte-identical to today.)
#
# [chain]
#   pm_mode                 OPTIONAL  automatic
#
# [dashboard]
#   rows_per_column         OPTIONAL  21
#   min_rows_per_column     OPTIONAL  13
#   max_rows_per_column     OPTIONAL  34
#   min_rows_per_project    OPTIONAL  3
#   max_rows_per_project    OPTIONAL  8
#   max_rows                OPTIONAL  20
#   dashboard_status_glyph  OPTIONAL  ■  (single visible character; multi-char values
#                                         are rejected non-zero naming the key)
#   snapshot_ttl_seconds    OPTIONAL  30  (read by
#                                         team/scripts/dashboard/lib/snapshot.sh
#                                         via read_ini, not by load_config()
#                                         below; staleness bound for the
#                                         per-tick render snapshot cache)
#   event_band_read_bound_lines  OPTIONAL  20000  (read by
#                                         team/scripts/dashboard/event-band.sh
#                                         via read_ini, not by load_config()
#                                         below; per-agent cron-log tail-read
#                                         bound, in lines, for the schedule
#                                         window's event band)
#   session_name            OPTIONAL  pgai-kanban-dashboard  (read by
#                                         team/scripts/dashboard/lib/session_name.sh
#                                         via read_ini for create.sh, attach.sh,
#                                         detach.sh and kill.sh; tmux session
#                                         name for the dashboard)
#   refresh_seconds         OPTIONAL  5  (read by team/scripts/dashboard/create.sh
#                                         via read_ini; pane refresh cadence)
#   operator_workbench_pct  OPTIONAL  40  (read by
#                                         team/scripts/dashboard/create.sh via
#                                         read_ini; operator window workbench
#                                         width in percent, 0 disables it)
#   operator_workbench_min_cols  OPTIONAL  160  (read by
#                                         team/scripts/dashboard/create.sh via
#                                         read_ini; narrow-window guard: no
#                                         workbench below this window width,
#                                         re-checked on every window resize)
#   operator_board_agents  OPTIONAL  merged  (read by
#                                         team/scripts/dashboard/create.sh via
#                                         read_ini; operator window board
#                                         columns: merged (one AGENTS column)
#                                         or split (the five role columns))
#   color_done              OPTIONAL  green  (this and the eight color_* keys
#                                         below are read by the
#                                         team/scripts/dashboard/ show-*.sh and
#                                         queue-pane.sh renderers via read_ini:
#                                         tmux colour names for the status and
#                                         label text they draw)
#   color_working           OPTIONAL  yellow
#   color_blocked           OPTIONAL  red
#   color_waiting           OPTIONAL  yellow
#   color_label             OPTIONAL  cyan
#   color_dim               OPTIONAL  white
#   color_header            OPTIONAL  cyan
#   color_halt              OPTIONAL  red
#   color_ok                OPTIONAL  green
#   status_max_width        OPTIONAL  320  (exported as
#                                         PGAI_DASHBOARD_STATUS_MAX_WIDTH by
#                                         config_export_tunables, environment
#                                         first; width budget of the status
#                                         lines status-bottom.sh and
#                                         status-right.sh render)
#   arm_timeout_seconds     OPTIONAL  20  (exported as
#                                         PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS by
#                                         config_export_tunables, environment
#                                         first; seconds create.sh waits with
#                                         no further pane reporting armed)
#   redraw_on_change        OPTIONAL  true  (true|false; load_config
#                                         refuses any other value; exported as
#                                         PGAI_DASHBOARD_REDRAW_ON_CHANGE by
#                                         config_export_tunables, environment
#                                         first; whether a pane loop skips a
#                                         render when none of its inputs
#                                         changed, false renders every tick
#                                         and also restores the previous
#                                         status bar and main-window
#                                         gathering: each main pane gathers
#                                         its own data)
#   slow_refresh_seconds    OPTIONAL  30  (exported as
#                                         PGAI_DASHBOARD_SLOW_REFRESH_SECONDS by
#                                         config_export_tunables, environment
#                                         first; whole seconds after which a
#                                         change+slow pane renders with no
#                                         input changed)
#   full_repaint_seconds    OPTIONAL  60  (exported as
#                                         PGAI_DASHBOARD_FULL_REPAINT_SECONDS by
#                                         config_export_tunables, environment
#                                         first; whole seconds after which any
#                                         pane renders regardless of change)
#   pane_debug_log_max_bytes  OPTIONAL  1048576  (read by
#                                         team/scripts/dashboard/lib/debug_log_cap.sh
#                                         via read_ini_into, not by load_config()
#                                         below; PGAI_DASHBOARD_PANE_DEBUG_LOG_MAX_BYTES
#                                         first; size cap of each pane debug log
#                                         and status-bottom.log, checked at most
#                                         once a minute: over it, the log is
#                                         copied to <name>.log.1 and truncated)
#
# [discovery] — exported by config_export_tunables (environment first)
#   settle_seconds          OPTIONAL  60  (PGAI_DISCOVERY_SETTLE_SECONDS: an
#                                         intake file younger than this is
#                                         left for the next tick; 0 disables)
#   reject_threshold        OPTIONAL  3   (PGAI_DISCOVERY_REJECT_THRESHOLD:
#                                         rejections before a file is
#                                         quarantined; also the attention
#                                         pane's warning bound)
#
# [docker]
#   docker_exe              OPTIONAL  docker  (read by
#                                              team/scripts/lib/docker_engine.sh
#                                              via read_ini; binary the
#                                              container launcher invokes)
#   container_name          OPTIONAL  pgai-kanban  (read by
#                                              team/scripts/container-up.sh,
#                                              container-down.sh and
#                                              container-status.sh via
#                                              read_ini; name of the
#                                              long-running kanban container.
#                                              Each script's --name flag
#                                              overrides it)
#   image                   OPTIONAL  pgai-kanban:latest  (read by
#                                              team/scripts/container-up.sh
#                                              via read_ini; image the
#                                              container runs, built by
#                                              docker/build.sh. The
#                                              --image-tag flag overrides it)
#   container_stop_timeout_seconds  OPTIONAL  1800  (read by
#                                              team/scripts/container-down.sh
#                                              via read_ini; seconds to wait
#                                              for running agent sessions
#                                              before stopping the container.
#                                              The --now flag skips the wait)
#   shell_prompt            OPTIONAL  (unset: the container's name in blue
#                                              and the directory in purple)
#                                              (read by
#                                              team/scripts/lib/container_prompt.sh
#                                              via read_ini_quoted; PS1 of a
#                                              shell on a terminal in the
#                                              container. none keeps the
#                                              user's own)
#
# [api]
#   host                    OPTIONAL  127.0.0.1  (read by
#                                                 team/pgai_agent_kanban/api/config.py;
#                                                 must be a loopback address
#                                                 while localhost_only is true)
#   localhost_only          OPTIONAL  true  (true: loopback bind and Host
#                                            check; false: bind every
#                                            interface and warn; read by
#                                            team/pgai_agent_kanban/api/config.py)
#   allowed_origins         OPTIONAL  localhost  (CORS origins: localhost,
#                                                 none, or a list of exact
#                                                 origins; read by
#                                                 team/pgai_agent_kanban/api/config.py)
#   port                    OPTIONAL  8300  (read by
#                                            team/pgai_agent_kanban/api/config.py)
#   shell_out_timeout_seconds  OPTIONAL  300  (seconds a route waits for an
#                                            operator script before stopping
#                                            it and answering HTTP 504; read
#                                            by team/pgai_agent_kanban/api/config.py)
#
# [governance]
#   budget_bytes_coder      OPTIONAL  86016  (read by
#                                             team/scripts/lint_governance_byte_budgets.sh
#                                             via read_ini; per-role byte
#                                             ceiling for the assembled
#                                             read-order catalog. Absent =
#                                             "unbudgeted", not enforced —
#                                             the shipped value above is the
#                                             current re-baselined ceiling,
#                                             not a load-time fallback.)
#   budget_bytes_tester     OPTIONAL  143360
#   budget_bytes_po         OPTIONAL  81920
#   budget_bytes_pm         OPTIONAL  102400
#   budget_bytes_writer     OPTIONAL  86016
#   budget_bytes_cm         OPTIONAL  126976
#   budget_bytes_overwatch  OPTIONAL  102400
#
# [wake]
#   max_tasks_per_wake      OPTIONAL  5
#   max_runtime_seconds     OPTIONAL  14400
#   pause_between_tasks     OPTIONAL  5
#   stop_on_blocked         OPTIONAL  false  (true = a BLOCKED task ends the project's batch)
#   stop_file               OPTIONAL  <kanban root>/STOP  (unset with STOP_FILE unset:
#                                         <temp root>/wakeup/stop is honoured too)
#   pm_max_tasks            OPTIONAL  15
#   max_task_seconds        OPTIONAL  5400
#   max_project_seconds     OPTIONAL  14400  (per-project runtime cap; 0 = disabled)
#   kill_grace_seconds      OPTIONAL  30
#   done_linger_seconds     OPTIONAL  120  (seconds a provider session may
#                                         outlive its task's DONE or WONT-DO
#                                         before the wake stops it; 0 = off)
#   transient_retry_cap     OPTIONAL  3  (single ceiling for the durable
#                                         ## Transient Retry record; see
#                                         transient_retry_limit in
#                                         overwatch_protocol.sh)
#   zero_progress_cap       OPTIONAL  3  (single ceiling for the durable
#                                         ## Zero Progress record — a SEPARATE
#                                         counter from transient_retry_cap
#                                         above; see zero_progress_cap() in
#                                         overwatch_protocol.sh. Read at
#                                         load_config() below; previously
#                                         missing from this registry despite
#                                         being read there.)
#   block_storm_window      OPTIONAL  3600  (seconds back from now; two
#                                         or more human-gated blocks
#                                         sharing one reason_code inside it
#                                         count as a systemic block storm
#                                         that gates a project's dispatch.
#                                         Exported as BLOCK_STORM_WINDOW by
#                                         load_config() below.)
#   block_hold_cap          OPTIONAL  3600  (seconds; the longest any
#                                         blocked-task dispatch hold lasts
#                                         from the block that began it.
#                                         Exported as BLOCK_HOLD_CAP by
#                                         load_config() below.)
#   usage_limit_pause_seconds  OPTIONAL  3600  (seconds dispatch to a
#                                         provider pauses fleet-wide after
#                                         its usage limit, when the
#                                         provider's output states no reset
#                                         time. Exported as
#                                         USAGE_LIMIT_PAUSE_SECONDS by
#                                         load_config() below.)
#   systemic_block_reasons  OPTIONAL  invalid_effort_config,workflow_type_unparseable,plugin_load_failed,branch_prefix_failed,invalid_assignment  (comma- or
#                                         space-separated Block Record
#                                         reason codes; one human-gated
#                                         block carrying any of them gates a
#                                         project's dispatch on its own.
#                                         Blank or absent means the default
#                                         list, owned by
#                                         pgai_agent_kanban.overwatch.
#                                         block_storm; "none" means no code.
#                                         An unknown code is warned about
#                                         and ignored, never refused.
#                                         Exported as SYSTEMIC_BLOCK_REASONS
#                                         by load_config() below.)
#   lock_wait_seconds       OPTIONAL  120  (seconds a wake waits, with
#                                         backoff, for a repo lock a wake
#                                         chain holds before it defers;
#                                         0 = one attempt. Exported as
#                                         LOCK_WAIT_SECONDS; read by
#                                         lib/wake_lock_wait.sh.)
#   lock_starvation_firings  OPTIONAL  3  (consecutive firings a role may
#                                         defer on repo-lock contention
#                                         with a BACKLOG task before the
#                                         starvation warning, after which
#                                         PM wakes skip discovery while
#                                         that task is ready; 0 = guard
#                                         off. Exported as
#                                         LOCK_STARVATION_FIRINGS.)
#   model_preflight_ttl_seconds  OPTIONAL  3600  (seconds a codex model
#                                         preflight PASS is remembered per
#                                         model; 0 = check every firing
#                                         with a task to dispatch. Exported
#                                         as MODEL_PREFLIGHT_TTL_SECONDS;
#                                         read by lib/provider_codex.sh.)
#   model_preflight_timeout_seconds  OPTIONAL  60  (seconds the codex model
#                                         preflight call may run before it
#                                         is stopped and fails; 0 = no
#                                         bound. Exported as
#                                         MODEL_PREFLIGHT_TIMEOUT_SECONDS;
#                                         read by lib/provider_codex.sh.)
#   idle_full_pass_minutes  OPTIONAL  10  (longest a project's idle stamp
#                                         lets firings skip a project whose
#                                         inputs have not changed since a
#                                         clean idle pass; 0 = no idle stamp
#                                         or halt marker, every firing starts
#                                         every batch. Exported as
#                                         IDLE_FULL_PASS_MINUTES.)
#   remote_timeout_seconds  OPTIONAL  30  (seconds any one remote contact
#                                         of the wake's own passes -- git
#                                         fetch, ls-remote -- may run before
#                                         it is given up as a failed
#                                         contact; 0 = no bound. Exported
#                                         as REMOTE_TIMEOUT_SECONDS; read by
#                                         pp_git_remote_contact.)
#   fetch_every_pass        OPTIONAL  false  (true = the wake's own passes
#                                         run git fetch on every PM pass,
#                                         not only before minting a release
#                                         version; true|false only. Exported
#                                         as FETCH_EVERY_PASS.)
#
# [models.claude]   — all OPTIONAL, default "" unless a line names a shipped value
#   default                               — shipped value "claude-sonnet-5-5";
#                                           fallback model for any unset role.
#                                           kanban.cfg_example ships the value;
#                                           absent or empty, the provider CLI
#                                           picks its own model (not a
#                                           load-time fallback).
#   pm, coder, writer, tester, cm, po    — per-role overrides
#   summary                               — the model of each one-line
#                                           summary project-summary.sh
#                                           --llm makes; empty means
#                                           default (config_summary_model)
# [models.codex]    — all OPTIONAL, default "" unless a line names a shipped value
#   default                               — shipped value "gpt-6.1-sol";
#                                           fallback model for any unset role,
#                                           shipped and read when absent the
#                                           same way as the claude default.
#   pm, coder, writer, tester, cm, po    — per-role overrides
#   summary                               — as [models.claude] summary
#
# [cleanup]  — resolved for team/scripts/cleanup/cleanup.sh and
#              cleanup_logs.sh by config_cleanup_tunables (environment
#              over cfg)
#   retention_days          OPTIONAL  30
#   trivial_log_bytes       OPTIONAL  1700
#   trivial_log_hours       OPTIONAL  6
#   task_retention_days     OPTIONAL  7
#   scratch_max_days        OPTIONAL  7
#   cron_log_max_bytes      OPTIONAL  52428800  (cleanup_logs.sh: a
#                                          logs/cron-*.log larger than this
#                                          is renamed to .1, logs/pseudocron.log
#                                          copied to .1 and emptied; 0 = no
#                                          rotation)
#   cron_log_keep           OPTIONAL  4     (rotated copies kept per cron log
#                                          and pseudocron.log)
#   batch_log_keep          OPTIONAL  20000 (newest logs/agents/*.log kept;
#                                          0 = no cap)
#
# [release]  — deferral-posture keys. Shared by kanban.cfg
#              (framework-wide default) and a project's own project.cfg
#              (per-project override); both cfg formats are read through
#              this same registry. Booleans are spelled true/false ONLY —
#              'on'/'off' refuse loud naming the accepted set rather than
#              resolving silently into a posture nobody asked for. An
#              absent key takes its documented default and narrates that
#              fact once per run, not once per read.
#   deferred_bugs           OPTIONAL  false  (true|false — master switch:
#                                              whether bugs are deferred at
#                                              all. false = every bug opens
#                                              its own RC as today.)
#   deferred_bug_level      OPTIONAL  low    (low|medium|high — defers every
#                                              bug AT OR BELOW this severity;
#                                              a bug ABOVE the level still
#                                              triggers an RC normally. high
#                                              defers ALL bugs, which means
#                                              no bug can ever trigger an RC
#                                              on its own while level=high —
#                                              bugs run only once deferral
#                                              is lowered or lifted.)
#   defer_piggyback         OPTIONAL  true   (true|false — when a bug ABOVE
#                                              the level triggers an RC,
#                                              whether every currently-
#                                              deferred bug rides along with
#                                              it. false = the triggering
#                                              bug ships alone.)
#   deferred_max_age_days   OPTIONAL  ""     (whole number of days, or unset
#                                              for no bound. When every
#                                              open bug is deferred and the
#                                              oldest one's **Date:** is
#                                              more than this many days
#                                              ago, discovery opens a
#                                              bugfix bundle of the
#                                              deferred bugs. NOT read by
#                                              load_config() below —
#                                              resolved and validated by
#                                              resolve_defer_posture in
#                                              defer_posture.sh and its
#                                              Python twin
#                                              lib/defer_posture.py,
#                                              project.cfg > kanban.cfg >
#                                              unset.)
#   deferred_max_count      OPTIONAL  ""     (whole number, or unset for no
#                                              bound. When every open bug
#                                              is deferred and MORE than
#                                              this many are, discovery
#                                              opens a bugfix bundle of the
#                                              deferred bugs. Resolved like
#                                              deferred_max_age_days.)
#   bundle_mixing           OPTIONAL  separate (separate|ride-along —
#                                              separate keeps deferred bugs
#                                              out of requirement RCs;
#                                              ride-along lets the PM add up
#                                              to ride_along_max of them to
#                                              one. Resolved like
#                                              deferred_max_age_days.)
#   ride_along_max          OPTIONAL  3      (whole number — the most
#                                              deferred bugs one requirement
#                                              RC may carry under
#                                              bundle_mixing=ride-along.
#                                              Resolved like
#                                              deferred_max_age_days.)
#   deep_verify             OPTIONAL  weekly (weekly|off — the DEEP-VERIFY
#                                              scheduled-dispatch cadence.
#                                              Validated by load_config()
#                                              but NOT exported: read by
#                                              pp_deep_verify_mode() in
#                                              project_paths.sh, which
#                                              checks project.cfg first,
#                                              then this kanban.cfg value,
#                                              then defaults to weekly.
#                                              EXCEPTION to the
#                                              boolean-strictness rule
#                                              above: true|false are ALSO
#                                              accepted as aliases —
#                                              true=weekly, false=off — so
#                                              this key alone tolerates both
#                                              vocabularies rather than
#                                              wedging a cfg file already
#                                              shipped with one spelling.)
#   max_rc_retries          OPTIONAL  3  (NOT read/validated by load_config()
#                                         below — read by pp_max_rc_retries()
#                                         in team/scripts/lib/project_paths.sh,
#                                         which checks project.cfg first, then
#                                         falls back to this kanban.cfg value,
#                                         and fails loud only when the key is
#                                         absent from BOTH. Listed here anyway
#                                         because [release] is the one section
#                                         genuinely shared by both cfg files —
#                                         see the section header above.)
#   deep_verify_freshness_window_days  OPTIONAL  7  (kanban.cfg only; exported
#                                         as PGAI_DEEP_VERIFY_FRESHNESS_WINDOW_DAYS
#                                         by config_export_tunables, environment
#                                         first; days a built deep-verify record
#                                         stays fresh for the pre-release check)
#   deep_verify_offhours_window  OPTIONAL  03:00-03:59  (HH:MM-HH:MM UTC; NOT
#                                         read/validated by load_config() —
#                                         read by pp_deep_verify_offhours_
#                                         window() in project_paths.sh, which
#                                         checks project.cfg first, then this
#                                         kanban.cfg value, then this
#                                         default. A malformed value counts
#                                         as absent at its tier, with one
#                                         warning, rather than refusing — a
#                                         scheduling nicety, not an invariant.)
#   overwatch_resolve       OPTIONAL  false (NOT read/validated by
#                                         load_config() below — read by
#                                         pp_overwatch_resolve() in
#                                         team/scripts/lib/project_paths.sh,
#                                         which checks project.cfg first,
#                                         then falls back to this kanban.cfg
#                                         value. Unlike max_rc_retries, absent
#                                         from BOTH resolves to 'false' —
#                                         never an error, never 'true'. Only
#                                         an unrecognized non-boolean value
#                                         refuses, dual-channel. Listed here
#                                         anyway because [release] is the one
#                                         section genuinely shared by both cfg
#                                         files — see the section header
#                                         above.)
#   ship_posture            OPTIONAL  N/A (no built-in value; NOT
#                                         read/validated by load_config()
#                                         below — read by pp_ship_posture()
#                                         in team/scripts/lib/project_paths.sh
#                                         and its Python counterpart
#                                         resolve_ship_posture() in
#                                         team/pgai_agent_kanban/overwatch/
#                                         resolution_matrix.py, which check
#                                         project.cfg first, then fall back
#                                         to this kanban.cfg value.
#                                         matrix|always: matrix applies the
#                                         ship-policy matrix as written;
#                                         always ships through the triggers
#                                         the posture covers and records
#                                         what they would have stopped on,
#                                         whatever the project's
#                                         push_to_remote. The one posture
#                                         key: absent or blank in BOTH, or
#                                         an unrecognized value, resolves to
#                                         'matrix' with one warning line and
#                                         one operator inbox entry per
#                                         project — never a refusal. The
#                                         shipped kanban.cfg_example sets
#                                         always.)
#   container_images        OPTIONAL  ""  (NOT read/validated by
#                                         load_config() below — read from
#                                         kanban.cfg only by
#                                         team/scripts/lib/container_tier.sh
#                                         when an operator runs a
#                                         container-tier harness without
#                                         --image. Image names from
#                                         team/config/container-images.txt,
#                                         separated by commas or spaces, or
#                                         "all". Empty or absent: the
#                                         harness lists the images and
#                                         builds nothing. An undeclared name
#                                         is refused by the harness.)
#   hook_timeout_seconds    OPTIONAL  900 (NOT read/validated by
#                                         load_config() below — read from
#                                         kanban.cfg only by cm/release.sh
#                                         (for _run_release_hook in
#                                         lib/cm/release_hook_runner.sh) and
#                                         by team/pgai_agent_kanban/cm/ship.py.
#                                         The default is defined once, in
#                                         pgai_agent_kanban.lib.hook_timeout;
#                                         bash reads it through
#                                         config_release_hook_timeout_seconds_default.
#                                         Seconds a release hook, and its
#                                         resolver, may run before its
#                                         process group is stopped and the
#                                         hook fails with rc=124. A positive
#                                         whole number; anything else warns
#                                         and the default is used.)
#   scripted_cm             OPTIONAL  false (NOT read/validated by
#                                         load_config() below -- read from
#                                         kanban.cfg only, through
#                                         config_get, by
#                                         wd_cm_scripted_key_enabled in
#                                         team/scripts/lib/wake_cm_scripted.sh;
#                                         a project.cfg line has no effect.
#                                         Exactly true|false: true lets
#                                         wd_prepare_task mark a CM open-rc
#                                         or release task as a scripted
#                                         operation. Absent or empty reads
#                                         as false; any other value (True,
#                                         on, yes) is refused once per wake
#                                         batch, naming the value and the
#                                         file, and reads as false.)
#
# [locks]  — the second section shared by kanban.cfg (framework-wide
#            default) and a project's own project.cfg (per-project
#            override), alongside [release] above.
#   stale_lock_reap_after_wake_periods  OPTIONAL  3  (NOT read/validated by
#                                         load_config() below — read by
#                                         pp_stale_lock_reap_after_wake_periods()
#                                         in team/scripts/lib/project_paths.sh,
#                                         which checks project.cfg first, then
#                                         falls back to this kanban.cfg value,
#                                         defaulting to 3 when absent from
#                                         both. Consumed by
#                                         team/scripts/lib/lock_provenance.sh's
#                                         pgai_lock_acquire contention-path
#                                         reaper: a contended lock older than
#                                         this many wake periods is reaped
#                                         purely on age, independent of its
#                                         recorded holder's pid liveness. Also
#                                         read by the lane verdict's
#                                         STUCK-LOCK correlation
#                                         (pgai_agent_kanban.ops.locks.
#                                         project_stale_age_threshold, the
#                                         Python form of that file's
#                                         pgai_lock_stale_age_threshold_seconds)
#                                         -- the same key, never a second
#                                         threshold.)
#
# [overwatch]  — the third section shared by kanban.cfg (framework-wide
#                default) and a project's own project.cfg (per-project
#                override), alongside [release] and [locks] above.
#   block_triage            OPTIONAL  true  (NOT read/validated by
#                                         load_config() below — read by
#                                         pp_block_triage() in
#                                         team/scripts/lib/project_paths.sh
#                                         and its Python counterpart
#                                         resolve_block_triage() in
#                                         team/pgai_agent_kanban/overwatch/
#                                         resolution_matrix.py, which check
#                                         project.cfg first, then fall back
#                                         to this kanban.cfg value. true|false
#                                         only: true lets OVERWATCH's
#                                         block-triage sweep act on a Block
#                                         Record; false keeps it to writing
#                                         the record and its diagnosis.
#                                         Absent or blank in BOTH resolves to
#                                         'true'; an unrecognized value
#                                         refuses, dual-channel.)
#   requeue_budget          OPTIONAL  3     (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_requeue_budget() in
#                                         team/pgai_agent_kanban/overwatch/
#                                         block_requeue.py, which checks
#                                         project.cfg first, then falls
#                                         back to this kanban.cfg value,
#                                         then to 3. How many times block
#                                         triage may requeue one task over
#                                         the life of its Block Record,
#                                         across block reasons and epochs;
#                                         once spent, the block goes to its
#                                         classifier row's decision. A
#                                         non-negative whole number; any
#                                         other value refuses, dual-channel.)
#   leaked_listener_min_age_seconds OPTIONAL 3600 (NOT read/validated by
#                                         load_config() below — read by
#                                         _cll_min_age_seconds() in
#                                         team/scripts/lib/overwatch-checks/
#                                         check-leaked-listeners.sh, from
#                                         kanban.cfg only. Seconds a listener
#                                         under the temp root must have run
#                                         before it counts as leaked. A
#                                         non-negative whole number; any other
#                                         value is reported and 3600 used.)
#   runaway_releases_per_hour     OPTIONAL  5
#   runaway_rc_cycles_per_day     OPTIONAL  2
#   runaway_reason_repeats        OPTIONAL  3
#   runaway_inbox_entries_per_day OPTIONAL  20
#                                         (validated, never exported, by
#                                         load_config() below — read by
#                                         resolve_thresholds() in
#                                         team/pgai_agent_kanban/
#                                         overwatch/runaway.py, which checks
#                                         project.cfg first, then falls back
#                                         to this kanban.cfg value, then to
#                                         the default. The runaway detector's
#                                         thresholds: exceeding one halts the
#                                         project. A non-negative whole
#                                         number, 0 turns the counter off;
#                                         blank keeps the default. Any other
#                                         value refuses dual-channel at load,
#                                         naming the key, in whichever cfg
#                                         file load_config() is handed.)
#   halt_after_auto_resume  OPTIONAL  false (NOT read/validated by
#                                         load_config() below — resolved by
#                                         resolve_halt_after_auto_resume() in
#                                         team/pgai_agent_kanban/overwatch/
#                                         runaway.py, project.cfg first, then
#                                         this kanban.cfg value. true|false
#                                         only: whether a completed HALT-AFTER
#                                         HALT may be cleared to an inbox
#                                         entry. An unrecognized value
#                                         refuses, dual-channel.)
#   verb_timeout_seconds    OPTIONAL  3600 (NOT read/validated by
#                                         load_config() below — read from
#                                         kanban.cfg only by
#                                         resolve_verb_timeout_seconds() in
#                                         team/pgai_agent_kanban/overwatch/
#                                         resolution_stage.py. Seconds one
#                                         verb script the resolution stage
#                                         runs may take before its process
#                                         group is stopped and the verb
#                                         fails with reason code
#                                         overwatch.verb-timeout. A positive
#                                         whole number; anything else warns
#                                         and the default is used.)
#
# [archive]  — the fourth section shared by kanban.cfg (framework-wide
#              default) and a project's own project.cfg (per-project
#              override), alongside [release], [locks] and [overwatch].
#   archive_count           OPTIONAL  55  (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_archive_count() in
#                                         team/pgai_agent_kanban/archive/
#                                         config.py, which checks
#                                         project.cfg first, then falls
#                                         back to this kanban.cfg value,
#                                         then to 55. How many of the newest
#                                         items per category (bugs,
#                                         priorities, requirements, tasks)
#                                         stay live when finished work is
#                                         archived; 0 disables archiving.
#                                         A non-integer or negative value
#                                         is refused dual-channel and the
#                                         run archives nothing — a wake or
#                                         release never stops over it.)
#
# [codegraph]  — the fifth section shared by kanban.cfg (framework-wide
#                default) and a project's own project.cfg (per-project
#                override), alongside [release], [locks], [overwatch]
#                and [archive].
#   enabled                 OPTIONAL  auto  (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_settings() in
#                                         team/pgai_agent_kanban/codegraph/
#                                         census.py, which checks
#                                         project.cfg first, then falls
#                                         back to this kanban.cfg value,
#                                         then to auto. auto|true|false,
#                                         case ignored: auto and true apply
#                                         the code graph's state rules,
#                                         false makes the graph unavailable
#                                         for the project. Any other value
#                                         is refused dual-channel and the
#                                         graph is unavailable for that
#                                         project; nothing else stops.)
#   min_coverage_pct        OPTIONAL  80    (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_settings() in
#                                         team/pgai_agent_kanban/codegraph/
#                                         census.py, project.cfg first,
#                                         then this kanban.cfg value, then
#                                         80. The least share of source
#                                         files, in percent, the graph must
#                                         index to be offered. A number
#                                         from 0 to 100, a fraction and a
#                                         trailing % accepted; any other
#                                         value is refused as for enabled.)
#   map_budget_lines        OPTIONAL  200   (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_budgets() in
#                                         team/pgai_agent_kanban/codegraph/
#                                         census.py, project.cfg first,
#                                         then this kanban.cfg value, then
#                                         200. The most lines of the repo
#                                         map a PM task prompt carries; 0
#                                         turns the dispatched map off. A
#                                         non-negative whole number; any
#                                         other value warns once naming the
#                                         key and the file and the default
#                                         is used — the graph is still
#                                         offered.)
#   pack_budget_lines       OPTIONAL  150   (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_budgets() as for
#                                         map_budget_lines, then 150. The
#                                         most lines of the context pack a
#                                         CODER task prompt carries; 0 turns
#                                         the dispatched pack off. Accepted
#                                         and warned as for
#                                         map_budget_lines.)
#   doc_list_budget_lines   OPTIONAL  60    (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_budgets() as for
#                                         map_budget_lines, then 60. The
#                                         most lines of the doc list a
#                                         WRITER or TESTER task prompt
#                                         carries; 0 turns the dispatched
#                                         doc list off. Accepted and warned
#                                         as for map_budget_lines.)
#   doc_links               OPTIONAL  true  (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_doc_links() in
#                                         team/pgai_agent_kanban/codegraph/
#                                         census.py, project.cfg first,
#                                         then this kanban.cfg value, then
#                                         true. Exactly true|false:
#                                         whether a build reads the
#                                         project's doc files; false skips
#                                         the doc pass. Any other value
#                                         (True, on, yes) is refused with
#                                         one warning naming the key, the
#                                         value and the file, and the
#                                         default is used —
#                                         the graph's state is unaffected.)
#   doc_paths               OPTIONAL  *.md  (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_doc_links() as for
#                                         doc_links, then *.md. Which files
#                                         are doc files: comma-separated
#                                         shell-style patterns matched
#                                         against the root-relative path,
#                                         * matching across /. A blank
#                                         entry or an unclosed [ warns as
#                                         for doc_links.)
#   doc_exclude             OPTIONAL  CHANGELOG.md, release-notes/*
#                                         (NOT read/validated by
#                                         load_config() below — read by
#                                         resolve_doc_links() as for
#                                         doc_links, then the default
#                                         shown. Doc files doc_paths names
#                                         that are not read; patterns,
#                                         accepted and warned as for
#                                         doc_paths.)
#   dispatch_build_seconds  OPTIONAL  60    (NOT read/validated by
#                                         load_config() below — read from
#                                         kanban.cfg only, never
#                                         project.cfg, by
#                                         resolve_build_seconds() in
#                                         team/pgai_agent_kanban/codegraph/
#                                         dispatch.py. Seconds a task
#                                         dispatch or the RC prebuild waits
#                                         for a graph build or refresh
#                                         before the build's process group
#                                         is stopped and the graph is
#                                         unavailable (build exceeded N s).
#                                         A positive whole number; anything
#                                         else warns and the default is
#                                         used.)
#
# [testing]  — gated test-suite settings. Kanban-wide only: no
#              project.cfg overrides these keys. (project.cfg has a
#              [testing] section of its own with different keys — the
#              project's runner commands, registered in project_paths.sh's
#              Key Registry.) NOT
#              read/validated by load_config() below — a malformed value
#              here must not stop a wake that never runs a suite. The test
#              runners read each key through its resolver at the bottom of
#              this file — config_testing_workers, config_testing_coverage
#              and config_testing_pre_merge_affected_cap — which apply the
#              default, narrate it once, and refuse an unrecognized value
#              dual-channel. detached_wait_seconds and live_temp_check
#              are the exceptions: their resolvers,
#              config_testing_detached_wait_seconds and
#              config_testing_live_temp_check, apply an absent key's
#              default silently and answer an invalid value with one
#              warning line and the default, never a refusal.
#   workers                 OPTIONAL  3      (non-negative whole number —
#                                              the bounded parallel worker
#                                              budget the gated runners
#                                              hand to pytest-xdist. 0 or 1
#                                              means serial. Decimal digits
#                                              only; leading zeros are
#                                              normalised, so '03' reads as
#                                              3. Absent or blank = 3, the
#                                              same value kanban.cfg_example
#                                              ships, so an install whose
#                                              kanban.cfg predates this key
#                                              gets the bounded budget too.)
#   coverage                OPTIONAL  false  (true|false — whether the gated
#                                              runners may collect coverage.
#                                              Booleans are spelled
#                                              true/false ONLY; 'on'/'off'
#                                              refuse naming the accepted
#                                              set.)
#   pre_merge_affected_cap  OPTIONAL  60     (non-negative whole number —
#                                              the most affected test files
#                                              a pre-merge run selects; a
#                                              cap on files, not a worker
#                                              count. 0 means no cap.
#                                              Decimal digits only; leading
#                                              zeros are normalised. Absent
#                                              or blank = 60.)
#   detached_wait_seconds   OPTIONAL  110    (whole number from 1 to 3600 —
#                                              the seconds one
#                                              run-detached.sh wait (or
#                                              start --wait) call waits
#                                              when no --seconds is given;
#                                              110 returns inside a
#                                              120-second tool timeout.
#                                              Decimal digits only; leading
#                                              zeros are normalised. Absent
#                                              or blank = 110, silently;
#                                              any other value warns once
#                                              and uses 110.)
#   live_temp_check         OPTIONAL  warn   (warn|fail|off — what the
#                                              unit runner does with an
#                                              entry the suite added to
#                                              the live temp root that no
#                                              wake, dashboard or cron
#                                              makes: warn records a
#                                              quality finding and keeps
#                                              pytest's exit code, fail
#                                              also makes the run exit 1,
#                                              off takes no listing.
#                                              Absent or blank = warn,
#                                              silently; any other value
#                                              warns once and reads as
#                                              warn.)
#
# [install]  — install and upgrade settings. Kanban-wide only. NOT read by
#              load_config() below; the crontab step, install-pseudocron.sh
#              and upgrade.sh read it.
#   crontab_backups_keep    OPTIONAL  10     (whole number of 1 or more —
#                                              how many crontab backups in
#                                              $HOME the crontab step keeps.
#                                              Read by
#                                              team/scripts/lib/safe_overwrite.sh
#                                              via read_ini; an invalid
#                                              value is refused dual-channel
#                                              and the crontab is left
#                                              unchanged. Absent or blank =
#                                              10.)
#   pseudocron_backups_keep OPTIONAL  10     (whole number of 1 or more —
#                                              how many pseudocron.cfg
#                                              backups in $HOME
#                                              install-pseudocron.sh keeps,
#                                              counted apart from the
#                                              crontab backups. Read by
#                                              team/scripts/lib/safe_overwrite.sh
#                                              via read_ini; an invalid
#                                              value is refused dual-channel
#                                              and pseudocron.cfg is left
#                                              unchanged. Absent or blank =
#                                              10.)
#   upgrade_backups_keep    OPTIONAL  3      (whole number of 1 or more —
#                                              how many pre-upgrade backup
#                                              tarballs of this root in
#                                              $HOME upgrade.sh keeps after
#                                              the VERSION stamp. Read by
#                                              team/scripts/lib/safe_overwrite.sh
#                                              via read_ini; an invalid
#                                              value is refused dual-channel,
#                                              no tarball is deleted and
#                                              the upgrade still finishes.
#                                              Absent or blank = 3.)

# ---------------------------------------------------------------------------
# Bootstrap: the path helpers (path_builtins.sh), from this file's own
# directory -- BASH_SOURCE[0] by parameter expansion, since the helpers are
# not defined yet; bash has just opened this file by that path, so a
# relative one still resolves.
# ---------------------------------------------------------------------------
_CONFIG_LOADER_SOURCE_DIR="${BASH_SOURCE[0]%/*}"
[[ "$_CONFIG_LOADER_SOURCE_DIR" == "${BASH_SOURCE[0]}" ]] && _CONFIG_LOADER_SOURCE_DIR="."
# shellcheck source=path_builtins.sh
source "${_CONFIG_LOADER_SOURCE_DIR}/path_builtins.sh"

# This file's directory twice, resolved once at load. _CONFIG_LOADER_SOURCE_DIR
# is what `dirname` prints for the path this file was sourced by, and names
# the files sourced from beside it; _CONFIG_LOADER_LIB_DIR is the same
# directory as an absolute path (empty when it cannot be entered), so no
# function depends on the caller's current directory or on whether this
# file was named by a relative path.
path_dirname_into _CONFIG_LOADER_SOURCE_DIR "${BASH_SOURCE[0]}"
path_abs_dir_into _CONFIG_LOADER_LIB_DIR "${BASH_SOURCE[0]}" 2>/dev/null || _CONFIG_LOADER_LIB_DIR=""

# ---------------------------------------------------------------------------
# Bootstrap: ensure read_ini is available.
# If ini_parser.sh has already been sourced (the normal case when wake_common.sh
# sources us), this is a cheap no-op guard. load_config, config_startup_prelude
# and config_export_tunables read through its load scope (ini_scope_open and
# read_ini_into), so ini_parser.sh must carry them.
# ---------------------------------------------------------------------------
if ! command -v read_ini >/dev/null 2>&1 \
    || ! command -v list_ini_keys >/dev/null 2>&1 \
    || ! command -v list_ini_sections >/dev/null 2>&1 \
    || ! command -v read_ini_into >/dev/null 2>&1 \
    || ! command -v ini_scope_open >/dev/null 2>&1; then
    # shellcheck source=ini_parser.sh
    source "${_CONFIG_LOADER_SOURCE_DIR}/ini_parser.sh"
fi

# ---------------------------------------------------------------------------
# Bootstrap: ensure the shared dual-channel error-contract emitter is
# available. Every [release] posture-key refusal below speaks through
# pgai_emit_error_contract rather than a bare "echo ... >&2" — see
# team/SOP-core.md ("Gates and Refusals") for why every new gate must.
# ---------------------------------------------------------------------------
if ! command -v pgai_emit_error_contract >/dev/null 2>&1; then
    # shellcheck source=error_contract.sh
    source "${_CONFIG_LOADER_SOURCE_DIR}/error_contract.sh"
fi

# ---------------------------------------------------------------------------
# Bootstrap: ensure the temp root wrapper is available. load_config resolves
# PGAI_AGENT_KANBAN_TEMP_DIR through pgai_temp_dir rather than reading
# [paths] itself, so the framework has one bash copy of that rule.
# ---------------------------------------------------------------------------
if ! command -v pgai_temp_dir >/dev/null 2>&1; then
    # shellcheck source=temp.sh
    source "${_CONFIG_LOADER_SOURCE_DIR}/temp.sh"
fi

# ---------------------------------------------------------------------------
# Bootstrap: the operator inbox writer (operator_inbox_notice,
# operator_inbox_project), loaded with this file so a script that sources the
# loader has it. Guarded against double-sourcing in its own file.
# ---------------------------------------------------------------------------
# shellcheck source=operator_inbox_notice.sh
source "${_CONFIG_LOADER_SOURCE_DIR}/operator_inbox_notice.sh"

# ---------------------------------------------------------------------------
# _CONFIG_LOADER_CFG_PATH — set by load_config; used by config_get.
# ---------------------------------------------------------------------------
_CONFIG_LOADER_CFG_PATH=""

# ---------------------------------------------------------------------------
# _CONFIG_LOADER_KNOWN_KEYS — the Key Registry above in machine-readable
# form: one "section:key" token per accepted key. The set of known sections
# is derived from it. load_config() warns on any section or key in the
# cfg file that is not here; see _config_loader_warn_unknown_entries.
# Keep this array and the comment registry above in step — the unit test
# for this module compares them.
# ---------------------------------------------------------------------------
_CONFIG_LOADER_KNOWN_KEYS=(
    paths:dev_tree_path paths:tmp_root paths:tmp_subdir
    paths:cleanup_retention_days paths:worktree_base
    providers:ai_auth_mode providers:active
    providers:available providers:llm_thinking_enabled providers:llm_effort
    providers:prompt_files providers:stack_in_system_prompt
    chain:pm_mode
    dashboard:rows_per_column dashboard:min_rows_per_column
    dashboard:max_rows_per_column dashboard:min_rows_per_project
    dashboard:max_rows_per_project dashboard:max_rows
    dashboard:dashboard_status_glyph dashboard:snapshot_ttl_seconds
    dashboard:event_band_read_bound_lines dashboard:session_name
    dashboard:refresh_seconds dashboard:operator_workbench_pct
    dashboard:operator_workbench_min_cols dashboard:operator_board_agents
    dashboard:color_done dashboard:color_working
    dashboard:color_blocked dashboard:color_waiting dashboard:color_label
    dashboard:color_dim dashboard:color_header dashboard:color_halt
    dashboard:color_ok dashboard:status_max_width dashboard:arm_timeout_seconds
    dashboard:redraw_on_change dashboard:slow_refresh_seconds
    dashboard:full_repaint_seconds dashboard:pane_debug_log_max_bytes
    discovery:settle_seconds discovery:reject_threshold
    docker:docker_exe docker:container_name docker:image
    docker:container_stop_timeout_seconds docker:shell_prompt
    api:host api:port api:shell_out_timeout_seconds api:localhost_only
    api:allowed_origins
    governance:budget_bytes_coder governance:budget_bytes_tester
    governance:budget_bytes_po governance:budget_bytes_pm
    governance:budget_bytes_writer governance:budget_bytes_cm
    governance:budget_bytes_overwatch
    wake:max_tasks_per_wake wake:max_runtime_seconds wake:pause_between_tasks
    wake:stop_on_blocked wake:stop_file wake:pm_max_tasks
    wake:max_task_seconds wake:max_project_seconds wake:kill_grace_seconds
    wake:done_linger_seconds
    wake:transient_retry_cap wake:zero_progress_cap wake:block_storm_window
    wake:block_hold_cap wake:systemic_block_reasons wake:lock_wait_seconds
    wake:usage_limit_pause_seconds
    wake:lock_starvation_firings
    wake:model_preflight_ttl_seconds wake:model_preflight_timeout_seconds
    wake:idle_full_pass_minutes wake:remote_timeout_seconds
    wake:fetch_every_pass
    models.claude:default models.claude:pm models.claude:coder
    models.claude:writer models.claude:tester models.claude:cm
    models.claude:po models.claude:summary
    models.codex:default models.codex:pm models.codex:coder
    models.codex:writer models.codex:tester models.codex:cm models.codex:po
    models.codex:summary
    cleanup:retention_days cleanup:trivial_log_bytes cleanup:trivial_log_hours
    cleanup:task_retention_days cleanup:scratch_max_days
    cleanup:cron_log_max_bytes cleanup:cron_log_keep cleanup:batch_log_keep
    release:deferred_bugs release:deferred_bug_level release:defer_piggyback
    release:deferred_max_age_days release:deferred_max_count
    release:bundle_mixing release:ride_along_max
    release:deep_verify release:max_rc_retries
    release:deep_verify_offhours_window release:overwatch_resolve
    release:deep_verify_freshness_window_days
    release:ship_posture
    release:container_images release:hook_timeout_seconds
    release:scripted_cm
    locks:stale_lock_reap_after_wake_periods
    overwatch:block_triage overwatch:requeue_budget
    overwatch:leaked_listener_min_age_seconds
    overwatch:runaway_releases_per_hour overwatch:runaway_rc_cycles_per_day
    overwatch:runaway_reason_repeats overwatch:runaway_inbox_entries_per_day
    overwatch:halt_after_auto_resume overwatch:verb_timeout_seconds
    archive:archive_count
    codegraph:enabled codegraph:min_coverage_pct codegraph:dispatch_build_seconds
    codegraph:map_budget_lines codegraph:pack_budget_lines
    codegraph:doc_list_budget_lines
    codegraph:doc_links codegraph:doc_paths codegraph:doc_exclude
    testing:workers testing:coverage testing:pre_merge_affected_cap
    testing:detached_wait_seconds testing:live_temp_check
    install:crontab_backups_keep install:pseudocron_backups_keep
    install:upgrade_backups_keep
)

# ---------------------------------------------------------------------------
# _CONFIG_LOADER_RETIRED_KEYS — keys an earlier kanban.cfg_example seeded
# into installs that nothing reads any more, one "section:key" token each.
# They are deliberately outside the Key Registry and _CONFIG_LOADER_KNOWN_KEYS:
# no code reads them and no document needs to describe them. load_config()
# ignores a retired key's value exactly as it ignores an unknown one, but
# narrates it as a one-line NOTE whose remedy deletes the line, rather than
# the unknown-key WARNING, whose nearest-name hint would suggest renaming
# it onto a live key that the section already carries.
#
#   providers:initial  the provider install.sh once wrote into a brand-new
#                      kanban.cfg; [providers] active is the only provider
#                      selector read at runtime.
#   release:ship_posture_confirm_remote
#                      the second key ship_posture = always once needed on a
#                      push_to_remote = true lane; [release] ship_posture
#                      alone sets the posture. The posture resolvers narrate
#                      it too, with their own NOTE line, and ignore its value.
# ---------------------------------------------------------------------------
_CONFIG_LOADER_RETIRED_KEYS=(
    providers:initial
    release:ship_posture_confirm_remote
)

# ---------------------------------------------------------------------------
# CONFIG_LOADER_WAKE_ENV_NAMES — every environment variable load_config()
# exports for a [wake] key, one name per key (the key upper-cased). Each
# of them resolves env-over-cfg: a name already set in the environment
# wins over the cfg value, which is the documented operator override
# (`LOCK_WAIT_SECONDS=30 wake-batch.sh ...`). The flip side is that a
# process launched from inside a wake inherits every one of them, and a
# nested load_config against a different kanban.cfg reads those inherited
# values as overrides. A caller that must let a different kanban.cfg's
# [wake] section govern -- the gated test runners, before pytest; a test
# fixture building a sandboxed wake's environment -- unsets these names
# first. tests/fixtures/scrubbed_subprocess_env.py carries the Python twin
# (WAKE_TUNABLE_ENV_NAMES); the unit test test_wake_env_names_scrub.py
# fails when either list and the [wake] exports below disagree.
# The names in CONFIG_LOADER_WAKE_PASS_ONLY_NAMES are the exception: only
# the wake's own pass reads them, so the dispatch path
# (_wd_dispatch_without_wake_pass_env, wake_driver_invoke.sh) leaves them
# out of a dispatched agent's environment, every role's alike.
# ---------------------------------------------------------------------------
CONFIG_LOADER_WAKE_ENV_NAMES=(
    MAX_TASKS_PER_WAKE MAX_RUNTIME_SECONDS PAUSE_BETWEEN_TASKS
    STOP_ON_BLOCKED STOP_FILE STOP_FILE_SOURCE PM_MAX_TASKS
    MAX_TASK_SECONDS MAX_PROJECT_SECONDS KILL_GRACE_SECONDS DONE_LINGER_SECONDS
    TRANSIENT_RETRY_CAP ZERO_PROGRESS_CAP BLOCK_STORM_WINDOW BLOCK_HOLD_CAP
    SYSTEMIC_BLOCK_REASONS LOCK_WAIT_SECONDS LOCK_STARVATION_FIRINGS
    USAGE_LIMIT_PAUSE_SECONDS
    MODEL_PREFLIGHT_TTL_SECONDS MODEL_PREFLIGHT_TIMEOUT_SECONDS
    IDLE_FULL_PASS_MINUTES REMOTE_TIMEOUT_SECONDS FETCH_EVERY_PASS
)

# CONFIG_LOADER_WAKE_PASS_ONLY_NAMES — the CONFIG_LOADER_WAKE_ENV_NAMES
# entries read only by the wake's own pass (the idle stamp and halt marker,
# pp_git_remote_contact and pp_last_released_version under
# PGAI_WAKE_OWN_PASS). A dispatched agent's environment carries none of
# them; a script the agent runs that loads kanban.cfg reads them from there.
CONFIG_LOADER_WAKE_PASS_ONLY_NAMES=(
    IDLE_FULL_PASS_MINUTES REMOTE_TIMEOUT_SECONDS FETCH_EVERY_PASS
)

# ---------------------------------------------------------------------------
# _config_loader_nearest_name <needle> <candidate>...
#
# Prints the candidate with the smallest edit distance (Levenshtein) to
# <needle>; ties go to the earliest candidate. Prints nothing when no
# candidate is given. Used only to make an unknown-key warning actionable,
# so the cost of the DP is paid on the warning path alone.
# ---------------------------------------------------------------------------
_config_loader_nearest_name() {
    local needle="$1"
    shift
    [[ $# -gt 0 ]] || return 0
    printf '%s\n' "$@" | awk -v needle="$needle" '
        function lev(a, b,    la, lb, i, j, cost, prev, cur) {
            la = length(a); lb = length(b)
            for (j = 0; j <= lb; j++) prev[j] = j
            for (i = 1; i <= la; i++) {
                cur[0] = i
                for (j = 1; j <= lb; j++) {
                    cost = (substr(a, i, 1) == substr(b, j, 1)) ? 0 : 1
                    cur[j] = prev[j] + 1
                    if (cur[j - 1] + 1 < cur[j]) cur[j] = cur[j - 1] + 1
                    if (prev[j - 1] + cost < cur[j]) cur[j] = prev[j - 1] + cost
                }
                for (j = 0; j <= lb; j++) prev[j] = cur[j]
            }
            return prev[lb]
        }
        NF == 0 { next }
        {
            d = lev(needle, $0)
            if (best == "" || d < bestd) { best = $0; bestd = d }
        }
        END { if (best != "") print best }
    '
}

# ---------------------------------------------------------------------------
# _config_loader_key_lines <cfg> <section> <key>
#
# Print the line number of every "<key> = ..." line under [<section>] in
# <cfg>, one per line, parsing sections, comments and keys exactly as
# ini_parser.sh's list_ini_keys does. Used only to make a retired-key note's
# remedy point at the exact line, so its cost is paid on that path alone.
# ---------------------------------------------------------------------------
_config_loader_key_lines() {
    local cfg="$1" section="$2" key="$3"
    awk -v want_section="$section" -v want_key="$key" '
        BEGIN { secname = "" }
        { sub(/\r$/, "") }
        /^\[/ {
            secname = $0
            sub(/^\[[ \t]*/, "", secname)
            sub(/[ \t]*\].*$/, "", secname)
            next
        }
        /^[ \t]*$/ { next }
        /^[ \t]*[#;]/ { next }
        {
            eq_pos = index($0, "=")
            if (eq_pos == 0) { next }
            raw_key = substr($0, 1, eq_pos - 1)
            gsub(/^[ \t]+|[ \t]+$/, "", raw_key)
            if (secname == want_section && raw_key == want_key) print NR
        }
    ' "$cfg"
}

# ---------------------------------------------------------------------------
# _config_loader_note_retired_key <cfg> <section> <key>
#
# Write the one-line stderr NOTE for a retired key: what it is, that its
# value is ignored, and a remedy that deletes it. The remedy is a sed
# command scoped to both the line number AND the key's own text, so pasting
# it a second time (after the line numbers shift) deletes nothing else.
# ---------------------------------------------------------------------------
_config_loader_note_retired_key() {
    local cfg="$1" section="$2" key="$3"
    local -a lines=()
    local n sed_args="" remedy
    mapfile -t lines < <(_config_loader_key_lines "$cfg" "$section" "$key")
    for n in "${lines[@]}"; do
        [[ "$n" =~ ^[0-9]+$ ]] || continue
        sed_args+=" -e '${n}{/^[[:space:]]*${key}[[:space:]]*=/d}'"
    done
    if [[ -n "$sed_args" ]]; then
        remedy="sed -i${sed_args} $(printf '%q' "$cfg")"
    else
        remedy="delete the '${key} = ...' line under [${section}] in ${cfg}"
    fi
    echo "config_loader: load_config: NOTE: [${section}] ${key} in ${cfg} is a retired kanban.cfg key that nothing reads; its value is ignored and the line is safe to delete (do not rename it). Remove it with: ${remedy}" >&2
}

# ---------------------------------------------------------------------------
# _config_loader_warn_unknown_entries <cfg>
#
# Walk every section header and key=value line in <cfg> and write one
# stderr WARNING per section, and per key under a known section, that the
# Key Registry does not list — naming the nearest known section or key so
# a misspelling is a one-line fix. A key the file repeats in one section
# is warned about once. Keys under an unknown section are
# covered by that section's own warning and are not repeated. A key in
# _CONFIG_LOADER_RETIRED_KEYS draws one NOTE instead (however many times
# the file repeats it), naming deletion as the remedy rather than a rename.
#
# CONVERT (docs/blocking-site-census.md): a warning, never a refusal, and
# always returns 0. A misspelled key falls back to its default exactly as
# before; what changes is that the fallback is no longer silent. Refusing
# here would let a typo stop every wake on the install.
# ---------------------------------------------------------------------------
_config_loader_warn_unknown_entries() {
    local cfg="$1"
    local -A known_keys=() known_sections=() warned_sections=()
    local -A retired_keys=() noted_retired=() warned_keys=()
    local entry section key nearest
    local -a candidates

    for entry in "${_CONFIG_LOADER_KNOWN_KEYS[@]}"; do
        known_keys["$entry"]=1
        known_sections["${entry%%:*}"]=1
    done
    for entry in "${_CONFIG_LOADER_RETIRED_KEYS[@]}"; do
        retired_keys["$entry"]=1
    done

    while IFS= read -r section; do
        [[ -n "$section" ]] || continue
        [[ -n "${known_sections[$section]:-}" ]] && continue
        [[ -n "${warned_sections[$section]:-}" ]] && continue
        warned_sections["$section"]=1
        nearest="$(_config_loader_nearest_name "$section" "${!known_sections[@]}")"
        echo "config_loader: load_config: WARNING: section [${section}] in ${cfg} is not a known kanban.cfg section; every key under it is ignored. Nearest known section: [${nearest}]." >&2
    done < <(list_ini_sections "$cfg")

    # Split on the tab by hand: read's IFS handling would strip a LEADING
    # tab as whitespace, folding a key above the first section header
    # (an empty section name) into the key field.
    local line
    while IFS= read -r line; do
        section="${line%%$'\t'*}"
        key="${line#*$'\t'}"
        [[ -n "$key" && "$line" == *$'\t'* ]] || continue
        [[ -n "${warned_keys[${section}:${key}]:-}" ]] && continue
        if [[ -z "$section" ]]; then
            warned_keys[":${key}"]=1
            echo "config_loader: load_config: WARNING: key '${key}' in ${cfg} sits above the first section header, belongs to no section, and is ignored." >&2
            continue
        fi
        [[ -n "${known_sections[$section]:-}" ]] || continue
        [[ -n "${known_keys[${section}:${key}]:-}" ]] && continue
        if [[ -n "${retired_keys[${section}:${key}]:-}" ]]; then
            if [[ -z "${noted_retired[${section}:${key}]:-}" ]]; then
                noted_retired["${section}:${key}"]=1
                _config_loader_note_retired_key "$cfg" "$section" "$key"
            fi
            continue
        fi
        warned_keys["${section}:${key}"]=1
        candidates=()
        for entry in "${_CONFIG_LOADER_KNOWN_KEYS[@]}"; do
            [[ "${entry%%:*}" == "$section" ]] && candidates+=("${entry#*:}")
        done
        nearest="$(_config_loader_nearest_name "$key" "${candidates[@]}")"
        echo "config_loader: load_config: WARNING: [${section}] ${key} in ${cfg} is not a known kanban.cfg key and is ignored. Nearest known key: ${nearest}." >&2
    done < <(list_ini_keys "$cfg")

    return 0
}

# ---------------------------------------------------------------------------
# _config_loader_global_dev_tree <cfg>
#
# Prints the global dev tree for <cfg>: PGAI_DEV_TREE_PATH, else <cfg>'s
# [paths] dev_tree_path, else nothing, with blanks and one pair of quotes
# removed. The chain is pgai_agent_kanban.lib.dev_tree's -- the one
# resolve_global_dev_tree (dev_tree.sh) runs -- asked through the
# pp_run_ops.sh beside this file, in a subshell, so it resolves with this
# tree's own package whatever pp_run_ops the caller defined.
#
# Unlike resolve_global_dev_tree, which prints nothing either way, this
# says whether the resolver ran: 0 with the value (possibly empty) on
# stdout, or 1 with nothing on stdout when pp_run_ops.sh is missing or the
# module fails (the module's own error reaches stderr).
# ---------------------------------------------------------------------------
_config_loader_global_dev_tree() {
    local cfg="$1"
    (
        # shellcheck source=pp_run_ops.sh
        source "${_CONFIG_LOADER_LIB_DIR:-${_CONFIG_LOADER_SOURCE_DIR}}/pp_run_ops.sh" 2>/dev/null &&
            PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-}" \
            PGAI_AGENT_KANBAN_ROOT_PATH="${PGAI_AGENT_KANBAN_ROOT_PATH:-}" \
            pp_run_ops pgai_agent_kanban.lib.dev_tree global --kanban-cfg "$cfg"
    )
}

# ---------------------------------------------------------------------------
# _config_loader_warn_unresolved_dev_tree <cfg>
#
# One WARNING, never a refusal, for the case load_config cannot resolve the
# global dev tree: when <cfg> carries a [paths] dev_tree_path line, it names
# that line, the resolver that could not run, and the command that checks
# it, so the configured value is not dropped without a trace. [paths]
# dev_tree_path is OPTIONAL, and every consumer that needs a dev tree gates
# on require_dev_tree (dev_tree.sh), so the wake is not stopped here.
# Prints nothing when <cfg> has no such line.
# ---------------------------------------------------------------------------
_config_loader_warn_unresolved_dev_tree() {
    local cfg="$1" section key lib="${_CONFIG_LOADER_LIB_DIR:-${_CONFIG_LOADER_SOURCE_DIR}}"
    while IFS=$'\t' read -r section key; do
        [[ "$section" == "paths" && "$key" == "dev_tree_path" ]] || continue
        echo "config_loader: load_config: WARNING: [paths] dev_tree_path in ${cfg} was not read: the dev-tree resolver (pgai_agent_kanban.lib.dev_tree, run through ${lib}/pp_run_ops.sh) could not run, so PGAI_DEV_TREE_PATH is left empty. Check it with: bash -c 'source \"${lib}/pp_run_ops.sh\" && pp_run_ops pgai_agent_kanban.lib.dev_tree global --kanban-cfg \"${cfg}\"'" >&2
        return 0
    done < <(list_ini_keys "$cfg")
    return 0
}

# ---------------------------------------------------------------------------
# _config_wake_budget_default <key>
#
# Prints the default for [wake] <key> (max_task_seconds or
# max_runtime_seconds) as plain decimal digits. The value is defined once,
# in pgai_agent_kanban.lib.wake_budget, which the Python readers import;
# this asks that module through pp_run_ops, sourcing pp_run_ops.sh from
# this directory when the caller has not. Reads no file and no environment.
#
# Returns 0 with the value on stdout; non-zero with nothing on stdout and
# the reason on stderr when the module cannot be run.
# ---------------------------------------------------------------------------
_config_wake_budget_default() {
    local key="$1" value
    if ! declare -F pp_run_ops >/dev/null 2>&1; then
        # shellcheck source=pp_run_ops.sh
        source "${_CONFIG_LOADER_LIB_DIR:-${_CONFIG_LOADER_SOURCE_DIR}}/pp_run_ops.sh"
    fi
    if ! value="$(pp_run_ops pgai_agent_kanban.lib.wake_budget default "$key")" || [[ ! "$value" =~ ^[0-9]+$ ]]; then
        echo "config_loader: config_wake_${key}_default: could not read the [wake] ${key} default from pgai_agent_kanban.lib.wake_budget; check that 'pp_run_ops pgai_agent_kanban.lib.wake_budget default ${key}' prints a number." >&2
        return 1
    fi
    printf '%s\n' "$value"
}

# ---------------------------------------------------------------------------
# config_wake_max_task_seconds_default
#
# Prints the Key Registry default for [wake] max_task_seconds (90 minutes),
# read from pgai_agent_kanban.lib.wake_budget (_config_wake_budget_default).
# load_config exports MAX_TASK_SECONDS from it when neither the environment
# nor kanban.cfg sets the key, and the wake's task-budget stage
# (wake_task_budget.sh, wd_configured_max_task_seconds) falls back to it
# when MAX_TASK_SECONDS is unset or blank -- never to 0, which is an
# explicit setting that disables the per-task bound. Reads no file and no
# environment; non-zero with the reason on stderr when the module cannot
# be run.
# ---------------------------------------------------------------------------
config_wake_max_task_seconds_default() {
    _config_wake_budget_default max_task_seconds
}

# ---------------------------------------------------------------------------
# config_wake_max_runtime_seconds_default
#
# Prints the Key Registry default for [wake] max_runtime_seconds (4 hours),
# the whole-batch budget, read from pgai_agent_kanban.lib.wake_budget
# (_config_wake_budget_default). load_config exports MAX_RUNTIME_SECONDS
# from it when neither the environment nor kanban.cfg sets the key, and the
# wake's budget stage (wake_task_budget.sh,
# wd_configured_max_runtime_seconds), wake_bootstrap.sh and
# lock_provenance.sh's chain-budget floor fall back to it when
# MAX_RUNTIME_SECONDS is unset or blank -- never to 0, which is an explicit
# setting that disables the batch bound. Reads no file and no environment;
# non-zero with the reason on stderr when the module cannot be run.
# ---------------------------------------------------------------------------
config_wake_max_runtime_seconds_default() {
    _config_wake_budget_default max_runtime_seconds
}

# ---------------------------------------------------------------------------
# config_wake_done_linger_seconds_default
#
# Prints the Key Registry default for [wake] done_linger_seconds (120): how
# long a provider session may outlive its task's terminal state before the
# wake stops it. load_config exports DONE_LINGER_SECONDS from it when neither
# the environment nor kanban.cfg sets the key, and wake_done_linger.sh
# (wd_configured_done_linger_seconds) falls back to it when
# DONE_LINGER_SECONDS is unset or blank. Reads no file and no environment.
# ---------------------------------------------------------------------------
config_wake_done_linger_seconds_default() {
    printf '120\n'
}

# ---------------------------------------------------------------------------
# config_release_hook_timeout_seconds_default
#
# Prints the default for [release] hook_timeout_seconds -- the seconds a
# release lifecycle hook may run before its process group is stopped -- as
# plain decimal digits. The value is defined once, in
# pgai_agent_kanban.lib.hook_timeout (hook_timeout_default_seconds), which
# the Python readers import; this accessor asks that module through
# pp_run_ops, sourcing pp_run_ops.sh from this directory when the caller has
# not. cm/release.sh uses it when the key is absent, blank or not a positive
# whole number, and release_hook_runner.sh's _run_release_hook when
# CM_HOOK_TIMEOUT_SECONDS is unset or blank. Reads no file and no
# environment.
#
# Returns 0 with the value on stdout; non-zero with nothing on stdout and
# the reason on stderr when the module cannot be run.
# ---------------------------------------------------------------------------
config_release_hook_timeout_seconds_default() {
    if ! declare -F pp_run_ops >/dev/null 2>&1; then
        # shellcheck source=pp_run_ops.sh
        source "${_CONFIG_LOADER_LIB_DIR:-${_CONFIG_LOADER_SOURCE_DIR}}/pp_run_ops.sh"
    fi
    local value
    if ! value="$(pp_run_ops pgai_agent_kanban.lib.hook_timeout default)" || [[ ! "$value" =~ ^[0-9]+$ ]]; then
        echo "config_loader: config_release_hook_timeout_seconds_default: could not read the [release] hook_timeout_seconds default from pgai_agent_kanban.lib.hook_timeout; check that 'pp_run_ops pgai_agent_kanban.lib.hook_timeout default' prints a number." >&2
        return 1
    fi
    printf '%s\n' "$value"
}

# ---------------------------------------------------------------------------
# _config_loader_export_wake_integer <cfg> <key> <env_name> <default> [<default_fn>]
#
# Resolve one [wake] integer key with the loader's standard precedence
# (env var already set > cfg value > default), refuse anything that is not
# a run of decimal digits, and export it as <env_name>. A blank cfg value
# reads as absent and takes the default, exactly as a removed or
# commented-out line does.
#
# <default_fn>, when given with an empty <default>, names the accessor that
# prints the default (config_wake_max_runtime_seconds_default, for one). It
# runs only when the default is needed -- neither the environment nor the
# cfg supplies the key, or a refusal's remedy wants it -- so an explicit
# setting loads without it.
#
# BLOCK-WORTHY (docs/blocking-site-census.md): every one of these keys
# feeds bash arithmetic in the wake loop, so a value carrying a unit
# suffix, a sign, or trailing text would either abort a batch mid-run with
# an arithmetic error or bound it by a number nobody chose. Refusing at
# load time, before any task is selected, is the earlier and louder of the
# two failures. The remedy writes the key's default, never the digits the
# value started with (90m is not 90 seconds); when that default cannot be
# read, it removes the setting (unset, or delete the cfg line) so the
# default applies, and never writes an empty value.
#
# BLOCK-WORTHY, the same invariant: a key nothing supplies whose default
# accessor cannot run has no number to bound the wake with, so it refuses
# as config_loader.wake.default_unreadable, naming the accessor and the
# command that checks it -- not a cfg value, which is absent.
# ---------------------------------------------------------------------------
_config_loader_export_wake_integer() {
    local cfg="$1" key="$2" env_name="$3" default="$4" default_fn="${5:-}"
    local value source remedy suggested from_env="false"

    if [[ -n "${!env_name:-}" ]]; then
        value="${!env_name}"
        source="environment variable ${env_name}"
        from_env="true"
    else
        read_ini_into value "$cfg" wake "$key" ""
        source="[wake] ${key} in ${cfg}"
        if [[ -z "$value" ]]; then
            if [[ -z "$default" && -n "$default_fn" ]] && ! default="$("$default_fn")"; then
                local lib="${_CONFIG_LOADER_LIB_DIR:-${_CONFIG_LOADER_SOURCE_DIR}}"
                # BLOCK-WORTHY: with no value and no readable default there is
                # no number to bound the wake loop with.
                pgai_emit_error_contract \
                    "config_loader.wake.default_unreadable" \
                    "config_loader: load_config: the [wake] ${key} default could not be read: neither ${env_name} nor [wake] ${key} in ${cfg} is set, and the default's accessor ${default_fn} (which runs ${lib}/pp_run_ops.sh) could not run. Restore pp_run_ops.sh and the pgai_agent_kanban package beside this loader, or set ${env_name} or [wake] ${key} explicitly." \
                    "bash -c 'source \"${lib}/config_loader.sh\" && ${default_fn}'"
                # CENSUS-ANCHOR: config-loader-wake-default-01
                return 1
            fi
            value="$default"
        fi
    fi

    if [[ ! "$value" =~ ^[0-9]+$ ]]; then
        # The digits a value starts with are never offered: '90m' is not 90
        # seconds, so the remedy restores the key's default.
        if [[ -z "$default" && -n "$default_fn" ]]; then
            default="$("$default_fn" 2>/dev/null)" || default=""
        fi
        suggested="$default"
        if [[ "$from_env" == "true" ]]; then
            remedy="export ${env_name}=${suggested}"
            [[ -n "$suggested" ]] || remedy="unset ${env_name}"
        else
            remedy="sed -i 's/^[[:space:]]*${key}[[:space:]]*=.*/${key} = ${suggested}/' \"${cfg}\""
            [[ -n "$suggested" ]] || remedy="sed -i '/^[[:space:]]*${key}[[:space:]]*=/d' \"${cfg}\""
        fi
        pgai_emit_error_contract \
            "config_loader.wake.not_an_integer" \
            "config_loader: load_config: ${source} is '${value}', which is not a whole number; [wake] ${key} must be decimal digits only (no unit suffix, sign, or trailing text)." \
            "${remedy}"
        # CENSUS-ANCHOR: config-loader-wake-integer-01
        return 1
    fi

    export "${env_name}=${value}"
    return 0
}

# ---------------------------------------------------------------------------
# _config_loader_export_wake_boolean <cfg> <key> <env_name> <default>
#
# Resolves a [wake] boolean key with the precedence every [wake] key
# follows -- <env_name> already set in the environment > [wake] <key> in
# <cfg> > <default>; a blank cfg value reads as absent -- and exports
# <env_name> only when the resolved value is exactly true or false. Any
# other value ('yes', 'on', 'True', a typo) is refused dual-channel naming
# where it came from, and nothing is exported.
# ---------------------------------------------------------------------------
_config_loader_export_wake_boolean() {
    local cfg="$1" key="$2" env_name="$3" default="$4"
    local value source remedy

    if [[ -n "${!env_name:-}" ]]; then
        value="${!env_name}"
        source="environment variable ${env_name}"
        remedy="export ${env_name}=${default}"
    else
        read_ini_into value "$cfg" wake "$key" ""
        source="[wake] ${key} in ${cfg}"
        [[ -n "$value" ]] || value="$default"
        remedy="sed -i 's/^[[:space:]]*${key}[[:space:]]*=.*/${key} = ${default}/' \"${cfg}\""
    fi

    case "$value" in
        true|false) ;;
        *)
            # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by
            # design, the boolean-strictness rule the [release] posture keys
            # follow. A value that is neither true nor false cannot be
            # resolved silently into a setting nobody asked for.
            pgai_emit_error_contract \
                "config_loader.wake.not_a_boolean" \
                "config_loader: load_config: ${source} is '${value}', which is not an accepted value; [wake] ${key} must be true or false ('on', 'off', 'yes' and 'no' are not accepted spellings)." \
                "${remedy}"
            # CENSUS-ANCHOR: config-loader-wake-boolean-01
            return 1
            ;;
    esac

    export "${env_name}=${value}"
    return 0
}

# ---------------------------------------------------------------------------
# _config_loader_boolean_into <var> <cfg> <section> <key> <default> [env_name]
#
# Sets <var> to [<section>] <key> as a boolean: <env_name>'s value when
# <env_name> is given and set non-empty in the environment, else the key's
# value in <cfg>, else <default> (a blank value reads as absent). Only true
# and false are accepted; any other value ('on', 'yes', 'True', a typo) is
# refused dual-channel naming the key, the value and where it came from,
# with a remedy that sets the key's default, and <var> is left unset.
# Validates only; the caller exports whatever it needs.
# ---------------------------------------------------------------------------
_config_loader_boolean_into() {
    local _clb_var="$1" cfg="$2" section="$3" key="$4" default="$5" env_name="${6:-}"
    local _clb_value source remedy

    if [[ -n "$env_name" && -n "${!env_name:-}" ]]; then
        _clb_value="${!env_name}"
        source="environment variable ${env_name}"
        remedy="export ${env_name}=${default}"
    else
        read_ini_into _clb_value "$cfg" "$section" "$key" ""
        [[ -n "$_clb_value" ]] || _clb_value="$default"
        source="[${section}] ${key} in ${cfg}"
        remedy=""
    fi

    case "$_clb_value" in
        true|false) ;;
        *)
            # The file's remedy is built only here, on a refusal.
            [[ -n "$remedy" ]] || remedy="$(_config_loader_section_remedy "$cfg" "$section" "$key" "$default")"
            # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by
            # design, the boolean-strictness rule every boolean of kanban.cfg
            # follows. A value that is neither true nor false cannot be
            # resolved silently into a setting nobody asked for.
            pgai_emit_error_contract \
                "config_loader.${section}.not_a_boolean" \
                "config_loader: load_config: ${source} is '${_clb_value}', which is not an accepted value; [${section}] ${key} must be true or false ('on', 'off', 'yes' and 'no' are not accepted spellings)." \
                "${remedy}"
            # CENSUS-ANCHOR: config-loader-boolean-01
            return 1
            ;;
    esac

    printf -v "$_clb_var" '%s' "$_clb_value"
    return 0
}

# ---------------------------------------------------------------------------
# _config_loader_section_remedy <cfg> <section> <key> <value>
#
# Prints the remedy of a refused key: one sed command that sets <key> to
# <value> inside the [<section>] section of <cfg> alone, so a same-named key
# in another section is left as it is. Called only on a refusal, never on a
# load that passes.
# ---------------------------------------------------------------------------
_config_loader_section_remedy() {
    local cfg="$1" section="$2" key="$3" value="$4"
    printf '%s' "sed -i '/^[[:space:]]*\\[${section}\\][[:space:]]*\$/,/^[[:space:]]*\\[/ s/^[[:space:]]*${key}[[:space:]]*=.*/${key} = ${value}/' \"${cfg}\""
}

# ---------------------------------------------------------------------------
# _config_loader_release_remedy <cfg> <key> <value>
#
# Prints the remedy of a refused [release] key (_config_loader_section_remedy
# for the [release] section).
# ---------------------------------------------------------------------------
_config_loader_release_remedy() {
    _config_loader_section_remedy "$1" release "$2" "$3"
}

# ---------------------------------------------------------------------------
# _config_loader_check_runaway_threshold <cfg> <key> <default>
#
# Refuses an [overwatch] runaway_* threshold in <cfg> that is present and
# not a whole number. Accepted: 0 (the counter is off) or a positive whole
# number in decimal digits; blank or absent keeps <default>, the same form
# resolve_thresholds() in team/pgai_agent_kanban/overwatch/runaway.py
# accepts. Validates only; nothing is exported, because runaway.py reads
# the key itself (project.cfg first, then kanban.cfg).
#
# BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design. A
# threshold runaway.py cannot read turns the runaway detector -- the one
# path by which OVERWATCH stops a project that repeats itself -- off for
# every project that reads the value, with nothing louder than a warning.
# Refusing at config load names the key before that can happen. The
# remedy rewrites the key inside [overwatch] alone to the digits the value
# started with, else the key's default.
# ---------------------------------------------------------------------------
_config_loader_check_runaway_threshold() {
    local cfg="$1" key="$2" default="$3"
    local value suggested

    read_ini_into value "$cfg" overwatch "$key" ""
    if [[ -z "$value" || "$value" =~ ^[0-9]+$ ]]; then
        return 0
    fi

    suggested="${value%%[^0-9]*}"
    [[ -n "$suggested" ]] || suggested="$default"
    pgai_emit_error_contract \
        "config_loader.overwatch.invalid_runaway_threshold" \
        "config_loader: load_config: [overwatch] ${key}='${value}' in ${cfg} is not a whole number (accepted: 0 to turn the counter off, or a positive whole number; blank or absent keeps the default ${default}); left as it is, the runaway detector checks nothing for a project that reads it." \
        "sed -i '/^[[:space:]]*\\[overwatch\\][[:space:]]*\$/,/^[[:space:]]*\\[/ s/^[[:space:]]*${key}[[:space:]]*=.*/${key} = ${suggested}/' \"${cfg}\""
    # CENSUS-ANCHOR: config-loader-runaway-threshold-01
    return 1
}

# ---------------------------------------------------------------------------
# _CONFIG_LOADER_NARRATED_DEFAULTS — space-separated list of [release]
# posture keys whose absent-key default has already been narrated in this
# process. Module-level (not local to load_config) so the "once per run"
# guarantee holds across multiple load_config calls in the same process
# (e.g. kanban.cfg then a project's project.cfg) — a key absent from BOTH
# narrates its default exactly once, not once per cfg file.
# ---------------------------------------------------------------------------
_CONFIG_LOADER_NARRATED_DEFAULTS=""

# ---------------------------------------------------------------------------
# _config_loader_narrate_default_once <key> <default_value> [section] [caller]
#
# Writes a one-line stderr narration the FIRST time <key>'s documented
# default is applied in this process, and is a silent no-op on every
# subsequent call for the same <key>. This is what keeps a key read in a
# loop from producing a narration line per iteration (the doctrine named
# in the "[release]" Key Registry entry above). <section> defaults to
# release and <caller> to load_config; the [testing] resolvers pass their
# own. The once-only memory is keyed by <key> alone, so key names narrated
# here must stay unique across sections.
# ---------------------------------------------------------------------------
_config_loader_narrate_default_once() {
    local key="$1"
    local value="$2"
    local section="${3:-release}"
    local caller="${4:-load_config}"
    case " ${_CONFIG_LOADER_NARRATED_DEFAULTS} " in
        *" ${key} "*)
            return 0
            ;;
    esac
    echo "config_loader: ${caller}: [${section}] ${key} absent; applying documented default '${value}'." >&2
    _CONFIG_LOADER_NARRATED_DEFAULTS="${_CONFIG_LOADER_NARRATED_DEFAULTS} ${key}"
}

# ---------------------------------------------------------------------------
# _config_loader_active_provider
#
# Prints the active provider name: read_active_provider when the provider
# lib's active_provider.sh is loaded, else [providers] active from the cfg
# file the most recent load_config read, else "claude".
# ---------------------------------------------------------------------------
_config_loader_active_provider() {
    local _provider=""
    if command -v read_active_provider >/dev/null 2>&1 && [[ -n "$_CONFIG_LOADER_CFG_PATH" ]]; then
        _provider="$(read_active_provider "${_CONFIG_LOADER_CFG_PATH%/*}")"
    elif [[ -n "$_CONFIG_LOADER_CFG_PATH" ]]; then
        read_ini_into _provider "$_CONFIG_LOADER_CFG_PATH" providers active claude
    fi
    printf '%s\n' "${_provider:-claude}"
}

# ---------------------------------------------------------------------------
# pgai_provider_effort_values <provider>
#
# Prints the reasoning-effort levels <provider>'s CLI accepts, space
# separated, as the provider declares them in its own lib
# (PROVIDER_EFFORT_VALUES in team/scripts/lib/provider_<provider>.sh, a
# sibling of this file). The declaration is read from the file, never by
# sourcing it, so no provider code runs at config load. Returns 1 and prints
# nothing when the provider has no lib or its lib declares no levels.
# ---------------------------------------------------------------------------
pgai_provider_effort_values() {
    local provider="${1:-}"
    [[ "$provider" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || return 1
    local lib
    lib="${_CONFIG_LOADER_LIB_DIR}/provider_${provider}.sh"
    [[ -f "$lib" ]] || return 1
    local line values
    local decl_re='^[[:space:]]*PROVIDER_EFFORT_VALUES[[:space:]]*=[[:space:]]*["'\'']?([^"'\''#]*)'
    while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ "$line" =~ $decl_re ]]; then
            # Collapse runs of whitespace (space, tab, newline, vertical
            # tab, form feed, carriage return) to one space; the output is
            # canonical.
            values="${BASH_REMATCH[1]//[$' \t\n\v\f\r']/ }"
            while [[ "$values" == *"  "* ]]; do
                values="${values//  / }"
            done
            values="${values# }"
            values="${values% }"
            [[ -n "$values" ]] || return 1
            printf '%s\n' "$values"
            return 0
        fi
    done < "$lib"
    return 1
}

# ---------------------------------------------------------------------------
# _config_loader_check_effort <value> <source> <provider> <remedy>
#
# Returns 0 when <provider> declares <value> among its reasoning-effort
# levels (pgai_provider_effort_values). When <provider> declares a list
# that does not include <value>, emits the dual-channel refusal naming
# <source> (the key that supplied the value), the value, the provider and
# its valid list, with <remedy> as the runnable fix, and returns 1.
#
# A provider that declares no list at all (no provider_<name>.sh lib, or a
# lib without a PROVIDER_EFFORT_VALUES line -- e.g. the test-only harness
# lane) gives the loader nothing to check against, so the value is not
# validated: one narration line goes to stderr naming the provider, the
# source and the value, and the function returns 0 so the value passes
# through unchanged. Refusing here would turn every inherited effort
# setting into a config-load failure for such a provider.
# ---------------------------------------------------------------------------
_config_loader_check_effort() {
    local value="$1" source="$2" provider="$3" remedy="$4"
    local valid candidate
    if ! valid="$(pgai_provider_effort_values "$provider")"; then
        echo "config_loader: provider '${provider}' declares no reasoning-effort levels (no PROVIDER_EFFORT_VALUES in provider_${provider}.sh); ${source} value '${value}' is passed through unvalidated." >&2
        return 0
    fi
    for candidate in $valid; do
        [[ "$value" == "$candidate" ]] && return 0
    done
    # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design --
    # an effort level the active provider's CLI does not accept would be
    # passed on every dispatch for the role and fail there, so it is refused
    # at config load instead. Reached only for a provider that declares a
    # list; a provider declaring none returned above.
    pgai_emit_error_contract \
        "config_loader.providers.invalid_effort" \
        "config_loader: reasoning-effort value '${value}' supplied by ${source} is not accepted by the active provider '${provider}' (valid for ${provider}: ${valid})." \
        "$remedy"
    # CENSUS-ANCHOR: config-loader-effort-01
    return 1
}

# ---------------------------------------------------------------------------
# _config_loader_effort_example <provider>
#
# Prints one level <provider> accepts, for a runnable remedy: "high" when it
# is listed, else the provider's first declared level. Prints nothing when
# the provider declares no levels.
# ---------------------------------------------------------------------------
_config_loader_effort_example() {
    local valid
    valid="$(pgai_provider_effort_values "${1:-}")" || valid=""
    case " ${valid} " in
        "  ") printf '\n' ;;
        *" high "*) printf 'high\n' ;;
        *) printf '%s\n' "${valid%% *}" ;;
    esac
}

# ---------------------------------------------------------------------------
# resolve_role_effort <role> [provider]
#
# Resolve the reasoning-effort value in force for <role>, mirroring the
# PGAI_<ROLE>_MODEL precedence tier and narration-source discipline:
#
#   1. PGAI_<ROLE>_EFFORT already exported (env) — wins.
#   2. [providers] llm_effort from the most recently load_config'd cfg file
#      (a single global key; there is no per-role matrix).
#   3. Neither set — absent. No effort resolved; this is today's behavior.
#
# The resolved value is validated against the levels the provider declares
# (pgai_provider_effort_values): [provider] when given, else the loaded
# provider lib's PROVIDER_NAME, else the active provider from the cfg. A
# provider that declares no levels is not validated: the value resolves as
# usual and one narration line on stderr says it was passed through
# unvalidated (_config_loader_check_effort).
#
# This is the shared resolution mechanism both provider wake lanes
# (scripts/wake/claude.sh, scripts/wake/codex.sh) call to determine the
# effort value and its narration source, exactly as they call the model
# resolution logic today.
#
# On success, prints "<value>|<source>" to stdout and returns 0.
#   <source> is one of:
#     "PGAI_<ROLE>_EFFORT env"        (tier 1)
#     "[providers] llm_effort cfg"    (tier 2)
#     ""                              (absent — <value> is also empty)
# On a value a provider with a declared list does not accept, emits the
# dual-channel refusal config_loader.providers.invalid_effort on stderr
# naming the exact source key, the value and the provider's valid list,
# prints nothing to stdout, and returns 1.
# ---------------------------------------------------------------------------
resolve_role_effort() {
    local role="${1:-}"
    if [[ -z "$role" ]]; then
        echo "ERROR: resolve_role_effort: role argument is required." >&2
        return 1
    fi
    local provider="${2:-${PROVIDER_NAME:-}}"
    [[ -n "$provider" ]] || provider="$(_config_loader_active_provider)"
    # A level the provider accepts, named in a refusal's remedy. A refusal
    # only happens for a provider that declares levels, so this is normally
    # set; the empty-example branches below are defensive and remove the
    # value instead.
    local example
    example="$(_config_loader_effort_example "$provider")"

    local upper="${role^^}"
    local env_var="PGAI_${upper}_EFFORT"
    local env_value="${!env_var:-}"

    if [[ -n "$env_value" ]]; then
        local env_remedy="unset ${env_var}"
        [[ -n "$example" ]] && env_remedy="export ${env_var}=${example}"
        _config_loader_check_effort "$env_value" "$env_var" "$provider" "$env_remedy" || return 1
        printf '%s|%s\n' "$env_value" "${env_var} env"
        return 0
    fi

    local cfg_value=""
    if [[ -n "$_CONFIG_LOADER_CFG_PATH" ]]; then
        read_ini_into cfg_value "$_CONFIG_LOADER_CFG_PATH" providers llm_effort ""
    fi

    if [[ -n "$cfg_value" ]]; then
        local cfg_q cfg_remedy
        cfg_q="$(printf '%q' "$_CONFIG_LOADER_CFG_PATH")"
        if [[ -n "$example" ]]; then
            cfg_remedy="sed -i 's/^[[:space:]]*llm_effort[[:space:]]*=.*/llm_effort = ${example}/' ${cfg_q}"
        else
            cfg_remedy="sed -i '/^[[:space:]]*llm_effort[[:space:]]*=/d' ${cfg_q}"
        fi
        _config_loader_check_effort "$cfg_value" "[providers] llm_effort" "$provider" "$cfg_remedy" || return 1
        printf '%s|%s\n' "$cfg_value" "[providers] llm_effort cfg"
        return 0
    fi

    printf '|\n'
    return 0
}
# ---------------------------------------------------------------------------
# config_llm_thinking_enabled
#
# Prints "false" when [providers] llm_thinking_enabled in the cfg the most
# recent load_config read is exactly false, else "true": an absent key and
# an empty value read as the default true. load_config refuses any value
# other than true or false (_config_loader_check_provider_booleans).
# ---------------------------------------------------------------------------
config_llm_thinking_enabled() {
    if [[ "$(config_get providers llm_thinking_enabled "true")" == "false" ]]; then
        printf 'false\n'
    else
        printf 'true\n'
    fi
}

# ---------------------------------------------------------------------------
# config_prompt_files_enabled
#
# Prints "false" when [providers] prompt_files in the cfg the most recent
# load_config read is exactly false, else "true": an absent key and an empty
# value read as the default true. true means the dispatch prompt is
# delivered as files the role agent reads; false means it is delivered in
# argv. load_config refuses any value other than true or false
# (_config_loader_check_provider_booleans).
# ---------------------------------------------------------------------------
config_prompt_files_enabled() {
    if [[ "$(config_get providers prompt_files "true")" == "false" ]]; then
        printf 'false\n'
    else
        printf 'true\n'
    fi
}

# ---------------------------------------------------------------------------
# config_stack_in_system_prompt_enabled
#
# Prints "true" when [providers] stack_in_system_prompt in the cfg the most
# recent load_config read is exactly true, else "false": an absent key and
# an empty value read as the default false. true asks the provider to put
# the role's governance stack in the role agent's system prompt instead of
# having the agent read the files; the Codex provider ignores it.
# load_config refuses any value other than true or false
# (_config_loader_check_provider_booleans).
# ---------------------------------------------------------------------------
config_stack_in_system_prompt_enabled() {
    if [[ "$(config_get providers stack_in_system_prompt "false")" == "true" ]]; then
        printf 'true\n'
    else
        printf 'false\n'
    fi
}

# ---------------------------------------------------------------------------
# _config_loader_check_provider_booleans <cfg>
#
# Checks the [providers] booleans at config load: llm_thinking_enabled
# (default true), prompt_files (default true) and stack_in_system_prompt
# (default false). true, false, an empty value and an absent key pass; any
# other value is refused by _config_loader_boolean_into and the load stops.
# Validates only; the accessors above read the keys when they are needed.
# ---------------------------------------------------------------------------
_config_loader_check_provider_booleans() {
    local cfg="$1" _clpb_value
    _config_loader_boolean_into _clpb_value "$cfg" providers llm_thinking_enabled true || return 1
    _config_loader_boolean_into _clpb_value "$cfg" providers prompt_files true || return 1
    _config_loader_boolean_into _clpb_value "$cfg" providers stack_in_system_prompt false || return 1
    return 0
}

# ---------------------------------------------------------------------------
# _config_loader_utf8_char_count_into <var> <value>
#
# Sets <var> to the number of characters in <value>, counted as UTF-8 lead
# bytes (every byte outside 0x80-0xBF) whatever the caller's locale: what
# `printf '%s' <value> | LC_ALL=C tr -d '\200-\277' | LC_ALL=C wc -c` prints,
# with builtins alone. The locale is switched to C inside this function
# only, so the pattern below matches bytes; it is restored on return.
# ---------------------------------------------------------------------------
_config_loader_utf8_char_count_into() {
    local LC_ALL=C
    local _cl_lead_bytes="${2//[$'\200'-$'\277']/}"
    printf -v "$1" '%s' "${#_cl_lead_bytes}"
}

# ---------------------------------------------------------------------------
# _config_loader_env_first <var> <cfg> <section> <key> <default>
#
# The environment wins: when <var> is set and non-empty it is exported as it
# is; otherwise <var> is set to [<section>] <key> from <cfg> (read_ini_into:
# from the load scope when one is open on <cfg>), else <default>, and
# exported. What `export VAR="${VAR:-$(read_ini CFG SECTION KEY DEFAULT)}"`
# does, without the command substitution. Returns 0, as that export does,
# even when <cfg> cannot be read (read_ini's message still reaches stderr).
# ---------------------------------------------------------------------------
_config_loader_env_first() {
    if [[ -z "${!1:-}" ]]; then
        read_ini_into "$1" "$2" "$3" "$4" "$5" || :
    fi
    export "$1"
}

# ---------------------------------------------------------------------------
# load_config <cfg_path>
#
# Read kanban.cfg, validate all REQUIRED keys, apply defaults for absent
# OPTIONAL keys, and export the canonical env vars.
#
# On success: returns 0 and all env vars are exported.
# On failure: writes an error to stderr naming the missing key + file path,
#             returns non-zero.
# ---------------------------------------------------------------------------
load_config() {
    local cfg="${1:-}"

    if [[ -z "$cfg" ]]; then
        echo "ERROR: load_config: no config file path supplied." >&2
        return 1
    fi

    if [[ ! -f "$cfg" ]]; then
        echo "ERROR: load_config: config file not found: $cfg" >&2
        return 1
    fi

    # Every read of <cfg> below -- here and in the helpers and subshells this
    # function runs -- answers from one load scope (ini_parser.sh), so the
    # file is read once. The scope is open for this call alone: this outer
    # call opens it, runs the body as an inner call (the one that sees its
    # own path in _config_loader_scoped_cfg, a local of this call), and
    # closes it whatever the body returns, so every `return` below leaves
    # through the close and a refusal still names load_config as its caller.
    if [[ "${_config_loader_scoped_cfg-}" != "$cfg" ]]; then
        local _config_loader_scoped_cfg="$cfg"
        ini_scope_open "$cfg"
        load_config "$cfg"
        local _config_loader_status=$?
        ini_scope_close "$cfg"
        return "$_config_loader_status"
    fi

    # Store path for config_get.
    _CONFIG_LOADER_CFG_PATH="$cfg"

    # Warn (never refuse) on every section or key the Key Registry does not
    # list, naming the nearest known name, before any value is read.
    _config_loader_warn_unknown_entries "$cfg"

    # -----------------------------------------------------------------------
    # OPTIONAL keys — apply defaults when absent, then export env vars.
    # Precedence: env var already set > config value > registry default.
    # -----------------------------------------------------------------------

    # [paths] dev_tree_path → PGAI_DEV_TREE_PATH (OPTIONAL; empty when not set)
    # Install-time convenience and fallback for projects whose project.cfg omits
    # dev_tree_path. An install may leave this empty;
    # downstream consumers that require a dev tree use require_dev_tree() from
    # scripts/lib/dev_tree.sh. No disk-existence check here — the loader
    # validates config shape, not infrastructure state.
    #
    # Resolved by the one global dev-tree resolver
    # (_config_loader_global_dev_tree), so the export is exactly what
    # resolve_global_dev_tree answers for the same cfg -- quotes and blanks
    # removed, the environment first. When the resolver cannot run, an
    # already-set PGAI_DEV_TREE_PATH stands as given, and a [paths]
    # dev_tree_path line it could not read draws one WARNING
    # (_config_loader_warn_unresolved_dev_tree) instead of being dropped.
    local _dev_tree_path
    if _dev_tree_path="$(_config_loader_global_dev_tree "$cfg")"; then
        export PGAI_DEV_TREE_PATH="${_dev_tree_path}"
    else
        export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-}"
        [[ -n "$PGAI_DEV_TREE_PATH" ]] || _config_loader_warn_unresolved_dev_tree "$cfg"
    fi

    # PGAI_AGENT_KANBAN_TEMP_DIR comes from temp.sh's pgai_temp_dir in its
    # explicit-config form: an override already set in the environment wins
    # (whitespace-trimmed, blank = unset); otherwise the [paths] pair of the
    # cfg this function was handed, a key absent or blank taking its registry
    # default (tmp_root /tmp, tmp_subdir pgai_kanban_tmp); otherwise the
    # wrapper's last resort. pgai_temp_dir creates the directory (mode 0700)
    # and never returns '/'. When it refuses the root (another user's
    # folder; its one stderr line says so) the export is empty and the
    # refused folder is kept, unexported, in PGAI_TEMP_ROOT_REFUSED for the
    # wake's preflight to name (wake_common.sh, _wake_temp_root_preflight).
    local _temp_dir
    if ! _temp_dir="$(pgai_temp_dir "$cfg")"; then
        _temp_dir=""
        PGAI_TEMP_ROOT_REFUSED="$(_pgai_temp_trim "${PGAI_AGENT_KANBAN_TEMP_DIR:-}")"
        [[ -n "$PGAI_TEMP_ROOT_REFUSED" ]] || PGAI_TEMP_ROOT_REFUSED="$(pgai_configured_temp_root "$cfg")"
    fi
    export PGAI_AGENT_KANBAN_TEMP_DIR="$_temp_dir"

    # Export TMPDIR so that mktemp and other tools that respect TMPDIR
    # land under the configured framework temp root rather than /tmp.
    # TMPDIR is derived only from the already-resolved PGAI_AGENT_KANBAN_TEMP_DIR
    # value above, never from a second read of the config.
    export TMPDIR="${PGAI_AGENT_KANBAN_TEMP_DIR}"

    # [providers] ai_auth_mode → AI_AUTH_MODE
    _config_loader_env_first AI_AUTH_MODE "$cfg" providers ai_auth_mode oauth

    # [providers] llm_thinking_enabled, prompt_files and stack_in_system_prompt
    # — true|false only, refused otherwise (_config_loader_check_provider_booleans).
    _config_loader_check_provider_booleans "$cfg" || return 1

    # [chain] pm_mode → PGAI_KANBAN_PM_MODE
    config_export_pm_mode "$cfg"

    # [dashboard] redraw_on_change → PGAI_DASHBOARD_REDRAW_ON_CHANGE
    # true|false only, refused otherwise (environment first; an empty value
    # reads as true). Exported here, so config_export_tunables keeps it.
    local _redraw_on_change
    _config_loader_boolean_into _redraw_on_change "$cfg" dashboard redraw_on_change true \
        PGAI_DASHBOARD_REDRAW_ON_CHANGE || return 1
    export PGAI_DASHBOARD_REDRAW_ON_CHANGE="$_redraw_on_change"

    # [discovery], [dashboard] and [release] tunables → PGAI_* (environment first)
    config_export_tunables "$cfg"

    # [dashboard] rows_per_column → DASHBOARD_ROWS_PER_COLUMN
    DASHBOARD_ROWS_PER_COLUMN="$(config_dashboard_rows_per_column "$cfg")"
    export DASHBOARD_ROWS_PER_COLUMN

    # [dashboard] dashboard_status_glyph → DASHBOARD_STATUS_GLYPH
    # OPTIONAL; default is U+25A0 "■". Validated: must be exactly one visible
    # character. Multi-character values exit non-zero with an error naming the
    # key and the config file path — do not silently truncate.
    if [[ -z "${DASHBOARD_STATUS_GLYPH:-}" ]]; then
        local _glyph _char_count
        read_ini_into _glyph "$cfg" dashboard dashboard_status_glyph "■"
        _glyph="${_glyph:-■}"
        # Characters are counted as UTF-8 lead bytes (every byte outside
        # 0x80-0xBF), so the count does not depend on the caller's locale.
        _config_loader_utf8_char_count_into _char_count "$_glyph"
        if [[ "$_char_count" -ne 1 ]]; then
            echo "ERROR: load_config: dashboard_status_glyph must be exactly one character (got ${_char_count}): ${cfg}" >&2
            return 1
        fi
        export DASHBOARD_STATUS_GLYPH="$_glyph"
    fi

    # Every [wake] integer key below resolves through
    # _config_loader_export_wake_integer: env var already set > cfg value >
    # default, refused dual-channel unless the resolved value is decimal
    # digits only. These are the values the wake loop feeds to bash
    # arithmetic, so a non-number here never reaches it.

    # [wake] max_tasks_per_wake → MAX_TASKS_PER_WAKE
    _config_loader_export_wake_integer "$cfg" max_tasks_per_wake MAX_TASKS_PER_WAKE 5 || return 1

    # [wake] max_runtime_seconds → MAX_RUNTIME_SECONDS
    # Whole-batch wall-clock budget; the outermost of the three runtime
    # ceilings, which must nest task < project <= batch (see max_task_seconds
    # and max_project_seconds below). The default is
    # config_wake_max_runtime_seconds_default.
    _config_loader_export_wake_integer "$cfg" max_runtime_seconds MAX_RUNTIME_SECONDS "" config_wake_max_runtime_seconds_default || return 1

    # [wake] pause_between_tasks → PAUSE_BETWEEN_TASKS
    _config_loader_export_wake_integer "$cfg" pause_between_tasks PAUSE_BETWEEN_TASKS 5 || return 1

    # [wake] stop_on_blocked → STOP_ON_BLOCKED
    # false (default): a task that ends BLOCKED parks only itself -- its
    # dependants stay WAITING and the batch dispatches the next independent
    # task. true: the project's batch stops after the BLOCKED task.
    # true|false only, refused otherwise (_config_loader_export_wake_boolean).
    _config_loader_export_wake_boolean "$cfg" stop_on_blocked STOP_ON_BLOCKED false || return 1

    # [wake] stop_file → STOP_FILE, and its source → STOP_FILE_SOURCE
    # Resolved by config_wake_stop_file, the one resolver the temp purge
    # also asks; the default is <kanban root>/STOP. STOP_FILE_SOURCE
    # (environment, key or default) is resolved first, while STOP_FILE is
    # still what this process inherited: only the default source turns on
    # wake_stop_file_present's old-location check (<temp root>/wakeup/stop).
    export STOP_FILE_SOURCE="$(config_wake_stop_file_source "$cfg")"
    export STOP_FILE="$(config_wake_stop_file "$cfg")"

    # [wake] pm_max_tasks → PM_MAX_TASKS
    _config_loader_export_wake_integer "$cfg" pm_max_tasks PM_MAX_TASKS 15 || return 1

    # [wake] max_task_seconds → MAX_TASK_SECONDS
    # Hard per-task timeout.  On expiry the wake script sends SIGTERM to the
    # provider's whole process group, then SIGKILL to the group (after
    # kill_grace_seconds), and waits for the group to empty.  Finalize then
    # keeps a DONE or WONT-DO the agent already wrote; returns the task to
    # BACKLOG when the limit came from the remaining project or batch budget;
    # returns it to BACKLOG on its feature branch when it committed work and
    # the requeue budget is not spent; and otherwise marks it BLOCKED with
    # the exceeded-runtime reason text (wd_finalize_task,
    # wake_driver_finalize.sh; wake_task_budget.sh).  A BLOCKED TESTER task
    # keeps its worktree.  Default: 5400 (90 min).
    #
    # Nesting invariant: task < project <= batch.  The watchdog is armed, at
    # each dispatch, with min(MAX_TASK_SECONDS, remaining MAX_PROJECT_SECONDS
    # budget, remaining MAX_RUNTIME_SECONDS budget) — wake_task_budget.sh —
    # so this value is the task's own ceiling, never a licence to outrun the
    # project or the batch.  A value at or above either enclosing ceiling
    # (equality included) draws a startup WARNING from run_project_chain.
    # 0 disables this per-task bound alone; the remaining project and batch
    # budgets still cap the task.  The default is config_wake_max_task_seconds_default.
    _config_loader_export_wake_integer "$cfg" max_task_seconds MAX_TASK_SECONDS "" config_wake_max_task_seconds_default || return 1

    # [wake] max_project_seconds → MAX_PROJECT_SECONDS
    # Per-project runtime cap.  Each project gets its own elapsed clock:
    # run_project_chain starts it once the project's repo lock is held and
    # the agent's backlog file has been found, before the per-project setup;
    # when it exceeds MAX_PROJECT_SECONDS the task loop exits.  The
    # per-project setup (config load, dev-tree check, reconciliation, model
    # preflight and the dispatch gate) and the idle pass, including any wait
    # to retake the repo lock there, count against MAX_PROJECT_SECONDS as
    # well as MAX_RUNTIME_SECONDS.  Only the work before the clock starts --
    # wake bootstrap, path resolution, OVERWATCH block triage, the initial
    # repo-lock wait (up to [wake] lock_wait_seconds, default 120) and the
    # backlog check -- counts against MAX_RUNTIME_SECONDS alone, whose clock
    # (WAKE_START_EPOCH) starts when the wake starts.  Under wake-batch.sh
    # each (project, agent) batch is one project, so this cap and
    # MAX_RUNTIME_SECONDS bound the same batch.
    # This cap trips first only when it is lower than MAX_RUNTIME_SECONDS by
    # more than that pre-clock time; with a smaller gap, or equal caps,
    # MAX_RUNTIME_SECONDS trips first.
    # Only a provider wake script run directly (wake/claude.sh, wake/codex.sh)
    # works every project in turn as one batch; there each project gets a
    # fresh clock while MAX_RUNTIME_SECONDS caps the whole run.
    # Default: same as MAX_RUNTIME_SECONDS when unset.
    # Set to 0 to disable the per-project cap (unlimited per project).
    # Nesting invariant: task < project <= batch — the project cap may equal
    # the batch cap (single-project installs), but the per-task limit must
    # stay strictly below it; a project cap above the batch cap draws a
    # startup WARNING and has no effect.
    _config_loader_export_wake_integer "$cfg" max_project_seconds MAX_PROJECT_SECONDS "${MAX_RUNTIME_SECONDS}" || return 1

    # [wake] kill_grace_seconds → KILL_GRACE_SECONDS
    # Seconds between SIGTERM and SIGKILL when the per-task timeout fires;
    # also bounds how long finalization waits for the provider's process
    # group to empty.  Default: 30.
    _config_loader_export_wake_integer "$cfg" kill_grace_seconds KILL_GRACE_SECONDS 30 || return 1

    # [wake] done_linger_seconds → DONE_LINGER_SECONDS
    # How long a provider session may keep running after its task's state
    # became DONE or WONT-DO.  The per-task watchdog polls the task's state;
    # once it is terminal and the session is still running this many seconds
    # later, the wake stops the provider's process group exactly as the
    # timeout does (SIGTERM, then SIGKILL after kill_grace_seconds), records
    # the call's usage, and finalizes the task in the state the agent wrote:
    # no retry, no zero-progress count, no BLOCKED (wake_done_linger.sh).
    # Applies only while the watchdog is armed (an armed per-task limit
    # above 0).  0 turns the rule off.  The default is
    # config_wake_done_linger_seconds_default.
    _config_loader_export_wake_integer "$cfg" done_linger_seconds DONE_LINGER_SECONDS "" \
        config_wake_done_linger_seconds_default || return 1

    # [wake] transient_retry_cap → TRANSIENT_RETRY_CAP
    # The ONE ceiling for the durable ## Transient Retry record.
    # Consumed by wake_common.sh's handle_working_after_exit / recheck_blocked_tasks
    # and by OVERWATCH's check-transient-api-error.sh, both via
    # transient_retry_limit() in overwatch_protocol.sh — never hardcode a second
    # ceiling elsewhere. Default: 3.
    _config_loader_export_wake_integer "$cfg" transient_retry_cap TRANSIENT_RETRY_CAP 3 || return 1

    # [wake] zero_progress_cap → ZERO_PROGRESS_CAP
    # The ONE ceiling for the durable ## Zero Progress record — a SEPARATE
    # counter from transient_retry_cap above (see overwatch_protocol.sh's
    # zero_progress_* header comment for why). Consumed by
    # reconcile_stale_active (wake_reconcile_sweeps.sh) and
    # handle_working_after_exit's non-transient fallback (wake_lifecycle.sh),
    # both via zero_progress_cap() in overwatch_protocol.sh — never hardcode
    # a second ceiling elsewhere. Default: 3.
    _config_loader_export_wake_integer "$cfg" zero_progress_cap ZERO_PROGRESS_CAP 3 || return 1

    # [wake] block_storm_window → BLOCK_STORM_WINDOW
    # Seconds back from now. Two or more human-gated blocks sharing one
    # reason_code inside this window are a systemic block storm, the
    # condition under which the dispatch gate holds a whole project; a lone
    # task-local block gates only its own dependents. Default: 3600.
    _config_loader_export_wake_integer "$cfg" block_storm_window BLOCK_STORM_WINDOW 3600 || return 1

    # [wake] block_hold_cap → BLOCK_HOLD_CAP
    # Seconds. The longest the blocked-task dispatch gate holds a project,
    # measured from the block that began the hold, whatever the blocks are;
    # the hold lifts by itself then even if no one resolves them. Default:
    # 3600.
    _config_loader_export_wake_integer "$cfg" block_hold_cap BLOCK_HOLD_CAP 3600 || return 1

    # [wake] usage_limit_pause_seconds → USAGE_LIMIT_PAUSE_SECONDS
    # Seconds. When a provider reports its usage limit without a reset time
    # the wake can read, dispatch to that provider pauses fleet-wide for
    # this long (pgai_agent_kanban.lib.provider_pause). A stated reset time
    # always wins. Default: 3600.
    _config_loader_export_wake_integer "$cfg" usage_limit_pause_seconds USAGE_LIMIT_PAUSE_SECONDS 3600 || return 1

    # [wake] systemic_block_reasons → SYSTEMIC_BLOCK_REASONS
    # Block Record reason codes that gate a project's dispatch on their own,
    # without a storm. Exported as written (blank when absent): the reader,
    # pgai_agent_kanban.overwatch.block_storm, owns the default list, reads
    # "none" as no code, and warns about and ignores an unknown code rather
    # than refusing -- a typo must not stop a wake.
    _config_loader_env_first SYSTEMIC_BLOCK_REASONS "$cfg" wake systemic_block_reasons ""

    # [wake] lock_wait_seconds → LOCK_WAIT_SECONDS
    # Seconds a wake keeps retrying, with backoff, for a repo lock whose
    # holder is another wake chain before it defers the project; any other
    # holder is not waited on. Never longer than the batch's remaining
    # runtime budget; one budget per project per firing, shared by the
    # first pass and the end-of-iteration retry. 0 = a single attempt.
    # Consumed by lib/wake_lock_wait.sh. Default: 120.
    _config_loader_export_wake_integer "$cfg" lock_wait_seconds LOCK_WAIT_SECONDS 120 || return 1

    # [wake] lock_starvation_firings → LOCK_STARVATION_FIRINGS
    # Consecutive firings a role may end deferred on repo-lock contention
    # while it has a BACKLOG task before the lock-starvation warning is
    # logged; from then until that role takes the lock, PM wakes skip
    # discovery while its task is ready. 0 turns the guard off. Consumed by
    # lib/wake_lock_wait.sh. Default: 3.
    _config_loader_export_wake_integer "$cfg" lock_starvation_firings LOCK_STARVATION_FIRINGS 3 || return 1

    # [wake] model_preflight_ttl_seconds → MODEL_PREFLIGHT_TTL_SECONDS
    # Seconds a codex model-preflight PASS is remembered per model, so a
    # firing inside the window dispatches without another real model
    # request. 0 checks on every firing that has a task to dispatch.
    # Consumed by lib/provider_codex.sh. Default: 3600.
    _config_loader_export_wake_integer "$cfg" model_preflight_ttl_seconds MODEL_PREFLIGHT_TTL_SECONDS 3600 || return 1

    # [wake] model_preflight_timeout_seconds → MODEL_PREFLIGHT_TIMEOUT_SECONDS
    # Bound on the codex model-preflight call, which runs under the
    # project's repo lock: on expiry the call is stopped, the preflight
    # fails, and run_project_chain releases the lock. 0 = no bound.
    # Consumed by lib/provider_codex.sh. Default: 60.
    _config_loader_export_wake_integer "$cfg" model_preflight_timeout_seconds MODEL_PREFLIGHT_TIMEOUT_SECONDS 60 || return 1

    # [wake] idle_full_pass_minutes → IDLE_FULL_PASS_MINUTES
    # Minutes. The longest an idle stamp written by a clean idle pass lets
    # later firings skip a project whose inputs have not changed. 0 turns
    # the idle skip and the project-halt marker off: no stamp or marker is
    # written or read, and every firing starts every batch. Default: 10.
    _config_loader_export_wake_integer "$cfg" idle_full_pass_minutes IDLE_FULL_PASS_MINUTES 10 || return 1

    # [wake] remote_timeout_seconds → REMOTE_TIMEOUT_SECONDS
    # Seconds. Bound on each remote contact the wake's own passes make (the
    # git fetch before a release version is minted, the ls-remote calls of
    # discovery's guards); a contact that runs longer is given up and
    # treated as a failed contact. 0 = no bound. Consumed by
    # pp_git_remote_contact (project_paths.sh). Default: 30.
    _config_loader_export_wake_integer "$cfg" remote_timeout_seconds REMOTE_TIMEOUT_SECONDS 30 || return 1

    # [wake] fetch_every_pass → FETCH_EVERY_PASS
    # false (default): the wake's own passes run git fetch only when
    # discovery is about to mint a release version. true: a fetch on every
    # PM pass, still bounded by remote_timeout_seconds. true|false only,
    # refused otherwise (_config_loader_export_wake_boolean).
    _config_loader_export_wake_boolean "$cfg" fetch_every_pass FETCH_EVERY_PASS false || return 1

    # [cleanup] retention_days → PGAI_CLEANUP_RETENTION_DAYS
    _config_loader_env_first PGAI_CLEANUP_RETENTION_DAYS "$cfg" cleanup retention_days 30

    # [cleanup] trivial_log_bytes → PGAI_CLEANUP_TRIVIAL_LOG_BYTES
    _config_loader_env_first PGAI_CLEANUP_TRIVIAL_LOG_BYTES "$cfg" cleanup trivial_log_bytes 1700

    # [cleanup] trivial_log_hours → PGAI_CLEANUP_TRIVIAL_LOG_HOURS
    _config_loader_env_first PGAI_CLEANUP_TRIVIAL_LOG_HOURS "$cfg" cleanup trivial_log_hours 6

    # -----------------------------------------------------------------------
    # [release] deferral-posture keys — deferred_bugs, deferred_bug_level,
    # defer_piggyback, deep_verify. See the "[release]" Key Registry entry
    # above for accepted values, defaults, and the boolean-strictness /
    # deep_verify-exception doctrine. read_ini's section scoping means a
    # same-named key sitting in some OTHER section of $cfg (e.g. a stray
    # defer_piggyback under [training]) is never read here and never
    # triggers a refusal — only the [release]-scoped value is this
    # registry's business.
    #
    # Every refusal below is BLOCK-WORTHY (docs/blocking-site-census.md):
    # an unrecognized value for any of these four keys cannot be silently
    # resolved into a posture nobody asked for — the same invariant-by-
    # design reasoning CENSUS-ANCHOR deep-verify-02 already applies to
    # deep_verify in team/scripts/deep-verify.sh.
    # -----------------------------------------------------------------------

    # [release] deferred_bugs → PGAI_DEFERRED_BUGS (master switch: whether
    # bugs are deferred at all).
    local _rel_deferred_bugs
    read_ini_into _rel_deferred_bugs "$cfg" release deferred_bugs ""
    if [[ -z "$_rel_deferred_bugs" ]]; then
        _config_loader_narrate_default_once deferred_bugs "false"
        _rel_deferred_bugs="false"
    fi
    case "$_rel_deferred_bugs" in
        true|false) ;;
        *)
            pgai_emit_error_contract \
                "config_loader.release.invalid_deferred_bugs" \
                "config_loader: load_config: [release] deferred_bugs='${_rel_deferred_bugs}' in ${cfg} is not an accepted value." \
                "$(_config_loader_release_remedy "$cfg" deferred_bugs false)"
            # CENSUS-ANCHOR: config-loader-deferred-bugs-01
            return 1
            ;;
    esac
    export PGAI_DEFERRED_BUGS="$_rel_deferred_bugs"

    # [release] deferred_bug_level → PGAI_DEFERRED_BUG_LEVEL (which
    # severities wait). low|medium|high; high defers every bug, so no bug
    # can ever trigger an RC on its own while level=high.
    local _rel_deferred_bug_level
    read_ini_into _rel_deferred_bug_level "$cfg" release deferred_bug_level ""
    if [[ -z "$_rel_deferred_bug_level" ]]; then
        _config_loader_narrate_default_once deferred_bug_level "low"
        _rel_deferred_bug_level="low"
    fi
    case "$_rel_deferred_bug_level" in
        low|medium|high) ;;
        *)
            pgai_emit_error_contract \
                "config_loader.release.invalid_deferred_bug_level" \
                "config_loader: load_config: [release] deferred_bug_level='${_rel_deferred_bug_level}' in ${cfg} is not an accepted value." \
                "$(_config_loader_release_remedy "$cfg" deferred_bug_level low)"
            # CENSUS-ANCHOR: config-loader-deferred-bug-level-01
            return 1
            ;;
    esac
    export PGAI_DEFERRED_BUG_LEVEL="$_rel_deferred_bug_level"

    # [release] defer_piggyback → PGAI_DEFER_PIGGYBACK (whether a bug ABOVE
    # the level triggering an RC carries every deferred bug along with it).
    local _rel_defer_piggyback
    read_ini_into _rel_defer_piggyback "$cfg" release defer_piggyback ""
    if [[ -z "$_rel_defer_piggyback" ]]; then
        _config_loader_narrate_default_once defer_piggyback "true"
        _rel_defer_piggyback="true"
    fi
    case "$_rel_defer_piggyback" in
        true|false) ;;
        *)
            pgai_emit_error_contract \
                "config_loader.release.invalid_defer_piggyback" \
                "config_loader: load_config: [release] defer_piggyback='${_rel_defer_piggyback}' in ${cfg} is not an accepted value." \
                "$(_config_loader_release_remedy "$cfg" defer_piggyback true)"
            # CENSUS-ANCHOR: config-loader-defer-piggyback-01
            return 1
            ;;
    esac
    export PGAI_DEFER_PIGGYBACK="$_rel_defer_piggyback"

    # [release] deep_verify — validated here, exported nowhere. The value is
    # read where it is used: pp_deep_verify_mode() in project_paths.sh (and
    # its Python twin in ops/read.py) resolves project.cfg > kanban.cfg >
    # weekly on every call, so this kanban.cfg tier takes effect for every
    # project that does not set its own. This check only makes an
    # unrecognized kanban-wide value refuse at load, as the other three
    # [release] posture keys do. Accepted values are its word spellings
    # weekly|off PLUS true|false as an explicit exception to the
    # boolean-strictness rule above (true=weekly, false=off).
    local _rel_deep_verify
    read_ini_into _rel_deep_verify "$cfg" release deep_verify ""
    if [[ -z "$_rel_deep_verify" ]]; then
        _config_loader_narrate_default_once deep_verify "weekly"
        _rel_deep_verify="weekly"
    fi
    case "$_rel_deep_verify" in
        weekly|true|off|false) ;;
        *)
            pgai_emit_error_contract \
                "config_loader.release.invalid_deep_verify" \
                "config_loader: load_config: [release] deep_verify='${_rel_deep_verify}' in ${cfg} is not an accepted value." \
                "$(_config_loader_release_remedy "$cfg" deep_verify weekly)"
            # CENSUS-ANCHOR: config-loader-deep-verify-01
            return 1
            ;;
    esac

    # [overwatch] runaway_* thresholds — validated here, exported nowhere.
    # runaway.py reads each one itself (project.cfg first, then kanban.cfg);
    # this check makes a value that is not a whole number refuse at load,
    # naming the key, rather than turn the runaway detector off.
    _config_loader_check_runaway_threshold "$cfg" runaway_releases_per_hour 5 || return 1
    _config_loader_check_runaway_threshold "$cfg" runaway_rc_cycles_per_day 2 || return 1
    _config_loader_check_runaway_threshold "$cfg" runaway_reason_repeats 3 || return 1
    _config_loader_check_runaway_threshold "$cfg" runaway_inbox_entries_per_day 20 || return 1

    # [models.<provider>] per-role model overrides → PGAI_<ROLE>_MODEL
    # The active provider is resolved lazily: if read_active_provider is available
    # (sourced by the provider lib), use it; otherwise fall back to the [providers]
    # active key from this same config.
    local _active_provider
    _active_provider="$(_config_loader_active_provider)"

    local _models_section="models.${_active_provider}"

    # Read the provider default once; applied uniformly to every unset role below.
    # Resolution order per role:
    #   1. PGAI_<ROLE>_MODEL already exported (e.g. from env) — wins, never overwritten.
    #   2. [models.<provider>] <role>   — per-role config value.
    #   3. [models.<provider>] default  — provider-wide fallback (this tier).
    # When all three are empty the role's env var remains unset; the wake path
    # will log a non-blocking warning and let the provider CLI choose its default.
    local _provider_default_model
    read_ini_into _provider_default_model "$cfg" "$_models_section" "default" ""

    local _role _model _upper _var
    for _role in pm coder writer tester cm po; do
        _upper="${_role^^}"
        _var="PGAI_${_upper}_MODEL"
        # Skip roles already set in the environment (tier 1 wins).
        if [[ -n "${!_var:-}" ]]; then
            continue
        fi
        # Tier 2: per-role config value.
        read_ini_into _model "$cfg" "$_models_section" "$_role" ""
        # Tier 3: provider default fallback when per-role is also empty.
        if [[ -z "$_model" ]]; then
            _model="$_provider_default_model"
        fi
        if [[ -n "$_model" ]]; then
            export "$_var"="$_model"
        fi
    done

    # [providers] llm_effort → PGAI_<ROLE>_EFFORT
    # Resolved exactly like PGAI_<ROLE>_MODEL above (env wins over cfg) via
    # resolve_role_effort() — a single global cfg key, no per-role matrix.
    # Absent everywhere means nothing is exported, which is byte-identical
    # to today's behavior (no PGAI_<ROLE>_EFFORT var exists at all).  A
    # value the active provider does not accept fails load_config loud,
    # naming the exact source key that supplied it and the provider's list.
    local _role_e _resolved_e _resolved_e_value _resolved_e_source _var_e
    for _role_e in pm coder writer tester cm po; do
        _resolved_e=""
        _resolved_e="$(resolve_role_effort "$_role_e")"
        if [[ $? -ne 0 ]]; then
            return 1
        fi
        _resolved_e_value="${_resolved_e%%|*}"
        _resolved_e_source="${_resolved_e#*|}"
        if [[ -n "$_resolved_e_value" ]]; then
            _var_e="PGAI_${_role_e^^}_EFFORT"
            export "$_var_e"="$_resolved_e_value"
        fi
        # _resolved_e_source is not exported here — it is derivable on demand
        # by re-calling resolve_role_effort(), which is what the provider
        # wake lanes do at dispatch time for their narration line.
        unset _resolved_e_source
    done

    return 0
}

# ---------------------------------------------------------------------------
# config_startup_prelude [kanban_root]
#
# The shared startup step of the kanban entry-point scripts. Call it once,
# before strict mode, at the point the script used to source the operator's
# user config — after <root>/bashrc and <root>/env, so the order of those
# three files is unchanged. It:
#
#   1. sources $HOME/.config/pgai-kanban.cfg when that file exists
#      (operator-local bash config, sourced as-is), and records its path in
#      CONFIG_STARTUP_USER_CFG_SOURCED (blank when nothing was sourced; not
#      exported) so the caller can say in its log that the file was read --
#      the wake bootstrap does, once its log() exists;
#   2. when <kanban_root>/kanban.cfg exists, exports PGAI_KANBAN_PM_MODE from
#      its [chain] pm_mode (default automatic) through config_export_pm_mode:
#      a value the operator put in the environment, or one the user config
#      set, wins over kanban.cfg; a value an earlier prelude read from a
#      kanban.cfg and a long-lived parent (the dashboard) passed down is read
#      again, so every run shows the file's current mode.
#
# kanban_root defaults to $PGAI_AGENT_KANBAN_ROOT_PATH. A second call in the
# same shell is a no-op (the user config is not sourced twice); the guard is
# not exported, so each child script runs its own startup. Always returns 0.
# kanban.cfg is read through one load scope (ini_parser.sh) open for step 2
# alone, so a later read in the same shell sees an edit to the file.
#
# The user config is sourced inside this function: plain and exported
# assignments in it behave exactly as at top level, but a bare `declare` in
# it would make a function-local variable.
# ---------------------------------------------------------------------------
config_startup_prelude() {
    [[ -n "${_CONFIG_STARTUP_PRELUDE_DONE:-}" ]] && return 0
    _CONFIG_STARTUP_PRELUDE_DONE=1

    CONFIG_STARTUP_USER_CFG_SOURCED=""
    if [[ -f "$HOME/.config/pgai-kanban.cfg" ]]; then
        CONFIG_STARTUP_USER_CFG_SOURCED="$HOME/.config/pgai-kanban.cfg"
        # shellcheck source=/dev/null
        source "$HOME/.config/pgai-kanban.cfg"
    fi

    local _csp_cfg="${1:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}/kanban.cfg"
    if [[ -f "$_csp_cfg" ]]; then
        ini_scope_open "$_csp_cfg"
        config_export_pm_mode "$_csp_cfg"
        ini_scope_close "$_csp_cfg"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# config_export_pm_mode <kanban.cfg>
#
# The one read of [chain] pm_mode: exports PGAI_KANBAN_PM_MODE from
# <kanban.cfg> (default automatic), and exports the value it read as
# _PGAI_KANBAN_PM_MODE_FROM_CFG so a child can tell a value read from the
# file from an operator override. A PGAI_KANBAN_PM_MODE already in the
# environment wins -- an operator's export, the user config's or the env
# file's assignment -- unless it equals _PGAI_KANBAN_PM_MODE_FROM_CFG: then
# it is a value an earlier call read from a kanban.cfg and passed down (the
# dashboard's creation prelude, inherited by its status loop and panes),
# and the file is read again, so each run sees the file's current mode.
# load_config and config_startup_prelude both call it. Always returns 0.
# ---------------------------------------------------------------------------
config_export_pm_mode() {
    if [[ -n "${PGAI_KANBAN_PM_MODE:-}" && "$PGAI_KANBAN_PM_MODE" != "${_PGAI_KANBAN_PM_MODE_FROM_CFG:-}" ]]; then
        export PGAI_KANBAN_PM_MODE
        return 0
    fi
    read_ini_into PGAI_KANBAN_PM_MODE "$1" chain pm_mode automatic
    _PGAI_KANBAN_PM_MODE_FROM_CFG="$PGAI_KANBAN_PM_MODE"
    export PGAI_KANBAN_PM_MODE _PGAI_KANBAN_PM_MODE_FROM_CFG
    return 0
}

# ---------------------------------------------------------------------------
# config_export_tunables [kanban.cfg]
#
# The one read of each operator tunable below that an environment variable
# may also set. For each, a non-empty value already in the environment wins;
# otherwise the key is read from <kanban.cfg>, else its default. Each is
# exported, so a child process inherits the resolved value.
#
#   [discovery] settle_seconds       -> PGAI_DISCOVERY_SETTLE_SECONDS          (60)
#   [discovery] reject_threshold     -> PGAI_DISCOVERY_REJECT_THRESHOLD        (3)
#   [dashboard] status_max_width     -> PGAI_DASHBOARD_STATUS_MAX_WIDTH        (320)
#   [dashboard] arm_timeout_seconds  -> PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS     (20)
#   [dashboard] redraw_on_change     -> PGAI_DASHBOARD_REDRAW_ON_CHANGE        (true)
#   [dashboard] slow_refresh_seconds -> PGAI_DASHBOARD_SLOW_REFRESH_SECONDS    (30)
#   [dashboard] full_repaint_seconds -> PGAI_DASHBOARD_FULL_REPAINT_SECONDS    (60)
#   [release] deep_verify_freshness_window_days
#                                    -> PGAI_DEEP_VERIFY_FRESHNESS_WINDOW_DAYS (7)
#
# <kanban.cfg> defaults to the file the most recent load_config recorded,
# else $KANBAN_ROOT/kanban.cfg (then $PGAI_AGENT_KANBAN_ROOT_PATH's); a file
# that does not exist resolves every key to its default. Values are passed
# through as written; each consumer validates its own (load_config refuses a
# redraw_on_change other than true or false before it calls this). Always
# returns 0.
# <kanban.cfg> is read through one load scope (ini_parser.sh) open for this
# call alone, so a later read in the same shell sees an edit to the file.
# ---------------------------------------------------------------------------
config_export_tunables() {
    local cfg="${1:-${_CONFIG_LOADER_CFG_PATH:-${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}/kanban.cfg}}"
    ini_scope_open "$cfg"
    _config_loader_env_first PGAI_DISCOVERY_SETTLE_SECONDS "$cfg" discovery settle_seconds 60
    _config_loader_env_first PGAI_DISCOVERY_REJECT_THRESHOLD "$cfg" discovery reject_threshold 3
    _config_loader_env_first PGAI_DASHBOARD_STATUS_MAX_WIDTH "$cfg" dashboard status_max_width 320
    _config_loader_env_first PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS "$cfg" dashboard arm_timeout_seconds 20
    _config_loader_env_first PGAI_DASHBOARD_REDRAW_ON_CHANGE "$cfg" dashboard redraw_on_change true
    _config_loader_env_first PGAI_DASHBOARD_SLOW_REFRESH_SECONDS "$cfg" dashboard slow_refresh_seconds 30
    _config_loader_env_first PGAI_DASHBOARD_FULL_REPAINT_SECONDS "$cfg" dashboard full_repaint_seconds 60
    _config_loader_env_first PGAI_DEEP_VERIFY_FRESHNESS_WINDOW_DAYS "$cfg" release deep_verify_freshness_window_days 7
    ini_scope_close "$cfg"
    return 0
}

# ---------------------------------------------------------------------------
# config_dashboard_rows_per_column [<kanban.cfg> | --default]
#
# Prints the rows each dashboard board column renders: DASHBOARD_ROWS_PER_COLUMN
# when it is set and non-blank, else [dashboard] rows_per_column from
# <kanban.cfg>, else 21 -- the one place that default is written. Every
# dashboard script that needs the row count calls this; none reads the key
# itself.
#
# <kanban.cfg> defaults to the file the most recent load_config recorded; an
# empty path or one naming no file reads as a cfg without the key. The value
# is printed as found: the callers that validate it (create.sh,
# column-render.sh) fall back to `config_dashboard_rows_per_column --default`,
# which prints the default alone, ignoring the environment and every cfg.
#
# Returns read_ini's status: non-zero, with its reason on stderr, only when
# <kanban.cfg> exists but cannot be read.
# ---------------------------------------------------------------------------
config_dashboard_rows_per_column() {
    local cfg="${1-${_CONFIG_LOADER_CFG_PATH:-}}"
    local value
    if [[ "$cfg" == "--default" ]]; then
        cfg=""
    elif [[ -n "${DASHBOARD_ROWS_PER_COLUMN:-}" ]]; then
        printf '%s\n' "$DASHBOARD_ROWS_PER_COLUMN"
        return 0
    fi
    read_ini_into value "$cfg" dashboard rows_per_column 21 || return
    printf '%s\n' "$value"
}

# ---------------------------------------------------------------------------
# _config_wake_stop_file_resolve_into <path_var> <source_var> [cfg]
#
# Sets <path_var> to the operator stop file the wake honours and
# <source_var> to the source that gave it:
#   environment  STOP_FILE is set in the environment
#   key          [wake] stop_file is present in <cfg> (a blank value sets
#                an empty path: no stop file)
#   default      neither: <kanban root>/STOP, the kanban root being the
#                directory holding <cfg> (KANBAN_ROOT, then
#                PGAI_AGENT_KANBAN_ROOT_PATH, when no cfg is known), as an
#                absolute path
# load_config exports both (STOP_FILE, STOP_FILE_SOURCE), so a STOP_FILE
# inherited from an earlier load_config is not an operator override: when
# STOP_FILE_SOURCE says key or default and STOP_FILE still equals what
# <cfg> resolves to, that source stands. Only the default source makes
# wake_stop_file_present (wake_common.sh) also honour the old place,
# <temp root>/wakeup/stop.
# ---------------------------------------------------------------------------
_config_wake_stop_file_resolve_into() {
    local -n _sfr_path="$1" _sfr_source="$2"
    local _sfr_cfg="${3:-${_CONFIG_LOADER_CFG_PATH:-}}" _sfr_root _sfr_value
    if [[ -n "$_sfr_cfg" ]]; then
        path_dirname_into _sfr_root "$_sfr_cfg"
    else
        _sfr_root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
    fi
    # A relative root (a wake started as kanban/scripts/wake/claude.sh) is
    # made absolute, so the path does not move with the working directory.
    [[ -z "$_sfr_root" || "$_sfr_root" == /* ]] || _sfr_root="${PWD%/}/${_sfr_root#./}"
    # A newline default marks an absent key: no INI value holds one.
    read_ini_into _sfr_value "$_sfr_cfg" wake stop_file $'\n'
    if [[ "$_sfr_value" == $'\n' ]]; then
        _sfr_path="${_sfr_root%/}/STOP"
        _sfr_source="default"
    else
        _sfr_path="$_sfr_value"
        _sfr_source="key"
    fi
    if [[ -n "${STOP_FILE:-}" ]]; then
        case "${STOP_FILE_SOURCE:-}" in
            key|default) [[ "$STOP_FILE" == "$_sfr_path" ]] && return 0 ;;
        esac
        _sfr_path="$STOP_FILE"
        _sfr_source="environment"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# config_wake_stop_file [cfg]
#
# Prints the operator stop file the wake honours: STOP_FILE when the
# environment sets it, else [wake] stop_file in <cfg> (default: the cfg the
# most recent load_config read), else <kanban root>/STOP
# (_config_wake_stop_file_resolve_into). A stop_file key present with a
# blank value prints an empty line: no stop file. load_config exports the
# answer as STOP_FILE; the temp purge (temp_purge.sh) asks it so the file
# it keeps is the one the wake checks.
# ---------------------------------------------------------------------------
config_wake_stop_file() {
    local _sf_path _sf_source
    _config_wake_stop_file_resolve_into _sf_path _sf_source "${1:-}"
    printf '%s\n' "$_sf_path"
}

# ---------------------------------------------------------------------------
# config_wake_stop_file_source [cfg]
#
# Prints which source gave config_wake_stop_file's answer: environment,
# key or default. load_config exports it as STOP_FILE_SOURCE.
# ---------------------------------------------------------------------------
config_wake_stop_file_source() {
    local _sf_path _sf_source
    _config_wake_stop_file_resolve_into _sf_path _sf_source "${1:-}"
    printf '%s\n' "$_sf_source"
}

# ---------------------------------------------------------------------------
# config_get <section> <key> [default]
#
# Explicit accessor for a single kanban.cfg key.
# Uses the config path set by the most recent load_config call.
# If load_config has not been called, returns default (or empty string).
#
# Example:
#   value=$(config_get paths dev_tree_path "")
# ---------------------------------------------------------------------------
config_get() {
    local section="${1:-}"
    local key="${2:-}"
    local default="${3:-}"

    if [[ -z "$section" || -z "$key" ]]; then
        echo "ERROR: config_get: section and key are required." >&2
        return 1
    fi

    if [[ -z "$_CONFIG_LOADER_CFG_PATH" ]]; then
        # load_config has not been called; return default.
        printf '%s' "$default"
        return 0
    fi

    read_ini "$_CONFIG_LOADER_CFG_PATH" "$section" "$key" "$default"
}

# ---------------------------------------------------------------------------
# config_use_file <cfg>
#
# Points config_get, and the accessors that read through it
# (config_llm_thinking_enabled, config_summary_model), at <cfg> without
# loading it: nothing is validated, exported or narrated. For a child
# process whose parent already ran load_config on the same file
# (lib/summary_model_call.sh, started by project-summary.sh --llm), so the
# file is checked and its warnings printed once per run, not once per call.
# ---------------------------------------------------------------------------
config_use_file() {
    _CONFIG_LOADER_CFG_PATH="${1:-}"
}

# ---------------------------------------------------------------------------
# config_summary_model
#
# Prints "<model>|<source>": the model project-summary.sh --llm runs each
# one-line summary on, for the active provider, from the cfg the most recent
# load_config (or config_use_file) named. [models.<provider>] summary when it
# is set, else [models.<provider>] default, else an empty model with the
# source "provider CLI default for summary" -- no model option is passed and
# the CLI chooses. No environment variable overrides it.
# ---------------------------------------------------------------------------
config_summary_model() {
    local _sm_provider _sm_section _sm_model=""
    _sm_provider="$(_config_loader_active_provider)"
    _sm_section="models.${_sm_provider}"
    if [[ -n "$_CONFIG_LOADER_CFG_PATH" ]]; then
        read_ini_into _sm_model "$_CONFIG_LOADER_CFG_PATH" "$_sm_section" summary ""
        if [[ -n "$_sm_model" ]]; then
            printf '%s|%s\n' "$_sm_model" "[${_sm_section}] summary"
            return 0
        fi
        read_ini_into _sm_model "$_CONFIG_LOADER_CFG_PATH" "$_sm_section" default ""
        if [[ -n "$_sm_model" ]]; then
            printf '%s|%s\n' "$_sm_model" "[${_sm_section}] default"
            return 0
        fi
    fi
    printf '|%s\n' "provider CLI default for summary"
}

# ---------------------------------------------------------------------------
# _config_loader_testing_value <cfg> <key>
#
# Prints the raw [testing] <key> value from <cfg>, or nothing when <cfg> is
# empty, names no regular file, or carries no such key. A kanban.cfg that
# does not exist (a dev tree with no installed config) reads exactly like
# one whose [testing] section is absent: every key takes its default.
# ---------------------------------------------------------------------------
_config_loader_testing_value() {
    local cfg="$1" key="$2"
    [[ -n "$cfg" && -f "$cfg" ]] || return 0
    read_ini "$cfg" testing "$key" ""
}

# ---------------------------------------------------------------------------
# config_testing_workers [cfg]
#
# Resolve [testing] workers — the bounded parallel worker budget for the
# gated test runners — and print it on stdout as plain decimal digits.
# 0 and 1 both mean serial; the caller decides what to do with each.
#
# <cfg> defaults to the file the most recent load_config call recorded.
# Absent, blank, or no cfg file at all: prints the default 3 and narrates
# that once per process on stderr. Leading zeros are dropped ('03' -> 3,
# '00' -> 0) so the printed value is safe in bash arithmetic.
#
# Returns 0 with the value on stdout, or 1 with nothing on stdout and the
# dual-channel refusal on stderr when the value is not decimal digits only.
# ---------------------------------------------------------------------------
config_testing_workers() {
    local cfg="${1:-${_CONFIG_LOADER_CFG_PATH}}"
    local value suggested
    value="$(_config_loader_testing_value "$cfg" workers)"

    if [[ -z "$value" ]]; then
        _config_loader_narrate_default_once workers "3" testing config_testing_workers
        printf '%s\n' "3"
        return 0
    fi

    if [[ ! "$value" =~ ^[0-9]+$ ]]; then
        suggested="${value%%[^0-9]*}"
        [[ -n "$suggested" ]] || suggested="3"
        # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by
        # design. The value bounds how many pytest workers a gated run
        # starts on a shared host; guessing a number from 'abc' or '3x'
        # would run a budget nobody chose, so the runner is refused before
        # it starts anything. The remedy edits the key inside [testing]
        # alone, leaving any same-named key in another section as it was.
        pgai_emit_error_contract \
            "config_loader.testing.invalid_workers" \
            "config_loader: config_testing_workers: [testing] workers='${value}' in ${cfg} is not an accepted value; it must be a non-negative whole number in decimal digits (0 or 1 = serial)." \
            "sed -i '/^[[:space:]]*\\[testing\\][[:space:]]*\$/,/^[[:space:]]*\\[/ s/^[[:space:]]*workers[[:space:]]*=.*/workers = ${suggested}/' \"${cfg}\""
        # CENSUS-ANCHOR: config-loader-testing-workers-01
        return 1
    fi

    # Drop leading zeros without arithmetic, which would read them as octal.
    value="${value#"${value%%[!0]*}"}"
    printf '%s\n' "${value:-0}"
    return 0
}

# ---------------------------------------------------------------------------
# config_testing_coverage [cfg]
#
# Resolve [testing] coverage — whether the gated test runners may collect
# coverage — and print 'true' or 'false' on stdout. Kanban-wide only: there
# is no project.cfg key for it. This reads the cfg file alone; any
# environment override is the runner's own business, not this resolver's.
#
# <cfg> defaults to the file the most recent load_config call recorded.
# Absent, blank, or no cfg file at all: prints the default 'false' and
# narrates that once per process on stderr.
#
# Returns 0 with the value on stdout, or 1 with nothing on stdout and the
# dual-channel refusal on stderr for anything but true|false.
# ---------------------------------------------------------------------------
config_testing_coverage() {
    local cfg="${1:-${_CONFIG_LOADER_CFG_PATH}}"
    local value
    value="$(_config_loader_testing_value "$cfg" coverage)"

    if [[ -z "$value" ]]; then
        _config_loader_narrate_default_once coverage "false" testing config_testing_coverage
        printf '%s\n' "false"
        return 0
    fi

    case "$value" in
        true|false) ;;
        *)
            # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by
            # design, the same boolean-strictness rule the [release]
            # posture keys follow. 'on', 'yes' or a typo cannot be resolved
            # silently into a coverage setting nobody asked for. The remedy
            # edits the key inside [testing] alone, leaving any same-named
            # key in another section as it was.
            pgai_emit_error_contract \
                "config_loader.testing.invalid_coverage" \
                "config_loader: config_testing_coverage: [testing] coverage='${value}' in ${cfg} is not an accepted value (accepted: true|false; 'on'/'off' are not accepted spellings)." \
                "sed -i '/^[[:space:]]*\\[testing\\][[:space:]]*\$/,/^[[:space:]]*\\[/ s/^[[:space:]]*coverage[[:space:]]*=.*/coverage = false/' \"${cfg}\""
            # CENSUS-ANCHOR: config-loader-testing-coverage-01
            return 1
            ;;
    esac

    printf '%s\n' "$value"
    return 0
}

# ---------------------------------------------------------------------------
# config_testing_pre_merge_affected_cap [cfg]
#
# Resolve [testing] pre_merge_affected_cap — the most affected test files a
# pre-merge run selects — and print it on stdout as plain decimal digits.
# It caps how many test files are chosen, not how many workers run them:
# the run still uses the [testing] workers budget.
#
# 0 means no cap: every affected test file is selected. The affected-test
# finder (pgai_agent_kanban.testing.affected) takes that as cap=None and
# refuses a literal 0, so a caller translates 0 before handing it on; any
# other value is passed through as the finder's cap.
#
# <cfg> defaults to the file the most recent load_config call recorded.
# Absent, blank, or no cfg file at all: prints the default 60 and narrates
# that once per process on stderr. Leading zeros are dropped ('040' -> 40,
# '00' -> 0) so the printed value is safe in bash arithmetic.
#
# Returns 0 with the value on stdout, or 1 with nothing on stdout and the
# dual-channel refusal on stderr when the value is not decimal digits only.
# ---------------------------------------------------------------------------
config_testing_pre_merge_affected_cap() {
    local cfg="${1:-${_CONFIG_LOADER_CFG_PATH}}"
    local value suggested
    value="$(_config_loader_testing_value "$cfg" pre_merge_affected_cap)"

    if [[ -z "$value" ]]; then
        _config_loader_narrate_default_once pre_merge_affected_cap "60" testing config_testing_pre_merge_affected_cap
        printf '%s\n' "60"
        return 0
    fi

    if [[ ! "$value" =~ ^[0-9]+$ ]]; then
        suggested="${value%%[^0-9]*}"
        [[ -n "$suggested" ]] || suggested="60"
        # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by
        # design, the same rule [testing] workers follows. The value decides
        # how many affected test files a pre-merge run selects; guessing a
        # number from 'abc' or '-5' would run a selection nobody chose, so
        # the pre-merge run is refused before it selects anything. Only that
        # run reads the key, so the refusal never stops a wake or an RC.
        # The remedy edits the key inside [testing] alone, leaving any
        # same-named key in another section as it was.
        pgai_emit_error_contract \
            "config_loader.testing.invalid_pre_merge_affected_cap" \
            "config_loader: config_testing_pre_merge_affected_cap: [testing] pre_merge_affected_cap='${value}' in ${cfg} is not an accepted value; it must be a non-negative whole number in decimal digits (0 = no cap)." \
            "sed -i '/^[[:space:]]*\\[testing\\][[:space:]]*\$/,/^[[:space:]]*\\[/ s/^[[:space:]]*pre_merge_affected_cap[[:space:]]*=.*/pre_merge_affected_cap = ${suggested}/' \"${cfg}\""
        # CENSUS-ANCHOR: config-loader-testing-pre-merge-cap-01
        return 1
    fi

    # Drop leading zeros without arithmetic, which would read them as octal.
    value="${value#"${value%%[!0]*}"}"
    printf '%s\n' "${value:-0}"
    return 0
}

# ---------------------------------------------------------------------------
# config_testing_detached_wait_seconds [cfg]
#
# Resolve [testing] detached_wait_seconds — the seconds one run-detached.sh
# wait call (or start --wait) waits when no --seconds is given — and print
# it on stdout as plain decimal digits from 1 to 3600.
#
# <cfg> defaults to the file the most recent load_config call recorded.
# Absent, blank, or no cfg file at all: prints the default 110 and writes
# nothing on stderr. Leading zeros are dropped ('090' -> 90).
#
# Unlike the other [testing] resolvers this one never refuses: a value that
# is not a whole number from 1 to 3600 prints one warning line on stderr
# naming the value, the file and the accepted range, and the default 110 on
# stdout. A wait bound is a pacing choice, not an invariant, so a typo
# costs a call its configured length and nothing else. Always returns 0.
# ---------------------------------------------------------------------------
config_testing_detached_wait_seconds() {
    local cfg="${1:-${_CONFIG_LOADER_CFG_PATH}}"
    local value digits
    value="$(_config_loader_testing_value "$cfg" detached_wait_seconds)"

    if [[ -z "$value" ]]; then
        printf '%s\n' "110"
        return 0
    fi

    digits=""
    if [[ "$value" =~ ^[0-9]+$ ]]; then
        # Drop leading zeros without arithmetic, which would read them as
        # octal; more than four digits left is past 3600 without comparing.
        digits="${value#"${value%%[!0]*}"}"
        if [[ -z "$digits" || ${#digits} -gt 4 ]] || (( digits > 3600 )); then
            digits=""
        fi
    fi

    if [[ -z "$digits" ]]; then
        echo "config_loader: config_testing_detached_wait_seconds: WARNING: [testing] detached_wait_seconds='${value}' in ${cfg} is not a whole number from 1 to 3600; using the default 110." >&2
        printf '%s\n' "110"
        return 0
    fi

    printf '%s\n' "$digits"
    return 0
}

# ---------------------------------------------------------------------------
# config_testing_live_temp_check [cfg]
#
# Resolve [testing] live_temp_check — what run-unit-tests.sh does with an
# entry the suite added to the live temp root that no wake, dashboard or
# cron makes — and print 'warn', 'fail' or 'off' on stdout.
#
#   warn  record one quality finding per entry; the exit code stays pytest's
#   fail  record the findings and make the run exit 1
#   off   take no listing at all
#
# <cfg> defaults to the file the most recent load_config call recorded.
# Absent, blank, or no cfg file at all: prints the default 'warn' and
# writes nothing on stderr. The value is matched case-insensitively, so
# 'Fail' reads as fail.
#
# Like config_testing_detached_wait_seconds this resolver never refuses: any
# other value prints one warning line on stderr naming the value, the file
# and the accepted values, and 'warn' on stdout. The check reports and
# never repairs, so a typo costs the run its stricter or quieter setting
# and nothing else. Always returns 0.
# ---------------------------------------------------------------------------
config_testing_live_temp_check() {
    local cfg="${1:-${_CONFIG_LOADER_CFG_PATH}}"
    local value
    value="$(_config_loader_testing_value "$cfg" live_temp_check)"

    case "${value,,}" in
        "")
            printf '%s\n' "warn"
            ;;
        warn|fail|off)
            printf '%s\n' "${value,,}"
            ;;
        *)
            echo "config_loader: config_testing_live_temp_check: WARNING: [testing] live_temp_check='${value}' in ${cfg} is not an accepted value (accepted: warn|fail|off); using warn." >&2
            printf '%s\n' "warn"
            ;;
    esac
    return 0
}

# ---------------------------------------------------------------------------
# config_cleanup_tunables [cfg]
#
# Resolve the [cleanup] keys cleanup.sh and cleanup_logs.sh run on and
# export each one:
#
#   [cleanup] retention_days     -> PGAI_CLEANUP_RETENTION_DAYS     (default 30)
#   [cleanup] trivial_log_bytes  -> PGAI_CLEANUP_TRIVIAL_LOG_BYTES  (default 1700)
#   [cleanup] trivial_log_hours  -> PGAI_CLEANUP_TRIVIAL_LOG_HOURS  (default 6)
#   [cleanup] task_retention_days -> PGAI_CLEANUP_TASK_RETENTION_DAYS (default 7)
#   [cleanup] scratch_max_days   -> PGAI_CLEANUP_SCRATCH_MAX_DAYS   (default 7;
#                                   0 keeps agent scratch in the temp purge)
#   [cleanup] cron_log_max_bytes -> PGAI_CLEANUP_CRON_LOG_MAX_BYTES (default
#                                   52428800; 0 turns cron-log rotation off)
#   [cleanup] cron_log_keep      -> PGAI_CLEANUP_CRON_LOG_KEEP      (default 4)
#   [cleanup] batch_log_keep     -> PGAI_CLEANUP_BATCH_LOG_KEEP     (default
#                                   20000; 0 turns the batch-log cap off)
#
# The last three are read by cleanup_logs.sh, which passes them to
# pgai_agent_kanban.cleanup.log_rotate; that module validates them.
#
# Precedence, highest first: a non-empty value already in the environment,
# the [cleanup] key, the default. A blank cfg value reads as absent, and a
# <cfg> that names no regular file resolves every key to its default.
# Values are passed through as written, not validated.
#
# retention_days has one more tier, between [cleanup] and the default: the
# deprecated [paths] cleanup_retention_days, the spelling an older
# kanban.cfg carries. Whenever that key is present and the environment has
# not already decided the value, one WARNING on stderr names it and the
# edit that retires it: its value is used when [cleanup] retention_days is
# absent or blank, and ignored otherwise. Because the resolved value is
# exported, a child process that resolves again inherits it as an
# environment override and does not repeat the warning.
#
# <cfg> defaults to the file the most recent load_config call recorded.
# Narration only, never a refusal: always returns 0.
# ---------------------------------------------------------------------------
config_cleanup_tunables() {
    local cfg="${1:-${_CONFIG_LOADER_CFG_PATH}}"
    local have_cfg=false
    [[ -n "$cfg" && -f "$cfg" ]] && have_cfg=true

    local cleanup_value legacy_value
    if [[ -z "${PGAI_CLEANUP_RETENTION_DAYS:-}" ]]; then
        cleanup_value=""
        legacy_value=""
        if [[ "$have_cfg" == "true" ]]; then
            cleanup_value="$(read_ini "$cfg" cleanup retention_days "" || true)"
            legacy_value="$(read_ini "$cfg" paths cleanup_retention_days "" || true)"
        fi
        if [[ -n "$cleanup_value" ]]; then
            PGAI_CLEANUP_RETENTION_DAYS="$cleanup_value"
            if [[ -n "$legacy_value" ]]; then
                echo "config_loader: config_cleanup_tunables: WARNING: [paths] cleanup_retention_days = ${legacy_value} in ${cfg} is deprecated and ignored; [cleanup] retention_days = ${cleanup_value} is used. Delete the [paths] cleanup_retention_days line." >&2
            fi
        elif [[ -n "$legacy_value" ]]; then
            PGAI_CLEANUP_RETENTION_DAYS="$legacy_value"
            echo "config_loader: config_cleanup_tunables: WARNING: [paths] cleanup_retention_days = ${legacy_value} in ${cfg} is deprecated; using it because [cleanup] retention_days is absent. Set [cleanup] retention_days = ${legacy_value} and delete the [paths] cleanup_retention_days line." >&2
        else
            PGAI_CLEANUP_RETENTION_DAYS="30"
        fi
    fi
    export PGAI_CLEANUP_RETENTION_DAYS

    if [[ -z "${PGAI_CLEANUP_TRIVIAL_LOG_BYTES:-}" ]]; then
        PGAI_CLEANUP_TRIVIAL_LOG_BYTES=""
        [[ "$have_cfg" == "true" ]] \
            && PGAI_CLEANUP_TRIVIAL_LOG_BYTES="$(read_ini "$cfg" cleanup trivial_log_bytes "" || true)"
        PGAI_CLEANUP_TRIVIAL_LOG_BYTES="${PGAI_CLEANUP_TRIVIAL_LOG_BYTES:-1700}"
    fi
    export PGAI_CLEANUP_TRIVIAL_LOG_BYTES

    if [[ -z "${PGAI_CLEANUP_TRIVIAL_LOG_HOURS:-}" ]]; then
        PGAI_CLEANUP_TRIVIAL_LOG_HOURS=""
        [[ "$have_cfg" == "true" ]] \
            && PGAI_CLEANUP_TRIVIAL_LOG_HOURS="$(read_ini "$cfg" cleanup trivial_log_hours "" || true)"
        PGAI_CLEANUP_TRIVIAL_LOG_HOURS="${PGAI_CLEANUP_TRIVIAL_LOG_HOURS:-6}"
    fi
    export PGAI_CLEANUP_TRIVIAL_LOG_HOURS

    if [[ -z "${PGAI_CLEANUP_TASK_RETENTION_DAYS:-}" ]]; then
        PGAI_CLEANUP_TASK_RETENTION_DAYS=""
        [[ "$have_cfg" == "true" ]] \
            && PGAI_CLEANUP_TASK_RETENTION_DAYS="$(read_ini "$cfg" cleanup task_retention_days "" || true)"
        PGAI_CLEANUP_TASK_RETENTION_DAYS="${PGAI_CLEANUP_TASK_RETENTION_DAYS:-7}"
    fi
    export PGAI_CLEANUP_TASK_RETENTION_DAYS

    if [[ -z "${PGAI_CLEANUP_SCRATCH_MAX_DAYS:-}" ]]; then
        PGAI_CLEANUP_SCRATCH_MAX_DAYS=""
        [[ "$have_cfg" == "true" ]] \
            && PGAI_CLEANUP_SCRATCH_MAX_DAYS="$(read_ini "$cfg" cleanup scratch_max_days "" || true)"
        PGAI_CLEANUP_SCRATCH_MAX_DAYS="${PGAI_CLEANUP_SCRATCH_MAX_DAYS:-7}"
    fi
    export PGAI_CLEANUP_SCRATCH_MAX_DAYS

    if [[ -z "${PGAI_CLEANUP_CRON_LOG_MAX_BYTES:-}" ]]; then
        PGAI_CLEANUP_CRON_LOG_MAX_BYTES=""
        [[ "$have_cfg" == "true" ]] \
            && PGAI_CLEANUP_CRON_LOG_MAX_BYTES="$(read_ini "$cfg" cleanup cron_log_max_bytes "" || true)"
        PGAI_CLEANUP_CRON_LOG_MAX_BYTES="${PGAI_CLEANUP_CRON_LOG_MAX_BYTES:-52428800}"
    fi
    export PGAI_CLEANUP_CRON_LOG_MAX_BYTES

    if [[ -z "${PGAI_CLEANUP_CRON_LOG_KEEP:-}" ]]; then
        PGAI_CLEANUP_CRON_LOG_KEEP=""
        [[ "$have_cfg" == "true" ]] \
            && PGAI_CLEANUP_CRON_LOG_KEEP="$(read_ini "$cfg" cleanup cron_log_keep "" || true)"
        PGAI_CLEANUP_CRON_LOG_KEEP="${PGAI_CLEANUP_CRON_LOG_KEEP:-4}"
    fi
    export PGAI_CLEANUP_CRON_LOG_KEEP

    if [[ -z "${PGAI_CLEANUP_BATCH_LOG_KEEP:-}" ]]; then
        PGAI_CLEANUP_BATCH_LOG_KEEP=""
        [[ "$have_cfg" == "true" ]] \
            && PGAI_CLEANUP_BATCH_LOG_KEEP="$(read_ini "$cfg" cleanup batch_log_keep "" || true)"
        PGAI_CLEANUP_BATCH_LOG_KEEP="${PGAI_CLEANUP_BATCH_LOG_KEEP:-20000}"
    fi
    export PGAI_CLEANUP_BATCH_LOG_KEEP

    return 0
}
