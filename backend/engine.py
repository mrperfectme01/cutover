"""Data checks and SKU mapping. Pure functions: rows in, issues and clean records out."""
import csv
import difflib
import re
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).parent.parent / "data"
ENTITIES = ("catalogue", "inventory", "listings", "orders")
GST_RATES = {"0", "5", "18", "40"}  # slabs since 22 Sep 2025; 12% and 28% were retired
EXCLUDE = "*"  # decision field that means "leave this row out"


def norm(sku):
    return re.sub(r"[^A-Z0-9]", "", (sku or "").upper())


def whole(text):
    """Non-negative whole number, or None."""
    text = str(text).strip()
    return int(text) if re.fullmatch(r"[0-9]+", text) else None


def read_sources(folder=DATA):
    src = {}
    for entity in ENTITIES:
        with open(folder / f"{entity}.csv", newline="", encoding="utf-8-sig") as f:
            # row = line number in the sheet, so a reviewer can find it
            src[entity] = [dict(r, row=i) for i, r in enumerate(csv.DictReader(f), start=2)]
    return src


def apply_decisions(src, decisions):
    """decisions: {(entity, row, field): value}"""
    out = {}
    for entity, rows in src.items():
        out[entity] = []
        for r in rows:
            if (entity, r["row"], EXCLUDE) in decisions:
                continue
            fixes = {f: v for (e, n, f), v in decisions.items() if e == entity and n == r["row"]}
            out[entity].append({**r, **fixes})
    return out


def parse_components(text):
    """'A:1|B:2' -> {'A': 1, 'B': 2}; quantity is None when it is not a positive number."""
    parts = {}
    for part in filter(None, (text or "").split("|")):
        sku, _, qty = part.partition(":")
        parts[sku.strip()] = whole(qty) or None
    return parts


