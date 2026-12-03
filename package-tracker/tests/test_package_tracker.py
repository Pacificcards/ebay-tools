"""
Tests for package-tracker pure logic: date/year resolution, merchant normalization,
order aggregation, task formatting, and the create / update / skip plan.

No network, DB, Gmail, Tasks or Claude calls.
"""

import os
import sys
import unittest
from datetime import date, datetime
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import carrier_lookup  # noqa: E402
import fedex_track  # noqa: E402

config.TRACKING_START = "2000-01-01T00:00:00+00:00"   # sample data below predates the real cutoff

from extract import normalize_merchant, resolve_date, resolve_range  # noqa: E402
from orders import PACIFIC, Order, build_orders  # noqa: E402
from tasks_sync import ETA_UNAVAILABLE, TaskIndex, needs_lookup, plan_order, render  # noqa: E402

K = ("Topps", "A-1001")


def _raw(**kw):
    base = {"is_order_email": True, "is_purchase": True, "merchant": "Topps", "order_number": "A-1001",
            "status": "order_confirmed", "full_cancellation": False, "refund_amount": None,
            "items": [{"name": "Chrome Box", "qty": 1}], "eta_start": None, "eta_end": None,
            "shipments": []}
    base.update(kw)
    return base


def _row(received, domain="topps.com", **raw):
    return {"message_id": received, "received": f"{received}T10:00:00-07:00",
            "sender_domain": domain, "display_name": "", "subject": "", "raw": _raw(**raw)}


def _ship(tracking, status="shipped", carrier="UPS", items=(), eta_end=None, delivered_on=None):
    return {"carrier": carrier, "tracking": tracking, "tracking_url": None, "items": list(items),
            "status": status, "eta_start": None, "eta_end": eta_end, "delivered_on": delivered_on}


def _task(link_spec, status="needsAction", due=None, title="t", updated="2026-09-20T00:00:00.000Z",
          notes="", **kw):
    """link_spec: 'Retailer: X\nOrderRef: Y[\nTrackingRef: Z]' -> the task's stored link."""
    refs = dict(line.split(": ", 1) for line in link_spec.splitlines() if ": " in line)
    t = {"id": link_spec, "title": title, "notes": notes, "status": status, "updated": updated,
         "_link": {"task_id": link_spec, "merchant": refs["Retailer"], "order_number": refs["OrderRef"],
                   "tracking": refs.get("TrackingRef")}}
    if due:
        t["due"] = f"{due}T00:00:00.000Z"
    t.update(kw)
    return t


# ── Dates ────────────────────────────────────────────────────────────────────

class TestDates(unittest.TestCase):
    def test_year_boundary_range_uses_later_date_next_year(self):
        self.assertEqual(resolve_range("12-30", "01-03", date(2026, 12, 20)), date(2027, 1, 3))

    def test_month_day_without_year_uses_email_year(self):
        self.assertEqual(resolve_date("10-03", date(2026, 9, 27)), date(2026, 10, 3))

    def test_explicit_year_kept(self):
        self.assertEqual(resolve_date("2027-02-01", date(2026, 9, 27)), date(2027, 2, 1))

    def test_month_only_is_last_day(self):
        self.assertEqual(resolve_date("11", date(2026, 9, 27)), date(2026, 11, 30))

    def test_garbage_is_none(self):
        self.assertIsNone(resolve_date("soon", date(2026, 9, 27)))


# ── Merchant ─────────────────────────────────────────────────────────────────

class TestMerchant(unittest.TestCase):
    def test_ebay_seller_is_ebay(self):
        self.assertEqual(normalize_merchant("members.ebay.com", "cardshop99", "cardshop99"), "eBay")

    def test_unlisted_sender_is_not_a_merchant(self):
        self.assertIsNone(normalize_merchant("walgreens.com", "Walgreens", "Walgreens"))
        self.assertIsNone(normalize_merchant("info6.citi.com", "Costco Anywhere Visa", None))

    def test_subdomain_on_allow_list(self):
        self.assertEqual(normalize_merchant("logistics.costco.com", "Costco", None), "Costco")
        self.assertEqual(normalize_merchant("oe1.target.com", "Target", None), "Target")

    def test_shared_shopify_sender_needs_shop_name(self):
        self.assertEqual(normalize_merchant("t.shopifyemail.com", "Topps", None), "Topps")
        self.assertEqual(normalize_merchant("t.shopifyemail.com", "TAG", None), "TAG")
        self.assertIsNone(normalize_merchant("t.shopifyemail.com", "Some Other Shop", None))

    def test_fanatics_collect_not_confused_with_fanatics(self):
        self.assertEqual(normalize_merchant("email.fanaticscollect.com", "", None), "Fanatics Collect")
        self.assertEqual(normalize_merchant("s.fanatics.com", "", None), "Fanatics")

    def test_carrier_sender_has_no_merchant(self):
        self.assertIsNone(normalize_merchant("ups.com", "UPS", None))


# ── Aggregation ──────────────────────────────────────────────────────────────

class TestBuildOrders(unittest.TestCase):
    def test_excluded_merchant_dropped(self):
        rows = [_row("2026-09-20", domain="walgreens.com", merchant="Walgreens")]
        self.assertEqual(build_orders(rows), {})

    def test_seller_mail_dropped(self):
        self.assertEqual(build_orders([_row("2026-09-20", is_purchase=False)]), {})

    def test_out_for_delivery_overrides_delayed(self):
        rows = [_row("2026-09-20", shipments=[_ship("1Z999", status="delayed", eta_end="09-30")]),
                _row("2026-09-24", shipments=[_ship("1Z999", status="out_for_delivery")])]
        sh = build_orders(rows)[K].shipments["1Z999"]
        self.assertEqual((sh.status, sh.ofd_date), ("out_for_delivery", date(2026, 9, 24)))

    def test_partial_refund_does_not_cancel(self):
        rows = [_row("2026-09-20"), _row("2026-09-21", status="partial_refund", refund_amount="5.00")]
        self.assertFalse(build_orders(rows)[K].cancelled)

    def test_full_cancellation(self):
        rows = [_row("2026-09-20"), _row("2026-09-21", status="cancelled", full_cancellation=True,
                                         refund_amount="$49.99")]
        self.assertTrue(build_orders(rows)[K].cancelled)

    def test_carrier_email_attaches_by_tracking(self):
        rows = [_row("2026-09-20", shipments=[_ship("1Z999")]),
                _row("2026-09-23", domain="ups.com", merchant=None, order_number=None, items=[],
                     shipments=[_ship("1Z999", status="delivered")])]
        self.assertEqual(build_orders(rows)[K].shipments["1Z999"].status, "delivered")

    def test_unknown_carrier_tracking_ignored(self):
        rows = [_row("2026-09-23", domain="ups.com", merchant=None, order_number=None,
                     shipments=[_ship("OUTGOING1")])]
        self.assertEqual(build_orders(rows), {})

    def test_order_number_hash_stripped(self):
        self.assertIn(K, build_orders([_row("2026-09-20", order_number="#A-1001")]))


