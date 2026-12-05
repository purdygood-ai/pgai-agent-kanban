"""Helpers for the entry point."""

FACTOR = 3


def scale(value):
    """The value times the factor."""
    return value * FACTOR


def describe(value):
    """A short text for one value."""
    return f"{value} scaled is {scale(value)}"
