import json
import random

import pytest
from openpyxl import load_workbook

from backend import cutover, engine
from backend.mock_base import BaseDown, BaseRejected, MockBase
from backend.sources import SourceError, read_sources
from bench import planted

cutover.BACKOFF = 0


@pytest.fixture
def conn():
    return cutover.connect(":memory:")


def source(orders=(), qty="5", returns=(), unit="piece", **product):
    base = dict(row=2, sku="A-1", name="A", parent_sku="", components="", hsn="6109", gst_rate="5", price="100", pack_size="")
    return dict(
        catalogue=[{**base, **product}], listings=[],
        inventory=[dict(row=2, sku="A-1", location="X", qty=qty, unit=unit)],
        orders=[{**dict(row=i, order_id=str(i), channel="shopify", sku="a1", qty="1", unit_price="100",
                        payment="cod", status="open"), **o} for i, o in enumerate(orders, 2)],
        returns=[{**dict(row=i, return_id=f"R{i}", order_id="2", channel="shopify", sku="a1", qty="1",
                         condition="sellable", restocked="no"), **r} for i, r in enumerate(returns, 2)])


def codes(src):
    return [i["code"] for i in engine.evaluate(src)["issues"]]


def resolve_all(conn, src):
    fixes = {"MISSING_HSN": "6115", "INVALID_GST": "5", "BAD_STOCK": "10", "NO_PACK_SIZE": "12", "RETURN_CONDITION": "sellable"}
    for _ in range(60):
        issues = cutover.evaluate(conn, src)["issues"]
        if not issues:
            return
        i = issues[0]
        cutover.decide(conn, src, "t", i["entity"], i["row"], i["field"], fixes.get(i["code"], i["suggestion"]))
    pytest.fail(f"still open: {issues}")


# Checks

def test_sample_data_raises_every_planted_problem():
    assert set(codes(read_sources("data"))) == {
        "DUPLICATE_SKU", "MISSING_HSN", "INVALID_GST", "ORPHAN_VARIANT", "BUNDLE_COMPONENT", "BAD_STOCK", "NO_PACK_SIZE",
        "UNMAPPED_SKU", "PRICE_CONFLICT", "SIZE_MISMATCH", "DUPLICATE_ORDER", "RETURN_CONDITION", "RETURN_NO_ORDER"}


@pytest.mark.parametrize("change, code", [
    (dict(gst_rate="12"), "INVALID_GST"), (dict(hsn=""), "MISSING_HSN"), (dict(price="abc"), "BAD_PRICE"),
    (dict(parent_sku="NOPE"), "ORPHAN_VARIANT"), (dict(components="NOPE:1"), "BUNDLE_COMPONENT"), (dict(qty="-1"), "BAD_STOCK"),
    (dict(sku="A-1-M", name="A / L"), "SIZE_MISMATCH"), (dict(unit="box"), "UNKNOWN_UNIT"), (dict(unit="carton"), "NO_PACK_SIZE")])
def test_bad_product_is_held(change, code):
    result = engine.evaluate(source(**change))
    assert code in [i["code"] for i in result["issues"]] and not result["products"]


def test_blank_sku_does_not_hold_everything_else():
    src = source()
    src["catalogue"].append({**src["catalogue"][0], "row": 3, "sku": ""})
    assert [p["sku"] for p in engine.evaluate(src)["products"]] == ["A-1"]


@pytest.mark.parametrize("text, size", [("Men's Tee / M", "M"), ("Tee Medium", "M"), ("Hoodie 2XL", "XXL"), ("Women's Tote", None)])
def test_title_size(text, size):
    assert engine.title_size(text) == size


def test_pack_size_conversion_turns_cartons_into_pieces():
    assert engine.evaluate(source(qty="3", unit="carton", pack_size="12"))["products"][0]["stock"] == 36