# ── Planning ─────────────────────────────────────────────────────────────────

def _plan(rows, tasks=(), lookups=None):
    order = next(iter(build_orders(rows).values()))
    return plan_order(order, _index(tasks), lookups or {})


def _index(tasks):
    return TaskIndex.build(list(tasks), [t["_link"] for t in tasks])


class TestPlan(unittest.TestCase):
    def test_confirmation_without_date_creates_undated_task(self):
        (a,) = _plan([_row("2026-09-20")])
        self.assertEqual((a.kind, a.due), ("create", None))
        self.assertEqual(a.link, {"merchant": "Topps", "order_number": "A-1001", "tracking": None})

    def test_confirmation_with_date_sets_due(self):
        (a,) = _plan([_row("2026-09-20", eta_start="10-01", eta_end="10-05")])
        self.assertEqual(a.due, date(2026, 10, 5))

    def test_first_shipment_updates_confirmation_task(self):
        confirm = _task("Retailer: Topps\n\nOrderRef: A-1001")
        (a,) = _plan([_row("2026-09-20"), _row("2026-09-22", shipments=[_ship("1Z999", eta_end="09-26")])],
                     [confirm])
        self.assertEqual(a.kind, "update")
        self.assertIs(a.task, confirm)
        self.assertEqual(a.link["tracking"], "1Z999")
        self.assertTrue(a.relink)
        self.assertEqual(a.due, date(2026, 9, 26))

    def test_second_package_gets_its_own_task(self):
        confirm = _task("Retailer: Topps\nOrderRef: A-1001")
        rows = [_row("2026-09-20"), _row("2026-09-22", shipments=[_ship("1Z111"), _ship("1Z222")])]
        a1, a2 = _plan(rows, [confirm])
        self.assertEqual((a1.kind, a2.kind), ("update", "create"))
        self.assertTrue(a1.title.endswith("(1 of 2)"))
        self.assertTrue(a2.title.endswith("(2 of 2)"))

    def test_shipment_without_confirmation_creates_task(self):
        (a,) = _plan([_row("2026-09-22", status="shipped", shipments=[_ship("1Z999", eta_end="09-26")])])
        self.assertEqual(a.kind, "create")

    def test_completed_task_never_touched(self):
        done = _task("Retailer: Topps\nOrderRef: A-1001\nTrackingRef: 1Z999", status="completed")
        (a,) = _plan([_row("2026-09-22", shipments=[_ship("1Z999", status="delivered")])], [done])
        self.assertEqual(a.kind, "skip_closed")

    def test_deleted_task_treated_as_closed(self):
        gone = _task("Retailer: Topps\nOrderRef: A-1001", deleted=True)
        (a,) = _plan([_row("2026-09-20")], [gone])
        self.assertEqual(a.kind, "skip_closed")

    def test_delivered_without_task_is_not_created(self):
        (a,) = _plan([_row("2026-09-22", shipments=[_ship("1Z999", status="delivered")])])
        self.assertEqual(a.kind, "skip_no_task")

    def test_delivered_adds_note_and_never_completes(self):
        open_task = _task("Retailer: Topps\nOrderRef: A-1001\nTrackingRef: 1Z999")
        (a,) = _plan([_row("2026-09-22", shipments=[_ship("1Z999", status="delivered", delivered_on="09-25")])],
                     [open_task])
        self.assertEqual(a.notes.splitlines()[0], "Delivered Sep 25")
        self.assertEqual(a.kind, "update")

    def test_no_eta_with_tracking_flags_unavailable(self):
        (a,) = _plan([_row("2026-09-22", shipments=[_ship("1Z999")])])
        self.assertIsNone(a.due)
        self.assertIn(ETA_UNAVAILABLE, a.notes)

    def test_lookup_eta_used(self):
        (a,) = _plan([_row("2026-09-22", shipments=[_ship("1Z999")])],
                     lookups={"1Z999": {"eta": date(2026, 9, 29), "delivered_on": None}})
        self.assertEqual(a.due, date(2026, 9, 29))
        self.assertNotIn(ETA_UNAVAILABLE, a.notes)

    def test_cancelled_note(self):
        open_task = _task("Retailer: Topps\nOrderRef: A-1001")
        (a,) = _plan([_row("2026-09-20"), _row("2026-09-21", status="cancelled", full_cancellation=True,
                                               refund_amount="$49.99")], [open_task])
        self.assertEqual(a.notes.splitlines()[0], "Cancelled - refunded $49.99")

    def test_unchanged_task_not_rewritten(self):
        rows = [_row("2026-09-20", eta_end="10-05")]
        (first,) = _plan(rows)
        existing = _task("Retailer: Topps\nOrderRef: A-1001", notes=first.notes, title=first.title,
                         due="2026-10-05")
        (again,) = _plan(rows, [existing])
        self.assertEqual(again.kind, "unchanged")


    def test_lookup_beats_older_email_eta(self):
        (a,) = _plan([_row("2026-09-22", shipments=[_ship("1Z999", eta_end="09-26")])],
                     lookups={"1Z999": {"eta": date(2026, 9, 30), "delivered_on": None}})
        self.assertEqual(a.due, date(2026, 9, 30))

    def test_same_order_number_different_shops_not_merged(self):
        rows = [_row("2026-09-20", order_number="1001"),
                _row("2026-09-21", domain="oe.target.com", merchant="Target", order_number="1001")]
        self.assertEqual(len(build_orders(rows)), 2)

    def test_other_shops_task_not_reused(self):
        other = _task("Retailer: Target\nOrderRef: A-1001")
        (a,) = _plan([_row("2026-09-20")], [other])
        self.assertEqual(a.kind, "create")


class TestAggregationFixes(unittest.TestCase):
    def test_emails_before_tracking_start_ignored(self):
        saved = config.TRACKING_START
        config.TRACKING_START = "2026-09-21T00:00:00-07:00"
        try:
            rows = [_row("2026-09-20"), _row("2026-09-22", order_number="B-2002")]
            self.assertEqual(list(build_orders(rows)), [("Topps", "B-2002")])
        finally:
            config.TRACKING_START = saved

    def test_digital_goods_dropped(self):
        self.assertEqual(build_orders([_row("2026-09-20", is_physical_goods=False)]), {})

    def test_items_from_first_email_only(self):
        rows = [_row("2026-09-20", items=[{"name": "Chrome Hobby Box", "qty": 1}]),
                _row("2026-09-22", items=[{"name": "2025 Chrome Hobby Box (Sealed)", "qty": 1}])]
        self.assertEqual(len(build_orders(rows)[K].items), 1)

    def test_scheduled_tomorrow_moves_date(self):
        rows = [_row("2026-09-20", shipments=[_ship("1Z999", eta_end="09-30")]),
                _row("2026-09-24", shipments=[_ship("1Z999", status="scheduled_tomorrow")])]
        self.assertEqual(build_orders(rows)[K].shipments["1Z999"].eta, date(2026, 9, 25))


