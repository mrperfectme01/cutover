"""Larger test set: build clean sheets with known answers, plant mistakes, and see what each import lets through.

python -m bench.planted        prints the tables in docs/results.md
"""
import random
from collections import Counter, defaultdict

from backend.engine import evaluate, norm

EACH = 5  # mistakes planted per type
SIZES = ["S", "M", "L", "XL"]


def build(rng):
    """Clean sheets plus the right answer, worked out here and not by the engine."""
    src = {e: [] for e in ("catalogue", "inventory", "listings", "orders", "returns")}
    products, sheet_sku = {}, {}

    def product(sku, name, hsn, gst, price, parent="", parts=None, stocked=True):
        carton = stocked and rng.random() < 0.1
        pack = rng.choice([6, 12, 24]) if carton else ""
        src["catalogue"].append(dict(sku=sku, name=name, parent_sku=parent, hsn=hsn, gst_rate=str(gst), price=str(price),
                                     components="|".join(f"{s}:{q}" for s, q in (parts or {}).items()), pack_size=str(pack)))
        qty = rng.randint(120, 400)
        if stocked:
            src["inventory"].append(dict(sku=sku, location="Mumbai", qty=str(qty), unit="carton" if carton else "piece"))
        products[sku] = dict(name=name, hsn=hsn, gst_rate=gst, price=price, parent_sku=parent or None, components=parts or {},
                             stock=qty * (pack or 1) if stocked else None)

    for n in range(60):
        kind, hsn, gst, price = rng.choice([("Tee", "6109", 5, 799), ("Hoodie", "6110", 18, 2799), ("Shirt", "6205", 5, 1499)])
        colour, base = rng.choice(["Black", "White", "Navy", "Olive"]), f"{kind[:2].upper()}{n:02d}"
        product(base, f"{kind} {n} {colour}", hsn, gst, price, stocked=False)
        for size in SIZES:
            product(f"{base}-{size}", f"{kind} {n} {colour} / {size}", hsn, gst, price, parent=base)
    for n in range(30):
        product(f"ACC-{n:02d}", f"Accessory {n}", "6217", 5, 299 + 10 * n)
    singles = [s for s, p in products.items() if p["stock"] is not None]
    for n in range(20):
        product(f"BND-{n:02d}", f"Bundle {n}", "6109", 5, 1999, parts={s: rng.randint(1, 2) for s in rng.sample(singles, 2)}, stocked=False)

    for sku, p in products.items():
        if p["stock"] is None and not p["components"]:
            continue
        for channel in ["shopify"] + ["woocommerce"] * (rng.random() < 0.5):
            text = rng.choice([sku] * 8 + [sku.lower(), sku.replace("-", "_")])  # harmless formatting differences
            sheet_sku[channel, sku] = text
            src["listings"].append(dict(channel=channel, sku=text, title=p["name"], price=str(p["price"])))

    orders, sellable = {}, defaultdict(list)
    for channel, sku in sheet_sku:
        sellable[channel].append(sku)
    for n in range(800):
        channel = rng.choice(["shopify", "woocommerce"])
        status = rng.choices(["open", "cancelled", "returned", "fulfilled"], [70, 10, 5, 15])[0]
        lines, payment = [], rng.choice(["cod", "prepaid"])
        for sku in rng.sample(sellable[channel], rng.randint(1, 3)):
            qty = rng.randint(1, 3)
            lines.append((sku, qty, products[sku]["price"]))
            src["orders"].append(dict(order_id=str(5000 + n), channel=channel, sku=sheet_sku[channel, sku], qty=str(qty),
                                      unit_price=str(products[sku]["price"]), payment=payment, status=status))
        if status == "open":
            orders[f"{channel}:{5000 + n}"] = lines
        if status == "returned":
            sku, qty, _ = lines[0]
            condition, restocked = rng.choice([("sellable", "no"), ("sellable", "yes"), ("damaged", "no"), ("damaged", "yes"), ("in transit", "no")])
            src["returns"].append(dict(return_id=f"R{n}", channel=channel, order_id=str(5000 + n), sku=sheet_sku[channel, sku],
                                       qty=str(qty), condition=condition, restocked=restocked))
            change = {("sellable", "no"): qty, ("damaged", "yes"): -qty}.get((condition, restocked), 0)
            for part, k in (products[sku]["components"] or {sku: 1}).items():
                products[part]["stock"] += change * k
    return src, dict(products=products, orders=orders)


