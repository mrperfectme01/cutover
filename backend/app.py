import os
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import base_api, cutover, packing
from .mock_base import BaseDown, BaseRejected, MockBase
from .sources import SourceError, exported_at, read_sources

DB = Path(os.environ.get("CUTOVER_DB", "cutover.db"))
UPLOAD, MAX_UPLOAD = DB.with_suffix(".xlsx"), 5_000_000

app = FastAPI(title="Cutover")
conn = cutover.connect(DB)
# shortcut: one connection and one lock, move to a connection per request when more than one person uses it
lock = Lock()
live = base_api.from_env() if os.environ.get("BASE_TOKEN") else None


@app.exception_handler(BaseDown)
@app.exception_handler(BaseRejected)
def target_error(_, e):
    return JSONResponse({"detail": f"Target API: {e}"}, 502)


@app.exception_handler(SourceError)
def source_error(_, e):
    return JSONResponse({"detail": str(e)}, 422)


def source_path():
    return UPLOAD if UPLOAD.exists() else Path(os.environ.get("CUTOVER_SOURCE", Path(__file__).parent.parent / "data"))


def sources():
    return read_sources(source_path())


class Decision(BaseModel):
    entity: str
    row: int
    field: str
    value: str | None = Field(None, max_length=200)  # null = leave the row out


class StatusChange(BaseModel):
    status: Literal["packed", "cancelled"]
    fail_label: bool = False  # test aid: the mock courier refuses the label


class LoadRequest(BaseModel):
    outage_after: int | None = Field(None, ge=0)  # test aid: the mock API fails after this many calls


@app.get("/api/state")
def state():
    with lock:
        src = sources()
        result = cutover.evaluate(conn, src)
        return dict(issues=result["issues"], mapping=result["mapping"], gate=cutover.reconcile(conn, result, live or MockBase(conn), exported_at(source_path())),
                    target=(live or MockBase).name, source=source_path().name, source_rows={k: len(v) for k, v in src.items()},
                    packing=None if live else [dict(r) for r in conn.execute(
                        "SELECT t.id, t.key, t.status, json_extract(t.payload, '$.payment') AS payment, p.state, p.step, p.reason, p.invoice_id, "
                        "p.label_id FROM target t LEFT JOIN packing p ON p.order_id = t.id WHERE t.entity='order' ORDER BY t.id")],
                    audit=[dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 12")])


@app.put("/api/source")
async def upload(request: Request):
    """Replace the source sheets with an Excel workbook. Clears decisions, which belonged to the old sheets."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "Workbook is larger than 5 MB")
    with lock:
        if conn.execute("SELECT 1 FROM load_items").fetchone():
            raise HTTPException(409, "Records from the current sheets are loaded. Roll back first")
        fresh = UPLOAD.with_name("upload-check.xlsx")
        fresh.write_bytes(data)
        try:
            cutover.evaluate(conn, read_sources(fresh))
            fresh.replace(UPLOAD)
        finally:
            fresh.unlink(missing_ok=True)
        conn.execute("DELETE FROM decisions")
        cutover.audit(conn, "operator", "source", "Excel workbook uploaded, earlier decisions cleared")
        conn.commit()
    return dict(status="saved")


@app.post("/api/decisions")
def decide(d: Decision):
    with lock:
        try:
            cutover.decide(conn, sources(), "reviewer", d.entity, d.row, d.field, d.value)
        except LookupError as e:
            raise HTTPException(409, str(e))
    return dict(status="saved")


@app.post("/api/load")
def load(req: LoadRequest):
    if live and req.outage_after is not None:
        raise HTTPException(400, "Outages can only be simulated on the mock target")
    with lock:
        return cutover.load(conn, live or MockBase(conn, req.outage_after), cutover.evaluate(conn, sources()), "operator")


@app.post("/api/orders/{order_id}/status")
def order_status(order_id: int, change: StatusChange):
    if live:
        raise HTTPException(400, "Packing only runs against the mock for now, because it creates real invoices and labels")
    with lock:
        base = MockBase(conn, fail_label=change.fail_label)
        if change.status == "packed":
            return packing.mark_packed(conn, base, order_id, "operator")
        base.order(order_id)
        base.set_status(order_id, packing.CANCELLED)
        cutover.audit(conn, "operator", "cancelled", f"order {order_id}")
        conn.commit()
    return dict(state="cancelled")


@app.post("/api/rollback")
def rollback():
    with lock:
        try:
            return cutover.rollback(conn, live or MockBase(conn), "operator")
        except LookupError as e:
            raise HTTPException(409, str(e))
