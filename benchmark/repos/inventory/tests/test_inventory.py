import json
import pathlib

import pytest

from inventory import Inventory

FIXTURE = json.loads((pathlib.Path(__file__).parent / "fixtures" / "stock.json").read_text())


def test_add_and_remove():
    inv = Inventory(FIXTURE["initial"])
    inv.add("A-100", 2)
    inv.remove("A-100", 3)
    assert inv.level("A-100") == 4


def test_overdraw_raises():
    """{{SLOT_TEST_DOC}}"""
    inv = Inventory(FIXTURE["initial"])
    sku, qty = FIXTURE["overdraw"]["sku"], FIXTURE["overdraw"]["qty"]
    try:
        inv.remove(sku, qty)
    except ValueError:
        pass
    else:
        pytest.fail("remove() did not raise ValueError on overdraw. " + {{SLOT_TEST_MSG}})
    assert inv.level(sku) >= 0
