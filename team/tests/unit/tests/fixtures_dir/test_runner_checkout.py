"""Tests of tests/fixtures/runner_checkout.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.runner_checkout import build_certified_checkout, build_runner_checkout, sample_test

pytestmark = pytest.mark.rule("TEST-29")


@pytest.mark.parametrize("suite", ["unit", "integration"])
def test_a_run_of_a_sample_test_stays_inside_the_tests_own_root(tmp_path: pathlib.Path, suite: str):
    checkout = build_runner_checkout(tmp_path / "c", tmp_path / "c/repo", suite)
    root = 'pathlib.Path(os.environ["PGAI_AGENT_KANBAN_ROOT_PATH"])'
    name = checkout.sample("a", sample_test("a", f'(OUT / "root").write_text(str({root}))'), sample_test("b"))
    done = checkout.run("--files", name)
    assert done.returncode == 0, done.stderr
    assert checkout.ran == {"a", "b", "root"}
    assert pathlib.Path((checkout.out / "root").read_text(encoding="utf-8")).is_relative_to(tmp_path)
    assert len(checkout.suite_calls) == 1


def test_restore_puts_the_ledger_and_the_commit_of_the_green_run_back(throwaway_repo_template, tmp_path: pathlib.Path):
    certified = build_certified_checkout(throwaway_repo_template, tmp_path, "unit")
    records = certified.ledger.read_text(encoding="utf-8")
    assert '"exit"' in records
    certified.repo.commit("next.txt", "next\n")
    certified.ledger.write_text("", encoding="utf-8")
    certified.restore()
    assert certified.repo.git("rev-parse", "HEAD") == certified.commit
    assert certified.repo.git("status", "--porcelain") == ""
    assert certified.ledger.read_text(encoding="utf-8") == records