def plant(src, rng):
    """Break rows in place. Returns (type, row, codes that count as catching it, or None if no rule could see it)."""
    planted, used = [], set()
    by_sku = {r["sku"]: r for r in src["catalogue"]}

    def pick(entity, test=lambda r: True):
        row = rng.choice([r for r in src[entity] if id(r) not in used and test(r)])
        used.add(id(row))
        return row

    def mark(kind, row, *codes):
        used.add(id(row))
        planted.append((kind, row, codes or None))

    def variant(r):
        return bool(r["parent_sku"])

    def stock_row(**want):
        return pick("inventory", lambda r: all(r[k] == v for k, v in want.items()) and id(by_sku[r["sku"]]) not in used)

    for _ in range(EACH):
        r = pick("catalogue", lambda r: r["sku"].startswith("ACC"))
        copy = dict(r, sku=r["sku"].lower().replace("-", " "), price=str(int(r["price"]) + 50))
        src["catalogue"].append(copy)
        mark("Duplicate SKU, different price", copy, "DUPLICATE_SKU")
        r = pick("catalogue", variant); r["hsn"] = ""; mark("Missing HSN code", r, "MISSING_HSN")
        r = pick("catalogue", variant); r["gst_rate"] = rng.choice(["12", "28"]); mark("Retired GST rate", r, "INVALID_GST")
        r = pick("catalogue", variant); r["parent_sku"] = "GONE-01"; mark("Variant without a parent", r, "ORPHAN_VARIANT")
        r = pick("catalogue", lambda r: r["components"]); r["components"] += "|GONE-02:1"; mark("Bundle with an unknown part", r, "BUNDLE_COMPONENT")
        r = pick("catalogue", variant)
        r["name"] = r["name"].rsplit("/", 1)[0] + "/ " + rng.choice([s for s in SIZES if not r["sku"].endswith("-" + s)])
        mark("Size in name disagrees with SKU", r, "SIZE_MISMATCH")
        r = stock_row(unit="piece"); r["qty"] = "-" + r["qty"]; mark("Negative stock", by_sku[r["sku"]], "BAD_STOCK")
        r = stock_row(unit="piece"); src["inventory"].remove(r); mark("No stock row", by_sku[r["sku"]], "BAD_STOCK")
        r = stock_row(unit="carton"); by_sku[r["sku"]]["pack_size"] = ""; mark("Cartons without a pack size", by_sku[r["sku"]], "NO_PACK_SIZE")
        r = pick("listings"); r["price"] = str(int(r["price"]) - 100); mark("Listing price disagrees", r, "PRICE_CONFLICT")
        r = pick("listings"); r["sku"] = "OLD" + r["sku"]; mark("Listing SKU not in catalogue", r, "UNMAPPED_SKU")
        # The store has size L listed under size M's SKU, so its orders and returns carry the wrong SKU too.
        r = pick("listings", lambda r: r["channel"] == "shopify" and r["title"].endswith("/ L"))
        old, r["sku"] = r["sku"], r["sku"][:-1] + ("M" if r["sku"].isupper() else "m")
        for o in src["orders"] + src["returns"]:
            if o["channel"] == "shopify" and o["sku"] == old:
                o["sku"] = r["sku"]
        mark("Listing under the wrong size's SKU", r, "SIZE_MISMATCH")

        def live(r):
            return r["status"] == "open"
        r = pick("orders", live); copy = dict(r); src["orders"].insert(src["orders"].index(r) + 1, copy); mark("Order line exported twice", copy, "DUPLICATE_ORDER")
        r = pick("orders", live); r["qty"] = "99999"; mark("Order larger than stock", r, "OVERSOLD")
        r = pick("orders", live); r["sku"] = "OLD" + r["sku"]; mark("Order SKU not in catalogue", r, "UNMAPPED_SKU")
        r = pick("orders", live); r["status"] = "pendng"; mark("Unreadable order status", r, "UNKNOWN_STATUS")
        r = pick("returns"); r["condition"] = ""; mark("Return without a condition", r, "RETURN_CONDITION")
        r = pick("returns"); r["order_id"] = "1"; mark("Return for an unknown order", r, "RETURN_NO_ORDER")

        # Believable but wrong. Nothing in the sheets contradicts these, so no rule can catch them.
        r = pick("catalogue", variant); r["hsn"] = "6203"; mark("Valid HSN code, wrong product", r)
        r = stock_row(unit="piece"); r["qty"] = str(int(r["qty"]) + 30); mark("Stock miscounted by 30", r)
        r = stock_row(unit="carton"); r["unit"] = "piece"; mark("Cartons labelled as pieces", r)
        r = pick("orders", live); r["qty"] = str(int(r["qty"]) + 1); mark("Order quantity off by one", r)
    return planted


