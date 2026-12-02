import json
import pathlib

from invoice import invoice_total, line_total

FIXTURE = json.loads((pathlib.Path(__file__).parent / "fixtures" / "orders.json").read_text())


def test_line_total():
    assert line_total(3, 2.5) == 7.5


def test_invoice_total_with_discount_and_tax():
    """{{SLOT_TEST_DOC}}"""
    order = FIXTURE["orders"][0]
    got = invoice_total(order["lines"], order["discount_pct"], order["tax_rate"])
    assert got == order["expected_total"], {{SLOT_TEST_MSG}}


def test_invoice_total_no_discount():
    order = FIXTURE["orders"][1]
    assert invoice_total(order["lines"], order["discount_pct"], order["tax_rate"]) == order["expected_total"]
