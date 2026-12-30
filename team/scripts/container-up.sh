#!/usr/bin/env bash
# team/scripts/container-up.sh
# Run the kanban detached in one named container, with its scheduler.
#
# The host and the container are two ways to run the kanban, and exactly one
# runs at a time: the host runs on cron, the container on pseudocron. This
# script starts the container side:
#
#   1. Refuses (exit 1, before any engine call) when the invoking user's
#      crontab carries a wake line of this kanban root -- cron already
#      drives this board, and a container scheduler would be a second
#      heartbeat on it. Another root's wake lines do not count. There is no
#      override flag; the refusal's remedy removes this root's kanban job
#      lines -- its wake, overwatch-sweep and cleanup jobs, which the
#      container's pseudocron runs instead -- and keeps every other line.
#   2. Runs the image -- kanban.cfg [docker] image (default
#      pgai-kanban:latest), --image-tag, or --flavor FLAVOR (short for
#      --image-tag pgai-kanban:FLAVOR) -- detached as the container named
#      by kanban.cfg [docker] container_name (default pgai-kanban) or
#      --name, with the same mounts and environment as container-shell.sh
#      (lib/container_mounts.sh): $HOME, the kanban root and the kanban's
#      temp root (created with mode 700 when absent), each bind-mounted at
#      the same path and exported as HOME, PGAI_AGENT_KANBAN_ROOT_PATH and
#      PGAI_AGENT_KANBAN_TEMP_DIR, and each registered project's dev tree
#      outside them, bind-mounted at its own path. Without --build or --rebuild it never
#      builds or pulls: a missing image is an error whose remedy is the
#      same command with --build. --build first builds a missing kanban
#      image (pgai-kanban:TAG) through this root's scripts/container-build.sh
#      -- pgai-kanban:latest from the first declared flavor, which the
#      default tag is then set to -- and --rebuild builds it even when
#      present; neither ever builds or pulls any other image
#      (lib/container_image_ensure.sh). A build runs only when a container
#      is about to be started, and a failed one stops the command before the
#      run. The image run must be a kanban image -- its configured
#      entrypoint is /entrypoint.sh, which every docker/<flavor>/Dockerfile
#      sets: any other (a flavor's base image, say) is refused before the
#      run, with "container-up.sh --flavor FLAVOR --build" as the remedy.
#   3. Starts exactly one scheduler inside it -- the detached tmux session
#      "pseudocron" running scripts/pseudocron.py, its output shown in the
#      session's pane and appended to logs/pseudocron.log (docs/docker.md,
#      "Start exactly one scheduler") -- and waits, bounded by
#      --heartbeat-timeout, for its first heartbeat (a "fired (minute=NN)"
#      line written after the start, which counts only while a scheduler of
#      this root runs inside the container: every scheduler of the root
#      writes to that log).
#
# Idempotent: a container of that name already running with a live
# scheduler is reported and left alone (exit 0, no run, no second scheduler);
# one running without a scheduler gets a scheduler, unless its image is not a
# kanban image (refused, as above, with container-down.sh first in the
# remedy); a stopped one is removed and recreated.
#
# The image's ENTRYPOINT (docker/entrypoint.sh) ignores arguments and ends
# by exec'ing an interactive bash, which exits at once on a closed stdin.
# The detached run therefore keeps stdin open with a terminal (-d -i -t), so
# that shell -- the container's main process -- waits instead of exiting;
# the scheduler runs beside it through "<engine> exec".
#
# The run also passes --init (Docker and Podman both accept it), so the
# engine's init is PID 1 and the entrypoint's shell runs as its child. PID 1
# inherits every orphaned process in the container, and only a PID 1 that
# reaps them keeps them from staying zombies for the container's lifetime;
# with --init that holds whatever the entrypoint ends in. Under podman the
# flag needs the engine's init binary (catatonit) on the host; a run that
# fails for lack of it is refused like any other engine failure (exit 1).
#
# Container state, the scheduler's process, the heartbeat, the crontab
# wake lines and the remedy's crontab pattern are read by pgai_agent_kanban.container.lifecycle (through
# pp_run_ops); every engine call goes through pgai_docker
# (lib/docker_use.sh) inside one docker-use session, so the docker-use log
# records the run. Starting a container is container-tier work and
# operator-only (lib/container_tier.sh): typing the command is the
# authorization, and inside an agent wake it prints one SKIPPED line and
# exits 0 having touched nothing. PGAI_CONTAINER_TIER=1 and
# --operator-approved are accepted and change nothing. A HALT file is never
# read, written or removed here.
#
# Usage:
#   container-up.sh [--image-tag TAG | --flavor FLAVOR] [--build | --rebuild]
#                   [--name NAME] [--mount HOST:CONTAINER]...
#                   [--heartbeat-timeout SECONDS] [--operator-approved]
#   container-up.sh --help
#
# Exit codes:
#   0  the container runs with a confirmed scheduler heartbeat; it was
#      already running with a live scheduler; or the run was SKIPPED
#      (inside an agent wake)
#   1  the host crontab carries this root's wake lines; the kanban root or HOME
#      is missing, or the temp root cannot be created; the image is missing
#      (without --build), cannot be built (not a kanban image name, or its
#      build failed) or is not a kanban image (its entrypoint is not
#      /entrypoint.sh); the container of that name was started for another
#      kanban root (it is left as it is); the engine is not on PATH or one of
#      its commands failed; or no heartbeat was seen within --heartbeat-timeout (the
#      container and its scheduler are left running for inspection)
#   2  usage error (unknown option, missing or malformed value, malformed
#      --mount, --flavor with --image-tag)

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

