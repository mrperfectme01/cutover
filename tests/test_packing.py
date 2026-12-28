"""Packed order: invoice, then label, then status. Every case runs against both stand-ins:
the console's mock, and the connector talking to the fake Base server."""
import httpx
import pytest

from backend import cutover, packing
from backend.base_api import BaseApi
from backend.mock_base import BaseDown, MockBase
from tests.test_connectors import FakeBase
from tests.test_cutover import source

STATUSES = {"packed": 11, "ready to ship": 12, "cancelled": 13}


class Mock:
    def __init__(self, conn):
        self.conn, self.api = conn, MockBase(conn)

    def documents(self):
        return [r["kind"] for r in self.conn.execute("SELECT kind FROM documents ORDER BY id")]

    def refuse_label(self, on):
        self.api.fail_label = on

    def drop_product(self):
        self.conn.execute("DELETE FROM target WHERE entity='product'")


class Base:
    def __init__(self, conn):
        self.fake = FakeBase()
        self.api = BaseApi("tok", 7, 3, http=httpx.Client(transport=httpx.MockTransport(self.fake)), gap=0, packing=dict(
            statuses=STATUSES, series_id=1, courier_code="test", account_id=1, fields=[], weight=0.5))

    def documents(self):
        return ["invoice"] * len(self.fake.invoices) + ["label"] * len(self.fake.packages)

    def refuse_label(self, on):
        self.fake.refuse = {"createPackage": "postcode not served"} if on else {}

    def drop_product(self):
        self.fake.products.clear()


@pytest.fixture(params=[Mock, Base])
def shop(request):
    conn = cutover.connect(":memory:")
    s = request.param(conn)
    cutover.load(conn, s.api, cutover.evaluate(conn, source([{}])), "t")  # one cash-on-delivery order for A-1
    s.conn = conn
    s.id = conn.execute("SELECT target_id FROM load_items WHERE entity='order'").fetchone()[0]
    s.pack = lambda: packing.mark_packed(conn, s.api, s.id, "t")
    s.status = lambda: s.api.order(s.id)["status"]
    s.attention = lambda: [(r["step"], r["reason"]) for r in conn.execute("SELECT * FROM packing WHERE state='needs attention'")]
    return s


def after(shop, name, action):
    """Run action once, straight after the named API call has worked."""
    real = getattr(shop.api, name)

    def wrapped(*args):
        out = real(*args)
        setattr(shop.api, name, real)
        action()
        return out
    setattr(shop.api, name, wrapped)


def lose_reply():
    raise BaseDown("timeout")


def test_steps_run_in_order(shop):
    calls = []
    for name in ("create_invoice", "create_label", "set_status"):
        def spy(*args, name=name, real=getattr(shop.api, name)):
            calls.append((name, *args[1:]))
            return real(*args)
        setattr(shop.api, name, spy)
    assert shop.pack()["state"] == "done"
    assert calls == [("set_status", "packed"), ("create_invoice",), ("create_label",), ("set_status", "ready to ship")]
    assert shop.status() == "ready to ship" and shop.documents() == ["invoice", "label"] and not shop.attention()


def test_running_twice_makes_no_second_invoice_or_label(shop):
    first = shop.pack()
    assert shop.pack() == first
    shop.api.set_status(shop.id, "packed")  # someone moves it back by hand
    assert packing.run(shop.conn, shop.api, "t") == {shop.id: first}
    assert shop.documents() == ["invoice", "label"] and shop.status() == "ready to ship"


def test_order_packed_elsewhere_is_picked_up(shop):
    shop.api.set_status(shop.id, "packed")
    assert packing.run(shop.conn, shop.api, "t")[shop.id]["state"] == "done"
    assert packing.run(shop.conn, shop.api, "t") == {}


def test_cancelled_cod_order_creates_nothing(shop):
    shop.api.set_status(shop.id, "cancelled")
    shop.pack()
    assert shop.attention() == [("check", "Cash-on-delivery order was cancelled. Nothing was created. Put the goods back in stock")]
    assert shop.documents() == [] and shop.status() == "cancelled"


@pytest.mark.parametrize("name, documents, step", [("create_invoice", ["invoice"], "label"), ("create_label", ["invoice", "label"], "status")])
def test_cancelled_half_way_stops_and_says_what_to_undo(shop, name, documents, step):
    after(shop, name, lambda: shop.api.set_status(shop.id, "cancelled"))
    shop.pack()
    [(at, reason)] = shop.attention()
    assert at == step and "Cancel invoice" in reason and "do not ship" in reason
    assert shop.documents() == documents and shop.status() == "cancelled"


def test_missing_sku_stops_before_the_invoice(shop):
    shop.drop_product()
    shop.pack()
    assert shop.attention() == [("check", "SKU A-1 is not in the catalogue")]
    assert shop.documents() == [] and shop.status() == "packed"


def test_failed_label_keeps_the_invoice_and_retry_finishes(shop):
    shop.refuse_label(True)
    shop.pack()
    [(step, reason)] = shop.attention()
    assert step == "label" and "postcode not served" in reason
    assert shop.documents() == ["invoice"] and shop.status() == "packed"
    assert packing.run(shop.conn, shop.api, "t") == {}  # waits for a person
    shop.refuse_label(False)
    assert shop.pack()["state"] == "done"
    assert shop.documents() == ["invoice", "label"] and not shop.attention()


@pytest.mark.parametrize("name", ["create_invoice", "create_label"])
def test_lost_reply_then_retry_makes_no_second_document(shop, name):
    after(shop, name, lose_reply)
    shop.pack()
    assert "may or may not have gone through" in shop.attention()[0][1]
    assert shop.pack()["state"] == "done"
    assert shop.documents() == ["invoice", "label"]


def test_rollback_is_refused_once_an_order_has_an_invoice(shop):
    shop.pack()
    with pytest.raises(LookupError, match="invoices or labels"):
        cutover.rollback(shop.conn, shop.api, "t")


def test_database_from_another_version_is_refused(tmp_path):
    conn = cutover.connect(tmp_path / "x.db")
    conn.execute("PRAGMA user_version=1")
    conn.close()
    with pytest.raises(SystemExit, match="another version"):
        cutover.connect(tmp_path / "x.db")
