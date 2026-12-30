#!/usr/bin/env bash
# team/scripts/code-graph.sh
# CLI verb: ask a project's code graph which definitions a part of a name
# matches, where a symbol is defined, what calls
# it, what it calls, what a file defines, which tests reach it and what a
# change touches and which docs mention a symbol, a file or a change; print
# the repo map and the context pack of named symbols and files; report the
# graph's state and the extractors that read the checkout; refresh or
# rebuild it; check its health.
#
# Usage:
#   code-graph.sh --project NAME [--root PATH] SUBCOMMAND [ARG] [--json] [--depth N]
#   code-graph.sh --project NAME [--root PATH] search TEXT [--kind KIND]... [--limit N] [--json]
#   code-graph.sh --project NAME [--root PATH] impact [--changed PATH...] [--base REF]
#                 [--depth N] [--json | --tests-only]
#   code-graph.sh --project NAME [--root PATH] map [--budget-lines N] [--json]
#   code-graph.sh --project NAME [--root PATH] pack [--symbol NAME]... [--file PATH]...
#                 [--budget-lines N] [--json]
#   code-graph.sh --project NAME [--root PATH] docs-for SYMBOL [--json]
#   code-graph.sh --project NAME [--root PATH] docs-for --file PATH [--json]
#   code-graph.sh --project NAME [--root PATH] docs-for --for-changes
#                 [--changed PATH...] [--base REF] [--json]
#   code-graph.sh --project NAME [--root PATH] docs-for --unresolved [--json]
#   code-graph.sh --project NAME health [--no-repair] [--json]
#
#   Subcommands: search TEXT, where SYMBOL, callers SYMBOL, callees SYMBOL, file PATH,
#   tests-for SYMBOL, impact, map, pack, docs-for, status, extractors,
#   refresh, rebuild, health. Flags may come before or after the subcommand. --project falls
#   back to $PGAI_PROJECT_NAME; --root defaults to the project's [project]
#   dev_tree_path. --depth is at least 1 (default 1), except for impact: at
#   least 0, default 2.
#
#   impact's --changed takes one or more paths after the one flag
#   (impact --changed a.py b.py), and so does docs-for --for-changes: the
#   shared argument layer keeps one value per flag, so the paths after the
#   first reach this script as positional words after the subcommand and are
#   handed on as further changed files. A second --changed is refused
#   (exit 2) rather than silently dropping the first. With no --changed,
#   impact and docs-for --for-changes read the changed files from git against
#   --base, default the merge base with the project's RC branch.
#
#   search lists the definitions whose name or qualified name contains every
#   word of TEXT, ASCII letter case ignored, best first: one 'kind
#   qualified_name file:line' line each (the signature after it when the
#   graph has one), then 'more: N not shown' when --limit cut the list, then
#   the coverage line. TEXT is one argument: quote a text of several words
#   (search 'rect area') and it reaches the module intact. --kind KIND keeps
#   only that kind (function, method, class, test, module or script) and may
#   repeat: the shared argument layer keeps one value per flag, so this
#   script collects every occurrence itself, as it does pack's --symbol, and
#   hands each one on. --limit N is the most hits printed, from 1 to 200
#   (default 20). No match exits 4 and prints what where prints for the same
#   text; a blank TEXT, an unknown kind or a limit out of range is the
#   module's refusal (exit 2). --kind and --limit after any other
#   subcommand are refused by the module's parser (exit 2).
#
#   map prints the most-referenced definitions by the rank stored at build
#   time, grouped by file, one 'kind qualified_name file:line' line each (the
#   signature after it when the graph has one), then the coverage line; it
#   reads no source file. --budget-lines N (a whole number of at least 1) is
#   the most lines it prints, the coverage line included; default the
#   project's [codegraph] map_budget_lines when positive, else 200.
#
#   pack prints, for each --symbol NAME and each definition in each --file
#   PATH, its 'kind qualified_name file:line' line and signature, then its
#   doc line and its direct callers, callees and tests, highest rank first;
#   then one 'not indexed:' line naming each name the graph does not hold,
#   then the coverage line. It reads no source file. --budget-lines N caps
#   the whole output, dropping the lowest-ranked entries whole; default the
#   project's [codegraph] pack_budget_lines when positive, else 150. At least
#   one name is required (exit 2); exit 4 when no name is indexed. --symbol
#   and --file may each repeat: the shared argument layer keeps one value per
#   flag, so this script collects every occurrence from the command line
#   itself and hands each one on, none dropped.
#
#   docs-for lists the docs that mention something, in exactly one of four
#   forms: SYMBOL, --file PATH (the file or any definition in it),
#   --for-changes (any changed symbol or file, the change read as impact
#   reads it, plus each unresolved mention of a path the change deleted) and
#   --unresolved (every path a doc names that no file in the checkout has).
#   It prints one 'doc <doc>:<line> <token> -> <kind> <qualified_name>
#   <file>:<line>' line per mention and one 'unresolved <doc>:<line> <path>'
#   line per unresolved mention, then the docs line and the coverage line.
#   No form, or more than one, is the module's refusal (exit 2).
#
#   health checks the project's dev-tree graph (its [project] dev_tree_path;
#   --root is refused, exit 2) with five probes -- built, current, answers,
#   plugins, headroom -- repairs it with at most one refresh and one rebuild
#   within [codegraph] dispatch_build_seconds, and writes the health record,
#   projects/NAME/codegraph/health.json. It prints the verdict line, one line
#   per probe (ok, repaired, failed: <reason>, or not run) and each repair
#   tried; --json prints the record exactly as health.json holds it.
#   --no-repair probes and records only, building nothing. status prints one
#   health line, and carries a health object in --json, read from that record
#   (not checked when there is none); it never runs a probe.
#
# This script parses and validates flags with the shared operator argument
# layer and hands the call to pgai_agent_kanban.codegraph (its __main__)
# through pp_run_ops. Everything else -- the answers, the text and --json
# output, the refusals -- is that module's, and its exit code is this
# script's:
#
#   0  answered (status or extractors reported; refresh or rebuild built the
#      graph; health: healthy, repaired, not applicable or build in progress)
#   2  usage error: an unknown flag (the shared "unknown argument" line), a
#      bad subcommand, argument or project, or no kanban root (search: a
#      blank TEXT, an unknown --kind or a --limit outside 1 to 200)
#   3  the graph is unavailable for this project, or building it failed (the
#      reason is printed); health: degraded; docs-for: also the docs are off or
#      not indexed
#   4  the symbol or file is not indexed (impact: every changed file is not
#      indexed; pack: every symbol and file named is not indexed; search: no
#      definition matches TEXT; docs-for: the SYMBOL or --file is not indexed)
#
# A question on a root with no graph builds it first; status, extractors and
# health --no-repair never build.
# The graph lives in the project's cache, never inside the checkout root.
# Run inside a task (PGAI_TASK_ID and PGAI_TASKS_DIR name an existing task
# folder), each run adds one to its subcommand's count in that task's
# artifacts/codegraph_queries.json; outside a task nothing is written.
# The read-only REST twin is thirteen routes, GET /projects/{name}/codegraph/
# {status,health,search,where,callers,callees,file,tests-for,impact,
# extractors,map,pack,docs-for}: status, search, the questions, impact,
# extractors, map, pack and docs-for return the same JSON --json prints, from
# the same query, search, impact, extractor_listing, repomap, pack and
# docs_for modules; health returns the health record the last
# `health` run wrote and never runs the check. The routes never build, so a
# root with no graph answers not_built.

