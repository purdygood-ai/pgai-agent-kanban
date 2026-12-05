"""Print the changelog heading."""

from version import version


def heading():
    return f"## {version()}"