_SCRIPT_NAME="$(basename "${BASH_SOURCE[0]}")"
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_SCRIPT_PATH="${_SCRIPT_DIR}/${_SCRIPT_NAME}"

# shellcheck source=lib/error_contract.sh
source "${_SCRIPT_DIR}/lib/error_contract.sh"
# shellcheck source=lib/docker_engine.sh
source "${_SCRIPT_DIR}/lib/docker_engine.sh"
# shellcheck source=lib/docker_use.sh
source "${_SCRIPT_DIR}/lib/docker_use.sh"
# shellcheck source=lib/container_tier.sh
source "${_SCRIPT_DIR}/lib/container_tier.sh"
# shellcheck source=lib/container_mounts.sh
source "${_SCRIPT_DIR}/lib/container_mounts.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"
# shellcheck source=lib/ini_parser.sh
source "${_SCRIPT_DIR}/lib/ini_parser.sh"
# shellcheck source=lib/temp.sh
source "${_SCRIPT_DIR}/lib/temp.sh"
# shellcheck source=lib/container_common.sh
source "${_SCRIPT_DIR}/lib/container_common.sh"
# shellcheck source=lib/dev_tree.sh
source "${_SCRIPT_DIR}/lib/dev_tree.sh"
# shellcheck source=lib/container_image_ensure.sh
source "${_SCRIPT_DIR}/lib/container_image_ensure.sh"

_MODULE="pgai_agent_kanban.container.lifecycle"
_DEFAULT_NAME="pgai-kanban"
_DEFAULT_IMAGE="pgai-kanban:latest"
# pseudocron fires on the minute (every shipped tier has a job each minute),
# so a healthy scheduler beats within about 61 seconds of starting.
_DEFAULT_HEARTBEAT_TIMEOUT=120
_HEARTBEAT_POLL_SECONDS=2
_SCHEDULER_SESSION="pseudocron"

_USAGE_TEXT="$(cat <<EOF
Usage: ${_SCRIPT_NAME} [OPTIONS]

Run the kanban detached in one named container and start its scheduler
(the tmux session "pseudocron") inside it, then confirm the scheduler's
first heartbeat while a scheduler of this root runs inside it. Already
running with a live scheduler: says so, exits 0. A stopped container of
that name is removed and recreated.

Refuses (status 1) while the host crontab carries this kanban root's wake
lines: the host runs on cron or the container runs on pseudocron, never
both. Another root's lines do not count.

Options:
  -t, --image-tag TAG         Image to run: a kanban image (pgai-kanban:TAG),
                              never a base image. Default: kanban.cfg
                              [docker] image, else ${_DEFAULT_IMAGE}.
  --flavor FLAVOR             Short for --image-tag pgai-kanban:FLAVOR
                              (debian, rocky9, claude-abliterated). Not with
                              --image-tag.
  --build                     When the image is missing, build it first with
                              this root's scripts/container-build.sh, then
                              start it: pgai-kanban:FLAVOR from that flavor;
                              ${_DEFAULT_IMAGE} from the first declared flavor,
                              setting ${_DEFAULT_IMAGE} to it. A present image
                              is not rebuilt. Only a pgai-kanban image is
                              ever built; nothing is ever pulled.
  --rebuild                   As --build, but build even when the image is
                              present (${_DEFAULT_IMAGE}: the flavor it names
                              now, and the tag moves to the new image).
  --name NAME                 Container name. Default: kanban.cfg [docker]
                              container_name, else ${_DEFAULT_NAME}.
  --mount HOST:CONTAINER      Extra bind mount. Repeatable.
  --heartbeat-timeout SECONDS How long to wait for the scheduler's first
                              heartbeat. Default: ${_DEFAULT_HEARTBEAT_TIMEOUT}.
  --operator-approved         Accepted and ignored: running the command from
                              your own shell is the authorization.
  -h, --help                  Print this usage and exit 0.

