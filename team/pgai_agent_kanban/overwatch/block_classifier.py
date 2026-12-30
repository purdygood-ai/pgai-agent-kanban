"""
block_classifier.py — decide what OVERWATCH's block triage may do about a
blocked task, from its ``## Block Record`` and a YAML table.

The table (``block-classifier.yaml`` next to this module; its header
documents the row shape in full) maps each Block Record ``reason_code`` to a
row::

    reason_code -> {action, max_attempts, cooldown_s, backoff,
                    verification, preconditions, decision}

plus the optional ``params``, ``cooldown_before_first`` and ``otherwise``.
A row's action is one of ``ROW_ACTIONS``: ``requeue_owner``,
``prune_worktree_then_requeue``, ``recompute_gate``,
``defer_to_resolution_stage`` or ``run_allowlisted_verb``. A row whose block
triage has no step of its own carries ``decision`` alone (a decision-only
row); it classifies as ``escalate``.

Every row carries a ``decision`` (:class:`RowDecision`): what resolves the
block once triage itself has nothing (more) to do — one of ``DECISION_VERBS``
(an existing operator write) used at most ``budget`` times on one task, then
an operator-inbox question. The decision's optional ``cases`` give that
question and its answer per Block Record evidence value: the first case whose
``key=value`` the record's evidence carries replaces them
(:meth:`RowDecision.texts_for`). ``escalate`` is never a decision and never a row
action; it is only the classifier's verdict that triage takes no step, which
:mod:`pgai_agent_kanban.overwatch.decide` turns into the row's decision.

This module only decides. It reads the record, the caller's facts and the
table, and returns a :class:`Decision`; it runs no git command, writes no
file and changes no task state. Acting on a decision (backups, evidence
snapshots, the requeue, bumping ``attempts`` and recording
``cooldown_until``) is the triage executor's job.

Decision order
--------------
:func:`decide` checks, in this order, and the first that applies wins:

1. no record, an unknown ``owner_role``, or an ``evidence`` line that is
   neither ``none`` nor ``key=value`` pairs           -> ``escalate``
2. an absent ``reason_code``, or one with no row      -> ``escalate``
3. a decision-only row (no triage step)               -> ``escalate``,
   unless the table's pipeline ladder names the record's ``owner_role``:
   the ladder then stands in for the row's triage step and keys, and
   steps 4-7 read it
4. ``attempts`` >= the row's ``max_attempts``          -> ``escalate``
   (a ``stage`` ceiling is the resolution stage's to enforce)
5. now < ``cooldown_until``                            -> ``not_yet``
6. a ``cooldown_before_first`` row seen for the first time
   (attempts 0, no cooldown_until)                     -> ``not_yet``,
   with the window end for the executor to record
7. the row's preconditions all hold                    -> the row's action;
   else each ``otherwise`` in turn; else              -> ``escalate``

:func:`classify` wraps :func:`decide` so that every failure upstream of it
also fails closed: a table that does not load or validate, and a status.md
text whose record does not parse, each decide ``escalate``.

Pipeline ladder
---------------
The table's optional ``pipeline_ladder`` (:class:`PipelineLadder`) names
the owner roles a release cannot carry on without (PM, TESTER and CM in the
shipped table). A block one of them holds on a decision-only row is
decided as if the row were a ``requeue_owner`` row with the ladder's note,
``max_attempts``, cool-down and backoff, no verification and no
preconditions, keeping the row's own ``decision``: the owner is requeued
until the attempts are spent, and only then does the row's decision apply.
Every decision made on the ladder carries ``pipeline_ladder`` true, so the
triage executor can pick its handler. A row with an action of its own is
never laddered, whatever the role (``ship_policy_halt`` still defers to the
resolution stage), and a role the ladder does not name takes the row as
written.

Preconditions
-------------
Facts come from the caller as a ``{name: bool}`` mapping (read-only git and
task-graph reads are the caller's). A fact the caller did not supply, or
supplied as anything but a bool, is unmet. Three are read from the record
itself instead:

    owner_is_coder_or_writer   the record's owner_role is CODER or WRITER
                               (the caller's value is ignored)
    action_args_valid          the evidence names an allowlisted verb with
                               typed arguments that validate (the caller's
                               value is ignored)
    branch_ancestor_of_source  the caller's value when it gives one, else the
                               evidence's ``merged=yes``

The same mapping may carry string values that fill ``{key}`` placeholders in
a row's ``note`` (before the record's evidence values; ``unknown`` when
neither has the key).

Usage (CLI):
    python3 -m pgai_agent_kanban.overwatch.block_classifier classify \\
        STATUS_FILE [--facts JSON_FILE] [--now ISO] [--table YAML_FILE]

Prints the decision as JSON and exits 0, whatever was decided — escalate is
a decision, not an error. Usage errors exit 2.

Usage (import):
    from pgai_agent_kanban.overwatch.block_classifier import (
        ESCALATE, NOT_YET, Decision, classify, classify_status_file, decide,
        load_table,
    )
    decision = classify_status_file(status_file, facts={"merge_tree_clean": True})
    if decision.action == ESCALATE:
        ...  # leave blocked; decision.why / decision.detail name the cause
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import pathlib
import re
import sys
from pathlib import Path
from typing import Any
from collections.abc import Mapping

import yaml

# Run by file path (``python3 .../block_classifier.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package imports below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# imports resolve from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.timeutil import format_iso, try_parse_iso  # noqa: E402
from pgai_agent_kanban.overwatch.block_record import (  # noqa: E402
    NONE_VALUE,
    OWNER_ROLES,
    REASON_CODES,
    RESUME_MODES,
    ActionArgsError,
    BlockRecord,
    BlockRecordError,
    format_action_args,
    parse_action_args,
    parse_evidence,
    read_action_args,
    read_block_record,
)

# ---------------------------------------------------------------------------
# Vocabularies
# ---------------------------------------------------------------------------

ESCALATE = "escalate"

#: The actions a table row may prescribe.
ACTIONS: tuple[str, ...] = (
    "requeue_owner",
    "prune_worktree_then_requeue",
    "recompute_gate",
    "defer_to_resolution_stage",
    "run_allowlisted_verb",
    ESCALATE,
)

#: The actions a table row (or an ``otherwise`` step) may declare: every
#: action but ``escalate``. A row with no triage step omits ``action``.
ROW_ACTIONS: tuple[str, ...] = tuple(action for action in ACTIONS if action != ESCALATE)

#: Actions that close a task rather than return it to its owner: the
#: requeue budget (``[overwatch] requeue_budget``) never refuses them and
#: never counts them.
REQUEUE_FREE_ACTIONS: tuple[str, ...] = ("recompute_gate",)

#: The operator write a row's decision may name: return the task to BACKLOG
#: with Needs Human cleared (the status-writer tool's
#: ``--state BACKLOG --needs-human no``).
DECISION_VERB_RESET_TO_BACKLOG = "reset-to-backlog"

#: Verbs a row's ``decision`` may name — existing operator writes on one task.
DECISION_VERBS: tuple[str, ...] = (DECISION_VERB_RESET_TO_BACKLOG,)

#: The decision for a task inside its cool-down window: take no action now.
#: Never a table action — load_table() refuses a row that declares it.
NOT_YET = "not_yet"

#: ``max_attempts`` value meaning the resolution stage's own ceiling applies.
STAGE_CEILING = "stage"

#: Checks a row may name for the next terminal outcome to pass.
VERIFICATIONS: tuple[str, ...] = (
    "next_outcome_not_timeout",
    "zero_progress_not_readvanced",
    "gate_passes",
    "next_create_succeeds",
    "stage_decision_event",
    "rerun_reports_no_changes",
)

#: Facts a row may require before its action is taken.
PRECONDITIONS: tuple[str, ...] = (
    "branch_ancestor_of_source",
    "merge_tree_clean",
    "owner_is_coder_or_writer",
    "worktree_residue_in_base",
    "residue_holds_no_unique_commits",
    "source_branch_exists",
    "action_args_valid",
    "action_targets_verified",
)

#: Evidence a requeue_owner action saves under artifacts/block-evidence/ first.
SNAPSHOTS: tuple[str, ...] = ("commits_ahead", "dirty_patch")

#: Owner roles whose work a merge-only requeue can finish.
_MERGING_ROLES = ("CODER", "WRITER")

#: Params each action accepts, and which of them it requires.
_ACTION_PARAMS: dict[str, tuple[frozenset, frozenset]] = {
    "requeue_owner": (
        frozenset({"note", "resume", "snapshot", "reset_zero_progress"}),
        frozenset({"note"}),
    ),
    "prune_worktree_then_requeue": (frozenset({"note", "resume"}), frozenset({"note"})),
    "run_allowlisted_verb": (frozenset({"note", "resume"}), frozenset({"note"})),
    "recompute_gate": (frozenset(), frozenset()),
    "defer_to_resolution_stage": (frozenset(), frozenset()),
    ESCALATE: (frozenset(), frozenset()),
}

_ROW_REQUIRED_KEYS = frozenset({"action", "max_attempts", "cooldown_s", "backoff", "verification", "preconditions"})
#: Required on every row; checked by _validate_rule itself, so a row with an
#: action passes it to _validate_step as an accepted key.
_DECISION_KEY = "decision"
_DECISION_REQUIRED_KEYS = frozenset({"inbox", "answer"})
_DECISION_OPTIONAL_KEYS = frozenset({"verb", "budget", "cases"})
_CASE_KEYS = frozenset({"inbox", "answer"})
#: A case key: an evidence key (an identifier), ``=``, and the value it names.
_CASE_KEY_RE = re.compile(r"^\s*([A-Za-z0-9_][A-Za-z0-9_.-]*)\s*=\s*(\S+)\s*$")
#: Uses of a decision verb on one task when the row names no ``budget``.
DEFAULT_DECISION_BUDGET = 1
_ROW_OPTIONAL_KEYS = frozenset({"params", "cooldown_before_first", "otherwise", "decision"})
_STEP_REQUIRED_KEYS = frozenset({"action", "preconditions"})
_STEP_OPTIONAL_KEYS = frozenset({"params", "otherwise"})
_BACKOFF_KEYS = frozenset({"factor", "cap_s"})
_TOP_LEVEL_KEY = "reason_codes"
#: The optional top-level key holding the pipeline ladder.
PIPELINE_LADDER_KEY = "pipeline_ladder"
_PIPELINE_LADDER_KEYS = frozenset({"roles", "note", "max_attempts", "cooldown_s", "backoff", "cooldown_before_first"})
#: The action every pipeline-ladder step takes.
PIPELINE_LADDER_ACTION = "requeue_owner"

#: Placeholder a note gets for a key neither the facts nor the evidence carry.
UNKNOWN_VALUE = "unknown"

_NOTE_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

# Stable keys naming why a decision came out as it did.
WHY_TABLE_INVALID = "block-classifier.table-invalid"
WHY_RECORD_ABSENT = "block-classifier.record-absent"
WHY_RECORD_UNREADABLE = "block-classifier.record-unreadable"
WHY_FACTS_UNREADABLE = "block-classifier.facts-unreadable"
WHY_OWNER_UNKNOWN = "block-classifier.owner-role-unknown"
WHY_EVIDENCE_UNPARSEABLE = "block-classifier.evidence-unparseable"
WHY_REASON_ABSENT = "block-classifier.reason-code-absent"
WHY_REASON_UNKNOWN = "block-classifier.reason-code-unknown"
WHY_ALWAYS_HUMAN = "block-classifier.always-human"
WHY_ATTEMPTS_EXHAUSTED = "block-classifier.attempts-exhausted"
WHY_COOLING_DOWN = "block-classifier.cooling-down"
WHY_FIRST_COOLDOWN = "block-classifier.first-cooldown"
WHY_PRECONDITION_UNMET = "block-classifier.precondition-unmet"
WHY_ROW_MATCHED = "block-classifier.row-matched"


class TableError(ValueError):
    """The classifier table is missing, unreadable or fails validation.

    The message names the file and every fault found in it.
    """


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Backoff:
    """Window growth: before attempt k+1 the window is min(base * factor**k, cap_s)."""

    factor: float
    cap_s: int


@dataclasses.dataclass(frozen=True)
class Step:
    """One action a row may take, the facts it needs, and the fallback step."""

    action: str
    params: Mapping[str, Any]
    preconditions: tuple[str, ...]
    otherwise: Step | None = None


@dataclasses.dataclass(frozen=True)
class DecisionCase:
    """The question and answer a decision asks when the Block Record's
    evidence carries ``key=value`` (key normalised, value matched without
    regard to case)."""

    key: str
    value: str
    inbox: str
    answer: str


@dataclasses.dataclass(frozen=True)
class RowDecision:
    """What resolves a block once triage has no step (left) to take.

    Fields:
        inbox   the operator-inbox question asked when no verb applies or the
                verb's budget is spent; ``{key}`` placeholders are filled by
                :mod:`pgai_agent_kanban.overwatch.decide`.
        answer  what the human does to answer it (the first step; decide
                adds the runnable return-to-BACKLOG and close commands).
        verb    one of DECISION_VERBS, tried first; None for inbox only.
        budget  times the verb may be used on one task (0 without a verb).
        cases   per-evidence questions, in table order (see :meth:`texts_for`).
    """

    inbox: str
    answer: str
    verb: str | None = None
    budget: int = 0
    cases: tuple[DecisionCase, ...] = ()

    def texts_for(self, evidence: Mapping[str, str]) -> tuple[str, str]:
        """The ``(inbox, answer)`` templates for a record with *evidence*.

        *evidence* is the record's parsed evidence (``parse_evidence``). The
        first case whose key the evidence carries with the case's value wins;
        with none, the decision's own question and answer.
        """
        for case in self.cases:
            if evidence.get(case.key, "").strip().lower() == case.value:
                return case.inbox, case.answer
        return self.inbox, self.answer


@dataclasses.dataclass(frozen=True)
class Rule:
    """One validated table row; ``decision`` is None only for a hand-built Rule."""

    reason_code: str
    step: Step
    max_attempts: int | str
    cooldown_s: int
    backoff: Backoff | None
    verification: str | None
    cooldown_before_first: bool = False
    decision: RowDecision | None = None
    #: True for the stand-in a pipeline ladder makes of a decision-only row.
    pipeline_ladder: bool = False

    @property
    def has_triage_step(self) -> bool:
        """False for a decision-only row: triage takes no step of its own."""
        return self.step.action != ESCALATE

    @property
    def action(self) -> str:
        """The row's primary action."""
        return self.step.action

    def window_s(self, completed_attempts: int) -> int:
        """Seconds of cool-down before attempt ``completed_attempts + 1``."""
        if self.backoff is None:
            return self.cooldown_s
        grown = self.cooldown_s * (self.backoff.factor**completed_attempts)
        return int(min(grown, self.backoff.cap_s))


