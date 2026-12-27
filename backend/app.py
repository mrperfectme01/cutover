import os
from threading import Lock

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import cutover, engine
from .mock_base import MockBase

app = FastAPI(title="Cutover")
conn = cutover.connect(os.environ.get("CUTOVER_DB", "cutover.db"))
# shortcut: one connection and one lock, move to a connection per request when more than one person uses it
lock = Lock()


class Decision(BaseModel):
    entity: str
    row: int
    field: str
    value: str | None = Field(None, max_length=200)  # null = leave the row out


class LoadRequest(BaseModel):
    outage_after: int | None = Field(None, ge=0)  # test aid: the mock API fails after this many calls


@app.get("/api/state")
def state():
    with lock:
        src = engine.read_sources()
        result = cutover.evaluate(conn, src)
        return dict(issues=result["issues"], mapping=result["mapping"], gate=cutover.reconcile(conn, result),
                    source_rows={k: len(v) for k, v in src.items()},
                    audit=[dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 12")])


@app.post("/api/decisions")
def decide(d: Decision):
    with lock:
        try:
            cutover.decide(conn, engine.read_sources(), "reviewer", d.entity, d.row, d.field, d.value)
        except LookupError as e:
            raise HTTPException(409, str(e))
    return dict(status="saved")


@app.post("/api/load")
def load(req: LoadRequest):
    with lock:
        return cutover.load(conn, MockBase(conn, req.outage_after), cutover.evaluate(conn, engine.read_sources()), "operator")


@app.post("/api/rollback")
def rollback():
    with lock:
        return cutover.rollback(conn, MockBase(conn), "operator")
