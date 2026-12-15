"""Fetch final Whatnot earnings (Dogtown Breaks) and insert them into orders_raw.

Source: Whatnot's seller_financial_report. An ORDER_EARNINGS line appears only once the
buyer's package is delivered and Whatnot pays the order out, so everything imported is
final. Estimated (unpaid) earnings are never read.

Each ORDER_EARNINGS line becomes one orders_raw row:
  order_id   = WN-<ledger_transaction_id>
  sale_price = transaction_amount (take-home: after Whatnot fees and seller shipping;
               the P&L uses it as both gross_sale and net_payout)
  listing_id = livestream_id (the show; whatnot_shows holds the show's group)
  order_date = order placed date, Pacific time
  vendor     = 'WhatNot'
Other transaction types (refunds, shipping charges, tips...) are counted and warned
about, not imported yet.

Each run also counts every show's orders from the orders API (all statuses except
failed/cancelled, which never pay out) into whatnot_shows.orders_total, so the P&L
sheet can show "X of Y final". Shows with no final orders yet are added too.

NEVER print report rows: they contain buyer names and states, and this repo's Actions
logs are public. Buyer columns are dropped as soon as the CSV is parsed.

Usage:
  python -m traffic_analytics.fetch_whatnot_earnings             # last 14 days (daily runs)
  python -m traffic_analytics.fetch_whatnot_earnings --backfill  # everything since 2026-11-01
  Add --dry-run to fetch and parse but write nothing (prints per-show totals only).
"""
import csv
import io
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv()

from shared.db import get_connection

BASE_URL = "https://api.whatnot.com/seller-api/rest/v2"
REGULAR_DAYS = 14
ORDER_COUNT_DAYS = 45  # daily runs recount shows from the last 45 days; older shows are final
WINDOW_DAYS = 14  # max report window per request (Whatnot's limit is undocumented)
START = datetime(2026, 11, 1, 7, tzinfo=timezone.utc)  # 2026-11-01 00:00 Pacific
FIRST_ORDER_DATE = date(2026, 11, 1)  # ignore orders placed before this (user, 2026-12-15)
PACIFIC = ZoneInfo("America/Los_Angeles")
MAX_RETRIES = 5
TIMEOUT = 30
POLL_SECONDS = 3
POLL_LIMIT = 100  # ~5 minutes per report
KEEP = ("transaction_type", "order_placed_at_utc", "order_id", "listing_title", "quantity_sold",
        "livestream_id", "livestream_title", "transaction_amount", "ledger_transaction_id")


def fetch_and_store(since: datetime, count_since: datetime, dry_run: bool = False) -> None:
    token = os.environ["WHATNOT_PAT"]
    until = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

    lines = []
    for start, end in _windows(since, until):
        print(f"[fetch_whatnot] requesting financial report {start:%Y-%m-%d} -> {end:%Y-%m-%d}...")
        lines.extend(_report_lines(token, start, end))
    print(f"[fetch_whatnot] {len(lines)} ledger lines")

    rows, skipped = _earnings_rows(lines)
    for ttype, n in sorted(skipped.items()):
        print(f"::warning title=Whatnot {ttype} not imported::{n} {ttype} line(s) in the report were "
              f"not imported (only ORDER_EARNINGS is handled so far).")
    print(f"[fetch_whatnot] {len(rows)} final order earnings, ${sum(r['sale_price'] for r in rows):.2f}")

    counts = _show_order_counts(token, count_since)
    print(f"[fetch_whatnot] order counts for {len(counts)} shows")

    if dry_run:
        _print_summary(rows)
        for show_id, (total, first) in sorted(counts.items(), key=lambda kv: kv[1][1]):
            print(f"  {first}  {total:>3} orders expected  ...{show_id[-6:]}")
        return

    inserted = _insert(rows)
    print(f"[fetch_whatnot] inserted {inserted} new orders ({len(rows) - inserted} already present)")
    _store_show_counts(token, counts)


