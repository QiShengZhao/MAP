"""Consent-gated Shopfront conversion rates by device, from Order analytics only.

Each exposure can convert once, in the same session and device, within 30
minutes and before the next exposure of that kind. Detail views and adds
must refer to the same product. Only aggregates leave the database.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent
from MAPstore.core.database import url_of
from MAPstore.core.db_bindings import ORDER
from MAPstore.services.shop_order.commerce_signal import analytics_environment


DEVICES = ("desktop", "mobile", "tablet")
METRICS = ("search_to_product_click", "product_view_to_add_to_cart", "cart_to_checkout")
MAX_DELAY = timedelta(minutes=30)


def _statement(tenant: str, env: str, since: datetime, until: datetime, dialect: str):
    event = AnalyticsEvent
    device = event.context["device"].as_string()
    product = event.meta["product_id"].as_string()
    has_product = func.length(func.trim(product)).between(1, 36)
    search = event.event.in_(("search", "search_click"))
    detail = event.event.in_(("product_view", "add_to_cart"))
    cart = or_(event.path.in_(("/store/cart", "/store/cart/", "/cart", "/cart/")),
               event.meta["placement"].as_string() == "cart_drawer")
    on_detail = or_(event.path.like("/store/product/_%"), event.path.like("/product/_%"))
    browser = and_(
        event.source_version == "shopfront:consent-v1", event.event_version == 1,
        event.seller_tenant_id.is_(None),
        or_(event.event == "search",
            and_(event.event == "search_click", has_product),
            and_(event.event == "page_view", cart)),
    )
    attributed = and_(
        event.source_version == "shopfront:merchant-consent-v2", event.event_version == 2,
        event.seller_tenant_id == tenant,
        or_(and_(detail, has_product, on_detail), event.event == "begin_checkout"),
    )

    # Order enforces (tenant_id, idempotency_key) uniqueness on writes. Collapse
    # identical same-instant observations as well, including unkeyed imports.
    events = select(
        device.label("device"), event.session_id, event.occurred_at,
        case((search, METRICS[0]), (detail, METRICS[1]), else_=METRICS[2]).label("metric"),
        case((detail, product), else_="").label("subject"),
        event.event.in_(("search", "product_view", "page_view")).label("exposure"),
    ).where(
        event.tenant_id == tenant, event.env == env, event.source == "shopfront",
        event.consent == "granted", event.schema_version == 1,
        event.occurred_at >= since, event.occurred_at < until,
        func.trim(event.session_id) != "", device.in_(DEVICES),
        event.context["placement"].as_string() == "platform",
        or_(browser, attributed),
    ).distinct().subquery()

    # A new exposure supersedes the previous one. Repeated clicks or checkout
    # notifications cannot increment its numerator again. Ties do not prove order.
    fields = events.c
    window = dict(partition_by=(fields.session_id, fields.device, fields.metric, fields.subject),
                  order_by=(fields.occurred_at, fields.exposure))
    timeline = select(
        fields.device, fields.metric, fields.exposure, fields.occurred_at,
        func.lead(fields.occurred_at).over(**window).label("next_at"),
        func.lead(fields.exposure).over(**window).label("next_exposure"),
    ).subquery().c
    if dialect == "sqlite":
        seconds = (func.julianday(timeline.next_at) - func.julianday(timeline.occurred_at)) * 86400
        within = func.round(seconds, 3) <= MAX_DELAY.total_seconds()
    else:
        within = timeline.next_at <= timeline.occurred_at + MAX_DELAY
    converted = and_(timeline.next_exposure.is_(False), timeline.next_at > timeline.occurred_at, within)
    return select(
        timeline.device, timeline.metric, func.count(), func.count().filter(converted)
    ).where(timeline.exposure.is_(True)).group_by(timeline.device, timeline.metric)


def _read_url():
    url = make_url(url_of(ORDER))
    if url.drivername == "postgresql+asyncpg":
        return url
    if url.drivername == "sqlite+aiosqlite" and url.database:
        # Local evidence snapshots must already exist. A typo cannot create an empty DB.
        return url.set(database=Path(url.database).resolve(strict=True).as_uri(),
                       query={"mode": "ro", "uri": "true"})
    raise ValueError("unsupported Order driver")


async def collect(since: datetime, until: datetime) -> dict:
    """Aggregate a half-open UTC interval. Never fall back to another database."""
    since, until = _utc(since), _utc(until)
    tenant = os.environ.get("COMMERCE_PLATFORM_TENANT_ID", "").strip()
    env = analytics_environment(os.environ.get("ENV", "dev"))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,35}", tenant):
        raise ValueError("COMMERCE_PLATFORM_TENANT_ID is required")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,8}", env) or since >= until:
        raise ValueError("invalid environment or time window")
    engine = create_async_engine(_read_url(), hide_parameters=True)
    try:
        async with engine.connect() as db:
            if db.dialect.name == "postgresql":
                await db.execute(text("SET TRANSACTION READ ONLY"))
                await db.execute(text("SELECT set_config('app.tenant_id', :tenant, true), "
                                      "set_config('app.is_service', 'false', true)"), {"tenant": tenant})
            rows = (await db.execute(_statement(tenant, env, since, until, db.dialect.name))).all()
    finally:
        await engine.dispose()
    devices = {device: {metric: {"denominator": 0, "conversions": 0, "rate": None}
                        for metric in METRICS} for device in DEVICES}
    for device, metric, total, converted in rows:
        devices[device][metric] = {"denominator": total, "conversions": converted,
                                   "rate": round(converted / total, 6) if total else None}
    return {
        "store": "platform", "environment": env, "consent": "granted",
        "since": since.isoformat() + "Z", "until_exclusive": until.isoformat() + "Z",
        "count_unit": "exposure", "max_delay_minutes": int(MAX_DELAY.total_seconds() / 60),
        "by_device": devices,
    }


def _utc(value: str | datetime) -> datetime:
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Shopfront conversion report in JSON")
    parser.add_argument("--since", type=_utc, help="Inclusive UTC date or timestamp (default seven days before end)")
    parser.add_argument("--until", type=_utc, help="Exclusive UTC date or timestamp (default now)")
    args = parser.parse_args(argv)
    until = args.until or datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        since = args.since or until - timedelta(days=7)
        if since >= until:
            parser.error("--until must be after --since")
        result = asyncio.run(collect(since, until))
    except Exception:
        # Database exceptions may contain credentials, query binds or server diagnostics.
        print("Report unavailable. Check ORDER_DATABASE_URL, COMMERCE_PLATFORM_TENANT_ID, "
              "ENV and read access to Order analytics_events.", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
