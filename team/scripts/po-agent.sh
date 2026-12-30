#!/usr/bin/env bash
# po-agent.sh
# Validate a brief file and invoke the PO subagent directly (one-shot).
# The PO subagent reads the brief, validates it, expands it into a full
# requirements document, and creates a PM ticket for decomposition.
#
# This is a one-shot human-initiated tool. PO is invoked immediately —
# it does NOT queue work for later processing (unlike pm-agent.sh).
#
# Usage:
#   po-agent.sh <brief.md> --project <name>            # validate and invoke PO subagent (full mode)
#   po-agent.sh <brief.md> --project <name> --dry-run  # preview what would happen, no writes
#   po-agent.sh <brief.md> --output <dir>              # draft mode: write doc to <dir>/, no PM ticket
#
# Full mode resolves --project (or $PGAI_PROJECT_NAME) against projects.cfg,
# exact name then unambiguous prefix, and refuses a name no project is
# registered under (project_resolve.not_found) before anything is written. The
# session is told the project and its folder, with PGAI_PROJECT_NAME and
# PGAI_PROJECT_ROOT exported for it, and the whole path of the requirements
# document: <project folder>/requirements/<target-version>-<slug>.md, the
# slug taken from the brief's file name as draft mode takes it.
#
# The session runs on the active provider ([providers] active in kanban.cfg)
# with the model and effort a wake resolves for the po role: PGAI_PO_MODEL,
# else [models.<provider>] po, else that section's default, else the CLI's
# own default; PGAI_PO_EFFORT, else [providers] llm_effort; and
# [providers] llm_thinking_enabled. With no kanban.cfg it runs claude with
# no model flag. The PO's answer is printed as text and the CLI's exit code
# is the script's; an interrupt stops the CLI.
#
# Draft mode (--output <dir>):
#   Runs the full PO expansion and writes the resulting requirements document
#   as <dir>/<target-version>-<slug>.md.  No PM ticket, no backlog entry,
#   nothing written under projects/.  If the target file already exists, a
#   numeric suffix is appended (-2, -3, ...) and the decision is announced on
#   stdout.  The final line of every successful draft-mode run is:
#     DRAFT: <path>
#   A session that ends without writing that file is an error: no DRAFT:
#   line, the missing path on stderr (po_agent.draft_missing), exit 1.
#   --output combined with --dry-run is refused loudly (contradiction: dry-run
#   means no writes; --output means write a draft file).
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)
#
# Environment: the session's CLI runs in the environment a wake gives its
# provider CLI, loaded by the same code (lib/wake_env_exec.sh's): the root's
# shell-env, then its claude-env (lib/env_bootstrap.sh), then AI_AUTH_MODE
# and the root's secrets file (wake_secrets_source, lib/wake_secrets.sh), so
# a value set in secrets or claude-env reaches the CLI as it reaches a
# wake's. Whatever secrets prints goes to stderr; no value either file sets
# is printed. --help and -h load no secrets; --dry-run does, so its preview
# shows the model and effort the real run gets.
#
# Optional sourced files (in kanban root), after secrets:
#   bashrc  — personal shell config
#   env     — environment tunables
#
# Exit codes: the CLI's own on a session; 1 on a usage error or a refusal,
# on a draft-mode session that wrote no draft,
# including a claude-env with a bash syntax error
# (env_bootstrap.claude_env_syntax_error) and a secrets file with one
# (wake_secrets.syntax_error), each refused before any CLI starts; 130 on an
# interrupt.

# --- Bootstrap: self-locate → source shell-env → fail loud ---
# Must happen before the first use of PGAI_AGENT_KANBAN_ROOT_PATH so the
# script runs from a fresh shell without manual pre-sourcing.  env_bootstrap.sh
# derives the kanban root from BASH_SOURCE[1] and sources shell-env; if the
# root is still unset after that, it emits a diagnostic and returns 1.
# The || exit 1 provides fail-loud behaviour before strict mode is active.
# Explicit operator exports (PGAI_AGENT_KANBAN_ROOT_PATH set in the calling
# shell) win: env_bootstrap.sh honours them via its idempotency guard.
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh" || exit 1

# --- Resolve kanban root ---
# PGAI_AGENT_KANBAN_ROOT_PATH is now set (by env_bootstrap.sh above or by the
# operator's environment).  Capture it before sourcing optional user config.
TEAM_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"