def _windows(since: datetime, until: datetime):
    start = since
    while start < until:
        end = min(start + timedelta(days=WINDOW_DAYS), until)
        yield start, end
        start = end


def _report_lines(token: str, start: datetime, end: datetime) -> list[dict]:
    """Create a financial report, wait for it, download the CSV, keep only non-PII columns."""
    body = {"report_parameters": {
        "report_type": "seller_financial_report",
        "start_date": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "end_date": end.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    }}
    report = _request(token, "POST", "/reports", json=body)
    report_id = report["id"]
    for _ in range(POLL_LIMIT):
        if report.get("report_url"):
            break
        if report.get("status") in ("failed", "error"):
            raise RuntimeError(f"Whatnot report {report_id} failed (status {report.get('status')})")
        time.sleep(POLL_SECONDS)
        report = _request(token, "GET", f"/reports/{report_id}")
    else:
        raise RuntimeError(f"Whatnot report {report_id} not ready after {POLL_LIMIT * POLL_SECONDS}s")

    resp = requests.get(report["report_url"], timeout=TIMEOUT)
    resp.raise_for_status()
    return _parse_csv(resp.content.decode("utf-8-sig"))


def _parse_csv(text: str) -> list[dict]:
    return [{k: (row.get(k) or "").strip() for k in KEEP} for row in csv.DictReader(io.StringIO(text))]


def _request(token: str, method: str, path: str, **kwargs) -> dict:
    """Whatnot API call with backoff on 429 / 5xx. Pauses between calls (limit seen: 2/s)."""
    for attempt in range(MAX_RETRIES):
        time.sleep(0.6)
        resp = requests.request(method, BASE_URL + path, timeout=TIMEOUT,
                                headers={"Authorization": f"Bearer {token}"}, **kwargs)
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        if resp.status_code >= 400:
            raise RuntimeError(f"Whatnot {method} {path} -> HTTP {resp.status_code}")
        return resp.json()
    raise RuntimeError(f"Whatnot {method} {path} still failing after {MAX_RETRIES} attempts (HTTP {resp.status_code})")


def _earnings_rows(lines: list[dict]) -> tuple[list[dict], Counter]:
    """ORDER_EARNINGS lines -> orders_raw rows. Returns (rows, counts of other types)."""
    rows, skipped, seen = [], Counter(), set()
    for line in lines:
        order_date = _pacific_date(line["order_placed_at_utc"])
        if order_date is None or order_date < FIRST_ORDER_DATE:
            continue
        if line["transaction_type"] != "ORDER_EARNINGS":
            skipped[line["transaction_type"] or "(blank)"] += 1
            continue
        key = line["ledger_transaction_id"]
        if not key or key in seen:
            continue
        seen.add(key)
        rows.append({
            "order_id":     f"WN-{key}",
            "listing_id":   line["livestream_id"],
            "show_title":   line["livestream_title"],
            "order_date":   order_date,
            "quantity":     int(line["quantity_sold"] or 1),
            "sale_price":   round(float(line["transaction_amount"]), 2),
            "title":        line["listing_title"] or line["livestream_title"] or "Whatnot order",
        })
    return rows, skipped


def _show_order_counts(token: str, since: datetime) -> dict[str, tuple[int, date]]:
    """show_id -> (orders that will pay out, first order date PT), for shows since `since`.

    Orders come newest first; paging stops once a page reaches orders older than `since`.
    A show whose first order is within a day of `since` may be cut off, so it is skipped.
    """
    orders, cursor = [], None
    while True:
        params = {"limit": 50, **({"cursor": cursor} if cursor else {})}
        page = _request(token, "GET", "/orders", params=params)
        orders.extend(page.get("data") or [])
        cursor = page.get("next_cursor")
        if not cursor or not page.get("data") or page["data"][-1]["created_at"] < since.isoformat():
            break
    return _count_orders(orders, since)


