#!/usr/bin/env python3
"""
token.py — HALT-AFTER token parser.

Reads a HALT-AFTER file's content string and returns the canonical lowercase
event token, or None when the content is invalid (unknown token).

Rules:
  - Parse with .strip().lower()
  - Empty string (after strip) defaults to 'rc'
  - Supported tokens: rc, pm, coder, writer, tester, cm
  - rc:vX.Y.Z (or rc:X.Y.Z) is also supported — it pins the drain to that
    release boundary.  The version is a whole X.Y.Z with nothing after it,
    the only form the drain check can compare.
  - Anything else: log a warning and return None (treat as absent)

The caller is responsible for logging or surfacing the None case; this module
only parses.
"""

import logging
import re

logger = logging.getLogger(__name__)

SUPPORTED_TOKENS = frozenset({"rc", "pm", "coder", "writer", "tester", "cm"})

# Pattern matching a versioned rc token: rc:v0.40.0 or rc:0.40.0, a whole
# X.Y.Z version with nothing after it.
_RC_VERSIONED_RE = re.compile(r"^rc:[vV]?\d+\.\d+\.\d+$")


def canonical_token(content: str) -> str | None:
    """Return *content* as a canonical event token, or ``None`` when it is not one.

    The one definition of the supported token set, without logging:
    :func:`parse_token` (the wake's reader) and the operator verb that arms
    a sentinel (``ops.write.halt_after``, which refuses a ``None`` before
    writing) both call it, so a token is accepted at write time exactly
    when the reader would accept it.

    Applies ``.strip()`` to *content*; an empty result defaults to
    ``'rc'``. A versioned rc token (``rc:vX.Y.Z`` or ``rc:X.Y.Z``, a whole
    version with nothing after it) is returned with its ``rc:`` prefix
    lowercased and its version as written; any other ``rc:`` token is not
    one, and any other token is lowercased and returned when it is in
    ``SUPPORTED_TOKENS``.

    Examples:
        >>> canonical_token('  RC\\n')
        'rc'
        >>> canonical_token('RC:v1.2.3')
        'rc:v1.2.3'
        >>> canonical_token('rcc') is None
        True
        >>> canonical_token('rc:v1.2') is None
        True
    """
    stripped = content.strip()

    # Empty file defaults to 'rc' — broadest drain, most intuitive default
    if not stripped:
        return "rc"

    # Check for a versioned rc token BEFORE lowercasing so the version keeps
    # the casing it was written with; only the "rc:" prefix is lowered.
    lower_prefix = stripped[:3].lower() if len(stripped) >= 3 else stripped.lower()
    if lower_prefix == "rc:" and _RC_VERSIONED_RE.match("rc:" + stripped[3:]):
        # Return canonical form: "rc:" prefix lowercased, version as written
        return "rc:" + stripped[3:]

    normalised = stripped.lower()
    return normalised if normalised in SUPPORTED_TOKENS else None


def parse_token(content: str) -> "str | None":
    """Parse a HALT-AFTER file's content into a canonical event token.

    Applies ``.strip()`` to *content* (preserving original case for the
    version, but lowercasing the ``rc`` prefix for normalisation).
    An empty result defaults to ``'rc'``.  Returns a supported lowercase token
    string on success, or ``None`` when the token is not in the supported set.

    In addition to the base supported tokens, this function accepts versioned
    rc tokens of the form ``rc:vX.Y.Z`` or ``rc:X.Y.Z`` -- a whole version
    with nothing after it.  The versioned token is returned
    as-is (after stripping surrounding whitespace) with the ``rc:`` prefix
    lowercased.  For example, ``"rc:v0.40.0"`` → ``"rc:v0.40.0"``.

    A ``None`` return must be treated as if the HALT-AFTER file were absent —
    the caller must NOT silently halt on an invalid token.  The token set
    itself is :func:`canonical_token`'s; this function adds the warning.

    Args:
        content: Raw file content of the HALT-AFTER sentinel file.

    Returns:
        A lowercase token string from the supported set (or a versioned rc
        token ``"rc:vX.Y.Z"``), or ``None`` for an invalid / unrecognised
        token.

    Examples:
        >>> parse_token('')
        'rc'
        >>> parse_token('  RC\\n')
        'rc'
        >>> parse_token('\\tcoder\\n')
        'coder'
        >>> parse_token('rc:v0.40.0')
        'rc:v0.40.0'
        >>> parse_token('deploy') is None
        True
    """
    token = canonical_token(content)
    if token is not None:
        return token

    logger.warning(
        "HALT-AFTER: invalid token %r (supported: %s, or rc:vX.Y.Z) — treating as absent",
        content.strip().lower(),
        ", ".join(sorted(SUPPORTED_TOKENS)),
    )
    return None


def describe_token(token: str) -> str:
    """Render a canonical HALT-AFTER token as operator-facing text.

    This is the one shared definition of "what does this token mean, in
    words" -- every surface that displays a HALT-AFTER token (a status
    bar, an arm confirmation, an audit entry, why.sh's --details posture
    pane) calls this instead of locally formatting the token, so none of
    them can drift from what the others say.

    A version-pinned token (``rc:vX.Y.Z``) names a release boundary, not a
    literal event word, so it renders as the boundary itself: ``until
    vX.Y.Z``. Every other token (the bare ``rc``, or one of the five role
    tokens ``pm``/``coder``/``writer``/``tester``/``cm``) already reads as
    a word an operator recognises, so it renders unchanged.

    Args:
        token: A canonical token as returned by parse_token() -- e.g.
            ``"rc"``, ``"coder"``, or ``"rc:v2.9.15"``. Not validated
            against SUPPORTED_TOKENS here; an unrecognised token is
            rendered unchanged, matching parse_token's own "unknown token
            passes through" fallback used elsewhere in this module.

    Returns:
        The operator-facing description string.

    Examples:
        >>> describe_token("rc")
        'rc'
        >>> describe_token("coder")
        'coder'
        >>> describe_token("rc:v2.9.15")
        'until v2.9.15'
    """
    if token.startswith("rc:"):
        return f"until {token[3:]}"
    return token
