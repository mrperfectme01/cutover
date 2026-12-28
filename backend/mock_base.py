"""Stand-in for the Base.com API, so the demo needs no account. The real connector is base_api.py."""
import json


class BaseDown(Exception):
    """No usable reply. The call may or may not have worked, so it is safe to stop and resume."""


class BaseRejected(Exception):
    """The target understood the request and said no. Trying again will not help."""


class MockBase:
    name = "mock"

    def __init__(self, conn, outage_after=None, fail_label=False):
        self.conn, self.calls_left, self.fail_label = conn, outage_after, fail_label

    def _call(self):
        if self.calls_left is not None:
            if self.calls_left <= 0:
                raise BaseDown("503 from target API")
            self.calls_left -= 1

    def records(self, since=None):
        return [dict(id=r["id"], entity=r["entity"], key=r["key"], status=r["status"], payload=json.loads(r["payload"]))
                for r in self.conn.execute("SELECT * FROM target ORDER BY id")]

    def find(self, entity, key):
        self._call()
        row = self.conn.execute("SELECT id FROM target WHERE entity=? AND key=?", (entity, key)).fetchone()
        return row["id"] if row else None

    def add(self, entity, key, payload):
        # Like most order APIs, this does not deduplicate: the loader has to.
        self._call()
        cur = self.conn.execute("INSERT INTO target(entity, key, payload) VALUES (?,?,?)", (entity, key, json.dumps(payload)))
        self.conn.commit()
        return cur.lastrowid

    def update(self, entity, target_id, payload):
        self._call()
        self.conn.execute("UPDATE target SET payload=? WHERE id=?", (json.dumps(payload), target_id))
        self.conn.commit()

    def delete(self, entity, target_id):
        self._call()
        self.conn.execute("DELETE FROM target WHERE id=?", (target_id,))
        self.conn.commit()

    # Packing
    def order(self, order_id):
        self._call()
        row = self.conn.execute("SELECT * FROM target WHERE entity='order' AND id=?", (order_id,)).fetchone()
        if not row:
            raise BaseRejected(f"Order {order_id} does not exist")
        payload = json.loads(row["payload"])
        return dict(status=row["status"], payment=payload["payment"], lines=payload["lines"])

    def orders_with_status(self, status):
        self._call()
        return [r["id"] for r in self.conn.execute("SELECT id FROM target WHERE entity='order' AND status=? ORDER BY id", (status,))]

    def has_sku(self, sku):
        self._call()
        return bool(self.conn.execute("SELECT 1 FROM target WHERE entity='product' AND key=?", (sku,)).fetchone())

    def set_status(self, order_id, status):
        self._call()
        self.conn.execute("UPDATE target SET status=? WHERE id=?", (status, order_id))
        self.conn.commit()

    def _find_document(self, kind, order_id):
        self._call()
        row = self.conn.execute("SELECT id FROM documents WHERE kind=? AND order_id=?", (kind, order_id)).fetchone()
        return row["id"] if row else None

    def _create_document(self, kind, order_id):
        self._call()  # like add: a second call makes a second document
        cur = self.conn.execute("INSERT INTO documents(kind, order_id) VALUES (?,?)", (kind, order_id))
        self.conn.commit()
        return cur.lastrowid

    def find_invoice(self, order_id):
        return self._find_document("invoice", order_id)

    def create_invoice(self, order_id):
        return self._create_document("invoice", order_id)

    def find_label(self, order_id):
        return self._find_document("label", order_id)

    def create_label(self, order_id):
        if self.fail_label:
            raise BaseRejected("Courier refused the label: postcode not served")
        return self._create_document("label", order_id)
