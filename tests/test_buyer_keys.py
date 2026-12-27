"""Buyer keys: usernames are scrambled before they reach the database. DB is mocked."""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from traffic_analytics import buyer_keys, fetch_orders

ORDER = {
    "orderId": "11-11111-11111",
    "creationDate": "2026-12-01T12:00:00.000Z",
    "buyer": {"username": "some_buyer"},
    "lineItems": [{"lineItemId": "1", "legacyItemId": "2", "lineItemCost": {"value": "5.00"}}],
}


class TestBuyerKey(unittest.TestCase):
    def test_same_buyer_same_key_and_not_readable(self):
        key = buyer_keys.buyer_key("s", "some_buyer")
        self.assertEqual(key, buyer_keys.buyer_key("s", " some_buyer "))
        self.assertNotEqual(key, buyer_keys.buyer_key("s", "other"))
        self.assertNotEqual(key, buyer_keys.buyer_key("t", "some_buyer"))
        self.assertNotIn("some_buyer", key)

    def test_missing_username_has_no_key(self):
        self.assertIsNone(buyer_keys.buyer_key("s", None))
        self.assertIsNone(buyer_keys.buyer_key("s", "  "))

    def test_upsert_never_sends_the_username(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = ("s",)
        with patch.object(fetch_orders, "get_connection", return_value=conn):
            fetch_orders._upsert(fetch_orders._to_rows(ORDER))
        self.assertNotIn("some_buyer", str(cur.execute.call_args_list))
        self.assertEqual(cur.execute.call_args.args[1]["buyer_key"], buyer_keys.buyer_key("s", "some_buyer"))


if __name__ == "__main__":
    unittest.main()