def test_overselling_shows_once_a_person_types_the_stock_even_if_the_product_is_still_on_hold(conn):
    src = source([dict(qty="99")], unit="carton", hsn="")
    cutover.decide(conn, src, "t", "catalogue", 2, "pack_size", "")
    assert {i["code"] for i in cutover.evaluate(conn, src)["issues"]} == {"NO_PACK_SIZE", "MISSING_HSN"}
    fixed = engine.apply_decisions(src, {("catalogue", 2, "stock"): "50"})
    assert {i["code"] for i in engine.evaluate(fixed)["issues"]} == {"MISSING_HSN", "OVERSOLD"}


def test_overselling_is_flagged():
    result = engine.evaluate(source([dict(qty="4"), dict(qty="2")]))
    assert [i["code"] for i in result["issues"]] == ["OVERSOLD"] and len(result["orders"]) == 1


def test_cancelled_cod_orders_reserve_nothing():
    result = engine.evaluate(source([dict(qty="4", status="cancelled"), dict(qty="5")]))
    assert not result["issues"] and result["orders"][0]["lines"][0]["qty"] == 5


def test_same_item_twice_in_an_order_goes_to_review():
    assert codes(source([dict(order_id="9"), dict(order_id="9")])) == ["DUPLICATE_ORDER"] * 2


@pytest.mark.parametrize("bad", [dict(status="pendng"), dict(qty="x"), dict(sku="B-2")])
def test_one_bad_line_holds_the_whole_order(bad):
    src = source([dict(order_id="9"), dict(order_id="9", sku="C-3", **{k: v for k, v in bad.items() if k != "sku"}) | bad])
    src["catalogue"].append({**src["catalogue"][0], "row": 3, "sku": "C-3"})
    src["inventory"].append({**src["inventory"][0], "row": 3, "sku": "C-3"})
    result = engine.evaluate(src)
    assert len(result["issues"]) == 1 and not result["orders"]


# Returns

@pytest.mark.parametrize("condition, restocked, stock", [
    ("sellable", "no", 6), ("sellable", "yes", 5), ("damaged", "no", 5), ("damaged", "yes", 4), ("in transit", "no", 5)])
def test_return_moves_stock_only_when_it_should(condition, restocked, stock):
    result = engine.evaluate(source([dict(status="returned")], returns=[dict(condition=condition, restocked=restocked)]))
    assert not result["issues"] and result["products"][0]["stock"] == stock


@pytest.mark.parametrize("status, ret, code", [
    ("returned", dict(condition=""), "RETURN_CONDITION"), ("returned", dict(restocked=""), "RETURN_RESTOCKED"),
    ("returned", dict(condition="in transit", restocked="yes"), "RETURN_RESTOCKED"), ("returned", dict(qty="2"), "RETURN_QTY"),
    ("open", {}, "RETURN_ON_OPEN_ORDER"), ("cancelled", dict(order_id="77"), "RETURN_NO_ORDER")])
def test_unclear_return_holds_the_product(status, ret, code):
    result = engine.evaluate(source([dict(status=status)], returns=[ret]))
    assert [i["code"] for i in result["issues"]] == [code] and not result["products"]


def test_returned_order_without_a_return_record_is_flagged():
    assert codes(source([dict(status="returned")])) == ["RETURN_MISSING"]


# Size check on listings

def sized():
    src = source([dict(sku="T-M")], sku="T", name="Tee")
    src["catalogue"] += [{**src["catalogue"][0], "row": n, "sku": f"T-{s}", "name": f"Tee / {s}", "parent_sku": "T"} for n, s in ((3, "M"), (4, "L"))]
    src["inventory"] = [{**src["inventory"][0], "row": n, "sku": f"T-{s}"} for n, s in ((2, "M"), (3, "L"))]
    src["listings"] = [dict(row=2, channel="shopify", sku="T-M", title="Tee L", price="100")]
    return src