@dataclasses.dataclass(frozen=True)
class PipelineLadder:
    """The requeue ladder put in front of a decision-only row for ``roles``.

    Fields mirror a row's triage keys (see the table's header); the step is
    always ``requeue_owner`` with ``note``, no verification and no
    preconditions.
    """

    roles: tuple[str, ...]
    note: str
    max_attempts: int
    cooldown_s: int
    backoff: Backoff | None
    cooldown_before_first: bool

    def applies_to(self, rule: Rule, owner_role: str) -> bool:
        """True when *rule* is a decision-only row and *owner_role* is laddered."""
        return not rule.has_triage_step and owner_role in self.roles

    def rule_for(self, rule: Rule) -> Rule:
        """The stand-in for decision-only *rule*: the ladder's step and keys,
        the row's own reason_code and decision."""
        return Rule(
            reason_code=rule.reason_code,
            step=Step(action=PIPELINE_LADDER_ACTION, params={"note": self.note}, preconditions=()),
            max_attempts=self.max_attempts,
            cooldown_s=self.cooldown_s,
            backoff=self.backoff,
            verification=None,
            cooldown_before_first=self.cooldown_before_first,
            decision=rule.decision,
            pipeline_ladder=True,
        )


@dataclasses.dataclass(frozen=True)
class ClassifierTable:
    """A validated table: ``rules`` keyed by reason_code, where it came from,
    and the pipeline ladder (None when the table declares none)."""

    path: str
    rules: Mapping[str, Rule]
    pipeline_ladder: PipelineLadder | None = None


