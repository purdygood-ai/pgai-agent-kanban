#!/usr/bin/env bash
# team/scripts/lib/wake_blocked_ledger.sh
#
# Thin bash adapter over pgai_agent_kanban.metrics.blocked_ledger (the
# per-project block ledger) for the wake path's HALT-skip sites: the
# fleet-scoped flag at the kanban root (wake_entry.sh's early exit and
# wake_common_run's own check, whichever sees it first) and the
# per-project flag under projects/<name>/ (wake_common.sh).
#
# This is the one place every project and fleet HALT is recorded, whatever
# wrote it (an operator, a CM release trigger, OVERWATCH, the zero-progress
# cap, the substrate): the wake observes the HALT file itself rather than
# each writer stamping its own.
#
# Neither call site tracks "was this already blocked last cycle" itself.
# Each wake cycle simply attempts the boundary event that matches what it
# currently observes -- HALT present -> attempt "start", HALT absent ->
# attempt "end" -- and the ledger file itself answers whether that attempt
# has anything to do. Before any Python start, the ledger is read in bash
# for the versions under which the source is still open: a start that
# would find its interval already open, and an end with nothing open, make
# no Python call at all (the end decides before the Active RC is read, so
# it does not open release-state.md either), so a firing under a HALT that is already recorded
# costs no more than a HALT-free one. The ledger module's own duplicate-open
# / orphaned-close refusals still decide every write that is attempted.
#
# "Silent" is literal: the ledger CLI marks that designed no-op with its own
# distinct machine error key (blocked-ledger.no-op, in its dual-channel
# stderr block) that is never written to the wake log nor recorded in any
# refusal ledger. A genuine refusal is recorded in the refusal ledger of
# the project being stamped (passed as --project), never the ambient one.
# A write that genuinely failed for any other reason -- an unwritable
# metrics directory, a malformed ledger, anything else the CLI raises --
# carries a different key (or none, if the failure happened before the CLI
# could even emit the contract) and still logs, so a real fault keeps
# speaking.
#
# What each interval records
# --------------------------
#   version      the project's Active RC; "no-rc" (the ledger's
#                NO_RC_VERSION) when the Active RC is "none" or unreadable,
#                so a HALT seen between releases is recorded too. "no-rc" is
#                never a vX.Y.Z version, so no per-RC blocked-minutes total
#                ever counts it.
#   cause        on the block-start: "operator" or "chain", from the
#                sentinel-writes log through the HALT cause helper
#                ("pp_run_ops pgai_agent_kanban.lib.sentinel_provenance
#                cause <HALT>"). A project HALT with no
#                operator record (halt, halt_after promote, ...) reads
#                "chain"; the fleet-scoped HALT is always "operator". Omitted
#                (reads "chain") when the helper cannot answer.
#   reason_code  on the block-start: the HALT file's own "error:" key when
#                it has one (CM's HALT file carries it as "# error:   KEY";
#                a leading "#" and any spacing are accepted); else
#                "overwatch_repair" for a HALT an OVERWATCH repair wrote
#                (its "# halt-writer: overwatch-repair" line); otherwise the
#                fixed label for the source: "halt_project" or
#                "halt_global". On the block-end: "halt_cleared".
#   class        the block-end is class "any": a HALT this boundary sees go
#                away was removed by something other than unhalt.sh (an
#                OVERWATCH resolution, CM clearing its own), because
#                unhalt.sh closes its own "halt:project" block first, class
#                human, and the wake's later end attempt is then a no-op.
#
# An operator HALT stays recorded (cause operator) because it drives the
# per-RC blocked minutes; the reliability streaks exclude it by its cause,
# and an OVERWATCH repair HALT by its "overwatch_repair" reason_code.
#
# One HALT, one interval, across an RC change
# -------------------------------------------
# A start is attempted under the version the wake sees on that cycle, so a
# HALT that spans an RC opening opens one interval under "no-rc" and a
# second under the new RC from the first cycle the RC is seen: the RC's
# blocked minutes keep counting the HALT. A HALT that outlives its RC (an
# RC unwound while halted) opens nothing under "no-rc": the source is
# already open under the RC version, and that interval keeps running. An
# "end" closes every open block of the source, whatever version each was
# opened under (the current version's first), in one ledger call; with
# nothing open in the ledger file the call is skipped, so an ordinary
# HALT-free wake cycle costs no Python start at all.
#
# Public entry points
# --------------------
#   pgai_stamp_halt_boundary <project_name> <source_label> <start|end> [<cause> [<reason_code>]]
#       Stamps *source_label* ("halt:project" or "halt:global") for
#       *project_name* as described above. *cause* and *reason_code*, when
#       given, are used for a start instead of being read from the HALT
#       file (the fleet entry point reads the root HALT once and passes
#       both down). Best-effort throughout: every failure is swallowed --
#       CENSUS CLASS CONVERT (docs/blocking-site-census.md) -- because this
#       call rides beside a HALT skip/log it must never change the outcome
#       of. An already-open start or an end with no open start (the
#       boundary already in the state this call asked for) is swallowed
#       silently, with no wake-log line, per the ledger CLI's
#       blocked-ledger.no-op error key above; a genuine failure -- an
#       unwritable metrics directory, a malformed existing ledger, anything
#       else -- is swallowed but still logged. Always returns 0.
#
#   pgai_stamp_fleet_halt_boundary <source_label> <start|end>
#       Same as above, but calls pgai_stamp_halt_boundary for every project
#       in projects_cfg_list -- the fleet-scoped HALT blocks every project
#       at once, so every one of them opens/closes its own interval on the
#       same wake cycle. For a start, the root HALT's cause and reason_code
#       are read once, only when some project still needs its interval
#       opened, and passed to every project.
#
# Dependencies (must already be sourced/defined by the caller before this
# file's functions are called): log() (wake_bootstrap.sh); pp_run_ops
# (pp_run_ops.sh, sourced by wake_bootstrap.sh -- the shared cwd-independent
# module-CLI invoker the whole tree routes every pgai_agent_kanban package
# call through, per team/tests/unit/test_pp_run_ops_sweep.py's sweep
# invariant); projects_cfg_list (projects.sh); pp_project_root
# (project_paths.sh); path_dirname_into and clock_format_into
# (path_builtins.sh, which project_paths.sh sources); _disc_get_release_field (discovery_guards.sh, sourced
# transitively via discovery.sh). All are already sourced by
# wake_bootstrap.sh, which wake_common.sh sources before this file. python3
# must be on PATH.