def test_wrong_size_listing_also_questions_its_orders(conn):
    src = sized()
    assert [(i["entity"], i["code"], i["suggestion"]) for i in cutover.evaluate(conn, src)["issues"]] == [
        ("listings", "SIZE_MISMATCH", "T-L"), ("orders", "SIZE_MISMATCH", None)]
    cutover.decide(conn, src, "t", "listings", 2, "sku", "T-L")
    assert [i["entity"] for i in cutover.evaluate(conn, src)["issues"]] == ["orders"]  # still asks about the order
    cutover.decide(conn, src, "t", "orders", 2, "sku", "T-M")  # the reviewer may confirm the SKU as it is
    result = cutover.evaluate(conn, src)
    assert not result["issues"] and result["orders"][0]["lines"][0]["sku"] == "T-M"


def test_corrected_return_still_finds_its_order(conn):
    src = sized()
    src["orders"][0]["status"] = "returned"
    src["returns"] = [dict(row=2, return_id="R1", channel="shopify", order_id="2", sku="T-M", qty="1", condition="sellable", restocked="no")]
    cutover.decide(conn, src, "t", "listings", 2, "sku", "T-L")
    cutover.decide(conn, src, "t", "returns", 2, "sku", "T-L")
    result = cutover.evaluate(conn, src)
    assert not result["issues"] and {p["sku"]: p["stock"] for p in result["products"]} == {"T": None, "T-M": 5, "T-L": 6}


def test_leaving_the_listing_out_still_questions_its_orders(conn):
    src = sized()
    cutover.decide(conn, src, "t", "listings", 2, "sku", None)
    assert [(i["entity"], i["code"]) for i in cutover.evaluate(conn, src)["issues"]] == [("orders", "SIZE_MISMATCH")]


def suggestion(listed, *catalogue, title="", entity="listings"):
    src = source([dict(sku=listed)] if entity == "orders" else ())
    src["catalogue"] = [{**src["catalogue"][0], "row": n, "sku": s, "name": s} for n, s in enumerate(catalogue, 2)]
    src["inventory"] = [{**src["inventory"][0], "row": n, "sku": s} for n, s in enumerate(catalogue, 2)]
    if entity == "listings":
        src["listings"] = [dict(row=2, channel="shopify", sku=listed, title=title, price="100")]
    found = [i for i in engine.evaluate(src)["issues"] if i["entity"] == entity]
    assert [i["code"] for i in found] == ["UNMAPPED_SKU"]
    return found[0]["suggestion"]


def test_xl_listing_never_gets_l_as_a_suggestion():
    assert suggestion("TS-BLK-XL", "TS-BLK-L") is None


@pytest.mark.parametrize("entity", ["listings", "orders"])
@pytest.mark.parametrize("join", ["-", "_", " ", ""])
def test_no_size_is_ever_suggested_for_another(join, entity):
    codes = ["XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL", "4XL", "5XL"]
    for listed in codes:
        others = [f"TS-BLK-{s}" for s in codes if engine.SIZES[s] != engine.SIZES[listed]]
        assert suggestion(join.join(["TS", "BLK", listed]), *others, entity=entity) is None


@pytest.mark.parametrize("entity", ["listings", "orders"])
@pytest.mark.parametrize("listed, other", [
    ("SOCK-6PK", "SOCK-3PK"), ("SOCK-3PK", "SOCK-6PK"), ("SOCK6PK", "SOCK3PK"), ("SOCK-6-PACK", "SOCK-3-PACK"),
    ("SOCK-12PK", "SOCK-2PK"), ("SOCK-PK6", "SOCK-PK3"), ("SOCK", "SOCK-3PK"), ("SOCK-3PK", "SOCK"), ("JEAN-34", "JEAN-32")])
def test_no_pack_count_is_ever_suggested_for_another(listed, other, entity):
    assert suggestion(listed, other, entity=entity) is None


def test_title_can_rule_a_suggestion_out():
    assert suggestion("SOCKS-3PK", "SOCK-3PK", title="Crew socks, pack of 6") is None
    assert suggestion("TSH-BLK-L", "TS-BLK-L", title="Black tee XL") is None


