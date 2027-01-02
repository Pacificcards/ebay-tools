# Next Steps

## Listener (rebuilt 2027-01-01, see CLAUDE.md §3)

1. **Delete the Observed Listings tab and Last Hit column** — nothing uses them now; needs the user's OK because about 12,000 old finds go with them. (suggested)
2. **Check alerts after a few days** — confirm nothing played, graded or auction gets through, and whether 120% sends too many above-market alerts. (suggested)
3. **Check the first Monday price update, 2027-01-04** — prices should refresh with no warning in Discord. (suggested)
4. **New Listing Watch** — the second alert type the user asked for: new listings matching search words, optionally from one seller. First idea: eBay's supply store for the envelope kit. (user)
5. **Alert only on real discounts** — paused by the user; can be done now by lowering Max %. (user, on hold)
6. **Catch price drops** — a listing that gets cheaper after 12 hours is never seen. (suggested)

## Listing optimization (see CLAUDE.md §12)

1. **Check clicks on the changed listings around 2027-01-11** — Lorcana 287822349318, Pikachu 287812090390 and the 4 retitled slabs; old numbers to beat: Lorcana 19 views in 6 weeks, Pikachu 8 in 6 days. (suggested)
2. **Restock Pikachu** — 12 of 30 are out of stock, including #18. (suggested)
3. **List the 4 Pokémon cards the user asked about, if in hand** — Glaceon 025/131 ball pattern, Hisuian Arcanine 071, Electrode 088 cosmos holo, Piplup 035 reverse holo: none active, ended in the last 90 days, or drafted (2026-12-29). (suggested)

## You Pick listings (six live, see CLAUDE.md §11)

1. **Enter baseball counts** — 2026 Chrome Update Baseball (287812120673) is live with every card at 0; user types counts in the sheet, Claude pushes them. (user)
2. **Review Mars Attacks sales and pricing around 2027-01-11** — user set $1.59 / $1.99 "to see how sales go"; competitors are about $0.99-1.25 plus $0.78 shipping. (user)
3. **Find out why Stadium Club isn't selling** — 0 sold 2026-12-30 to 2027-01-01 while naypriz (407387121265) sold about 40 at higher prices; check search visibility and ads before cutting prices. (suggested)
4. **Restock Stadium Club stars** — 19 cards at 0, including LeBron (sold all 3), Flagg, Harper, Luka, Edwards, Cunningham. (suggested)
5. **Confirm the 59 football parallels, inserts and autos stay open** — ending them would take them off sale completely, since You Pick only covers base and rookies. (suggested)
6. **Recheck Mars Attacks base 34-50** — only #46 has stock, so a stack may have been missed in counting. (suggested)
7. **Move the 4 baseball base singles into You Pick** — Wood 287795772174, Bazzana 287795771990, Basallo 287795772077, Griffin 287795772032; same treatment as football once baseball is counted. (suggested)
8. **Restock check: JSN #266 and Omar Cooper Jr. #377** — both sold out in football; also look for Purdy #254, which other sellers sell at about $28. (suggested)
9. **Remake the Stadium Club photos with the new logo** — the other listings already use it. (suggested)
10. **Generalize the per-set scripts** — each set still has its own copy of the build and graphics scripts; worth it before the next set. (suggested)
11. **Test the video counter on a real clip** — only proven on a synthetic video. (suggested)
12. **Decide whether `ebay-tools` should go private** — it is public, including these notes; check the traffic dashboard (GitHub Pages) and scheduled Actions minutes first. (suggested)
13. **Back up `card-ship-station/` and `sealed-price-data/`** — neither is on GitHub anywhere; use private repos like `you-pick`. (suggested)

---

## Whatnot earnings → P&L (live 2026-12-15)

1. **Set a group for the 12/27 NFL Stadium Club show** — blank on the WhatNot Shows tab as of 2026-12-28, so its earnings would land ungrouped. (suggested)
2. **Handle refunds / shipping charges / tips** — today they only raise a warning; WN refunds need their own handling because Monthly assumes Order Refunds are eBay. Build when the first one shows up. (suggested)
3. **Whatnot ad fees per show** — parked by user; no API source, would be a hand-entered per-show column labelled "Ad Fee". (user, on hold)

