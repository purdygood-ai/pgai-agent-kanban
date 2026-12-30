"""team/pm-agent/lib/requirement_settings.py
The nine run settings a plan and its requirement can both state, and the one
table of rules that decides each.

A requirement states how its run is shaped under nine ``## `` headings; PM
copies those values into the plan's top-level fields. ``SETTINGS`` holds, for
each setting, the requirement heading, the plan field, the rule that decides
between the two sides, and the value used when neither states one.
``resolve_settings(plan, requirements_text)`` applies every row and returns,
per plan field, the value and where it came from: ``requirement``, ``plan``
or ``default``.

| Setting          | Rule                                                              | Neither states |
|------------------|-------------------------------------------------------------------|----------------|
| target_version   | the requirement's first word, else the plan's value              | ``""``         |
| workflow_type    | the requirement's first word in lower case, else the plan's      | ``release``    |
| test_required    | the requirement's first word, else the plan's; false/0/no is no  | yes            |
| parent_branch    | the requirement's first word, else the plan's                    | ``main``       |
| human_approval_required | ``required`` on either side wins                          | ``auto``       |
| sections         | a non-empty plan list, else the requirement's list items          | ``[]``         |
| source_branch    | the plan's value other than ``none``, else the requirement's      | ``""``         |
| artifact_name    | the plan's value, else the requirement's value when one word      | ``""``         |
| source_documents | the plan's list only; the requirement is not read                 | ``[]``         |

Terms the rules use:

- **The requirement states a value**: the heading stands outside a closed
  fenced code block and its value (``section_value``: the first non-blank
  line once HTML comments are removed) is neither empty nor ``none`` in any
  letter case. For ``## Target Version`` the placeholders ``auto``,
  ``next-patch`` and ``vX.Y.Z`` state nothing either.
- **The plan states a value**: the field is present, not ``null`` and not
  empty text. A JSON ``true``, ``false`` or number is read as its JSON text.
- **First word**: the first whitespace-delimited word of the value, without
  backticks or asterisks around it.

For the four settings the requirement decides, a plan value that differs from
the requirement's (letter case aside) is named in one line on stderr::

    [pm-materialize] <plan field>: requirements document says '<value>', plan says '<value>'; applying '<value>'

With ``requirements_text`` of ``None`` (no readable requirement) the plan
decides alone and no such line is printed. No function here opens a file:
each works on the text it is given. Two steps stay with the caller because
they need more than text: the artifact name made from the requirement's file
name (an ``artifact_name`` whose source is ``default``), and the checks a
resolved value goes through afterwards (the explicit-version refusal and a
feature plan's active-RC fallback for its source branch).
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass

from pgai_agent_kanban.lib.markdown_fence import is_fence_closer, match_fence_opener
from pgai_agent_kanban.lib.md_sections import first_value_line, read_section, section_value

#: Where a resolved value came from.
REQUIREMENT = "requirement"
PLAN = "plan"
DEFAULT = "default"

#: Rule names, one per distinct way the table decides between the two sides.
RULE_REQUIREMENT_FIRST_WORD = "requirement-first-word"
RULE_EITHER_REQUIRED = "required-on-either-side"
RULE_PLAN_LIST_ELSE_REQUIREMENT_LIST = "plan-list-else-requirement-list"
RULE_PLAN_ELSE_REQUIREMENT = "plan-else-requirement"
RULE_PLAN_ELSE_REQUIREMENT_SINGLE_WORD = "plan-else-requirement-single-word"
RULE_PLAN_ONLY = "plan-only"

#: Text that means "no" for test_required, compared in lower case.
_TEST_REQUIRED_NO = frozenset({"false", "0", "no"})

#: Requirement values of ## Target Version that state nothing, compared in lower case:
#: the auto sentinels discovery resolves and the template's placeholder.
_VERSION_PLACEHOLDERS = frozenset({"auto", "next-patch", "vx.y.z"})

#: The values ## Human Approval Required and human_approval_required recognise.
_HUMAN_APPROVAL_VALUES = frozenset({"required", "auto"})

#: A top-level list item: ``-``, ``*`` or ``+``, or a number with ``.`` or ``)``,
#: at the start of the line, then the entry's text.
_SECTION_ENTRY_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(\S.*?)\s*$")


@dataclass(frozen=True)
class Setting:
    """One row of the table.

    Attributes:
        field:   The plan's top-level field, also the key of the result.
        heading: The requirement's ``## `` heading, without the ``## ``.
        rule:    One of the ``RULE_*`` names: how the two sides are combined.
        default: The value when neither side states one.
        plan_none_states_nothing: The plan's ``none`` (any letter case) reads
                 as absent for this field.
        document_only: Only a ``document`` plan uses this field, so its
                 malformed-value warning is printed for document plans alone;
                 the resolved value is the same for every workflow type.
    """

    field: str
    heading: str
    rule: str
    default: object
    plan_none_states_nothing: bool = False
    document_only: bool = False


@dataclass(frozen=True)
class Resolved:
    """A setting's value and where it came from (``requirement``, ``plan`` or ``default``)."""

    value: object
    source: str