def test_safe_suggestions_still_work():
    assert suggestion("TSHRT-WHT-M", "TS-WHT-L", "TS-WHT-M") == "TS-WHT-M"
    assert suggestion("TSHBLKXL", "TS-BLK-L", "TS-BLK-XL", title="Black tee XL") == "TS-BLK-XL"
    assert suggestion("TSHBLKXL", "TS-BLK-L", "TS-BLK-XL") is None  # run together, so the colour is not clear
    assert suggestion("TS-BLACK-M", "TS-BLU-M", "TS-BLK-M") == "TS-BLK-M"
    assert suggestion("SOCKS-3PK", "SOCK-6PK", "SOCK-3PK") == "SOCK-3PK"


# Colour check

def test_blue_listing_never_gets_black_as_a_suggestion():
    assert suggestion("TS-BLU-M", "TS-BLK-M", title="Tee - Blue - M") is None


@pytest.mark.parametrize("entity", ["listings", "orders"])
def test_unreadable_colour_code_gets_no_suggestion(entity):
    assert suggestion("CAP-REG", "CAP-RED", entity=entity) is None
    assert suggestion("TS-BLX-M", "TS-BLK-M", entity=entity) is None
    assert suggestion("TS-TEL-M", "TS-TEA-M", entity=entity) is None  # codes the colour list does not know


@pytest.mark.parametrize("entity", ["listings", "orders"])
@pytest.mark.parametrize("join", ["-", "_", " ", ""])
def test_no_colour_is_ever_suggested_for_another(join, entity):
    for listed, name in engine.COLOURS.items():
        others = [f"TS-{code}-M" for code, other in engine.COLOURS.items() if other != name]
        assert suggestion(join.join(["TS", listed, "M"]), *others, entity=entity) is None


def test_title_colour_can_rule_a_suggestion_out():
    assert suggestion("TSH-BLK-M", "TS-BLK-M", title="Tee Navy Blue M") is None
    assert suggestion("TSH-BLU-M", "TS-BLU-M", title="Tee Light Blue M") is None
    assert suggestion("TSH-BLK-M", "TS-BLK-M", title="Tee Black M") == "TS-BLK-M"


@pytest.mark.parametrize("sku, name, flagged", [
    ("TS-BLK-M", "Tee Blue / M", True), ("TS-NVY-M", "Tee Black / M", True), ("TS-NVY-M", "Tee Navy Blue / M", False),
    ("TS-BLU-M", "Tee Light Blue / M", False), ("TS-GRY-M", "Tee Gray / M", False), ("TS-BLK-M", "Tee Black and White / M", False),
    ("TS-XYZ-M", "Tee Blue / M", False), ("TS-BLK-M", "Tee / M", False)])
def test_catalogue_row_whose_sku_and_name_disagree_on_colour(sku, name, flagged):
    src = source(sku=sku, name=name)
    src["inventory"][0]["sku"] = sku
    result = engine.evaluate(src)
    assert [i["code"] for i in result["issues"]] == ["COLOUR_MISMATCH"] * flagged
    assert len(result["products"]) == (not flagged)


def test_reviewer_can_confirm_a_colour_name(conn):
    src = source(sku="TS-BLK-M", name="Orange Juice Tee / M")
    src["inventory"][0]["sku"] = "TS-BLK-M"
    cutover.decide(conn, src, "t", "catalogue", 2, "name", "Orange Juice Tee / M")
    assert not cutover.evaluate(conn, src)["issues"]


