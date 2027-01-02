"""Tests for the restock watch. All network calls are mocked."""
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from listener import restock
from listener.discord import _restock_payload

NOW = datetime(2027, 1, 2, tzinfo=timezone.utc)
LINK = "https://www.ebay.com/itm/111111111111"


def _item(qty, end=None, price="44.25"):
    a = {"estimatedAvailabilityStatus": "IN_STOCK" if qty else "OUT_OF_STOCK", "estimatedAvailableQuantity": qty}
    return {"title": "Kit", "itemEndDate": end, "price": {"value": price}, "estimatedAvailabilities": [a]}


def _resp(body, code=200):
    return MagicMock(status_code=code, json=lambda: body)


class TestRestock(unittest.TestCase):
    def _fetch(self, *responses):
        with patch.object(restock.requests, "get", side_effect=list(responses)):
            return restock.fetch_listing("t", "1", NOW)

    def _run(self, rows, fetch, send=None):
        rows = [{"_row_index": i + 2, **r} for i, r in enumerate(rows)]
        with patch.object(restock, "load_restock_watch", return_value=rows), patch.object(restock, "write_restock_rows") as write, \
             patch.object(restock, "send_restock_alert", side_effect=send) as alert, patch.object(restock, "fetch_listing", side_effect=fetch):
            restock.run_restock_watch("sheet", "tok")
        return write.call_args[0][1], alert

    def _alerts(self, before, status):
        listing = {"title": "Kit", "status": status, "qty": 1, "price": 1.0, "image": None}
        updates, alert = self._run([{"Listing Link": LINK, "Status": before}], [listing])
        self.assertEqual(updates, [(2, "Kit", status)])
        return alert.call_count

    def test_item_id(self):
        for link in ("https://www.ebay.com/itm/920046536404", "https://www.ebay.com/itm/some-title/920046536404?var=1", "920046536404"):
            self.assertEqual(restock.item_id(link), "920046536404")
        self.assertIsNone(restock.item_id("https://www.ebay.com/str/shop"))

    def test_status(self):
        self.assertEqual(self._fetch(_resp(_item(3)))["status"], "In stock")
        self.assertEqual(self._fetch(_resp(_item(0)))["status"], "Sold out")
        # eBay still says IN_STOCK after a listing ends
        self.assertEqual(self._fetch(_resp(_item(3, end="2026-12-31T14:11:51.000Z")))["status"], "Ended")
        self.assertIsNone(self._fetch(_resp({}, 404)))

    def test_listing_with_a_menu(self):
        group = _resp({"errors": [{"errorId": 11006}]}, 400)
        got = self._fetch(group, _resp({"items": [_item(0, price="9"), _item(2), _item(5, price="20")]}))
        self.assertEqual((got["status"], got["qty"], got["price"]), ("In stock", 7, 20.0))
        self.assertEqual(self._fetch(group, _resp({"items": [_item(0), _item(0)]}))["status"], "Sold out")

    def test_when_it_alerts(self):
        for before, now, count in [("", "In stock", 0), ("", "Ended", 0), ("Sold out", "In stock", 1), ("Ended", "In stock", 1),
                                   ("In stock", "In stock", 0), ("In stock", "Sold out", 0), ("Sold out", "Ended", 1), ("Ended", "Ended", 0)]:
            self.assertEqual(self._alerts(before, now), count, (before, now))

    def test_skips_inactive_and_survives_a_failing_row(self):
        rows = [{"Listing Link": LINK, "Status": "Sold out"}, {"Listing Link": LINK, "Status": "Sold out", "Title": "Old"},
                {"Listing Link": LINK, "Active (Y/N)": "N"}, {"Listing Link": "nope"}]
        updates, _ = self._run(rows, [RuntimeError("eBay 500"), None])
        self.assertEqual(updates, [(3, "Old", "Ended"), (5, "", "Link not recognized")])

    def test_discord_failure_leaves_the_row_for_next_time(self):
        listing = {"title": "Kit", "status": "In stock", "qty": 1, "price": 1.0, "image": None}
        self.assertEqual(self._run([{"Listing Link": LINK, "Status": "Sold out"}], [listing], send=RuntimeError("down"))[0], [])

    def test_payload(self):
        e = _restock_payload("Kit", "u", {"qty": 2, "price": 1.5, "image": "img"})["embeds"][0]
        self.assertEqual((e["description"], e["url"], e["image"]["url"]), ("2 available at $1.50", "u", "img"))
        self.assertIn("ended", _restock_payload("Kit", "u", None)["embeds"][0]["title"])


if __name__ == "__main__":
    unittest.main()
