#!/usr/bin/env python3
"""
stack_flag_refusal.py -- the one signature of a Claude CLI refusing
``--append-subagent-system-prompt-file`` as a flag it does not know.

Both readers of that refusal use this module: the wake's
``claude_cli_rejected_stack_flag`` (``team/scripts/lib/provider_claude.sh``,
through ``pp_run_ops``) and the subagent-prompt canary
(``pgai_agent_kanban.lib.subagent_prompt_canary``, by import). The same
output is therefore a refusal to both or to neither.

The signature: some line of the output names the flag together with
"unknown" or "unrecognized" (or "unrecognised") followed by "option",
"argument" or "flag", case-insensitively -- the way an option parser
refuses a flag it does not know, for example (an example: the real CLI's
wording is not pinned)::

    error: unknown option '--append-subagent-system-prompt-file'

A line whose first non-blank character is ``{`` or ``[`` is a JSON payload
-- the agent's own result text, which may quote the error -- and never
matches. Output that names the flag only on other lines, or names another
flag, does not match; nor does the CLI-too-old-for-model signature
(``claude_cli_too_old_for_model``), which names no flag.

Usage:
    python3 -m pgai_agent_kanban.lib.stack_flag_refusal < OUTPUT

The provider output is read from stdin as UTF-8 (undecodable bytes are
replaced); it can be larger than one command-line argument may be. Exit 0
when it carries the signature, 1 when it does not, 2 on a usage error.
``--help`` prints the usage and exits 0.

Public API:
    FLAG
    refuses_flag(output) -> bool
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence

__all__ = ["FLAG", "main", "refuses_flag"]

#: The CLI flag whose refusal this module recognises.
FLAG = "--append-subagent-system-prompt-file"

_REFUSAL_WORDS = re.compile(r"(unknown|unrecogni[sz]ed)\s+(option|argument|flag)", re.IGNORECASE)

EXIT_REFUSED = 0
EXIT_NOT_REFUSED = 1
EXIT_USAGE = 2


def refuses_flag(output: str) -> bool:
    """True when a non-JSON line of the CLI's *output* names :data:`FLAG` as an unknown option, argument or flag."""
    for line in output.split("\n"):
        if FLAG not in line or line.lstrip().startswith(("{", "[")):
            continue
        if _REFUSAL_WORDS.search(line):
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    """Read provider output on stdin; return 0 when it refuses :data:`FLAG`, else 1 (2 on a usage error)."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.stack_flag_refusal",
        description=(
            f"Exit 0 when the Claude CLI output on stdin refuses {FLAG} as an unknown option, argument or "
            "flag on a line that is not a JSON payload; exit 1 when it does not."
        ),
        epilog=(
            "Exit codes: 0 refused; 1 not refused; 2 usage error.\n\n"
            "Example (prints 0):\n"
            f"  printf '%s\\n' \"error: unknown option '{FLAG}'\" \\\n"
            "      | python3 -m pgai_agent_kanban.lib.stack_flag_refusal; echo $?"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    try:
        parser.parse_args(None if argv is None else list(argv))
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else EXIT_USAGE
    output = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    return EXIT_REFUSED if refuses_flag(output) else EXIT_NOT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
