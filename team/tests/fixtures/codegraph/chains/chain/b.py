"""The middle of the chain: calls C."""

from chain.c import step_c


def step_b():
    return step_c() * 2