# An empty root here means --help was asked for with no root (env_bootstrap.sh).
if [[ -n "$TEAM_ROOT" && ! -d "$TEAM_ROOT" ]]; then
  echo "ERROR: kanban root not found: $TEAM_ROOT" >&2
  echo "Set PGAI_AGENT_KANBAN_ROOT_PATH or run install.sh" >&2
  exit 1
fi

# --- AI_AUTH_MODE and the secrets file, as a wake loads them ---
# env_bootstrap.sh above sourced shell-env and claude-env; wake_secrets_source
# (lib/wake_secrets.sh, the code the wake bootstrap and lib/wake_env_exec.sh
# run) exports AI_AUTH_MODE and sources the root's secrets file, before the
# operator config and load_config, in the order a wake loads them. It needs
# lib/ini_parser.sh here and lib/path_builtins.sh, which env_bootstrap.sh
# sourced. --help and -h load nothing.
_PO_SCRIPT_DIR_TMP="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/ini_parser.sh
source "${_PO_SCRIPT_DIR_TMP}/lib/ini_parser.sh"
# shellcheck source=lib/wake_secrets.sh
source "${_PO_SCRIPT_DIR_TMP}/lib/wake_secrets.sh"
case " $* " in
  *" --help "* | *" -h "*) ;;
  *)
    if ! wake_secrets_source "$TEAM_ROOT" >&2; then
      # BLOCK-WORTHY (docs/blocking-site-census.md): a session started on a
      # half-applied secrets file may bill a key the file meant to unset;
      # wake_secrets.syntax_error is already on stderr and no CLI started.
      # CENSUS-ANCHOR: po-agent-secrets-syntax-01
      exit 1
    fi
    [[ -z "$WAKE_SECRETS_MODE_WARNING" ]] || echo "$WAKE_SECRETS_MODE_WARNING" >&2
    unset WAKE_SECRETS_MODE_WARNING
    ;;
esac

# --- Source optional config files ---
# This MUST happen before `set -euo pipefail`. User bashrc files commonly
# contain unset variable references, conditional aliases that return non-zero,
# or interactive-only checks that would trip strict mode and silently kill
# the script. We accept whatever the user sources, then enable strict mode
# for our own code.
[[ -f "$TEAM_ROOT/bashrc" ]] && source "$TEAM_ROOT/bashrc"
[[ -f "$TEAM_ROOT/env" ]] && source "$TEAM_ROOT/env"
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=lib/config_loader.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config_loader.sh"
config_startup_prelude "$TEAM_ROOT"
# kanban.cfg [paths] is read through ini_parser.sh, sourced above.
# shellcheck source=lib/dev_tree.sh
source "${_PO_SCRIPT_DIR_TMP}/lib/dev_tree.sh"
unset _PO_SCRIPT_DIR_TMP
# --- The python3 check, on its own ahead of the first Python step (the
#     dev-tree lookup below, whose subshell would print the guard's refusal
#     and forget it): a python3 older than 3.12 gets the guard's
#     python_version_guard.too_old refusal as the only error. --help and -h
#     run no Python step this check guards, so they skip it. ---
# shellcheck source=lib/pp_run_ops.sh
declare -F pp_python_check >/dev/null 2>&1 || source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/pp_run_ops.sh"
case " $* " in
  *" --help "* | *" -h "*) ;;
  *)
    if ! pp_python_check pgai_agent_kanban.lib.dev_tree; then
      # BLOCK-WORTHY (docs/blocking-site-census.md): the brief intake runs in
      # package Python this python3 cannot run; the guard printed its
      # dual-channel refusal and nothing was read or written.
      # CENSUS-ANCHOR: po-agent-python-too-old-01
      exit 1
    fi
    ;;
esac
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"
# Classification (a): po-agent validates and queues a brief in $KANBAN_ROOT;
# no dev tree access required. Global require_dev_tree removed (D5).

# --- Now enable strict mode for our own code ---
set -euo pipefail

# --- Source project paths helper ---
KANBAN_ROOT="$TEAM_ROOT"
export KANBAN_ROOT
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
if [[ -f "$_SCRIPT_DIR/lib/project_paths.sh" ]]; then
    source "$_SCRIPT_DIR/lib/project_paths.sh"
fi

# --- Source shared task-ID helper ---
if [[ -f "$_SCRIPT_DIR/lib/task_ids.sh" ]]; then
    source "$_SCRIPT_DIR/lib/task_ids.sh"
fi

