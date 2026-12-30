#!/usr/bin/env bash
# install-pseudocron.sh
# Install or update the pseudocron schedule files in the kanban root.
#
# What this script does:
#   1. Accepts a wake tier: small, medium, or large.
#      - small:  every-5-minutes schedule, low-resource hosts (default)
#      - medium: every-2-minutes with sub-minute stagger collapsed to minute granularity
#      - large:  every-minute schedule, 8+ core hosts
#   2. Loads the corresponding template from team/templates/install/pseudocron-{tier}.cfg.example.
#   3. Copies the template to pseudocron.cfg in the kanban root (idempotent: skip if identical).
#      Over an existing pseudocron.cfg with an explicit --wake-tier, the template is
#      merged in instead (see NOTE on a tier change).
#      Templates use ROOT-RELATIVE commands; no placeholder substitution is needed.
#      pseudocron.py sets cwd=kanban_root at runtime so relative paths resolve correctly.
#   4. Writes pseudocron.env to the kanban root from the example, if absent.
#
# NOTE on default tier:
#   When --wake-tier is not supplied, the tier defaults to "small".  This is
#   the most conservative choice and avoids resource contention on unknown
#   hardware.  Operators who know their hardware should pass --wake-tier explicitly.
#
# NOTE on idempotency:
#   Running this script twice with the same --wake-tier produces the same files as
#   running it once.  When the resolved content is identical to what is on disk,
#   the write is skipped silently.
#
# NOTE on a tier change:
#   With an explicit --wake-tier over an existing, different pseudocron.cfg, the
#   file is backed up to $HOME/.pseudocron.cfg.before-install-<timestamp>.bak and
#   rewritten from the tier template by pgai_agent_kanban.lib.pseudocron_merge:
#   the wake lines become the new tier's, an opt-in line the operator enabled
#   stays enabled in its place, and the operator's own jobs and comments are
#   kept after the template under one "Operator lines kept" comment.  Kanban
#   jobs of the old tier are dropped, and each dropped line is listed with the
#   backup path.
#
# NOTE on backups:
#   Every path that writes a pseudocron.cfg backup (the tier-change merge and
#   the prompted overwrite) then keeps only the newest [install]
#   pseudocron_backups_keep (kanban.cfg; default 10) files named exactly
#   $HOME/.pseudocron.cfg.before-install-YYYYMMDD-HHMMSS.bak and deletes the
#   older ones, printing one line with the counts; copies renamed by hand are
#   never touched. The count is read before anything is written: a value that
#   is not a whole number of 1 or more is refused dual-channel
#   (install_pseudocron.invalid_pseudocron_backups_keep), pseudocron.cfg is
#   left unchanged, no backup is written or deleted, and the script exits 1.
#   A write skipped because the content is identical, and --keep-existing,
#   write and delete no backup.
#
# NOTE on pseudocron.env:
#   pseudocron.env is written only if it does not already exist.  An existing
#   pseudocron.env is NEVER overwritten — it may contain operator customizations.
#   To reset it, delete the existing file and re-run this script.
#
# Requirements:
#   - team/scripts/lib/safe_overwrite.sh must be present.
#   - team/templates/install/pseudocron-small.cfg.example, pseudocron-medium.cfg.example,
#     and pseudocron-large.cfg.example must exist in the dev tree.
#   - team/scripts/pseudocron.env.example must exist in the dev tree.
#
# NOTE on --keep-existing:
#   An existing pseudocron.cfg is left byte-identical, whatever its content —
#   it may be hand-tuned.  It is written only when absent.  When it differs
#   from the selected tier's template, one line says so and names the command
#   that replaces it.  upgrade.sh's pseudocron hook passes this flag.
#
# Usage:
#   team/scripts/install-pseudocron.sh [--wake-tier small|medium|large] [--keep-existing] [--dry-run] [--yes] [--help]
#
# Options:
#   --wake-tier small|medium|large
#                          Select the pseudocron schedule tier.  Determines which
#                          template is written as pseudocron.cfg.  Default: small.
#                          Also accepted as --wake-tier=small|medium|large.
#   --keep-existing        Never overwrite an existing pseudocron.cfg; write it
#                          only when absent (see NOTE on --keep-existing).
#   --dry-run              Show the actions that would be taken without writing any files.
#   --yes                  Skip the "Install pseudocron files?" confirmation prompt.
#                          Required for non-interactive (no-TTY) runs; without it a
#                          no-TTY invocation exits with code 2.
#   --non-interactive      Alias of --yes.
#   --help                 Print this usage and exit 0.

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Locate this script's directory so we can find lib/ and templates/install/ relative
# to the dev tree, regardless of where the operator invokes it from.
# ---------------------------------------------------------------------------
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_SAFE_OVERWRITE_LIB="${_SCRIPT_DIR}/lib/safe_overwrite.sh"
_ARGPARSE_LIB="${_SCRIPT_DIR}/lib/argparse.sh"
_TEMPLATES_DIR="$(cd "${_SCRIPT_DIR}/../templates/install" 2>/dev/null && pwd)" || _TEMPLATES_DIR="${_SCRIPT_DIR}/../templates/install"
_ENV_EXAMPLE="${_SCRIPT_DIR}/pseudocron.env.example"