def number_rows(src):
    for rows in src.values():
        for i, r in enumerate(rows, start=2):
            r["row"] = i


def plain_import(src):
    """A model of a one-to-one CSV import: exact SKU match, last row wins, numbers taken as written.
    Not Base.com's own importer, which has not been tested here."""
    stock = Counter()
    for r in src["inventory"]:
        stock[r["sku"]] += int(r["qty"])
    products, orders, bad = {}, defaultdict(list), set()
    for r in src["catalogue"]:
        parts = dict((s, int(q)) for s, q in (p.split(":") for p in r["components"].split("|") if p))
        products[r["sku"]] = dict(sku=r["sku"], name=r["name"], hsn=r["hsn"], gst_rate=int(r["gst_rate"]), price=int(r["price"]),
                                  parent_sku=r["parent_sku"] or None, components=parts, stock=stock.get(r["sku"]))
    for r in src["orders"]:
        key = f"{r['channel']}:{r['order_id']}"
        if r["status"] == "open":
            orders[key].append(dict(sku=r["sku"], qty=int(r["qty"]), unit_price=int(r["unit_price"])))
            if r["sku"] not in products:
                bad.add(key)
    return dict(products=list(products.values()), orders=[dict(key=k, lines=v) for k, v in orders.items() if k not in bad])


def compare(result, truth):
    """Count records that arrived right, arrived wrong, or did not arrive."""
    out = {}
    fields = ("name", "hsn", "gst_rate", "price", "parent_sku", "components", "stock")
    want = {k: {f: p[f] for f in fields} for k, p in truth["products"].items()}
    got = [(p["sku"], {f: p[f] for f in fields}) for p in result["products"]]
    out["products"] = tally(want, got)
    want = {k: sorted((norm(s), q, p) for s, q, p in lines) for k, lines in truth["orders"].items()}
    got = [(o["key"], sorted((norm(x["sku"]), x["qty"], x["unit_price"]) for x in o["lines"])) for o in result["orders"]]
    out["orders"] = tally(want, got)
    return out


def tally(want, got):
    right = sum(want.get(k) == v for k, v in got)
    return Counter(total=len(want), right=right, wrong=len(got) - right, absent=len(want.keys() - {k for k, _ in got}))


def run(seed):
    rng = random.Random(seed)
    src, truth = build(rng)
    planted = plant(src, rng)
    number_rows(src)
    result = evaluate(src)
    entity_of = {id(r): e for e, rows in src.items() for r in rows}
    flagged = {(i["entity"], i["row"], i["code"]) for i in result["issues"]}
    caught = [(kind, codes is not None, any((entity_of[id(r)], r["row"], c) in flagged for c in codes)
               if codes else any(f[:2] == (entity_of[id(r)], r["row"]) for f in flagged)) for kind, r, codes in planted]
    rows = {(entity_of[id(r)], r["row"]) for _, r, _ in planted}
    others = Counter(i["code"] for i in result["issues"] if (i["entity"], i["row"]) not in rows)
    return caught, others, compare(result, truth), compare(plain_import(src), truth), sum(map(len, src.values()))


def main(seeds=range(1, 21)):
    kinds, others, sides, rows = {}, Counter(), defaultdict(Counter), 0
    for seed in seeds:
        caught, other, tool, plain, n = run(seed)
        rows += n
        others += other
        for kind, visible, hit in caught:
            k = kinds.setdefault(kind, [visible, 0, 0])
            k[1] += hit
            k[2] += 1
        for name, side in (("Cutover, before review", tool), ("Plain import", plain)):
            for entity, c in side.items():
                sides[entity, name].update(c)
    print(f"{len(seeds)} generated data sets, {rows:,} rows in total, {sum(k[2] for k in kinds.values()):,} planted mistakes.\n")
    for title, visible in (("Mistakes the sheets contradict", True), ("Believable mistakes", False)):
        group = {k: v for k, v in kinds.items() if v[0] == visible}
        print(f"| {title} | Caught |\n|---|---|")
        for kind, (_, hit, total) in group.items():
            print(f"| {kind} | {hit} of {total} |")
        print(f"| **Total** | **{sum(v[1] for v in group.values())} of {sum(v[2] for v in group.values())}** |\n")
    print("| Records | Import | Arrived right | Arrived wrong | Did not arrive |\n|---|---|---|---|---|")
    for (entity, name), c in sorted(sides.items(), reverse=True):
        print(f"| {entity.capitalize()} | {name} | {c['right']:,} of {c['total']:,} | {c['wrong']:,} | {c['absent']:,} |")
    print("\nRows flagged that had no mistake planted on them:", dict(others.most_common()))


if __name__ == "__main__":
    main()