Standard mounts and environment (lib/container_mounts.sh, the same as
container-shell.sh):
  \$HOME, \$PGAI_AGENT_KANBAN_ROOT_PATH and the kanban's temp root,
  bind-mounted at the same paths, and exported as HOME,
  PGAI_AGENT_KANBAN_ROOT_PATH and PGAI_AGENT_KANBAN_TEMP_DIR. The temp root
  is \$PGAI_AGENT_KANBAN_TEMP_DIR, else kanban.cfg [paths] tmp_root /
  tmp_subdir, else the default temp root; one that does not exist is created
  with mode 700 first. Each registered project's dev tree outside those
  folders and any --mount target is bind-mounted at its own path too. A
  running container keeps the mounts it was started with: to change them,
  or to mount a project registered since, run container-down.sh, then this
  command.

The detached run passes --init: the engine's init runs as PID 1 and reaps
orphaned processes, so none stays a zombie whatever the entrypoint ends in.

The scheduler's output shows in the session's pane (tmux attach -t
pseudocron, inside the container) and is appended to
\$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log.

The engine is kanban.cfg [docker] docker_exe (docker by default, podman
when configured). Operator-only: run it from your own shell; inside an
agent wake it prints one SKIPPED line and exits 0.

Without --build or --rebuild nothing is built or pulled, and a missing
image is refused: for ${_DEFAULT_IMAGE} or pgai-kanban:FLAVOR the remedy is
this command with --build; for a pgai-kanban tag that names no flavor it
builds the first declared flavor with scripts/container-build.sh and tags
that image with the name asked for (container-build.sh debian && docker tag
pgai-kanban:debian pgai-kanban:TAG). A build runs only when a container is
about to be started; a running container is left as it is.

The image must be a kanban image, one whose configured entrypoint is
/entrypoint.sh (every docker/FLAVOR/Dockerfile sets it). Any other -- the
base image a flavor builds on, say -- is refused before it is run or a
scheduler is started in it; the remedy is ${_SCRIPT_NAME} --flavor FLAVOR
--build, FLAVOR being the flavor built on that base image, else the first
declared flavor.

Exit codes: 0 running with a confirmed heartbeat, already running, or
skipped; 1 refused (this root's host cron wake lines, missing kanban root or HOME, temp
root not creatable, missing image, image not buildable, build failed, not a
kanban image, a container of another kanban root's, engine failure) or no
heartbeat within the timeout; 2 usage error.
EOF
)"

# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------

# _refuse_usage MESSAGE
# A command line this script cannot read is refused before anything runs.
_refuse_usage() {
    local message="${_SCRIPT_NAME} refused: $1. Nothing was started."
    local remedy
    remedy="$(printf '%q --help' "${_SCRIPT_PATH}")"
    # BLOCK-WORTHY: invariant by design -- an unreadable command line is refused.
    pgai_emit_error_contract "container_up.usage" "${message}" "${remedy}"
    # CENSUS-ANCHOR: container-up-usage-01
    exit 2
}

# _refuse_engine WHAT DETAIL REMEDY
# An engine command the start depends on failed. Nothing after it runs, so a
# half-made start is never reported as up.
_refuse_engine() {
    local message="${_SCRIPT_NAME} refused: ${1} failed: ${2:-no error text}."
    # BLOCK-WORTHY: the container cannot be brought up; the engine's own error is named.
    pgai_emit_error_contract "container_up.engine_failed" "${message}" "${3}"
    # CENSUS-ANCHOR: container-up-engine-failed-01
    exit 1
}

# _refuse_other_root OTHER_ROOT
# Container ${NAME} was started for another kanban root that exists on
# this host (lib/container_common.sh calls this): it is that install's
# container, so this one leaves it as it is.
_refuse_other_root() {
    # BLOCK-WORTHY: invariant by design -- starting a scheduler in, or removing, another install's container would take over that install's board.
    pgai_emit_error_contract "container_up.container_of_another_root" \
        "$(container_other_root_message "$1")" "$(container_other_root_remedy)"
    # CENSUS-ANCHOR: container-up-other-root-01
    exit 1
}

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
_ORIGINAL_ARGS=("$@")
container_tier_take_args "$@"
set -- ${CONTAINER_TIER_REST_ARGS[@]+"${CONTAINER_TIER_REST_ARGS[@]}"}

