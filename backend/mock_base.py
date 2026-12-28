"""Stand-in for the Base.com API, so the demo needs no account. The real connector is base_api.py."""
import json


class BaseDown(Exception):
    """No usable reply. The call may or may not have worked, so it is safe to stop and resume."""


class BaseRejected(Exception):
    """The target understood the request and said no. Trying again will not help."""


class MockBase:
    name = "mock"

    def __init__(self, conn, outage_after=None):
        self.conn, self.calls_left = conn, outage_after

    def _call(self):
        if self.calls_left is not None:
            if self.calls_left <= 0:
                raise BaseDown("503 from target API")
            self.calls_left -= 1

    def records(self, since=None):
        return [dict(id=r["id"], entity=r["entity"], key=r["key"], payload=json.loads(r["payload"]))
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