# ---------------------------------------------------------------------------
# Source the argparse library early — needed before flag processing.
# ---------------------------------------------------------------------------
if [[ ! -f "$_ARGPARSE_LIB" ]]; then
  echo "[install-pseudocron] ERROR: argparse.sh not found: $_ARGPARSE_LIB" >&2
  exit 1
fi
# shellcheck source=team/scripts/lib/argparse.sh
source "$_ARGPARSE_LIB"
unset _ARGPARSE_LIB
# shellcheck source=lib/script_common.sh
source "${_SCRIPT_DIR}/lib/script_common.sh"

# ---------------------------------------------------------------------------
# Colour table (only when stdout is a terminal) and status-line logger
# (info/ok/warn/err/die, lib/script_common.sh)
# ---------------------------------------------------------------------------
script_log_init install-pseudocron --labelled

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
DRY_RUN=false
# WAKE_TIER_ARG: non-empty when the operator supplied --wake-tier=X on the CLI.
# Empty means use the default ("small").
WAKE_TIER_ARG=""
# YES_FLAG: set to true when --yes (or its alias --non-interactive) is supplied.
YES_FLAG=false
# KEEP_EXISTING: set to true when --keep-existing is supplied; an existing
# pseudocron.cfg is then never overwritten.
KEEP_EXISTING=false

# Usage text as data (per lib/script_common.sh's documented convention).
# This script's usage intentionally prints to stderr on every path (--help's
# exit 0 included), so the destination is pinned here rather than delegated
# to print_usage_and_exit (which routes exit 0 to stdout).
_USAGE_TEXT="$(cat <<USAGE
Usage: $(basename "$0") [--wake-tier small|medium|large] [--keep-existing] [--dry-run] [--yes] [--help]

Install or update pseudocron.cfg and pseudocron.env in the kanban root.

Tiers:
  small   Every 5 minutes per agent, integer-minute offsets.
          1 core / <=8 GB RAM, shared or low-resource hosts. (DEFAULT)
  medium  Every 2 minutes, with sub-minute sleep stagger collapsed to minute
          granularity (pseudocron has no sub-minute scheduling).
          2-4 cores / 8-16 GB RAM.
  large   Every minute, all agents fire each minute.
          8+ cores / 16+ GB RAM.