def default_table_path() -> str:
    """Path to the shipped table, next to this module."""
    return str(Path(__file__).resolve().with_name("block-classifier.yaml"))


class _UniqueKeyLoader(yaml.SafeLoader):
    """A safe YAML loader that refuses a mapping repeating a key."""


def _construct_unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    loader.flatten_mapping(node)
    seen: set = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping", node.start_mark, f"found duplicate key {key!r}", key_node.start_mark
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def _is_none(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() == NONE_VALUE)


def _is_whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _validate_params(where: str, action: str, raw: Any, problems: list) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        problems.append(f"{where}: params must be a mapping, got {type(raw).__name__}")
        return {}
    allowed, required = _ACTION_PARAMS[action]
    for key in sorted(set(raw) - allowed):
        problems.append(
            f"{where}: {action} takes no param {key!r}"
            + (f" (accepted: {', '.join(sorted(allowed))})" if allowed else "")
        )
    for key in sorted(required - set(raw)):
        problems.append(f"{where}: {action} requires param {key!r}")
    params: dict = {}
    note = raw.get("note")
    if "note" in raw:
        if not isinstance(note, str) or not note.strip():
            problems.append(f"{where}: param 'note' must be non-empty text")
        else:
            params["note"] = note.strip()
    if "resume" in raw:
        resume = str(raw["resume"]).strip().lower()
        if resume not in RESUME_MODES:
            problems.append(f"{where}: param 'resume' {raw['resume']!r} is not one of {'|'.join(RESUME_MODES)}")
        else:
            params["resume"] = resume
    if "snapshot" in raw:
        snapshot = raw["snapshot"]
        if not isinstance(snapshot, list) or not all(isinstance(s, str) for s in snapshot):
            problems.append(f"{where}: param 'snapshot' must be a list of names")
        else:
            unknown = [s for s in snapshot if s not in SNAPSHOTS]
            if unknown:
                problems.append(
                    f"{where}: param 'snapshot' names unknown evidence {', '.join(unknown)} "
                    f"(accepted: {', '.join(SNAPSHOTS)})"
                )
            params["snapshot"] = tuple(snapshot)
    if "reset_zero_progress" in raw:
        if not isinstance(raw["reset_zero_progress"], bool):
            problems.append(f"{where}: param 'reset_zero_progress' must be true or false")
        else:
            params["reset_zero_progress"] = raw["reset_zero_progress"]
    return params


