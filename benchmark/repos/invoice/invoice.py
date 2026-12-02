"""Invoice calculations."""

{{SLOT_SOURCE}}


def line_total(qty, unit_price):
    return qty * unit_price


def invoice_total(lines, discount_pct=0.0, tax_rate=0.0):
    """Subtotal of all lines, minus a percentage discount, plus tax on the discounted amount."""
    subtotal = sum(line_total(q, p) for q, p in lines)
    taxed = subtotal * (1 + tax_rate)
    return round(taxed - subtotal * discount_pct / 100, 2)
