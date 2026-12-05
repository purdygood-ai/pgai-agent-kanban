"""team/pm-agent/lib/acceptance_policy.py
Targeted-test and pre-merge policy for materialized CODER and WRITER tickets.

A ticket's acceptance criteria and constraints often arrive carrying a
full gated-runner invocation (a test runner named without the option that
narrows it to a list of files). Worker tickets run only the tests for the
files they change; the full gated suites run once per RC in the TESTER
task. Before merging, a worker ticket also runs the project's cheap
whole-tree pre-merge checks. This module enforces both in code,
independent of how the plan text was worded.

Which runner, which option and which pre-merge command apply are the
project's own: they come from its project.cfg ``[testing]`` keys, which
the materializer reads and passes in as a ``RunnerConfig``. This module
holds no runner path or flag of its own; a project that configures
nothing gets no runner criterion, no runner constraint and no rewrite.

Pure Python, no I/O. The materializer calls ``apply_acceptance_policy``
while emitting each ticket and is responsible for narrating the result
and recording it in the ticket's ``## Notes``.

Configuration
-------------
``targeted_test_command``
    The command that runs only the named test files. ``{files}`` marks
    where the file list goes; without it the list goes at the end. The
    option written immediately before ``{files}`` (``--opt {files}`` or
    ``--opt={files}``) is the runner's targeted flag, and the word before
    that the runner. Several runners that take files the same way are
    joined with ``&&``, each part carrying its own ``{files}``; the first
    is the one the criterion spells out, and each further runner is named
    after it by its script name with the extension and any ``run-`` prefix
    and ``-tests`` suffix removed. A value whose ``&&`` parts do not all
    carry ``{files}`` is one command. ``{tests_for_changes}`` may stand
    beside ``{files}`` (``--opt {tests_for_changes} {files}``): it is kept
    literally in the criterion, since the wake resolves it at dispatch, and
    it is skipped when finding the flag and the runner, so a template reads
    the same with or without it.
``pre_merge_command``
    The command a ticket runs once, whole-tree, before it merges.

Public API
----------
apply_acceptance_policy(role, acceptance_criteria, constraints, runner_config=None) -> PolicyResult
    For a CODER or WRITER role with a targeted command configured: every
    acceptance criterion that asks for a full run of a configured runner
    is replaced by ``runner_config.targeted_criterion()``, every such
    constraint by ``runner_config.targeted_constraint()``, and that
    constraint is appended to the constraints unless an identical one is
    already present. Only a mention that asks for a run counts: text that
    forbids a run ("do not run x.sh", "never run x.sh", "x.sh must not be
    run") or speaks of the runner's file ("do not modify x.sh", "edit
    x.sh", "x.sh stays untouched") is left as written. A runner with a
    targeted flag runs in full when the text asks for it without that
    flag. A runner whose template has no flag before
    ``{files}`` takes files as plain arguments, so it runs in full when
    the text names its script with no file list after it: the next word
    that is not an option is not a path, a file name, a glob or a
    ``<...>``/``{...}`` placeholder, or the code span closes first.

    With a pre-merge command configured, a criterion or constraint that
    names that command is never rewritten, however it is worded around
    the command; the command must appear whole and not be followed by a
    further option (``--pre-merge --base x`` is a different run).
    ``runner_config.pre_merge_criterion()`` is then placed last in the
    acceptance criteria, exactly once: every plan criterion naming the
    command is dropped and the canonical text appended after the
    plan-authored criteria, without recording a rewrite. An empty or
    absent key adds nothing. Any other role is a no-op. Applying the
    policy to its own output changes nothing.

format_policy_notes(result) -> str
    The ``## Notes`` paragraph recording a result's rewrites, or an empty
    string when nothing was rewritten.

RunnerConfig(targeted_command="", pre_merge_command="")
    One project's runner commands, as read from its project.cfg, with the
    criterion and constraint texts they produce.

invokes_full_runner(text, runner_config=None) -> bool
    True when *text* asks for a full run of a configured runner: without
    its targeted flag, or, for a runner with no flag, with no file list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Roles whose tickets carry the targeted-test and pre-merge policy. TESTER
# runs the full gated suites by design; CM and HUMAN tickets never invoke a
# runner.
POLICY_ROLES = frozenset({"CODER", "WRITER"})

#: Where a targeted command template takes its test files.
FILES_PLACEHOLDER = "{files}"

#: The covering-tests placeholder a targeted command template may hold. The
#: wake resolves it at dispatch (pgai_agent_kanban.codegraph.targeted); this
#: module keeps it as written and never resolves it.
TESTS_FOR_CHANGES_PLACEHOLDER = "{tests_for_changes}"

#: What stands in for the file list in the rendered criterion.
FILES_DESCRIPTION = "<the test files this ticket adds or changes>"

#: Joins the templates of several runners in one targeted_test_command value.
RUNNER_SEPARATOR = "&&"

_WHITESPACE_RE = re.compile(r"\s+")

# A word that reads as a test-file argument: it holds a path separator or a
# glob, or ends in a file extension.
_FILE_ARG_RE = re.compile(r"[/*]|\.[A-Za-z0-9]+$")

# Punctuation that may trail a file argument in prose ("tests/x.py,").
_TRAILING_PUNCTUATION = ".,;:!?)]'\""

# Parts of a runner script name dropped when naming it in the criterion:
# the extension, a leading "run-" and a trailing "-tests".
_LABEL_EXTENSION_RE = re.compile(r"\.[A-Za-z0-9]+$")
_LABEL_PREFIX_RE = re.compile(r"^run[-_]", re.IGNORECASE)
_LABEL_SUFFIX_RE = re.compile(r"[-_]tests?$", re.IGNORECASE)

FIELD_ACCEPTANCE = "acceptance criterion"
FIELD_CONSTRAINT = "constraint"


def _normalize(text: str) -> str:
    """Collapse whitespace so equality ignores spacing and line wrapping."""
    return _WHITESPACE_RE.sub(" ", text).strip()


def _token_re(token: str, *, separators_interchangeable: bool) -> re.Pattern[str]:
    """A pattern matching *token* as a standalone word.

    The token may not be glued to a word character or a hyphen on either
    side. With *separators_interchangeable*, ``-`` and ``_`` in the token
    each match either character, so a hand-typed ``run_unit_tests.sh``
    still names ``run-unit-tests.sh``.
    """
    parts = []
    for ch in token:
        if separators_interchangeable and ch in "-_":
            parts.append("[-_]")
        else:
            parts.append(re.escape(ch))
    return re.compile(r"(?<![\w-])" + "".join(parts) + r"(?![\w-])", re.IGNORECASE)


@dataclass(frozen=True)
class TargetedRunner:
    """One runner of a targeted command.

    template: the command, always carrying ``{files}``.
    script:   the runner's name (the last path component of the word before
              the flag), or ``""`` when the template names none.
    flag:     the option written immediately before ``{files}``, or ``""``
              when the runner takes files as plain arguments.
    """

    template: str
    script: str
    flag: str

    @classmethod
    def parse(cls, template: str) -> TargetedRunner:
        """Read one command template into its runner and targeted flag.

        ``{tests_for_changes}`` before ``{files}`` is dropped from the words
        read, alone or glued to an option (``--opt={tests_for_changes}``),
        so it is never taken for the runner and never hides the flag. The
        template itself keeps it.
        """
        text = _normalize(template)
        if FILES_PLACEHOLDER not in text:
            text = f"{text} {FILES_PLACEHOLDER}"
        head = text.split(FILES_PLACEHOLDER, 1)[0]
        tokens = head.replace(TESTS_FOR_CHANGES_PLACEHOLDER, " ").split()
        flag = ""
        if tokens and tokens[-1].startswith("-"):
            flag = tokens.pop().rstrip("=")
        script = tokens[-1].rsplit("/", 1)[-1] if tokens else ""
        return cls(template=text, script=script, flag=flag)

    def rendered(self) -> str:
        """The command with the file list described in words."""
        return self.template.replace(FILES_PLACEHOLDER, FILES_DESCRIPTION)

    def label(self) -> str:
        """The runner's name as the criterion speaks of it."""
        name = _LABEL_EXTENSION_RE.sub("", self.script)
        name = _LABEL_PREFIX_RE.sub("", name)
        return _LABEL_SUFFIX_RE.sub("", name) or self.script

    def names_full_run(self, text: str) -> bool:
        """True when *text* asks for this runner as a full, untargeted run.

        Only a mention that asks for a run counts: one inside a prohibition
        ("do not run ...", "never run ...", "... must not be run") or one
        that speaks of the runner's file ("do not modify ...", "edit ...")
        is not a request (see ``_asks_for_run``). A runner with a targeted
        flag runs in full when *text* asks for it and carries that flag
        nowhere. A runner with no flag runs in full when a mention that asks
        for it is not followed by a file list.
        """
        if not self.script:
            return False
        script_re = _token_re(self.script, separators_interchangeable=True)
        requests = [m for m in script_re.finditer(text) if _asks_for_run(text, m.start(), m.end())]
        if not requests:
            return False
        if self.flag:
            return not _token_re(self.flag, separators_interchangeable=False).search(text)
        return not any(_lists_files(text[m.end() :]) for m in requests)


