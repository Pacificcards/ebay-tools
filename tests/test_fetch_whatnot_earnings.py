"""Tests for traffic_analytics.fetch_whatnot_earnings. No network or DB."""

import os
import sys
import unittest
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from traffic_analytics import fetch_whatnot_earnings as fw

CSV = (
    "﻿transaction_completed_at_utc,order_placed_at_utc,transaction_type,order_id,listing_title,"
    "quantity_sold,livestream_id,livestream_title,buyer_name,buyer_state,transaction_amount,ledger_transaction_id\n"
    "2026-12-04 01:30:43,2026-12-01 00:53:29.755000,ORDER_EARNINGS,1608956680,Spot 12,1,show-1,Cyber Monday,Jane Doe,CA,5.13,111\n"
    "2026-12-04 01:30:43,2026-12-01 00:54:00,ORDER_EARNINGS,1608956681,Spot 13,1,show-1,Cyber Monday,John Roe,NY,4.00,112\n"
    "2026-12-05 01:00:00,2026-12-01 00:54:00,ORDER_REFUND,1608956681,Spot 13,1,show-1,Cyber Monday,John Roe,NY,-4.00,113\n"
    "2026-11-02 10:00:00,2026-10-31 10:00:00,ORDER_EARNINGS,1500000000,Old,1,show-0,October,X,TX,9.99,100\n"
)


class TestParse(unittest.TestCase):
    def test_buyer_columns_dropped(self):
        lines = fw._parse_csv(CSV)
        self.assertEqual(len(lines), 4)
        for line in lines:
            self.assertNotIn("buyer_name", line)
            self.assertNotIn("buyer_state", line)
        self.assertEqual(lines[0]["transaction_type"], "ORDER_EARNINGS")  # BOM stripped


class TestEarningsRows(unittest.TestCase):
    def setUp(self):
        self.rows, self.skipped = fw._earnings_rows(fw._parse_csv(CSV))

    def test_only_order_earnings_imported(self):
        self.assertEqual([r["order_id"] for r in self.rows], ["WN-111", "WN-112"])
        self.assertEqual(self.skipped, {"ORDER_REFUND": 1})

    def test_row_shape(self):
        r = self.rows[0]
        self.assertEqual(r["sale_price"], 5.13)
        self.assertEqual(r["listing_id"], "show-1")
        self.assertEqual(r["title"], "Spot 12")
        self.assertEqual(r["quantity"], 1)

    def test_order_date_is_pacific(self):
        # 00:53 UTC Dec 1 is still Nov 30 in Pacific time (the 11/30 show).
        self.assertEqual(self.rows[0]["order_date"], date(2026, 11, 30))

    def test_orders_before_nov_1_ignored(self):
        self.assertNotIn("WN-100", [r["order_id"] for r in self.rows])

    def test_duplicate_ledger_lines_once(self):
        rows, _ = fw._earnings_rows(fw._parse_csv(CSV) + fw._parse_csv(CSV))
        self.assertEqual(len(rows), 2)


class TestCountOrders(unittest.TestCase):
    SINCE = datetime(2026, 11, 1, 7, tzinfo=timezone.utc)

    def _o(self, show, status, created="2026-12-13T19:00:00Z"):
        return {"show_id": show, "status": status, "created_at": created}

    def test_failed_and_cancelled_not_counted(self):
        orders = [self._o("a", "completed"), self._o("a", "pending_fulfillment"),
                  self._o("a", "pending"), self._o("a", "failed"), self._o("a", "cancelled")]
        self.assertEqual(fw._count_orders(orders, self.SINCE), {"a": (3, date(2026, 12, 13))})

    def test_show_with_only_failed_orders_dropped(self):
        self.assertEqual(fw._count_orders([self._o("b", "cancelled")], self.SINCE), {})

    def test_orders_without_show_ignored(self):
        self.assertEqual(fw._count_orders([self._o(None, "completed")], self.SINCE), {})

    def test_first_date_is_pacific_minimum(self):
        orders = [self._o("c", "completed", "2026-12-01T02:00:00Z"),
                  self._o("c", "completed", "2026-12-01T00:50:00Z")]
        self.assertEqual(fw._count_orders(orders, self.SINCE)["c"], (2, date(2026, 11, 30)))

    def test_show_at_lookback_edge_skipped(self):
        # A show starting within a day of the cutoff may be only partly paged in.
        orders = [self._o("d", "completed", "2026-11-01T20:00:00Z")]
        self.assertEqual(fw._count_orders(orders, self.SINCE), {})


class TestWindows(unittest.TestCase):
    def test_split_into_14_day_windows(self):
        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        until = datetime(2026, 12, 16, tzinfo=timezone.utc)
        wins = list(fw._windows(start, until))
        self.assertEqual(wins[0], (start, datetime(2026, 11, 15, tzinfo=timezone.utc)))
        self.assertEqual(wins[-1][1], until)
        self.assertTrue(all(b - a <= fw.timedelta(days=14) for a, b in wins))
        self.assertTrue(all(wins[i][1] == wins[i + 1][0] for i in range(len(wins) - 1)))


if __name__ == "__main__":
    unittest.main()