def _count_orders(orders: list[dict], since: datetime) -> dict[str, tuple[int, date]]:
    totals, first = Counter(), {}
    for o in orders:
        show_id = o.get("show_id")
        created = _pacific_date(o.get("created_at") or "")
        if not show_id or created is None:
            continue
        first[show_id] = min(first.get(show_id, created), created)
        if o.get("status") not in ("failed", "cancelled"):
            totals[show_id] += 1
    edge = (since + timedelta(days=1)).astimezone(PACIFIC).date()
    return {sid: (totals[sid], first[sid]) for sid in first if totals[sid] and first[sid] > edge}


def _store_show_counts(token: str, counts: dict[str, tuple[int, date]]) -> None:
    if not counts:
        return
    conn = get_connection()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT livestream_id FROM whatnot_shows WHERE livestream_id = ANY(%s)", (list(counts),))
            known = {r[0] for r in cur.fetchall()}
            for show_id, (total, first) in counts.items():
                if show_id not in known:
                    title = _request(token, "GET", f"/shows/{show_id}").get("title") or "Whatnot show"
                    cur.execute(
                        "INSERT INTO whatnot_shows (livestream_id, title, show_date) VALUES (%s, %s, %s)"
                        " ON CONFLICT (livestream_id) DO NOTHING",
                        (show_id, title, first),
                    )
                cur.execute("UPDATE whatnot_shows SET orders_total = %s WHERE livestream_id = %s", (total, show_id))
        print(f"[fetch_whatnot] order counts saved ({len(counts) - len(known)} new shows)")
    finally:
        conn.close()


def _print_summary(rows: list[dict]) -> None:
    """Per-show totals only: logs can be public."""
    shows = defaultdict(list)
    for r in rows:
        shows[(r["listing_id"], r["show_title"])].append(r)
    print(f"[fetch_whatnot] DRY RUN, nothing written. {len(shows)} shows:")
    for (_, title), rs in sorted(shows.items(), key=lambda kv: min(r["order_date"] for r in kv[1])):
        first = min(r["order_date"] for r in rs)
        print(f"  {first}  {len(rs):>3} orders  ${sum(r['sale_price'] for r in rs):>8.2f}  {title}")


def _insert(rows: list[dict]) -> int:
    if not rows:
        return 0
    inserted = 0
    conn = get_connection()
    try:
        with conn, conn.cursor() as cur:
            for row in rows:
                if row["listing_id"]:
                    cur.execute(
                        """
                        INSERT INTO whatnot_shows (livestream_id, title, show_date)
                        VALUES (%(listing_id)s, %(show_title)s, %(order_date)s)
                        ON CONFLICT (livestream_id) DO UPDATE
                            SET show_date = LEAST(whatnot_shows.show_date, EXCLUDED.show_date)
                        """,
                        row,
                    )
                # DO NOTHING (not UPDATE) so a group the user assigned is never reset.
                cur.execute(
                    """
                    INSERT INTO orders_raw (order_id, listing_id, order_date, quantity, sale_price, title, vendor)
                    VALUES (%(order_id)s, %(listing_id)s, %(order_date)s, %(quantity)s, %(sale_price)s,
                            %(title)s, 'WhatNot')
                    ON CONFLICT (order_id) DO NOTHING
                    """,
                    row,
                )
                inserted += cur.rowcount
    finally:
        conn.close()
    return inserted


def _pacific_date(raw: str):
    """Report timestamp ('2026-12-01 00:53:29.755000', UTC) -> Pacific calendar date."""
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PACIFIC).date()


if __name__ == "__main__":
    now = datetime.now(timezone.utc)
    if "--backfill" in sys.argv:
        print("[fetch_whatnot] BACKFILL MODE: everything since 2026-11-01")
        start = count_start = START
    else:
        start = max(START, now - timedelta(days=REGULAR_DAYS))
        count_start = max(START, now - timedelta(days=ORDER_COUNT_DAYS))
    fetch_and_store(start, count_start, dry_run="--dry-run" in sys.argv)
