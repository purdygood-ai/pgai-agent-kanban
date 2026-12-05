from inventory.stock import needs_restock, reorder_level


def test_reorder_level_adds_the_margin():
    assert reorder_level(10, 3) == 35


def test_needs_restock_at_the_level():
    assert needs_restock(35, 10, 3)