# --- Clean exit handling ---
# shellcheck source=lib/script_common.sh
source "$_SCRIPT_DIR/lib/script_common.sh"
trap cleanup_on_exit EXIT

# --- The dual-channel error emitter (pgai_emit_error_contract) ---
# shellcheck source=lib/error_contract.sh
declare -F pgai_emit_error_contract >/dev/null 2>&1 || source "$_SCRIPT_DIR/lib/error_contract.sh"

# --- Source the section reader (read_md_field, used for ## Target Version) ---
# shellcheck source=lib/md_field.sh
source "$_SCRIPT_DIR/lib/md_field.sh"

# --- Defaults ---
DRY_RUN=false
BRIEF_FILE=""
_PO_PROJECT_ARG=""
OUTPUT_DIR=""

# --- Parse args ---
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=true; shift ;;
    --project)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --project requires a project name" >&2
        exit 1
      fi
      _PO_PROJECT_ARG="$2"
      shift 2
      ;;
    --output)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --output requires a directory path" >&2
        exit 1
      fi
      OUTPUT_DIR="$2"
      shift 2
      ;;
    --help|-h)
      cat <<EOF
Usage: po-agent.sh <brief.md> [options]

Validate a brief file and invoke the PO subagent directly (one-shot).
The PO subagent expands the brief into a full requirements document and
creates a PM ticket for decomposition.

Options:
  --project <name>  Project the PO session works on (default: \$PGAI_PROJECT_NAME):
                    its requirements document and PM ticket go under that
                    project's folder, which numbers the ticket. An exact name or
                    an unambiguous prefix of one in projects.cfg; any other name
                    is refused. Full mode refuses when neither is set; --output
                    does not use it.
  --dry-run         Preview what would happen, with the active provider, model
                    and effort, without invoking the subagent
  --output <dir>    Draft mode: write the expanded document to <dir>/ instead of
                    creating a PM ticket.  The dir is created if missing.  An
                    existing same-named file gets a numeric suffix (-2, -3, ...).
                    Final stdout line: DRAFT: <path>; a session that wrote no
                    draft exits 1 without it.  Mutually exclusive with
                    --dry-run.
  --help, -h        Show this help

Unlike pm-agent.sh, PO is invoked immediately rather than queued.
EOF
      exit 0
      ;;
    -*)
      echo "ERROR: Unknown option: $1" >&2
      exit 1
      ;;
    *)
      if [[ -z "$BRIEF_FILE" ]]; then
        BRIEF_FILE="$1"
      else
        echo "ERROR: Unexpected argument: $1" >&2
        exit 1
      fi
      shift
      ;;
  esac
done

# --- Require brief file argument ---
if [[ -z "$BRIEF_FILE" ]]; then
  echo "ERROR: Brief file is required." >&2
  echo "Usage: po-agent.sh <brief.md> [--project <name>] [--dry-run]" >&2
  exit 1
fi

# --- Validate brief file exists ---
if [[ ! -f "$BRIEF_FILE" ]]; then
  echo "ERROR: brief file not found: $BRIEF_FILE" >&2
  exit 1
fi

# Resolve to absolute path so the subagent can read it from any cwd
BRIEF_FILE="$(cd "$(dirname "$BRIEF_FILE")" && pwd)/$(basename "$BRIEF_FILE")"

# --- Extract Target Version from brief file ---
# The first line starting with v<digit> in the ## Target Version body, read by
# read_md_field (any "##" line, "###" included, ends the section; one inside a
# closed fenced code block is a sample, not a heading). An absent heading reads
# as an empty body and fails the validation below.
_TV_BODY="$(read_md_field --closed-fences --end-at-subheading "$BRIEF_FILE" "Target Version" 2>/dev/null)" || _TV_BODY=""
TARGET_VERSION="$(awk '/^v[0-9]/{print; exit}' <<< "$_TV_BODY" | tr -d '[:space:]')"
unset _TV_BODY

# --- Validate Target Version ---
VERSION_REGEX='^v[0-9]+\.[0-9]+\.[0-9]+$'
if [[ -z "$TARGET_VERSION" ]] || [[ ! "$TARGET_VERSION" =~ $VERSION_REGEX ]]; then
  echo "ERROR: invalid Target Version in brief file." >&2
  echo "Expected a line matching vX.Y.Z under '## Target Version'." >&2
  echo "Found: '${TARGET_VERSION:-<none>}'" >&2
  exit 1
fi

