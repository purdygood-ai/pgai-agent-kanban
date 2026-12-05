"""One half of a cycle: D calls E."""

from chain.e import step_e


def step_d(count):
    return step_e(count - 1) if count > 0 else 0