# The ledger's version for a block seen while the Active RC is "none"
# (pgai_agent_kanban.metrics.blocked_ledger NO_RC_VERSION).
_PGAI_LEDGER_NO_RC_VERSION="no-rc"

# ---------------------------------------------------------------------------
# _pgai_halt_file_for_source <project_root> <source_label>
#   The HALT file a source observes: <kanban_root>/HALT for "halt:global",
#   <project_root>/HALT otherwise. <project_root> is
#   <kanban_root>/projects/<name>, as pp_project_root returns it.
# ---------------------------------------------------------------------------
_pgai_halt_file_for_source() {
  local project_root="$1" source_label="$2"
  if [[ "$source_label" == "halt:global" ]]; then
    local kanban_root
    path_dirname_into kanban_root "$project_root"
    path_dirname_into kanban_root "$kanban_root"
    printf '%s/HALT\n' "$kanban_root"
  else
    printf '%s/HALT\n' "$project_root"
  fi
}

# ---------------------------------------------------------------------------
# _pgai_halt_cause <halt_file>
#   "operator" or "chain" from the HALT cause helper; empty when the helper
#   could not answer (the caller then omits --cause, which reads "chain").
#   The kanban root is derived from the HALT file's own directory by the
#   helper.
# ---------------------------------------------------------------------------
_pgai_halt_cause() {
  local halt_file="$1" cause
  cause="$(pp_run_ops pgai_agent_kanban.lib.sentinel_provenance cause "$halt_file" 2>/dev/null)" || cause=""
  case "$cause" in
    operator|chain) printf '%s\n' "$cause" ;;
    *) printf '\n' ;;
  esac
}

