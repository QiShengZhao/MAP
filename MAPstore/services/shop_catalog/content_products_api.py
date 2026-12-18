"""Purchasable links for editorial content, owned by Catalog.

This module deliberately does not extend the general catalog router.  It
offers a narrow public projection for journal pages plus an internal,
platform-admin write surface.  References are validated at write time and
resolved from current Catalog facts at read time, so content can never retain
a stale price, SKU or stock claim.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.core.db_bindings import CATALOG
from MAPstore.runtime.management_audit import get_management_db_for, record_management_event
from MAPstore.services.shop_catalog.schema_security import public_catalog_scope
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ShopBlogPost
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from MAPstore.services.shop_catalog.api import (
    _catalog_zone_price,
    _load_variants,
    _product_public,
    _rating_summary,
    _resolve_lang,
    get_db,
)
from MAPstore.services.content_attribution import issue_content_attribution_token
from MAPstore.services.shop_common import resolve_product_pricing, resolve_shop_id


public_router = APIRouter(prefix="/v1/shop/blog", tags=["shop-content-products"])
admin_router = APIRouter(prefix="/internal/platform-admin/shop/blog",
                         tags=["platform-content-products"])


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


get_db_admin = get_management_db_for(CATALOG, verify_internal)


class ProductReferenceIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    merchant_tenant_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=36)


class ProductReferencesIn(BaseModel):
    refs: list[ProductReferenceIn] = Field(default_factory=list, max_length=12)


def _reference_public(row: ShopBlogProductLink, *, source_token: str = "") -> dict[str, str]:
    data = {
        "product_id": row.product_id,
        "merchant_tenant_id": row.merchant_tenant_id,
        "variant_id": row.variant_id or "",
    }
    if source_token:
        data["content_source_token"] = source_token
    return data


def _unavailable_public(data: dict | None, row: ShopBlogProductLink,
                        seller: dict[str, Any] | None, *, availability: str,
                        reason: str, selected: dict | None = None) -> dict:
    """Return only editorial identity when a linked offer cannot be bought.

    Prices, stock and variant pricing are intentionally omitted.  A journal
    projection must not make a cached commercial fact look current after the
    product, SKU or destination becomes unavailable.
    """
    safe = {key: data[key] for key in ("id", "slug", "name", "image_url")
            if data and key in data}
    if seller:
        safe["seller"] = seller
    if selected:
        safe["selected_variant"] = {
            key: selected[key] for key in ("id", "sku", "options", "label",
                                            "image_url") if key in selected
        }
    safe.update(_reference_public(row))
    safe.update({"availability": availability, "unavailable_reason": reason,
                 "purchasable": False})
    return safe


async def _active_sellers(db) -> dict[str, dict[str, Any]]:
    rows = await platform_client.list_active_seller_shops(db)
    return {
        str(row["tenant_id"]): row for row in rows
        if row.get("status") == "active" and row.get("tenant_id")
        and row.get("store_slug")
    }


async def _validate_references(db, refs: list[ProductReferenceIn]) -> list[ProductReferenceIn]:
    seen: set[tuple[str, str, str]] = set()
    for ref in refs:
        key = (ref.merchant_tenant_id, ref.product_id, ref.variant_id or "")
        if key in seen:
            raise HTTPException(422, "duplicate product reference")
        seen.add(key)

    sellers = await _active_sellers(db)
    if any(ref.merchant_tenant_id not in sellers for ref in refs):
        raise HTTPException(422, "merchant is not currently active")
    if not refs:
        return refs

    product_ids = list({ref.product_id for ref in refs})
    async with public_catalog_scope(db, sellers):
        products = {
            product.id: product for product in (await db.scalars(
                select(Product).where(Product.id.in_(product_ids),
                                      Product.active.is_(True)))).all()
        }
        variant_ids = list({ref.variant_id for ref in refs if ref.variant_id})
        variants = {
            variant.id: variant for variant in (await db.scalars(
                select(ProductVariant).where(ProductVariant.id.in_(variant_ids),
                                              ProductVariant.active.is_(True)))).all()
        } if variant_ids else {}

    for ref in refs:
        product = products.get(ref.product_id)
        if not product or product.tenant_id != ref.merchant_tenant_id:
            raise HTTPException(422, "product does not belong to merchant or is unavailable")
        if ref.variant_id:
            variant = variants.get(ref.variant_id)
            if (not variant or variant.product_id != product.id
                    or variant.tenant_id != product.tenant_id):
                raise HTTPException(422, "SKU does not belong to the selected product")
    return refs


async def _public_links(db, links: list[ShopBlogProductLink], *, lang: str,
                        country: str | None, zone_id: str | None,
                        content_post: ShopBlogPost | None = None) -> list[dict]:
    if not links:
        return []
    linked_tenants = {link.merchant_tenant_id for link in links}
    sellers = {tid: row for tid, row in (await _active_sellers(db)).items() if tid in linked_tenants}
    if not sellers:
        return [{
            **_reference_public(link),
            "availability": "unavailable",
            "unavailable_reason": "product_or_merchant_unavailable",
            "purchasable": False,
        } for link in links]
    product_ids = list({link.product_id for link in links})
    source_tokens = {
        link.id: issue_content_attribution_token(
            content_tenant_id=content_post.tenant_id,
            post_id=content_post.id,
            merchant_tenant_id=link.merchant_tenant_id,
            product_id=link.product_id,
            variant_id=link.variant_id or "",
            secret=str(getattr(settings, "JWT_SECRET", "") or ""),
        )
        for link in links
    } if content_post is not None and getattr(settings, "JWT_SECRET", "") else {}
    out: list[dict] = []
    # Keep every Catalog-owned lookup, including zone price/fx resolution,
    # under the same current-seller RLS grant.  Moving pricing after this
    # block would work on SQLite but fail closed for a merchant product on PG.
    async with public_catalog_scope(db, sellers):
        rows = list((await db.scalars(select(Product).where(
            Product.id.in_(product_ids), Product.active.is_(True),
            Product.tenant_id.in_(sellers)))).all())
        products = {product.id: product for product in rows}
        variants = await _load_variants(db, list(products))
        ratings = await _rating_summary(db, list(products))
        for link in links:
            product = products.get(link.product_id)
            seller = sellers.get(link.merchant_tenant_id)
            if not product or not seller or product.tenant_id != link.merchant_tenant_id:
                out.append({
                    **_reference_public(link),
                    "availability": "unavailable",
                    "unavailable_reason": "product_or_merchant_unavailable",
                    "purchasable": False,
                })
                continue
            product_variants = variants.get(product.id, [])
            selected_model = next((variant for variant in product_variants
                                   if variant.id == link.variant_id), None)
            pricing_variants = [selected_model] if selected_model else product_variants
            pricing = await resolve_product_pricing(
                db, product, pricing_variants, country=country, zone_id=zone_id,
                zone_price_reader=_catalog_zone_price,
            )
            data = _product_public(product, product_variants, ratings.get(product.id),
                                   lang, pricing, has_variants=product.id in variants)
            store_names = seller.get("store_names")
            data["seller"] = {
                "tenant_id": product.tenant_id,
                "store_slug": seller["store_slug"],
                "store_name": (store_names.get(lang) or store_names.get("en")
                               or seller.get("store_name", ""))
                if isinstance(store_names, dict) else seller.get("store_name", ""),
            }
            data.update(_reference_public(link, source_token=source_tokens.get(link.id, "")))
            seller_public = data["seller"]
            selected = next((variant for variant in data.get("variants", [])
                             if variant.get("id") == link.variant_id), None)
            if link.variant_id and not selected:
                out.append(_unavailable_public(
                    data, link, seller_public, availability="unavailable",
                    reason="sku_unavailable"))
            elif selected:
                # A content link that names an exact SKU must never borrow an
                # in-stock flag or lowest price from a sibling SKU.
                data["selected_variant"] = selected
                data["stock"] = selected["stock"]
                data["in_stock"] = selected["in_stock"]
                if not selected["in_stock"]:
                    out.append(_unavailable_public(
                        data, link, seller_public, availability="out_of_stock",
                        reason="out_of_stock", selected=selected))
                elif (country or "").strip() or (zone_id or "").strip():
                    if not pricing.get("zone_id"):
                        out.append(_unavailable_public(
                            data, link, seller_public, availability="unavailable",
                            reason="destination_unavailable", selected=selected))
                    else:
                        data.update({"availability": "available",
                                     "purchasable": True})
                        out.append(data)
                else:
                    data.update({"availability": "available", "purchasable": True})
                    out.append(data)
            elif not data.get("in_stock"):
                out.append(_unavailable_public(
                    data, link, seller_public, availability="out_of_stock",
                    reason="out_of_stock"))
            elif (country or "").strip() or (zone_id or "").strip():
                if not pricing.get("zone_id"):
                    out.append(_unavailable_public(
                        data, link, seller_public, availability="unavailable",
                        reason="destination_unavailable"))
                else:
                    data.update({"availability": "available", "purchasable": True})
                    out.append(data)
            else:
                data.update({"availability": "available", "purchasable": True})
                out.append(data)
    return out


@public_router.get("/{slug}/products")
async def blog_products(slug: str, shop: str | None = Query(None),
                        lang: str | None = Query(None),
                        country: str | None = Query(None),
                        zone_id: str | None = Query(None),
                        request: Request = None, db=Depends(get_db), same_shop_only: bool = False):
    """Current purchasable projection for one published journal article."""
    tenant_id = await resolve_shop_id(db, shop)
    post = await db.scalar(select(ShopBlogPost).where(
        ShopBlogPost.tenant_id == tenant_id, ShopBlogPost.slug == slug,
        ShopBlogPost.status == "published"))
    if not post:
        raise HTTPException(404, "post not found")
    stmt = select(ShopBlogProductLink).where(
        ShopBlogProductLink.tenant_id == tenant_id,
        ShopBlogProductLink.post_id == post.id)
    if same_shop_only:
        stmt = stmt.join(Product, (Product.id == ShopBlogProductLink.product_id)
                         & (Product.tenant_id == ShopBlogProductLink.merchant_tenant_id)).where(
                             ShopBlogProductLink.merchant_tenant_id == tenant_id)
    links = list((await db.scalars(stmt.order_by(
            ShopBlogProductLink.created_at, ShopBlogProductLink.id))).all())
    return {"products": await _public_links(
        db, links, lang=_resolve_lang(request, lang), country=country,
        zone_id=zone_id, content_post=post)}


@admin_router.get("/{post_id}/products", dependencies=[Depends(verify_internal)])
async def admin_blog_products(post_id: str,
                              x_platform_tenant_id: str = Header(...),
                              db=Depends(get_db_admin)):
    post = await db.scalar(select(ShopBlogPost).where(
        ShopBlogPost.id == post_id,
        ShopBlogPost.tenant_id == x_platform_tenant_id).with_for_update())
    if not post:
        raise HTTPException(404, "post not found")
    links = list((await db.scalars(select(ShopBlogProductLink).where(
        ShopBlogProductLink.tenant_id == x_platform_tenant_id,
        ShopBlogProductLink.post_id == post_id).order_by(
            ShopBlogProductLink.created_at, ShopBlogProductLink.id))).all())
    return {"refs": [_reference_public(link) for link in links]}


@admin_router.put("/{post_id}/products", dependencies=[Depends(verify_internal)])
async def replace_admin_blog_products(post_id: str, body: ProductReferencesIn,
                                      x_platform_tenant_id: str = Header(...),
                                      db=Depends(get_db_admin)):
    post = await db.scalar(select(ShopBlogPost).where(
        ShopBlogPost.id == post_id,
        ShopBlogPost.tenant_id == x_platform_tenant_id))
    if not post:
        raise HTTPException(404, "post not found")
    refs = await _validate_references(db, body.refs)
    existing = list((await db.scalars(select(ShopBlogProductLink).where(
        ShopBlogProductLink.tenant_id == x_platform_tenant_id,
        ShopBlogProductLink.post_id == post_id))).all())
    for row in existing:
        await db.delete(row)
    # Flush deletes before new inserts.  Otherwise SQLAlchemy may emit an
    # INSERT before a same-key DELETE and violate the link's unique constraint.
    await db.flush()
    for ref in refs:
        db.add(ShopBlogProductLink(
            tenant_id=x_platform_tenant_id, post_id=post_id,
            merchant_tenant_id=ref.merchant_tenant_id,
            product_id=ref.product_id, variant_id=ref.variant_id or "",
        ))
    record_management_event(
        db, tenant_id=post.tenant_id, entity_type="shop_blog_post", entity_id=post.id,
        action="content.products.replace", before={"status": post.status},
        after={"status": post.status}, before_refs=[_reference_public(row) for row in existing],
        after_refs=[ref.model_dump() for ref in refs])
    await db.commit()
    return {"refs": [ref.model_dump() for ref in refs]}
