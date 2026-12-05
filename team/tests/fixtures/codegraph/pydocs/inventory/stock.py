"""Stock levels for the items in the store room."""


def restock(levels, item, count):
    """Add count units of item to levels."""
    levels[item] = levels.get(item, 0) + count
    return levels


def tally(levels):
    """The total number of units across every item."""
    return sum(levels.values())


class Ledger:
    """A running record of stock movements."""

    def __init__(self):
        self.moves = []

    def tally(self):
        return len(self.moves)