# The reason_code a block-start records for a HALT an OVERWATCH repair
# wrote (pgai_agent_kanban.metrics.reliability REASON_OVERWATCH_REPAIR,
# which leaves it out of the streaks).
_PGAI_LEDGER_REPAIR_REASON="overwatch_repair"

# ---------------------------------------------------------------------------
# _pgai_halt_reason_code <halt_file> <source_label>
#   The HALT file's first "error:" key (leading "#" and spacing tolerated);
#   else "overwatch_repair" when its "halt-writer:" line names
#   overwatch-repair (overwatch_write_repair_halt; case and spacing
#   tolerated); else the source's fixed label ("halt:project" ->
#   "halt_project").
# ---------------------------------------------------------------------------
_pgai_halt_reason_code() {
  local halt_file="$1" source_label="$2" key=""
  if [[ -r "$halt_file" ]]; then
    key="$(sed -n -E 's/^[#[:space:]]*error:[[:space:]]*([^[:space:]]+).*/\1/p' "$halt_file" 2>/dev/null | head -n1)"
    if [[ -z "$key" ]] && grep -qiE '^[#[:space:]]*halt-writer[[:space:]]*:[[:space:]]*overwatch-repair[[:space:]]*$' \
        "$halt_file" 2>/dev/null; then
      key="$_PGAI_LEDGER_REPAIR_REASON"
    fi
  fi
  if [[ -n "$key" ]]; then
    printf '%s\n' "$key"
  else
    printf '%s\n' "${source_label//:/_}"
  fi
}

