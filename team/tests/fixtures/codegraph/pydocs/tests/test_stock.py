from inventory.stock import restock, tally


def test_restock_adds_units():
    assert restock({}, "bolt", 3) == {"bolt": 3}


def test_tally_sums_units():
    assert tally({"bolt": 3, "nut": 4}) == 7
