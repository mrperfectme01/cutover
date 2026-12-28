# Test results

Run with `python -m bench.planted`, which prints the tables below. All data is generated. The right answers come from the generator, not from the engine being tested.

Last run: 28 December 2026. This set is larger than the earlier one (2,200 mistakes): it adds colour codes to the SKUs and five kinds of colour mistake, so the two sets of totals cannot be compared directly.

20 generated data sets, 54,147 rows in total, 2,700 planted mistakes.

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
| Colour in name disagrees with SKU | 100 of 100 |
| Listing under the wrong colour's SKU | 100 of 100 |
| Listing with an unreadable colour code | 100 of 100 |
| Order line exported twice | 100 of 100 |
| Order larger than stock | 93 of 100 |
| Order SKU not in catalogue | 100 of 100 |
| Order in a colour the style is not sold in | 99 of 100 |
| Unreadable order status | 100 of 100 |
| Return without a condition | 95 of 100 |
| Return for an unknown order | 98 of 100 |
| **Total** | **2185 of 2200** |

| Believable mistakes | Caught |
|---|---|
| Valid HSN code, wrong product | 0 of 100 |
| Stock miscounted by 30 | 0 of 100 |
| Cartons labelled as pieces | 0 of 100 |
| Order quantity off by one | 3 of 100 |
| Order in the style's other colour | 3 of 100 |
| **Total** | **6 of 500** |

| Records | Import | Arrived right | Arrived wrong | Did not arrive |
|---|---|---|---|---|
| Products | Plain import | 5,288 of 7,000 | 1,812 | 0 |
| Products | Cutover, before review | 5,326 of 7,000 | 276 | 1,398 |
| Orders | Plain import | 6,656 of 11,100 | 513 | 3,931 |
| Orders | Cutover, before review | 5,594 of 11,100 | 102 | 5,404 |

Suggested SKUs: 294 right, 0 wrong, 1,042 left blank for a person.

Rows flagged that had no mistake planted on them: COLOUR_MISMATCH 374, SIZE_MISMATCH 347, RETURN_MISSING 197, DUPLICATE_ORDER 107, DUPLICATE_SKU 100

## The 15 missed mistakes

| # | Data set | Row | Record | Planted mistake | What hid it |
|---|---|---|---|---|---|
| 1 | 2 | orders 21 | 5009 TE08-WHT-L | Order larger than stock | COLOUR_MISMATCH: Ordered as TE08-WHT-L, but that listing's title says olive |
| 2 | 3 | orders 1414 | 5710 HO12-BLK-M | Order larger than stock | COLOUR_MISMATCH: Ordered as HO12-BLK-M, but that listing's title says navy or L |
| 3 | 4 | returns 55 | R777 SH15-NVY-M | Return without a condition | SIZE_MISMATCH: Returned as SH15-NVY-M, but that listing's title says L |
| 4 | 5 | returns 29 | R552 SH05-BLK-M | Return without a condition | SIZE_MISMATCH: Returned as SH05-BLK-M, but that listing's title says L |
| 5 | 6 | orders 38 | 5018 HO03-OLV-L | Order larger than stock | NO_PACK_SIZE: HO03-OLV-L is on hold: Stock is counted in cartons, but there is no pack size |
| 6 | 7 | returns 29 | R571 te16-wht-m | Return for an unknown order | SIZE_MISMATCH: Returned as te16-wht-m, but that listing's title says L |
| 7 | 7 | returns 26 | R510 HO12-BLU-S | Return without a condition | COLOUR_MISMATCH: Returned as HO12-BLU-S, but that listing's title says white |
| 8 | 10 | returns 36 | R597 TE10-BLU-L | Return without a condition | COLOUR_MISMATCH: Returned as TE10-BLU-L, but that listing's title says olive |
| 9 | 11 | orders 1512 | 5748 SH19-OLV-M | Order larger than stock | BAD_STOCK: SH19-OLV-M is on hold: Stock is missing, blank or negative |
| 10 | 12 | orders 183 | 5096 TE16_NVY_M | Order larger than stock | SIZE_MISMATCH: Ordered as TE16_NVY_M, but that listing's title says L |
| 11 | 15 | orders 1324 | 5665 ACC-24 | Order larger than stock | BAD_STOCK: ACC-24 is on hold: Stock is missing, blank or negative |
| 12 | 15 | returns 21 | R393 TE25-BLK-M | Return for an unknown order | SIZE_MISMATCH: Returned as TE25-BLK-M, but that listing's title says L |
| 13 | 16 | returns 5 | R116 HO00-BLU-M | Return without a condition | SIZE_MISMATCH: Returned as HO00-BLU-M, but that listing's title says L |
| 14 | 18 | orders 272 | 5143 TE20-BLK-L | Order larger than stock | NO_PACK_SIZE: TE20-BLK-L is on hold: Stock is counted in cartons, but there is no pack size |
| 15 | 19 | orders 1300 | 5670 HO06-BLU-S | Order in a colour the style is not sold in | COLOUR_MISMATCH: Ordered as HO06-BLU-S, but that listing's title says olive |

A miss means the planted problem was not the one reported for its row. The checks report one problem at a time per order or return row, so a second problem waits its turn. **None of the 15 was loaded.**

- **Eleven rows** (1 to 4, 6 to 8, 10, 12, 13 and 15) carry the SKU of a listing that is itself under the wrong size or colour. Until a person says which item it is, there is no right stock figure or order line to check against.
- **Four orders** (5, 9, 11 and 14) have no flag on their own row. Their product is on hold because its stock is negative, missing or in cartons with no pack size, so there is nothing to compare the order with.
- Fixing the first problem brings up the planted one in 14 cases. In the other (15), the fix is the correction: the right SKU replaces the wrong colour.

## How to read this

- **The high score is expected.** The mistakes and the rules were written together, so this shows the rules work as intended. It does not predict the score on a real brand's sheets.
- **Believable mistakes get through.** Nothing in the sheets contradicts them. Only a physical count or a second source would catch them. The six "caught" rows were flagged for an unrelated reason.
- **Suggestions are cautious on purpose.** A blank means the size, colour, pack count or model number differed or could not be read, or an order and its listing disagreed.
- **Did not arrive** means held for a person (Cutover) or dropped because the SKU did not match exactly (plain import). The generator writes about 20% of listing SKUs in a different format, which drives most of the plain import's lost orders.
- **Plain import is a model:** exact SKU match, last row wins, numbers taken as written, returns ignored. It is not Base.com's own importer, which has not been tested.
- **Order figures count what passes the checks.** The console also holds all orders until the review queue is empty.
- **Rows flagged without a planted mistake** are knock-on effects. For example, a listing under the wrong colour's SKU puts that SKU's orders in doubt too. Clean data sets raise no flags.