class TestNeedsLookup(unittest.TestCase):
    def _order(self, **ship):
        return build_orders([_row("2026-09-20", shipments=[_ship("1Z999", **ship)])])[K]

    def test_open_shipment_checked_every_run_even_with_email_eta(self):
        o = self._order(eta_end="10-20")
        self.assertTrue(needs_lookup(o, o.shipments["1Z999"], _index([])))

    def test_carrier_reported_delivery_never_looked_up(self):
        o = build_orders([_row("2026-09-20", shipments=[_ship("1Z999")]),
                          _row("2026-09-22", domain="ups.com", merchant=None, order_number=None, items=[],
                               shipments=[_ship("1Z999", status="delivered")])])[K]
        self.assertFalse(needs_lookup(o, o.shipments["1Z999"], _index([])))

    def test_retailer_only_delivery_still_checked_with_carrier(self):
        o = self._order(status="delivered")
        self.assertTrue(needs_lookup(o, o.shipments["1Z999"], _index([])))

    def test_cancelled_never_looked_up(self):
        o = build_orders([_row("2026-09-20", shipments=[_ship("1Z999")]),
                          _row("2026-09-21", items=[], status="cancelled", full_cancellation=True)])[K]
        self.assertFalse(needs_lookup(o, o.shipments["1Z999"], _index([])))

    def test_completed_task_never_looked_up(self):
        o = self._order()
        task = _task("Retailer: Topps\nOrderRef: A-1001\nTrackingRef: 1Z999", status="completed")
        self.assertFalse(needs_lookup(o, o.shipments["1Z999"], _index([task])))


class TestCarrierLookup(unittest.TestCase):
    def test_carrier_detection(self):
        self.assertEqual(carrier_lookup.carrier_of("383881342851", "FedEx"), "fedex")
        self.assertEqual(carrier_lookup.carrier_of("383881342851", None), "fedex")       # 12 digits, unknown carrier
        self.assertEqual(carrier_lookup.carrier_of("ABC123456789", None,
                                                   "https://www.fedex.com/fedextrack/?trknbr=ABC123456789"), "fedex")
        self.assertIsNone(carrier_lookup.carrier_of("1Z999AA10123456784", "UPS"))
        self.assertIsNone(carrier_lookup.carrier_of("9400111899223344556677", "USPS"))
        self.assertIsNone(carrier_lookup.carrier_of("383881342851", "USPS"))              # named carrier wins

    def test_only_fedex_sent_to_fedex(self):
        with patch.object(fedex_track, "configured", return_value=True), \
             patch.object(fedex_track, "lookup", return_value={"383881342851": {"eta": date(2026, 9, 30),
                                                                               "delivered_on": None}}) as fx:
            results, warnings = carrier_lookup.lookup([("383881342851", "FedEx", None),
                                                       ("1Z999AA10123456784", "UPS", None)])
        fx.assert_called_once_with(["383881342851"])
        self.assertEqual(results["383881342851"]["eta"], date(2026, 9, 30))
        self.assertEqual(warnings, [])

    def test_fedex_failure_is_a_warning_not_a_crash(self):
        with patch.object(fedex_track, "configured", return_value=True), \
             patch.object(fedex_track, "lookup", side_effect=fedex_track.FedExError("HTTP 500")):
            results, warnings = carrier_lookup.lookup([("383881342851", "FedEx", None)])
        self.assertEqual(results, {})
        self.assertIn("HTTP 500", warnings[0])

    def test_missing_keys_skip_lookup(self):
        with patch.object(fedex_track, "configured", return_value=False), \
             patch.object(fedex_track, "lookup") as fx:
            results, warnings = carrier_lookup.lookup([("383881342851", "FedEx", None)])
        fx.assert_not_called()
        self.assertEqual(results, {})
        self.assertEqual(len(warnings), 1)

    def test_no_supported_shipments_no_call(self):
        with patch.object(fedex_track, "lookup") as fx:
            self.assertEqual(carrier_lookup.lookup([("1Z999AA10123456784", "UPS", None)]), ({}, []))
        fx.assert_not_called()


class TestFedExParse(unittest.TestCase):
    def test_estimated_delivery(self):
        # shape of the live response for 383881342851 on 2026-09-29
        r = {"latestStatusDetail": {"code": "IT"},
             "dateAndTimes": [{"type": "ACTUAL_PICKUP", "dateTime": "2026-09-28T20:44:00-05:00"},
                              {"type": "ESTIMATED_DELIVERY", "dateTime": "2026-09-30T17:00:00-07:00"}],
             "estimatedDeliveryTimeWindow": {"window": {}},
             "standardTransitTimeWindow": {"window": {"ends": "2026-09-30T17:00:00-07:00"}}}
        self.assertEqual(fedex_track.parse_result(r), {"eta": date(2026, 9, 30), "delivered_on": None})

    def test_window_fallbacks(self):
        r = {"estimatedDeliveryTimeWindow": {"window": {"begins": "2026-10-01T08:00:00", "ends": "2026-10-02T20:00:00"}}}
        self.assertEqual(fedex_track.parse_result(r)["eta"], date(2026, 10, 2))
        r = {"standardTransitTimeWindow": {"window": {"ends": "2026-10-03T00:00:00"}}}
        self.assertEqual(fedex_track.parse_result(r)["eta"], date(2026, 10, 3))
        self.assertEqual(fedex_track.parse_result({}), {"eta": None, "delivered_on": None})

    def test_delivered(self):
        r = {"latestStatusDetail": {"code": "DL"},
             "dateAndTimes": [{"type": "ACTUAL_DELIVERY", "dateTime": "2026-09-30T14:02:00-07:00"},
                              {"type": "ESTIMATED_DELIVERY", "dateTime": "2026-09-30T17:00:00-07:00"}]}
        self.assertEqual(fedex_track.parse_result(r), {"eta": None, "delivered_on": date(2026, 9, 30)})

    def test_lookup_skips_unknown_numbers(self):
        payload = [{"trackingNumber": "111111111111", "trackResults": [{"error": {"code": "TRACKING.TRACKINGNUMBER.NOTFOUND"}}]},
                   {"trackingNumber": "383881342851", "trackResults": [{"latestStatusDetail": {"code": "IT"},
                    "dateAndTimes": [{"type": "ESTIMATED_DELIVERY", "dateTime": "2026-09-30T17:00:00-07:00"}]}]}]
        with patch.object(fedex_track, "_token", return_value="t"), \
             patch.object(fedex_track, "_track_raw", return_value=payload):
            out = fedex_track.lookup(["111111111111", "383881342851"])
        self.assertEqual(out, {"383881342851": {"eta": date(2026, 9, 30), "delivered_on": None}})

    def test_lookup_batches_by_30(self):
        with patch.object(fedex_track, "_token", return_value="t"), \
             patch.object(fedex_track, "_track_raw", return_value=[]) as raw:
            fedex_track.lookup([f"{i:012d}" for i in range(65)])
        self.assertEqual([len(c.args[1]) for c in raw.call_args_list], [30, 30, 5])


