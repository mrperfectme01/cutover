"""Review decisions, resumable load, reconciliation, go/no-go gate and rollback."""
import json
import sqlite3
import time
from collections import Counter, defaultdict

from . import engine
from .mock_base import BaseDown, BaseRejected

RETRIES, BACKOFF = 3, 0.1

VERSION = 3  # raise when SCHEMA changes
SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions(entity TEXT, row_no INT, field TEXT, value TEXT, ref TEXT, PRIMARY KEY(entity, row_no, field));
CREATE TABLE IF NOT EXISTS load_items(seq INTEGER PRIMARY KEY, entity TEXT, key TEXT, status TEXT, target_id INT, payload TEXT, error TEXT, UNIQUE(entity, key));
CREATE TABLE IF NOT EXISTS target(id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT, key TEXT, payload TEXT, status TEXT DEFAULT 'new');
CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, order_id INT);
CREATE TABLE IF NOT EXISTS packing(order_id INTEGER PRIMARY KEY, state TEXT, step TEXT, reason TEXT, invoice_id INT, label_id INT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP, actor TEXT, action TEXT, detail TEXT);
"""


def connect(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if conn.execute("SELECT 1 FROM sqlite_master").fetchone() and conn.execute("PRAGMA user_version").fetchone()[0] != VERSION:
        raise SystemExit(f"{path} was made by another version of Cutover. Move or delete it, then start again")
    conn.executescript(SCHEMA + f"PRAGMA user_version={VERSION};")
    return conn


def audit(conn, actor, action, detail):
    conn.execute("INSERT INTO audit(actor, action, detail) VALUES (?,?,?)", (actor, action, detail))


def evaluate(conn, src):
    # A decision only counts while its row still holds the same record, so an edited sheet cannot misplace it.
    refs = {(e, r["row"]): engine.ref(r) for e, rows in src.items() for r in rows}
    decisions = {(d["entity"], d["row_no"], d["field"]): d["value"] for d in conn.execute("SELECT * FROM decisions")
                 if refs.get((d["entity"], d["row_no"])) == d["ref"]}
    return engine.evaluate(engine.apply_decisions(src, decisions))


def decide(conn, src, actor, entity, row, field, value):
    """value=None leaves the row out. Fixes are re-checked, so a bad value just reopens the issue."""
    issue = next((i for i in evaluate(conn, src)["issues"] if (i["entity"], i["row"], i["field"]) == (entity, row, field)), None)
    if not issue:
        raise LookupError("No open issue for that row and field")
    raw = next(r for r in src[entity] if r["row"] == row)
    conn.execute("INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?)",
                 (entity, row, engine.EXCLUDE if value is None else field, value, engine.ref(raw)))
    what = "excluded" if value is None else f"{field}: '{issue['value']}' → '{value}'"
    audit(conn, actor, "review", f"{issue['code']} {entity} row {row} ({issue['ref']}) {what}")
    conn.commit()


def expected(result):
    return [("product", p["sku"], p) for p in result["products"]] + [("order", o["key"], o) for o in result["orders"]]


def load(conn, base, result, actor):
    """Safe to run again: unchanged records are skipped, changed ones updated, unconfirmed ones looked up first."""
    done = refused = 0
    for entity, key, payload in expected(result):
        if entity == "order" and result["issues"]:
            break  # an open review item can still change which orders the stock covers, so orders go last
        item = conn.execute("SELECT status, payload FROM load_items WHERE entity=? AND key=?", (entity, key)).fetchone()
        sent = json.dumps(payload)
        if item and item["status"] == "done" and item["payload"] == sent:
            continue
        maybe_sent = item is not None
        conn.execute("INSERT OR IGNORE INTO load_items(entity, key, status) VALUES (?,?,'sending')", (entity, key))
        conn.commit()
        try:
            for attempt in range(RETRIES):
                try:
                    target_id = base.find(entity, key) if maybe_sent else None
                    if target_id:
                        base.update(entity, target_id, payload)
                    else:
                        target_id = base.add(entity, key, payload)
                    break
                except BaseDown as e:
                    maybe_sent = True  # the write may have landed even though the reply did not
                    error = e
                    time.sleep(BACKOFF * 2 ** attempt)
            else:
                audit(conn, actor, "load interrupted", f"{error} at {entity} {key} after {done} records; safe to resume")
                conn.commit()
                return dict(status="interrupted", loaded=done, refused=refused)
        except BaseRejected as e:
            conn.execute("UPDATE load_items SET status='refused', error=? WHERE entity=? AND key=?", (str(e), entity, key))
            audit(conn, actor, "refused", f"{entity} {key}: {e}")
            conn.commit()
            refused += 1
            continue
        conn.execute("UPDATE load_items SET status='done', target_id=?, payload=?, error=NULL WHERE entity=? AND key=?",
                     (target_id, sent, entity, key))
        audit(conn, actor, "loaded", f"{entity} {key} → target id {target_id}")
        conn.commit()
        done += 1
    audit(conn, actor, "load finished", f"{done} records loaded, {refused} refused" + (", orders wait for the review" if result["issues"] else ""))
    conn.commit()
    return dict(status="finished", loaded=done, refused=refused)


def rollback(conn, base, actor):
    """Delete only what this tool created, newest first."""
    if conn.execute("SELECT 1 FROM packing WHERE invoice_id IS NOT NULL OR label_id IS NOT NULL").fetchone():
        raise LookupError("Orders already have invoices or labels, so they cannot be rolled back")
    items = conn.execute("SELECT * FROM load_items ORDER BY seq DESC").fetchall()
    removed = 0
    for i in items:
        target_id = i["target_id"] or base.find(i["entity"], i["key"])
        if target_id:
            base.delete(i["entity"], target_id)
            removed += 1
        conn.execute("DELETE FROM load_items WHERE seq=?", (i["seq"],))
        conn.commit()
    audit(conn, actor, "rollback", f"{removed} records removed from target")
    conn.commit()
    return dict(status="rolled back", removed=removed)


def explain(causes, otherwise):
    """One cause that fits the numbers is the reason. Two or more means we do not know, so show them all."""
    if len(causes) > 1:
        return "Unknown. Could be: " + "; or ".join(causes)
    return causes[0][0].upper() + causes[0][1:] if causes else otherwise


def stock_causes(sku, want, gap, facts, moved):
    """Every known cause whose numbers match this gap exactly. gap = target stock minus expected stock.
    moved: False when the target still holds what we loaded, so it cannot have taken anything off."""
    f, later, later_combo = facts["sheet"].get(sku, {}), facts["later"][sku], facts["later_combo"][sku]
    reserved, combo, returned = f.get("reserved", 0), f.get("combo", 0), f.get("returned", 0)
    pack, extra, shipped = f.get("pack") or 0, facts["extra_copies"].get(sku, 0), facts["shipped_combo"][sku]
    causes = []
    if pack > 1 and want == (want + gap) * pack:
        causes.append(f"counted in cartons of {pack}, not pieces")
    if extra and gap == extra:
        causes.append(f"duplicate SKU: a second record in the target holds {extra} more")
    if (shipped and gap == shipped) or (moved and combo and reserved > combo and gap == combo - reserved) \
            or (moved and later_combo and gap == later_combo - later):
        units = shipped if shipped and gap == shipped else combo if combo and gap == combo - reserved else later_combo
        causes.append(f"combo pack not broken into parts: {units} sold inside combos were not taken off")
    size, stem = engine.sku_size(sku), engine.tokens(sku)[:-1]
    twin = next((s for s, g in facts["gaps"].items() if g == -gap and engine.sku_size(s) not in (None, size)
                 and engine.tokens(s)[:-1] == stem), None) if size else None
    if twin:
        causes.append(f"size mix-up with {twin}: {size} is {gap:+d}, {engine.sku_size(twin)} is {-gap:+d}")
    if returned and gap == -returned:
        causes.append(f"missed return: {returned} came back but was not added" if returned > 0
                      else f"missed return: {-returned} came back damaged but was not taken off")
    if moved and reserved and gap == -reserved:
        causes.append(f"the {reserved} units in open orders were already taken off")
    if moved and later and gap == -later:
        causes.append(f"orders placed after the export: {later} sold ({', '.join(facts['later_orders'][sku])})")
    return causes


def reconcile(conn, result, base, since=None):
    """Read the target back, compare it with what should be there, explain each gap, then decide go or no-go.
    since: when the sheets were exported (unix time), so newer orders in the target can be recognised."""
    records = base.records(since)
    mine = {i["target_id"] for i in conn.execute("SELECT target_id FROM load_items WHERE entity='order'")}
    records = [t for t in records if t["entity"] == "product" or t["id"] in mine or t.get("status") != "cancelled"]
    want = {(e, k): json.loads(json.dumps(p)) for e, k, p in expected(result)}  # round trip: same types on both sides
    items = {(i["entity"], i["key"]): i for i in conn.execute("SELECT * FROM load_items")}
    ours = {(e, i["target_id"]) for (e, _), i in items.items()}
    spelled = {engine.norm(k): k for e, k in want if e == "product"}
    found = defaultdict(list)
    for t in sorted(records, key=lambda t: (t["entity"], t["id"]) not in ours):  # our own record first
        key = spelled.get(engine.norm(t["key"]), t["key"]) if t["entity"] == "product" else t["key"]
        found[t["entity"], key].append(t)
    have = {k: dict(ts[0]["payload"]) for k, ts in found.items()}
    copies = {k: len(ts) for k, ts in found.items()}
    extra_copies = {}
    for (e, k), ts in found.items():
        if e == "product" and len(ts) > 1:  # all copies together are what the target thinks it can sell
            extra_copies[k] = sum(t["payload"].get("stock") or 0 for t in ts[1:])
            have[e, k]["stock"] = (have[e, k].get("stock") or 0) + extra_copies[k]
    mismatches = []

    def note(k, reason, field="", source="", target=""):
        mismatches.append(dict(entity=k[0], key=k[1], field=field, source=source, target=target, reason=reason))

    def parts(sku):
        sku = spelled.get(engine.norm(sku), sku)
        combo = want.get(("product", sku), {}).get("components")
        return (combo, True) if combo else ({sku: 1}, False)

    missing, extra = [k for k in want if k not in have], [k for k in have if k not in want]
    for k in missing:
        status = items[k]["status"] if k in items else None
        note(k, {None: "Orders load once the review queue is empty" if k[0] == "order" and result["issues"] else "Not loaded yet",
                 "done": "Loaded, then deleted in the target", "sending": "Sent, but no reply came back. Load again to confirm",
                 "refused": f"Target refused it: {items[k]['error'] if k in items else ''}"}[status], "record", "present", "missing")
    later, later_combo, later_orders = Counter(), Counter(), defaultdict(list)
    for k in extra:
        status = result["order_status"].get(k[1]) if k[0] == "order" else None
        if k in items:
            reason = (f"Loaded earlier, now {status} in the sheets" if status in ("fulfilled", "cancelled", "returned")
                      else "Loaded earlier, now on hold or left out. Finish the review or roll back")
        elif k[0] == "order" and status is None:
            reason = "Order placed after the export"
            for x in have[k].get("lines", []):
                made_of, is_combo = parts(x["sku"])
                for sku, n in made_of.items():
                    later[sku] += n * x["qty"]
                    later_combo[sku] += n * x["qty"] * is_combo
                    later_orders[sku].append(k[1])
        else:
            reason = "Created in the target by someone else"
        note(k, reason, "record", "missing", "present")
    for k, n in copies.items():
        if n > 1:
            names = ", ".join(str(t["key"]) for t in found[k])
            note(k, f"Duplicate SKU: {n} records in the target ({names})" if k[0] == "product" else "Created more than once", "record", 1, n)

    # Combos we loaded as open orders that the sheets now show as shipped.
    shipped_combo = Counter()
    for order, lines in result["shipped"].items():
        for sku, qty in lines if ("order", order) in items else []:
            made_of, is_combo = parts(sku)
            shipped_combo.update({s: n * qty * is_combo for s, n in made_of.items()})
    gaps = {k: have[e, k]["stock"] - p["stock"] for (e, k), p in want.items()
            if e == "product" and p["stock"] is not None and have.get((e, k), {}).get("stock") is not None}
    # A combo sold after the export leaves no gap if its parts were not taken off. Only a target that did take
    # single items off shows that this is wrong, so look for one before raising it.
    takes_off = any(later[s] and not later_combo[s] and g == -later[s] for s, g in gaps.items())
    facts = dict(sheet=result["facts"], later=later, later_combo=later_combo, later_orders=later_orders,
                 extra_copies=extra_copies, shipped_combo=shipped_combo, gaps={s: g for s, g in gaps.items() if g})
    differ = set()
    for k in want.keys() & have.keys():
        sent = json.loads(items[k]["payload"]) if k in items and items[k]["payload"] else None
        # The target may not hold every field (a parent has no stock of its own); compare the ones it does.
        for f in [f for f in want[k] if f in have[k] and want[k][f] != have[k][f] and not (f == "stock" and want[k][f] is None)]:
            differ.add(k)
            same = sent is not None and sent.get(f) == have[k][f]
            causes = stock_causes(k[1], want[k][f], have[k][f] - want[k][f], facts, not same) if f == "stock" and k[1] in gaps else []
            note(k, explain(causes, "The source changed after this was loaded. Load again" if same
                            else "Not loaded by this tool" if sent is None
                            else "Changed in the target after loading. No known cause fits" if f == "stock"
                            else "Changed in the target after loading"), f, want[k][f], have[k][f])
        sku = k[1]
        if k[0] == "product" and gaps.get(sku) == 0 and takes_off and later_combo[sku] and later[sku] == later_combo[sku]:
            differ.add(k)
            note(k, f"Combo pack not broken into parts: {later[sku]} sold inside combos were not taken off", "stock",
                 want[k]["stock"] - later[sku], have[k]["stock"])

    def totals(side):
        products = [p for (e, _), p in side.items() if e == "product"]
        lines = [x for (e, _), p in side.items() if e == "order" for x in p.get("lines", [])]
        return dict(products=len(products), stock=sum(p.get("stock") or 0 for p in products),
                    orders=len(side) - len(products), value=sum(x["qty"] * x["unit_price"] for x in lines))

    left = Counter({k: p["stock"] for (e, k), p in have.items() if e == "product" and p.get("stock") is not None})
    for (e, _), o in have.items():
        for x in o.get("lines", []) if e == "order" else []:
            for sku, qty in (have.get(("product", x["sku"]), {}).get("components") or {x["sku"]: 1}).items():
                left[sku] -= qty * x["qty"]
    oversold = sorted(k for k, v in left.items() if v < 0)
    dupes = sum(n > 1 for n in copies.values())
    s, t, n = totals(want), totals(have), len(result["issues"])
    checks = [
        ("Review queue is empty", n == 0, f"{n} open"),
        ("Every clean record is loaded", bool(want) and not missing, f"{len(want) - len(missing)} of {len(want)}"),
        ("Records match field by field", not differ and not extra, f"{len(differ)} differ, {len(extra)} unexpected"),
        ("Stock units match", s["stock"] == t["stock"], f"{t['stock']} of {s['stock']}"),
        ("Open order value matches", s["value"] == t["value"], f"₹{t['value']:,} of ₹{s['value']:,}"),
        ("Nothing is oversold", not oversold, ", ".join(oversold) or "0 SKUs short"),
        ("No duplicate records", not dupes, f"{dupes} duplicated"),
    ]
    mismatches.sort(key=lambda m: (m["entity"], m["key"], m["field"]))
    return dict(go=all(ok for _, ok, _ in checks), source=s, target=t, mismatches=mismatches,
                checks=[dict(name=a, ok=b, detail=c) for a, b, c in checks])
