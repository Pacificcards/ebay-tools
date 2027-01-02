"""TCGplayer lookups for the Watchlist, through its TCGplayer Link column.

- Weekly (`run`): set each active card's Market Price to TCGplayer's Near Mint market price.
- Every listener run (`fill_new_cards`): a row with a link but no Description gets filled in.

 TCGplayer has no open API, so this uses the same
data its product pages load. If TCGplayer refuses a request, the run stops and says so on
Discord: don't add retries or workarounds. A card that can't be read keeps its old price.
"""
import os
import re
import time

import requests

from listener.discord import send_price_problems
from listener.sheets import load_watchlist, write_market_prices, write_new_cards

_HEADERS = {"User-Agent": "PriceCheck/1.0"}
_DELAY = 10  # seconds between requests: the crawl delay in TCGplayer's robots.txt


class Blocked(Exception):
    pass


def _json(resp):
    if resp.status_code in (401, 403, 429):
        raise Blocked(f"TCGplayer refused the request ({resp.status_code})")
    resp.raise_for_status()
    return resp.json()


def _details(product_id: str) -> dict:
    return _json(requests.get(
        f"https://mp-search-api.tcgplayer.com/v2/product/{product_id}/details", headers=_HEADERS, timeout=20))


def near_mint_price(product_id: str, details: dict | None = None) -> float:
    details = details or _details(product_id)
    skus = [int(s["sku"]) for s in details.get("skus") or []
            if s["condition"] == "Near Mint" and s["language"] == "English"]
    if len(skus) != 1:  # e.g. Normal and Reverse Holofoil on one page: don't guess
        raise ValueError(f"{len(skus)} Near Mint English versions on that page")
    time.sleep(_DELAY)
    prices = _json(requests.post(
        "https://mpgateway.tcgplayer.com/v1/pricepoints/marketprice/skus/search?mpfev=1",
        json={"skuIds": skus}, headers=_HEADERS, timeout=20))
    price = prices[0].get("marketPrice") if prices else None
    if not price:
        raise ValueError("no Near Mint market price")
    return float(price)


def _active_pokemon(sheet_id: str) -> list[dict]:
    return [r for r in load_watchlist(sheet_id)
            if str(r.get("Active (Y/N)", "")).strip().upper() == "Y"
            and str(r.get("Category", "")).strip().lower() == "pokemon"]


def _product_id(row: dict) -> str | None:
    m = re.search(r"tcgplayer\.com/product/(\d+)", str(row.get("TCGplayer Link", "")))
    return m.group(1) if m else None


def card_description(details: dict) -> str:
    """eBay search words for the card: "Umbreon (Master Ball Pattern)" + 059/131 -> "Umbreon Master Ball 059/131"."""
    number = (details.get("customAttributes") or {}).get("number")
    if details.get("productLineName") != "Pokemon" or not number:
        raise ValueError("not an English Pokémon single")
    name = details["productName"].replace(f" - {number}", "")
    name = re.sub(r"\bpattern\b", "", re.sub(r"[()\[\]]", " ", name), flags=re.I)
    return " ".join(f"{name} {number}".split())


def _new_cards(sheet_id: str) -> list[dict]:
    """Rows with a TCGplayer link and no Description, unless marked N."""
    return [r for r in load_watchlist(sheet_id)
            if str(r.get("TCGplayer Link", "")).strip() and not str(r.get("Description", "")).strip()
            and str(r.get("Active (Y/N)", "")).strip().upper() != "N"]


def fill_new_cards(sheet_id: str) -> None:
    """Fill in rows that only have a link. One that can't be read is set to N, so it isn't retried
    every run, and reported on Discord."""
    filled, problems = {}, []
    for row in _new_cards(sheet_id):
        link = row["TCGplayer Link"]
        if filled:
            time.sleep(_DELAY)
        try:
            pid = _product_id(row)
            if not pid:
                raise ValueError("not a TCGplayer product link")
            details = _details(pid)
            filled[link] = (card_description(details), near_mint_price(pid, details))
        except (Blocked, requests.RequestException, ValueError, KeyError) as e:
            filled[link] = None
            problems.append(f"{link}: {e if type(e) in (ValueError, Blocked) else 'lookup failed'}. Set to N; change it to Y to try again.")
    if not filled:
        return
    # Re-read, as in run(): the rows may have moved during the lookups
    write_new_cards(sheet_id, [(r, filled[r["TCGplayer Link"]]) for r in _new_cards(sheet_id) if r["TCGplayer Link"] in filled])
    print(f"New cards from TCGplayer links: {filled}")
    if problems:
        send_price_problems(problems, "Could not add a card from its TCGplayer link")


def run(sheet_id: str) -> None:
    prices, problems = {}, []
    for row in _active_pokemon(sheet_id):
        name, pid = str(row["Description"]).strip(), _product_id(row)
        if not pid:
            problems.append(f"{name}: no TCGplayer link")
            continue
        if pid in prices:
            continue
        try:
            prices[pid] = near_mint_price(pid)
        except Blocked as e:
            problems.append(f"{e}. Stopped at {name}.")
            break
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"{name}: {e!r}")
            problems.append(f"{name}: {e if type(e) is ValueError else 'lookup failed'}")
        time.sleep(_DELAY)

    # Lookups take a couple of minutes: re-read so a row moved meanwhile still gets its own price
    updates = []
    for row in _active_pokemon(sheet_id):
        price = prices.get(_product_id(row))
        if price:
            print(f"{row['Description']}: {row['Market Price']} -> {price}")
            updates.append((row["_row_index"], price))
    write_market_prices(sheet_id, updates)
    if problems:
        print("Problems:", problems)
        send_price_problems(problems)


if __name__ == "__main__":
    run(os.environ["GOOGLE_SHEET_ID"])