class TestFormat(unittest.TestCase):
    def _order(self, **kw):
        return build_orders([_row("2026-09-20", **kw)])

    def test_confirmation_layout(self):
        o = self._order(items=[{"name": "Chrome Hobby Box", "qty": 2}])[K]
        title, notes = render(o, None, 1, 1, None)
        self.assertEqual(title, "2x Chrome Hobby Box - Topps")
        self.assertEqual(notes.splitlines(), ["A-1001 - Topps", "Sep 20, 2026"])

    def test_shipped_layout(self):
        orders = self._order(merchant="eBay", domain="ebay.com", order_number="01-15070-33009",
                             items=[{"name": "Mew VMAX 114/264 NEAR MINT", "qty": 1}],
                             shipments=[_ship("9400111899223197428490", carrier="USPS")])
        o = orders[("eBay", "01-15070-33009")]
        title, notes = render(o, o.shipments["9400111899223197428490"], 1, 1, None)
        self.assertEqual(title, "Mew VMAX 114/264 NEAR MINT - eBay")
        self.assertEqual(notes.splitlines(), [
            "USPS - 9400111899223197428490",
            "https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223197428490",
            "01-15070-33009 - eBay",
        ])

    def test_status_line_on_top_and_package_suffix(self):
        o = self._order(shipments=[_ship("1Z111"), _ship("1Z222")])[K]
        title, notes = render(o, o.shipments["1Z222"], 2, 2, ETA_UNAVAILABLE)
        self.assertTrue(title.endswith(" - Topps (2 of 2)"))
        self.assertEqual(notes.splitlines()[0], "No ETA - check tracking")

    def test_multi_item_title(self):
        o = self._order(items=[{"name": "Chrome Hobby Box", "qty": 2}, {"name": "Chrome Blaster", "qty": 1}])[K]
        self.assertEqual(render(o, None, 1, 1, None)[0], "2x Chrome Hobby Box, Chrome Blaster - Topps")

    def test_deleted_and_purged_task_stays_dismissed(self):
        link = {"task_id": "gone", "merchant": "Topps", "order_number": "A-1001", "tracking": None}
        order = build_orders([_row("2026-09-20")])[K]
        (a,) = plan_order(order, TaskIndex.build([], [link]), {})
        self.assertEqual(a.kind, "skip_closed")


class TestReviewFixes(unittest.TestCase):
    def test_order_eta_used_when_shipping_email_has_no_date(self):
        rows = [_row("2026-09-24", eta_end="10-02"),
                _row("2026-09-26", items=[], status="shipped", shipments=[_ship("1Z999")])]
        (a,) = _plan(rows)
        self.assertEqual(a.due, date(2026, 10, 2))
        self.assertNotIn(ETA_UNAVAILABLE, a.notes)

    def test_untracked_delivered_email_marks_single_package_delivered(self):
        rows = [_row("2026-09-22", shipments=[_ship("1Z999")]),
                _row("2026-09-24", items=[], status="delivered", shipments=[])]
        sh = build_orders(rows)[K].shipments["1Z999"]
        self.assertEqual((sh.status, sh.delivered_on), ("delivered", date(2026, 9, 24)))

    def test_untracked_delivered_email_marks_every_open_package_without_carrier_info(self):
        rows = [_row("2026-09-22", shipments=[_ship("1Z111"), _ship("1Z222")]),
                _row("2026-09-23", domain="ups.com", merchant=None, order_number=None, items=[],
                     shipments=[_ship("1Z222", status="in_transit", eta_end="09-28")]),
                _row("2026-09-24", items=[], status="delivered", shipments=[])]
        shipments = build_orders(rows)[K].shipments
        self.assertEqual(shipments["1Z111"].status, "delivered")
        self.assertEqual(shipments["1Z222"].status, "in_transit")      # UPS has its own info

    def test_untrusted_tracking_url_dropped(self):
        from orders import Shipment
        from tasks_sync import tracking_link
        self.assertEqual(tracking_link(Shipment("X1", carrier="Costco",
                                                tracking_url="https://evil.example.com/track")), "")
        self.assertEqual(tracking_link(Shipment("X1", carrier="Costco",
                                                tracking_url="http://shipmenttracking.costco.com/x")), "")
        ok = "https://shipmenttracking.costco.com/us/odn/1316734627"
        self.assertEqual(tracking_link(Shipment("X1", carrier="Costco", tracking_url=ok)), ok)
        self.assertTrue(tracking_link(Shipment("1Z9", carrier="UPS")).startswith("https://www.ups.com/"))

    def test_claude_timeout_becomes_claude_error(self):
        import subprocess
        from unittest.mock import patch
        import claude_cli
        with patch("claude_cli.subprocess.run", side_effect=subprocess.TimeoutExpired("claude", 1)):
            with self.assertRaises(claude_cli.ClaudeError):
                claude_cli.run("p", {}, "haiku")
        with patch("claude_cli.subprocess.run", side_effect=FileNotFoundError("claude")):
            with self.assertRaises(claude_cli.ClaudeError):
                claude_cli.run("p", {}, "haiku")

    def test_screen_signature_changes_with_filters(self):
        import gmail_search
        before = gmail_search.screen_signature()
        saved = list(config.NOISE_SUBJECT_PATTERNS)
        config.NOISE_SUBJECT_PATTERNS.append("newword")
        try:
            self.assertNotEqual(before, gmail_search.screen_signature())
        finally:
            config.NOISE_SUBJECT_PATTERNS[:] = saved
        self.assertEqual(before, gmail_search.screen_signature())


def _email(domain, subject, display="", labels=()):
    return {"sender_domain": domain, "display_name": display, "subject": subject, "labels": list(labels)}