Options:
  --wake-tier small|medium|large
                         Select the pseudocron schedule tier.  Determines which
                         template file is written as pseudocron.cfg in the kanban root.
                         Default: small. Also accepted as --wake-tier=small|medium|large.
  --keep-existing        Leave an existing pseudocron.cfg byte-identical (it may be
                         hand-tuned); write it only when absent.  A differing file is
                         reported with the command that replaces it.
  --dry-run              Show the planned actions without writing any files.
  --yes                  Skip the "Install pseudocron files?" confirmation prompt
                         regardless of TTY presence.  Required for non-interactive
                         (no-TTY) runs; without it, a no-TTY invocation exits with
                         code 2 to prevent silent overwrites.
  --non-interactive      Alias of --yes.
  --help                 Print this usage and exit 0.

Files written to the kanban root:
  pseudocron.cfg   Pseudocron schedule copied from the chosen tier template.
                   Templates use ROOT-RELATIVE commands; no placeholder substitution is
                   needed. pseudocron.py sets cwd to the kanban root at runtime so
                   relative paths (e.g. "scripts/wake-batch.sh") resolve correctly.
                   Skipped silently if the file already exists with identical content.
                   With --wake-tier explicit and different content (and no
                   --keep-existing): backed up, then rewritten from the template
                   keeping the operator's lines -- an opt-in line they enabled stays
                   enabled, their own jobs and comments follow the template -- and
                   each old-tier line dropped is listed with the backup path.
                   Backups are \$HOME/.pseudocron.cfg.before-install-<timestamp>.bak;
                   only the newest [install] pseudocron_backups_keep (kanban.cfg,
                   default 10) are kept.
  pseudocron.env   Pre-filled environment variable file consumed by pseudocron.py.
                   Written from team/scripts/pseudocron.env.example only if absent.
                   Existing pseudocron.env is NEVER overwritten (operator customizations).

Idempotency:
  Running this script twice with the same --wake-tier produces the same files.
  Identical-content writes are silent no-ops.

Environment:
  PGAI_AGENT_KANBAN_ROOT_PATH    Kanban root — canonical name
                                  When unset, read from this install's shell-env
USAGE
)"

# ---------------------------------------------------------------------------
# Parse arguments via the shared argparse library.
# Value-taking flags: wake-tier.
# Boolean flags: dry-run, yes, non-interactive, help, h.
# ---------------------------------------------------------------------------
argparse_parse --value-flags "wake-tier" -- "$@"

# Emit a clear error when a value-taking flag is given without a value.
if argparse_missing "wake-tier"; then
  err "--wake-tier requires a value (small, medium, or large)."
  exit 1
fi

# Short flags (-h) arrive in ARGPARSE_POSITIONAL; handle them first.
for _pos in "${ARGPARSE_POSITIONAL[@]+"${ARGPARSE_POSITIONAL[@]}"}"; do
  case "$_pos" in
    -h) printf '%s\n' "$_USAGE_TEXT" >&2; exit 0 ;;
    *)
      err "Unknown argument: $_pos"
      printf '%s\n' "$_USAGE_TEXT" >&2
      exit 1
      ;;
  esac
done
unset _pos

# Reject unknown flags.
for _flag in "${!ARGPARSE_FLAGS[@]}"; do
  case "$_flag" in
    dry-run|wake-tier|yes|non-interactive|keep-existing|help) ;;
    *)
      err "Unknown argument: --${_flag}"
      printf '%s\n' "$_USAGE_TEXT" >&2
      exit 1
      ;;
  esac
done
unset _flag

# Handle --help.
if argparse_has "help"; then
  printf '%s\n' "$_USAGE_TEXT" >&2
  exit 0
fi

# Extract boolean flags.
if argparse_has "dry-run";                               then DRY_RUN=true; fi
if argparse_has "yes" || argparse_has "non-interactive"; then YES_FLAG=true; fi
if argparse_has "keep-existing";                         then KEEP_EXISTING=true; fi

# Extract canonical value flag.
if argparse_has "wake-tier"; then
  WAKE_TIER_ARG="${ARGPARSE_FLAGS[wake-tier]}"
fi