---

## Veeqo labels / refunds / gross sales (shipped 2026-11-07)

1. **Look up the 4 unlinked shipping labels in Seller Hub** (ids 17-15144-34415, 06-15188-83009, 16-15256-24667, 09-15328-38320) and tell me what they are so they can be grouped; if they are returns/second labels, the 'Auto-assign Unassigned Shipping Labels group' item under P&L — Features covers the rest. (user)
2. **Watch the next few scheduled ingests for the "Veeqo label import failed" warning** — step is non-blocking, so failure only shows as a yellow annotation in the run summary, never an email. (suggested)
3. **Optional: Discord/email alert when the Veeqo step fails** — the run stays green by design, so nobody hears about it; the campaign scheduler's Discord webhook pattern would fit. (suggested)
4. **Handle voided Veeqo labels** — today a label voided after import stays in the P&L (workaround: negative `shipping` row in New Entries). Behavior of `tracking_number.cancelled` / charges on a real void is untested; once one exists, decide whether the importer deletes or offsets the row. (suggested)
5. **Spot-check P&L by Group `gross_sales` and Monthly against the tax filing view** — verified numerically against the DB, not visually in the browser. (suggested)

---

## Campaign Scheduler

1. **Confirm tonight's 1am PT pause posts to `#campaign-status`** — only the resume message has been seen live. (suggested)
2. **Optional: also notify on token-refresh failure** — script exits before the Discord step, so only email fires; could post a failure line to Discord too. (suggested)

## Order Task Tracker (live since 2026-09-27)