class TestHeaderScreen(unittest.TestCase):
    """Real subjects from the user's inbox (Sep 20-27, 2026)."""

    def _verdict(self, e):
        import gmail_search as g
        return ("excluded" if g.is_excluded(e) else "seller" if g.is_seller_mail(e)
                else "read" if g.is_candidate(e) else "noise")

    def test_real_purchase_updates_are_read(self):
        for domain, subject in [
            ("logistics.costco.com", "Your Costco shipment is on its way"),
            ("logistics.costco.com", "Update: Your Costco shipment is delayed"),
            ("orders.costco.com", "Your Costco.com order 1316734627 is confirmed!"),
            ("oe.target.com", "Items have arrived from order #912003763711876!"),
            ("oe.target.com", "Your order will ship by Oct 3"),
            ("notify.macys.com", "Thank you for your order! #4793373224"),
            ("s.fanatics.com", "A package is out for delivery!"),
            ("ebay.com", "Your package is now with its carrier!"),
            ("ebay.com", "OUT FOR DELIVERY: 2026 Topps Chrome #R..."),
            ("emailinfo.bestbuy.com", "Thanks for your order."),
            ("psacard.com", "Thank you for your PSA order"),
            ("ups.com", "UPS Update: Package Scheduled for Delivery Today"),
        ]:
            self.assertEqual(self._verdict(_email(domain, subject)), "read", subject)

    def test_shopify_mail_needs_shop_name(self):
        e = _email("t.shopifyemail.com", "A shipment from order US-14311777-S is on the way", "Topps")
        self.assertEqual(self._verdict(e), "read")
        self.assertEqual(self._verdict({**e, "display_name": "Other Shop"}), "excluded")

    def test_real_seller_mail_is_dropped(self):
        for subject in ["You made the sale for 2026 Bowman Chrome RC #6 Kevin McGonigle Twins",
                        "Re: pacificcardsco sent a message about 2026 Topps MLB x Kaws Box",
                        "Your eBay labels are ready"]:
            self.assertEqual(self._verdict(_email("ebay.com", subject)), "seller", subject)
        self.assertEqual(self._verdict(_email("fanaticscollect.com", "Re: Vault shipping acknowlgement")),
                         "seller")

    def test_real_noise_is_dropped(self):
        for domain, subject in [
            ("ebay.com", "Offer pending reminder: $3.50 for Jacob Misiorowski #1..."),
            ("ebay.com", "moment in time aqua /199: 2 matches"),
            ("ebay.com", "Counteroffer submitted to buyer: $2.25 for 2026 Bowman Chrome I..."),
            ("email.informeddelivery.usps.com", "Your Daily Digest for Sun, 9/27 is ready to view"),
            ("em.pokemon.com", "Halloween Is Coming. So Are Squishmallows."),
            ("macys.com", "Thoughts on what you bought? Write a review!"),
        ]:
            self.assertEqual(self._verdict(_email(domain, subject)), "noise", subject)

    def test_body_prefers_fuller_html_over_stub_text(self):
        import base64
        import gmail_search as g
        b64 = lambda t: base64.urlsafe_b64encode(t.encode()).decode()
        payload = {"parts": [
            {"mimeType": "text/plain", "body": {"data": b64("We'll let you know when your items ship.")}},
            {"mimeType": "text/html", "body": {"data": b64(
                "<p>Pokemon 30th Celebration Poster Collection x2</p><p>Arrives by: Fri. Oct. 02</p>"
                '<a href="https://click.example.com/x">Shop more</a>'
                '<a href="https://www.ups.com/track?tracknum=1Z9">Track package</a>')}},
        ]}
        text = g._body_text(payload)
        self.assertIn("Arrives by: Fri. Oct. 02", text)
        self.assertIn("https://www.ups.com/track?tracknum=1Z9", text)     # tracking link kept
        self.assertNotIn("click.example.com", text)                         # other links dropped


    @staticmethod
    def _html_payload(markup):
        import base64
        return {"mimeType": "text/html",
                "body": {"data": base64.urlsafe_b64encode(markup.encode()).decode()}}

    FANATICS_ITEMS = ('<h1>THANKS FOR YOUR ORDER</h1><p>Order Number: 279-6718-4964</p><p>6 Items : $539.91</p>'
                      '<table><tr><td>2026 Topps Chrome Football Factory Sealed Fanatics Exclusive Mega Box</td></tr>'
                      '<tr><td>Size: No Size Qty: 6 $599.94</td></tr></table>')

    def test_items_survive_invisible_preheader_padding(self):
        import config
        import gmail_search as g
        padding = "&#847;&zwnj;&nbsp;" * 3000          # ~9000 invisible characters
        markup = f'<div style="display:none">Order Details Inside{padding}</div>{self.FANATICS_ITEMS}'
        text = g._body_text(self._html_payload(markup))
        self.assertLess(len(text), 400)
        self.assertIn("Qty: 6", text[:config.EMAIL_BODY_MAX_CHARS])
        self.assertIn("Mega Box", text[:config.EMAIL_BODY_MAX_CHARS])

    def test_long_click_tracking_links_do_not_crowd_out_items(self):
        import config
        import gmail_search as g
        # ESP click-tracking links: contain "track", sit on the retailer's own domain, huge tokens
        links = "".join(f'<a href="https://click.s.fanatics.com/track?qs={"x" * 600}{i}">Link {i}</a>'
                        for i in range(40))
        text = g._body_text(self._html_payload(f"{links}{self.FANATICS_ITEMS}"))
        self.assertNotIn("click.s.fanatics.com", text)
        self.assertIn("Mega Box", text[:config.EMAIL_BODY_MAX_CHARS])

    def test_real_tracking_links_are_still_kept(self):
        import gmail_search as g
        markup = ('<a href="https://www.fedex.com/apps/fedextrack?trknbr=123456789012">Track package</a>'
                  '<a href="https://www.fanatics.com/track?order=279-6718-4964">Track order</a>'
                  '<a href="https://evil.example.com/track?x=1">Track</a>')
        text = g._body_text(self._html_payload(markup))
        self.assertIn("https://www.fedex.com/apps/fedextrack?trknbr=123456789012", text)
        self.assertIn("https://www.fanatics.com/track?order=279-6718-4964", text)
        self.assertNotIn("evil.example.com", text)

class TestRecheckOpenTasks(unittest.TestCase):
    NOW = datetime(2026, 11, 19, 12, tzinfo=PACIFIC)

    @staticmethod
    def _task(tid, title, status="needsAction", updated="2026-11-18T00:00:00.000Z", **extra):
        return {"id": tid, "title": title, "status": status, "updated": updated, **extra}

    def test_itemless_tasks_are_rechecked_even_when_fresh(self):
        import tasks_sync
        tasks = [
            self._task("fresh_itemless", "Order #279-6718-4964 - Fanatics"),
            self._task("fresh_with_items", "6x Mega Box - Fanatics"),
            self._task("stale_with_items", "2x Pack - Topps", updated="2026-10-01T00:00:00.000Z"),
            self._task("done_itemless", "Order #1 - Target", status="completed"),
            self._task("deleted_itemless", "Order #2 - Target", deleted=True),
        ]
        got = {t["id"] for t in tasks_sync.recheck_open_tasks(tasks, self.NOW)}
        self.assertEqual(got, {"fresh_itemless", "stale_with_items"})

    def test_task_both_stale_and_itemless_is_returned_once(self):
        import tasks_sync
        tasks = [self._task("a", "Order #3 - Walmart", updated="2026-10-01T00:00:00.000Z")]
        self.assertEqual(len(tasks_sync.recheck_open_tasks(tasks, self.NOW)), 1)

    def test_fallback_title_prefix_matches_render(self):
        import tasks_sync
        order = Order("279-6718-4964", "Fanatics", date(2026, 10, 28))
        title, _ = tasks_sync.render(order, None, 1, 1, None)
        self.assertTrue(title.startswith(tasks_sync.NO_ITEMS_TITLE_PREFIX))


# ── 2026-11-30 changes ───────────────────────────────────────────────────────

