"""When an order becomes packed: create the invoice, then the label, then move the order on.

Any failure stops there and puts the order on the "needs attention" list with the reason. Running it again is
safe: each step first looks in the target for an invoice or label that already exists, and only then creates one.
"""
from .cutover import audit
from .mock_base import BaseDown, BaseRejected

PACKED, READY, CANCELLED = "packed", "ready to ship", "cancelled"


class Stop(Exception):
    """The order must not go further without a person."""


def _save(conn, order_id, **values):
    conn.execute("INSERT OR IGNORE INTO packing(order_id) VALUES (?)", (order_id,))
    for column, value in values.items():
        conn.execute(f"UPDATE packing SET {column}=? WHERE order_id=?", (value, order_id))
    conn.commit()


def _still_packed(base, order_id, made=""):
    """Read the order again before every step: it can be cancelled while we work."""
    order = base.order(order_id)
    if order["status"] == CANCELLED:
        kind = "Cash-on-delivery order" if order["payment"] == "cod" else "Order"
        raise Stop(f"{kind} was cancelled. " + (f"Cancel {made} and do not ship" if made else "Nothing was created. Put the goods back in stock"))
    if order["status"] not in (PACKED, READY):
        raise Stop(f"Order is '{order['status']}', not packed")
    return order


def process(conn, base, order_id, actor):
    step = "check"
    _save(conn, order_id, state="working", reason=None)
    try:
        order = _still_packed(base, order_id)
        if not order["lines"]:
            raise Stop("Order has no items")
        for line in order["lines"]:
            if not line["sku"]:
                raise Stop("An item has no SKU")
            if not base.has_sku(line["sku"]):
                raise Stop(f"SKU {line['sku']} is not in the catalogue")
        step = "invoice"
        invoice = base.find_invoice(order_id) or base.create_invoice(order_id)
        _save(conn, order_id, invoice_id=invoice)
        step = "label"
        _still_packed(base, order_id, f"invoice {invoice}")
        label = base.find_label(order_id) or base.create_label(order_id)
        _save(conn, order_id, label_id=label)
        step = "status"
        if _still_packed(base, order_id, f"invoice {invoice} and label {label}")["status"] == PACKED:
            base.set_status(order_id, READY)
    except (Stop, BaseDown, BaseRejected) as e:
        reason = f"{e}. The {step} may or may not have gone through; trying again checks first" if isinstance(e, BaseDown) else str(e)
        _save(conn, order_id, state="needs attention", step=step, reason=reason)
        audit(conn, actor, "needs attention", f"order {order_id} stopped at {step}: {reason}")
        conn.commit()
        return dict(state="needs attention", step=step, reason=reason)
    _save(conn, order_id, state="done", step=None)
    audit(conn, actor, "packed", f"order {order_id}: invoice {invoice}, label {label}, now {READY}")
    conn.commit()
    return dict(state="done", invoice=invoice, label=label)


def mark_packed(conn, base, order_id, actor):
    """Also how a person retries. A cancelled order stays cancelled, and a finished one is not sent back."""
    if base.order(order_id)["status"] not in (CANCELLED, READY):
        base.set_status(order_id, PACKED)
    return process(conn, base, order_id, actor)


def run(conn, base, actor):
    """Pick up every order packed elsewhere. Orders on the attention list wait for a person."""
    waiting = {r["order_id"] for r in conn.execute("SELECT order_id FROM packing WHERE state='needs attention'")}
    return {i: process(conn, base, i, actor) for i in base.orders_with_status(PACKED) if i not in waiting}