def evaluate(src):
    """Return (issues, products, orders). Records with an open issue, or that depend on one, are held."""
    issues = []

    def flag(entity, r, code, field, message, suggestion=None):
        issues.append(dict(entity=entity, row=r["row"], code=code, field=field, message=message,
                           ref=r.get("order_id") or r["sku"], value=r.get(field) or "", suggestion=suggestion))

    groups = defaultdict(list)
    for r in src["catalogue"]:
        groups[norm(r["sku"])].append(r)
    catalogue = {k: rows[0] for k, rows in groups.items() if k}
    parents = {norm(r["parent_sku"]) for r in src["catalogue"]} - {""}

    def closest(sku):
        hit = difflib.get_close_matches(norm(sku), [k for k in catalogue if k not in parents], n=1, cutoff=0.75)
        return catalogue[hit[0]]["sku"] if hit else None

    stock, bad_stock = defaultdict(int), set()
    for r in src["inventory"]:
        key, qty = norm(r["sku"]), whole(r["qty"])
        if key not in catalogue:
            flag("inventory", r, "UNMAPPED_SKU", "sku", "Stock for a SKU that is not in the catalogue", closest(r["sku"]))
        elif qty is None:
            bad_stock.add(key)
        stock[key] += qty or 0

    held = set()
    for key, rows in groups.items():
        for r in rows:
            before = len(issues)
            if not key:
                flag("catalogue", r, "MISSING_SKU", "sku", "No SKU")
            elif len(rows) > 1:
                others = ", ".join(f"row {o['row']} at ₹{o['price']}" for o in rows if o is not r)
                flag("catalogue", r, "DUPLICATE_SKU", "sku", f"₹{r['price']} here, same SKU as {others}")
            if not whole(r["price"]):
                flag("catalogue", r, "BAD_PRICE", "price", "Price is missing or not a whole rupee amount")
            if not re.fullmatch(r"[0-9]{4}([0-9]{2}){0,2}", r["hsn"].strip()):
                flag("catalogue", r, "MISSING_HSN", "hsn", "HSN code must be 4, 6 or 8 digits")
            if r["gst_rate"].strip() not in GST_RATES:
                flag("catalogue", r, "INVALID_GST", "gst_rate", f"{r['gst_rate'] or 'Blank'}% is not a current GST slab")
            if r["parent_sku"] and norm(r["parent_sku"]) not in catalogue:
                flag("catalogue", r, "ORPHAN_VARIANT", "parent_sku", f"Parent {r['parent_sku']} is not in the catalogue", "")
            parts = parse_components(r["components"])
            for sku, qty in parts.items():
                part = catalogue.get(norm(sku))
                if not part or part["components"] or not qty:
                    flag("catalogue", r, "BUNDLE_COMPONENT", "components", f"Component {sku} is unknown, nested or has no quantity")
                    break
            if key and not parts and key not in parents:
                if "stock" in r:  # set by a reviewer
                    ok = whole(r["stock"]) is not None
                    stock[key] = whole(r["stock"]) or 0
                else:
                    ok = key in stock and key not in bad_stock
                if not ok:
                    flag("catalogue", r, "BAD_STOCK", "stock", "Stock is missing, blank or negative")
            if len(issues) > before:
                held.add(key)

    channels, mapping = defaultdict(dict), {"exact": 0, "auto": 0, "review": 0}
    for r in src["listings"]:
        key = norm(r["sku"])
        if key not in catalogue:
            mapping["review"] += 1
            flag("listings", r, "UNMAPPED_SKU", "sku", f"{r['channel']} listing has no catalogue match", closest(r["sku"]))
            continue
        master = catalogue[key]
        mapping["exact" if r["sku"] == master["sku"] else "auto"] += 1
        channels[key][r["channel"]] = r["sku"]
        if whole(r["price"]) != whole(master["price"]):
            flag("listings", r, "PRICE_CONFLICT", "price", f"{r['channel']} ₹{r['price']}, catalogue ₹{master['price']}", master["price"])
            held.add(key)

    # Parents first, bundles last: the order the target needs, and the order in which holds spread.
    def rank(key):
        return 2 if catalogue[key]["components"] else 0 if key in parents else 1

    products = {}
    for key in sorted(catalogue, key=rank):
        r = catalogue[key]
        parts = {norm(s): q for s, q in parse_components(r["components"]).items()}
        parent = norm(r["parent_sku"])
        if key in held or (parent and parent in held) or held & parts.keys():
            held.add(key)
            continue
        kind = "bundle" if parts else "parent" if key in parents else "variant" if parent else "simple"
        products[key] = dict(
            sku=r["sku"], name=r["name"], kind=kind, parent_sku=catalogue[parent]["sku"] if parent else None,
            components={catalogue[k]["sku"]: q for k, q in parts.items()}, hsn=r["hsn"].strip(),
            gst_rate=int(r["gst_rate"]), price=whole(r["price"]),
            stock=stock[key] if kind in ("simple", "variant") else None, channels=channels[key])

    # Cancelled (including COD) and returned orders are not migrated and do not reserve stock.
    live = [r for r in src["orders"] if r["status"].strip().lower() == "open"]
    seen = defaultdict(int)
    for r in live:
        seen[r["channel"], r["order_id"]] += 1
    orders, left = [], dict(stock)
    for r in live:
        key, qty = norm(r["sku"]), whole(r["qty"])
        if seen[r["channel"], r["order_id"]] > 1:
            flag("orders", r, "DUPLICATE_ORDER", "order_id", f"{r['channel']} order {r['order_id']} appears more than once")
        elif key not in catalogue or key in parents:
            flag("orders", r, "UNMAPPED_SKU", "sku", f"Order line {r['sku']} has no sellable match", closest(r["sku"]))
        elif not qty or whole(r["unit_price"]) is None:
            flag("orders", r, "BAD_ORDER_LINE", "unit_price" if qty else "qty", "Quantity or price is not a valid number")
        elif key in products:
            need = {norm(s): q * qty for s, q in products[key]["components"].items()} or {key: qty}
            short = [k for k, q in need.items() if left[k] < q]
            if short:
                k = short[0]
                flag("orders", r, "OVERSOLD", "qty", f"Needs {need[k]} × {catalogue[k]['sku']}, {left[k]} left after earlier orders")
                continue
            for k, q in need.items():
                left[k] -= q
            orders.append(dict(key=f"{r['channel']}:{r['order_id']}", channel=r["channel"], sku=products[key]["sku"],
                               qty=qty, unit_price=whole(r["unit_price"]), payment=r["payment"]))
    return dict(issues=issues, products=list(products.values()), orders=orders, mapping=mapping)