# Validate --wake-tier if supplied.
if [[ -n "$WAKE_TIER_ARG" ]]; then
  case "$WAKE_TIER_ARG" in
    small|medium|large) ;;
    *)
      die "Invalid wake tier '$WAKE_TIER_ARG'. Choose: small, medium, or large."
      ;;
  esac
fi

# Apply default tier when none was supplied.
SELECTED_TIER="${WAKE_TIER_ARG:-small}"

# ---------------------------------------------------------------------------
# Source the safe_overwrite library (provides _prompt_tty, safe_overwrite_file).
# ---------------------------------------------------------------------------
if [[ ! -f "$_SAFE_OVERWRITE_LIB" ]]; then
  die "safe_overwrite.sh not found: $_SAFE_OVERWRITE_LIB"
fi
# shellcheck source=team/scripts/lib/safe_overwrite.sh
source "$_SAFE_OVERWRITE_LIB"
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"
# shellcheck source=lib/atomic_write.sh
source "${_SCRIPT_DIR}/lib/atomic_write.sh"

# ---------------------------------------------------------------------------
# Resolve kanban root
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"

# Validate kanban root
if [[ ! -d "$KANBAN_ROOT" ]]; then
  die "Kanban root not found: $KANBAN_ROOT
  Set PGAI_AGENT_KANBAN_ROOT_PATH or install to the default location."
fi

# Resolve absolute path for kanban root (for placeholder substitution).
KANBAN_ROOT_ABS="$(readlink -f "$KANBAN_ROOT")"

info "Kanban root: $KANBAN_ROOT_ABS"

# ---------------------------------------------------------------------------
# Pre-flight: "Install pseudocron files?" yes/no
#
# Evaluation order (mirrors install-crontab.sh logic):
#   1. --yes supplied → consent already given; proceed regardless of TTY.
#   2. No TTY and no --yes → decline with exit code 2.
#   3. TTY present and no --yes → prompt the operator interactively.
# ---------------------------------------------------------------------------
_preflight_tty_ok=false
if { exec 3<>/dev/tty; } 2>/dev/null; then
    exec 3>&-
    _preflight_tty_ok=true
fi

if [[ "$YES_FLAG" == "true" ]]; then
    info "Confirmed via --yes: proceeding with pseudocron file installation."
elif [[ "$_preflight_tty_ok" == "false" ]]; then
    err "No TTY detected and --yes not supplied."
    err "Non-interactive pseudocron installs require the --yes flag to prevent"
    err "silent overwrites.  Re-run with --yes when you intend a non-interactive install."
    err "Example: $(basename "$0") --wake-tier large --yes"
    exit 2
else
    _install_response=""
    _prompt_tty 'Install or update pseudocron files? [Y/n] ' _install_response
    case "${_install_response:-Y}" in
      [yY]*)
        ;;  # continue
      *)
        info "Pseudocron installation declined."
        info "To install manually, re-run: $(basename "$0")"
        exit 0
        ;;
    esac
    unset _install_response
fi
unset _preflight_tty_ok

info "Selected tier: $SELECTED_TIER"

# ---------------------------------------------------------------------------
# Validate the pseudocron.env example source before proceeding.
# ---------------------------------------------------------------------------
if [[ ! -f "$_ENV_EXAMPLE" ]]; then
  die "pseudocron.env.example not found: $_ENV_EXAMPLE"
fi

# ---------------------------------------------------------------------------
# Locate the tier template
# ---------------------------------------------------------------------------
TIER_TEMPLATE="${_TEMPLATES_DIR}/pseudocron-${SELECTED_TIER}.cfg.example"
if [[ ! -f "$TIER_TEMPLATE" ]]; then
  die "Pseudocron tier template not found for tier '$SELECTED_TIER': $TIER_TEMPLATE"
fi

# ---------------------------------------------------------------------------
# Resolve output paths
# ---------------------------------------------------------------------------
PSEUDOCRON_CFG="${KANBAN_ROOT_ABS}/pseudocron.cfg"
PSEUDOCRON_ENV="${KANBAN_ROOT_ABS}/pseudocron.env"

