"""Why does stock differ once it is read back from the target? Every case runs against both stand-ins:
the console's mock, and the connector talking to the fake Base server."""
import copy
import json

import httpx
import pytest

from backend import cutover
from backend.base_api import BaseApi
from backend.mock_base import MockBase
from tests.test_connectors import FakeBase

EXPORTED = 1000


def sheets(orders=(), returns=()):
    def product(row, sku, **k):
        return dict(row=row, sku=sku, name=k.pop("name", sku), parent_sku="", components="", hsn="6109", gst_rate="5", price="100", pack_size="") | k
    return dict(
        catalogue=[product(2, "TS-BLK-M"), product(3, "TS-BLK-L"), product(4, "TS-WHT-L"), product(5, "CAP"),
                   product(6, "GIFT", components="TS-BLK-M:1|CAP:1")],
        inventory=[dict(row=n, sku=s, location="X", qty="50", unit="piece") for n, s in enumerate(["TS-BLK-M", "TS-BLK-L", "TS-WHT-L", "CAP"], 2)],
        listings=[],
        orders=[dict(row=n, order_id=str(n), channel="shopify", sku=s, qty=str(q), unit_price="100", payment="cod", status=st)
                for n, (s, q, st) in enumerate(orders, 2)],
        returns=[dict(row=n, return_id=f"R{n}", channel="shopify", order_id=str(o), sku=s, qty=str(q), condition=c, restocked=r)
                 for n, (o, s, q, c, r) in enumerate(returns, 2)])


class Mock:
    def __init__(self, conn):
        self.conn, self.api = conn, MockBase(conn)

    def set_stock(self, sku, n):
        row = self.conn.execute("SELECT id, payload FROM target WHERE key=?", (sku,)).fetchone()
        self.api.update("product", row["id"], {**json.loads(row["payload"]), "stock": n})

    def copy(self, sku, spelled, n):
        payload = json.loads(self.conn.execute("SELECT payload FROM target WHERE key=?", (sku,)).fetchone()[0])
        self.api.add("product", spelled, {**payload, "sku": spelled, "stock": n})

    def order(self, number, *lines):
        self.api.add("order", f"shopify:{number}", dict(key=f"shopify:{number}", channel="shopify", payment="cod",
                                                       lines=[dict(sku=s, qty=q, unit_price=100) for s, q in lines]))


class Base:
    def __init__(self, conn):
        self.fake = FakeBase()
        self.api = BaseApi("tok", 7, 3, http=httpx.Client(transport=httpx.MockTransport(self.fake)), gap=0)

    def _find(self, sku):
        return next(p for p in self.fake.products.values() if p["sku"] == sku)

    def set_stock(self, sku, n):
        self._find(sku)["stock"] = {"bl_1": n}

    def copy(self, sku, spelled, n):
        self.fake.addInventoryProduct({k: v for k, v in copy.deepcopy(self._find(sku)).items() if k not in ("product_id", "tags")} | dict(sku=spelled, stock={"bl_1": n}))

    def order(self, number, *lines):
        self.fake.addOrder(dict(order_source="shopify", external_order_id=str(number), date_add=EXPORTED + 5, payment_method_cod=True,
                                products=[dict(sku=s, quantity=q, price_brutto=100.0) for s, q in lines]))


@pytest.fixture(params=[Mock, Base])
def world(request):
    conn = cutover.connect(":memory:")
    target = request.param(conn)

    def load(src):
        result = cutover.evaluate(conn, src)
        assert not result["issues"]
        cutover.load(conn, target.api, result, "t")
        assert target_reasons(src) == {}

    def target_reasons(src, field="stock"):
        state = cutover.reconcile(conn, cutover.evaluate(conn, src), target.api, EXPORTED)
        assert state["go"] == (not state["mismatches"])
        return {m["key"]: m["reason"] for m in state["mismatches"] if m["field"] == field}
    target.load, target.reasons = load, target_reasons
    return target