1. **Check the first scheduled run's summary email (2026-09-28, 8am PT)** — first time Claude extraction runs on GitHub with the pinned version and new flags; if it fails, the email says FAILURE with the run link. (suggested)
2. **Decide whether to move the start date back to Sep 20** — user asked for the 7-day view; orders confirmed Sep 20–24 (6 Topps orders, Best Buy, PSA) currently get no tasks. One-line change to `config.TRACKING_START`; first run after takes ~3–4 min. (suggested)
3. **Watch the first real web ETA lookups** — only proven on a fake tracking number; if real ones keep returning null, set `MAX_WEB_LOOKUPS_PER_RUN = 0` so they stop spending Pro usage. (suggested)
4. **Add retailers as orders show up from new stores** — user said the allow list will grow; find sender domains with a headers-only Gmail search, add a row to `ALLOWED_SENDERS`, filters re-screen automatically. (suggested)
5. **Fix duplicate item names differing only by "®"** — cosmetic; dedupe shipment item names by `slug()` like order items. (suggested)
6. **Low-priority review leftovers** — `--since` hardcodes `-07:00` (wrong after DST ends Nov 1); Google Tasks calls have no retry on transient 5xx; `resolve_date` only rolls years forward (a January "delivered Dec 31" lands a year late); pass 2 of `build_orders` doesn't re-check `is_purchase`/`is_physical_goods`; `cache.save` doesn't strip tracking numbers. (suggested)
7. **Test trimming Claude Code's ~9K-token default system prompt** (`--system-prompt` replace) to cut Pro usage per call; measure `cacheCreationInputTokens` before/after. (suggested)
8. **Renew the Claude Code auth token before ~2027-09** — run `claude setup-token`, update the GitHub secret; expiry shows up as FAILURE emails.
9. **Move Package Tracker run alerts from email to Discord** — today the `[WARNING]`/`[FAILURE]` email (only sent on a problem since 2026-10-28) is the only alert. Post to Discord instead, leaving the email as-is until the Discord version is proven. Reuse the Campaign Scheduler pattern: `send_discord_summary` in `scheduler/campaign_control.py` (stdlib `urllib`, custom User-Agent because Discord 403s Python's default, best-effort so a Discord failure only warns) with its own webhook secret/channel rather than the listener's `DISCORD_WEBHOOK_URL`. Open design question: keep the alert to just the problem lines (the full run summary is too long to be useful). (suggested)

---

## P&L — Code Review Fixes (2026-09-09 review, not yet applied)

1. **`_backfill_record_ids` routes shipping/adjustment entries to wrong table** — `shipping` and `adjustment` type rows fall into the `else` branch and query `import_queue`, but those entries live in `order_fees`. Result: their `record_id` is never backfilled → "Marked for Deletion" permanently stamps `✗ No Record ID` and the entry can never be deleted. Fix: add branches for `SHIP-` and `ADJ-` prefixes that query `order_fees` instead.

2. **`_insert_manual_adjustment` hardcodes `DEBIT` for all manual adjustments** — The P&L formula computes `adjustments = CREDIT_sum − DEBIT_sum`. Any adjustment entered via New Entries (type=adjustment) always inserts as DEBIT, so even a received credit/refund subtracts from profit instead of adding to it. Fix: add a `booking_entry` field to the New Entries UI, or document that the adjustment type is only for refunds paid out (costs), and rely on eBay-sourced REFUND/CREDIT rows for credits received.

3. **`save_purchase_groups` crashes on blank `id` cell** — `int(k)` is called on every key in the groups dict with no guard. A blank `id` cell in the Purchases tab (e.g. a user-added empty row) produces key `''` → `int('')` raises `ValueError` → uncaught → all purchase group assignments for that sync run are lost silently. Fix: filter out non-numeric keys before the `execute_values` call.

6. **`ws.update()` in `_ensure_new_entries_tab` missing `'A1'` range_name (line 352)** — every other `ws.update()` in the file passes explicit `'A1'`; this one omits it. Per gspread 6.x constraint, range_name is required to avoid ambiguity. Low risk in practice (newly-created tab), but inconsistent.

7. **Deletion loop calls `ws.update_cell()` per row** — each "Marked for Deletion" row triggers a separate Sheets API HTTP call instead of being batched into the `ws.batch_update()` at the end of `process_new_entries`. Fix: accumulate deletion stamps alongside the other status updates and send in one batch call.

8. **`_backfill_record_ids` issues one DB round-trip per row** — queries `import_queue` (or `orders_raw`) individually for each row that needs backfilling. At 50+ rows this becomes 1–2s of avoidable latency. Fix: batch all lookups into one `IN (...)` query.

---

---

## P&L — Features

9. **Listing-level hierarchy refactor** — Group > Listing > Order; new `listing_groups` table; design complete (see CLAUDE.md P&L section). Steps: (a) create `listing_groups` in Supabase; (b) seed from `orders_raw` distinct listing_ids + titles; (c) add Listings tab to sheet; (d) update `fetch_sales`, `fetch_ad_fees` to derive group from listing; (e) update P&L by Group formula. Decide whether to add P&L by Listing tab before starting.

10. **Auto-assign "Unassigned Shipping Labels" group** — for SHIPPING_LABEL DEBIT rows in `order_fees` with no matching order in `orders_raw`, auto-assign `group_name = 'Unassigned Shipping Labels'` during sync. User approved this approach. Not yet implemented.

11. **Guard against group corruption in `save_sale_groups`** — add a check to reject group values that match `SPLIT_PART(order_id, '_', 1)` before writing to DB. Prevents the June 22–24 class of bug from recurring. (suggested)

12. **Carry unsold stock between years on the P&L <year> tabs** — the tabs go by transaction date only, so 2027 shows sales of 2026 stock with no cost. Needs the user's decision on where year-end inventory per group comes from. (suggested)
13. **Sheet2's "P&L" column reads the wrong column** — it looks up P&L by Group column G (now adjustments); profit is column H since 2026-11-07. User's own tab, so ask first. (suggested)

---

## Listings Publisher

12. **Sport-to-League mapping coverage** — only Baseball/Football/Basketball mapped; extend `_SPORT_TO_LEAGUE` in `listings-publisher/publish.py` when adding other sports. (suggested)
13. **Bulk retry error rows** — consider a `--retry-errors` flag that clears Status for all error rows automatically. (suggested)
14. **Mobile edit limitation** — Inventory API listings can't be edited via eBay mobile app. Reprice via sheet is the current workaround. Trading API migration (`AddFixedPriceItem`) would fully resolve this but was deferred.

---

## Market Monitor

15. **Presale Date / Release Date annotations on trend charts** — both fields are in the sheet, DB, and JSON (`q.presale_date`, `q.release_date`). Wire as vertical dashed-line annotations on the price chart labeled "Presale" / "Release". (suggested)
16. **Overview table: filter/group by Type** — with 17 queries, a Type filter dropdown above the table would let the user focus on one sport/property. (suggested)

---

## Listener

17. **Update cron-job.org frequency from every 15 min to hourly** — agreed 2026-06-21; reduces GHA spend ~75%. Job ID: 7684877. Needs cron-job.org dashboard update by the user (see CLAUDE.md Constraints).

---

## Price Check (ready to build — plan fully designed)

18. **Build `listener/price_check.py`** — reads "Price Check" tab, calls Claude to simplify query, searches eBay Browse API, applies IQR + grade filter, writes Clearing/Holding prices back. Full plan at `/Users/eastcoastlimited/.claude/plans/fancy-skipping-teapot.md`.
19. **Add `search_listings_for_price()` to `listener/ebay.py`** — Browse API call, no price/time filters, returns `{price, title}` list, limit 200.
20. **Add sheet helpers to `listener/sheets.py`** — `read_price_check()` and `write_price_check_row()`.
21. **Create `.github/workflows/price-check.yml`** — `workflow_dispatch` only; needs `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, `LISTENER_SHEET_ID`, `GOOGLE_SHEETS_CREDENTIALS`, `ANTHROPIC_API_KEY`.
22. **User setup** — create "Price Check" tab in Listener sheet with headers: Description | Hint URL | EPID | Clearing Price | Holding Price | # Listings | Last Checked.

---

## Traffic Analytics

23. **Backfill the 8/6 gap** — partial coverage left over from the 2026-08-07 pagination-bug backfill hitting the API's daily rate limit. Low priority, explicitly deferred by user until requested — re-run `_fetch_window_with_retry` for just that date.
24. **Verify `views_total` is actually comprehensive** — same `LISTING_*_TOTAL` naming pattern that undersold impressions; not yet checked against Seller Hub. Matters less now that the dashboard shows search-only views + a Non-Search sum, but still worth checking `views_search + non-search == views_total`. (suggested)
25. **Check the reworked dashboard on a phone** — 8 columns now (table min-width 840px, was 760px/7); user said the layout "looks good" but didn't say which device. Confirm the sticky first column and swipe still work on mobile. (suggested)
29. **Re-tune Worst Performers thresholds after a week of data** — Lowest Impressions is now "0 search impressions in 7d" (82 listings after the new-listing hold-back) and Lowest CTR is "0% at ≥50 search impressions" (39); revisit `IMPR_THRESHOLD` / `CTR_IMPR_FLOOR` in `docs/traffic/index.html` once the picture settles. (suggested)
30. **Decide whether Non-Search Views deserves a detail chart** — currently only in the table/favorites; the expanded-row panel shows CTR, Impressions, Views only. (suggested)
31. **Align `compute_metrics` with the search-only choice, or leave inert** — `ctr_calculated`/`units_per_1k_impr` still divide by `impressions_all_sources`; nothing reads `listing_metrics_computed` today, so only change it if something starts using it. (suggested)
32. **Watch tonight's/tomorrow's scheduled runs (11:00 + 20:00 UTC)** — the new `start_time` column and JSON shape ran green on a manual dispatch (2026-11-04 01:55 UTC) but not yet on the cron-job.org trigger. (suggested)

---

## Takehome Calculator

26. **Confirm the Advanced Fee Settings relocation matched intent** — "move the FVF calculator to the Advanced Fee Settings area" was interpreted as moving the itemized High tier/Low tier/Flat fee/FVF credit lines there (recapped with a Total eBay Fee line), keeping one Total eBay Fee summary line in the main breakdown. Not yet explicitly confirmed. (suggested)
27. **Real-browser visual pass** — breakdown height-sync and Qty/Unit-Price box-height fix were only verified structurally (jsdom), not pixel-checked. (suggested)

---

## Infra

28. **Fix `compute-metrics.yml`** — references `python -m analytics.compute_metrics` (wrong module path; should be `traffic_analytics.compute_metrics`). Workflow is also redundant since `analytics-ingest.yml` already runs this step. Either fix the path or delete the workflow. (suggested)