# --- Refuse --output combined with --dry-run (contradiction) ---
if [[ -n "$OUTPUT_DIR" && "$DRY_RUN" == "true" ]]; then
  echo "ERROR: --output and --dry-run are mutually exclusive." >&2
  echo "--dry-run means no writes; --output means write a draft file." >&2
  echo "Choose one: --output <dir> to produce a draft, or --dry-run to preview metadata." >&2
  exit 1
fi

# --- Active provider, with the model and effort a wake resolves for po ---
# load_config exports PGAI_PO_MODEL and PGAI_PO_EFFORT (the environment first)
# and refuses an effort the active provider does not accept. The provider
# library builds the CLI call, as it does for every wake; it reads AGENT and
# SCRIPT_DIR from its caller. With no kanban.cfg nothing is resolved and the
# Claude CLI runs with its own default model.
if [[ -f "$TEAM_ROOT/kanban.cfg" ]]; then
  load_config "$TEAM_ROOT/kanban.cfg" || exit 1
  declare -F read_active_provider >/dev/null 2>&1 || source "$_SCRIPT_DIR/lib/active_provider.sh"
  _PO_PROVIDER="$(read_active_provider "$TEAM_ROOT")"
else
  _PO_PROVIDER="claude"
fi
AGENT=po
SCRIPT_DIR="$_SCRIPT_DIR/lib"
# shellcheck source=lib/provider_claude.sh
source "$_SCRIPT_DIR/lib/provider_${_PO_PROVIDER}.sh"
_PO_MODEL="${PGAI_PO_MODEL:-}"
_PO_MODEL_SOURCE="provider CLI default for po"
[[ -z "$_PO_MODEL" ]] || _PO_MODEL_SOURCE="PGAI_PO_MODEL env"
_PO_EFFORT_RESOLVED="$(resolve_role_effort po)" || exit 1
_PO_EFFORT="${_PO_EFFORT_RESOLVED%%|*}"
_PO_EFFORT_SOURCE="${_PO_EFFORT_RESOLVED#*|}"

# --- Validate the provider CLI is available ---
provider_env_preflight

# _po_stop_cli: stop the provider CLI provider_dispatch started (and anything
# it started), on an interrupt or a termination signal. A background job of a
# non-interactive shell ignores SIGINT, so the CLI is sent SIGTERM.
_PO_INTERRUPTED=""
_po_stop_cli() {
  _PO_INTERRUPTED=1
  local _pid
  for _pid in $(jobs -p); do
    pkill -TERM -P "$_pid" 2>/dev/null || true
    kill -TERM "$_pid" 2>/dev/null || true
  done
}

# _po_run_cli <prompt>
# Run the PO session on the active provider (provider_dispatch) in a scratch
# folder of its own, print the CLI's error output on stderr and the PO's answer
# as text on stdout (provider_parse_output; the raw output when it cannot be
# parsed), remove the folder, and return the CLI's exit code. An interrupt
# stops the CLI and exits 130.
_po_run_cli() {
  local _prompt="$1" _dir _rc
  _dir="$(pgai_mktemp_d po-agent)" || { echo "ERROR: cannot create a scratch folder for the PO session" >&2; return 1; }
  : > "$_dir/log"
  trap _po_stop_cli INT TERM
  provider_dispatch "$_prompt" "$_PO_MODEL" "$_PO_MODEL_SOURCE" "$_PO_EFFORT" "$_PO_EFFORT_SOURCE" \
    po-agent "$_dir/log" po "$_dir/raw" >&2
  _rc="$PROVIDER_AGENT_EXIT_CODE"
  trap - INT TERM
  [[ -z "${PROVIDER_OUTPUT_LOG_OFFSET:-}" ]] || tail -c +"$(( PROVIDER_OUTPUT_LOG_OFFSET + 1 ))" "$_dir/log" >&2
  if [[ -z "$_PO_INTERRUPTED" ]]; then
    if provider_parse_output "$_dir/raw" "$_dir/text" "$_PO_MODEL" >/dev/null 2>&1; then
      cat "$_dir/text"
    elif [[ -f "$_dir/raw" ]]; then
      cat "$_dir/raw"
    fi
  fi
  rm -rf -- "$_dir"
  if [[ -n "$_PO_INTERRUPTED" ]]; then
    echo "ERROR: interrupted; the ${PROVIDER_CLI} CLI was stopped" >&2
    exit 130
  fi
  return "$_rc"
}

