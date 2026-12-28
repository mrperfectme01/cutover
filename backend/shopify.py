"""Pull listings and orders from a Shopify test store into a copy of the source sheets. Read only.

python -m backend.shopify data shopify-data
Needs SHOPIFY_SHOP (the part before .myshopify.com) and SHOPIFY_CLIENT_ID + SHOPIFY_CLIENT_SECRET,
with read_products and read_orders. Written from the docs at shopify.dev; not yet run against a live store.
"""
import csv
import os
import sys
import time
from pathlib import Path

import httpx

from .sources import OPTIONAL, REQUIRED, read_sources

VERSION = "2026-10"
VARIANTS = """query($after: String) { productVariants(first: 100, after: $after) {
  nodes { sku displayName price } pageInfo { hasNextPage endCursor } } }"""
ORDERS = """query($after: String) { orders(first: 25, after: $after) {
  nodes { name cancelledAt displayFulfillmentStatus returnStatus paymentGatewayNames
    lineItems(first: 50) { nodes { sku quantity unfulfilledQuantity discountedUnitPriceSet { shopMoney { amount } } }
      pageInfo { hasNextPage } } }
  pageInfo { hasNextPage endCursor } } }"""


def rupees(amount):
    """'799.00' -> '799'. Paise are kept, so the checks send them to review instead of rounding."""
    return amount.removesuffix(".00").removesuffix(".0")


class Shopify:
    def __init__(self, shop, client_id, client_secret, http=None):
        self.http, self.url = http or httpx.Client(timeout=30), f"https://{shop}.myshopify.com/admin"
        res = self.http.post(f"{self.url}/oauth/access_token", data=dict(
            grant_type="client_credentials", client_id=client_id, client_secret=client_secret))
        res.raise_for_status()
        self.token = res.json()["access_token"]

    def nodes(self, query, root):
        after = None
        while True:
            for _ in range(5):
                res = self.http.post(f"{self.url}/api/{VERSION}/graphql.json", headers={"X-Shopify-Access-Token": self.token},
                                     json={"query": query, "variables": {"after": after}})
                body = res.json() if res.status_code == 200 else {}
                errors = body.get("errors") or []
                if res.status_code != 429 and not any(e.get("extensions", {}).get("code") == "THROTTLED" for e in errors):
                    break
                time.sleep(1)
            res.raise_for_status()
            if errors or "data" not in body:
                raise RuntimeError(f"Shopify: {errors[0]['message'] if errors else 'still throttled'}")
            page = body["data"][root]
            yield from page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                return
            after = page["pageInfo"]["endCursor"]

    def listings(self):
        return [dict(channel="shopify", sku=v["sku"] or "", title=v["displayName"], price=rupees(v["price"]))
                for v in self.nodes(VARIANTS, "productVariants")]

    def orders(self):
        rows = []
        for o in self.nodes(ORDERS, "orders"):
            if o["lineItems"]["pageInfo"]["hasNextPage"]:
                raise RuntimeError(f"Order {o['name']} has more than 50 lines")
            cod = any("cash on delivery" in g.lower() or "cod" in g.lower().split() for g in o["paymentGatewayNames"])
            for x in o["lineItems"]["nodes"]:
                open_qty = x["unfulfilledQuantity"]
                status = ("cancelled" if o["cancelledAt"] else "open" if open_qty
                          else "returned" if o["returnStatus"] == "RETURNED" else "fulfilled")
                rows.append(dict(order_id=o["name"].lstrip("#"), channel="shopify", sku=x["sku"] or "",
                                 qty=str(open_qty if status == "open" else x["quantity"]),
                                 unit_price=rupees(x["discountedUnitPriceSet"]["shopMoney"]["amount"]),
                                 payment="cod" if cod else "prepaid", status=status))
        return rows


def write(src, folder):
    folder.mkdir()  # fails if it exists, so nobody's sheets are overwritten
    for entity, rows in src.items():
        with open(folder / f"{entity}.csv", "w", newline="", encoding="utf-8") as f:
            out = csv.DictWriter(f, REQUIRED[entity] + OPTIONAL.get(entity, []), extrasaction="ignore")
            out.writeheader()
            out.writerows(rows)


def merge(src, shop):
    return src | {e: [r for r in src[e] if r["channel"] != "shopify"] + getattr(shop, e)() for e in ("listings", "orders")}


if __name__ == "__main__":
    names = ("SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET")
    if len(sys.argv) != 3 or not all(os.environ.get(n) for n in names):
        raise SystemExit(__doc__)
    write(merge(read_sources(sys.argv[1]), Shopify(*(os.environ[n] for n in names))), Path(sys.argv[2]))
    print(f"Wrote {sys.argv[2]}. Start the API with CUTOVER_SOURCE={sys.argv[2]}")