def _ups(date_str, tracking="1Z999", **ship):
    return _row(date_str, domain="ups.com", merchant=None, order_number=None, items=[],
                shipments=[_ship(tracking, **ship)])


class TestStatusPrecedence(unittest.TestCase):
    """#1: live lookup > carrier email (when at least as recent) > latest retailer email."""

    def test_carrier_email_beats_older_retailer_email(self):
        rows = [_row("2026-11-20", shipments=[_ship("1Z999", eta_end="11-25")]),
                _ups("2026-11-22", status="delayed", eta_end="11-27")]
        sh = build_orders(rows)[K].shipments["1Z999"]
        self.assertEqual((sh.status, sh.eta, sh.status_source), ("delayed", date(2026, 11, 27), "carrier"))

    def test_carrier_email_beats_retailer_email_of_the_same_day(self):
        rows = [_ups("2026-11-22", status="out_for_delivery"),
                _row("2026-11-20", shipments=[_ship("1Z999")]),
                _row("2026-11-22", items=[], status="shipped", shipments=[_ship("1Z999", status="in_transit")])]
        self.assertEqual(build_orders(rows)[K].shipments["1Z999"].status, "out_for_delivery")

    def test_newer_retailer_email_beats_stale_carrier_email(self):
        rows = [_row("2026-11-20", shipments=[_ship("1Z999")]),
                _ups("2026-11-21", status="in_transit"),
                _row("2026-11-24", items=[], status="delivered", shipments=[])]
        sh = build_orders(rows)[K].shipments["1Z999"]
        self.assertEqual((sh.status, sh.delivered_on), ("delivered", date(2026, 11, 24)))

    def test_carrier_delivered_is_final(self):
        rows = [_row("2026-11-20", shipments=[_ship("1Z999")]),
                _ups("2026-11-22", status="delivered"),
                _row("2026-11-23", items=[], status="shipped", shipments=[_ship("1Z999", status="in_transit")])]
        self.assertEqual(build_orders(rows)[K].shipments["1Z999"].status, "delivered")

    def test_untracked_out_for_delivery_updates_the_package(self):
        rows = [_row("2026-11-20", shipments=[_ship("1Z999", eta_end="11-28")]),
                _row("2026-11-24", items=[], status="out_for_delivery", shipments=[])]
        (a,) = _plan(rows)
        self.assertEqual(a.due, date(2026, 11, 24))

    def test_untracked_new_date_updates_the_package(self):
        rows = [_row("2026-11-20", shipments=[_ship("1Z999", eta_end="11-25")]),
                _row("2026-11-22", items=[], status="delayed", eta_end="12-02", shipments=[])]
        (a,) = _plan(rows)
        self.assertEqual(a.due, date(2026, 12, 2))

    def test_non_status_email_does_not_outrank_carrier(self):
        rows = [_row("2026-11-20", shipments=[_ship("1Z999")]),
                _ups("2026-11-22", status="out_for_delivery"),
                _row("2026-11-23", items=[], status="other", shipments=[_ship("1Z999", status="other")])]
        self.assertEqual(build_orders(rows)[K].shipments["1Z999"].status, "out_for_delivery")

    def test_lookup_in_transit_overrides_retailer_delivered(self):
        rows = [_row("2026-11-20", shipments=[_ship("383881342851", carrier="FedEx", status="delivered")])]
        task = _task("Retailer: Topps\nOrderRef: A-1001\nTrackingRef: 383881342851")
        (a,) = _plan(rows, [task], lookups={"383881342851": {"eta": date(2026, 11, 26), "delivered_on": None}})
        self.assertEqual(a.due, date(2026, 11, 26))
        self.assertNotIn("Delivered", a.notes)

    def test_lookup_eta_beats_email_out_for_delivery(self):
        rows = [_row("2026-11-20", shipments=[_ship("383881342851", carrier="FedEx", status="out_for_delivery")])]
        (a,) = _plan(rows, lookups={"383881342851": {"eta": date(2026, 11, 21), "delivered_on": None}})
        self.assertEqual(a.due, date(2026, 11, 21))


class TestItemNames(unittest.TestCase):
    """#2: item names that went missing (Costco), were cut off (Walmart) or generic (Fanatics)."""

    @staticmethod
    def _payload(plain=None, markup=None):
        import base64
        enc = lambda t: base64.urlsafe_b64encode(t.encode()).decode()
        parts = []
        if plain is not None:
            parts.append({"mimeType": "text/plain", "body": {"data": enc(plain)}})
        if markup is not None:
            parts.append({"mimeType": "text/html", "body": {"data": enc(markup)}})
        return {"mimeType": "multipart/alternative", "parts": parts}

    def test_html_in_the_plain_text_part_is_cleaned_as_html(self):
        import gmail_search as g
        css = "<style>.x{color:red}</style>" * 400
        plain = (f'<!--[if gte mso 9]><style>.a{{b:c}}</style><![endif]-->{css}<table><tr><td>'
                 "AMC Theatres - Two Movie Tickets</td></tr></table>")
        text = g._body_text(self._payload(plain=plain, markup="<p>short</p>"))
        self.assertIn("AMC Theatres", text[:config.EMAIL_BODY_MAX_CHARS])
        self.assertNotIn("color:red", text)

    def test_product_image_alt_text_is_kept(self):
        import gmail_search as g
        markup = ('<p>Pokemon TCG: 30th Cele... + 1 item</p>'
                  '<img src="x.png" alt="quantity 2 item Pokemon TCG 30th Celebration 4 pack Tin 2ct Bundle">'
                  '<img src="logo.png" alt="Walmart">')
        text = g._body_text(self._payload(markup=markup))
        self.assertIn("Pokemon TCG 30th Celebration 4 pack Tin 2ct Bundle", text)
        self.assertNotIn("Walmart", text)                     # short alt text (logos, icons) dropped

    def test_generic_names_are_not_items(self):
        from extract import is_generic_item_name
        for name in ["Item", "6 Items", "2 items:", "6x Item"]:
            self.assertTrue(is_generic_item_name(name), name)
        self.assertFalse(is_generic_item_name("2026 Topps Chrome Football Factory Sealed Mega Box"))

    def test_later_email_supplies_items_when_first_only_had_a_count(self):
        rows = [_row("2026-11-03", items=[{"name": "Item", "qty": 6}]),
                _row("2026-11-19", items=[{"name": "2026 Topps Chrome Football Mega Box", "qty": 6}])]
        (a,) = _plan(rows)
        self.assertEqual(a.title, "6x 2026 Topps Chrome Football Mega Box - Topps")


