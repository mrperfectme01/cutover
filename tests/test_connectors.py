"""The connectors against fake servers that follow the published request and response shapes.
This proves our side of the contract. It does not prove the live services behave the same."""
import json
from urllib.parse import parse_qs

import httpx
import pytest

from backend import cutover, engine
from backend.base_api import BaseApi
from backend.mock_base import BaseDown, BaseRejected
from backend.shopify import Shopify, merge
from backend.sources import read_sources
from tests.test_cutover import resolve_all

cutover.BACKOFF = 0


class FakeBase:
    def __init__(self):
        self.products, self.orders, self.next, self.error, self.drop_reply = {}, {}, 100, None, None
        self.invoices, self.packages, self.refuse = [], [], {}

    def __call__(self, request):
        assert request.headers["X-BLToken"] == "tok"
        self.url = str(request.url)
        form = parse_qs(request.content.decode())
        method, p = form["method"][0], json.loads(form["parameters"][0])
        if self.error:
            return httpx.Response(200, json=dict(status="ERROR", error_code=self.error, error_message="no"))
        if method in self.refuse:
            return httpx.Response(200, json=dict(status="ERROR", error_code="ERROR_COURIER", error_message=self.refuse[method]))
        body = getattr(self, method)(p)
        if self.drop_reply == method:
            self.drop_reply = None
            raise httpx.ReadTimeout("lost")
        return httpx.Response(200, json=dict(status="SUCCESS", **body))

    def getInventories(self, p):
        return dict(inventories=[dict(inventory_id=7, name="Test", default_price_group=5, default_warehouse="bl_1")])

    def addInventoryProduct(self, p):
        i = p.get("product_id") or self.next
        self.next += 1
        self.products[i] = p
        return dict(product_id=i, warnings={})

    def getInventoryProductsList(self, p):
        found = [i for i, x in self.products.items() if p.get("filter_sku", x["sku"]) in x["sku"]]
        return dict(products={str(i): dict(id=i, sku=self.products[i]["sku"]) for i in found[(p["page"] - 1) * 1000:p["page"] * 1000]})

    def getInventoryProductsData(self, p):
        return dict(products={str(i): dict(parent_id=0) | self.products[i] for i in p["products"]})

    def deleteInventoryProduct(self, p):
        del self.products[p["product_id"]]
        return {}

    def addOrder(self, p):
        self.next += 1
        self.orders[self.next] = dict(p, order_id=self.next, date_confirmed=self.next // 3,
                                      payment_method_cod="1" if p["payment_method_cod"] else "0")
        return dict(order_id=self.next)

    def getOrders(self, p):
        found = [o for o in self.orders.values() if o["date_confirmed"] >= p.get("date_confirmed_from", 0) and p.get("order_id", o["order_id"]) == o["order_id"]
                 and p.get("status_id", o.get("order_status_id")) == o.get("order_status_id")]
        return dict(orders=found[:100])

    def setOrderStatus(self, p):
        self.orders[p["order_id"]]["order_status_id"] = p["status_id"]
        return {}

    def addInvoice(self, p):
        self.invoices.append(dict(p, invoice_id=len(self.invoices) + 1, type="normal"))
        return dict(invoice_id=len(self.invoices))

    def getInvoices(self, p):
        return dict(invoices=[i for i in self.invoices if i["order_id"] == p["order_id"]])

    def createPackage(self, p):
        assert p["courier_code"] and p["packages"][0]["weight"]
        self.packages.append(dict(p, package_id=len(self.packages) + 1, is_return=False, tracking_status=1))
        return dict(package_id=len(self.packages), package_number="X1")

    def getOrderPackages(self, p):
        return dict(packages=[x for x in self.packages if x["order_id"] == p["order_id"]])

    def deleteOrders(self, p):
        for i in p["order_ids"]:
            del self.orders[i]
        return dict(deleted_order_ids=p["order_ids"])


@pytest.fixture
def fake():
    return FakeBase()


@pytest.fixture
def api(fake):
    return BaseApi("tok", 7, 3, http=httpx.Client(transport=httpx.MockTransport(fake)), gap=0)


@pytest.fixture
def conn():
    return cutover.connect(":memory:")


def test_full_migration_through_the_base_connector(fake, api, conn):
    src = read_sources("data")
    resolve_all(conn, src)
    result = cutover.evaluate(conn, src)
    fake.addInventoryProduct(dict(sku="TS-BLK-M-OLD", tax_rate=5, text_fields={}))  # already in the account, not ours
    fake.drop_reply = "addOrder"
    assert cutover.load(conn, api, result, "t")["status"] == "finished"
    assert len(fake.orders) == len(result["orders"])  # the lost reply did not make a second order
    state = cutover.reconcile(conn, result, api)
    assert [m["reason"] for m in state["mismatches"]] == ["Created in the target by someone else"]
    bundle = next(p for p in fake.products.values() if p["sku"] == "BND-GYM")
    assert bundle["is_bundle"] and {fake.products[int(i)]["sku"] for i in bundle["bundle_products"]} == {"TS-BLK-M", "CAP-RED"}
    cutover.rollback(conn, api, "t")
    assert [p["sku"] for p in fake.products.values()] == ["TS-BLK-M-OLD"] and not fake.orders


