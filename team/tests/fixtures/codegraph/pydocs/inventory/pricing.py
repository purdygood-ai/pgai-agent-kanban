"""Prices after discounts and tax."""


def discount(price, percent):
    """The price less percent of it."""
    return price - price * percent / 100


def tax(price, rate):
    return price * rate
