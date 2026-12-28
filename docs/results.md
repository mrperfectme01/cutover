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
- **None of the 10 missed mistakes was loaded.** Each was hidden behind another problem and shows up once that one is fixed. They are listed below.
- **Did not arrive** means held for a person (Cutover) or dropped because the SKU did not match exactly (plain import). The generator writes about 20% of listing SKUs in a different format, which drives most of the plain import's lost orders.
- **Plain import is a model:** exact SKU match, last row wins, numbers taken as written, returns ignored. It is not Base.com's own importer, which has not been tested.
- **Order figures count what passes the checks.** The console also holds all orders until the review queue is empty.
- **Rows flagged without a planted mistake** are knock-on effects. For example, a listing under the wrong size's SKU puts that size's orders in doubt too. Clean data sets raise no flags.

## The 10 missed mistakes

A miss means the planted problem was not the one reported for its row. The checks report one problem at a time per order or return row, so a second problem on the same row waits its turn. Row numbers match the generated sheets.

| # | Data set | Row | Record | Planted mistake | What hid it |
|---|---|---|---|---|---|
| 1 | 2 | returns 25 | R431, HO09-M | Return for an unknown order | Size: listing title says L |
| 2 | 4 | orders 16 | shopify 5006, HO12-M | Order larger than stock | Size: listing title says L |
| 3 | 4 | orders 687 | shopify 5342, SH46-M | Order larger than stock | Size: listing title says L |
| 4 | 6 | returns 6 | R138, TE52-M | Return for an unknown order | Size: listing title says L |
| 5 | 7 | orders 435 | shopify 5207, SH46-M | Order larger than stock | Size: listing title says L |
| 6 | 8 | orders 587 | woocommerce 5300, SH34-XL | Order larger than stock | Product on hold: its stock count is -256 |
| 7 | 10 | orders 569 | woocommerce 5286, SH03-L | Order larger than stock | Product on hold: its stock count is -286 |
| 8 | 16 | orders 1196 | shopify 5601, HO04-M | Order larger than stock | Size: listing title says L |
| 9 | 18 | returns 37 | R657, HO48-M | Return without a condition | Size: listing title says L |
| 10 | 19 | returns 11 | R166, HO09-M | Return without a condition | Size: listing title says L |

- **Eight rows** carry the SKU of a listing that is itself under the wrong size. Until someone says which size it is, there is no right stock figure or order line to check against.
- **Two orders** (6 and 7) are the only ones with no flag on their own row. Nothing can be compared with a negative stock count. The product is flagged and the order is held with it.