def _lists_files(tail: str) -> bool:
    """True when *tail*, the text right after a runner's name, opens with files.

    Options (words starting with ``-``) are skipped. The first other word
    decides: a path, a file name, a glob, or a ``<...>``/``{...}``
    placeholder is a file list; anything else, or a closing backtick
    before any such word, means the runner was named with no files.
    """
    for word in tail.split():
        if word.startswith("`"):
            return False
        if word.startswith(("<", "{")):
            return True
        closes_span = "`" in word
        word = word.split("`", 1)[0].rstrip(_TRAILING_PUNCTUATION)
        if word.startswith("-"):
            if closes_span:
                return False
            continue
        return bool(word) and bool(_FILE_ARG_RE.search(word))
    return False


# Where a clause ends: a sentence end, semicolon, colon, question or
# exclamation mark followed by whitespace, a line break, a spaced dash, or
# "but". A dot inside a file name ("run-unit-tests.sh") is not followed by
# whitespace and does not end a clause.
_CLAUSE_BREAK_RE = re.compile(r"[.;:!?](?=\s|$)|\n|\s[\u2014\u2013]\s|\bbut\b", re.IGNORECASE)

# Two-word negations, read as one word ("instead of" -> "instead-of").
_NEGATION_PHRASE_RE = re.compile(r"\b(instead|rather|refrain(?:s|ed|ing)?)\s+(of|than|from)\b", re.IGNORECASE)

