#!/usr/bin/env bash
# team/workflows/feature/workflow.sh
#
# Shared-branch workflow plugin for pgai-agent-kanban.
#
# A feature requirement names a shared branch in its ## Source Branch. The
# materializer plans a create-shared-branch ticket first, then the work
# tickets, which branch from the shared branch and merge back into it, then a
# TESTER ticket when ## Test Required is true. There are no CM tickets: no
# release candidate is opened, no tag is made and release-state.md is never
# written. The requirement is closed by the wake's completion census once
# every ticket citing it is finished (finalize = report).
#
# Capabilities (workflow.cfg): version_semantics = semver, git_mode = rw,
# finalize = report, agents = pm,coder,writer,tester.
#
# Hooks
# -----
# wf_git_mode                  "rw": CODER/WRITER tickets get an isolated
#                              read-write worktree of the local dev tree.
# wf_resolve_target_version V  echoes V; refuses an empty argument.
# wf_pre_task / wf_post_task   no-ops: the engine creates and removes the
#                              worktree for git_mode=rw tasks.
# wf_finalize                  "report": the census closes the requirement.
# wf_agents                    the roster, with no CM.
# wf_bundle_source_branch      "main": bundles never target an RC branch; a
#                              feature requirement names its own branch.
# wf_dashboard_render          "git": items render by their git state.

wf_git_mode() {
    echo "rw"
}

wf_resolve_target_version() {
    local version="${1:-}"
    if [[ -z "$version" ]]; then
        echo "feature plugin: wf_resolve_target_version requires a version argument" >&2
        return 1
    fi
    echo "$version"
}

wf_pre_task() {
    # No-op: the engine handles worktree creation for git_mode=rw tasks.
    return 0
}

wf_post_task() {
    # No-op: the engine handles worktree removal for git_mode=rw tasks.
    return 0
}

wf_finalize() {
    echo "report"
}

wf_agents() {
    echo "pm,coder,writer,tester"
}

wf_bundle_source_branch() {
    echo "main"
}

wf_dashboard_render() {
    echo "git"
}
