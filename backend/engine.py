"""Data checks and SKU mapping. Pure functions: rows in, issues and clean records out."""
import difflib
import re
from collections import Counter, defaultdict

GST_RATES = {"0", "5", "18", "40"}  # slabs since 22 Sep 2025; 12% and 28% were retired
ORDER_STATUSES = {"open", "cancelled", "returned", "fulfilled"}
CONDITIONS = {"sellable", "damaged", "in transit"}
EXCLUDE = "*"  # decision field that means "leave this row out"
# shortcut: letter sizes only, add waist and shoe sizes when a catalogue needs them
SIZES = {"XS": "XS", "S": "S", "SMALL": "S", "M": "M", "MEDIUM": "M", "L": "L", "LARGE": "L", "XL": "XL",
         "XXL": "XXL", "2XL": "XXL", "XXXL": "3XL", "3XL": "3XL", "4XL": "4XL", "5XL": "5XL"}

# shortcut: common names and codes only. An unknown code is treated as unclear, so it never gets a suggestion
COLOURS = {code: name for name, codes in {
    "black": "BLACK BLK", "white": "WHITE WHT", "grey": "GREY GRAY GRY", "navy": "NAVY NVY", "blue": "BLUE BLU",
    "red": "RED", "green": "GREEN GRN", "olive": "OLIVE OLV", "yellow": "YELLOW YEL YLW", "pink": "PINK PNK",
    "purple": "PURPLE PUR", "orange": "ORANGE ORG", "brown": "BROWN BRN", "beige": "BEIGE BGE", "maroon": "MAROON MRN",
    "teal": "TEAL", "cream": "CREAM CRM", "khaki": "KHAKI KHK", "natural": "NATURAL NAT", "gold": "GOLD GLD",
    "silver": "SILVER SLV", "charcoal": "CHARCOAL", "mustard": "MUSTARD", "lavender": "LAVENDER", "tan": "TAN",
    "burgundy": "BURGUNDY", "peach": "PEACH", "mint": "MINT", "ivory": "IVORY"}.items() for code in codes.split()}
SHADES = {"LIGHT", "DARK", "SKY", "ROYAL", "OFF", "NAVY"}


def norm(sku):
    return re.sub(r"[^A-Z0-9]", "", (sku or "").upper())


def whole(text):
    """Non-negative whole number, or None."""
    text = str(text).strip()
    return int(text) if re.fullmatch(r"[0-9]+", text) else None


def ref(row):
    return row.get("return_id") or row.get("order_id") or row["sku"]


def tokens(text):
    return re.findall(r"[A-Z0-9]+", re.sub(r"['’]S\b", "", (text or "").upper()))


def sku_size(sku):
    return SIZES.get((tokens(sku) or [""])[-1])


def title_size(title):
    return next((SIZES[t] for t in reversed(tokens(title)) if t in SIZES), None)


def pack_count(text):
    """'SOCK-3PK', '3-pack' and 'pack of 3' -> 3"""
    m = re.search(r"([0-9]+) ?(?:PK|PACK|PCS?)\b|\b(?:PACK|SET) OF ([0-9]+)|\bPK ?([0-9]+)", " ".join(tokens(text)))
    return int(next(filter(None, m.groups()))) if m else None


def colours(text):
    """Colours named in a SKU or title. 'Light Blue' is its own colour; 'Navy Blue' is navy."""
    found, words = set(), tokens(text)
    for before, word in zip([""] + words, words):
        if word in COLOURS:
            if before == "NAVY" and COLOURS[word] == "blue":
                continue
            shade = f"{before.lower()} " if before in SHADES - {"NAVY"} else ""
            found.add(shade + COLOURS[word])
    return found


def disagree(a, b):
    """Both name a colour and they share none. A shade does not count: BLU and 'Light Blue' agree."""
    a, b = ({c.split()[-1] for c in x} for x in (a, b))
    return bool(a and b and not a & b)


def clash(title, item):
    """What a listing title says that its catalogue item does not: ('size', 'L'), ('colour', 'blue') or None."""
    size = title_size(title)
    if size and sku_size(item["sku"]) not in (None, size):
        return "size", size
    if disagree(colours(title), colours(item["sku"]) or colours(item["name"])):
        return "colour", " / ".join(sorted(colours(title)))
    return None