# A word that denies what follows it.
_NEGATION_WORD_RE = re.compile(
    r"not|never|nor|cannot|[a-z]+n't|avoid(?:s|ed|ing)?|without|skip(?:s|ped|ping)?|instead-of|rather-than"
    r"|refrain(?:s|ed|ing)?-from|forbid(?:s|den)?|prohibit(?:s|ed)?",
    re.IGNORECASE,
)

# A verb that asks for a runner to be run.
_RUN_VERB_RE = re.compile(
    r"(?:re-?)?(?:run|runs|running|ran|execut(?:e|es|ed|ing)|invok(?:e|es|ed|ing)|call(?:s|ed|ing)?"
    r"|us(?:e|es|ed|ing)|trigger(?:s|ed|ing)?|launch(?:es|ed|ing)?)",
    re.IGNORECASE,
)

# A verb that acts on the runner's file rather than running it.
_FILE_VERB_RE = re.compile(
    r"modif(?:y|ies|ied|ying)|chang(?:e|es|ed|ing)|edit(?:s|ed|ing)?|touch(?:es|ed|ing)?"
    r"|updat(?:e|es|ed|ing)|renam(?:e|es|ed|ing)|delet(?:e|es|ed|ing)|remov(?:e|es|ed|ing)"
    r"|patch(?:es|ed|ing)?|rewrit(?:e|es|ing)|rewritten|refactor(?:s|ed|ing)?|alter(?:s|ed|ing)?"
    r"|replac(?:e|es|ed|ing)|copy|copies|copied|mov(?:e|es|ed|ing)",
    re.IGNORECASE,
)

