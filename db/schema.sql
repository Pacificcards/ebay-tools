-- ============================================================
-- ANALYTICS
-- ============================================================
CREATE TABLE IF NOT EXISTS listing_metadata (
    listing_id          TEXT PRIMARY KEY,
    title               TEXT,
    sku                 TEXT,
    current_price       NUMERIC(10,2),
    status              TEXT,                -- 'active', 'active_hidden', 'ended'
    hide_from_search    BOOLEAN,             -- HideFromSearch from Trading API
    hide_reason         TEXT,               -- ReasonHideFromSearch from Trading API
    quantity            INTEGER,            -- Quantity from Trading API (original list quantity)
    quantity_sold       INTEGER,            -- SellingStatus.QuantitySold; remaining = quantity - quantity_sold
    category_id         TEXT,               -- PrimaryCategory.CategoryID (GetItem; backfilled incrementally, rarely changes)
    category_name       TEXT,               -- PrimaryCategory.CategoryName, full breadcrumb (e.g. "Toys & Hobbies:...:CCG Individual Cards")
    start_time          TIMESTAMPTZ,        -- ListingDetails.StartTime from GetMyeBaySelling (when the listing went live; resets on relist)
    condition_id        TEXT,               -- GetItem ConditionID (2750 = graded card, 4000 = ungraded)
    sport_or_game       TEXT,               -- item specific "Sport" (sports cards) or "Game" (TCG)
    grader              TEXT,               -- graded cards only, from condition descriptor 27501: PSA / BGS / TAG ...
    grade               TEXT,               -- graded: "10", "9.5" ...; ungraded: "Raw"
    details_synced_at   TIMESTAMPTZ,        -- when the one-time GetItem detail fetch ran (NULL = not yet)
    details_version     INTEGER,            -- listing_details.DETAILS_VERSION used; a bump refetches every listing
    last_synced_at      TIMESTAMPTZ,        -- when sync_listings last ran
    updated_at          TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS listing_metrics_raw (
    id                  SERIAL PRIMARY KEY,
    listing_id          TEXT NOT NULL,
    date                DATE NOT NULL,
    ctr_ebay_search_page NUMERIC(8,6),  -- eBay's CLICK_THROUGH_RATE; search-results-page only
    impressions_search_and_store INTEGER,  -- LISTING_IMPRESSION_TOTAL: search-results-page + store impressions ONLY (misleadingly named "total" by eBay)
    impressions_search  INTEGER,
    impressions_store   INTEGER,
    impressions_all_sources INTEGER,  -- TOTAL_IMPRESSION_TOTAL: all placements (search, store, promoted, etc.) — matches Seller Hub traffic page
    views_total         INTEGER,
    views_search        INTEGER,
    views_store         INTEGER,
    views_direct        INTEGER,
    views_off_ebay      INTEGER,
    views_other_ebay    INTEGER,
    orders              INTEGER,
    fetched_at          TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(listing_id, date)
);

CREATE TABLE IF NOT EXISTS orders_raw (
    id              SERIAL PRIMARY KEY,
    order_id        TEXT NOT NULL UNIQUE,
    listing_id      TEXT NOT NULL,
    order_date      DATE NOT NULL,
    quantity        INTEGER,
    sale_price      NUMERIC(10,2),
    shipping_price  NUMERIC(10,2),
    title           TEXT,
    group_name      TEXT,
    fetched_at      TIMESTAMPTZ DEFAULT NOW()
);

-- Scrambled eBay buyer ID for counting repeat buyers (traffic_analytics/buyer_keys.py).
ALTER TABLE orders_raw ADD COLUMN IF NOT EXISTS buyer_key TEXT;
CREATE TABLE IF NOT EXISTS buyer_hash_secret (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    secret  TEXT NOT NULL
);
ALTER TABLE buyer_hash_secret ENABLE ROW LEVEL SECURITY;

CREATE TABLE IF NOT EXISTS listing_metrics_computed (
    id                  SERIAL PRIMARY KEY,
    listing_id          TEXT NOT NULL,
    date                DATE NOT NULL,
    ctr_ebay_search_page NUMERIC(8,6),  -- eBay's CLICK_THROUGH_RATE; search-results-page only
    ctr_calculated      NUMERIC(8,6),   -- views_total / impressions_search_and_store
    orders              INTEGER,
    quantity            INTEGER,
    revenue             NUMERIC(10,2),
    conversion_rate     NUMERIC(8,6),
    units_per_view      NUMERIC(8,6),
    units_per_1k_impr   NUMERIC(8,4),
    computed_at         TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(listing_id, date)
);

-- Populated manually: one row per tag per listing (e.g. 'pokemon', 'graded', 'sports')
CREATE TABLE IF NOT EXISTS listing_tags (
    listing_id      TEXT NOT NULL,
    tag             TEXT NOT NULL,
    PRIMARY KEY (listing_id, tag)
);

-- ============================================================
-- P&L — PURCHASE IMPORT QUEUE
-- ============================================================

-- Raw buyer-side transactions from GetMyeBayBuying WonList.
-- Append-only staging table; used to detect new purchases between runs.
CREATE TABLE IF NOT EXISTS ebay_purchases_raw (
    id              SERIAL PRIMARY KEY,
    ebay_item_id    TEXT NOT NULL,
    transaction_id  TEXT NOT NULL,
    title           TEXT,
    seller_id       TEXT,
    purchase_date   DATE NOT NULL,
    quantity        INTEGER NOT NULL DEFAULT 1,
    item_cost       NUMERIC(10,2),
    shipping_cost   NUMERIC(10,2),
    total_cost      NUMERIC(10,2),
    fetched_at      TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(ebay_item_id, transaction_id)
);

-- Unified queue for unreviewed cost records (eBay purchases + manual entries).
-- Auto-populated from ebay_purchases_raw; manual entries inserted directly.
CREATE TABLE IF NOT EXISTS import_queue (
    id              SERIAL PRIMARY KEY,
    source          TEXT NOT NULL,                      -- 'ebay_purchase', 'manual'
    status          TEXT NOT NULL DEFAULT 'pending',    -- 'pending', 'reviewed', 'allocated', 'ignored'
    purchase_date   DATE NOT NULL,
    description     TEXT NOT NULL,
    source_ref      TEXT,                               -- ebay_item_id or receipt ref
    quantity        INTEGER DEFAULT 1,
    unit_cost       NUMERIC(10,2),
    total_cost      NUMERIC(10,2),
    notes           TEXT,
    vendor          TEXT,
    payment_method  TEXT,
    group_name      TEXT,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    reviewed_at     TIMESTAMPTZ
);

-- Links a queue item (cost) to one or more sales. Supports all matching patterns.
CREATE TABLE IF NOT EXISTS purchase_allocations (
    id              SERIAL PRIMARY KEY,
    queue_item_id   INTEGER REFERENCES import_queue(id),
    order_id        TEXT REFERENCES orders_raw(order_id),
    cost_allocated  NUMERIC(10,2) NOT NULL,
    notes           TEXT,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- Per-transaction fees from eBay Finances API (getBillingActivities).
CREATE TABLE IF NOT EXISTS order_fees (
    id                      SERIAL PRIMARY KEY,
    billing_transaction_id  TEXT NOT NULL UNIQUE,
    order_id                TEXT,
    listing_id              TEXT,
    transaction_date        DATE,
    fee_type                TEXT,
    fee_type_description    TEXT,
    amount                  NUMERIC(10,2),
    booking_entry           TEXT,              -- 'CREDIT' or 'DEBIT'
    currency                TEXT DEFAULT 'USD',
    fetched_at              TIMESTAMPTZ DEFAULT NOW()
);

-- Period-level non-COGS operating expenses.
CREATE TABLE IF NOT EXISTS operating_expenses (
    id              SERIAL PRIMARY KEY,
    expense_date    DATE NOT NULL,
    description     TEXT NOT NULL,
    category        TEXT,   -- 'shipping_supplies', 'storage', 'software', 'other'
    amount          NUMERIC(10,2) NOT NULL,
    notes           TEXT,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- SALE BATCHES
-- ============================================================

-- Named groups of sales for aggregated P&L (e.g. cards from one hobby box).
CREATE TABLE IF NOT EXISTS sale_batches (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    notes       TEXT,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

-- Many-to-many: sales assigned to a batch.
CREATE TABLE IF NOT EXISTS batch_sales (
    batch_id    INTEGER REFERENCES sale_batches(id) ON DELETE CASCADE,
    order_id    TEXT REFERENCES orders_raw(order_id),
    PRIMARY KEY (batch_id, order_id)
);

-- ============================================================
-- LISTINGS LISTENER (scaffold — implement later)
-- ============================================================
-- listener_watchlist (search_query, max_price, category)
-- listener_alerts (listing_id, title, price, reference_price, alerted_at)

-- ============================================================
-- MARKET MONITOR
-- ============================================================

-- Daily aggregate snapshot per monitored query.
CREATE TABLE IF NOT EXISTS market_snapshots (
    id            SERIAL PRIMARY KEY,
    query_id      TEXT        NOT NULL,
    name          TEXT,
    date          DATE        NOT NULL,
    listing_count INTEGER,
    new_count     INTEGER,
    gone_count    INTEGER,
    price_min     NUMERIC(10,2),
    price_max     NUMERIC(10,2),
    price_mean    NUMERIC(10,2),
    price_median  NUMERIC(10,2),
    price_p25     NUMERIC(10,2),
    price_p75     NUMERIC(10,2),
    msrp          NUMERIC(10,2),
    fetched_at    TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(query_id, date)
);

-- Per-listing lifespan tracking across daily runs.
-- first_seen / last_seen updated by each fetch run.
-- "new" = first_seen = today; "gone" = last_seen = yesterday.
CREATE TABLE IF NOT EXISTS market_snapshot_items (
    id            SERIAL PRIMARY KEY,
    query_id      TEXT        NOT NULL,
    item_id       TEXT        NOT NULL,
    title         TEXT,
    price         NUMERIC(10,2),
    buying_format TEXT,
    url           TEXT,
    first_seen    DATE        NOT NULL,
    last_seen     DATE        NOT NULL,
    UNIQUE(query_id, item_id)
);

-- Promoted Listings (cost-per-click, on eBay) results by listing, campaign and Pacific day; ad groups added together.
-- Written by traffic_analytics/fetch_ads.py (re-reads the last 14 days each ingest run); read by the PCC Seller Hub's
-- Ad Campaigns tab through the seller_hub_reader login (SELECT on this table only). RLS on: no public API access.
CREATE TABLE IF NOT EXISTS ad_listing_daily (
    day            DATE        NOT NULL,
    listing_id     TEXT        NOT NULL,
    campaign_id    TEXT        NOT NULL,
    listing_title  TEXT,
    impressions    INTEGER     NOT NULL DEFAULT 0,
    clicks         INTEGER     NOT NULL DEFAULT 0,
    ad_fees        NUMERIC(12,2) NOT NULL DEFAULT 0,
    sale_amount    NUMERIC(12,2) NOT NULL DEFAULT 0,
    sold           INTEGER     NOT NULL DEFAULT 0,
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (day, listing_id, campaign_id)
);
ALTER TABLE ad_listing_daily ENABLE ROW LEVEL SECURITY;

-- Whatnot shows (Dogtown Breaks), one row per livestream, filled by traffic_analytics/fetch_whatnot_earnings.
-- Each show's orders are orders_raw rows with order_id 'WN-<ledger id>' and listing_id = livestream_id.
-- group_name is edited on the P&L sheet's WhatNot Shows tab; all the show's orders take it. RLS on: no public API access.
CREATE TABLE IF NOT EXISTS whatnot_shows (
    livestream_id  TEXT PRIMARY KEY,
    title          TEXT,
    show_date      DATE,
    group_name     TEXT,
    orders_total   INTEGER  -- orders that will pay out (not failed/cancelled), from the orders API
);
ALTER TABLE whatnot_shows ENABLE ROW LEVEL SECURITY;