def _validate_preconditions(where: str, raw: Any, problems: list) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
        problems.append(f"{where}: preconditions must be a list of names (may be empty)")
        return ()
    unknown = [p for p in raw if p not in PRECONDITIONS]
    if unknown:
        problems.append(f"{where}: unknown precondition(s) {', '.join(unknown)} (accepted: {', '.join(PRECONDITIONS)})")
    if len(set(raw)) != len(raw):
        problems.append(f"{where}: preconditions repeat a name")
    return tuple(raw)


def _validate_step(where: str, raw: Mapping, required: frozenset, optional: frozenset, problems: list) -> Step:
    """Validate the action/params/preconditions/otherwise part of a row or fallback."""
    keys = set(raw)
    missing = required - keys
    extra = keys - required - optional
    if missing:
        problems.append(f"{where}: missing key(s) {', '.join(sorted(missing))}")
    if extra:
        problems.append(
            f"{where}: unrecognized key(s) {', '.join(sorted(extra))} "
            f"(accepted: {', '.join(sorted(required | optional))})"
        )
    action = raw.get("action")
    if action == ESCALATE:
        problems.append(
            f"{where}: {ESCALATE!r} is not a row action — a row whose block triage has no step omits "
            f"'action' and carries only its decision"
        )
    elif action not in ROW_ACTIONS:
        problems.append(f"{where}: action {action!r} is not one of {', '.join(ROW_ACTIONS)}")
    if action not in ROW_ACTIONS:
        action = ESCALATE
    params = _validate_params(where, action, raw.get("params"), problems)
    preconditions = _validate_preconditions(where, raw.get("preconditions", []), problems)
    otherwise: Step | None = None
    if "otherwise" in raw:
        fallback = raw["otherwise"]
        if not isinstance(fallback, dict):
            problems.append(f"{where}: otherwise must be a mapping, got {type(fallback).__name__}")
        else:
            otherwise = _validate_step(
                f"{where} otherwise", fallback, _STEP_REQUIRED_KEYS, _STEP_OPTIONAL_KEYS, problems
            )
    return Step(action=action, params=params, preconditions=preconditions, otherwise=otherwise)


def _validate_backoff(where: str, raw: Any, cooldown_s: int, problems: list) -> Backoff | None:
    if _is_none(raw):
        return None
    if not isinstance(raw, dict) or set(raw) != _BACKOFF_KEYS:
        problems.append(f"{where}: backoff must be none or {{factor: F, cap_s: C}}, got {raw!r}")
        return None
    factor, cap_s = raw["factor"], raw["cap_s"]
    if isinstance(factor, bool) or not isinstance(factor, (int, float)) or factor < 1:
        problems.append(f"{where}: backoff factor {factor!r} must be a number of 1 or more")
        return None
    if not _is_whole(cap_s) or cap_s < cooldown_s:
        problems.append(
            f"{where}: backoff cap_s {cap_s!r} must be a whole number of at least cooldown_s ({cooldown_s})"
        )
        return None
    return Backoff(factor=factor, cap_s=cap_s)


_DECISION_SHAPE = (
    "{inbox: QUESTION, answer: TEXT} or {verb: NAME, budget: N, inbox: QUESTION, answer: TEXT}, "
    "either with optional cases: {KEY=VALUE: {inbox: QUESTION, answer: TEXT}}"
)


def _validate_cases(where: str, raw: Any, problems: list) -> tuple[DecisionCase, ...] | None:
    """Validate a decision's ``cases``; None (with problems recorded) when any case is unusable."""
    where = f"{where} cases"
    if not isinstance(raw, dict) or not raw:
        problems.append(f"{where}: must be a non-empty mapping {{KEY=VALUE: {{inbox: QUESTION, answer: TEXT}}}}")
        return None
    cases: list[DecisionCase] = []
    ok = True
    for case_key, body in raw.items():
        match = _CASE_KEY_RE.match(case_key) if isinstance(case_key, str) else None
        if match is None:
            problems.append(f"{where}: case key {case_key!r} must be KEY=VALUE, e.g. signature=auth")
            ok = False
            continue
        if not isinstance(body, dict) or set(body) != _CASE_KEYS:
            shown = sorted(body) if isinstance(body, dict) else type(body).__name__
            problems.append(f"{where} {case_key!r}: must be exactly {{inbox: QUESTION, answer: TEXT}}, got {shown}")
            ok = False
            continue
        texts = {key: body[key] for key in _CASE_KEYS}
        if any(not isinstance(value, str) or not value.strip() for value in texts.values()):
            problems.append(f"{where} {case_key!r}: inbox and answer must be non-empty text")
            ok = False
            continue
        cases.append(
            DecisionCase(
                key=re.sub(r"[-.\s]+", "_", match.group(1)).lower(),
                value=match.group(2).lower(),
                inbox=" ".join(texts["inbox"].split()),
                answer=" ".join(texts["answer"].split()),
            )
        )
    return tuple(cases) if ok else None


