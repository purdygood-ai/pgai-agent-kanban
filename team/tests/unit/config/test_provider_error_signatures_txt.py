"""Tests of ``config/provider-error-signatures.txt``: the class the shipped table gives a provider's output.

Both readers of the table are asked: the Python one and the bash one, which
matches in the strict mode every wake script runs in.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable

import pytest

from pgai_agent_kanban.lib import provider_signatures
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

OVERLOADED = "API Error: 529 Overloaded"
SAFEGUARD_STOP = "API Error: The provider's safeguards flagged this message and stopped the request."

# Each tail, and the class docs/overwatch.md ("The transient-error check") puts it in.
TAILS = {
    "refusal beside a transient error": (f"{OVERLOADED}\nAPI Error: 401 authentication_error", "refusal"),
    "billing beside a transient error": ('API Error: 429 {"code": "insufficient_quota"}', "billing"),
    "403 as the provider's status": ("API Error: 403 Request not allowed", "refusal"),
    "403 inside a request ID": (f"{OVERLOADED} (request ID req_011CWq403b)", "transient"),
    "signature split across a line": ("the account's usage\nlimit page", "none"),
    "signature far above the end of a long tail": (f"{OVERLOADED}\n" + "output of a tool\n" * 20_000, "transient"),
    "safeguard stop": (SAFEGUARD_STOP, "transient"),
    "refusal beside a safeguard stop": (f"{SAFEGUARD_STOP}\nAPI Error: 401 authentication_error", "refusal"),
    "safeguards named outside an API error": ("The safeguards of the API were checked.", "none"),
}


def _python_reader(tmp_path: pathlib.Path, tails: list[str]) -> list[str]:
    return [provider_signatures.classify(tail) or "none" for tail in tails]


def _bash_reader(tmp_path: pathlib.Path, tails: list[str]) -> list[str]:
    for number, tail in enumerate(tails):
        (tmp_path / f"{number}.log").write_text(tail, encoding="utf-8")
    result = run_bash(
        tmp_path,
        f"""\
set -euo pipefail
source scripts/lib/provider_signatures.sh
provider_signatures_load
for (( n = 0; n < {len(tails)}; n++ )); do
  provider_signature_class "$(cat "$TAILS/$n.log")" || echo none
done
""",
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_env={"TAILS": str(tmp_path)}),
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


@pytest.mark.rule("BLOCK-06")
@pytest.mark.parametrize("reader", [_python_reader, _bash_reader], ids=["python", "bash"])
def test_a_refusal_or_billing_error_outranks_a_transient_one_and_a_number_or_half_a_signature_is_neither(
    tmp_path: pathlib.Path, reader: Callable[[pathlib.Path, list[str]], list[str]]
):
    found = reader(tmp_path, [tail for tail, _ in TAILS.values()])

    assert dict(zip(TAILS, found, strict=True)) == {name: expected for name, (_, expected) in TAILS.items()}


@pytest.mark.rule("BLOCK-06")
def test_each_error_a_retry_cannot_cure_is_a_refusal_or_billing_and_never_transient():
    # The errors docs/overwatch.md ("The transient-error check") names, each beside a transient one.
    errors = {
        "API Error: 401 the login has expired": "refusal",
        "Not logged in \u00b7 Please run /login": "refusal",
        "API Error: 404 unknown model some-model": "refusal",
        "Claude AI usage limit reached|1768478400": "refusal",
        "usage_limit_exceeded": "refusal",
        "API Error: 429 quota exceeded": "billing",
        "API Error: 400 Your credit balance is too low": "billing",
    }

    found = {error: provider_signatures.classify(f"{OVERLOADED}\n{error}") for error in errors}

    assert found == errors


@pytest.mark.rule("BLOCK-06")
def test_a_401_that_is_not_the_providers_status_is_no_refusal():
    tails = [f"{OVERLOADED} (request ID req_011CWq401b)", f"{OVERLOADED}\napp.py:401: in connect", "401 passed"]

    assert [provider_signatures.classify(tail) for tail in tails] == ["transient", "transient", None]


# The two forms docs/OPERATIONS.md gives the stop ("The documentation-feedback safeguard retry").
@pytest.mark.rule("PROV-07")
@pytest.mark.parametrize(
    "stop",
    [
        "API Error: 400 [reasoning_extraction] the request was stopped",
        SAFEGUARD_STOP,
    ],
    ids=["detail", "wording"],
)
def test_a_safeguard_stop_is_a_transient_error_in_the_table(stop):
    assert provider_signatures.classify(stop) == "transient"
