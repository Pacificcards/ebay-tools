#!/usr/bin/env python3
"""
Package Tracker: Gmail order/shipping emails -> one Google Task per package (list "Orders (Claude)"),
so every package is accounted for until it is safely in hand.

Usage:
    .venv/bin/python package-tracker/main.py            # live run
    .venv/bin/python package-tracker/main.py --dry-run  # print planned tasks, write nothing to Tasks
"""

import argparse
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

# Self-contained subproject: imports only from this folder (no shared.* dependency).
sys.path.insert(0, str(Path(__file__).parent))

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

import cache
import carrier_lookup
import config
import gmail_search
import google_auth
from claude_cli import ClaudeError
from extract import (amazon_shipments, check_against_email, extract_batch, normalize_merchant,
                     normalize_order_number)
from orders import PACIFIC, build_orders
from tasks_sync import TaskIndex, TasksClient, needs_lookup, plan_order, recheck_open_tasks


def _unique(ids):
    return list(dict.fromkeys(ids))


def _meta(email: dict) -> dict:
    return {"message_id": email["id"], "received": email["received"].isoformat(),
            "sender_domain": email["sender_domain"], "display_name": email["display_name"],
            "subject": email["subject"]}


def _load_related(conn, message_ids, order_numbers, trackings):
    """Cached rows for the window plus every other email of the same orders/shipments."""
    rows = cache.load(conn, message_ids, order_numbers, trackings)
    for _ in range(2):   # second hop: a carrier email's tracking -> its order -> that order's emails
        order_numbers = set(order_numbers) | {r["order_number"] for r in rows if r.get("order_number")}
        trackings = set(trackings) | {s["tracking"] for r in rows for s in r["raw"].get("shipments", [])}
        rows = cache.load(conn, message_ids, order_numbers, trackings)
    return rows


def run(dry_run: bool) -> int:
    conn = cache.connect()
    try:
        return _run(conn, dry_run)
    finally:
        conn.close()


def _prepare(session, mid: str, screen: str, skipped: Counter) -> tuple[dict | None, dict | None]:
    """(email ready for Claude, None) or (None, skip row to cache)."""
    email = gmail_search.fetch_headers(session, mid)      # sender + subject only
    if gmail_search.is_excluded(email):
        reason = "excluded retailer"
    elif gmail_search.is_seller_mail(email):
        reason = "seller mail"
    elif not gmail_search.is_candidate(email):
        reason = "not an order"
    else:
        email["body"] = gmail_search.fetch_body(session, mid)  # only now read the email itself
        if not gmail_search.wrong_destination(email):
            return email, None
        reason = "other address"                           # e.g. an Amazon order sent home
    skipped[reason] += 1
    # remembered so later runs don't re-open it (Gmail has a per-minute read quota)
    return None, {**_meta(email), "order_number": None,
                  "raw": {"is_order_email": False, "skipped": reason, "screen": screen, "shipments": []}}


def _with_derived(email: dict, raw: dict) -> dict:
    """Facts read from the body by code rather than Claude (Amazon has no tracking numbers,
    only Track links whose shipment id becomes the package key)."""
    if normalize_merchant(email["sender_domain"], email["display_name"]) == "Amazon":
        raw = {**raw, "shipments": amazon_shipments(email["body"], raw)}
    return raw


def _extract_all(conn, to_extract: list[dict]) -> tuple[int, list[str]]:
    """Claude extraction. Batches run EXTRACT_PARALLEL_CALLS at a time; each result is cached
    as it comes back. A failing batch is retried one email at a time so one bad email can't
    block the rest; emails that still fail (or that Claude leaves out) aren't cached, so
    they're retried next run, and are listed in the summary."""
    extracted, unreadable = 0, []
    batches = [to_extract[i:i + config.EXTRACT_BATCH_SIZE]
               for i in range(0, len(to_extract), config.EXTRACT_BATCH_SIZE)]

    def _extract(batch):
        try:
            return batch, extract_batch(batch), None
        except ClaudeError as exc:
            return batch, None, exc

    with ThreadPoolExecutor(max_workers=config.EXTRACT_PARALLEL_CALLS) as pool:
        while batches:
            retry = []
            for batch, results, exc in pool.map(_extract, batches):
                if exc:
                    if len(batch) > 1:
                        retry += [[e] for e in batch]
                    else:
                        print(f"WARNING: Claude could not read an email: {exc}")
                        unreadable.append(batch[0]["subject"])
                    continue
                rows = []
                for e in batch:
                    raw = results.get(e["id"])
                    ok, checked = check_against_email(e, raw) if raw else (False, None)
                    if not ok and len(batch) > 1:
                        retry.append([e])          # left out, or mixed up with another email:
                        continue                   # read it again on its own
                    if raw is None:
                        unreadable.append(e["subject"])
                        continue
                    rows.append({**_meta(e), "order_number": normalize_order_number(checked.get("order_number")),
                                 "raw": _with_derived(e, checked)})
                cache.save(conn, rows)
                extracted += len(rows)
            batches = retry
    return extracted, unreadable


def _read(conn, session, mids: list[str], screen: str, skipped: Counter,
          may_be_gone: bool = False) -> tuple[int, list[str]]:
    """may_be_gone: ids from the cache rather than a live search; an email deleted from Gmail
    since keeps its old extraction instead of failing the run."""
    to_extract, skip_rows = [], []
    for mid in mids:
        try:
            email, skip_row = _prepare(session, mid, screen, skipped)
        except requests.HTTPError as exc:
            if not (may_be_gone and exc.response is not None and exc.response.status_code == 404):
                raise
            continue
        if email:
            to_extract.append(email)
        else:
            skip_rows.append(skip_row)
    cache.save(conn, skip_rows)
    return _extract_all(conn, to_extract)


