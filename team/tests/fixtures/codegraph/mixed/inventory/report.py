"""Print the items that need restocking."""

from inventory.stock import needs_restock

ITEMS = {"bolts": (40, 10, 3), "nuts": (90, 10, 3)}


def restock_list(items):
    return sorted(name for name, (on_hand, use, lead) in items.items() if needs_restock(on_hand, use, lead))


def main():
    for name in restock_list(ITEMS):
        print(name)


if __name__ == "__main__":
    main()
