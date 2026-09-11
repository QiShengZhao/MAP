"""Seed the MAP Shop demo, or configure production through owner APIs.

The demo mode is intentionally non-production and may use the legacy shared
database compatibility session. Production must use ``--production-config``
which talks to the Order owner over its internal HTTP API; this script never
opens a Catalog/Order ORM session in that mode.

Production audit (no writes)::

    ENV=production python scripts/seed_shop.py --production-config

Production apply requires both explicit gates::

    ENV=production SHOP_CONFIG_APPLY=1 python scripts/seed_shop.py \
        --production-config --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


# Launch defaults use a dedicated US zone plus a non-US global fallback, both
# DDU/DAP. No duty/tax rate or de-minimis waiver is fabricated: when
# tax.collected is false the carrier may collect import duties, taxes, and
# brokerage from the buyer on delivery.
US_ZONE = {
    "name": "United States · Tracked Standard", "countries": ["US"],
    "base_fee_cents": 1499, "addl_item_fee_cents": 0,
    "per_kg_fee_cents": 600, "free_weight_g": 500,
    "free_shipping_threshold_cents": 12500,
    "free_shipping_max_weight_g": 2000, "handling_business_days": 2,
    "transit_min_business_days": 11, "transit_max_business_days": 20,
    "currency": "USD", "warehouse": "Platform cross-border fulfillment",
}

# Initial cross-region destinations used for launch verification. Storefront
# language support is independent from shipping geography: a locale must not
# silently make every country using that language eligible for checkout. Keep
# US in its own zone and expand this list only after a carrier lane is confirmed.
GLOBAL_COUNTRIES = tuple("""
CA GB CN TW HK DE FR ES PT IT NL RU PL SE TR JP KR SG MY TH VN ID IN AU BR ZA AE IL
""".split())

GLOBAL_ZONE = {
    "name": "International Launch Markets · Tracked Standard",
    "countries": list(GLOBAL_COUNTRIES),
    "base_fee_cents": 1999, "addl_item_fee_cents": 0,
    "per_kg_fee_cents": 800, "free_weight_g": 500,
    "free_shipping_threshold_cents": 19900,
    "free_shipping_max_weight_g": 2000, "handling_business_days": 2,
    "transit_min_business_days": 8, "transit_max_business_days": 22,
    "currency": "USD", "warehouse": "Platform cross-border fulfillment",
}

DEFAULT_TAX_RULE = {
    "country": "", "name": "Default (duties and taxes on delivery)",
    "kind": "vat", "rate_bps": 0, "duty_rate_bps": 0,
    "de_minimis_cents": 0, "de_minimis_waives_tax": False, "incoterm": "DDU",
    "price_includes_tax": False, "shipping_taxable": False, "tax_id": "",
    "active": True,
}

US_TAX_RULE = {
    "country": "US", "name": "US imports (DDU/DAP; charges on delivery)",
    "kind": "sales_tax", "rate_bps": 0, "duty_rate_bps": 0,
    "de_minimis_cents": 0, "de_minimis_waives_tax": False, "incoterm": "DDU",
    "price_includes_tax": False, "shipping_taxable": False, "tax_id": "",
    "active": True,
}


def _validate_launch_zones(zones: list[dict]) -> None:
    """Fail closed unless the two canonical launch zones are complete."""
    canonical_names = {US_ZONE["name"], GLOBAL_ZONE["name"]}
    names = [str(row.get("name") or "") for row in zones]
    if len(zones) != 2 or set(names) != canonical_names or len(set(names)) != 2:
        raise RuntimeError(
            "production verification failed: shipping zones must be exactly US and international launch markets")
    us_matches = [row for row in zones
                  if "US" in {str(code).upper() for code in row.get("countries", [])}]
    global_matches = [row for row in zones
                      if row.get("name") == GLOBAL_ZONE["name"]]
    if len(us_matches) != 1 or us_matches[0].get("countries") != ["US"]:
        raise RuntimeError(
            "production verification failed: US must have exactly one US-only zone")
    if len(global_matches) != 1:
        raise RuntimeError(
            "production verification failed: international launch zone is missing or duplicated")
    global_countries = {str(code).upper() for code in global_matches[0].get("countries", [])}
    if "US" in global_countries or global_countries != set(GLOBAL_COUNTRIES):
        raise RuntimeError(
            "production verification failed: international zone does not match the approved launch markets")
    all_codes = [str(code).strip().upper() for row in zones
                 for code in row.get("countries", [])]
    if any(len(code) != 2 or not code.isalpha() for code in all_codes):
        raise RuntimeError(
            "production verification failed: shipping zone has invalid country code")
    if len(all_codes) != len(set(all_codes)):
        raise RuntimeError(
            "production verification failed: shipping zones overlap")
    launch_markets = {"US", *GLOBAL_COUNTRIES}
    if set(all_codes) != launch_markets:
        raise RuntimeError(
            "production verification failed: approved launch markets are missing or unexpected")


def _validate_default_tax_rules(rules: list[dict]) -> None:
    defaults = [row for row in rules if row.get("country", "") == ""]
    us_rules = [row for row in rules if row.get("country", "") == "US"]
    if (len(defaults) != 1 or defaults[0].get("incoterm") != "DDU"
            or len(us_rules) != 1 or us_rules[0].get("incoterm") != "DDU"):
        raise RuntimeError(
            "production verification failed: default and US tax rules must be DDU")


def _request_json(method: str, url: str, headers: dict[str, str], body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={**headers, **({"Content-Type": "application/json"} if data else {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"{method} {url} failed: {exc.code} {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"{method} {url} unavailable: {exc.reason}") from exc


def _production_config(*, apply: bool) -> dict:
    """Reconcile launch defaults through the Order owner HTTP API.

    Both GET audits and POST/PUT mutations are idempotent. ``apply`` is only
    true after the CLI and environment gates have passed.
    """
    _validate_launch_zones([US_ZONE, GLOBAL_ZONE])
    _validate_default_tax_rules([DEFAULT_TAX_RULE, US_TAX_RULE])
    token = os.environ.get("INTERNAL_TOKEN", "")
    if not token:
        raise RuntimeError("INTERNAL_TOKEN is required for production config")
    platform_url = os.environ.get("PLATFORM_SERVICE_URL", "http://api:8000").rstrip("/")
    order_url = os.environ.get("ORDER_SERVICE_URL", "http://shop-order:8000").rstrip("/")
    catalog_url = os.environ.get("CATALOG_SERVICE_URL", "http://shop-catalog:8000").rstrip("/")
    internal = {"X-Internal-Token": token}
    tenant_id = os.environ.get("PLATFORM_TENANT_ID", "")
    if not tenant_id:
        tenant_id = _request_json("GET", f"{platform_url}/internal/platform/tenant", internal)["tenant_id"]
    headers = {**internal, "X-Platform-Tenant-ID": tenant_id}

    zone_endpoint = f"{order_url}/internal/platform-admin/shipping-zones"
    tax_endpoint = f"{order_url}/internal/platform-admin/tax-rules"
    zones = _request_json("GET", zone_endpoint, headers).get("zones", [])
    tax_payload = _request_json("GET", tax_endpoint, headers)
    rules = tax_payload.get("tax_rules", tax_payload.get("rules", []))
    changes: list[dict] = []

    unknown_zone_names = sorted({str(row.get("name") or "") for row in zones}
                                - {US_ZONE["name"], GLOBAL_ZONE["name"]})
    if unknown_zone_names:
        raise RuntimeError(
            "production config found non-canonical shipping zones; migrate their product/price references before global launch")

    for desired_zone in (US_ZONE, GLOBAL_ZONE):
        matching = [row for row in zones
                    if row.get("name") == desired_zone["name"]]
        if len(matching) > 1:
            raise RuntimeError(f"production config has duplicate zone: {desired_zone['name']}")
        existing_zone = matching[0] if matching else None
        zone_changed = any(existing_zone is None or existing_zone.get(key) != value
                           for key, value in desired_zone.items())
        changes.append({"resource": "shipping_zone", "name": desired_zone["name"],
                        "action": "create" if existing_zone is None else
                        ("update" if zone_changed else "unchanged")})
        if apply and zone_changed:
            method = "POST" if existing_zone is None else "PUT"
            url = (zone_endpoint if existing_zone is None
                   else f"{zone_endpoint}/{existing_zone['id']}")
            _request_json(method, url, headers, desired_zone)

    for desired in (DEFAULT_TAX_RULE, US_TAX_RULE):
        existing = next((row for row in rules if row.get("country", "") == desired["country"]), None)
        changed = any(existing is None or existing.get(key) != value
                      for key, value in desired.items())
        changes.append({"resource": "tax_rule", "country": desired["country"] or "default",
                        "action": "create" if existing is None else ("update" if changed else "unchanged")})
        if apply and changed:
            method = "POST" if existing is None else "PUT"
            url = tax_endpoint if existing is None else f"{tax_endpoint}/{existing['id']}"
            _request_json(method, url, headers, desired)

    product_list_endpoint = f"{catalog_url}/internal/catalog/products/list"
    product_update_endpoint = f"{catalog_url}/internal/catalog/products/update"

    def list_all_products() -> list[dict]:
        products: list[dict] = []
        page = 1
        while True:
            payload = _request_json(
                "POST", product_list_endpoint, internal,
                {"tenant_id": tenant_id, "page": page, "page_size": 100})
            rows = payload.get("products", [])
            total = int(payload.get("total") or 0)
            if not isinstance(rows, list):
                raise RuntimeError("Catalog product list returned an invalid payload")
            products.extend(rows)
            if len(products) >= total:
                return products
            if not rows:
                raise RuntimeError("Catalog product pagination stopped before total")
            page += 1

    products = list_all_products()
    bound_products = [row for row in products if row.get("zone_id")]
    changes.append({
        "resource": "catalog_product_zone_binding",
        "action": "update" if bound_products else "unchanged",
        "count": len(bound_products),
    })
    if apply:
        for row in bound_products:
            product_id = str(row.get("id") or "")
            if not product_id:
                raise RuntimeError("Catalog product snapshot is missing id")
            _request_json(
                "POST", product_update_endpoint, internal,
                {"tenant_id": tenant_id, "product_id": product_id,
                 "patch": {"zone_id": None},
                 "operation_id": f"global-zone-unbind-v1:{product_id}"})

    if apply:
        final_zone = _request_json("GET", zone_endpoint, headers).get("zones", [])
        final_payload = _request_json("GET", tax_endpoint, headers)
        final_rules = final_payload.get("tax_rules", final_payload.get("rules", []))
        zone = next((row for row in final_zone if row.get("name") == US_ZONE["name"]), None)
        us_rule = next((row for row in final_rules if row.get("country") == "US"), None)
        _validate_launch_zones(final_zone)
        _validate_default_tax_rules(final_rules)
        if any(row.get("zone_id") for row in list_all_products()):
            raise RuntimeError(
                "production verification failed: globally sold products remain bound to one shipping zone")
        if (not us_rule or us_rule.get("de_minimis_waives_tax")
                or us_rule.get("de_minimis_cents", 0) != 0):
            raise RuntimeError("production verification failed: US DDU rule is not fail-closed")
    return {"applied": apply, "tenant_id": tenant_id, "changes": changes}


async def _demo_seed() -> None:
    """Legacy demo seed; never callable in production."""
    # Imports stay inside this function so production config cannot cross the
    # Platform/Catalog/Order database boundary even accidentally.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from sqlalchemy import select
    from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
    from MAPstore.backend.domain.catalog_models import Product, ShopCategory
    from MAPstore.backend.domain.commerce_order_models import ShippingZone, TaxRule
    from thor_platform.db import session_factory

    categories = [
        {"slug": "drinkware", "name": "Drinkware", "sort_order": 10, "description": "Mugs and bottles."},
        {"slug": "bags", "name": "Bags", "sort_order": 20, "description": "Totes and carriers."},
        {"slug": "accessories", "name": "Accessories", "sort_order": 30, "description": "Stickers and small goods."},
    ]
    products = [
        {"name": "MAP Ceramic Mug", "description": "Matte-glazed 350 ml ceramic mug with the MAP monogram.", "price_cents": 1699, "stock": 120, "weight_g": 420, "category": "drinkware"},
        {"name": "MAP Canvas Tote", "description": "Heavyweight 12 oz cotton tote, reinforced handles.", "price_cents": 2299, "stock": 80, "weight_g": 300, "category": "bags"},
        {"name": "MAP Sticker Pack", "description": "Twelve die-cut vinyl stickers, weatherproof.", "price_cents": 899, "stock": 300, "weight_g": 60, "category": "accessories"},
    ]
    async with session_factory() as db:
        tenant = await db.scalar(select(Tenant).where(Tenant.slug == PLATFORM_TENANT_SLUG))
        if not tenant:
            tenant = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                            plan="enterprise", commerce_kind="self_operated")
            db.add(tenant)
            await db.flush()
        zones = {}
        for desired_zone in (US_ZONE, GLOBAL_ZONE):
            zone = await db.scalar(select(ShippingZone).where(
                ShippingZone.tenant_id == tenant.id,
                ShippingZone.name == desired_zone["name"]))
            if zone:
                for key, value in desired_zone.items(): setattr(zone, key, value)
            else:
                zone = ShippingZone(tenant_id=tenant.id, **desired_zone)
                db.add(zone)
                await db.flush()
            zones[desired_zone["name"]] = zone
        # Demo follows the same launch-safe DDU rules as production.
        for desired in (DEFAULT_TAX_RULE, US_TAX_RULE):
            row = await db.scalar(select(TaxRule).where(
                TaxRule.tenant_id == tenant.id, TaxRule.country == desired["country"]))
            if row:
                for key, value in desired.items(): setattr(row, key, value)
            else:
                db.add(TaxRule(tenant_id=tenant.id, **desired))
        cat_by_slug = {}
        for spec in categories:
            row = await db.scalar(select(ShopCategory).where(
                ShopCategory.tenant_id == tenant.id, ShopCategory.slug == spec["slug"]))
            if row:
                for key, value in spec.items(): setattr(row, key, value)
            else:
                row = ShopCategory(tenant_id=tenant.id, **spec)
                db.add(row)
                await db.flush()
            cat_by_slug[spec["slug"]] = row
        for spec in products:
            category = spec["category"]
            fields = {key: value for key, value in spec.items() if key != "category"}
            fields.update(payment_provider="stripe", active=True, currency="USD",
                          category_id=cat_by_slug[category].id, zone_id=None)
            row = await db.scalar(select(Product).where(
                Product.tenant_id == tenant.id, Product.name == spec["name"]))
            if row:
                for key, value in fields.items(): setattr(row, key, value)
            else:
                db.add(Product(tenant_id=tenant.id, **fields))
        await db.commit()
        print("shop demo seed complete")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production-config", action="store_true",
                        help="reconcile international launch shipping/tax defaults over owner HTTP APIs")
    parser.add_argument("--apply", action="store_true",
                        help="apply production config; requires SHOP_CONFIG_APPLY=1")
    args = parser.parse_args()
    production = os.environ.get("ENV", "dev").strip().lower() == "production"
    if production and not args.production_config:
        raise SystemExit("refusing legacy ORM demo seed in production; use --production-config")
    if args.apply and not args.production_config:
        raise SystemExit("--apply is only valid with --production-config")
    if args.apply and os.environ.get("SHOP_CONFIG_APPLY") != "1":
        raise SystemExit("production apply requires SHOP_CONFIG_APPLY=1")
    if args.production_config:
        print(json.dumps(_production_config(apply=args.apply), ensure_ascii=False, indent=2))
        return
    import asyncio
    asyncio.run(_demo_seed())


if __name__ == "__main__":
    main()