# Words that, standing between a negation (or a file verb) and what it
# would govern, show it governs something else: a joined clause ("do not
# merge until x.sh passes") or a reversed sense ("do not forget to run").
_CHAIN_BREAKERS = frozenset(
    "after and because before by fail forget hesitate if neglect omit once since so that then unless until when "
    "whenever while".split()
)

# Words after a mention that put the runner's file out of bounds.
_FILE_STATE_RE = re.compile(
    r"\b(?:untouched|unchanged|unmodified|off[-\s]limits|out\s+of\s+scope|read[-\s]only)\b", re.IGNORECASE
)

# Stands for the runner's own mention in a clause's word list.
_MENTION = "\0runner"

# How many words a negation reaches past ("do not, under any circumstances,
# run x.sh"), and how many a file verb reaches past ("modify the runner
# script team/scripts/x.sh").
_NEGATION_REACH = 5
_FILE_VERB_REACH = 3


def _clause_bounds(text: str, start: int, end: int) -> tuple:
    """The (start, end) offsets of the clause holding *text[start:end]*."""
    lo = 0
    for m in _CLAUSE_BREAK_RE.finditer(text, 0, start):
        lo = m.end()
    nxt = _CLAUSE_BREAK_RE.search(text, end)
    return lo, nxt.start() if nxt else len(text)


def _words(text: str) -> list:
    """*text*'s words, lower-cased, without code-span ticks or punctuation."""
    text = _NEGATION_PHRASE_RE.sub(r"\1-\2", text)
    text = text.replace("\u2019", "'")
    return [w for w in (raw.strip("`'\"()[],").lower() for raw in text.split()) if w]


def _negation_governs(words: list) -> bool:
    """True when a negation in *words* reaches a run verb, a file verb or the mention."""
    for i, word in enumerate(words):
        if not _NEGATION_WORD_RE.fullmatch(word):
            continue
        for nxt in words[i + 1 : i + 1 + _NEGATION_REACH]:
            if nxt in _CHAIN_BREAKERS:
                break
            if nxt == _MENTION or _RUN_VERB_RE.fullmatch(nxt) or _FILE_VERB_RE.fullmatch(nxt):
                return True
    return False


def _acts_on_file(words: list) -> bool:
    """True when *words*, which end at the mention, apply a file verb to it."""
    for word in reversed(words[-(_FILE_VERB_REACH + 2) : -1]):
        if word in _CHAIN_BREAKERS or _RUN_VERB_RE.fullmatch(word):
            return False
        if _FILE_VERB_RE.fullmatch(word):
            return True
    return False


def _asks_for_run(text: str, start: int, end: int) -> bool:
    """True when the runner mention at *text[start:end]* asks for a run.

    The mention's own clause is read. It is not a request when a negation
    before it reaches a run verb, a file verb or the mention itself ("do
    not run x.sh", "never x.sh", "do not modify x.sh"), when a file verb
    acts on it ("edit x.sh"), or when the words after it deny a run or a
    change ("x.sh must not be run", "x.sh stays untouched"). Any other
    mention, a bare command included, is a request.
    """
    lo, hi = _clause_bounds(text, start, end)
    # A path glued to the front of the mention ("`team/scripts/") is part of it.
    before = _words(re.sub(r"\S*$", "", text[lo:start])) + [_MENTION]
    if _negation_governs(before) or _acts_on_file(before):
        return False
    after = text[end:hi]
    return not (_negation_governs(_words(after)) or _FILE_STATE_RE.search(after))