class TestNotesFormat(unittest.TestCase):
    """#3 order line with retailer, #4 carrier before the tracking number."""

    def _notes(self, tracking, carrier):
        o = build_orders([_row("2026-11-20", shipments=[_ship(tracking, carrier=carrier)])])[K]
        return render(o, o.shipments[tracking], 1, 1, None)[1].splitlines()

    def test_fedex_is_abbreviated(self):
        self.assertEqual(self._notes("395412345678", "FedEx Ground")[0], "Fd - 395412345678")

    def test_carrier_inferred_from_tracking_format(self):
        self.assertEqual(self._notes("1ZXJ16920327735570", None)[0], "UPS - 1ZXJ16920327735570")
        self.assertEqual(self._notes("9400111899223197428490", None)[0], "USPS - 9400111899223197428490")
        self.assertEqual(self._notes("395412345678", None)[0], "Fd - 395412345678")
        self.assertEqual(self._notes("XYZ123", None)[0], "XYZ123")          # unknown: number alone

    def test_other_named_carrier_kept_as_written(self):
        self.assertEqual(self._notes("D10011223344", "OnTrac")[0], "OnTrac - D10011223344")

    def test_inferred_carrier_gets_a_tracking_link(self):
        self.assertTrue(self._notes("1ZXJ16920327735570", None)[1].startswith("https://www.ups.com/"))

    def test_order_line_has_retailer(self):
        self.assertEqual(self._notes("1Z999", "UPS")[-1], "A-1001 - Topps")


class TestAmazon(unittest.TestCase):
    AMZ = ("Amazon", "112-6132311-7642613")
    LINK = ("https://www.amazon.com/progress-tracker/package?_encoding=UTF8&orderId=112-6132311-7642613"
            "&packageIndex=0&shipmentId=N4XMYCpp0&vt=NOTIFICATIONS&ref_=p_btn_fed_track_package")

    def _email(self, body):
        return {"sender_domain": "shipment-tracking.amazon.com", "display_name": "Amazon.com", "body": body}

    def test_only_orders_to_santa_monica_are_read(self):
        import gmail_search as g
        self.assertFalse(g.wrong_destination(self._email("Arriving Monday | Pacific - SANTA MONICA, CA - On behalf of Pacific Cards Co")))
        self.assertTrue(g.wrong_destination(self._email("Arriving tomorrow | Peter - LOS ANGELES, CA")))
        self.assertTrue(g.wrong_destination(self._email("Peter - LOS ANGELES, CA - On behalf of Pacific Cards Co")))

    def test_other_retailers_are_not_address_filtered(self):
        import gmail_search as g
        self.assertFalse(g.wrong_destination({"sender_domain": "s.fanatics.com", "display_name": "", "body": "x"}))

    def test_track_link_becomes_the_package(self):
        from extract import amazon_shipments
        raw = {"items": [{"name": "Pokemon TCG: 30th Celebration Booster Bundle", "qty": 1}], "status": "shipped",
               "eta_start": None, "eta_end": "11-30"}
        (sh,) = amazon_shipments(f"Order # | 112-6132311-7642613 | Track package | {self.LINK} | ", raw)
        self.assertEqual(sh["tracking"], "AMZ-N4XMYCpp0")
        self.assertNotIn("ref_=", sh["tracking_url"])
        self.assertEqual(sh["eta_end"], "11-30")

    def test_amazon_task_notes(self):
        from extract import amazon_shipments
        raw = _raw(merchant="Amazon", order_number="112-6132311-7642613", status="shipped",
                   items=[{"name": "Booster Bundle", "qty": 1}])
        raw["shipments"] = amazon_shipments(self.LINK, raw)
        row = {"message_id": "m1", "received": "2026-11-27T10:00:00-08:00",
               "sender_domain": "shipment-tracking.amazon.com", "display_name": "Amazon.com", "subject": "", "raw": raw}
        o = build_orders([row])[self.AMZ]
        notes = render(o, o.shipments["AMZ-N4XMYCpp0"], 1, 1, None)[1].splitlines()
        self.assertTrue(notes[0].startswith("Amazon - https://www.amazon.com/progress-tracker/package?"))
        self.assertEqual(notes[1], "112-6132311-7642613 - Amazon")
        self.assertEqual(carrier_lookup.carrier_of("AMZ-N4XMYCpp0", "Amazon"), None)   # no carrier lookup


