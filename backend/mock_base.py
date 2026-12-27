"""Stand-in for the Base.com API, so the demo needs no account. Not the real connector."""
import json


class BaseDown(Exception):
    pass


class MockBase:
    def __init__(self, conn, outage_after=None):
        self.conn, self.calls_left = conn, outage_after

    def _call(self):
        if self.calls_left is not None:
            if self.calls_left <= 0:
                raise BaseDown("503 from target API")
            self.calls_left -= 1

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

    def update(self, target_id, payload):
        self._call()
        self.conn.execute("UPDATE target SET payload=? WHERE id=?", (json.dumps(payload), target_id))
        self.conn.commit()

    def delete(self, target_id):
        self._call()
        self.conn.execute("DELETE FROM target WHERE id=?", (target_id,))
        self.conn.commit()