def _validate_decision(where: str, raw: Any, problems: list) -> RowDecision | None:
    """Validate a row's ``decision``; None (with a problem recorded) when it is unusable."""
    where = f"{where} decision"
    if not isinstance(raw, dict):
        shown = raw if isinstance(raw, str) else type(raw).__name__
        problems.append(
            f"{where}: must be a mapping {_DECISION_SHAPE}, got {shown!r}"
            + (f"; {ESCALATE!r} is not a decision" if raw == ESCALATE else "")
        )
        return None
    keys = set(raw)
    missing = _DECISION_REQUIRED_KEYS - keys
    extra = keys - _DECISION_REQUIRED_KEYS - _DECISION_OPTIONAL_KEYS
    if missing:
        problems.append(f"{where}: missing key(s) {', '.join(sorted(missing))} (shape: {_DECISION_SHAPE})")
    if extra:
        problems.append(
            f"{where}: unrecognized key(s) {', '.join(sorted(extra))} "
            f"(accepted: {', '.join(sorted(_DECISION_REQUIRED_KEYS | _DECISION_OPTIONAL_KEYS))})"
        )
    texts: dict = {}
    for key in sorted(_DECISION_REQUIRED_KEYS & keys):
        value = raw[key]
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{where}: {key!r} must be non-empty text")
        else:
            texts[key] = " ".join(value.split())
    verb = raw.get("verb")
    budget = raw.get("budget")
    if "verb" in raw and verb not in DECISION_VERBS:
        problems.append(
            f"{where}: verb {verb!r} is not one of {', '.join(DECISION_VERBS)}"
            + (f"; {ESCALATE!r} is not a decision" if verb == ESCALATE else "")
        )
    if "budget" in raw:
        if "verb" not in raw:
            problems.append(f"{where}: budget is only for a decision that names a verb")
        elif not _is_whole(budget) or budget < 1:
            problems.append(f"{where}: budget {budget!r} must be a whole number of at least 1")
    cases = _validate_cases(where, raw["cases"], problems) if "cases" in raw else ()
    if missing or set(texts) != _DECISION_REQUIRED_KEYS or cases is None:
        return None
    if "verb" not in raw:
        return RowDecision(inbox=texts["inbox"], answer=texts["answer"], cases=cases)
    if verb not in DECISION_VERBS or ("budget" in raw and (not _is_whole(budget) or budget < 1)):
        return None
    return RowDecision(
        inbox=texts["inbox"],
        answer=texts["answer"],
        verb=verb,
        budget=budget if "budget" in raw else DEFAULT_DECISION_BUDGET,
        cases=cases,
    )


def _validate_rule(reason_code: Any, raw: Any, problems: list) -> Rule | None:
    where = f"row {reason_code!r}"
    if reason_code not in REASON_CODES:
        problems.append(f"{where}: not a Block Record reason_code (accepted: {', '.join(REASON_CODES)})")
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be a mapping, got {type(raw).__name__}")
        return None
    if _DECISION_KEY not in raw:
        problems.append(f"{where}: missing key {_DECISION_KEY!r} — every row says what resolves its block")
    decision = _validate_decision(where, raw[_DECISION_KEY], problems) if _DECISION_KEY in raw else None
    if "action" not in raw and _DECISION_KEY in raw:
        # A decision-only row: block triage has no step of its own.
        extra = set(raw) - {_DECISION_KEY}
        if extra:
            problems.append(
                f"{where}: a row without 'action' carries only {_DECISION_KEY!r}; unrecognized key(s) "
                f"{', '.join(sorted(extra))} (add 'action' and the triage keys, or remove them)"
            )
        return Rule(
            reason_code=str(reason_code),
            step=Step(action=ESCALATE, params={}, preconditions=()),
            max_attempts=0,
            cooldown_s=0,
            backoff=None,
            verification=None,
            decision=decision,
        )
    step = _validate_step(where, raw, _ROW_REQUIRED_KEYS, _ROW_OPTIONAL_KEYS, problems)

    max_attempts = raw.get("max_attempts")
    if max_attempts == STAGE_CEILING:
        if step.action != "defer_to_resolution_stage":
            problems.append(f"{where}: max_attempts {STAGE_CEILING!r} is only for defer_to_resolution_stage")
    elif not _is_whole(max_attempts):
        problems.append(f"{where}: max_attempts {max_attempts!r} must be a whole number or {STAGE_CEILING!r}")
    cooldown_s = raw.get("cooldown_s")
    if not _is_whole(cooldown_s):
        problems.append(f"{where}: cooldown_s {cooldown_s!r} must be a whole number of seconds")
        cooldown_s = 0
    backoff = _validate_backoff(where, raw.get("backoff"), cooldown_s, problems)
    verification = raw.get("verification")
    if _is_none(verification):
        verification = None
    elif verification not in VERIFICATIONS:
        problems.append(f"{where}: verification {verification!r} is not none or one of {', '.join(VERIFICATIONS)}")
    before_first = raw.get("cooldown_before_first", False)
    if not isinstance(before_first, bool):
        problems.append(f"{where}: cooldown_before_first must be true or false")
        before_first = False
    return Rule(
        reason_code=str(reason_code),
        step=step,
        max_attempts=max_attempts,
        cooldown_s=cooldown_s,
        backoff=backoff,
        verification=verification,
        cooldown_before_first=before_first,
        decision=decision,
    )


