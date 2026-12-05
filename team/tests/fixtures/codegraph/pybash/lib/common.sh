#!/usr/bin/env bash
# Logging helpers shared by the scripts under bin/.

log_info() {
    printf 'info: %s\n' "$*"
}
# Log a greeting for the name in $1.
greet() {
    log_info "hello $1"
}