#: The table: every setting a plan and its requirement can both state, in the order
#: the requirement template lists them.
SETTINGS: tuple[Setting, ...] = (
    Setting("target_version", "Target Version", RULE_REQUIREMENT_FIRST_WORD, ""),
    Setting("workflow_type", "Workflow Type", RULE_REQUIREMENT_FIRST_WORD, "release"),
    Setting("test_required", "Test Required", RULE_REQUIREMENT_FIRST_WORD, True),
    Setting("parent_branch", "Parent Branch", RULE_REQUIREMENT_FIRST_WORD, "main", plan_none_states_nothing=True),
    Setting("human_approval_required", "Human Approval Required", RULE_EITHER_REQUIRED, "auto"),
    Setting("sections", "Sections", RULE_PLAN_LIST_ELSE_REQUIREMENT_LIST, (), document_only=True),
    Setting("source_branch", "Source Branch", RULE_PLAN_ELSE_REQUIREMENT, "", plan_none_states_nothing=True),
    Setting("artifact_name", "Artifact Name", RULE_PLAN_ELSE_REQUIREMENT_SINGLE_WORD, ""),
    Setting("source_documents", "Source Documents", RULE_PLAN_ONLY, (), document_only=True),
)


def first_word(value: str) -> str:
    """Return the first word of *value* without backticks or asterisks around it, or ``""``."""
    tokens = (value or "").split()
    return tokens[0].strip("`*") if tokens else ""


def plan_text(plan: dict, field: str, *, none_states_nothing: bool = False) -> str:
    """Return the plan's *field* as text, or ``""`` when the plan states no value.

    A missing field, ``null`` and blank text state nothing. A JSON ``true``,
    ``false`` or number reads as its JSON text (``true``, ``false``, ``0``).
    With *none_states_nothing*, ``none`` in any letter case states nothing too.
    """
    raw = plan.get(field)
    if raw is None:
        return ""
    text = json.dumps(raw) if isinstance(raw, bool | int | float) else str(raw)
    text = text.strip()
    if none_states_nothing and text.lower() == "none":
        return ""
    return text


def requirement_word(requirements_text: str | None, heading: str) -> str:
    """Return the first word the requirement states under ``## <heading>``, or ``""``.

    A heading inside a closed fenced code block is not the requirement's own,
    an HTML comment block above the value is skipped, and ``none`` in any
    letter case states nothing. For ``Target Version`` the placeholders
    ``auto``, ``next-patch`` and ``vX.Y.Z`` state nothing either.
    """
    if requirements_text is None:
        return ""
    word = first_word(section_value(requirements_text, heading, closed_fences=True))
    lowered = word.lower()
    if not word or lowered == "none":
        return ""
    if heading == "Target Version" and lowered in _VERSION_PLACEHOLDERS:
        return ""
    return word


def _print_difference(field: str, requirement_value: str, plan_value: str, applied: str) -> None:
    print(
        f"[pm-materialize] {field}: requirements document says '{requirement_value}', "
        f"plan says '{plan_value}'; applying '{applied}'",
        file=sys.stderr,
    )