IMAGE=""
FLAVOR=""
BUILD_MODE="none"
NAME=""
EXTRA_MOUNTS=()
HEARTBEAT_TIMEOUT="${_DEFAULT_HEARTBEAT_TIMEOUT}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            printf '%s\n' "${_USAGE_TEXT}"
            exit 0
            ;;
        -t|--image-tag)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "$1 requires a value (e.g. $1 pgai-kanban:latest)"
            IMAGE="$2"; shift 2
            ;;
        --image-tag=*)
            IMAGE="${1#--image-tag=}"
            [[ -n "${IMAGE}" ]] || _refuse_usage "--image-tag requires a value (e.g. --image-tag pgai-kanban:latest)"
            shift
            ;;
        --flavor)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "$1 requires a value (e.g. $1 rocky9)"
            FLAVOR="$2"; shift 2
            ;;
        --flavor=*)
            FLAVOR="${1#--flavor=}"
            [[ -n "${FLAVOR}" ]] || _refuse_usage "--flavor requires a value (e.g. --flavor rocky9)"
            shift
            ;;
        --build)
            [[ "${BUILD_MODE}" == "rebuild" ]] || BUILD_MODE="build"
            shift
            ;;
        --rebuild)
            BUILD_MODE="rebuild"; shift
            ;;
        --name)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "--name requires a value (e.g. --name pgai-kanban)"
            NAME="$2"; shift 2
            ;;
        --name=*)
            NAME="${1#--name=}"
            [[ -n "${NAME}" ]] || _refuse_usage "--name requires a value (e.g. --name pgai-kanban)"
            shift
            ;;
        --mount)
            [[ $# -ge 2 ]] || _refuse_usage "--mount requires a value (e.g. --mount /srv/data:/srv/data)"
            EXTRA_MOUNTS+=("$2"); shift 2
            ;;
        --mount=*)
            EXTRA_MOUNTS+=("${1#--mount=}"); shift
            ;;
        --heartbeat-timeout)
            [[ $# -ge 2 ]] || _refuse_usage "--heartbeat-timeout requires a value in whole seconds (e.g. --heartbeat-timeout 120)"
            HEARTBEAT_TIMEOUT="$2"; shift 2
            ;;
        --heartbeat-timeout=*)
            HEARTBEAT_TIMEOUT="${1#--heartbeat-timeout=}"; shift
            ;;
        *)
            _refuse_usage "unknown argument '$1'"
            ;;
    esac
done

