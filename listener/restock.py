"""Restock watch: one Discord alert when a watched eBay listing goes from sold out (or ended) to in stock.

Reads the Restock Watch tab: the user fills Active and Listing Link, this fills Title and Status.
The tab itself is the memory: the last Status is compared with what eBay says now.
"""
import re
from datetime import datetime, timezone

import requests

from listener.discord import send_restock_alert
from listener.ebay import BROWSE_BASE, _headers, _image_urls
from listener.sheets import load_restock_watch, write_restock_rows

IN_STOCK, SOLD_OUT, ENDED, BAD_LINK = "In stock", "Sold out", "Ended", "Link not recognized"


def item_id(link: str) -> str | None:
    """The listing number from a link, or a bare listing number."""
    m = re.search(r"/itm/(?:[^/?]+/)?(\d+)", link) or re.fullmatch(r"\s*(\d{9,15})\s*", link)
    return m.group(1) if m else None


def _quantity(item: dict, now: datetime) -> int | None:
    """Copies available; None when the listing has ended (eBay keeps saying IN_STOCK on ended listings)."""
    end = item.get("itemEndDate")
    if end and datetime.fromisoformat(end.replace("Z", "+00:00")) <= now:
        return None
    a = (item.get("estimatedAvailabilities") or [{}])[0]
    if a.get("estimatedAvailabilityStatus") == "OUT_OF_STOCK":
        return 0
    # Without an exact count eBay gives a threshold ("more than 10"), or only the status.
    return int(a.get("estimatedAvailableQuantity") or a.get("availabilityThreshold") or 1)


def fetch_listing(token: str, number: str, now: datetime) -> dict | None:
    """{title, status, qty, price, image}, or None when eBay no longer has the listing. Other errors raise."""
    def get(path, params):
        return requests.get(f"{BROWSE_BASE}/item/{path}", headers=_headers(token), params=params, timeout=40)

    resp = get("get_item_by_legacy_id", {"legacy_item_id": number})
    if resp.status_code == 400 and any(e.get("errorId") == 11006 for e in resp.json().get("errors", [])):
        resp = get("get_items_by_item_group", {"item_group_id": number})  # a listing with a menu, e.g. pack sizes
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    items = data["items"] if "items" in data else [data]
    if not items:
        return None
    counts = [(_quantity(i, now), i) for i in items]
    stocked = [(q, i) for q, i in counts if q]
    first = stocked[0][1] if stocked else items[0]
    return {
        "title": first["title"],
        "status": IN_STOCK if stocked else ENDED if all(q is None for q, _ in counts) else SOLD_OUT,
        "qty": sum(q for q, _ in stocked),
        "price": min(float(i["price"]["value"]) for _, i in (stocked or counts)),
        "image": (_image_urls(first) or [None])[0],
    }


def run_restock_watch(sheet_id: str, token: str) -> None:
    now = datetime.now(timezone.utc)
    updates = []
    try:
        for row in load_restock_watch(sheet_id):
            link = str(row.get("Listing Link", "")).strip()
            before = str(row.get("Status", "")).strip()
            if not link or str(row.get("Active (Y/N)", "")).strip().upper() == "N":
                continue
            try:
                number = item_id(link)
                if not number:
                    updates.append((row["_row_index"], "", BAD_LINK))
                    continue
                listing = fetch_listing(token, number, now)
                title = listing["title"] if listing else str(row.get("Title", ""))
                status = listing["status"] if listing else ENDED
                # Alert before saving: if Discord fails, the old status stays and the next run tries again.
                if (status == IN_STOCK and before in (SOLD_OUT, ENDED)) or (status == ENDED and before in (IN_STOCK, SOLD_OUT)):
                    send_restock_alert(title or link, f"https://www.ebay.com/itm/{number}", listing if status == IN_STOCK else None)
                    print(f"  ✓ Restock alert: {title} ({before} → {status})")
                updates.append((row["_row_index"], title, status))
            except Exception as e:  # one bad row must not stop the others; its status stays as it was
                print(f"  [restock] row {row['_row_index']} not checked: {e}")
    finally:
        write_restock_rows(sheet_id, updates)
    print(f"Restock watch: {len(updates)} listing(s) checked")