def _validate_pipeline_ladder(raw: Any, problems: list) -> PipelineLadder | None:
    """Validate the table's ``pipeline_ladder``; None (with a problem recorded) when unusable."""
    where = PIPELINE_LADDER_KEY
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be a mapping of {', '.join(sorted(_PIPELINE_LADDER_KEYS))}")
        return None
    count = len(problems)
    missing = _PIPELINE_LADDER_KEYS - set(raw)
    extra = set(raw) - _PIPELINE_LADDER_KEYS
    if missing:
        problems.append(f"{where}: missing key(s) {', '.join(sorted(missing))}")
    if extra:
        problems.append(
            f"{where}: unrecognized key(s) {', '.join(sorted(extra))} "
            f"(accepted: {', '.join(sorted(_PIPELINE_LADDER_KEYS))})"
        )
    roles = raw.get("roles")
    if not isinstance(roles, list) or not roles or not all(isinstance(r, str) for r in roles):
        problems.append(f"{where}: roles must be a non-empty list of owner roles ({', '.join(OWNER_ROLES)})")
        roles = []
    else:
        unknown = [r for r in roles if r not in OWNER_ROLES]
        if unknown:
            problems.append(f"{where}: unknown owner role(s) {', '.join(unknown)} (accepted: {', '.join(OWNER_ROLES)})")
        if len(set(roles)) != len(roles):
            problems.append(f"{where}: roles repeat a name")
    note = raw.get("note")
    if not isinstance(note, str) or not note.strip():
        problems.append(f"{where}: note must be non-empty text")
    max_attempts = raw.get("max_attempts")
    if not _is_whole(max_attempts) or max_attempts < 1:
        problems.append(f"{where}: max_attempts {max_attempts!r} must be a whole number of at least 1")
    cooldown_s = raw.get("cooldown_s")
    if not _is_whole(cooldown_s):
        problems.append(f"{where}: cooldown_s {cooldown_s!r} must be a whole number of seconds")
        cooldown_s = 0
    backoff = _validate_backoff(where, raw.get("backoff"), cooldown_s, problems)
    before_first = raw.get("cooldown_before_first")
    if not isinstance(before_first, bool):
        problems.append(f"{where}: cooldown_before_first must be true or false")
    if len(problems) != count:
        return None
    return PipelineLadder(
        roles=tuple(roles),
        note=note.strip(),
        max_attempts=max_attempts,
        cooldown_s=cooldown_s,
        backoff=backoff,
        cooldown_before_first=before_first,
    )


def load_table(table_path: str | Path | None = None) -> ClassifierTable:
    """Load and validate the classifier table.

    Args:
        table_path: The YAML file; the shipped ``block-classifier.yaml`` by default.

    Raises:
        TableError: the file is missing or unreadable, is not YAML, repeats a
            key, or breaks the row shape the file's header documents. The
            message names the file and every fault.
    """
    path = str(table_path) if table_path else default_table_path()
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TableError(f"cannot read classifier table {path}: {exc}") from exc
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 — a SafeLoader subclass
    except yaml.YAMLError as exc:
        raise TableError(f"classifier table {path} is not valid YAML: {exc}") from exc
    if (
        not isinstance(data, dict)
        or _TOP_LEVEL_KEY not in data
        or not set(data)
        <= {
            _TOP_LEVEL_KEY,
            PIPELINE_LADDER_KEY,
        }
    ):
        raise TableError(
            f"classifier table {path} must be a mapping with the key {_TOP_LEVEL_KEY!r} and, optionally, "
            f"{PIPELINE_LADDER_KEY!r}"
        )
    raw_rows = data[_TOP_LEVEL_KEY]
    if not isinstance(raw_rows, dict):
        raise TableError(f"classifier table {path}: {_TOP_LEVEL_KEY!r} must map reason_code to a row")
    problems: list = []
    rules = {}
    for code, raw in raw_rows.items():
        rule = _validate_rule(code, raw, problems)
        if rule is not None:
            rules[rule.reason_code] = rule
    ladder = _validate_pipeline_ladder(data[PIPELINE_LADDER_KEY], problems) if PIPELINE_LADDER_KEY in data else None
    if problems:
        raise TableError(f"classifier table {path} is invalid: " + "; ".join(problems))
    return ClassifierTable(path=path, rules=rules, pipeline_ladder=ladder)


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Decision:
    """What block triage may do about one Block Record.

    Fields:
        action          one of ACTIONS, or NOT_YET.
        why             a stable ``block-classifier.*`` key naming the cause.
        detail          the cause in plain language.
        reason_code     the record's reason_code (None when there is none).
        params          the action's params, ``note`` rendered; {} otherwise.
        attempt         the attempt number an action would be; None for
                        escalate and not_yet.
        max_attempts    the matched row's ceiling (a whole number, or
                        ``stage``); None when no row matched.
        cooldown_s      the matched row's base cool-down; None without a row.
        backoff         the matched row's backoff; None without one.
        verification    the matched row's verification; None without one.
        cooldown_until  the value to record in the Block Record: after an
                        action, the end of the next window (or ``none``); on
                        a first-sighting not_yet, the window end. None means
                        leave the field as it is.
        not_before      for not_yet, the earliest time to decide again.
        pipeline_ladder true when the matched row is decision-only and the
                        table's pipeline ladder stood in for its triage
                        step (the action, ceiling and windows are the
                        ladder's; the row's decision follows it).
    """

    action: str
    why: str
    detail: str
    reason_code: str | None = None
    params: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    attempt: int | None = None
    max_attempts: int | str | None = None
    cooldown_s: int | None = None
    backoff: Backoff | None = None
    verification: str | None = None
    cooldown_until: str | None = None
    not_before: str | None = None
    pipeline_ladder: bool = False

    @property
    def is_escalate(self) -> bool:
        """True when the block stays with a human."""
        return self.action == ESCALATE

    def as_json_dict(self) -> dict:
        """The decision as a JSON-ready dict (tuples become lists)."""
        out = {f.name: getattr(self, f.name) for f in dataclasses.fields(self)}
        out["params"] = {k: list(v) if isinstance(v, tuple) else v for k, v in self.params.items()}
        out["backoff"] = dataclasses.asdict(self.backoff) if self.backoff is not None else None
        return out