@pytest.mark.parametrize("setting, url", [(None, "https://api.base.com/connector.php"), ("", "https://api.base.com/connector.php"),
                                          ("http://localhost:9000/connector.php", "http://localhost:9000/connector.php")])
def test_base_address_can_be_changed(monkeypatch, fake, setting, url):
    monkeypatch.delenv("BASE_API_URL", raising=False)
    if setting is not None:
        monkeypatch.setenv("BASE_API_URL", setting)
    BaseApi("tok", 7, http=httpx.Client(transport=httpx.MockTransport(fake)), gap=0).call("getInventories")
    assert fake.url == url


@pytest.mark.parametrize("url", ["http://api.base.com/connector.php", "http://localhost.evil.com/x", "ftp://x"])
def test_token_is_never_sent_without_https(monkeypatch, url):
    monkeypatch.setenv("BASE_API_URL", url)
    with pytest.raises(SystemExit, match="https"):
        BaseApi("tok", 7)


def test_retry_never_adopts_someone_elses_product(fake, api):
    fake.addInventoryProduct(dict(sku="A-1", tax_rate=5, tags=["theirs"]))
    assert api.find("product", "A-1") is None


def test_order_paging_does_not_skip_orders_confirmed_in_the_same_second(fake, api):
    for n in range(250):
        fake.addOrder(dict(extra_field_1=f"shopify:{n}", payment_method_cod=False, products=[]))
    assert len(api._orders()) == 250


@pytest.mark.parametrize("code, kind", [("ERROR_BAD_TOKEN", BaseDown), ("ERROR_WRONG_PARAMETER", BaseRejected)])
def test_account_errors_stop_the_load_and_record_errors_do_not(fake, api, code, kind):
    fake.error = code
    with pytest.raises(kind):
        api.call("getInventories")


def test_shopify_pull_maps_orders_and_survives_throttling():
    replies = {"variants": 0}

    def server(request):
        if request.url.path.endswith("/oauth/access_token"):
            assert b"grant_type=client_credentials" in request.content
            return httpx.Response(200, json=dict(access_token="tok", expires_in=86399))
        assert request.headers["X-Shopify-Access-Token"] == "tok"
        body = json.loads(request.content)
        if "productVariants" in body["query"]:
            replies["variants"] += 1
            if replies["variants"] == 1:
                return httpx.Response(200, json=dict(errors=[dict(message="slow", extensions=dict(code="THROTTLED"))]))
            second = body["variables"]["after"] == "c1"
            node = dict(sku="TS-BLK-L" if second else "TS-BLK-S", displayName="Tee", price="799.00")
            return httpx.Response(200, json=dict(data=dict(productVariants=dict(nodes=[node], pageInfo=dict(hasNextPage=not second, endCursor="c1")))))

        def order(name, cancelled=None, left=1, returned="NO_RETURN", gateway="Cash on Delivery (COD)"):
            line = dict(sku="TS-BLK-S", quantity=2, unfulfilledQuantity=left, discountedUnitPriceSet=dict(shopMoney=dict(amount="799.0")))
            return dict(name=name, cancelledAt=cancelled, displayFulfillmentStatus="X", returnStatus=returned, paymentGatewayNames=[gateway],
                        lineItems=dict(nodes=[line], pageInfo=dict(hasNextPage=False)))
        nodes = [order("#1"), order("#2", cancelled="2026-12-01"), order("#3", left=0), order("#4", left=0, returned="RETURNED", gateway="shopify_payments")]
        return httpx.Response(200, json=dict(data=dict(orders=dict(nodes=nodes, pageInfo=dict(hasNextPage=False, endCursor=None)))))

    shop = Shopify("s", "id", "secret", http=httpx.Client(transport=httpx.MockTransport(server)))
    src = merge(read_sources("data"), shop)
    listings = [r for r in src["listings"] if r["channel"] == "shopify"]
    assert [(r["sku"], r["price"]) for r in listings] == [("TS-BLK-S", "799"), ("TS-BLK-L", "799")]
    orders = [r for r in src["orders"] if r["channel"] == "shopify"]
    assert [(r["order_id"], r["qty"], r["payment"], r["status"]) for r in orders] == [
        ("1", "1", "cod", "open"), ("2", "2", "cod", "cancelled"), ("3", "2", "cod", "fulfilled"), ("4", "2", "prepaid", "returned")]
    assert any(r["channel"] == "woocommerce" for r in src["orders"])
