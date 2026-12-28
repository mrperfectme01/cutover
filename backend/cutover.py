"""Review decisions, resumable load, reconciliation, go/no-go gate and rollback."""
import json
import sqlite3
import time
from collections import Counter

from . import engine
from .mock_base import BaseDown, BaseRejected

RETRIES, BACKOFF = 3, 0.1

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions(entity TEXT, row_no INT, field TEXT, value TEXT, ref TEXT, PRIMARY KEY(entity, row_no, field));
CREATE TABLE IF NOT EXISTS load_items(seq INTEGER PRIMARY KEY, entity TEXT, key TEXT, status TEXT, target_id INT, payload TEXT, error TEXT, UNIQUE(entity, key));
CREATE TABLE IF NOT EXISTS target(id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT, key TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP, actor TEXT, action TEXT, detail TEXT);
"""


def connect(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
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


def why_different(field, want, have, sent, facts):
    """Likely cause of a field mismatch, tested against the numbers rather than guessed."""
    if sent is not None and sent.get(field) == have:
        return "The source changed after this was loaded. Load again"
    causes = []
    if field == "stock" and facts and have is not None:
        if facts["pack"] and facts["pack"] > 1 and want == have * facts["pack"]:
            causes.append(f"counted in cartons of {facts['pack']}, not pieces")
        if facts["reserved"] and have == want - facts["reserved"]:
            causes.append(f"the {facts['reserved']} units in open orders were already taken off")
        if facts["returned"] and have == want - facts["returned"]:
            causes.append(f"returns ({facts['returned']:+d}) were not applied")
    if causes:
        return "Likely " + ", or ".join(causes)
    return "Changed in the target after loading" if sent is not None else "Not loaded by this tool"


def reconcile(conn, result, base):
    """Compare what should be in the target with what is there, explain each gap, then decide go or no-go."""
    records = base.records()
    want = {(e, k): json.loads(json.dumps(p)) for e, k, p in expected(result)}  # round trip: same types on both sides
    have = {(t["entity"], t["key"]): t["payload"] for t in records}
    copies = Counter((t["entity"], t["key"]) for t in records)
    items = {(i["entity"], i["key"]): i for i in conn.execute("SELECT * FROM load_items")}
    mismatches = []

    def note(k, reason, field="", source="", target=""):
        mismatches.append(dict(entity=k[0], key=k[1], field=field, source=source, target=target, reason=reason))

    missing, extra = [k for k in want if k not in have], [k for k in have if k not in want]
    for k in missing:
        status = items[k]["status"] if k in items else None
        note(k, {None: "Orders load once the review queue is empty" if k[0] == "order" and result["issues"] else "Not loaded yet", "done": "Loaded, then deleted in the target",
                 "sending": "Sent, but no reply came back. Load again to confirm",
                 "refused": f"Target refused it: {items[k]['error'] if k in items else ''}"}[status], "record", "present", "missing")
    for k in extra:
        note(k, "Loaded earlier, now on hold or left out. Finish the review or roll back" if k in items
             else "Created in the target by someone else", "record", "missing", "present")
    for k, n in copies.items():
        if n > 1:
            note(k, "Created more than once", "record", 1, n)
    differ = set()
    for k in want.keys() & have.keys():
        sent = json.loads(items[k]["payload"]) if k in items and items[k]["payload"] else None
        # The target may not hold every field (a parent has no stock of its own); compare the ones it does.
        for f in [f for f in want[k] if f in have[k] and want[k][f] != have[k][f] and not (f == "stock" and want[k][f] is None)]:
            differ.add(k)
            note(k, why_different(f, want[k][f], have[k][f], sent, result["facts"].get(k[1])), f, want[k][f], have[k][f])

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