# _merge_tier_template <output>
# Write the selected tier template merged over the existing pseudocron.cfg to
# <output> (pgai_agent_kanban.lib.pseudocron_merge; the other shipped tier
# templates are read for their comments and scripts).
_merge_tier_template() {
  local -a _others=()
  local _tier
  for _tier in small medium large; do
    [[ "$_tier" == "$SELECTED_TIER" ]] && continue
    [[ -f "${_TEMPLATES_DIR}/pseudocron-${_tier}.cfg.example" ]] \
      && _others+=(--other-template "${_TEMPLATES_DIR}/pseudocron-${_tier}.cfg.example")
  done
  pp_run_ops pgai_agent_kanban.lib.pseudocron_merge merge \
    --current "$PSEUDOCRON_CFG" --template "$TIER_TEMPLATE" "${_others[@]}" > "$1"
}

# _resolve_backups_keep
# Read [install] pseudocron_backups_keep into _PSEUDOCRON_BACKUPS_KEEP before
# anything is written. Returns 1, the refusal printed on stderr, for a value
# that is not a whole number of 1 or more (see NOTE on backups).
_PSEUDOCRON_BACKUPS_KEEP=""
_resolve_backups_keep() {
  _PSEUDOCRON_BACKUPS_KEEP="$(_safe_overwrite_pseudocron_backups_keep "$KANBAN_ROOT_ABS")" || return 1
}

# _prune_pseudocron_backups
# Keep the newest _PSEUDOCRON_BACKUPS_KEEP pseudocron.cfg backups in $HOME.
_prune_pseudocron_backups() {
  local -a _all=()
  mapfile -t _all < <(_safe_overwrite_pseudocron_backups)
  _safe_overwrite_prune_backups "$_PSEUDOCRON_BACKUPS_KEEP" pseudocron.cfg pseudocron_backups_keep \
    "${_all[@]+"${_all[@]}"}"
}