set -euo pipefail
# No kanban root resolves: the module's own usage exit, not a fourth code.
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh" || exit 2

_CG_LIB_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)/lib"

# shellcheck source=lib/operator_args.sh
source "${_CG_LIB_DIR}/operator_args.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_CG_LIB_DIR}/pp_run_ops.sh"
# shellcheck source=lib/error_contract.sh
source "${_CG_LIB_DIR}/error_contract.sh"

OPERATOR_VALID_FLAGS=(project root json depth changed base tests-only budget-lines symbol file for-changes unresolved
    no-repair kind limit help)

declare -A OPERATOR_FLAG_HELP=(
    [root]="  --root PATH        Checkout root to read (default: the project's [project] dev_tree_path)"
    [json]="  --json             Print the result as JSON (the document the REST twin returns)"
    [depth]="  --depth N          Call levels callers, callees and tests-for walk (default 1);
                     caller levels impact walks (default 2, 0 allowed)"
    [changed]="  --changed PATH...  impact, docs-for --for-changes: the changed files, one or
                     more after the flag"
    [base]="  --base REF         impact, docs-for --for-changes without --changed: diff
                     against REF (default: the merge base with the project's RC
                     branch, else its main branch)"
    [tests-only]="  --tests-only       impact: print only the covering test files, one per line"
    [budget-lines]="  --budget-lines N   map, pack: the most lines to print, the coverage line
                     included (default: the project's [codegraph] map_budget_lines
                     when positive, else 200; pack_budget_lines, else 150)"
    [symbol]="  --symbol NAME      pack: a symbol to pack, by name or qualified name; repeatable"
    [file]="  --file PATH        pack: a file whose definitions to pack (relative to the
                     root); repeatable. docs-for: the docs that mention the file
                     or a definition in it"
    [for-changes]="  --for-changes      docs-for: the docs that mention a changed symbol or file
                     (the change from --changed, else git against --base)"
    [unresolved]="  --unresolved       docs-for: every path a doc names that no file in the
                     checkout has"
    [no-repair]="  --no-repair        health: probe and record only; build nothing"
    [kind]="  --kind KIND        search: keep only this kind (function, method, class, test,
                     module, script); repeatable"
    [limit]="  --limit N          search: the most hits to print, 1 to 200 (default 20)"
)

