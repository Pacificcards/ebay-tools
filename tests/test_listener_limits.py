"""Tests for the percent-of-market price limits. No network calls."""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from listener import discord_ingest, sheets
from listener.main import _price_limits


class TestLimits(unittest.TestCase):
    def test_percent_of_market(self):
        self.assertEqual(_price_limits({"Market Price": 80.58, "Max %": "120.0%", "Min %": "60.0%"}), (80.58, 48.35, 96.7))

    def test_blank_min_means_no_minimum(self):
        self.assertEqual(_price_limits({"Market Price": 100, "Max %": "90%", "Min %": ""}), (100.0, 0.0, 90.0))

    def test_missing_market_or_max_is_refused(self):
        for row in ({"Market Price": "", "Max %": "120%"}, {"Market Price": 50, "Max %": ""}, {"Market Price": 50},
                    {"Market Price": 50, "Max %": "#N/A"}):
            with self.assertRaises(ValueError):
                _price_limits(row)

    def _add(self, entry):
        ws, reply = MagicMock(), MagicMock()
        messages = [{"id": "1", "author": {"id": "u"}, "content": "add it"}]
        with patch.object(discord_ingest, "_fetch_messages", return_value=messages), patch.object(discord_ingest.requests, "get"), \
             patch.object(discord_ingest, "_already_processed", return_value=False), patch.object(discord_ingest, "_mark_processed"), \
             patch.object(discord_ingest, "_parse_entry", return_value=entry), patch.object(discord_ingest, "_reply", reply), \
             patch.object(sheets, "_worksheet", return_value=ws):
            discord_ingest.run_ingest("sheet", "bot", "chan", None)
        return ws.append_row.call_args[0][0][:6], reply.call_args[0][3]

    def test_discord_add_uses_default_percentages(self):
        row, reply = self._add({"description": "Mew", "category": "Pokemon", "market_price": 50.0})
        self.assertEqual(row, ["Y", "Mew", "Pokemon", 50.0, "120%", "60%"])
        self.assertIn("max 120% · min 60%", reply)

    def test_discord_add_keeps_given_percentages(self):
        row, _ = self._add({"description": "Mew", "market_price": 50.0, "max_pct": 90.0})
        self.assertEqual(row[4:], ["90.0%", "60%"])


if __name__ == "__main__":
    unittest.main()
