"""The start of the chain: calls B."""

from chain.b import step_b


def step_a():
    return step_b() + 1


def label_a():
    return "a"