argparse_reset
operator_args_argparse --value-flags "project root depth changed base budget-lines symbol file kind limit" -- "$@"

if argparse_has help; then
    operator_args_render_help_for_flags "code-graph.sh" \
        "Ask a project's code graph where a symbol is defined, what calls it and what it calls." \
        OPERATOR_VALID_FLAGS \
        "" \
        "Subcommands:" \
        "  search TEXT        The definitions whose name or qualified name contains every" \
        "                     word of TEXT, best first" \
        "  where SYMBOL       Where SYMBOL is defined" \
        "  callers SYMBOL     What calls, sources or invokes SYMBOL, each at its call site" \
        "  callees SYMBOL     What SYMBOL calls, sources or invokes, each at its definition" \
        "  file PATH          The definitions in one file (relative to the root)" \
        "  tests-for SYMBOL   The tests that reach SYMBOL" \
        "  impact             What a change touches: changed symbols, their callers, covering tests" \
        "  map                The repo map: the most-referenced definitions by rank, by file" \
        "  pack               The context pack of each --symbol and --file: definition," \
        "                     doc line, direct callers, callees and tests" \
        "  docs-for           The docs that mention a symbol, a file or a change, in one" \
        "                     of four forms: docs-for SYMBOL, docs-for --file PATH," \
        "                     docs-for --for-changes [--changed PATH...] [--base REF]," \
        "                     docs-for --unresolved" \
        "  status             The graph's state and reason, coverage and size figures, last build" \
        "  extractors         The registered extractors (shipped or project), the extensions each" \
        "                     claims, and the languages present with no extractor" \
        "  refresh            Bring the graph in step with the checkout, re-reading changed files" \
        "  rebuild            Drop the graph and build it again from nothing" \
        "  health             Check the dev-tree graph with five probes, repair it within" \
        "                     the build time box, and record the verdict" \
        "" \
        "A question prints one 'kind name file:line [confidence]' line per hit," \
        "then a coverage line such as 'coverage: python 100% bash 100%'. A question" \
        "on a root with no graph builds it first; status and extractors never build." \
        "" \
        "impact prints three sections, 'changed:', 'callers (depth N):' and 'tests:'," \
        "one hit line each ('not indexed: PATH' for a changed file the graph does" \
        "not read), then the coverage line. With --tests-only it prints only the" \
        "test file paths, nothing when no test covers the change." \
        "" \
        "search prints one 'kind qualified_name file:line' line per hit, the signature" \
        "after it when the graph has one, best first; then 'more: N not shown' when" \
        "--limit cut the list; then the coverage line. Quote a TEXT of several words." \
        "No match prints what where prints for the same text." \
        "" \
        "map prints one 'kind qualified_name file:line' line per definition, the" \
        "signature after it when the graph has one, highest rank first and grouped" \
        "by file, then the coverage line, never more lines than --budget-lines." \
        "" \
        "pack prints, highest rank first, each named symbol's or file definition's" \
        "'kind qualified_name file:line' line and signature, then indented 'doc:'," \
        "'callers:', 'callees:' and 'tests:' lines, and a 'docs:' line naming each" \
        "'<doc>:<line>' that mentions the definition when a doc does; then one" \
        "'not indexed:' line naming each name the graph does not hold, then the" \
        "coverage line. The lowest-ranked entries are dropped whole to stay within" \
        "--budget-lines." \
        "" \
        "docs-for prints one 'doc <doc>:<line> <token> -> <kind> <qualified_name>" \
        "<file>:<line>' line per mention and one 'unresolved <doc>:<line> <path>'" \
        "line per path a doc names that no file has, then the docs line ('docs: N" \
        "files, M mentions, U unresolved') and the coverage line. It takes exactly" \
        "one form; none, or more than one, exits 2." \
        "" \
        "extractors prints one 'extractor:' line per registered extractor, one" \
        "'uncovered:' line per language no extractor reads (with the reason status" \
        "gives it), and one 'plugin failed:' line per project plugin that failed." \
        "" \
        "health prints the verdict line ('health: <verdict>, checked <UTC time>')," \
        "one line per probe (built, current, answers, plugins, headroom: ok," \
        "repaired, 'failed: <reason>' or not run) and one line per repair tried;" \
        "--json prints the health record. It checks the project's dev-tree root only" \
        "(no --root). status prints the same health line read from that record," \
        "'health: not checked' when there is none, and never probes." \
        "" \
        "Exit codes:" \
        "  0  answered (status or extractors reported; refresh or rebuild built the graph;" \
        "     health: healthy, repaired, not applicable or build in progress)" \
        "  2  usage error: an unknown flag, a bad subcommand, argument or project, or no" \
        "     kanban root (search: a blank TEXT, an unknown --kind or a --limit outside 1 to 200)" \
        "  3  the graph is unavailable for this project, or building it failed (the reason is" \
        "     printed); health: degraded; docs-for: also the docs are off or not indexed" \
        "  4  the symbol or file is not indexed (impact: every changed file is not;" \
        "     pack: every name given is not; search: no definition matches TEXT;" \
        "     docs-for: the SYMBOL or --file is not)"
    exit 0
