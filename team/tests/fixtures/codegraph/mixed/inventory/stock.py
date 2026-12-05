"""Reorder levels for stocked items."""


def reorder_level(daily_use, lead_days, margin=5):
    """The stock level at which an item is reordered."""
    return daily_use * lead_days + margin


def needs_restock(on_hand, daily_use, lead_days):
    # At or below the reorder level.
    return on_hand <= reorder_level(daily_use, lead_days)