class TestEditProtection(unittest.TestCase):
    """#5: the user's title, note lines and due date survive later runs."""

    LINK = "Retailer: Topps\nOrderRef: A-1001\nTrackingRef: 1Z999"

    def _first(self, rows, **task_kw):
        """Run once on a task that has no record yet (pre-rollout), return (task, record)."""
        task = _task(self.LINK, **task_kw)
        (a,) = _plan(rows, [task])
        return self._applied(task, a), a.record

    @staticmethod
    def _applied(task, action):
        out = dict(task, title=action.title, notes=action.notes)
        out.pop("due", None)
        if action.due:
            out["due"] = f"{action.due}T00:00:00.000Z"
        return out

    def _again(self, rows, task, record, lookups=None):
        task = dict(task)
        task["_link"] = {**task["_link"], "written": record}
        (a,) = _plan(rows, [task], lookups)
        return a

    ROWS = [_row("2026-11-20", shipments=[_ship("1Z999", eta_end="11-26")])]

    def test_unrecorded_task_is_tool_owned_once(self):
        task, record = self._first(self.ROWS, title="old title", notes="1Z999\nA-1001\nmy note", due="2026-11-01")
        self.assertEqual(task["title"], "Chrome Box - Topps")
        self.assertEqual(task["notes"].splitlines(),
                         ["UPS - 1Z999", "https://www.ups.com/track?tracknum=1Z999", "A-1001 - Topps", "my note"])
        self.assertEqual(task["due"][:10], "2026-11-26")
        self.assertIsNotNone(record)

    def test_first_run_keeps_a_link_the_user_pasted(self):
        task, _ = self._first(self.ROWS, notes="1Z999\nhttps://www.ups.com/track?tracknum=1Z999\nA-1001\n"
                                               "https://example.com/my-invoice")
        self.assertEqual(task["notes"].splitlines()[-1], "https://example.com/my-invoice")
        self.assertEqual(task["notes"].count("ups.com"), 1)

    def test_user_title_is_kept_for_good(self):
        task, record = self._first(self.ROWS)
        task["title"] = "Midnight boxes for Dave"
        a = self._again(self.ROWS, task, record)
        self.assertEqual(a.title, "Midnight boxes for Dave")
        self.assertTrue(a.record["title_locked"])

    def test_added_note_line_survives_a_status_change(self):
        task, record = self._first(self.ROWS)
        task["notes"] += "\nleave at front desk"
        delivered = self.ROWS + [_ups("2026-11-25", status="delivered")]
        a = self._again(delivered, task, record)
        self.assertEqual(a.notes.splitlines()[0], "Delivered Nov 25")
        self.assertEqual(a.notes.splitlines()[-1], "leave at front desk")

    def test_edited_tool_line_is_not_put_back(self):
        task, record = self._first(self.ROWS)
        task["notes"] = task["notes"].replace("A-1001 - Topps", "A-1001 - Topps (Dave's)")
        a = self._again(self.ROWS, task, record)
        self.assertIn("A-1001 - Topps (Dave's)", a.notes.splitlines())
        self.assertNotIn("A-1001 - Topps", a.notes.splitlines())
        self.assertEqual(a.kind, "unchanged")

    def test_unchanged_task_with_record_is_not_rewritten(self):
        task, record = self._first(self.ROWS)
        a = self._again(self.ROWS, task, record)
        self.assertEqual((a.kind, a.record_changed), ("unchanged", False))

    def test_user_due_stands_without_new_carrier_info(self):
        task, record = self._first(self.ROWS)
        task["due"] = "2026-12-05T00:00:00.000Z"
        later = self.ROWS + [_row("2026-11-22", items=[], status="delayed", eta_end="11-28", shipments=[])]
        a = self._again(later, task, record)                    # retailer news doesn't release it
        self.assertEqual(a.due, date(2026, 12, 5))
        b = self._again(later, self._applied(task, a), a.record)
        self.assertEqual(b.due, date(2026, 12, 5))

    def test_user_due_released_by_carrier_email(self):
        task, record = self._first(self.ROWS)
        task["due"] = "2026-12-05T00:00:00.000Z"
        a = self._again(self.ROWS, task, record)
        news = self.ROWS + [_ups("2026-11-24", status="in_transit", eta_end="11-27")]
        b = self._again(news, self._applied(task, a), a.record)
        self.assertEqual(b.due, date(2026, 11, 27))

    def test_user_due_released_only_by_a_changed_lookup_eta(self):
        rows = [_row("2026-11-20", shipments=[_ship("1Z999", carrier="FedEx")])]
        same = {"1Z999": {"eta": date(2026, 11, 26), "delivered_on": None}}
        task = _task(self.LINK)
        (first,) = _plan(rows, [task], same)
        task = self._applied(task, first)
        task["due"] = "2026-12-05T00:00:00.000Z"
        a = self._again(rows, task, first.record, same)
        self.assertEqual(a.due, date(2026, 12, 5))                # same ETA every run: not news
        b = self._again(rows, self._applied(task, a), a.record, {})
        self.assertEqual(b.due, date(2026, 12, 5))                # lookup failed this run: not news
        moved = {"1Z999": {"eta": date(2026, 11, 29), "delivered_on": None}}
        c = self._again(rows, self._applied(task, b), b.record, moved)
        self.assertEqual(c.due, date(2026, 11, 29))

    def test_user_due_released_by_delivery(self):
        task, record = self._first(self.ROWS)
        task["due"] = "2026-12-05T00:00:00.000Z"
        a = self._again(self.ROWS, task, record)
        done = self.ROWS + [_row("2026-11-25", items=[], status="delivered", shipments=[])]
        b = self._again(done, self._applied(task, a), a.record)
        self.assertEqual(b.due, date(2026, 11, 25))

    def test_unrecorded_tasks_are_rechecked(self):
        import tasks_sync
        now = datetime(2026, 11, 30, 12, tzinfo=PACIFIC)
        tasks = [{"id": "a", "title": "Box - Topps", "status": "needsAction", "updated": "2026-11-29T00:00:00.000Z"},
                 {"id": "b", "title": "Box - Topps", "status": "needsAction", "updated": "2026-11-29T00:00:00.000Z"}]
        got = {t["id"] for t in tasks_sync.recheck_open_tasks(tasks, now, {"a"})}
        self.assertEqual(got, {"a"})


class TestBatchMixUps(unittest.TestCase):
    """Claude sometimes carries facts over between emails of one batch (2026-11-30)."""

    MACYS = {"subject": "Delivery update: your package is delayed",
             "body": "Order #: 4815228909 | Tracking #: 1Z9R80500327584316 | Pokemon Ultra Premium Collection"}

    def test_matching_extraction_passes(self):
        from extract import check_against_email
        raw = _raw(order_number="#4815228909", shipments=[_ship("1Z9R80500327584316")])
        self.assertEqual(check_against_email(self.MACYS, raw), (True, raw))

    def test_borrowed_order_number_and_items_are_dropped(self):
        from extract import check_against_email
        raw = _raw(order_number="279-6718-4964", items=[{"name": "Fanatics Mega Box", "qty": 6}],
                   shipments=[_ship("1Z9R80500327584316")])
        ok, cleaned = check_against_email(self.MACYS, raw)
        self.assertFalse(ok)
        self.assertEqual((cleaned["order_number"], cleaned["items"]), (None, []))
        self.assertEqual(len(cleaned["shipments"]), 1)            # its own tracking number stays

    def test_borrowed_tracking_number_is_dropped(self):
        from extract import check_against_email
        raw = _raw(order_number="4815228909", shipments=[_ship("1Z9R80500327584316"), _ship("1ZXJ16920327735570")])
        ok, cleaned = check_against_email(self.MACYS, raw)
        self.assertFalse(ok)
        self.assertEqual([s["tracking"] for s in cleaned["shipments"]], ["1Z9R80500327584316"])
        self.assertEqual(cleaned["order_number"], "4815228909")

    def test_reworded_item_listed_once_per_package(self):
        rows = [_row("2026-11-20", items=[], shipments=[_ship("1Z999", items=[
            "Tie Dye Dumpling Novelty Toy for Kids and Adults Stress Relief Squeeze",
            "Tie Dye Dumpling Novelty Toy for Kids and Adults - Stress Relief Squeeze"])])]
        self.assertEqual(len(build_orders(rows)[K].shipments["1Z999"].items), 1)


class TestWhatNot(unittest.TestCase):
    def _verdict(self, subject, domain="whatnot.com"):
        import gmail_search as g
        e = _email(domain, subject)
        return ("excluded" if g.is_excluded(e) else "seller" if g.is_seller_mail(e)
                else "read" if g.is_candidate(e) else "noise")

    def test_purchase_emails_are_read(self):
        self.assertEqual(self._verdict("Thank you for your purchase from blanton5 on Whatnot!"), "read")
        self.assertEqual(self._verdict("An order from blanton5 was shipped!"), "read")

    def test_own_show_summary_is_seller_mail(self):
        self.assertEqual(self._verdict("Summary of your Whatnot show - CYBER MONDAY $1 STARTS Stadium Club Break Megas!"),
                         "seller")

    def test_own_account_name_is_not_an_item(self):
        from extract import is_generic_item_name
        self.assertTrue(is_generic_item_name("PacificCardsCo"))
        rows = [_row("2026-12-01", domain="whatnot.com", merchant="WhatNot", order_number="1613900195",
                     items=[{"name": "PacificCardsCo", "qty": 1}],
                     shipments=[_ship("9334620762600384523487", carrier=None, eta_end="12-13")])]
        (a,) = _plan(rows)
        self.assertEqual(a.title, "Order #1613900195 - WhatNot")
        self.assertEqual(a.notes.splitlines()[0], "USPS - 9334620762600384523487")
        self.assertEqual(a.due, date(2026, 12, 13))


if __name__ == "__main__":
    unittest.main()