fi

# --- A declared value flag typed without its value goes to the module's
#     parser bare, after the subcommand, which refuses it (exit 2) in its own
#     words; the shared check below would refuse it in its generic ones. ---
for _cg_flag in "${ARGPARSE_MISSING[@]+"${ARGPARSE_MISSING[@]}"}"; do
    if [[ " ${OPERATOR_VALID_FLAGS[*]} " == *" ${_cg_flag} "* ]]; then
        pp_run_ops pgai_agent_kanban.codegraph ${ARGPARSE_POSITIONAL[0]:+"${ARGPARSE_POSITIONAL[0]}"} \
            "--${_cg_flag}" || exit "$?"
        break
    fi
done

operator_args_validate_known "code-graph.sh" OPERATOR_VALID_FLAGS || exit 2

# --- A second --changed would overwrite the first in the shared layer, so a
#     changed file would silently drop out of impact's or docs-for's answer.
#     The words are only counted here (and their values kept for the remedy,
#     the ones after the flag's own value as the further changed paths);
#     parsing is the shared layer's. ---
_cg_changed_flags=0
_cg_changed_given=()
_cg_changed_extra=()
_cg_after_changed=0
for _cg_word in "$@"; do
    [[ "${_cg_word}" == "--" ]] && break
    if ((_cg_after_changed)) && [[ "${_cg_word}" != --* ]]; then
        _cg_changed_given+=("${_cg_word}")
        # The first word after a bare --changed is the shared layer's value
        # of the flag; every word after it is a further changed path.
        if ((_cg_after_changed > 1)); then
            _cg_changed_extra+=("${_cg_word}")
        fi
        _cg_after_changed=2
        continue
    fi
    _cg_after_changed=0
    if [[ "${_cg_word}" == "--changed" ]]; then
        _cg_changed_flags=$((_cg_changed_flags + 1))
        _cg_after_changed=1
    elif [[ "${_cg_word}" == --changed=* ]]; then
        _cg_changed_flags=$((_cg_changed_flags + 1))
        _cg_changed_given+=("${_cg_word#--changed=}")
    fi