@dataclass(frozen=True)
class RunnerConfig:
    """One project's runner commands, from its project.cfg ``[testing]``.

    targeted_command:  ``targeted_test_command`` — see the module docstring.
    pre_merge_command: ``pre_merge_command``.

    Either may be empty, which means the matching criterion is not added.
    """

    targeted_command: str = ""
    pre_merge_command: str = ""

    def runners(self) -> tuple:
        """The configured targeted runners, first one first."""
        value = (self.targeted_command or "").strip()
        if not value:
            return ()
        parts = [p.strip() for p in value.split(RUNNER_SEPARATOR)]
        if len(parts) < 2 or not all(FILES_PLACEHOLDER in p for p in parts):
            parts = [value]
        return tuple(TargetedRunner.parse(p) for p in parts)

    def targeted_criterion(self) -> str:
        """The targeted-run acceptance criterion, or ``""`` when unconfigured."""
        runners = self.runners()
        if not runners:
            return ""
        text = f"`{runners[0].rendered()}`"
        for runner in runners[1:]:
            label = runner.label()
            text += f" (and the {label} runner the same way, if {label} tests were touched)"
        return f"{text} exits 0."

    def targeted_constraint(self) -> str:
        """The targeted-run constraint, or ``""`` when unconfigured."""
        runners = self.runners()
        if not runners:
            return ""
        how = runners[0].flag or runners[0].rendered()
        return (
            f"Run only the tests for the files you changed using `{how}`. "
            "The full gated suites run once per RC in the TESTER task."
        )

    def pre_merge_criterion(self) -> str:
        """The pre-merge acceptance criterion, or ``""`` when unconfigured."""
        command = _normalize(self.pre_merge_command or "")
        if not command:
            return ""
        return f"`{command}` exits 0 before merging."

    def names_pre_merge(self, text) -> bool:
        """True when *text* names the configured pre-merge command.

        The command's words must appear in order, separated by any
        whitespace, not glued to a longer word and not followed by a
        further option; the wording around the command does not matter.
        Always False when no pre-merge command is configured.
        """
        words = _normalize(self.pre_merge_command or "").split()
        if not words or not isinstance(text, str):
            return False
        pattern = r"(?<![\w/-])" + r"\s+".join(re.escape(w) for w in words) + r"(?![\w-])(?!\s*=)(?!\s+--?\w)"
        return re.search(pattern, text, re.IGNORECASE) is not None


@dataclass(frozen=True)
class PolicyRewrite:
    """One criterion or constraint the policy replaced.

    field:      FIELD_ACCEPTANCE or FIELD_CONSTRAINT.
    original:   the text as the plan supplied it.
    merged:     True when the replacement duplicated an item already in
                the list, so the item was dropped rather than repeated.
    """

    field: str
    original: str
    merged: bool = False


@dataclass(frozen=True)
class PolicyResult:
    """Outcome of applying the policy to one ticket.

    acceptance_criteria / constraints: the lists to render in the README.
    rewrites:          every replacement made, in input order (acceptance
                       criteria first, then constraints).
    constraint_added:  True when the targeted-run constraint was appended.
                       A policy role's ticket gets it whenever a targeted
                       command is configured and the constraints do not
                       already carry it — including when the plan's only
                       runner-related constraints are prohibitions or file
                       references. Appending it is not a rewrite.
    """

    acceptance_criteria: list = field(default_factory=list)
    constraints: list = field(default_factory=list)
    rewrites: list = field(default_factory=list)
    constraint_added: bool = False


def invokes_full_runner(text, runner_config=None) -> bool:
    """Return True when *text* asks for a full run of a configured runner."""
    if not isinstance(text, str) or runner_config is None:
        return False
    return any(r.names_full_run(text) for r in runner_config.runners())


def _is_same_text(item, canonical: str) -> bool:
    """Return True when *item* is *canonical*, ignoring spacing."""
    return bool(canonical) and isinstance(item, str) and _normalize(item) == _normalize(canonical)


