"""Commerce-owned credentials for high-risk ERP-to-Order decisions."""

import hmac
import os
from functools import lru_cache
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException
import redis.asyncio as redis_async


def signing_key(legacy_internal_token: str) -> bytes:
    """Require a dedicated Commerce key; never reuse Thor's internal token."""
    value = os.environ.get("COMMERCE_AFTER_SALES_HMAC_KEY", "")
    encoded = value.encode("utf-8")
    if (len(encoded) < 32 or hmac.compare_digest(
            encoded, (legacy_internal_token or "").encode("utf-8"))):
        raise HTTPException(503, "commerce after-sales signing key unavailable")
    return encoded


def replay_redis_url() -> str:
    """Require a dedicated Commerce replay store without Thor config fallback."""
    value = os.environ.get("COMMERCE_AFTER_SALES_REPLAY_REDIS_URL", "").strip()
    try:
        parsed = urlsplit(value)
        db_path = parsed.path.lstrip("/")
        db_query = parse_qs(parsed.query, keep_blank_values=True).get("db", [])
        valid = (parsed.scheme in {"redis", "rediss"} and parsed.hostname
                 and parsed.port != 0 and not parsed.fragment
                 and (not db_path or db_path.isdecimal())
                 and (not db_query or (len(db_query) == 1 and db_query[0].isdecimal())))
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(503, "commerce after-sales replay store unavailable")
    # A separate env var is not isolation if it resolves to Thor's same Redis
    # logical database. Ignore URL credentials here: even different ACL users
    # can share keys in one DB. Dev may deliberately use DB 1 vs 0.
    shared = os.environ.get("COMMERCE_REDIS_URL", "").strip()
    if shared:
        try:
            old = urlsplit(shared)
            if old.scheme in {"redis", "rediss"} and old.hostname:
                old_query = parse_qs(old.query).get("db", [])
                old_db = old_query[0] if old_query else old.path.lstrip("/") or "0"
                replay_db = db_query[0] if db_query else db_path or "0"
                same_store = (
                    old.hostname.casefold() == parsed.hostname.casefold()
                    and (old.port or 6379) == (parsed.port or 6379)
                    and old_db.isdecimal() and int(old_db) == int(replay_db)
                )
                if same_store:
                    raise HTTPException(503, "commerce after-sales replay store unavailable")
        except ValueError as exc:
            raise HTTPException(503, "commerce after-sales replay store unavailable") from exc
    return value


@lru_cache(maxsize=4)
def _replay_client(url: str):
    return redis_async.from_url(
        url, decode_responses=True, max_connections=50,
        socket_connect_timeout=2, socket_timeout=2)


async def get_replay_redis():
    try:
        return _replay_client(replay_redis_url())
    except (TypeError, ValueError) as exc:
        raise HTTPException(503, "commerce after-sales replay store unavailable") from exc
