"""Base.com connector, written from the docs at api.base.com. Not yet run against a live account.

Check the connection (read only):  python -m backend.base_api
"""
import json
import os
import re
import time

import httpx

from .mock_base import BaseDown, BaseRejected

URL = "https://api.base.com/connector.php"  # BASE_API_URL replaces it
GAP = 0.61  # seconds between calls: the limit is 100 a minute
OURS = "cutover-migration"  # the same mark on orders, in extra_field_2
TAG = "cutover-migration"  # marks products we created, so a retry or rollback never touches anyone else's


def number(value):
    value = float(value)
    return int(value) if value.is_integer() else value


class BaseApi:
    name = "Base.com"

    def __init__(self, token, inventory_id=None, status_id=None, http=None, gap=GAP, packing=None):
        """packing: dict(statuses={"packed": id, "ready to ship": id, "cancelled": id}, series_id, courier_code,
        account_id, fields, weight). Only needed for the packing steps."""
        self.packing = packing or {"statuses": {}}
        self.http, self.url = http or httpx.Client(timeout=30), os.environ.get("BASE_API_URL") or URL
        if not re.match(r"https://|http://(localhost|127\.0\.0\.1)[:/]", self.url):
            raise SystemExit("BASE_API_URL must start with https://, because the token is sent to it")
        self.token, self.inventory_id, self.status_id, self.gap = token, inventory_id, status_id, gap
        self.last, self.ids, self.inventory = 0, {}, None

    def call(self, method, **parameters):
        time.sleep(max(0, self.last + self.gap - time.monotonic()))
        self.last = time.monotonic()
        try:
            res = self.http.post(self.url, headers={"X-BLToken": self.token},
                                 data={"method": method, "parameters": json.dumps(parameters)})
            res.raise_for_status()
            body = res.json()
        except (httpx.HTTPError, ValueError) as e:
            raise BaseDown(f"{method}: {type(e).__name__}")
        if body.get("status") == "SUCCESS":
            return body
        code, text = str(body.get("error_code", "")), f"{method}: {body.get('error_message') or body.get('error_code')}"
        # The docs do not list error codes. Token, block and limit errors affect every call, so stop instead of skipping records.
        raise (BaseDown if any(w in code.upper() for w in ("TOKEN", "LIMIT", "BLOCK")) else BaseRejected)(text)

    def setup(self):
        if not self.inventory:
            found = [i for i in self.call("getInventories")["inventories"] if i["inventory_id"] == self.inventory_id]
            if not found:
                raise BaseRejected(f"Catalogue {self.inventory_id} is not in this Base account")
            self.inventory = found[0]
        return self.inventory

    # Products
    def _products(self, **filters):
        """Full data for products, a page of ids at a time. Pages hold 1000."""
        page, out = 1, {}
        while True:
            ids = [int(i) for i in self.call("getInventoryProductsList", inventory_id=self.inventory_id, page=page,
                                             include_variants=True, **filters)["products"] or {}]
            new = [i for i in ids if i not in out]
            for start in range(0, len(new), 100):
                data = self.call("getInventoryProductsData", inventory_id=self.inventory_id, products=new[start:start + 100])["products"]
                out.update({int(i): p for i, p in data.items()})
            if len(ids) < 1000 or not new:
                return out
            page += 1

    def _id(self, sku):
        if sku not in self.ids:
            self.ids[sku] = self.find("product", sku)
        if not self.ids[sku]:
            raise BaseRejected(f"{sku} has to be loaded first")
        return self.ids[sku]

    def _save_product(self, payload, product_id=None):
        inv = self.setup()
        body = dict(inventory_id=self.inventory_id, sku=payload["sku"], tax_rate=payload["gst_rate"], tags=[TAG],
                    is_bundle=bool(payload["components"]), prices={str(inv["default_price_group"]): payload["price"]},
                    text_fields={"name": payload["name"], "features": {"HSN": payload["hsn"]}})
        if product_id:
            body["product_id"] = product_id
        if payload["parent_sku"]:
            body["parent_id"] = self._id(payload["parent_sku"])
        if payload["components"]:
            body["bundle_products"] = {str(self._id(s)): q for s, q in payload["components"].items()}
        if payload["stock"] is not None:
            body["stock"] = {inv["default_warehouse"]: payload["stock"]}
        self.ids[payload["sku"]] = int(self.call("addInventoryProduct", **body)["product_id"])
        return self.ids[payload["sku"]]

    # Orders. Our key goes in extra_field_1, which getOrders always returns.
    def _orders(self, **filters):
        out, since = {}, 0
        while True:
            page = self.call("getOrders", **({"date_confirmed_from": since} | filters))["orders"]
            new = [o for o in page if o["order_id"] not in out]
            out.update({o["order_id"]: o for o in new})
            if len(page) < 100 or not new:
                return list(out.values())
            since = page[-1]["date_confirmed"]

    def _order_key(self, o):
        """Our own key, or for an order that reached Base another way, its shop and shop number."""
        return o.get("extra_field_1") if self._ours(o) else f"{o.get('order_source')}:{o.get('external_order_id') or o.get('shop_order_id') or o['order_id']}"

    @staticmethod
    def _ours(o):
        return o.get("extra_field_2") == OURS

    def _status(self, o):
        names = {i: name for name, i in self.packing["statuses"].items()}
        return names.get(o.get("order_status_id"), f"status {o.get('order_status_id')}")

    def _order_payload(self, o):
        key = self._order_key(o)
        return dict(key=key, channel=key.partition(":")[0],
                    payment="cod" if str(o["payment_method_cod"]) in ("1", "True") else "prepaid",
                    lines=[dict(sku=p.get("sku") or "", qty=int(p["quantity"]), unit_price=number(p["price_brutto"])) for p in o["products"]])

    def records(self, since=None):
        """Everything in our catalogue, our orders, and orders others placed after `since`."""
        inv, products = self.setup(), self._products()
        sku_of = {i: p["sku"] for i, p in products.items()}
        out = []
        for i, p in products.items():
            parts = p.get("bundle_products") or {}
            text = p.get("text_fields") or {}
            features = text.get("features") or {}
            out.append(dict(id=i, entity="product", key=p["sku"], payload=dict(
                sku=p["sku"], name=text.get("name", ""), parent_sku=sku_of.get(int(p.get("parent_id") or 0)),
                components={sku_of.get(int(k), k): int(q) for k, q in parts.items()} if parts else {},
                hsn=features.get("HSN", "") if isinstance(features, dict) else "", gst_rate=number(p["tax_rate"]),
                price=number((p.get("prices") or {}).get(str(inv["default_price_group"]), 0)),
                stock=int((p.get("stock") or {}).get(inv["default_warehouse"], 0)))))
        return out + [dict(id=o["order_id"], entity="order", key=self._order_key(o), status=self._status(o), payload=self._order_payload(o))
                      for o in self._orders() if self._ours(o) or (since is not None and o["date_add"] >= since)]

    # The four calls the loader uses
    def find(self, entity, key):
        if entity == "order":
            # shortcut: scans every confirmed order, store a start date when an account has thousands
            return next((o["order_id"] for o in self._orders() if self._ours(o) and self._order_key(o) == key), None)
        return next((i for i, p in self._products(filter_sku=key).items() if p["sku"] == key and TAG in (p.get("tags") or [])), None)

    def add(self, entity, key, payload):
        if entity == "product":
            return self._save_product(payload)
        if len(key) > 50:
            raise BaseRejected("Order key is longer than the 50 characters Base stores")
        cod = payload["payment"] == "cod"
        return self.call("addOrder", order_status_id=self.status_id, date_add=int(time.time()), currency="INR",
                         payment_method="Cash on delivery" if cod else "Prepaid", payment_method_cod=cod, paid=not cod,
                         admin_comments="Moved by Cutover", extra_field_1=key, extra_field_2=OURS,
                         products=[dict(storage="db", storage_id=0, product_id=self._id(x["sku"]), name=x["sku"], sku=x["sku"],
                                        price_brutto=x["unit_price"], quantity=x["qty"]) for x in payload["lines"]])["order_id"]

    def update(self, entity, target_id, payload):
        if entity == "product":
            self._save_product(payload, target_id)
        elif [self._order_payload(o)["lines"] for o in self._orders(order_id=target_id)] != [payload["lines"]]:
            raise BaseRejected("Order is already in Base with different lines. Roll back, then load again")

    def delete(self, entity, target_id):
        if entity == "product":
            self.call("deleteInventoryProduct", product_id=target_id)
        else:
            self.call("deleteOrders", order_ids=[target_id])

    # Packing
    def order(self, order_id):
        found = self._orders(order_id=order_id)
        if not found:
            raise BaseRejected(f"Order {order_id} does not exist")
        return self._order_payload(found[0]) | dict(status=self._status(found[0]))

    def orders_with_status(self, status):
        return [o["order_id"] for o in self._orders(status_id=self.packing["statuses"][status])]

    def has_sku(self, sku):
        return any(p["sku"] == sku for p in self._products(filter_sku=sku).values())

    def set_status(self, order_id, status):
        self.call("setOrderStatus", order_id=order_id, status_id=self.packing["statuses"][status])

    # The docs do not say what a second addInvoice or createPackage does, so assume it makes a second one.
    def find_invoice(self, order_id):
        return next((i["invoice_id"] for i in self.call("getInvoices", order_id=order_id)["invoices"] if i["type"] != "correcting"), None)

    def create_invoice(self, order_id):
        return self.call("addInvoice", order_id=order_id, series_id=self.packing["series_id"])["invoice_id"]

    def find_label(self, order_id):
        return next((p["package_id"] for p in self.call("getOrderPackages", order_id=order_id)["packages"]
                     if not p.get("is_return") and p.get("tracking_status") != 10), None)  # 10 = cancelled

    def create_label(self, order_id):
        # shortcut: one parcel with one set weight, use the products' weights when the catalogue has them
        p = self.packing
        return self.call("createPackage", order_id=order_id, courier_code=p["courier_code"], account_id=p["account_id"],
                         fields=p["fields"], packages=[{"weight": p["weight"]}])["package_id"]


def from_env():
    missing = [v for v in ("BASE_INVENTORY_ID", "BASE_ORDER_STATUS_ID") if not os.environ.get(v)]
    if missing:
        raise SystemExit(f"BASE_TOKEN is set, so {' and '.join(missing)} must be too. List them with: python -m backend.base_api")
    return BaseApi(os.environ["BASE_TOKEN"], int(os.environ["BASE_INVENTORY_ID"]), int(os.environ["BASE_ORDER_STATUS_ID"]))


if __name__ == "__main__":
    if not os.environ.get("BASE_TOKEN"):
        raise SystemExit("Set BASE_TOKEN first")
    api = BaseApi(os.environ["BASE_TOKEN"])
    try:
        for i in api.call("getInventories")["inventories"]:
            print("BASE_INVENTORY_ID", i["inventory_id"], i["name"])
        for s in api.call("getOrderStatusList")["statuses"]:
            print("BASE_ORDER_STATUS_ID", s["id"], s["name"])
    except (BaseDown, BaseRejected) as e:
        raise SystemExit(str(e))
