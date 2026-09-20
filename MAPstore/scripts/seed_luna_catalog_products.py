"""Create one public, sellable Luna Image2 product for every platform category.

The script is deliberately an operator-facing, repeatable job rather than a
database seed.  It talks to Catalog's internal HTTP API, uses a stable
``source + external_id`` for import idempotency, and reuses a stable product
slug when a previous run was interrupted before its import reference was
written.  Product images are intentionally absolute storefront paths owned by
the parallel Luna Image2 job.

Typical production invocation (inside the ``shop-catalog`` container)::

    INTERNAL_TOKEN=... CATALOG_APPLY=1 \
      python MAPstore/scripts/seed_luna_catalog_products.py \
      --manifest MAPstore/ops/luna-catalog-products.json

Without ``CATALOG_APPLY=1`` the script only builds/audits the manifest.  The
The final audit covers every category selected for the current run.  Operators
can use ``--category-slugs`` for an image-ready first batch without publishing
products whose product photography has not been delivered yet.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_ROOT = Path(__file__).resolve().parent
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))
from maintain_platform_catalog import TAXONOMY  # noqa: E402


SOURCE = "luna-image2-catalog-v1"
IMAGE_ROOT = "/store/products/catalog"
DEFAULT_MANIFEST = PROJECT_ROOT / "MAPstore" / "ops" / "luna-catalog-products.json"
DEFAULT_CSV = PROJECT_ROOT / "MAPstore" / "ops" / "luna-catalog-products.csv"


def slugify(value: str) -> str:
    value = value.lower().replace("&", "and")
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return value[:56].rstrip("-")


def price_for(slug: str) -> int:
    """Stable USD price in cents, in a reasonable white-label retail range."""
    digest = int(hashlib.sha256(slug.encode()).hexdigest()[:8], 16)
    return 1299 + digest % 8800


def stock_for(slug: str) -> int:
    digest = int(hashlib.sha256((slug + ":stock").encode()).hexdigest()[:8], 16)
    return 24 + digest % 77


def build_manifest() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for parent_order, (parent_slug, parent_name, parent_zh, children) in enumerate(
        TAXONOMY, start=1
    ):
        entries = [(parent_slug, parent_name, parent_zh, parent_order, "")]
        entries += [
            (child_slug, child_name, child_zh, parent_order, parent_slug)
            for child_slug, child_name, child_zh in children
        ]
        for category_slug, category_name, category_zh, department_order, parent in entries:
            product_slug = f"map-{slugify(category_slug)}-starter"
            sku = f"MAP-{slugify(category_slug).upper()}-STD"[:64]
            price = price_for(category_slug)
            stock = stock_for(category_slug)
            rows.append(
                {
                    "external_id": f"{SOURCE}:{category_slug}",
                    "category_slug": category_slug,
                    "category_name": category_name,
                    "category_name_zh": category_zh,
                    "parent_category_slug": parent,
                    "department_order": department_order,
                    "product_slug": product_slug,
                    "name": f"MAP Essentials {category_name} Starter",
                    "description": (
                        f"A practical white-label {category_name.lower()} essential "
                        "selected for everyday use. Ready to ship with dependable "
                        "materials, clean presentation, and straightforward care."
                    ),
                    "image_url": f"{IMAGE_ROOT}/{category_slug}.png",
                    "price_cents": price,
                    "currency": "USD",
                    "initial_stock": stock,
                    "safety_stock": max(5, stock // 5),
                    "weight_g": 350 + (price % 1250),
                    "option_names": ["Edition"],
                    "sku": sku,
                    "options": {"Edition": "Standard"},
                    "active": True,
                    "product_tags": ["map-essentials", "luna-image2", "new"],
                }
            )
    if len(rows) != 135 or len({r["category_slug"] for r in rows}) != 135:
        raise RuntimeError("taxonomy must contain 135 unique categories")
    return rows


def write_manifest(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    csv_path = path.with_suffix(".csv")
    fields = [
        "external_id", "category_slug", "category_name", "category_name_zh",
        "parent_category_slug", "product_slug", "name", "description",
        "image_url", "price_cents", "currency", "initial_stock", "safety_stock",
        "sku", "options", "active",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                key: (json.dumps(row[key], ensure_ascii=False)
                      if key == "options" else row[key])
                for key in fields
            })


def request_json(method: str, url: str, headers: dict[str, str], body: Any = None) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={**headers, **({"Content-Type": "application/json"} if data else {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"{method} {url} failed: {exc.code} {detail}") from exc


def api_config() -> tuple[str, dict[str, str], str]:
    token = os.environ.get("INTERNAL_TOKEN", "")
    if not token:
        raise RuntimeError("INTERNAL_TOKEN is required")
    catalog_url = os.environ.get("CATALOG_SERVICE_URL", "http://shop-catalog:8000").rstrip("/")
    platform_url = os.environ.get("PLATFORM_SERVICE_URL", "http://api:8000").rstrip("/")
    headers = {"X-Internal-Token": token}
    tenant_id = os.environ.get("PLATFORM_TENANT_ID", "")
    if not tenant_id:
        tenant_id = request_json("GET", f"{platform_url}/internal/platform/tenant", headers)["tenant_id"]
    return catalog_url, headers, tenant_id


def product_payload(row: dict[str, Any], category_id: str) -> dict[str, Any]:
    return {
        "name": row["name"],
        "description": row["description"],
        "image_url": row["image_url"],
        "price_cents": row["price_cents"],
        "currency": row["currency"],
        # With variants, sellable inventory lives exclusively on the SKU.
        "stock": 0,
        "safety_stock": row["safety_stock"],
        "weight_g": row["weight_g"],
        "category_id": category_id,
        "option_names": row["option_names"],
        "slug": row["product_slug"],
        "active": True,
        "payment_provider": "stripe",
        "tags": row["product_tags"],
    }


def variant_payload(row: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "sku": row["sku"],
        "options": row["options"],
        "price_cents": row["price_cents"],
        "stock": row["initial_stock"],
        "safety_stock": row["safety_stock"],
        "weight_g": row["weight_g"],
        "image_url": row["image_url"],
        "sort_order": 0,
        "active": True,
    }


def invalidate_cache(tenant_id: str) -> None:
    """Invalidate local Redis/catalog cache when run in the API container."""
    try:
        from thor_platform.simple_cache import invalidate_prefix

        asyncio.run(invalidate_prefix("cat:tree:"))
        asyncio.run(invalidate_prefix(f"cat:list:{tenant_id}|"))
    except (ImportError, RuntimeError, OSError):
        # Running from a workstation is supported for dry-runs; production
        # container execution is the mode where the cache module is present.
        print("cache invalidation skipped (not running inside the API runtime)")


def run_apply(rows: list[dict[str, Any]]) -> dict[str, Any]:
    raise RuntimeError("Generated catalog publishing is retired; upload real SKU data through ERP")
    base, headers, tenant_id = api_config()
    category_endpoint = f"{base}/internal/catalog/categories/{tenant_id}"
    categories = request_json("GET", category_endpoint, headers).get("categories", [])
    by_category = {row["slug"]: row for row in categories if row.get("active", True)}
    if len(by_category) < 135:
        raise RuntimeError(f"expected 135 active categories, got {len(by_category)}")

    product_endpoint = f"{base}/internal/catalog/products"
    existing = request_json("GET", f"{product_endpoint}?tenant_id={tenant_id}&limit=500", headers).get("products", [])
    existing_by_slug = {p.get("slug"): p for p in existing if p.get("slug")}

    imports: list[dict[str, Any]] = []
    products_by_category: dict[str, dict] = {}
    for row in rows:
        category = by_category.get(row["category_slug"])
        if not category:
            raise RuntimeError(f"missing active category: {row['category_slug']}")
        payload = product_payload(row, category["id"])
        hit = existing_by_slug.get(row["product_slug"])
        if hit:
            result = request_json(
                "POST", f"{base}/internal/catalog/products/update", headers,
                {"tenant_id": tenant_id, "product_id": hit["id"], "patch": payload},
            )
            products_by_category[row["category_slug"]] = result["product"]
        else:
            imports.append({**payload, "external_id": row["external_id"]})

    for start in range(0, len(imports), 100):
        result = request_json(
            "POST", f"{base}/internal/catalog/products/import", headers,
            {"tenant_id": tenant_id, "source": SOURCE, "rows": imports[start : start + 100]},
        )
        for product in result.get("products", []):
            matched = next((r for r in rows if r["product_slug"] == product.get("slug")), None)
            if matched:
                products_by_category[matched["category_slug"]] = product

    if len(products_by_category) != len(rows):
        raise RuntimeError(
            f"product write returned {len(products_by_category)} of {len(rows)} products"
        )

    product_ids = [p["id"] for p in products_by_category.values()]
    existing_variants = request_json(
        "POST", f"{base}/internal/catalog/variants/list", headers,
        {"tenant_id": tenant_id, "product_ids": product_ids, "include_inactive": True},
    ).get("variants", [])
    variants_by_sku = {v.get("sku"): v for v in existing_variants}
    for row in rows:
        product = products_by_category[row["category_slug"]]
        payload = variant_payload(row, tenant_id)
        hit = variants_by_sku.get(row["sku"])
        if hit:
            request_json(
                "PUT",
                f"{base}/internal/catalog/products/{product['id']}/variants/{hit['id']}",
                headers,
                payload,
            )
        else:
            request_json(
                "POST", f"{base}/internal/catalog/products/{product['id']}/variants",
                headers, payload,
            )

    invalidate_cache(tenant_id)
    return audit(base, headers, tenant_id, rows)


def audit(base: str, headers: dict[str, str], tenant_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    categories = request_json("GET", f"{base}/internal/catalog/categories/{tenant_id}", headers).get("categories", [])
    products = request_json("GET", f"{base}/internal/catalog/products?tenant_id={tenant_id}&limit=500", headers).get("products", [])
    by_id = {p["id"]: p for p in products}
    product_ids = list(by_id)
    variants = request_json(
        "POST", f"{base}/internal/catalog/variants/list", headers,
        {"tenant_id": tenant_id, "product_ids": product_ids, "include_inactive": True},
    ).get("variants", []) if product_ids else []
    variants_by_product: dict[str, list[dict]] = {}
    for variant in variants:
        variants_by_product.setdefault(variant["product_id"], []).append(variant)
    expected = {row["category_slug"]: row for row in rows}
    category_by_slug = {c["slug"]: c for c in categories}
    failures: list[dict[str, Any]] = []
    for slug, row in expected.items():
        category = category_by_slug.get(slug)
        direct = [p for p in products if p.get("category_id") == (category or {}).get("id") and p.get("active")]
        owned = [p for p in direct if p.get("slug") == row["product_slug"]]
        good = [p for p in owned if variants_by_product.get(p["id"])]
        good_skus = [v for p in good for v in variants_by_product[p["id"]] if v.get("active") and v.get("stock", 0) > 0]
        if len(direct) < 1 or len(owned) != 1 or not good_skus:
            failures.append({"category_slug": slug, "direct_product_count": len(direct), "expected_slug": row["product_slug"], "active_sku_count": len(good_skus)})
    result = {"categories": len(categories), "products_seen": len(products), "variants_seen": len(variants), "audited_categories": len(expected), "failures": failures, "ok": len(categories) >= 135 and bool(expected) and not failures}
    if not result["ok"]:
        raise RuntimeError(json.dumps(result, ensure_ascii=False))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--audit", action="store_true", help="audit production without writing")
    parser.add_argument("--apply", action="store_true", help="write products; also requires CATALOG_APPLY=1")
    parser.add_argument(
        "--category-slugs",
        help="comma-separated category slugs to publish/audit; defaults to all 135",
    )
    args = parser.parse_args()
    rows = build_manifest()
    if args.category_slugs:
        requested = {slug.strip() for slug in args.category_slugs.split(",") if slug.strip()}
        known = {row["category_slug"] for row in rows}
        unknown = sorted(requested - known)
        if unknown:
            raise SystemExit(f"unknown category slugs: {','.join(unknown)}")
        rows = [row for row in rows if row["category_slug"] in requested]
        if not rows:
            raise SystemExit("--category-slugs did not select any categories")
    write_manifest(rows, args.manifest)
    print(json.dumps({"manifest": str(args.manifest), "planned_products": len(rows)}, ensure_ascii=False))
    if not args.apply and not args.audit:
        return
    if args.apply and os.environ.get("CATALOG_APPLY") != "1":
        raise SystemExit("refusing to write: set CATALOG_APPLY=1")
    base, headers, tenant_id = api_config()
    if args.apply:
        raise SystemExit("Retired: generated catalog fixtures cannot be published. Use ERP with real product/SKU data.")
    if args.audit:
        print(json.dumps(audit(base, headers, tenant_id, rows), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(run_apply(rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