def coloured(*titles):
    """Black and blue tees; each title is a store listing under the black SKU, with one order."""
    src = source([dict(sku="T-BLK-M")])
    src["catalogue"] = [{**src["catalogue"][0], "row": n, "sku": f"T-{c}-M", "name": f"Tee {name} / M"} for n, c, name in ((2, "BLK", "Black"), (3, "BLU", "Blue"))]
    src["inventory"] = [{**src["inventory"][0], "row": n, "sku": f"T-{c}-M"} for n, c in ((2, "BLK"), (3, "BLU"))]
    src["listings"] = [dict(row=n, channel="shopify", sku="T-BLK-M", title=t, price="100") for n, t in enumerate(titles, 2)]
    return [(i["entity"], i["row"], i["code"], i["suggestion"]) for i in engine.evaluate(src)["issues"]]


def test_listing_under_the_wrong_colour_also_questions_its_orders():
    assert coloured("Tee - Blue - M") == [("listings", 2, "COLOUR_MISMATCH", None), ("orders", 2, "COLOUR_MISMATCH", None)]


def test_two_wrong_listings_on_one_sku_each_keep_their_own_reason():
    src = sized()
    src["listings"].append(dict(row=3, channel="shopify", sku="T-M", title="Tee XL", price="100"))
    issues = [(i["entity"], i["row"], i["suggestion"], i["message"]) for i in engine.evaluate(src)["issues"]]
    assert issues == [("listings", 2, "T-L", "SKU T-M, but the title says L: Tee L"), ("listings", 3, None, "SKU T-M, but the title says XL: Tee XL"),
                      ("orders", 2, None, "Ordered as T-M, but that listing's title says L or XL")]


def test_right_listing_is_left_alone_when_another_has_the_wrong_colour():
    assert coloured("Tee - Black - M", "Tee - Blue - M") == [
        ("listings", 3, "COLOUR_MISMATCH", None), ("orders", 2, "COLOUR_MISMATCH", None)]


def test_mistyped_order_is_not_pointed_at_a_sku_that_is_in_doubt():
    src = sized()
    src["orders"][0]["sku"] = "TT-M"
    assert [i["suggestion"] for i in engine.evaluate(src)["issues"] if i["entity"] == "orders"] == [None]
    src["listings"][0]["title"] = "Tee M"
    assert [i["suggestion"] for i in engine.evaluate(src)["issues"]] == ["T-M"]


def test_wrong_size_suggestion_keeps_the_colour():
    src = sized()
    for r, sku in zip(src["catalogue"][1:], ("T-BLK-M", "T-WHT-L")):
        r["sku"] = sku
    src["inventory"][0]["sku"], src["inventory"][1]["sku"], src["listings"][0]["sku"] = "T-BLK-M", "T-WHT-L", "T-BLK-M"
    src["orders"] = []
    assert [(i["code"], i["suggestion"]) for i in engine.evaluate(src)["issues"]] == [("SIZE_MISMATCH", None)]


# Excel

def test_excel_sample_reads_the_same_as_the_csv_files():
    assert read_sources("data/sample.xlsx") == read_sources("data")


def test_header_below_title_and_blank_rows_keeps_sheet_row_numbers(tmp_path):
    book = load_workbook("data/sample.xlsx")
    above = {"Catalogue": 3, "Inventory": 1, "Listings": 0, "Orders": 5, "Returns": 2}
    for sheet in book:
        if above[sheet.title]:  # openpyxl loses cells when asked to insert 0 rows
            sheet.insert_rows(1, above[sheet.title])
            sheet["A1"] = "Stock list, sku and price, December"  # mentions column names, but is not the header
            sheet.merge_cells("A1:D1")
        sheet.insert_cols(1)  # and an empty first column
    book["Orders"].insert_rows(9)  # a blank row among the data
    book.save(tmp_path / "x.xlsx")

    plain, shifted = read_sources("data"), read_sources(tmp_path / "x.xlsx")
    for entity, rows in shifted.items():
        sheet = book[entity.capitalize()]
        header = next(r for r in sheet.iter_rows(values_only=True) if "sku" in r)
        for before, r in zip(plain[entity], rows, strict=True):
            assert {k: v for k, v in r.items() if k not in ("row", "")} == {k: v for k, v in before.items() if k != "row"}
            assert str(sheet.cell(r["row"], header.index("sku") + 1).value) == r["sku"]  # the number points at that row
    assert [r["row"] for r in shifted["catalogue"]][:2] == [5, 6] and [r["row"] for r in shifted["orders"]][:3] == [7, 8, 10]


