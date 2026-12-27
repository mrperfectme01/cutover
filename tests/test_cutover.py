import json

import pytest

from backend import cutover, engine
from backend.mock_base import BaseDown, MockBase

cutover.BACKOFF = 0


@pytest.fixture
def conn():
    return cutover.connect(":memory:")


def source(orders=(), stock="5", **product):
    base = dict(row=2, sku="A-1", name="A", parent_sku="", components="", hsn="6109", gst_rate="5", price="100")
    return dict(
        catalogue=[{**base, **product}], listings=[],
        inventory=[dict(row=2, sku="A-1", location="X", qty=stock)],
        orders=[{**dict(row=i, order_id=str(i), channel="shopify", sku="a1", qty="1", unit_price="100",
                        payment="cod", status="open"), **o} for i, o in enumerate(orders, 2)])


def codes(src):
    return [i["code"] for i in engine.evaluate(src)["issues"]]


def resolve_all(conn, src):
    fixes = {"MISSING_HSN": "6115", "INVALID_GST": "5", "BAD_STOCK": "10"}
    for _ in range(50):
        issues = cutover.evaluate(conn, src)["issues"]
        if not issues:
            return
        i = issues[0]
        value = fixes.get(i["code"], i["suggestion"])
        cutover.decide(conn, src, "t", i["entity"], i["row"], i["field"], value)
    pytest.fail(f"still open: {issues}")


def test_sample_data_raises_every_planted_problem():
    assert set(codes(engine.read_sources())) == {
        "DUPLICATE_SKU", "MISSING_HSN", "INVALID_GST", "ORPHAN_VARIANT", "BUNDLE_COMPONENT", "BAD_STOCK",
        "UNMAPPED_SKU", "PRICE_CONFLICT", "DUPLICATE_ORDER", "OVERSOLD"}


@pytest.mark.parametrize("change, code", [
    (dict(gst_rate="12"), "INVALID_GST"), (dict(hsn=""), "MISSING_HSN"), (dict(price="abc"), "BAD_PRICE"),
    (dict(parent_sku="NOPE"), "ORPHAN_VARIANT"), (dict(components="NOPE:1"), "BUNDLE_COMPONENT"), (dict(stock="-1"), "BAD_STOCK")])
def test_bad_product_is_held(change, code):
    result = engine.evaluate(source(**change))
    assert code in [i["code"] for i in result["issues"]] and not result["products"]


def test_overselling_is_flagged():
    result = engine.evaluate(source([dict(qty="4"), dict(qty="2")]))
    assert [i["code"] for i in result["issues"]] == ["OVERSOLD"] and len(result["orders"]) == 1


@pytest.mark.parametrize("status", ["cancelled", "returned"])
def test_cancelled_cod_and_returned_orders_reserve_nothing(status):
    result = engine.evaluate(source([dict(qty="4", status=status), dict(qty="5")]))
    assert not result["issues"] and [o["qty"] for o in result["orders"]] == [5]


def test_duplicate_order_goes_to_review():
    assert codes(source([dict(order_id="9"), dict(order_id="9")])) == ["DUPLICATE_ORDER"] * 2


def test_bad_fix_reopens_the_issue_and_unknown_issue_is_refused(conn):
    src = source(gst_rate="12")
    cutover.decide(conn, src, "t", "catalogue", 2, "gst_rate", "28")
    assert cutover.evaluate(conn, src)["issues"][0]["value"] == "28"
    with pytest.raises(LookupError):
        cutover.decide(conn, src, "t", "catalogue", 2, "price", "1")


def test_outage_then_resume_reaches_go_without_duplicates(conn):
    src = engine.read_sources()
    assert not cutover.reconcile(conn, cutover.evaluate(conn, src))["go"]
    resolve_all(conn, src)
    result = cutover.evaluate(conn, src)
    assert cutover.load(conn, MockBase(conn, outage_after=7), result, "t") == dict(status="interrupted", loaded=7)
    assert not cutover.reconcile(conn, result)["go"]
    total = len(cutover.expected(result))
    assert cutover.load(conn, MockBase(conn), result, "t") == dict(status="finished", loaded=total - 7)
    assert cutover.reconcile(conn, result)["go"]
    assert conn.execute("SELECT COUNT(*) FROM target").fetchone()[0] == total


def test_lost_reply_does_not_create_a_second_order(conn):
    class LosesFirstReply(MockBase):
        lost = False

        def add(self, *args):
            target_id = super().add(*args)
            if not self.lost:
                self.lost = True
                raise BaseDown("timeout")
            return target_id

    result = engine.evaluate(source([{}]))
    assert cutover.load(conn, LosesFirstReply(conn), result, "t")["status"] == "finished"
    assert cutover.reconcile(conn, result)["go"]


def test_record_changed_after_loading_is_updated(conn):
    src = source()
    src["listings"] = [dict(row=2, channel="shopify", sku="A-ONE", title="A", price="100")]
    cutover.load(conn, MockBase(conn), cutover.evaluate(conn, src), "t")
    cutover.decide(conn, src, "t", "listings", 2, "sku", "A-1")
    result = cutover.evaluate(conn, src)
    assert not cutover.reconcile(conn, result)["go"]
    assert cutover.load(conn, MockBase(conn), result, "t")["loaded"] == 1
    assert cutover.reconcile(conn, result)["go"]


def test_drift_in_target_blocks_go_live(conn):
    result = engine.evaluate(source([{}]))
    cutover.load(conn, MockBase(conn), result, "t")
    row = conn.execute("SELECT id, payload FROM target WHERE entity='product'").fetchone()
    conn.execute("UPDATE target SET payload=? WHERE id=?", (json.dumps({**json.loads(row["payload"]), "stock": 4}), row["id"]))
    assert not cutover.reconcile(conn, result)["go"]


def test_rollback_removes_only_our_records(conn):
    MockBase(conn).add("order", "someone-else", {})
    result = engine.evaluate(source([{}]))
    cutover.load(conn, MockBase(conn), result, "t")
    assert cutover.rollback(conn, MockBase(conn), "t")["removed"] == 2
    assert [r["key"] for r in conn.execute("SELECT key FROM target")] == ["someone-else"]