def _rewrite_items(items, field_name, runner_config, replacement):
    """Rewrite full-runner items in *items*; return (new_items, rewrites).

    Each item that asks for a full run is replaced by *replacement* — the
    targeted criterion for acceptance criteria, the targeted-run constraint
    for constraints. An item naming the pre-merge command is passed through
    as written: it may name a runner without its targeted flag, but asks
    for the pre-merge run, not a full suite.
    """
    out = []
    seen = set()
    rewrites = []
    for item in items:
        if invokes_full_runner(item, runner_config) and not runner_config.names_pre_merge(item):
            merged = _normalize(replacement) in seen
            rewrites.append(PolicyRewrite(field=field_name, original=item, merged=merged))
            if merged:
                continue
            item = replacement
        out.append(item)
        if isinstance(item, str):
            seen.add(_normalize(item))
    return out, rewrites


def apply_acceptance_policy(role, acceptance_criteria, constraints, runner_config=None) -> PolicyResult:
    """Apply the targeted-test and pre-merge policy to one ticket.

    *role* is matched case-insensitively against POLICY_ROLES. For any other
    role, or with no runner configured, the lists come back as unchanged
    copies with no rewrites, so a ticket outside the policy renders exactly
    as it would without it.

    *runner_config* is the plan's project's ``RunnerConfig``; ``None`` is
    the same as an empty one. With a pre-merge command configured, a
    policy role's acceptance criteria always end with exactly one
    pre-merge criterion, which replaces every plan criterion naming the
    command. Placing it is not a rewrite: it is not listed in
    ``rewrites`` and adds nothing to the notes.

    With a targeted command configured, a policy role's constraints always
    carry the targeted-run constraint: it is appended at the end unless they
    already carry it (``constraint_added``). It is appended whatever the plan's constraints
    say — also when the only ones naming a runner forbid running it or
    speak of its file, which come back unchanged and in order. Like the
    pre-merge criterion, appending it is not a rewrite.

    The input lists are never mutated. ``None`` is treated as an empty list.
    """
    acceptance = list(acceptance_criteria or [])
    constraint_list = list(constraints or [])
    config = runner_config or RunnerConfig()

    if str(role or "").strip().upper() not in POLICY_ROLES:
        return PolicyResult(acceptance_criteria=acceptance, constraints=constraint_list)

    targeted = config.targeted_criterion()
    fixed = config.targeted_constraint()
    pre_merge = config.pre_merge_criterion()

    acc_rewrites = con_rewrites = []
    if targeted:
        acceptance, acc_rewrites = _rewrite_items(
            acceptance,
            FIELD_ACCEPTANCE,
            config,
            targeted,
        )
        # A constraint stays a constraint: one asking for a full run becomes
        # the targeted-run constraint, never the acceptance criterion.
        constraint_list, con_rewrites = _rewrite_items(
            constraint_list,
            FIELD_CONSTRAINT,
            config,
            fixed,
        )

    if pre_merge:
        # Last and exactly once, whether or not (and wherever, however
        # worded) the plan wrote it.
        acceptance = [c for c in acceptance if not config.names_pre_merge(c)]
        acceptance.append(pre_merge)

    # Every policy ticket carries the targeted-run constraint, whatever the
    # plan wrote: prohibitions and file references stay as written and
    # this line follows them. It is not a rewrite and is not in the notes.
    constraint_added = False
    if fixed and not any(_is_same_text(c, fixed) for c in constraint_list):
        constraint_list.append(fixed)
        constraint_added = True

    return PolicyResult(
        acceptance_criteria=acceptance,
        constraints=constraint_list,
        rewrites=acc_rewrites + con_rewrites,
        constraint_added=constraint_added,
    )


def format_policy_notes(result: PolicyResult) -> str:
    """Render *result*'s rewrites as a ``## Notes`` paragraph.

    Returns an empty string when the result holds no rewrites, so a ticket
    the policy did not rewrite keeps its notes exactly as supplied.
    """
    if not result.rewrites:
        return ""
    lines = ["Targeted-test policy: full gated-runner invocations were rewritten " "to the project's targeted run."]
    for rw in result.rewrites:
        suffix = " (duplicate of an earlier rewrite, dropped)" if rw.merged else ""
        lines.append(f'- {rw.field}{suffix}: "{_normalize(rw.original)}"')
    return "\n".join(lines)
