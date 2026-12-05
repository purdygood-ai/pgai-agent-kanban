#!/usr/bin/env bash
# The greeting names who it greets.
source "$(dirname "$0")/../lib/common.sh"

[[ "$(greet world)" == "info: hello world" ]] || exit 1