# --- The requirements document's file name, <target-version>-<slug> ---
# The slug is the brief's basename (no extension), normalised to lowercase
# with runs of non-alphanumeric characters collapsed to hyphens. Draft mode
# writes under this name; full mode tells the session to.
_BRIEF_SLUG="$(basename "$BRIEF_FILE" .md \
  | tr '[:upper:]' '[:lower:]' \
  | sed 's/[^a-z0-9]\+/-/g; s/^-//; s/-$//')"
_REQ_BASENAME="${TARGET_VERSION}-${_BRIEF_SLUG}"

# --- Draft mode: compute output path, handle collisions, invoke subagent ---
if [[ -n "$OUTPUT_DIR" ]]; then
  _DRAFT_BASENAME="$_REQ_BASENAME"

  # Create the output directory if it does not exist.
  mkdir -p "$OUTPUT_DIR"

  # Resolve collision: never overwrite an existing file.
  _DRAFT_PATH="${OUTPUT_DIR}/${_DRAFT_BASENAME}.md"
  _DRAFT_SUFFIX=1
  while [[ -e "$_DRAFT_PATH" ]]; do
    _DRAFT_SUFFIX=$(( _DRAFT_SUFFIX + 1 ))
    _DRAFT_PATH="${OUTPUT_DIR}/${_DRAFT_BASENAME}-${_DRAFT_SUFFIX}.md"
  done
  if [[ "$_DRAFT_SUFFIX" -gt 1 ]]; then
    echo "NOTICE: output collision — writing to ${_DRAFT_BASENAME}-${_DRAFT_SUFFIX}.md instead of ${_DRAFT_BASENAME}.md"
  fi

  echo "=== PO Agent: Draft Mode ==="
  echo ""
  echo "Brief File     : $BRIEF_FILE"
  echo "Target Version : $TARGET_VERSION"
  echo "Output Dir     : $OUTPUT_DIR"
  echo "Draft File     : $_DRAFT_PATH"
  echo ""
  echo "Handing off to PO subagent (draft mode — no PM ticket will be created)..."
  echo ""

  _po_run_cli \
    "Use the po subagent to process the brief at ${BRIEF_FILE} in DRAFT MODE. The Target Version is ${TARGET_VERSION}. The kanban root is ${TEAM_ROOT}. Validate the Target Version field, expand the brief into a full requirements document using your full expansion process (governance read, tree verification, 9-rule method, Assumptions ledger). Write the resulting requirements document to exactly this path: ${_DRAFT_PATH}. Do NOT create a PM ticket. Do NOT write a backlog entry. Do NOT write anything under projects/. Write ONLY the requirements document file to the exact path specified."

  echo ""
  if [[ ! -f "$_DRAFT_PATH" ]]; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): the session produced no
    # draft, so a DRAFT: line would hand a batch a file that does not exist.
    # Draft mode works on no project, so the refusal records under none.
    PGAI_PROJECT_NAME="" pgai_emit_error_contract \
      "po_agent.draft_missing" \
      "po-agent.sh: the PO session ended without writing a draft at ${_DRAFT_PATH}; its output is above." \
      "Re-run the draft: $(printf '%q' "$0") $(printf '%q' "$BRIEF_FILE") --output $(printf '%q' "$OUTPUT_DIR")"
    # CENSUS-ANCHOR: po-agent-draft-missing-01
    exit 1
  fi
  echo "DRAFT: ${_DRAFT_PATH}"
  exit 0
fi

# --- Resolve target project (full mode only) ---
# Requires explicit --project <name> or $PGAI_PROJECT_NAME; fails loudly when
# neither is provided.  Callers that previously relied on the first-registered
# default must now supply the project explicitly.  The name is resolved against
# projects.cfg (exact, then an unambiguous prefix): an unregistered name is
# refused (project_resolve.not_found) before anything is written.
_PO_PROJECT="${_PO_PROJECT_ARG:-${PGAI_PROJECT_NAME:-}}"
if [[ -z "$_PO_PROJECT" ]]; then
  echo "ERROR: no project specified; pass --project <name> or set PGAI_PROJECT_NAME" >&2
  exit 1
fi
_PO_PROJECT="$(pp_resolve_project_name "$_PO_PROJECT")" || exit 1
# The session writes into this project, whatever the calling shell exported.
PGAI_PROJECT_NAME="$_PO_PROJECT"
PGAI_PROJECT_ROOT="$(pp_project_root "$_PO_PROJECT")" || exit 1
export PGAI_PROJECT_NAME PGAI_PROJECT_ROOT