def test_missing_column_is_named_even_below_a_title(tmp_path):
    (tmp_path / "catalogue.csv").write_text("My sheet\n\nsku,name,parent_sku,components,hsn,price\nA,B,,,6109,5\n")
    with pytest.raises(SourceError, match="missing column gst_rate$"):
        read_sources(tmp_path)


def test_bad_files_are_refused(tmp_path):
    (tmp_path / "x.xlsx").write_bytes(b"not a workbook")
    with pytest.raises(SourceError):
        read_sources(tmp_path / "x.xlsx")
    (tmp_path / "catalogue.csv").write_text("sku,name\nA,B\n")
    with pytest.raises(SourceError, match="missing column"):
        read_sources(tmp_path)


# Review, load, reconciliation, rollback

def test_bad_fix_reopens_the_issue_and_unknown_issue_is_refused(conn):
    src = source(gst_rate="12")
    cutover.decide(conn, src, "t", "catalogue", 2, "gst_rate", "28")
    assert cutover.evaluate(conn, src)["issues"][0]["value"] == "28"
    with pytest.raises(LookupError):
        cutover.decide(conn, src, "t", "catalogue", 2, "price", "1")


def test_decision_is_ignored_when_its_row_holds_another_record(conn):
    cutover.decide(conn, source(gst_rate="12"), "t", "catalogue", 2, "gst_rate", "5")
    moved = source(gst_rate="12", sku="B-1")
    moved["inventory"][0]["sku"] = "B-1"
    assert [i["code"] for i in cutover.evaluate(conn, moved)["issues"]] == ["INVALID_GST"]


def test_outage_then_resume_reaches_go_without_duplicates(conn):
    src = read_sources("data")
    assert not cutover.reconcile(conn, cutover.evaluate(conn, src), MockBase(conn))["go"]
    resolve_all(conn, src)
    result = cutover.evaluate(conn, src)
    assert cutover.load(conn, MockBase(conn, outage_after=7), result, "t") == dict(status="interrupted", loaded=7, refused=0)
    state = cutover.reconcile(conn, result, MockBase(conn))
    assert not state["go"] and any("no reply" in m["reason"] for m in state["mismatches"])
    total = len(cutover.expected(result))
    assert cutover.load(conn, MockBase(conn), result, "t") == dict(status="finished", loaded=total - 7, refused=0)
    state = cutover.reconcile(conn, result, MockBase(conn))
    assert state["go"] and not state["mismatches"]
    assert conn.execute("SELECT COUNT(*) FROM target").fetchone()[0] == total


def test_orders_wait_until_the_review_is_finished(conn):
    src = source([dict(qty="3"), dict(qty="4", sku="a-one"), dict(qty="2")], qty="5")
    result = cutover.evaluate(conn, src)
    assert cutover.load(conn, MockBase(conn), result, "t")["loaded"] == 1  # the product only
    cutover.decide(conn, src, "t", "orders", 3, "sku", "A-1")  # now short of stock
    cutover.decide(conn, src, "t", "orders", 3, "qty", None)
    result = cutover.evaluate(conn, src)
    assert cutover.load(conn, MockBase(conn), result, "t")["loaded"] == 2
    assert cutover.reconcile(conn, result, MockBase(conn))["go"]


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
    assert cutover.reconcile(conn, result, MockBase(conn))["go"]


def test_refused_record_is_reported_and_the_rest_still_load(conn):
    class Refuses(MockBase):
        def add(self, entity, key, payload):
            if entity == "order":
                raise BaseRejected("bad status")
            return super().add(entity, key, payload)

    result = engine.evaluate(source([{}]))
    assert cutover.load(conn, Refuses(conn), result, "t") == dict(status="finished", loaded=1, refused=1)
    state = cutover.reconcile(conn, result, MockBase(conn))
    assert not state["go"] and [m["reason"] for m in state["mismatches"]] == ["Target refused it: bad status"]


