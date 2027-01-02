# ebay-tools — Claude Context

Monorepo for Pacific Cards Co. eBay operations. Three independent subprojects share the same repo and Supabase database.

## Subprojects

### 1. Traffic Analytics (`traffic_analytics/`)
Daily pipeline fetching eBay data into Supabase. Runs via `analytics-ingest.yml`, triggered twice daily by cron-job.org at 11:00 UTC (3am PST) and 20:00 UTC (12pm PST) — updated from once-daily 2026-10-08.

Steps in order:
1. `sync_listings` — active listings → `listing_metadata` (also backfills `quantity`/`quantity_sold` and, once per listing via GetItem in `traffic_analytics/listing_details.py`, `category_id`/`category_name` plus `condition_id`/`sport_or_game`/`grader`/`grade`, stamped `details_synced_at`; see Public Listings Sheet)
2. `fetch_analytics` — traffic metrics → `listing_metrics_raw`
3. `fetch_orders` — order line items → `orders_raw` (also sets `buyer_key`, an HMAC of the buyer username for repeat-buyer counting, added 2026-12-27; never store or log the username. Past rows: `buyer-key-backfill.yml`)
4. `fetch_finances` — all financial transactions → `order_fees`
4b. `fetch_veeqo_labels` — shipping labels bought in Veeqo → `order_fees` (added 2026-11-07). `fee_type='SHIPPING_LABEL'`, `DEBIT`, `billing_transaction_id='VEEQO-<shipment_id>'`, `ON CONFLICT DO NOTHING` (never resets a user-assigned group). eBay-channel orders use the eBay order id (Veeqo `number` == eBay order id) so they flow into Sales `shipping_cost`; any other channel gets a made-up `order_id` of `VEEQO-<veeqo number>` (e.g. `VEEQO-P-2245589525`) and shows in Ad Fees only, group assigned by hand. eBay does NOT report Veeqo-bought labels, so no dedupe. 14-day lookback daily; `--backfill` pulls everything since 2026-11-04. Skips zero-cost (marked shipped, no label) and `tracking_number.cancelled` shipments. **Voids are not handled**: a label voided after import stays in the DB — offset it with a negative `shipping` row in New Entries. Never print Veeqo order JSON (PII; public Actions logs).
4c. `fetch_ads` — Promoted Listings cost-per-click results by listing/campaign/day → `ad_listing_daily` (added 2026-11-27). One `LISTING_PERFORMANCE_REPORT` (ON_SITE, COST_PER_CLICK, dimensions listing_id + campaign_id + ad_group_id + day; ad groups summed) per 7 days (**eBay refuses a by-day report longer than 7 days**, 400; the week the clocks go back is 7 days + 1 hour and is refused too, so `windows()` shortens it by a day), ~1-2 min each. First GitHub run (3 AM PT 2026-11-28) not yet checked. Each run re-reads the last 14 Pacific days through yesterday and replaces them (eBay credits ad sales late); eBay's partial "today" rows are dropped. Uses the scheduler's `EBAY_REFRESH_TOKEN` (needs `sell.marketing`; the `_READ` token can't make reports). Non-blocking (`continue-on-error`, 12 min) with a warning step. RLS on, no policies except `seller_hub_reader_select`: the PCC Seller Hub reads it with the `seller_hub_reader` login (SELECT on this table only; connection string in the Seller Hub's `.env.local` as `ADS_DB_URL`). Logs print dates and counts only (public Actions logs). Backfill: `.venv/bin/python -m traffic_analytics.fetch_ads --from YYYY-MM-DD --to YYYY-MM-DD`. History starts 2026-08-30 (backfilled 2026-11-27). Tests: `tests/test_fetch_ads.py`.
5. `compute_metrics` — derived metrics → `listing_metrics_computed` (recomputes only the trailing 14 days; `COMPUTE_FULL=1` rebuilds all history, needed after a formula change. Nothing downstream reads this table today — the dashboard reads `listing_metrics_raw` + `orders_raw` directly)
6. `traffic_dashboard.generate_dashboard` — writes `docs/traffic/traffic_data.json`, committed back to the repo by the workflow so GitHub Pages picks it up

