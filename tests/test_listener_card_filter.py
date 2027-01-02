"""Tests for the card checks that run before an alert. All network calls are mocked."""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from listener import card_filter as cf
from listener import main
from listener.discord import _alert_lines

PIKACHU = "Pikachu 173/165"


def _details(title="Pikachu 173/165 SV 151 Holo HP60", condition="Near mint or better", language="English",
             number="", condition_id="4000", shipping=("6.00",)):
    return {
        "title": title, "conditionId": condition_id,
        "conditionDescriptors": [{"name": "Card Condition", "values": [{"content": condition}]}] if condition else [],
        "localizedAspects": [{"name": n, "value": v} for n, v in (("Language", language), ("Card Number", number)) if v],
        "shippingOptions": [{"shippingCost": {"value": c}} for c in shipping],
    }


class TestCardFilter(unittest.TestCase):
    def _reason(self, description=PIKACHU, category="Pokemon", **kw):
        return cf.reject_reason(_details(**kw), description, category)

    def test_good_listings_pass(self):
        for title in ("Pikachu 173/165 60 HP NM", "Pikachu #173 PSA 10 ready", "Pikachu 173/165 PSA 10?", "Pikachu TAG TEAM 173/165"):
            self.assertIsNone(self._reason(title=title), title)
        self.assertIsNone(self._reason(language=""))
        self.assertIsNone(self._reason(title="Pikachu 151 art rare", number="173/165"))

    def test_bad_listings_are_rejected(self):
        for kw in ({"condition": "Lightly played (Excellent)"}, {"condition": ""}, {"condition_id": "2750"}, {"language": "Japanese"}):
            self.assertIsNotNone(self._reason(**kw), kw)
        for extra in ("LP", "NM/LP", "HP", "Damaged", "CGC 9.5", "PSA 10", "Japanese", "lot of 2", "proxy", "pick your card"):
            self.assertIsNotNone(self._reason(title=f"Pikachu 173/165 {extra}"), extra)

    def test_card_number(self):
        for description, title, ok in (
            (PIKACHU, "Pikachu & Zekrom GX 041/173", False), ("pikachu 173", "Pikachu & Zekrom GX 041/173", False),
            (PIKACHU, "Pikachu 173/091", False), ("Charizard SWSH262", "Charizard #SWSH066", False),
            ("Charizard SWSH262", "Charizard VSTAR SWSH 262", True), ("Umbreon Master Ball 059", "Umbreon 59/131", True),
            ("pikachu tg05", "Pikachu TG05/TG30", True), ("Umbreon", "Umbreon 12/99", True),
        ):
            self.assertEqual(self._reason(description, title=title) is None, ok, (description, title))
        self.assertIsNone(self._reason("2018 Luka Doncic Prizm 280", "sports", title="Luka Doncic Prizm"))

    def _check(self, price, lo=30, hi=60, **kw):
        with patch.object(cf, "fetch_details", return_value=_details(**kw)):
            return cf.check_listing("t", {"item_id": "1", "price": price}, {"Description": PIKACHU, "Category": "Pokemon"}, lo, hi)

    def test_limits_use_the_cheapest_shipping(self):
        self.assertEqual(self._check(54, shipping=("9.00", "6.00")), (6.0, None))
        self.assertIsNotNone(self._check(55)[1])
        self.assertIsNotNone(self._check(50, shipping=())[1])

    def test_variation_listing_is_skipped_and_other_errors_raise(self):
        resp = MagicMock(status_code=400, json=lambda: {"errors": [{"errorId": 11006}]})
        with patch.object(cf.requests, "get", return_value=resp):
            self.assertIsNone(cf.fetch_details("t", "1"))
        bad = MagicMock(status_code=500)
        bad.raise_for_status.side_effect = cf.requests.HTTPError("500")
        with patch.object(cf.requests, "get", return_value=bad), self.assertRaises(cf.requests.HTTPError):
            cf.fetch_details("t", "1")

    def test_alert_shows_price_with_shipping(self):
        listing = {"price": 50.0, "shipping": 6.0, "seller_feedback_score": 1, "seller_feedback_pct": "100", "item_creation_date": ""}
        self.assertIn("$56.00 ($50.00 + $6.00 shipping)", _alert_lines(listing, 60, 0, 56.0)[0])

    def _run_main(self, check):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = None
        row = {"_row_index": 2, "Active (Y/N)": "Y", "Description": PIKACHU, "Category": "Pokemon", "Market Price": 50,
               "Max %": "120%", "Min %": "60%", "EPID": "", "EPID Status": "not_found"}
        listing = {"item_id": "1", "title": "t", "price": 40.0, "seller_feedback_score": 5, "seller_feedback_pct": "100"}
        env = {"EBAY_CLIENT_ID": "a", "EBAY_CLIENT_SECRET": "b", "GOOGLE_SHEET_ID": "s", "DISCORD_BOT_TOKEN": ""}
        with patch.dict(os.environ, env), patch.object(main, "get_app_token"), patch.object(main, "get_connection", return_value=conn), \
             patch.object(main, "run_restock_watch"), patch.object(main, "fill_new_cards"), patch.object(main, "load_watchlist", return_value=[row]), \
             patch.object(main, "_should_run_stale_check", return_value=False), \
             patch.object(main, "search_listings_by_keyword", return_value=[listing]), \
             patch.object(main, "check_listing", side_effect=check), patch.object(main, "send_alert") as alert:
            main.run()
        return alert, [c[0][1] for c in cur.execute.call_args_list if "INSERT" in c[0][0]]

    def test_main_alerts_skips_or_retries(self):
        alert, inserts = self._run_main([(5.0, None)])
        self.assertEqual((alert.call_args[0][3], inserts), (10.0, [("1", PIKACHU)]))
        alert, inserts = self._run_main([(5.0, "graded")])
        self.assertEqual((alert.called, inserts), (False, [("1", None)]))
        alert, inserts = self._run_main(RuntimeError("eBay down"))
        self.assertEqual((alert.called, inserts), (False, []))


if __name__ == "__main__":
    unittest.main()
