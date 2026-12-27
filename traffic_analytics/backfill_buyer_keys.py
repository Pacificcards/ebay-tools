"""Fill orders_raw.buyer_key for eBay orders already stored.

Only sets buyer_key where it is empty: no rows are added and no other column changes.
Safe to run again. Prints counts only (Actions logs are public).
"""
import os
from datetime import datetime, timezone

from shared.db import get_connection
from shared.ebay_auth import get_access_token
from traffic_analytics.buyer_keys import buyer_key, ensure_schema_and_secret
from traffic_analytics.fetch_orders import _flatten, _paginate, _to_rows

START = "2026-01-01T00:00:00.000Z"


def backfill() -> None:
    token = get_access_token(
        os.environ["EBAY_CLIENT_ID"],
        os.environ["EBAY_CLIENT_SECRET"],
        os.environ["EBAY_REFRESH_TOKEN"],
    )
    end = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    orders = _paginate(token, f"creationdate:[{START}..{end}]")
    rows = _flatten([_to_rows(o) for o in orders])

    conn = get_connection()
    try:
        with conn, conn.cursor() as cur:
            secret = ensure_schema_and_secret(cur)
            filled = 0
            for row in rows:
                key = buyer_key(secret, row["buyer_username"])
                if key is None:
                    continue
                cur.execute(
                    "UPDATE orders_raw SET buyer_key = %s WHERE order_id = %s AND buyer_key IS NULL",
                    (key, row["order_id"]),
                )
                filled += cur.rowcount
            cur.execute(
                "SELECT COUNT(*), COUNT(buyer_key) FROM orders_raw "
                "WHERE order_id NOT LIKE 'MANUAL-%' AND order_id NOT LIKE 'WN-%'"
            )
            total, keyed = cur.fetchone()
    finally:
        conn.close()
    print(
        f"[backfill_buyer_keys] {len(orders)} orders from eBay; filled {filled} rows; "
        f"{keyed} of {total} eBay rows now have a buyer key"
    )


if __name__ == "__main__":
    backfill()