def _run(conn, dry_run: bool) -> int:
    now = datetime.now(PACIFIC)
    session = google_auth.get_session()
    tasks_api = TasksClient(session)

    # Step 1: existing tasks (completed + deleted included) for dedup
    list_id = tasks_api.find_list(config.ORDERS_TASKLIST_NAME)
    if not list_id and not dry_run:
        list_id = tasks_api.create_list(config.ORDERS_TASKLIST_NAME)
    tasks = tasks_api.list_tasks(list_id) if list_id else []
    index = TaskIndex.build(tasks, cache.load_links(conn))

    # Step 2: stale open tasks, open tasks with no items yet, and tasks with no edit record yet
    # get an order-number search
    unrecorded = {tid for tid, link in index.links_by_task.items() if link.get("written") is None}
    stale = [index.links_by_task[t["id"]] for t in recheck_open_tasks(tasks, now, unrecorded)
             if t["id"] in index.links_by_task]
    stale_orders = {link["order_number"] for link in stale}
    stale_trackings = {link["tracking"] for link in stale if link.get("tracking")}

    # Step 3: Gmail search
    ids = gmail_search.search_ids(session, gmail_search.recent_order_query())
    for number in sorted(stale_orders):
        ids += gmail_search.search_ids(session, gmail_search.order_ref_query(number))
    ids = _unique(ids)

    # Step 4: screen + Claude extraction for emails not yet read under this version
    screen = gmail_search.screen_signature()
    done = cache.cached_ids(conn, ids, screen)
    skipped = Counter()
    extracted, unreadable = _read(conn, session, [m for m in ids if m not in done], screen, skipped)

    rows = _load_related(conn, ids, stale_orders, stale_trackings)
    # Emails of these orders read under an older EXTRACT_VERSION (outside the search window,
    # so step 4 didn't see them) are re-read now, so a fix to extraction reaches every order
    # being rebuilt, not just ones with recent mail.
    outdated = [r["message_id"] for r in rows
                if r.get("extract_version", 0) < config.EXTRACT_VERSION and not r["raw"].get("skipped")]
    if outdated:
        more, still_unreadable = _read(conn, session, outdated, screen, skipped, may_be_gone=True)
        extracted += more
        unreadable += still_unreadable
        rows = _load_related(conn, ids, stale_orders, stale_trackings)

    orders = build_orders(rows)

    # Step 5: carrier lookups for every open shipment (unsupported carriers are skipped)
    wanted = _unique([(sh.tracking, sh.carrier, sh.tracking_url) for o in orders.values()
                      for sh in o.shipments.values() if needs_lookup(o, sh, index)])
    lookups, lookup_warnings = carrier_lookup.lookup(wanted)
    for warning in lookup_warnings:
        print(f"WARNING: {warning}")
    supported = [t for t, c, url in wanted if carrier_lookup.carrier_of(t, c, url)]

    # Steps 6-8: plan + write. The record of what was written is saved for every open task
    # (also unchanged ones), so the next run can tell the user's edits apart.
    actions = [a for o in orders.values() for a in plan_order(o, index, lookups)]
    for a in actions:
        if dry_run or a.kind not in ("create", "update", "unchanged"):
            continue
        task_id = a.task["id"] if a.task else None
        if a.kind in ("create", "update"):
            task_id = tasks_api.apply(list_id, a)
        if a.kind == "create" or a.relink:
            cache.save_link(conn, task_id, a.link)
        if a.record_changed:
            cache.save_record(conn, task_id, a.record)

    # Step 9: summary
    counts = Counter(a.kind for a in actions)
    mode = "DRY RUN - nothing written" if dry_run else "live"
    print(f"Package Tracker ({mode}) - {now:%Y-%m-%d %H:%M} PT\n")
    print(f"Emails found: {len(ids)}  |  newly read by Claude: {extracted}  |  "
          f"skipped: {dict(skipped) or 0}")
    print(f"Carrier lookups: {len(lookups)} answered of {len(supported)} FedEx shipments checked "
          f"({len(wanted) - len(supported)} open shipments on carriers without a lookup)\n")
    if unreadable:
        print("Emails Claude could not read (will retry next run):")
        for subject in unreadable:
            print(f"  - {subject}")
        print()
    labels = {"create": "Created", "update": "Updated", "unchanged": "Unchanged",
              "skip_closed": "Skipped (completed/deleted)", "skip_no_task": "Skipped (delivered/cancelled, no task)"}
    for kind, label in labels.items():
        if counts[kind]:
            print(f"{label}: {counts[kind]}")
            for a in actions:
                if a.kind == kind:
                    flag = "  [ETA unavailable]" if a.eta_unavailable else ""
                    print(f"  - {a.title}{flag}")
    if dry_run:
        print("\n── Planned task contents ──")
        for a in actions:
            if a.kind in ("create", "update"):
                print(f"\n[{a.kind.upper()}] {a.title}\nDue: {a.due or '(none)'}\n{a.notes}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--since", help="TESTING ONLY: override TRACKING_START, e.g. 2026-09-25")
    args = parser.parse_args()
    if args.since:
        config.TRACKING_START = f"{args.since}T00:00:00-07:00"
        print(f"TEST MODE: tracking emails since {args.since}\n")
    sys.exit(run(args.dry_run))


if __name__ == "__main__":
    main()