def same_style(a, b, kind):
    """Do two SKUs differ only in their size, or only in their colour?"""
    def rest(sku):
        return tokens(sku)[:-1] if kind == "size" else [SIZES.get(t, t) for t in tokens(sku) if t not in COLOURS]
    return rest(a) == rest(b)


def same_ending(sku, candidate):
    """Everything after the style code has to match, so a code we cannot read ('REG', 'BLX') is never guessed."""
    def read(t):
        return SIZES.get(t) or COLOURS.get(t) or t
    said, tail = [read(t) for t in tokens(sku)], [read(t) for t in tokens(candidate)][1:]
    if len(said) == len(tail) + 1:
        return said[1:] == tail
    return len(said) <= len(tail) and norm(sku).endswith(norm("".join(tokens(candidate)[1:])))


def could_be(sku, title, candidate):
    """May this catalogue row be suggested for this SKU? Never across colours, sizes, pack counts or model numbers.
    When either side does not say, the answer is no: no suggestion is safer than a wrong one."""
    size, joined = sku_size(candidate["sku"]), norm(sku)
    said = {sku_size(sku), title_size(title)} - {None}
    if size and not said and len(tokens(sku)) == 1:  # 'TSBLKXL': no separators, so look for the longest ending
        ending = max((s for s in SIZES if joined.endswith(s)), key=len, default="")
        if ending and joined[:-len(ending)][-1:] not in tuple("XSML0123456789"):
            said = {SIZES[ending]}
    packs = {pack_count(sku), pack_count(title)} - {None}
    pack = pack_count(candidate["sku"]) or pack_count(candidate["name"])

    def numbers(text):
        return re.findall("[0-9]+", " ".join(t for t in tokens(text) if t not in SIZES))
    return (said == {size} - {None} and packs == {pack} - {None} and numbers(sku) == numbers(candidate["sku"])
            and colours(sku) | colours(title) == colours(candidate["sku"]) | colours(candidate["name"])
            and same_ending(sku, candidate["sku"]))


def apply_decisions(src, decisions):
    """decisions: {(entity, row, field): value}"""
    out = {"left_out": []}
    for entity, rows in src.items():
        out[entity] = []
        for r in rows:
            fixes = {f: v for (e, n, f), v in decisions.items() if e == entity and n == r["row"]}
            row = {**r, **fixes, "_fixed": set(fixes), "_raw_sku": r["sku"], "_entity": entity}
            (out["left_out"] if EXCLUDE in fixes else out[entity]).append(row)
    return out


def parse_components(text):
    """'A:1|B:2' -> {'A': 1, 'B': 2}; quantity is None when it is not a positive number."""
    parts = {}
    for part in filter(None, (text or "").split("|")):
        sku, _, qty = part.partition(":")
        parts[sku.strip()] = whole(qty) or None
    return parts


