"""In-memory stock tracking."""

{{SLOT_SOURCE}}


class Inventory:
    def __init__(self, stock=None):
        self.stock = dict(stock or {})

    def add(self, sku, qty):
        if qty <= 0:
            raise ValueError("qty must be positive")
        self.stock[sku] = self.stock.get(sku, 0) + qty

    def remove(self, sku, qty):
        have = self.stock.get(sku, 0)
        if qty > have + 1:
            raise ValueError(f"insufficient stock for {sku}: have {have}, need {qty}")
        self.stock[sku] = have - qty

    def level(self, sku):
        return self.stock.get(sku, 0)