def _resolve_requirement_first_word(setting: Setting, plan: dict, requirements_text: str | None) -> Resolved:
    """The requirement's first word when it states one, else the plan's value, else the default.

    When both sides state a value and they differ (letter case aside), one
    difference line names both and the one applied.
    """
    from_requirement = requirement_word(requirements_text, setting.heading)
    from_plan = plan_text(plan, setting.field, none_states_nothing=setting.plan_none_states_nothing)
    if setting.field == "workflow_type":
        from_requirement = from_requirement.lower()
        from_plan = from_plan.lower()
    if from_requirement:
        if from_plan and from_plan.lower() != from_requirement.lower():
            _print_difference(setting.field, from_requirement, from_plan, from_requirement)
        text, source = from_requirement, REQUIREMENT
    elif from_plan:
        text, source = from_plan, PLAN
    else:
        return Resolved(setting.default, DEFAULT)
    if setting.field == "test_required":
        return Resolved(text.lower() not in _TEST_REQUIRED_NO, source)
    return Resolved(text, source)


def _normalize_human_approval(raw: str, origin: str) -> str | None:
    """Return ``"required"``, ``"auto"``, or ``None`` when *raw* states nothing.

    The first whitespace-delimited token is read, case-insensitively, with any
    surrounding backticks or asterisks dropped, so ``required``, ``**Required**``
    and ``required — a person signs off`` all read as ``"required"``.  Any
    other value (``yes``, ``true``, ``required.``, ``- required``) asks for
    something other than ``auto``, so it reads as ``"required"`` -- a release
    is never let through without a person on a value nobody recognised -- and
    one WARNING on stderr names the value, *origin* and the reading.
    """
    tokens = (raw or "").split()
    if not tokens:
        return None
    value = tokens[0].strip("`*").lower()
    if value in _HUMAN_APPROVAL_VALUES:
        return value
    print(
        f"[pm-materialize] WARNING: unrecognised human approval value '{raw.strip()}' in {origin}; "
        "read as 'required' (valid values: required, auto)",
        file=sys.stderr,
    )
    return "required"


def _human_approval_with_source(plan_value, requirements_text: str | None) -> Resolved:
    """Combine the two sides' human approval and say which side decided.

    ``required`` on either side wins; the source is the requirement when it
    says ``required`` (or, applying ``auto``, says ``auto``), else the plan
    when it states a value, else the default.
    """
    plan_setting = _normalize_human_approval(str(plan_value or ""), "the plan's human_approval_required")
    if requirements_text is None:
        return Resolved(plan_setting, PLAN) if plan_setting else Resolved("auto", DEFAULT)
    doc_raw = section_value(requirements_text, "Human Approval Required", closed_fences=True)
    doc_setting = _normalize_human_approval(doc_raw, "the requirements document's ## Human Approval Required")
    applied = "required" if "required" in (plan_setting, doc_setting) else "auto"
    if (plan_setting or "auto") != (doc_setting or "auto"):
        plan_shown = plan_setting or "absent"
        doc_shown = doc_setting or "absent"
        print(
            f"[pm-materialize] human approval: requirements document says '{doc_shown}', "
            f"plan says '{plan_shown}'; applying '{applied}'",
            file=sys.stderr,
        )
    if doc_setting == applied:
        return Resolved(applied, REQUIREMENT)
    if plan_setting == applied:
        return Resolved(applied, PLAN)
    return Resolved(applied, DEFAULT)