def evaluate(src):
    """Return issues and clean records. Records with an open issue, or that depend on one, are held."""
    issues, held = [], set()

    def flag(entity, r, code, field, message, suggestion=None):
        issues.append(dict(entity=entity, row=r["row"], code=code, field=field, message=message,
                           ref=ref(r), value=r.get(field) or "", suggestion=suggestion))

    def confirmed(r, field):
        return field in r.get("_fixed", ())

    groups = defaultdict(list)
    for r in src["catalogue"]:
        groups[norm(r["sku"])].append(r)
    catalogue = {k: rows[0] for k, rows in groups.items() if k}
    parents = {norm(r["parent_sku"]) for r in src["catalogue"]} - {""}
    parts_of = {k: {norm(s): q for s, q in parse_components(r["components"]).items()} for k, r in catalogue.items()}

    def closest(sku, title="", channel=None):
        options = [k for k, c in catalogue.items() if k not in parents and could_be(sku, title, c) and (channel, k) not in doubtful]
        hit = difflib.get_close_matches(norm(sku), options, n=1, cutoff=0.75)
        return catalogue[hit[0]]["sku"] if hit else None

    def pieces(key, qty):
        """What a sale or return of this SKU does to stock: a bundle moves its components."""
        return {k: (q or 0) * qty for k, q in parts_of[key].items()} or {key: qty}

    # A listing whose title and SKU disagree on size or colour makes its orders and returns doubtful: which was it?
    doubtful = defaultdict(list)

    def wrong_listing(r, item):
        """(kind, what the title says, the SKU it should probably have) or None"""
        found = clash(r["title"], item)
        if not found:
            return None
        kind, says = found
        return kind, says, next((c["sku"] for c in catalogue.values() if c is not item and same_style(c["sku"], item["sku"], kind)
                                 and (sku_size(c["sku"]) == says if kind == "size" else colours(c["sku"]) == colours(r["title"]))
                                 and not clash(r["title"], c)), None)

    for r in src["listings"] + [x for x in src.get("left_out", []) if x["_entity"] == "listings"]:
        key = norm(r.get("_raw_sku", r["sku"]))
        if key not in catalogue:
            continue
        found = wrong_listing(r, catalogue[key])
        if found and not (confirmed(r, "sku") and norm(r["sku"]) == key):
            doubtful[r["channel"], key].append(found)

    def doubt(entity, r, key, what):
        """Flag an order or return that came through a doubtful listing. Returns every SKU it could really be.
        There is no suggestion: the order says one thing and the listing another, so only a person can tell."""
        found = doubtful[r["channel"], key]
        says = " or ".join(dict.fromkeys(f"{says}" for _, says, _ in found))
        flag(entity, r, f"{found[0][0].upper()}_MISMATCH", "sku", f"{what} as {r['sku']}, but that listing's title says {says}")
        return [other for _, _, other in found if other]

    # Pack-size conversion: stock counted in cartons becomes pieces, using the catalogue's pack size.
    counted, bad_count, no_pack = Counter(), set(), set()
    for r in src["inventory"]:
        key, qty, unit = norm(r["sku"]), whole(r["qty"]), (r.get("unit") or "piece").lower()
        if key not in catalogue:
            flag("inventory", r, "UNMAPPED_SKU", "sku", "Stock for a SKU that is not in the catalogue", closest(r["sku"]))
            continue
        pack = whole(catalogue[key].get("pack_size") or "")
        if unit not in ("piece", "carton"):
            flag("inventory", r, "UNKNOWN_UNIT", "unit", f"'{unit}' is not piece or carton")
            held.add(key)
        elif unit == "carton" and not pack:
            no_pack.add(key)
        elif qty is None:
            bad_count.add(key)
        counted[key] += (qty or 0) * (pack or 1 if unit == "carton" else 1)

    # Returns. Only sellable goods that are not in the count yet add stock; damaged goods in the count come off.
    returned, seen_returns, sent_back = Counter(), Counter(r["return_id"] for r in src.get("returns", [])), Counter()
    ordered = defaultdict(list)
    for o in src["orders"]:
        for key in {norm(o["sku"]), norm(o.get("_raw_sku", o["sku"]))}:
            ordered[o["channel"], o["order_id"], key].append(o)
    for r in src.get("returns", []):
        key, qty = norm(r["sku"]), whole(r["qty"])
        condition, restocked = r["condition"].lower(), r["restocked"].lower()
        # The store exports a return under the same SKU as its order, so a corrected return still matches by the old one.
        order = r["channel"], r["order_id"]
        sold = ordered.get((*order, key)) or ordered.get((*order, norm(r.get("_raw_sku", r["sku"])))) or []
        line = (*order, sold[0]["row"] if sold else key)
        sent_back[line] += qty or 0
        before = len(issues)
        if key not in catalogue or key in parents:
            flag("returns", r, "UNMAPPED_SKU", "sku", f"Returned item {r['sku']} has no sellable match", closest(r["sku"], channel=r["channel"]))
            continue
        if (r["channel"], key) in doubtful and not confirmed(r, "sku"):
            held.update(norm(s) for s in doubt("returns", r, key, "Returned"))  # any of their stock could be wrong
        elif seen_returns[r["return_id"]] > 1:
            flag("returns", r, "DUPLICATE_RETURN", "return_id", f"Return {r['return_id']} appears more than once")
        elif not sold:
            flag("returns", r, "RETURN_NO_ORDER", "order_id", f"No {r['channel']} order {r['order_id']} for {r['sku']}")
        elif sold[0]["status"].lower() == "open":
            flag("returns", r, "RETURN_ON_OPEN_ORDER", "order_id", f"Order {r['order_id']} is still open")
        elif not qty or sent_back[line] > (whole(sold[0]["qty"]) or 0):
            flag("returns", r, "RETURN_QTY", "qty", f"{r['qty'] or 'No'} returned, {sold[0]['qty']} ordered")
        elif condition not in CONDITIONS:
            flag("returns", r, "RETURN_CONDITION", "condition", "Condition must be sellable, damaged or in transit")
        elif restocked not in ("yes", "no") or (condition, restocked) == ("in transit", "yes"):
            flag("returns", r, "RETURN_RESTOCKED", "restocked", "Not clear whether this is already in the stock count")
        else:
            sign = {("sellable", "no"): 1, ("damaged", "yes"): -1}.get((condition, restocked), 0)
            for k, q in pieces(key, qty).items():
                returned[k] += sign * q
        if len(issues) > before:
            held.update(pieces(key, 1))

    unsure = set(no_pack)
    for key, rows in groups.items():
        for r in rows:
            before = len(issues)
            if not key:
                flag("catalogue", r, "MISSING_SKU", "sku", "No SKU")
            elif len(rows) > 1:
                others = ", ".join(f"row {o['row']} at ₹{o['price']}" for o in rows if o is not r)
                flag("catalogue", r, "DUPLICATE_SKU", "sku", f"₹{r['price']} here, same SKU as {others}")
            a, b = sku_size(r["sku"]), title_size(r["name"])
            if a and b and a != b and not confirmed(r, "name"):
                flag("catalogue", r, "SIZE_MISMATCH", "name", f"SKU says {a}, name says {b}: {r['name']}", r["name"])
            a, b = colours(r["sku"]), colours(r["name"])
            if disagree(a, b) and not confirmed(r, "name"):
                flag("catalogue", r, "COLOUR_MISMATCH", "name", f"SKU says {' / '.join(sorted(a))}, name says {' / '.join(sorted(b))}: {r['name']}", r["name"])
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
                if confirmed(r, "stock"):  # typed in by a reviewer, in pieces; returns still apply on top
                    unsure.discard(key)
                    counted[key] = whole(r["stock"]) or 0
                    ok = whole(r["stock"]) is not None
                elif key in no_pack:
                    ok = True
                    flag("catalogue", r, "NO_PACK_SIZE", "pack_size", "Stock is counted in cartons, but there is no pack size")
                else:
                    ok = key in counted and key not in bad_count
                if not ok or counted[key] + returned[key] < 0:
                    flag("catalogue", r, "BAD_STOCK", "stock", "Stock is missing, blank or negative")
                    unsure.add(key)
            if len(issues) > before:
                held.add(key)
    stock = {k: counted[k] + returned[k] for k in catalogue}

    # Channel listings
    channels, links, mapping = defaultdict(dict), {}, dict(exact=0, auto=0, review=0)
    for r in src["listings"]:
        key = norm(r["sku"])
        if key not in catalogue:
            mapping["review"] += 1
            flag("listings", r, "UNMAPPED_SKU", "sku", f"{r['channel']} listing has no catalogue match", closest(r["sku"], r["title"]))
            continue
        wrong = None if confirmed(r, "sku") else wrong_listing(r, catalogue[key])
        if wrong:
            mapping["review"] += 1
            kind, says, other = wrong
            flag("listings", r, f"{kind.upper()}_MISMATCH", "sku", f"SKU {r['sku']}, but the title says {says}: {r['title']}",
                 other if kind == "size" else None)
            continue
        master = catalogue[key]
        mapping["exact" if r["sku"] == master["sku"] else "auto"] += 1
        if r["channel"] in channels[key]:
            flag("listings", r, "DUPLICATE_LISTING", "sku", f"{r['channel']} already has a listing for {master['sku']}")
            held.add(key)
            continue
        channels[key][r["channel"]] = r["sku"]
        links[r["row"]] = master["sku"]
        if whole(r["price"]) != whole(master["price"]):
            flag("listings", r, "PRICE_CONFLICT", "price", f"{r['channel']} ₹{r['price']}, catalogue ₹{master['price']}", master["price"])
            held.add(key)

    # Parents first, bundles last: the order the target needs, and the order in which holds spread.
    def rank(key):
        return 2 if parts_of[key] else 0 if key in parents else 1

    products = {}
    for key in sorted(catalogue, key=rank):
        r, parts, parent = catalogue[key], parts_of[key], norm(catalogue[key]["parent_sku"])
        if key in held or (parent and parent in held) or held & parts.keys():
            held.add(key)
            continue
        kind = "bundle" if parts else "parent" if key in parents else "variant" if parent else "simple"
        products[key] = dict(
            sku=r["sku"], name=r["name"], kind=kind, parent_sku=catalogue[parent]["sku"] if parent else None,
            components={catalogue[k]["sku"]: q for k, q in parts.items()}, hsn=r["hsn"].strip(),
            gst_rate=int(r["gst_rate"]), price=whole(r["price"]),
            stock=stock[key] if kind in ("simple", "variant") else None, channels=channels[key])

    # Orders. Only open lines are moved and reserve stock; cancelled (including COD) ones do not.
    lines, seen, unreadable = defaultdict(list), Counter(), set()
    has_return = {(r["channel"], r["order_id"]) for r in src.get("returns", [])}
    for r in src["orders"]:
        status = r["status"].lower()
        if status not in ORDER_STATUSES:
            unreadable.add((r["channel"], r["order_id"]))
            flag("orders", r, "UNKNOWN_STATUS", "status", f"Status '{r['status']}' is not one of {', '.join(sorted(ORDER_STATUSES))}")
        elif status == "returned" and (r["channel"], r["order_id"]) not in has_return:
            flag("orders", r, "RETURN_MISSING", "status", "Marked returned, but there is no return record. Leave out if nothing came back")
        elif status == "open":
            lines[r["channel"], r["order_id"]].append(r)
            seen[r["channel"], r["order_id"], norm(r["sku"])] += 1
    orders, left, reserved, in_combos = [], Counter(stock), Counter(), Counter()
    for (channel, order_id), rows in lines.items():
        clean = []
        for r in rows:
            key, qty, price = norm(r["sku"]), whole(r["qty"]), whole(r["unit_price"])
            if not order_id:
                flag("orders", r, "MISSING_ORDER_ID", "order_id", "No order number")
            elif seen[channel, order_id, key] > 1:
                flag("orders", r, "DUPLICATE_ORDER", "order_id", f"{channel} order {order_id} has {r['sku']} more than once")
            elif key not in catalogue or key in parents:
                flag("orders", r, "UNMAPPED_SKU", "sku", f"Order line {r['sku']} has no sellable match", closest(r["sku"], channel=channel))
            elif (channel, key) in doubtful and not confirmed(r, "sku"):
                doubt("orders", r, key, "Ordered")
            elif not qty or price is None:
                flag("orders", r, "BAD_ORDER_LINE", "unit_price" if qty else "qty", "Quantity or price is not a valid number")
            elif more := next((k for k, q in pieces(key, qty).items() if k in stock and k not in unsure and q > stock[k]), None):
                flag("orders", r, "OVERSOLD", "qty", f"Needs {pieces(key, qty)[more]} × {catalogue[more]['sku']}, only {stock[more]} in stock")
            elif key in products:
                clean.append((r, key, qty, price))
        if len(clean) < len(rows) or (channel, order_id) in unreadable:
            continue  # one doubtful line holds the whole order
        need = Counter()
        for r, key, qty, _ in clean:
            need.update(pieces(key, qty))
            short = next((k for k in need if left[k] < need[k]), None)
            if short:
                flag("orders", r, "OVERSOLD", "qty", f"Needs {need[short]} × {catalogue[short]['sku']}, {left[short]} left after earlier orders")
                break
        else:
            left.subtract(need)
            reserved.update(need)
            for _, k, q, _ in clean:
                if parts_of[k]:
                    in_combos.update(pieces(k, q))
            orders.append(dict(key=f"{channel}:{order_id}", channel=channel, payment=rows[0]["payment"].lower(), lines=[
                dict(sku=products[k]["sku"], qty=q, unit_price=p) for _, k, q, p in clean]))
    facts = {catalogue[k]["sku"]: dict(counted=counted[k], returned=returned[k], reserved=reserved[k], combo=in_combos[k],
                                       pack=whole(catalogue[k].get("pack_size") or "")) for k in products}
    # What the sheets say about every order, so a later comparison can tell a new order from a shipped one.
    order_status, shipped = {}, defaultdict(list)
    for r in src["orders"]:
        order, status = f"{r['channel']}:{r['order_id']}", r["status"].lower()
        if order_status.get(order) != "open":
            order_status[order] = status
        if status == "fulfilled" and norm(r["sku"]) in products and whole(r["qty"]):
            shipped[order].append((products[norm(r["sku"])]["sku"], whole(r["qty"])))
    return dict(issues=issues, products=list(products.values()), orders=orders, mapping=mapping, links=links, facts=facts,
                order_status=order_status, shipped=shipped)