if [[ ${#CONTAINER_TIER_IMAGE_REQUEST[@]} -gt 0 ]]; then
    _refuse_usage "--image selects images for the container tier's builds; name the image to run with --image-tag or --flavor (e.g. --flavor rocky9)"
fi
if [[ -n "${FLAVOR}" ]]; then
    [[ -z "${IMAGE}" ]] || _refuse_usage "--flavor ${FLAVOR} is short for --image-tag pgai-kanban:${FLAVOR}; give one or the other, not both"
    [[ "${FLAVOR}" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]] || _refuse_usage "--flavor '${FLAVOR}' is not a flavor name (e.g. --flavor rocky9)"
    IMAGE="pgai-kanban:${FLAVOR}"
fi
if [[ ! "${HEARTBEAT_TIMEOUT}" =~ ^[0-9]+$ ]]; then
    _refuse_usage "--heartbeat-timeout '${HEARTBEAT_TIMEOUT}' is not a whole number of seconds (e.g. --heartbeat-timeout 120)"
fi
HEARTBEAT_TIMEOUT=$((10#${HEARTBEAT_TIMEOUT}))

# ---------------------------------------------------------------------------
# Operator-only: prints SKIPPED and exits 0 inside an agent wake.
# ---------------------------------------------------------------------------
container_tier_require_outside_wake "${_SCRIPT_PATH}" ${_ORIGINAL_ARGS[@]+"${_ORIGINAL_ARGS[@]}"}

# ---------------------------------------------------------------------------
# Cron XOR pseudocron: refuse, before any engine call, while the invoking
# user's crontab carries a wake line of this kanban root (env_bootstrap.sh
# has set PGAI_AGENT_KANBAN_ROOT_PATH from --kanban-root or the
# environment); another root's lines do not count. A missing crontab
# binary, or "no crontab for USER", is a crontab with no wake lines. The
# remedy's grep -E pattern comes from the lifecycle module: this root's
# wake, overwatch-sweep and cleanup job lines, the jobs the container's
# pseudocron runs instead.
# ---------------------------------------------------------------------------
_CRON_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
_crontab_text=""
if command -v crontab >/dev/null 2>&1; then
    _crontab_text="$(crontab -l 2>/dev/null)" || _crontab_text=""
fi
_cron_verb="crontab-wake-lines"
_wake_rc=0
_wake_lines="$(printf '%s\n' "${_crontab_text}" \
    | pp_run_ops "${_MODULE}" crontab-wake-lines --kanban-root "${_CRON_ROOT}" 2>/dev/null)" || _wake_rc=$?
_removal_pattern=""
if [[ "${_wake_rc}" -eq 0 ]]; then
    _cron_verb="crontab-removal-pattern"
    _removal_pattern="$(printf '%s\n' "${_crontab_text}" \
        | pp_run_ops "${_MODULE}" crontab-removal-pattern --kanban-root "${_CRON_ROOT}" 2>/dev/null)" || _wake_rc=$?
    [[ "${_wake_rc}" -ne 0 || -n "${_removal_pattern}" ]] || _wake_rc=1
fi
if [[ "${_wake_rc}" -ne 0 && "${_wake_rc}" -ne 3 ]]; then
    _message="${_SCRIPT_NAME} refused: the host crontab could not be checked for this kanban's wake lines (${_MODULE} ${_cron_verb} exited ${_wake_rc}), so starting a second scheduler cannot be ruled out. Nothing was started."
    _remedy="$(printf 'crontab -l | PYTHONPATH=%q python3 -P -m %s %s --kanban-root %q' \
        "$(pp_pythonpath)" "${_MODULE}" "${_cron_verb}" "${_CRON_ROOT}")"
    # BLOCK-WORTHY: invariant by design -- cron XOR pseudocron cannot be verified, so nothing starts.
    pgai_emit_error_contract "container_up.crontab_check_failed" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: container-up-crontab-check-01
    exit 1
fi
if [[ "${_wake_rc}" -eq 0 ]]; then
    _wake_count=0
    while IFS= read -r _line; do
        [[ -n "${_line}" ]] && _wake_count=$((_wake_count + 1))
    done <<< "${_wake_lines}"
    _backup="${HOME}/crontab-before-container-up.bak"
    # The wake lines are counted, never echoed: a crontab line may carry an
    # operator's environment assignments.
    _message="${_SCRIPT_NAME} refused: the crontab of user ${USER:-$(id -un 2>/dev/null || echo unknown)} carries ${_wake_count} kanban wake line(s) of this kanban root (${_CRON_ROOT}/scripts/wake-batch.sh), so cron already drives this kanban and a container scheduler would be a second heartbeat on the same board (cron XOR pseudocron). Nothing was started. The remedy saves the crontab to ${_backup}, then reinstalls it without this kanban's job lines -- its wake, scripts/overwatch-sweep.sh and scripts/cleanup/ jobs, which the container's pseudocron runs instead -- keeping another kanban root's lines and every other line; run container-up.sh again afterwards. A line it leaves because its variable is also assigned for another kanban root's lines, which grep cannot tell apart, is deleted by hand with crontab -e. A plain upgrade.sh run does not put them back (it changes the crontab only to repair its PATH line); only upgrade.sh --wake-tier small, medium or large or install-crontab.sh reinstalls them."
    # The pattern is single-quoted for the shell, each quote it holds as '\''.
    _quoted_pattern="'${_removal_pattern//\'/\'\\\'\'}'"
    _remedy="$(printf 'crontab -l > %q && crontab -l | grep -Ev %s | crontab -' "${_backup}" "${_quoted_pattern}")"
    # BLOCK-WORTHY: invariant by design -- one board, one scheduler; no override flag.
    pgai_emit_error_contract "container_up.host_cron_wake_lines" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: container-up-host-cron-01
    exit 1
fi

# ---------------------------------------------------------------------------
# Mounts and environment (lib/container_mounts.sh): HOME, the kanban root
# and the temp root (created with mode 700 when absent), mounted at matching
# paths and exported. A missing kanban root or HOME exits 1 and a malformed
# --mount exits 2, each naming the value; a temp root that cannot be created
# exits 1 with the dual-channel container_mounts.temp_root_unavailable.
# ---------------------------------------------------------------------------
container_mounts_assemble "${_SCRIPT_NAME}" \
    "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" "${HOME:-}" ${EXTRA_MOUNTS[@]+"${EXTRA_MOUNTS[@]}"} || exit $?
_KANBAN_ROOT="${CONTAINER_MOUNTS_KANBAN_ROOT}"
_CFG="${_KANBAN_ROOT}/kanban.cfg"

if [[ -z "${NAME}" ]]; then
    NAME="$(read_ini "${_CFG}" docker container_name "${_DEFAULT_NAME}" 2>/dev/null || true)"
    NAME="${NAME:-${_DEFAULT_NAME}}"
fi
if [[ -z "${IMAGE}" ]]; then
    IMAGE="$(read_ini "${_CFG}" docker image "${_DEFAULT_IMAGE}" 2>/dev/null || true)"
    IMAGE="${IMAGE:-${_DEFAULT_IMAGE}}"
fi

# ---------------------------------------------------------------------------
# Resolve the engine (kanban.cfg [docker] docker_exe, default docker).
# ---------------------------------------------------------------------------
_engine_rc=0
ENGINE="$(resolve_docker_exe "${_KANBAN_ROOT}")" || _engine_rc=$?
if [[ "${_engine_rc}" -ne 0 ]]; then
    _configured="$(read_ini "${_CFG}" docker docker_exe "docker" 2>/dev/null || true)"
    _message="${_SCRIPT_NAME} refused: container engine '${_configured:-docker}' (kanban.cfg [docker] docker_exe in ${_CFG}, default docker) is not on PATH. Install it, or set docker_exe to an engine that is. Nothing was started."
    _remedy="command -v docker podman"
    # BLOCK-WORTHY: no engine, so the container cannot be started at all.
    pgai_emit_error_contract "container_up.engine_not_found" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: container-up-engine-not-found-01
    exit 1
fi

_WORK="$(pgai_mktemp_d container-up)"
trap 'rm -rf "${_WORK}"' EXIT
# One docker-use session covers every engine call below (START now, FINISH
# with this script's exit code).
docker_use_session_begin "${_SCRIPT_NAME}" "${IMAGE}"

# ---------------------------------------------------------------------------
# Engine queries
# ---------------------------------------------------------------------------

# _query_scheduler: sets _SCHEDULER_PIDS (comma-separated; empty when none).
_query_scheduler() {
    local out="${_WORK}/ps.out" rc=0 prc=0 parsed
    pgai_docker "${ENGINE}" exec "${NAME}" ps -eo pid=,args= >"${out}" 2>"${_WORK}/ps.err" || rc=$?
    if [[ "${rc}" -ne 0 ]]; then
        _refuse_engine "listing the processes in container '${NAME}' (to find its scheduler)" \
            "$(container_first_line "${_WORK}/ps.err")" "$(printf '%q exec %q ps -eo pid=,args=' "${ENGINE}" "${NAME}")"
    fi
    parsed="$(pp_run_ops "${_MODULE}" scheduler --kanban-root "${_KANBAN_ROOT}" --input "${out}" 2>"${_WORK}/sched.err")" || prc=$?
    if [[ "${prc}" -ne 0 && "${prc}" -ne 3 ]]; then
        _refuse_engine "reading the process table of container '${NAME}'" \
            "$(container_first_line "${_WORK}/sched.err")" "$(printf '%q exec %q ps -eo pid=,args=' "${ENGINE}" "${NAME}")"
    fi
    _SCHEDULER_PIDS="$(container_kv_get pids "${parsed}")"
}

# _scheduler_session_command: echoes the command the pseudocron session
# runs. The scheduler's output (stdout and stderr, and that of the jobs it
# starts, which inherit them) goes through tee to the pane and is appended
# to logs/pseudocron.log, byte for byte what a plain ">> log 2>&1" writes.
# tee ignores SIGHUP, so closing the session after the scheduler has exited
# (container-down.sh does) leaves it copying to the log for a job still
# running instead of breaking that job's output pipe. The session ends with
# the scheduler's exit status, not tee's. bash runs it, whatever the
# container's tmux default-shell is, for PIPESTATUS.
_scheduler_session_command() {
    local pipeline
    pipeline="$(printf 'python3 %q 2>&1 | { trap "" HUP; exec tee -a %q; }; exit "${PIPESTATUS[0]}"' \
        "${_KANBAN_ROOT}/scripts/pseudocron.py" "${_KANBAN_ROOT}/logs/pseudocron.log")"
    # Single-quoted for the session's shell; a quote inside is closed,
    # escaped and reopened.
    local squote="'"
    printf "bash -c '%s'\n" "${pipeline//${squote}/${squote}\\${squote}${squote}}"
}

# _start_scheduler: starts the one pseudocron tmux session; sets _SINCE to
# the start time, before which no heartbeat counts. It is called only when
# no scheduler process runs, yet the session can outlive its scheduler: a
# job the scheduler started keeps tee, and with it the session, open (see
# _scheduler_session_command). A start refused as a duplicate session
# therefore closes that leftover session -- the job runs in a session of
# its own and goes on, still copied to the log -- and starts once more.
_start_scheduler() {
    mkdir -p "${_KANBAN_ROOT}/logs"
    _SINCE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    local command rc=0 krc=0
    command="$(_scheduler_session_command)"
    pgai_docker "${ENGINE}" exec -w "${_KANBAN_ROOT}" "${NAME}" \
        tmux new -d -s "${_SCHEDULER_SESSION}" "${command}" 2>"${_WORK}/tmux.err" || rc=$?
    if [[ "${rc}" -ne 0 ]] && grep -qi "duplicate session" "${_WORK}/tmux.err"; then
        echo "${_SCRIPT_NAME}: closing the tmux session '${_SCHEDULER_SESSION}' its last scheduler left open (a job it started may still run, and goes on)"
        pgai_docker "${ENGINE}" exec "${NAME}" tmux kill-session -t "${_SCHEDULER_SESSION}" \
            >/dev/null 2>"${_WORK}/tmux-kill.err" || krc=$?
        if [[ "${krc}" -ne 0 ]]; then
            _refuse_engine "closing the leftover tmux session '${_SCHEDULER_SESSION}' in container '${NAME}'" \
                "$(container_first_line "${_WORK}/tmux-kill.err")" "$(printf '%q logs %q' "${ENGINE}" "${NAME}")"
        fi
        rc=0
        pgai_docker "${ENGINE}" exec -w "${_KANBAN_ROOT}" "${NAME}" \
            tmux new -d -s "${_SCHEDULER_SESSION}" "${command}" 2>"${_WORK}/tmux.err" || rc=$?
    fi
    if [[ "${rc}" -ne 0 ]]; then
        _refuse_engine "starting the scheduler (tmux session '${_SCHEDULER_SESSION}') in container '${NAME}'" \
            "$(container_first_line "${_WORK}/tmux.err")" "$(printf '%q logs %q' "${ENGINE}" "${NAME}")"
    fi
    echo "${_SCRIPT_NAME}: scheduler started in tmux session '${_SCHEDULER_SESSION}' (log ${_KANBAN_ROOT}/logs/pseudocron.log)"
}

# _confirm_heartbeat: polls the pseudocron log (on the shared kanban root)
# for a heartbeat at or after _SINCE, for at most HEARTBEAT_TIMEOUT seconds.
# Every scheduler of the root appends to that log, so a heartbeat confirms
# the start only while a scheduler of this root runs inside the container;
# one seen without it keeps the wait going.
_confirm_heartbeat() {
    local log="${_KANBAN_ROOT}/logs/pseudocron.log"
    local deadline=$(( $(date +%s) + HEARTBEAT_TIMEOUT )) out rc now wait
    echo "${_SCRIPT_NAME}: waiting up to ${HEARTBEAT_TIMEOUT}s for the scheduler's first heartbeat (it fires on the minute)"
    while :; do
        rc=0
        out="$(pp_run_ops "${_MODULE}" heartbeat --kanban-root "${_KANBAN_ROOT}" --since "${_SINCE}" 2>/dev/null)" || rc=$?
        if [[ "${rc}" -eq 0 ]]; then
            _query_scheduler
            if [[ -n "${_SCHEDULER_PIDS}" ]]; then
                echo "${_SCRIPT_NAME}: heartbeat confirmed at $(container_kv_get last_fired_at "${out}"); container '${NAME}' is up"
                return 0
            fi
        fi
        now="$(date +%s)"
        (( now >= deadline )) && break
        wait=$(( deadline - now ))
        (( wait > _HEARTBEAT_POLL_SECONDS )) && wait="${_HEARTBEAT_POLL_SECONDS}"
        sleep "${wait}"
    done
    local message="${_SCRIPT_NAME}: no scheduler heartbeat (a 'fired (minute=NN)' line in ${log}) appeared within ${HEARTBEAT_TIMEOUT}s of starting the scheduler in container '${NAME}' while a scheduler of this kanban root ran inside the container; a heartbeat counts only then, since every scheduler of the root writes to that log. The container and its tmux session '${_SCHEDULER_SESSION}' are left running: read the log. A fault shows as an 'ERROR pseudocron' line (an unresolved kanban root or a missing pseudocron.cfg), as a 'pseudocron.already_running' error (another scheduler of this root, on the host or in another container, holds its lock: stop it, then run container-up.sh again) or a 'pseudocron.lock_unavailable' error (the scheduler's start was refused), or as '0 jobs loaded' (nothing is scheduled to fire); '0 vars loaded from' is not one, since the installed pseudocron.env sets nothing and the jobs run on the scheduler's own environment. Fix a fault and stop the container, or wait for a later minute."
    local remedy
    remedy="$(printf 'tail -n 20 %q' "${log}")"
    # BLOCK-WORTHY: verification unable to confirm the scheduler runs, so "up" is not claimed.
    pgai_emit_error_contract "container_up.heartbeat_unconfirmed" "${message}" "${remedy}"
    # CENSUS-ANCHOR: container-up-heartbeat-unconfirmed-01
    exit 1
}

# _note_build_not_run: --build and --rebuild apply only when a container is
# started; says so when the container already runs.
_note_build_not_run() {
    [[ "${BUILD_MODE}" == "none" ]] && return 0
    echo "${_SCRIPT_NAME}: note: --${BUILD_MODE} built nothing: container '${NAME}' already runs; it builds only when a container is started (stop it with container-down.sh first)"
}

# ---------------------------------------------------------------------------
# Bring the container up
# ---------------------------------------------------------------------------
echo "${_SCRIPT_NAME}: engine=${ENGINE} container=${NAME} image=${IMAGE} kanban_root=${_KANBAN_ROOT}"

container_query_state
case "${_STATE}" in
    running)
        _query_scheduler
        if [[ -n "${_SCHEDULER_PIDS}" ]]; then
            echo "${_SCRIPT_NAME}: container '${NAME}' is already running (image ${_STATE_IMAGE:-unknown}) with a live scheduler (pid ${_SCHEDULER_PIDS}); nothing started"
            if [[ "${_SCHEDULER_PIDS}" == *,* ]]; then
                echo "${_SCRIPT_NAME}: WARNING: more than one scheduler runs in '${NAME}' (pids ${_SCHEDULER_PIDS}); exactly one may run -- stop the extra ones" >&2
            fi
            # Podman prints a local image as localhost/NAME: one leading
            # "localhost/" is dropped from each name before they are compared.
            if [[ -n "${_STATE_IMAGE}" && "${_STATE_IMAGE#localhost/}" != "${IMAGE#localhost/}" ]]; then
                echo "${_SCRIPT_NAME}: note: it runs ${_STATE_IMAGE}, not ${IMAGE}; stop and remove it first to switch images"
            fi
            _note_build_not_run
            exit 0
        fi
        # A scheduler is started only in a container of a kanban image.
        container_image_require_kanban container_up "${_WORK}/inspect.out" "${_STATE_IMAGE:-unknown}" "${NAME}"
        echo "${_SCRIPT_NAME}: container '${NAME}' is running (image ${_STATE_IMAGE:-unknown}) with no scheduler; starting one"
        _note_build_not_run
        ;;
    *)
        # Present: used as it is. Missing: built under --build, else refused.
        # --rebuild: built either way. A failed build, or an image that is not
        # a kanban image, exits before the rm below.
        container_image_ensure "${BUILD_MODE}" container_up "${_SCRIPT_PATH}" ${_ORIGINAL_ARGS[@]+"${_ORIGINAL_ARGS[@]}"}
        if [[ "${_STATE}" == "stopped" ]]; then
            echo "${_SCRIPT_NAME}: removing stopped container '${NAME}' to recreate it"
            _rm_rc=0
            pgai_docker "${ENGINE}" rm "${NAME}" >/dev/null 2>"${_WORK}/rm.err" || _rm_rc=$?
            if [[ "${_rm_rc}" -ne 0 ]]; then
                _refuse_engine "removing stopped container '${NAME}'" \
                    "$(container_first_line "${_WORK}/rm.err")" "$(printf '%q container inspect %q' "${ENGINE}" "${NAME}")"
            fi
        fi
        _run_rc=0
        # --init: a reaping PID 1 (see the header).
        pgai_docker "${ENGINE}" run -d -i -t --init --name "${NAME}" \
            "${CONTAINER_MOUNTS_ARGS[@]}" "${IMAGE}" >/dev/null 2>"${_WORK}/run.err" || _run_rc=$?
        if [[ "${_run_rc}" -ne 0 ]]; then
            _refuse_engine "running image '${IMAGE}' as container '${NAME}'" \
                "$(container_first_line "${_WORK}/run.err")" "$(printf '%q logs %q' "${ENGINE}" "${NAME}")"
        fi
        container_query_state
        if [[ "${_STATE}" != "running" ]]; then
            _refuse_engine "keeping container '${NAME}' running (it is ${_STATE:-unknown} right after the run; the entrypoint refuses a kanban root that is not an install)" \
                "see the container log" "$(printf '%q logs %q' "${ENGINE}" "${NAME}")"
        fi
        echo "${_SCRIPT_NAME}: container '${NAME}' started from ${IMAGE}"
        ;;
esac

_start_scheduler
_confirm_heartbeat
exit 0
