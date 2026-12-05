#!/usr/bin/env bash
# team/scripts/lib/discovery_hold_ends.sh
#
# Discovery's report of when each time-bound hold-back it met ends. Two
# hold-backs run on a clock rather than on an input:
#   - the settle window of an item reset to open (_disc_settle_guard_active,
#     discovery_items.sh): the item is held back until its settle file's
#     time plus [discovery] settle_seconds;
#   - the deferred_max_age_days bound (_disc_deferral_bound_exceeded,
#     discovery_defer.sh): every deferred bug waits until the oldest one is
#     more than that many whole days old.
# Nothing else changes when either ends, so a caller that skips passes
# while its inputs stand still (the wake's idle stamp,
# lib/wake_idle_stamp.sh) must run again by the earliest such end. When
# DISCOVERY_HOLD_ENDS_FILE names a file, each hold-back met appends one
# line to it:
#
#   <end>\t<what>
#
# <end> is the epoch second from which the hold-back no longer holds its
# item back, or the word "unknown" when the pass cannot tell; <what> names
# the bound and the item on one line. With DISCOVERY_HOLD_ENDS_FILE unset
# or empty (pm-agent.sh, a direct caller) nothing is written. The report
# never touches stdout or stderr -- callers capture discovery's stdout as
# bundle content, and discovery's log lines are unchanged by it -- and a
# write that fails is ignored.
#
# SOURCE THIS FILE; do not execute it directly. Sourced by
# discovery_items.sh and discovery_defer.sh.
#
#   _disc_note_hold_end <end> <what>
#       Append "<end>\t<what>" to DISCOVERY_HOLD_ENDS_FILE when it is set.
#       Tabs and newlines in <what> become spaces. Always 0.
#
#   _disc_age_bound_end <date> <max_age_days>
#       Echo the epoch second at which a bug dated <date> (its leading
#       YYYY-MM-DD, as pgai_agent_kanban.discovery.items bug-ages reads it)
#       is first more than <max_age_days> whole days old: 00:00 UTC on the
#       day <max_age_days> + 1 days after <date>. Return 1, echoing
#       nothing, when <date> holds no calendar date or <max_age_days> is
#       not a whole number.

# Guard against double-sourcing.
if declare -F _disc_note_hold_end >/dev/null 2>&1; then
    return 0
fi

_disc_note_hold_end() {
    local end="${1:-unknown}" what="${2:-}"
    [[ -n "${DISCOVERY_HOLD_ENDS_FILE:-}" ]] || return 0
    what="${what//$'\t'/ }"
    what="${what//$'\n'/ }"
    { printf '%s\t%s\n' "$end" "$what" >> "$DISCOVERY_HOLD_ENDS_FILE"; } 2>/dev/null || true
    return 0
}

_disc_age_bound_end() {
    local raw="${1:-}" max_age_days="${2:-}" midnight
    [[ "$max_age_days" =~ ^[0-9]+$ ]] || return 1
    raw="${raw#"${raw%%[![:space:]]*}"}"
    [[ "$raw" =~ ^([0-9]{4}-[0-9]{2}-[0-9]{2}) ]] || return 1
    midnight="$(date -u -d "${BASH_REMATCH[1]}" +%s 2>/dev/null)" || return 1
    [[ "$midnight" =~ ^-?[0-9]+$ ]] || return 1
    echo $(( midnight + (10#$max_age_days + 1) * 86400 ))
}