# _list_dropped_lines <before> <after> <backup>
# List each job line of <before> that <after> no longer carries, naming <backup>.
_list_dropped_lines() {
  local -a _dropped=()
  mapfile -t _dropped < <(pp_run_ops pgai_agent_kanban.lib.pseudocron_merge dropped "$1" "$2")
  if [[ ${#_dropped[@]} -gt 0 ]]; then
    info "Removed ${#_dropped[@]} line(s) the ${SELECTED_TIER} template does not carry (each is in the backup $3):"
    printf '  - %s\n' "${_dropped[@]}"
  fi
}

# ---------------------------------------------------------------------------
# Dry-run: print the planned actions and exit.
# ---------------------------------------------------------------------------
if [[ "$DRY_RUN" == "true" ]]; then
  echo ""
  info "=== DRY RUN: actions that would be performed (tier: $SELECTED_TIER) ==="
  echo ""
  info "  [1] Write pseudocron.cfg -> $PSEUDOCRON_CFG"
  info "      Source template: $TIER_TEMPLATE"
  info "      (ROOT-RELATIVE commands; no placeholder substitution needed)"
  if [[ -f "$PSEUDOCRON_CFG" ]]; then
    if cmp -s "$TIER_TEMPLATE" "$PSEUDOCRON_CFG"; then
      info "      Status: content is already identical — would be a no-op."
    elif [[ "$KEEP_EXISTING" == "true" ]]; then
      info "      Status: content differs — would be kept as-is (--keep-existing)."
    elif [[ -n "$WAKE_TIER_ARG" ]]; then
      _dry_merged="$(pgai_mktemp install-pseudocron-merge)" || die "Cannot create a scratch file for the merge."
      _merge_tier_template "$_dry_merged" || die "Failed to merge the ${SELECTED_TIER} template over $PSEUDOCRON_CFG."
      if cmp -s "$_dry_merged" "$PSEUDOCRON_CFG"; then
        info "      Status: already matches the ${SELECTED_TIER} template merged over it — would be a no-op."
      else
        info "      Status: content differs — would be backed up and rewritten from the template,"
        info "      keeping enabled opt-in lines and the operator's own lines."
        _list_dropped_lines "$PSEUDOCRON_CFG" "$_dry_merged" "\$HOME/.pseudocron.cfg.before-install-<timestamp>.bak"
      fi
    else
      info "      Status: content differs — would be backed up and overwritten."
    fi
  else
    info "      Status: file does not exist — would be installed."
  fi
  echo ""
  info "  [2] Write pseudocron.env -> $PSEUDOCRON_ENV"
  if [[ -f "$PSEUDOCRON_ENV" ]]; then
    info "      Status: already exists — would be left untouched (idempotent)."
  else
    info "      Source: $_ENV_EXAMPLE"
    info "      Status: file does not exist — would be installed from example."
  fi
  echo ""
  info "=== pseudocron.cfg content (tier: $SELECTED_TIER) ==="
  echo ""
  if [[ -n "${_dry_merged:-}" ]]; then
    cat "$_dry_merged"
    rm -f -- "$_dry_merged"
  else
    cat "$TIER_TEMPLATE"
  fi
  echo ""
  info "=== end dry run ==="
  echo ""
  info "Run without --dry-run to apply."
  exit 0
fi

# ---------------------------------------------------------------------------
# Write pseudocron.cfg.
#
# With --keep-existing, an existing file is never written (the upgrade hook's
# mode: a hand-tuned schedule survives every upgrade).  Otherwise:
# When --wake-tier is explicitly supplied by the operator, apply the tier
# without prompting (mirrors install-crontab.sh --tier behavior): back up the
# existing file and merge the template in, keeping the operator's lines (see
# NOTE on a tier change).
# When --wake-tier is NOT supplied (interactive default-small case), route
# through safe_overwrite_file which will prompt the operator before overwriting
# a changed file.
# ---------------------------------------------------------------------------
info "Writing pseudocron.cfg (tier: $SELECTED_TIER)..."

if [[ "$KEEP_EXISTING" == "true" && -f "$PSEUDOCRON_CFG" ]]; then
  # --keep-existing: the operator's file wins, whatever it holds.
  if cmp -s "$TIER_TEMPLATE" "$PSEUDOCRON_CFG"; then
    info "pseudocron.cfg already matches the ${SELECTED_TIER} template — kept as-is."
  else
    info "pseudocron.cfg differs from the shipped ${SELECTED_TIER} template — kept as-is (--keep-existing)."
    info "To replace it (a backup is made): ${_SCRIPT_DIR}/$(basename "$0") --wake-tier=${SELECTED_TIER} --yes"
  fi
elif [[ -n "$WAKE_TIER_ARG" && -f "$PSEUDOCRON_CFG" ]]; then
  # Explicit tier + file exists: merge the template in with a backup (skip prompt).
  _merged="$(pgai_mktemp install-pseudocron-merge)" || die "Cannot create a scratch file for the merge."
  _merge_tier_template "$_merged" \
    || die "Failed to merge the ${SELECTED_TIER} template over $PSEUDOCRON_CFG; it is unchanged."
  if cmp -s "$_merged" "$PSEUDOCRON_CFG"; then
    info "pseudocron.cfg already up to date (identical content) — skipping write."
  else
    # BLOCK-WORTHY (docs/blocking-site-census.md): an invalid [install]
    # pseudocron_backups_keep, refused dual-channel by
    # _safe_overwrite_pseudocron_backups_keep, stops the write before any
    # backup is written or deleted; pseudocron.cfg is left unchanged.
    # CENSUS-ANCHOR: install-pseudocron-backups-keep-01
    _resolve_backups_keep || { rm -f -- "$_merged"; exit 1; }
    _bak="${HOME}/.pseudocron.cfg.before-install-$(date +%Y%m%d-%H%M%S).bak"
    cp "$PSEUDOCRON_CFG" "$_bak" || die "Failed to back up existing pseudocron.cfg to $_bak"
    pgai_atomic_write "$PSEUDOCRON_CFG" cat "$_merged" || die "Failed to write pseudocron.cfg; the backup is $_bak"
    ok "pseudocron.cfg updated (tier: $SELECTED_TIER, backup: $_bak)."
    info "Enabled opt-in lines and the operator's own lines are kept."
    _list_dropped_lines "$_bak" "$PSEUDOCRON_CFG" "$_bak"
    _prune_pseudocron_backups
    unset _bak
  fi
  rm -f -- "$_merged"
  unset _merged
else
  # No explicit tier (default small) or file does not exist yet:
  # let safe_overwrite_file prompt the operator if content differs. It backs
  # up only an existing, differing file, so only then is the count read
  # first and the backups pruned after.
  _cfg_backs_up=false
  if [[ -f "$PSEUDOCRON_CFG" ]] && ! cmp -s "$TIER_TEMPLATE" "$PSEUDOCRON_CFG"; then
    _cfg_backs_up=true
    # BLOCK-WORTHY (docs/blocking-site-census.md): as above, before the
    # prompted overwrite can back the file up.
    # CENSUS-ANCHOR: install-pseudocron-backups-keep-02
    _resolve_backups_keep || exit 1
  fi
  _cfg_result=0
  safe_overwrite_file "$TIER_TEMPLATE" "$PSEUDOCRON_CFG" || _cfg_result=$?
  case "$_cfg_result" in
    0)
      ok "pseudocron.cfg installed/updated (tier: $SELECTED_TIER)."
      [[ "$_cfg_backs_up" == "true" ]] && _prune_pseudocron_backups
      ;;
    2)
      warn "pseudocron.cfg not installed (operator declined)."
      warn "To install manually (tier: $SELECTED_TIER):"
      warn "  cp ${TIER_TEMPLATE} ${PSEUDOCRON_CFG}"
      ;;
    *)
      die "pseudocron.cfg installation failed (safe_overwrite_file exited $_cfg_result)."
      ;;
  esac
