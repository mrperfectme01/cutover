# Cutover

A small console for moving a direct-to-consumer brand's catalogue, stock, open orders and returns from spreadsheets to an order management system (Base.com), and deciding whether it is safe to go live.

**Status: v0.2, in progress.** The brand and its data are made up. The demo loads into a mock of the Base.com API. The Base.com and Shopify connectors are written from the published API docs and tested against fake servers. They have not been run against a live account.

![Every check passing after review and load](docs/2-go.png)

## What works

- **Reads** a folder of CSV files or one Excel workbook.
- **Checks** the catalogue: duplicate SKUs, HSN codes, GST rates, variants without a parent, bundles with unknown parts, bad stock and price conflicts.
- **Size check:** the size in the SKU must match the size in the product name and store listing. If a listing is under the wrong size's SKU, its orders and returns are questioned too.
- **Pack-size conversion:** stock counted in cartons is turned into pieces with the pack size. No pack size means a person decides.
- **Returns:** sellable goods go back into stock once. Damaged goods and goods in transit do not.
- **Orders:** several items per order, duplicates, overselling, and cancelled cash-on-delivery orders. One doubtful line holds the whole order.
- **Review queue:** each problem is fixed or left out, and every fix is checked again.
- **Load:** resumes after an outage without creating duplicates. Orders wait until the review is finished.
- **Reasons:** every mismatch between source and target comes with its likely cause.
- **Go/no-go gate and rollback.** Rollback removes only what this tool created.

![Mismatches with reasons, after a simulated API outage](docs/3-mismatches.png)

## Test results

On 20 generated data sets with 2,200 planted mistakes, it flagged 1,790 of the 1,800 mistakes that the sheets contradict, and 1 of the 400 that look believable. Before any review, 281 products would have loaded wrong, against 1,751 with a modelled plain CSV import. Read [the full results and their limits](docs/results.md) before quoting these numbers.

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

Open http://localhost:5180. To try Excel, upload `data/sample.xlsx`. To start over, stop the API and delete `cutover.db` and `cutover.xlsx`. Do the same when coming from v0.1.

Run the tests with `.venv\Scripts\python -m pytest`.

## Connect a Base.com account

Use a test account. Loading creates real products and orders, and new orders can trigger that account's automations.

1. Create an API token in Base.com and set it: `$env:BASE_TOKEN = "..."`
2. List the catalogues and order statuses (read only): `.venv\Scripts\python -m backend.base_api`
3. Set `BASE_INVENTORY_ID` and `BASE_ORDER_STATUS_ID` from that list.
4. Delete `cutover.db`, then start the API. The console shows Base.com as the target.

## Pull from a Shopify test store

1. In the Shopify Dev Dashboard, create a dev store and an app with `read_products` and `read_orders`, and install the app on the store.
2. Set `SHOPIFY_SHOP`, `SHOPIFY_CLIENT_ID` and `SHOPIFY_CLIENT_SECRET`.
3. Run `.venv\Scripts\python -m backend.shopify data shopify-data`. It only reads from the store.
4. Set `CUTOVER_SOURCE` to `shopify-data` and start the API.

Shopify gives access to the last 60 days of orders by default.

## Code

| Path | Purpose |
|---|---|
| `backend/sources.py` | Reads CSV and Excel |
| `backend/engine.py` | Checks, SKU mapping, pack-size conversion, returns |
| `backend/cutover.py` | Decisions, load, reconciliation, gate, rollback (SQLite) |
| `backend/base_api.py`, `mock_base.py` | Base.com connector and its stand-in |
| `backend/shopify.py` | Shopify reader |
| `backend/app.py` | FastAPI endpoints |
| `frontend/src/main.jsx` | React console |
| `bench/planted.py` | Generated test set and plain import comparison |

## Known limits

- No sign-in. Run it on your own machine only.
- Prices must be whole rupees. Others go to review.
- Letter sizes only (S to 5XL), not waist or shoe sizes.
- A saved decision cannot be undone in the console.
- Base.com loads into one warehouse and one price group.

## Next

1. First run against a live Base.com test account and a Shopify dev store
2. WooCommerce test store
3. Parallel run: compare new orders and stock in both systems over several days
4. SOPs and role-based training for non-technical test users