**Traffic Dashboard (GitHub Pages, `docs/traffic/`)** — live at `pacificcards.github.io/ebay-tools/traffic/`:
- All active/active_hidden listings in one sortable table: Listing (links to the live eBay item, sticky first column) | Price | Qty | **CTR** | Impressions | Views | **Non-Search Views** | 7-day **CTR** sparkline (reworked 2026-11-03)
- **Table metrics are SEARCH-only (2026-11-03, replaces the old `narrow|all-sources` display):** Impressions = `impressions_search` (`LISTING_IMPRESSION_SEARCH_RESULTS_PAGE`), Views = `views_search` (`LISTING_VIEWS_SOURCE_SEARCH_RESULTS_PAGE`), CTR = search views ÷ search impressions (computed in the page, not eBay's `CLICK_THROUGH_RATE`). **Non-Search Views** = `views_store + views_direct + views_off_ebay + views_other_ebay`, NULL (shown blank) if any of the four is NULL. `traffic_data.json` per-day arrays are `[search impressions, search views, non-search views]`. KPI tiles, expanded-row charts and Worst Performers all use these same search numbers; `impressions_all_sources`/`views_total` are still stored but no longer shown on the dashboard.
- Date range picker (1D / 7D / Custom, default 1D) controls the table's aggregation window; each metric shows value + delta vs. the equivalent prior period
- Search box, category filter (from `listing_metadata.category_name`), "hide sold out (qty 0)" toggle (checked by default)
- Click a row to expand Impressions/Views/CTR detail charts with hover tooltips (tap-to-see on touch; no drag-scrub on mobile, see Constraints)
- KPI row: Sales (Yesterday, $ primary + Units/Orders each with their own delta), Inventory Value (combined with active listing count), Traffic (Yesterday: Impressions/Views/CTR side by side)
- Worst Performers section (jump button in header): Lowest Search Impressions (**0** search impressions over trailing 7d — threshold retuned 2026-11-03 because search impressions are small, median 5/7d; the old ≤25 would flag ~77% of the catalog) and Lowest CTR (0% at ≥50 search impressions), both sortable on every column, sorted by price by default so the costliest problems surface first; listings with zero data in the window are excluded rather than mislabeled (see pagination bug below). **Listings that started <24h before the analytics sync are also excluded** (2026-11-03): `listing_metadata.start_time` (eBay `ListingDetails.StartTime`, filled by `sync_listings` from the same GetMyeBaySelling call) is compared with `synced_at` (`MAX(last_synced_at)`, written to `traffic_data.json`); NULL start_time = not excluded; a relist resets StartTime, so it counts as new again for 24h
- **Mobile-optimized (2026-08-08/09)** — user views this on mobile >50% of the time. Sticky first column capped at 128px (not desktop's 340px) so scrolling actually reveals other columns; KPI tiles and detail charts stack to 1 column under 640px; detail chart sizing decoupled from the table's own 840px min-width (see Constraints, this one took 3 iterations to get right)
- **Daily email report deprecated 2026-08-08** — this dashboard replaced it; `send_daily_report.py` and `report_listings.json` were deleted, and the workflow step removed
- Generator: `traffic_dashboard/generate_dashboard.py`

### 2. P&L Accounting (`pl/`)
Google Sheets-based P&L. Script: `pl/sync_to_sheets.py`. Runs daily via `pl-ingest.yml` (triggers after analytics ingest). GitHub Action name: **"P&L ingest"** (triggerable manually from Actions tab).

Sheet tabs: **Sales**, **Purchases**, **Ad Fees**, **P&L by Group** (all dates), **P&L <year>** (one per year from 2026, added automatically), **Monthly**, **New Entries**, **WhatNot Shows**. The user's own tabs **Waterfall** and **Sheet2** read P&L by Group by column letter: never move its columns. Its group order follows the Sales tab (newest sale first), so it shifts between syncs, and the hand-typed Open/Closed statuses beside the list in Sheet2 do not move with it.

#### Column schemas (current)
- **Sales**: `order_date | title | gross_sale | net_payout | shipping_cost | order_id | ebay_order_id | listing_id | group | source`
  - `shipping_cost` (col E) = from `order_fees` SHIPPING_LABEL DEBIT, proportionally split for multi-line orders; blank if label was via Pirateship or not yet reported by eBay
  - `order_id` (col F) = full internal key (e.g. `22-14785-63636_10082049011622`) — used for group persistence
  - `ebay_order_id` (col G) = base order ID (e.g. `22-14785-63636`) — matches Ad Fees tab for cross-reference; blank for manual sales
  - `listing_id` (col H) = eBay listing ID; blank for manual sales; used to trace listing→group relationship
  - `group` (col I) = user-editable; resolved by header name in code, not hardcoded index
  - `source` (col J) = "eBay" for eBay orders; for manual sales, uses the `vendor` field from the New Entries row (e.g. "Dealernet", "WhatNot", "Tradepost", "Card Show", "eBay (Manual)"); falls back to "Manual" if vendor was blank
  - `gross_sale` is populated for manual sales (= entered amount, same as net_payout); was blank before 2026-09-15
  - **Refunds are NOT netted on the Sales tab (changed 2026-11-07)** — a refunded sale stays an ordinary sale at full `gross_sale`/`net_payout`. The refund is its own Ad Fees row (category `Order Refund`, see below) and is subtracted in P&L by Group and Monthly. (From 2026-10-20 until 2026-11-07 refunds were netted into the Sales row; that was reverted at the user's direction.) **eBay's refund amount is on the NET-payout basis** (an $819.95 sale with a $722.49 payout is refunded $722.49), so subtracting it raw from gross leaves a bogus ≈ eBay-fee remainder — that is why Ad Fees has the grossed-up `gross_refund` column. Only DEBIT refunds (money out to the buyer) count; **CREDIT rows (e.g. `DISPUTE_HOLD_REVERSE`) are money in and stay in the Adjustments column.**
- **Purchases**: `purchase_date | description | vendor | total_cost | source | id | group`
- **Ad Fees**: `date | fee_type | amount | order_id | listing_id | title | transaction_id | group | category | booking_entry | gross_refund`
  - `order_id` populated for SHIPPING_LABEL rows; blank for NON_SALE_CHARGE (ad spend has no order-level attribution)
  - `listing_id` + `title` populated for most rows; derived from `listing_metadata` or `orders_raw` via join
  - `group` (col H) auto-populated from matching order (SHIPPING_LABEL) or matching listing (NON_SALE_CHARGE) via SQL COALESCE; user-editable and persisted to `order_fees.group_name`
  - `category` (col I) auto-computed, not editable: NON_SALE_CHARGE→"Ad Fee", SHIPPING_LABEL DEBIT/SHIPPING_MANUAL→"Shipping", REFUND/CREDIT/ADJUSTMENT DEBIT rows on an order we have→"Order Refund" (informational only — already netted into that order's Sales row, deliberately NOT counted by the P&L adjustments column so profit isn't double-counted), remaining REFUND/CREDIT/ADJUSTMENT/ADJUSTMENT_MANUAL/SHIPPING_LABEL CREDIT→"Adjustment", else→"Other"
  - `booking_entry` (col J) = "CREDIT" or "DEBIT" from DB; used by P&L adjustments formula to sign the adjustments column
  - `gross_refund` (col K, added 2026-11-07, appended last so group/category column positions did not move) = for `Order Refund` rows only, the refund restated on the GROSS basis: `amount × order gross ÷ order payout`, capped so an order's refunds never exceed its gross; refunds beyond 1.5× gross are treated as bad data (0); blank if the order's SALE payout isn't in the DB yet. Blank for every other row.
  - `Order Refund` rows (DEBIT refund/credit/adjustment on an order we have a sale for) take the **sale's group** like shipping labels do (user-editable; a multi-group order uses one of its groups — reassign by hand). Single definition: `is_order_refund` in `fetch_ad_fees`.
- **P&L by Group**: `group | gross_sales | net_payout | costs | ad_fees | shipping_cost | adjustments | profit | margin` (`gross_sales` added 2026-11-07, left of net_payout)
  - `gross_sales` = SUMIF(Sales!C gross_sale) per group − SUMIFS(Ad Fees!K gross_refund) per group. **For sales-tax reporting only (tax is owed on GROSS sales, confirmed by user 2026-11-07); profit and margin never read it.** Manual sales: gross = net (entered amount).
  - `net_payout` = SUMIF(Sales!D) per group − SUMIFS(Ad Fees!C, category "Order Refund") per group
  - `costs` = SUMIF(Purchases!D) per group
  - `ad_fees` = BYROW+LAMBDA SUMIFS(Ad Fees!C, group, "Ad Fee") per group, CREDIT rows subtracted (fixed 2027-01-01; they were being added as cost)
  - `shipping_cost` = BYROW+LAMBDA SUMIFS(Ad Fees!C, group, "Shipping") per group — includes both eBay SHIPPING_LABEL and manual SHIPPING_MANUAL rows
  - `adjustments` = BYROW+LAMBDA (SUMIFS category="Adjustment" AND booking_entry="CREDIT") − (SUMIFS ... "DEBIT") per group — signed: positive = net credit/refund received, negative = net refund paid out. `Order Refund` rows are deliberately NOT here (already subtracted from net_payout).
  - `profit` = ARRAYFORMULA(net_payout − costs − ad_fees − shipping_cost + adjustments)
  - `margin` = ARRAYFORMULA(profit / costs) per group; blank when costs = 0
- **P&L <year>**: same columns and formulas as P&L by Group, limited to transactions dated in that year (`write_pl_tab(year=...)`). By transaction date only: unsold stock is NOT carried between years, so 2026 shows its full cost and 2027 shows its sales with no cost. How to carry it over is the user's open decision.
- **Monthly**: Formula-driven tab (Jan 2026 through December of the current year, no row limit, since 2027-01-01). Columns: `Month | eBay | Dealernet | Tradepost | WhatNot | Card Show | Other | Total`. Each cell is a SUMPRODUCT formula referencing Sales!A:C:J. **Since 2026-11-07 the eBay and Total columns also subtract Ad Fees `gross_refund` (col K) by the month the refund was issued** (Other is unchanged: it is Total minus the named channels). eBay column sums source="eBay" and source="eBay (Manual)" together. Other = Total − named columns. **Does not need a sync to stay current** — formulas live-update as Sales tab changes. Added 2026-09-15.
- **New Entries**: `date | description | type | amount | vendor | payment_method | group | status | record_id`
  - `record_id` (col 9) — stamped on insert: `MANUAL-{hex}` for sales, numeric `import_queue.id` for purchases, `SHIP-{hex}` for shipping
  - Deletion: set `status` to anything containing "mark" + "delet" (e.g. "Marked for Deletion") → hard DELETE from DB, stamp "Deleted {date}"
  - Scope: deletion only works on manual entries (record_id must be present); eBay-sourced rows cannot be deleted via this flow

- `gross_sale` = item price + buyer-paid shipping
- `net_payout` = eBay SALE CREDIT after fees, proportionally split for multi-line orders
- `group` column is user-editable on Sales, Purchases, and Ad Fees tabs — preserved across syncs via Supabase
- Ad Fees `group` assignments flow into P&L by Group costs (alongside Purchases costs)
- Purchases tab columns: `purchase_date | description | vendor | total_cost | source | id | group`
  - eBay purchases show vendor = "eBay"; manual entries show vendor from New Entries tab
  - eBay-sourced purchases are fetched by `traffic_analytics/fetch_ebay_purchases.py` (`ebay-purchases.yml`, separate from `analytics-ingest.yml`) — runs **daily** at 10:00 UTC (3am PT), 14-day lookback window, deduped via `ON CONFLICT DO NOTHING` on `(ebay_item_id, transaction_id)`. Uses **GetOrders** API with `OrderRole=Buyer` (switched from `GetMyeBayBuying` 2026-09-10 — WonList silently dropped multi-item bundle orders; GetOrders captures every transaction individually). Per-item pricing: `TransactionPrice` (per-unit price) × `QuantityPurchased` + `ActualShippingCost` = `total_cost`. **`TransactionPrice` is per-unit, not total** — for qty > 1 orders, total_cost must be `TransactionPrice × qty + shipping` (bug fixed 2026-09-15; 3 historical multi-qty records corrected in DB).
- New Entries amounts can include `$` sign — stripped automatically on sync
- New Entries processing uses savepoints — one bad row won't abort the whole batch
- New Entries rows with a blank/non-numeric amount, an unreadable date, or a date 31+ days ahead are stamped `✗ Invalid amount` / `✗ Invalid date`; a failed DB insert is stamped `✗ Not saved`. These rows are re-checked every sync, so the user just fixes the cell (2027-01-01)
- Credentials: `pl/credentials/service_account.json` (gitignored)
- Service account: `ebay-tools-sheets@pcc-accounting.iam.gserviceaccount.com`

#### Manual entries via New Entries tab
| `type` value | Routes to | record_id format | Notes |
|---|---|---|---|
| `purchase` or blank | Purchases tab (`import_queue`) | numeric id | default |
| `sale` | Sales tab (`orders_raw`) | `MANUAL-{hex16}` | gross_sale = net_payout = entered amount; source col = vendor field (falls back to "Manual" if blank); vendor stored in `orders_raw.vendor` |
| `shipping` | Ad Fees tab (`order_fees` as SHIPPING_MANUAL) | `SHIP-{hex16}` | appears with category="Shipping"; flows into P&L shipping_cost |
| `adjustment` | Ad Fees tab (`order_fees` as ADJUSTMENT_MANUAL DEBIT) | `ADJ-{hex16}` | appears with category="Adjustment"; flows into P&L adjustments column. NOTE: always inserts as DEBIT — use for refunds paid OUT (costs). For eBay credits/refunds received, enter eBay-sourced CREDIT rows are imported automatically via `fetch_finances`. |
| anything else | — | stamps `✗ Invalid type: '...'` | skipped |

- Group assigned in New Entries carries through to the destination tab correctly
- Required fields for `shipping` type: date, amount, group; description is optional; vendor/payment_method ignored

#### Planned: Listing-level P&L hierarchy (NOT YET BUILT — 2026-06-23)
Architecture decision: move group assignment from order/fee level to **listing level**.

**Hierarchy:** Group > Listing > Order
- A group contains multiple listings (e.g. all cards from one hobby box break)
- A listing has many orders; all orders for a listing map to the same group
- Shipping costs and ad spend attributed at listing level, then roll up to group

**New table: `listing_groups`** (`listing_id | group_name | title`)
- Do NOT anchor to `listing_metadata` — it only covers listings active since 2026-05-23; 164 of 243 distinct listing_ids in `orders_raw` are missing from it
- Seed titles from `orders_raw.title` — all 243 distinct listing_ids have titles (confirmed complete)
- Group assignment happens in a new **Listings** tab in the sheet (one row per listing, one `group` column to edit)
- Sales, Ad Fees tabs become read-only for group (display only, derived from listing)

**Cost attribution facts (confirmed from DB):**
- Shipping labels (`SHIPPING_LABEL`): 721 of 729 rows have `order_id`; join to `orders_raw` via `SPLIT_PART(order_id, '_', 1)` — 591 orders matched, $1,377 attributable
- Ad spend (`NON_SALE_CHARGE`): 333 of 336 rows have `listing_id`; NO `order_id` — listing-level only, $2,132 total
- Existing group assignments on `orders_raw` and `order_fees`: clean slate acceptable, will be reassigned via Listings tab

**Goal:** per-listing profitability (revenue - shipping label - ad spend = listing profit); groups aggregate listings for batch P&L

**Still to decide before building:**
- Whether to add a P&L by Listing tab (in addition to P&L by Group)
- Exact migration plan for existing group assignments

#### Whatnot earnings ingest — LIVE (built 2026-12-15)
Final Whatnot EARNINGS (Dogtown Breaks seller account `dogtownbreakers`) flow into this P&L automatically, replacing hand-typed WhatNot New Entries.

**How it works:** `traffic_analytics/fetch_whatnot_earnings.py`, a non-blocking step in `analytics-ingest.yml` (`continue-on-error`, 10 min, warning step; skipped on push runs; secret `WHATNOT_PAT`). Requests `seller_financial_report` in ≤14-day windows (14-day lookback daily; `--backfill` = since 2026-11-01; `--dry-run` prints per-show totals only). Each `ORDER_EARNINGS` line → `orders_raw` row: `order_id='WN-<ledger_transaction_id>'`, `sale_price=transaction_amount`, `listing_id=livestream_id`, `order_date` = order placed date in Pacific time, `vendor='WhatNot'`, `ON CONFLICT DO NOTHING`. Shows → new table `whatnot_shows(livestream_id PK, title, show_date, group_name, orders_total)` (RLS on). **X of Y (2026-12-15):** each run also pages `GET /orders` (newest first; 45 days daily, since 2026-11-01 on `--backfill`) and stores per show `orders_total` = orders not `failed`/`cancelled`; a show first seen there (no final orders yet) is inserted with its title from `GET /shows/{id}`. A show whose first order is within a day of the lookback cutoff is skipped (may be partly paged). Older shows keep their last total. Other transaction types are NOT imported yet: counted and raised as `::warning` (none seen through 2026-12-15). Buyer columns are dropped at CSV parse.
**Sheet:** `fetch_sales` treats `WN-%` like `MANUAL-%` (gross = net = `sale_price`, no eBay fee join, ids blank, source = vendor → "WhatNot", so Monthly's WhatNot column fills). New **WhatNot Shows** tab (`show_date | show | orders_final | earnings | group | livestream_id`; `orders_final` reads "10 of 60", or a bare count if `orders_total` is NULL): the group typed there is saved to `whatnot_shows.group_name` and every order of that show takes it (`COALESCE(show group, order group)`); `write_sales_tab` skips the sheet-override for `WN-` rows so a stale Sales value can't undo a show-group change. Tests: `tests/test_fetch_whatnot_earnings.py` + WN cases in `tests/test_sync_to_sheets.py`.
**Backfill 2026-12-15:** 70 orders, $442.15: 11/30 show 30 / $173.90 (= hand entry exactly), 12/6 show 30 / $102.02, 12/9 show 10 / $166.23 (still filling).

**Decided (don't re-litigate):**
- **Per-order rows** on the Sales tab (not one row per show).
- **Whatnot gross_sale = take-home** (user 2026-12-15): `transaction_amount`, after Whatnot fees and seller shipping; same value as net_payout.
- **Start 2026-11-01**; anything earlier is ignored (the Feb/Mar/Apr "Whatnot Revenue" hand entries stay as they are).
- **Only final/confirmed earnings** reach the sheet — source is ONLY the `seller_financial_report`, never show analytics' `estimated_earnings`.
- **Group assigned per show** on the WhatNot Shows tab.
- Daily cadence is fine (speed not important); no webhooks.
- **PAT never expires** (user 2026-12-15) — no renewal reminder needed.
- The hand-typed 11/30 and 12/6 WhatNot entries were deleted by the user 2026-12-15 (replaced by the import).
- **Ad fees: on hold** (user parked it). Wanted show-by-show, labelled "Ad Fee". The API has NO ad/promotion spend and Whatnot emails no ad receipts to the Gmail inbox → would be hand-entered per show (idea: an ad-fees column on the WhatNot Shows tab → Ad Fees rows, category "Ad Fee", show's group).

**Not built yet:** refunds/shipping charges/tips (Monthly tab assumes every Order Refund is eBay, so WN refunds need their own handling).

**How earnings become final (verified on real data 2026-12-12):** show ends → orders `pending_fulfillment` → seller ships one package per buyer → package **delivered** → that buyer's orders flip to `completed` → an `ORDER_EARNINGS` ledger line is created → appears in the financial report up to ~24h later. Payment-failed (`failed`) and cancelled orders never appear. So a show fills in buyer by buyer over ~3–9 days (11/30 show paid on Dec 4, 7, 9; 12/9 show had 0 of 60 paid on 12/12 with all 19 packages in transit). Refunds after completion arrive as separate `ORDER_REFUND` lines.

**Whatnot Seller API facts:**
- Base `https://api.whatnot.com/seller-api/rest/v2`, `Authorization: Bearer <PAT>`. v2 GA since 2026-10-29 (NOT developer preview). PAT (`wn_pat_tk_…`, never expires) is in local `.env` and GitHub secret `WHATNOT_PAT`.
- Rate limit: docs say 10 req/s; the MCP connector got `RateLimit-Limit: 2` (429s when 6 calls fired at once). Pace calls.
- Reports are async: POST /reports → poll GET /reports/{id} → `report_url` (S3 CSV). Window `[start_date, end_date)` on transaction completion time. Earliest available date and max window length are undocumented — test before planning a full backfill.
- Financial report `transaction_type` (9 documented): `ORDER_EARNINGS`, `SHIPPING_CHARGE`, `CARRIER_ADJUSTMENT`, `CARRIER_ADJUSTMENT_REFUND`, `ORDER_REFUND`, `ORDER_REFUND_SHIPPING_COSTS`, `APPEALED_ORDER_REFUND`, `APPEALED_ORDER_REFUND_SHIPPING_COSTS`, `TIP`. Only ORDER_EARNINGS seen so far. Amounts signed (negative = charge/refund). Unique key `ledger_transaction_id`. Each ORDER_EARNINGS line has `order_id`, `livestream_id`/`livestream_title` (0 of 50 lines lacked a show), `original_item_price`, `coupon_cost`, `post_coupon_price`, `seller_shipping_charge`, `commission_fee`, `commission_tax`, `processing_fee`, `processing_fee_tax`, `transaction_amount` (= net earnings; verified `post_coupon_price − commission − commission_tax − processing − processing_tax − seller_shipping = transaction_amount` on all 50 lines). One line per order so far (no qty > 1).
- **PII:** the report has `buyer_name`, `buyer_state`, `buyer_country` — never log (public Actions logs), never store.
- No ad spend, no bank payouts anywhere in the API.

**Related:** Whatnot MCP connector added to Claude Code 2026-12-12 (local scope, `/Users/eastcoastlimited/ClaudeCode`). Report CSVs for 2026-11-14 → 2026-12-12 saved at `/Users/eastcoastlimited/ClaudeCode/Dogtown_Breaks/reports/` (contains buyer names — not in this repo).

### 3. Listener (`listener/`)
Scans eBay every 30 minutes for underpriced cards on a watchlist. Fires Discord alerts on new finds (`#pokemon-listings`).

**Status (2027-01-01):** live; 9 active cards. Rebuilt that day: percent limits, TCGplayer prices, card checks, add by link, restock watch. 171 tests in `tests/`.

- Triggered by cron-job.org → `workflow_dispatch` on `listener.yml`
- Schedule: :03/:33, about 6am–11pm Pacific by run history (job ID: 7684877)
- Dedup via Supabase `listener_seen_items` table
- Results logged to Google Sheet (Watchlist tab); finds go to Discord only (Observed Listings tab dropped 2027-01-01)

#### Watchlist tab columns (in order)
`Active (Y/N)` | `Description` | `Category` | `Market Price` | `Max %` | `Min %` | `Hint URL(s)` | `EPID` | `EPID Status` | `Last Hit` (col J, unused since 2027-01-01) | `TCGplayer Link` (col K)

#### Key listener behavior
- **Raw cards only** — search filters (both EPID and keyword paths, via `_search_raw_cards()` in `listener/ebay.py`): BIN only (`buyingOptions:{FIXED_PRICE}`, plus dropping auctions that have a Buy It Now button, which eBay includes), US location only (`itemLocationCountry:US`), listed in last 12h, plus eBay's native `Graded: No` item-aspect filter. The `Graded` aspect is scoped per category, so each search runs separately against 3 assumed trading-card categories (`_RAW_CARD_CATEGORY_IDS = ("183050", "183454", "261328")`) with `aspect_filter=categoryId:<id>,Graded:{No}`, then results are merged/deduped by item_id. No support yet for watching graded cards — see Open TODOs.
- Alert range = **Min % to Max % of Market Price** (user's design, 2027-01-01; replaced fixed dollar limits). A row with no Market Price or Max % is skipped. Cards added through Discord need a market price and default to 120% / 60%.
- Discord alert: 3-tier emoji 🟢 >5% below / 🟡 within ±5% / 🔴 >5% above market; only when Market Price is set
- Discord alert is an **embed with up to 4 listing photos** (added 2026-11-11): first embed holds title (links to listing), price line, listed/seller line, color matching the emoji tier, and photo 1; photos 2–4 are extra embeds sharing the same `url`, which Discord merges into one gallery. Photos load straight from eBay's CDN (`i.ebayimg.com`, upsized to `s-l1600`) — nothing is uploaded to Discord. Photo URLs come from the search response only (`image` + `additionalImages`, parsed into `image_urls` by `_parse_items`) — no extra eBay calls. Search returns a listing's full photo set (verified live 2026-11-11: up to 23 per listing; an item lookup on 12 listings with <4 photos never found more), so don't re-add a per-item top-up lookup. If Discord rejects the embed, `send_alert` resends the old plain-text message.
- Listing time shown as time-only in PT (e.g. `Listed: 2:32 PM`)
- Sellers with 0 feedback score or 0% positive rating are silently skipped — no sheet write, no alert
- Stale alert: daily ~8am PST (16:03 UTC), consolidated Discord message for active rows with no new alert in 3+ days. **"Last alert" comes from Supabase** (`MAX(first_seen_at)` per `watchlist_description` in `listener_seen_items`, matched case/space-insensitively), not the sheet's `Last Hit` column (fixed 2026-11-11 — rows added via `#watchlist-add` had a blank Last Hit with no formula, so they were flagged stale every day).
- **Card checks before alerting** (2027-01-01, `listener/card_filter.py`; user wants raw, English, Near Mint only): each new listing is opened once. Must be Ungraded, `Card Condition` = "Near mint or better", Language English or blank, right card number (Pokémon rows; number read from Description), no played/graded/foreign/lot/proxy/pick title words. Price used for limits and % = item + cheapest shipping to the zip in the `SHIP_TO_ZIP` secret (eBay computes calculated shipping; keep the zip out of this public repo). Skipped listings are logged as `✗ Filtered` and stored with a NULL description so the stale alert ignores them.
- **Add a card by link** (2027-01-01, `fill_new_cards` in `listener/tcg_prices.py`): a Watchlist row with a TCGplayer Link and no Description is filled in on the next listener run (Description = name + number, Market Price, Active Y, 120% / 60% unless set). Failures set Active to N and post to Discord. Pokémon singles only. Clearing a row's Description refills it from the link.
- **Weekly market prices** (built 2027-01-01, `listener/tcg_prices.py`, `tcg-prices.yml`, Mondays): sets Market Price on active Pokémon rows to the TCGplayer Near Mint market price, found through `TCGplayer Link`. Uses the data behind TCGplayer's own pages (unofficial, no open API). Keep it weekly with 10 s between requests; if refused it stops and posts to Discord, no workarounds. User does not count asking prices as market price; sold-comps.com is not to be relied on.
- **Restock watch** (built 2027-01-01, `listener/restock.py`): `Restock Watch` tab (Active | Listing Link | Title | Status; the last two auto-filled; user wants no extra columns), checked at the start of every listener run; sold out → in stock posts to the same Discord alerts channel. The tab is the only memory (no DB table). eBay keeps reporting ended listings as IN_STOCK, so `itemEndDate` is checked. A failure here never stops the card alerts. User chose 30-minute checks and this tab.
- **Decisions (don't re-litigate, user 2027-01-01):** market price = TCGplayer Near Mint, never asking prices; Near Mint only, no LP; no auctions, even with a Buy It Now button; shipping counts toward the price; limits are percentages in the sheet; Discord is enough, no Observed Listings tab; no sold-price tracking for now.
- **Tried and dropped:** sold-comps.com prices (user: can't rely on it); eBay's Marketplace Insights API (our app has no access); going price from the cheapest 10% of live listings (within 0–6% of sold prices on six cards, but user rejected asking prices). If sold prices are ever wanted: re-checking listings in `listener_seen_items` matched sold-comps on 96 of 96.
- **Known limits:** played cards marked Near Mint with a clean title still pass; a price cut more than 12 hours after listing is never seen; long TCGplayer names can hide listings, so shorten the Description (Charmander 044: 16 → 22 matches).
- Discord ingestion: post natural language in `#watchlist-add` → Claude Haiku parses → new Watchlist row + bot reply
- EPID lookup: uses Hint URL → Browse API → Catalog API fallback → keyword search
- `COL_EPID = 8`, `COL_EPID_STATUS = 9` (1-based, in `listener/sheets.py`)
- Discord bot requires Message Content Intent enabled in Discord developer portal

### 4. Market Monitor (`market_monitor/`)
Daily pipeline that tracks active eBay listings for ~12 sealed product search queries. Runs via `market-monitor.yml` at 11:00 UTC (4am PDT) on a GHA schedule. Live at `pacificcards.github.io/ebay-tools/market/`.

**Steps in order:**
1. `fetch_market.py` — reads `pcc_sealed_monitor` Google Sheet ("Queries" tab), searches eBay Browse API (paginated, BIN + auction, up to 2,000 results/query), upserts per-listing tracking and daily aggregate stats to Supabase
2. `generate_dashboard.py` — reads last 90 days of DB data, writes `docs/market/market_data.json`
3. GHA commits `market_data.json` back to repo → GitHub Pages serves updated dashboard

**Google Sheet config (`pcc_sealed_monitor` → `Queries` tab):**
Columns: `Name | Exclusions | Category | CategoryID | Min Price | Max Price | Active | MSRP | Presale Date | Release Date | Type`
- `CategoryID` = numeric eBay category ID (col D); user fills with a VLOOKUP formula. Code reads this only — non-numeric values log an error and run without category filter. `Category` col exists for the formula reference but is never read by code.
- `Active` = `Yes` / `Y` / `TRUE` — non-yes rows are skipped
- `Exclusions` = CSV of terms → appended as eBay `-keyword` exclusions to the query (per-query, not global)
- `MSRP` = optional; stored in DB and shown as a dashed amber reference line on trend charts
- `Presale Date` / `Release Date` = optional dates for future trend chart annotations
- `Type` = product type label (e.g. "Baseball", "Pokemon", "Disney Lorcana") — shown in Overview table
- Query `id` (DB key) is auto-derived: slugified lowercase Name
- **DO NOT add "case" as a global exclusion** — some queries specifically search for sealed cases. Exclusions are per-row.

**Lot filter (`_LOT_RE` in `fetch_market.py`) — Layer 2 after eBay category filter:**
Filters by title. Catches: `2x / x2`, `lot of N`, `2+ boxes`, `bundle`, `case of N`, `booster box case`, `pack/set of N`, `qty 2–9`, `(4)/(12)/etc in parens`, `team/player/case break`, `spot auction`, `$N auctions`
- **DO NOT use the eBay Taxonomy API for category lookup** — it returned wrong IDs. Use the numeric ID directly in the CategoryID column.

**Key behaviors:**
- BIN + auction both fetched; auction current-bid price stored (not $0); `itemEndDate` stored as `end_time` in `market_snapshot_items`
- Price stats (median, histogram) use BIN-only items — auctions excluded from pricing, counted in supply
- `generate_dashboard.py` uses `max(date)` from DB as "today" — avoids UTC/PT date mismatch
- Queries list in market_data.json filtered to only queries that ran on the most recent snapshot date
- Metadata (msrp, type, presale_date, release_date) read via `DISTINCT ON (query_id) ORDER BY date DESC` — always returns most recent value, not lex max

**Database tables:**
- `market_snapshots` — daily aggregate per query: `(query_id, date)` UNIQUE; stores count, new_count, gone_count, price stats, msrp, presale_date, release_date, type, fetched_at
- `market_snapshot_items` — per-listing lifespan: `(query_id, item_id)` UNIQUE; `first_seen`, `last_seen`, `end_time TIMESTAMPTZ NULL` (auction end from eBay), `url`
- `market_sold_items` — sold comps from sold-comps.com: `(query_id, item_id)` UNIQUE; `sold_price`, `shipping_price`, `total_price`, `buying_format`, `condition`, `ended_at TIMESTAMPTZ` (PT-normalized), `url`, `bid_count`, `seller_username`, `seller_positive_pct`, `seller_feedback_score`, `fetched_at`; index on `(query_id, ended_at DESC)`

**market_data.json keys:**
- `generated_at`, `fetched_at` — date string and ISO timestamp of last pipeline run
- `queries` — list of `{id, name, type, msrp, presale_date, release_date}` for active queries
- `trends`, `today`, `yesterday` — standard snapshot data
- `new_medians`, `gone_medians` — median BIN price of new/gone listings per query
- `bin_listings` — `{title, price, url}` per query
- `auction_listings` — `{title, price, url, end_time}` per query
- `prices` — BIN price floats per query (histogram source)
- `gone_items` — `{item_id, title, price, buying_format, first_seen, url}` per query
- `sold_comps` — per query: `{sold_count, sold_median, sold_p25, sold_p75, sold_fetched_at}` from 30-day window of `market_sold_items`; empty dict `{}` if table not yet populated (generate_dashboard.py handles this gracefully)
- `sold_trends` — per query: array of `{date, median, prices:[]}` for each day in last 30 days (daily sold median + all individual prices; used for time-series on price chart)
- `sold_items` — per query: array of `{date, price, sold, shipping, title, condition, url}` sorted newest first (full per-listing detail for drilldown table)

**Dashboard (GitHub Pages):**
URL: `pacificcards.github.io/ebay-tools/market/`
- Favicon: Pacific Cards Co. circle logo (`docs/market/favicon.png`)
- Overview table: sortable by 11 columns: Product, Type, Listings, Median Price, vs Yesterday, New Today, New Median, Sold Yesterday, Sold Median, Sold (30d), Comps Median
- "Sold comps as of [date]" freshness note appears above Overview table when sold data is present
- `<hr>` separator between Overview and Trend Analysis
- Product names in Overview table are clickable — scrolls to Trend Analysis and selects that query
- Overview table header sort arrows use nowrap to prevent arrow landing on its own line
- Trend charts (supply + "Active vs. Sold Prices", 90 days); query selector drives all below sections
- **Price chart** is a mixed Chart.js chart with 4 datasets:
  - Green filled line: active listing median (BIN snapshots)
  - Purple scatter dots: individual sold listings (from `sold_trends`)
  - Dashed purple line: daily sold median (connects dots)
  - Light purple bars on right/secondary y-axis (`y1`): daily sold unit count
  - Amber dashed line: MSRP (when set)
- Price Distribution — BIN Listings histogram ($5 fixed bins)
- Sold Comps (collapsible, default collapsed) — per-listing sold detail table: Date, Title (eBay link), Condition, Sale, Shipping, Total; from `sold_items`
- Sold Yesterday (collapsible, titles link to eBay listing)
- Active BIN Listings (collapsible, sortable by title or price)
- Active Auctions (collapsible, sortable by current bid or time remaining; default: ending soonest)
Reads `docs/market/market_data.json` at page load (~1.1MB; Chart.js 4.4.3, no backend).

**Key files:**
- `market_monitor/sheets.py` — `load_queries()`; reads CategoryID (not Category) and Type
- `market_monitor/fetch_market.py` — main daily fetcher; `_LOT_RE` lot filter
- `market_monitor/fetch_sold.py` — weekly sold comps fetcher; calls sold-comps.com `/v1/scrape`, applies `_LOT_RE` filter, upserts `market_sold_items`
- `market_monitor/generate_dashboard.py` — writes `market_data.json`; sold_comps query wrapped in try/except (graceful if table missing)
- `listener/ebay.py` — `search_all_listings()` (paginated, BIN+auction)
- `docs/market/index.html` — static dashboard HTML
- `docs/market/market_data.json` — regenerated daily by pipeline

**Sold comps integration (sold-comps.com):**
- API: `GET https://api.sold-comps.com/v1/scrape`, Bearer auth (`SOLD_COMPS_API_KEY` secret)
- Keyword uses `q["query"]` (includes eBay `-exclusion` syntax which the API passes verbatim to eBay's engine — confirmed working)
- `total_price` (sold + shipping) used for dashboard medians; `sold_price` and `shipping_price` also stored in DB for reference
- `ended_at` stored as TIMESTAMPTZ, converted to PT in Python before insert
- Budget: 16 queries × N on-demand runs/month (limit: 100/month); was weekly (4/mo); now on-demand
- Workflow: `market-sold.yml` — **manual only** via "↻ Refresh Comps" button on dashboard (weekly cron removed 2026-07-15); accepts `query_ids` input (comma-separated, empty = all); also runs `generate_dashboard.py` and commits updated JSON
- Concurrency group `market-data` on `market-sold.yml` prevents race with `market-monitor.yml` committing `market_data.json`
- Dashboard refresh flow: PAT stored in browser `localStorage` (not source); fine-grained PAT required with **Actions: write** on `Pacificcards/ebay-tools` only (classic PAT needs full `repo` scope — too broad for a public page)
- Dedup: `UNIQUE(query_id, item_id)` + `ON CONFLICT DO UPDATE` handles all dedup correctly; no watermark needed
- First run 2026-07-02: 1,748 sold listings upserted across 16 queries

### 5. Campaign Scheduler (`scheduler/`)
Pauses/resumes eBay Promoted Listings campaigns on a schedule. Triggered by cron-job.org → `workflow_dispatch` on `campaign-scheduler.yml`.

- Campaigns defined in `scheduler/campaigns.json` (id + name — edit here to add/remove/rename)
- Schedule (updated 2026-10-29): Pause daily 1:00am PT, Resume daily 10:00am PT (campaigns live 10am–1am, off 1am–10am). Previously Pause 5:00am / Resume 6:00pm (2026-10-14). Two cron-job.org jobs ("eBay Campaign Pause" 7685869, "eBay Campaign Resume" 7685870), timezone America/Los_Angeles so DST is handled
- Email notification sent only when a run fails (changed 2026-10-29 from every run), via Gmail secrets
- Discord summary posted after every pause/resume (2026-10-31) to `#campaign-status` via `DISCORD_SCHEDULER_WEBHOOK_URL` secret (optional; skipped if unset, never affects run success). Format: `[timestamp PT] Campaigns Paused/Resumed` + ✅/❌ line per campaign (name + ID)
- `EBAY_CAMPAIGN_ID` secret is no longer used — campaigns.json is the source of truth

#### Current campaigns (as of 2026-10-21)
| Name | ID |
|------|----|
| Sealed Product | 163206658018 |

Pokemon Packs (159727416018) and High Value (166098181018) were intentionally removed from the schedule (confirmed by user 2026-10-29) — they are no longer paused/resumed. `campaigns.json` was briefly an empty list before 2026-10-21, likely why the Oct 20–21 runs failed (logs not checked).

### 6. Listings Publisher (`listings-publisher/` + `pokemon-publisher/`)
Publishes ungraded trading card listings to eBay from a Google Sheet + local photo folder. Run locally via a unified entry point.

**Command:**
```
.venv/bin/python publish.py
```
Asks: `Card type [sports/tcg]:` then `Photo folder path:` — routes to the correct publisher.

**Flow:** reads pending rows → matches photos by EXIF timestamp order → previews → uploads photos → creates inventory item → creates offer → checks fees → publishes → writes Listing ID + Status back to sheet.

**Mobile edit limitation** — Inventory API creates "inventory managed" listings. These cannot be edited via the eBay mobile app or Seller Hub. Trading API migration was evaluated and deferred. Current workaround: use the REPRICE feature to push price/quantity changes from the sheet.

**REPRICE feature (live):** Set Status = `REPRICE` on any published row (with a Listing ID) to push a price/quantity update on the next run. Leave the photo folder blank to do a reprice-only run. On success, Status resets to `published` and the resolved SKU is written back to the SKU column (speeds up future reprice runs). Rows with blank SKU (legacy) trigger a full inventory_item scan + per-SKU offer lookup on first reprice; subsequent runs use the cached SKU (fast, 1 offer lookup).

#### Sports Cards (`listings-publisher/`)
- Sheet: `LISTINGS_SHEET_ID` — "Listings" tab, 25 columns:
  `Title | SKU | Sport | Player/Athlete | Manufacturer | Set | Year | Team | Card Number | Features | Parallel/Variety | Condition | Price | Quantity | Description | Shipping Policy ID | Return Policy ID | Payment Policy ID | Weight (oz) | Length (in) | Width (in) | Height (in) | Best Offer | Listing ID (24) | Status (25)`
- Category 261328; pending = has Player/Athlete, no Listing ID
- Condition descriptor IDs: NM=400010, Excellent=400011, VG=400012, Poor=400013
- League aspect auto-populated: Baseball→MLB, Football→NFL, Basketball→NBA
- Parallel/Variety aspect from sheet column

#### Pokemon/TCG (`pokemon-publisher/`)
- Sheet: `POKEMON_SHEET_ID` — "pokemon_draft" tab, 23 columns:
  `Game | Language | Title | Price | Character | Card Number | Rarity | Finish | Set | Condition | SKU | Quantity | Description | Shipping Policy ID | Return Policy ID | Payment Policy ID | Weight (oz) | Length (in) | Width (in) | Height (in) | Best Offer | Listing ID (22) | Status (23)`
- Category 183454; pending = has Character, no Listing ID
- TCG condition terminology: NM=400010, Lightly Played=400015, Moderately Played=400016, Heavily Played=400017
- Aspects: Game, Language, Character Family, Card Number, Rarity, Finish, Set, Graded=No

#### Shared facts (both publishers)
- `condition` field: always `USED_VERY_GOOD` (eBay enum = ID 4000 = "Ungraded"); conditionDescriptor `40001` REQUIRED
- `condition_map` parameter on `create_and_publish()` allows per-publisher terminology
- Merchant location `PCC-MAIN` (Santa Monica, CA) — ENABLED; `EBAY_MERCHANT_LOCATION_KEY` in `.env`
- Photos matched by EXIF timestamp (shoot order = row order); N photos per listing asked at runtime
- Title ≤ 80 chars; auto-generated if blank; no subtitle ever
- Fulfillment policy per-row; return/payment fall back to `.env` defaults
- Fee check: `ListingFee` + `InsertionFee` silently ignored (store subscription covers them); other fees prompt for confirmation
- `write_result(sheet_id, creds_path, row_idx, listing_id, status, sku="")` uses `batch_update` (1 API call); writes SKU column when `sku` is provided (`COL_SKU=2` sports, `COL_SKU=11` Pokemon)
- Error rows: clear Status to retry; put any value in Listing ID to permanently skip
- Custom SKU: fill SKU column to override auto-generated `PCC-{row}-{slug}`
- All 129 sports + 74 Pokemon published rows had blank SKU at time of REPRICE feature launch — first reprice of any legacy row uses `build_listing_offer_map()` (scans all inventory items + offer lookups), then caches SKU in sheet

**Key files:**
- `publish.py` — unified entry point (routes sports/tcg, asks photo path; photo folder optional for reprice-only runs)
- `listings-publisher/ebay_api.py` — shared API layer; `create_and_publish()`, `get_offer_for_sku()`, `build_listing_offer_map()`, `bulk_update_price_quantity()`
- `listings-publisher/images.py` — shared EXIF sort + eBay Media API upload
- `listing-publishers-summary.txt` — full technical summary for external review

**`EBAY_REFRESH_TOKEN_WRITE`** scope: `sell.inventory` only — does NOT cover `sell.account`.

### 7. Takehome Calculator (`docs/takehome-calculator/`)
Static, client-side-only page (no backend, no data pipeline) — live at `pacificcards.github.io/ebay-tools/takehome-calculator/`. Finds the eBay listing price that nets the same takehome as a known Dealernet asking price (or vice versa), across each platform's fee scenarios. All math lives inline in `index.html`'s `<script>` block — no `.py` source, no build step.

**Freeform scenario columns, not a fixed 2-platform grid.** Each column is an independent "slip" cloned from one of 4 presets (Dealernet PayPal, Dealernet EFT, eBay Presale, eBay Same Day — default order, left to right) via the **+ Add scenario** button in the page header. Every column is fully self-contained (its own price, qty, and all fee/tax/shipping variables) and can be renamed or removed (**×**) independently; presets themselves are a fixed static list (`PRESETS` const) used only as clone templates, never mutated. A column's underlying fee formula ("family": `ebay` or `dealernet`) is fixed at clone time and drives both its field set and its anchor behavior.

**Anchor model:** typing a price in any column (or clicking any column's **Takehome** value, which re-anchors on that column's current price without changing anything else about it) makes it the anchor. Columns in the **same family** as the anchor mirror its exact unit price (shows how takehome differs by scenario at one price). Columns in the **other family** solve via bisection for the unit price that yields the *same takehome* as the anchor — this is the tool's actual purpose: starting from a known Dealernet price and backing into the equivalent eBay price (Dealernet PayPal defaults as the anchor on load).

**Fields, per column, in this order:** Unit Price + Qty (qty scales into the fee/tax math as `unitPrice × qty` before hitting the per-family formula) → Takehome (clickable, promoted directly under price) → fee breakdown (see below) → **basic** variables, always visible, in the same order across both families so they land on the same row: Tax %, Shipping Paid, Shipping Cost, then the family's scenario-differentiator (FVF Credit % for eBay / Fee Rate % for Dealernet), then List Discount % (eBay only — has no Dealernet counterpart, so it's trailing rather than leading to avoid pushing every shared field down a row) → **Advanced Fee Settings** (collapsed `<details>`, eBay only): FVF Rate %, Tier Threshold $, Low Tier Rate %, Flat Fee $, plus the itemized FVF derivation (see below). A **↻ sync** button next to Qty/Tax/Shipping Paid/Shipping Cost/List Discount copies that column's value for just that one field to every other live column (skips fields that don't exist on the target, e.g. syncing List Discount is a no-op on Dealernet columns); FVF Credit and Fee Rate are deliberately never syncable — they're what makes a scenario a scenario. Field notes (e.g. Dealernet's "tax cancels out of takehome") are hover/focus tooltips on a small "ⓘ", not inline text, so they don't add variable row height on one family but not the other.

**Fee breakdown**, directly under Takehome: `[Qty× line if qty≠1]` → `[List discount if >0]` → `[Shipping paid by buyer if >0]` → Gross Receipt → **Total eBay Fee** (single summary line; the itemized High tier/Low tier/Flat fee/FVF credit derivation that sums to it lives inside Advanced Fee Settings, recapped with its own Total eBay Fee line there) or Dealernet's single `Fee = (price+shipPaid)×rate` line → Tax → Shipping cost. Breakdown line count varies by family/scenario (conditional lines), so **all breakdown blocks are forced to the same height** (`syncBreakdownHeights()`, re-measures and re-applies after every recompute, plus on window resize) — otherwise the variable rows below would start at different vertical positions per column even with matching field order.

**eBay math:** `EffPrice = UnitPrice×Qty × (1 − Discount%)`; `Tax = (EffPrice + ShippingPaid) × Tax%`; FVF is tiered on eBay's real published rate — `(min(EffPrice, $2,500) + Tax + ShippingPaid) × 12.35%` plus `max(0, EffPrice − $2,500) × 2.35%` plus a flat $0.40 — **then a `FVF Credit %` is applied to that gross fee** (0% for Presale, 10% for Same Day by default): `fvfNet = fvfGross × (1 − Credit%)`. This was a real correction mid-session — Same Day and Presale are **not** two separately-quoted flat rates; they share one rate schedule, and Same Day's only difference is the credit. `Takehome = GrossReceipt − Tax − fvfNet − ShippingCost` (Tax inflates the FVF base but is subtracted back out before Takehome, since it's remitted, not kept).

**Dealernet math:** no discount/tiering — `Fee = (UnitPrice×Qty + ShippingPaid) × FeeRate%` (2.99% PayPal / 0% EFT default); `Takehome = GrossReceipt − Tax − Fee − ShippingCost`. Tax defaults to 0% and, like eBay, cancels out of Takehome algebraically — shown on the Gross Receipt line for symmetry with eBay, doesn't move the final number.

**Verification approach** (no real browser available in this environment): a standalone Node script re-derives hand-calculated expected values directly from the extracted math functions (tiered FVF, boundary continuity, credit math, qty scaling) every time the formulas change, plus a jsdom-driven test suite that runs the actual shipped `<script>` in a real DOM and drives it through the interactions being changed (typing, clicking sync/takehome buttons, add/remove column). jsdom has no real layout engine, so anything purely visual (the breakdown height-sync, the Qty/Unit-Price box height fix) was verified structurally (right elements/classes present, mechanism runs without throwing) rather than pixel-checked — see Open TODOs.

### 8. Package Tracker (`package-tracker/`)
**Objective: every package is accounted for until it's safely in hand** — the package (not the order) is the atomic unit. Reads the user's Gmail order/shipping emails and keeps a Google Tasks list ("Orders (Claude)") in sync, one task per package. **Renamed 2026-10-02 from "Order Task Tracker"** (folder `order-task-tracker/`, workflow `order-task-tracker.yml`, tables `order_tracker_*`, summary subject); intentionally NOT renamed: the Tasks list "Orders (Claude)", the Google OAuth app "Order Task Tracker" and its pages at `docs/order-tracker/` (URLs are registered on the consent screen). **Self-contained** by user request: own `schema.sql`, own `tests/`, no `shared.*` imports; the only file outside the folder is `.github/workflows/package-tracker.yml`. Triggered twice daily, 8:00am and 12:00pm PT, by cron-job.org → `workflow_dispatch` on `package-tracker.yml` (input `dry_run`). **Email notification only on a problem (2026-10-28)** — a clean run sends no email; subject is `[WARNING]` (ran fine but a `WARNING:`/"Emails Claude could not read" line showed up) or `[FAILURE]` (the script crashed). The old "email every run" behavior is gone.

- **Allow list only** (`config.ALLOWED_SENDERS`): eBay, Pokemon Center, Target, Costco, Fanatics, Fanatics Collect, Topps (topps.com, runfair.com, Shopify when sender name is "Topps"), TAG, PSA, Best Buy, Walmart, Macy's, Amazon, WhatNot. Carrier mail (UPS/FedEx/USPS/DHL) can only update an existing order's task via tracking number, never create one. Add retailers by adding rows.
- **Amazon (added 2026-11-30): only orders to the UPS mailbox** (3019 Ocean Park, Santa Monica). `config.DESTINATION_FILTERS` drops an Amazon email in code, before Claude, unless its body says `SANTA MONICA, CA` (Amazon emails show only `<name> - CITY, ST [- On behalf of Pacific Cards Co]`, never the street; personal AND business orders go home to Los Angeles, so the filter is by destination, not account). Amazon emails have no tracking number: `extract.amazon_shipments` turns each "Track package" link's `shipmentId` into a package key `AMZ-<id>` (one task per shipment); status/dates come from Amazon's own emails by order number. Amazon emails without a destination line (refunds, cancellations) are dropped too.
- **Two-stage reading:** headers only (sender + subject) first → seller-mail / noise filters → only then the body is downloaded and sent to Claude. The inbox also receives the user's SELLER mail (eBay sales, `pacificcardsco` messages, labels) — must never become tasks.
- **Claude = user's Pro subscription**, not API credits: headless `claude -p` (`claude_cli.py`, stripped env, empty temp cwd) with `CLAUDE_CODE_OAUTH_TOKEN` (1-year token from `claude setup-token`, created 2026-09-27). Never pass `ANTHROPIC_API_KEY` to this workflow — it would take precedence and bill credits. Haiku extracts (batches of 15, 4 calls in parallel; `--no-session-persistence` so no email text is saved under ~/.claude).
- **Delivery ETAs come from carrier APIs, not Claude** (`carrier_lookup.py`). Every open shipment on a supported carrier is re-checked each run; the carrier's ETA beats the email's, and a carrier-reported delivery marks the task delivered. **FedEx** live via Track API (`fedex_track.py`, production keys `FEDEX_API_KEY`/`FEDEX_SECRET_KEY` — sandbox keys fail with 403 "Sandbox credentials not allowed"; probe one number with `python package-tracker/fedex_track.py --probe <tracking>`). **UPS** developer account pending review (2026-09-29), not wired yet. **USPS** can't be looked up: since 2026-04-01 USPS only serves tracking for Mailer IDs you own, and third-party aggregators (17TRACK etc.) have no free USPS access either — USPS tasks rely on the email's date. The old Sonnet + WebSearch lookup was removed 2026-09-29: search engines don't index per-package tracking, so it never returned a date.
- **Delivery status precedence (2026-11-30):** live carrier lookup > carrier email (only when at least as recent as the latest retailer email; a carrier "delivered" is final) > latest retailer email, with or without a tracking number > the task's existing date. Each source is folded separately per package (`orders._State`) and resolved by `orders._resolve`. A retailer email with an order number but no tracking applies to the order's open packages; with 2+ packages only to those no carrier email has reported on. A retailer-only "delivered" is still checked with FedEx, and FedEx still in transit undoes it.
- **User edits are protected (2026-11-30):** `package_tracker_tasks.written` (JSONB, added by `cache.migrate_columns()`) records what the tool last wrote. Title the user changed → never changed again. Notes merged line by line (`tasks_sync.merge_notes`): tool lines updated, user lines kept in place, a tool line the user edited/deleted left alone until the tool's text for that line changes (e.g. status → "Delivered"). Due date the user changed → stands until new carrier info (a carrier email, or a changed lookup ETA, since the edit) or delivery. Tasks with no record are tool-owned once, then recorded; every unrecorded open task gets an order-number search so it is rebuilt once.
- **Task model:** one task per order from the confirmation; first shipment updates it; each extra package gets its own task "(k of n)". Format — title `[2x Item, Item] - [Retailer]`; notes: confirmation = `[order #] - [Retailer]` / order date, shipped = `[carrier] - [tracking #]` / link / `[order #] - [Retailer]` (carrier: `Fd`, `UPS`, `USPS`, `DHL`, `Amazon`, else the name as written; inferred from the tracking-number format when the email names none); due date = delivery date (blank if unknown). Status line on top: `Delivered Sep 26`, `Cancelled - refunded $X`, `No ETA - check tracking`. Never auto-completes; completed or deleted tasks are never touched or recreated.
- **Supabase:** `package_tracker_emails` (every email examined, Claude's raw extraction, `extract_version` — bump `EXTRACT_VERSION` to force re-reads) and `package_tracker_tasks` (task_id ↔ merchant/order/tracking; descriptions carry no labels). Renamed from `order_tracker_*` by `cache.migrate_names()` on the first connection (one transaction, tables + indexes + constraints, no-op afterwards; stops with an error if both old and new names exist). Reverting to pre-rename code requires renaming them back first. The Topps→sheet feature's `package_tracker_sheet_orders` table (and its own rename entry in `migrate_names()`) was removed from the code 2026-10-28 (see below) but the live table itself was NOT dropped from Supabase — it's just unused now.
- **Start date:** `config.TRACKING_START` (2026-09-25) — earlier emails ignored. `--since YYYY-MM-DD` overrides for testing only.
- **Google OAuth:** app "Order Task Tracker" (External, In production, unverified — homepage/privacy pages at `docs/order-tracker/`); scopes `gmail.readonly` + `tasks`; re-mint with `package-tracker/oauth_setup.py` (writes to `.env`).
- Gmail has a per-minute read quota — `gmail_search._get` backs off on 403 "Quota exceeded".
- Workflow installs only `package-tracker/requirements.txt` and a **pinned** Claude Code version (bump deliberately). Seller-mail filters apply only to `SELLER_PLATFORMS` (eBay, Fanatics Collect, WhatNot). Tracking links from emails are kept only for allow-listed/carrier https domains.
- Run locally: `.venv/bin/python package-tracker/main.py --dry-run`; tests: `.venv/bin/python -m pytest package-tracker/tests -q`
- Summary email subject "[WARNING|FAILURE] Package Tracker — …", sent only on a problem (see above); searches exclude both it and the pre-rename "Order Task Tracker" subject.

**Design decisions (locked — don't re-litigate; ported from the 2026-09-27 build notes):**
- **Retailer allow list** instead of broad search nets. Specifics: Pokemon Center (`em.pokemon.com`, `pokemoncenter.narvar.com`), Costco (`orders.`/`logistics.costco.com`, not Citi Visa mail), Topps (`topps.com`, `runfair.com`, Shopify only when sender name is "Topps"), plus TAG, PSA, Best Buy, Walmart, Macy's. User adds retailers over time. Carrier mail (UPS/FedEx/USPS/DHL) is kept ("no cuts") but can only UPDATE a task via tracking number, never create one. Pirate Ship excluded (user's own outgoing-label account).
- **Task lifecycle:** no delivery date → no due date; a shipping email with no confirmation on record still creates a task; delivered → status line only, **never auto-complete**; a completed OR deleted task = dismissed, never touched or recreated; already-delivered/cancelled orders with no task are skipped.
- **Task format (concise, no labels):** title `[2x Item, Item] - [Retailer]`; notes = confirmation: `[order #] - [Retailer]` / order date; shipped: `[carrier] - [tracking #]` / tracking link / `[order #] - [Retailer]` (FedEx abbreviated `Fd`, user's choice 2026-11-30); due date = delivery date. Status line on top: `Delivered Sep 26` · `Cancelled - refunded $X` · `No ETA - check tracking`. Qty shown only when >1.
- **Task↔order links live in Supabase** (`package_tracker_tasks`), not in the task description, so the user can edit descriptions freely.
- Claude runs on the user's Pro subscription by explicit choice; never pass an Anthropic API key to the workflow (it takes precedence and bills API credits).
- User chose **not** to change the daily stale-order Gmail search (runs daily for open tasks quiet 14+ days).

**Security posture:** Claude subprocess gets a stripped env (no Google/Supabase/API credentials), empty temp cwd, `--no-session-persistence` + `--strict-mcp-config`, no tools for extraction. Tracking links from emails are kept only for https allow-listed/carrier domains. Claude Code is pinned in the workflow — bump deliberately. Order numbers are sanitized before Gmail queries. Random `GITHUB_OUTPUT` delimiter. Email bodies are never stored.

**Tried and dropped (don't re-suggest):**
- Flask/FastAPI `/run` web service (from the original spec) → GitHub Actions + cron-job.org like other subprojects.
- API credits for Claude → Pro subscription (user choice).
- Per-item pre-tracking tasks and machine-readable `OrderRef:`/`TrackingRef:` lines in descriptions → one task per order, links in Supabase.
- `is_preorder` flag → unnecessary once "no date = no due date" applied to all orders.
- Broad Gmail search nets (Purchases category + known senders + subject words) and a "known sender auto-passes" rule → let seller mail, offers, saved searches, bids through; replaced by the allow list.
- Downloading full bodies before filtering → headers-first screening (user: reading every email body was "incredibly inefficient").
- Scanning the full 14-day backlog on first run → stopped; fresh start date instead.
- Direct carrier-website fetches for ETAs → pages are JS-rendered/bot-blocked (since superseded by carrier APIs in `carrier_lookup.py`).

**Gotchas:**
- Some senders (Macy's) send a stub text/plain part next to the real HTML → body uses whichever part has more content.
- Seller-mail patterns only apply to `SELLER_PLATFORMS` (eBay, Fanatics Collect) — a generic "ship by" rule once dropped real Target purchases.
- Claude sometimes returned the order number as a tracking number (Costco) → guarded in the prompt and in `orders._apply_shipments`.
- **Hidden preview padding + click-tracking URLs can push the order items past the 6,000-char body cap** (Fanatics, found 2026-11-02): `gmail_search._clean` strips invisible/zero-width characters and `_keep_track_link` keeps a link's URL only if it is short (≤300 chars) and on a trusted retailer/carrier domain. An order whose confirmation was read before this fix has `items=0` cached at the same `extract_version`, so it is NOT re-read automatically — bump `EXTRACT_VERSION` (re-reads every cached email in the search window) or delete that email's row. (Bumped 2→3 on 2026-11-19 for exactly this; that bump missed orders whose emails were all older than the window, so since 2026-11-30 `main._run` also re-reads every outdated email of each order it rebuilds.)
- **Costco puts raw HTML in the text/plain part** (found 2026-11-30): it was longer than the cleaned HTML part, so it won and Claude got 6,000 chars of CSS. `_body_text` now cleans a plain part that looks like HTML as HTML.
- **Walmart cuts item names off in the email text** ("Pokemon TCG: 30th Cele...") and has the full name only in the product image's alt text; `_strip_html` keeps alt text of 3+ words.
- **Claude mixes up emails within a batch** (found in the 2026-11-30 dry run): a Macy's delay email (order 4815228909) came back with a Fanatics order number and items from another email in the same 15-email call, and 3 emails were left out of a batch's answer. `extract.check_against_email` requires every order/tracking number Claude returns to appear in that email's own subject/body; a failing or missing email is re-read alone in the same run, and if it still fails the unverifiable fields are dropped. `EXTRACT_VERSION` 4→5 because the dry run had cached the mixed-up result.
- **WhatNot purchase emails name no item** (added 2026-12-03): where the item goes they show the user's own account ("PacificCardsCo"), which counts as a generic name, so WhatNot tasks are titled `Order #<n> - WhatNot`. The user's own show summaries ("Summary of your Whatnot show") are seller mail.
- **Generic item names** ("Item", "6 Items") are ignored (`extract.is_generic_item_name`) so a later email can supply the real name; items still come from the first email that lists a real one.
- Headless Claude has ~1 min fixed overhead per call; daily runs (a few emails) take ~1 min, backlog catch-ups longer.
- The Google OAuth app must stay "In production" or refresh tokens expire every 7 days; re-mint with `package-tracker/oauth_setup.py` (writes to `.env`; never prints secrets).

### 9. Sealed Price Data (`sealed-price-data/`)
Scraped DealernetX sealed-box price history in its **own, separate Supabase project** (not the main ebay-tools DB), with HTML charts of price indexed to MSRP for the first 45 days after release. Started 2026-10-16. Full context, decisions and the pending Supabase MCP setup are in `sealed-price-data/CLAUDE.md` and `sealed-price-data/next.md` — read those first when working there.

### 10. Public Listings Sheet (`public_listings/`)
View-only Google Sheet ("anyone with the link → Viewer") listing selected active eBay listings for sharing with others. Added 2026-11-12. Runs as a non-blocking step (`continue-on-error`) in `analytics-ingest.yml` right after `sync_listings`, so twice daily; reads `listing_metadata` only, no eBay calls. **The step only runs on `main`** (`if: github.ref == 'refs/heads/main'`) so a branch push never changes what viewers see.
- **Public data only (hard rule):** the SQL selects only `listing_id, title, current_price, category_id, sport_or_game, grader, grade` (all shown on the public eBay listing page). Never add private fields (SKU, quantity_sold, traffic, fees), not even in hidden columns or extra tabs: viewers can download or "Make a copy".
- Columns (2026-11-12): `Title | Price | Category | Sport / Game | Grader | Grade | Link`. Row 1 = "Last updated" stamp, row 2 = header. Sorted by price, highest first (ties: newest listing first, by `start_time`, which is no longer shown — the Listed column was removed at the user's request).
- **Sport / Game** = eBay item specific `Sport`, else `Game` (TCG), folded to plain ASCII for display (`_plain()`: "Pokémon TCG" → "Pokemon TCG", at the user's request). Set by the publishers' sheet columns (`listings-publisher` Sport, `pokemon-publisher` Game) or by hand in Seller Hub; never guessed from title/category.
- **Grader / Grade** (changed 2026-11-12 at the user's request): ConditionID 2750 (graded) → grader + grade **only** from eBay's condition descriptors 27501/27502, mapped via `GRADER_IDS`/`GRADE_IDS` in `listing_details.py` (e.g. `PSA`, `10`). **Item specifics `Professional Grader`/`Grade` are deliberately ignored** — sellers fill them with long free text (listing 287586618507 showed "Professional Sports Authenticator (PSA)" while every other listing showed `PSA`). Unknown descriptor IDs stay blank and are reported as a `::warning` with the raw IDs in the sync_listings log (add them to the maps). Any other condition → Grade `Raw`, Grader blank. Each detail fetch also logs a graded summary (`grader/grade -> count`). Before this change the ID maps had not been checked against live listings.
- Detail columns are fetched **once per listing** (`details_synced_at`); later edits to Sport/condition on eBay are not picked up (a relist gets a new item ID and is fetched fresh). To refetch everything, bump `DETAILS_VERSION` in `listing_details.py` (every listing whose stored `details_version` differs is re-read once, ~10 min for ~750); for one listing, set its `details_synced_at = NULL`. Columns are created by `ensure_detail_columns()` (`ADD COLUMN IF NOT EXISTS`), called by both `sync_listings` and the sheet script.
- Rows: `status='active'` (hidden-from-search excluded), remaining qty > 0, `category_id` on the **allowlist** in `public_listings/categories.json` (`label` = what viewers see). Each run logs every active category with its count and an INCLUDED marker, so new categories are visible in the Actions log.
- Text cells starting with `= + - @` get a leading `'` (written USER_ENTERED). Writes in place then clears leftover rows; 0 matching rows → sheet left untouched with a warning.
- Separate spreadsheet (sharing is per file), created by the user and shared Editor with the service account; secret `PUBLIC_LISTINGS_SHEET_ID` (step skips the write if unset). Writes to the first tab.
- Local: `.venv/bin/python -m public_listings.sync_public_sheet --dry-run` / `--list-categories`; tests `tests/test_public_listings.py`.

### 11. You Pick listings (`you-pick/`) — reusable workflow
One multi-variation eBay listing per set where the buyer picks single cards from a menu ("You Pick" variation). Run locally by Claude through the Trading API; no GitHub Action. Started 2026-12-15. **The user wants this reused for future You Pick listings**: copy the per-set folder (`sc25/`) to a new one and repeat the steps.

**Backup:** `you-pick/` is its own **private** git repo, `Pacificcards/you-pick` (since 2027-01-01), because this repo is **public**. Commit and push from inside `you-pick/` after any change there; never add that folder to `ebay-tools`. It must stay at `ebay-tools/you-pick/` (the scripts use this repo's `.env`, `listings-publisher/` and `listener/`).

**Current status (2027-01-01):** six live listings, one Google Sheet (ID `1UDvxcyF8A4zcK3eGElZDVqmOQfxgUvP9q8RVUKWXU-4`), one tab per set:

| Set (folder) | Listing | Sheet tab | Copies / sold |
|---|---|---|---|
| 2025-26 Stadium Club NBA (`sc25/`) | 287800603801 | `25-26 Stadium CLub` | 440 / 44 (2027-01-01; sheet, live stock and eBay sales records agreed on all 200 cards) |
| Pikachu 30th Celebration (`pikachu30/`) | 287812090390 | `30th Pikachu` | 37 / 0 |
| 2026 Chrome Update Baseball (`tcu26/`) | 287812120673 | `2026 Chrome Update` | 0 / 0 (user still to count) |
| 2026 Chrome Football #1-200 (`tcfb26/`) | 287812144207 | `2026 Chrome Football` | 226 / 3 (2026-12-29) |
| 2026 Chrome Football #201-400 (`tcfb26/`) | 287812149858 | `2026 Chrome Football` | 164 / 6 (2026-12-29) |
| 2026 Topps Mars Attacks Christmas (`mars26/`) | 287829172222 | `2026 Mars Attacks Christmas` | 83 / 0 (2027-01-01, fully counted). Set up by `mars26/setup_listing.py` (one-time; use `push_adds.py` for stock); user assigns Buy 2 Get 1 Free in Seller Hub; store category Other (no non-sport shelf). 200 rows: 100 cards regular + Red (user's choice, 2027-01-01); Card # is `1` / `1 Red`; menu names `31 - Yetis` / `17 Red - Cabin Ablaze` (no #, user's choice); $1.59 regular / $1.99 Red (user, 2027-01-01; competitors 960236924428 and 137933997493 are $0.99-1.00 / $1.25 + $0.78 shipping); 4 graphics in number order; Red Characters A/B exist (seen in competitor listing 137933997493) |

Football is fully counted and priced; new cards are added in batches through the Add column (65 copies + 1 Burrow + 1 Mahomes on 2026-12-29). All individual football base/rookie listings were ended and moved into You Pick, except Fernando Mendoza #351 (287739949362, $9.95). No individual Stadium Club NBA base listings remain.

**Workflow (in order):**
1. User creates the listing as a draft in Seller Hub with one variation named **"You Pick"** (any value), publishes it, and gives the item number. Shipping/weight are the user's job (Stadium Club uses ESE free shipping).
2. Checklist → `checklist.txt` → `build_sheet_data.py` builds `checklist.csv` (Card #, Player, Team, RC / Legend, Variation name `"<#> <Player> <Team nickname>"`, Qty, Price, Competitor price) using a competitor's You Pick listing (Browse API, read-only) for "match competitor" prices. Uploaded as the Google Sheet.
3. `make_graphics.py`: 1600×1600 checklist images, **teams A–Z by city, 5 per image** (user: nobody knows divisions), Pacific Cards Co-Op logo from `you-pick/brand/`, players A–Z by first name, Legends placed with their team and tagged LEGEND. Uploaded via `listings-publisher/images.py upload()` (Media API); URLs in `graphics_urls.json`. Photo order: user's own photo first, then the graphics.
4. `description.html`: modelled on examples the user liked; the boxed "How to Order and Get Your Discount" steps (add to cart, don't Buy It Now, check out once) were the part they valued most.
5. Discount: the user sets "Buy 3 Get 2 Free - You Picks" (both football, Stadium Club, baseball) or "Buy 2 Get 1 Free - You Picks" (Pikachu, Mars Attacks) in Seller Hub. Checked 2027-01-01: each listing is in only its own discount. The original method was a volume discount on one listing (Marketing API `item_promotion`, VOLUME_DISCOUNT, `INVENTORY_BY_VALUE` with the one listing id): 2 = 10%, 3 = 15%, 4+ = 20%. Every variation counts as the same item. Exclude the listing from store-wide order discounts **in Seller Hub** (the API can't edit a running promotion).
6. All checklist cards go into the menu, quantity 0 for ones not in hand (OutOfStockControl keeps them visible as out of stock).
7. Ongoing counts: user types new copies in the sheet's **Add** column (G) → Claude reads it with the Sheets connector and runs `push_adds.py` (dry run, then `--apply`) → writes the printed `AVAILABLE` values to **Qty** (F) and clears Add. Price changes: `reprice.py --pct -10 --floor 0.99` → write `PRICES` to **Price** (H).

**Scripts** (`.venv/bin/python you-pick/...`, all dry-run unless `--apply`, all re-read the listing and report mismatches):
- `push_adds.py --item N --checklist X --adds '{"31":2}'` — new available = current available + add (negative allowed, never below 0); restores any checklist card missing from the menu at the checklist price; keeps live prices; stops if the menu has cards not on the checklist.
- `reprice.py --item N --checklist X --pct P [--floor 0.99]` — keeps quantities, rewrites the checklist's Price column.
- `count_video/count_video.py VIDEO --checklist X` — counts cards from a video of card backs (macOS AVFoundation + Vision OCR via `read_frames.swift`, compiled automatically; identifies by player name, the number only confirms). **Tested on a synthetic video only, never a real clip.** Writes `runs/<video>/counts.csv` + review frames.

**Decisions (don't re-litigate):**
- Do **not** change the Stadium Club listing description (user said no, even to fix the stale line "A card marked out of stock has sold out").
- Counting: the user types counts in the sheet; photo-grid and typed-list counting ideas were rejected (typing card numbers in chat tried again 2026-12-29 and dropped: "not very efficient"; the Add column is the way, trigger phrase "push the adds"); video of card backs is the AI option.
- The $5-off coded coupon (PACFANHOBBY26) may stay on the listing. The "30% off $2 cards" order discount is no longer running (checked 2027-01-01).
- eBay's minimum price is $0.99; the user's floor for football and baseball is **$1.25**. Football rookies (#301-400) have a **$1.95** floor (2026-12-28).
- Pricing: football started at seller brtsportscards' prices, then 17 cards were set by hand (2026-12-22/23; the checklists and sheet hold them), so do not re-match BRT over them. Baseball = atlas_vault_co minus 15%, **already applied, do not run it again**.
- **Stadium Club prices (2027-01-01), all already applied, do not rerun:** most cards $0.99; 13 raised 2026-12-30 off seller naypriz_collectibles (407387121265); the 10 cards with 3+ copies priced above $0.99 cut 10%; then set by the user: Brunson #109 $1.89, and #17 63 65 107 117 118 182 186 $1.75. We are at or below naypriz on all 200.
- Pricing comps: don't price off one seller. The user caught Brunson at $3.14-3.49 (set from naypriz's $3.99) when 53 single listings had a middle price of $2.03 delivered. Check live single listings of the plain base card too. For Stadium Club, the user treats naypriz as the comparison that matters.
- Mars Attacks: the checklist is 100 cards, and the 200 variants are regular + Red (not 200 different cards).
- Pikachu (2027-01-01, replaces the s.c-comics match): #4, 5, 9, 10, 12, 26 = **$2.49**, #18 = $4.99, all others **$1.99**; set against hpstore777 (820257679765, $0.78 shipping) and shinyrectangles (920046536404, free shipping); title is now `Pikachu 1-30 Pick Your Card 30th Celebration Pokemon TCG Holo Buy 2 Get 1 Free` (user's choice, an exception to the "You Pick / Set Complete" format).
- Individually set football prices: Klubnik #376 $2.49 (2026-12-28), Josh Allen #29 $12.50 (2026-12-29; sold at $9.95 before). Burrow #57 $6.35 and Mahomes #144 $2.49 restocked with no price change (user).
- All You Pick listings stay out of the "$5 and under" store category (49375940018).
- Title format `You Pick / Set Complete <set> <card range> <deal>`; menu names `#301 Carson Beck - Arizona Cardinals RC`; photo headers use team abbreviations plus page, e.g. `AZ – BOS (1/6)`.
- When a card is in You Pick, its individual base listing is ended (Mendoza is the only exception). Parallels, inserts and autos have no You Pick spot and are still open as individual listings (59 football, 22 Stadium Club NBA). **Unconfirmed:** the user said Mendoza is "the only individual listing i want open"; Claude took that to mean base cards only and asked, no answer yet.
- Competitor prices are shown in chat; don't add competitor columns to the sheet.
- **Never touch listing 287171146041** (Pokemon 15 Card Lot). The user also wants 287174899171 (15 Card Football Lot) kept.

**Gotchas:**
- A variation's `<Quantity>` **read** from GetItem includes copies already sold, but the `<Quantity>` **sent** in ReviseFixedPriceItem is the AVAILABLE count: send `available` only. (Proven 2026-12-23: sending sold + available put 5 sold football copies back on sale; fixed the same day, scripts corrected.) Every ReviseFixedPriceItem sends the full VariationSpecificsSet plus every variation, XML-escaped (accents and apostrophes in names). Parse responses from `r.content` bytes.
- **eBay refuses any price below $0.99 and rejects the whole revise** (nothing changes).
- Item specific `Parallel/Variety` accepts one value only; Mars Attacks uses `Features: Base Set, Parallel/Variety` instead.
- Before pushing adds, compare the sheet's Qty with live available, and sold counts with `GetItemTransactions` (30-day window), when the user asks that sales be accounted for.
- **GetMyeBaySelling's active list is stale** and still returns listings that ended (927 seen vs 681 real on 2026-12-23). Confirm with GetItem `<ListingStatus>` before saying a listing is active.
- When moving a single into You Pick: end it, confirm it ended with 0 sold, then add the copy.
- The sheet's **Qty** does not subtract sales; Claude sets it from the live listing. The user sometimes types counts straight into Qty or enters totals in Add: compare with live stock before pushing.
- `reprice.py` assumes the menu is called "You Pick" and does not resend per-card pictures: do not use it on Pikachu (menu "Pika Rare"). `tcfb26/build_menu.py` and `tcu26/build_menu.py` set every quantity to 0: never rerun them on a stocked listing.
- `update_details.py` for a set changes title/photos/description/specifics; delete `graphics_urls*.json` after remaking graphics.
- Zero-quantity variations disappeared once (likely a Seller Hub save); `push_adds.py` puts them back.
- `UploadSiteHostedPictures` returns 404 (retired); use the Media API helper.
- Running promotions: PUT returns error 38240; ORDER_DISCOUNT also requires a description.
- Token: `EBAY_REFRESH_TOKEN_WRITE` with scopes `api_scope` + `sell.inventory` works for Trading calls; Marketing calls use `EBAY_REFRESH_TOKEN`.
- The service account has **no access** to the You Pick sheet; Claude reads/writes it via the Google Sheets connector (writing a note with `updateCells` + `userEnteredValue` in the field mask wipes the cell value).
- `you-pick/` is **not committed to git yet** (scripts, set data, brand logo).
- One-off single-card or per-card price changes: no script yet. Use `push_adds.py`'s helpers, resend every variation with its `available` count plus the live pictures (`menu_and_pictures`), then re-read and update the checklist and the sheet's Price column.

### 12. Listing optimization (live listings, done by Claude through the Trading API)
Audits and small edits to individual live listings, started 2026-12-28. Reuses `you-pick/push_adds.py` helpers (`token`, `call`); every edit is re-read and compared field by field.

**Current status (2026-12-29):**
- **Konnor Griffin Purple Mojo /250 287823246024 ($19.95):** title, description, specifics and business rules set to the Seller Hub rules (it had been listed in eBay with autofill: signed by Virgil van Dijk, /199, Pink Mojo).
- **Lorcana Wilds Unknown pack:** old 287728244539 (0 sold, 19 views in 6 weeks) ended and relisted as **287822349318**: $10.99, new title, the user's 3-pack graphic as main photo, loose packs (not sleeved). Store category "Sealed Sports" is correct: sealed products go on the Sealed shelf only (pcc-seller-hub CLAUDE.md, store category restructure).
- **30th Celebration energy 8-pack 287789264369:** $2.99, title says "30th Celebration", new condition note.
- **Graded slabs (19 reviewed, none sold in 30 days):** false autograph/vintage claims removed from Ichiro 287805924196, Brunson 287761246191, Mew ex 287730034116, Mew VMAX 287730045241 and the Knicks ticket 287777974705. New titles on Ace Bailey 287817030856, Caleb Downs 287732373455, Eevee ex 287777911685, Mike Trout 287804042127. Ace Bailey also got full item details and store categories Basketball + Graded (the graded-card rule).

**Decided (don't re-litigate):**
- Slabs: prices stay; **Mienfoo 287777989696 stays as is** (user declined the "PSA" title fix); the other slab titles, TAG photo crops and detail cleanup were offered and the user stopped there.
- Pikachu You Pick item details (Card Number "130", "Ash Ketchum") stay as they are (user: "don't worry about those").
- Lorcana main photo has text and a frame, against eBay's picture guidance; user's choice. Fallback: same packs on plain white.

**Gotchas:**
- eBay's auto-filled item specifics and AI descriptions invent facts (autographs, signers, sleeved). Check them against the slab label or pack photo.
- `ItemSpecifics` in a revise replaces the whole set: send all of them back.
- To apply the Seller Hub rules to a listing made outside it: run its own code (`buildTitle`, `buildDescription`, `priceRuleTerms`, `returnPolicyForPrice`, `storeCategoryTerms`) with Node plus a small resolve hook that adds `.ts` (no tsx/esbuild there), then send with ReviseFixedPriceItem. Crossing $20 changes shipping, returns and package.
- Finding a card among our listings: `GetSellerList` by end time (now to +115 days = active, last 90 days = ended; older ones are not returned), with `IncludeVariations`.
- Relist through the running Seller Hub (`POST /api/live-relist`, exact copy, logged), and relist after the edits, not before.
- Best Offer listings return a harmless "immediate payment" Warning on every revise.
- Compare competitors on delivered price; Browse API `get_items_by_item_group` reads their variation prices and sold counts.

## Key Commands

```bash
# Run full data refresh (last 30 days)
./refresh.sh

# Custom date range
./refresh.sh 2026-01-01

# Sync P&L to Google Sheets (local)
.venv/bin/python pl/sync_to_sheets.py

# Sync P&L to Google Sheets (via GitHub Action — same result, runs in CI)
gh workflow run pl-ingest.yml --repo Pacificcards/ebay-tools

# Run tests
.venv/bin/python -m pytest tests/ -q
```

## Environment

- `.venv` at repo root — always use `.venv/bin/python`
- `.env` at repo root (gitignored) — contains `SUPABASE_DB_URL`, `EBAY_*`, `SHEETS_DOC_ID`, `GOOGLE_CREDS_PATH`
- `pl/credentials/` is gitignored — never commit

## GitHub Secrets (org: Pacificcards)
`EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, `EBAY_REFRESH_TOKEN`, `SUPABASE_DB_URL`, `GOOGLE_SHEETS_CREDENTIALS`, `LISTENER_SHEET_ID`, `PL_SHEETS_DOC_ID`, `MARKET_MONITOR_SHEET_ID`, `DISCORD_WEBHOOK_URL`, `DISCORD_BOT_TOKEN`, `DISCORD_WATCHLIST_CHANNEL_ID`, `SHIP_TO_ZIP`, `ANTHROPIC_API_KEY`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `SOLD_COMPS_API_KEY`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REFRESH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, `FEDEX_API_KEY`, `FEDEX_SECRET_KEY`, `VEEQO_API_KEY`, `PUBLIC_LISTINGS_SHEET_ID`, `WHATNOT_PAT` (Whatnot earnings step in analytics-ingest) (add to local `.env` too for local runs)

## Constraints
- Do NOT fetch eBay developer docs from the web — user downloads PDFs and places in `/Users/eastcoastlimited/ClaudeCode/ebay_dev_docs/`
- **Remote/cloud Claude Code sessions on this repo may have no direct network access to Supabase or anything else outside an allowlist** — confirmed 2026-10-19 in a sandboxed session: raw-TCP Postgres connections are categorically unsupported by the session's egress proxy (not a credentials/hostname issue — no connection string fixes it), and even plain HTTPS to `supabase.co`'s REST API was denied by a host-level policy 403 at the proxy. Don't burn time trying new connection strings/API keys if this happens again — check `curl $HTTPS_PROXY/__agentproxy/status` (`recentRelayFailures`) to confirm it's a policy denial, then fall back to the **GitHub Actions round-trip**: commit a temporary read-only script + `workflow_dispatch`-only workflow to `main` (must be on the default branch to register as dispatchable), trigger it, read results via `get_job_logs`, then remove both files from `main` and the working branch right after. This works because GitHub's own runners aren't behind the sandbox's restriction. `claude mcp add` (the Claude Code CLI's own MCP config) does not help here either — it configures a local `claude` binary's `.mcp.json`, unrelated to a remote-harness session's own tool list.
- **Schema change gotcha (P&L):** when adding/removing columns that shift the `group` column index, BOTH `_read_*_groups()` AND the preservation block inside `write_*_tab()` must be updated — they are separate and both read from the sheet. Add backwards-compat for the old schema so the first sync after a change doesn't corrupt group assignments.
- **eBay Trading API XML must be parsed from `response.content` (bytes), never `response.text`** (found 2026-11-12): eBay sends `Content-Type: text/xml` with no charset, so `requests` decodes the UTF-8 body as Latin-1 and "Pokémon" becomes "PokÃ©mon". `ET.fromstring(bytes)` reads the encoding from the XML prolog. Fixed in `sync_listings` (titles) and `listing_details` (GetItem). **Not yet fixed:** `fetch_ebay_purchases.py` still calls `_parse(response.text)`, so purchase descriptions with accents may be garbled.
- **gspread 6.x:** `ws.update()` takes `(values, range_name)` — values first. Always pass explicit `'A1'` as range_name to avoid ambiguity. `ws.clear()` may not clear beyond gspread's tracked column range; user-added columns in the sheet survive a clear.
- **Google Sheets API returns intermittent transient 5xx errors** (observed: `503 The service is currently unavailable`) with no fault on our end — confirmed 2026-08-26 via `listener.yml` run history, same error at the same call (`client.open_by_key`) across every failure sampled from 2026-08-21 through 2026-08-26. gspread does not retry these itself. All Google Sheets calls in `listener/sheets.py` are now wrapped in `_retry()` (exponential backoff, 4 attempts, non-5xx errors like 403 fail immediately). If this pattern shows up in `pl/sync_to_sheets.py` or elsewhere, apply the same fix there — it isn't listener-specific, just where it was first diagnosed.
- **eBay Finances API delay:** shipping label transactions can appear hours after purchase. If a label is missing, it may just not have been reported yet — trigger a manual `fetch_finances` re-run before assuming it was purchased externally.
- eBay refresh token valid ~Nov 2027. The old `get_refresh_token.py` (in the retired `ebay_campaign_scheduler` repo) is gone locally; the original is still in `Pacificcards/ebay-campaign-scheduler` on GitHub (marketing scope only). `listings-publisher/get_write_token.py` is the in-repo equivalent for the write token.
- Old scheduler repo `Pacificcards/ebay-campaign-scheduler` is retired (workflow disabled, local folder deleted 2026-10-31); GitHub repo kept as archive. Don't revive it — `scheduler/` here is the only scheduler.
- cron-job.org jobs can be listed/edited via its API using a key kept only in the local, gitignored `.env` (added 2026-10-14). New jobs are best created in the cron-job.org console (cloning an existing job keeps the GitHub auth header).
- **Supabase schema changes must be pushed atomically with code:** the daily GHA jobs run whatever is on `main`, not local state. A local-only DB migration (e.g. a column rename) will crash the live job the next time it runs until the matching code is pushed. Always commit+push schema-dependent code changes in the same sitting as the migration, staging only the affected files by name (never `git add -A`, since this repo commonly has unrelated WIP sitting uncommitted).
- **`listing_metrics_raw` / `listing_metrics_computed` CTR columns:** `ctr_ebay_search_page` (renamed from `ctr` 2026-07-29) is eBay's own `CLICK_THROUGH_RATE` metric — search-results-page views ÷ search-results-page impressions only. `ctr_calculated` is `views_total / impressions_all_sources` (as of 2026-07-31 — previously divided by the narrower `impressions_search_and_store`). They will not match; this is expected, not a bug.
- **`listing_metrics_raw` impressions columns (renamed 2026-07-31 to stop two different columns both being called "total"):** `impressions_search_and_store` (was `impressions_total`) = eBay's `LISTING_IMPRESSION_TOTAL` = search-results-page + store impressions ONLY, despite the misleading eBay metric name. `impressions_all_sources` (new) = eBay's `TOTAL_IMPRESSION_TOTAL` = every placement (search, store, promoted, off-eBay, etc.) — this is the one that matches the Seller Hub traffic page, confirmed empirically 2026-07-29 to run 4-9x higher than `impressions_search_and_store`. User decision (2026-07-31): `impressions_all_sources` is the one that matters — it's now the denominator for `ctr_calculated`, `units_per_1k_impr`, and the traffic dashboard's KPIs/table. `impressions_search_and_store` is still fetched/stored but no longer feeds any derived metric. **(Dashboard superseded 2026-11-03: it now shows search-only impressions/views — see the Traffic Dashboard section. This decision still holds for `compute_metrics`.)**
- **`impressions_all_sources` has no history before 2026-07-31** — it only started populating the day it was added; `fetch_analytics.py`'s catch-up logic only backfills genuinely *missing* dates, so existing rows in the last 30 days won't retroactively get this column filled just because it now exists. Expect `ctr_calculated`/`units_per_1k_impr`/the email's CTR & Ord-1k DoD/WoW columns to show blank for comparisons that reach back before 2026-07-31, until either the window ages past it naturally or someone force-backfills.
- **eBay Analytics API (`traffic_report`) rate limit:** hit a persistent 429 after heavy ad-hoc diagnostic pulls (paginated, uncached listing_ids-less calls) on 2026-07-29; did not clear after a 45-min cooldown, only cleared the next day — behaves like a daily quota, not a short burst throttle. When pulling ad-hoc data for a small number of listings, always use the `listing_ids:{id1|id2}` filter (single lightweight call, no pagination) rather than unfiltered `dimension=LISTING` calls that paginate through the full catalog.
- **`offset` is NOT honored by `traffic_report` for `dimension=LISTING` — do not use offset-based pagination on this endpoint, ever.** Confirmed live 2026-08-07: `offset=0` and `offset=200` return byte-identical results (same first ~200 records every time), and the point where pages start coming back empty shifts between back-to-back identical calls with no `warnings` field populated to signal it. This silently starved ~40% of active listings of any traffic data for weeks (whichever ~200 listings the API's default ordering happened to surface first got fetched every night; everyone else got nothing, invisibly). `fetch_analytics.py` was rewritten to query via the `listing_ids` filter instead, batched at eBay's documented max of 200 IDs per call (error 50028 above that), using our own known active listing_ids from `listing_metadata` — no pagination needed since we're asking for exactly the listings we want. If you ever see `dimension=LISTING` combined with `offset=` in this codebase again, it's a regression.
- **Traffic dashboard detail chart sizing on mobile — took 3 rounds to actually fix, all three lessons matter:**
  1. A CSS-only `width:100%; height:auto` on an svg with a `viewBox` depends on the browser correctly deriving height from that ratio when height is `auto` — inconsistent on mobile browsers specifically. Use `aspect-ratio: <w> / <h>` on the *wrapper* instead (`.chart-svg-wrap`) and give the svg `width:100%; height:100%` — deterministic everywhere.
  2. Never call `preventDefault()` on `touchmove` for a chart-scrub interaction. If the chart's hit-area is ever miscalculated (see #1 — it was, briefly), that `preventDefault()` blocks page scroll across the whole (oversized) hit-area, which reads to the user as the page freezing. Losing smooth drag-to-scrub on mobile is a much smaller cost than that.
  3. The detail panel is a `colspan` cell inside the *same* `<table>` as the main rows, and that table has `min-width:840px` for its 8 columns (was 760px/7 before 2026-11-03). Any percentage-width content inside the detail panel inherits that 760px+ width even on a 375px phone — this is what actually caused the oversized-chart symptom, not #1 alone. Fixed by giving `.detail-panel` `position: sticky; left: 0; width: calc(100vw - 24px)` in the mobile breakpoint, which decouples it from the table's width regardless of current horizontal scroll position. Any future content added inside the detail panel needs to respect this same constraint — don't assume the panel's container width equals the viewport without it.
  4. General lesson: a sticky/fixed-position element's coordinate math must never depend on absolute viewport coordinates from `getBoundingClientRect()` if there's any chance the page renders inside something that applies a `transform` to an ancestor (e.g. the Claude Artifact viewer) — that redefines the containing block for `position:fixed`. Prefer coordinates local to the nearest actually-positioned ancestor instead.
  5. Sticky first column at desktop's 340px width consumes nearly the entire screen on a phone, defeating the point of freezing it (nothing else is ever visible to scroll to). Capped at 128px under the mobile breakpoint.

## Open TODOs

### Listener
- `Observed Listings` tab (about 12,000 old rows) and the `Last Hit` column are unused; waiting for the user's OK to delete them.
- First scheduled Monday price run is 2027-01-04; a manual run on GitHub worked 2027-01-01.
- Raw cards only — watchlist assumes every card is raw/ungraded (2026-07-22, see Session Log). Graded-card watching not yet supported.
- The 3 hardcoded category IDs in `_RAW_CARD_CATEGORY_IDS` were supplied by the user, not verified live against eBay's API from this environment — confirm the `Graded` aspect actually resolves correctly for all 3 on the first live run.
- **Google Sheets 503 retry logic shipped 2026-08-26** (see Constraints and Session Log) — watch `listener.yml` run history over the next week to confirm the failure rate actually drops; if 503s are frequent enough to still exhaust 4 retries occasionally, consider raising `_MAX_RETRIES`/`_RETRY_BASE_DELAY` in `listener/sheets.py`.

### Campaign Scheduler
- Verify the first scheduled **pause** (1am PT) posts the "Paused" Discord message — only "Resumed" was tested live on 2026-10-31; ❌/FAILED format is mock-tested only.
- Discord post is skipped if the eBay token refresh fails (script exits before results exist) — in that case only the failure email fires.

### P&L
0. **Whatnot earnings ingest** — LIVE 2026-12-15. Hand entries deleted and show groups set by user 2026-12-15; X of Y live same day. Follow-ups: refunds/other transaction types; ad fees (parked).
1. **Listing-level hierarchy refactor** — Group > Listing > Order; new `listing_groups` table; design complete, not yet built (see full spec in P&L section above)
2. **Adjustments feature** — **LIVE as of 2026-09-09.** Ad Fees tab now has 10 cols (added `booking_entry` col J); P&L by Group now has 7 cols (added `adjustments`); `adjustment` type in New Entries live (inserts as ADJUSTMENT_MANUAL DEBIT, `ADJ-{hex16}`). eBay-sourced REFUND/CREDIT rows import automatically via `fetch_finances` with correct booking_entry.
3. **Delete workflow** — fully operational. Known gap: `_backfill_record_ids` doesn't handle `shipping` or `adjustment` types — those rows won't get a record_id stamped and can't be deleted via the delete workflow. Fix tracked in next.md.
4. **Code review findings (2026-09-09, not yet fixed)** — see next.md for prioritized fix list. Critical: (a) `_backfill_record_ids` routes shipping/adjustment entries to import_queue (wrong table — they live in order_fees); (b) manual adjustments always DEBIT even for credits; (c) blank `id` cell in Purchases tab crashes `save_purchase_groups` with unhandled ValueError; (d) blank New Entries amount silently lost (fixed 2027-01-01).
5. **Cancellation revenue-overstatement fix — LIVE as of 2026-10-20; MECHANISM REPLACED 2026-11-07 (refunds now live on Ad Fees and come off gross_sales/net_payout in P&L by Group and Monthly — see Session Log 2026-11-07; the Sales-row netting described here no longer exists)** (took three iterations; see Session Log). Refunds net into each Sales row's `net_payout` and `gross_sale`; profit unchanged by construction (refunds moved from the Adjustments column to the Sales row). Verified against live data via the read-only GitHub Actions round-trip (all 29 refunded orders reconcile). Still worth a user spot-check of the Monthly tab. Known small edge: refunds on orders whose SALE CREDIT isn't in the DB yet aren't netted into `gross_sale`.

### Traffic Analytics
1. **Backfill the 8/6 gap** — the 2026-08-07 pagination-bug backfill (see Constraints) covered 7/24–8/5 in full but hit the eBay API's daily rate limit partway through 8/6, leaving it partially stale. Low priority per user ("if we need more specific backfills later, I will request it") — re-run the same corrected `_fetch_window_with_retry` loop for just that date when convenient.
2. **Open question: is `views_total` actually comprehensive?** Same naming-trap concern as impressions (`LISTING_VIEWS_TOTAL` mirrors the `LISTING_IMPRESSION_TOTAL` pattern that turned out to be the narrow one) — not yet verified against Seller Hub. Worth checking now that the `listing_ids`-filter fetch method (see Constraints) is proven reliable for this kind of live comparison.
3. Which impressions metric is "the one" is now split: the **traffic dashboard uses SEARCH-only** (`impressions_search`/`views_search`, since 2026-11-03 — user decision), while `compute_metrics.ctr_calculated` and `units_per_1k_impr` still use `impressions_all_sources` (nothing reads `listing_metrics_computed` today, so it's inert). Align them only if something starts consuming that table. `impressions_search_and_store` is fetched/stored but feeds nothing.

### Market Monitor (live and running)
Fully operational. Daily pipeline runs at 11:00 UTC (4am PDT) via `market-monitor.yml`. Sold comps now fetched **on-demand** via "↻ Refresh Comps" button on the dashboard (weekly cron deprecated). Dashboard at `pacificcards.github.io/ebay-tools/market/`. 17 active queries as of 2026-07-07.

**No pending setup actions.**

### Listings Publisher (sports + Pokemon live; REPRICE feature live)
- Sports: 130+ listings published, fully operational
- Pokemon: 74 listings published, fully operational
- REPRICE: set Status=`REPRICE` on published rows to push price/quantity updates via `bulkUpdatePriceQuantity`; tested and working
- Mobile edit limitation remains (Inventory API listings can't be edited via mobile app) — Trading API migration deferred

### Takehome Calculator
- **Confirm the "Advanced Fee Settings" relocation matched intent** — user asked to "move the FVF calculator to the Advanced Fee Settings area"; interpreted as moving the itemized High tier/Low tier/Flat fee/FVF credit lines there (recapped with a Total eBay Fee line) while keeping a single Total eBay Fee summary in the main breakdown. Flagged as an interpretation in the handoff message; not yet explicitly confirmed by user.
- **No real-browser pixel verification** — this environment has no browser, so the breakdown height-sync and the Qty/Unit-Price box-height fix were verified structurally (jsdom: right elements exist, mechanism runs without error) rather than visually. Worked from user-supplied screenshots each round; worth a final look in an actual browser to confirm no remaining sub-pixel drift.
- No pending feature asks beyond the above as of 2026-08-12.

### Order Task Tracker (live)
- **First scheduled run 2026-09-28 8am PT** — first time Claude extraction runs on GitHub with the new flags (`--no-session-persistence`, pinned 2.1.283); earlier GitHub runs had 0 emails to read. Check the summary email.
- **Web ETA lookups unproven** — only tested on a fake tracking number (returned null). If real lookups keep returning nothing, set `MAX_WEB_LOOKUPS_PER_RUN = 0` to save Pro usage.
- **Orders Sep 20–24 not tracked** (6 Topps orders confirmed 9/21, Best Buy, PSA) because start date is 9/25 — user asked for the 7-day view but hasn't decided whether to move the start date.
- Cosmetic: item names differing only by "®" can appear twice in a title.

### Price Check (planned, not yet built)
New subproject — see plan file at `/Users/eastcoastlimited/.claude/plans/fancy-skipping-teapot.md`

**Concept:** User fills a "Price Check" tab in the Listener Google Sheet with card descriptions; runs a GitHub Action (`Price Check`) to fetch active eBay listings and write back Clearing Price + Holding Price per card.

**Key design decisions locked in:**
- Clearing Price = p30 of filtered distribution ("sell fast")
- Holding Price = p75 of filtered distribution ("wait for right buyer")
- Outlier removal: IQR filter (statistical) + grade/accessory title filter (removes PSA/CGC graded copies and cases from raw card searches)
- Search query: Claude parses the user's description → clean keyword query (full description is too strict, e.g. returns 1 result vs. 60+ for simplified query)
- Results write back to same row in sheet: Clearing Price | Holding Price | # Listings | Last Checked
- Triggered via GitHub Action (`price-check.yml`) — manual `workflow_dispatch`
- Uses existing Listener Sheet (`LISTENER_SHEET_ID`) — new "Price Check" tab
- No new secrets needed

**Tested live:** "Eevee ex 174 Prismatic Evolutions Promo" → 60 clean listings → Clearing $34.99 / Holding $50.00

**Still to decide before building:**
- Exact Claude prompt for query simplification
- Whether to expose raw price range alongside the two recommendations

## Session Log

### 2026-12-15 — Whatnot earnings → P&L built and live (commits 96f566e, 9aa40ca)
- User decisions: Whatnot gross = take-home (`transaction_amount`, after Whatnot fee + seller shipping); start 2026-11-01; PAT never expires; ad fees still parked. Full mechanics in the P&L section "Whatnot earnings ingest — LIVE".
- Verified before going live: dry run 11/30 show = $173.90 exactly (hand entry), 12/6 = $102.02 (hand $102.00); new sheet queries run against live data via a rolled-back temp table. Backfill: 70 orders, $442.15. Push-run → P&L ingest green: 1,527 sales, 4 shows.
- Same day, user deleted the 11/30 + 12/6 hand entries and set show groups on the WhatNot Shows tab (they persisted through the next sync). Then built X of Y: tab reads 30 of 30 / 30 of 30 / 10 of 60 / 0 of 30 (12/13 Blackout show, added before any order was final; group still blank).
- **Checked 2026-12-28: working.** 268 orders / $1,962.36 match exactly across Whatnot's report, the database and the Monthly tab; 9 scheduled runs sampled, all fine; no refunds or other transaction types yet.
- Gotcha: Whatnot's financial report lags payouts ~1 day (12/9 show had 25 orders `completed` but 10 in the report), so X trails delivered orders.
- Postgres read-only sessions refuse even TEMP tables; to test new SQL against live data use a normal transaction with `CREATE TEMP TABLE ... ON COMMIT DROP` and roll back.

### 2026-11-30 — Package Tracker: status precedence, item-name fixes, notes format, Amazon, edit protection
- User listed 6 shortcomings; agreed incremental fixes for 1-5 (6, manual tasks disappearing, set aside: no code path deletes tasks; the Tasks client only creates and PATCHes tasks it created).
- #1 status precedence (see Package Tracker section). Retailer emails without tracking now update packages ("out for delivery" without tracking was ignored before). UPS API still waits on the developer account (pending since 2026-09-29).
- #2 item names, each diagnosed on the real email via the Gmail connector: Costco 1335408520 = raw HTML in text/plain (also an AMC eGift card, so with a readable body it gets no task; the existing task must be deleted by hand); Walmart = name only in image alt text; Fanatics 451-4283-0061 "6x Item" = confirmation read on Nov 3 with the pre-11-19 cleaner ("6 Items" at char 5,700, name at 7,658, past the 6,000 cap), never re-read because the 11-19 bump only re-read the 14-day window. `EXTRACT_VERSION` 3→4 (then 4→5 after the dry run, see the batch mix-up gotcha).
- #3/#4 notes format, Amazon, #5 edit protection: see Package Tracker section. Decisions: no "Order #" prefix; FedEx = `Fd`; Amazon filter = any `SANTA MONICA, CA`; user due date released by carrier info or delivery; existing tasks tool-owned for one last update.
- Verified with 113 unit tests and an end-to-end harness of `main.run` with Gmail/Tasks/Supabase/Claude faked (first run, run after user edits, outdated-email re-read, batch mix-up retry).
- Dry run on the branch (run 46514502517, 12 min, 394 emails found, 188 re-read): 7 tasks to create, 20 to update. Found the batch mix-up (a "Macy's" task for Fanatics order 279-6718-4964) and a duplicated Walmart item name (same item reworded twice in a package; shipment items are now de-duplicated by slug); both fixed before merge. Amazon split order 112-6132311-7642613 correctly gave only package 2 a task (package 1 already delivered).

### 2026-11-19 — Package Tracker: Fanatics orders showing "Order #…" with no items (root cause found, fixed, backfilled; diagnosed 2026-11-02)
- Symptom: Fanatics orders 279-6718-4964 / -5054 got tasks titled `Order #… - Fanatics` (no item names). Root cause, confirmed on the real emails via a temporary read-only diagnostic run from a branch (stats only, since Actions logs are public): the confirmation's HTML is ~120K chars; the old cleaner left ~1,800 invisible padding characters (the hidden "Order Details Inside" preview line) and kept 35 full click-tracking URLs (~17.7K chars, every one contains "track"), so the cleaned text was ~25K chars and the item line sat at char ~8,300 — past the 6,000 cap Claude is given. Claude on the old text: `items=0`; on the new text: `items=1` (6x Mega Box) for both orders. New cleaned text is ~2.4K chars with the item line at ~736.
- Fix (`gmail_search.py`): `_clean()` removes invisible/zero-width characters and collapses Unicode spaces; `_keep_track_link()` keeps a URL only if ≤300 chars and `tasks_sync._trusted_url` accepts it (the same test that decides whether a URL is ever used). 3 new tests built from the Fanatics email's shape fail on the old code and pass on the new (72 total).
- **Backfill (took two rounds):** the two orders' cached rows were `extract_version=2` with `items=0`, so `EXTRACT_VERSION` was bumped 2→3 (PR #29) and a live run re-read 115 emails. That did NOT fix them: the tracker only rebuilds an order if one of its emails is in the 14-day search window or its task is stale (untouched 14+ days); these tasks had been updated 10 days earlier and the confirmations are from Oct 28, so the old rows were never reloaded. Fix: `tasks_sync.recheck_open_tasks` = stale tasks + any open task still showing the no-items fallback title (`NO_ITEMS_TITLE_PREFIX`, "Order #…"), so those orders get an order-number Gmail search every run until items appear (cost: one Gmail search per such task per run). Lesson: after bumping `EXTRACT_VERSION`, confirm the specific tasks actually changed — a successful run proves nothing about orders outside the window.
- Also seen, not acted on: several `s.fanatics.com` emails with "Confirm" in the subject (10/27, and four on 11/02) are cached as `is_order_email=false` even though their bodies contain item lists; the new cleaner doesn't change that verdict. Unknown whether they are real orders being missed or something else (e.g. a confirm-your-order prompt) — needs a look at one.

### 2026-11-11 — Listener: stale alert flagging every card fixed
- Symptom: the daily stale alert listed all 3 active cards, including ones with fresh hits. Diagnosed with a read-only push-triggered diagnostic (sheet + DB, nothing written): Blastoise ex 200 and Charizard SWSH262 (added via `#watchlist-add`) had a blank `Last Hit` cell with no MAXIFS formula → always "stale"; pikachu 173's formula read 8/24.
- Fix: `_check_stale` now reads `MAX(first_seen_at)` per card from `listener_seen_items` (`_last_hits` + pure `_stale_cards`); old sheet-date parsing (`_parse_last_hit`) removed. Verified live before merge: DB showed all 3 cards alerted 2026-11-11; new check flags none. `tests/test_listener_stale.py` (6 tests).
- **Open, not fixed:** the Observed Listings tab is missing recent finds — pikachu 173 and Charizard SWSH262 have DB alerts dated 2026-11-11 but no Observed row that day (Charizard has none ever), and the tab's last rows are out of date order (`2026-08-24, 2026-11-11, 2026-08-24`), which suggests `append_row` is landing rows mid-sheet / overwriting. Also possible: `main.py` commits the seen-item insert before the sheet write and Discord alert, so a failure there loses the find for good. Not investigated yet — see Open TODOs.

### 2026-11-11 — Listener: Discord alerts now include up to 4 listing photos
- User asked for listing photos in alerts, first 4 photos. Built as an embed gallery (see Key listener behavior). Discord cost: none (webhook embeds are free; images are loaded from eBay's servers, not uploaded). eBay cost: none (photos come with the existing search call).
- `listener/ebay.py`: `_image_urls()`; `_parse_items` now returns `image_urls` (also flows into `search_all_listings` for Market Monitor, which ignores it). `listener/discord.py`: `_build_alert_payload()` (pure, tested) + plain-text fallback. New `tests/test_listener_alerts.py` (10 tests, all mocked).
- Tested before merge with a temporary push-triggered workflow on the branch (real search, 3 `[TEST]` alerts posted to the live alerts channel, no Supabase/sheet writes; removed before merge). A workflow file that exists only on a branch CAN run on that branch via a `push` trigger — only `workflow_dispatch` needs it on `main`. Results: 91/100 live listings had 2+ photos from search alone; the planned per-item top-up lookup never found extra photos (12/12 matched), so it was dropped before merge. User confirmed the alerts, including a full 4-photo gallery, look right in Discord.
- Known side effect: old alerts may show broken images once eBay removes a finished listing's photos.
- Also noticed: `main`'s history was rewritten at some point (only ~50 commits, no shared ancestor with branches from Aug 2026) — old branches can't be rebased onto it; restart them from `origin/main` instead.

### 2026-11-07 — Refund handling redesigned; gross_sales column added (tax is on GROSS sales)
- User confirmed sales tax is based on gross sales. New design (user's spec): a refunded sale is recorded as an ordinary sale; the refund is an Ad Fees row (group = the sale's group); it lowers P&L-by-Group `net_payout` (so profit is unchanged) and a new `gross_sales` column (tax). Replaces the 2026-10-19/20 approach of netting refunds inside the Sales rows.
- Decided with user: refund hits BOTH net_payout and gross_sales; gross offset is grossed-up from eBay's net-basis amount (new Ad Fees `gross_refund` col K); Monthly subtracts gross_refund by refund month.
- Verified read-only against live data before merge: 32 Order Refund rows, all with a group and a gross_refund; total net_payout old vs new matches to $0.01 ($101,652.69 vs $101,652.70) and gross to $0.01; no order's gross_refund exceeds its gross. Four groups shift: one refund ($70.82, order …42701) was hand-assigned in Ad Fees to "Pokemon Grading" though its sale is in "Sold - Graded Pokemon" (previously inert; now moves profit between those groups until the cell is changed), and one multi-group order's $4.34 refund now sits in one group instead of being split by line.

### 2026-11-07 — Veeqo shipping-label importer built, merged (PR #20) and run live
- `traffic_analytics/fetch_veeqo_labels.py` (+ `--dry-run` that prints aggregates and masked order-id tails only) and `tests/test_fetch_veeqo_labels.py`. Step in `analytics-ingest.yml` is `continue-on-error: true` with `timeout-minutes: 10` plus a "Warn if Veeqo import failed" annotation step: a Veeqo outage or bug must never stop compute/dashboard or the chained P&L ingest (**`pl-ingest.yml` only runs when Analytics daily ingest concludes `success`**, so the step cannot fail the run). Skipped on push-triggered runs.
- User decisions: eBay does NOT report Veeqo-bought labels (no dedupe); non-eBay orders get a made-up `VEEQO-<number>` order id; backfill from 2026-11-04.
- First live run (workflow_dispatch): 151 orders fetched, 9 labels inserted, $95.70 (6 eBay $51.00, all matching existing sales with no eBay-reported label; 3 direct $44.63, blank group until the user assigns one in Ad Fees col H). Verified in DB via a read-only query. `VEEQO_API_KEY` lives only as a GitHub secret (not in local `.env`), so local live runs aren't possible.
- Gotcha: pushing a branch that touches `traffic_analytics/**` triggers a push-run of `analytics-ingest.yml` on that branch; deleting the branch (`gh pr merge --delete-branch`) mid-run makes its final `git pull --rebase` fail and emails a "run failed". Harmless (Veeqo step is skipped on push); wait for the push-run to finish before merging.
- Four old eBay SHIPPING_LABEL fees have no order link (`order_id` NULL; ids 17-15144-34415, 06-15188-83009, 16-15256-24667, 09-15328-38320; $26.25/$35.83/$17.28/$32.45): not matchable to a sale from the DB alone (likely returns/second labels). User to look them up in Seller Hub.

### 2026-10-31 — Campaign scheduler: Discord notifications; old scheduler repo retired
- Found the earlier "stop emails" change was PR #17 on `ebay-tools` (merged 2026-10-29), not the old `ebay-campaign-scheduler` repo (workflow `disabled_manually`, last run 2026-05-27). Deleted the old local folder + worktree (user chose local-only; GitHub repo kept; discarded its uncommitted `get_refresh_token.py` scope edit).
- Added Discord summary to `scheduler/campaign_control.py` (`send_discord_summary`, stdlib urllib, custom User-Agent because Discord 403s Python's default) + `DISCORD_SCHEDULER_WEBHOOK_URL` env in `campaign-scheduler.yml`. New channel `#campaign-status`, new secret (not the listener's `DISCORD_WEBHOOK_URL`, to keep card alerts separate). Best-effort: skipped if secret unset, failure only warns. Email-on-failure kept as backup. Commit 7cdcb3f.
- Verified live: manual `resume` run succeeded and the message arrived in Discord. Pause + failure formats not yet seen live.

### 2026-10-28 — Package Tracker: quieter email notifications; Topps→sheet feature removed

**Email notification policy changed (merged PR #16, `.github/workflows/package-tracker.yml`):** was unconditional every run; now only on an actual failure or a run that printed a problem line. New "Check for problems" step greps the captured output for `WARNING:` lines or the "Emails Claude could not read" header and sets a `found` output; the mail step's `if` became `always() && (tracker failed || found)`. Subject simplified to `[WARNING]`/`[FAILURE]` (the old always-sent `[SUCCESS]` case no longer exists). Decision backed by an audit of all 38 historical runs: 0 would have emailed under "failure only," 2 would have under "failure + any warning" (both real Topps-sheet write failures, see below) — zero FedEx-lookup or Claude-couldn't-parse warnings ever fired.

**Topps confirmations → Sealed Set Release Calendar feature fully removed.** The feature (built 2026-10-01) kept hitting the same recurring failure — "could not find the 'Set' header row on the Product Calendar tab" — most recently on order US-15095375-S. User chose full removal over just disabling the step. Deleted `package-tracker/topps_sheet.py` and `package-tracker/tests/test_topps_sheet.py`; removed the step-8b call (and the `sheet_since`/`--sheet-preview-since` plumbing) from `main.py`; removed the Topps-sheet config block from `config.py`; dropped the `package_tracker_sheet_orders` table definition from `schema.sql` and its now-redundant rename entry from `cache._RENAMED_TABLES` (that rename already completed in production, so removing it is a no-op going forward); removed the `sheet_preview_since` workflow input and the now-unused `GOOGLE_SHEETS_CREDENTIALS` env var from `package-tracker.yml`. 69/69 tests passing after removal.
**Not done:** the live `package_tracker_sheet_orders` table was NOT dropped from Supabase — removing the schema.sql definition doesn't touch the already-existing production table, and dropping it would need a deliberate migration the user hasn't asked for. It's just inert now. The Topps retailer allow-list entries (topps.com/runfair.com/Shopify-as-"Topps") are unrelated to this removal and stay — Topps order/shipping emails still create normal Tasks, only the separate sheet-row-writing side effect is gone.

### 2026-10-20 — Cancellation fix corrected twice after user caught it (read this before touching refund netting)
- The 2026-10-19 fix shipped with a **unit-basis bug**: eBay `REFUND`/`CREDIT` amounts are on the net-payout basis, but they were subtracted raw from `gross_sale` (gross basis). A fully refunded $819.95 order (net payout $722.49, refunded $722.49) showed `gross_sale` $97.46 — the eBay fee — instead of $0. User caught it in the Sales tab; I had said it was working without checking a refunded row against the data. Root cause confirmed with a one-order diagnostic (orders_raw + every order_fees row), fixed by grossing the refund up via the order's SALE CREDIT (`f.amount`).
- User then pointed out `net_payout` still showed $722.49. Fixed by netting DEBIT refunds into `net_payout` too and moving those rows to a new Ad Fees category `Order Refund` so the P&L Adjustments column no longer subtracts them (profit identical, netted in exactly one place).
- **Sign correction to what was agreed on 10-19:** only `booking_entry='DEBIT'` rows are netted. The 4 `DISPUTE_HOLD_REVERSE` CREDIT rows (~$102.78) are money coming in; moving them like refunds would have flipped their sign and cut profit. They stay in Adjustments.
- Live verification (real `fetch_sales()`/`fetch_ad_fees()` via a temporary workflow): 29 of 29 refunded orders reconcile (payout − refund = new net_payout); found 6 orders going to −$0.48 gross (refund slightly > payout because eBay keeps its ~$0.40 fixed fee) → floored `gross_sale` at 0 and relaxed the bad-data cap 1.10x → 1.5x.
- **Number correction:** the first diagnostic's "REFUND DEBIT = $1,309.95" breakdown was inflated by a join duplication on 3 multi-line orders; true DEBIT refund total is **$1,289.47**. The headline $1,392.25 (33 txns / 31 orders, DEBIT + 4 CREDIT) was right.
- Lesson for future changes here: verify a *specific known row* end-to-end against live data (via the GitHub Actions round-trip) before telling the user a fix works — the mock-based tests only assert SQL text, they can't catch an arithmetic/basis error.
- 37/37 tests passing. Temporary diagnostic scripts/workflows were added and removed on both `main` and the working branch each time.

### 2026-10-19 — Cancellation revenue-overstatement fix; sandbox network constraints discovered

**Root cause diagnosed:** cancelled/refunded eBay sales were recorded as 2 records — the original SALE CREDIT (feeding Sales tab `gross_sale`/`net_payout`) plus an offsetting REFUND/CREDIT (feeding the Adjustments column). Net effect on `profit` was already correct ($0), but `gross_sale` itself was never reduced — so the **Monthly tab** (which sums `gross_sale` by channel) overstated revenue by the full amount of every cancellation. User flagged this as a real tax problem: revenue-based taxes would be overpaid on sales that never actually consummated.

**Scope sized before building anything** (user explicitly asked for this): used a temporary read-only diagnostic script run via a one-off GitHub Actions workflow (`_diagnostic.yml`, `workflow_dispatch`, added to `main` then removed immediately after — this sandboxed session has no direct DB/network access, see below) to count and total the affected transactions: **33 transactions across 31 distinct orders, $1,392.25 total, Jan–Oct 2026**. Full itemized list reviewed with user, including two orders hit twice (dispute-hold reversal + separate refund) and 3 multi-line-item orders. User confirmed the scope looked right before implementation.

**Fix implemented** in `fetch_sales()` (`pl/sync_to_sheets.py`): added a `rf` LEFT JOIN summing `order_fees` `REFUND`/`CREDIT`/`ADJUSTMENT` rows per order (via `order_id` matching `SPLIT_PART(orders_raw.order_id, '_', 1)`), netted against `gross_sale`, proportionally split across multi-line orders using the same pattern as the existing `shipping_cost` split. Deliberately scoped to **`gross_sale` only** — `net_payout` and the Adjustments/profit formula are untouched, since they're already correct and touching them would risk double-netting profit. Since nothing in the Sheet is hardcoded (Sales/Monthly both regenerate from the DB live), this retroactively corrects all of 2026's reported Monthly revenue on the next sync — no manual backfill needed.
- Added `TestFetchSales.test_gross_sale_nets_out_refunds` (asserts the SQL contains the netting join and that it's absent from the `net_payout` clause specifically — not just "anywhere before it", an early version of this test had that bug).
- Found and fixed 2 pre-existing stale tests while running the suite (`test_pl_tab_headers_correct`, test formerly `test_pl_tab_data_row_has_seven_formulas`) — never updated after the `margin` column was added 2026-09-15; unrelated to this change but trivial to fix while already in the file. 34/34 tests passing.
- **Not yet verified against the live sheet** — no DB/Sheets credentials reachable from this sandboxed session (see below). User should spot-check the Monthly tab after the next `pl-ingest` sync.

**Sandbox network constraints discovered (important for future sessions working from this environment):**
- This specific session's sandbox **cannot make direct network connections to arbitrary hosts at all** — not just Postgres. Confirmed: raw-TCP database connections are explicitly unsupported per the proxy's own docs (`/root/.ccr/README.md`: "Not supported through the proxy ... raw-TCP databases"); separately, even plain HTTPS to `supabase.co` (the REST/PostgREST API) was denied with a 403 host-policy rejection at the proxy's CONNECT layer (`recentRelayFailures` in `curl $HTTPS_PROXY/__agentproxy/status` named the exact host/reason). Neither is a credentials problem — getting a different connection string, pooler hostname, or API key does not help.
- The working path for any DB access from this kind of session is the **GitHub Actions round-trip**: commit a temporary read-only script + a `workflow_dispatch`-only workflow, push to `main` (required — `workflow_dispatch` workflows must exist on the default branch to be dispatchable, a branch-only push won't register), trigger it, read the job log via `get_job_logs`, then remove both files from `main` and the working branch immediately after. Used twice this session successfully (aggregate counts, then full itemized list).
- Also explored adding Supabase via Claude Code's own `claude mcp add --scope project` — this is a dead end for a remote/cloud session: it only configures a local `claude` CLI binary's own `.mcp.json` trust state (interactive approval + OAuth required), which is unrelated to the tool list available to a remote-harness session. Reverted.
- Network policy is configured per-environment in Claude Code on the web (not editable from inside a running session) — see `code.claude.com/docs/en/claude-code-on-the-web` if a future session needs this changed; would require a *new* session in a reconfigured environment, not something fixable retroactively in an already-running one.

### 2026-10-08 — Analytics daily ingest: cron-job.org schedule moved to twice daily
- Traffic Analytics: user updated the cron-job.org job to fire `analytics-ingest.yml` twice daily — 3am and 12pm PST (11:00 UTC and 20:00 UTC) — instead of once at 3am. Change made directly in cron-job.org, not in this repo.
- Updated doc/comment references to match: `.github/workflows/analytics-ingest.yml` trigger comment, and the Traffic Analytics subproject overview line in this file (which was also stale — previously said 12:00 UTC/5am PT, a leftover from before the 2026-06-22 move to cron-job.org at 10:00 UTC/3am PT; now corrected and updated together).
- Downstream effect: `pl-ingest.yml` is triggered via `workflow_run` on Analytics daily ingest's completion (not its own schedule — see P&L section), so P&L ingest now also effectively runs twice daily. `ebay-purchases.yml` (Purchases tab feeder) is unaffected — it has its own separate cron-job.org schedule, still once daily at 10:00 UTC/3am PT, not chained to Analytics daily ingest.
- Not independently verified live in this session (no cron-job.org API access here) — taking the user's description of the new schedule at face value.

### 2026-09-27 — Order Task Tracker built and shipped (subproject 8)
- Reviewed user's spec (`~/Downloads/order-task-tracker-build-spec_1.md`, a port of a Gemini Skill) and adapted it: GitHub Actions instead of a web service, Claude via Pro subscription, user's own task model/format (see §8 Decisions).
- Google Cloud OAuth app set up (Gmail readonly + Tasks, published to production; needed homepage/privacy pages → `docs/order-tracker/`). Google OAuth and Claude Code auth secrets added to GitHub Actions. Supabase tables `order_tracker_emails`, `order_tracker_tasks` created.
- Iterated on filtering after real-inbox dry runs surfaced misses: Costco screened out, an eBay seller message became a task (deleted), Macy's stub text hid items, order number used as tracking. Ended on allow list + headers-first screening.
- Live: commits 5721dae (initial), a3cf827 (Macy's), c780345 (review fixes: safe links, pinned Claude Code, no local transcripts, order-ETA fallback, tracking-less delivered, seller filters scoped, re-screening, 4-way parallel batches, slim requirements). Current tasks: Costco Lorcana, Macy's Pokemon posters, eBay Bowman Chrome.
- Deleted 25 local `~/.claude/projects/*-T-tmp*` folders that held transcripts of email batches from local test runs (before `--no-session-persistence`).
- Noted: 2 P&L tests in `tests/test_sync_to_sheets.py` fail (they predate the 9/15 Margin column) — unrelated to this work, left untouched.

### 2026-09-15 — P&L sheet improvements; multi-qty purchase bug fixed; Monthly tab added

**P&L by Group fixes:**
- Fixed profit formula (col G) — was missing ARRAYFORMULA wrapper so only the first data row calculated; corrected to `=IFERROR(ARRAYFORMULA(IF(A2:A="","",B2:B-C2:C-D2:D-E2:E+F2:F)),"")`
- Added margin column (col H) = `profit / costs` per group, blank when costs = 0

**Multi-quantity purchase bug (fetch_ebay_purchases.py):**
- `TransactionPrice` in eBay's Trading API is a per-unit price, not a total. The script was computing `total_cost = item_cost + shipping_cost` (missing `× quantity`), causing multi-qty purchases to record at the single-unit price. Fixed to `total_cost = item_cost × quantity + shipping_cost`.
- 3 historical multi-qty purchase records corrected in DB (IDs 344, 5, 29). ID 570 (Knicks tickets) was reverted — user had already created a manual entry to cover the undercount.

**Manual sales improvements:**
- Added `vendor` column to `orders_raw` table in Supabase
- `_insert_manual_sales` now stores vendor; `fetch_sales` query uses `COALESCE(vendor, 'Manual')` as source for MANUAL- orders
- Backfilled vendor for all 19 existing manual sales by reading record_id→vendor mapping from New Entries tab
- `gross_sale` now populated for manual sales (= entered amount, same as net_payout); previously was blank

**Topps reclassification:**
- `MANUAL-bb4e2e9512e54e31` ("Topps Signature Class Refund", $689.96) was entered as a sale (workaround, no return mechanism at the time). Removed from `orders_raw`; reinserted into `order_fees` as `ADJUSTMENT_MANUAL CREDIT` (booking_entry='CREDIT') — preserves +$689.96 effect on profit for group "2025 Topps Signature Class Football" via the adjustments column.

**Monthly tab (new):**
- Formula-driven tab (Jan–Dec 2026). SUMPRODUCT formulas referencing Sales tab directly — no sync needed to stay current. Columns: eBay | Dealernet | Tradepost | WhatNot | Card Show | Other | Total.

### 2026-09-09 to 2026-09-10 — Adjustments feature shipped; eBay purchase fetch fixed; code review

**Adjustments feature (completed):**
- Implemented all planned adjustments changes to `pl/sync_to_sheets.py`: `booking_entry` added as col J to Ad Fees tab; `adjustments` column added to P&L by Group (signed BYROW SUMIFS CREDIT−DEBIT per group); `adjustment` type added to New Entries (`_insert_manual_adjustment`, `ADJ-{hex16}` record_id, ADJUSTMENT_MANUAL DEBIT); `_delete_manual_entry` updated with ADJ- branch; `fetch_ad_fees()` SQL updated to route REFUND/CREDIT/ADJUSTMENT/ADJUSTMENT_MANUAL/SHIPPING_LABEL CREDIT → "Adjustment" category; profit formula updated to add adjustments. 33 tests passing. Deployed and `pl-ingest.yml` triggered successfully.
- Stale remote branches cleaned up (3 branches whose code was already on main).

**eBay purchase fetch: GetMyeBayBuying → GetOrders (completed):**
- Diagnosed that `GetMyeBayBuying` (WonList) silently drops multi-item bundle orders — items bought from the same seller in one checkout only appear once. Confirmed via user's order 24-15106-80959 (Tyler Shough/Bo Nix/Cade Cunningham, $336.98) and 21-15096-77301 (Jaxson Dart/Jaylen Brown, $200.33) — neither appeared in `ebay_purchases_raw` despite the daily workflow running correctly.
- Switched `traffic_analytics/fetch_ebay_purchases.py` to use `GetOrders` API with `OrderRole=Buyer` and date range (`CreateTimeFrom`/`CreateTimeTo`). Per-item pricing uses `TransactionPrice` + `ActualShippingCost` (eBay correctly pre-splits order-level shipping per item).
- 60-day backfill run recovered 5 missing items ($537.31 total) from the two bundle orders. No other gaps found in the prior 60 days.
- 499 purchases now in Google Sheet after sync (was 494).

**Purchase verification:**
- User suspected missed purchases. DB and live eBay API compared — all 11 single-item purchases in last 21 days were correctly captured. Only bundle orders were missing (now fixed).

**Code review (pl/sync_to_sheets.py) — 8 finder angles completed, fixes pending:**
- All 8 finder angles ran (A–H); findings collected. Verified bugs not yet fixed — see next.md for prioritized list. Top issues: (1) `_backfill_record_ids` routes shipping/adjustment types to import_queue (wrong — they're in order_fees); (2) `_insert_manual_adjustment` hardcodes DEBIT, so manual adjustments intended as credits subtract from rather than add to profit; (3) `save_purchase_groups` calls `int(k)` on potentially-blank id cells, crashing the whole purchase group save; (4) blank New Entries amount field leads to IntegrityError silently swallowed.

### 2026-08-26 — Listener: diagnosed and fixed rising GitHub Actions failure rate
- User reported a growing number of failed `eBay Listener` workflow-run notifications over the preceding week. Investigated via GitHub Actions run history and job logs (7 failed runs sampled, spanning 2026-08-21 through 2026-08-26).
- Root cause: every sampled failure was the identical error, at the identical call — `gspread.exceptions.APIError: APIError: [503]: The service is currently unavailable` at `client.open_by_key(sheet_id)` in `listener/sheets.py`, the very first Google Sheets API call each run makes. This is a transient, upstream Google-side error, unrelated to any of our code (including the graded-card filter changes shipped earlier the same day) — those never got reached in the failing runs.
- Daily failure-rate tally from run history: ~4% on 8/21 vs. a sustained ~9–17% from 8/22 onward — a step up to a rougher patch of Google API reliability, not a strictly climbing trend, but consistent with the user's experience of increasingly frequent failure notifications.
- Fix: added a generic `_retry()` helper to `listener/sheets.py` (exponential backoff, 4 attempts: 2s/4s/8s/16s) and wrapped every gspread call site with it — not just `open_by_key`, since any Sheets API call could equally hit a transient 5xx. Only retries 5xx; non-transient errors (403, 404, etc.) still fail immediately. Verified with a standalone mock-`APIError` test: recovers from transient 503s, doesn't retry real auth/permission errors, gives up after 4 attempts on a persistent outage rather than hanging.
- Also noticed while reading `listener/sheets.py`: the file has grown since the P&L/Traffic sessions last touched it — `read_price_check`/`write_price_check_row` (Price Check feature) and `read_card_draft`/`write_card_draft_row` (a "Card Draft" tab) now exist, both apparently built in a session not reflected in this file's Session Log. Not investigated further this session — flagged here in case the P&L/Price Check TODO sections need reconciling with what's actually shipped.

### 2026-08-26 — Listener: graded-card filter switched from title regex to eBay's native aspect filter
- Earlier the same day (separate PR): added a title-regex filter (`_is_graded`) to `listener/ebay.py` excluding PSA/BGS/CGC/SGC/etc. from watchlist search results (issue: results included graded-card listings the user didn't want).
- User caught a real bug in code review before it saw much production use: `TAG` (for TAG Grading Cards) as a bare-word regex match false-positived on Pokémon "Tag Team GX" cards — a common, legitimate raw-card subtype, verified with `_is_graded("Pikachu & Zekrom GX TAG TEAM ...") → True` (wrong).
- Replaced entirely per user request: now uses eBay's native `Graded: No` item-aspect filter instead of any title matching. Since `aspect_filter` is scoped to one category per API call, `_search_raw_cards()` (`listener/ebay.py`) runs the search separately against 3 categories the user specified (183050, 183454, 261328) and merges/dedupes results by item_id. Verified via dry-run with mocked `requests.get` that each call sends the correct `category_ids` + `aspect_filter=categoryId:<id>,Graded:{No}` params.
- `listener/README.md` now documents the listener as raw-cards-only, with a note that graded-card support may be added later; example watchlist row description changed from a PSA10 example to a raw-card example for consistency.
- Not verified live — this environment has no eBay credentials, so whether all 3 category IDs actually expose the `Graded` aspect and return the expected results is unconfirmed until the next real pipeline run (see Open TODOs).

### 2026-11-03 (evening) — Traffic dashboard reworked to search-only metrics; new-listing hold-back
- Dashboard (commits a9f94d1, d793297, pushed to main): columns now Listing | Price | Qty | CTR | Impressions | Views | Non-Search Views | CTR trend; all search-only (see Traffic Dashboard section for exact definitions). Expanded-row charts ordered CTR, Impressions (search), Views (search); no Non-Search chart. KPI tiles + Worst Performers use the same search numbers. User confirmed the result "looks good". CTR direction clarified with user: views ÷ impressions (their first message wrote it inverted).
- Worst Performers: Lowest Impressions threshold changed ≤25 → **0** search impressions (median search impressions is 5 per 7d; old rule flagged 488/638, new one 138→82 after the hold-back); CTR rule unchanged (0% at ≥50 search impr, 39 listings). Listings that started <24h before the analytics sync are excluded and counted in the caption.
- New column `listing_metadata.start_time` (eBay `ListingDetails.StartTime`, returned by the existing GetMyeBaySelling call; verified live). **Added to production with `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` BEFORE the push** (schema-before-code rule); `generate_dashboard` also writes per-listing `start` and top-level `synced_at` (MAX(last_synced_at)) into `traffic_data.json`.
- Validated tonight's run: 51 tests pass; push-triggered workflow run green; manual full `analytics-ingest.yml` dispatch (run 41757102875) green end to end (sync 699 listings, fetched Nov 3, JSON committed with start filled 699/699). The 7-day backfill found no gaps (all days Oct 27–Nov 2 already complete), so none was needed.
- Gotchas: JSON shape changed (`days` arrays are now `[search impr, search views, non-search views]`) so page + generator + JSON must ship together; MCP `ebay-api` is GET-only and has no user token, so live traffic pulls still go through the repo's own credentials.

### 2026-11-03 — Traffic pipeline resilience + dashboard render performance (one PR)
- Review of the traffic pipeline/dashboard found and fixed: (1) `fetch_analytics._get_missing_dates` treated any date with a single row as complete, so a rate-limited run's partial day (8/6 stored 91 of ~265 rows) was never retried — now a date is re-queued if it has no rows or fewer than 80% of an adjacent day's rows (`_incomplete_dates`); also stopped fetching `yesterday` twice when it was missing. (2) `sync_listings` now refuses to run `_mark_ended` if GetMyeBaySelling returns 0 listings or the count drops >50% vs stored (`_validate_active_count`) — previously a bad empty response would mark everything ended and blank the dashboard. (3) All `requests` calls in the analytics workflow have timeouts; `analytics-ingest.yml` gets `timeout-minutes: 30` and a `concurrency` group. (4) **Push-triggered runs of `analytics-ingest.yml` now skip the two eBay fetch steps** (they only re-run compute + dashboard generation from DB data) so code pushes stop spending the eBay Analytics daily quota; the nightly `workflow_dispatch` still fetches. To exercise a fetch-script change end to end, trigger the workflow manually.
- `compute_metrics` recompute window bounded to 14 days (see pipeline step 5).
- Dashboard (`docs/traffic/index.html`): row metrics memoized per date window, theme colours read once per render instead of per sparkline (`getComputedStyle` calls on load 1,164 → 1), search input debounced 150ms (4 keystrokes: 50,340 → 12 Date constructions), and a red banner when the data is ≥2 days behind so a failed nightly run isn't silently shown as "Yesterday".
- Open from the same review, NOT done (need live API checks via the eBay MCP in a session with credentials): whether stored daily numbers change after first fetch (all-zero-row spikes on 10/22 and 10/30, impressions swings like 23k → 98k), whether `views_total` is comprehensive, whether the Trading API calls have a REST replacement.

### 2026-08-12 — Takehome Calculator: FVF calc moved to Advanced panel, Qty/Price box fix
- Moved the itemized eBay FVF derivation (High tier/Low tier/Flat fee/FVF credit lines) out of the main breakdown and into the Advanced Fee Settings `<details>` panel, next to the rate/threshold inputs that produce them, recapped there with its own "Total eBay Fee" line. Main breakdown keeps just the single Total eBay Fee summary between Gross Receipt and Tax — interpreted from "move the FVF calculator to the Advanced Fee Settings area," flagged in Open TODOs as not yet explicitly confirmed.
- Fixed the Qty input rendering ~1-2px shorter than the Unit Price input — they were built on different box models (Unit Price: padded/bordered wrapper around a borderless input; Qty: a directly padded/bordered input at a different font-size), so their heights only coincidentally nearly matched. Wrapped Qty in a `.qty-input-wrap` mirroring Unit Price's exact structure and gave both wrappers an explicit shared `height: 40px` with center alignment, so they're identical by construction.
- Both changes verified with jsdom (main breakdown no longer contains the relocated lines but the advanced panel's itemized sum matches the main summary exactly; Qty now shares Unit Price's wrapper class) plus a re-run of the FVF/credit math regression. See Open TODOs — no browser available in this environment to pixel-check the box-height fix visually; verification was structural only.

### 2026-08-10 — Takehome Calculator: new subproject built, then substantially reworked same day
- **MVP shipped:** static client-side page comparing equivalent listing price between eBay and Dealernet for the same net takehome (eBay: Same Day/Presale; Dealernet: PayPal/EFT). Spec gathered interactively — fee formulas, tiered-FVF mechanics, tax-in-takehome handling (included in FVF base, subtracted back out before Takehome since it's remitted not kept), Dealernet's flat-fee-on-(price+shipping) structure. Anchor/equivalence model iterated once before shipping: first draft solved all 3 other columns on any price edit, dropping the ask to see one eBay price's two different takehomes side by side; corrected to same-platform-mirrors / other-platform-solves. Verified via a standalone Node script (hand-derived tiered-FVF and boundary-continuity cases) plus a jsdom test of the actual shipped file.
- **Redesign** (user: "looks kinda horrendous") — moved off a generic gray-card look to a ledger/statement treatment: cool paper background, navy ink, cobalt (eBay)/teal (Dealernet) accents, monospace tabular-nums for every number, sharp-cornered cards, red-ink deduction lines. Follow-up trims same round: dropped the anchor/mirror/solved text chips (kept only a border highlight), simplified "Tax (remitted, not kept)" → "Tax", reordered Dealernet left of eBay with Dealernet defaulting as anchor once user named the actual primary workflow (starting from a known Dealernet price, solving for eBay).
- **Reworked into freeform scenario columns** — replaced the fixed 2-platform/2-scenario grid with independent, addable/removable columns cloned from 4 presets via a header "+ Add scenario" button; anchor/mirror/solve logic re-keyed off each column's fee-"family" (eBay-tiered vs Dealernet-flat) instead of a fixed platform grouping so it generalizes to any number of columns per family.
- **Added Unit Price (renamed from Sales Price) + Quantity**, qty scaling into the total fed to the per-family formula; **made every Takehome value a clickable button** that re-anchors on that column without touching any of its other variables (fell out of the existing anchor model almost for free); **added per-field ↻ sync buttons** (Qty, Tax%, Shipping Paid/Cost, List Discount) that copy one column's value for just that field across all live columns, skipping fields that don't exist on the target family.
- **Layout/decluttering pass:** promoted Takehome + the fee breakdown to sit directly under Unit Price/Qty (was buried after all variables); collapsed eBay's rarely-tweaked fields (FVF Rate, Tier Threshold, Low Tier Rate, Flat Fee) into a closed-by-default `<details>` reusing the Market Monitor dashboard's exact disclosure idiom; reordered fields so the ones shared between families (Tax/Shipping Paid/Shipping Cost) land on the same row across every column, pushing eBay-only List Discount to a trailing row; converted the two remaining inline field notes to hover-tooltip "ⓘ" icons since an always-visible note on one family's field but not the other's was silently throwing off row alignment even after reordering. Discovered and fixed a second, non-obvious alignment cause: Dealernet's shorter breakdown block was pushing the variable rows below it to a different height than eBay's, regardless of field order — added `syncBreakdownHeights()` to force all breakdown blocks to the tallest one, re-run after every recompute and on resize.
- **Added "Total eBay Fee" summary line** and conditional "List discount"/"Shipping paid by buyer" breakdown lines (shown only when non-zero), so both were previously baked silently into Gross Receipt with no line item explaining them.
- No backend/data pipeline for this subproject — pure static HTML/CSS/JS, all math + a generic bisection solver inline in `docs/takehome-calculator/index.html`'s `<script>` block, no `.py` source directory.
- Verification pattern used throughout every round: a Node script re-deriving hand-calculated values straight from the extracted math functions, plus a jsdom test actually running the shipped `<script>` and driving it through whatever interaction changed (typing, clicking, add/remove column) — caught at least one real arithmetic-adjacent bug this way (a test's own hand-calc omitting the tax-inflates-the-tier-base rule, not a code defect — traced and fixed the test).

### 2026-08-08 to 2026-08-09 — Mobile optimization pass and dual-impressions display
- Traffic Analytics: mobile pass on the traffic dashboard, prompted by user stating they view it on mobile >50% of the time. Found and fixed, in order as each was reported: (1) sticky first column at desktop's 340px width consuming the whole phone screen — capped at 128px under a new `@media (max-width:640px)` breakpoint, also added responsive stacking for the KPI row and detail-charts grid, a real horizontal-scroll fix for the Worst Performers mini-tables (they only had vertical overflow, columns were squeezing instead of scrolling), swipe-hint text, and touch support for chart tooltips; (2) detail charts rendering oversized and freezing page scroll — root cause was two-fold: `height:auto`-from-`viewBox` is inconsistent on mobile browsers, and the `touchmove` handler's `preventDefault()` (added for drag-scrub) blocked scrolling across whatever the oversized hit-area covered; fixed by sizing the chart wrapper via `aspect-ratio` instead and dropping `preventDefault()` from touch handling entirely; (3) even after that, charts were still ~2x too tall — the detail panel is a colspan cell inside the same `<table>` as the main rows (`min-width:760px` for 7 columns), so it was inheriting that width on a 375px screen; fixed with `position:sticky; left:0; width:calc(100vw - 24px)` on `.detail-panel`, scoped to mobile. All three fixes and the reasoning are in Constraints so this doesn't get re-broken.
- Traffic Analytics: user requested a systematic review after the first sticky-column fix ("this seems like a pretty simple thing that should be checked... review the rest of the dashboard") — swept the whole file for other fixed-pixel-width risks; found and fixed the detail-chart sizing bug above and added defensive `min-width:0` to `.chart-card`/`.kpi-tile` (CSS Grid items default to min-content sizing, which silently refuses to shrink below content size and can overflow the grid track).
- Traffic Analytics: added dual-impressions display — Impressions column now shows `narrow|all-sources` for both value and delta (e.g. `1,491|20,000` / `▼1%|▲2%`) instead of all-sources alone, maximizing information density without a second column. Mocked in the Artifact first with real narrow-impressions data pulled from Supabase (confirmed the narrow metric's history goes back further than all-sources' 7/31 start, a nice side benefit), then ported to production including `generate_dashboard.py` (now selects `impressions_search_and_store` too). User asked to drop the header's hover-tooltip definition of narrow/all-sources ("I get it") — kept the compact `(Narrow|All)` label, removed the `title` attribute.
- Confirmed a recurring but harmless pattern: the automated pipeline (or another session's) `chore: ... snapshot` commits to `docs/traffic/traffic_data.json` land on origin between local edits and push, essentially every time. Resolution is always the same — rebase, regenerate the JSON fresh via `generate_dashboard.py` rather than attempting to merge the blob, `git add`, continue.

### 2026-08-07 to 2026-08-08 — Traffic Dashboard built, shipped, and pagination bug found/fixed; daily email deprecated
- Traffic Analytics: designed and shipped the all-listing Traffic Dashboard (GitHub Pages, `docs/traffic/`) — mockup iterated live as a Claude Artifact first (URL kept stable across ~15 rounds of feedback), then ported to production once approved. Same fetch-script → JSON → GHA-commit → Pages pattern as Market Monitor.
- Traffic Analytics: added `quantity`, `quantity_sold`, `category_id`, `category_name` to `listing_metadata` — quantity comes free from the existing `GetMyeBaySelling` call (was fetched but never parsed/stored); category requires a separate `GetItem` call per listing (confirmed `GetMyeBaySelling` cannot return `PrimaryCategory` even with `OutputSelector`), so `sync_listings.py` now backfills it incrementally — one `GetItem` call per listing only the first time it's seen, not nightly for everyone, since category essentially never changes after publish. One-time backfill for all 445 listings done via a live batch pull, reusing the same data for both the mockup and the real DB.
- Traffic Analytics: **major bug found and fixed — eBay's `traffic_report` endpoint does not honor `offset` for `dimension=LISTING`.** Confirmed live: `offset=0` and `offset=200` returned byte-identical results, and the point where pages went empty shifted between back-to-back identical calls. This meant `fetch_analytics.py` had been silently re-fetching the same ~200 listings every night since the pipeline was built, while the rest (192-200 of 457 active listings, ~40%) got zero data — not reported-as-zero, just never fetched, which read as "no traffic" in the dashboard/email. Root cause found via a forked subagent (`/subtask`) that spot-checked 5 "zero impression" listings against the live API and found real nonzero traffic. Fix: rewrote `_fetch_window`/`fetch_and_store` to query via the `listing_ids` filter (max 200 per call, confirmed via error 50028) using our own known active listing_ids, instead of unfiltered `dimension=LISTING` + broken offset pagination. Verified 445/445 coverage post-fix (was ~200). See Constraints for the permanent gotcha.
- Traffic Analytics: backfilled the last 14 days with the corrected fetch logic (user explicitly capped scope at 14 days, not the full 30-day catch-up window — "it's fine if we're missing some data"). 13 of 14 days reached full coverage; 8/6 stayed partial after hitting the API's daily rate limit mid-backfill, left for a later on-request retry.
- Traffic Analytics: added a "Worst Performers" section (built by a forked subagent) — Lowest Impressions (≤25 over trailing 7d) and Lowest CTR (0% at ≥50 impressions, chosen after a flat percentage cutoff proved too loose against this catalog's low CTR distribution), both sortable on every column, both explicitly excluding listings with zero data-points in the window rather than mislabeling the pagination bug's victims as genuine zero-traffic listings.
- Traffic Analytics: fixed a real cross-environment bug in the detail-chart tooltips — the shared tooltip `<div>` wasn't a descendant of any chart's own container, so its `position:fixed`-computed-from-viewport-coordinates math broke specifically when rendered inside the Claude Artifact viewer (which applies a transform to an ancestor, redefining the containing block for fixed/absolute descendants — a general CSS gotcha, not Artifact-specific in cause). Fixed by giving each chart its own tooltip nested in its own `position:relative` container with purely local coordinates, which can't be affected by anything happening outside that box.
- Traffic Analytics: **daily email deprecated** — user decided the GitHub Pages dashboard fully replaces it ("just as easy for me to visit the github dashboard"). Deleted `traffic_analytics/send_daily_report.py` and `traffic_analytics/report_listings.json` (orphaned, only ever used by the deleted script); removed the "Send daily report" step from `analytics-ingest.yml`.
- Traffic Analytics: numerous dashboard UI iterations from user feedback — KPI row restructured multiple times (Sales $/Units/Orders each with own delta; Active Listings + Inventory Value merged into one tile; Views tile expanded to Impressions/Views/CTR side by side), value+delta stacked and right-aligned for scannability, Sales deltas switched from percentage to absolute $/unit change, KPI row kept at 3 columns instead of collapsing to 1 at narrow widths, delta arrow+percentage kept on one line via `white-space:nowrap`, default sort changed to Views descending, default date preset changed to 1D, jump-to-Worst-Performers button added.
- Every production push in this session hit the same pattern at least twice: the automated pipeline (or another session) committed a fresh `docs/traffic/traffic_data.json` snapshot between local edits and push — resolved each time by rebasing and regenerating the JSON fresh rather than attempting to merge the blob.

### 2026-08-07 — Adjustments feature design
- P&L: diagnosed how cancelled/refunded eBay sales are currently handled: cancelled orders stay in `orders_raw` → show in Sales tab as positive revenue; REFUND transactions land in `order_fees` → appear in Ad Fees tab as category "Other" → excluded from all P&L formulas. Net: refunded sales overstate profit.
- P&L: designed new "Adjustments" feature. Scope: REFUND (buyer refunds), CREDIT (eBay credits incl. shipping label refunds), ADJUSTMENT (eBay misc), ADJUSTMENT_MANUAL (manual entries), SHIPPING_LABEL+CREDIT (currently mis-categorized as Shipping, inflating shipping_cost). Design decisions:
  - `booking_entry` added as col J to Ad Fees tab — needed to sign the P&L formula
  - `adjustments` = SUMIFS(category="Adjustment" AND booking_entry="CREDIT") − SUMIFS(...="DEBIT") per group — signed: positive = net credit, negative = net cost
  - profit = net_payout − costs − ad_fees − shipping_cost + adjustments
  - New Entries `type = adjustment` → ADJUSTMENT_MANUAL DEBIT into `order_fees`, record_id = ADJ-{hex16}
  - SHIPPING_LABEL CREDIT moves from "Shipping" to "Adjustment" (bug fix)
- Implementation not started — plan captured in CLAUDE.md and next.md

### 2026-07-31 (continued) — Switch CTR/Ord-1k denominator to the comprehensive impressions number
- Traffic Analytics: user decision — `impressions_all_sources` (eBay `TOTAL_IMPRESSION_TOTAL`) is "the impressions metric that matters"; switched `compute_metrics.py`'s `ctr_calculated` and `units_per_1k_impr`, plus `send_daily_report.py`'s Impressions/CTR/Ord-1k rows, from `impressions_search_and_store` to `impressions_all_sources`
- Traffic Analytics: `impressions_search_and_store` remains fetched/stored (unchanged) but no longer feeds any derived metric
- Traffic Analytics: flagged but did not yet act on — `impressions_all_sources` has no history before 2026-07-31, so DoD/WoW % comparisons for CTR and Ord-1k will show blank in the email until the comparison window ages past that date or a manual backfill is run; added as `next.md` item 13
- Traffic Analytics: separately flagged (not yet investigated) — `views_total` (`LISTING_VIEWS_TOTAL`) follows the same `LISTING_*_TOTAL` naming pattern that turned out to underreport for impressions; not verified against Seller Hub or against the sum of its own 5 source-breakdown columns
- Migration for this run confirmed applied to Supabase before push; push-triggered `analytics-ingest.yml` run (id 30597459145) completed successfully

### 2026-07-31 — Fetch `TOTAL_IMPRESSION_TOTAL`, rename the two "total impressions" columns
- Traffic Analytics: added `TOTAL_IMPRESSION_TOTAL` to the metrics pulled in `fetch_analytics.py` — this is the eBay metric confirmed 2026-07-29 to match the Seller Hub traffic page (4-9x higher than what was previously stored)
- Traffic Analytics: renamed `listing_metrics_raw.impressions_total` → `impressions_search_and_store` (still eBay's `LISTING_IMPRESSION_TOTAL` — search-results-page + store only; renamed because calling it "total" next to the new, actually-comprehensive column was confusing)
- Traffic Analytics: added `listing_metrics_raw.impressions_all_sources` (eBay's `TOTAL_IMPRESSION_TOTAL` — every placement, matches Seller Hub)
- Traffic Analytics: updated `compute_metrics.py` (`ctr_calculated`, `units_per_1k_impr`) and `send_daily_report.py` to reference `impressions_search_and_store` — same underlying numbers as before, rename only; nothing was switched to use `impressions_all_sources` yet, that's a separate open decision (see TODOs)
- Traffic Analytics: updated `dashboard/app.py` (legacy/unused) and `db/schema.sql` to match, same as the prior CTR rename's precedent
- **Migration required before this branch's code touches the live DB** (not yet run — no DB write access from the dev session this was written in):
  ```sql
  ALTER TABLE listing_metrics_raw RENAME COLUMN impressions_total TO impressions_search_and_store;
  ALTER TABLE listing_metrics_raw ADD COLUMN impressions_all_sources INTEGER;
  COMMENT ON COLUMN listing_metrics_raw.impressions_search_and_store IS 'eBay LISTING_IMPRESSION_TOTAL: search-results-page + store impressions ONLY, despite the misleading eBay metric name';
  COMMENT ON COLUMN listing_metrics_raw.impressions_all_sources IS 'eBay TOTAL_IMPRESSION_TOTAL: all placements (search, store, promoted, off-eBay, etc.) — matches Seller Hub traffic page';
  ```
  Run this against Supabase (SQL editor or psql) before merging to `main` / before this branch's push-triggered `analytics-ingest.yml` run touches `listing_metrics_raw` — otherwise it's the same `UndefinedColumn` crash class as the 2026-07-29→30 outage.

### 2026-07-29 to 2026-07-30 — CTR/impressions investigation, pipeline outage, and recovery
- Traffic Analytics: user working through an external assignment needing Impressions/Clicks/CTR for 3 specific listings (287468232189, 287482256093, 287461336640) — not part of `report_listings.json`, ad-hoc pulls only
- Traffic Analytics: diagnosed why stored `ctr` looked inconsistent with impressions/views totals — it's eBay's own `CLICK_THROUGH_RATE` metric, scoped to search-results-page traffic only, not derived from `impressions_total`/`views_total`. Confirmed by reproducing it exactly from `views_search / impressions_search`.
- Traffic Analytics: renamed `listing_metrics_raw.ctr` and `listing_metrics_computed.ctr` → `ctr_ebay_search_page`; added new `listing_metrics_computed.ctr_calculated` (`views_total/impressions_total`); added `COMMENT ON COLUMN` documentation in Postgres; updated `fetch_analytics.py`, `compute_metrics.py`, `dashboard/app.py` (legacy/unused) to match; backfilled all 8,539 historical computed rows
- Traffic Analytics: separately diagnosed why our impressions numbers don't match the user's eBay Seller Hub traffic page — `LISTING_IMPRESSION_TOTAL` (what we store) explicitly excludes non-search/non-store impressions per eBay's own docs; `TOTAL_IMPRESSION_TOTAL` is the one that matches Seller Hub, confirmed 4-9x higher live. Not yet added to the pipeline — user wants to decide the approach later (see Traffic Analytics TODOs)
- **Incident:** the `ctr` rename above was made locally but not pushed; the deployed `analytics-ingest.yml` job crashed the next two mornings (`UndefinedColumn: ctr does not exist`), which cascaded into `pl-ingest.yml` being skipped (shows as "skipped" not "failed" — easy to miss). Diagnosed via a background subagent, backfilled `orders_raw`/`order_fees`/P&L sheet manually, then the fix was committed (isolated to the 2 affected files, not `git add -A` — repo has ongoing unrelated WIP) and pushed. Added a Constraints-section gotcha so this class of failure doesn't recur.
- Traffic Analytics: hit a sustained 429 on eBay's `traffic_report` API from heavy unfiltered diagnostic pulls; behaved like a daily quota (didn't clear after 45 min, cleared overnight). Switched all further ad-hoc pulls to the `listing_ids:{...}` filter (single targeted call per date, no pagination) — worked cleanly with zero further rate-limit errors.

### 2026-07-30 — Pokemon publisher aspect fix
- Fixed `_build_aspects` in `pokemon-publisher/publish.py`: `Character` column was mapped to eBay aspect `"Character Family"` — corrected to `"Character"`

### 2026-07-27 — REPRICE feature (sheet-driven price/quantity updates)
- Added REPRICE path to both publishers: set Status=`REPRICE` on a published row to push price/quantity update via `bulkUpdatePriceQuantity` API
- New functions in `ebay_api.py`: `get_offer_for_sku()` (fast path, SKU known), `build_listing_offer_map()` (legacy path, scans all inventory items + offer lookups, stops early once all requested listing IDs found), `bulk_update_price_quantity()` (up to 25 per call)
- `read_reprice()` added to both `sheets.py` — returns `(reprice_rows, ambiguous_rows)`; ambiguous = has Listing ID with unexpected Status (not blank/published/REPRICE/error:*)
- `write_result()` updated in both sheets.py: added optional `sku=""` param; writes SKU column when provided (`COL_SKU=2` sports, `COL_SKU=11` Pokemon); going forward SKU stored in sheet at publish time and on first reprice
- Both `publish.py` restructured: reads pending + reprice rows together; photo folder now optional (skips new-listing path if blank); single confirm covers both new listings and reprice in same run; progress display during legacy offer map build
- Root `publish.py`: photo folder prompt updated to indicate it's optional for reprice-only runs
- Key discovery: `GET /sell/inventory/v1/offer` requires `sku` param (returns 400 error 25707 without it) — can't list all offers. `GET /sell/inventory/v1/inventory_item` works without params and returns all SKUs
- All 129 sports + 74 Pokemon legacy rows have blank SKU (never written at publish time) — first reprice triggers full scan; SKU cached in sheet for fast future reprices
- Trading API migration was evaluated (full plan written) but user chose additive reprice approach instead; plan abandoned

### 2026-07-27 — Pokemon Publisher + unified entry point
- Built `pokemon-publisher/` — category 183454, TCG condition terminology (Lightly Played/Moderately Played/Heavily Played → 400015/400016/400017), aspects: Game, Language, Character Family, Card Number, Rarity, Finish, Set, Graded=No
- Added `condition_map` param to `ebay_api.create_and_publish()` (backward compatible) so both publishers share one API layer with different condition terminology
- Created `publish.py` at repo root — unified entry point; asks `Card type [sports/tcg]:` and `Photo folder path:`, routes to correct publisher via `importlib`
- Pokemon sheet: `POKEMON_SHEET_ID` in `.env`, tab `pokemon_draft`, 23 columns; `COL_LISTING_ID=22`, `COL_STATUS=23`
- SKU column added to Pokemon template (between Condition and Quantity); custom SKU used if present, auto-generated otherwise
- All same validations confirmed present in both publishers (photo count, title length, required fields, fee check, shipping policy, proceed confirmation)
- Created `listing-publishers-summary.txt` — full technical summary for external LLM review
- **Discovered: Inventory API listings cannot be edited via eBay mobile app** — "inventory managed" state. Decision pending on whether to switch to Trading API.

### 2026-07-25 — Listings Publisher: condition fix + new aspects + fee check
- Fixed core condition bug: category 261328 only accepts conditionId 4000 (Ungraded). `USED_VERY_GOOD` is the ConditionEnum that maps to ID 4000 — used as a constant for ALL ungraded cards. conditionDescriptor `40001` (REQUIRED) carries the actual grade. Confirmed via `GET /sell/metadata/v1/marketplace/EBAY_US/get_item_condition_policies`.
- Added `Parallel/Variety` column to sheet template (col 11, between Features and Condition) → `COL_LISTING_ID` 23→24, `COL_STATUS` 24→25; mapped to `Parallel/Variety` aspect
- Added `League` aspect auto-populated from Sport: Baseball→"Major League Baseball (MLB)", Football→"National Football League (NFL)", Basketball→"National Basketball Association (NBA)"
- Added fee check via `get_listing_fees` API before publish; `ListingFee` + `InsertionFee` silently ignored (confirmed via 500+ finance transactions: zero such charges ever billed — store subscription covers them); any other non-zero fee shows a confirmation prompt
- Fixed Google Sheets 429 rate limit: `write_result` changed from 2× `update_cell` to 1× `batch_update`
- Removed debug print from `ebay_api.py`
- **130+ listings successfully published**

**Ruled out (condition field):**
- `"4000"` string → error 2004 "Could not serialize field [condition]" — not a valid ConditionEnum
- `USED_EXCELLENT` (ID 3000) → error 25059 "condition 3000 not valid for category 261328"
- Per-grade ConditionEnum mapping (USED_EXCELLENT for NM, USED_GOOD for VG, etc.) — wrong; only ID 4000 is valid for ungraded in this category

### 2026-07-22 — eBay purchases import: weekly → daily
- P&L: found root cause of "purchases not updating daily" complaint — `fetch_ebay_purchases.py` (populates `import_queue`, source of the Purchases tab) ran on its own separate `ebay-purchases.yml` workflow scheduled **weekly (Mondays only)**, not as part of the daily `analytics-ingest.yml` pipeline that Sales/Fees use. P&L sync itself is daily, but had nothing new to sync between Mondays.
- P&L: changed `ebay-purchases.yml` cron from `0 10 * * 1` (Mondays) to `0 10 * * *` (daily), same 10:00 UTC / 3am PT slot as the analytics pipeline; workflow renamed "eBay purchase import (daily)"
- P&L: 14-day lookback window in `fetch_ebay_purchases.py` left unchanged — safe for daily runs since inserts dedup via `ON CONFLICT DO NOTHING` on `(ebay_item_id, transaction_id)`
- P&L: documented actual eBay-purchases fetch cadence in CLAUDE.md (previously undocumented / implied daily incorrectly)
- P&L: triggered a manual `workflow_dispatch` run to backfill the missing 7/21 purchase immediately

### 2026-07-15 to 2026-07-17 — Market Monitor on-demand sold comps refresh

**On-demand sold comps refresh (completed):**
- Deprecated weekly Sunday cron in `market-sold.yml` (removed `schedule:` block entirely)
- Added `workflow_dispatch.inputs.query_ids` (comma-separated query IDs, empty = all) and `concurrency: group: market-data`
- `fetch_sold.py`: reads `FETCH_QUERY_IDS` env var; filters queries list when set
- Dashboard: "↻ Refresh Comps" button in top-right header → modal with per-query checkboxes (All/None toggles), fine-grained PAT input (saved to `localStorage`), 5-step progress UI (Dispatch → Fetch → Update → Save → Refresh page); polls `market_data.json?t=<cachebust>` until `generated_at` changes, then auto-re-renders entire dashboard in place
- Fine-grained PAT requires **Actions: write** on `Pacificcards/ebay-tools` only — do NOT use a classic PAT (requires full `repo` scope, too broad for a public GitHub Pages site)
- Dedup already handled by `UNIQUE(query_id, item_id)` + `ON CONFLICT DO UPDATE`; no MAX(ended_at) watermark needed

### 2026-07-07 to 2026-07-15 — P&L restructure + Market Monitor sold comps visualization

**P&L restructure (completed):**
- Sales tab: added `listing_id` column between `ebay_order_id` and `group` — now 10 cols; `group` shifted from col H → col I
- Ad Fees tab: added `category` column (col I, auto-computed, not editable): NON_SALE_CHARGE→"Ad Fee", SHIPPING_LABEL/SHIPPING_MANUAL→"Shipping", else→"Other"
- Ad Fees group auto-assignment via SQL COALESCE: SHIPPING_LABEL rows use matching order via `order_id`; NON_SALE_CHARGE rows use matching order via `listing_id`; persisted to DB on next sync
- P&L by Group restructured from 5→6 cols: `group | net_payout | costs | ad_fees | shipping_cost | profit`; SUMIFS for ad_fees/shipping_cost use BYROW+LAMBDA (ARRAYFORMULA+SUMIFS only produces one row on array criteria)
- New Entries: added `type = shipping` → inserts into `order_fees` as SHIPPING_MANUAL (DEBIT); record_id stamped as `SHIP-{hex16}`; deletion via "mark"+"delet" status removes from `order_fees`
- 30 tests passing

**Market Monitor sold comps chart (completed):**
- Price chart redesigned as mixed chart: green filled line (active median) + purple scatter dots (individual sales from `sold_trends`) + dashed purple line (daily sold median) + light purple bars on secondary right y-axis (daily sold count)
- Chart title: "Median Price ($)" → "Active vs. Sold Prices ($)"
- Drilldown: collapsible Sold Comps table (below Price Distribution); shows Date, Title (eBay link), Condition, Sale, Shipping, Total for each sold listing in last 30 days
- Overview QOL: product names clickable → jumps to Trend Analysis with query selected; sort arrows no longer wrap to own line (last word + arrow in nowrap span)
- `generate_dashboard.py`: added `sold_trends` (daily medians + price arrays) and `sold_items` (full per-listing detail) to market_data.json; total JSON size ~1.1MB
- Design decision: used daily time-series (not flat 30-day reference line) because density check showed 1–20 sales/day per query — sufficient for a meaningful trend

### 2026-07-02 — Sold comps integration (sold-comps.com → Market Monitor)
- Built `market_monitor/fetch_sold.py` — weekly fetcher calling sold-comps.com `/v1/scrape`; uses `q["query"]` (eBay exclusion syntax passed verbatim by API); applies `_LOT_RE` client-side; upserts into `market_sold_items`
- `market_monitor/generate_dashboard.py` — added 30-day sold comps query (total_price percentiles); wrapped in try/except so daily dashboard generation doesn't break if table is absent
- `docs/market/index.html` — Overview table expanded to 11 columns: added "Sold (30d)" (true sold count) and "Comps Median" (median total_price); "sold comps as of [date]" freshness note
- `.github/workflows/market-sold.yml` — new weekly workflow; runs fetch_sold then generate_dashboard then commits JSON
- `market_sold_items` table created in Supabase; `SOLD_COMPS_API_KEY` secret added to Pacificcards org
- First run 2026-07-02: 1,748 sold listings upserted; 0 listings for Topps Tier One (new/unreleased product, expected)
- Bug fixes shipped in same session (from prior summary): UTC→PT date fix in `fetch_orders.py` and `send_daily_report.py`; `_parse_date()` graceful handling in `sheets.py`; `new_count` re-run immunity via `first_seen` in `generate_dashboard.py`; `batch_update` fix for P&L 429 rate limit

### 2026-06-27 (session 3) — Market Monitor dashboard + pipeline hardening
- Dashboard: Pacific Cards Co. favicon added (`docs/market/favicon.png`)
- Dashboard: Overview table fully sortable (all 9 columns incl. new Type column); collapsible Sold Yesterday / Active BIN / Active Auctions sections
- Dashboard: Sold Yesterday titles are now clickable eBay links
- Dashboard: Active Auctions sortable by current bid or time remaining; null end_time respects sort direction
- Dashboard: histogram fixed $5 bins with edge-case guard (all prices identical)
- Dashboard: `sortArrow()` extracted to module-level (was duplicated in 3 places)
- Schema: added `presale_date DATE`, `release_date DATE`, `type TEXT` to `market_snapshots`; `url` field now included in `gone_items` JSON
- Pipeline: replaced `CATEGORY_ID_MAP` (plain-English name resolution) with `CategoryID` column in sheet (numeric, user-managed VLOOKUP formula); `Category` column still exists in sheet but is not read by code
- Pipeline: added `Type`, `Presale Date`, `Release Date` columns to sheet + DB + JSON
- Pipeline: `_LOT_RE` extended with `\bbooster\s+box\s+case\b` and `\((?:[2-9]|\d{2,})\)` (fixed: was `\([2-9]\d*\)` which missed (10)–(19))
- Pipeline: `_upsert_snapshot` param `type` renamed to `query_type` to avoid shadowing builtin
- Pipeline: `generate_dashboard.py` metadata query changed from `MAX(type/msrp/dates)` to `DISTINCT ON (query_id) ORDER BY date DESC` — always returns most recent values
- Pipeline: GHA schedule migrated from cron-job.org to native `schedule: cron: '0 11 * * *'`

### 2026-06-27 (session 2) — Market Monitor dashboard visualization
- Dashboard: replaced "New Listings Today" table with full sortable BIN listings table (sort by title or price, default price asc)
- Dashboard: added Active Auctions table (title, current bid, time remaining as of data pull)
- Dashboard: moved "Sold Yesterday" above BIN listings table
- Dashboard: added `<hr>` separator between Overview table (all queries) and Trend Analysis section (query-specific)
- Dashboard: overview table — removed listing count "vs Yesterday %" (redundant with New/Sold counts); added "New Median" (median price of new BIN listings today) and "Sold Median" (median price of gone BIN listings) columns
- Dashboard: retitled price histogram to "Price Distribution — BIN Listings"
- Backend: `listener/ebay.py` — added `end_time` field from `itemEndDate` in `_parse_items()`
- Backend: `fetch_market.py` — added `end_time` to `market_snapshot_items` upsert
- Backend: `generate_dashboard.py` — added `bin_listings`, `auction_listings`, `fetched_at`, `new_medians`, `gone_medians` to JSON output; removed `new_items`; `prices` dict now derived from `bin_listings`
- DB: added `end_time TIMESTAMPTZ NULL` column to `market_snapshot_items` via `ADD COLUMN IF NOT EXISTS`
- Regenerated `market_data.json` locally (731 BIN + 835 auction listings across 7 queries) and pushed so dashboard shows data immediately without waiting for pipeline

### 2026-06-27 — P&L delete workflow
- P&L: added `record_id` column (col 9) to New Entries tab; stamped on every insert — `MANUAL-{hex}` for sales, numeric `import_queue.id` for purchases
- P&L: backfilled record_ids for all previously-synced rows using batch gspread `ws.batch_update()` (per-cell `update_cell()` loop was hitting 429 quota)
- P&L: deletion trigger: any status containing "mark" + "delet" (case-insensitive, handles "Mark For Deletion", "Marked for Deletion", etc.) → hard DELETE from DB + stamp "Deleted {date}"
  - Sales: `DELETE FROM orders_raw WHERE order_id = %s AND order_id LIKE 'MANUAL-%%'`
  - Purchases: `DELETE FROM import_queue WHERE id = %s AND source = 'manual'`
  - Scope: only manual entries (record_id required; rows without one get a ✗ stamp instead)
- P&L: resolved Cooper Flagg PP ambiguity — 3 distinct purchases ($5.71, $7.36, $7.89); backfill loose-matched two rows to the same DB record; manually inserted ids 347 ($5.71) and 348 ($7.36), updated sheet
- P&L: re-synced Gemini Plan rows (rows 137/138/139) — were future-dated and mis-stamped "✓ Synced"; user updated dates, cleared status, re-synced as ids 349, 350, 351
- P&L: deleted "Yamamoto Grading" (row 218, record_id=337) — confirmed hard-deleted; purchase count went from 303 → 302
- P&L: 28 tests passing (6 new tests in `TestNewEntriesRecordId` class)
- P&L: `_ensure_new_entries_tab` updated to append missing header columns to existing tab (previously only added headers on new tab creation)

### 2026-06-26 (session 3) — Market Monitor bugs
- Market Monitor: fixed 3 dashboard bugs reported by user:
  1. **Price histogram was including auction prices** — `generate_dashboard.py` prices query now has `AND buying_format = 'FIXED_PRICE'`; auction bids (including $0.99 case break spots) no longer appear in the distribution
  2. **UTC/PT date mismatch** — `generate_dashboard.py` replaced `date.today()` with `max(date) from market_snapshots`; pipeline runs at 10:30 UTC (still previous calendar day in PT), so local clock was targeting the wrong date and returning nearly empty item/price data
  3. **Deactivated queries showing in dashboard** — queries list now filtered to only query_ids present in the most recent snapshot date; historical rows for deactivated queries no longer appear
- Market Monitor: replaced eBay Taxonomy API name→ID lookup with hardcoded `CATEGORY_ID_MAP` in `sheets.py`; Taxonomy API was returning wrong IDs (e.g. 183438 = "Card Toploaders" instead of sealed boxes). Sheet Category column now accepts plain-English names from the map, or numeric IDs directly.
- Market Monitor: confirmed that adding category 261332 ("Sealed Trading Card Boxes") to Inception row reduced results from 245 → 144; the 101 excluded items were case break spot auctions (TEAM BREAK / $1 Auctions)
- All changes committed, pushed, and validated via manual GHA run

### 2026-06-26 (session 2)
- P&L: ran full code review (8 findings); fixed 5 of 8 in previous session + this session
- P&L: `save_sale_groups`, `save_purchase_groups`, `save_ad_fee_groups` now use `execute_values` bulk UPDATE instead of per-row loops — 3 SQL statements instead of ~2,000 per sync
- P&L: `fetch_sales`, `fetch_purchases`, `fetch_ad_fees`, and all 3 save functions now share one DB connection per sync run (was 6 separate opens/closes)
- P&L: `fetch_sales(conn)`, `fetch_purchases(conn)`, `fetch_ad_fees(conn)` take explicit `conn` param — tests updated to pass mock conn directly (no more `patch.object` needed)
- Market Monitor: `_count_new()` deleted — replaced with `len(today_ids - yesterday_ids)` from sets already in memory; note: counts "new since yesterday" not "first ever seen" (minor semantic difference, acceptable for supply monitoring)
- Market Monitor: `conn = get_connection()` moved before the query loop — 1 connection for all queries instead of N
- Market Monitor: `print(f"→ new=...")` moved inside try block — was outside, would `UnboundLocalError` on DB failure
- All 22 tests pass after updates
- Fixed eBay purchases workflow — module path was `analytics.fetch_ebay_purchases` (module doesn't exist); corrected to `traffic_analytics.fetch_ebay_purchases`; 8 purchases captured on first successful run
- Fixed group corruption on June 22–24 orders — corrupted `group_name` values matched `SPLIT_PART(order_id, '_', 1)`; cleared 7 rows and re-synced
- Unfixed review findings (deferred): #3 `_count_new` already removed; #4 was the per-query connection (now fixed); remaining unfixed: none from original 8 except the listing-level refactor which is tracked separately

### 2026-06-25 / 2026-06-26
- Traffic Analytics: fixed two bugs in daily email orders/qty reporting:
  1. `listing_metrics_raw.orders` stores eBay's `TRANSACTION` metric (units sold, not distinct orders) — 1 order for qty 3 reported as 3 orders. Fixed by sourcing orders from `orders_raw` using `COUNT(DISTINCT SPLIT_PART(order_id, '_', 1))`
  2. Date mismatch: `listing_metrics_raw` uses eBay's PT reporting date; `orders_raw.order_date` is UTC — caused qty to appear on a different day than orders. Fixed by sourcing both metrics from `orders_raw`. Same `COUNT(*)` → `COUNT(DISTINCT ...)` fix applied to `compute_metrics.py`
- Market Monitor: built complete new subproject — `market_monitor/` with `fetch_market.py`, `generate_dashboard.py`, `sheets.py`; `docs/market/index.html` static dashboard; `market-monitor.yml` workflow; two new DB tables; `search_all_listings()` + `get_category_id()` added to `listener/ebay.py`
- Market Monitor: category column changed from "Category ID" (user enters ID) to "Category" (user enters name); code resolves name → ID via eBay Taxonomy API (`get_category_id()` in `listener/ebay.py`), cached per run
- Market Monitor: Google Sheet named `pcc_sealed_monitor` (opened by ID, not name — name is just for user reference)
- All changes committed and pushed (commits 2cdd28f, b33926d, f45f11a)

### 2026-06-24
- P&L: added `ebay_order_id` and `shipping_cost` to Sales tab; shipping cost joins via `SPLIT_PART` on order_id, proportionally split for multi-line orders
- P&L: added `order_id`, `listing_id`, `title` columns to Ad Fees tab (derived from `order_fees` + `orders_raw` + `listing_metadata` via CTE)
- P&L: fixed group preservation bug — `write_sales_tab` had stale index for group column (was reading index 5 after schema change moved group to index 7, causing ebay_order_id to be written as group value); both `_read_sale_groups` and `write_sales_tab`'s internal preservation block now handle old 6-col and new 8-col schemas
- P&L: fixed gspread 6.x deprecation — all `ws.update()` calls now pass values before range_name
- P&L: fixed missing Ad Fees header row and stale user columns — root cause was gspread not clearing beyond its tracked range; fix: explicit `'A1'` range on all update calls
- P&L: eBay label transactions can have same-day reporting delay (order 14-14798-26564 purchased June 24, not in morning pipeline run; resolved by manual `fetch_finances` re-run)
- P&L: all changes committed and pushed (commits 553713d, f39798f, 5a510b1)
- Backlog: added traffic report orders/qty bug (1 order qty 3 → reported as 3 orders qty 0, seen 2026-06-23)
- Backlog: added active listings counter stub (new listener subproject, details TBD)

### 2026-06-23
- P&L: confirmed shipping label costs (SHIPPING_LABEL) ARE attributable to orders — join via `SPLIT_PART(order_id, '_', 1)`; 591 orders matched, $1,377 in attributable shipping
- P&L: confirmed ad spend (NON_SALE_CHARGE) is NOT attributable to orders — no order_id in eBay API response; listing_id only (333/336 rows), $2,132 total
- P&L: designed listing-level hierarchy (Group > Listing > Order) — group assignment moves to listing level via new `listing_groups` table; full spec written in CLAUDE.md
- P&L: ruled out anchoring to `listing_metadata` (only 79 of 243 order listing_ids present — started May 23); confirmed `orders_raw.title` has complete title coverage for all 243 listing_ids
- P&L: implementation not started — user paused to think; will revisit

### 2026-06-22
- P&L: added manual sales support — New Entries `type = sale` routes to `orders_raw` (Sales tab); `type = purchase` or blank routes to `import_queue` (Purchases tab)
- P&L: invalid type values now stamp `✗ Invalid type: '...'` in status column instead of silently defaulting to purchase
- P&L: manual sales show gross_sale blank, net_payout = entered amount
- P&L: fixed group assignment for Sales tab — `fetch_sales()` now returns `group_name` from DB (was hardcoded `''`); `write_sales_tab()` preserves DB group on first sync (same pattern as Purchases)
- P&L: all changes committed and pushed (commit eb3a67f)
- Traffic Analytics: removed GitHub Actions schedule cron — was unreliable (delayed or skipped); replaced with cron-job.org workflow_dispatch at 10:00 UTC (3am PT)
- Traffic Analytics: email send step now skipped on push triggers (`if: github.event_name != 'push'`) — code pushes run the data pipeline but do not fire the email
- Traffic Analytics: cron-job.org job created and validated (workflow_dispatch test run confirmed email sends correctly)

### 2026-06-21 (session 2)
- P&L: added `group` column to Ad Fees tab — user assigns groups manually; assignments persisted to `order_fees.group_name` in Supabase
- P&L: Ad Fees group costs now flow into P&L by Group formula (alongside Purchases)
- P&L: added `vendor` column to Purchases tab — manual entries show vendor, eBay entries show "eBay"
- P&L: fixed New Entries → Purchases group carry-through (group was being wiped for new entries)
- P&L: fixed cascading transaction abort — bad New Entries row no longer kills the whole batch (savepoints)
- P&L: fixed dollar sign in amount field (`$77.00` → stripped to `77.00` automatically)
- P&L: data cleanup — found 28 entries stamped-but-not-in-DB (old rollback bug), cleared stamps and re-synced; deleted 17 duplicate rows from import_queue
- P&L: local changes NOT yet committed/pushed — GitHub Action will fail until pushed
- Listener: discussed reducing cron-job.org frequency from every 15 min to hourly to cut GHA costs ~75% — user agreed, pending cron-job.org update (needs API key or manual change)

### 2026-06-21 (session 1)
- Traffic Analytics: fixed trailing comma in `report_listings.json` (user edited on GitHub, invalid JSON caused pipeline failure)
- Traffic Analytics: `report_listings.json` now has 4 listings
- Price Check: designed and tested concept — live eBay search confirmed feasibility; plan file written at `/Users/eastcoastlimited/.claude/plans/fancy-skipping-teapot.md`
- Price Check: validated that full description → 1 result; simplified query → 60+ results; Claude query parsing is the right approach
- Price Check: two-pass filter (IQR + grade/accessory title filter) confirmed working on live data

### 2026-06-20
- Traffic Analytics: renamed subproject from `analytics/` to `traffic_analytics/` throughout repo
- Traffic Analytics: built `send_daily_report.py` — daily HTML email after pipeline with Impressions, Views, CTR, Orders, Qty Sold, Ord/1k; DoD and WoW % changes; green/red colours
- Traffic Analytics: `report_listings.json` config for listing IDs + names (currently 1 listing: Pokemon 15 Card Lot)
- Traffic Analytics: shifted pipeline cron from 8am UTC to 12:00 UTC (5am PT)
- Traffic Analytics: Streamlit dashboard dropped — email is the analytics surface going forward

### 2026-06-15
- Listener: fixed stale alert date parsing (gspread returns dates in locale format, not YYYY-MM-DD — now handles multiple formats + serial numbers)
- Listener: replaced relative "X min ago" timestamp with listing posted time in PT (time-only, e.g. `2:32 PM`)
- Listener: added seller filter — 0 feedback score or 0% positive rating silently skipped
- Campaign scheduler: discovered active code lives in `scheduler/` within this repo (not the legacy `ebay_campaign_scheduler` repo)
- Campaign scheduler: moved campaign IDs from `EBAY_CAMPAIGN_ID` secret to `scheduler/campaigns.json` with human-readable names; tested pause — all 5 campaigns SUCCESS

### 2026-06-10
- Listener: stale market price alert shipped (daily 8am PST, reads Last Hit col J from Watchlist)
- Listener: Discord watchlist ingestion shipped (`#watchlist-add` → Claude Haiku → Watchlist row + bot reply)
- Listener: emoji updated to 3-tier (🟢/🟡/🔴)
- P&L: date format fix for New Entries tab, group label persistence fix

### 2026-05-31
- Discord alert: added 🟢/🔴 emoji inline with the % figure — only when Market Price is set
