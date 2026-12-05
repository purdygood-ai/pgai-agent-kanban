#!/usr/bin/env bash
# Helpers for the deploy tools.

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}
