"""Tests for the weekly TCGplayer market prices. All network calls are mocked."""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from listener import tcg_prices as tp


def _resp(body, code=200):
    return MagicMock(status_code=code, json=lambda: body)


def _sku(n, condition="Near Mint", language="English"):
    return {"sku": n, "condition": condition, "language": language}


def _row(i, pid, active="Y", category="Pokemon"):
    link = f"https://www.tcgplayer.com/product/{pid}/some-card?Language=English" if pid else ""
    return {"_row_index": i, "Active (Y/N)": active, "Description": f"card{i}", "Category": category,
            "Market Price": 1, "TCGplayer Link": link}


@patch.object(tp.time, "sleep")
class TestTcgPrices(unittest.TestCase):
    def _price(self, skus, prices, code=200):
        with patch.object(tp.requests, "get", return_value=_resp({"skus": skus}, code)), \
             patch.object(tp.requests, "post", return_value=_resp(prices)) as post:
            return tp.near_mint_price("1"), post

    def _run(self, first, lookup, second=None):
        with patch.object(tp, "load_watchlist", side_effect=[first, second or first]), \
             patch.object(tp, "near_mint_price", side_effect=lookup) as look, \
             patch.object(tp, "write_market_prices") as write, patch.object(tp, "send_price_problems") as send:
            tp.run("sheet")
        return write.call_args[0][1], send, look

    def test_uses_the_near_mint_english_price(self, _):
        price, post = self._price([_sku(5, "Lightly Played"), _sku(6), _sku(7, language="Japanese")], [{"marketPrice": 80.58}])
        self.assertEqual(price, 80.58)
        self.assertEqual(post.call_args[1]["json"], {"skuIds": [6]})

    def test_does_not_guess_between_versions_or_without_a_price(self, _):
        for skus, prices in (([_sku(1), _sku(2)], []), ([], []), ([_sku(1)], []), ([_sku(1)], [{"marketPrice": None}])):
            with self.assertRaises(ValueError):
                self._price(skus, prices)

    def test_refusal_is_blocked(self, _):
        with self.assertRaises(tp.Blocked):
            self._price([], [], 403)

    def test_updates_only_active_pokemon(self, _):
        updates, send, _look = self._run([_row(2, 9), _row(3, 8, active="N"), _row(4, 7, category="sports")], [50.0])
        self.assertEqual(updates, [(2, 50.0)])
        send.assert_not_called()

    def test_failed_or_unlinked_card_keeps_its_price_and_is_reported(self, _):
        updates, send, _look = self._run([_row(2, 9), _row(3, None), _row(4, 7)], [ValueError("no Near Mint market price"), 50.0])
        self.assertEqual(updates, [(4, 50.0)])
        self.assertEqual(len(send.call_args[0][0]), 2)

    def test_stops_when_blocked(self, _):
        updates, send, look = self._run([_row(2, 9), _row(3, 8), _row(4, 7)], [50.0, tp.Blocked("refused"), 60.0])
        self.assertEqual((updates, look.call_count), ([(2, 50.0)], 2))
        send.assert_called_once()

    def test_row_moved_during_the_run(self, _):
        updates, _send, _look = self._run([_row(2, 9)], [50.0], [_row(5, 9)])
        self.assertEqual(updates, [(5, 50.0)])


    def test_description_from_tcgplayer_names(self, _):
        for name, number, want in (
            ("Pikachu - 173/165", "173/165", "Pikachu 173/165"), ("Charizard VSTAR - SWSH262", "SWSH262", "Charizard VSTAR SWSH262"),
            ("Umbreon (Master Ball Pattern)", "059/131", "Umbreon Master Ball 059/131"),
            ("Team Rocket's Moltres ex - 229/182 (Destined Rivals Stamp)", "229/182", "Team Rocket's Moltres ex Destined Rivals Stamp 229/182"),
        ):
            self.assertEqual(tp.card_description({"productLineName": "Pokemon", "productName": name, "customAttributes": {"number": number}}), want)
        for bad in ({"productLineName": "Pokemon", "productName": "Box"}, {"productLineName": "Pokemon Japan", "productName": "Mew", "customAttributes": {"number": "1"}}):
            with self.assertRaises(ValueError):
                tp.card_description(bad)

    def _fill(self, rows, details, price=50.0):
        ws = MagicMock()
        with patch.object(tp, "load_watchlist", return_value=rows), patch.object(tp, "_details", side_effect=details), \
             patch.object(tp, "near_mint_price", return_value=price), patch.object(tp, "send_price_problems") as send, \
             patch("listener.sheets._worksheet", return_value=ws):
            tp.fill_new_cards("sheet")
        return ws.batch_update.call_args[0][0] if ws.batch_update.called else None, send

    def _link_row(self, i, pid, **kw):
        return {**_row(i, pid, active="", category=""), "Description": "", **kw}

    def test_link_only_row_is_filled(self, _):
        d = {"productLineName": "Pokemon", "productName": "Mew ex - 205/165", "customAttributes": {"number": "205/165"}}
        data, send = self._fill([_row(2, 9), self._link_row(3, 8), self._link_row(4, 7, **{"Max %": "90.0%"}),
                                 self._link_row(5, 6, **{"Active (Y/N)": "N"})], [d, d])
        self.assertEqual(data, [{"range": "A3:F3", "values": [["Y", "Mew ex 205/165", "Pokemon", 50.0, "120%", "60%"]]},
                                {"range": "A4:F4", "values": [["Y", "Mew ex 205/165", "Pokemon", 50.0, "90.0%", "60%"]]}])
        send.assert_not_called()

    def test_unreadable_link_is_switched_off_and_reported(self, _):
        data, send = self._fill([self._link_row(3, 8)], [tp.Blocked("refused")])
        self.assertEqual(data, [{"range": "A3", "values": [["N"]]}])
        send.assert_called_once()

    def test_nothing_to_fill_writes_nothing(self, _):
        self.assertIsNone(self._fill([_row(2, 9)], [])[0])


if __name__ == "__main__":
    unittest.main()