def _escalate(why: str, detail: str, record: BlockRecord | None = None, rule: Rule | None = None) -> Decision:
    return Decision(action=ESCALATE, why=why, detail=detail, **_rule_fields(record, rule))


def _rule_fields(record: BlockRecord | None, rule: Rule | None) -> dict:
    fields: dict = {"reason_code": (record.reason_code or None) if record is not None else None}
    if rule is not None:
        fields.update(
            max_attempts=rule.max_attempts,
            cooldown_s=rule.cooldown_s,
            backoff=rule.backoff,
            verification=rule.verification,
            pipeline_ladder=rule.pipeline_ladder,
        )
    return fields


def _ladder_phrase(rule: Rule, record: BlockRecord) -> str:
    """`` on the pipeline ladder (<ROLE> task)`` for a laddered rule, else blank."""
    return f" on the pipeline ladder ({record.owner_role} task)" if rule.pipeline_ladder else ""


def _as_utc(now: datetime.datetime | str | None) -> datetime.datetime:
    if now is None:
        return datetime.datetime.now(datetime.UTC)
    if isinstance(now, datetime.datetime):
        return now if now.tzinfo is not None else now.replace(tzinfo=datetime.UTC)
    parsed = try_parse_iso(now)
    if parsed is None:
        raise ValueError(f"now {now!r} is not an ISO-8601 time (expected e.g. 2026-01-01T00:00:00+00:00)")
    return parsed


def _precondition_holds(name: str, record: BlockRecord, evidence: Mapping[str, str], facts: Mapping[str, Any]) -> bool:
    """Whether one precondition holds; anything unproven is unmet."""
    if name == "owner_is_coder_or_writer":
        return record.owner_role in _MERGING_ROLES
    if name == "action_args_valid":
        args = read_action_args(record)
        if not args:
            return False
        try:
            parse_action_args(format_action_args(args))
        except ActionArgsError:
            return False
        return True
    supplied = facts.get(name)
    if isinstance(supplied, bool):
        return supplied
    if name == "branch_ancestor_of_source":
        return evidence.get("merged", "").strip().lower() == "yes"
    return False


def render_note(template: str, evidence: Mapping[str, str], facts: Mapping[str, Any]) -> str:
    """Fill ``{key}`` in *template*: the caller's fact first, then the evidence, else ``unknown``."""

    def _value(match: re.Match[str]) -> str:
        key = match.group(1)
        supplied = facts.get(key)
        if isinstance(supplied, (str, int, float)) and not isinstance(supplied, bool) and str(supplied).strip():
            return str(supplied).strip()
        return evidence.get(key.lower()) or UNKNOWN_VALUE

    return _NOTE_PLACEHOLDER_RE.sub(_value, template)


def decide(
    record: BlockRecord | None,
    table: ClassifierTable,
    *,
    facts: Mapping[str, Any] | None = None,
    now: datetime.datetime | str | None = None,
) -> Decision:
    """Decide what block triage may do about *record* (see the module docstring).

    Pure: reads nothing but its arguments.

    Args:
        record: The parsed Block Record, or None when the task carries none.
        table:  A table from :func:`load_table`.
        facts:  ``{precondition: bool}`` and ``{note_key: text}`` values the
                caller gathered; anything not given is unmet / ``unknown``.
        now:    The decision time; the current UTC time by default.

    Raises:
        ValueError: *now* is a string that is not an ISO-8601 time.
    """
    facts = facts or {}
    moment = _as_utc(now)
    if record is None:
        return _escalate(WHY_RECORD_ABSENT, "the task carries no ## Block Record, so its block cannot be classified")
    if record.owner_role not in OWNER_ROLES:
        return _escalate(
            WHY_OWNER_UNKNOWN,
            f"owner_role {record.owner_role!r} is not one of {'|'.join(OWNER_ROLES)}; there is no owner to requeue to",
            record,
        )
    evidence = parse_evidence(record.evidence)
    if record.evidence.strip().lower() != NONE_VALUE and not evidence:
        return _escalate(
            WHY_EVIDENCE_UNPARSEABLE,
            f"the evidence line {record.evidence!r} carries no key=value pairs to act on",
            record,
        )
    if not record.reason_code:
        return _escalate(WHY_REASON_ABSENT, "the Block Record carries no reason_code", record)
    rule = table.rules.get(record.reason_code)
    if rule is None:
        return _escalate(
            WHY_REASON_UNKNOWN,
            f"reason_code {record.reason_code!r} has no row in the classifier table {table.path}",
            record,
        )
    ladder = table.pipeline_ladder
    if ladder is not None and ladder.applies_to(rule, record.owner_role):
        # A decision-only row for an owner the release cannot carry on
        # without: the ladder's requeues come before the row's decision.
        rule = ladder.rule_for(rule)
        facts = {**facts, "reason_code": record.reason_code, "owner_role": record.owner_role}
    if rule.action == ESCALATE:
        return _escalate(
            WHY_ALWAYS_HUMAN,
            f"{rule.reason_code} has no block-triage step; the row's decision says what resolves it",
            record,
            rule,
        )
    if rule.max_attempts != STAGE_CEILING and record.attempts >= rule.max_attempts:
        return _escalate(
            WHY_ATTEMPTS_EXHAUSTED,
            f"{record.attempts} triage attempt(s) already made on this block; {rule.reason_code} allows "
            f"{rule.max_attempts}{_ladder_phrase(rule, record)}",
            record,
            rule,
        )

    cooldown_until = try_parse_iso(record.cooldown_until) if record.cooldown_until != NONE_VALUE else None
    if cooldown_until is not None and moment < cooldown_until:
        return Decision(
            action=NOT_YET,
            why=WHY_COOLING_DOWN,
            detail=f"inside the cool-down window until {format_iso(cooldown_until)}",
            not_before=format_iso(cooldown_until),
            **_rule_fields(record, rule),
        )
    if rule.cooldown_before_first and record.attempts == 0 and cooldown_until is None:
        window_end = format_iso(moment + datetime.timedelta(seconds=rule.window_s(0)))
        return Decision(
            action=NOT_YET,
            why=WHY_FIRST_COOLDOWN,
            detail=(
                f"{rule.reason_code} waits one cool-down window before its first action"
                f"{_ladder_phrase(rule, record)}, until {window_end}"
            ),
            cooldown_until=window_end,
            not_before=window_end,
            **_rule_fields(record, rule),
        )

    unmet: list = []
    step: Step | None = rule.step
    while step is not None:
        missing = [p for p in step.preconditions if not _precondition_holds(p, record, evidence, facts)]
        if not missing:
            break
        unmet.append(f"{step.action} needs {', '.join(missing)}")
        step = step.otherwise
    if step is None:
        return _escalate(
            WHY_PRECONDITION_UNMET,
            f"{rule.reason_code}: precondition(s) unmet — " + "; ".join(unmet),
            record,
            rule,
        )
    if step.action == ESCALATE:
        return _escalate(WHY_ALWAYS_HUMAN, f"{rule.reason_code} falls through to a human", record, rule)

    params = dict(step.params)
    if "note" in params:
        params["note"] = render_note(params["note"], evidence, facts)
    next_window = rule.window_s(record.attempts + 1)
    ceiling = (
        "under the resolution stage's own ceiling" if rule.max_attempts == STAGE_CEILING else f"of {rule.max_attempts}"
    )
    return Decision(
        action=step.action,
        why=WHY_ROW_MATCHED,
        detail=(
            f"{rule.reason_code}: {step.action}, attempt {record.attempts + 1} {ceiling}"
            f"{_ladder_phrase(rule, record)}"
        ),
        params=params,
        attempt=record.attempts + 1,
        cooldown_until=(
            format_iso(moment + datetime.timedelta(seconds=next_window)) if next_window > 0 else NONE_VALUE
        ),
        **_rule_fields(record, rule),
    )