# ---------------------------------------------------------------------------
# _pgai_ledger_open_versions <ledger_path> <source_label>
#   One line per version under which *source_label* is still open: its last
#   block-start or block-end line for that version is a block-start
#   (block-escalate lines carry no boundary). Prints nothing for an absent
#   ledger or a source with nothing open. A cheap bash pre-check only --
#   the same per-version pairing the ledger module replays, read liberally
#   (any spacing around ":"), so it decides which Python calls are worth
#   making; the ledger module still decides every write.
# ---------------------------------------------------------------------------
_pgai_ledger_open_versions() {
  local ledger_path="$1" source_label="$2"
  [[ -f "$ledger_path" ]] || return 0
  grep -qF -- "\"${source_label}\"" "$ledger_path" 2>/dev/null || return 0
  awk -v want="$source_label" '
    function field(name,    text) {
      if (!match($0, "\"" name "\"[ \t]*:[ \t]*\"[^\"]*\"")) return ""
      text = substr($0, RSTART, RLENGTH)
      sub(/^"[^"]*"[ \t]*:[ \t]*"/, "", text)
      sub(/"$/, "", text)
      return text
    }
    field("source") == want {
      kind = field("kind"); version = field("version")
      if (kind == "block-start") { if (!(version in is_open)) order[++n] = version; is_open[version] = 1 }
      else if (kind == "block-end") delete is_open[version]
    }
    END { for (i = 1; i <= n; i++) if (order[i] in is_open && !(order[i] in seen)) { seen[order[i]] = 1; print order[i] } }
  ' "$ledger_path" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _pgai_halt_start_needed <open_versions> <version>
#   True when a start under *version* would open a new interval, given the
#   versions the source is already open under: false when it is open under
#   *version* itself, or open under any version and *version* is "no-rc"
#   (a HALT that outlives its RC stays one interval).
# ---------------------------------------------------------------------------
_pgai_halt_start_needed() {
  local open_versions="$1" version="$2"
  [[ -z "$open_versions" ]] && return 0
  [[ "$version" == "$_PGAI_LEDGER_NO_RC_VERSION" ]] && return 1
  ! grep -qxF -- "$version" <<< "$open_versions"
}

# ---------------------------------------------------------------------------
# _pgai_ledger_locate <project_name>
#   Sets _PGAI_TARGET_ROOT (the project root) and _PGAI_TARGET_LEDGER (its
#   ledger path) -- callers declare both local first; returns 1 when the
#   project root cannot be resolved. Reads no file.
# ---------------------------------------------------------------------------
_pgai_ledger_locate() {
  local project_root
  project_root="$(pp_project_root "$1" 2>/dev/null)" || return 1
  [[ -n "$project_root" ]] || return 1
  _PGAI_TARGET_ROOT="$project_root"
  _PGAI_TARGET_LEDGER="${project_root}/metrics/blocked-intervals.jsonl"
}

# ---------------------------------------------------------------------------
# _pgai_ledger_read_version <project_name>
#   Sets _PGAI_TARGET_VERSION to the project's Active RC (release-state.md),
#   or "no-rc" when it is "none" or unreadable -- callers declare it local
#   first. Always returns 0.
# ---------------------------------------------------------------------------
_pgai_ledger_read_version() {
  local active_rc
  active_rc="$(_disc_get_release_field "$1" "Active RC" 2>/dev/null || true)"
  active_rc="${active_rc//[[:space:]]/}"
  if [[ -z "$active_rc" || "${active_rc,,}" == "none" ]]; then
    _PGAI_TARGET_VERSION="$_PGAI_LEDGER_NO_RC_VERSION"
  else
    _PGAI_TARGET_VERSION="$active_rc"
  fi
}

# ---------------------------------------------------------------------------
# _pgai_ledger_target <project_name>
#   _pgai_ledger_locate then _pgai_ledger_read_version: sets
#   _PGAI_TARGET_ROOT, _PGAI_TARGET_LEDGER and _PGAI_TARGET_VERSION --
#   callers declare the three local first; returns 1 when the project root
#   cannot be resolved.
# ---------------------------------------------------------------------------
_pgai_ledger_target() {
  _pgai_ledger_locate "$1" || return 1
  _pgai_ledger_read_version "$1"
}

# ---------------------------------------------------------------------------
# _pgai_ledger_stamp <project_name> <kind> <ledger_path> <version> <source_label> <timestamp> [ledger CLI options...]
#   One ledger CLI call; silent on success and on blocked-ledger.no-op,
#   one wake-log line on any other failure.
# ---------------------------------------------------------------------------
_pgai_ledger_stamp() {
  local project_name="$1" kind="$2" ledger_path="$3" version="$4" source_label="$5" timestamp="$6"
  shift 6
  local _stamp_stderr _stamp_error_key

  # Capture stderr only (stdout discarded) so a genuine failure's
  # dual-channel error block can be inspected for its machine error key.
  # The assignment's own exit status is pp_run_ops's exit status (bash:
  # "var=$(cmd)" with nothing else on the line takes cmd's status), so the
  # success path returns before ever looking at stderr.
  # --project names the project being stamped, so a genuine refusal is
  # recorded in its own refusal ledger rather than the ambient project's.
  _stamp_stderr="$(pp_run_ops pgai_agent_kanban.metrics.blocked_ledger \
        "$kind" "$ledger_path" "$version" "$source_label" "$timestamp" \
        "$@" --project "$project_name" 2>&1 >/dev/null)" && return 0

  # The write did not apply. The ledger CLI's dual-channel stderr block
  # names blocked-ledger.no-op when the boundary was already in the state
  # this call asked for -- the designed steady state on every ordinary
  # wake cycle -- and that case stays silent. Any other key, or no key at
  # all (the failure happened before the CLI could emit the contract),
  # is a genuine fault and still logs.
  _stamp_error_key="$(printf '%s\n' "$_stamp_stderr" | sed -n 's/^error:[[:space:]]*//p' | head -n1)"
  if [[ "$_stamp_error_key" != "blocked-ledger.no-op" ]]; then
    log "project ${project_name}: blocked-ledger ${kind} stamp for source ${source_label} did not apply (best-effort, ignored)"
  fi
  return 0
}

# ---------------------------------------------------------------------------
# pgai_stamp_halt_boundary <project_name> <source_label> <kind> [<cause> [<reason_code>]]
# ---------------------------------------------------------------------------
pgai_stamp_halt_boundary() {
  local project_name="$1" source_label="$2" kind="$3"
  local cause="${4-}" reason_code="${5-}"
  local _PGAI_TARGET_ROOT="" _PGAI_TARGET_LEDGER="" _PGAI_TARGET_VERSION=""
  local open_versions timestamp halt_file

  _pgai_ledger_locate "$project_name" || return 0
  open_versions="$(_pgai_ledger_open_versions "$_PGAI_TARGET_LEDGER" "$source_label")"

  # end: nothing open for the source in the ledger file, nothing to close --
  # decided from the ledger alone, before release-state.md is read.
  [[ "$kind" == "start" || -n "$open_versions" ]] || return 0
  _pgai_ledger_read_version "$project_name"

  if [[ "$kind" == "start" ]]; then
    # Already recorded: no Python start, no cause lookup.
    _pgai_halt_start_needed "$open_versions" "$_PGAI_TARGET_VERSION" || return 0
    halt_file="$(_pgai_halt_file_for_source "$_PGAI_TARGET_ROOT" "$source_label")"
    [[ -n "$cause" ]] || cause="$(_pgai_halt_cause "$halt_file")"
    [[ -n "$reason_code" ]] || reason_code="$(_pgai_halt_reason_code "$halt_file" "$source_label")"
    local -a _opts=(--reason-code "$reason_code" --keep-rc-interval)
    [[ -n "$cause" ]] && _opts+=(--cause "$cause")
    TZ=UTC0 clock_format_into timestamp '%Y-%m-%dT%H:%M:%S+00:00'
    _pgai_ledger_stamp "$project_name" start "$_PGAI_TARGET_LEDGER" "$_PGAI_TARGET_VERSION" "$source_label" \
      "$timestamp" "${_opts[@]}"
    return 0
  fi

  # end: some version is still open for the source.
  TZ=UTC0 clock_format_into timestamp '%Y-%m-%dT%H:%M:%S+00:00'
  _pgai_ledger_stamp "$project_name" end "$_PGAI_TARGET_LEDGER" "$_PGAI_TARGET_VERSION" "$source_label" \
    "$timestamp" --every-version --class any --reason-code halt_cleared
  return 0
}

# ---------------------------------------------------------------------------
# pgai_stamp_fleet_halt_boundary <source_label> <kind>
# ---------------------------------------------------------------------------
pgai_stamp_fleet_halt_boundary() {
  local source_label="$1" kind="$2" _fleet_project
  local _fleet_cause="" _fleet_reason="" _fleet_read=0 _fleet_halt
  local _PGAI_TARGET_ROOT="" _PGAI_TARGET_LEDGER="" _PGAI_TARGET_VERSION=""
  while IFS= read -r _fleet_project; do
    [[ -z "$_fleet_project" ]] && continue
    if [[ "$kind" == "start" && "$_fleet_read" == 0 ]] && _pgai_ledger_target "$_fleet_project" \
        && _pgai_halt_start_needed "$(_pgai_ledger_open_versions "$_PGAI_TARGET_LEDGER" "$source_label")" \
          "$_PGAI_TARGET_VERSION"; then
      # The root HALT is the same file for every project: read its cause
      # and reason_code once, and only when some project still needs its
      # interval opened -- a firing under an already-recorded HALT
      # starts no Python at all.
      _fleet_read=1
      _fleet_halt="$(_pgai_halt_file_for_source "$_PGAI_TARGET_ROOT" "$source_label")"
      _fleet_cause="$(_pgai_halt_cause "$_fleet_halt")"
      _fleet_reason="$(_pgai_halt_reason_code "$_fleet_halt" "$source_label")"
    fi
    pgai_stamp_halt_boundary "$_fleet_project" "$source_label" "$kind" "$_fleet_cause" "$_fleet_reason"
  done < <(projects_cfg_list 2>/dev/null)
  return 0
}
