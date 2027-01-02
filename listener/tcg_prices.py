"""Weekly: set each active card's Market Price to TCGplayer's Near Mint market price.

Reads the Watchlist's TCGplayer Link column. TCGplayer has no open API, so this uses the same
data its product pages load. If TCGplayer refuses a request, the run stops and says so on
Discord: don't add retries or workarounds. A card that can't be read keeps its old price.
"""
import os
import re
import time

import requests

from listener.discord import send_price_problems
from listener.sheets import load_watchlist, write_market_prices

_HEADERS = {"User-Agent": "PriceCheck/1.0"}
_DELAY = 10  # seconds between requests: the crawl delay in TCGplayer's robots.txt


class Blocked(Exception):
    pass


def _json(resp):
    if resp.status_code in (401, 403, 429):
        raise Blocked(f"TCGplayer refused the request ({resp.status_code})")
    resp.raise_for_status()
    return resp.json()


def near_mint_price(product_id: str) -> float:
    details = _json(requests.get(
        f"https://mp-search-api.tcgplayer.com/v2/product/{product_id}/details", headers=_HEADERS, timeout=20))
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