def test_record_changed_after_loading_is_explained_then_updated(conn):
    src = source()
    src["listings"] = [dict(row=2, channel="shopify", sku="A-ONE", title="A", price="100")]
    cutover.load(conn, MockBase(conn), cutover.evaluate(conn, src), "t")
    cutover.decide(conn, src, "t", "listings", 2, "sku", "A-1")
    result = cutover.evaluate(conn, src)
    assert "source changed" in cutover.reconcile(conn, result, MockBase(conn))["mismatches"][0]["reason"]
    assert cutover.load(conn, MockBase(conn), result, "t")["loaded"] == 1
    assert cutover.reconcile(conn, result, MockBase(conn))["go"]


@pytest.mark.parametrize("target_stock, reason", [
    (2, "Counted in cartons of 12"), (22, "3 units in open orders"), (24, "Missed return: 1 came back"), (7, "Changed in the target")])
def test_stock_gap_gets_its_likely_cause(conn, target_stock, reason):
    # 24 counted + 1 returned = 25 for all but the carton case, which needs a round number
    returns = [] if target_stock == 2 else [dict(order_id="3")]
    src = source([dict(qty="3"), dict(status="returned")][:2 if returns else 1], returns=returns, qty="2", unit="carton", pack_size="12")
    result = engine.evaluate(src)
    cutover.load(conn, MockBase(conn), result, "t")
    row = conn.execute("SELECT id, payload FROM target WHERE entity='product'").fetchone()
    conn.execute("UPDATE target SET payload=? WHERE id=?", (json.dumps({**json.loads(row["payload"]), "stock": target_stock}), row["id"]))
    state = cutover.reconcile(conn, result, MockBase(conn))
    assert not state["go"] and [reason in m["reason"] for m in state["mismatches"]] == [True]


def test_rollback_removes_only_our_records(conn):
    MockBase(conn).add("order", "someone-else", {})
    result = engine.evaluate(source([{}]))
    cutover.load(conn, MockBase(conn), result, "t")
    assert "placed after the export" in cutover.reconcile(conn, result, MockBase(conn))["mismatches"][0]["reason"]
    assert cutover.rollback(conn, MockBase(conn), "t")["removed"] == 2
    assert [r["key"] for r in conn.execute("SELECT key FROM target")] == ["someone-else"]


# Generated data

def test_clean_generated_data_has_no_false_alarms_and_matches_the_generators_answer():
    src, truth = planted.build(random.Random(99))
    planted.number_rows(src)
    result = engine.evaluate(src)
    assert not result["issues"]
    assert all(c["right"] == c["total"] and not c["wrong"] for c in planted.compare(result, truth).values())


def test_no_suggestion_is_ever_wrong_on_generated_data():
    for seed in range(100, 106):
        _, advice, *_ = planted.run(seed)
        assert advice["right"] and not advice["wrong"]


def test_only_believable_mistakes_get_through():
    rng = random.Random(99)
    src, truth = planted.build(rng)
    mistakes = planted.plant(src, rng)
    planted.number_rows(src)
    result = engine.evaluate(src)
    hidden = {f"{r['channel']}:{r['order_id']}" if "order_id" in r else r["sku"] for _, r, codes in mistakes if codes is None}
    wrong = {o["key"] for o in result["orders"]
             if sorted((engine.norm(x["sku"]), x["qty"]) for x in o["lines"]) != sorted((engine.norm(s), q) for s, q, _ in truth["orders"].get(o["key"], []))}
    wrong |= {p["sku"] for p in result["products"] if any(p[f] != v for f, v in truth["products"].get(p["sku"], {"sku": None}).items())}
    assert wrong and wrong <= hidden