fi

# ---------------------------------------------------------------------------
# Write pseudocron.env — only if it does not already exist (idempotent).
# If it already exists with any content, leave it untouched: the operator
# may have customized it.  To reset, delete the file and re-run.
# ---------------------------------------------------------------------------
info "Checking pseudocron.env..."

if [[ -f "$PSEUDOCRON_ENV" ]]; then
  info "pseudocron.env already exists at $PSEUDOCRON_ENV — leaving untouched."
else
  info "pseudocron.env not found — installing from example..."
  _env_result=0
  safe_overwrite_file "$_ENV_EXAMPLE" "$PSEUDOCRON_ENV" || _env_result=$?
  case "$_env_result" in
    0)
      ok "pseudocron.env installed at $PSEUDOCRON_ENV."
      ok "Edit it to fill in real values (PGAI_AGENT_KANBAN_ROOT_PATH, PATH, HOME, ANTHROPIC_API_KEY)."
      ;;
    2)
      warn "pseudocron.env not installed (operator declined)."
      warn "To install manually:"
      warn "  cp ${_ENV_EXAMPLE} ${PSEUDOCRON_ENV}"
      ;;
    *)
      die "pseudocron.env installation failed (safe_overwrite_file exited $_env_result)."
      ;;
  esac
fi

ok "Done.  Pseudocron files are in place."
info "Next steps:"
info "  1. Edit $PSEUDOCRON_ENV and fill in real values."
info "  2. Start pseudocron. It takes no options: it reads pseudocron.cfg and"
info "     pseudocron.env from the root named by PGAI_AGENT_KANBAN_ROOT_PATH, which"
info "     is required in the launching environment and has no default"
info "     (see docs/pseudocron.md):"
info "       export PGAI_AGENT_KANBAN_ROOT_PATH=${KANBAN_ROOT_ABS}"
info '       python3 "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py" >> "$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log" 2>&1'