done
if ((_cg_changed_flags > 1)); then
    _cg_remedy="$(printf '%q' "${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH}}/scripts/code-graph.sh")"
    _cg_remedy+=" --project $(printf '%q' "$(operator_args_project)")"
    if argparse_has root; then
        _cg_remedy+=" --root $(printf '%q' "$(operator_args_get root)")"
    fi
    if [[ "${ARGPARSE_POSITIONAL[0]:-}" == "docs-for" ]]; then
        _cg_remedy+=" docs-for --for-changes"
    else
        _cg_remedy+=" impact"
    fi
    _cg_remedy+=" --changed$(printf ' %q' "${_cg_changed_given[@]}")"
    # BLOCK-WORTHY (docs/blocking-site-census.md): answering would leave out
    # every changed file but the last --changed, so impact would list fewer
    # changed symbols, callers and covering tests than the change has, and
    # docs-for --for-changes fewer of the docs that mention it.
    pgai_emit_error_contract "codegraph_cli.changed_repeated" \
        "code-graph.sh: --changed is given ${_cg_changed_flags} times; give every changed file after one --changed" \
        "${_cg_remedy}"
    # CENSUS-ANCHOR: code-graph-01
    exit 2
fi

# --- pack's --symbol and --file and search's --kind may repeat, but the shared
#     layer keeps only the last value of each, so every occurrence is collected
#     here, in order, and handed on as its own flag. A flag with no value (at
#     the end, or before another flag) is handed on bare, so the module's
#     parser refuses it. ---
_cg_names=()
_cg_name_flag=""
for _cg_word in "$@"; do
    [[ "${_cg_word}" == "--" ]] && break
    if [[ -n "${_cg_name_flag}" ]]; then
        if [[ "${_cg_word}" != --* ]]; then
            _cg_names+=("${_cg_name_flag}" "${_cg_word}")
            _cg_name_flag=""
            continue
        fi
        _cg_names+=("${_cg_name_flag}")
        _cg_name_flag=""
    fi
    case "${_cg_word}" in
        --symbol | --file | --kind) _cg_name_flag="${_cg_word}" ;;
        --symbol=* | --file=* | --kind=*) _cg_names+=("${_cg_word%%=*}" "${_cg_word#*=}") ;;
    esac
done
if [[ -n "${_cg_name_flag}" ]]; then
    _cg_names+=("${_cg_name_flag}")
fi

# --- Rebuild the module's argv: the subcommand and its argument first, then
#     the flags. A declared value flag given without a value is passed on bare
#     so the module's parser refuses it (exit 2) in its own words. ---
_cg_flags=()
_cg_changed=()
_cg_project="$(operator_args_project)"
if [[ -n "${_cg_project}" ]]; then
    _cg_flags+=(--project "${_cg_project}")