def resolve_human_approval(plan_value, requirements_text: str | None) -> str:
    """Return the human-approval setting the materializer applies: ``"required"`` or ``"auto"``.

    Combines the plan's ``human_approval_required`` field with the requirements
    document's ``## Human Approval Required`` section: ``required`` on either
    side wins, so a document asking for a person's sign-off gets the
    HUMAN-APPROVE gate whatever the plan says, and a plan asking for it still
    gets it when the document says ``auto`` or nothing.  An absent or blank
    value on a side reads as ``auto``; an unrecognised one is warned and read
    as ``required``.  A ``## Human Approval Required`` inside a closed fenced
    code block (a sample the document shows) is not the document's own.

    When the two sides disagree, one stderr line names both values and the one
    applied.  With no readable requirements document (*requirements_text* is
    ``None``) the plan's value alone decides and no comparison is logged.

    Parameters
    ----------
    plan_value:
        The plan JSON's ``human_approval_required`` value (``None`` when absent).
    requirements_text:
        Full text of the requirements document, or ``None`` when there is no
        readable document.
    """
    return _human_approval_with_source(plan_value, requirements_text).value


def requirement_sections(requirements_text: str | None) -> list:
    """Return the entries listed under a requirement's own ``## Sections``, in order.

    An entry is a top-level list item (``-``, ``*`` or a number such as ``1.``)
    with its text as written. An indented item (a sub-item below another) is not
    an entry, nor is a list item inside a fenced code block, and a
    ``## Sections`` heading inside a closed code block is not the section.
    No text, no ``## Sections``, or no list item under it reads as ``[]``.
    """
    if not requirements_text:
        return []
    body = read_section(requirements_text, "Sections", closed_fences=True)
    if not body:
        return []
    entries = []
    fence_token = None
    for line in body.splitlines():
        stripped = line.strip()
        if fence_token is not None:
            if is_fence_closer(stripped, fence_token):
                fence_token = None
            continue
        opener = match_fence_opener(stripped)
        if opener is not None:
            fence_token = opener[0]
            continue
        match = _SECTION_ENTRY_RE.match(line)
        if match:
            entries.append(match.group(1))
    return entries


def resolve_document_sections(
    plan: dict, requirements_text: str | None, *, warn: bool = True
) -> tuple[list, str]:
    """Return the document plan's section list and where it came from.

    A non-empty ``sections`` list in the plan wins (source ``"plan"``). When the
    plan's list is absent, empty or not a list, the entries under the
    requirement's own ``## Sections`` are used (source ``"requirement"``,
    :func:`requirement_sections`). When neither gives an entry the list is empty
    and the source is ``"none"``: the short pipeline (outline, draft, polish).
    A ``sections`` value that is not a list prints one WARNING on stderr unless
    *warn* is false; the result is the same either way.
    """
    plan_sections = plan.get("sections") or []
    if not isinstance(plan_sections, list):
        if warn:
            print(
                f"[pm-materialize] WARNING: 'sections' field is not a list "
                f"(got {type(plan_sections).__name__}); reading the requirement's ## Sections instead.",
                file=sys.stderr,
            )
        plan_sections = []
    if plan_sections:
        return plan_sections, "plan"
    brief_sections = requirement_sections(requirements_text)
    if brief_sections:
        return brief_sections, "requirement"
    return [], "none"


def requirement_source_branch(requirements_text: str | None) -> str:
    """Return the first value line of the requirement's ``## Source Branch``, or ``""``.

    The value is ``first_value_line`` of the section: blank, ``#`` and
    HTML-comment lines are skipped. The heading matches in any letter case,
    and one inside a closed fenced code block is not the requirement's own.
    ``None`` (no readable requirement) and a requirement without the heading
    read as ``""``.
    """
    if requirements_text is None:
        return ""
    return first_value_line(read_section(requirements_text, "Source Branch", closed_fences=True) or "")


def _source_branch_with_source(plan: dict, requirements_text: str | None) -> Resolved:
    from_plan = plan_text(plan, "source_branch", none_states_nothing=True)
    if from_plan:
        return Resolved(from_plan, PLAN)
    from_requirement = requirement_source_branch(requirements_text)
    if from_requirement and from_requirement.lower() != "none":
        return Resolved(from_requirement, REQUIREMENT)
    return Resolved("", DEFAULT)


def resolve_plan_source_branch(plan: dict, requirements_text: str | None) -> str:
    """Return the plan-level source branch: the plan's, else the requirement's, else ``""``.

    The plan's ``source_branch`` wins when it states a value other than
    ``none``; otherwise the requirement's ``## Source Branch``
    (:func:`requirement_source_branch`) when it is not ``none``. An empty
    string means neither side names one, so a caller can tell "nothing to
    fill in" from "fill in this value".
    """
    return _source_branch_with_source(plan, requirements_text).value


