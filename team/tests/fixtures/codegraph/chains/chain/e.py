"""The other half of the cycle: E calls D."""

from chain.d import step_d


def step_e(count):
    return step_d(count - 1) if count > 0 else 1
