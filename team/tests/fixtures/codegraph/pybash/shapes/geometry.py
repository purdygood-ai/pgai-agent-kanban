"""Areas and perimeters of rectangles."""


def area(width, height):
    """The area of a width-by-height rectangle."""
    return width * height


def perimeter(width, height):
    # Two of each side.
    return 2 * (width + height)


class Rectangle:
    """A rectangle with a width and a height."""

    def __init__(self, width, height):
        self.width = width
        self.height = height

    def area(self):
        return area(self.width, self.height)

    def perimeter(self):
        return perimeter(self.width, self.height)