def _resolve_sections(setting: Setting, plan: dict, requirements_text: str | None, *, warn: bool = True) -> Resolved:
    sections, source = resolve_document_sections(plan, requirements_text, warn=warn)
    return Resolved(sections, DEFAULT if source == "none" else source)


def _resolve_source_branch(setting: Setting, plan: dict, requirements_text: str | None) -> Resolved:
    return _source_branch_with_source(plan, requirements_text)


def _resolve_human_approval(setting: Setting, plan: dict, requirements_text: str | None) -> Resolved:
    return _human_approval_with_source(plan.get(setting.field), requirements_text)


def _resolve_artifact_name(setting: Setting, plan: dict, requirements_text: str | None) -> Resolved:
    """The plan's value; else the requirement's value when it is a single word; else the default.

    The default (``""``) tells the caller to make the name from the
    requirement's file name.
    """
    from_plan = plan_text(plan, setting.field)
    if from_plan:
        return Resolved(from_plan, PLAN)
    if requirements_text is not None:
        value = section_value(requirements_text, setting.heading, closed_fences=True)
        word = first_word(value)
        if len(value.split()) == 1 and word and word.lower() != "none":
            return Resolved(word, REQUIREMENT)
    return Resolved(setting.default, DEFAULT)


def _resolve_source_documents(
    setting: Setting, plan: dict, requirements_text: str | None, *, warn: bool = True
) -> Resolved:
    """The plan's list only: a single text value is a list of one, anything else not a list is empty.

    A value that is neither text nor a list prints one WARNING on stderr unless
    *warn* is false; the result is the same either way.
    """
    raw = plan.get(setting.field) or []
    if isinstance(raw, str):
        raw = [raw] if raw.strip() else []
    if not isinstance(raw, list):
        if warn:
            print(
                f"[pm-materialize] WARNING: 'source_documents' field is not a list "
                f"(got {type(raw).__name__}); treating as empty.",
                file=sys.stderr,
            )
        raw = []
    if raw:
        return Resolved(raw, PLAN)
    return Resolved(list(setting.default), DEFAULT)


#: Each rule takes (setting, plan, requirements_text); the rules of document-only
#: rows also take the keyword ``warn``.
_RULES: dict[str, Callable[..., Resolved]] = {
    RULE_REQUIREMENT_FIRST_WORD: _resolve_requirement_first_word,
    RULE_EITHER_REQUIRED: _resolve_human_approval,
    RULE_PLAN_LIST_ELSE_REQUIREMENT_LIST: _resolve_sections,
    RULE_PLAN_ELSE_REQUIREMENT: _resolve_source_branch,
    RULE_PLAN_ELSE_REQUIREMENT_SINGLE_WORD: _resolve_artifact_name,
    RULE_PLAN_ONLY: _resolve_source_documents,
}


def resolve_settings(plan: dict, requirements_text: str | None) -> dict[str, Resolved]:
    """Return every setting of the table, keyed by plan field, with its value and source.

    *plan* is the deserialized plan JSON; *requirements_text* is the full
    text of the requirement, or ``None`` when there is no readable one (the
    plan then decides alone and no difference line is printed). Rows are
    resolved in table order, so difference lines and warnings come out in
    that order on stderr. A document-only row (``sections``,
    ``source_documents``) prints its malformed-value warning only when the
    resolved ``workflow_type``, an earlier row, is ``document``; its value is
    resolved the same way for every workflow type.
    """
    resolved: dict[str, Resolved] = {}
    for setting in SETTINGS:
        rule = _RULES[setting.rule]
        if setting.document_only:
            is_document = resolved["workflow_type"].value == "document"
            resolved[setting.field] = rule(setting, plan, requirements_text, warn=is_document)
        else:
            resolved[setting.field] = rule(setting, plan, requirements_text)
    return resolved