fi
for _cg_flag in root depth base budget-lines limit; do
    if argparse_has "${_cg_flag}"; then
        _cg_flags+=("--${_cg_flag}" "$(operator_args_get "${_cg_flag}")")
    elif argparse_missing "${_cg_flag}"; then
        _cg_flags+=("--${_cg_flag}")
    fi
done
if argparse_missing project; then
    _cg_flags+=(--project)
fi
if argparse_has json; then
    _cg_flags+=(--json)
fi
if argparse_has tests-only; then
    _cg_flags+=(--tests-only)
fi
if argparse_has no-repair; then
    _cg_flags+=(--no-repair)
fi
if argparse_has for-changes; then
    _cg_flags+=(--for-changes)
fi
if argparse_has unresolved; then
    _cg_flags+=(--unresolved)
fi
if argparse_has changed; then
    _cg_changed=(--changed "$(operator_args_get changed)")
elif argparse_missing changed; then
    _cg_changed=(--changed)
fi

_cg_subcommand="${ARGPARSE_POSITIONAL[0]:-}"
_cg_rest=("${ARGPARSE_POSITIONAL[@]:1}")
# impact's further changed paths are the words after the subcommand, so they
# follow --changed. docs-for's words after the subcommand are its SYMBOL and
# the further changed paths of --for-changes: the paths follow --changed and
# the rest go ahead of it, so the module's parser reads each as it was
# given. Any other subcommand gets --changed after its argument, where the
# module's parser refuses it. pack's and docs-for's --file, pack's --symbol
# and search's --kind go after the subcommand too; anywhere else the
# module's parser refuses them.
if [[ "${_cg_subcommand}" == "impact" ]]; then
    _cg_rest=("${_cg_changed[@]}" "${_cg_rest[@]}")
elif [[ "${_cg_subcommand}" == "docs-for" ]]; then
    _cg_subject=()
    _cg_extra_at=0
    for _cg_word in "${_cg_rest[@]}"; do
        if ((_cg_extra_at < ${#_cg_changed_extra[@]})) &&
            [[ "${_cg_word}" == "${_cg_changed_extra[_cg_extra_at]}" ]]; then
            _cg_extra_at=$((_cg_extra_at + 1))
        else
            _cg_subject+=("${_cg_word}")
        fi
    done
    _cg_rest=("${_cg_subject[@]}" "${_cg_changed[@]}" "${_cg_changed_extra[@]}")
else
    _cg_rest+=("${_cg_changed[@]}")
fi
_cg_rest+=("${_cg_names[@]}")

_cg_rc=0
case "${_cg_subcommand}" in
    status)
        # The status answer is query.status, the function GET
        # /projects/{name}/codegraph/status calls in process.
        pp_run_ops pgai_agent_kanban.codegraph status "${_cg_rest[@]}" "${_cg_flags[@]}" || _cg_rc=$?
        ;;
    health)
        # The check is pgai_agent_kanban.codegraph.health.check on the
        # project's dev-tree root; --json prints the record it writes to
        # health.json unchanged. Any other subcommand refuses --no-repair.
        pp_run_ops pgai_agent_kanban.codegraph health "${_cg_rest[@]}" "${_cg_flags[@]}" || _cg_rc=$?
        ;;
    extractors)
        # The listing is extractor_listing.list_extractors, read from the
        # registry and the root, never the graph; --json prints it unchanged.
        pp_run_ops pgai_agent_kanban.codegraph extractors "${_cg_rest[@]}" "${_cg_flags[@]}" || _cg_rc=$?
        ;;
    "")
        # No subcommand: the module's parser names what is missing (exit 2).
        pp_run_ops pgai_agent_kanban.codegraph "${_cg_flags[@]}" || _cg_rc=$?
        ;;
    *)
        pp_run_ops pgai_agent_kanban.codegraph "${_cg_subcommand}" "${_cg_rest[@]}" "${_cg_flags[@]}" || _cg_rc=$?
        ;;
esac
exit "${_cg_rc}"
