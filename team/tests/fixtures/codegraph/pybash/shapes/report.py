"""Print a one-line summary of a rectangle."""

from shapes.geometry import Rectangle


def describe(rect):
    # One line: area, then perimeter.
    return f"area={rect.area()} perimeter={rect.perimeter()}"


def main():
    print(describe(Rectangle(2, 3)))


if __name__ == "__main__":
    main()
