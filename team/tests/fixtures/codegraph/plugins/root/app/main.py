"""The command entry point."""

from app.helper import scale


def main(values):
    """Scale every value and return the total."""
    total = 0
    for value in values:
        total += scale(value)
    return total


if __name__ == "__main__":
    print(main([1, 2, 3]))