# --- Compute DATE_STAMP and TASKS_DIR for the PM task ID ---
# Format: PM-YYYYMMDD-NNN-decompose-<slug>  (new format, no PARTICIPANT prefix)
# Uses the shared kanban_task_id helper so that all agents (PM, CODER,
# WRITER, TESTER, CM) share one canonical sequence-number implementation.
# A missing tasks/ folder numbers 001; only the real run creates it.
DATE_STAMP="$(date +%Y%m%d)"
TASKS_DIR="$(pp_tasks_dir "$_PO_PROJECT")"
# The requirements document the session writes, its whole path.
_REQ_PATH="${PGAI_PROJECT_ROOT}/requirements/${_REQ_BASENAME}.md"
# Pre-compute SEQ_PAD for display and for passing to the subagent prompt.
SEQ_PAD="$(kanban_next_task_seq "$TASKS_DIR" "PM" "$DATE_STAMP")"

# --- Preview in dry-run mode ---
if [[ "$DRY_RUN" == "true" ]]; then
  echo "=== DRY-RUN: PO Agent Preview ==="
  echo ""
  echo "Brief File     : $BRIEF_FILE"
  echo "Target Version : $TARGET_VERSION"
  echo "Kanban Root    : $TEAM_ROOT"
  echo "Project        : $_PO_PROJECT ($PGAI_PROJECT_ROOT)"
  echo "Requirements   : $_REQ_PATH"
  echo "Date Stamp     : $DATE_STAMP"
  echo "Sequence       : $SEQ_PAD"
  echo "PM Task ID     : PM-${DATE_STAMP}-${SEQ_PAD}-decompose-<slug>"
  echo "Provider       : ${PROVIDER_NAME}  (CLI: ${PROVIDER_CLI})"
  echo "Model          : ${_PO_MODEL:-(none)}  (from ${_PO_MODEL_SOURCE})"
  echo "Effort         : ${_PO_EFFORT:-(none)}  (from ${_PO_EFFORT_SOURCE:-no llm_effort or PGAI_PO_EFFORT set})"
  echo "Subagent       : po"
  echo ""
  echo "Would invoke the po subagent through the ${PROVIDER_CLI} CLI with:"
  echo "    \"Use the po subagent to process the brief at $BRIEF_FILE ...\""
  echo ""
  echo "Dry run complete. No files written and no subagent invoked."
  echo "To run for real: po-agent.sh $BRIEF_FILE --project $_PO_PROJECT"
  exit 0
fi
mkdir -p "$TASKS_DIR"

# --- Invoke PO subagent ---
echo "=== PO Agent: Invoking PO subagent ==="
echo ""
echo "Brief File     : $BRIEF_FILE"
echo "Target Version : $TARGET_VERSION"
echo "Kanban Root    : $TEAM_ROOT"
echo "Project        : $_PO_PROJECT ($PGAI_PROJECT_ROOT)"
echo "Date Stamp     : $DATE_STAMP"
echo "Sequence       : $SEQ_PAD"
echo "PM Task ID     : PM-${DATE_STAMP}-${SEQ_PAD}-decompose-<slug>"
echo ""
echo "Handing off to PO subagent..."
echo ""

_po_run_cli \
  "Use the po subagent to process the brief at ${BRIEF_FILE}. The Target Version is ${TARGET_VERSION}. The kanban root is ${TEAM_ROOT}. The project is ${_PO_PROJECT}, whose folder is ${PGAI_PROJECT_ROOT}: write the requirements document to exactly this path: ${_REQ_PATH}, the PM ticket under ${PGAI_PROJECT_ROOT}/tasks/ and its line in ${PGAI_PROJECT_ROOT}/tasks/queues/pm_backlog.md. Use DATE_STAMP=${DATE_STAMP} and SEQ_PAD=${SEQ_PAD} when constructing the PM task ID. The canonical PM task ID format is PM-${DATE_STAMP}-${SEQ_PAD}-decompose-<slug> (no PARTICIPANT prefix) where <slug> is derived from the brief filename. Validate the Target Version field, expand the brief into a full requirements document, and create a PM ticket so the PM agent can decompose the work into kanban tasks."

echo ""
echo "=== PO Agent Complete ==="
echo ""
echo "The PO subagent has finished. Check the kanban root for:"
echo "  - A new requirements document (written by the PO subagent)"
echo "  - A new PM ticket in the pm_backlog queue"
echo ""
echo "To process the PM ticket, run:"
echo "  wake-batch.sh --agent=pm"
