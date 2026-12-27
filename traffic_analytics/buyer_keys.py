"""Scrambled buyer IDs, so repeat buyers can be counted without storing names.

orders_raw.buyer_key is an HMAC of the buyer's eBay username (or the ID eBay returns in its
place). The username itself is never stored or logged: this repo and its Actions logs are
public. The HMAC secret lives only in the database.
"""
import hashlib
import hmac
import secrets

SCHEMA = """
CREATE TABLE IF NOT EXISTS buyer_hash_secret (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    secret  TEXT NOT NULL
);
ALTER TABLE buyer_hash_secret ENABLE ROW LEVEL SECURITY;
ALTER TABLE orders_raw ADD COLUMN IF NOT EXISTS buyer_key TEXT;
"""


def ensure_schema_and_secret(cur) -> str:
    """Create the column and secret table if missing, and return the HMAC secret."""
    cur.execute(SCHEMA)
    cur.execute(
        "INSERT INTO buyer_hash_secret (id, secret) VALUES (1, %s) ON CONFLICT (id) DO NOTHING",
        (secrets.token_hex(32),),
    )
    cur.execute("SELECT secret FROM buyer_hash_secret WHERE id = 1")
    return cur.fetchone()[0]


def buyer_key(secret: str, username: str | None) -> str | None:
    name = (username or "").strip()
    if not name:
        return None
    return hmac.new(secret.encode(), name.encode(), hashlib.sha256).hexdigest()
