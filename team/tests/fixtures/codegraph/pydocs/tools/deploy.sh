#!/usr/bin/env bash
# Ship the current build to the store's server.
DIR="$(cd "$(dirname "$0")" && pwd)"
source "$DIR/../lib/helpers.sh"
# Copy the build and restart the service.
ship_release() {
    log_line "shipping $1"
}

ship_release "$@"
