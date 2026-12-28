# Test results

Run with `python -m bench.planted`. All data is generated. The right answers come from the generator, not from the engine being tested.

20 generated data sets, 54,107 rows in total, 2,200 planted mistakes.

| Mistakes the sheets contradict | Caught |
|---|---|
| Duplicate SKU, different price | 100 of 100 |
| Missing HSN code | 100 of 100 |
| Retired GST rate | 100 of 100 |
| Variant without a parent | 100 of 100 |
| Bundle with an unknown part | 100 of 100 |
| Size in name disagrees with SKU | 100 of 100 |
| Negative stock | 100 of 100 |
| No stock row | 100 of 100 |
| Cartons without a pack size | 100 of 100 |
| Listing price disagrees | 100 of 100 |
| Listing SKU not in catalogue | 100 of 100 |
| Listing under the wrong size's SKU | 100 of 100 |
| Order line exported twice | 100 of 100 |
| Order larger than stock | 94 of 100 |
| Order SKU not in catalogue | 100 of 100 |
| Unreadable order status | 100 of 100 |
| Return without a condition | 98 of 100 |
| Return for an unknown order | 98 of 100 |
| **Total** | **1790 of 1800** |

| Believable mistakes | Caught |
|---|---|
| Valid HSN code, wrong product | 0 of 100 |
| Stock miscounted by 30 | 0 of 100 |
| Cartons labelled as pieces | 0 of 100 |
| Order quantity off by one | 1 of 100 |
| **Total** | **1 of 400** |

| Records | Import | Arrived right | Arrived wrong | Did not arrive |
|---|---|---|---|---|
| Products | Plain import | 5,349 of 7,000 | 1,751 | 0 |
| Products | Cutover, before review | 5,428 of 7,000 | 281 | 1,291 |
| Orders | Plain import | 6,991 of 11,100 | 360 | 3,749 |
| Orders | Cutover, before review | 6,299 of 11,100 | 51 | 4,750 |

Rows flagged that had no mistake planted on them: {'SIZE_MISMATCH': 405, 'RETURN_MISSING': 202, 'DUPLICATE_SKU': 100, 'DUPLICATE_ORDER': 100}

## How to read this

- **The high score is expected.** The mistakes and the rules were written together, so this shows the rules work as intended. It does not predict the score on a real brand's sheets.
- **Believable mistakes get through.** Nothing in the sheets contradicts them. Only a physical count or a second source would catch them. The one "caught" row was flagged for an unrelated reason.
- **The 10 misses were not loaded either.** Eight of those rows were flagged for a wrong size first. The other two are orders for items already on hold.
- **Did not arrive** means held for a person (Cutover) or dropped because the SKU did not match exactly (plain import). The generator writes about 20% of listing SKUs in a different format, which drives most of the plain import's lost orders.
- **Plain import is a model:** exact SKU match, last row wins, numbers taken as written, returns ignored. It is not Base.com's own importer, which has not been tested.
- **Order figures count what passes the checks.** The console also holds all orders until the review queue is empty.
- **Rows flagged without a planted mistake** are knock-on effects. For example, a listing under the wrong size's SKU puts that size's orders in doubt too. Clean data sets raise no flags.
