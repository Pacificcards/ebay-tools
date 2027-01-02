"""Checks on each new listing before it alerts: the right card, raw, English, Near Mint, and its
price with shipping to Los Angeles. Uses the seller's own listing fields first, then title words."""
import os
import re

import requests

from listener.ebay import BROWSE_BASE, _headers

# eBay works out calculated shipping for this zip. The real one is a secret (public repo); the default is downtown LA.
_SHIP_TO = f"contextualLocation=country%3DUS%2Czip%3D{os.environ.get('SHIP_TO_ZIP') or '90012'}"
_NEAR_MINT = "near mint or better"

# "HP60" and "60 HP" are a Pokémon's hit points (always a multiple of 10), not Heavily Played.
# The number in "173/165 HP" is the set size, so that one still means Heavily Played.
_HIT_POINTS = re.compile(r"\bhp\s*\d{1,2}0\b|(?<![\w/])\d{1,2}0\s*hp\b", re.I)
_TITLE_WORDS = {
    "not Near Mint": r"lp|mp|hp|dm|dmg|damaged?|(?:lightly|moderately|heavily)\s+played|played|creased?|poor",
    "graded": r"(?:psa|bgs|cgc|sgc|tag(?!\s*team)|ace(?!\s*spec))(?!\s*(?:10\s*)?(?:ready|worthy|candidate|potential|contender|\?))|graded|slab(?:bed)?",
    "not English": r"japan(?:ese)?|jpn?|korean?|chinese|german|french|italian|spanish|portuguese|thai|indonesian",
    "not a single card": r"lot|bundle|proxy|custom|pick|choose",
}
_TITLE_RULES = [(reason, re.compile(rf"\b(?:{words})\b", re.I)) for reason, words in _TITLE_WORDS.items()]


def fetch_details(token: str, item_id: str) -> dict | None:
    """The full listing, or None for a listing with several variations ("pick your card")."""
    resp = requests.get(
        f"{BROWSE_BASE}/item/get_item_by_legacy_id",
        headers={**_headers(token), "X-EBAY-C-ENDUSERCTX": _SHIP_TO},
        params={"legacy_item_id": item_id}, timeout=20,
    )
    if resp.status_code == 400 and any(e.get("errorId") == 11006 for e in resp.json().get("errors", [])):
        return None
    resp.raise_for_status()
    return resp.json()


def shipping_cost(details: dict) -> float | None:
    """Cheapest shipping to Los Angeles, or None if it doesn't ship there."""
    costs = [float(o["shippingCost"]["value"]) for o in details.get("shippingOptions") or [] if o.get("shippingCost")]
    return min(costs) if costs else None


def _aspect(details: dict, name: str) -> str:
    return next((a["value"] for a in details.get("localizedAspects") or [] if a["name"] == name), "")


def card_number(description: str) -> tuple[str, str, str] | None:
    """(letters, number, set size) from a Watchlist description: "Charizard ex 199/165", "pikachu tg05"."""
    found = re.findall(r"(?<![\w/])#?([a-z]{0,5}?)0*(\d{1,3})(?:/[a-z]*0*(\d+))?(?![\w/])", description, re.I)
    if not found:
        return None
    return max(found, key=lambda f: (bool(f[2]), bool(f[0])))


def _has_number(text: str, number: tuple[str, str, str]) -> bool:
    letters, num, size = number
    for m in re.finditer(rf"(?<![\w/]){letters}[\s#-]*0*{num}(?!\d)(?:\s*/\s*[a-z]*0*(\d+))?", text, re.I):
        if not (size and m.group(1)) or m.group(1) == size:
            return True
    return False


def reject_reason(details: dict, description: str, category: str) -> str | None:
    """Why this listing isn't the raw, English, Near Mint card in `description`, or None if it is."""
    title = details.get("title", "")
    if details.get("conditionId") != "4000":
        return "graded"
    conditions = [v.get("content", "") for d in details.get("conditionDescriptors") or []
                  if d.get("name") == "Card Condition" for v in d.get("values") or []]
    if [c.lower() for c in conditions] != [_NEAR_MINT]:
        return f"condition is {', '.join(conditions) or 'blank'}"
    language = _aspect(details, "Language")
    if language and language.lower() != "english":
        return f"language is {language}"
    for reason, pattern in _TITLE_RULES:
        m = pattern.search(_HIT_POINTS.sub(" ", title))
        if m:
            return f"{reason} (title says {m.group(0)})"
    number = card_number(description) if category.strip().lower() == "pokemon" else None
    if number and not _has_number(title, number) and not _has_number(_aspect(details, "Card Number"), number):
        return "different card number"
    return None


def check_listing(token: str, listing: dict, row: dict, min_price: float, max_price: float) -> tuple[float, str | None]:
    """(shipping to Los Angeles, why to skip this listing or None). Raises if eBay can't be read."""
    details = fetch_details(token, listing["item_id"])
    if details is None:
        return 0.0, "several cards in one listing"
    shipping = shipping_cost(details)
    if shipping is None:
        return 0.0, "doesn't ship to Los Angeles"
    reason = reject_reason(details, row["Description"], str(row.get("Category", "")))
    total = listing["price"] + shipping
    if not reason and not min_price <= total <= max_price:
        reason = f"${total:.2f} with shipping is outside the limits"
    return shipping, reason
