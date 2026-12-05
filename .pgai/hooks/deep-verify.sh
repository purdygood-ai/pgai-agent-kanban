#!/usr/bin/env bash
# .pgai/hooks/deep-verify.sh
#
# This repository's deep-verify hook. deep-verify.sh runs it when the
# project's project.cfg sets allow_in_repo_hooks = true under [hooks], with
# the checkout under test as its working directory. It runs that checkout's
# team/scripts/harness/deep-verify-hook.sh with every argument unchanged and
# exits with its exit code; the options and result lines are the harness's
# (team/scripts/harness/deep-verify-hook.sh --help).
#
# The harness is found from the working directory, never from this file's
# own location: the hook resolver may run a copy of this file read from a
# branch and kept outside the checkout.
exec bash "${PWD}/team/scripts/harness/deep-verify-hook.sh" "$@"
