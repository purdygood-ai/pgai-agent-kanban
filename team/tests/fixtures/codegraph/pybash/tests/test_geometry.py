from shapes.geometry import Rectangle, area


def test_area():
    assert area(2, 3) == 6


def test_rectangle_perimeter():
    # 2 * (2 + 3)
    assert Rectangle(2, 3).perimeter() == 10