def classify(
    status_text: str,
    *,
    facts: Mapping[str, Any] | None = None,
    now: datetime.datetime | str | None = None,
    table_path: str | Path | None = None,
    status_file: str | Path | None = None,
) -> Decision:
    """Decide from a status.md's text, failing closed on anything unreadable.

    A table that does not load or validate, and a Block Record that does not
    parse, each decide ``escalate`` instead of raising. *status_file* is only
    named in messages.
    """
    try:
        table = load_table(table_path)
    except TableError as exc:
        return _escalate(WHY_TABLE_INVALID, str(exc))
    try:
        record = read_block_record(status_text, status_file)
    except BlockRecordError as exc:
        return _escalate(WHY_RECORD_UNREADABLE, exc.message)
    return decide(record, table, facts=facts, now=now)


def classify_status_file(
    status_file: str | Path,
    *,
    facts: Mapping[str, Any] | None = None,
    now: datetime.datetime | str | None = None,
    table_path: str | Path | None = None,
) -> Decision:
    """:func:`classify` for a status.md on disk (read only); unreadable decides escalate."""
    try:
        text = Path(status_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return _escalate(WHY_RECORD_UNREADABLE, f"cannot read {status_file}: {exc}")
    return classify(text, facts=facts, now=now, table_path=table_path, status_file=status_file)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="block_classifier",
        description=(
            "Decide what OVERWATCH's block triage may do about a blocked task, from "
            "its ## Block Record and the classifier table. Reads only; changes nothing. "
            "Prints the decision as JSON and exits 0 whatever it decides."
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    c = sub.add_parser(
        "classify",
        help="print the decision for one task's status.md",
        description=(
            "Print the decision for STATUS_FILE as JSON. Anything that cannot be read — "
            "the status file, its Block Record, the facts file or the table — decides "
            "escalate."
        ),
    )
    c.add_argument("status_file", metavar="STATUS_FILE", help="the blocked task's status.md")
    c.add_argument(
        "--facts",
        metavar="JSON_FILE",
        help=(
            "a JSON object of facts the caller gathered: precondition names mapped to "
            "true/false, and note placeholder values mapped to text; default: none"
        ),
    )
    c.add_argument("--now", metavar="ISO", help="the decision time (ISO-8601); default: the current UTC time")
    c.add_argument(
        "--table", metavar="YAML_FILE", help="the classifier table; default: the shipped block-classifier.yaml"
    )
    return parser


def _read_facts(path: str) -> Mapping[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} holds a JSON {type(data).__name__}, not an object")
    return data


def main(argv: list | None = None) -> int:
    """CLI entry point; returns the exit code."""
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    if args.now is not None and try_parse_iso(args.now) is None:
        parser.error(f"--now {args.now!r} is not an ISO-8601 time (e.g. 2026-01-01T00:00:00+00:00)")
    decision: Decision | None = None
    facts: Mapping[str, Any] = {}
    if args.facts:
        try:
            facts = _read_facts(args.facts)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            decision = _escalate(WHY_FACTS_UNREADABLE, f"cannot read the facts file: {exc}")
    if decision is None:
        decision = classify_status_file(args.status_file, facts=facts, now=args.now, table_path=args.table)
    sys.stdout.write(json.dumps(decision.as_json_dict(), indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