def test_duplicate_sku(world):
    world.load(sheets())
    world.copy("TS-BLK-M", "ts blk m", 7)
    assert world.reasons(sheets()) == {"TS-BLK-M": "Duplicate SKU: a second record in the target holds 7 more"}
    assert world.reasons(sheets(), "record") == {"TS-BLK-M": "Duplicate SKU: 2 records in the target (TS-BLK-M, ts blk m)"}


def test_combo_in_an_open_order_not_broken_into_parts(world):
    src = sheets([("TS-BLK-M", 2, "open"), ("GIFT", 3, "open"), ("CAP", 1, "open")])
    world.load(src)
    world.set_stock("TS-BLK-M", 48)
    world.set_stock("CAP", 49)
    assert set(world.reasons(src).values()) == {"Combo pack not broken into parts: 3 sold inside combos were not taken off"}


def test_combo_shipped_since_loading_not_broken_into_parts(world):
    world.load(sheets([("GIFT", 3, "open")]))
    after = sheets([("GIFT", 3, "fulfilled")])
    for r in after["inventory"]:
        if r["sku"] in ("TS-BLK-M", "CAP"):
            r["qty"] = "47"
    assert world.reasons(after) == dict.fromkeys(["TS-BLK-M", "CAP"], "Combo pack not broken into parts: 3 sold inside combos were not taken off")
    assert world.reasons(after, "record") == {"shopify:2": "Loaded earlier, now fulfilled in the sheets"}


def test_combo_ordered_after_the_export_not_broken_into_parts(world):
    world.load(sheets())
    world.order(900, ("TS-WHT-L", 1))
    world.order(901, ("GIFT", 4))
    world.set_stock("TS-WHT-L", 49)  # single items are taken off, so the combo's parts should have been too
    combo = "Combo pack not broken into parts: 4 sold inside combos were not taken off"
    assert world.reasons(sheets()) == {"TS-WHT-L": "Orders placed after the export: 1 sold (shopify:900)", "TS-BLK-M": combo, "CAP": combo}


def test_size_mix_up(world):
    world.load(sheets())
    world.set_stock("TS-BLK-M", 55)
    world.set_stock("TS-BLK-L", 45)
    assert world.reasons(sheets()) == {"TS-BLK-M": "Size mix-up with TS-BLK-L: M is +5, L is -5",
                                       "TS-BLK-L": "Size mix-up with TS-BLK-M: L is -5, M is +5"}


def test_opposite_gaps_in_another_colour_are_not_a_size_mix_up(world):
    world.load(sheets())
    world.set_stock("TS-BLK-M", 55)
    world.set_stock("TS-WHT-L", 45)
    assert set(world.reasons(sheets()).values()) == {"Changed in the target after loading. No known cause fits"}


def test_missed_return(world):
    world.load(sheets([("CAP", 2, "cancelled")]))
    after = sheets([("CAP", 2, "cancelled")], [(2, "CAP", 2, "sellable", "no")])
    assert world.reasons(after) == {"CAP": "Missed return: 2 came back but was not added"}


def test_orders_placed_after_the_export(world):
    world.load(sheets())
    world.order(900, ("CAP", 2))
    world.order(901, ("CAP", 1))
    world.set_stock("CAP", 47)
    assert world.reasons(sheets()) == {"CAP": "Orders placed after the export: 3 sold (shopify:900, shopify:901)"}
    assert set(world.reasons(sheets(), "record").values()) == {"Order placed after the export"}


def test_two_reasons_that_fit_are_unknown_and_both_shown(world):
    src = sheets([("CAP", 2, "cancelled")], [(2, "CAP", 2, "sellable", "no")])
    world.load(src)
    world.order(900, ("CAP", 2))
    world.set_stock("CAP", 50)
    assert world.reasons(src) == {"CAP": "Unknown. Could be: missed return: 2 came back but was not added; "
                                         "or orders placed after the export: 2 sold (shopify:900)"}


def test_gap_with_no_matching_cause_says_so(world):
    world.load(sheets())
    world.set_stock("CAP", 17)
    assert world.reasons(sheets()) == {"CAP": "Changed in the target after loading. No known cause fits"}
