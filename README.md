# Cutover

A small console for moving a direct-to-consumer brand's catalogue, stock and open orders from spreadsheets to an order management system (Base.com), and deciding whether it is safe to go live.

**Status: v0.1, in progress.** The brand and its data are made up, and the target is a local mock of the Base.com API. Nothing here has run against a live Base.com, Shopify or WooCommerce account.

![Every check passing after review and load](docs/2-go.png)

## What works

- **Checks:** duplicate SKUs, missing HSN codes, retired GST rates, variants without a parent, bundles with unknown parts, bad stock, price conflicts, duplicate orders and overselling.
- **SKU mapping:** `TSBLKM` and `ts_blk_m` both match `TS-BLK-M`. A less certain match is only suggested, and a person decides.
- **Review queue:** each problem is fixed or left out. Every fix is checked again.
- **Load:** only clean records are sent. After an outage it resumes where it stopped, without creating duplicate orders. Each record is written to an audit log.
- **Go/no-go gate:** seven checks compare the clean source with the target.
- **Rollback:** removes only the records this tool created.

![Review queue after a simulated API outage](docs/1-review-queue.png)

## Run it

Needs Python 3.10+ and Node 18+. On Windows:

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn backend.app:app --port 8020
```

In a second terminal:

```
cd frontend
npm install
npm run dev
```

Open http://localhost:5180. To start over, stop the API and delete `cutover.db`.

Run the tests with `.venv\Scripts\python -m pytest`.

## Code

| Path | Purpose |
|---|---|
| `backend/engine.py` | Checks and SKU mapping |
| `backend/cutover.py` | Decisions, load, reconciliation, gate, rollback (SQLite) |
| `backend/mock_base.py` | Mock target API |
| `backend/app.py` | FastAPI endpoints |
| `frontend/src/main.jsx` | React console |
| `data/` | Sample spreadsheets with planted problems |

## Known limits

- No sign-in. Run it on your own machine only.
- One product per order.
- Cancelled and returned orders are skipped. Returned items are not added back to stock.
- A saved decision cannot be undone in the console.

## Next

1. Real Base.com connector, with Shopify and WooCommerce test stores
2. Parallel run: compare new orders and stock in both systems over several days
3. Handling for returns
4. SOPs and role-based training for non-technical test users
