"""Review decisions, resumable load, reconciliation, go/no-go gate and rollback."""
import json
import sqlite3
import time

from . import engine
from .mock_base import BaseDown

RETRIES, BACKOFF = 3, 0.1

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions(entity TEXT, row_no INT, field TEXT, value TEXT, PRIMARY KEY(entity, row_no, field));
CREATE TABLE IF NOT EXISTS load_items(seq INTEGER PRIMARY KEY, entity TEXT, key TEXT, status TEXT, target_id INT, payload TEXT, UNIQUE(entity, key));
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
    rows = conn.execute("SELECT * FROM decisions")
    return engine.evaluate(engine.apply_decisions(src, {(d["entity"], d["row_no"], d["field"]): d["value"] for d in rows}))


def decide(conn, src, actor, entity, row, field, value):
    """value=None leaves the row out. Fixes are re-checked, so a bad value just reopens the issue."""
    issue = next((i for i in evaluate(conn, src)["issues"] if (i["entity"], i["row"], i["field"]) == (entity, row, field)), None)
    if not issue:
        raise LookupError("No open issue for that row and field")
    conn.execute("INSERT OR REPLACE INTO decisions VALUES (?,?,?,?)",
                 (entity, row, engine.EXCLUDE if value is None else field, value))
    what = "excluded" if value is None else f"{field}: '{issue['value']}' → '{value}'"
    audit(conn, actor, "review", f"{issue['code']} {entity} row {row} ({issue['ref']}) {what}")
    conn.commit()


def expected(result):
    return [("product", p["sku"], p) for p in result["products"]] + [("order", o["key"], o) for o in result["orders"]]


def load(conn, base, result, actor):
    """Safe to run again: unchanged records are skipped, changed ones updated, unconfirmed ones looked up first."""
    done = 0
    for entity, key, payload in expected(result):
        item = conn.execute("SELECT status, payload FROM load_items WHERE entity=? AND key=?", (entity, key)).fetchone()
        sent = json.dumps(payload)
        if item and item["status"] == "done" and item["payload"] == sent:
            continue
        maybe_sent = item is not None
        conn.execute("INSERT OR IGNORE INTO load_items(entity, key, status) VALUES (?,?,'sending')", (entity, key))
        conn.commit()
        for attempt in range(RETRIES):
            try:
                target_id = base.find(entity, key) if maybe_sent else None
                if target_id:
                    base.update(target_id, payload)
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
            return dict(status="interrupted", loaded=done)
        conn.execute("UPDATE load_items SET status='done', target_id=?, payload=? WHERE entity=? AND key=?",
                     (target_id, sent, entity, key))
        audit(conn, actor, "loaded", f"{entity} {key} → target id {target_id}")
        conn.commit()
        done += 1
    audit(conn, actor, "load finished", f"{done} records loaded")
    conn.commit()
    return dict(status="finished", loaded=done)


def rollback(conn, base, actor):
    """Delete only what this tool created, newest first."""
    items = conn.execute("SELECT * FROM load_items ORDER BY seq DESC").fetchall()
    for i in items:
        target_id = i["target_id"] or base.find(i["entity"], i["key"])
        if target_id:
            base.delete(target_id)
        conn.execute("DELETE FROM load_items WHERE seq=?", (i["seq"],))
        conn.commit()
    audit(conn, actor, "rollback", f"{len(items)} records removed from target")
    conn.commit()
    return dict(status="rolled back", removed=len(items))


def reconcile(conn, result):
    """Compare what should be in the target with what is there, then decide go or no-go."""
    target = [dict(r, payload=json.loads(r["payload"])) for r in conn.execute("SELECT * FROM target")]
    want = {(e, k): p for e, k, p in expected(result)}
    have = {(t["entity"], t["key"]): t["payload"] for t in target}
    # JSON round trip so both sides use the same types
    differ = [k for k in want if k in have and json.loads(json.dumps(want[k])) != have[k]]
    missing, extra = want.keys() - have.keys(), have.keys() - want.keys()

    def totals(records):
        products = [p for (e, _), p in records.items() if e == "product"]
        orders = [p for (e, _), p in records.items() if e == "order"]
        return dict(products=len(products), stock=sum(p["stock"] or 0 for p in products),
                    orders=len(orders), value=sum(o["qty"] * o["unit_price"] for o in orders))

    left = {k: p["stock"] for (e, k), p in have.items() if e == "product" and p["stock"] is not None}
    for (e, _), o in have.items():
        if e == "order":
            parts = have.get(("product", o["sku"]), {}).get("components") or {o["sku"]: 1}
            for sku, qty in parts.items():
                left[sku] = left.get(sku, 0) - qty * o["qty"]
    oversold = sorted(k for k, v in left.items() if v < 0)
    dupes = conn.execute("SELECT key FROM target GROUP BY entity, key HAVING COUNT(*) > 1").fetchall()
    s, t, n = totals(want), totals(have), len(result["issues"])
    checks = [
        ("Review queue is empty", n == 0, f"{n} open"),
        ("Every clean record is loaded", bool(want) and not missing, f"{len(want) - len(missing)} of {len(want)}"),
        ("Records match field by field", not differ and not extra, f"{len(differ)} differ, {len(extra)} unexpected"),
        ("Stock units match", s["stock"] == t["stock"], f"{t['stock']} of {s['stock']}"),
        ("Open order value matches", s["value"] == t["value"], f"₹{t['value']:,} of ₹{s['value']:,}"),
        ("Nothing is oversold", not oversold, ", ".join(oversold) or "0 SKUs short"),
        ("No duplicate records", not dupes, f"{len(dupes)} duplicated"),
    ]
    return dict(go=all(ok for _, ok, _ in checks), source=s, target=t,
                checks=[dict(name=a, ok=b, detail=c) for a, b, c in checks])
