"""
Fold cached per-email extractions into one state per order, oldest email first.

Delivery status sources, highest first (#1, decided 2026-11-30):
  1. live carrier lookup (applied later, in tasks_sync.plan_order)
  2. carrier email (UPS/FedEx/...), matched by tracking number - when at least as recent as
     the latest retailer email; a carrier "delivered" is final
  3. retailer email, by tracking number or (no tracking) by order number - the latest wins
Each source is folded separately per package, then resolved by _resolve().

Pure logic (no network) so it's fully unit-testable.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import config
from extract import (is_carrier_domain, is_generic_item_name, normalize_merchant, normalize_order_number,
                     resolve_date, resolve_range, slug)

PACIFIC = ZoneInfo(config.TIMEZONE)

_IN_TRANSIT = {"shipped", "in_transit", "scheduled_tomorrow", "delayed"}


@dataclass
class _State:
    """What one source (carrier emails, or retailer emails) says about a package."""
    status: str | None = None
    eta: date | None = None
    ofd_date: date | None = None
    delivered_on: date | None = None
    ref: date | None = None          # date of the latest email that said anything

    def apply(self, status: str, ref: date, delivered_on: str | None, eta: date | None) -> None:
        informative = bool(eta)
        if self.status != "delivered":                   # delivered is terminal within a source
            if status == "delivered":
                self.status, self.delivered_on = "delivered", resolve_date(delivered_on, ref) or ref
                informative = True
            elif status == "out_for_delivery":
                self.status, self.ofd_date = status, ref     # overrides a prior Delayed
                informative = True
            elif status in _IN_TRANSIT:
                self.status = status
                informative = True
                if status == "scheduled_tomorrow":
                    self.eta = ref + timedelta(days=1)       # an explicit date in the same email wins
        if eta:
            self.eta = eta                                   # latest email wins (delays move it later)
        if informative:
            self.ref = ref if self.ref is None else max(self.ref, ref)


@dataclass
class Shipment:
    tracking: str
    carrier: str | None = None
    tracking_url: str | None = None
    items: list[str] = field(default_factory=list)
    status: str = "shipped"
    eta: date | None = None
    ofd_date: date | None = None
    delivered_on: date | None = None
    status_source: str | None = None                 # "carrier" | "retailer" | "lookup"
    carrier_ref: date | None = None                  # latest carrier email about this package
    retailer: _State = field(default_factory=_State, repr=False)
    carrier_mail: _State = field(default_factory=_State, repr=False)

    @property
    def is_delivered(self) -> bool:
        return self.status == "delivered"


@dataclass
class Order:
    order_number: str
    merchant: str
    order_date: date
    items: dict = field(default_factory=dict)        # slug -> {"name", "qty"}
    eta: date | None = None                          # order-level delivery estimate (pre-tracking)
    cancelled: bool = False
    refund_amount: str | None = None
    cancel_date: date | None = None
    delivered_on: date | None = None                 # order-level "delivered" without tracking
    shipments: dict = field(default_factory=dict)    # tracking -> Shipment (first-seen order)


def email_date(row: dict) -> date:
    return datetime.fromisoformat(row["received"]).astimezone(PACIFIC).date()


def _merchant(row: dict) -> str | None:
    return normalize_merchant(row["sender_domain"], row["display_name"], row["raw"].get("merchant"))


def _apply_shipments(order: Order, raw: dict, ref: date, from_carrier: bool) -> None:
    for s in raw.get("shipments", []):
        tracking = s["tracking"].strip()
        if not tracking or tracking.lstrip("#") == order.order_number:
            continue                                 # an order number is not a tracking number
        sh = order.shipments.setdefault(tracking, Shipment(tracking))
        sh.carrier = s.get("carrier") or sh.carrier
        sh.tracking_url = s.get("tracking_url") or sh.tracking_url
        for name in s.get("items", []):
            # the same item reworded (or once cut off, once in full) counts once
            if slug(name) and slug(name) not in {slug(n) for n in sh.items} and not is_generic_item_name(name):
                sh.items.append(name)
        state = sh.carrier_mail if from_carrier else sh.retailer
        state.apply(s.get("status", "other"), ref, s.get("delivered_on"),
                    resolve_range(s.get("eta_start"), s.get("eta_end"), ref))


def _apply_order_level(order: Order, raw: dict, ref: date, eta: date | None) -> None:
    """A retailer email with an order number but no tracking number updates the order's open
    packages. With several packages it can't tell them apart, so it only updates those that no
    carrier email has reported on (decided 2026-11-30); with one package, precedence decides."""
    targets = [sh for sh in order.shipments.values()
               if sh.retailer.status != "delivered" and sh.carrier_mail.status != "delivered"]
    if len(order.shipments) > 1:
        targets = [sh for sh in targets if sh.carrier_mail.ref is None]
    for sh in targets:
        sh.retailer.apply(raw.get("status", "other"), ref, None, eta)


def _resolve(sh: Shipment) -> None:
    """Pick the winning source per package: a carrier email at least as recent as the latest
    retailer email wins, and a carrier "delivered" is always final."""
    c, r = sh.carrier_mail, sh.retailer
    if c.ref and (c.status == "delivered" or r.ref is None or c.ref >= r.ref):
        primary, secondary, src = c, r, "carrier"
    else:
        primary, secondary, src = r, c, "retailer"
    if not primary.status and secondary.status:
        primary, secondary, src = secondary, primary, ("retailer" if src == "carrier" else "carrier")
    sh.status = primary.status or "shipped"
    sh.ofd_date, sh.delivered_on = primary.ofd_date, primary.delivered_on
    sh.eta = primary.eta or secondary.eta
    sh.status_source = src if primary.status else None
    sh.carrier_ref = c.ref


def build_orders(rows: list[dict]) -> dict[tuple, Order]:
    """rows: cache rows (metadata + "raw"). Returns {(merchant, order_number): Order}.

    Keyed by merchant too: small shops commonly share order numbers like #1001.
    """
    start = datetime.fromisoformat(config.TRACKING_START)
    rows = sorted((r for r in rows if datetime.fromisoformat(r["received"]) >= start),
                  key=lambda r: r["received"])
    orders: dict[tuple, Order] = {}
    tracking_owner: dict[str, tuple] = {}

    # Pass 1: which orders exist, and which tracking numbers belong to them.
    for row in rows:
        raw = row["raw"]
        number = normalize_order_number(raw.get("order_number"))
        merchant = _merchant(row)
        if not (raw.get("is_order_email") and raw.get("is_purchase")
                and raw.get("is_physical_goods", True) and number and merchant):
            continue
        if merchant in config.EXCLUDED_MERCHANTS:
            continue
        key = (merchant, number)
        if key not in orders:
            orders[key] = Order(number, merchant, email_date(row))
        for s in raw.get("shipments", []):
            tracking_owner.setdefault(s["tracking"].strip(), key)

    # Pass 2: apply every email chronologically. Carrier-only emails (no order number)
    # attach through a tracking number; unknown trackings are ignored, which also drops
    # carrier mail about packages the user is sending out.
    for row in rows:
        raw = row["raw"]
        if not raw.get("is_order_email"):
            continue
        ref = email_date(row)
        key = (_merchant(row), normalize_order_number(raw.get("order_number")))
        if key not in orders:
            owners = {tracking_owner.get(s["tracking"].strip()) for s in raw.get("shipments", [])}
            owners.discard(None)
            if len(owners) != 1:
                continue
            key = owners.pop()
        order = orders[key]
        order.order_date = min(order.order_date, ref)
        if not order.items:
            # items come from the first email that lists any (usually the confirmation);
            # later emails often reword names, which would otherwise list items twice.
            # A count ("6 Items") or a bare "Item" is not a name: keep looking.
            for item in raw.get("items", []):
                k = slug(item["name"])
                if k and not is_generic_item_name(item["name"]):
                    order.items.setdefault(k, {"name": item["name"], "qty": item.get("qty") or 1})
        from_carrier = is_carrier_domain(row["sender_domain"])
        eta = resolve_range(raw.get("eta_start"), raw.get("eta_end"), ref)
        if eta:
            order.eta = eta
        if raw.get("status") == "cancelled" and raw.get("full_cancellation"):
            order.cancelled = True
            order.refund_amount = raw.get("refund_amount")
            order.cancel_date = ref
        if raw.get("status") == "delivered" and not raw.get("shipments"):
            order.delivered_on = order.delivered_on or ref
        if not from_carrier and not raw.get("shipments"):
            _apply_order_level(order, raw, ref, eta)
        _apply_shipments(order, raw, ref, from_carrier)

    for order in orders.values():
        for sh in order.shipments.values():
            _resolve(sh)
    return orders
