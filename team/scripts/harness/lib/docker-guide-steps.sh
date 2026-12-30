#!/usr/bin/env bash
# team/scripts/harness/lib/docker-guide-steps.sh
#
# How strangers-path-check.sh adapts and judges the docs/docker.md steps it
# runs. Pure text helpers: no engine, no tmux, no kanban root, so the fast
# unit suite exercises them without operator authorization.
#
# Public functions
# ----------------
#   docker_guide_test_repository <run_id>
#       Echoes pgai-strangers-path-test-<run_id>, the image repository one
#       harness run builds into: never pgai-kanban, the repository an
#       operator's own docker/build.sh tags, and different for every run,
#       so no image that was on the machine before the run is retagged.
#       <run_id> is lowercase letters, digits and '-' (the caller's choice).
#
#   docker_guide_flavor_build_command <doc_command> <flavor> <engine> <repository>
#       Echoes the documented build command (docs/docker.md Step 3,
#       `docker/build.sh debian`) with <flavor> in place of debian and
#       `--engine <engine> --repository <repository> --tag <flavor>`
#       appended, so the build uses the engine the harness probed and is
#       tagged <repository>:<flavor> alone (build.sh adds no second tag when
#       the tag equals the flavor). Appended last, these override the same
#       options anywhere earlier in the documented command. Returns 1
#       (nothing echoed) when <doc_command> does not run
#       `docker/build.sh FLAVOR`: the harness cannot tell which image such a
#       command builds. Returns 2 with a message on stderr when <repository>
#       is empty: a build without it would replace the operator's
#       pgai-kanban:<flavor> and pgai-kanban:latest.
#
#   docker_guide_flavor_image_tag <flavor> <repository>
#       Echoes <repository>:<flavor>, the one tag the build command above
#       produces.
#
#   docker_guide_heartbeat_fault <pseudocron_log>
#       Reads a pseudocron log the way docs/docker.md Step 8 says to.
#       Returns 1 (nothing echoed) when the log is healthy: both startup
#       banner lines present and no fault the guide names. A vars count of
#       0 is healthy -- a fresh install's pseudocron.env sets nothing.
#       Returns 0 on a fault and echoes one line, "<doc_text>\t<reason>",
#       where <doc_text> is the guide's own wording for that fault (for
#       docker_guide_doc_line) and <reason> describes it. The faults: no
#       log file, an `ERROR pseudocron` line, a missing banner line, and
#       `0 jobs loaded`.
#
#   docker_guide_doc_line <doc_file> <after_line> <doc_text>
#       Echoes the number of the first line after <after_line> in
#       <doc_file> containing <doc_text> (a fixed string), else
#       <after_line> itself, so a citation always names a real line.

# docker_guide_test_repository <run_id>
docker_guide_test_repository() {
  printf 'pgai-strangers-path-test-%s\n' "$1"
}

# docker_guide_flavor_build_command <doc_command> <flavor> <engine> <repository>
docker_guide_flavor_build_command() {
  local doc_command="$1" flavor="$2" engine="$3" repository="${4:-}"
  local build_re='^(.*docker/build\.sh)[[:space:]]+([A-Za-z0-9][A-Za-z0-9._-]*)(.*)$'
  if [[ ! "$doc_command" =~ $build_re ]]; then
    return 1
  fi
  if [[ -z "$repository" ]]; then
    echo "docker_guide_flavor_build_command: no test repository given; the build would replace the operator's pgai-kanban:${flavor} and pgai-kanban:latest" >&2
    return 2
  fi
  printf '%s %s%s --engine %s --repository %s --tag %s\n' \
    "${BASH_REMATCH[1]}" "$flavor" "${BASH_REMATCH[3]}" "$engine" "$repository" "$flavor"
}

# docker_guide_flavor_image_tag <flavor> <repository>
docker_guide_flavor_image_tag() {
  printf '%s:%s\n' "$2" "$1"
}

# docker_guide_heartbeat_fault <pseudocron_log>
docker_guide_heartbeat_fault() {
  local log_file="$1" error_line
  if [[ ! -f "$log_file" ]]; then
    printf '%s\t%s\n' "vars loaded" "pseudocron.log was never written, so the scheduler printed no startup banner lines"
    return 0
  fi
  error_line="$(grep -m1 'ERROR pseudocron' "$log_file" 2>/dev/null || true)"
  if [[ -n "$error_line" ]]; then
    printf '%s\t%s\n' "ERROR pseudocron" "pseudocron logged '${error_line}': the scheduler could not resolve the kanban root or find pseudocron.cfg, and exited"
    return 0
  fi
  if ! grep -q 'jobs loaded' "$log_file" || ! grep -q 'vars loaded' "$log_file"; then
    printf '%s\t%s\n' "vars loaded" "pseudocron.log does not hold both documented startup banner lines ('jobs loaded', 'vars loaded')"
    return 0
  fi
  if grep -Eq '(^|[^0-9])0 jobs loaded' "$log_file"; then
    printf '%s\t%s\n' "0 jobs loaded" "pseudocron reported 0 jobs loaded: pseudocron.cfg schedules nothing, so nothing fires"
    return 0
  fi
  return 1
}

# docker_guide_doc_line <doc_file> <after_line> <doc_text>
docker_guide_doc_line() {
  local doc_file="$1" after_line="$2" doc_text="$3" found
  found="$(awk -v after="$after_line" -v text="$doc_text" \
    'NR > after && index($0, text) { print NR; exit }' "$doc_file" 2>/dev/null || true)"
  printf '%s\n' "${found:-$after_line}"
}
